# 数据授权核查表（2026-12-27）

原则：公开合规模式维持；无明确公开展示授权的数据不公开；不买套餐、不绑卡、不产生费用。
证据等级：【官方确认】官方条款/定价原文；【实测】真实调用；【未确认】官方未明说或仅第三方转述。

## 结论表

| 数据源 | 免费公开网站展示 | 缓存后展示 | 衍生（评分/指标）公开 | 额度/延迟 | 结论 |
|---|---|---|---|---|---|
| SEC EDGAR | ✅【官方确认】政府/申报内容 free to access and reuse | ✅ 官方 bulk ZIP 支持建库 | ✅ | 无key，≤10次/秒，须UA；XBRL延迟<1分钟 | **可合法免费公开**（基本面/财报） |
| FINRA Query API | ⚠️【官方确认】仅非商业、署名、不收费、终端不得再分发 | ⚠️ 保留条款N/A | ✅ 明确允许衍生（非商业内）；AI评分用途【未确认】 | Public Credential免费10GB/月 | **有条件公开**（做空量/ATS，走API路线非网站抓取） |
| FRED | ⚠️【官方确认】按序列版权标签，Public Domain/Citation required署名可展示 | ❌ 全文禁store/cache/archive（与摘要冲突【未确认】） | ⚠️ 衍生图受底层版权约束；禁AI训练 | 免费key，120次/分 | **有条件公开**（宏观，逐序列核标签，保守不缓存原始序列） |
| Finnhub免费 | ❌【官方确认】所有套餐严格个人用途 | ❌ 再分发 | ❌ 衍生结果亦限制 | 60次/分 | 只能个人；公开需书面批准/企业授权（付费） |
| Yahoo chart | ❌ 个人用途禁再分发 | ❌ | ❌ | 约15分钟延迟 | 只能个人 |
| Alpha Vantage免费 | ❌【官方确认】个人非商业，向他人提供信息=商业用途 | ❌ 公开即商业用途 | ❌ 需商业安排 | 25次/日 | 只能个人；公开需付费授权 |
| Massive(原Polygon)免费 | ❌【官方确认】Individual use，禁share/publish | ❌ 个人存储可、公开不行 | ❌ 他人看衍生数值需Business | 5次/分，日终 | 只能个人；公开需Business（第三方转述$2,499/月【未确认】） |
| FMP免费 | ❌【官方确认】展示/再分发需Data Display协议 | ❌ | ❌ 明文禁对外衍生分析/信号 | 250次/日，日终，无需卡【官方确认】 | 只能个人；公开需Enterprise询价 |
| Tiingo免费 | ❌【官方确认】Internal Use Only | ❌ 免费层连持久缓存都禁止 | ❌ 衍生不得持久保存 | 50次/时 | 只能个人临时计算；公开需Display Redistribution $250/月起【官方确认】 |
| Alpaca IEX免费 | ❌ 个人用途禁再分发 | ❌ | ❌ | IEX单所实时 | 只能个人 |
| Stooq | ❌【未确认-第三方转述】个人使用，再分发需同意 | ❌ 无授权依据 | ❌ | 免费日线 | 只能个人；官方原文待浏览器复核 |
| Nasdaq（含延迟/Data Link免费集） | ❌【官方确认】延迟也须Global Data Agreement分发商框架 | ❌ 禁数据库再分发 | ❌ 衍生仅内部 | 授权制 | 必须付费授权 |
| IEX Cloud | 已停服（2024-08-31） | — | — | — | 不可用 |

## 推荐组合（零费用）

1. **公开层**：SEC EDGAR 基本面/财报（营收/EPS/资产负债，缓存+衍生评分均可）+ FINRA Query API 做空数据（非商业署名）+ FRED 宏观（逐序列核版权+署名）+ 自算评分/排名/方向（注意：评分若源于个人用途行情，严格说仍属衍生风险，现合规模式已只留无价格数值层）。
2. **个人层（后台）**：Finnhub/Yahoo/Alpha Vantage 继续抓取计算供个人分析，公开版经 public_filter 过滤。
3. **行情公开展示**：无真正免费且明确授权的来源；要恢复价格展示只能：①Finnhub等书面批准 ②付费分发授权（最低公开价 Tiingo $250/月起）③网站改私人访问。

## 可切换接口

`providers.py` 注册表：每源声明 kinds 与 license_public（public_ok/personal_only/paid_required/unconfirmed），
统一 quote/bars/profile/news/fundamentals 接口约定，返回带 source+license；
`public_filter.py` 发布时按标记过滤。换供应商只改注册表与对应 fetcher，不动评分/排名/预测框架与页面。
FINRA/FRED 为 conditional：注册表暂标 unconfirmed（按 personal_only 过滤），落实署名/非商业/逐序列核查后再升级 public_ok。

## 未确认清单
- Stooq 官方条款原文（需真实浏览器复核）；Massive/Tiingo 免费注册是否绑卡；Massive Business 官方价。
- FINRA API 数据用于 AI 评分；FRED 缓存条款内部冲突的官方解释；网站带引流是否仍算 FINRA 非商业。
