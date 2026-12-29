#!/usr/bin/env python3
"""免费延迟版暗池 + GEX 自动更新（公开页面，低频）。

数据源（只用公开可访问页面，不登录、不绕付费墙/验证码）：
- 暗池：ChartExchange 公开 ticker 汇总页
  https://chartexchange.com/symbol/<exchange>-<ticker>/dark-pool/
  免费版为前一交易日/最近交易日汇总（场外/暗池量、占比、明盘量、30日平均占比）。
  暗池价位/大单明细在免费公开页不渲染（需付费），本脚本不抓 /xhr/ 等接口。
- GEX：QuantWheel 公开免费 GEX 页 https://quantwheel.com/tools/gex/<ticker>
  页面摘要含 Spot/Call墙/Put墙/Gamma拐点/净GEX/数据时间；免费延迟，非实时。
- FINRA ATS 官方周数据条款限制再分发/批量抓取，不做自动化抓取；
  页面保留既有 FINRA 周快照并标注日期。

频率：每只每天至多 3 次（北京时间 21:00 暗池+GEX、23:30 GEX、次日02:00 暗池+GEX），
请求间隔 2 秒；任一源返回 403/429 立即停止该源本轮剩余请求。
结果写入 darkpool_gex.json（失败保留旧数据与旧日期），并随
index.html + prices.json 一起发布到 Litehost 同一 URL。
"""
import argparse, datetime, html as htmlmod, json, pathlib, re, subprocess, sys, time
import urllib.error, urllib.request
from zoneinfo import ZoneInfo

BASE = pathlib.Path.home() / "workspace" / "stock-web"
LITEHOST = "/opt/hatch/bin/litehost-connector-cli"
PROJECT_ID = "94594e5e-77b3-4e0f-a15b-bfca3f5d0fa7"
SYMBOLS = ["NVDA", "AMD", "AVGO", "MU", "MRVL", "AAPL", "MSFT", "META", "NFLX", "AMZN",
           "GOOGL", "TSLA", "PLTR", "ARM", "SMCI", "COIN", "CRWD", "PANW", "ORCL", "QCOM"]
EXCHANGE = {s: "nasdaq" for s in SYMBOLS}
EXCHANGE["ORCL"] = "nyse"
from trading_calendar import HOLIDAYS, EARLY_CLOSE  # 规则生成，勿硬编码
ET, BJ = ZoneInfo("America/New_York"), ZoneInfo("Asia/Shanghai")
UA = "Mozilla/5.0 (compatible; personal-stock-page/1.0; low-frequency daily summary)"
INTERVAL_SEC = 2.0
OUT = BASE / "darkpool_gex.json"


def log(msg):
    line = f"{datetime.datetime.now(BJ).isoformat(timespec='seconds')} [darkpool_gex] {msg}"
    print(line, flush=True)
    with open(BASE / "update.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=25) as r:
        return r.read().decode("utf-8", "replace")


def page_text(html):
    return htmlmod.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)))


def parse_darkpool(sym, html):
    """ChartExchange 公开汇总：标题日期 + 场外量/占比/明盘量/30日平均占比。"""
    title = re.search(r"<title>([^<]*)</title>", html)
    date_m = re.search(r"\(([A-Z][a-z]{2} \d{1,2})\)", title.group(1)) if title else None
    text = page_text(html)
    m = re.search(
        r"Off Exchange & Dark Pool volume is ([\d,]+)\s*,\s*which is ([\d.]+)\s*% of today.s total volume\.\s*"
        r"Today.s Lit volume is ([\d,]+) \(\s*([\d.]+)\s*%\)\.\s*"
        r"Over the past 30 days, the average Off Exchange & Dark Pool volume has been ([\d.]+)\s*%", text)
    if not m:
        raise ValueError("summary pattern not found")
    return {
        "source": "ChartExchange 公开汇总（免费延迟）",
        "dataDateLabel": date_m.group(1) if date_m else None,
        "offExchangeVolume": int(m.group(1).replace(",", "")),
        "offExchangePct": float(m.group(2)),
        "litVolume": int(m.group(3).replace(",", "")),
        "litPct": float(m.group(4)),
        "avg30dOffExchangePct": float(m.group(5)),
        "note": "免费版为前一交易日/最近交易日汇总，非实时；暗池价位/大单明细需付费，未抓取",
    }


