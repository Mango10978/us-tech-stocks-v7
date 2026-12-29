# 美股科技股自动分析（独立网页版）

单文件静态站点：`index.html`。黑色界面、涨红跌绿、手机优先，不依赖 Muse 页面。

## 功能

- 顶部「选择股票」：20 只可选池，默认显示原 12 只（NVDA、AMD、AVGO、MU、MRVL、AAPL、MSFT、META、NFLX、AMZN、GOOGL、TSLA），另含 PLTR、ARM、SMCI、COIN、CRWD、PANW、ORCL、QCOM；选择保存在浏览器 `localStorage`。
- 首页排名：大号当前价、涨跌幅、五项评分总分、结论、触发价/止损/目标价、数据日期与延迟标注。
- 点股票展开详情：五项评分构成、突破/回踩计划、关键位与 RSI、暗池（FINRA ATS 周数据）、GEX（QuantWheel）、AI 预测（本地统计模型）、分析师参考（有数据时）。
- 休市标注：内置 NYSE 主要假期表；2026-12-25 圣诞休市、下一交易日 2026-12-28。

## 数据与刷新限制（重要）

- 评分、计划、暗池、GEX、AI 预测是 **2026-12-24 提前收盘及盘后快照**，嵌入在页面里，浏览器端不会自动重算。更新分析需要重新生成快照并替换 `index.html` 里的数据，或接后端服务。
- 价格：页面每 60 秒尝试从公开免费源刷新已选股票（优先 Stooq 免 key CSV，备用 Yahoo chart 接口）。这些接口可能被浏览器跨域（CORS）、限流或地区网络拦截；失败时保留快照价并明确标注，不会伪造实时价。免费源本身也是延迟价。
- 新增的 8 只（PLTR 等）暂无评分快照，只显示价格（刷新成功时）。
- 真正的实时价和自动重算评分需要付费行情 API + 后端（数据库 + 定时任务），静态托管做不到。

## 部署

任意静态托管即可，把 `index.html` 放到站点根目录：

- GitHub Pages / Cloudflare Pages / Vercel / Netlify：新建项目，上传或连接仓库，发布目录指向本文件夹。
- 自己的服务器（Nginx/Apache/Caddy）：把 `index.html` 拷到网站根目录。
- 本地预览：`python3 -m http.server 8000` 后打开 `http://localhost:8000`（直接双击用 `file://` 打开也能看，但价格刷新和 localStorage 在部分浏览器受限）。

部署后如需短链接，在托管平台绑自定义域名，或用你自己账号的短链服务生成；不要把带分享凭证的链接交给第三方短链。

## 免责声明

本页数据为免费延迟源与规则估算，触发价是满足确认条件后才考虑的位置，不是自动买入价，不构成投资建议。

## Finnhub 价格自动更新（2026-12-25 接入）

- 网页每60秒 fetch 同站 `prices.json`（cache-busting），更新已选股票与6个基准；失败保留快照并提示。API key 不在网页里。
- `update_prices.py` 用 custom.finnhub helper（Secure Vault surrogate）抓20只可选池+6基准 quote，写 `prices.json` 后用 Litehost `update_project_files` 发布 index.html+prices.json，URL 不变：https://us-tech-stocks.litepage.site
- systemd timer `stock-web-prices.timer` 每60秒运行 updater；脚本只在美股盘前/盘中/盘后（美东04:00-20:00，提前收盘日到17:00）抓取，休市/夜盘跳过。429 时停止该轮并退避5分钟。
- canonical unit 在 `systemd/`，VM 替换后运行 `systemd/install-systemd.sh` 恢复。unit 需 `EnvironmentFile=/etc/environment`（egress 代理），已验证服务上下文可抓取并发布。
- Finnhub 免费版60次/分钟、个人使用许可。Litehost Pro 试用到2027-01-01，之后 agent updates 需 Starter 或手动替换文件。

## 校准数据库（2026-12-25 新增）

- 位置：`~/workspace/stock-web/calibration.db`（SQLite，只在本机，不发布到网页）。
- 每轮抓价后，`update_prices.py` 用第二数据源交叉核对 Finnhub 主价格（优先 Stooq 批量 CSV，失败自动切 Yahoo Finance chart），只核对、不替代主价格；第二源失败不阻断价格更新。
- 表 `calibration_checks`：`checked_at` 校准时间（北京）、`symbol` 代码、`finnhub_price`、`second_price`、`deviation_abs` 偏差绝对值、`deviation_pct` 偏差百分比、`finnhub_price_time`、`second_price_time`、`status`（正常/偏差大/数据源失败）、`second_source`、`note`。只保留最近30天。
- 阈值：偏差 >1% 标「偏差大」；盘中两源价格时间差 >4小时也标「偏差大」；第二源无数据标「数据源失败」。
- 汇总写入 `prices.json` 的 `calibration` 字段，网页价格区显示「数据校准：正常/异常 X只 · 校准时间」。
- 查看最近异常：
  `sqlite3 ~/workspace/stock-web/calibration.db "SELECT checked_at,symbol,finnhub_price,second_price,deviation_pct,status,second_source FROM calibration_checks WHERE status!='正常' ORDER BY id DESC LIMIT 20;"`
