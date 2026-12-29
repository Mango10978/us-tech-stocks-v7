#!/usr/bin/env python3
"""免费补充数据更新（低频，每交易日一次）：财报/IV期限/做空/宏观/新闻情绪。

数据源现状（2026-12-25 实测）：
- 财报日期+预期：Finnhub calendar/earnings 免费可用（下次财报日/时段/
  EPS与营收预期）；stock/earnings 免费可用（上次实际 vs 预期 surprise）。
  stock/eps-estimate、revenue-estimate 免费版 403，不重试。
- IV期限结构：Finnhub option-chain 403、Yahoo options 401、Cboe 403，
  均停用不绕过。改用 Obelion 公开页 SSR 摘要：最近到期与约1个月到期
  的 ATM IV（两点期限结构）、预期波动、Put/Call 量比与持仓比、Max Pain。
  IV 偏斜（skew）无免费公开源，明确标注未接入，不编造。
- 做空数据：FINRA 每日做空量公开文件（CNMS 合并口径）可用，
  算做空量占比与近20日均值偏离；空头仓位（short interest）双周数据
  无免费结构化接口，未接入。历史占比缓存本地 extra_cache/ 供验证。
- 宏观：FRED fredgraph CSV 本机网络超时；改用 Yahoo chart 日线
  ^TNX(10年期收益率) ^IRX(13周国债) ^VIX DX-Y.NYB(美元指数)。
- 新闻情绪：Finnhub news-sentiment 免费版 403；company-news 免费可用，
  用透明词典法对近7日标题自算情绪分（未历史验证，只作风险提示）。

模型使用（页面 JS，保守透明）：临近财报(≤5交易日)降置信度并扩大期望
区间；IV 极端/期限倒挂降置信度；重大新闻/情绪极端小幅调整概率
（≤±1个百分点且不突破回测校准上限）；做空异常只提示；宏观只作
环境说明与极端时降置信度。不宣称准确率提升。

历史验证（本脚本每日重算并写入 extra_data.json 的 validation）：
宏观（VIX/10年期变化/美元变化 vs QQQ 未来5/20日）与做空量占比
（vs 个股未来5日）可回测；IV/财报临近/新闻情绪无历史序列，未验证。
"""
import argparse, datetime, html as htmlmod, json, pathlib, re, statistics
import subprocess, sys, time
import urllib.error, urllib.parse, urllib.request
from zoneinfo import ZoneInfo

sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import add_surrogate_to_request, read_json_response

BASE = pathlib.Path.home() / "workspace" / "stock-web"
CACHE = BASE / "extra_cache"
LITEHOST = "/opt/hatch/bin/litehost-connector-cli"
PROJECT_ID = "94594e5e-77b3-4e0f-a15b-bfca3f5d0fa7"
SYMBOLS = ["NVDA", "AMD", "AVGO", "MU", "MRVL", "AAPL", "MSFT", "META", "NFLX", "AMZN",
           "GOOGL", "TSLA", "PLTR", "ARM", "SMCI", "COIN", "CRWD", "PANW", "ORCL", "QCOM"]
from trading_calendar import HOLIDAYS, EARLY_CLOSE  # 规则生成，勿硬编码
ET, BJ = ZoneInfo("America/New_York"), ZoneInfo("Asia/Shanghai")
OUT = BASE / "extra_data.json"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"}


def log(msg):
    line = f"{datetime.datetime.now(BJ).isoformat(timespec='seconds')} [extra] {msg}"
    print(line, flush=True)
    with open(BASE / "update.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused, verify the endpoint")


def finnhub(path):
    req = urllib.request.Request("https://finnhub.io/api/v1/" + path,
                                 headers={"Accept": "application/json"})
    add_surrogate_to_request(req, "custom.finnhub", allowed_hosts=["finnhub.io"])
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as resp:
        return read_json_response(resp)


def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def trading_days_between(start, end):
    """start 之后到 end（含 end）之间的交易日数；end<=start 返回 0。"""
    if end <= start:
        return 0
    n, d = 0, start
    while d < end:
        d += datetime.timedelta(days=1)
        if d.weekday() < 5 and d.isoformat() not in HOLIDAYS:
            n += 1
    return n


