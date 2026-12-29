#!/usr/bin/env python3
"""预置池（标普500+纳指100+道指+热门ETF，约550只）每日预计算 + 全美股代码目录。

- 成分股：标普500（GitHub datasets constituents.csv，含 GICS 行业）、
  纳指100（Wikipedia List of NASDAQ-100 companies）、道指30（内置名单，
  均为标普成分，去重后主要作标记）、热门 ETF 内置名单。
- 行情：Yahoo Finance spark 批量日线（6个月，每批20只，约28个请求/天，
  免费延迟；403/429 立即停本轮剩余批次，缺失股票保留旧行并标注日期）。
  spark 不含成交量历史（量比用本地滚动量历史，见 update_vol_history），故五项简化评分为 趋势/动量/RSI/均线/位置（各 -1/0/+1），
  与核心20只的五项口径不同，页面如实标注「简化评分」。
- 预测概率：由简化评分+20日动量合成后按回测无条件上涨率收缩，
  钳制在 base±6 个百分点内（与核心池校准上限一致），整数显示。
- 代码目录：Nasdaq Trader 官方 SymDir（nasdaqlisted + otherlisted），
  代码/名称/交易所/ETF 标记，供前端搜索自动补全；不含价格，不编造。
- 输出 universe.json / symbols.json（紧凑数组格式控制体积），前端懒加载：
  首屏不加载，用户点开搜索/排名时才 fetch。
- 市值无免费批量源，未接入（行业来自成分股表）。
"""
import argparse, base64, concurrent.futures, csv, datetime, gzip, io, json, math, pathlib, re, statistics
import subprocess, sys, time, urllib.error, urllib.request
from zoneinfo import ZoneInfo

BASE = pathlib.Path.home() / "workspace" / "stock-web"
LITEHOST = "/opt/hatch/bin/litehost-connector-cli"
PROJECT_ID = "94594e5e-77b3-4e0f-a15b-bfca3f5d0fa7"
from trading_calendar import HOLIDAYS, EARLY_CLOSE  # 规则生成，勿硬编码
ET, BJ = ZoneInfo("America/New_York"), ZoneInfo("Asia/Shanghai")
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"}
DOW30 = ["AAPL", "AMGN", "AMZN", "AXP", "BA", "CAT", "CRM", "CSCO", "CVX", "DIS",
         "GS", "HD", "HON", "IBM", "JNJ", "JPM", "KO", "MCD", "MMM", "MRK",
         "MSFT", "NKE", "NVDA", "PG", "SHW", "TRV", "UNH", "V", "VZ", "WMT"]
ETFS = ["SPY", "QQQ", "DIA", "IWM", "VOO", "VTI", "SMH", "SOXX", "XLK", "XLF",
        "XLE", "XLV", "XLY", "XLP", "XLI", "XLB", "XLU", "XLRE", "XLC", "GLD",
        "SLV", "TLT", "IEF", "LQD", "HYG", "EEM", "EFA", "ARKK", "IBIT"]
SECTOR_ZH = {"Information Technology": "科技", "Technology": "科技",
             "Health Care": "医疗", "Healthcare": "医疗", "Financials": "金融",
             "Consumer Discretionary": "可选消费", "Consumer Staples": "必需消费",
             "Communication Services": "通信", "Industrials": "工业",
             "Energy": "能源", "Materials": "材料", "Real Estate": "地产",
             "Utilities": "公用事业"}