def parse_gex(sym, html):
    """QuantWheel 公开免费 GEX 页摘要。"""
    text = page_text(html)
    m = re.search(
        r"key levels Spot \$([\d,.]+) Call wall \$([\d,.]+) Put wall \$([\d,.]+) "
        r"Gamma flip \$([\d,.]+) Net GEX \$?(-?[\d,.]+[KMB]?) (positive|negative) "
        r"Data as of ([A-Z][a-z]{2} \d{1,2}, \d{4}, [\d:]+ [AP]M E[SD]T)", text)
    if not m:
        raise ValueError("key levels pattern not found")
    return {
        "source": "QuantWheel 公开免费GEX页（免费延迟）",
        "spot": float(m.group(1).replace(",", "")),
        "callWall": float(m.group(2).replace(",", "")),
        "putWall": float(m.group(3).replace(",", "")),
        "gammaFlip": float(m.group(4).replace(",", "")),
        "netGexLabel": "$" + m.group(5),
        "gammaSign": m.group(6),
        "dataTimeLabel": m.group(7),
        "note": "免费公开页摘要，模型估算，非实时；指定到期日/实时GEX需付费",
    }


def run_source(name, url_fn, parse_fn, store, key):
    """逐只低频抓取；403/429 停该源。返回 (成功数, 失败数, 是否被限流停止)。"""
    ok = fail = 0
    stopped = False
    for i, sym in enumerate(SYMBOLS):
        if i:
            time.sleep(INTERVAL_SEC)
        try:
            data = parse_fn(sym, fetch(url_fn(sym)))
            data["fetchedAtBeijing"] = datetime.datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S")
            store.setdefault(sym, {})[key] = data
            ok += 1
        except urllib.error.HTTPError as e:
            fail += 1
            log(f"{name} {sym} HTTP {e.code}")
            if e.code in (403, 429):
                log(f"{name} HTTP {e.code}: stop this source for this round, keep old data")
                stopped = True
                fail += len(SYMBOLS) - i - 1
                break
        except Exception as e:
            fail += 1
            log(f"{name} {sym} failed: {type(e).__name__} {str(e)[:160]}")
    log(f"{name} done ok={ok} fail={fail} stopped={stopped}")
    return ok, fail, stopped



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
    ap.add_argument("--force", action="store_true", help="run even on holiday/weekend (test)")
    ap.add_argument("--no-publish", action="store_true")
    ap.add_argument("--mode", choices=["auto", "both", "darkpool", "gex"], default="auto",
                    help="auto: 按北京时间槽位决定（21时/02时两者，23时仅GEX）")
    a = ap.parse_args()

    now_et = datetime.datetime.now(ET)
    if not a.force and (now_et.weekday() >= 5 or now_et.date().isoformat() in HOLIDAYS):
        log(f"US market holiday/weekend (ET {now_et:%Y-%m-%d %H:%M}), skip")
        return 0

    mode = a.mode
    if mode == "auto":
        mode = "gex" if datetime.datetime.now(BJ).hour == 23 else "both"

    payload = {}
    if OUT.exists():
        try:
            payload = json.loads(OUT.read_text(encoding="utf-8"))
        except Exception:
            payload = {}
    store = payload.get("symbols") or {}
    summary = payload.get("summary") or {}

    if mode in ("both", "darkpool"):
        ok, fail, stopped = run_source(
            "ChartExchange",
            lambda s: f"https://chartexchange.com/symbol/{EXCHANGE[s]}-{s.lower()}/dark-pool/",
            parse_darkpool, store, "darkpool")
        summary["darkpool"] = {"ok": ok, "fail": fail, "stoppedByLimit": stopped,
                               "updatedAtBeijing": datetime.datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S")}
    if mode in ("both", "gex"):
        ok, fail, stopped = run_source(
            "QuantWheel",
            lambda s: f"https://quantwheel.com/tools/gex/{s.lower()}",
            parse_gex, store, "gex")
        summary["gex"] = {"ok": ok, "fail": fail, "stoppedByLimit": stopped,
                          "updatedAtBeijing": datetime.datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S")}

    payload = {
        "note": "免费延迟数据，非实时：暗池为ChartExchange公开汇总（前一交易日/最近交易日），"
                "GEX为QuantWheel公开免费页摘要；抓取失败保留旧数据与旧日期",
        "scheduleBeijing": "交易日 21:00 暗池+GEX、23:30 GEX、次日02:00 暗池+GEX；休市跳过",
        "summary": summary,
        "symbols": store,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"wrote {OUT.name}: darkpool={summary.get('darkpool')} gex={summary.get('gex')}")
    if not a.no_publish:
        log("published: " + publish().replace("\n", " ")[:400])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
