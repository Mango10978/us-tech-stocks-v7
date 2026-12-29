# 美股科技股分析系统 API 规范

只读、无密钥的公开数据接口。机器可读规范见同目录 [`openapi.json`](./openapi.json)
（OpenAPI 3.0.3）；本地只读 MCP（stdio）见 [`../mcp/`](../mcp/README.md)。

> **先分清两层口径，这是本规范最重要的一条：**
>
> 1. **现有层（已上线）**：静态 JSON 文件。主站
>    `https://us-tech-stocks.litepage.site` 与数据项目
>    `https://us-tech-stocks-data.litepage.site` 发布的 gzip 包装 JSON，
>    无查询参数、无鉴权、无统一信封，字段为页面内部口径。
> 2. **规划层（未上线）**：`/api/v1/*` 标准 REST 端点，统一信封
>    `data + meta{asOf,source,delay,scope} + error`。当前是**静态托管**，
>    无法执行服务端筛选、鉴权、限流与单股端点，所以规划层只是契约，
>    **现在调用不会有响应**；落地需要后端或边缘函数。在此之前请用现有层
>    静态 JSON，或用本地 MCP 在客户端完成同样的筛选与口径标注。

## 统一信封（规划层 / MCP 工具结果）

```json
{
  "data": { "...": "业务数据，失败时为 null" },
  "meta": {
    "asOf": "2026-12-26 00:05",
    "source": "scores.json",
    "delay": "每日收盘后重算，非盘中实时",
    "scope": "核心20只完整五项评分"
  },
  "error": null
}
```

- `meta.asOf`：数据时间（北京时间字符串或数据日期）。引用任何数字必须带它。
- `meta.source`：来源文件/服务。
- `meta.delay`：延迟口径。价格是**免费延迟价或收盘价，永远不要称实时价**。
- `meta.scope`：覆盖与口径。核心20只为完整口径、约550只预置池为简化口径、
  目录内池外股票只有名称/交易所；**不同 scope 的总分不可直接比较**。
- 失败时 `data=null`，`error={code,message}`。错误码：
  `INVALID_ARGUMENT`、`SYMBOL_NOT_FOUND`（不在全美股目录）、
  `SYMBOL_NOT_IN_POOL`（在目录但不在分析池，不编造数据）、
  `INDICATORS_NOT_PUBLISHED`、`AI_ANALYSIS_NOT_AVAILABLE`、
  `RATE_LIMITED`、`UPSTREAM_UNAVAILABLE` / `UPSTREAM_HTTP_<status>`。

## 现有层端点（静态 JSON，已上线）

全部 `GET`、无鉴权、响应为 `{"gz":"<base64 gzip JSON>"}` 包装
（客户端须同时接受明文 JSON，解包示例见下）。

| 文件 | 域名 | 内容 | 时间字段 | 更新/延迟口径 |
|---|---|---|---|---|
| `prices.json` | 主站 | 核心20只+6基准价格、`phase` 时段 | `fetchedAtBeijing`、`quotes.*.priceTimeBeijing` | Finnhub **免费延迟价，非实时**；盘中约每60秒更新，休市停更为最后可用价 |
| `scores.json` | 主站 | 核心20只五项评分、交易计划 | `date`（评分日）、`generatedAtBeijing` | 每日收盘后重算 |
| `ai_models.json` | 主站 | 本地/Gemini/GPT/Grok 与合并预测、权重 | `predDateEt`、`generatedAtBeijing` | 每日更新；概率为回测校准口径 |
| `track_record.json` | 主站 | 各模型近30/90天准确率/Brier/样本 | `generatedAtBeijing` | 每日更新；未到期样本不计入 |
| `darkpool_gex.json` | 主站 | 核心20只暗池/GEX 汇总 | `summary.*.updatedAtBeijing` | 免费延迟/前一交易日汇总，非实时 |
| `extra_data.json` | 主站 | 财报/IV/做空/宏观/新闻情绪 | `generatedAtBeijing` | 每日更新，仅保守调整置信度 |
| `analyst_targets.json` | 主站 | 机构目标价汇总 | `generatedAtBeijing` | 每日更新，数据越旧权重越低 |
| `backtest.json` | 主站 | 历史回测与概率校准参数 | `generatedAtBeijing`、`evalEnd` | 低频更新 |
| `universe.json` | 数据项目 | 约550只预置池简化评分/价位/概率 | `date`、`generatedAtBeijing` | 每日收盘后更新 |
| `symbols.json` | 数据项目 | 全美股目录约5,979条 | `date`、`generatedAtBeijing` | 每日更新 |
| `indicators.json` | 主站 | 技术指标+预生成 AI 分析 | `generatedAtBeijing`（规划） | **尚未发布**，404 属正常；发布后 MCP 工具自动可用 |

