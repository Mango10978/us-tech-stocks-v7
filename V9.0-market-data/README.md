# V9.0 Market Data — 独立行情接入模块

本目录是从 V8.2 独立出来的新版本行情服务，不覆盖旧目录、旧分支或线上站点。

## 当前实现

- Cloudflare Pages Functions：`GET /api/quotes?symbols=NVDA,AAPL`
- 主行情源：Alpaca Market Data Basic，`iex` feed，多股票 snapshot 一次批量请求。
- 备用源：Finnhub Quote API；仅对缺失代码逐只补查，每次最多 8 只，最多 3 路并发。
- 单次请求最多 20 个股票代码，避免把 550 只股票一次性打爆免费额度。
- 每只报价返回价格类型、行情时间、秒级年龄、来源、feed、fresh/stale 状态。
- 不返回伪造价格；数据源无返回时返回明确错误。
- `GET /api/health` 只检查密钥配置状态，不代表上游接口已成功。
- iPhone 测试页：`/`。

## Cloudflare Pages 部署设置（新建项目，不要改旧项目）

在 Cloudflare Pages 新建一个独立项目，连接同一 GitHub 仓库：

- Production branch：`upgrade/v9.0-market-data`
- Root directory：`V9.0-market-data`
- Build command：留空
- Build output directory：`public`
- Functions directory：`functions`（Pages 会自动识别 root 下的 functions 目录）

部署后先访问 `/api/health`，再打开首页测试。

## 配置密钥

Cloudflare Dashboard → Workers & Pages → 新建的 V9.0 Pages 项目 → Settings → Variables and Secrets：

- `ALPACA_API_KEY`：Alpaca API Key ID（Secret）
- `ALPACA_SECRET_KEY`：Alpaca Secret Key（Secret）
- `FINNHUB_API_KEY`：可选备用源 Token（Secret）
- `MARKET_API_TOKEN`：你自行生成的高强度随机访问令牌（Secret），缺少此项时行情 API 会关闭；测试页每次手动输入，页面不保存该令牌。

保存后重新部署。不要把任何供应商密钥写入网页、GitHub 文件或聊天公开内容中。建议给整个 Cloudflare Pages 项目启用 Cloudflare Access，仅允许你本人访问；`MARKET_API_TOKEN` 是额外接口门禁，不应作为公开网站共享口令。

## 数据限制与授权

### Alpaca Basic
Basic 免费计划的股票行情仅覆盖 IEX 单交易所实时数据，不能代表美国所有交易所的综合成交情况；Basic 历史数据另有最近 15 分钟限制。若要全市场 SIP 实时行情，需要满足 Alpaca 相应订阅条件。详见：
- https://docs.alpaca.markets/us/docs/about-market-data-api
- https://docs.alpaca.markets/us/reference/stocksnapshots-1

### Finnhub
Finnhub 免费层标注个人用途，当前报价 API 文档称为美国股票实时行情，但免费计划有 60 次/分钟限制。使用前必须确认其条款允许你的具体展示方式；不要把免费个人用途接口作为公开商业行情服务。详见：
- https://api.finnhub.io/pricing
- https://api.finnhub.io/docs/api

## 重要说明

1. 此模块目前是独立行情服务和测试页，尚未接入旧版 private_app.html 的卡片、评分或交易计划。
2. 行情 API 必须同时配置 `MARKET_API_TOKEN` 并在请求中提供 Bearer Token；未配置时返回 503，令牌错误返回 401。
3. 不能仅凭 /api/health 显示已配置就宣称行情可用；必须用实际股票代码测试并核对行情时间。
4. Alpaca IEX 与 Finnhub 可能有不同的交易所覆盖和报价时间，前端必须显示来源，不能无标签混用。
5. 此接口是行情读取，不包含自动下单功能。
6. 若要接入 550 只股票池，需另做队列、缓存、轮询频率与供应商额度设计；当前限制每次 20 只。
