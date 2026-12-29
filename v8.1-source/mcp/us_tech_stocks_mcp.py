#!/usr/bin/env python3
"""Read-only MCP server for the US tech-stock analysis system.

Transport: MCP over stdio (newline-delimited JSON-RPC 2.0).
Data:      public static JSON published by the analysis site
             main: https://us-tech-stocks.litepage.site/<name>.json
             data: https://us-tech-stocks-data.litepage.site/<name>.json
           Published files are wrapped as {"gz": "<base64 gzip JSON>"};
           this server unwraps them (plain JSON is also accepted). The
           fetch/unwrap logic and the data-caliber notes mirror the
           existing read-only connector
           ~/workspace/custom-connectors/custom.us-tech-stocks/bin/us_tech_stocks.py
           so both interfaces report identical scope/delay wording.

Guarantees:
  * Read-only. No trading, ordering, account or write tools exist.
  * No credentials. Only public, unauthenticated JSON is fetched (GET).
  * No fabrication. Symbols outside the analysed pools, and the
    indicators / ai_analysis tools when indicators.json has not been
    published, return an explicit error instead of invented data.
  * Prices are free-tier delayed quotes or daily closes, never real-time;
    every result carries meta{asOf, source, delay, scope}.

This is a *local* stdio server: it runs on the machine of whoever starts
it and fetches the public JSON itself. The static site does not host an
online MCP endpoint.

Environment variables (optional):
  US_TECH_STOCKS_MAIN_URL        override main-site base URL
  US_TECH_STOCKS_DATA_URL        override data-site base URL
  US_TECH_STOCKS_CACHE_TTL       cache seconds per file (default 60)
  US_TECH_STOCKS_INDICATORS_PATH local indicators.json to read before
                                 trying the published URL
"""
import base64
import gzip
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

SERVER_NAME = "us-tech-stocks"
SERVER_VERSION = "1.0.0"
DEFAULT_PROTOCOL = "2024-11-05"
SUPPORTED_PROTOCOLS = ("2024-11-05", "2025-03-26", "2025-06-18")

MAIN = os.environ.get("US_TECH_STOCKS_MAIN_URL",
                      "https://us-tech-stocks.litepage.site").rstrip("/")
DATA = os.environ.get("US_TECH_STOCKS_DATA_URL",
                      "https://us-tech-stocks-data.litepage.site").rstrip("/")
FILES = {
    "prices": MAIN, "scores": MAIN, "ai_models": MAIN, "track_record": MAIN,
    "darkpool_gex": MAIN, "extra_data": MAIN, "analyst_targets": MAIN,
    "backtest": MAIN, "universe": DATA, "symbols": DATA,
    "indicators": MAIN,
}
CORE_LEGS = ["市场环境", "相对强弱", "价格结构", "期权结构", "资金流"]
POOL_LEGS = ["趋势", "动量", "RSI", "均线", "位置"]
CACHE_TTL = float(os.environ.get("US_TECH_STOCKS_CACHE_TTL", "60"))
_cache = {}  # name -> (fetched_epoch, result)