def log(msg):
    line = f"{datetime.datetime.now(BJ).isoformat(timespec='seconds')} [universe] {msg}"
    print(line, flush=True)
    with open(BASE / "update.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def fetch_text(url, timeout=40):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def short_name(name, limit=26):
    n = re.sub(r"\s+", " ", (name or "")).strip()
    n = re.split(r"\s+-\s+", n)[0]
    n = re.sub(r",?\s+(Inc\.?|Corp\.?|Corporation|Company|Co\.?|Ltd\.?|PLC|N\.V\.|S\.A\.)$", "", n)
    n = re.sub(r"\s+(Common Stock|Class [A-C]( Common Stock)?|Ordinary Shares.*)$", "", n)
    return n[:limit]


def constituents():
    """返回 {symbol: {name, sector, pools}}；任一源失败用本地缓存兜底。"""
    cache_p = BASE / "universe_cache.json"
    out = {}
    try:
        txt = fetch_text("https://raw.githubusercontent.com/datasets/"
                         "s-and-p-500-companies/main/data/constituents.csv")
        for row in csv.DictReader(io.StringIO(txt)):
            sym = (row.get("Symbol") or "").strip()
            if sym:
                out[sym] = {"name": short_name(row.get("Security")),
                            "sector": SECTOR_ZH.get((row.get("GICS Sector") or "").strip(),
                                                    (row.get("GICS Sector") or "").strip()),
                            "pools": "标普500"}
        log(f"S&P500 constituents: {len(out)}")
    except Exception as e:
        log(f"S&P500 fetch failed: {type(e).__name__} {str(e)[:120]}")
    try:
        h = fetch_text("https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies")
        tables = re.findall(r"<table[^>]*>(.*?)</table>", h, re.S)
        n = 0
        for t in tables:
            rows = re.findall(r"<tr[^>]*>(.*?)</tr>", t, re.S)
            if not (90 < len(rows) < 120):
                continue
            hdr = [re.sub(r"<[^>]+>", "", c).strip()
                   for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", rows[0], re.S)]
            if not any("ticker" in x.lower() for x in hdr):
                continue
            for r in rows[1:]:
                cells = [re.sub(r"<[^>]+>", "", c).strip()
                         for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", r, re.S)]
                if len(cells) >= 4 and re.fullmatch(r"[A-Z.]{1,6}", cells[0]):
                    sym = cells[0]
                    if sym in out:
                        out[sym]["pools"] += "+纳指100"
                    else:
                        out[sym] = {"name": short_name(cells[1]),
                                    "sector": SECTOR_ZH.get(cells[3], cells[3]),
                                    "pools": "纳指100"}
                    n += 1
            break
        log(f"Nasdaq100 constituents parsed: {n}")
    except Exception as e:
        log(f"Nasdaq100 fetch failed: {type(e).__name__} {str(e)[:120]}")
    for sym in DOW30:
        if sym in out and "道指" not in out[sym]["pools"]:
            out[sym]["pools"] += "+道指"
        elif sym not in out:
            out[sym] = {"name": sym, "sector": "", "pools": "道指"}
    for sym in ETFS:
        if sym not in out:
            out[sym] = {"name": sym + " ETF", "sector": "ETF", "pools": "热门ETF"}
    if len(out) < 400:  # 源大面积失败：用缓存，不发布残缺池
        if cache_p.exists():
            log("constituents too few, using cache")
            return json.loads(cache_p.read_text(encoding="utf-8"))
        raise RuntimeError("constituents fetch failed and no cache")
    cache_p.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


EXCH_NAME = {"Q": "NASDAQ", "N": "NYSE", "A": "AMEX", "P": "NYSE Arca",
             "Z": "Cboe BZX", "V": "IEX", "F": "OTC"}
# 权证/单位/权利/优先股/票据不进目录（只留普通股/ADR；ETF 因体积限制只收预置池29只）
NON_COMMON = re.compile(r"Warrants?\b|-\s*Units?\b|-\s*Rights?\b|Preferred|"
                        r"Notes?\b|Debenture|Subordinated|Contingent Value", re.I)


def symbols_directory(pool):
    rows, seen = [], set()
    try:
        txt = fetch_text("https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt")
        for line in txt.splitlines()[1:]:
            p = line.split("|")
            if len(p) < 8 or p[3] == "Y" or p[6] == "Y" or not p[0] or "$" in p[0]:
                continue
            if NON_COMMON.search(p[1]):
                continue
            sym = p[0].strip()
            if sym in seen:
                continue
            seen.add(sym)
            rows.append(f"{sym}|{short_name(p[1], 14)}|Q")
    except Exception as e:
        log(f"nasdaqlisted failed: {type(e).__name__} {str(e)[:120]}")
    try:
        txt = fetch_text("https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt")
        for line in txt.splitlines()[1:]:
            p = line.split("|")
            if len(p) < 8 or p[6] == "Y" or p[4] == "Y" or not p[0] or "$" in p[0]:
                continue
            if NON_COMMON.search(p[1]):
                continue
            sym = p[0].strip()
            if sym in seen:
                continue
            seen.add(sym)
            rows.append(f"{sym}|{short_name(p[1], 14)}|{p[2]}")
    except Exception as e:
        log(f"otherlisted failed: {type(e).__name__} {str(e)[:120]}")
    for sym in ETFS:  # 预置热门ETF补进目录（其余ETF受发布体积限制未纳入）
        if sym not in seen:
            rows.append(f"{sym}|{pool.get(sym, {}).get('name', sym + ' ETF')}|PE")
    rows.sort()
    return rows


def rsi14(closes):
    if len(closes) < 15:
        return None
    gains = losses = 0.0
    for i in range(-14, 0):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    if losses == 0:
        return 100.0
    rs = (gains / 14) / (losses / 14)
    return 100 - 100 / (1 + rs)


def analyze(sym, meta, closes, bases):
    closes = [c for c in closes if isinstance(c, (int, float)) and c > 0]
    if len(closes) < 60:
        return None
    price, prev = closes[-1], closes[-2]
    chg = (price / prev - 1) * 100
    ma20 = statistics.mean(closes[-20:])
    ma50 = statistics.mean(closes[-50:])
    mom20 = (price / closes[-21] - 1) * 100
    rsi = rsi14(closes)
    hi60 = max(closes[-60:])
    sup, res = min(closes[-20:]), max(closes[-20:])
    legs = [
        1 if (price > ma50 and ma20 > ma50) else -1 if (price < ma50 and ma20 < ma50) else 0,
        1 if mom20 > 3 else -1 if mom20 < -3 else 0,
        1 if (rsi is not None and 50 <= rsi <= 70) else -1 if (rsi is not None and (rsi < 40 or rsi > 80)) else 0,
        1 if price > ma20 * 1.01 else -1 if price < ma20 * 0.99 else 0,
        1 if price >= hi60 * 0.97 else -1 if price <= hi60 * 0.85 else 0,
    ]
    score = sum(legs)
    probs = {}
    for h, base in bases.items():
        raw = 50 + score * 4 + max(-10, min(10, mom20)) * (0.3 if h == "1" else 0.5)
        p = base + 0.15 * (raw - 50)  # 向无条件上涨率收缩
        probs[h] = round(max(base - 6, min(base + 6, p)))
    exp20 = price * (1 + (probs["20"] - bases["20"]) / 100 * 0.3)
    r2 = lambda x: round(x, 2)
    # 60日走势压缩串：每2日取1点共30点，归一化到0-15十六进制单字符
    # （前端解码画迷你图；数据项目发布包上限约128KB，必须控体积，
    # 颜色由60日涨跌决定）
    spark60 = closes[-60:]
    lo_s, hi_s = min(spark60), max(spark60)
    spark = "".join("%X" % (round((spark60[round(i * 59 / 29)] - lo_s)
                    / (hi_s - lo_s) * 15) if hi_s > lo_s else 8)
                    for i in range(30))
    return [sym, meta["name"][:16], meta["sector"], meta["pools"], r2(price), r2(chg),
            score, "".join(str(x + 1) for x in legs),
            None if rsi is None else round(rsi), r2(ma20),
            r2(sup), r2(res), probs["1"], probs["5"], probs["20"], r2(exp20),
            spark, round((price / spark60[0] - 1) * 100, 1),
            round(mom20, 1), None, None, None, None]  # mom20/relQQQ20/rsPctPool/rsPctSector/volRatio


def fetch_spark(symbols):
    """Yahoo spark 批量日线；403/429 停剩余批次。返回 {display_sym: closes}。"""
    out = {}
    yahoo = {s: s.replace(".", "-").replace("/", "-") for s in symbols}
    rev = {v: k for k, v in yahoo.items()}
    syms = list(yahoo.values())
    for i in range(0, len(syms), 20):
        batch = syms[i:i + 20]
        url = ("https://query1.finance.yahoo.com/v7/finance/spark?symbols="
               + ",".join(batch) + "&range=6mo&interval=1d")
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=40) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            log(f"spark HTTP {e.code} at batch {i // 20}, stop remaining batches")
            if e.code in (403, 429):
                break
            continue
        except Exception as e:
            log(f"spark batch {i // 20} failed: {type(e).__name__} {str(e)[:100]}")
            continue
        for item in (data.get("spark") or {}).get("result") or []:
            resp = (item.get("response") or [None])[0]
            if not resp:
                continue
            closes = (((resp.get("indicators") or {}).get("quote") or [{}])[0]
                      .get("close") or [])
            ts = resp.get("timestamp") or []
            disp = rev.get(item.get("symbol"))
            if disp and closes:
                vol = (resp.get("meta") or {}).get("regularMarketVolume")
                out[disp] = (closes, ts[-1] if ts else None,
                             float(vol) if isinstance(vol, (int, float)) and vol > 0 else None)
        time.sleep(0.6)
    return out


VOL_HIST = BASE / "universe_vol_history.json"


def _seed_volumes(symbols):
    """chart 日线播种近21日成交量（spark 无量历史）。返回 {sym:[vol,...]}。"""
    out, stop = {}, []

    def one(sym):
        if stop:
            return sym, None
        y = sym.replace(".", "-").replace("/", "-")
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{y}?range=2mo&interval=1d"
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):
                stop.append(e.code)
            return sym, None
        except Exception:
            return sym, None
        res = ((data.get("chart") or {}).get("result") or [None])[0]
        if not res:
            return sym, None
        vols = (((res.get("indicators") or {}).get("quote") or [{}])[0].get("volume") or [])
        vols = [float(v) for v in vols if isinstance(v, (int, float)) and v > 0]
        return sym, (vols[-21:] if len(vols) >= 21 else None)

    with concurrent.futures.ThreadPoolExecutor(4) as ex:
        for sym, vols in ex.map(one, symbols):
            if vols:
                out[sym] = vols
    if stop:
        log(f"volume seed stopped by HTTP {stop[0]}, seeded {len(out)}/{len(symbols)}")
    return out


def update_vol_history(pool, spark, data_date):
    """维护滚动量历史并返回 {sym: volRatio}。拿不到留空不编造。"""
    hist = {}
    if VOL_HIST.exists():
        try:
            hist = json.loads(VOL_HIST.read_text(encoding="utf-8"))
        except Exception:
            hist = {}
    need_seed = [s for s in pool
                 if len((hist.get(s) or {}).get("vols") or []) < 21]
    if need_seed:
        log(f"volume history seeding {len(need_seed)} symbols via chart")
        seeded = _seed_volumes(sorted(need_seed))
        for sym, vols in seeded.items():
            hist[sym] = {"date": data_date, "vols": vols}
        log(f"volume history seeded {len(seeded)}/{len(need_seed)}")
    ratios = {}
    for sym in pool:
        entry = hist.get(sym) or {}
        vols = list(entry.get("vols") or [])
        spark_vol = spark.get(sym, (None, None, None))[2] if sym in spark else None
        # 新交易日：append spark 当日量滚动（同日重跑不重复 append）
        if spark_vol and data_date and entry.get("date") != data_date and len(vols) >= 21:
            vols = (vols + [spark_vol])[-21:]
            hist[sym] = {"date": data_date, "vols": vols}
        if len(vols) >= 21:
            prev20 = statistics.mean(vols[-21:-1])
            if prev20 > 0:
                ratios[sym] = round(vols[-1] / prev20, 2)
    VOL_HIST.write_text(json.dumps(hist, separators=(",", ":")), encoding="utf-8")
    log(f"volRatio computed {len(ratios)}/{len(pool)}")
    return ratios


DATA_CONFIG = BASE / "universe_config.json"
DATA_SLUG = "us-tech-stocks-data"
DATA_INDEX = ("<!doctype html><html lang=\"zh-CN\"><meta charset=\"utf-8\">"
              "<title>美股分析数据文件</title><body style=\"background:#000;color:#f5f5f7;"
              "font-family:sans-serif;padding:20px\">这是 https://us-tech-stocks.litepage.site "
              "的预置池与代码目录数据文件（universe.json / symbols.json，gzip+base64 包装，"
              "前端搜索时懒加载），不是独立页面。</body></html>")


def _gz_wrap(name):
    text = (BASE / name).read_text(encoding="utf-8")
    gz = base64.b64encode(gzip.compress(text.encode("utf-8"), 9)).decode()
    return json.dumps({"gz": gz}, separators=(",", ":"))


def publish_data():
    """分批发布（批次2数据项目，≤110KB/瘦身/重试/日志）：委托 publish_lib。"""
    sys.path.insert(0, str(BASE))
    import publish_lib
    return publish_lib.publish_data()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="run even on holiday/weekend")
    ap.add_argument("--no-publish", action="store_true")
    ap.add_argument("--publish-only", action="store_true", help="republish local universe/symbols to data project (restore)")
    a = ap.parse_args()
    if a.publish_only:
        log("data republished: " + publish_data().replace("\n", " ")[:300])
        return 0
    now_et = datetime.datetime.now(ET)
    if not a.force and (now_et.weekday() >= 5 or now_et.date().isoformat() in HOLIDAYS):
        log("US market closed (weekend/holiday), skip")
        return 0
    bases = {"1": 51.0, "5": 52.4, "20": 52.8}
    try:
        bt = json.loads((BASE / "backtest.json").read_text(encoding="utf-8"))
        for h in bases:
            v = ((bt.get("overall") or {}).get(h) or {}).get("baseUpRatePct")
            if isinstance(v, (int, float)):
                bases[h] = v
    except Exception:
        pass
    pool = constituents()
    log(f"preset pool: {len(pool)} symbols")
    old_rows = {}
    old_date = None
    old_generated = None
    if (BASE / "universe.json").exists():
        try:
            old = json.loads((BASE / "universe.json").read_text(encoding="utf-8"))
            old_rows = {r[0]: r for r in old.get("rows", [])}
            old_date = old.get("date")
            old_generated = old.get("generatedAtBeijing")
        except Exception:
            pass
    spark = fetch_spark(sorted(pool))
    rows, fresh, last_ts = [], 0, None
    for sym in sorted(pool):
        row = None
        if sym in spark:
            closes, ts = spark[sym][0], spark[sym][1]
            row = analyze(sym, pool[sym], closes, bases)
            if row:
                fresh += 1
                if ts:
                    last_ts = max(last_ts or 0, ts)
                # 逐行数据日期（index23）：新旧行混排时可分辨，不冒充最新
                row_date = (datetime.datetime.fromtimestamp(ts, ET).date().isoformat()
                            if ts else None)
                if len(row) > 23:
                    row[23] = row_date
                else:
                    row = row + [None] * (23 - len(row)) + [row_date]
        if row is None and sym in old_rows:
            row = list(old_rows[sym])  # 抓取失败保留旧行，逐行日期保持旧日期
            if len(row) <= 23:
                row = row + [None] * (23 - len(row)) + [old_date]
        if row:
            rows.append(row)
    keep_old = fresh < len(pool) * 0.5 and bool(old_rows)
    if keep_old:
        log(f"fresh rows {fresh}/{len(pool)} too few, keep old universe.json")
        rows = [list(r) + [None] * (23 - len(r)) + [old_date] if len(r) <= 23
                else list(r) for r in old_rows.values()]
        date = old_date
    else:
        date = (datetime.datetime.fromtimestamp(last_ts, ET).date().isoformat()
                if last_ts else now_et.date().isoformat())
    # 相对强弱：20日收益相对 QQQ 差值 + 池内/行业内百分位
    qqq_row = next((r for r in rows if r[0] == "QQQ"), None)
    qqq_mom = qqq_row[18] if qqq_row and len(qqq_row) > 18 else None
    if qqq_mom is not None:
        for r in rows:
            if len(r) > 19 and isinstance(r[18], (int, float)):
                r[19] = round(r[18] - qqq_mom, 1)
        rels = sorted(r[19] for r in rows if len(r) > 19 and isinstance(r[19], (int, float)))
        by_sector = {}
        for r in rows:
            if len(r) > 19 and isinstance(r[19], (int, float)):
                by_sector.setdefault(r[2], []).append(r[19])
        for r in rows:
            if len(r) > 21 and isinstance(r[19], (int, float)):
                r[20] = round(100 * sum(1 for x in rels if x <= r[19]) / len(rels)) if rels else None
                sec = by_sector.get(r[2]) or []
                r[21] = (round(100 * sum(1 for x in sec if x <= r[19]) / len(sec))
                         if len(sec) >= 5 else None)
    # 量比：本地滚动量历史（universe_vol_history.json，只存本地不发布）
    # spark 只给当日量，首次/缺失时用 chart 日线播种近21日量（4并发，403/429停）；
    # 之后每日 append spark 当日量滚动。量比=最新日量/此前20日均量。
    vol_hist = update_vol_history(pool, spark, date if fresh >= len(pool) * 0.5 else None)
    for r in rows:
        if len(r) > 22:
            r[22] = vol_hist.get(r[0])
    rows.sort(key=lambda r: (-r[6], r[0]))
    universe = {
        "date": date,
        # 保留旧数据时不刷新生成时间，避免旧缓存被健康判定当最新（审计修复）
        "generatedAtBeijing": (old_generated if keep_old else
                               datetime.datetime.now(BJ).isoformat(timespec="seconds")),
        "count": len(rows), "freshCount": (0 if keep_old else fresh),
        "fields": ["symbol", "name", "sector", "pools", "price", "chgPct", "score",
                   "legs(0=-1,1=0,2=+1;趋势/动量/RSI/均线/位置)", "rsi", "ma20",
                   "support20", "resistance20", "prob1", "prob5", "prob20", "exp20",
                   "spark60(归一化压缩串)", "chg60Pct", "mom20", "relQQQ20",
                   "rsPctPool", "rsPctSector", "volRatio", "rowDate"],
        "rows": rows,
    }
    (BASE / "universe.json").write_text(
        json.dumps(universe, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    log(f"universe.json: {len(rows)} rows (fresh {fresh}), data date {date}, "
        f"{(BASE / 'universe.json').stat().st_size} bytes")
    sym_rows = symbols_directory(pool)
    if len(sym_rows) >= 4000:
        symbols = {"date": now_et.date().isoformat(),
                   "generatedAtBeijing": datetime.datetime.now(BJ).isoformat(timespec="seconds"),
                   "count": len(sym_rows),
                   "format": "代码|名称|交易所代码(Q=NASDAQ,N=NYSE,A=AMEX,P=NYSE Arca,Z=Cboe BZX,V=IEX,F=OTC;尾E=ETF)",
                   "rows": sym_rows}
        (BASE / "symbols.json").write_text(
            json.dumps(symbols, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        log(f"symbols.json: {len(sym_rows)} rows, {(BASE / 'symbols.json').stat().st_size} bytes")
    else:
        log(f"symbols directory too few ({len(sym_rows)}), keep old symbols.json")
    if not a.no_publish:
        log("data published: " + publish_data().replace("\n", " ")[:300])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