- 实测（2026-12-25 圣诞休市手动强制一轮）：Stooq 服务端超时，自动切 Yahoo Finance；26只全部正常，最大偏差 0.0%（两源均为12-24最后收盘价）。盘中第二源为延迟价，偏差阈值已留余量。

## 暗池 + GEX 免费延迟自动更新（2026-12-25 接入）

- 脚本：`update_darkpool_gex.py`，结果 `darkpool_gex.json`，随 index.html+prices.json 一起发布到同一 URL；网页详情读取并标注数据日期/时间，明确非实时，抓取失败保留旧数据与旧日期。
- 暗池源：ChartExchange 公开 ticker 汇总页（免费延迟，前一交易日/最近交易日）：场外/暗池量、占比、明盘量、30日平均场外占比，覆盖20只可选池。暗池价位/大单明细免费公开页不提供（需付费 Investor/API Tier 3），不抓取站内接口。FINRA ATS 官方周数据条款限制再分发/批量抓取，不做自动化；页面保留2026-11-30周 FINRA 快照作参考并标注日期。
- GEX源：QuantWheel 公开免费 GEX 页摘要：Spot、Call墙、Put墙、Gamma拐点、净GEX、数据时间，覆盖20只可选池。免费延迟模型估算；指定到期日/实时GEX需付费。未使用用户账号密码/API key。
- 频率与礼貌：systemd timer `stock-web-darkpool-gex.timer`，交易日北京时间 21:00（暗池+GEX）、23:30（GEX）、次日02:00（暗池+GEX）；每只每天至多3次，请求间隔2秒；任一源 403/429 立即停该源本轮；美股休市/周末脚本跳过。每分钟价格更新不受影响，且其发布已包含 darkpool_gex.json 防文件集被替换。
- VM 替换恢复：canonical unit 在 `systemd/`，运行 `systemd/install-systemd.sh` 同时恢复价格与暗池/GEX两个 timer。unit 需 `EnvironmentFile=/etc/environment`（egress 代理）。
- 限制：公开页结构变化可能导致解析失败（保留旧数据并在 update.log 记录）；免费数据延迟口径以页面标注的数据日期/时间为准，不标实时。


## AI预测历史回测（backtest.json）

- 脚本 `update_backtest.py`：Yahoo Finance 日线（复权收盘，低频抓取，403/429 停）抓 20 只可选池 + QQQ/SMH 约 3 年日线，评估最近约 2 年；systemd timer `stock-web-backtest.timer` 于北京时间周二至周六 06:30（美股收盘后）运行，数据未变化/周末跳过。
- 方法（无未来函数）：每个历史交易日只用当日及之前数据计算近5日动量、20日均线位置、RSI14、相对 QQQ 强弱、QQQ 市场环境、量能/OBV 资金流代理、近20日波动率，合成 1/5/20 日上涨概率与期望价，再与实际未来涨跌对比；系数事先固定，未用回测结果拟合。
- **不含**分析师目标价、Gamma拐点/GEX、暗池、期权 IV/Put-Call（无历史序列），因此是可复现信号版回测，与页面当前完整预测不完全相同。
- 输出整体 + 每只股票：样本数、区间、方向准确率、期望价 MAPE、Brier 分数、概率校准分桶、无条件上涨率基准、区间买入持有。逐日滚动样本区间重叠，相邻样本不独立，有效样本小于名义样本。
- 页面 AI 预测已按回测校准：JS 读取 `backtest.json` 分箱（样本≥100）加权回归实际涨率~原始概率，斜率钳制 [0.03,0.35]，校准概率=无条件上涨率+斜率×(原始概率-50)，并钳制在无条件上涨率±6 个百分点内；期望价偏离现价幅度乘收缩系数（0.12–0.30，=0.10+斜率钳制）；置信度=50+(原始置信-50)×0.18，封顶 56.5%（最高“中”）。回测每日更新后校准自动跟随；`backtest.json` 加载失败时用内置保守系数并在页面标注。原始未校准数值在详情小字保留对比。
- 历史回测不代表未来，预测不计入评分，不构成收益承诺。
- VM 替换恢复：运行 `systemd/install-systemd.sh`（同时恢复价格、暗池/GEX、回测三个 timer）。

## 机构（银行）12个月目标价参考（2026-12-25 接入）

