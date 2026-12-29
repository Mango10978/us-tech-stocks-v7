#!/usr/bin/env python3
"""多模型合并预测（每交易日收盘后一次）：本地统计模型 + Gemini + GPT + Grok。

- 本地概率：复刻页面 JS 的回测校准 + 机构目标价混合 + 补充数据 probShift，
  保证与页面“本地模型”行一致。
- Gemini：把20只数据快照（评分/价格/暗池/GEX/机构目标/财报/IV/宏观/新闻摘要）
  一次批量调用，要求结构化 JSON；严格校验概率范围与期望价偏离上限，异常丢弃。
  连接未完成/调用失败时写 status=waiting_connection/failed，页面显示待连接/今日
  未更新，绝不编造预测。Key 只经 custom.gemini 连接器注入，不进文件/日志/网页。
- GPT：同标准批量结构化 JSON（先 models 探活选便宜可用型号）；未连接/429/配额
  不足时降级保留本地+Gemini，不重试轰炸，绝不编造。Key 只经 custom.openai 注入。
- Grok：同标准（xAI OpenAI 兼容接口）。xAI 无免费层，用户要求只用免费，
  config freeOnly=true 时只做 models 免费探活、不发付费调用，状态 no_free_tier
  降级显示需充值；充值后改 freeOnly=false 即自动启用。
- 合并：各模型概率各自先钳制在回测校准上限（无条件上涨率±6pp）内再加权；
  试运行期本地40%+Gemini20%+GPT20%+Grok20%（某模型缺席时其余按比例归一）；
  分歧大降置信度。
- 每日预测写入 ai_predictions.db，未来到期自动评估（准确率/Brier），
  各外部模型与本地样本各≥60后按 Brier 自动调权重（单个0.10–0.40）。
"""
import argparse, datetime, importlib.util, json, math, pathlib, re, sqlite3
import subprocess, sys, urllib.error
from zoneinfo import ZoneInfo

BASE = pathlib.Path.home() / "workspace" / "stock-web"
LITEHOST = "/opt/hatch/bin/litehost-connector-cli"
PROJECT_ID = "94594e5e-77b3-4e0f-a15b-bfca3f5d0fa7"
SYMBOLS = ["NVDA", "AMD", "AVGO", "MU", "MRVL", "AAPL", "MSFT", "META", "NFLX", "AMZN",
           "GOOGL", "TSLA", "PLTR", "ARM", "SMCI", "COIN", "CRWD", "PANW", "ORCL", "QCOM"]
HORIZONS = [1, 5, 20]
from trading_calendar import HOLIDAYS, EARLY_CLOSE  # 规则生成，勿硬编码
ET, BJ = ZoneInfo("America/New_York"), ZoneInfo("Asia/Shanghai")
OUT = BASE / "ai_models.json"
DB = BASE / "ai_predictions.db"
CAL_FALLBACK = {1: {"base": 51.0, "slope": 0.03, "mape": 2.5},
                5: {"base": 52.4, "slope": 0.03, "mape": 6.0},
                20: {"base": 52.8, "slope": 0.10, "mape": 12.1}}
EXP_DEV_CAP = {1: 0.08, 5: 0.15, 20: 0.30}  # Gemini 期望价偏离现价上限，超出丢弃


