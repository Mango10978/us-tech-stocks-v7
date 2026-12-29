#!/usr/bin/env python3
"""可切换数据接口层（2026-12-27 数据授权治理）。

目的：换供应商时只改本文件配置，不重建网站/评分/排名/预测框架。
每个 provider 声明授权标记，public_filter 发布时按标记自动过滤：
  public_ok      明确允许公开网站展示（含缓存/衍生，以条款为准）
  personal_only  仅个人用途：后台可抓取计算，公开版必须过滤原始值与价格型衍生值
  paid_required  公开展示需付费/书面授权，未取得前按 personal_only 处理
  unconfirmed    条款未确认，按 personal_only 处理（宁严勿松）

统一接口（各 updater 逐步迁移到此层，现阶段为骨架+注册表）：
  quote(symbol) -> {price, chgPct, ts, source, license}
  bars(symbol, interval, range) -> [{t,o,h,l,c,v}]
  profile(symbol) -> {name, sector, exchange, ...}
  news(symbol, days) -> [{title, source, ts, url}]
  fundamentals(symbol) -> {revenue, eps, ...}
所有返回必须带 source 与 license 字段，发布层据此决定是否公开。
"""
from dataclasses import dataclass, field

PUBLIC_OK = "public_ok"
PERSONAL_ONLY = "personal_only"
PAID_REQUIRED = "paid_required"
UNCONFIRMED = "unconfirmed"


@dataclass
class Provider:
    name: str
    kinds: list                 # quote/bars/profile/news/fundamentals/macro/short_volume
    license_public: str         # 上面四种标记
    delay: str = ""
    quota: str = ""
    terms_url: str = ""
    note: str = ""
    enabled: bool = True
    extra: dict = field(default_factory=dict)


# 注册表：授权结论以 DATA_LICENSING.md 核查表为准，变更先改文档再改这里。
PROVIDERS = {
    "finnhub": Provider(
        "Finnhub 免费", ["quote", "profile", "news", "fundamentals"],
        PERSONAL_ONLY, delay="免费延迟价", quota="60次/分",
        terms_url="https://finnhub.io/terms-of-service",
        note="条款明文：所有套餐严格个人用途，未经书面批准不得再分发数据及衍生结果。"),
    "yahoo": Provider(
        "Yahoo Finance chart", ["quote", "bars"],
        PERSONAL_ONLY, delay="盘中约15分钟", quota="无key公开源，限速自控",
        terms_url="https://legal.yahoo.com/us/en/yahoo/terms/product-atos/apiforydn/index.html",
        note="个人用途，禁止再分发。"),
    "alphavantage": Provider(
        "Alpha Vantage 免费", ["bars", "fundamentals"],
        PERSONAL_ONLY, delay="日线/季报", quota="25次/天",
        terms_url="https://www.alphavantage.co/terms_of_service/",
        note="免费层个人用途，公开展示需授权（见核查表）。"),
    "sec_edgar": Provider(
        "SEC EDGAR", ["fundamentals", "profile"],
        PUBLIC_OK, delay="财报申报后", quota="10次/秒 fair access，需UA标识",
        terms_url="https://www.sec.gov/about/privacy-information",
        note="美国政府公开数据，财报/基本面可公开引用，须遵守fair access与署名规范。"),
    "fred": Provider(
        "FRED (St. Louis Fed)", ["macro"],
        UNCONFIRMED, delay="日/周/月", quota="免费key 120次/分",
        terms_url="https://fred.stlouisfed.org/legal/terms_of_use.html",
        note="有条件公开：逐序列核版权标签+署名；全文禁缓存与摘要冲突，未确认前按personal_only过滤。"),
    "finra": Provider(
        "FINRA Query API", ["short_volume"],
        UNCONFIRMED, delay="次日", quota="Public Credential免费10GB/月",
        terms_url="https://developer.finra.org/specific-terms-equity-data",
        note="有条件公开：仅非商业+署名+不收费+终端不得再分发，衍生明确允许；AI评分用途未确认，落实条件后升级public_ok。"),
    "stooq": Provider(
        "Stooq", ["bars"],
        UNCONFIRMED, delay="日线", quota="免费下载",
        terms_url="https://stooq.com/q/d/l/",
        note="免费日线下载，公开展示授权待条款确认。"),
    "massive": Provider(
        "Massive (原Polygon) 免费", ["bars"],
        PERSONAL_ONLY, delay="日终(美东20:15后可拉当日)", quota="5次/分,2年历史",
        terms_url="https://massive.com/terms",
        note="2026-12-27用户方案定为主要历史源(grouped日终1次拉全市场)；Key实测414未修通，待重新填Bearer Key验证后生效，现Yahoo实际承担；"
             "免费层个人用途,无snapshot/quote,公开/商用展示需付费授权（见核查表）。",
        enabled=True,
        extra={"connector": "custom.massive2",
               "helper": "~/workspace/custom-connectors/custom.massive/bin/massive.py",
               "role": "primary_eod_daily_bars"}),
    "fmp": Provider(
        "FMP 免费", ["quote", "profile", "fundamentals", "news"],
        PERSONAL_ONLY, delay="延迟", quota="250次/天",
        terms_url="https://site.financialmodelingprep.com/terms-of-service",
        note="免费层个人用途，公开/商用需付费（见核查表）。", enabled=False),
    "tiingo": Provider(
        "Tiingo 免费", ["quote", "bars", "news"],
        PERSONAL_ONLY, delay="IEX/延迟", quota="50次/时",
        terms_url="https://www.tiingo.com/about/terms",
        note="免费层个人/内部用途，公开展示需授权（见核查表）。", enabled=False),
    "alpaca_iex": Provider(
        "Alpaca IEX 免费", ["quote", "bars"],
        PERSONAL_ONLY, delay="IEX单交易所实时", quota="200次/分",
        terms_url="https://alpaca.markets/terms",
        note="个人用途，禁止再分发；未连接（待用户注册）。", enabled=False),
}


