#!/usr/bin/env python3
"""公开版免费公开数据库接入（零费用，逐源核授权后才上）。

已上（官方确认可公开/署名）：
- SEC EDGAR submissions：核心20只 8-K 重大事件 / Form 4 内部人申报 /
  SC 13D/G 大股东申报（政府申报 free to access and reuse，UA 声明，<=8次/秒）。
  13F 为机构管理人申报、无按发行人反查的免费官方接口，不编造，改用 SC13D/G。
- 美国财政部 Daily Treasury Par Yield Curve Rates（公开领域，署名 Treasury）。
- BLS 公开 API 无 key（CPI/核心CPI/失业率/非农，署名 BLS）。
- CFTC COT Socrata 公开 API（署名 CFTC）。
- GDELT DOC API 聚合量/语气（引用 GDELT，不复制标题正文；限速 1次/5秒，
  429 时保留旧缓存并标状态）。
未上（条件未满足，如实标状态）：
- FINRA Query API：需免费 Public Credential 注册（OAuth），未注册不上；
  CNMS 文件直下再分发未确认，不用。
- BEA：需免费 API key 注册，未注册不上（GDP/PCE 暂缺，不编造）。

输出 public_data.json（主站批，懒加载折叠模块）。--publish 发布主站批。
"""
import argparse, datetime, json, pathlib, re, sys, time, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

BASE = pathlib.Path.home() / "workspace" / "stock-web"
OUT = BASE / "public_data.json"
BJ = ZoneInfo("Asia/Shanghai")
UA = {"User-Agent": "us-tech-stocks research contact@example.com",
      "Accept-Encoding": "gzip"}
CORE = ["NVDA", "AMD", "AVGO", "MU", "MRVL", "AAPL", "MSFT", "META",
        "NFLX", "AMZN", "GOOGL", "TSLA", "PLTR", "ARM", "SMCI", "COIN",
        "CRWD", "PANW", "ORCL", "QCOM"]
NAMES = {"NVDA": "NVIDIA", "AMD": "AMD", "AVGO": "Broadcom", "MU": "Micron",
         "MRVL": "Marvell", "AAPL": "Apple", "MSFT": "Microsoft",
         "META": "Meta Platforms", "NFLX": "Netflix", "AMZN": "Amazon",
         "GOOGL": "Alphabet Google", "TSLA": "Tesla", "PLTR": "Palantir",
         "ARM": "Arm Holdings", "SMCI": "Super Micro", "COIN": "Coinbase",
         "CRWD": "CrowdStrike", "PANW": "Palo Alto Networks",
         "ORCL": "Oracle", "QCOM": "Qualcomm"}


def log(m):
    print(f"{datetime.datetime.now(BJ).isoformat(timespec='seconds')} "
          f"[public-data] {m}", flush=True)


def fetch(url, timeout=25, data=None, headers=None):
    h = dict(UA)
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            import gzip
            body = gzip.decompress(body)
        return body


def fetch_json(url, **kw):
    return json.loads(fetch(url, **kw).decode("utf-8", "replace"))


# ---------- SEC EDGAR ----------
def edgar_events():
    tickers = json.loads((BASE / "edgar_cache" / "company_tickers.json")
                         .read_text(encoding="utf-8"))
    cik = {r["ticker"].upper(): int(r["cik_str"]) for r in tickers.values()}
    out, today = {}, datetime.date.today()
    for sym in CORE:
        c = cik.get(sym)
        if not c:
            out[sym] = {"status": "no_cik"}
            continue
        try:
            d = fetch_json(f"https://data.sec.gov/submissions/CIK{c:010d}.json")
            rec = d["filings"]["recent"]
            ev8k, sc13, f4dates = [], [], []
            for form, date, items in zip(rec["form"], rec["filingDate"],
                                         rec.get("items") or [""] * len(rec["form"])):
                if form == "8-K" and len(ev8k) < 3:
                    ev8k.append([date, items])
                elif form in ("SC 13D", "SC 13G", "SC 13D/A", "SC 13G/A") \
                        and len(sc13) < 2:
                    sc13.append([date, form])
                elif form == "4":
                    f4dates.append(date)
            cutoff = (today - datetime.timedelta(days=90)).isoformat()
            out[sym] = {"events8k": ev8k, "sc13": sc13,
                        "form4Count90d": sum(1 for x in f4dates if x >= cutoff),
                        "form4Latest": f4dates[0] if f4dates else None}
        except Exception as e:
            out[sym] = {"status": f"error:{type(e).__name__}"}
            log(f"edgar {sym} FAIL {e}")
        time.sleep(0.15)
    ok = sum(1 for v in out.values() if "events8k" in v)
    log(f"edgar events ok {ok}/{len(CORE)}")
    return out


