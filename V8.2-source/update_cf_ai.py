#!/usr/bin/env python3
"""Cloudflare Workers AI 核心20只解读（免费 Neurons，零 API 费用）。

- 输入只用站内真实数据：indicators.json 指标+规则分析、finnhub_extra
  新闻标题、extra_data 新闻情绪/市场环境；prompt 明令禁止虚构价格、
  概率、目标价，输出五段短文本（多空/新闻影响/市场环境/交易计划
  解释/风险提示），每段截断 fieldMaxChars 字控数据批体积。
- 免费口径（官方 2026-12-27 核对）：每天 10,000 Neurons、00:00 UTC
  重置、超额报错拒绝不自动收费不自动升级、无需绑卡。本地预算计数器
  cf_ai_state.json 按 UTC 日重置，上限默认 8,000 Neurons 留余量；
  达上限停调用并写 status=quota_exhausted。同股同交易日缓存（state
  内），串行调用间隔 1 秒限速。
- 未连接（account_id 未填或 token 未经安全入口注册）不调用、不编造：
  cf_ai.json 写 status=waiting_connection，页面标“暂未接入”，每股
  附规则分析摘要降级展示。额度用完标“AI免费额度已用完”。
- 输出 cf_ai.json 发布到数据批（publish_lib.build_data_files 已纳入，
  阶梯瘦身保批大小）。OpenAI/GPT 保持 freeOnly，本脚本不涉及。
"""
import argparse, datetime, json, pathlib, re, sys, time, urllib.error
from zoneinfo import ZoneInfo

BASE = pathlib.Path.home() / "workspace" / "stock-web"
HELPER_DIR = (pathlib.Path.home() / "workspace" / "custom-connectors"
              / "custom.cloudflare-ai" / "bin")
BJ = ZoneInfo("Asia/Shanghai")
CORE = ["NVDA", "AMD", "AVGO", "MU", "MRVL", "AAPL", "MSFT", "META", "NFLX",
        "AMZN", "GOOGL", "TSLA", "PLTR", "ARM", "SMCI", "COIN", "CRWD",
        "PANW", "ORCL", "QCOM"]
FIELDS = ["bullBear", "newsImpact", "marketEnv", "planExplain", "risk"]
FIELD_ZH = {"bullBear": "多空解读", "newsImpact": "新闻影响",
            "marketEnv": "市场环境", "planExplain": "交易计划解释",
            "risk": "风险提示"}


def log(msg):
    print(f"{datetime.datetime.now(BJ).isoformat(timespec='seconds')} "
          f"[cf-ai] {msg}", flush=True)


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


def rule_summary(item):
    """降级展示：规则引擎方向与价位（真实落盘值，非 AI 文本）。"""
    ai = (item or {}).get("ai") or {}
    return {"src": "rule", "dir": ai.get("direction"),
            "trend": ai.get("trendStrength"), "refBuy": ai.get("refBuy"),
            "buyLo": ai.get("buyLo"), "buyHi": ai.get("buyHi"),
            "stop": ai.get("stop"), "target1": ai.get("target1"),
            "target2": ai.get("target2")}


