#!/usr/bin/env python3
"""核心20只每日评分自动刷新 + 预测战绩统计。

- 每交易日收盘后（北京时间周二至周六 07:00，休市跳过）抓 Yahoo 日线
  OHLCV（核心20只+QQQ/SMH/VIXY，免费延迟，403/429 停本轮），结合
  darkpool_gex.json / extra_data.json 重算五项评分（环境/相对强弱/
  价格结构/期权结构/资金流，各 -1/0/+1）、近端支撑阻力、突破/回踩
  计划（触发/止损/目标/盈亏比/状态）、原始预测与 60 日走势。
  近端阻力取近10日高点区（非20日/60日极值，极值只作目标参考），
  触发价为满足站稳/企稳确认后才考虑的位置，不是自动买入价。
- 输出 scores.json（页面标注评分日期，旧 12-24 内嵌快照退役为兜底），
  含 prevScore 供前端“评分变化”提醒。
- 同时从 ai_predictions.db 统计各模型近30/90天已到期预测的准确率/
  Brier/样本数，输出 track_record.json；样本不足如实标注积累中。
- 发布：与其它 updater 相同的文件集（gzip 包装 JSON）发布同一 URL。
"""
import argparse, datetime, json, math, pathlib, sqlite3, statistics
import subprocess, sys, time, urllib.error, urllib.request
from zoneinfo import ZoneInfo

BASE = pathlib.Path.home() / "workspace" / "stock-web"
LITEHOST = "/opt/hatch/bin/litehost-connector-cli"
PROJECT_ID = "94594e5e-77b3-4e0f-a15b-bfca3f5d0fa7"
SYMBOLS = ["NVDA", "AMD", "AVGO", "MU", "MRVL", "AAPL", "MSFT", "META", "NFLX",
           "AMZN", "GOOGL", "TSLA", "PLTR", "ARM", "SMCI", "COIN", "CRWD",
           "PANW", "ORCL", "QCOM"]
BENCH = ["QQQ", "SMH", "VIXY"]
SEMI = {"NVDA", "AMD", "AVGO", "MU", "MRVL", "ARM", "SMCI", "QCOM"}
from trading_calendar import HOLIDAYS, EARLY_CLOSE  # 规则生成，勿硬编码
ET, BJ = ZoneInfo("America/New_York"), ZoneInfo("Asia/Shanghai")
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"}


def log(msg):
    line = f"{datetime.datetime.now(BJ).isoformat(timespec='seconds')} [scores] {msg}"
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


def fetch_chart(sym):
    """Yahoo 日线 OHLCV 6个月；返回 dict 或 None。403/429 抛 HTTPError 停轮。"""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}"
           "?range=6mo&interval=1d")
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=40) as r:
        data = json.load(r)
    res = ((data.get("chart") or {}).get("result") or [None])[0]
    if not res:
        return None
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    rows = []
    for i, ts in enumerate(res.get("timestamp") or []):
        c = (q.get("close") or [None] * (i + 1))[i]
        if not isinstance(c, (int, float)) or c <= 0:
            continue
        rows.append({
            "ts": ts, "close": float(c),
            "high": float(q["high"][i]) if isinstance((q.get("high") or [None])[i], (int, float)) else float(c),
            "low": float(q["low"][i]) if isinstance((q.get("low") or [None])[i], (int, float)) else float(c),
            "volume": float(q["volume"][i]) if isinstance((q.get("volume") or [None])[i], (int, float)) else 0.0,
        })
    return rows if len(rows) >= 60 else None


def rsi14(closes):
    if len(closes) < 15:
        return None
    gains = losses = 0.0
    for i in range(-14, 0):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    if losses == 0:
        return 100.0
    rs = (gains / 14) / (losses / 14)
    return 100 - 100 / (1 + rs)