- 脚本 `update_analyst_targets.py`，结果 `analyst_targets.json`，随其他文件一起发布同一 URL；systemd timer `stock-web-analyst.timer` 于北京时间周二至周六 06:40（美股收盘后）运行，休市/周末跳过。
- 数据源实测：Finnhub `stock/price-target` 与 `stock/upgrade-downgrade` 免费版 403 无权限（每轮只探测1次，403 即停）；`stock/recommendation` 评级分布免费可用，抓20只最新一期。StockAnalysis/TipRanks/Benzinga 服务端抓取 403、Yahoo quoteSummary 401、Nasdaq 超时，均不绕过。
- 各银行目标价明细为公开报道人工核查种子 `analyst_seed.json`（花旗/摩根大通/摩根士丹利/高盛/美国银行/瑞银/巴克莱/富国/德意志银行/汇丰，每条含目标价/评级/发布日期/来源链接；查不到留空，不编造；2026-08-01 前的旧目标不纳入）。种子需定期人工核查更新，页面按数据年龄自动降权。
- 混合方法（页面 JS）：机构中位数相对现价的12个月隐含涨幅取对数、钳制 ±0.7，按期限折算（days/252）并收缩50%得机构折算价；与回测校准模型期望价按权重混合，机构权重 = min(30%, 8%+2.5%×机构数) × 新鲜度系数（中位年龄 ≤45天 1.0 / ≤90天 0.7 / ≤180天 0.4 / 更旧 0.2）；概率只小幅调整且不突破回测校准上限（无条件上涨率±6个百分点）。机构目标为12个月观点、经常下修，标注非保证。
- 发布体积：各 updater 发布时压缩 JSON（backtest 发布版去掉每股校准分箱），避免命令行参数过长。

## 网页安全协议（防篡改，2026-12-25 设置）

- Litehost 能力：支持密码保护/私有（`update_project_settings` access=password/private），但本站要公开分享，**未开启密码**；平台不支持自定义响应头（响应头 CSP 为平台宽松策略），故安全策略写在页面 meta 里，浏览器同时执行两套、取更严者。
- 页面策略（index.html head）：CSP meta——`default-src 'none'`，内联 script/style 用 SHA256 哈希放行（无 unsafe-inline/unsafe-eval），仅额外放行 Litehost widget（cdn.litehost.io / api.litehost.io）；`connect-src` 只允许同站 JSON + Litehost API；`base-uri/form-action/object-src 'none'`。另有 `referrer=no-referrer`、`X-Content-Type-Options=nosniff`（meta 形式，部分浏览器只认响应头，属尽力而为）。改 index.html 后 CSP 哈希由各 updater 发布前自动重算（`security_monitor.py --fix-csp`）。注意：平台注入的带轮换令牌统计 script（data-lh-open）会被严格 CSP 拦截，只影响平台打开统计，不影响页面功能。Litehost 品牌徽标（蓝色闪电 + “Made with Litehost · Remove”）与左下 “Updated · Report” 的 Shadow DOM 样式已用其文本 SHA256 哈希精准放行（2026-12-25 修复巨大闪电遮挡；不开 unsafe-inline），index.html 另有 `#litehost-badge`/`#lh-link-info` 宿主尺寸兜底与页脚 92px 底部间距；平台更新 widget.js 后若徽标再放大，需按新版重算 `security_monitor.py` 中 widget_style_hashes。徽标是 Free/试用品牌标识，Remove 指向 Starter 升级，付费后平台才去掉，本站未做违规隐藏。
- XSS 防护：外部 JSON（prices/darkpool_gex/backtest/analyst_targets）的字符串字段进 innerHTML 前一律 `esc()` 转义；数字字段经 fmt() 强制数值化。
- 完整性监控：`security_monitor.py` + systemd timer `stock-web-security.timer` **每15分钟**抓线上页面，剥离平台注入（og/twitter meta、widget、data-lh-open 统计 script）后与本地 `index.html` 做 SHA256 对比（清单 `security-manifest.json` 只存本地、不发布）；4个 JSON 做结构/字段校验（价格会变不比哈希）。不一致自动用本地可信文件集重新发布恢复，记录 `security.log`。各 updater 发布成功后自动同步清单并备份。
- 备份与恢复：`backups/` 保留最近10版 index.html；手动恢复 `sh restore.sh`（可带备份文件名先回滚本地再发布）。本地模拟篡改测试：`python3 security_monitor.py --self-test`（不碰线上）。
- 限制（重要）：以上防的是页面被改后自动恢复、注入脚本被 CSP 拦截；**防不了托管账号本身被盗**——攻击者若拿到 Litehost 账号可反复改页（监控会每15分钟恢复并留日志，但不是根治）。用户需自己给 Litehost 账号及注册邮箱开启两步验证（2FA），Muse 无法代开。Finnhub key 只在 Secure Vault，不在网页/文件里。
- VM 替换恢复：运行 `systemd/install-systemd.sh`（含 security timer，共5个 timer）。

## 免费补充数据（extra_data.json，2026-12-25 接入）