def build_prompt(sym, item, env, fh_news, ex_news):
    ai = item.get("ai") or {}
    lines = [
        f"股票 {sym}，数据日期 {item.get('asOf')}，现价 {item.get('price')}，"
        f"涨跌 {item.get('chgPct')}%，EMA9 {item.get('ema9')}，EMA20 {item.get('ema20')}，"
        f"RSI14 {item.get('rsi')}，ATR {item.get('atr')}，量比 {item.get('rvol')}，"
        f"VWAP {item.get('vwap')}，支撑 {item.get('support')}，阻力 {item.get('resistance')}。",
        f"规则引擎方向 {ai.get('direction')}，趋势强度 {ai.get('trendStrength')}/100，"
        f"参考买入 {ai.get('refBuy')}，买入区间 {ai.get('buyLo')}–{ai.get('buyHi')}，"
        f"止损 {ai.get('stop')}，目标1 {ai.get('target1')}，目标2 {ai.get('target2')}，"
        f"风险回报比 {ai.get('riskReward')}。依据：{'；'.join(ai.get('reasons') or [])}。",
        f"市场环境 {env.get('label')}（环境分 {env.get('score')}，QQQ {env.get('qqqTrend')}，"
        f"SPY {env.get('spyTrend')}，VIX {env.get('vix')}）。",
    ]
    if fh_news:
        lines.append("近期新闻标题：" + "；".join(
            f"{n[0][:90]}（{n[1]} {n[2]}）" for n in fh_news[:3]))
    if ex_news and ex_news.get("count7d") is not None:
        lines.append(f"近7日新闻 {ex_news['count7d']} 条，词典情绪分 "
                     f"{ex_news.get('score')}（粗糙未验证，仅作风险提示）。")
    user = "\n".join(lines)
    system = (
        "你是美股技术分析解读助手。只根据用户给出的真实指标、规则价位和"
        "新闻标题做解读；禁止虚构任何价格、概率、涨幅、目标价或未给出的"
        "事实，禁止给出保证收益表述；输出中禁止复述任何具体价格数字"
        "（现价/均线/支撑阻力/止损目标一律用关键位/区间/止损位等"
        "定性说法代替，公开版不展示原始价格）；新闻只谈标题层面的可能影响并注明"
        "不确定。只输出一个 JSON 对象，不要 markdown 代码块，键为 "
        "bullBear/newsImpact/marketEnv/planExplain/risk，值均为中文短句"
        "（每段不超过36字）：bullBear=多空解读，newsImpact=新闻影响，"
        "marketEnv=市场环境，planExplain=交易计划解释（解释给定区间/止损/"
        "目标的逻辑，不改价位），risk=风险提示。")
    return [{"role": "system", "content": system},
            {"role": "user", "content": user}]