# ---------- 1) 财报日期 + 预期（Finnhub 免费） ----------
def fetch_earnings(today_et):
    out = {}
    frm = today_et.isoformat()
    to = (today_et + datetime.timedelta(days=150)).isoformat()
    for sym in SYMBOLS:
        entry = {}
        try:
            d = finnhub(f"calendar/earnings?symbol={sym}&from={frm}&to={to}")
            rows = [r for r in (d.get("earningsCalendar") or []) if r.get("date")]
            rows.sort(key=lambda r: r["date"])
            if rows:
                r = rows[0]
                ed = datetime.date.fromisoformat(r["date"][:10])
                entry.update({
                    "nextDate": r["date"][:10],
                    "hour": r.get("hour"),  # bmo 盘前 / amc 盘后
                    "quarter": r.get("quarter"), "year": r.get("year"),
                    "epsEstimate": r.get("epsEstimate"),
                    "revenueEstimate": r.get("revenueEstimate"),
                    "tradingDaysTo": trading_days_between(today_et, ed),
                })
        except urllib.error.HTTPError as e:
            log(f"earnings calendar {sym} HTTP {e.code}, stop earnings fetch")
            break
        except Exception as e:
            log(f"earnings calendar {sym} failed {type(e).__name__}: {str(e)[:150]}")
        time.sleep(0.25)
        try:
            d = finnhub(f"stock/earnings?symbol={sym}")
            if isinstance(d, list) and d:
                r = d[0]
                entry.update({
                    "lastPeriod": r.get("period"),
                    "lastEpsActual": r.get("actual"),
                    "lastEpsEstimate": r.get("estimate"),
                    "lastSurprisePct": (round(r["surprisePercent"], 1)
                                        if isinstance(r.get("surprisePercent"), (int, float)) else None),
                })
        except urllib.error.HTTPError as e:
            log(f"stock/earnings {sym} HTTP {e.code}, stop surprise fetch")
            out[sym] = entry or None
            break
        except Exception as e:
            log(f"stock/earnings {sym} failed {type(e).__name__}: {str(e)[:150]}")
        out[sym] = entry or None
        time.sleep(0.25)
    return out


# ---------- 2) IV 期限结构（Obelion 公开页摘要；偏斜无免费源） ----------
IV_PATTERNS = {
    "spot": r"is at \$([\d,]+\.\d+)",
    "updated": r"Updated ([A-Z][a-z]{2} \d{1,2}, [^<·]+?ET)",
    "near_iv": r"at-the-money implied volatility is ([\d.]+)% for ([A-Z][a-z]{2} \d{1,2}, \d{4}) \((\d+) days? out\)",
    "far_iv": r"For ([A-Z][a-z]{2} \d{1,2}, \d{4}) it is ([\d.]+)%",
    "exp_move": r"prices \w+ to move about \$([\d.]+) \(([\d.]+)%\) by ([A-Z][a-z]{2} \d{1,2}, \d{4})",
    "pc_vol": r"Put/call ratio: ([\d.]+) by volume, ([\d.]+) by open interest",
    "max_pain": r"Max pain: \$([\d,]+\.\d+) for ([A-Z][a-z]{2} \d{1,2}, \d{4})",
}