class ToolError(Exception):
    """Tool-level failure: returned as isError result, not a protocol error."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


# --------------------------------------------------------------------------
# Public JSON fetch + gzip unwrap (mirrors the existing connector)
# --------------------------------------------------------------------------
def fetch(name):
    """GET one published JSON file, unwrap gzip wrapper, retry transient cuts."""
    hit = _cache.get(name)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]
    url = f"{FILES[name]}/{name}.json"
    last = None
    for attempt in range(6):
        try:
            if attempt < 3:
                req = urllib.request.Request(
                    url, headers={"User-Agent": "us-tech-stocks-mcp/1.0",
                                  "Accept-Encoding": "identity"})
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = resp.read()
                    status = resp.status
            else:
                # Large files occasionally truncate via some proxies with
                # urllib; curl handles the same route more robustly.
                proc = subprocess.run(
                    ["curl", "-sS", "--fail", "--retry", "2", "-A",
                     "us-tech-stocks-mcp/1.0", url],
                    capture_output=True, timeout=60)
                if proc.returncode != 0:
                    raise ToolError("UPSTREAM_FETCH_FAILED",
                                    proc.stderr.decode("utf-8", "replace")[:300])
                raw = proc.stdout
                status = 200
            obj = json.loads(raw.decode("utf-8"))
            wrapped = isinstance(obj, dict) and "gz" in obj
            if wrapped:
                obj = json.loads(gzip.decompress(base64.b64decode(obj["gz"])))
            result = {"data": obj, "url": url, "httpStatus": status,
                      "bytes": len(raw), "gzipWrapped": wrapped}
            _cache[name] = (time.time(), result)
            return result
        except urllib.error.HTTPError as exc:
            # A definitive HTTP answer (e.g. 404 = not published) is not
            # transient; surface it immediately with its status code.
            raise ToolError(
                "UPSTREAM_HTTP_%d" % exc.code,
                f"GET {url} 返回 HTTP {exc.code}"
                + ("（该文件尚未发布）" if exc.code == 404 else ""))
        except ToolError:
            raise
        except Exception as exc:  # IncompleteRead / resets happen via proxy
            last = exc
            time.sleep(1 + attempt)
    raise ToolError("UPSTREAM_FETCH_FAILED", f"fetch failed {url}: {last!r}")


def norm(symbol):
    if not isinstance(symbol, str) or not symbol.strip():
        raise ToolError("INVALID_ARGUMENT", "symbol 必须是非空字符串，如 NVDA")
    return symbol.strip().upper().replace("/", ".")


def universe_rows():
    u = fetch("universe")["data"]
    fields = [f.split("(")[0] for f in u["fields"]]
    rows = [dict(zip(fields, r)) for r in u["rows"]]
    return u, rows


def pool_row(symbol):
    u, rows = universe_rows()
    for r in rows:
        if r["symbol"] == symbol:
            return u, r
    return u, None


def directory_entry(symbol):
    s = fetch("symbols")["data"]
    for row in s.get("rows", []):
        parts = row.split("|")
        if parts and parts[0] == symbol:
            return {"symbol": parts[0],
                    "name": parts[1] if len(parts) > 1 else None,
                    "exchangeCode": parts[2] if len(parts) > 2 else None,
                    "directoryDate": s.get("date"),
                    "directoryCount": s.get("count")}
    return None


def not_found(symbol, what):
    entry = directory_entry(symbol)
    if entry:
        raise ToolError(
            "SYMBOL_NOT_IN_POOL",
            f"{symbol} 在全美股目录中（{entry['name']}，交易所代码 "
            f"{entry['exchangeCode']}），但不在约550只预置分析池/核心20只内，"
            f"无{what}数据，不编造。")
    raise ToolError("SYMBOL_NOT_FOUND",
                    f"{symbol} 不在全美股目录中，无{what}数据。")


def envelope(data, as_of, source, delay, scope):
    return {"data": data,
            "meta": {"asOf": as_of, "source": source,
                     "delay": delay, "scope": scope},
            "error": None}


# --------------------------------------------------------------------------
# Tools (all read-only)
# --------------------------------------------------------------------------
def tool_rankings(args):
    limit = args.get("limit", 50)
    if not isinstance(limit, int) or isinstance(limit, bool) \
            or not 1 <= limit <= 600:
        raise ToolError("INVALID_ARGUMENT", "limit 必须是 1–600 的整数")
    sector = args.get("sector")
    min_score = args.get("minScore", args.get("min_score"))
    u, rows = universe_rows()
    if sector:
        rows = [r for r in rows if r.get("sector") == sector]
    if min_score is not None:
        rows = [r for r in rows if (r.get("score") or -99) >= min_score]
    rows.sort(key=lambda r: (-(r.get("score") or -99), -(r.get("prob20") or 0),
                             r.get("symbol") or ""))
    out = [{"rank": i + 1, "symbol": r["symbol"], "name": r.get("name"),
            "sector": r.get("sector"), "pools": r.get("pools"),
            "price": r.get("price"), "chgPct": r.get("chgPct"),
            "score": r.get("score"), "rsi": r.get("rsi"),
            "prob20": r.get("prob20"), "exp20": r.get("exp20"),
            "volRatio": r.get("volRatio"), "rsPctPool": r.get("rsPctPool")}
           for i, r in enumerate(rows[:limit])]
    data = {"poolCount": u.get("count"), "returned": len(out),
            "rankings": out}
    return envelope(
        data, as_of=u.get("generatedAtBeijing") or u.get("date"),
        source="universe.json（预置池简化评分）",
        delay="每日收盘后更新，非盘中实时排名",
        scope="约550只预置池（标普500+纳指100+道指+热门ETF）简化五项评分；"
              "与核心20只完整评分口径不同，总分不可直接比较")


def tool_quote(args):
    sym = norm(args.get("symbol"))
    p = fetch("prices")["data"]
    q = (p.get("quotes") or {}).get(sym)
    if q:
        return envelope(
            {"symbol": sym, "phase": p.get("phase"), "quote": q},
            as_of=q.get("priceTimeBeijing") or p.get("fetchedAtBeijing"),
            source="prices.json（Finnhub 免费行情）",
            delay="免费延迟价，非实时；休市时为最后可用价，引用须带价格时间",
            scope="核心20只/市场基准")
    u, r = pool_row(sym)
    if r:
        return envelope(
            {"symbol": sym,
             "quote": {"price": r.get("price"),
                       "changePercent": r.get("chgPct")}},
            as_of=u.get("date"),
            source="universe.json（预置池每日收盘数据）",
            delay="数据日期收盘价，非盘中价",
            scope="约550只预置池")
    not_found(sym, "价格")


def tool_score(args):
    sym = norm(args.get("symbol"))
    s = fetch("scores")["data"]
    core = (s.get("symbols") or {}).get(sym)
    if core:
        data = {"symbol": sym, "total": core.get("score"),
                "prevTotal": core.get("prevScore"),
                "verdict": core.get("verdict"),
                "legs": dict(zip(CORE_LEGS, core.get("legs") or [])),
                "volRatio": core.get("volRatio"),
                "volLabel": core.get("volLabel"),
                "relQQQ20": core.get("relQQQ20"),
                "rsPctPool": core.get("rsPctPool"),
                "rsPctSector": core.get("rsPctSector"),
                "sector": core.get("sector")}
        return envelope(
            data, as_of=s.get("generatedAtBeijing") or s.get("date"),
            source="scores.json",
            delay="每日收盘后重算，评分日见 meta.asOf/数据日期 %s" % s.get("date"),
            scope="核心20只完整五项评分（市场环境/相对强弱/价格结构/期权结构/资金流）")
    u, r = pool_row(sym)
    if r:
        legs = [int(c) - 1 for c in str(r.get("legs") or "") if c.isdigit()]
        data = {"symbol": sym, "total": r.get("score"),
                "legs": dict(zip(POOL_LEGS, legs)),
                "rsi": r.get("rsi"), "volRatio": r.get("volRatio"),
                "relQQQ20": r.get("relQQQ20"),
                "rsPctPool": r.get("rsPctPool"),
                "rsPctSector": r.get("rsPctSector"),
                "sector": r.get("sector")}
        return envelope(
            data, as_of=u.get("generatedAtBeijing") or u.get("date"),
            source="universe.json",
            delay="每日收盘后更新，数据日期 %s" % u.get("date"),
            scope="预置池简化五项评分（趋势/动量/RSI/均线/位置，无期权/暗池数据）；"
                  "与核心20只完整评分不可直接比较")
    not_found(sym, "评分")


def tool_levels(args):
    sym = norm(args.get("symbol"))
    s = fetch("scores")["data"]
    core = (s.get("symbols") or {}).get(sym)
    u, r = pool_row(sym)
    if not core and not r:
        not_found(sym, "关键价位")
    data = {"symbol": sym}
    if r:
        data["poolLevels"] = {
            "support20": r.get("support20"),
            "resistance20": r.get("resistance20"),
            "ma20": r.get("ma20"), "price": r.get("price"),
            "note": "20日支撑/阻力为背景位，非近端触发价"}
    if core:
        plans = []
        for plan in core.get("plans") or []:
            # [类型, 触发, 止损, 目标1, 目标2, 盈亏比, 状态]
            plans.append({"type": plan[0], "trigger": plan[1],
                          "stop": plan[2], "target1": plan[3],
                          "target2": plan[4] if len(plan) > 4 else None,
                          "rewardRisk": plan[5] if len(plan) > 5 else None,
                          "status": plan[6] if len(plan) > 6 else None})
        data["plans"] = plans
        data["referencePrice"] = core.get("ref")
        return envelope(
            data, as_of=s.get("generatedAtBeijing") or s.get("date"),
            source="scores.json + universe.json",
            delay="每日收盘后重算，评分日 %s；盘前越线只算待确认" % s.get("date"),
            scope="核心20只交易计划（近端结构）+预置池20日背景位")
    return envelope(
        data, as_of=u.get("generatedAtBeijing") or u.get("date"),
        source="universe.json",
        delay="每日收盘后更新，数据日期 %s" % u.get("date"),
        scope="预置池20日背景位（无核心池交易计划）")


def tool_predict(args):
    sym = norm(args.get("symbol"))
    ai = fetch("ai_models")["data"]
    entry = (ai.get("symbols") or {}).get(sym)
    if entry:
        data = {"symbol": sym, "predDateEt": ai.get("predDateEt"),
                "providers": ai.get("providers"),
                "gptStatus": ai.get("gptStatus"),
                "grokStatus": ai.get("grokStatus"),
                "local": entry.get("local"), "gemini": entry.get("gemini"),
                "gpt": entry.get("gpt"), "grok": entry.get("grok"),
                "merged": entry.get("merged"),
                "disagreementPp": entry.get("disagreementPp"),
                "note": "概率为回测校准后口径；gpt/grok为null表示未实际运行、权重0"}
        return envelope(
            data, as_of=ai.get("generatedAtBeijing") or ai.get("predDateEt"),
            source="ai_models.json（本地统计模型+Gemini 实际运行）",
            delay="每日更新（美东预测日 %s），非盘中实时预测" % ai.get("predDateEt"),
            scope="核心20只多模型合并预测（1/5/20日概率（公开版不展示期望价））")
    u, r = pool_row(sym)
    if r:
        data = {"symbol": sym, "merged": None,
                "localSimplified": {"prob1": r.get("prob1"),
                                    "prob5": r.get("prob5"),
                                    "prob20": r.get("prob20"),
                                    "exp20": r.get("exp20")}}
        return envelope(
            data, as_of=u.get("generatedAtBeijing") or u.get("date"),
            source="universe.json",
            delay="每日收盘后更新，数据日期 %s" % u.get("date"),
            scope="预置池本地简化模型（无多模型合并）")
    not_found(sym, "预测")


def tool_accuracy(args):
    tr = fetch("track_record")["data"]
    ai = fetch("ai_models")["data"]
    data = {"models": tr.get("models"), "performance": ai.get("performance"),
            "note": "n=已到期样本数；accuracyPct/brier为null表示样本未到期积累中，"
                    "不代表0%"}
    return envelope(
        data, as_of=tr.get("generatedAtBeijing"),
        source="track_record.json + ai_models.json",
        delay="每日更新；未到期样本不计入准确率",
        scope="各模型近30/90天已到期预测的准确率/Brier/样本数")


def _parse_time(value):
    if not value or not isinstance(value, str):
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S%z",
                "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(value, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
            return dt
        except ValueError:
            continue
    return None


def tool_health(args):
    now = datetime.now(timezone(timedelta(hours=8)))
    meta_keys = ["generatedAtBeijing", "fetchedAtBeijing", "date",
                 "predDateEt", "evalEnd", "dataEnd"]
    sources = {}
    for name in FILES:
        if name == "indicators":
            continue  # optional file; absence is reported by its own tools
        try:
            res = fetch(name)
            data = res["data"]
            stamp = None
            if isinstance(data, dict):
                for k in meta_keys:
                    if data.get(k):
                        stamp = (k, data[k])
                        break
                if not stamp and isinstance(data.get("summary"), dict):
                    stamps = [v.get("updatedAtBeijing")
                              for v in data["summary"].values()
                              if isinstance(v, dict)
                              and v.get("updatedAtBeijing")]
                    if stamps:
                        stamp = ("summary.updatedAtBeijing", max(stamps))
            age_days = None
            status = "unknown"
            if stamp:
                dt = _parse_time(str(stamp[1]))
                if dt:
                    age_days = round((now - dt).total_seconds() / 86400, 2)
                    status = "ok" if age_days <= 4 else (
                        "warn" if age_days <= 7 else "stale")
            sources[name] = {"url": res["url"],
                             "httpStatus": res["httpStatus"],
                             "bytes": res["bytes"],
                             "gzipWrapped": res["gzipWrapped"],
                             "timestampField": stamp[0] if stamp else None,
                             "timestamp": stamp[1] if stamp else None,
                             "ageDays": age_days, "status": status}
            if name == "prices" and isinstance(data, dict):
                sources[name]["phase"] = data.get("phase")
            if name in ("scores", "universe") and isinstance(data, dict):
                sources[name]["count"] = data.get("count")
        except ToolError as exc:
            sources[name] = {"url": f"{FILES[name]}/{name}.json",
                             "status": "error", "error": exc.message}
    checked = now.strftime("%Y-%m-%d %H:%M:%S")
    data = {"checkedAtBeijing": checked,
            "rule": "每日源≤4天ok、4-7天warn、>7天stale"
                    "（周末/假期不更新属正常）；价格休市时停更",
            "sources": sources}
    return envelope(data, as_of=checked,
                    source="逐个公开JSON文件实测抓取",
                    delay="检查时刻状态；本进程内结果缓存 %gs" % CACHE_TTL,
                    scope="全部已发布公开JSON（不含可选 indicators.json）")


# --------------------------------------------------------------------------
# indicators / ai_analysis: read indicators.json if it exists, else be honest
# --------------------------------------------------------------------------
def load_indicators():
    """Return (document, source_label). Raise ToolError if not available.

    Lookup order: $US_TECH_STOCKS_INDICATORS_PATH, then a local
    ../indicators.json next to this server (pre-publish builds), then the
    published https://us-tech-stocks.litepage.site/indicators.json.
    """
    candidates = []
    env_path = os.environ.get("US_TECH_STOCKS_INDICATORS_PATH")
    if env_path:
        candidates.append(env_path)
    candidates.append(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "indicators.json"))
    for path in candidates:
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    doc = json.load(fh)
            except Exception as exc:
                raise ToolError("INDICATORS_UNREADABLE",
                                f"本地 indicators.json 存在但读取失败：{path}: {exc!r}")
            if isinstance(doc, dict) and "gz" in doc:
                doc = json.loads(gzip.decompress(base64.b64decode(doc["gz"])))
            return doc, f"本地文件 {os.path.normpath(path)}（未发布口径，以文件内时间为准）"
    try:
        res = fetch("indicators")
    except ToolError as exc:
        if exc.code == "UPSTREAM_HTTP_404":
            raise ToolError(
                "INDICATORS_NOT_PUBLISHED",
                "indicators.json 尚未发布（主站返回 404，本地也无该文件），"
                "无技术指标/AI分析数据，不编造。发布后本工具自动可用。")
        raise
    return res["data"], res["url"]


def indicators_entry(doc, sym):
    """Extract one symbol's entry from the plausible indicators.json shapes."""
    if isinstance(doc, dict):
        symbols = doc.get("symbols")
        if isinstance(symbols, dict) and sym in symbols:
            return symbols[sym]
        for sec in ("core", "market"):
            bucket = doc.get(sec)
            if isinstance(bucket, dict) and sym in bucket:
                return bucket[sym]
        if sym in doc and isinstance(doc[sym], (dict, list)):
            return doc[sym]
        rows = doc.get("rows")
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict) and row.get("symbol") == sym:
                    return row
    if isinstance(doc, list):
        for row in doc:
            if isinstance(row, dict) and row.get("symbol") == sym:
                return row
    return None


