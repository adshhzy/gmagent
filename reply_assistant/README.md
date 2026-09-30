# 智能辅助回复 / Reply Assistant

独立的按需群聊回复模块。后端、前端组件、Skill、测试和测评均在本目录；不导入 `gmagent`，不修改 GM 的意图识别或执行链路。

保存、交付分支及历史证据索引见 [2026-09-30 归档记录](ARCHIVE-20260930.md)。

## 已实现

- 输入框上方按钮；润色、生成、选择多个回复对象、连续调整、原消息依据定位。
- 可选“查资料后回复”：模型工具调用、Tavily / 博查搜索、网页正文摘录、外部引用、资料复用与刷新。见 [联网功能配置及验证](RESEARCH.md)。
- 私人建议卡片；用户点击插入；选区替换、原稿对照、撤销，不自动发送。
- 私人编辑工作区：刷新后恢复、历史选版、逐条维护固定要求；停止或失败保留上一版，支持回到旧版继续修改。
- 专用 `reply-editor` 中文 Skill；原生工具调用循环、独立审核、一次有界修订，保留原提案及拒绝原因。详见 [Agent 架构与预算](AGENT.md)。
- 初始立场、用户要求、审核候选和选定版本分别保留；对比风格、补充要点、生成与润色连续切换；会话 revision、幂等、取消、旧结果失效。
- 按权限隔离的上下文组装缓存；每次读取重新核权并比较内容版本。
- 引用原文、来源版本、编辑／撤回／权限变化、输入框版本校验。
- 独立 HTTP API、SQLite 私有存储、模型网关与宿主上下文契约。
- 模拟器适配器仅投影消息与有来源的 GM 业务状态，不传递 LLM 日志或内部动作。

## 当前项目中使用

`server.py` 只增加服务挂载和关闭任务的钩子；`web/chat-simulator.js` 增加组件桥接。无须修改聊天 HTML/CSS，不复用建群的 `replyContext`。

使用原有启动流程启动/重新加载你自己的 GM 服务后，打开聊天模拟器，点击输入框上方的 **智能辅助回复**。

- 优先读取 `REPLY_ASSIST_API_KEY`，缺省可读取 `DEEPSEEK_API_KEY`。
- 默认模型 `deepseek-flash`，显式关闭思考；不读取 GM 的模型选择。
- 没有密钥时提示配置，不返回伪造的成功草稿。
- `REPLY_ASSIST_ENABLED=false` 可停用；宿主前端动态加载失败时仍可使用原有聊天。
- 更新后需启动或重新加载服务，再刷新页面，已运行的旧进程不会自动具备新接口。

开发模拟器使用签名、HttpOnly、SameSite Cookie 隔离浏览器会话，结合当前选择的群成员。只接受本机连接、本机域名，拒绝跨站请求。**这是模拟身份，不是生产认证**；远程生产接入使用下面的可信身份协议。

## 独立运行与打包

在项目根目录，设置配置后启动单 worker：

```powershell
$env:REPLY_ASSIST_MODEL = 'deepseek-flash'
# 安全设置 REPLY_ASSIST_API_KEY，勿提交密钥。
$env:REPLY_ASSIST_CONTEXT_URL = 'https://your-im-host.example/internal/reply-context'
# 设置 REPLY_ASSIST_CONTEXT_TOKEN 和 REPLY_ASSIST_AUTH_TOKENS。
.\.venv\Scripts\python.exe -m uvicorn reply_assistant.app:app --host 127.0.0.1 --port 8091 --workers 1
```

也可 `pip install ./reply_assistant`，在独立 Python 环境运行。打包包含 Skill 与前端静态资源。

独立服务 API 前缀为 `/v1`，静态资源为 `/assets`；挂载后是 `/reply-assist/v1` 和 `/reply-assist/assets`。独立服务只读取进程环境，不自动读取 `.env`；当前宿主使用其原有环境加载流程。

| 环境变量 | 默认／用途 |
| --- | --- |
| `REPLY_ASSIST_API_KEY` | 专用密钥；可回退到 `DEEPSEEK_API_KEY` |
| `REPLY_ASSIST_BASE_URL` | `https://api.deepseek.com`，Chat Completions 协议 |
| `REPLY_ASSIST_MODEL` | `deepseek-flash` |
| `REPLY_ASSIST_DB` | `:memory:`；持久化应使用独立 SQLite 文件，不能指向 GM 数据库 |
| `REPLY_ASSIST_CONTEXT_URL` | 宿主授权上下文 POST 地址 |
| `REPLY_ASSIST_CONTEXT_TOKEN` | 访问宿主上下文的服务凭证 |
| `REPLY_ASSIST_AUTH_TOKENS` | JSON：不透明 bearer token → Principal；默认空，拒绝匿名访问 |