# ---------- Treasury ----------
def treasury():
    xml = fetch("https://home.treasury.gov/sites/default/files/"
                "interest-rates/yield.xml").decode("utf-8", "replace")
    root = ET.fromstring(xml)
    rows = []
    for g in root.iter("G_NEW_DATE"):
        date = g.findtext("BID_CURVE_DATE")
        cat = g.find("LIST_G_BC_CAT/G_BC_CAT")
        if cat is None:
            continue
        vals = {}
        for tag, label in [("BC_3MONTH", "3M"), ("BC_2YEAR", "2Y"),
                           ("BC_5YEAR", "5Y"), ("BC_10YEAR", "10Y"),
                           ("BC_30YEAR", "30Y")]:
            t = cat.findtext(tag)
            if t:
                try:
                    vals[label] = float(t)
                except ValueError:
                    pass
        if vals:
            rows.append((date, vals))
    if not rows:
        raise ValueError("treasury empty")
    date, curve = rows[-1]
    prev = rows[-2][1] if len(rows) > 1 else {}
    chg = {k: round(curve[k] - prev[k], 3) for k in curve if k in prev}
    spread = round(curve["10Y"] - curve["2Y"], 3) \
        if "10Y" in curve and "2Y" in curve else None
    log(f"treasury {date} {curve}")
    return {"date": date, "curve": curve, "change": chg, "spread10y2y": spread}


# ---------- BLS ----------
def bls():
    series = {"cpi": "CUUR0000SA0", "coreCpi": "CUUR0000SA0L1E",
              "unemployment": "LNS14000000", "payroll": "CES0000000001"}
    year = datetime.date.today().year
    payload = json.dumps({"seriesid": list(series.values()),
                          "startyear": str(year - 2),
                          "endyear": str(year)}).encode()
    d = fetch_json("https://api.bls.gov/publicAPI/v2/timeseries/data/",
                   data=payload, headers={"Content-Type": "application/json"})
    by_id = {s["seriesID"]: s["data"] for s in d["Results"]["series"]}
    out = {}
    for key, sid in series.items():
        data = [x for x in by_id.get(sid, []) if x["period"].startswith("M")
                and x["period"] != "M13"]
        if not data:
            out[key] = {"status": "empty"}
            continue
        latest = data[0]
        rec = {"period": f"{latest['year']}-{latest['period'][1:]}",
               "value": float(latest["value"])}
        if key in ("cpi", "coreCpi") and len(data) > 12:
            rec["yoyPct"] = round((rec["value"] / float(data[12]["value"])
                                   - 1) * 100, 2)
        if key == "payroll" and len(data) > 1:
            rec["changeK"] = round(rec["value"] - float(data[1]["value"]), 1)
        out[key] = rec
    log(f"bls {out}")
    return out


# ---------- CFTC COT ----------
def cot():
    markets = [("E-MINI S&P 500", "标普500期货"), ("NASDAQ-100", "纳指100期货"),
               ("GOLD", "黄金"), ("CRUDE OIL", "原油"), ("BITCOIN", "比特币")]
    out = []
    for pat, label in markets:
        q = urllib.parse.urlencode({
            "$where": f"upper(contract_market_name) like '%{pat}%'",
            "$order": "report_date_as_yyyy_mm_dd DESC", "$limit": "16"})
        try:
            rows = fetch_json(
                f"https://publicreporting.cftc.gov/resource/6dca-aqww.json?{q}")
        except Exception as e:
            log(f"cot {pat} FAIL {e}")
            continue
        # 同一报告日取成交量最大合约（主力）
        by_date = {}
        for r in rows:
            dt = r["report_date_as_yyyy_mm_dd"][:10]
            oi = float(r.get("open_interest_all") or 0)
            if dt not in by_date or oi > by_date[dt][0]:
                by_date[dt] = (oi, r)
        dates = sorted(by_date, reverse=True)
        if not dates:
            continue
        r = by_date[dates[0]][1]
        def net(row):
            return (int(float(row.get("noncomm_positions_long_all") or 0))
                    - int(float(row.get("noncomm_positions_short_all") or 0)))
        rec = {"market": label, "date": dates[0],
               "netNoncommercial": net(r),
               "openInterest": int(float(r.get("open_interest_all") or 0))}
        if len(dates) > 1:
            rec["netChange"] = rec["netNoncommercial"] - net(by_date[dates[1]][1])
        out.append(rec)
    log(f"cot {out}")
    return out