def indicators_meta(doc, source_label, scope):
    as_of = None
    if isinstance(doc, dict):
        meta = doc.get("meta") or {}
        for k in ("generatedAt", "asOfDate", "delay"):
            if meta.get(k):
                return meta.get("generatedAt") or meta.get("asOfDate"), source_label, meta.get("delay") or "免费延迟", scope
        for k in ("generatedAtBeijing", "asOf", "date", "updatedAtBeijing"):
            if doc.get(k):
                as_of = doc[k]
                break
    return as_of, source_label, \
        "以 indicators.json 内时间字段为准；每日口径，非实时指标", scope


def tool_indicators(args):
    sym = norm(args.get("symbol"))
    doc, source_label = load_indicators()
    entry = indicators_entry(doc, sym)
    if entry is None:
        raise ToolError(
            "SYMBOL_NOT_IN_INDICATORS",
            f"indicators.json 已存在（{source_label}），但其中没有 {sym} 的"
            "指标数据，不编造。")
    as_of, source, delay, scope = indicators_meta(
        doc, source_label, "indicators.json 覆盖范围内的技术指标（原样透传）")
    return envelope({"symbol": sym, "indicators": entry},
                    as_of=as_of, source=source, delay=delay, scope=scope)


def tool_ai_analysis(args):
    sym = norm(args.get("symbol"))
    doc, source_label = load_indicators()
    entry = indicators_entry(doc, sym)
    if entry is None:
        raise ToolError(
            "SYMBOL_NOT_IN_INDICATORS",
            f"indicators.json 已存在（{source_label}），但其中没有 {sym} 的"
            "数据，无 AI 分析可返回，不编造。")
    analysis = None
    if isinstance(entry, dict):
        for k in ("aiAnalysis", "ai_analysis", "analysis", "ai"):
            if entry.get(k) is not None:
                analysis = entry[k]
                break
    if analysis is None and isinstance(doc, dict):
        for k in ("aiAnalysis", "ai_analysis"):
            bucket = doc.get(k)
            if isinstance(bucket, dict) and bucket.get(sym) is not None:
                analysis = bucket[sym]
                break
    if analysis is None:
        raise ToolError(
            "AI_ANALYSIS_NOT_AVAILABLE",
            f"indicators.json 中有 {sym} 的指标，但没有 AI 分析字段"
            "（aiAnalysis/ai_analysis/analysis），不现场生成、不编造。")
    as_of, source, delay, scope = indicators_meta(
        doc, source_label, "indicators.json 内预生成的 AI 分析（原样透传，"
                           "非本服务器实时生成）")
    return envelope({"symbol": sym, "analysis": analysis},
                    as_of=as_of, source=source, delay=delay, scope=scope)