def fetch_iv():
    out = {}
    for sym in SYMBOLS:
        try:
            raw = http_get(f"https://obelion.net/options/{sym}", timeout=30).decode("utf-8", "replace")
            text = re.sub(r"<script.*?</script>", " ", raw, flags=re.S)
            text = htmlmod.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)))
            e = {"source": "Obelion公开页摘要（免费延迟）", "skew": None,
                 "skewNote": "IV偏斜无免费公开源，未接入"}
            m = re.search(IV_PATTERNS["updated"], text)
            if m:
                e["asOf"] = m.group(1).strip()
            m = re.search(IV_PATTERNS["near_iv"], text)
            if m:
                e["atmIvNearPct"] = float(m.group(1))
                e["nearExpiry"] = m.group(2)
                e["nearDaysOut"] = int(m.group(3))
            m = re.search(IV_PATTERNS["far_iv"], text)
            if m:
                e["farExpiry"] = m.group(1)
                e["atmIvFarPct"] = float(m.group(2))
            if e.get("atmIvNearPct") is not None and e.get("atmIvFarPct") is not None:
                e["termSlopePp"] = round(e["atmIvFarPct"] - e["atmIvNearPct"], 1)
            m = re.search(IV_PATTERNS["exp_move"], text)
            if m:
                e["expectedMoveUsd"] = float(m.group(1))
                e["expectedMovePct"] = float(m.group(2))
            m = re.search(IV_PATTERNS["pc_vol"], text)
            if m:
                e["putCallVolume"] = float(m.group(1))
                e["putCallOi"] = float(m.group(2))
            m = re.search(IV_PATTERNS["max_pain"], text)
            if m:
                e["maxPain"] = float(m.group(1).replace(",", ""))
            out[sym] = e if e.get("atmIvNearPct") is not None else None
            if out[sym] is None:
                log(f"iv {sym}: page ok but ATM IV not parsed")
        except urllib.error.HTTPError as e:
            log(f"iv obelion {sym} HTTP {e.code}, stop IV fetch")
            break
        except Exception as e:
            log(f"iv {sym} failed {type(e).__name__}: {str(e)[:150]}")
            out[sym] = None
        time.sleep(1.0)
    return out


# ---------- 3) 做空量（FINRA 每日公开文件 + 本地历史缓存） ----------
def fetch_short_history(today_et, back_calendar_days=150):
    CACHE.mkdir(exist_ok=True)
    cache_file = CACHE / "short_history.json"
    hist = {}
    if cache_file.exists():
        try:
            hist = json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            hist = {}
    want = []
    d = today_et
    while (today_et - d).days <= back_calendar_days:
        if d.weekday() < 5 and d.isoformat() not in HOLIDAYS and d.isoformat() not in hist:
            want.append(d)
        d -= datetime.timedelta(days=1)
    fetched = 0
    for d in want:
        url = f"https://cdn.finra.org/equity/regsho/daily/CNMSshvol{d:%Y%m%d}.txt"
        try:
            raw = http_get(url, timeout=30).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code == 404 or d.isoformat() in HOLIDAYS:
                hist[d.isoformat()] = {}  # 休市/未发布（FINRA节假日文件回403），记空避免反复抓
                continue
            log(f"finra short {d} HTTP {e.code}, stop short fetch")
            break
        except Exception as e:
            log(f"finra short {d} failed {type(e).__name__}: {str(e)[:120]}")
            continue
        day = {}
        for line in raw.splitlines()[1:]:
            parts = line.split("|")
            if len(parts) >= 5 and parts[1] in SYMBOLS:
                try:
                    sv, tv = float(parts[2]), float(parts[4])
                    if tv > 0:
                        day[parts[1]] = {"ratioPct": round(sv / tv * 100, 2),
                                         "shortVolume": int(sv), "totalVolume": int(tv)}
                except ValueError:
                    pass
        hist[d.isoformat()] = day
        fetched += 1
        time.sleep(0.3)
    # 只保留最近 200 天
    for k in sorted(hist)[:-200]:
        hist.pop(k, None)
    cache_file.write_text(json.dumps(hist, ensure_ascii=False), encoding="utf-8")
    log(f"finra short history: fetched {fetched} new day-files, cached days={len(hist)}")
    return hist


def short_summary(hist):
    dates = sorted([d for d, v in hist.items() if v])
    out = {}
    if not dates:
        return out
    latest = dates[-1]
    for sym in SYMBOLS:
        cur = hist[latest].get(sym)
        if not cur:
            out[sym] = None
            continue
        past = [hist[d][sym]["ratioPct"] for d in dates[:-1][-20:] if sym in hist[d]]
        avg = round(statistics.mean(past), 2) if past else None
        out[sym] = {
            "date": latest, "ratioPct": cur["ratioPct"],
            "shortVolume": cur["shortVolume"], "totalVolume": cur["totalVolume"],
            "avg20Pct": avg,
            "vsAvgPp": round(cur["ratioPct"] - avg, 2) if avg is not None else None,
            "source": "FINRA每日做空量（CNMS合并口径，T+1）",
            "note": "做空量占比≠空头仓位；空头仓位双周数据无免费接口，未接入",
        }
    return out