# ---------- GDELT ----------
def gdelt(old):
    out = dict(old or {})
    ok = 0
    fails = 0
    for sym in CORE:
        q = urllib.parse.quote(f'"{NAMES[sym]}"')
        try:
            vol = fetch_json("https://api.gdeltproject.org/api/v2/doc/doc?"
                             f"query={q}&mode=timelinevol&timespan=7d&format=json",
                             timeout=20)
            pts = vol["timeline"][0]["data"]
            total = round(sum(p["value"] for p in pts), 4)
            time.sleep(5.5)
            tone = fetch_json("https://api.gdeltproject.org/api/v2/doc/doc?"
                              f"query={q}&mode=timelinetone&timespan=7d&format=json",
                              timeout=20)
            tpts = tone["timeline"][0]["data"]
            avg_tone = round(sum(p["value"] for p in tpts) / len(tpts), 2) \
                if tpts else None
            out[sym] = {"vol7d": total, "tone7d": avg_tone,
                        "asOf": datetime.date.today().isoformat()}
            ok += 1
        except Exception as e:
            fails += 1
            log(f"gdelt {sym} FAIL {e} (keep cache)")
            if ok == 0 and fails >= 3:
                log("gdelt unreachable, abort rest, keep cache")
                break
            if sym not in out:
                out[sym] = {"status": "rate_limited_or_error"}
        time.sleep(5.5)
    log(f"gdelt ok {ok}/{len(CORE)}")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--publish", action="store_true")
    ap.add_argument("--skip-gdelt", action="store_true")
    args = ap.parse_args()
    old = {}
    if OUT.exists():
        try:
            old = json.loads(OUT.read_text(encoding="utf-8"))
        except Exception:
            old = {}
    result = {
        "meta": {
            "generatedAtBeijing": datetime.datetime.now(BJ)
                .isoformat(timespec="seconds"),
            "sources": [
                {"name": "SEC EDGAR", "status": "ok",
                 "license": "政府申报 free to access and reuse",
                 "attribution": "Source: U.S. SEC EDGAR"},
                {"name": "U.S. Treasury", "status": "ok",
                 "license": "公开领域",
                 "attribution": "Source: U.S. Department of the Treasury"},
                {"name": "BLS", "status": "ok", "license": "公开数据",
                 "attribution": "Source: U.S. Bureau of Labor Statistics"},
                {"name": "CFTC COT", "status": "ok", "license": "公开数据",
                 "attribution": "Source: CFTC Commitments of Traders"},
                {"name": "GDELT", "status": "ok",
                 "license": "聚合数据可公开引用，不复制标题正文",
                 "attribution": "Source: The GDELT Project"},
                {"name": "FINRA Query API", "status": "needs_credential",
                 "license": "非商业+署名，需免费Public Credential注册",
                 "attribution": "FINRA"},
                {"name": "BEA", "status": "needs_key",
                 "license": "需免费API key注册",
                 "attribution": "U.S. Bureau of Economic Analysis"},
            ],
            "note13f": "13F为机构管理人申报，无按发行人反查免费官方接口；"
                       "改展示SC 13D/G大股东申报，不编造13F摘要。",
        },
    }
    for key, fn in [("edgar", edgar_events), ("treasury", treasury),
                    ("bls", bls), ("cot", cot)]:
        try:
            result[key] = fn()
        except Exception as e:
            log(f"{key} FAIL {e} keep old")
            result[key] = old.get(key, {"status": f"error:{type(e).__name__}"})
    result["gdelt"] = old.get("gdelt", {}) if args.skip_gdelt \
        else gdelt(old.get("gdelt"))
    OUT.write_text(json.dumps(result, ensure_ascii=False,
                              separators=(",", ":")), encoding="utf-8")
    log(f"wrote {OUT} {OUT.stat().st_size} bytes")
    if args.publish:
        sys.path.insert(0, str(BASE))
        import publish_lib
        publish_lib.publish_main()


if __name__ == "__main__":
    main()
