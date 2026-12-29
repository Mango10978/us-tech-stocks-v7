# 美股科技股分析系统 — 只读 MCP Server（本地 stdio）

`us_tech_stocks_mcp.py` 是一个标准 MCP server：**stdio 传输、
newline-delimited JSON-RPC 2.0**，支持 `initialize` / `ping` /
`tools/list` / `tools/call`（`resources/list`、`prompts/list` 返回空列表）。
纯 Python 3 标准库，无第三方依赖。

它在**调用方本机**运行，抓取分析站已发布的公开 JSON
（主站 `https://us-tech-stocks.litepage.site`、数据项目
`https://us-tech-stocks-data.litepage.site`，gzip 包装自动解包），
在客户端完成筛选与口径标注。**静态站本身没有在线 MCP 端点**，
本 server 不是、也不冒充在线服务。

## 保证

- **只读**：只有查询工具，没有交易、下单、账户或任何写工具。
- **无密钥**：只抓无鉴权的公开 JSON（GET），不读、不存任何凭证。
- **不编造**：池外股票、未发布的 `indicators.json`、缺失的 AI 分析字段，
  一律如实报错（`isError: true` + 信封 `error{code,message}`）。
- **口径随行**：每个工具结果都是统一信封
  `data + meta{asOf,source,delay,scope} + error`；
  价格为免费延迟价或收盘价，**非实时**，引用必须带 meta 的时间/延迟/scope。
  不构成投资建议。

## 工具清单

| 工具 | 参数 | 说明 |
|---|---|---|
| `rankings` | `limit?`（1–600，默认50）、`sector?`、`minScore?` | 约550只预置池简化评分排名，每日收盘后更新 |
| `quote` | `symbol` | 核心20只/基准为 Finnhub 免费延迟价（带价格时间）；预置池为收盘价 |
| `score` | `symbol` | 五项评分；核心完整口径与预置池简化口径由 `meta.scope` 区分，总分不可跨口径比较 |
| `levels` | `symbol` | 突破/回踩计划（触发/止损/目标/盈亏比/状态）+20日背景位（非近端触发价） |
| `predict` | `symbol` | 本地+Gemini 多模型合并 1/5/20 日概率与期望价（回测校准；GPT/Grok 未运行时为 null） |
| `accuracy` | — | 各模型近30/90天已到期准确率/Brier/样本；null=积累中，不代表0% |
| `health` | — | 全部公开 JSON 的 HTTP 状态、时间戳与年龄判定 |
| `indicators` | `symbol` | 读 `indicators.json` 并原样透传该股指标；**文件未发布时报错** |
| `ai_analysis` | `symbol` | 读 `indicators.json` 的 `aiAnalysis` 字段原样透传（预生成，非实时生成）；缺失时报错 |

`indicators` / `ai_analysis` 的文件查找顺序：
`$US_TECH_STOCKS_INDICATORS_PATH` → 本目录上一级的本地 `indicators.json`
（发布前构建）→ 已发布的 `https://us-tech-stocks.litepage.site/indicators.json`。
来源会写在 `meta.source` 里，本地未发布口径会明确标注。

## 连接配置示例（Muse / 支持本地 MCP 的客户端）

把下面加入客户端的 MCP server 配置（`mcpServers` 段），路径换成实际位置：

```json
{
  "mcpServers": {
    "us-tech-stocks": {
      "command": "python3",
      "args": ["/home/hatch/workspace/stock-web/mcp/us_tech_stocks_mcp.py"],
      "env": {
        "US_TECH_STOCKS_CACHE_TTL": "60"
      }
    }
  }
}
```

- 无需任何 API Key；不要往 `env` 里放上游数据源的密钥，本 server 用不到。
- 可选环境变量：`US_TECH_STOCKS_MAIN_URL` / `US_TECH_STOCKS_DATA_URL`
  （覆盖站点基址）、`US_TECH_STOCKS_CACHE_TTL`（每文件缓存秒数，默认 60）、
  `US_TECH_STOCKS_INDICATORS_PATH`（本地 indicators.json 路径）。

## 手动冒烟测试

```bash
cd ~/workspace/stock-web/mcp
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"smoke","version":"0"}}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"quote","arguments":{"symbol":"NVDA"}}}' \
  '{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"rankings","arguments":{"limit":5}}}' \
  | python3 us_tech_stocks_mcp.py
```

预期：`initialize` 返回 `serverInfo.name="us-tech-stocks"`；
`tools/list` 返回上表 9 个工具；`quote NVDA` 与 `rankings` 返回
`isError:false` 的信封结果（需能访问公开站点）。

## 限制

- 本地 stdio 进程：随客户端启停，无在线地址、无多用户鉴权/限流；
  限流只受上游静态站平台约束（约 200 次/分钟），本 server 以 60 秒
  文件缓存合并重复抓取，请勿多实例高频轮询。
- 数据新鲜度同公开 JSON：价格免费延迟、评分/预测每日口径、
  暗池/GEX 免费延迟；周末/假期/休市停更属正常（`health` 可查年龄）。
- 与 API 规范的关系：工具口径与 `../api/API.md` 的规划层 `/api/v1/*`
  一致（同一信封、同一错误码）；规划层 REST 尚未上线，MCP 是当前可用的
  标准接口形态。
