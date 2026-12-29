#!/usr/bin/env python3
"""公开合规模式过滤层（2026-12-27 用户选择方案2：继续公开，下线原始行情只留评分）。

背景：Finnhub/Yahoo/Alpha Vantage 免费套餐均为个人用途，条款限制再分发
数据及衍生结果。公开页面与公开 JSON 只发布评分层：
保留 五项评分/排名/多空方向/趋势强度/相对强弱百分位/概率/战绩/数据健康状态；
下线 当前价/涨跌/OHLC/成交量原始值/公司资料/新闻标题/基本面原始数字/K线，
以及价格型衍生值（支撑阻力/触发/止损/目标/期望价/均线/VWAP/EMA/ATR绝对值/
机构目标价/Gamma拐点/Call-Put墙等）。

本地后台继续抓取计算（个人用途），本地 JSON 不动；publish_lib 发布时
对每个文件套本过滤。恢复路径：取得数据商书面批准/企业授权后，
把 COMPLIANCE_MODE 改 False 并重新发布即可恢复全量展示。
"""
import copy, json, re

COMPLIANCE_MODE = True
NOTICE = "行情数据因免费套餐个人用途授权限制，公开版不展示"
NOTICE_LONG = ("行情数据因免费套餐个人用途授权限制，公开版不展示原始行情与价格型数值；"
               "本页仅展示自算评分、方向与相对强弱。取得数据商书面批准后恢复。")


def _scrub_text(s):
    """去掉文本里价格型数字（保留百分比/量比/VIX 等无量纲阈值）。"""
    if not isinstance(s, str):
        return s
    # 括号内纯价格、EMA20(140.66) 等
    s = re.sub(r"\((\d{2,4}(?:\.\d+)?)\)", "", s)
    # 独立出现的大额价格数字（>=20 且带小数或三位以上整数，后跟非%/非pp/非日/非倍）
    s = re.sub(r"(?<![\d.])\d{2,4}\.\d+(?![\d%])", "关键位", s)
    s = re.sub(r"关键位(关键位)+", "关键位", s)
    return s


def _plan_status(s):
    if not isinstance(s, str):
        return s
    if "作废" in s or "跌破" in s:
        return "计划已作废（公开版不展示价位）"
    if "不可用" in s:
        return "不可用：盈亏比不足"
    m = re.search(r"距触发价\s*([\d.]+)%", s)
    if m:
        return f"未触发，距触发位置约 {m.group(1)}%（公开版不展示价位）"
    return "未触发（公开版不展示价位）"


def f_prices(o):
    return {"source": "公开合规模式", "note": NOTICE_LONG, "phase": o.get("phase"),
            "fetchedAt": o.get("fetchedAt"), "fetchedAtBeijing": o.get("fetchedAtBeijing"),
            "calibration": o.get("calibration"), "quotes": {}, "compliance": NOTICE}


def f_scores(o):
    out = {"date": o.get("date"), "generatedAtBeijing": o.get("generatedAtBeijing"),
           "count": o.get("count"), "note": NOTICE_LONG, "symbols": {}}
    for sym, d in (o.get("symbols") or {}).items():
        plan = d.get("plan") or []
        pred = d.get("pred") or []
        out["symbols"][sym] = {
            "p": None, "chg": None, "ref": None,
            "score": d.get("score"), "prevScore": d.get("prevScore"),
            "verdict": d.get("verdict"),
            "plan": [plan[0] if plan else None, None, None, None,
                     _plan_status(plan[4]) if len(plan) > 4 else None],
            "legs": d.get("legs"),
            "plans": [[p[0], None, None, None, None, p[5] if len(p) > 5 else None,
                       _plan_status(p[6]) if len(p) > 6 else None]
                      for p in (d.get("plans") or [])],
            # pred 只留置信与概率，期望价下线
            "pred": [pred[0] if pred else None,
                     pred[1] if len(pred) > 1 else None, None,
                     pred[3] if len(pred) > 3 else None, None,
                     pred[5] if len(pred) > 5 else None, None],
            # ind 只留 RSI，均线/支撑/阻力下线
            "ind": [(d.get("ind") or [None])[0], None, None, None],
            "spark": [],
            "mom20": d.get("mom20"), "rel20": d.get("rel20"),
            "relQQQ20": d.get("relQQQ20"), "volRatio": d.get("volRatio"),
            "volLabel": d.get("volLabel"), "rsPctPool": d.get("rsPctPool"),
            "sector": d.get("sector"), "rsPctSector": d.get("rsPctSector"),
        }
    return out


