# 查资料后回复

本功能属于独立的 `reply_assistant/` 模块。默认关闭，按需运行，不监听每条消息，也不调用 GM 的执行流程。

## 使用

输入框上方点击 **查资料后回复**，直接开始带资料辅助的回复；也可以在回复卡片中勾选同名选项，再点击生成。
展开 **外部资料与引用**，可以查看网页标题、链接、发布日期（未知则如实显示）、检索时间、引用片段及其支持的草稿句子。
普通的 **智能辅助回复** 首次使用仍默认不联网；当前卡片明确开启联网后，连续改写沿用该选择。切换群或发言人会重置。

同一议题改短、改语气时，模型先判断已有资料是否仍适用。勾选 **重新检索，不复用资料** 可以明确刷新。
如需改变群内立场、承诺或进度，仍须用户自己的明确输入，外部网页没有这种权限。

## 配置

在服务端环境配置其中一种搜索服务，不向浏览器传递密钥：

```dotenv
REPLY_ASSIST_SEARCH_PROVIDER=tavily
REPLY_ASSIST_SEARCH_API_KEY=你的搜索服务密钥
```

国内服务可改为 `REPLY_ASSIST_SEARCH_PROVIDER=bocha`。也支持所选服务的 `TAVILY_API_KEY` 或 `BOCHA_API_KEY` 环境变量。
配置示例见 [.env.example](.env.example)。主服务加载自己的环境配置；独立服务需要进程环境变量。配置或 Python 代码更新需要重新启动对应服务。