### 主要字段

- `prices.json`：`phase`（盘前/盘中/盘后/休市）、`quotes{SYM:{price, change,
  changePercent, high, low, open, prevClose, priceTime, priceTimeBeijing}}`。
- `scores.json`：`symbols{SYM:{score, prevScore, verdict, legs[5], plans,
  ref, volRatio, volLabel, relQQQ20, rsPctPool, rsPctSector, sector}}`。
  `legs` 顺序为市场环境/相对强弱/价格结构/期权结构/资金流；
  `plans` 每项为位置数组 `[类型, 触发, 止损, 目标1, 目标2, 盈亏比, 状态]`。
- `ai_models.json`：`providers{local/gemini/gpt/grok:{weight, connected, ...}}`、
  `symbols{SYM:{local, gemini, gpt, grok, merged, disagreementPp}}`，
  每模型为 `{"1"|"5"|"20":{prob, exp}}`（概率% / 期望价）。
  **gpt/grok 为 `null` 表示未实际运行、权重 0**，不是预测为零。
- `track_record.json`：`models{模型:{d30:{n, accuracyPct, brier}, d90:{...},
  pending, total}}`。`n`=已到期样本数；`accuracyPct/brier` 为 `null`
  表示样本积累中，**不代表 0%**。
- `universe.json`：`fields` 列名表 + `rows` 位置数组（列序一致）：
  `symbol, name, sector, pools, price, chgPct, score, legs, rsi, ma20,
  support20, resistance20, prob1, prob5, prob20, exp20, spark60, chg60Pct,
  mom20, relQQQ20, rsPctPool, rsPctSector, volRatio`。
  `legs` 为 5 位数字串（`0=-1, 1=0, 2=+1`；趋势/动量/RSI/均线/位置）。
  `support20/resistance20` 是 20 日背景位，**非近端触发价**。
- `symbols.json`：`rows` 为 `"代码|名称|交易所代码"` 字符串数组。
  目录内池外股票只有这三项，任何评分/价格/预测都不得编造。
- `indicators.json`（规划结构）：`generatedAtBeijing` +
  `symbols{SYM:{indicators:{...}, aiAnalysis:{...}}}`。发布前字段以实际文件为准，
  客户端应原样透传、不猜语义。

### gzip 解包示例

```python
import base64, gzip, json, urllib.request
raw = urllib.request.urlopen(
    "https://us-tech-stocks.litepage.site/prices.json", timeout=30).read()
obj = json.loads(raw)
if isinstance(obj, dict) and "gz" in obj:
    obj = json.loads(gzip.decompress(base64.b64decode(obj["gz"])))
```

## 规划层端点（/api/v1/*，未上线）

统一信封（见上），字段全命名、不用位置数组；支持 `limit/offset` 分页、
`ETag`/`If-None-Match` 条件请求与 `Cache-Control`（均为规划）。

| 端点 | 说明 |
|---|---|
| `GET /api/v1/rankings?limit&offset&sector&minScore` | 预置池简化评分排名 |
| `GET /api/v1/stocks/{symbol}` | 单股合并视图（quote+score+levels+predict） |
| `GET /api/v1/stocks/{symbol}/quote` | 价格（延迟/收盘口径见 meta） |
| `GET /api/v1/stocks/{symbol}/score` | 五项评分（scope 标注口径） |
| `GET /api/v1/stocks/{symbol}/levels` | 触发/止损/目标 + 20日背景位 |
| `GET /api/v1/stocks/{symbol}/predict` | 多模型 1/5/20 日概率与期望价 |
| `GET /api/v1/stocks/{symbol}/indicators` | 技术指标（indicators.json 透传） |
| `GET /api/v1/stocks/{symbol}/ai-analysis` | 预生成 AI 分析（透传，非实时生成） |
| `GET /api/v1/models/accuracy` | 模型战绩 |
| `GET /api/v1/health` | 数据源健康状态 |
| `GET /api/v1/symbols?query&limit` | 目录搜索，标注 core20/pool/directory-only |