def _ai_public(ai):
    ai = ai or {}
    return {"direction": ai.get("direction"), "trendStrength": ai.get("trendStrength"),
            "score": ai.get("score"), "refBuy": None, "buyLo": None, "buyHi": None,
            "stop": None, "target1": None, "target2": None,
            "riskReward": ai.get("riskReward"),
            "buyCondition": "放量站稳触发位置，或回踩支撑企稳后再评估；未触发不追（公开版不展示价位）",
            "sellCondition": "跌破止损位置离场；收盘破20日均线且放量减仓；到目标位分批减仓（公开版不展示价位）",
            "waitCondition": _scrub_text(ai.get("waitCondition") or ""),
            "reasons": [_scrub_text(r) for r in (ai.get("reasons") or [])],
            "status": ai.get("status")}


def f_indicators(o):
    meta = dict(o.get("meta") or {})
    for k in ("source", "rules", "indicatorNotes"):
        meta.pop(k, None)
    meta["compliance"] = NOTICE
    if isinstance(meta.get("env"), dict):
        env = dict(meta["env"]); env.pop("vix", None); meta["env"] = env
    out = {"meta": meta, "core": {}, "market": {}}
    for sec in ("core", "market"):
        for sym, d in (o.get(sec) or {}).items():
            out[sec][sym] = {"sym": sym, "price": None, "chgPct": None,
                             "rsi": d.get("rsi"), "rvol": d.get("rvol"),
                             "asOf": d.get("asOf"), "status": d.get("status"),
                             "ai": _ai_public(d.get("ai"))}
    return out


def f_darkpool_gex(o):
    out = {"note": NOTICE_LONG, "scheduleBeijing": o.get("scheduleBeijing"),
           "summary": o.get("summary"), "symbols": {}}
    for sym, d in (o.get("symbols") or {}).items():
        dp, gx = d.get("darkpool") or {}, d.get("gex") or {}
        rel = None
        if dp.get("offExchangePct") is not None and dp.get("avg30dOffExchangePct") is not None:
            rel = "高于" if dp["offExchangePct"] > dp["avg30dOffExchangePct"] else "低于"
        out["symbols"][sym] = {
            "darkpool": {"dataDateLabel": dp.get("dataDateLabel"),
                         "vsAvg30d": rel, "fetchedAtBeijing": dp.get("fetchedAtBeijing")} if dp else None,
            "gex": {"gammaSign": gx.get("gammaSign"),
                    "dataTimeLabel": gx.get("dataTimeLabel"),
                    "fetchedAtBeijing": gx.get("fetchedAtBeijing")} if gx else None}
    return out


def f_backtest(o):
    out = {k: o.get(k) for k in ("note", "method", "excludedSignals",
                                 "generatedAtBeijing", "evalStart", "evalEnd",
                                 "dataEnd", "symbolsOk", "symbolsFailed")}
    out["overall"] = {}
    for h, x in (o.get("overall") or {}).items():
        out["overall"][h] = {k: x.get(k) for k in
                             ("n", "accuracyPct", "baseUpRatePct", "brier", "calibration")}
    out["symbols"] = {}
    for sym, d in (o.get("symbols") or {}).items():
        out["symbols"][sym] = {"horizons": {
            h: {"n": x.get("n"), "accuracyPct": x.get("accuracyPct")}
            for h, x in (d.get("horizons") or {}).items()}}
    return out


def f_analyst(o):
    out = {"generatedAtBeijing": o.get("generatedAtBeijing"),
           "note": NOTICE_LONG, "coveredSymbols": o.get("coveredSymbols"),
           "symbols": {}}
    for sym, d in (o.get("symbols") or {}).items():
        out["symbols"][sym] = {"count": d.get("count"), "targets": [],
                               "recommendation": None, "median": None,
                               "mean": None, "high": None, "low": None,
                               "dateFrom": d.get("dateFrom"), "dateTo": d.get("dateTo"),
                               "medianAgeDays": d.get("medianAgeDays")}
    return out