def log(msg):
    line = f"{datetime.datetime.now(BJ).isoformat(timespec='seconds')} [ai-models] {msg}"
    print(line, flush=True)
    with open(BASE / "update.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_json(name, default=None):
    p = BASE / name
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def parse_snapshot():
    """优先读 scores.json 每日评分（20只全覆盖）；缺失时退回 index.html
    内嵌 DATA 快照（12只）兜底。"""
    sc = load_json("scores.json", {}) or {}
    out = {}
    for sym, d in (sc.get("symbols") or {}).items():
        if sym in SYMBOLS and d.get("pred") and len(d["pred"]) >= 7:
            out[sym] = {"p": d["p"], "score": d.get("score"),
                        "conf": d["pred"][0],
                        "pred": [float(x) for x in d["pred"][1:7]],
                        "ind": d.get("ind") or [None, None, None, None]}
    if len(out) >= 15:
        return out
    html = (BASE / "index.html").read_text(encoding="utf-8")
    out = {}
    for sym in SYMBOLS:
        m = re.search(rf"\b{sym}:\{{p:([\d.]+),chg:(-?[\d.]+),ref:([\d.]+),score:(-?\d+),"
                      rf".*?pred:\[\"([^\"]*)\",([\d.]+),([\d.]+),([\d.]+),([\d.]+),([\d.]+),([\d.]+)\]"
                      rf",ind:\[([\d.]+),([\d.]+),([\d.]+),([\d.]+)\]", html)
        if m:
            g = m.groups()
            out[sym] = {"p": float(g[0]), "score": int(g[3]), "conf": g[4],
                        "pred": [float(x) for x in g[5:11]],
                        "ind": [float(x) for x in g[11:15]]}
    return out


def cal_params(bt, h):
    o = (bt or {}).get("overall", {}).get(str(h))
    if not o or not o.get("calibration"):
        return dict(CAL_FALLBACK[h])
    bins = [b for b in o["calibration"].values()
            if b and b.get("n", 0) >= 100 and b.get("avgPredProbPct") is not None]
    if len(bins) < 2:
        return dict(CAL_FALLBACK[h])
    sw = sum(b["n"] for b in bins)
    mx = sum(b["n"] * b["avgPredProbPct"] for b in bins) / sw
    my = sum(b["n"] * b["actualUpRatePct"] for b in bins) / sw
    den = sum(b["n"] * (b["avgPredProbPct"] - mx) ** 2 for b in bins)
    slope = (sum(b["n"] * (b["avgPredProbPct"] - mx) * (b["actualUpRatePct"] - my)
                 for b in bins) / den) if den else 0
    return {"base": o["baseUpRatePct"], "slope": max(0.03, min(0.35, slope)),
            "mape": o.get("mapePct") or CAL_FALLBACK[h]["mape"]}


def clamp_prob(par, prob):
    return max(par["base"] - 6, min(par["base"] + 6, prob))


def local_forecast(sym, snap, price, bt, at, ex):
    """复刻页面 JS：calibratePred + mixAnalyst + extraAdj.probShift。无快照返回 None。"""
    d = snap.get(sym)
    if not d:
        return None
    a = (at or {}).get("symbols", {}).get(sym)
    w = 0.0
    if a and a.get("count") and a.get("median"):
        age = a.get("medianAgeDays") if a.get("medianAgeDays") is not None else 999
        fresh = 1 if age <= 45 else 0.7 if age <= 90 else 0.4 if age <= 180 else 0.2
        w = min(0.30, 0.08 + 0.025 * a["count"]) * fresh
    shift = 0.0
    e = (ex or {}).get("symbols", {}).get(sym) or {}
    nw = e.get("news") or {}
    if nw.get("count7d", 0) >= 15 and (nw.get("score") or 0) >= 0.65:
        shift = 0.5
    elif nw.get("count7d", 0) >= 15 and (nw.get("score") or 1) <= 0:
        shift = -0.5
    out = {}
    for i, h in enumerate(HORIZONS):
        par = cal_params(bt, h)
        raw, raw_exp = d["pred"][i * 2], d["pred"][i * 2 + 1]
        prob = clamp_prob(par, par["base"] + par["slope"] * (raw - 50))
        shrink = max(0.12, min(0.30, 0.10 + par["slope"]))
        dev = (raw_exp - d["p"]) / d["p"] * shrink
        if (prob - 50) * dev < 0:
            dev = (prob - 50) / 100 * (par["mape"] / 100)
        exp = d["p"] * (1 + dev)
        if w:
            log_up = max(-0.7, min(0.7, math.log(a["median"] / price)))
            bank_exp = price * math.exp(log_up * (h / 252) * 0.5)
            exp = (1 - w) * exp + w * bank_exp
            prob = clamp_prob(par, prob + w * log_up * 4)
        prob = clamp_prob(par, prob + shift)
        out[str(h)] = {"prob": round(prob, 2), "exp": round(exp, 2)}
    return out


def build_snapshot(sym, snap, prices, dg, at, ex):
    q = (prices or {}).get("quotes", {}).get(sym) or {}
    price = q.get("price") or (snap.get(sym) or {}).get("p")
    d = snap.get(sym) or {}
    g = (dg or {}).get("symbols", {}).get(sym) or {}
    dp, gx = g.get("darkpool") or {}, g.get("gex") or {}
    a = (at or {}).get("symbols", {}).get(sym) or {}
    e = (ex or {}).get("symbols", {}).get(sym) or {}
    er, iv, sh, nw = e.get("earnings") or {}, e.get("iv") or {}, e.get("short") or {}, e.get("news") or {}
    return {
        "symbol": sym, "price": price, "changePct": q.get("changePercent"),
        "score": d.get("score"), "rsi14": (d.get("ind") or [None])[0],
        "darkpoolOffExchangePct": dp.get("offExchangePct"),
        "darkpoolAvg30dPct": dp.get("avg30dOffExchangePct"),
        "netGex": gx.get("netGexLabel"), "gammaFlip": gx.get("gammaFlip"),
        "callWall": gx.get("callWall"), "putWall": gx.get("putWall"),
        "analystMedianTarget12m": a.get("median"), "analystCount": a.get("count"),
        "nextEarnings": er.get("nextDate"), "tradingDaysToEarnings": er.get("tradingDaysTo"),
        "atmIvNearPct": iv.get("atmIvNearPct"), "atmIvFarPct": iv.get("atmIvFarPct"),
        "shortVolumeRatioPct": sh.get("ratioPct"), "shortVsAvgPp": sh.get("vsAvgPp"),
        "newsScore7d": nw.get("score"), "newsCount7d": nw.get("count7d"),
        "latestHeadline": (nw.get("latestHeadline") or "")[:120] or None,
    }


SCHEMA = {
    "type": "OBJECT",
    "properties": {"predictions": {"type": "ARRAY", "items": {
        "type": "OBJECT",
        "properties": {
            "symbol": {"type": "STRING"},
            "p1": {"type": "NUMBER"}, "e1": {"type": "NUMBER"},
            "p5": {"type": "NUMBER"}, "e5": {"type": "NUMBER"},
            "p20": {"type": "NUMBER"}, "e20": {"type": "NUMBER"},
            "reason": {"type": "STRING"},
        },
        "required": ["symbol", "p1", "e1", "p5", "e5", "p20", "e20", "reason"],
    }}},
    "required": ["predictions"],
}


def call_gemini(snapshot, macro, model):
    spec = importlib.util.spec_from_file_location(
        "gemini_helper",
        pathlib.Path.home() / "workspace/custom-connectors/custom.gemini/bin/gemini.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    prompt = (
        "你是美股科技股预测模型。基于以下公开市场数据快照（免费延迟数据），"
        "对每只股票独立给出未来1/5/20个交易日上涨概率（0-100的百分数）与期望价格，"
        "并给一句不超过40字的中文理由。概率要保守：短期方向接近随机，"
        "除非证据很强不要给出高于65或低于35的概率。期望价应接近现价，"
        "偏离幅度与期限相称。只输出符合schema的JSON，不要解释。\n"
        f"宏观：{json.dumps(macro, ensure_ascii=False)}\n"
        f"股票快照：{json.dumps(snapshot, ensure_ascii=False)}")
    resp = mod.generate(prompt, model=model, schema=SCHEMA)
    text = mod.extract_text(resp)
    if not text:
        raise RuntimeError("gemini empty response: " + json.dumps(resp)[:300])
    return json.loads(text), resp.get("usageMetadata")


def build_prompt(snapshot, macro):
    return (
        "你是美股科技股预测模型。基于以下公开市场数据快照（免费延迟数据），"
        "对每只股票独立给出未来1/5/20个交易日上涨概率（0-100的百分数）与期望价格，"
        "并给一句不超过40字的中文理由。概率要保守：短期方向接近随机，"
        "除非证据很强不要给出高于65或低于35的概率。期望价应接近现价，"
        "偏离幅度与期限相称。只输出符合schema的JSON，不要解释。\n"
        f"宏观：{json.dumps(macro, ensure_ascii=False)}\n"
        f"股票快照：{json.dumps(snapshot, ensure_ascii=False)}")


GPT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {"predictions": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "properties": {
            "symbol": {"type": "string"},
            "p1": {"type": "number"}, "e1": {"type": "number"},
            "p5": {"type": "number"}, "e5": {"type": "number"},
            "p20": {"type": "number"}, "e20": {"type": "number"},
            "reason": {"type": "string"},
        },
        "required": ["symbol", "p1", "e1", "p5", "e5", "p20", "e20", "reason"],
    }}},
    "required": ["predictions"],
}