SYMBOL_SCHEMA = {"type": "object",
                 "properties": {"symbol": {
                     "type": "string",
                     "description": "美股代码，如 NVDA、BRK.B"}},
                 "required": ["symbol"], "additionalProperties": False}
EMPTY_SCHEMA = {"type": "object", "properties": {},
                "additionalProperties": False}

TOOLS = [
    {"name": "rankings",
     "description": "约550只预置池（标普500+纳指100+道指+热门ETF）简化评分排名，"
                    "每日收盘后更新。可按 sector 筛选、minScore 过滤。",
     "inputSchema": {"type": "object",
                     "properties": {
                         "limit": {"type": "integer", "minimum": 1,
                                   "maximum": 600, "default": 50},
                         "sector": {"type": "string",
                                    "description": "板块名，如 科技"},
                         "minScore": {"type": "integer",
                                      "description": "最低简化总分"}},
                     "additionalProperties": False},
     "fn": tool_rankings},
    {"name": "quote",
     "description": "行情状态：公开合规模式不展示价格（免费套餐个人用途授权限制），只返回时段与更新时间。",
     "inputSchema": SYMBOL_SCHEMA, "fn": tool_quote},
    {"name": "score",
     "description": "五项评分：核心20只为完整五项（市场环境/相对强弱/价格结构/"
                    "期权结构/资金流），预置池为简化五项（趋势/动量/RSI/均线/位置）；"
                    "meta.scope 标注口径，两者总分不可直接比较。",
     "inputSchema": SYMBOL_SCHEMA, "fn": tool_score},
    {"name": "levels",
     "description": "交易计划：公开合规模式不展示触发/止损/目标等价位，仅计划类型/盈亏比/状态。",
     "inputSchema": SYMBOL_SCHEMA, "fn": tool_levels},
    {"name": "predict",
     "description": "预测：核心20只为本地+Gemini 多模型合并的1/5/20日概率（公开版不展示期望价）"
                    "（回测校准口径，GPT/Grok 未运行时为 null）；预置池为本地简化概率。",
     "inputSchema": SYMBOL_SCHEMA, "fn": tool_predict},
    {"name": "accuracy",
     "description": "各模型近30/90天已到期预测的准确率、Brier 与样本数；"
                    "null 表示样本积累中，不代表0%。",
     "inputSchema": EMPTY_SCHEMA, "fn": tool_accuracy},
    {"name": "health",
     "description": "全部公开JSON数据源的健康状态：HTTP 状态、大小、时间戳与"
                    "年龄判定（每日源≤4天 ok、4–7天 warn、>7天 stale）。",
     "inputSchema": EMPTY_SCHEMA, "fn": tool_health},
    {"name": "indicators",
     "description": "技术指标（读 indicators.json 并原样透传该股条目）。"
                    "该文件尚未发布时如实报错，不编造。",
     "inputSchema": SYMBOL_SCHEMA, "fn": tool_indicators},
    {"name": "ai_analysis",
     "description": "预生成的 AI 分析文本/结构（读 indicators.json 的 "
                    "aiAnalysis 字段并原样透传，非实时生成）。"
                    "文件或字段不存在时如实报错，不编造。",
     "inputSchema": SYMBOL_SCHEMA, "fn": tool_ai_analysis},
]
TOOL_MAP = {t["name"]: t for t in TOOLS}


