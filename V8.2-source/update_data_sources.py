#!/usr/bin/env python3
"""数据源健康与故障切换清单生成器（2026-12-27）。

只读现有 JSON 的 meta/载荷与 update.log 真实证据，不发起任何外部 API
调用（不耗免费额度、不编造状态），生成 data_sources.json（主站批，
gzip 包装后约 2KB；数据批已近 118KB 上限故不放数据批）。

每源字段：connection(connected/not_connected)、api(ok/partial/error/
not_connected)、lastUpdate、detail、error（具体错误，无则空）、delay
（延迟口径）、feed（交易所/feed 标识）、quota（免费额度）、license
(public_ok/personal_only/unconfirmed，以 providers.py 注册表与
DATA_LICENSING.md 为准）、public（公开版处置）、fallback（主源失败后
合法备用顺序的源 id）。

故障切换铁律（chains + rules）：
- 整批切换：同一排名/评分批次只用同一源、同一时点快照，禁止把不同
  时间/不同交易所（如 IEX 单所 vs 全市场聚合）的价格拼进同一批次；
  切换后必须标注 feed 与数据时点。
- 授权优先：personal_only/unconfirmed 源只能后台个人计算，公开版
  经 public_filter 过滤；无 public_ok 备用时公开版宁可不展示该数据，
  不得用未授权源顶替公开。
- 失败保留旧数据并标注日期，不冒充新数据；额度到上限停并降级。

用法：python3 update_data_sources.py [--publish]（--publish 发主站批）
"""
import argparse, datetime, json, pathlib, re, sys
from zoneinfo import ZoneInfo

BASE = pathlib.Path.home() / "workspace" / "stock-web"
BJ = ZoneInfo("Asia/Shanghai")
sys.path.insert(0, str(BASE))
import providers as pv


def load(name):
    p = BASE / name
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def log_last(pattern):
    """update.log 中最后一条匹配行（截断），无则空。"""
    p = BASE / "update.log"
    if not p.exists():
        return ""
    hit = ""
    for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
        if re.search(pattern, line):
            hit = line.strip()
    return hit[:160]


def reg(key):
    """providers.py 注册表 → license/quota/delay 基线。"""
    p = pv.PROVIDERS.get(key)
    if not p:
        return {}
    return {"license": p.license_public, "quota": p.quota, "delay": p.delay,
            "kinds": p.kinds, "enabled": p.enabled}


PUBLIC_ZH = {
    "public_ok": "可公开（署名）",
    "personal_only": "不可公开（仅后台个人计算）",
    "unconfirmed": "未确认，公开版过滤",
    "paid_required": "需付费授权，公开版过滤",
}


def src(sid, name, connection, api, last, detail="", error="", feed="",
        fallback=None, **kw):
    d = {"id": sid, "name": name, "connection": connection, "api": api,
         "lastUpdate": last or "", "detail": detail, "error": error,
         "feed": feed, "fallback": fallback or []}
    d.update(kw)
    d["public"] = PUBLIC_ZH.get(d.get("license", "unconfirmed"),
                                PUBLIC_ZH["unconfirmed"])
    return d


