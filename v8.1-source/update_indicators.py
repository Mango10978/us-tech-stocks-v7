#!/usr/bin/env python3
"""技术指标 + 市场环境 + AI交易分析规则引擎（透明规则，非 LLM）。

- 数据源：Yahoo Finance chart 免费延迟行情（约15分钟延迟，休市为最近
  交易日数据）。核心20只 + 市场7项(SPY/QQQ/DIA/IWM/^VIX/SMH/XLK)抓
  日线6个月 + 盘中5分钟线(range=5d)算 VWAP；预置池546只抓日线6个月
  (分批并发+本地缓存，优先成交额大的热门股)，无盘中数据，VWAP 标暂无
  不编造。403/429 立即停本轮剩余请求，缺失用缓存/旧值并标注状态。
- 指标口径：EMA9/EMA20 为日线 EMA(SMA播种)；RSI14/ATR14 为 Wilder
  平滑(与 scores/universe 的简单14日 RSI 可能略有差异)；RVOL=最新日量/
  此前20日均量(盘中为当日累计量，未按时段折算，会偏低)；VWAP=最近
  交易日 9:30-16:00 ET 5分钟典型价(H+L+C)/3 量加权；成交额为估算
  (核心 VWAP×量，无 VWAP 时现价×量)，非交易所公布成交额。
- AI交易分析为透明规则打分(大盘环境/趋势EMA排列/VWAP位置/RSI/量比/
  突破位置，多条件共振才给多/空，否则观望)，非 LLM、非投资建议；
  「空」=偏空回避，不等于做空建议。参考买入价为止损/目标的规则参考
  锚点，非真实成交价、非自动买入价。参考买入区间：多=refBuy±0.25ATR
  (回踩分批带)；观望/空=[refBuy, refBuy+0.25ATR](触发/站回确认带，
  超上沿不追；空的区间是站回评估带、非买入带)。止损=参考价-1.5ATR
  与支撑位下0.3ATR 取较近者；目标1=参考价+1.5倍风险(近端阻力更近
  时先到阻力)，目标2=max(参考价+2.5倍风险, 目标1+0.8ATR)。
- 输出 indicators.json(核心20+市场7完整对象) 与
  universe_indicators.json(546只紧凑数组，价格相关字段为相对现价的
  千分比整数，见 fields 说明；买卖/观望条件用 meta.templates 模板+
  行内价位在前端生成，不逐行存文本以控体积)。本脚本不发布、不修改
  index.html/publish_lib.py/现有 updater；发布批次由父级决定。
- 缓存 indicators_cache.json：同 asOf 日期内复用(盘中核心默认10分钟、
  预置池默认240分钟，可 --force / --max-age-min 调整)。
"""
import argparse, concurrent.futures, datetime, json, math, pathlib, statistics
import sys, time, urllib.error, urllib.parse, urllib.request
from zoneinfo import ZoneInfo

BASE = pathlib.Path.home() / "workspace" / "stock-web"
CORE = ["NVDA", "AMD", "AVGO", "MU", "MRVL", "AAPL", "MSFT", "META", "NFLX",
        "AMZN", "GOOGL", "TSLA", "PLTR", "ARM", "SMCI", "COIN", "CRWD",
        "PANW", "ORCL", "QCOM"]
MARKET = ["SPY", "QQQ", "DIA", "IWM", "^VIX", "SMH", "XLK"]
from trading_calendar import HOLIDAYS, EARLY_CLOSE  # 规则生成，勿硬编码
ET, BJ = ZoneInfo("America/New_York"), ZoneInfo("Asia/Shanghai")
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"}
CACHE_P = BASE / "indicators_cache.json"
STOP = []  # 403/429 全局停轮标记


def log(msg):
    print(f"{datetime.datetime.now(BJ).isoformat(timespec='seconds')} "
          f"[indicators] {msg}", flush=True)


def load_json(name, default=None):
    p = BASE / name
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(name, obj):
    tmp = BASE / (name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")),
                   encoding="utf-8")
    tmp.replace(BASE / name)


def yahoo_sym(sym):
    return sym.replace(".", "-").replace("/", "-")