# ---------- 4) 宏观（Yahoo chart 日线；FRED 本机超时） ----------
MACRO = [("^TNX", "us10y", "10年期美债收益率", "%"),
         ("^IRX", "us3m", "13周国债收益率", "%"),
         ("^VIX", "vix", "VIX恐慌指数", ""),
         ("DX-Y.NYB", "dxy", "美元指数", "")]


def yahoo_daily(sym, rng="2y"):
    url = ("https://query2.finance.yahoo.com/v8/finance/chart/"
           + urllib.parse.quote(sym) + f"?range={rng}&interval=1d")
    d = json.loads(http_get(url, timeout=30))
    r = d["chart"]["result"][0]
    ts, closes = r["timestamp"], r["indicators"]["quote"][0]["close"]
    out = {}
    for t, c in zip(ts, closes):
        if c is not None:
            out[datetime.datetime.fromtimestamp(t, ET).date().isoformat()] = float(c)
    return out


def fetch_macro():
    series, items = {}, {}
    for sym, key, label, unit in MACRO:
        try:
            s = yahoo_daily(sym)
            series[key] = s
            dates = sorted(s)
            last = s[dates[-1]]
            def chg(n):
                return round(last - s[dates[-1 - n]], 3) if len(dates) > n else None
            items[key] = {"label": label, "unit": unit, "value": round(last, 3),
                          "date": dates[-1], "chg1d": chg(1), "chg5d": chg(5), "chg20d": chg(20)}
        except Exception as e:
            log(f"macro {sym} failed {type(e).__name__}: {str(e)[:150]}")
            items[key] = None
        time.sleep(0.5)
    curve = None
    if items.get("us10y") and items.get("us3m"):
        curve = round(items["us10y"]["value"] - items["us3m"]["value"], 3)
    macro = {"asOf": max([v["date"] for v in items.values() if v], default=None),
             "items": items, "curve10y3mPct": curve,
             "source": "Yahoo Finance日线（FRED本机网络超时，未用）",
             "note": "宏观只作市场环境说明；VIX≥25或10年期5日升≥20bp时页面小幅降置信度"}
    return macro, series


# ---------- 5) 新闻情绪（Finnhub company-news + 透明词典法自算） ----------
POS = ["beat", "beats", "surge", "surges", "upgrade", "upgraded", "record", "growth",
       "bullish", "raises", "raised", "strong", "wins", "partnership", "approval",
       "approved", "breakthrough", "rally", "soar", "soars", "jumps", "gains",
       "exceeds", "tops", "optimistic", "expansion", "deal", "launch", "buyback",
       "dividend", "outperform", "accelerat"]
NEG = ["miss", "misses", "plunge", "plunges", "downgrade", "downgraded", "lawsuit",
       "probe", "investigation", "recall", "cuts", "weak", "bearish", "falls",
       "drops", "slump", "warning", "layoff", "layoffs", "fraud", "ban", "tariff",
       "delay", "delays", "loss", "decline", "selloff", "sell-off", "crash",
       "antitrust", "subpoena", "hack", "breach", "halt", "bankruptcy", "short seller"]
MAJOR = ["earnings", "guidance", "lawsuit", "probe", "investigation", "fda",
         "merger", "acquisition", "downgrade", "upgrade", "recall", "fraud",
         "ban", "tariff", "layoff", "bankruptcy", "halt", "subpoena", "antitrust"]


