#!/usr/bin/env python3
"""AI预测历史回测（无未来函数，低频）。

数据：Yahoo Finance chart 日线（服务端公开接口，复权收盘 adjclose），
抓 20 只可选池 + QQQ/SMH 基准约 3 年日线，评估最近约 2 年。
Stooq 在本机网络超时，仅作备用说明，不自动切换轰炸；403/429 立即停。

回测版模型（与现预测方向合成一致，但只用可历史复现的信号）：
- 近5日动量、20日均线位置（及5/20均线关系）、RSI14
- 相对强弱：个股近5日涨幅 - QQQ 近5日涨幅
- 市场环境：QQQ 相对其20日均线位置与近5日动量
- 资金流代理：相对成交量 + OBV 近5日方向
- 波动率：近20日日收益标准差（决定期望价幅度）
每个历史交易日 t 只用 t 及之前的数据生成 1/5/20 日上涨概率与期望价，
再与实际未来 1/5/20 个交易日涨跌/价格对比。系数为事先固定规则，
未用回测结果拟合（避免过拟合）。

不含（历史拿不到，明确标注）：分析师目标价、Gamma拐点/GEX、
暗池、期权 IV/Put-Call。因此回测的是“可复现信号版”模型，
与页面当前完整预测不完全相同，结果只能作量级参考。

输出 backtest.json：整体 + 每只股票的样本数、区间、1/5/20日
方向准确率、期望价 MAPE、Brier 分数、概率校准分桶、
无条件上涨率（基准）、区间买入持有涨幅。
样本为逐日滚动、区间重叠，相邻样本不独立，有效样本小于名义样本。
历史回测不代表未来，不构成收益承诺。
"""
import argparse, datetime, json, math, pathlib, statistics, subprocess, sys, time
import urllib.error, urllib.request
from zoneinfo import ZoneInfo

BASE = pathlib.Path.home() / "workspace" / "stock-web"
LITEHOST = "/opt/hatch/bin/litehost-connector-cli"
PROJECT_ID = "94594e5e-77b3-4e0f-a15b-bfca3f5d0fa7"
SYMBOLS = ["NVDA", "AMD", "AVGO", "MU", "MRVL", "AAPL", "MSFT", "META", "NFLX", "AMZN",
           "GOOGL", "TSLA", "PLTR", "ARM", "SMCI", "COIN", "CRWD", "PANW", "ORCL", "QCOM"]
BENCH = ["QQQ", "SMH"]
from trading_calendar import HOLIDAYS, EARLY_CLOSE  # 规则生成，勿硬编码
ET, BJ = ZoneInfo("America/New_York"), ZoneInfo("Asia/Shanghai")
UA = "Mozilla/5.0 (compatible; personal-stock-page/1.0; low-frequency daily summary)"
OUT = BASE / "backtest.json"
HORIZONS = [1, 5, 20]
WARMUP = 60          # 信号需要至少60根历史日线
EVAL_YEARS = 2       # 评估最近约2年
PROB_CAP = {1: 12.0, 5: 20.0, 20: 28.0}   # 概率偏离50%的上限(百分点)，事先固定
SHRINK = 0.7         # 期望收益收缩系数，事先固定


def log(msg):
    line = f"{datetime.datetime.now(BJ).isoformat(timespec='seconds')} [backtest] {msg}"
    print(line, flush=True)
    with open(BASE / "update.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def fetch_daily(sym):
    """Yahoo chart 日线 -> [(date_str, adjclose, volume), ...] 升序。"""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}"
           f"?range=3y&interval=1d&includePrePost=false")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=25) as r:
        j = json.load(r)
    res = j["chart"]["result"][0]
    ts = res["timestamp"]
    quote = res["indicators"]["quote"][0]
    adj = (res["indicators"].get("adjclose") or [{}])[0].get("adjclose") or quote["close"]
    vol = quote.get("volume") or [None] * len(ts)
    rows = []
    for t, c, v in zip(ts, adj, vol):
        if c is None:
            continue
        d = datetime.datetime.fromtimestamp(t, ET).date().isoformat()
        rows.append((d, float(c), float(v) if v else 0.0))
    rows.sort()
    # 同日去重保留最后一根
    dedup = {}
    for d, c, v in rows:
        dedup[d] = (c, v)
    return [(d, dedup[d][0], dedup[d][1]) for d in sorted(dedup)]