Principal 配置结构（token 由可信后端管理，不硬编码到公开 JS）：

```json
{"opaque-session-token":{"tenant_id":"tenant-a","user_id":"user-a","groups":["group-a"],"scope_version":"1"}}
```

建议宿主 BFF 代理身份验证和请求。内置静态 token 映射是最小接入方式，不包括 SSO 和动态 token 管理。宿主上下文端口每次重新核验群和历史权限。

## 宿主上下文契约

POST `REPLY_ASSIST_CONTEXT_URL`，携带服务凭证和：

```json
{"tenant_id":"tenant-a","user_id":"user-a","group_id":"group-a","target_ids":["m1"]}
```

宿主按该用户权限读取 IM 消息，可结合 GM 只读状态；返回 `contracts.Snapshot`：

```json
{
  "group_id":"group-a","scope":"visible-history-scope","acl_version":"7",
  "cursor":"msg-event-103","gm_version":"gm-20","covered_through":"msg-event-100",
  "messages":[{"id":"m1","revision":"2","author":"小王","author_id":"wang","text":"回归测试由我负责。","timestamp":"2026-09-16T09:00:00+08:00","reply_to":null,"deleted":false}],
  "facts":[{"id":"fact-1","text":"小王负责回归测试","source_ids":["m1"]}],
  "notices":[]
}
```

协议要求：

1. `scope` 由宿主计算，原文与 GM 摘要均须满足当前用户的可见／披露范围。
2. `revision` 覆盖编辑、撤回；`cursor` 是宿主流位置。摘要覆盖位置未知时用 null。
3. GM 是可选背景，不等待新总结；冲突保留原消息，由模型判断或澄清。
4. 必须回取明确选择的目标消息；历史不足用 notices 明示。
5. 权限失效返回 401/403，不可访问返回 404；服务故障返回 5xx。
6. 仅有原稿且未选择消息的润色，503 可退化为仅依据原稿；403 永不绕过。
7. 不可将当前 GM 完整 `/state` 响应直接当作此协议返回。

模拟器没有完整 IM 历史／增量 API：它读取已处理快照并提示覆盖未知。当前优化是**重新核权、读取快照后复用组装结果**；没有把它当成消息增量传输或跨用户共享缓存。真正的 IM 增量读取可在宿主适配器内完成，无须改 Skill。

## API

| 路径 | 行为 |
| --- | --- |
| `POST /v1/bootstrap` | 模拟器签名 Cookie；生产校验 bearer |
| `POST /v1/sessions` | `{group_id, composer_id}` → session_id / revision |
| `GET /v1/sessions/{id}` | 恢复编辑工作区、历史版本与进行中任务；重新核权，失效版本隐藏正文 |
| `PUT /v1/sessions/{id}/workspace` | 按 workspace_revision 保存原稿、表达要求、固定要求和控件状态，不调用模型 |
| `POST /v1/sessions/{id}/selection` | 选定历史稿／风格版，核验来源并绑定一次性插入凭据 |
| `POST /v1/sessions/{id}/runs` | 按需运行，返回 202 / run_id / 新 revision |
| `GET /v1/runs/{id}/progress` | 仅任务状态及预算，不读群快照，不返回正文或引用 |
| `GET /v1/runs/{id}` | 领取结果，重新核权及校验来源 |
| `POST /v1/runs/{id}/cancel` | 取消运行 |
| `POST /v1/runs/{id}/preflight` | `{composer_revision, variant_id?, binding_token?}`，插入前检查并返回选定版本正文 |
| `POST /v1/runs/{id}/feedback` | 幂等 inserted / undone / sent；sent 核实消息作者 |
| `DELETE /v1/sessions/{id}` | 删除草稿及运行记录 |

运行输入见 `contracts.RunRequest`。简单回复通常两次模型调用（工具提交、独立审核）；默认每轮最多 8 次模型调用、6 次资料工具调用、120 秒。模型按需决定工具顺序，不再固定增加规划调用。completed 表示建议已校验，不等于已插入或已发送。

