#!/usr/bin/env python3
"""Finnhub免费层基本资料+公司新闻（核心20只，2026-12-27实测）。

免费权限实测：quote/profile2/company-news/stock/metric 200可用；
stock/candle（1m/5m/日线）403付费，不调用、不伪造，K线继续Yahoo延迟源。
限额60次/分：本脚本每轮最多40次（20 profile+20 news），间隔1.1秒；
profile缓存7天，新闻每轮刷新。失败保留旧缓存并标错误状态。
Key只在Secure Vault经连接器注入，不进文件/前端。发布到数据项目。
"""
import datetime, json, pathlib, sys, time, urllib.error, urllib.parse, urllib.request
from zoneinfo import ZoneInfo
sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import add_surrogate_to_request, read_json_response

BASE = pathlib.Path.home() / "workspace" / "stock-web"
OUT = BASE / "finnhub_extra.json"
BJ = ZoneInfo("Asia/Shanghai")
CORE = ["NVDA","AMD","AVGO","MU","MRVL","AAPL","MSFT","META","NFLX","AMZN",
        "GOOGL","TSLA","PLTR","ARM","SMCI","COIN","CRWD","PANW","ORCL","QCOM"]

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):
        raise RuntimeError("redirect refused")

def get(path):
    req = urllib.request.Request("https://finnhub.io/api/v1/" + path,
                                 headers={"Accept": "application/json"})
    add_surrogate_to_request(req, "custom.finnhub", allowed_hosts=["finnhub.io"])
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as r:
        return read_json_response(r)

def main():
    old = {}
    if OUT.exists():
        try: old = json.loads(OUT.read_text(encoding="utf-8")).get("symbols", {})
        except Exception: old = {}
    now = datetime.datetime.now(BJ)
    frm = (now - datetime.timedelta(days=7)).strftime("%Y-%m-%d")
    to = now.strftime("%Y-%m-%d")
    symbols, errors, calls = {}, [], 0
    for sym in CORE:
        prev = old.get(sym, {})
        entry = {"profile": prev.get("profile"), "profileAt": prev.get("profileAt"),
                 "news": prev.get("news") or [], "newsAt": prev.get("newsAt")}
        # profile 缓存7天
        fresh = False
        if entry["profileAt"]:
            try:
                fresh = (now - datetime.datetime.fromisoformat(entry["profileAt"])).days < 7
            except Exception: fresh = False
        if not fresh:
            try:
                p = get(f"stock/profile2?symbol={sym}"); calls += 1; time.sleep(1.1)
                if p and p.get("name"):
                    entry["profile"] = {
                        "name": p.get("name"), "industry": p.get("finnhubIndustry"),
                        "exchange": p.get("exchange"), "ipo": p.get("ipo"),
                        "mktCapM": round(p["marketCapitalization"]) if p.get("marketCapitalization") else None,
                        "sharesM": p.get("shareOutstanding"), "web": p.get("weburl"),
                        "country": p.get("country"), "currency": p.get("currency")}
                    entry["profileAt"] = now.isoformat(timespec="minutes")
            except Exception as e:
                errors.append(f"{sym} profile {type(e).__name__}")
        try:
            items = get(f"company-news?symbol={sym}&from={frm}&to={to}")
            calls += 1; time.sleep(1.1)
            if isinstance(items, list):
                seen, news = set(), []
                for it in sorted(items, key=lambda x: x.get("datetime", 0), reverse=True):
                    h = (it.get("headline") or "").strip()
                    if not h or h in seen: continue
                    seen.add(h)
                    ts = it.get("datetime")
                    at = datetime.datetime.fromtimestamp(ts, BJ).strftime("%m-%d %H:%M") if ts else ""
                    news.append([h[:110], it.get("source") or "", at])
                    if len(news) >= 3: break
                if news:
                    entry["news"] = news
                    entry["newsAt"] = now.isoformat(timespec="minutes")
        except Exception as e:
            errors.append(f"{sym} news {type(e).__name__}")
        symbols[sym] = entry
    out = {"generatedAtBeijing": now.strftime("%Y-%m-%d %H:%M"),
           "source": "Finnhub免费层 profile2/company-news（个人用途授权，公开商用展示需企业授权）",
           "candleNote": "Finnhub免费层stock/candle为付费接口（实测403），1m/5m/日线未接入该源；站内K线与指标来自Yahoo免费延迟源",
           "callsThisRun": calls, "errors": errors, "symbols": symbols}
    OUT.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    cov_p = sum(1 for v in symbols.values() if v["profile"])
    cov_n = sum(1 for v in symbols.values() if v["news"])
    print(f"finnhub_extra profile {cov_p}/20 news {cov_n}/20 calls={calls} errors={errors}")
    sys.path.insert(0, str(BASE))
    import publish_lib
    publish_lib.publish_data()

if __name__ == "__main__":
    main()