def call_gpt(snapshot, macro, preferred_model, free_only=False):
    """先 models 探活选便宜可用型号，再一次批量结构化调用。返回 (raw, usage, model)。"""
    spec = importlib.util.spec_from_file_location(
        "openai_helper",
        pathlib.Path.home() / "workspace/custom-connectors/custom.openai/bin/openai.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    ids = [m.get("id") for m in mod.list_models().get("data", [])]
    model = mod.pick_model(ids, preferred_model)
    if free_only:
        return None, None, model
    try:
        resp = mod.chat(build_prompt(snapshot, macro), model=model, schema=GPT_SCHEMA)
    except Exception as e:
        e.gpt_model = model
        raise
    text = mod.extract_text(resp)
    if not text:
        raise RuntimeError("gpt empty response: " + json.dumps(resp)[:300])
    return json.loads(text), resp.get("usage"), model


def call_grok(snapshot, macro, preferred_model, free_only=True):
    """先 models 免费探活选便宜可用型号。free_only 时不发付费调用，
    返回 (None, None, model) 表示无免费层降级。否则一次批量结构化调用。"""
    spec = importlib.util.spec_from_file_location(
        "xai_helper",
        pathlib.Path.home() / "workspace/custom-connectors/custom.xai/bin/xai.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    ids = [m.get("id") for m in mod.list_models().get("data", [])]
    model = mod.pick_model(ids, preferred_model)
    if free_only:
        return None, None, model
    try:
        resp = mod.chat(build_prompt(snapshot, macro), model=model, schema=GPT_SCHEMA)
    except Exception as e:
        e.grok_model = model
        raise
    text = mod.extract_text(resp)
    if not text:
        raise RuntimeError("grok empty response: " + json.dumps(resp)[:300])
    return json.loads(text), resp.get("usage"), model


def validate_gemini(raw, snapshot, bt):
    """严格校验：符号在池内、概率0-100、期望价偏离不超上限；异常丢弃该期限。"""
    by_sym = {s["symbol"]: s for s in snapshot}
    out, dropped = {}, 0
    for item in (raw or {}).get("predictions", []):
        sym = str(item.get("symbol", "")).upper()
        if sym not in by_sym or not by_sym[sym].get("price"):
            dropped += 1
            continue
        price = by_sym[sym]["price"]
        entry = {}
        for h in HORIZONS:
            p, e = item.get(f"p{h}"), item.get(f"e{h}")
            if not isinstance(p, (int, float)) or not isinstance(e, (int, float)):
                dropped += 1
                continue
            if not (0 <= p <= 100) or e <= 0 or abs(e / price - 1) > EXP_DEV_CAP[h]:
                dropped += 1
                continue
            par = cal_params(bt, h)
            entry[str(h)] = {"probRaw": round(float(p), 2),
                             "prob": round(clamp_prob(par, float(p)), 2),
                             "exp": round(float(e), 2)}
        if entry:
            entry["reason"] = str(item.get("reason", ""))[:80]
            out[sym] = entry
    return out, dropped


def db_init():
    con = sqlite3.connect(DB)
    con.execute("""CREATE TABLE IF NOT EXISTS predictions(
        pred_date TEXT, symbol TEXT, model TEXT, horizon INTEGER,
        prob REAL, exp REAL, price_at_pred REAL, target_date TEXT, reason TEXT,
        actual_price REAL, actual_up INTEGER, brier REAL,
        PRIMARY KEY(pred_date, symbol, model, horizon))""")
    con.commit()
    return con


def add_trading_days(start, n):
    d, added = start, 0
    while added < n:
        d += datetime.timedelta(days=1)
        if d.weekday() < 5 and d.isoformat() not in HOLIDAYS:
            added += 1
    return d


def record_and_evaluate(con, today_et, prices, forecasts):
    """记录今日各模型预测；评估已到期预测；返回各模型历史表现。"""
    quotes = (prices or {}).get("quotes", {})
    for model, per_sym in forecasts.items():
        for sym, horizons in per_sym.items():
            price = (quotes.get(sym) or {}).get("price")
            for h in HORIZONS:
                f = horizons.get(str(h))
                if not f or not price:
                    continue
                con.execute(
                    "INSERT OR REPLACE INTO predictions VALUES (?,?,?,?,?,?,?,?,?,NULL,NULL,NULL)",
                    (today_et.isoformat(), sym, model, h, f["prob"], f["exp"], price,
                     add_trading_days(today_et, h).isoformat(),
                     horizons.get("reason", "") if model in ("gemini", "gpt", "grok") else ""))
    # 到期评估：用当前 prices.json 价格（每日运行，target_date 当日或之后首次运行结算）
    rows = con.execute(
        "SELECT pred_date,symbol,model,horizon,prob,price_at_pred FROM predictions "
        "WHERE actual_price IS NULL AND target_date<=?", (today_et.isoformat(),)).fetchall()
    for pred_date, sym, model, h, prob, p0 in rows:
        price = (quotes.get(sym) or {}).get("price")
        if not price or not p0:
            continue
        up = 1 if price > p0 else 0
        con.execute("UPDATE predictions SET actual_price=?,actual_up=?,brier=? "
                    "WHERE pred_date=? AND symbol=? AND model=? AND horizon=?",
                    (price, up, (prob / 100 - up) ** 2, pred_date, sym, model, h))
    con.commit()
    perf = {}
    for model, n, acc, brier in con.execute(
            "SELECT model,COUNT(*),AVG(CASE WHEN (prob>=50)=(actual_up=1) THEN 1.0 ELSE 0 END),"
            "AVG(brier) FROM predictions WHERE actual_price IS NOT NULL GROUP BY model"):
        perf[model] = {"n": n, "accuracyPct": round(acc * 100, 1) if acc is not None else None,
                       "brier": round(brier, 4) if brier is not None else None}
    return perf


def provider_weights(cfg, perf, available):
    """试运行本地40%+Gemini20%+GPT20%+Grok20%；缺席模型权重0、其余归一。
    外部模型与本地已评估样本各≥60后按 Brier 自动调该模型权重（0.10–0.40）。"""
    prov = cfg.get("providers", {})
    base = {"local": prov.get("local", {}).get("weight", 0.4),
            "gemini": prov.get("gemini", {}).get("weight", 0.2),
            "gpt": prov.get("gpt", {}).get("weight", 0.2),
            "grok": prov.get("grok", {}).get("weight", 0.2)}
    mode = "trial"
    loc = perf.get("local") or {}
    for m in ("gemini", "gpt", "grok"):
        pm = perf.get(m) or {}
        if (pm.get("n", 0) >= 60 and loc.get("n", 0) >= 60
                and pm.get("brier") and loc.get("brier")):
            w = 1 / (1 + math.exp((pm["brier"] - loc["brier"]) * 40)) * 0.6
            base[m] = max(0.10, min(0.40, w))
            mode = "auto_brier"
    w = {m: (base[m] if available.get(m) else 0.0) for m in base}
    total = sum(w.values()) or 1.0
    return {m: round(v / total, 3) for m, v in w.items()}, mode


def merge(forecasts, weights, bt):
    """forecasts: {model: {sym: horizons}}；weights 已归一。分歧=任意两模型最大概率差。"""
    out = {}
    for sym in SYMBOLS:
        entry = {m: forecasts.get(m, {}).get(sym)
                 for m in ("local", "gemini", "gpt", "grok")}
        if not any(entry.values()):
            continue
        entry["merged"], entry["disagreementPp"], entry["confMul"] = None, None, 1.0
        present = [m for m in ("local", "gemini", "gpt", "grok")
                   if entry[m] and weights.get(m, 0) > 0]
        if len(present) >= 2:
            merged, dis = {}, []
            for h in HORIZONS:
                parts = [(weights[m], entry[m][str(h)]) for m in present
                         if entry[m].get(str(h))]
                if len(parts) < 2:
                    continue
                tw = sum(w for w, _ in parts)
                par = cal_params(bt, h)
                prob = clamp_prob(par, sum(w * f["prob"] for w, f in parts) / tw)
                exp = math.exp(sum(w * math.log(f["exp"]) for w, f in parts) / tw)
                merged[str(h)] = {"prob": round(prob, 2), "exp": round(exp, 2)}
                probs = [f["prob"] for _, f in parts]
                dis.append(max(probs) - min(probs))
            if merged:
                entry["merged"] = merged
                entry["disagreementPp"] = round(max(dis), 1)
                entry["confMul"] = 0.7 if max(dis) > 15 else 0.85 if max(dis) > 8 else 1.0
        out[sym] = entry
    return out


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
            for mk in ("gemini", "gpt", "grok"):
              for h in (sym.get(mk) or {}).values():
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
    ap.add_argument("--no-call", action="store_true", help="框架自检：不调用 Gemini/GPT/Grok")
    a = ap.parse_args()

    now_et = datetime.datetime.now(ET)
    today_et = now_et.date()
    if not a.force and (now_et.weekday() >= 5 or today_et.isoformat() in HOLIDAYS):
        log(f"US weekend/holiday (ET {today_et}), skip")
        return 0

    cfg = load_json("ai_models_config.json", {"providers": {}})
    snap = parse_snapshot()
    prices = load_json("prices.json", {})
    dg = load_json("darkpool_gex.json", {})
    bt = load_json("backtest.json", {})
    at = load_json("analyst_targets.json", {})
    ex = load_json("extra_data.json", {})
    snapshot = [build_snapshot(s, snap, prices, dg, at, ex) for s in SYMBOLS]
    local = {}
    for s in snapshot:
        f = local_forecast(s["symbol"], snap, s["price"], bt, at, ex) if s["price"] else None
        if f:
            local[s["symbol"]] = f

    model = cfg["providers"]["gemini"].get("model", "gemini-2.5-flash")
    status, status_note, gemini, usage, dropped = "ok", "", {}, None, 0
    if a.no_call:
        status, status_note = "waiting_connection", "框架自检模式，未调用 Gemini"
    else:
        macro_items = ((ex or {}).get("macro") or {}).get("items") or {}
        macro = {k: (v or {}).get("value") for k, v in macro_items.items()}
        try:
            # 主型号 404(下线)/503(高负载) 时依次试备用免费型号，各一次；429 不重试
            models_try = [model] + [m for m in cfg["providers"]["gemini"].get(
                "fallbackModels", []) if m != model]
            raw = None
            for i, m_try in enumerate(models_try):
                try:
                    raw, usage = call_gemini(snapshot, macro, m_try)
                    if m_try != model:
                        log(f"gemini fallback model used: {m_try} (primary {model} unavailable)")
                        model = m_try
                    break
                except urllib.error.HTTPError as e:
                    if e.code in (404, 503) and i < len(models_try) - 1:
                        log(f"gemini model {m_try} http {e.code}, try fallback")
                        continue
                    raise
            gemini, dropped = validate_gemini(raw, snapshot, bt)
            if not gemini:
                status, status_note = "failed", "Gemini 返回无有效预测（校验全部丢弃）"
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            status = "failed"
            status_note = f"Gemini HTTP {e.code}（今日未更新，保留本地模型）"
            log(f"gemini http {e.code}: {body}")
            if e.code == 429:
                status_note = "Gemini 免费层限额（429），今日未更新，保留本地模型"
        except Exception as e:
            msg = str(e)[:300]
            if "custom.gemini" in msg or "not registered" in msg or "no connector" in msg \
                    or "surrogate" in msg.lower() or "credential" in msg.lower():
                status, status_note = "waiting_connection", "Gemini待连接（安全入口连接完成后自动启用）"
            else:
                status, status_note = "failed", f"Gemini 调用失败（今日未更新）：{type(e).__name__}"
            log(f"gemini call failed: {type(e).__name__} {msg}")

    # GPT：独立调用，失败降级保留本地+Gemini；429/配额不重试
    gpt_cfg = cfg["providers"].get("gpt", {})
    gpt_model = gpt_cfg.get("model")
    gpt_status, gpt_note, gpt, gpt_usage, gpt_dropped = "ok", "", {}, None, 0
    if a.no_call or not gpt_cfg.get("enabled", True):
        gpt_status, gpt_note = "waiting_connection", "GPT待连接（安全入口连接完成后自动启用）"
    else:
        macro_items = ((ex or {}).get("macro") or {}).get("items") or {}
        macro = {k: (v or {}).get("value") for k, v in macro_items.items()}
        try:
            raw, gpt_usage, gpt_model = call_gpt(
                snapshot, macro, gpt_model,
                free_only=bool(gpt_cfg.get("freeOnly", False)))
            if raw is None:
                gpt_status = "no_free_tier"
                gpt_note = ("GPT 无免费层，需在 OpenAI 平台充值后启用；"
                            "当前免费方案未调用，不产生费用，保留本地+Gemini")
            else:
                gpt, gpt_dropped = validate_gemini(raw, snapshot, bt)
                if not gpt:
                    gpt_status, gpt_note = "failed", "GPT 返回无有效预测（校验全部丢弃）"
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            gpt_status = "failed"
            gpt_note = f"GPT HTTP {e.code}（今日未更新，保留本地+Gemini）"
            log(f"gpt http {e.code}: {body}")
            gpt_model = getattr(e, "gpt_model", gpt_model)
            if e.code == 429 and ("credit" in body or "insufficient_quota" in body
                                  or "billing" in body):
                gpt_note = "GPT 账号余额不足，需在 OpenAI 平台充值后自动启用；今日保留本地+Gemini"
            elif e.code == 429:
                gpt_note = "GPT 限额/配额不足（429），今日未更新，保留本地+Gemini"
        except Exception as e:
            msg = str(e)[:300]
            if "custom.openai" in msg or "not registered" in msg or "no connector" in msg \
                    or "surrogate" in msg.lower() or "credential" in msg.lower() \
                    or "not available to the sandbox" in msg:
                gpt_status, gpt_note = "waiting_connection", "GPT待连接（安全入口连接完成后自动启用）"
            else:
                gpt_status, gpt_note = "failed", f"GPT 调用失败（今日未更新）：{type(e).__name__}"
            log(f"gpt call failed: {type(e).__name__} {msg}")

    # Grok：独立探活/调用，失败降级保留其余模型；freeOnly 时不产生费用
    grok_cfg = cfg["providers"].get("grok", {})
    grok_model = grok_cfg.get("model")
    grok_status, grok_note, grok, grok_usage, grok_dropped = "ok", "", {}, None, 0
    if a.no_call or not grok_cfg.get("enabled", True):
        grok_status, grok_note = "waiting_connection", "Grok待连接（安全入口连接完成后自动启用）"
    else:
        macro_items = ((ex or {}).get("macro") or {}).get("items") or {}
        macro = {k: (v or {}).get("value") for k, v in macro_items.items()}
        try:
            raw, grok_usage, grok_model = call_grok(
                snapshot, macro, grok_model,
                free_only=bool(grok_cfg.get("freeOnly", True)))
            if raw is None:
                grok_status = "no_free_tier"
                grok_note = ("Grok 无免费层，需在 xAI 平台充值后启用；"
                             "当前免费方案未调用，不产生费用，保留本地+Gemini")
            else:
                grok, grok_dropped = validate_gemini(raw, snapshot, bt)
                if not grok:
                    grok_status, grok_note = "failed", "Grok 返回无有效预测（校验全部丢弃）"
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            grok_status = "failed"
            grok_note = f"Grok HTTP {e.code}（今日未更新，保留其余模型）"
            log(f"grok http {e.code}: {body}")
            grok_model = getattr(e, "grok_model", grok_model)
            if e.code in (400, 401, 403) and ("api key" in body.lower()
                                              or "incorrect" in body.lower()):
                grok_status = "invalid_key"
                grok_note = ("Grok API Key 不正确，需在 console.x.ai 重新创建 Key "
                             "并通过安全入口更新；今日保留本地+Gemini")
            elif e.code in (402, 429) and ("credit" in body.lower()
                                         or "balance" in body.lower()
                                         or "insufficient" in body.lower()):
                grok_status = "no_free_tier"
                grok_note = ("Grok 账号余额不足，需在 xAI 平台充值后自动启用；"
                             "今日保留本地+Gemini")
            elif e.code == 429:
                grok_note = "Grok 限额/配额不足（429），今日未更新，保留其余模型"
        except Exception as e:
            msg = str(e)[:300]
            if "custom.xai" in msg or "not registered" in msg or "no connector" in msg \
                    or "surrogate" in msg.lower() or "credential" in msg.lower() \
                    or "not available to the sandbox" in msg:
                grok_status, grok_note = "waiting_connection", "Grok待连接（安全入口连接完成后自动启用）"
            else:
                grok_status, grok_note = "failed", f"Grok 调用失败（今日未更新）：{type(e).__name__}"
            log(f"grok call failed: {type(e).__name__} {msg}")

    con = db_init()
    forecasts = {"local": local}
    if gemini:
        forecasts["gemini"] = gemini
    if gpt:
        forecasts["gpt"] = gpt
    if grok:
        forecasts["grok"] = grok
    perf = record_and_evaluate(con, today_et, prices, forecasts)
    con.close()
    weights, w_mode = provider_weights(
        cfg, perf, {"local": bool(local), "gemini": bool(gemini),
                    "gpt": bool(gpt), "grok": bool(grok)})
    symbols = merge(forecasts, weights, bt)

    payload = {
        "generatedAtBeijing": datetime.datetime.now(BJ).strftime("%Y-%m-%d %H:%M"),
        "predDateEt": today_et.isoformat(),
        "status": status, "statusNote": status_note,
        "gptStatus": gpt_status, "gptStatusNote": gpt_note,
        "grokStatus": grok_status, "grokStatusNote": grok_note,
        "providers": {
            "local": {"label": "本地统计模型", "connected": True,
                      "weight": weights["local"], "weightMode": w_mode},
            "gemini": {"label": "Gemini", "model": model,
                       "connected": status == "ok", "weight": weights["gemini"],
                       "weightMode": w_mode, "coverage": len(gemini),
                       "droppedInvalid": dropped},
            "gpt": {"label": "GPT", "model": gpt_model,
                    "connected": gpt_status == "ok", "weight": weights["gpt"],
                    "weightMode": w_mode, "coverage": len(gpt),
                    "droppedInvalid": gpt_dropped, "status": gpt_status,
                    "statusNote": gpt_note},
            "grok": {"label": "Grok", "model": grok_model,
                     "connected": grok_status == "ok", "weight": weights["grok"],
                     "weightMode": w_mode, "coverage": len(grok),
                     "droppedInvalid": grok_dropped, "status": grok_status,
                     "statusNote": grok_note},
        },
        "performance": perf,
        "usage": {"gemini": usage, "gpt": gpt_usage, "grok": grok_usage},
        "symbols": symbols,
        "note": ("合并概率钳制在回测校准上限（无条件上涨率±6pp）内；试运行期本地40%+"
                 "Gemini20%+GPT20%+Grok20%（缺席归一），分歧>8pp降置信度；每日预测存 "
                 "SQLite 到期评估后自动调权重。Grok 无免费层，免费方案下未调用。"
                 "预测不计入评分，不构成投资建议。"),
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                   encoding="utf-8")
    log(f"wrote ai_models.json status={status} gemini_coverage={len(gemini)} "
        f"gpt_status={gpt_status} gpt_model={gpt_model} gpt_coverage={len(gpt)} "
        f"grok_status={grok_status} grok_model={grok_model} grok_coverage={len(grok)} "
        f"dropped={dropped}/{gpt_dropped}/{grok_dropped} weights={weights} perf={perf}")
    if not a.no_publish:
        publish()
        log("published to Litehost (same URL)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
