#!/usr/bin/env python3
"""机构（银行）12个月目标价参考数据更新，低频。

数据源现状（2026-12-25 实测）：
- Finnhub stock/price-target 与 stock/upgrade-downgrade：免费版 403 无权限，
  每轮只试 1 次记录状态，403 即停，不重试轰炸。升级付费后此脚本可改走 API。
- Finnhub stock/recommendation：免费版可用，抓 20 只最新一期评级分布
  （StrongBuy/Buy/Hold/Sell/StrongSell 计数），作机构共识参考。
- 各银行目标价明细：无免费结构化 API（StockAnalysis/TipRanks/Benzinga
  服务端抓取 403、Yahoo quoteSummary 401、Nasdaq 超时，均已停用不绕过），
  采用人工核查种子 analyst_seed.json：每条含机构/目标价/评级/发布日期/
  来源链接，查不到的机构留空，绝不编造。种子需定期人工核查更新；
  脚本计算数据年龄，页面按新鲜度自动降权，过期会在页面标注。

输出 analyst_targets.json：每只股票的银行目标价列表、中位数/均值/最高/
最低、机构数、数据日期范围、Finnhub 评级分布；随其他文件一起发布
Litehost 同一 URL。混合计算在页面 JS 完成（12个月目标按期限折算+收缩，
与回测校准模型期望价按权重混合，权重随机构数/新鲜度自动调整）。
"""
import argparse, datetime, json, pathlib, statistics, subprocess, sys, time
import urllib.error, urllib.parse, urllib.request
from zoneinfo import ZoneInfo

sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import add_surrogate_to_request, read_json_response

BASE = pathlib.Path.home() / "workspace" / "stock-web"
LITEHOST = "/opt/hatch/bin/litehost-connector-cli"
PROJECT_ID = "94594e5e-77b3-4e0f-a15b-bfca3f5d0fa7"
SYMBOLS = ["NVDA", "AMD", "AVGO", "MU", "MRVL", "AAPL", "MSFT", "META", "NFLX", "AMZN",
           "GOOGL", "TSLA", "PLTR", "ARM", "SMCI", "COIN", "CRWD", "PANW", "ORCL", "QCOM"]
from trading_calendar import HOLIDAYS, EARLY_CLOSE  # 规则生成，勿硬编码
ET, BJ = ZoneInfo("America/New_York"), ZoneInfo("Asia/Shanghai")
OUT = BASE / "analyst_targets.json"
SEED = BASE / "analyst_seed.json"


def log(msg):
    line = f"{datetime.datetime.now(BJ).isoformat(timespec='seconds')} [analyst] {msg}"
    print(line, flush=True)
    with open(BASE / "update.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused, verify the endpoint")


def finnhub(path):
    url = "https://finnhub.io/api/v1/" + path
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    add_surrogate_to_request(req, "custom.finnhub", allowed_hosts=["finnhub.io"])
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as resp:
        return read_json_response(resp)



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
    ap.add_argument("--force", action="store_true", help="run even on holiday/weekend")
    ap.add_argument("--no-publish", action="store_true")
    a = ap.parse_args()

    now_et = datetime.datetime.now(ET)
    if not a.force and (now_et.weekday() >= 5 or now_et.date().isoformat() in HOLIDAYS):
        log(f"US weekend/holiday (ET {now_et:%Y-%m-%d}), skip")
        return 0

    seed = json.loads(SEED.read_text(encoding="utf-8")) if SEED.exists() else {}

    # Finnhub price-target 权限探测：只试1次，403 记录后停（免费版无权限）
    pt_status = "unknown"
    try:
        finnhub("stock/price-target?symbol=NVDA")
        pt_status = "available"
    except urllib.error.HTTPError as e:
        pt_status = f"http_{e.code}"
        log(f"finnhub price-target HTTP {e.code} (free plan no access), keep curated seed")
        if e.code == 429:
            log("429 rate limit, abort round")
            return 0
    except Exception as e:
        pt_status = f"error_{type(e).__name__}"
        log(f"finnhub price-target probe failed {type(e).__name__}: {str(e)[:200]}")

    # Finnhub recommendation 评级分布（免费可用），逐只低频
    recs = {}
    for sym in SYMBOLS:
        try:
            data = finnhub("stock/recommendation?symbol=" + urllib.parse.quote(sym))
            if isinstance(data, list) and data:
                r = data[0]
                recs[sym] = {"period": r.get("period"), "strongBuy": r.get("strongBuy"),
                             "buy": r.get("buy"), "hold": r.get("hold"),
                             "sell": r.get("sell"), "strongSell": r.get("strongSell")}
        except urllib.error.HTTPError as e:
            log(f"recommendation {sym} HTTP {e.code}, stop recommendation fetch")
            break
        except Exception as e:
            log(f"recommendation {sym} failed {type(e).__name__}: {str(e)[:200]}")
        time.sleep(0.3)

    today = datetime.datetime.now(BJ).date()
    symbols = {}
    for sym in SYMBOLS:
        rows = [r for r in seed.get(sym, []) if r.get("target")]
        rows.sort(key=lambda r: -r["target"])
        entry = {"targets": rows, "recommendation": recs.get(sym)}
        if rows:
            ts = [float(r["target"]) for r in rows]
            dates = sorted(r["date"] for r in rows if r.get("date"))
            ages = []
            for r in rows:
                try:
                    ages.append((today - datetime.date.fromisoformat(r["date"][:10])).days)
                except Exception:
                    pass
            entry.update({
                "count": len(rows), "median": statistics.median(ts),
                "mean": round(statistics.mean(ts), 2),
                "high": max(ts), "low": min(ts),
                "dateFrom": dates[0] if dates else None,
                "dateTo": dates[-1] if dates else None,
                "medianAgeDays": int(statistics.median(ages)) if ages else None,
            })
        else:
            entry.update({"count": 0, "median": None, "mean": None, "high": None,
                          "low": None, "dateFrom": None, "dateTo": None,
                          "medianAgeDays": None})
        symbols[sym] = entry

    covered = [s for s in SYMBOLS if symbols[s]["count"]]
    payload = {
        "generatedAtBeijing": datetime.datetime.now(BJ).strftime("%Y-%m-%d %H:%M"),
        "horizon": "12个月机构目标价（折算参考，非保证）",
        "finnhubPriceTargetStatus": pt_status,
        "note": ("各银行目标价为公开报道人工核查种子（每条含日期与来源链接），"
                 "Finnhub 免费版无 price-target 权限；评级分布为 Finnhub 免费接口。"
                 "查不到的机构留空。页面按机构数与数据新鲜度自动定权重，"
                 "12个月隐含涨幅按期限折算并收缩后与校准模型混合。"),
        "coveredSymbols": covered,
        "symbols": symbols,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    total = sum(symbols[s]["count"] for s in SYMBOLS)
    log(f"wrote analyst_targets.json covered={len(covered)}/20 targets={total} "
        f"recs={len(recs)} pt={pt_status}")
    if not a.no_publish:
        publish()
        log("published to Litehost (same URL)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