- 脚本 `update_extra_data.py`，systemd timer `stock-web-extra.timer` 北京时间周二至周六 06:50（美股收盘后）运行，休市/周末跳过；结果 `extra_data.json` 随其他文件一起发布同一 URL，各 updater 与完整性监控发布清单均已包含该文件。
- 五项与数据源（2026-12-25 实测）：①财报日期+预期：Finnhub `calendar/earnings`+`stock/earnings` 免费可用（eps/revenue-estimate 403）；②IV期限结构：Obelion 公开页 ATM IV 两点（最近到期+约1个月，免费延迟），IV 偏斜无免费源（Finnhub option-chain 403、Yahoo options 401、Cboe 403）未接入；③做空量：FINRA 每日 CNMS 做空量文件，占比+20日均偏离，历史缓存 `extra_cache/short_history.json`（空头仓位无免费接口未接入）；④宏观：Yahoo 日线 ^TNX/^IRX/^VIX/DX-Y.NYB（FRED fredgraph 本机超时）；⑤新闻情绪：Finnhub `company-news` 近7日标题词典法自算（news-sentiment 403），词典分系统性偏正。
- 模型使用（页面 JS，保守）：临近财报≤5交易日置信度×0.6、期望区间×1.6；近端IV≥60%或期限倒挂≤-10pp 置信度×0.85；新闻词典分≥0.65/≤0 概率±0.5pp（不突破回测校准上限，重大事件词只提示）；做空占比偏离≥+10pp 只提示；VIX≥25或10年期5日升≥20bp 置信度×0.9。期望区间=期望价±回测MAPE×扩宽系数。不宣称准确率提升。
- 历史验证（脚本每日重算写入 `validation`）：宏观 vs QQQ 近2年——VIX≥20 后未来20日平均+4.48%/上涨率72.6%（n=113）反而高于 VIX<20 的+0.14%/55.4%，是恐慌后均值回归而非方向信号，故宏观只降置信度不调方向；10年期5日大涨/大跌后 QQQ 表现都好于中间组，无方向信号；美元5日跌≥1%后20日+2.69%好于涨≥1%的+0.18%。做空量占比偏离≥+5pp 后个股5日平均+0.20%/上涨率48.4%（n=374），与中间组基本无差别，无可用信号，只作提示。IV/财报临近/新闻情绪无历史序列，未验证。
- VM 替换恢复：运行 `systemd/install-systemd.sh`（含 extra timer，共6个 timer）。

## 多模型合并预测（2026-12-25 新增）

- `update_ai_models.py` + `stock-web-ai-models.timer`：北京时间周二至周六 07:10（美股收盘后、补充数据之后）运行，休市跳过，发布同一 URL。
- 本地统计模型（回测校准+机构混合+补充数据调整，复刻页面 JS）与 Gemini、GPT、Grok 各自独立预测 1/5/20 日概率与期望价；各模型概率各自钳制在回测校准上限（无条件上涨率±6pp）内再加权，试运行期本地40%+Gemini20%+GPT20%+Grok20%（缺席归一，当前实际本地66.7%+Gemini33.3%），模型间分歧 >8pp 降置信度。
- Gemini 经 `custom.gemini` 连接器调用（key 只在 Secure Vault，`x-goog-api-key` 头注入，不进文件/日志/网页），型号 `gemini-3.5-flash-lite`（免费层；`gemini-2.5-flash` 对新用户 404 已下线，`gemini-3.8-flash` 曾 503 高负载，脚本对 404/503 自动试备用型号，429 不重试）。每天 20 只一次批量调用约 7.8k token，免费层内。免费层提示词可能被 Google 用于改进产品，只发送公开市场数据快照。
- GPT 经 `custom.openai` 连接器调用（key 只在 Secure Vault，Bearer 头注入，不进文件/日志/网页；helper `~/workspace/custom-connectors/custom.openai/bin/openai.py`）。先 `models` 探活按便宜优先自动选可用型号（gpt-6-luna→gpt-5-nano→gpt-5.4-nano→gpt-5.6-luna→gpt-4o-mini→gpt-5-mini，config 可固定型号），严格 json_schema 批量输出，校验同 Gemini 标准；429/配额不足降级保留本地+Gemini 不重试。单次约8k输入+2k输出 token，低价型号每天远低于1美分。OpenAI 无免费层且账号余额不足，用户要求只用免费，config `freeOnly=true` 时只探活不发付费调用。
- Grok 经 `custom.xai` 连接器调用（key 只在 Secure Vault，Bearer 头注入；helper `~/workspace/custom-connectors/custom.xai/bin/xai.py`，OpenAI 兼容接口 api.x.ai）。先 `models` 免费探活按便宜优先选型号（grok-4.3→grok-4.20→grok-4.5/4.6/4.7；grok-build-0.1 已于2026-11-19下线），严格 json_schema 批量输出，校验同标准。xAI 无免费层/无注册赠送额度（2026-12-25 查证，预付额度按 token 计费，grok-4.3 $1.25/$2.50 每百万 token，单次批量约1.5美分/天），用户要求只用免费，config `freeOnly=true` 时只探活不发付费调用、页面显示“Grok无免费层，需充值后启用”；充值后改 `freeOnly=false` 每日 timer 自动启用。
- 每日预测存 `ai_predictions.db`（SQLite），到期自动评估准确率/Brier；各外部模型与本地已评估样本各 ≥60 后按 Brier 自动调其权重（单个0.10–0.40）。
- 输出 `ai_models.json` 已加入全部 updater 与完整性监控的发布清单；发布版 JSON 统一瘦身（删页面不用字段）防 litehost 参数超长，本地保留完整版。
- 未连接/调用失败时页面显示“Gemini/GPT/Grok待连接/无免费层/今日未更新”，不编造预测。
- VM 替换会丢失 /etc/systemd/system 里的 7 个 timer（2026-12-25 晚实测：安全监控日志停在 16:54，20:23 检查时 unit 已不存在）。已加 runtime cron `stock-web-timers-watchdog` 每小时自检，缺失时自动运行 `systemd/install-systemd.sh` 恢复并复查安全日志；正常时不打扰用户，修复或失败才发一条简短消息。
- 错过时点补跑（2026-12-26 新增）：VM 替换连 Persistent 时间戳一起丢，重装 timer 不会补跑已错过的每日时点（如周二至周六 06:30–07:10 晨间批次）。`install-systemd.sh` 末尾后台运行 `catchup_missed.py`：最近 18 小时内已过时点、输出文件未更新、未补跑过的任务按原顺序逐个启动，记账在 `.catchup_stamp.json` 防重复；休市日各脚本自身跳过（回测脚本同日补上假期判断）。`--dry-run` 只列不启动。

