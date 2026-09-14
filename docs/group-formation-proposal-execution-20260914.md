# 建群提案与执行协议对齐（2026-09-14 第二轮）

本轮延续 GF-22：不改写 LLM 的 route、动作、对象、数量关系或字段值。改善对象是默认约束建模、协议表达力、提示词与验证顺序，不恢复规则替模型决策。默认仍是 `legacy` 小解析器；`typed_repair` 仍须显式配置，最多两次提案且沿用同一总时限。模型和输出预算 256 token 不变。

## 1. 推荐大小与硬上限分离

`ParticipantDraft` / `groupDraft` 增加可选 `maxAgentsSource`：

| 来源 | `maxAgents` 的兼容含义 | 有效硬上限 |
| --- | --- | --- |
| `default` | 尚无用户上限时的默认推荐大小，通常 3 | 系统安全上限 8 |
| `explicit` | 本次或前次用户明确设定的上限 | `maxAgents` |
| `legacy` 或字段缺失 | 来源未知的旧约束，保守保留 | `maxAgents` |

仅服务新建草稿时设置 `default`；反序列化旧 JSON 不猜测、不迁移。“旧值恰好为 3”不是它来自默认值的证据。修改上限时存为 `explicit`，即使数字恰好等于默认推荐大小也不能当成无效应操作。

新草稿不指定数量时继续默认最多推荐 3 个；用户明确“总共四个 Agent”时，目标保存为 4，推荐器收到目标 4，而 `maxAgents=3, maxAgentsSource=default` 的兼容字段不被改写。服务端统一以 `draft.agent_limit` 计算真实硬上限，覆盖编译、持久化复验、推荐、名单验证和只读回显；前端按来源展示“系统上限 8”或“Agent 上限 N”，不能只看 `maxAgents` 判定人数冲突。推荐数量仍可能受总成员上限、可信目录和安全条件约束。

旧/显式上限 3 与目标 4 冲突仍需用户放宽，不能后处理变成上限 4。“目标四个，上限五个”按完整批次检查，不再因模型先输出目标而拒绝中间状态；模型操作序列与原始值保持不变。

## 2. 暂不创建不等于暂停对话

旧操作协议新增 `control/defer`；类型化协议新增 `control(mode="defer")`。其执行含义是本轮禁止创建，不修改对话生命周期。

保留既有暂停语义：没有并行选择、查看或编辑，只说“名单先留着，暂时别建，我还要核对／还没看完方案”，模型应返回 `pause`，等待用户恢复；不能因为句中有“别建”就统一改成 `defer`。这一点由提示词解释，后端不重写模型返回的控制动作。

| 本轮话语 | 模型应给出的提案 | 预期执行 |
| --- | --- | --- |
| 先选第二套，别急着建 | `select(2)` + `defer` | 保存选择、不创建、可继续修改 |
| 看看名单，先别邀请 | `query(status)` + `defer` | 只读，无数据库写入，也不暂停 |
| 拉上何嘉，然后看看名单，先别建 | `members(add)` + `query(status)` + `defer` | 同一批次编辑后回显，禁止邀请 |
| 暂停建群 | `pause` | 暂停对话窗口，保留草稿 |
| 取消建群 | `cancel` | 取消该草稿 |

`ParticipantEdit.deferCreation=true` 是内部编译结果，不是新 HTTP 动作或客户端授权参数。`defer` 与 `create` 冲突则整批拒绝；执行边界再次禁止 `deferCreation + confirm/confirmAfterEdit`。查询排序验证只比较实际读写，不把无名单写入的 `defer` 当作“查询之后又修改”。审计仍保留 `defer` 原始操作，没有删除它后偷偷执行其他操作。

旧模型若仍返回 `pause/cancel`，不会自动改成 `defer`；保持原语义校验，可被拒绝。真正的 `pause + query` 等未实现复合协议也没有被静默降级。

## 3. 只撤回目标，不撤掉上限

新增 `count(target, mode="clear_target", value=null)`，类型化对应 `quantity(relation="clear_target")`。只在用户本轮明确撤回精确数量要求时可用；执行为相应 `clearLimits=[target_agents/target_humans/target_total_members]`，不清空上限，不删成员。

例：“取消 Agent 精确目标，Agent 上限两个”可原子提交 `clear_target(agent) + max(agent,2)`。快捷规则必须把这类复合语句交给完整语义解析，不能先认出上限就认定整句完成。`clear_target` 与同批重新赋同一目标暂不支持，整体拒绝，避免执行顺序含糊。

单独“Agent 上限改为两个”仍不会自动撤回旧精确目标 4；这是保留决策权后的已知交互限制，不能宣称此类冲突全部解决。用户可明确撤回旧目标，或同时把目标改成不超过上限的数。`clear` 仍保留其旧的“解除数量限制”协议含义。

## 4. 提示词与评测

补充安全修复：原模型因 `evidence` 校验失败的明确成员修改，若原句完全符合可确认的名单语法，仍应记入不可执行的 `pendingRequirements`。例如错误提案 `set/members/add` 对应“再加入何嘉”，继续保留原提案的 rejected 审计，不自动改成 members/add，也不添加何嘉；仅记录尚未完成的要求、更新 revision 并阻断旧名单确认。假设、否定、纯查询和群名中的加人字样不会据此生成加人待办。有效的新补充或明确撤回才解除阻断。

两种协议同步定义 `defer` / `clear_target`，补充上限来源、身份追问与假设查询规则。legacy 提示词为 1,799 字符，低于原有 1,800 字符门禁。输入另增加 `counts.maxAgentSource`；`counts.maxAgent` 是有效硬上限，不直接照抄默认推荐大小。

依据 [Structured Outputs 指南](https://developers.openai.com/api/docs/guides/structured-outputs)，由类型定义生成结构化 schema，避免提示词与协议枚举不一致；格式合法不等于语义正确。本项目实际测试仍使用现有 DeepSeek 配置，不将其他厂商结构化输出能力或结果套用为验收证据。

新增开发集 `conversations_proposal_execution_20260914_v1.json`：8 个场景、16 轮，消费真实前轮状态；默认来源由真实 start 生成，不靠每轮补金标。首次标注复核修正记录在 `annotationRevision`，未改动旧冻结集。

评测报告新增只读 `decisionDiagnostics`，区分模型路由/歧义、提案拒绝、与参考提案等价的拒绝、已接受提案/状态不符、快路径/执行、解析/传输失败及上游影响。分类用于定位，不改变通过分数；“参考提案等价被拒绝”必须人工复核，不能直接算编译器误拒。审计缺失单列，不计为决策保真通过。

## 5. IM 集成与发布边界

不新增端点。自然语言仍走现有 `/im/events`，确定性成员增删仍走原 actions 接口，鉴权、草稿作用域、revision/CAS、异步回执及 outbox 机制不变。不要从浏览器直接执行模型原始操作，也不要为本轮修改通用意图识别。

更新 SDK/客户端 DTO 时保留 `maxAgentsSource` 并按上表展示；老数据缺字段采用 legacy 行为。持久化仍是现有草稿 JSON，无 SQL 迁移。内部新增字段/操作与后端一起交付，不允许只更新提示词却不更新编译器。此版未部署、未重启服务、未连接真实邀请适配器。

完整结果与剩余失败见 [本轮验证报告](../reports/20260914_proposal_execution_v2_validation.md)。同步 GitHub 只交付开发候选，不表示商用验收通过。