def fetch_chart(sym, rng, interval):
    """Yahoo chart；403/429 置 STOP 并返回 None。返回原始 result 或 None。"""
    if STOP:
        return None
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           + urllib.parse.quote(yahoo_sym(sym), safe="")
           + f"?range={rng}&interval={interval}")
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=35) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        log(f"chart {sym} HTTP {e.code}" + (" -> stop round" if e.code in (403, 429) else ""))
        if e.code in (403, 429):
            STOP.append(e.code)
        return None
    except Exception as e:
        log(f"chart {sym} failed: {type(e).__name__} {str(e)[:80]}")
        return None
    return ((data.get("chart") or {}).get("result") or [None])[0]


def daily_bars(res):
    """chart result -> [{date,open,high,low,close,volume}]，滤空收盘。"""
    if not res:
        return []
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    rows = []
    for i, ts in enumerate(res.get("timestamp") or []):
        def g(k):
            v = (q.get(k) or [None] * (i + 1))[i]
            return float(v) if isinstance(v, (int, float)) else None
        c = g("close")
        if c is None or c <= 0:
            continue
        rows.append({
            "date": datetime.datetime.fromtimestamp(ts, ET).date().isoformat(),
            "open": g("open") or c, "high": g("high") or c,
            "low": g("low") or c, "close": c, "volume": g("volume") or 0.0})
    # 同日重复 bar 只留最后一根
    dedup = {}
    for r in rows:
        dedup[r["date"]] = r
    return [dedup[d] for d in sorted(dedup)]


def vwap_5m(res):
    """最近交易日 9:30-16:00 ET 5m 典型价量加权 VWAP。返回 (vwap, date)。"""
    if not res:
        return None, None
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    by_day = {}
    for i, ts in enumerate(res.get("timestamp") or []):
        def g(k):
            v = (q.get(k) or [None] * (i + 1))[i]
            return float(v) if isinstance(v, (int, float)) else None
        h, l, c, v = g("high"), g("low"), g("close"), g("volume")
        if None in (h, l, c) or not v or v <= 0:
            continue
        dt = datetime.datetime.fromtimestamp(ts, ET)
        if not (datetime.time(9, 30) <= dt.time() <= datetime.time(16, 0)):
            continue
        day = dt.date().isoformat()
        pv, vol = by_day.get(day, (0.0, 0.0))
        by_day[day] = (pv + (h + l + c) / 3 * v, vol + v)
    if not by_day:
        return None, None
    day = max(by_day)
    pv, vol = by_day[day]
    return (pv / vol if vol > 0 else None), day


def ema(closes, n):
    if len(closes) < n:
        return None
    k = 2 / (n + 1)
    e = statistics.mean(closes[:n])
    for c in closes[n:]:
        e = c * k + e * (1 - k)
    return e


def rsi_wilder(closes, n=14):
    if len(closes) < n + 1:
        return None
    gains = [max(closes[i] - closes[i - 1], 0) for i in range(1, n + 1)]
    losses = [max(closes[i - 1] - closes[i], 0) for i in range(1, n + 1)]
    ag, al = statistics.mean(gains), statistics.mean(losses)
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    if al == 0:
        return 100.0
    return 100 - 100 / (1 + ag / al)