## 搜索任意美股 + 预置池约550只（2026-12-25 新增）

- 主体页面不变：顶部只加简约搜索框 + 折叠的「预置池排名」次级入口；**首屏不加载** universe/symbols 大文件，用户点开搜索框输入/展开排名时才懒加载（loading 提示），有自选股时才在打开后加载预置池渲染自选卡。
- 预置池：标普500（GitHub datasets constituents.csv，含 GICS 行业）+ 纳指100（Wikipedia）+ 道指30 + 热门 ETF 29 只，去重 547 只；Yahoo spark 批量日线（6个月，每批20只约28请求/天，403/429 停剩余批次、缺失保留旧行）每日收盘后预计算：价格/涨跌、简化五项评分（趋势/动量/RSI/均线/位置，各 -1/0/+1；spark 无成交量，与核心20只口径不同，页面标注「简化评分」）、支撑/阻力/20日均线、本地预测概率（回测无条件上涨率收缩、钳制 base±6pp、整数显示）。市值无免费批量源未接入。2026-12-25 首跑：546/547 只（ANT 上市不足60个交易日无行），数据日期 2026-12-24。
- 代码目录：Nasdaq Trader 官方 SymDir（nasdaqlisted+otherlisted），过滤权证/单位/权利/优先股/票据后普通股/ADR 5950 只 + 预置 ETF 29 只 = 5979 条（代码/名称/交易所）。其余 ETF 受发布体积限制未纳入目录，页面如实标注；池外股票只显示代码/名称/交易所+「暂未纳入每日分析池」，不编造。暗池/GEX/机构/多模型深度数据仅核心20只有，搜索卡标注。
- 体积与托管（重要）：Litehost 更新为全量替换且 CLI 单参数上限约128KB，主站发布包已约100KB，带不动 universe（59KB）+symbols（167KB）。故两文件 gzip+base64 包装（约28KB+86KB）发布到独立数据项目 https://us-tech-stocks-data.litepage.site（project_id 存 `universe_config.json`），主站前端跨域懒加载（litepage 带 CORS *，CSP connect-src 已精准放行该域名）；前端用 DecompressionStream 解压（iOS Safari 16.4+）。Pro 试用到 2027-01-01 后 Free 只允许1个项目，数据项目可能被暂停——届时需 Starter 或把目录缩到能塞进主站发布包。
- 更新：`update_universe.py` + `stock-web-universe.timer` 北京时间周二至周六 07:20（休市跳过）；`--publish-only` 用本地文件重发数据项目（恢复用）。安全监控 `--check` 增加数据项目结构校验（解压后 rows≥400），异常自动 `--publish-only` 恢复。查过的预置池股票可「加入我的列表」（localStorage `stockweb-watchlist`，与选择器整合，取消勾选移除）；核心20只加入走原 selected。
- VM 替换恢复：运行 `systemd/install-systemd.sh`（含 universe timer，共8个 timer）。