def atr14(rows):
    trs = []
    for i in range(-14, 0):
        h, l, pc = rows[i]["high"], rows[i]["low"], rows[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return statistics.mean(trs) if trs else rows[-1]["close"] * 0.02


def pct(a, b):
    return (a / b - 1) * 100 if b else 0.0


def verdict(score):
    if score >= 4:
        return "强势观察 · 等待触发"
    if score >= 2:
        return "观察偏多"
    if score >= 0:
        return "观察"
    if score >= -2:
        return "偏弱观察"
    return "偏弱回避"


def analyze(sym, rows, bench, dg, ex, prev_score):
    closes = [r["close"] for r in rows]
    price, prev = closes[-1], closes[-2]
    ma20 = statistics.mean(closes[-20:])
    ma50 = statistics.mean(closes[-50:])
    mom5, mom20 = pct(price, closes[-6]), pct(price, closes[-21])
    rsi = rsi14(closes)
    hi60, hi10 = max(r["high"] for r in rows[-60:]), max(r["high"] for r in rows[-10:])
    lo10 = min(r["low"] for r in rows[-10:])
    atr = atr14(rows)
    # 近端阻力/支撑：近10日收盘高低区（盘中尖峰极值不作近端阻力，
    # 20/60日极值只作目标参考），均线作支撑参考
    resistance = max(max(closes[-10:]), price)
    support = min(closes[-10:])
    if ma20 < price:
        support = max(support, min(ma20, price * 0.995))
    support = min(support, price * 0.999)

    # 1 市场环境（QQQ 趋势/动量 + VIXY）
    q = bench["QQQ"]; qc = [r["close"] for r in q]
    q_ma20 = statistics.mean(qc[-20:]); q_mom20 = pct(qc[-1], qc[-21])
    vc = [r["close"] for r in bench["VIXY"]]
    v_mom5 = pct(vc[-1], vc[-6])
    env = 1 if (qc[-1] > q_ma20 and q_mom20 > -2 and v_mom5 < 5) else \
        -1 if (qc[-1] < statistics.mean(qc[-50:]) or q_mom20 < -5 or v_mom5 > 10) else 0
    # 2 相对强弱（20日超额，半导体对 SMH、其余对 QQQ）
    bc = [r["close"] for r in bench["SMH" if sym in SEMI else "QQQ"]]
    rel = mom20 - pct(bc[-1], bc[-21])
    rel_leg = 1 if rel > 3 else -1 if rel < -3 else 0
    # 3 价格结构
    pts = (1 if price > ma20 else -1) + (1 if ma20 > ma50 else -1) + \
          (1 if rsi is not None and 45 <= rsi <= 70 else -1 if rsi is not None and (rsi < 40 or rsi > 80) else 0) + \
          (1 if price >= hi60 * 0.92 else -1 if price <= hi60 * 0.80 else 0)
    struct = 1 if pts >= 2 else -1 if pts <= -2 else 0
    # 4 期权结构（GEX 符号/拐点 + Put/Call）
    gx = ((dg or {}).get("symbols", {}).get(sym) or {}).get("gex") or {}
    iv = ((ex or {}).get("symbols", {}).get(sym) or {}).get("iv") or {}
    opts = 0
    if gx.get("gammaSign") == "positive" and gx.get("gammaFlip") and price > gx["gammaFlip"]:
        opts += 1
    if gx.get("gammaSign") == "negative" or (gx.get("gammaFlip") and price < gx["gammaFlip"] * 0.98):
        opts -= 1
    pc = iv.get("putCallOi")
    if pc is not None and pc > 1.15:
        opts -= 1
    elif pc is not None and pc < 0.7:
        opts += 1
    opt_leg = 1 if opts >= 1 else -1 if opts <= -1 else 0
    # 5 资金流（OBV 20日方向 + 量比 + 暗池场外占比偏离）
    obv = 0.0; obv_hist = []
    for i in range(1, len(rows)):
        obv += rows[i]["volume"] if closes[i] > closes[i - 1] else \
            -rows[i]["volume"] if closes[i] < closes[i - 1] else 0
        obv_hist.append(obv)
    obv_up = obv_hist[-1] > obv_hist[-21] if len(obv_hist) >= 21 else False
    vol5 = statistics.mean([r["volume"] for r in rows[-5:]])
    vol20 = statistics.mean([r["volume"] for r in rows[-20:]]) or 1
    # 量比：最新交易日成交量 / 此前20日均量（不含当日，避免自含稀释）
    vol_prev20 = statistics.mean([r["volume"] for r in rows[-21:-1]]) or 1
    vol_ratio = rows[-1]["volume"] / vol_prev20 if rows[-1]["volume"] else None
    vol_label = ("放量" if vol_ratio and vol_ratio >= 1.5 else
                 "温和放量" if vol_ratio and vol_ratio >= 1.15 else
                 "缩量" if vol_ratio and vol_ratio <= 0.7 else "平量") if vol_ratio else None
    # 相对强弱统一对 QQQ（rel20 评分口径半导体对 SMH 不变，另给 QQQ 口径供展示/百分位）
    rel_qqq = mom20 - q_mom20
    dp = ((dg or {}).get("symbols", {}).get(sym) or {}).get("darkpool") or {}
    dp_dev = (dp.get("offExchangePct") or 0) - (dp.get("avg30dOffExchangePct") or 0) \
        if dp.get("offExchangePct") is not None else 0
    fund_pts = (1 if obv_up else -1) + (1 if dp_dev > 2 else -1 if dp_dev < -2 else 0) + \
               (1 if vol5 > vol20 * 1.15 and mom5 > 0 else -1 if vol5 > vol20 * 1.15 and mom5 < 0 else 0)
    fund = 1 if fund_pts >= 2 else -1 if fund_pts <= -2 else 0

    legs = [env, rel_leg, struct, opt_leg, fund]
    score = sum(legs)

    # 交易计划（触发需站稳/企稳确认；状态按最新收盘判断）
    def plan(kind, trigger, stop, t1, t2):
        rr = (t1 - trigger) / (trigger - stop) if trigger > stop else 0
        if price <= stop and abs(pct(trigger, price)) <= 8:
            status = "现价低于止损位，计划暂不适用"
        elif rr < 1.2:
            status = "不可用：盈亏比不足"
        elif kind == "突破" and price >= trigger:
            status = "已触及触发价，等站稳确认"
        elif kind == "回踩" and price <= trigger * 1.01:
            status = "已到回踩区，等企稳确认"
        else:
            status = f"未触发，距触发价 {abs(pct(trigger, price)):.1f}%"
        return [kind, round(trigger, 2), round(stop, 2), round(t1, 2),
                round(t2, 2), round(rr, 2), status]

    b_trig = resistance * 1.003
    b_stop = b_trig - 1.2 * atr
    # 目标以 ATR 度量并封顶，60日极值仅在近距离时作参考（防远端极值夸大盈亏比）
    b_t1 = min(max(hi60, b_trig + 1.0 * atr), b_trig + 2.5 * atr) \
        if hi60 > b_trig * 1.01 else b_trig + 1.8 * atr
    breakout = plan("突破", b_trig, b_stop, b_t1, b_trig + 4 * atr)
    p_trig = support * 1.002
    p_stop = support - 0.8 * atr
    p_t1 = max(resistance, p_trig + 1.2 * atr)
    pullback = plan("回踩", p_trig, p_stop, p_t1, min(max(hi60, p_t1 + atr), p_trig + 4 * atr))
    usable = [p for p in (breakout, pullback) if p[5] >= 1.2 and price > p[2]]
    chosen = max(usable, key=lambda p: p[5]) if usable else breakout

    # 原始预测（页面/本地模型再按回测校准收缩；此处只给原始概率与期望）
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(-20, 0)]
    sigma_d = statistics.pstdev(rets) if len(rets) > 1 else 0.02
    raw20 = 50 + score * 3.5 + max(-12, min(12, mom20)) * 0.4 + \
        max(-10, min(10, rel)) * 0.3 + ((rsi or 55) - 55) * 0.15
    pred = []
    conf_pct = 55 + abs(score) * 6
    pred.append(f"{'中高' if conf_pct >= 70 else '中'} {conf_pct}%")
    for h, scale in ((1, 0.35), (5, 0.65), (20, 1.0)):
        prob = max(15, min(92, 50 + (raw20 - 50) * scale))
        exp = price * (1 + (prob - 50) / 50 * sigma_d * math.sqrt(h) * 0.6)
        pred += [round(prob, 2), round(exp, 2)]

    return {
        "p": round(price, 2), "chg": round(pct(price, prev), 2),
        "ref": round(price, 2), "score": score, "prevScore": prev_score,
        "verdict": verdict(score),
        "plan": [chosen[0], chosen[1], chosen[2], chosen[3], chosen[6]],
        "legs": legs, "plans": [breakout, pullback],
        "pred": pred,
        "ind": [round(rsi, 1) if rsi is not None else None, round(ma20, 2),
                round(resistance, 2), round(support, 2)],
        "spark": [round(c, 2) for c in closes[-60:]],
        "mom20": round(mom20, 1), "rel20": round(rel, 1),
        "relQQQ20": round(rel_qqq, 1),
        "volRatio": round(vol_ratio, 2) if vol_ratio else None,
        "volLabel": vol_label,
    }


