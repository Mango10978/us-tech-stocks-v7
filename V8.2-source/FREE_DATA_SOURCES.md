# 免费数据源分工（Alpaca IEX / Finnhub / Alpha Vantage）

> 状态（2026-12-27）：Finnhub 已连接（Secure Vault）；Alpaca 与
> Alpha Vantage 仅建框架、**用户尚未注册 key**，未接入现有
> index.html / publish_lib.py / updater，未发布。全部免费，不买付费层。
> 限额与端点于 2026-12-27 核对官方文档，来源见各连接器 CONNECTOR.md：
> `~/workspace/custom-connectors/custom.alpaca/`、
> `custom.alpaca-secret/`、`custom.alphavantage/`、`custom.finnhub/`。

## 三源分工

| 源 | 角色 | 免费限额 | 覆盖/口径 |
|---|---|---|---|
| Alpaca Basic | 盘中快照/分钟线批量主力（接入后） | 历史 API 200 次/分（自限 180）；WS 30 只（未用） | 实时仅 **IEX 单交易所**；量/VWAP 非全市场；历史自 2016，近 15 分钟 SIP 受限 |
| Finnhub | 当前报价、基本面/分析师、新闻（现状主力） | 60 次/分 | 报价为延迟/免费口径，页面须标延迟与价格时间（现状已标） |
| Alpha Vantage | 日线交叉核对 + 三大报表补充 | **25 次/天**（自限预算 24 + ≥13 秒间隔） | 日线 compact 最近 100 根；OVERVIEW/盘中/复权日线现为 Premium，免费禁用 |

## 用量预算（防烧配额）

- Alpaca：核心 26 只 snapshot = 1 次调用；546 只预置池 ≈ 11 次/轮
  （50 只/请求分批），远低于 200/分。盘中每分钟一轮核心池即可，
  全池低频（如每 15 分钟）且必须标 `feed=iex` 覆盖说明。
- Finnhub：维持现状 26 只/轮 ≈ 26 次/分 < 60；Alpaca 接入后可降为
  基本面/新闻/报价校验，不再每分钟扫价格。
- Alpha Vantage：1 调用 = 1 标的 × 1 function。建议日分配（≤24）：
  热门 5 只日线核对 + 财报轮换 10 只（INCOME/BALANCE/CASH_FLOW 三选一
  轮换，缓存 7 天）+ 备用 1，其余留空。禁止 546 只全池扫（≈23 天）。
- 缓存优先：Alpaca snapshot 15 秒/日线 12 小时；AV 日线 20 小时/
  财报 7 天；缓存命中不计配额。

## 降级顺序（每类数据）

1. 盘中价格：Alpaca IEX snapshot → Finnhub quote → stale 缓存
   （标 `source=stale_cache` + age + 价格时间）→ 显示不可用，不编造。
2. 日线/历史 bar：Alpaca bars（iex；15 分钟前历史可用 delayed_sip
   并标覆盖）→ Alpha Vantage TIME_SERIES_DAILY compact → stale 缓存。
3. 基本面：Finnhub → Alpha Vantage 三大报表 → stale 缓存。
   （AV OVERVIEW 为 Premium，永不调用。）
4. 新闻/分析师：Finnhub 独占；失败显示旧数据日期，不用 AV 新闻
   （Premium）顶替。
5. 任一源未连接：输出 `status=not_connected, data=null`，页面保持
   现有 Finnhub 口径，不显示假数据、不标"实时"。
6. 429/限流字段：该源本轮硬停、切下一源，不循环重试。

## 标注规则（接入时必须）

- Alpaca 数据一律带 `feed=iex` 与 coverage 说明（单交易所、量非全市场），
  不得称"全市场实时价/成交量"。
- 延迟价标延迟与价格时间；旧收盘不标盘前；stale 缓存标 age。
- 三源价格不一致时以交叉核对标记异常（沿用现有校准库 >1% 标异常思路），
  不静默平均。

## 密钥与注册（待用户）

- Alpaca：注册免费 Paper 账户生成 key+secret；Secure Vault 单连接只存
  一个 api_key，故拆 `custom.alpaca`（Key ID 头）+
  `custom.alpaca-secret`（Secret 头）两条安全入口分别填。
  同请求双 surrogate 替换需首次真实调用验证；失败不落文件/env 绕过。
- Alpha Vantage：support 页领免费 key，一条安全入口填
  （query param `apikey`）。
- 所有 key/secret 绝不进聊天、文件、网页、env、日志。

## 许可提醒

三源免费层均为个人/非商业或受限展示口径。页面公开分享/商业化前，
需逐源核对展示与再分发授权；本文件不构成授权确认。