def atr_wilder(rows, n=14):
    if len(rows) < n + 1:
        return None
    trs = []
    for i in range(1, len(rows)):
        h, l, pc = rows[i]["high"], rows[i]["low"], rows[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    a = statistics.mean(trs[:n])
    for tr in trs[n:]:
        a = (a * (n - 1) + tr) / n
    return a


def compute_indicators(rows, vwap=None, vwap_date=None):
    """日线 rows(+可选VWAP) -> 指标 dict；数据不足返回 None。"""
    if len(rows) < 25:
        return None
    closes = [r["close"] for r in rows]
    price, prev = closes[-1], closes[-2]
    vols = [r["volume"] for r in rows]
    rvol = None
    if len(vols) >= 21 and vols[-1] > 0:
        base = statistics.mean(vols[-21:-1])
        if base > 0:
            rvol = vols[-1] / base
    e9, e20 = ema(closes, 9), ema(closes, 20)
    rsi_v, atr_v = rsi_wilder(closes), atr_wilder(rows)
    support = min(closes[-10:])
    if e20 and e20 < price:
        support = max(support, min(e20, price * 0.995))
    support = min(support, price * 0.999)
    return {
        "price": round(price, 2),
        "chgPct": round((price / prev - 1) * 100, 2),
        "prevClose": round(prev, 2),
        "vwap": round(vwap, 2) if vwap else None,
        "vwapDate": vwap_date,
        "ema9": round(e9, 2) if e9 else None,
        "ema20": round(e20, 2) if e20 else None,
        "rsi": round(rsi_v, 1) if rsi_v is not None else None,
        "atr": round(atr_v, 2) if atr_v else None,
        "rvol": round(rvol, 2) if rvol is not None else None,
        "vol": int(vols[-1]),
        "amtEst": int((vwap or price) * vols[-1]) if vols[-1] > 0 else None,
        "dayH": round(rows[-1]["high"], 2), "dayL": round(rows[-1]["low"], 2),
        "prevH": round(rows[-2]["high"], 2), "prevL": round(rows[-2]["low"], 2),
        "support": round(support, 2),
        "resistance": round(max(closes[-10:]), 2),
        "hi60": round(max(r["high"] for r in rows[-60:]), 2),
        "bars": len(rows), "asOf": rows[-1]["date"],
    }


# ---------- 市场环境 ----------
def market_env(mkt):
    """mkt: {sym: indicators}。返回环境 dict。"""
    def trend(sym):
        d = mkt.get(sym)
        if not d or not d.get("ema9") or not d.get("ema20"):
            return 0, "暂无"
        p, e9, e20 = d["price"], d["ema9"], d["ema20"]
        if p > e9 > e20:
            return 1, "多头排列"
        if p < e9 < e20:
            return -1, "空头排列"
        return 0, "纠缠/中性"
    qs, ql = trend("QQQ")
    ss, sl = trend("SPY")
    vix = (mkt.get("^VIX") or {}).get("price")
    vs = 0
    if vix is not None:
        vs = 1 if vix < 18 else 0 if vix <= 25 else -1 if vix <= 35 else -2
    score = qs + ss + vs
    label = ("强势" if score >= 2 else "偏强" if score == 1 else
             "中性" if score == 0 else "偏弱" if score == -1 else "弱势/避险")
    return {"label": label, "score": score,
            "qqqTrend": ql, "spyTrend": sl,
            "vix": vix, "vixScore": vs,
            "note": "环境分=QQQ趋势(-1/0/+1)+SPY趋势+VIX(<18:+1,18-25:0,"
                    "25-35:-1,>35:-2)；仅作规则引擎输入，非择时信号"}


# ---------- AI交易分析规则引擎 ----------
def ai_analysis(sym, d, env, market_status, stale):
    """透明规则打分 -> direction/trendStrength/参考价位/条件文本。"""
    p, e9, e20 = d["price"], d.get("ema9"), d.get("ema20")
    rsi, atr, rvol, vwap = d.get("rsi"), d.get("atr"), d.get("rvol"), d.get("vwap")
    if not e9 or not e20 or not atr or d.get("bars", 0) < 60:
        return {"direction": "观望", "trendStrength": 50, "score": 0,
                "refBuy": None, "buyLo": None, "buyHi": None, "stop": None,
                "target1": None, "target2": None,
                "riskReward": None,
                "buyCondition": "数据不足，暂不给参考价位",
                "sellCondition": "数据不足", "waitCondition": "等数据补齐再评估",
                "reasons": ["数据不足(<60根日线或指标缺失)"],
                "status": "数据不足"}
    score, reasons = 0, []
    # 1 大盘环境
    es = 1 if env["score"] >= 2 else -1 if env["score"] <= -2 else 0
    score += es
    reasons.append(f"大盘{env['label']}(环境分{env['score']:+d})")
    # 2 个股趋势 EMA 排列
    if p > e9 > e20:
        score += 2; reasons.append("价>EMA9>EMA20多头排列")
    elif p > e20 and e9 > e20:
        score += 1; reasons.append("价在EMA20上、EMA9>EMA20")
    elif p < e9 < e20:
        score -= 2; reasons.append("价<EMA9<EMA20空头排列")
    elif p < e20 and e9 < e20:
        score -= 1; reasons.append("价在EMA20下、EMA9<EMA20")
    else:
        reasons.append("EMA纠缠，趋势不明")
    confirm_up = confirm_down = False  # VWAP/放量/突破任一确认项
    # 3 VWAP 位置（无盘中数据不计分、不编造）
    if vwap:
        if p > vwap:
            score += 1; confirm_up = True; reasons.append("站上VWAP")
        else:
            score -= 1; confirm_down = True; reasons.append("VWAP下方")
    else:
        reasons.append("VWAP暂无(无盘中数据，不计分)")
    # 4 RSI
    if rsi is not None:
        if 45 <= rsi <= 68:
            score += 1; reasons.append(f"RSI{rsi:.0f}中性偏强")
        elif rsi > 75:
            score -= 1; reasons.append(f"RSI{rsi:.0f}过热，追高风险")
        elif rsi < 35:
            score -= 1; reasons.append(f"RSI{rsi:.0f}弱势区")
        else:
            reasons.append(f"RSI{rsi:.0f}中性")
    # 5 成交量/RVOL 与当日方向
    if rvol is not None:
        if rvol >= 1.2 and d["chgPct"] > 0:
            score += 1; confirm_up = True; reasons.append(f"放量上涨(量比{rvol:.2f})")
        elif rvol >= 1.2 and d["chgPct"] < 0:
            score -= 1; confirm_down = True; reasons.append(f"放量下跌(量比{rvol:.2f})")
        elif rvol < 0.6:
            reasons.append(f"缩量(量比{rvol:.2f})，确认不足")
        else:
            reasons.append(f"量比{rvol:.2f}")
    # 6 突破/位置
    trigger = max(d["resistance"], d["prevH"]) * 1.001
    if p >= trigger and (rvol or 0) >= 1.0:
        score += 1; confirm_up = True; reasons.append("放量突破近端阻力/昨高")
    elif p < d["prevL"] and (rvol or 0) >= 1.2:
        score -= 1; confirm_down = True; reasons.append("放量跌破昨低")
    elif d["resistance"] - p < 0.3 * atr and p < trigger:
        reasons.append("逼近近端阻力，未突破不追")

    # 多条件共振：总分达标外还须 VWAP/放量/突破至少一项确认，
    # 光靠大盘+趋势+RSI（缩量日常见）只给观望
    direction = "观望"
    if (score >= 4 and confirm_up and p > e20 and env["score"] >= -1
            and (rsi or 0) <= 78):
        direction = "多"
    elif score <= -4 and confirm_down and p < e20:
        direction = "空"
    elif score >= 4 and not confirm_up:
        reasons.append("分数达标但无VWAP/放量/突破确认，观望等确认")
    strength = int(round(max(3, min(97, 50 + score * 7))))

    # 参考价位（规则锚点，非真实成交价）
    if direction == "多":
        anchor = max(e9, vwap or 0)
        ref = p if p <= anchor + 0.5 * atr else anchor + 0.3 * atr
        ref = min(ref, p)
    elif direction == "空":
        ref = e20 * 1.001  # 站回 EMA20 才重新评估，非买入价
    else:
        ref = trigger if p >= e20 else e20 * 1.001
    stop_a = ref - 1.5 * atr
    stop_b = d["support"] - 0.3 * atr
    stop = max(stop_a, stop_b) if stop_b < ref - 0.4 * atr else stop_a
    stop = min(stop, ref - 0.3 * atr)
    risk = ref - stop
    t1 = ref + 1.5 * risk
    if ref + 0.3 * atr < d["resistance"] < t1:
        t1 = d["resistance"]  # 近端阻力先到，先减仓
    t2 = max(ref + 2.5 * risk, t1 + 0.8 * atr)
    rr = (t1 - ref) / risk if risk > 0 else None

    f = lambda x: f"{x:.2f}"
    if direction == "多":
        buy = (f"回踩{f(ref)}附近企稳且不破"
               + ("VWAP/EMA9" if vwap else "EMA9")
               + f"、量比≥1.0可分批；放量站稳{f(trigger)}也可跟随")
    elif direction == "空":
        buy = f"偏空回避，不接飞刀；收盘站回EMA20({f(e20)})且量比放大才重新评估"
    else:
        buy = (f"放量(量比≥1.2)站稳{f(ref)}，或回踩支撑{f(d['support'])}"
               f"企稳后再评估；未触发不追")
    sell = (f"跌破止损{f(stop)}离场；收盘破EMA20({f(e20)})且放量减仓；"
            f"到目标1({f(t1)})先减仓、目标2({f(t2)})再减")
    wait = "大盘转弱或VIX>28、量比<0.7无确认、价格远离EMA9超1ATR时观望"
    status = "正常"
    if stale:
        direction, status = "观望", "数据过期，方向已降为观望"
        wait = "数据过期，等更新后再评估；" + wait
    elif market_status == "休市":
        status = "休市·最近交易日数据，下一交易日开盘需重新确认"
    # 参考买入区间按最终方向定义（过期降观望后按观望口径）
    if direction == "多":
        buy_lo, buy_hi = ref - 0.25 * atr, ref + 0.25 * atr
    else:  # 观望=触发确认带；空=站回EMA20评估带（非买入带）
        buy_lo, buy_hi = ref, ref + 0.25 * atr
    return {"direction": direction, "trendStrength": strength, "score": score,
            "refBuy": round(ref, 2),
            "buyLo": round(buy_lo, 2), "buyHi": round(buy_hi, 2),
            "stop": round(stop, 2),
            "target1": round(t1, 2), "target2": round(t2, 2),
            "riskReward": round(rr, 2) if rr else None,
            "buyCondition": buy, "sellCondition": sell, "waitCondition": wait,
            "reasons": reasons, "status": status,
            "refNote": "参考价为规则锚点(回踩/触发/站回位)，非真实成交价；"
                       "区间:多=ref±0.25ATR回踩带,观望/空=[ref,ref+0.25ATR]"
                       "触发/站回确认带(空为评估带非买入带)"}


# ---------- 时间/状态 ----------
def market_status(now_et):
    d = now_et.date()
    if d.weekday() >= 5 or d.isoformat() in HOLIDAYS:
        return "休市"
    t = now_et.time()
    if datetime.time(4, 0) <= t < datetime.time(9, 30):
        return "盘前"
    if datetime.time(9, 30) <= t < datetime.time(16, 0):
        return "盘中"
    if datetime.time(16, 0) <= t < datetime.time(20, 0):
        return "盘后"
    return "休市"


def expected_last_trading_day(now_et):
    d = now_et.date()
    if market_status(now_et) in ("盘中", "盘后"):
        return d.isoformat()
    d -= datetime.timedelta(days=1)
    while d.weekday() >= 5 or d.isoformat() in HOLIDAYS:
        d -= datetime.timedelta(days=1)
    return d.isoformat()


# ---------- 抓取+缓存 ----------
def fetch_one(sym, with_vwap):
    res = fetch_chart(sym, "6mo", "1d")
    rows = daily_bars(res)
    if not rows:
        return None
    vwap = vdate = None
    if with_vwap and sym != "^VIX":
        time.sleep(0.25)
        vwap, vdate = vwap_5m(fetch_chart(sym, "5d", "5m"))
    return compute_indicators(rows, vwap, vdate)


def get_indicators(symbols, with_vwap, cache, expected, max_age_min, force):
    """返回 {sym: (indicators, from_cache)}。403/429 停剩余抓取。"""
    out, todo = {}, []
    now = time.time()
    for sym in symbols:
        c = cache.get(sym) or {}
        if (not force and c.get("asOf") == expected and c.get("data")
                and (with_vwap == bool(c.get("withVwap")))
                and now - c.get("fetchedAt", 0) < max_age_min * 60):
            out[sym] = (c["data"], True)
        else:
            todo.append(sym)
    log(f"{'core/market' if with_vwap else 'universe'}: cache hit "
        f"{len(out)}, fetch {len(todo)}")
    def one(sym):
        if STOP:
            return sym, None
        d = fetch_one(sym, with_vwap)
        time.sleep(0.15)
        return sym, d
    with concurrent.futures.ThreadPoolExecutor(4) as ex:
        for sym, d in ex.map(one, todo):
            if d:
                out[sym] = (d, False)
                cache[sym] = {"asOf": d["asOf"], "fetchedAt": time.time(),
                              "withVwap": with_vwap, "data": d}
    # 抓不到的用旧缓存兜底（标注旧数据）
    for sym in symbols:
        if sym not in out and (cache.get(sym) or {}).get("data"):
            out[sym] = (cache[sym]["data"], True)
    return out


def universe_priority():
    """预置池代码按成交额估算降序（热门优先）；读 universe.json+量历史。"""
    uni = load_json("universe.json", {}) or {}
    rows = uni.get("rows") or []
    volh = load_json("universe_vol_history.json", {}) or {}
    scored = []
    for r in rows:
        sym, price = r[0], r[4] or 0
        vols = (volh.get(sym) or {}).get("vols") or []
        amt = price * (vols[-1] if vols else 0)
        scored.append((-amt, sym))
    return [s for _, s in sorted(scored)], {r[0]: r for r in rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="忽略缓存全量重抓")
    ap.add_argument("--publish", action="store_true",
                    help="生成后发布两批（publish_lib.publish_all）")
    ap.add_argument("--core-only", action="store_true")
    ap.add_argument("--universe-only", action="store_true")
    ap.add_argument("--limit", type=int, default=0,
                    help="预置池最多抓取只数(热门优先，0=全部)")
    ap.add_argument("--max-age-min", type=int, default=0,
                    help="缓存复用分钟数(0=默认:核心盘中10/其余240)")
    args = ap.parse_args()

    now_et = datetime.datetime.now(ET)
    now_bj = datetime.datetime.now(BJ)
    status = market_status(now_et)
    expected = expected_last_trading_day(now_et)
    cache = load_json("indicators_cache.json", {}) or {}
    core_age = args.max_age_min or (10 if status == "盘中" else 240)
    uni_age = args.max_age_min or 240
    log(f"market={status} expectedAsOf={expected} ET={now_et:%Y-%m-%d %H:%M}")

    # 核心+市场（始终抓，市场环境是预置池规则引擎输入）
    cm = get_indicators(CORE + MARKET, True, cache, expected, core_age, args.force)
    mkt = {s: cm[s][0] for s in MARKET if s in cm}
    env = market_env(mkt)
    log(f"env={env['label']} score={env['score']} vix={env['vix']}")

    def pack(sym):
        if sym not in cm:
            return {"sym": sym, "status": "暂无数据", "src": "Yahoo chart",
                    "asOf": None, "ai": None}
        d, cached = cm[sym]
        stale = d["asOf"] < expected
        item = {"sym": sym, **d,
                "src": "Yahoo chart日线6mo" + ("+5m" if sym != "^VIX" else ""),
                "delay": "免费延迟约15分钟" if status == "盘中" else "休市/非盘中为最近交易日数据",
                "status": "缓存旧数据" if cached and stale else "正常"}
        if cached:
            item["cached"] = True  # 同asOf缓存复用,数据仍为最新交易日
        if sym == "^VIX":
            item["vwapNote"] = "VIX无成交量，VWAP/量比/成交额暂无"
            item["ai"] = None
            item["aiNote"] = "VIX仅作市场环境参考，不给交易方向"
        else:
            item["ai"] = ai_analysis(sym, d, env, status, stale)
        return item

    meta = {
        "generatedAt": now_bj.isoformat(timespec="seconds"),
        "generatedAtET": now_et.isoformat(timespec="seconds"),
        "source": "Yahoo Finance chart免费延迟行情(日线6mo;核心+市场另加5m算VWAP)",
        "delay": "盘中约15分钟延迟；休市为最近交易日收盘数据",
        "marketStatus": status, "asOfDate": expected,
        "env": env,
        "rules": "透明规则打分:大盘环境(-1/0/+1)+EMA趋势(-2..+2)+VWAP(-1/0/+1,"
                 "无盘中数据不计)+RSI(-1/0/+1)+量比方向(-1/0/+1)+突破位置(-1/0/+1);"
                 "总分≥4且价>EMA20且有VWAP/放量/突破确认才多,≤-4且价<EMA20"
                 "且有确认才空,否则观望;"
                 "trendStrength=50+总分×7(50中性,>50偏多);止损=参考价-1.5ATR与"
                 "支撑下0.3ATR取近者,目标1=+1.5倍风险(近端阻力更近则取阻力),"
                 "目标2=max(+2.5倍风险,目标1+0.8ATR);买入区间:多=ref±0.25ATR,"
                 "观望/空=[ref,ref+0.25ATR]触发/站回确认带",
        "indicatorNotes": "EMA9/20为日线EMA;RSI14/ATR14为Wilder平滑(与scores/"
                          "universe简单14日RSI可能差数点,同页展示需标注口径);"
                          "RVOL=最新日量/此前20日均量,盘中为当日累计未折算、"
                          "提前收盘日(如12-24)量比天然偏低;VWAP为最近交易日"
                          "9:30-16:00ET的5分钟典型价量加权;成交额为估算",
        "disclaimer": "规则引擎参考，非LLM、非投资建议；「空」=偏空回避非做空建议；"
                      "参考买入价为规则锚点非真实成交价；成交额为估算",
    }
    if not args.universe_only:
        core_items = {s: pack(s) for s in CORE}
        mkt_items = {s: pack(s) for s in MARKET}
        ok = sum(1 for v in core_items.values() if v.get("price"))
        mok = sum(1 for v in mkt_items.values() if v.get("price"))
        meta["coverage"] = {"core": f"{ok}/{len(CORE)}", "market": f"{mok}/{len(MARKET)}"}
        write_json("indicators.json",
                   {"meta": meta, "core": core_items, "market": mkt_items})
        log(f"indicators.json core {ok}/{len(CORE)} market {mok}/{len(MARKET)}")

    if not args.core_only:
        prio, uni_rows = universe_priority()
        fetch_list = [s for s in prio if s not in cm]
        if args.limit:
            fetch_list = fetch_list[:args.limit]
        uni = get_indicators(fetch_list, False, cache, expected, uni_age, args.force)
        for s in prio:  # 核心/市场已抓的复用（含 VWAP 版，行内不存 VWAP）
            if s in cm:
                uni[s] = cm[s]
        rows, counts = [], {"ok": 0, "stale": 0, "partial": 0, "missing": 0}
        for sym in sorted(prio):
            entry = uni.get(sym)
            if entry and entry[0].get("price"):
                d, cached = entry
                stale = d["asOf"] < expected
                ai = ai_analysis(sym, d, env, status, stale)
                p = d["price"]
                pm = lambda x: None if x is None else int(round((x / p - 1) * 1000))
                st = 1 if stale else 0
                counts["stale" if stale else "ok"] += 1
                row = [sym, int(round(p * 100)), pm(d["ema9"]), pm(d["ema20"]),
                       None if d["rsi"] is None else int(round(d["rsi"])),
                       None if d["atr"] is None else int(round(d["atr"] / p * 1000)),
                       None if d["rvol"] is None else int(round(d["rvol"] * 100)),
                       int(round(d["vol"] / 10000)),
                       pm(d["dayH"]), pm(d["dayL"]), pm(d["prevH"]), pm(d["prevL"]),
                       {"多": 1, "观望": 0, "空": -1}[ai["direction"]],
                       ai["trendStrength"],
                       pm(ai["refBuy"]), pm(ai["stop"]), pm(ai["target1"]),
                       pm(ai["buyLo"]), pm(ai["buyHi"]), pm(ai["target2"]),
                       None if ai["riskReward"] is None
                       else int(round(ai["riskReward"] * 100))]
                if st:  # status=0(正常)省略尾字段控体积，前端缺省按0
                    row.append(st)
                rows.append(row)
            elif sym in uni_rows:
                # 抓取失败兜底：只用 universe.json 已有价/RSI/量比，其余标暂无
                r = uni_rows[sym]
                counts["partial"] += 1
                rows.append([sym, int(round((r[4] or 0) * 100)), None, None,
                             r[8], None,
                             None if r[22] is None else int(round(r[22] * 100)),
                             None, None, None, None, None, 0, 50,
                             None, None, None, None, None, None, None, 2])
            else:
                counts["missing"] += 1
                rows.append([sym] + [None] * 20 + [3])
        umeta = {k: meta[k] for k in ("generatedAt", "source", "delay",
                                      "marketStatus", "asOfDate", "disclaimer")}
        umeta["env"] = {k: env[k] for k in ("label", "score", "vix",
                                            "qqqTrend", "spyTrend")}
        umeta["rules"] = ("同indicators.json规则;预置池无VWAP项,多/空须放量或"
                          "突破确认;buyLo/buyHi/target2/rr100均规则引擎算好落盘"
                          "(rr100=盈亏比×100=(target1-refBuy)/(refBuy-stop)×100,"
                          "target2=max(refBuy+2.5×风险,target1+0.8ATR));"
                          "买入区间:多=ref±0.25ATR回踩带,观望/空=[ref,ref+0.25ATR]"
                          "触发/站回确认带(空为评估带非买入带)")
        umeta["coverage"] = {"universe": f"{counts['ok'] + counts['stale']}/{len(prio)}",
                             **counts}
        umeta["vwapNote"] = "预置池无盘中数据，VWAP暂无不编造；规则打分不含VWAP项"
        umeta["amtNote"] = "成交额估算=volWan×10000×现价(前端计算)，非交易所公布值"
        # 模板占位符由前端按 dir 选模板并代入行内实际价位
        umeta["templates"] = {
            "buy多": "回踩买入区间{buyLo}–{buyHi}企稳且不破EMA9({ema9})、量比≥1.0可分批；放量站稳{refBuy}也可跟随",
            "buy观望": "放量(量比≥1.2)站稳触发区{buyLo}–{buyHi}后再评估，未触发不追、超{buyHi}不追",
            "buy空": "偏空回避，不接飞刀；收盘站回EMA20({ema20})并站稳评估区{buyLo}–{buyHi}且量比放大才重新评估",
            "sell": "跌破止损{stop}离场；收盘破EMA20({ema20})且放量减仓；到目标1({target1})先减仓、目标2({target2})再减",
            "wait": "大盘转弱或VIX>28、量比<0.7无确认、价格远离EMA9({ema9})超1ATR时观望",
        }
        fields = ["symbol", "priceCents", "ema9‰", "ema20‰", "rsi14", "atr‰",
                  "rvol100", "volWan", "dayH‰", "dayL‰", "prevH‰", "prevL‰",
                  "dir(1多/0观望/-1空)", "trendStrength", "refBuy‰", "stop‰",
                  "target1‰", "buyLo‰", "buyHi‰", "target2‰", "rr100",
                  "status(省略=0正常/1旧/2部分缺失/3暂无)"]
        umeta["fieldNote"] = ("‰=相对现价千分比,价位=现价×(1+‰/1000);"
                              "priceCents=现价×100;rvol100=量比×100;"
                              "volWan=量/万股;atr‰=ATR/现价×1000;"
                              "trendStrength 50中性>50偏多;rr100=盈亏比×100")
        write_json("universe_indicators.json",
                   {"meta": umeta, "fields": fields, "rows": rows})
        log(f"universe_indicators.json rows={len(rows)} {counts}")

    write_json("indicators_cache.json", cache)
    if STOP:
        log(f"stopped by HTTP {STOP[0]}, remaining symbols used cache/fallback")
    if args.publish:
        sys.path.insert(0, str(BASE))
        import publish_lib
        print(publish_lib.publish_all())
    log("done")


if __name__ == "__main__":
    main()
