#!/usr/bin/env python3
"""Alpha Vantage 免费基本面补充（核心20只轮换，严格限额）。

免费层 25次/天：helper 自限 24/天 + ≥13秒间隔 + 长缓存。
本脚本每轮最多抓 4 只最旧的核心股 INCOME_STATEMENT（季度），
提取最新季营收/毛利/营业利润/净利润及同比，写 fundamentals.json
（数据项目发布，前端懒加载小文件）。OVERVIEW 等 Premium 函数不用。
日线补充已验证：TIME_SERIES_DAILY compact 免费（NVDA 实测 ok），
仅作校验源，不高频抓 550 只。
"""
import datetime, json, pathlib, subprocess, sys
from zoneinfo import ZoneInfo

BASE = pathlib.Path(__file__).resolve().parent
HELPER = pathlib.Path.home() / "workspace/custom-connectors/custom.alphavantage/bin/alphavantage.py"
CACHE = BASE / "fundamentals_cache.json"
OUT = BASE / "fundamentals.json"
BJ = ZoneInfo("Asia/Shanghai")
CORE = ["NVDA","AMD","AVGO","MU","MRVL","AAPL","MSFT","META","NFLX","AMZN",
        "GOOGL","TSLA","PLTR","ARM","SMCI","COIN","CRWD","PANW","ORCL","QCOM"]
PER_RUN = 4

def log(m):
    line = f"{datetime.datetime.now(BJ).isoformat(timespec='seconds')} [fundamentals] {m}"
    print(line, flush=True)
    with open(BASE / "update.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")

def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None

def extract(data):
    q = (data or {}).get("quarterlyReports") or []
    if not q:
        return None
    cur = q[0]
    prev = q[4] if len(q) > 4 else None
    def yoy(key):
        a, b = num(cur.get(key)), num(prev.get(key)) if prev else None
        return round((a / b - 1) * 100, 1) if a is not None and b else None
    rev = num(cur.get("totalRevenue"))
    gp = num(cur.get("grossProfit"))
    return {
        "fiscalDate": cur.get("fiscalDateEnding"),
        "revenue": rev, "revenueYoY": yoy("totalRevenue"),
        "grossMarginPct": round(gp / rev * 100, 1) if gp is not None and rev else None,
        "operatingIncome": num(cur.get("operatingIncome")),
        "netIncome": num(cur.get("netIncome")), "netYoY": yoy("netIncome"),
    }

def main():
    publish = "--publish" in sys.argv
    cache = {}
    if CACHE.exists():
        try:
            cache = json.loads(CACHE.read_text())
        except Exception:
            cache = {}
    # 最旧优先轮换（无缓存最先）
    order = sorted(CORE, key=lambda s: (cache.get(s) or {}).get("fetchedAt", ""))
    fetched = 0
    for sym in order:
        if fetched >= PER_RUN:
            break
        r = subprocess.run([sys.executable, str(HELPER), "fetch",
                            "INCOME_STATEMENT", sym],
                           capture_output=True, text=True, timeout=180)
        try:
            out = json.loads(r.stdout)
        except Exception:
            log(f"{sym} helper parse fail: {r.stdout[:120]} {r.stderr[:120]}")
            break
        if out.get("status") != "ok":
            log(f"{sym} status={out.get('status')} stop round (no retry)")
            break
        ext = extract(out.get("data"))
        if ext:
            cache[sym] = {**ext, "fetchedAt": datetime.datetime.now(BJ).isoformat(timespec="seconds"),
                          "source": "Alpha Vantage INCOME_STATEMENT（免费）"}
            fetched += 1
            log(f"{sym} ok fiscal={ext['fiscalDate']} revYoY={ext['revenueYoY']}")
        else:
            log(f"{sym} no quarterly data")
            break
    CACHE.write_text(json.dumps(cache, ensure_ascii=False, indent=1))
    doc = {"meta": {"generatedAt": datetime.datetime.now(BJ).isoformat(timespec="seconds"),
                    "source": "Alpha Vantage免费层 INCOME_STATEMENT（25次/天限额，核心20只轮换更新）",
                    "delay": "季度财报数据，非行情",
                    "coverage": f"{len(cache)}/20"},
           "symbols": cache}
    OUT.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")))
    log(f"fundamentals.json coverage={len(cache)}/20 fetchedThisRun={fetched}")
    if publish:
        sys.path.insert(0, str(BASE))
        import publish_lib
        print(publish_lib.publish_data())

if __name__ == "__main__":
    main()