接口按 [Tavily 官方文档](https://docs.tavily.com/documentation/api-reference/endpoint/search)、[博查官方示例](https://open.bochaai.com/) 及其 [返回结构实现](https://github.com/BochaAI/open-webui-Bocha/blob/main/backend/open_webui/retrieval/web/bocha.py) 对接。
当前环境没有配置搜索服务密钥；本次未购买、创建账户或修改运行中的服务。

## 执行流程

1. 读取并授权当前群上下文，载入私人编辑历史、用户选定版本及有效资料缓存。
2. `reply-editor` Skill 驱动原生 function calling。模型按需选择 `search_web`、`fetch_page`、`read_group_context`，也可以直接 `submit_reply`。
3. 工具结果作为带 `tool_call_id` 的 tool 消息回传；模型看到结果后可以继续查找，不是先规划一次就固定执行。
4. Tavily / 博查每次搜索最多四个片段，每个最多 3000 字符。`fetch_page` 只接收已登记来源 ID，经 Tavily Extract 提取最多 8000 字符正文；博查配置目前没有正文适配，调用会明确返回不可用，不冒充读取成功。
5. 提交后校验推荐正文及全部风格版引用，再独立审核事实、条件、主体和新增承诺。审核错误返回给模型完整修订一次，后端不改句子。
6. 用户选择插入。权限、消息版本、输入框版本和资料过期保护继续有效。

默认最多 8 次模型调用（包含审核）、6 次资料工具调用，其中搜索最多 3 次、正文最多 2 次、群上下文补读最多 2 次；总时限 120 秒。详见 [Agent 配置](AGENT.md)。
普通改写或缓存复用可直接提交加审核，无需额外规划调用。缺少配置、无结果或超时会作为工具错误返回，模型可以提出澄清或在预算内换查询；错误也进入审核上下文，不能把未检索成功说成已经核实。

## 缓存、隔离与数据范围

- 缓存按租户、用户、群、权限范围版本和当前群快照隔离；快照变化则不再提供旧缓存供复用。
- 默认有效期最多 15 分钟，`day` 时效查询最多 60 秒；最多保留 128 组资料，仅进程内存。删除私人回复会话时清除该用户的检索缓存。
- 复用还须模型确认本轮问题、版本及地区范围适用；强制刷新不会向工具 Agent 提供旧缓存来源；时效或适用范围变化时需重新检索。
- 传给搜索服务的只有精简查询、时间范围及搜索参数，不直接传原稿、消息数组、群 ID 或成员列表。
- Skill 要求抽象为公开问题；代码拒绝包含已知成员姓名、常见联系方式、完整 URL 或常见密钥格式的查询。这是有限检查，不是完整的数据防泄漏系统；不要要求搜索未公开业务信息。
- 搜索默认返回片段；Tavily 模式可把已登记的公开来源 URL 交给 Extract 读取正文。本服务不直接抓取模型提供的 URL；来源链接限定公开 HTTP(S)，拒绝凭证 URL、常见内网地址和危险协议，打开时不传 referrer。
- 资料有效期代表本地复用期限，不代表网页事实在这段时间一定不变；发布日期未知时不声称最新。行业建议是否适合当前业务仍由用户审阅。

## API 与文件

`RunRequest` 新增 `research: false`、`refresh_research: false`，旧调用方无须修改。开关可以逐轮修改，保留同一编辑会话；关闭时不向模型提供联网工具。
结果新增 `proposal.web_evidence`、`research`、`search_calls`；`model_calls` 统计尝试调用次数，包括失败调用。
`web_evidence` 含 `source_id / quote / claim`。来源 URL、标题、时间由服务端绑定，模型只引用来源 ID。
结果 API 只返回被引用的来源元数据，不返回整份检索缓存；原消息失效或访问范围变化时不返回候选及外部引用。

- `research.py`：搜索适配、查询检查、URL 检查、缓存。
- `skills/reply-editor/SKILL.md`：连续编辑与工具选择。旧版拆分 Skill 留作历史参考，当前运行不加载。
- `agent.py`：有预算的工具循环；`service.py`：会话、授权、引用与插入检查。
- `web/widget.js`：直接入口、开关、刷新、来源卡片。
- `examples/cases.json`：新增案例 11、12；当前共 13 个案例、24 个步骤。

## 验证与已知限制

当前 Agent 版本验证见 [AGENT.md](AGENT.md) 和 [VALIDATION.md](VALIDATION.md)。以下真实模型数字属于旧版固定流程，历史报告保留。

后端及回归测试覆盖默认关闭、检索引用、连续复用、强制刷新、缓存隔离与过期、无结果、缺少配置、错误引用、危险链接、敏感查询、搜索取消和状态恢复。
浏览器测试使用可控搜索服务，验证实际输入框、来源链接、复用、刷新及跳过。真实 `/chat-simulator` 页面也验证了入口和外部来源，操作没有写入 GM。

真实 DeepSeek 模型使用固定的 RFC 官方资料摘译完成了两案例四次运行：首次检索、连续复用、明确刷新、纯润色跳过。报告见 [research-recorded-20260916.json](evals/results/research-recorded-20260916.json)。
报告明确标注 `fixed-document-fixture-not-live-search`：12 次真实模型调用；搜索适配器未实际连接收费搜索服务。这不能当作真实网页检索质量、实时信息准确率或延迟验收。
该小样本的回答仍偏长，中文简洁度和复杂来源冲突需要更多独立评测。此前案例 08 空上下文澄清的已知失败仍保留，本次没有声称修复。

```powershell
# 离线测试
.\.venv\Scripts\python.exe -m pytest reply_assistant/tests -q
node --test reply_assistant/tests/controller.test.mjs
# 已配置 Playwright / Python / Edge 的环境
node reply_assistant/tests/browser.test.cjs
node reply_assistant/tests/simulator_examples.test.cjs
# 真实模型 + 固定资料，不能当作搜索服务联调
.\.venv\Scripts\python.exe -m reply_assistant.evals.example_suite --credential-file .env --recorded-search --case web-retry --case web-polish-skip --output reply_assistant/evals/results/my-research-fixture.json
# 配置搜索凭证后，去掉 --recorded-search 即使用真实搜索服务
```
