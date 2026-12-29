#!/usr/bin/env python3
"""Massive 免费 Basic 日终批量（主要历史源，2026-12-27 用户方案）。

grouped daily 1 次调用拉全市场日终 OHLCV（美东 20:15 后当日才开放，
此前拉最近已开放交易日），本地缓存 massive_daily.json（personal_only，
只进私人版加密包，公开版过滤）。维护本地历史序列 massive_history.json
（池内 546 只滚动 260 日）算 EMA9/20、RSI14、ATR14、RVOL、趋势评分。
5 次/分由 helper 自限流（13 秒间隔+预算+429 硬停）；失败保留旧数据
并标注，不模拟、不无限重试。Key 未修通前 status 如实 error。
"""
import importlib.util, json, pathlib, sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

BASE = pathlib.Path(__file__).resolve().parent
ET, BJ = ZoneInfo("America/New_York"), ZoneInfo("Asia/Shanghai")
OUT, HIST = BASE / "massive_daily.json", BASE / "massive_history.json"
sys.path.insert(0, str(BASE))
from trading_calendar import HOLIDAYS, EARLY_CLOSE  # 规则生成，勿硬编码


def helper():
    # Allow the old private connector location to be overridden on a new host.
    raw = __import__("os").environ.get(
        "MASSIVE_HELPER_PATH",
        "~/workspace/custom-connectors/custom.massive/bin/massive.py")
    p = pathlib.Path(raw).expanduser()
    if not p.is_file():
        raise FileNotFoundError(
            f"Massive helper not found: {p}; set MASSIVE_HELPER_PATH to the installed connector file")
    spec = importlib.util.spec_from_file_location("massive_helper", p)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load Massive helper: {p}")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


def latest_open_day(now_et):
    d = now_et.date()
    if now_et.hour * 60 + now_et.minute < 20 * 60 + 15:
        d -= timedelta(days=1)
    while d.weekday() >= 5 or d.isoformat() in HOLIDAYS:
        d -= timedelta(days=1)
    return d


def ema(vals, n):
    if len(vals) < n: return None
    k, e = 2 / (n + 1), sum(vals[:n]) / n
    for v in vals[n:]: e = v * k + e * (1 - k)
    return e


def rsi(closes, n=14):
    if len(closes) < n + 1: return None
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0); losses += max(-d, 0)
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains = (gains * (n - 1) + max(d, 0)) / n
        losses = (losses * (n - 1) + max(-d, 0)) / n
    if losses == 0: return 100.0
    return 100 - 100 / (1 + gains / losses)


def atr(rows, n=14):
    if len(rows) < n + 1: return None
    trs = []
    for i in range(1, len(rows)):
        h, l, pc = rows[i][2], rows[i][3], rows[i - 1][4]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    a = sum(trs[:n]) / n
    for t in trs[n:]: a = (a * (n - 1) + t) / n
    return a


def main():
    now_bj = datetime.now(BJ).isoformat(timespec="seconds")
    day = latest_open_day(datetime.now(ET))
    uni = json.loads((BASE / "universe.json").read_text())
    pool = {r[0] for r in uni.get("rows") or []}
    try:
        m = helper()
        out = m.cmd_grouped(day.isoformat(), m.DEFAULT_DAILY_BUDGET) \
            if hasattr(m, "cmd_grouped") else {"status": "error", "reason": "helper无grouped"}
    except Exception as e:
        out = {"status": "error", "reason": f"helper_load:{type(e).__name__}:{str(e)[:180]}"}
    if out.get("status") != "ok":
        prev = {}
        if OUT.exists():
            try: prev = json.loads(OUT.read_text())
            except Exception: pass
        prev["meta"] = {**(prev.get("meta") or {}), "status": out.get("status"),
                        "error": out.get("http") or out.get("reason"),
                        "lastAttemptBeijing": now_bj, "requestedDate": day.isoformat(),
                        "source": "Massive Stocks Basic free", "type": "日终",
                        "license": "personal_only"}
        OUT.write_text(json.dumps(prev, ensure_ascii=False))
        print(f"[massive] grouped {day} failed status={out.get('status')} "
              f"http={out.get('http')} 保留旧数据不模拟")
        return 1
    results = (out.get("data") or {}).get("results") or []
    hist = {}
    if HIST.exists():
        try: hist = json.loads(HIST.read_text())
        except Exception: hist = {}
    rows = {}
    for r in results:
        sym = r.get("T")
        if sym not in pool: continue
        bar = [day.isoformat(), r.get("o"), r.get("h"), r.get("l"),
               r.get("c"), r.get("v"), r.get("vw")]
        series = [b for b in hist.get(sym, []) if b[0] != day.isoformat()]
        series.append(bar); series = sorted(series)[-260:]
        hist[sym] = series
        closes = [b[4] for b in series if b[4] is not None]
        vols = [b[5] for b in series if b[5]]
        e9, e20, rs, at = ema(closes, 9), ema(closes, 20), rsi(closes), atr(series)
        rvol = vols[-1] / (sum(vols[-21:-1]) / 20) if len(vols) >= 21 else None
        score = 0
        if e9 and e20: score += 1 if e9 > e20 else -1
        if closes and e20: score += 1 if closes[-1] > e20 else -1
        if rs is not None: score += 1 if rs >= 55 else -1 if rs <= 45 else 0
        rows[sym] = {"date": day.isoformat(), "o": bar[1], "h": bar[2],
                     "l": bar[3], "c": bar[4], "v": bar[5], "vw": bar[6],
                     "ema9": e9, "ema20": e20, "rsi14": rs, "atr14": at,
                     "rvol": rvol, "trendScore": score,
                     "historyDays": len(series)}
    HIST.write_text(json.dumps(hist, ensure_ascii=False))
    OUT.write_text(json.dumps({
        "meta": {"status": "ok", "source": "Massive Stocks Basic free",
                 "type": "日终", "date": day.isoformat(),
                 "generatedAtBeijing": now_bj, "license": "personal_only",
                 "coverage": f"{len(rows)}/{len(pool)}",
                 "note": "当日bar美东20:15后开放；指标需历史积累，"
                         "不足时为null不编造；仅私人版展示"},
        "symbols": rows}, ensure_ascii=False))
    print(f"[massive] grouped {day} ok coverage {len(rows)}/{len(pool)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