def clip(x, lo=-1.0, hi=1.0):
    return max(lo, min(hi, x))


def normsinv(p):
    """Acklam 近似逆正态 CDF，p in (0,1)。"""
    a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285984469534e+02,
         1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02,
         6.680131188771972e+01, -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00,
         -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00,
         3.754408661907416e+00]
    plow, phigh = 0.02425, 1 - 0.02425
    if p < plow:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / \
               ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1)
    if p > phigh:
        q = math.sqrt(-2 * math.log(1 - p))
        return -(((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / \
                 ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1)
    q = p - 0.5
    r = q * q
    return (((((a[0]*r+a[1])*r+a[2])*r+a[3])*r+a[4])*r+a[5]) * q / \
           (((((b[0]*r+b[1])*r+b[2])*r+b[3])*r+b[4])*r+1)


def rsi(closes, i, n=14):
    gains = losses = 0.0
    for k in range(i - n + 1, i + 1):
        ch = closes[k] - closes[k - 1]
        if ch > 0:
            gains += ch
        else:
            losses -= ch
    if losses == 0:
        return 100.0 if gains > 0 else 50.0
    rs = (gains / n) / (losses / n)
    return 100 - 100 / (1 + rs)


def signal_z(closes, vols, i, qqq_by_date, date):
    """只用 i 及之前数据合成方向分 z in 约[-1,1]。"""
    c = closes[i]
    mom5 = c / closes[i - 5] - 1
    ma20 = statistics.fmean(closes[i - 19:i + 1])
    ma5 = statistics.fmean(closes[i - 4:i + 1])
    ma_dist = c / ma20 - 1
    r = rsi(closes, i)
    # 相对强弱与市场环境（QQQ 当日及之前）
    rel5 = env_ma = env_mom = 0.0
    q = qqq_by_date.get(date)
    if q and q[0] >= 25:
        qc, qi = q[1], q[0]
        q_mom5 = qc[qi] / qc[qi - 5] - 1
        q_ma20 = statistics.fmean(qc[qi - 19:qi + 1])
        rel5 = mom5 - q_mom5
        env_ma = qc[qi] / q_ma20 - 1
        env_mom = q_mom5
    # 资金流代理：OBV 近5日方向 * 相对量能
    obv_chg = 0.0
    for k in range(i - 4, i + 1):
        obv_chg += (1 if closes[k] > closes[k - 1] else -1 if closes[k] < closes[k - 1] else 0) * vols[k]
    avg_vol = statistics.fmean(vols[i - 19:i + 1]) or 1.0
    rel_vol = vols[i] / avg_vol
    flow = clip(math.copysign(min(rel_vol, 2.0) / 2.0, obv_chg) if obv_chg else 0.0)
    z = (0.25 * clip(mom5 / 0.05)
         + 0.20 * clip(ma_dist / 0.05)
         + 0.05 * (1 if ma5 > ma20 else -1 if ma5 < ma20 else 0)
         + 0.20 * clip(rel5 / 0.05)
         + 0.10 * clip((r - 50) / 30)
         + 0.10 * clip(env_ma / 0.05)
         + 0.05 * clip(env_mom / 0.05)
         + 0.10 * flow)
    # 近20日日波动
    rets = [math.log(closes[k] / closes[k - 1]) for k in range(i - 19, i + 1)]
    daily_vol = min(0.06, max(0.005, statistics.pstdev(rets)))
    return z, daily_vol


def predict(z, daily_vol, close, h):
    prob = 50.0 + PROB_CAP[h] * math.tanh(1.2 * z)
    prob = max(2.0, min(98.0, prob))
    sigma_h = daily_vol * math.sqrt(h)
    mu = SHRINK * sigma_h * normsinv(prob / 100.0)
    return prob, close * math.exp(mu)


def new_bucket():
    return {"n": 0, "correct": 0, "up": 0, "ape": 0.0, "brier": 0.0,
            "predUpRet": [], "predDownRet": [],
            "cal": {k: {"n": 0, "predSum": 0.0, "up": 0}
                    for k in ["<40", "40-50", "50-60", "60-70", ">=70"]}}


def cal_key(prob):
    if prob < 40:
        return "<40"
    if prob < 50:
        return "40-50"
    if prob < 60:
        return "50-60"
    if prob < 70:
        return "60-70"
    return ">=70"


def add_sample(bucket, prob, exp_price, close, future_close):
    actual_up = future_close > close
    bucket["n"] += 1
    bucket["up"] += 1 if actual_up else 0
    if (prob > 50 and actual_up) or (prob < 50 and not actual_up):
        bucket["correct"] += 1
    bucket["ape"] += abs(exp_price - future_close) / future_close
    bucket["brier"] += (prob / 100.0 - (1 if actual_up else 0)) ** 2
    ret = future_close / close - 1
    (bucket["predUpRet"] if prob > 50 else bucket["predDownRet"]).append(ret)
    ck = bucket["cal"][cal_key(prob)]
    ck["n"] += 1
    ck["predSum"] += prob
    ck["up"] += 1 if actual_up else 0


def summarize(bucket):
    n = bucket["n"]
    if not n:
        return {"n": 0}
    return {
        "n": n,
        "accuracyPct": round(bucket["correct"] / n * 100, 2),
        "baseUpRatePct": round(bucket["up"] / n * 100, 2),
        "mapePct": round(bucket["ape"] / n * 100, 2),
        "brier": round(bucket["brier"] / n, 4),
        "avgRetWhenPredUpPct": round(statistics.fmean(bucket["predUpRet"]) * 100, 3)
                               if bucket["predUpRet"] else None,
        "avgRetWhenPredDownPct": round(statistics.fmean(bucket["predDownRet"]) * 100, 3)
                                 if bucket["predDownRet"] else None,
        "calibration": {k: {"n": v["n"],
                            "avgPredProbPct": round(v["predSum"] / v["n"], 1) if v["n"] else None,
                            "actualUpRatePct": round(v["up"] / v["n"] * 100, 1) if v["n"] else None}
                        for k, v in bucket["cal"].items()},
    }


def backtest_symbol(rows, qqq_by_date):
    dates = [r[0] for r in rows]
    closes = [r[1] for r in rows]
    vols = [r[2] for r in rows]
    if len(rows) < WARMUP + max(HORIZONS) + 10:
        return None, f"日线不足({len(rows)}根)"
    eval_start_date = (datetime.date.fromisoformat(dates[-1])
                       - datetime.timedelta(days=int(EVAL_YEARS * 365.25))).isoformat()
    buckets = {h: new_bucket() for h in HORIZONS}
    first_eval = last_eval = None
    for i in range(WARMUP, len(rows) - 1):
        if dates[i] < eval_start_date:
            continue
        z, dv = signal_z(closes, vols, i, qqq_by_date, dates[i])
        for h in HORIZONS:
            if i + h >= len(rows):
                continue
            prob, exp_price = predict(z, dv, closes[i], h)
            add_sample(buckets[h], prob, exp_price, closes[i], closes[i + h])
        if first_eval is None:
            first_eval = dates[i]
        last_eval = dates[i]
    # 买入持有：评估区间首个交易日收盘 -> 最后一根收盘
    bh = None
    if first_eval:
        i0 = dates.index(first_eval)
        bh = round((closes[-1] / closes[i0] - 1) * 100, 2)
    return {
        "bars": len(rows),
        "dataStart": dates[0], "dataEnd": dates[-1],
        "evalStart": first_eval, "evalEnd": last_eval,
        "buyHoldPct": bh,
        "horizons": {str(h): summarize(buckets[h]) for h in HORIZONS},
        "_buckets": buckets,
    }, None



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
    ap.add_argument("--force", action="store_true", help="run even on holiday/weekend or unchanged data")
    ap.add_argument("--no-publish", action="store_true")
    a = ap.parse_args()

    now_et = datetime.datetime.now(ET)
    if not a.force and (now_et.weekday() >= 5
                        or now_et.date().isoformat() in HOLIDAYS):
        log(f"US weekend/holiday (ET {now_et:%Y-%m-%d %H:%M}), skip")
        return 0

    series, failures = {}, {}
    for sym in SYMBOLS + BENCH:
        try:
            series[sym] = fetch_daily(sym)
            log(f"{sym} bars={len(series[sym])} {series[sym][0][0]}..{series[sym][-1][0]}")
        except urllib.error.HTTPError as e:
            failures[sym] = f"HTTP {e.code}"
            log(f"{sym} HTTP {e.code}")
            if e.code in (403, 429):
                log(f"Yahoo {e.code}: stop fetching remaining symbols this round")
                break
        except Exception as e:
            failures[sym] = f"{type(e).__name__}: {str(e)[:160]}"
            log(f"{sym} failed {failures[sym]}")
        time.sleep(1.0)  # 低频

    if "QQQ" not in series:
        log("QQQ baseline missing, abort (keep previous backtest.json)")
        return 2
    ok_syms = [s for s in SYMBOLS if s in series]
    if len(ok_syms) < 10:
        log(f"only {len(ok_syms)} symbols fetched, abort (keep previous backtest.json)")
        return 2

    q_rows = series["QQQ"]
    q_closes = [r[1] for r in q_rows]
    qqq_by_date = {r[0]: (i, q_closes) for i, r in enumerate(q_rows)}

    overall = {h: new_bucket() for h in HORIZONS}
    per_symbol, eval_starts, eval_ends, data_ends = {}, [], [], []
    for sym in ok_syms:
        result, err = backtest_symbol(series[sym], qqq_by_date)
        if err:
            failures[sym] = err
            log(f"{sym} backtest skipped: {err}")
            continue
        for h in HORIZONS:
            ob, sb = overall[h], result["_buckets"][h]
            ob["n"] += sb["n"]; ob["correct"] += sb["correct"]; ob["up"] += sb["up"]
            ob["ape"] += sb["ape"]; ob["brier"] += sb["brier"]
            ob["predUpRet"] += sb["predUpRet"]; ob["predDownRet"] += sb["predDownRet"]
            for k in ob["cal"]:
                for f in ("n", "predSum", "up"):
                    ob["cal"][k][f] += sb["cal"][k][f]
        del result["_buckets"]
        per_symbol[sym] = result
        eval_starts.append(result["evalStart"]); eval_ends.append(result["evalEnd"])
        data_ends.append(result["dataEnd"])

    if not per_symbol:
        log("no symbol backtested, abort (keep previous backtest.json)")
        return 2

    latest_data_end = max(data_ends)
    if not a.force and OUT.exists():
        try:
            prev = json.loads(OUT.read_text(encoding="utf-8"))
            if prev.get("dataEnd") == latest_data_end:
                log(f"data unchanged (end={latest_data_end}), skip republish")
                return 0
        except Exception:
            pass

    payload = {
        "note": "历史回测不代表未来，预测不计入评分；回测为可历史复现信号版，"
                "不含分析师目标价与Gamma/GEX（历史数据拿不到），与页面当前完整预测不完全相同",
        "method": "每个历史交易日只用当日及之前日线计算：近5日动量、20日均线位置、"
                  "RSI14、相对QQQ强弱、QQQ市场环境、量能/OBV资金流代理、近20日波动率；"
                  "方向合成后生成1/5/20日上涨概率与期望价，与实际未来涨跌对比；"
                  "系数事先固定、未用回测结果拟合；逐日滚动样本区间重叠，相邻样本不独立",
        "excludedSignals": ["分析师目标价（无历史序列）", "Gamma拐点/GEX（无历史序列）",
                            "暗池（无历史序列）", "期权IV/Put-Call（无历史序列）"],
        "source": "Yahoo Finance chart 日线（复权收盘），低频抓取",
        "generatedAtBeijing": datetime.datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S"),
        "evalStart": min(eval_starts), "evalEnd": max(eval_ends),
        "dataEnd": latest_data_end,
        "symbolsOk": sorted(per_symbol), "symbolsFailed": failures,
        "overall": {str(h): summarize(overall[h]) for h in HORIZONS},
        "symbols": per_symbol,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    for h in HORIZONS:
        s = payload["overall"][str(h)]
        log(f"overall {h}d n={s['n']} acc={s['accuracyPct']}% base={s['baseUpRatePct']}% "
            f"mape={s['mapePct']}% brier={s['brier']}")
    log(f"wrote {OUT.name}: symbols={len(per_symbol)} eval {payload['evalStart']}..{payload['evalEnd']}")
    if not a.no_publish:
        log("published: " + publish().replace("\n", " ")[:400])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
