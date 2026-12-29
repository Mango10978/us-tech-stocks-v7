#!/usr/bin/env python3
"""Fetch Finnhub quotes (20 stocks + 6 benchmarks), write prices.json, publish to Litehost.

Canonical copy lives in ~/workspace/stock-web/. The systemd unit in
~/workspace/stock-web/systemd/ points here with absolute paths, so after a VM
replacement reinstall with install-systemd.sh in the same folder.
The Finnhub key never appears here: the helper uses a Secure Vault surrogate.
"""
import argparse, concurrent.futures, csv, datetime, time, importlib.util, io, json, pathlib, sqlite3, subprocess, sys, urllib.error, urllib.request
from zoneinfo import ZoneInfo

BASE = pathlib.Path.home() / "workspace" / "stock-web"
HELPER = pathlib.Path.home() / "workspace/custom-connectors/custom.finnhub/bin/finnhub.py"
LITEHOST = "/opt/hatch/bin/litehost-connector-cli"
PROJECT_ID = "94594e5e-77b3-4e0f-a15b-bfca3f5d0fa7"
SYMBOLS = ["NVDA","AMD","AVGO","MU","MRVL","AAPL","MSFT","META","NFLX","AMZN","GOOGL","TSLA",
           "PLTR","ARM","SMCI","COIN","CRWD","PANW","ORCL","QCOM",
           "QQQ","SMH","SPY","VIXY","UUP","TLT"]
sys.path.insert(0, str(BASE))
from trading_calendar import HOLIDAYS, EARLY_CLOSE  # 规则生成，勿再硬编码
ET, BJ = ZoneInfo("America/New_York"), ZoneInfo("Asia/Shanghai")

def log(msg):
    line = f"{datetime.datetime.now(BJ).isoformat(timespec='seconds')} {msg}"
    print(line, flush=True)
    with open(BASE / "update.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")

def market_open(now_et):
    if now_et.weekday() >= 5 or now_et.date().isoformat() in HOLIDAYS:
        return False, "休市"
    mins = now_et.hour * 60 + now_et.minute
    end = 17 * 60 if now_et.date().isoformat() in EARLY_CLOSE else 20 * 60
    if 4 * 60 <= mins < end:
        phase = "盘前" if mins < 570 else ("盘中" if mins < (780 if end == 17*60 else 960) else "盘后")
        return True, phase
    return False, "夜盘/未开盘"

def load_helper():
    spec = importlib.util.spec_from_file_location("finnhub_helper", HELPER)
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod

def fetch_all():
    helper = load_helper()
    quotes = {}
    for sym in SYMBOLS:  # 26 calls, inside free 60/min
        q = helper.quote(sym)
        t = q.get("t") or 0
        quotes[sym] = {
            "price": q.get("c"), "change": q.get("d"), "changePercent": q.get("dp"),
            "high": q.get("h"), "low": q.get("l"), "open": q.get("o"), "prevClose": q.get("pc"),
            "priceTime": datetime.datetime.fromtimestamp(t, ET).isoformat() if t else None,
            "priceTimeBeijing": datetime.datetime.fromtimestamp(t, BJ).strftime("%Y-%m-%d %H:%M") if t else None,
        }
    return quotes

# ---- 校准数据库：第二数据源交叉核对，只核对不替代 Finnhub 主价格 ----
CALIB_DB = BASE / "calibration.db"
DEVIATION_WARN_PCT = 1.0      # 偏差超过 1% 标异常
TIME_DIFF_WARN_SEC = 30 * 60   # 盘中两源时间差>30分钟=时间不一致（不判价格偏差）
STALE_SEC = 4 * 3600           # 交易时段价格时间距今>4小时=数据过期