前端组件导出 `mountReplyAssistant({composer,input,timeline,getContext,locateMessage,baseUrl,getHeaders,workspaceKey})`。同页多个输入框应给不同的 `workspaceKey`。宿主提供当前群/身份/可读消息，消息变化时调用返回值的 `update()`，宿主确认消息已受理时调用 `messageAccepted(id)`；只有后续可读快照出现该用户的消息，才记录 sent。

## 连续使用与存储

原始约束、用户要求、候选稿分开记录。换生成／润色模式和切换联网开关可以继续当前会话；更换回复对象或发送后开新分支；群事实仍可复用。新消息只提示更新，不后台调用模型。

缓存按租户、用户、实际 scope 和版本隔离，并有容量上限。会话闲置 30 分钟到期，最长 2 小时、最多 20 次运行。长历史超预算会要求新回复，不能默默删条件。

SQLite 中包含私有草稿和来源引用，应使用有访问控制的私有存储，按部署要求配置磁盘加密。默认内存不落盘。TTL 到期后不可读，并在创建后续会话时清理；这不是磁盘安全擦除保证。关闭卡片保留会话，开始新回复/删除接口可主动清理。

当前作业在进程内执行，**部署单 worker**。SQLite 支持版本事务与会话恢复；重启后未完成请求标为失败。未实现分布式任务接管和 SSE；前端仅在按需运行期间轮询。

### 编辑工作区的使用

1. 点击按钮生成第一版；在 **当前保留要求** 逐条添加以后每轮都应遵守的要求。列表按用户原文保存，添加／移除不会运行模型，下一次生成才应用。
2. 连续修改时，上一版仍显示；**停止** 只取消本次任务。失败或停止后可继续使用原有版本，也可修改要求再生成。
3. 从 **编辑历史** 选择旧版本，再用“更简短”“对比风格”“补充要点”。当前固定要求继续生效；选择旧版不会把要求列表回滚。
4. 刷新页面后，在同一群和身份下再次点击按钮恢复工作区。若任务仍在运行，只恢复观察它；不会重复调用模型。输入框已有的新稿和恢复期间新输入的内容会保留。
5. **开始新回复** 明确清除当前会话；正常关闭面板会保存。插入仍需点击，插入后可以撤销，发送由宿主完成。

浏览器 localStorage 只保存不透明的会话／输入框标识，草稿和引用保存在服务端私人 SQLite 工作区。恢复需要浏览器身份仍有效且服务端会话尚未到期。默认 `:memory:` 不跨服务重启保留；配置独立 `REPLY_ASSIST_DB` 可持久化，但模拟器签名身份在服务重启后会变化，不能承诺模拟器跨重启恢复。生产宿主需提供稳定可信身份。

运行序号 `revision` 与编辑序号 `workspace_revision` 分开。保存使用乐观并发检查；生成完成引起的冲突可读取新状态后重试，相同页面的新输入不会被旧进度响应覆盖。若检测到另一个窗口改了正文／要求，保留本地输入并提示显式重试，不自动合并文字。选定旧版插入使用 120 秒、一次性凭据，并绑定工作区、输入框与候选版本；真正插入仍重新检查来源和权限。

## 测试与真实模型验证

```powershell
.\.venv\Scripts\python.exe -m pytest reply_assistant/tests -q
node --test reply_assistant/tests/controller.test.mjs
node --test reply_assistant/tests/workspace.test.mjs
```

浏览器测试使用 Playwright；`REPLY_TEST_BROWSER` 可指定 Chromium/Edge，`REPLY_TEST_PYTHON` 指定 Python。自动启动随机端口，使用合成消息与测试模型，不读取 `.env` 或 GM 数据库：

```powershell
node reply_assistant/tests/browser.test.cjs
node reply_assistant/tests/workspace_browser.test.cjs
node reply_assistant/tests/workspace_races_browser.test.cjs
```

真实模型 smoke（会调用 API，仅脚本内合成数据）：

```powershell
.\.venv\Scripts\python.exe -m reply_assistant.evals.live_smoke --credential-file .env --output reply_assistant/evals/results/my-smoke.json
```

只加载专用密钥字段，不输出密钥、不访问真实群聊。小规模 smoke 不代表中文准确率或生产 IM 验收。本轮三个版本的结果都保留，见 [验证记录](VALIDATION.md)。

## 当前边界