## 每日评分/战绩/提醒/走势/筛选（2026-12-25 优化 1/2/3/8/9）

- 界面精简：首屏只保留搜索、市场基准、排名核心列（价格/总分/结论/评分日期/触发·止损·目标/合并预测一行）；详情默认只显示 60 日走势、五项评分、关键价位、合并预测，交易计划详情/各模型明细/暗池GEX/机构/补充数据/回测/说明全部折叠。预置池排名与预测战绩为列表下方折叠入口。
- 1) 核心20只评分每日刷新：`update_scores.py` + `stock-web-scores.timer` 北京时间周二至周六 07:00（休市跳过），Yahoo 日线 OHLCV + 暗池/GEX/补充数据重算五项评分、近端支撑阻力（近10日收盘区，非20/60日极值）、突破/回踩计划（ATR 止损/目标封顶）、原始预测、60日走势，输出 `scores.json` 并标注评分日期；index.html 内嵌 12-24 快照仅作兜底。`update_ai_models.py` 本地模型改读 scores.json（20只全覆盖）。
- 2) 预测战绩：同脚本从 `ai_predictions.db` 统计各模型近30/90天已到期准确率/Brier/样本/待到期，输出 `track_record.json`，页面折叠区显示；样本<30标注积累中（2026-12-25 首日：本地待到期36、Gemini待到期60，已到期0）。
- 3) 自选提醒：自选=已选核心股+搜索加入列表（localStorage）；打开页面/价格刷新时检查到触发价/跌破止损/财报≤3交易日/评分变化，顶部提示条显示，可选开启浏览器 Notification。静态站无推送服务器，只在打开页面时检查，页面如实标注。
- 8) K线小图：核心20只详情 60 日 SVG 走势（scores.json spark）；预置池卡片 30 点压缩走势串（universe 行尾字段，60日每2日1点、0-15量化，数据项目懒加载），涨红跌绿无坐标轴。为控数据项目发布包（上限约128KB），代码目录名称截断至14字符。
- 9) 筛选排序：预置池折叠区可按行业、最低评分筛选，按评分/涨跌/RSI/20日概率排序，分页50只。
- 发布：scores.json/track_record.json 已加入全部 updater 与完整性监控文件集；VM 替换恢复运行 `systemd/install-systemd.sh`（共9个 timer）。

## 分批发布规范（2026-12-25 用户要求“分批”）

- 实测：Litehost `update_project_files` 为**全量替换**，只发子集会删除项目内其它文件（2026-12-25 对数据项目实测只发 index.html 后 universe/symbols 变 404，随即全量恢复）。故同项目内不能拆多批，分批按项目拆：
  - **批次1 主站** us-tech-stocks：index.html + prices/darkpool_gex/backtest/analyst_targets/extra_data/ai_models/scores/track_record.json（JSON gzip+base64 包装）。
  - **批次2 数据** us-tech-stocks-data：index.html + universe.json + symbols.json（gzip+base64）。
- 统一入口 `publish_lib.py`，全部 updater（价格/暗池GEX/回测/机构/补充/AI/评分/预置池）与安全监控恢复的 publish 均委托它，不再各自直调 Litehost。
- 每批 payload（`--arguments-json` 单参数）≤110KB（平台/OS 上限约128KB 留余量）。超限先自动瘦身：数据批按阶梯截短 symbols 名称/universe 名称/走势串（仅发布副本，本地保留完整版）；仍超限跳过该批并记日志，线上旧版保持可用，另一批照常发布，不整批失败。
- 发布失败自动重试一次；文件锁 `.publish.lock` 串行化所有发布，防 timer 并发覆盖与批准卡堆积；每批大小/结果写入 `security.log`（`[publish] BATCH ...`）。
- 主站批发布前重算 CSP 哈希、成功后同步完整性清单。CLI：`python3 publish_lib.py --dry-run|--main|--data|--all`。
- 2026-12-25 实测：主站批 92,519B、数据批 108,273B（瘦身 symbols 名称≤11/universe 名称≤10/走势串≤16），两批均一次成功；线上主站/数据文件 200，`security_monitor.py --check` 哈希一致。
- 提醒条（同日优化）：顶部自选提醒最多同时显示3条，超出每3秒轮播滚动；颜色按类型柔和区分——到触发价/阻力红色系、跌破止损/到支撑绿色系（涨红跌绿）、财报/评分变化中性黄灰，背景半透明深色；右上角 × 可关闭（提醒内容变化后重新出现）。