def f_extra(o):
    out = {"generatedAtBeijing": o.get("generatedAtBeijing"),
           "coverage": o.get("coverage"), "macro": {"asOf": (o.get("macro") or {}).get("asOf"),
                                                    "items": {}},
           "symbols": {}, "compliance": NOTICE}
    # 宏观只留定性：VIX 水平分档（供风险提示，不展示原始值）
    items = (o.get("macro") or {}).get("items") or {}
    vix = (items.get("vix") or {}).get("value")
    if vix is not None:
        out["macro"]["vixLevel"] = "高" if vix >= 25 else "中" if vix >= 18 else "低"
    for sym, d in (o.get("symbols") or {}).items():
        er, iv, sh, nw = d.get("earnings") or {}, d.get("iv") or {}, d.get("short") or {}, d.get("news") or {}
        out["symbols"][sym] = {
            "earnings": {"nextDate": er.get("nextDate"), "hour": er.get("hour"),
                         "tradingDaysTo": er.get("tradingDaysTo")},
            "iv": {"termSlopePp": iv.get("termSlopePp"),
                   "ivHigh": (iv.get("atmIvNearPct") or 0) >= 60},
            # FINRA CNMS 直下路径再分发未确认、Finnhub 新闻派生不可公开：
            # 公开版下线做空派生值与新闻情绪，待 FINRA Query API+署名/新闻换源后恢复
            "short": {"date": sh.get("date"), "vsAvgPp": None,
                      "note": "FINRA做空数据公开授权条件确认中，公开版暂不展示"},
            "news": {"count7d": None, "score": None, "majorEvent": None,
                     "note": "新闻来源授权限制，公开版不展示新闻情绪"}}
    return out


def f_ai_models(o):
    out = {k: o.get(k) for k in ("generatedAtBeijing", "predDateEt", "status",
                                 "statusNote", "gptStatus", "gptStatusNote",
                                 "grokStatus", "grokStatusNote", "providers",
                                 "performance", "note")}
    out["symbols"] = {}
    for sym, d in (o.get("symbols") or {}).items():
        nd = {"disagreementPp": d.get("disagreementPp"), "confMul": d.get("confMul")}
        for m in ("local", "gemini", "gpt", "grok", "merged"):
            v = d.get(m)
            if not v:
                nd[m] = None; continue
            nv = {h: {"prob": (v.get(h) or {}).get("prob"), "exp": None}
                  for h in ("1", "5", "20") if v.get(h)}
            if v.get("reason"):
                nv["reason"] = _scrub_text(v["reason"])
            nd[m] = nv
        out["symbols"][sym] = nd
    return out


def f_universe(o):
    # rows 索引保持不变，隐藏字段置 null：4 price/5 chg/9 ma20/10 support/11 resistance/
    # 15 exp20/16 spark/17 chg60/18 mom20（保留19 relQQQ相对强弱）
    rows = []
    for r in o.get("rows") or []:
        r = list(r) + [None] * (23 - len(r))
        for i in (4, 5, 9, 10, 11, 15, 16, 17, 18):
            r[i] = None
        rows.append(r)
    return {"date": o.get("date"), "generatedAtBeijing": o.get("generatedAtBeijing"),
            "count": o.get("count"), "freshCount": o.get("freshCount"),
            "fields": o.get("fields"), "rows": rows, "compliance": NOTICE}


def f_universe_indicators(o):
    # 隐藏：1 priceCents/7 volWan 原始量，14-19 价格型千分位；保留方向/强度/RSI/RVOL/相对EMA位置
    rows = []
    for r in o.get("rows") or []:
        r = list(r)
        for i in (1, 7, 14, 15, 16, 17, 18, 19):
            if i < len(r):
                r[i] = None
        rows.append(r)
    meta = dict(o.get("meta") or {})
    for k in ("source", "templates", "rules", "fieldNote", "amtNote"):
        meta.pop(k, None)
    if isinstance(meta.get("env"), dict):
        env = dict(meta["env"]); env.pop("vix", None); meta["env"] = env
    meta["compliance"] = NOTICE
    return {"meta": meta, "fields": o.get("fields"), "rows": rows}