def license_of(provider_key):
    p = PROVIDERS.get(provider_key)
    return p.license_public if p else UNCONFIRMED


def public_allowed(provider_key):
    """发布层判定：只有明确 public_ok 才允许公开原始值。"""
    return license_of(provider_key) == PUBLIC_OK


def active_providers(kind=None):
    return {k: p for k, p in PROVIDERS.items()
            if p.enabled and (kind is None or kind in p.kinds)}


# 故障切换顺序（2026-12-27）：主源失败/限流时按此顺序换备用源。
# bars: Yahoo 主源(盘中) → Massive 备用历史日线(日终,5次/分,grouped
#       1次拉全市场) → Alpha Vantage(25次/天,省着用) → Stooq(授权未确认,最后)。
# 未连接/未启用的源(fmp/tiingo/alpaca_iex)不在链内,启用后手动插入。
FALLBACK_ORDER = {
    "bars": ["massive", "yahoo", "alphavantage", "stooq"],  # Massive日终为主要历史源（Key修通验证后生效，现Yahoo实际承担）
    "quote": ["finnhub", "alpaca_iex", "yahoo"],  # Alpaca IEX辅助单所，接入后标注非全市场
    "fundamentals": ["sec_edgar", "finnhub", "alphavantage"],
    "profile": ["finnhub", "sec_edgar"],
    "news": ["finnhub"],
    "macro": ["fred"],
    "short_volume": ["finra"],
}


def fallback_chain(kind):
    """该 kind 的可用源顺序：只含 enabled 且声明了该 kind 的 provider。"""
    return [k for k in FALLBACK_ORDER.get(kind, [])
            if k in PROVIDERS and PROVIDERS[k].enabled
            and kind in PROVIDERS[k].kinds]


def try_fallback(kind, fetchers):
    """按 fallback_chain 依次调用 fetchers[key]()，首个成功即返回。

    fetchers: {provider_key: callable() -> result}；result 为真值且
    不是带 status!=ok 的 dict 视为成功。返回
    {status, provider, license, data, attempts:[{provider,status}]}；
    全部失败 data=None，不编造。调用方负责各 fetcher 的限流/缓存。
    """
    attempts = []
    for key in fallback_chain(kind):
        fn = fetchers.get(key)
        if fn is None:
            attempts.append({"provider": key, "status": "no_fetcher"})
            continue
        try:
            result = fn()
        except Exception as e:
            attempts.append({"provider": key,
                             "status": f"error:{type(e).__name__}"})
            continue
        if isinstance(result, dict) and result.get("status") not in (None, "ok"):
            attempts.append({"provider": key, "status": result["status"]})
            continue
        if not result:
            attempts.append({"provider": key, "status": "empty"})
            continue
        attempts.append({"provider": key, "status": "ok"})
        return {"status": "ok", "provider": key, "source": key,
                "license": license_of(key), "data": result,
                "attempts": attempts}
    return {"status": "all_failed", "provider": None, "source": None,
            "license": UNCONFIRMED, "data": None, "attempts": attempts}


def massive_daily_bars(symbol, days=400):
    """备用历史日线：经 custom.massive2 helper 拉日终 aggregates。

    返回 try_fallback 兼容的信封；成功时 data=[{date,t,o,h,l,c,v,vw}]
    （date 按 Massive 规则 t+3h 取美东日历日）。personal_only，
    原始值不得进公开版。helper 自带 13 秒间隔/预算/缓存/429 硬停。
    """
    import importlib.util
    from datetime import datetime, timedelta, timezone
    from pathlib import Path
    from zoneinfo import ZoneInfo
    helper = Path("~/workspace/custom-connectors/custom.massive/bin/"
                  "massive.py").expanduser()
    spec = importlib.util.spec_from_file_location("massive_helper", helper)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    to = datetime.now(ZoneInfo("America/New_York")).date()
    frm = to - timedelta(days=days)
    out = mod.cmd_bars(symbol, frm.isoformat(), to.isoformat(), "day",
                       mod.DEFAULT_DAILY_BUDGET)
    if out.get("status") != "ok":
        return out
    bars = []
    for r in (out.get("data") or {}).get("results") or []:
        dt = datetime.fromtimestamp(r["t"] / 1000, timezone.utc) \
            + timedelta(hours=3)
        bars.append({"date": dt.astimezone(
                         ZoneInfo("America/New_York")).date().isoformat(),
                     "t": r["t"], "o": r.get("o"), "h": r.get("h"),
                     "l": r.get("l"), "c": r.get("c"), "v": r.get("v"),
                     "vw": r.get("vw")})
    return {**out, "data": bars, "bars_count": len(bars)}


if __name__ == "__main__":
    for k, p in PROVIDERS.items():
        print(f"{k:14s} {p.license_public:14s} enabled={p.enabled} kinds={','.join(p.kinds)}")