## 数据改进 1/2/3/7（2026-12-26）
- 盘前/盘后价纳入触发判断：prices.json 时段标记驱动卡片与自选提醒，盘前/盘后越触发/跌破止损明确标注“待站稳/待确认”，评分仍收盘口径。
- 量比：核心20只在 update_scores.py（最新日量/此前20日均量，≥1.5放量、≤0.7缩量，已纳入资金流项）；预置池在 update_universe.py 用本地滚动量历史 universe_vol_history.json（首次 chart 日线播种近21日，之后 spark 当日量滚动，只存本地不发布）。
- 相对强弱：20日收益减 QQQ，池内/行业内百分位；预置池 timer 提前至北京时间周二至周六 06:55，评分 07:00 读其分布。
- 数据健康：页面折叠区汇总价格/评分/暗池/GEX/机构/补充/AI/预置池/回测更新时间与状态；每日源4天内正常、4–7天延迟标黄、>7天异常，交易时段价格抓取>15分钟标黄，异常顶部小提示。

## 免费数据升级（2026-12-27）

- 备份：`~/workspace/backups/stock-web-pre-free-upgrade-20261227.tar.gz`（升级前全项目快照）。
- 技术指标+市场环境+AI规则分析：`update_indicators.py` + `stock-web-indicators.timer`（周二至周六07:05北京）。Yahoo免费延迟日线6mo，核心20+市场7(SPY/QQQ/DIA/IWM/VIX/SMH/XLK)另加5m算VWAP；指标含VWAP/EMA9/EMA20/RSI14/ATR/RVOL/成交量/成交额(估算)/日内与昨日高低，每项标来源/日期/延迟。预置546只 `universe_indicators.json`（数据项目懒加载，紧凑‰行，VWAP无盘中数据标暂无不编造）。AI交易分析为透明规则引擎（大盘+EMA趋势+VWAP+RSI+量比+突破位置多条件共振才多/空，否则观望；方向/趋势强度/参考买入/止损/目标1/2/风险回报比/买入/卖出/观望条件；休市/过期明确标注，参考价非真实成交价）。页面：市场环境折叠区、核心详情「技术指标/AI交易分析」折叠、预置卡指标区，主体简约不变。
- Alpha Vantage免费已连接并实测：TIME_SERIES_DAILY NVDA ok（compact免费；OVERVIEW/INTRADAY为Premium不用）。`update_fundamentals.py` + timer周二至周六07:30，核心20只INCOME_STATEMENT每轮4只轮换（免费25次/天，helper自限24/天+13秒间隔+缓存），`fundamentals.json` 数据项目发布，详情「基本面」折叠；首轮覆盖NVDA/AMD/AVGO/MU。helper修复代理超时（ProxyHandler+90秒）。
- Alpaca免费IEX：框架已备（custom.alpaca + custom.alpaca-secret 双单密钥连接器拼接方案、限流缓存分批、feed=iex覆盖标记），待用户注册Paper免费账户后经两个安全入口填key+secret再验证启用；页面数据健康标暂未接入，不编造。IEX仅单交易所约全市场量2-3%，接入后明确标注。
- Finnhub免费继续报价/基本面/新闻；GEX保留QuantWheel免费延迟摘要并标来源，完整GEX无合法免费源不编造。
- 标准JSON API：数据项目 `api.json` 索引（端点/信封/来源）+ 本地 `api/openapi.json`+`api/API.md`；只读MCP：`mcp/us_tech_stocks_mcp.py`（本地stdio，9工具，实测initialize/tools/list/ai_analysis NVDA通过），静态站无在线MCP端点不冒充。
- 发布：主站批116.7KB/数据批114.3KB（上限放宽至118KB，平台约128KB），两批发布成功，线上indicators/universe_indicators/fundamentals/api均200，安全监控哈希一致，11个timer启用。
- 零API费用升级（2026-12-27续）：参考买入区间落盘（多=ref±0.25ATR回踩带，观望/空=[ref,ref+0.25ATR]触发/站回确认带，空为评估带非买入带）；预置池行新增 buyLo‰/buyHi‰/target2‰/rr100（规则引擎算好落盘，前端不再公式推导目标2/盈亏比），条件模板按方向代入实际价位。主站瘦身：发布副本 scores spark抽稀21点+pred留1位、extra新闻标题截44字、ai_models概率/期望留1位、indicators市场区只发direction，本地全量不动，主站批115.5KB<116KB。
- Cloudflare Workers AI框架（免费）：custom.cloudflare-ai 连接器（Bearer token经Secure Vault，account_id非密钥已填 cf_ai_config.json）+ `update_cf_ai.py` + `stock-web-cf-ai.timer`（周二至周六07:50北京，catchup已含）。模型 @cf/zai-org/glm-4.7-flash，核心20只五段解读（多空/新闻影响/市场环境/交易计划解释/风险提示，每段≤36字，prompt禁虚构价格概率）；本地预算8000 Neurons/日（UTC日重置，免费10000/日超额拒绝不收费不绑卡）、同股同日缓存、串行限速；未连接/额度用完降级规则分析并标“暂未接入”/“AI免费额度已用完”，cf_ai.json 数据批发布，详情「AI解读（Cloudflare免费）」折叠。2026-12-27 02:03 已连接启用：核心20/20 AI解读上线，今日消耗390.69 Neurons（含调试浪费248；正常一轮约142），线上合规版无原始价格。GLM为推理模型须关思考（enable_thinking=false）否则content为空。OpenAI保持freeOnly不接入。