def f_fundamentals(o):
    meta = dict(o.get("meta") or {}); meta.pop("source", None)
    meta["compliance"] = NOTICE
    syms = {}
    for sym, d in (o.get("symbols") or {}).items():
        syms[sym] = {"fiscalDate": d.get("fiscalDate"),
                     "revenueTrend": ("增长" if (d.get("revenueYoY") or 0) > 0 else "下滑")
                     if d.get("revenueYoY") is not None else None,
                     "fetchedAt": d.get("fetchedAt")}
    return {"meta": meta, "symbols": syms}


def f_finnhub_extra(o):
    return {"generatedAtBeijing": o.get("generatedAtBeijing"),
            "note": NOTICE_LONG, "symbols": {}, "compliance": NOTICE}


def f_cf_ai(o):
    out = {k: o.get(k) for k in ("status", "statusNote", "model",
                                 "generatedAtBeijing", "asOfDate",
                                 "marketStatus", "budget", "fieldZh", "disclaimer")}
    out["symbols"] = {}
    for sym, d in (o.get("symbols") or {}).items():
        nd = {"src": d.get("src"), "dir": d.get("dir"), "trend": d.get("trend")}
        for k in ("bullBear", "marketEnv", "planExplain", "risk"):
            if d.get(k):
                nd[k] = _scrub_text(d[k])
        # newsImpact 输入为 Finnhub 新闻标题（个人用途），公开版不转述具体事件
        if d.get("newsImpact"):
            nd["newsImpact"] = "新闻事件影响因来源授权限制公开版不展示，见SEC申报事件研究。"
        out["symbols"][sym] = nd
    return out


def f_data_sources(o):
    """数据源健康清单：本身只含状态/授权/额度/备用关系，无行情数值；
    文本仍过 _scrub_text 并去掉本地路径，防 detail/error 带出价格型数字。"""
    def scrub(x):
        if isinstance(x, dict):
            return {k: scrub(v) for k, v in x.items()}
        if isinstance(x, list):
            return [scrub(v) for v in x]
        if isinstance(x, str):
            return _scrub_text(re.sub(r"~?/workspace/\S+", "[local]", x))
        return x
    return scrub(copy.deepcopy(o))


def f_api(o):
    out = copy.deepcopy(o)
    # 去掉本地路径等内部信息披露
    def _scrub_paths(x):
        if isinstance(x, dict):
            return {k: _scrub_paths(v) for k, v in x.items()}
        if isinstance(x, list):
            return [_scrub_paths(v) for v in x]
        if isinstance(x, str):
            return re.sub(r"~?/workspace/\S+", "[local]", x)
        return x
    out = _scrub_paths(out)
    out.setdefault("meta", {})["compliance"] = NOTICE_LONG
    for e in out.get("endpoints") or []:
        e["desc"] = (e.get("desc") or "") + " [public compliance mode: scores/direction only, no raw quotes or price levels]"
    return out


FILTERS = {
    "prices.json": f_prices, "scores.json": f_scores,
    "indicators.json": f_indicators, "darkpool_gex.json": f_darkpool_gex,
    "backtest.json": f_backtest, "analyst_targets.json": f_analyst,
    "extra_data.json": f_extra, "ai_models.json": f_ai_models,
    "universe.json": f_universe, "universe_indicators.json": f_universe_indicators,
    "fundamentals.json": f_fundamentals, "finnhub_extra.json": f_finnhub_extra,
    "cf_ai.json": f_cf_ai, "api.json": f_api,
    "data_sources.json": f_data_sources,
    # track_record.json / symbols.json：战绩与代码目录，原文发布
}


def public_text(name, text):
    """发布副本：合规模式下过滤；非 JSON 或无过滤器原样返回。"""
    if not COMPLIANCE_MODE or name not in FILTERS:
        return text
    try:
        obj = json.loads(text)
    except Exception:
        return text
    return json.dumps(FILTERS[name](obj), ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    import pathlib, sys
    base = pathlib.Path.home() / "workspace" / "stock-web"
    for name in sorted(FILTERS):
        p = base / name
        if p.exists():
            t = public_text(name, p.read_text(encoding="utf-8"))
            print(name, len(p.read_bytes()), "->", len(t.encode()))