def calib_db():
    con = sqlite3.connect(CALIB_DB, timeout=30)
    con.execute("""CREATE TABLE IF NOT EXISTS calibration_checks(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        checked_at TEXT NOT NULL,          -- 校准时间（北京时间 ISO）
        symbol TEXT NOT NULL,              -- 代码
        finnhub_price REAL,                -- Finnhub 主价格
        second_price REAL,                 -- 第二数据源价格
        deviation_abs REAL,                -- 偏差绝对值
        deviation_pct REAL,                -- 偏差百分比（相对 Finnhub）
        finnhub_price_time TEXT,           -- Finnhub 价格时间（美东 ISO）
        second_price_time TEXT,            -- 第二数据源价格时间（美东 ISO）
        status TEXT NOT NULL,              -- 正常 / 偏差大 / 数据源失败
        second_source TEXT,                -- 第二数据源名称
        note TEXT)""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_calib_checked ON calibration_checks(checked_at)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_calib_symbol ON calibration_checks(symbol, checked_at)")
    return con

def _get(url, timeout):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")

def fetch_stooq():
    """Stooq 批量 CSV，一次请求全部代码；返回 {sym: (price, price_time_iso_et)}。"""
    s = "+".join(sym.lower() + ".us" for sym in SYMBOLS)
    text = _get(f"https://stooq.com/q/l/?s={s}&f=sd2t2ohlcv&h&e=csv", timeout=8)
    out = {}
    for row in csv.DictReader(io.StringIO(text)):
        sym = (row.get("Symbol") or "").upper().removesuffix(".US")
        try:
            price = float(row["Close"])
        except (KeyError, TypeError, ValueError):
            continue
        # Stooq 时间为欧洲时间（CET/CEST），按 Europe/Warsaw 解析再转美东
        # （审计修复：原按美东解析偏差约6小时，恢复即整批误报）
        t = None
        if row.get("Date") and row.get("Time"):
            try:
                dt = datetime.datetime.fromisoformat(
                    f"{row['Date']}T{row['Time']}").replace(
                    tzinfo=ZoneInfo("Europe/Warsaw"))
                t = dt.astimezone(ET).isoformat()
            except ValueError:
                t = None
        if price > 0:
            out[sym] = (price, t)
    if not out:
        raise ValueError("stooq empty")
    return out

def _yahoo_one(sym):
    # includePrePost + 最后一根非空1m收盘：盘前 regularMarketPrice 仍是上一交易日收盘（2026-12-28实测）
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1m&range=1d&includePrePost=true"
    result = json.loads(_get(url, timeout=10))["chart"]["result"][0]
    meta = result["meta"]
    pairs = [(t,c) for t,c in zip(result.get("timestamp") or [],
             ((result.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []) if c]
    if pairs:
        ts, price = pairs[-1]
    else:
        price, ts = meta.get("fulldayPrice") or meta.get("regularMarketPrice"), meta.get("regularMarketTime")
    t = datetime.datetime.fromtimestamp(ts, ET).isoformat() if ts else None
    return sym, (price, t)

def fetch_cnbc_quotes(phase):
    """CNBC免费批量报价（个人用途，未确认公开授权，公开版过滤）：盘前/盘后用ExtendedMktQuote，整批26只一次请求。"""
    url = ("https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol?symbols="
           + "|".join(SYMBOLS) + "&requestMethod=itv&noform=1&partnerId=2&fund=1&exthrs=1&output=json")
    data = json.loads(_get(url, timeout=15))
    rows = data["FormattedQuoteResult"]["FormattedQuote"]
    out = {}
    for x in rows:
        sym = x.get("symbol")
        if sym not in SYMBOLS: continue
        ext = x.get("ExtendedMktQuote") or {}
        use_ext = phase in ("盘前","盘后") and ext.get("last")
        def num(v):
            try: return float(str(v).replace(",","").replace("%","").replace("+",""))
            except Exception: return None
        price = num(ext.get("last") if use_ext else x.get("last"))
        if not price or price <= 0: continue
        prev = num(x.get("previous_day_closing")) or (price - (num(ext.get("change")) or 0) if use_ext else None)
        chg = num(ext.get("change") if use_ext else x.get("change"))
        chgp = num(ext.get("change_pct") if use_ext else x.get("change_pct"))
        t = None
        raw_t = ext.get("last_time") if use_ext else x.get("last_time")
        if raw_t:
            try: t = datetime.datetime.fromisoformat(str(raw_t)).astimezone(ET)
            except ValueError: t = None
        out[sym] = {"price": price, "change": chg, "changePercent": chgp,
            "high": num(x.get("high")) or None, "low": num(x.get("low")) or None, "open": num(x.get("open")) or None,
            "prevClose": prev,
            "priceTime": t.isoformat() if t else None,
            "priceTimeBeijing": t.astimezone(BJ).strftime("%Y-%m-%d %H:%M") if t else None}
    if len(out) < len(SYMBOLS) * 0.9:
        raise ValueError(f"cnbc coverage {len(out)}/{len(SYMBOLS)}")
    return out

def quotes_stale(quotes):
    now = datetime.datetime.now(ET); stale = 0; total = 0
    for q in quotes.values():
        total += 1
        try:
            t = datetime.datetime.fromisoformat(str(q.get("priceTime")))
            if (now - t).total_seconds() > 3600: stale += 1
        except Exception: stale += 1
    return stale, total

def fetch_yahoo():
    # 2026-12-28重新接入：并发过高时Yahoo批量返回空，降并发+缺失逐只重试
    out = {}
    pending = list(SYMBOLS)
    for attempt in range(3):
        if not pending:
            break
        if attempt:
            time.sleep(1.5 * attempt)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            futs = {ex.submit(_yahoo_one, s): s for s in pending}
            for fut in concurrent.futures.as_completed(futs):
                try:
                    sym, val = fut.result()
                except Exception:
                    continue
                if val[0] is not None and val[0] > 0:
                    out[sym] = val
        pending = [s for s in SYMBOLS if s not in out]
    if not out:
        raise ValueError("yahoo empty")
    return out

def calibrate(quotes, phase):
    """交叉核对并写校准库；任何失败都不抛错、不阻断主价格更新。返回汇总 dict。"""
    checked_bj = datetime.datetime.now(BJ)
    summary = {"checked_at": checked_bj.strftime("%Y-%m-%d %H:%M:%S"),
               "ok_count": 0, "warn_count": 0, "fail_count": 0,
               "time_mismatch_count": 0, "stale_count": 0,
               "incomparable_count": 0,
               "max_deviation_pct": None, "source": None,
               "threshold_pct": DEVIATION_WARN_PCT}
    # 整批选覆盖最高的一源（不混源）；Stooq 只有1行不再 break 放弃其余（审计修复）
    second, source = {}, None
    # Stooq 批量CSV 2026-12-28本地实测404（此前超时），停用避免校准拖延；函数保留，Yahoo为校准源
    for name, fn in (("Yahoo Finance", fetch_yahoo),):
        try:
            cand = fn()
            if len(cand) > len(second):
                second, source = cand, name
            if len(second) >= len(SYMBOLS) * 0.9:
                break
        except Exception as e:
            log(f"calibration second source {name} failed: {type(e).__name__} {str(e)[:160]}")
    summary["source"] = source
    rows = []
    for sym in SYMBOLS:
        q = quotes.get(sym) or {}
        fp, ft = q.get("price"), q.get("priceTime")
        sp, st = second.get(sym, (None, None))
        if not fp or not sp or fp <= 0 or sp <= 0:
            status, dev_abs, dev_pct = "数据源失败", None, None
            summary["fail_count"] += 1
        else:
            dev_abs = abs(fp - sp)
            dev_pct = dev_abs / fp * 100
            # 状态拆分：先判时间可比性，再判价格偏差，避免时间差误报偏差（审计修复）
            status = "正常"
            def _parse(t):
                try:
                    d = datetime.datetime.fromisoformat(str(t).replace("Z", "+00:00"))
                    return d if d.tzinfo else d.replace(tzinfo=ET)
                except (ValueError, TypeError):
                    return None
            fdt, sdt = _parse(ft), _parse(st)
            now_et = datetime.datetime.now(ET)
            if phase in ("盘前", "盘中", "盘后") and fdt and sdt:
                diff = abs((fdt - sdt).total_seconds())
                age = max((now_et - fdt).total_seconds(),
                          (now_et - sdt).total_seconds())
                if age > STALE_SEC and phase == "盘中":
                    status = "数据过期"
                elif diff > TIME_DIFF_WARN_SEC and phase == "盘中":
                    status = "时间不一致"
                elif diff > 2 * 3600:
                    status = "不可比"
            if status == "正常" and dev_pct > DEVIATION_WARN_PCT:
                status = "偏差大"
            summary[{"正常": "ok_count", "偏差大": "warn_count",
                     "时间不一致": "time_mismatch_count",
                     "数据过期": "stale_count",
                     "不可比": "incomparable_count"}[status]] += 1
            if dev_pct is not None and (summary["max_deviation_pct"] is None
                                        or dev_pct > summary["max_deviation_pct"]):
                summary["max_deviation_pct"] = round(dev_pct, 4)
        rows.append((checked_bj.isoformat(timespec="seconds"), sym, fp, sp, dev_abs,
                     round(dev_pct, 4) if dev_pct is not None else None,
                     ft, st, status, source, f"phase={phase}"))
    try:
        con = calib_db()
        con.executemany("""INSERT INTO calibration_checks
            (checked_at,symbol,finnhub_price,second_price,deviation_abs,deviation_pct,
             finnhub_price_time,second_price_time,status,second_source,note)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""", rows)
        # 只保留最近30天，避免每分钟26行无限增长
        cutoff = (checked_bj - datetime.timedelta(days=30)).isoformat(timespec="seconds")
        con.execute("DELETE FROM calibration_checks WHERE checked_at < ?", (cutoff,))
        con.commit(); con.close()
    except Exception as e:
        log(f"calibration db write failed: {type(e).__name__} {str(e)[:200]}")
    log(f"calibration source={source} ok={summary['ok_count']} warn={summary['warn_count']} "
        f"fail={summary['fail_count']} max_dev={summary['max_deviation_pct']}%")
    return summary


def _compact(name, text):
    """发布版瘦身（本地保留完整版）：只删页面不用字段，防 litehost 参数超长。"""
    if not name.endswith(".json"):
        return text
    try:
        obj = json.loads(text)
    except Exception:
        return text
    def trim(o):
        if isinstance(o, dict):
            return {k: trim(v) for k, v in o.items()
                    if k not in ("note", "source", "skewNote", "validation")}
        if isinstance(o, list):
            return [trim(x) for x in o]
        if isinstance(o, float):
            return round(o, 4)
        return o
    obj = trim(obj)
    if name == "backtest.json":
        for sym in (obj.get("symbols") or {}).values():
            for k in ("bars", "dataStart", "dataEnd", "evalStart", "evalEnd"):
                sym.pop(k, None)
            for hz in (sym.get("horizons") or {}).values():
                for k in list(hz):
                    if k not in ("n", "accuracyPct"):
                        hz.pop(k, None)
    if name == "analyst_targets.json":
        for sym in (obj.get("symbols") or {}).values():
            for t in sym.get("targets") or []:
                t.pop("firm", None)  # 页面显示 firmZh
    if name == "extra_data.json":
        for sym in (obj.get("symbols") or {}).values():
            iv, sh, nw = sym.get("iv") or {}, sym.get("short") or {}, sym.get("news") or {}
            for k in ("expectedMoveUsd", "maxPain", "nearDaysOut", "skew"):
                iv.pop(k, None)
            for k in ("shortVolume", "totalVolume"):
                sh.pop(k, None)
            if nw.get("latestHeadline"):
                nw["latestHeadline"] = nw["latestHeadline"][:70]
        for it in ((obj.get("macro") or {}).get("items") or {}).values():
            it.pop("label", None); it.pop("date", None); it.pop("chg1d", None)
            it.pop("chg20d", None)
    if name == "prices.json":
        for q in (obj.get("quotes") or {}).values():
            for k in list(q):
                if k not in ("price", "changePercent", "priceTimeBeijing", "priceTime"):
                    q.pop(k, None)
    if name == "ai_models.json":
        obj.pop("usage", None)
        for sym in (obj.get("symbols") or {}).values():
            for h in (sym.get("gemini") or {}).values():
                if isinstance(h, dict):
                    h.pop("probRaw", None)
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))

def publish():
    """分批发布（批次1主站，≤110KB/重试/日志）：统一委托 publish_lib。"""
    sys.path.insert(0, str(BASE))
    import publish_lib
    return publish_lib.publish_main()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="run even when market closed")
    ap.add_argument("--no-publish", action="store_true")
    a = ap.parse_args()
    now_et = datetime.datetime.now(ET)
    open_, phase = market_open(now_et)
    state_path = BASE / "state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    backoff_until = state.get("backoffUntil", 0)
    if not a.force and datetime.datetime.now().timestamp() < backoff_until:
        log("backoff after 429, skip"); return 0
    if not open_ and not a.force:
        log(f"market closed ({phase}, ET {now_et:%Y-%m-%d %H:%M}), skip"); return 0
    try:
        quotes = fetch_all()
    except urllib.error.HTTPError as e:
        if e.code == 429:
            state["backoffUntil"] = datetime.datetime.now().timestamp() + 300
            state_path.write_text(json.dumps(state))
            log("Finnhub 429 rate limited: stop this round, back off 5 minutes, no retry")
            return 0
        log(f"Finnhub HTTP {e.code}: abort round, keep previous prices.json")
        return 2
    except Exception as e:
        log(f"fetch failed {type(e).__name__}: {str(e)[:300]}; keep previous prices.json")
        return 3
    source_name = "Finnhub free API (personal use)"
    source_note = "免费版个人使用许可；价格为 Finnhub quote 返回值，休市时为最后可用价"
    stale, total = quotes_stale(quotes)
    if open_ and stale >= total * 0.5:
        # Finnhub免费quote盘前不更新（2026-12-28实测仍为12-24收盘）：整批切CNBC免费延迟/盘前价，不混源
        try:
            quotes = fetch_cnbc_quotes(phase)
            source_name = "CNBC free quote (personal use, unconfirmed public license)"
            source_note = f"Finnhub免费价过期（{stale}/{total}只>1小时），整批切换CNBC免费{phase}价；非实时，标注价格时间，公开版过滤原始价"
            log(f"Finnhub stale {stale}/{total}, switched whole batch to CNBC {phase}, NVDA={quotes['NVDA']['price']} t={quotes['NVDA']['priceTimeBeijing']}")
        except Exception as e:
            log(f"CNBC fallback failed {type(e).__name__}: {str(e)[:200]}; keep Finnhub with stale times labeled")
            source_note += f"；警告：{stale}/{total}只价格时间>1小时，备用源失败"
    calibration = calibrate(quotes, phase)  # 第二源失败不阻断主价格
    now_bj = datetime.datetime.now(BJ)
    payload = {
        "source": source_name,
        "note": source_note,
        "phase": phase,
        "fetchedAt": now_bj.isoformat(timespec="seconds"),
        "fetchedAtBeijing": now_bj.strftime("%Y-%m-%d %H:%M:%S"),
        "calibration": calibration,
        "quotes": quotes,
    }
    (BASE / "prices.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"fetched {len(quotes)} quotes, phase={phase}, NVDA={quotes['NVDA']['price']} t={quotes['NVDA']['priceTimeBeijing']}")
    if not a.no_publish:
        log("published: " + publish().replace("\n", " ")[:400])
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