## 公开合规模式（2026-12-27，用户选方案2）
网站继续公开，下线原始行情只留评分。`public_filter.py` 在发布时过滤所有公开 JSON：
下线当前价/涨跌/OHLC/成交量原始值/公司资料/新闻标题/基本面原始数字/K线，
及价格型衍生值（支撑阻力/触发/止损/目标/期望价/均线/VWAP/EMA/ATR绝对值/机构目标价/
Gamma拐点/Call-Put墙）；保留五项评分/排名筛选/多空方向/趋势强度/相对强弱/概率/战绩/数据健康。
本地后台继续抓取计算（个人用途），本地 JSON 不动。自选提醒改为评分/方向变化。
恢复路径：取得 Finnhub 等数据商书面批准/企业授权后，将 `public_filter.COMPLIANCE_MODE`
改 False 并恢复 index.html 价格渲染（备份 stock-web-pre-public-compliance-*.tar.gz），重新发布。

## SEC EDGAR 基本面公开层（2026-12-27）
- `update_edgar.py` + `stock-web-edgar.timer`（周二至周六07:45北京，7天缓存，UA声明，≤8次/秒）：546池抓 companyfacts 抽取概念缓存 `edgar_cache/`，算财报综合/财务健康/成长性/风险四维评分（0-100，公式在 edgar_fundamentals.json meta.scoring）+财报变化（同比/环比方向）+池内排名百分位，覆盖516/546（29 ETF+SYY无数据如实缺失），数据批发布，页面「基本面排名（SEC EDGAR）」折叠+核心股详情「财报评分」折叠。SEC申报公开数据可公开引用；银行/保险高杠杆健康分偏低跨行业慎比。
- 授权收紧（同日验收）：FINRA做空派生值（CNMS直下再分发未确认、无署名）与Finnhub新闻情绪/计数、cf_ai新闻事件转述已在 public_filter 下线公开版；FINRA须走Query API credential+署名+非商业才可恢复，FRED静态缓存与条款冲突不上原始序列（宏观理事会原始源DGS10/H.10可署名发布，VIX原始值不上），新闻事件研究走SEC 8-K+GDELT聚合（引用GDELT，不复制标题正文）。
- 线上验收（2026-12-27）：16文件解包扫描无价格残留（141.83/142.26/133.79出现0次），绕过路径（README/db/backups/.env等两站）全404无未过滤副本；残余风险：源自个人用途行情的评分/百分比/RSI等派生量严格口径仍属衍生再分发，需书面批准或换源，价格清零不消除。

## 私人版界面（2026-12-27）

- 私人版恢复 12月26日公开版完整界面（private_app.html 模板，源自合规改造前备份；去掉内嵌价格快照，数据改读加密包）。
- 拆两个加密项目：私人主站 <private-site>（解锁页+核心20全量包）+ 私人数据站 <private-site>（预置池546只+指标包，懒加载解密）；同密码，搜索代码目录沿用公开数据站。
- 现共 4 个 Litehost 项目，Pro 试用到 2027-01-01，之后 Free 只允许 1 个活跃项目，迁移风险同前。

## 私人版合并 + 数据方案（2026-12-27）
- 私人版为唯一完整版：12月26样子+价格，合并公开版全部模块（EDGAR基本面排名/财报评分、公开数据库、数据源清单与故障切换、AI解读、550排名、市场环境、战绩、数据健康），密码不变，AES加密，5分钟自动更新。EDGAR 546行放私人数据站懒加载防核心批超限。公开版保持评分版不动。
- 数据方案：Massive免费Basic定为主要历史源（grouped日终1次拉全市场，`update_massive_daily.py` 周二至周六09:30北京，本地历史算EMA/RSI/ATR/RVOL/趋势，personal_only只进私人版）；Finnhub报价/基本面/新闻标真实时间不冒充实时；Alpaca IEX辅助待注册双密钥；Alpha Vantage辅助25次/天轮换；EDGAR财报；FRED宏观（`update_fred_macro.py` 周二至周六08:20，私人版+署名，公开版用Treasury/BLS）。
- 未修通（如实）：Massive live HTTP 414（两域名均然，填入Key疑不正确/过长，已生成Bearer重填入口）；FRED DGS10 HTTP 403（Key疑不正确，应32位，已生成重填入口）。Key修通前Yahoo实际承担日线、Treasury/BLS承担宏观，页面与数据源清单如实标注，不模拟。
- 每股标签：核心卡显示Finnhub免费延迟价+北京时间/最近交易日收盘，预置池显示日终收盘日期与来源；无当日数据展示最近交易日并标日期。