def track_record():
    """ai_predictions.db 已到期预测的近30/90天战绩（样本不足标注积累中）。"""
    db = BASE / "ai_predictions.db"
    today = datetime.datetime.now(ET).date()
    out = {"generatedAtBeijing": datetime.datetime.now(BJ).strftime("%Y-%m-%d %H:%M"),
           "models": {}, "note": "已到期预测统计；样本<30标注积累中，不代表未来"}
    if not db.exists():
        return out
    con = sqlite3.connect(db)
    models = [r[0] for r in con.execute(
        "SELECT DISTINCT model FROM predictions ORDER BY model")]
    for model in models:
        entry = {}
        for days in (30, 90):
            since = (today - datetime.timedelta(days=days)).isoformat()
            n, acc, brier = con.execute(
                "SELECT COUNT(*), AVG(CASE WHEN (prob>=50)=(actual_up=1) "
                "THEN 1.0 ELSE 0 END), AVG(brier) FROM predictions "
                "WHERE model=? AND actual_price IS NOT NULL AND pred_date>=?",
                (model, since)).fetchone()
            entry[f"d{days}"] = {
                "n": n or 0,
                "accuracyPct": round(acc * 100, 1) if acc is not None else None,
                "brier": round(brier, 3) if brier is not None else None,
            }
        entry["pending"] = con.execute(
            "SELECT COUNT(*) FROM predictions WHERE model=? AND actual_price IS NULL",
            (model,)).fetchone()[0]
        entry["total"] = con.execute(
            "SELECT COUNT(*) FROM predictions WHERE model=?", (model,)).fetchone()[0]
        out["models"][model] = entry
    con.close()
    return out