HTTP 状态：`200` 成功；`400` 参数错误；`404` 代码不在目录/分析池；
`429` 限流；`503` 上游数据不可用或 indicators 未发布。
错误响应同样使用信封（`data=null`）。

## 延迟与口径（硬规则）

- 价格：Finnhub 免费**延迟价**，休市为最后可用价；预置池为**收盘价**。
  任何引用必须带价格时间与 `phase`，不得称实时价，不得把旧收盘标成今日盘前。
- 评分/排名/预测：**每日口径**，带评分日/预测日；盘前越线只算待确认。
- 暗池/GEX：免费延迟/前一交易日汇总，非实时。
- 概率：历史回测校准后口径并封顶置信度（如原始 94% 校准回约 57%）；
  回测准确率约五五开，不代表未来收益。本 API **不构成投资建议**。
- 覆盖分层：核心20只（完整评分/计划/多模型/暗池/机构/补充数据）>
  约550只预置池（简化评分/收盘口径）> 目录约5,979条（仅名称/交易所）。

## 限流与缓存

- 现有层：Litehost 平台限流约 **200 次/分钟**（响应头 `ratelimit`）。
  客户端应：整文件抓取后本地筛选，**不要逐股循环抓大文件**；
  本地缓存 prices ≥60 秒、每日文件 ≥5 分钟；失败退避重试，不要并发轰炸。
- 规划层：公开层按 IP、Key 层按 Key 限流，响应头
  `X-RateLimit-Limit` / `X-RateLimit-Remaining`，超限 `429` + 信封错误；
  配合 ETag 条件请求与 `Cache-Control` 降低回源。

## 只读与公开数据说明

- 全部端点只读（仅 `GET`）；**无交易、下单、账户、写操作**，将来也不应在此 API 增加。
- 现有层**无密钥、无鉴权**，内容为公开市场数据的分析加工结果，
  不含个人账户、持仓或任何凭证；任何人可读，引用请保留时间与口径标注。
- 上游免费数据（Finnhub 等）有其自身许可（个人使用等），
  二次分发/商用前需自行核对上游条款。

## 将来鉴权方案（规划，未启用）

- 形式：`X-API-Key` 请求头（见 openapi.json `components.securitySchemes.ApiKeyAuth`）。
  公开层可继续免 Key 低限流，深度数据层才要求 Key。
- **密钥只放服务器端**：Key 在后端/边缘函数校验并以哈希形式存储；
  绝不写进前端页面、静态 JSON、公开仓库或客户端安装包。
  上游数据源的 Key（Finnhub/Gemini 等）同样只存服务器端安全存储，
  永不经本 API 下发。
- 权限最小化：只读 scope（如 `read:rankings`、`read:stocks`），
  按 Key 限流与用量统计，支持轮换与吊销，泄露可单独失效。
- 传输与跨域：仅 HTTPS；CORS 白名单按调用方域名收紧，不用 `*` 配带 Key 请求。

## 版本与变更

- 规划层以路径版本 `/api/v1/` 演进；破坏性字段变更升 `/api/v2/`，
  旧版保留弃用周期并在响应头/文档标注。
- 现有层字段为页面内部口径，可能随页面迭代增删；客户端应容忍未知字段、
  对缺失字段降级，不要硬编码位置数组以外的未文档化语义。
- 口径变更（评分公式、校准参数、覆盖池）应在本文档与 openapi.json 同步记录。

## 限制（现状，如实说明）

- 静态托管**不是** REST 服务：无服务端查询/分页/鉴权/限流执行，
  `/api/v1/*` 与在线 MCP 端点目前都不存在；MCP 为本地 stdio 进程，
  由调用方机器启动并自行抓取公开 JSON（见 `../mcp/README.md`）。
- 数据新鲜度受免费源与每日批处理限制；周末/假期/休市停更属正常，
  健康判定见 `/api/v1/health` 规划口径（每日源 ≤4 天 ok、4–7 天 warn、>7 天 stale）。