def fetch_news(today_et):
    out = {}
    frm = (today_et - datetime.timedelta(days=7)).isoformat()
    to = today_et.isoformat()
    for sym in SYMBOLS:
        try:
            d = finnhub(f"company-news?symbol={sym}&from={frm}&to={to}")
            rows = d if isinstance(d, list) else []
            seen, pos, neg, major_hits, latest = set(), 0, 0, [], None
            for r in rows:
                head = (r.get("headline") or "").strip()
                if not head or head.lower() in seen:
                    continue
                seen.add(head.lower())
                low = head.lower()
                p = sum(1 for w in POS if w in low)
                n = sum(1 for w in NEG if w in low)
                pos += p
                neg += n
                hits = [w for w in MAJOR if w in low]
                if hits:
                    major_hits.extend(hits)
                ts = r.get("datetime") or 0
                if latest is None or ts > latest[0]:
                    latest = (ts, head, r.get("source"))
            total = pos + neg
            out[sym] = {
                "count7d": len(seen), "posHits": pos, "negHits": neg,
                "score": round((pos - neg) / total, 2) if total else 0.0,
                "majorEvent": bool(major_hits),
                "majorKeywords": sorted(set(major_hits))[:5],
                "latestHeadline": latest[1][:160] if latest else None,
                "latestSource": latest[2] if latest else None,
                "latestAtBeijing": (datetime.datetime.fromtimestamp(latest[0], BJ)
                                    .strftime("%Y-%m-%d %H:%M") if latest else None),
                "source": "Finnhub company-news近7日标题词典法自算（情绪接口免费版403）",
                "note": "词典法粗糙、未历史验证，只作风险提示",
            }
        except urllib.error.HTTPError as e:
            log(f"company-news {sym} HTTP {e.code}, stop news fetch")
            break
        except Exception as e:
            log(f"company-news {sym} failed {type(e).__name__}: {str(e)[:150]}")
            out[sym] = None
        time.sleep(0.25)
    return out


# ---------- 历史验证（宏观 + 做空量；其余无历史序列未验证） ----------
def fwd_returns(series, horizon):
    dates = sorted(series)
    return {dates[i]: (series[dates[i + horizon]] / series[dates[i]] - 1) * 100
            for i in range(len(dates) - horizon)}


def bucket_stats(pairs):
    if not pairs:
        return {"n": 0}
    vals = [v for _, v in pairs]
    return {"n": len(vals), "avgFwdPct": round(statistics.mean(vals), 2),
            "upRatePct": round(sum(1 for v in vals if v > 0) / len(vals) * 100, 1)}


def validate(macro_series, short_hist):
    val = {}
    # 宏观 vs QQQ
    try:
        qqq = yahoo_daily("QQQ")
        time.sleep(0.5)
        res = {}
        for horizon in (5, 20):
            fwd = fwd_returns(qqq, horizon)
            vix = macro_series.get("vix") or {}
            res[f"vix{horizon}d"] = {
                "vix>=20": bucket_stats([(d, fwd[d]) for d in fwd if vix.get(d, 0) >= 20]),
                "vix<20": bucket_stats([(d, fwd[d]) for d in fwd if d in vix and vix[d] < 20]),
            }
            tnx = macro_series.get("us10y") or {}
            tdates = sorted(tnx)
            chg5 = {tdates[i]: (tnx[tdates[i]] - tnx[tdates[i - 5]]) * 100
                    for i in range(5, len(tdates))}  # bp
            res[f"us10yChg5d_{horizon}d"] = {
                "up>=15bp": bucket_stats([(d, fwd[d]) for d in fwd if chg5.get(d, 0) >= 15]),
                "down<=-15bp": bucket_stats([(d, fwd[d]) for d in fwd if d in chg5 and chg5[d] <= -15]),
                "mid": bucket_stats([(d, fwd[d]) for d in fwd if d in chg5 and -15 < chg5[d] < 15]),
            }
            dxy = macro_series.get("dxy") or {}
            ddates = sorted(dxy)
            dchg5 = {ddates[i]: (dxy[ddates[i]] / dxy[ddates[i - 5]] - 1) * 100
                     for i in range(5, len(ddates))}
            res[f"dxyChg5d_{horizon}d"] = {
                "up>=1pct": bucket_stats([(d, fwd[d]) for d in fwd if dchg5.get(d, 0) >= 1]),
                "down<=-1pct": bucket_stats([(d, fwd[d]) for d in fwd if d in dchg5 and dchg5[d] <= -1]),
                "mid": bucket_stats([(d, fwd[d]) for d in fwd if d in dchg5 and -1 < dchg5[d] < 1]),
            }
        val["macro"] = {"target": "QQQ未来收益", "window": "近2年日线，逐日滚动样本重叠",
                        "results": res}
    except Exception as e:
        log(f"validate macro failed {type(e).__name__}: {str(e)[:150]}")
        val["macro"] = {"error": type(e).__name__}
    # 做空量占比 vs 个股未来5日
    try:
        dates = sorted([d for d, v in short_hist.items() if v])
        hi, lo, mid = [], [], []
        for sym in SYMBOLS:
            closes = yahoo_daily(sym)
            time.sleep(0.3)
            fwd = fwd_returns(closes, 5)
            ratios = [(d, short_hist[d][sym]["ratioPct"]) for d in dates if sym in short_hist[d]]
            for i in range(20, len(ratios)):
                d, ratio = ratios[i]
                if d not in fwd:
                    continue
                avg = statistics.mean(r for _, r in ratios[i - 20:i])
                dev = ratio - avg
                (hi if dev >= 5 else lo if dev <= -5 else mid).append((d, fwd[d]))
        val["shortVolume"] = {
            "target": "个股未来5日收益", "window": f"FINRA做空量缓存{len(dates)}个交易日×20只",
            "results": {"ratio>=avg20+5pp": bucket_stats(hi),
                        "ratio<=avg20-5pp": bucket_stats(lo),
                        "mid": bucket_stats(mid)}}
    except Exception as e:
        log(f"validate short failed {type(e).__name__}: {str(e)[:150]}")
        val["shortVolume"] = {"error": type(e).__name__}
    val["iv"] = "未验证：无免费IV历史序列"
    val["earnings"] = "未验证：无可靠历史财报日序列；只作事件风险降置信度"
    val["news"] = "未验证：无历史新闻情绪序列；词典法只作风险提示"
    return val