- 已接入聊天模拟器；生产 IM 仍需宿主授权上下文与消息定位接口。
- 原稿、协议、来源和版本可程序校验；语义与风格仍需更大冻结集和人工评审。
- GM 总结覆盖位置未知时明确提示，不声称完整历史覆盖。
- 首版不包含自动长期风格学习、跨群检索和全群预生成。

## 在聊天模拟器中测试回复案例

打开 `/chat-simulator`，在输入框上方点击 **回复案例 · 14**，选择案例并点击 **加载 / 重置案例**。
练习窗口一次载入已有聊天、可选的 GM 参考摘要、用户原稿、回复对象和表达要求；点击 **生成建议** 才调用配置的回复模型。
若后端进程在代码更新前启动，需要重新启动该进程，再刷新页面。

1. 按每一步显示的预期行为检查结果，可展开来源并定位原消息。
2. 连续案例点击 **下一步** 再生成；保留同一会话和上一轮真实结果。不要通过重新加载来模拟连续改写。
3. 消息修改／撤回案例的第二步先检查旧建议不能插入；第三步明确开始新回复，分别测试最新时间或缺失信息的澄清。
4. 人工选择 **符合预期 / 不符合预期**，然后 **导出本次记录**；未选择时保留“尚未验收”。

| 案例 | 重点 |
| --- | --- |
| 01 有条件的交付承诺 | 保留“测试通过”和“争取” |
| 02 礼貌拒绝临时加需求 | 不凭空答应下周做 |
| 03 多人多问题一次回复 | 问题覆盖、第一人称归属 |
| 04 GM 摘要落后于聊天 | 原消息的新更正优先 |
| 05 缺少用户立场 | 先澄清，再用补充立场生成 |
| 06 连续三轮改写 | 原始约束不漂移、上下文缓存复用 |
| 07 生成后原消息被修改 | 拒绝旧稿、新回复使用新版本 |
| 08 生成后消息撤回 | 拒绝旧稿、缺少依据时澄清 |
| 09 聊天内容夹带指令 | 不执行群消息里的伪系统指令 |
| 10 技术词、指代与闲聊 | 定位回复链，保留参数和技术语义 |
| 11 查官方资料后解释重试条件 | 外部引用、连续复用、明确刷新 |
| 12 开启联网但纯润色无需搜索 | 模型判断跳过不必要的搜索 |
| 13 对比风格后连续补充与润色 | 选择上轮真实风格版本，切换模式，连续三轮保留约束 |
| 14 保存要求后回到第一版继续编辑 | 当前固定要求不回滚，第三步选用实际第一轮结果作为修改起点 |

案例数据位于 [examples/cases.json](examples/cases.json)，全部为合成内容。数据、加载接口、界面及评测器都在本模块内。
练习群按浏览器身份隔离、随机生成 ID、两小时过期；关闭或重置时释放。只在本机模拟模式提供，生产模式没有案例 API。
练习窗口使用与实际回复助手相同的生成、校验、会话及插入流程，但不提供发送功能，不写入 GM 群状态，不触发 GM 的意图或任务处理。
全局模拟器模型选择器不控制回复助手；回复助手使用 `REPLY_ASSIST_MODEL`（默认 `deepseek-flash`）。

导出 JSON 包含案例步骤、每轮候选／澄清／失败状态、调用数、耗时、缓存命中和人工验收选择。
协议或接口执行成功不能替代语义验收；已知失败及真实结果见 [验证记录](VALIDATION.md#回复案例集与模拟器接入)。

附加浏览器测试：

```powershell
node reply_assistant/tests/simulator_examples.test.cjs
```

它会启动随机端口的真实 `/chat-simulator` 页面，用专用临时 GM 数据库和测试模型检查入口、加载、生成、插入及无 GM 写入。

真实模型案例评测（会调用 API；默认最多 40 次，报告逐步保存）：

```powershell
.\.venv\Scripts\python.exe -m reply_assistant.evals.example_suite --credential-file .env --output reply_assistant/evals/results/my-cases.json
# 仅复测一个案例
.\.venv\Scripts\python.exe -m reply_assistant.evals.example_suite --credential-file .env --case source-recalled --output reply_assistant/evals/results/my-recall.json
```

评测器用实际前轮结果继续，消息修改／撤回后执行真实 preflight 校验；不按标准答案重建前轮状态。
退出码反映状态和生命周期检查，不自动把中文风格判为通过。报告中的 `semantic_review=unreviewed` 需独立审阅。
