#!/usr/bin/env python3
"""SEC EDGAR 基本面抓取 + 四维评分（零费用、公开合规）。

数据源: U.S. SEC EDGAR company_tickers.json + data.sec.gov companyfacts API
（美国政府公开数据，可自由使用并注明出处）。遵守 SEC fair access:
声明式 User-Agent、请求速率 <=8 次/秒（SEC 上限 10 次/秒）、gzip。

流程:
  1. 下载/缓存 company_tickers.json -> ticker->CIK 映射（edgar_cache/）
  2. 对 universe.json 预置池逐只抓 companyfacts，只抽取所需概念后缓存
     抽取结果到 edgar_cache/extracted/<SYMBOL>.json（断点续跑，默认 7 天内
     不重抓，--force 强制）；ETF/无 CIK/无 facts/数据不足如实记缺失，不编造。
  3. 计算四维评分并写紧凑的 edgar_fundamentals.json（不发布，父级集成）。

用法:
  python3 update_edgar.py                 # 全量（用缓存续跑）
  python3 update_edgar.py --symbols NVDA,AAPL,SPY   # 只跑指定（仍输出全池文件时
                                          # 未跑的用已有缓存，无缓存记缺失）
  python3 update_edgar.py --force         # 忽略缓存重抓
  python3 update_edgar.py --max-age-days 30
"""
import argparse, concurrent.futures, datetime, gzip, io, json, pathlib
import sys, threading, time, urllib.error, urllib.request
from zoneinfo import ZoneInfo

BASE = pathlib.Path(__file__).resolve().parent
CACHE = BASE / "edgar_cache"
EXTRACTED = CACHE / "extracted"
OUT = BASE / "edgar_fundamentals.json"
BJ = ZoneInfo("Asia/Shanghai")

UA = "us-tech-stocks research contact@example.com"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
MIN_INTERVAL = 0.125          # <=8 次/秒（SEC 上限 10 次/秒）
WORKERS = 4