# ---------- 发布（与其它 updater 相同流程） ----------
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
    ap.add_argument("--skip-validation", action="store_true")
    a = ap.parse_args()

    now_et = datetime.datetime.now(ET)
    today_et = now_et.date()
    if not a.force and (now_et.weekday() >= 5 or today_et.isoformat() in HOLIDAYS):
        log(f"US weekend/holiday (ET {today_et}), skip")
        return 0

    earnings = fetch_earnings(today_et)
    iv = fetch_iv()
    short_hist = fetch_short_history(today_et)
    short = short_summary(short_hist)
    macro, macro_series = fetch_macro()
    news = fetch_news(today_et)
    validation = {} if a.skip_validation else validate(macro_series, short_hist)

    symbols = {}
    for sym in SYMBOLS:
        symbols[sym] = {"earnings": earnings.get(sym), "iv": iv.get(sym),
                        "short": short.get(sym), "news": news.get(sym)}
    cov = {k: sum(1 for s in SYMBOLS if symbols[s][k]) for k in
           ("earnings", "iv", "short", "news")}
    payload = {
        "generatedAtBeijing": datetime.datetime.now(BJ).strftime("%Y-%m-%d %H:%M"),
        "coverage": cov,
        "macro": macro,
        "symbols": symbols,
        "validation": validation,
        "modelUse": ("临近财报≤5交易日降置信度并扩大期望区间；IV极端/期限倒挂降置信度；"
                     "新闻情绪极端(词典分≥0.65或≤0)小幅调整概率(≤±0.5pp,不突破回测校准上限,重大事件词只提示)；"
                     "做空异常只提示；宏观只作环境说明,极端时降置信度。不宣称准确率提升。"),
        "sources": {
            "earnings": "Finnhub calendar/earnings + stock/earnings（免费）",
            "iv": "Obelion公开页ATM IV两点期限结构（免费延迟）；偏斜无免费源未接入",
            "short": "FINRA每日做空量CNMS文件；空头仓位无免费接口未接入",
            "macro": "Yahoo chart日线 ^TNX/^IRX/^VIX/DX-Y.NYB（FRED本机超时）",
            "news": "Finnhub company-news标题词典法自算（news-sentiment免费版403）",
        },
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                   encoding="utf-8")
    log(f"wrote extra_data.json coverage={cov} macro_asof={macro.get('asOf')}")
    if not a.no_publish:
        publish()
        log("published to Litehost (same URL)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