# --------------------------------------------------------------------------
# MCP stdio JSON-RPC 2.0 loop
# --------------------------------------------------------------------------
def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def reply(req_id, result):
    send({"jsonrpc": "2.0", "id": req_id, "result": result})


def reply_error(req_id, code, message):
    send({"jsonrpc": "2.0", "id": req_id,
          "error": {"code": code, "message": message}})


def handle(req):
    method = req.get("method")
    req_id = req.get("id")
    params = req.get("params") or {}
    is_notification = "id" not in req

    if method == "initialize":
        client_protocol = params.get("protocolVersion")
        protocol = client_protocol if client_protocol in SUPPORTED_PROTOCOLS \
            else DEFAULT_PROTOCOL
        reply(req_id, {
            "protocolVersion": protocol,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": "只读美股分析数据（公开JSON，无密钥、无交易工具）。"
                            "价格为免费延迟价或收盘价，引用时必须带 meta 中的"
                            "时间、延迟与口径（scope）；不构成投资建议。",
        })
    elif method in ("notifications/initialized", "notifications/cancelled"):
        pass  # notifications never get a response
    elif method == "ping":
        reply(req_id, {})
    elif method == "tools/list":
        reply(req_id, {"tools": [
            {"name": t["name"], "description": t["description"],
             "inputSchema": t["inputSchema"]} for t in TOOLS]})
    elif method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        tool = TOOL_MAP.get(name)
        if tool is None:
            reply_error(req_id, -32602,
                        f"unknown tool: {name!r}; available: "
                        + ", ".join(TOOL_MAP))
            return
        if not isinstance(arguments, dict):
            reply_error(req_id, -32602, "arguments must be an object")
            return
        try:
            result = tool["fn"](arguments)
            reply(req_id, {
                "content": [{"type": "text",
                             "text": json.dumps(result, ensure_ascii=False)}],
                "structuredContent": result,
                "isError": False,
            })
        except ToolError as exc:
            err = {"data": None,
                   "meta": {"asOf": None, "source": "us-tech-stocks MCP",
                            "delay": None, "scope": "只读公开数据"},
                   "error": {"code": exc.code, "message": exc.message}}
            reply(req_id, {
                "content": [{"type": "text",
                             "text": json.dumps(err, ensure_ascii=False)}],
                "structuredContent": err,
                "isError": True,
            })
        except Exception as exc:  # never crash the transport on a tool bug
            err = {"data": None,
                   "meta": {"asOf": None, "source": "us-tech-stocks MCP",
                            "delay": None, "scope": "只读公开数据"},
                   "error": {"code": "INTERNAL_ERROR",
                             "message": f"{type(exc).__name__}: {exc}"}}
            reply(req_id, {
                "content": [{"type": "text",
                             "text": json.dumps(err, ensure_ascii=False)}],
                "structuredContent": err,
                "isError": True,
            })
    elif method in ("resources/list", "prompts/list"):
        key = "resources" if method.startswith("resources") else "prompts"
        reply(req_id, {key: []})
    elif not is_notification:
        reply_error(req_id, -32601, f"method not found: {method}")


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            reply_error(None, -32700, f"parse error: {exc}")
            continue
        if isinstance(req, list):  # JSON-RPC batch (tolerated, not required)
            for item in req:
                if isinstance(item, dict):
                    handle(item)
        elif isinstance(req, dict):
            handle(req)
        else:
            reply_error(None, -32600, "invalid request: expected object")
    return 0


if __name__ == "__main__":
    sys.exit(main())