# 概念别名（按优先级；选最近有数据的别名整条序列，避免混口径）。
# us-gaap 为主，ifrs-full 为 20-F 外国发行人兜底。
CONCEPTS = {
    # Revenues 为总营收优先（BRK/WMT 等合同收入只是其中一部分）；
    # RevenuesNetOfInterestExpense 为银行总净营收（JPM/GS 等季报口径）
    "revenue": [("us-gaap", "Revenues"),
                ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"),
                ("us-gaap", "RevenuesNetOfInterestExpense"),
                ("us-gaap", "SalesRevenueNet"),
                ("us-gaap", "RevenueFromContractWithCustomerIncludingAssessedTax"),
                ("us-gaap", "SalesRevenueGoodsNet"),
                ("ifrs-full", "Revenue")],
    "netIncome": [("us-gaap", "NetIncomeLoss"), ("us-gaap", "ProfitLoss"),
                  ("ifrs-full", "ProfitLoss")],
    "grossProfit": [("us-gaap", "GrossProfit"), ("ifrs-full", "GrossProfit")],
    "operatingIncome": [("us-gaap", "OperatingIncomeLoss"),
                        ("ifrs-full", "ProfitLossFromOperatingActivities")],
    "assets": [("us-gaap", "Assets"), ("ifrs-full", "Assets")],
    "liabilities": [("us-gaap", "Liabilities"), ("ifrs-full", "Liabilities")],
    "equity": [("us-gaap", "StockholdersEquity"),
               ("us-gaap", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
               ("ifrs-full", "Equity")],
    "cash": [("us-gaap", "CashAndCashEquivalentsAtCarryingValue"),
             ("us-gaap", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"),
             ("ifrs-full", "CashAndCashEquivalents")],
    "longTermDebt": [("us-gaap", "LongTermDebt"),
                     ("us-gaap", "LongTermDebtNoncurrent"),
                     ("ifrs-full", "NoncurrentPortionOfNoncurrentBorrowings")],
    "operatingCashFlow": [("us-gaap", "NetCashProvidedByUsedInOperatingActivities"),
                          ("us-gaap", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"),
                          ("ifrs-full", "CashFlowsFromUsedInOperatingActivities")],
    "epsDiluted": [("us-gaap", "EarningsPerShareDiluted"),
                   ("ifrs-full", "DilutedEarningsLossPerShare")],
    "sharesOutstanding": [("us-gaap", "CommonStockSharesOutstanding"),
                          ("dei", "EntityCommonStockSharesOutstanding")],
    # 流动性（财务健康度用）
    "assetsCurrent": [("us-gaap", "AssetsCurrent"), ("ifrs-full", "CurrentAssets")],
    "liabilitiesCurrent": [("us-gaap", "LiabilitiesCurrent"),
                           ("ifrs-full", "CurrentLiabilities")],
}
FLOW = {"revenue", "netIncome", "grossProfit", "operatingIncome",
        "operatingCashFlow", "epsDiluted"}
FORMS = {"10-K", "10-Q", "20-F", "40-F", "10-K/A", "10-Q/A", "20-F/A",
         "40-F/A", "S-1", "F-1"}

SCORING_DOC = (
    "0-100分,缺项按可用权重归一化。映射均为线性截断。"
    "健康=杠杆 Liabilities/Assets(0.2→100,0.9→0)30%+流动比率(0.8→0,2.0→100)25%"
    "+现金/负债(0→0,0.3→100)15%+经营现金流TTM/营收TTM(-10%→0,20%→100)20%"
    "+长期债务/净资产(0→100,2→0)10%。"
    "成长=最新季(或年)营收同比(-20%→0,30%→100)45%+净利同比(-50%→0,50%→100;"
    "扭亏85,转亏10,双亏收窄35/扩大10)35%+营业利润同比(同净利规则)20%。"
    "风险(越高越危险)=杠杆(0.2→0,0.95→100)25%+净利率TTM(10%→0,-20%→100)25%"
    "+经营现金流率(20%→0,-10%→100)20%+营收同比(20%→0,-20%→100)20%"
    "+流动比率(2→0,0.7→100)10%。"
    "综合=净利率TTM(-10%→0,25%→100)20%+ROE净利TTM/净资产(-10%→0,30%→100,"
    "净资产≤0记0)15%+成长25%+健康25%+(100-风险)15%。"
    "TTM=最新累计期+上一财年-去年同期累计期(无则用最新财年)。"
    "排名百分位=综合分在池内百分位(越高越靠前)。"
    "营收/净利同比为最新季(10-K时为财年)对去年同期;去年同期净利≤0时净利同比记null。"
    "环比方向:最新季对上一季,1升/0平(±1%内)/-1降,无季报(如20-F)记null。"
    "银行/保险等无流动资产分类或高杠杆行业健康/风险分天然偏低,跨行业比较需谨慎。"
    "负债/净资产缺一时用资产=负债+净资产推导。""缺失(ETF/无CIK/无facts/数据不足/财报期>18个月前)记null不编造。"
)

_rate_lock = threading.Lock()
_last_req = [0.0]


def log(m):
    print(f"{datetime.datetime.now(BJ).isoformat(timespec='seconds')} [edgar] {m}",
          flush=True)


def _throttle():
    with _rate_lock:
        wait = _last_req[0] + MIN_INTERVAL - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_req[0] = time.monotonic()


# urllib 默认 ProxyHandler 读取环境代理变量（与现有 updater 一致）
_opener = urllib.request.build_opener(urllib.request.ProxyHandler())


def fetch_json(url, retries=3):
    """GET JSON；404 返回 None；429/5xx 退避重试。"""
    for attempt in range(retries + 1):
        _throttle()
        req = urllib.request.Request(url, headers={
            "User-Agent": UA, "Accept-Encoding": "gzip",
            "Accept": "application/json"})
        try:
            with _opener.open(req, timeout=60) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                delay = min(30, 2 ** attempt * 2)
                try:
                    delay = max(delay, int(e.headers.get("Retry-After") or 0))
                except (TypeError, ValueError):
                    pass
                time.sleep(delay)
                continue
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt < retries:
                time.sleep(2 ** attempt * 2)
                continue
            raise


def atomic_write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def load_ticker_map(force=False, max_age_days=7):
    cache_file = CACHE / "company_tickers.json"
    data = None
    if cache_file.exists() and not force:
        age = time.time() - cache_file.stat().st_mtime
        if age < max_age_days * 86400:
            data = json.loads(cache_file.read_text())
    if data is None:
        log("downloading company_tickers.json")
        data = fetch_json(TICKERS_URL)
        atomic_write(cache_file, json.dumps(data, separators=(",", ":")))
    mapping = {}
    for row in data.values():
        mapping[row["ticker"].upper()] = int(row["cik_str"])
    return mapping


def lookup_cik(symbol, mapping):
    for cand in (symbol, symbol.replace(".", "-"), symbol.replace("-", "."),
                 symbol.replace(".", ""), symbol.replace("-", "")):
        if cand.upper() in mapping:
            return mapping[cand.upper()]
    return None


def _parse_date(s):
    try:
        return datetime.date.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def extract_concepts(facts):
    """从 companyfacts 抽取所需概念序列（近7年），每概念选一条别名序列。"""
    taxonomies = (facts or {}).get("facts") or {}
    cutoff = datetime.date.today() - datetime.timedelta(days=7 * 365)
    out = {}
    for key, aliases in CONCEPTS.items():
        candidates = []
        for prio, (tax, name) in enumerate(aliases):
            node = (taxonomies.get(tax) or {}).get(name)
            if not node:
                continue
            units = node.get("units") or {}
            # 优先 USD，其次 shares / USD/shares / pure 等任一
            unit = next((u for u in ("USD", "shares", "USD/shares")
                         if u in units), next(iter(units), None))
            if unit is None:
                continue
            entries = []
            for e in units[unit]:
                if e.get("form") not in FORMS:
                    continue
                end = _parse_date(e.get("end"))
                if end is None or end < cutoff or e.get("val") is None:
                    continue
                item = {"end": e["end"], "val": e["val"],
                        "form": e.get("form"), "filed": e.get("filed")}
                if e.get("start"):
                    item["start"] = e["start"]
                entries.append(item)
            if entries:
                latest_end = max(e["end"] for e in entries)
                candidates.append((prio, latest_end, tax, name, unit, entries))
        if not candidates:
            continue
        newest = max(c[1] for c in candidates)
        # 同期(45天内)按优先级选总口径；明显更新的别名优先(防年报口径盖住季报)
        fresh = [c for c in candidates
                 if (_parse_date(newest) - _parse_date(c[1])).days <= 45]
        prio, _, tax, name, unit, entries = min(fresh or candidates)
        # 去重: 同期保留最新申报（重述优先）
        dedup = {}
        for e in entries:
            k = (e.get("start"), e["end"]) if key in FLOW else (None, e["end"])
            old = dedup.get(k)
            if old is None or (e.get("filed") or "") >= (old.get("filed") or ""):
                dedup[k] = e
        series = sorted(dedup.values(), key=lambda e: (e["end"], e.get("start") or ""))
        out[key] = {"concept": f"{tax}:{name}", "unit": unit, "entries": series}
    return out


def fetch_symbol(symbol, cik):
    """抓取并缓存单只抽取结果；返回缓存 dict。"""
    now = datetime.datetime.now(BJ).isoformat(timespec="seconds")
    if cik is None:
        rec = {"symbol": symbol, "cik": None, "fetchedAt": now,
               "status": "missing", "reason": "no_cik", "concepts": {}}
    else:
        facts = fetch_json(FACTS_URL.format(cik=cik))
        if facts is None:
            rec = {"symbol": symbol, "cik": cik, "fetchedAt": now,
                   "status": "missing", "reason": "no_facts_404", "concepts": {}}
        else:
            concepts = extract_concepts(facts)
            if not concepts:
                rec = {"symbol": symbol, "cik": cik, "fetchedAt": now,
                       "status": "missing", "reason": "no_usable_concepts",
                       "concepts": {}}
            else:
                rec = {"symbol": symbol, "cik": cik, "fetchedAt": now,
                       "status": "ok", "reason": None, "concepts": concepts,
                       "entityName": facts.get("entityName")}
    atomic_write(EXTRACTED / f"{symbol}.json",
                 json.dumps(rec, ensure_ascii=False, separators=(",", ":")))
    return rec


def load_cached(symbol, max_age_days):
    f = EXTRACTED / f"{symbol}.json"
    if not f.exists():
        return None
    try:
        rec = json.loads(f.read_text())
        fetched = datetime.datetime.fromisoformat(rec["fetchedAt"])
        age = datetime.datetime.now(BJ) - fetched
        if age.days < max_age_days:
            return rec
    except Exception:
        return None
    return None


# ---------- 期间逻辑 ----------
def flow_entries(rec, key):
    """带 duration 的流量序列（仅标准期间长度）。"""
    out = []
    for e in ((rec.get("concepts") or {}).get(key) or {}).get("entries", []):
        start, end = _parse_date(e.get("start")), _parse_date(e.get("end"))
        if start is None or end is None:
            continue
        dur = (end - start).days
        if 60 <= dur <= 120 or 150 <= dur <= 210 or 240 <= dur <= 300 \
                or 330 <= dur <= 400:
            out.append({**e, "_start": start, "_end": end, "_dur": dur})
    return out


def instant_latest(rec, key):
    entries = ((rec.get("concepts") or {}).get(key) or {}).get("entries", [])
    entries = [e for e in entries if _parse_date(e.get("end"))]
    if not entries:
        return None
    return max(entries, key=lambda e: (e["end"], e.get("filed") or ""))["val"]


def latest_flow(entries):
    """最新一期: 先比 end，同 end 优先单季(~90天)>累计>财年。"""
    if not entries:
        return None
    latest_end = max(e["_end"] for e in entries)
    same = [e for e in entries if e["_end"] == latest_end]

    def pref(e):
        if 60 <= e["_dur"] <= 120:
            return 0
        if e["_dur"] < 330:
            return 1
        return 2
    return min(same, key=pref)


def prior_year_entry(entries, cur):
    """去年同期: duration 相近、end 约早 365 天。"""
    best = None
    for e in entries:
        gap = (cur["_end"] - e["_end"]).days
        if 320 <= gap <= 410 and abs(e["_dur"] - cur["_dur"]) <= 25:
            score = abs(gap - 365) + abs(e["_dur"] - cur["_dur"])
            if best is None or score < best[0]:
                best = (score, e)
    return best[1] if best else None


def ttm_value(entries):
    """TTM: 最新累计 + 上一财年 - 去年同期累计；不行则最新财年。"""
    if not entries:
        return None
    latest_end = max(e["_end"] for e in entries)
    same_end = [e for e in entries if e["_end"] == latest_end]
    annual = [e for e in same_end if e["_dur"] >= 330]
    if annual:
        return annual[0]["val"]
    ytd = max(same_end, key=lambda e: e["_dur"])  # 最长累计期
    prior_ytd = prior_year_entry(entries, ytd)
    annuals = [e for e in entries if e["_dur"] >= 330
               and e["_end"] < ytd["_start"]
               and (ytd["_start"] - e["_end"]).days <= 180]
    if prior_ytd and annuals:
        prev_annual = max(annuals, key=lambda e: e["_end"])
        return ytd["val"] + prev_annual["val"] - prior_ytd["val"]
    annuals_all = [e for e in entries if e["_dur"] >= 330]
    if annuals_all:
        return max(annuals_all, key=lambda e: e["_end"])["val"]
    return None


def yoy_pct(cur, prev):
    if cur is None or prev is None or prev <= 0:
        return None
    pct = (cur / prev - 1) * 100
    return round(pct, 1) if abs(pct) < 100 else round(pct)


def qoq_direction(entries, latest_end):
    quarters = [e for e in entries if 60 <= e["_dur"] <= 120]
    if not quarters:
        return None
    cur = max(quarters, key=lambda e: e["_end"])
    if (latest_end - cur["_end"]).days > 10:
        return None  # 最新是财年(10-K)，单季已过期，不报环比
    prevs = [e for e in quarters if 60 <= (cur["_end"] - e["_end"]).days <= 140]
    if not prevs:
        return None
    prev = max(prevs, key=lambda e: e["_end"])
    diff = cur["val"] - prev["val"]
    if prev["val"] and abs(diff) <= abs(prev["val"]) * 0.01:
        return 0
    return 1 if diff > 0 else -1 if diff < 0 else 0


# ---------- 评分 ----------
def lin(x, lo, hi):
    """x=lo→0, x=hi→100 线性截断（lo>hi 时反向）。"""
    if x is None:
        return None
    if hi == lo:
        return 50.0
    return max(0.0, min(100.0, (x - lo) / (hi - lo) * 100))


def profit_growth_score(cur, prev):
    """净利/营业利润同比评分（含扭亏/转亏规则）。"""
    if cur is None or prev is None:
        return None
    if prev > 0 and cur > 0:
        return lin(cur / prev - 1, -0.5, 0.5)
    if prev <= 0 < cur:
        return 85.0
    if cur <= 0 < prev:
        return 10.0
    return 35.0 if cur > prev else 10.0  # 双亏: 收窄/扩大


def weighted(parts):
    """parts=[(score|None, weight)]，缺项归一化；全缺返回 None。"""
    avail = [(s, w) for s, w in parts if s is not None]
    if not avail:
        return None
    return sum(s * w for s, w in avail) / sum(w for _, w in avail)


def div(a, b):
    return a / b if a is not None and b else None


def score_symbol(rec):
    """返回 dict 或 None（数据不足记缺失）。"""
    if rec.get("status") != "ok":
        return None
    flows = {k: flow_entries(rec, k) for k in FLOW}
    rev_cur = latest_flow(flows["revenue"])
    net_cur = latest_flow(flows["netIncome"])
    op_cur = latest_flow(flows["operatingIncome"])
    if rev_cur is None and net_cur is None:
        return None
    rev_prev = prior_year_entry(flows["revenue"], rev_cur) if rev_cur else None
    net_prev = prior_year_entry(flows["netIncome"], net_cur) if net_cur else None
    op_prev = prior_year_entry(flows["operatingIncome"], op_cur) if op_cur else None

    rev_ttm = ttm_value(flows["revenue"])
    net_ttm = ttm_value(flows["netIncome"])
    ocf_ttm = ttm_value(flows["operatingCashFlow"])
    assets = instant_latest(rec, "assets")
    liab = instant_latest(rec, "liabilities")
    equity = instant_latest(rec, "equity")
    if liab is None and assets is not None and equity is not None:
        liab = assets - equity
    if equity is None and assets is not None and liab is not None:
        equity = assets - liab
    cash = instant_latest(rec, "cash")
    ltd = instant_latest(rec, "longTermDebt")
    cur_ratio = div(instant_latest(rec, "assetsCurrent"),
                    instant_latest(rec, "liabilitiesCurrent"))

    leverage = div(liab, assets)
    cash_ratio = div(cash, liab)
    ocf_margin = div(ocf_ttm, rev_ttm) if rev_ttm and rev_ttm > 0 else None
    if ocf_margin is None and ocf_ttm is not None:
        ocf_margin = 0.10 if ocf_ttm > 0 else -0.05  # 无营收口径时只看符号
    net_margin = div(net_ttm, rev_ttm) if rev_ttm and rev_ttm > 0 else None
    rev_yoy = (rev_cur["val"] / rev_prev["val"] - 1
               if rev_cur and rev_prev and rev_prev["val"] > 0 else None)

    health = weighted([
        (lin(leverage, 0.9, 0.2), 30),
        (lin(cur_ratio, 0.8, 2.0), 25),
        (lin(cash_ratio, 0.0, 0.3), 15),
        (lin(ocf_margin, -0.10, 0.20), 20),
        (lin(div(ltd, equity) if equity and equity > 0 else None, 2.0, 0.0), 10),
    ])
    growth = weighted([
        (lin(rev_yoy, -0.20, 0.30), 45),
        (profit_growth_score(net_cur["val"] if net_cur else None,
                             net_prev["val"] if net_prev else None), 35),
        (profit_growth_score(op_cur["val"] if op_cur else None,
                             op_prev["val"] if op_prev else None), 20),
    ])
    risk = weighted([
        (lin(leverage, 0.2, 0.95), 25),
        (lin(net_margin, 0.10, -0.20), 25),
        (lin(ocf_margin, 0.20, -0.10), 20),
        (lin(rev_yoy, 0.20, -0.20), 20),
        (lin(cur_ratio, 2.0, 0.7), 10),
    ])
    roe = div(net_ttm, equity) if equity and equity > 0 else (
        0.0 if equity is not None and equity <= 0 and net_ttm is not None else None)
    composite = weighted([
        (lin(net_margin, -0.10, 0.25), 20),
        (lin(roe, -0.10, 0.30) if roe is not None else None, 15),
        (growth, 25),
        (health, 25),
        (100 - risk if risk is not None else None, 15),
    ])
    if composite is None or health is None and growth is None:
        return None

    anchor = max([e for e in (rev_cur, net_cur) if e], key=lambda e: e["_end"])
    if (datetime.date.today() - anchor["_end"]).days > 550:
        return None  # 财报过旧，不冒充当前基本面
    return {
        "composite": composite, "health": health, "growth": growth,
        "risk": risk,
        "revYoY": yoy_pct(rev_cur["val"] if rev_cur else None,
                          rev_prev["val"] if rev_prev else None),
        "netYoY": yoy_pct(net_cur["val"] if net_cur else None,
                          net_prev["val"] if net_prev else None),
        "periodEnd": anchor["end"], "form": anchor.get("form"),
        "revQoQDir": qoq_direction(flows["revenue"], anchor["_end"]),
        "netQoQDir": qoq_direction(flows["netIncome"], anchor["_end"]),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", help="逗号分隔，只抓这些（其余用缓存）")
    ap.add_argument("--force", action="store_true", help="忽略缓存重抓")
    ap.add_argument("--max-age-days", type=float, default=7)
    ap.add_argument("--publish", action="store_true", help="生成后发布数据批")
    args = ap.parse_args()

    universe = json.loads((BASE / "universe.json").read_text())
    symbols = [r[0] for r in universe["rows"]]
    etfs = {r[0] for r in universe["rows"] if "ETF" in str(r[3])}
    only = ({s.strip().upper() for s in args.symbols.split(",") if s.strip()}
            if args.symbols else None)

    mapping = load_ticker_map(force=args.force)
    records, to_fetch = {}, []
    for sym in symbols:
        if sym in etfs:  # ETF/信托无公司基本面，如实记缺失不评分
            rec = {"symbol": sym, "cik": lookup_cik(sym, mapping),
                   "fetchedAt": datetime.datetime.now(BJ).isoformat(timespec="seconds"),
                   "status": "missing", "reason": "etf_no_fundamentals",
                   "concepts": {}}
            atomic_write(EXTRACTED / f"{sym}.json",
                         json.dumps(rec, ensure_ascii=False, separators=(",", ":")))
            records[sym] = rec
            continue
        if only is not None and sym not in only:
            cached = load_cached(sym, max_age_days=10 ** 9)  # 有啥用啥
            if cached:
                records[sym] = cached
            continue
        cached = None if args.force else load_cached(sym, args.max_age_days)
        if cached:
            records[sym] = cached
        else:
            to_fetch.append(sym)
    log(f"pool={len(symbols)} cached={len(records)} to_fetch={len(to_fetch)}")

    done = [0]
    def work(sym):
        rec = fetch_symbol(sym, lookup_cik(sym, mapping))
        done[0] += 1
        if done[0] % 50 == 0 or done[0] == len(to_fetch):
            log(f"fetched {done[0]}/{len(to_fetch)}")
        return sym, rec

    if to_fetch:
        with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
            for sym, rec in ex.map(work, to_fetch):
                records[sym] = rec

    scored, missing = {}, {}
    for sym in symbols:
        rec = records.get(sym)
        if rec is None:
            missing[sym] = "not_fetched"
            continue
        result = score_symbol(rec)
        if result is None:
            missing[sym] = rec.get("reason") or "insufficient_data"
        else:
            scored[sym] = result

    composites = sorted(s["composite"] for s in scored.values())
    def percentile(v):
        below = sum(1 for c in composites if c < v)
        equal = sum(1 for c in composites if c == v)
        return round(100 * (below + 0.5 * equal) / len(composites)) if composites else None

    def rnd(v):
        return round(v) if v is not None else None

    rows = []
    for sym, s in sorted(scored.items(), key=lambda kv: -kv[1]["composite"]):
        rows.append([sym, rnd(s["composite"]), rnd(s["health"]),
                     rnd(s["growth"]), rnd(s["risk"]),
                     percentile(s["composite"]), s["revYoY"], s["netYoY"],
                     s["periodEnd"], s["form"], s["revQoQDir"], s["netQoQDir"]])
    for sym in sorted(missing):
        rows.append([sym, None, None, None, None, None, None, None,
                     None, None, None, None])

    from collections import Counter
    doc = {
        "meta": {
            "source": "SEC EDGAR",
            "generatedAtBeijing": datetime.datetime.now(BJ).isoformat(timespec="seconds"),
            "coverage": {"total": len(symbols), "ok": len(scored),
                         "missing": len(missing)},
            "missingByReason": dict(Counter(missing.values())),
            "scoring": SCORING_DOC,
            "attribution": "Data: U.S. Securities and Exchange Commission EDGAR "
                           "(public data). Scores are rule-based calculations, "
                           "not investment advice.",
        },
        "fields": ["symbol", "composite", "health", "growth", "risk",
                   "percentile", "revYoYpct", "netYoYpct", "periodEnd", "form",
                   "revQoQDir", "netQoQDir"],
        "rows": rows,
    }
    text = json.dumps(doc, ensure_ascii=False, separators=(",", ":"))
    atomic_write(OUT, text)
    gz = len(gzip.compress(text.encode()))
    log(f"done ok={len(scored)}/{len(symbols)} missing={len(missing)} "
        f"{dict(Counter(missing.values()))} file={len(text.encode())}B gzip={gz}B")
    sample = sorted(missing)[:20]
    log(f"missing sample: {sample}")
    for sym in ("NVDA", "AAPL"):
        row = next((r for r in rows if r[0] == sym), None)
        log(f"{sym}: {row}")
    if args.publish:
        import publish_lib
        publish_lib.publish_data()
    return 0


if __name__ == "__main__":
    sys.exit(main())