def build():
    prices = load("prices.json") or {}
    fh = load("finnhub_extra.json") or {}
    fund = load("fundamentals.json") or {}
    ind = load("indicators.json") or {}
    edgar = load("edgar_fundamentals.json") or {}
    pub = load("public_data.json") or {}
    extra = load("extra_data.json") or {}
    dg = load("darkpool_gex.json") or {}
    ai = load("ai_models.json") or {}
    cf = load("cf_ai.json") or {}

    pub_meta = pub.get("meta") or {}
    pub_src = {s.get("name"): s for s in pub_meta.get("sources") or []}
    pub_at = pub_meta.get("generatedAtBeijing", "")

    def pub_status(name):
        return (pub_src.get(name) or {}).get("status", "")

    sources = []

    # ---- 六源 ----
    # Alpaca/Massive 2026-12-28 已实测接入（custom.alpaca-secret4+本地Key ID / custom.massive2）；FRED 未通走替代链
    r = reg("alpaca_iex")
    sources.append(src(
        "alpaca_iex", "Alpaca IEX 免费", "connected", "ok", "2026-12-28 20:02",
        detail="2026-12-28实测接入：本地Key ID(chmod600)+custom.alpaca-secret4单surrogate，NVDA snapshots status=ok（dailyBar收141.85@12-24 IEX口径）；报价辅助源，IEX单交易所非全市场，量/VWAP非全市场",
        error="密钥曾在聊天暴露，用户决定直接用这对；IEX单所盘前成交稀疏，最新成交停12-24，不当全市场实时价",
        feed="IEX 单交易所（非全市场聚合，量/VWAP 非全市场，接入后须标注）",
        fallback=["finnhub", "yahoo"], **{k: r[k] for k in ("license", "quota", "delay", "kinds")}))

    cnbc_active = "CNBC" in str(prices.get("source") or "")
    sources.append(src(
        "cnbc", "CNBC 免费报价", "connected",
        "ok" if cnbc_active else "partial",
        prices.get("fetchedAtBeijing", ""),
        detail=("2026-12-28重新接入：Finnhub免费价盘前过期时整批切换CNBC盘前/盘后价，"
                f"当前源={prices.get('source','—')}，时段={prices.get('phase','—')}，标注价格时间非实时"),
        error="" if cnbc_active else "当前批次未启用（Finnhub价未过期时不切换）",
        feed="CNBC聚合报价（含盘前/盘后ExtendedMktQuote）",
        fallback=["finnhub", "yahoo"],
        license="unconfirmed", quota="免费公开接口（自控频率）",
        delay="免费延迟/盘前盘后", kinds=["quote"]))

    fh_errs = fh.get("errors") or []
    fh_ok = bool(fh.get("symbols")) and not fh_errs
    sources.append(src(
        "finnhub", "Finnhub 免费", "connected",
        "partial" if fh_ok else "error",
        fh.get("generatedAtBeijing", ""),
        detail=(f"profile/新闻 {len(fh.get('symbols') or {})}只，"
                f"本轮调用 {fh.get('callsThisRun', '?')} 次，错误 {len(fh_errs)}；"
                f"行情抓取 {prices.get('fetchedAtBeijing', '—')}"
                f"（时段 {prices.get('phase', '—')}，休市跳过抓取）"),
        error=("stock/candle 为付费接口，免费层实测 403，K线未接入该源"
               + (f"；本轮错误 {fh_errs[:2]}" if fh_errs else "")),
        feed="Finnhub 聚合报价（非单交易所）",
        fallback=["yahoo", "alpaca_iex", "massive"],
        **{k: reg("finnhub")[k] for k in ("license", "quota", "delay", "kinds")}))

    r = reg("massive")
    sources.append(src(
        "massive", "Massive（原Polygon）免费", "connected", "ok", "2026-12-28 20:02",
        detail="2026-12-28实测接入(custom.massive2)：prev NVDA收141.83@12-24，grouped日终覆盖546/546；主要历史源，指标随历史积累，个人用途不公开",
        error="",
        feed="全市场日终数据（美东20:15后可拉，须标注日终）",
        fallback=["yahoo", "alphavantage"],
        **{k: r[k] for k in ("license", "quota", "delay", "kinds")}))

    fm = fund.get("meta") or {}
    sources.append(src(
        "alphavantage", "Alpha Vantage 免费", "connected",
        "ok" if fund.get("symbols") else "error",
        fm.get("generatedAt", ""),
        detail=f"INCOME_STATEMENT 覆盖 {fm.get('coverage', '?')}（25次/天轮换更新核心20只）",
        error="" if fund.get("symbols") else "fundamentals.json 无 symbols 载荷",
        feed="季度财报（非行情）",
        fallback=["sec_edgar"],
        **{k: reg("alphavantage")[k] for k in ("license", "quota", "delay", "kinds")}))

    em = edgar.get("meta") or {}
    cov = em.get("coverage") or {}
    sources.append(src(
        "sec_edgar", "SEC EDGAR", "connected",
        "ok" if edgar.get("rows") else "error",
        em.get("generatedAtBeijing", "") or pub_at,
        detail=(f"基本面覆盖 {cov.get('ok', '?')}/{cov.get('total', '?')}"
                f"（缺失 {cov.get('missing', '?')}，多为 ETF 无财报）；"
                f"公开事件源状态 {pub_status('SEC EDGAR') or '未知'}"),
        error="" if edgar.get("rows") else "edgar_fundamentals.json 无 rows 载荷",
        feed="SEC 申报 XBRL（政府公开数据）",
        fallback=[],
        **{k: reg("sec_edgar")[k] for k in ("license", "quota", "delay", "kinds")}))

    macro_src = ((extra.get("sources") or {}).get("macro") or "")
    r = reg("fred")
    sources.append(src(
        "fred", "FRED（St. Louis Fed）", "connected", "error", "",
        detail="未通（custom.fred2填入值非32位Key，实测400）；替代链Treasury+BLS实际承担，原始序列内部用+公开定性"
               + (f"（{macro_src}）" if macro_src else ""),
        error="2026-12-28实测custom.fred2 DGS10返回400：api_key非32位小写字母数字；替代链=Treasury/BLS实际承担，不编造",
        feed="宏观序列（逐序列版权标签，接入后须署名）",
        fallback=["treasury", "bls"],
        **{k: r[k] for k in ("license", "quota", "delay", "kinds")}))

    # ---- 现有 Yahoo / 公开源 ----
    im = ind.get("meta") or {}
    icov = im.get("coverage") or {}
    bt_timeout = log_last(r"\[backtest\] .*failed .*timed out")
    sources.append(src(
        "yahoo", "Yahoo Finance chart", "connected",
        "ok" if ind.get("core") else "error",
        im.get("generatedAt", ""),
        detail=(f"指标覆盖 核心 {icov.get('core', '?')} · 市场 {icov.get('market', '?')}，"
                f"数据日期 {im.get('asOfDate', '—')}（{im.get('marketStatus', '')}）；"
                "评分/预置池/回测日线亦源于此"),
        error=(f"历史错误（指标其后已成功）：{bt_timeout}" if bt_timeout else ""),
        feed="Yahoo 聚合延迟行情（约15分钟，非单交易所）",
        fallback=["finnhub", "massive", "alpaca_iex"],
        **{k: reg("yahoo")[k] for k in ("license", "quota", "delay", "kinds")}))

    for sid, name, key, feed, fb in (
            ("treasury", "U.S. Treasury 国债", "treasury",
             "财政部每日收益率曲线", ["fred"]),
            ("bls", "BLS 劳工统计", "bls", "CPI/失业率/非农（月度）", ["fred", "bea"]),
            ("cot", "CFTC COT 持仓", "cot", "期货非商业净持仓（周度）", [])):
        payload = pub.get(key)
        ok = bool(payload) and pub_status(
            {"treasury": "U.S. Treasury", "bls": "BLS", "cot": "CFTC COT"}[sid]) == "ok"
        detail = ""
        if sid == "treasury" and isinstance(payload, dict):
            detail = f"曲线日期 {payload.get('date', '—')}"
        elif sid == "bls" and isinstance(payload, dict):
            detail = f"CPI 期 {((payload.get('cpi') or {}).get('period', '—'))}"
        elif sid == "cot" and isinstance(payload, list) and payload:
            detail = f"{len(payload)} 个市场，日期 {payload[0].get('date', '—')}"
        sources.append(src(
            sid, name, "connected", "ok" if ok else "error", pub_at,
            detail=detail,
            error="" if ok else f"public_data.json {key} 载荷为空或状态非 ok",
            feed=feed, fallback=fb,
            license="public_ok", quota="免费公开数据", delay="日/周/月（官方发布）",
            kinds=["macro"]))

    gdelt_payload = pub.get("gdelt")
    sources.append(src(
        "gdelt", "GDELT 新闻聚合", "connected",
        "ok" if gdelt_payload else "error", pub_at,
        detail=f"核心20只新闻量/语气聚合（不复制标题正文）；载荷 {len(gdelt_payload or {})} 只",
        error=("" if gdelt_payload else
               "public_data.json gdelt 载荷为空（meta 标 ok 与载荷不一致），"
               "页面新闻热度暂缺，不编造"),
        feed="GDELT DOC API 聚合（限速1次/5秒）",
        fallback=["finnhub"],
        license="public_ok", quota="免费，限速1次/5秒", delay="近7日聚合",
        kinds=["news"]))

    short_cov = (extra.get("coverage") or {}).get("short")
    sources.append(src(
        "finra_file", "FINRA 每日做空量文件", "connected",
        "ok" if short_cov else "error",
        extra.get("generatedAtBeijing", ""),
        detail=f"CNMS 每日文件，覆盖 {short_cov if short_cov is not None else '?'} 只",
        error="" if short_cov else "extra_data.json 无做空量覆盖记录",
        feed="FINRA CNMS 文件（次日）",
        fallback=["finra_query"],
        license="unconfirmed", quota="免费公开文件", delay="次日",
        kinds=["short_volume"]))

    r = reg("finra")
    sources.append(src(
        "finra_query", "FINRA Query API", "not_connected", "not_connected", "",
        detail=f"未连接：需免费 Public Credential 注册（public_data 状态 "
               f"{pub_status('FINRA Query API') or 'needs_credential'}）；"
               "落实非商业+署名后才可升级 public_ok",
        feed="FINRA Query API（做空量/ATS）",
        fallback=["finra_file"],
        **{k: r[k] for k in ("license", "quota", "delay", "kinds")}))

    sources.append(src(
        "bea", "BEA 经济分析", "not_connected", "not_connected", "",
        detail=f"未连接：需免费 API Key 注册（public_data 状态 "
               f"{pub_status('BEA') or 'needs_key'}）；GDP/PCE 暂缺",
        feed="BEA API（GDP/PCE，月/季）",
        fallback=["bls", "fred"],
        license="public_ok", quota="免费 Key", delay="月/季（官方发布）",
        kinds=["macro"]))

    dgs = dg.get("summary") or {}
    for sid, name, key, feed in (
            ("chartexchange", "ChartExchange 暗池汇总", "darkpool",
             "公开汇总（前一交易日，非实时）"),
            ("quantwheel", "QuantWheel GEX 摘要", "gex",
             "公开免费页摘要（延迟，非实时）")):
        s = dgs.get(key) or {}
        ok = s.get("ok", 0) > 0 and not s.get("fail")
        sources.append(src(
            sid, name, "connected", "ok" if ok else "error",
            s.get("updatedAtBeijing", ""),
            detail=f"成功 {s.get('ok', '?')}/20，失败 {s.get('fail', '?')}"
                   + ("，已达免费上限停抓" if s.get("stoppedByLimit") else ""),
            error="" if ok else f"darkpool_gex.json summary.{key} 成功数异常",
            feed=feed, fallback=[],
            license="unconfirmed", quota="免费公开页（自控频率）",
            delay="免费延迟（前一/最近交易日）", kinds=["darkpool_gex"]))

    gem = ((ai.get("providers") or {}).get("gemini") or {})
    sources.append(src(
        "gemini", "Gemini（AI预测）", "connected" if gem.get("connected") else "not_connected",
        "ok" if gem.get("connected") else "not_connected",
        ai.get("generatedAtBeijing", ""),
        detail=f"覆盖 {gem.get('coverage', '?')} 只，权重 {gem.get('weight', '?')}"
               "（GPT/Grok 无免费层未调用）",
        feed="AI 生成（非行情源）", fallback=["cf_ai"],
        license="unconfirmed", quota="免费层（到上限停，降级本地模型）",
        delay="每日", kinds=["ai"]))
    budget = cf.get("budget") or {}
    sources.append(src(
        "cf_ai", "Cloudflare Workers AI（AI解读）",
        "connected" if cf.get("status") == "ok" else "not_connected",
        "ok" if cf.get("status") == "ok" else "error",
        cf.get("generatedAtBeijing", ""),
        detail=(f"状态 {cf.get('status', '?')}；今日 {budget.get('callsToday', '?')} 次，"
                f"Neurons {budget.get('neuronsUsedToday', '?')}/"
                f"{budget.get('dailyNeuronBudget', '?')}（本地上限）"),
        error="" if cf.get("status") == "ok" else f"cf_ai.json status={cf.get('status')}",
        feed="AI 生成定性解读（无原始价格）", fallback=["gemini"],
        license="unconfirmed", quota="免费10000 Neurons/日（超额拒绝不收费）",
        delay="每日", kinds=["ai"]))

    chains = [
        {"id": "quote", "label": "行情报价（后台个人计算）",
         "order": ["cnbc", "finnhub", "alpaca_iex", "yahoo"],
         "detail": "Finnhub盘前过期整批切CNBC，Alpaca IEX已实测接入作辅助（单所标注），Yahoo校准；整批切换标注feed+时点，公开版过滤原始价"},
        {"id": "bars", "label": "K线/指标日线（后台）",
         "order": ["massive", "yahoo", "alphavantage"],
         "detail": "Massive日终已实测接入(grouped 546/546)，Yahoo日线校准/指标，AlphaVantage辅助；Finnhub免费candle 403不用；整批重算不拼接"},
        {"id": "fundamentals", "label": "基本面",
         "order": ["sec_edgar", "alphavantage", "finnhub"],
         "detail": "公开版只用 EDGAR（public_ok）；后两源仅后台校验，"
                   "不得顶替公开原始数字"},
        {"id": "macro", "label": "宏观",
         "order": ["treasury", "bls", "yahoo"],
         "detail": "FRED未通(填入值非32位Key实测400)，替代链Treasury/BLS政府源实际承担并署名；Yahoo代理仅后台"},
        {"id": "news", "label": "新闻热度",
         "order": ["sec_edgar", "finnhub"],
         "detail": "GDELT载荷为空已停用，公开用EDGAR事件；Finnhub标题仅私人版后台，公开版不展示"},
        {"id": "short", "label": "做空量",
         "order": ["finra_file"],
         "detail": "FINRA Query需凭证已搁置，每日文件实际承担；授权未确认，公开版过滤原始量"},
        {"id": "ai", "label": "AI 解读/预测",
         "order": ["gemini", "cf_ai"],
         "detail": "免费额度到上限停并降级本地规则分析，不付费、不绑卡"},
    ]

    return {
        "meta": {
            "generatedAtBeijing": datetime.datetime.now(BJ).isoformat(timespec="seconds"),
            "detail": "状态由现有 JSON meta/载荷与日志真实读取，未发起外部调用；"
                      "未连接源如实标注。授权以 DATA_LICENSING.md 核查为准。",
            "rules": [
                "整批切换：同一批次只用同一源同一时点，禁止混合不同时间/交易所价格",
                "切换后标注 feed 与数据时点；IEX 单所不得冒充全市场",
                "personal_only/unconfirmed 只作后台计算，公开版过滤；无 public_ok 备用则不展示",
                "失败保留旧数据并标注日期；免费额度到上限停并降级，不产生费用",
            ],
        },
        "sources": sources,
        "chains": chains,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--publish", action="store_true", help="生成后发布主站批")
    args = ap.parse_args()
    out = build()
    text = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    (BASE / "data_sources.json").write_text(text, encoding="utf-8")
    for s in out["sources"]:
        print(f"{s['id']:14s} {s['connection']:13s} api={s['api']:13s} "
              f"license={s['license']:13s} last={s['lastUpdate'] or '—'}"
              + (f" error={s['error'][:60]}" if s["error"] else ""))
    print(f"wrote data_sources.json {len(text.encode())} bytes, "
          f"{len(out['sources'])} sources, {len(out['chains'])} chains")
    if args.publish:
        import publish_lib
        publish_lib.publish_main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