def parse_ai_text(text, max_chars):
    """解析模型 JSON；字段截断，含未校准概率表述的字段整段过滤。"""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except Exception:
        return None
    out = {}
    for k in FIELDS:
        v = obj.get(k)
        if not isinstance(v, str) or not v.strip():
            return None
        v = v.strip()[:max_chars]
        if "%" in v or "％" in v or "概率" in v:
            v = "（含未校准概率表述，已过滤）"
        out[k] = v
    out["src"] = "cloudflare-ai"
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--publish", action="store_true", help="发布数据批")
    ap.add_argument("--force", action="store_true",
                    help="忽略同股同日缓存重跑（仍受每日预算上限约束）")
    args = ap.parse_args()

    cfg = load_json("cf_ai_config.json", {}) or {}
    model = cfg.get("model") or "@cf/zai-org/glm-4.7-flash"
    budget = float(cfg.get("dailyNeuronBudget") or 8000)
    max_tokens = int(cfg.get("maxTokens") or 600)
    max_chars = int(cfg.get("fieldMaxChars") or 36)
    acct = (cfg.get("account_id") or "").strip()

    ind = load_json("indicators.json", {}) or {}
    core = ind.get("core") or {}
    meta = ind.get("meta") or {}
    env = meta.get("env") or {}
    as_of = meta.get("asOfDate")
    fh = (load_json("finnhub_extra.json", {}) or {}).get("symbols") or {}
    ex = (load_json("extra_data.json", {}) or {}).get("symbols") or {}

    now_bj = datetime.datetime.now(BJ)
    utc_date = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    state = load_json("cf_ai_state.json", {}) or {}
    if state.get("utcDate") != utc_date:  # 00:00 UTC 重置，与官方额度一致
        state = {"utcDate": utc_date, "neuronsUsed": 0.0, "calls": 0,
                 "cache": state.get("cache") or {}}
    cache = state.setdefault("cache", {})

    symbols, status, note = {}, None, ""
    helper = None
    if not acct:
        status = "waiting_connection"
        note = "Cloudflare AI暂未接入（account_id未填/token未连接），显示规则分析"
    else:
        sys.path.insert(0, str(HELPER_DIR))
        try:
            import cloudflare_ai as helper
        except Exception as e:
            status, note = "failed", f"连接器helper加载失败：{type(e).__name__}"

    if helper is not None:
        done = failed = 0
        stop_reason = None
        for i, sym in enumerate(CORE):
            item = core.get(sym)
            if not item or not item.get("price"):
                symbols[sym] = rule_summary(item)
                continue
            ck = f"{sym}@{as_of}"
            if not args.force and ck in cache:
                symbols[sym] = cache[ck]
                done += 1
                continue
            if stop_reason:
                symbols[sym] = rule_summary(item)
                continue
            fh_news = ((fh.get(sym) or {}).get("news") or [])
            ex_news = ((ex.get(sym) or {}).get("news") or {})
            messages = build_prompt(sym, item, env, fh_news, ex_news)
            prompt_chars = sum(len(m["content"]) for m in messages)
            est = helper.estimate_neurons(prompt_chars, max_tokens)
            if state["neuronsUsed"] + est > budget:
                stop_reason = "quota_exhausted"
                note = (f"AI免费额度已用完（本地预算{budget:.0f} Neurons/日，"
                        f"已用{state['neuronsUsed']:.0f}），显示规则分析；"
                        "额度00:00 UTC重置")
                symbols[sym] = rule_summary(item)
                continue
            if i:
                time.sleep(1.0)  # 串行限速
            try:
                resp = helper.run_model(messages, model=model, acct=acct,
                                        max_tokens=max_tokens)
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "replace")[:300]
                symbols[sym] = rule_summary(item)
                failed += 1
                if e.code == 429 or "limit" in body.lower():
                    stop_reason = "quota_exhausted"
                    note = "AI免费额度已用完（Cloudflare返回限额），显示规则分析；额度00:00 UTC重置"
                elif e.code in (401, 403):
                    stop_reason = "failed"
                    note = f"Cloudflare AI鉴权失败（HTTP {e.code}，查token权限），显示规则分析"
                else:
                    log(f"{sym} HTTP {e.code}: {body[:120]}")
                continue
            except Exception as e:
                symbols[sym] = rule_summary(item)
                failed += 1
                if type(e).__name__ == "DynamicCredentialError":
                    stop_reason = "waiting_connection"
                    note = "Cloudflare AI暂未接入（token未经安全入口连接），显示规则分析"
                else:
                    log(f"{sym} failed: {type(e).__name__} {str(e)[:120]}")
                continue
            text = helper.extract_text(resp)
            used = helper.neurons_from_usage(
                helper.extract_usage(resp), prompt_chars, len(text))
            state["neuronsUsed"] = round(state["neuronsUsed"] + used, 2)
            state["calls"] += 1
            parsed = parse_ai_text(text, max_chars)
            if parsed:
                symbols[sym] = parsed
                cache[ck] = parsed
                done += 1
            else:
                symbols[sym] = rule_summary(item)
                failed += 1
                log(f"{sym} unparseable AI output, rule fallback")
            write_json("cf_ai_state.json", state)  # 每股落账，防中断丢计数
        if stop_reason:
            status = stop_reason
        elif done == len(CORE):
            status, note = "ok", "Cloudflare Workers AI免费层解读"
        elif done:
            status = "partial"
            note = f"Cloudflare AI解读{done}/{len(CORE)}只，其余显示规则分析"
        else:
            status, note = "failed", "Cloudflare AI今日未更新，显示规则分析"

    if status == "waiting_connection":
        for sym in CORE:
            symbols.setdefault(sym, rule_summary(core.get(sym)))
    # 缓存只留最近 3 个交易日，防 state 膨胀
    keep = sorted({k.split("@")[-1] for k in cache})[-3:]
    state["cache"] = {k: v for k, v in cache.items()
                      if k.split("@")[-1] in keep}
    write_json("cf_ai_state.json", state)

    out = {
        "status": status,
        "statusNote": note,
        "model": model,
        "generatedAtBeijing": now_bj.strftime("%Y-%m-%d %H:%M"),
        "asOfDate": as_of,
        "marketStatus": meta.get("marketStatus"),
        "budget": {"dailyNeuronBudget": budget,
                   "neuronsUsedToday": state["neuronsUsed"],
                   "callsToday": state["calls"], "utcDate": utc_date,
                   "note": "免费10000 Neurons/日00:00 UTC重置，本地上限留余量；"
                           "超额拒绝不收费"},
        "fieldZh": FIELD_ZH,
        "symbols": symbols,
        "disclaimer": "AI解读基于站内指标与新闻标题生成，可能出错，非投资建议；"
                      "价位以规则引擎落盘值为准",
    }
    write_json("cf_ai.json", out)
    log(f"cf_ai.json status={status} symbols={len(symbols)} "
        f"neuronsUsed={state['neuronsUsed']}/{budget:.0f} note={note}")
    if args.publish:
        sys.path.insert(0, str(BASE))
        import publish_lib
        print(publish_lib.publish_data())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