def publish():
    """分批发布（批次1主站，≤110KB/重试/日志）：统一委托 publish_lib。"""
    sys.path.insert(0, str(BASE))
    import publish_lib
    return publish_lib.publish_main()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="run even on holiday/weekend")
    ap.add_argument("--no-publish", action="store_true")
    ap.add_argument("--track-only", action="store_true",
                    help="only refresh track_record.json")
    a = ap.parse_args()
    now_et = datetime.datetime.now(ET)
    if not a.force and (now_et.weekday() >= 5 or
                        now_et.date().isoformat() in HOLIDAYS):
        log("US market closed (weekend/holiday), skip")
        return 0
    tr = track_record()
    (BASE / "track_record.json").write_text(
        json.dumps(tr, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    log(f"track_record.json models={list(tr['models'])}")
    if a.track_only:
        if not a.no_publish:
            log("published: " + publish().replace("\n", " ")[:200])
        return 0

    old = load_json("scores.json", {}) or {}
    old_syms = old.get("symbols") or {}
    dg = load_json("darkpool_gex.json", {})
    ex = load_json("extra_data.json", {})
    bench, data, last_ts = {}, {}, None
    try:
        for sym in BENCH + SYMBOLS:
            rows = fetch_chart(sym)
            if rows:
                if sym in BENCH:
                    bench[sym] = rows
                else:
                    data[sym] = rows
                    last_ts = max(last_ts or 0, rows[-1]["ts"])
            else:
                log(f"{sym}: no data")
            time.sleep(0.4)
    except urllib.error.HTTPError as e:
        log(f"Yahoo HTTP {e.code}, abort round keep old scores.json")
        return 1
    if len(bench) < len(BENCH) or len(data) < 15:
        log(f"insufficient data bench={len(bench)} symbols={len(data)}, keep old")
        return 1
    symbols = {}
    for sym in SYMBOLS:
        if sym in data:
            prev_score = (old_syms.get(sym) or {}).get("score")
            symbols[sym] = analyze(sym, data[sym], bench, dg, ex, prev_score)
        elif sym in old_syms:
            symbols[sym] = old_syms[sym]  # 单只失败保留旧行
            log(f"{sym}: keep old row")
    # RS 百分位：读预置池 universe.json 的 relQQQ20 分布（池内/行业内）；
    # 预置池 06:55 先更新、评分 07:00 后跑，口径同日；文件缺失/旧格式则留空不编造
    uni = load_json("universe.json", {}) or {}
    uni_rows = [r for r in (uni.get("rows") or []) if len(r) > 19 and isinstance(r[19], (int, float))]
    if uni_rows:
        pool_rels = sorted(r[19] for r in uni_rows)
        sector_of = {r[0]: r[2] for r in uni_rows}
        by_sector = {}
        for r in uni_rows:
            by_sector.setdefault(r[2], []).append(r[19])
        for sym, row in symbols.items():
            rel_q = row.get("relQQQ20")
            if rel_q is None:
                continue
            row["rsPctPool"] = round(100 * sum(1 for x in pool_rels if x <= rel_q) / len(pool_rels))
            sec = sector_of.get(sym)
            sec_rels = by_sector.get(sec) or []
            row["sector"] = sec
            row["rsPctSector"] = (round(100 * sum(1 for x in sec_rels if x <= rel_q) / len(sec_rels))
                                  if len(sec_rels) >= 5 else None)
    date = (datetime.datetime.fromtimestamp(last_ts, ET).date().isoformat()
            if last_ts else now_et.date().isoformat())
    out = {
        "date": date,
        "generatedAtBeijing": datetime.datetime.now(BJ).strftime("%Y-%m-%d %H:%M"),
        "count": len(symbols),
        "note": "每日收盘后重算五项评分/计划；近端阻力为近10日高点区，"
                "触发需站稳/企稳确认，非自动买入价，不构成投资建议",
        "symbols": symbols,
    }
    (BASE / "scores.json").write_text(
        json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    log(f"scores.json {len(symbols)} symbols date={date} "
        f"{(BASE / 'scores.json').stat().st_size} bytes")
    if not a.no_publish:
        log("published: " + publish().replace("\n", " ")[:200])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
