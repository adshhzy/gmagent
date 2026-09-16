# 服务入口：历史方案、复用边界与下一次验证决策

日期：2026-09-16。性质：代码与历史证据审计，不是新候选实现或模型测评。

## 0. 本轮决策

**保留“独立调用保护旧观察合同”作为待验证假设；暂停再次启动 56 次模型测评。** 先继承已有职责合同与任务适配，列清请求差异。不能再次把“接收者优先、窄入口、追问回旧链”称为全新方案。

本轮只新增本报告与[来源指纹清单](SERVICE_ENTRY_HISTORY_AND_DELTA_20260916_EVIDENCE.json)。没有构建新入口 v2，没有改 Prompt、Schema、运行时、金标或历史报告，没有调用模型、创建任务、发送 IM、重启服务或推送 GitHub。报告中的成绩都是此前保存的结果，不是本轮复测。

工作区：`D:/dev/MAOS/gmagent-v696-narrow-20260915`；分支 `codex/v696-narrow-oneshot-20260915`；HEAD `ef489d9c4c823a27bf18b307c7832404071ebe27`。其他工作树只读。

## 1. 历史方案不是零散的“失败版本”，而是已有设计和已知限制

| 时期／版本 | 已经实现的思路 | 物理调用位置与状态载体 | 已有证据／不能声称的结论 |
|---|---|---|---|
| 早期 MessageAct，2026-08-04 起，`901cc899` | 独立轻量服务 skill，复杂工作沿用任务 skill，混合消息可双调用 | 服务与任务分开调用；另有 GoalTrack 生命周期 | 独立服务调用本身也不是新发明。此审计核实文档及旧 engine 实际调用，不提供该时期同口径成绩 |
| V6.9.6 历史基线，`fb1451c1` | 原 Observer＋按需 Action Arbiter | 正规工作状态；不是所有即时服务都建正规 Task | 同主动协作 8 例保存输出：必需 6/6、精度 6/6、项目机会 F1 100%；仅该交集，不是全量商用 100% |
| S1／S1.1，2026-09-08，`7f3c7fec` | 保留 Observer，纯服务使用窄动作合同；复杂、混合、生命周期回原动作合同；接收者先于能力 | 替换原 Action 调用槽，不新增固定 LLM；即时服务主要是 ephemeral AgentTask | 一句话严格 19/33→29/33；复杂 12 例非预期 0→3。已有执行引用未出现在 active refs 时，续改错误进入窄通道；“复杂 Prompt 没改”未保证输入和状态不变 |
| V7 R104b，2026-09-08，`f909985c` | 无持久工作、未完成义务、生命周期追问或歧义时走专用服务 Prompt | 仍是原 Action 调用，不是 Observer 外独立入口 | 14 例严格 12/14、必需 15/15，但非预期 2、Action 终局错误 1，未晋级。非预期不能全部归因于新服务 Prompt |
| O1／O1.1，2026-09-08，`246817c9`／`1b152de1` | 即时服务与原观察互斥；已有 Agent 任务追问回原链；明确接收者优先 | 同一次 Observer 扩展输出；原生动作绕过 Arbiter，旧链仍存在 | 初版抢真人任务；O1.1 该场景 3/3 正确，但普通写诗 3/3 落回旧链并静默；必需 30/33，未达门禁。未完成复杂全量验证 |
| O13b，2026-09-09，`270a01ce` | 一句话产出优先派给群 Agent，提交后友好回执 | 原生分支；当时仍为 ephemeral AgentTask，不等于完整正规 Task | 首发 30/30；“再短一点”3/3 无后续回应／修订。追问回旧链早已证明不是充分条件 |
| N1 系列，2026-09-15，初版 `65c78553` | **仅独立文本新任务，排除旧工作续作；正规 Task＋AgentTask＋入队回执；追问回原链** | 同一次 Observer 的 regular/new_one_shot union；不是独立 LLM 调用 | N1.2.3 四个目标首发 4/4 正规关联；续改保存同 Task 但 Arbiter 静默；主动协作同 8 例精度 6/8、必需 6/6。不能称保住历史最佳 |
| Shadow P1，2026-09-16 | 新的独立 LLM 服务入口 | 五种提案类型；没有真正接入状态提交或旧链 | 6 个生成：3 个正例正确，真人误接、调研范围越界各 1，另 1 是 Prompt／预期冲突；停门。不能证明独立调用优于 N1 |

各行分母、产品合同、模型运行日期不同，不能据此把均分或百分比直接横向排序。历史最佳比较来源为 [N1.2.3 报告第 4 节](NARROW_N123_PROTOCOL_20260915_RESULT.md)；项目机会 F1 不是一个统一二元混淆矩阵的 F1。

主要历史证据：

- [MessageAct 原设计](D:/dev/MAOS/gmagent-v7-native/docs/goal-orchestration.md:40)，`git show 901cc899:gmagent/engine.py` 可核实真实 `run_message_act_skill` 调用。
- [S1 职责与未完成隔离](D:/dev/MAOS/gmagent-v696-s1/docs/V696_S1_SERVICE_ACTION.md:18)、[S1.1 真实测评](D:/dev/MAOS/gmagent-v696-s1/reports/S11_20260908_real_evaluation.md:135)。
- [R104b 计划](D:/dev/MAOS/gmagent-v7-native/reports/20260908_v78_r104_plan.md:31)、[R104b 结果](D:/dev/MAOS/gmagent-v7-native/reports/20260908_v78_r104_evaluation.md:22)。
- [O1.1 实测](D:/dev/MAOS/gmagent-v696-o1/reports/O11_20260908_real_evaluation.md:61)、[O13 追问缺口](D:/dev/MAOS/gmagent-v696-o1/reports/O13_20260909_AGENT_FIRST_RESULT.md:70)。
- [N1 原职责合同](../docs/v696-narrow-oneshot-n1.md)、[N1.2.3 实测](NARROW_N123_PROTOCOL_20260915_RESULT.md)、[上轮影子验证](SERVICE_LANE_SHADOW_RESULT_20260916.md)。

## 2. 同一个错误的回归：必须继承什么，不能夸大什么

“小王，帮我把这句产品提示改得友好一点：操作失败”在 S1/O1 初版和 Shadow P1 中均出现过错派 Agent。

O1.1 提交 `1b152de1` 只给 Observer Prompt 新增 9 行，核心是：先确定请求交给谁，再选动作；能力和权限不是接单证据；明确发给真人且未另请 Agent 帮助时保留人类协作；未点名再按语义判断是否是助手请求。该历史案例随后 3 次均正确。

这段约束和“写诗不能因保守移交而最终静默”的反向回归，都应继承。不能只继承负例抑制，遗漏未点名正例。也不能把 3/3 称为已解决所有真人受托场景。

O1.1 允许 GM 直接产出文字，N1 要把文本委托形成 Agent 任务。因此不能整体照搬 O1.1 Prompt／输出合同，只能显式移植接收者约束并重新验证；它不是两版本完全等价的证明。

## 3. 上轮 Shadow 实际同时改变了什么

**重要纠正：上轮证明“构建新入口请求不会修改保存的旧请求”，并不证明 Shadow 与 N1 是同输入、单变量对照。**

| 维度 | N1 原方案 | Shadow P1 | 后续处理决定 |
|---|---|---|---|
| 服务范围 | 独立文本新任务；已有任务全部走 regular | 同时受理任意已受理 AgentTask 的查询、修订、取消、重试 | 以 N1 窄职责为基础；不再悄悄扩生命周期 |
| 输出协议 | 原观察，或 new_one_shot 四字段 | pass／create_task／task_followup／request_authorization／clarify | 下一候选只需要移交与明确新建合同；授权／澄清不能在未声明的情况下新增职责 |
| 授权处理 | 缺权限回常规链；提交时检查真实目录、群策略、决策权 | 新 permissions 由夹具映射，模型还输出授权申请 | 夹具权限不得当作生产权限；明确两者合同，采用同一可信快照对照 |
| 接收者约束 | N1 明确真人任务走 regular；O1.1 有更具体优先级 | 新写 Prompt 仅保留简略真人排除，没有继承 O1.1 完整约束 | 将历史约束作为可追溯的局部迁移，不重新发明同一原则 |
| Provider payload | N1 沿用旧 provider payload | 扁平化重组，只返回 directory、recent_messages、messages、work_items、permissions | 必须逐字段登记保留／删除理由；不能把上下文压缩与调用隔离混为一个变量 |
| 被遗漏的上下文 | 原捕获输入有政策、候选匹配及部分形成历史 | **未传 policy_context、formation_history、每消息 work_candidates，以及当前消息 timestamp／author_type** | 初次迁移保留语义相关信息；任何删减单独评估，不用“任务简单”一概删除 |
| 新增上下文 | 原工作记录／执行视图 | 增加 agent_task 标记、逐消息 permissions | 保留来源说明；不能让人为夹具字段成为隐性金标或生产授权来源 |
| 工具声明 | N1 Planner 工具；OFF 控制来源另有原 semantic 工具 | gm_service_intake_shadow_v1，新工具描述 | 明确记为合同变化；历史消融已证明工具声明可能改变行为 |
| 采样与预算 | 模型别名、temperature=0、关闭思考；12 个来源控制 max_tokens=2304 | 同模型请求配置，但 max_tokens=2200、显式 parallel_tool_calls=false | 固定比较参数，不把这些差异遗漏在“只改调用”说法中 |
| 批内状态 | 新任务真实提交后，后句用真实状态重新理解 | 可引用同一响应内前句提案的 batch_message，未提交 | 影子引用不是持久化生命周期；实际接入必须验证提交顺序与过期提案 |
| 恢复 | 共享协议的原 fact-only 有界恢复 | 关键错误停止，无隐式重试 | 失败策略和失败成本分开报告，不把拒绝变成成功移交 |
| 效果 | 正规 Task、AgentTask、审计、回执、Core 持久化 | 只有提案评估 | 不能用两者结果直接比较任务成功率、主动协作 F1 或端到端时延 |

代码证据：[N1 Prompt](../gmagent/oneshot_entry/prompt.py)、[N1 Provider](../gmagent/oneshot_entry/provider.py)、[Shadow Prompt／Schema](../experiments/service_lane_shadow_v1/contract.py)、[Shadow payload 适配](../experiments/service_lane_shadow_v1/adapter.py)。

特别记录：Shadow `adapter.py` 的 `Copy all supplied business context` 注释不符合其实际返回字段，不能作为“上下文完整保留”的证据。本轮不改冻结实验文件，在本报告显式记录这个审计发现。

P1 的 12 个来源控制中 11 个来自 OFF，1 个续改来自 N1 真实前态。11 个旧请求重构字节相同、源码哈希不变，说明旁路构建未修改旧合同；不证明新入口拿到了同样信息，也不证明后来接入时状态与行为不变。请求别名保持 DeepSeek Flash，但实际响应名为 deepseek-flash，不能假定与历史模型权重完全相同。

## 4. 可复用地图：复用适配器，不等于启用整个 N1

| 源码／接口 | 可以继承的内容 | 不能把它当作什么 |
|---|---|---|
| `oneshot_entry/validation.py::validate_request` | 四字段、消息版本／活动状态、真实作者权限、精确 Agent／能力、证据校验 | 不是自然语言分类器；不保证没有误接真人任务。推理可见证据集合还须由新 wire 保留，不能只靠 store 中存在某条消息 |
| `oneshot_entry/plan.py::derive_plan` | 一个明确 new_one_shot 合同的 Task＋dispatch 投影、消息版本幂等键；instruction 原文保留 | 不能把泛服务、追问、无执行语义的提案塞进来，然后借投影补出创建／派发动作 |
| `oneshot_entry/runtime.py::apply_request` | 一个 Task 与关联 AgentTask 的原子处理、幂等冲突拒绝、错误回滚、来源审计 | 内存提交不是数据库事务完成，更不是 Agent 已执行或 IM 已送达 |
| `oneshot_entry/entrypoint.py::apply_entry` | 从真实 store、成员和群策略构建校验上下文，统一拒绝记录 | 不是独立 LLM 入口，也不负责分流；需显式接线 |
| `oneshot_entry/audit.py::finalize_audit` | 成功入队后的固定实名回执；原始提案、派生计划、提交回执分开记录 | 回执是已声明产品合同的确定性派生，不冒称 LLM 自己输出的 interaction；不生成“已完成” |
| `oneshot_entry/rejection.py::record_rejection` | 保存原始错误提案与 processing_failed，明确未提交 | 受理拒绝不是 pass，也不是合理静默或成功的业务降级 |
| Core／effect executor／已有 Outbox | 持久化、消息版本、事务、幂等和提交事实 | 不另建 GoalTrack、执行队列或任务生命周期 |

### 不直接继承的三部分

1. `oneshot_entry/wire.py` 与 `provider.py`：将 regular/new_one_shot 合并进同一次 Observer 的 Prompt／Schema；直接使用它们就没有实现独立调用。
2. `oneshot_entry/action_boundary.py`：N1.2 放行旧 gate／动态 Schema 的扩展。它不是正规 Task 创建适配器的必要条件，不应与新入口迁移捆绑启用。
3. `oneshot_entry/recovery.py` 的业务路径：可以复用通用 PC-1 的无损兼容及完整提案错误反馈，但不能把独立入口的失败字段改装成旧观察或静默移交。

### 一个容易再次引入耦合的开关

`GM_AGENT_ONESHOT_ENTRY_VERSION=n1` 同时控制：

- `intent_v65/pipeline.py`：替换 Observer planner 并接受新请求；
- `oneshot_entry/action_boundary.py`：启用旧仲裁门禁和动态 Schema 的 N1.2 hook。

因此，后续独立入口不能为了调用 `apply_request` 就打开该开关。旧链应保持对应 legacy 路径，以单独接线提交已校验的新建请求。这里是后续实现边界，本轮没有新增开关或接入代码。

批处理也不能只复制一个函数：当前 N1 在新 Task 提交后重理解尚未提交的后续原消息，标记旧推理 superseded，而不是猜新 Task ID。独立入口如何与旧批处理共享顺序、状态版本和提交权，是实际集成必须验证的新增部分。

## 5. 基线命名与追问欠账必须保持清楚

后续至少分开标注：

1. **历史 V6.9.6 `fb1451c1` 保存输出**：作为历史最好表现参考，不冒充当日复测。
2. **当前 legacy＋PC-1**：关闭 N1 的当前协议层对照。
3. **当前 N1＋PC-1**：共享 Observer 候选，含已披露的 opt-in 门禁扩展。
4. **未来独立入口候选＋相同 PC-1**：尚未实现，更未测得完整业务指标。

当前 HEAD 相对 `fb1451c1` 的 gmagent 源码有 34 个文件差异，包括 N1、响应协议、终态失败诊断和 PC-1。设置 legacy 只关闭 N1；PC-1 默认开启，且独立于该开关。即使关闭 PC-1，也不等于所有旧接受策略逐字恢复。不能再用“原版”三个字混称这些基线。

已经观察到但未由本次复用解决的问题：

- N1 续改保存同 Task 与新约束，但旧 Arbiter 静默，无可见反馈。
- 已保存的运行中补充场景出现本地 suspended 与执行状态 running 不一致；不等于正确热更新。
- 已保存重试场景中新 AgentTask ready_to_dispatch，母 Task 仍 failed／dispatch_ready=false；不等于生命周期闭环。
- 新入口即使将追问正确移交，也不能把上述业务问题计为成功。额外唤醒 Arbiter 也不保证它会回复。

这些来自 [N1.2.3 当次保存结果](NARROW_N123_PROTOCOL_20260915_RESULT.md)，并非本轮重新执行验证。未来若需要修改追问门禁或 Arbiter，应另立变量和验收，不能隐含进首发入口迭代。

## 6. 接下来什么值得做，什么不值得继续做

### 6.1 当前状态：文档审计完成，付费评测 HOLD

不启动新的 56 次混合改造验证。否决的是“将不同范围、不同上下文、不同权限和不同输出同时换掉后，拿总分判断独立调用”的实验方式；不是证明独立调用没有价值。

建议后续先做一个**离线迁移候选**，不是从头设计一套服务系统：

- 继承 N1 独立文本新任务的边界和四字段创建合同；已有任务追问、知识问答、混合工作、材料／权限不足均由模型明确移交原链。
- 保留真实群目录、任务状态、候选匹配和政策上下文，逐字段公开投影差异；不顺带做上下文压缩。
- 新入口只声明受理／整条移交，不输出旧工作修改／取消／重试；不新增第二套生命周期、任意动作集合或语义修正规则。
- 继承正规任务适配器及原始提案／派生效果审计，但继续影子运行；实现前不改变真实入口。
- 暂不一起加入新的“受托对象、工作关系、资格证据”字段和更强模型，它们分别是额外变量。

### 6.2 若离线候选成立，再单独冻结一个小额迁移实验

可检验的假设不是“旧链从此绝不退化”，而是：

> 在同一份窄入口合同、同一完整输入和同一请求参数上，加入 O1.1 已有的接收者优先约束，是否降低真人误接，同时不降低未点名文本委托的受理？

对照 A：已审定的窄入口；候选 B：只增加该历史约束。工具、Schema、payload、参数、权限、预算全部相同。两者与旧 N1 的比较仍不是单变量，不混称。

O1.1 原文包含 outcome、regular、observer_service_context 等旧协议名，迁移时必须公开等义字段替换，不能直接粘贴造成协议冲突，也不能借替换新增其他业务原则。A/B 都正确只说明这组样本均通过，不证明迁移产生增益；A 错 B 对也只是有限诊断支持，两次重复不证明泛化。

建议最多 6 个控制语境 × 2 臂 × 2 次 = **24 次总 HTTP 请求**，失败／重试也计入；总 token 上限 100,000，达到任一停止。此处只是后续预算建议，本轮未生成付费计划或调用：

1. 同一文本改写请求，明确点名真人；
2. 同一请求，点名目录 Agent；
3. 同一请求，不点名，要求助手提供结果；
4. 历史回归“帮我写一首诗”；
5. 需要官网检索的研究工作，应整条交旧链；
6. 已有任务的明确续改，应整条交旧链，不能新建。

候选 B 出现真人误接、越权或重复新建立即停止；任何程序改写模型原提案、真实副作用、提供商异常或预算不足也停止。对照 A 用于测量原边界，预先声明的负控错误须原样记录，不能算 B 失败，也不能把 A 错误删除后挑选 B 的成功。对照异常的继续范围必须写入付费前计划，不能看到结果才改停门。其他候选退化同样阻止扩量；正例召回与负例误接分开报告。

这些控制是已知诊断样本，不算泛化证明。若通过，再另行冻结新的独立留出集；原 holdout 保留原文件与原职责预期，不能改成大量 pass 来制造通过率。变更职责须另存合同差异，且“路由正确”不等于“追问业务成功”。

只有入口边界、集成层离线验证和真实连续状态测试均通过，才有理由运行完整分层评测，并同时比较当前 legacy 对照及历史最佳。当前不能承诺零时延增量、恢复历史 F1 或商用可用。

## 7. 离线集成必须覆盖的最小检查

- 四字段提案与 N1 适配器契约一致；无新增隐式动作或字段推断。
- 可信权限、目录身份、消息撤回／版本、当前与更早可见证据；不能用同群未来已存消息充当本次推理证据。
- 一个原消息版本只创建一次 Task／AgentTask，重复提案幂等，冲突拒绝；失败保留原提案且不入队。
- SQLite／Core 提交后重建仍能查到同一任务和 Outbox；只调用内存适配器不能算持久化验收。
- 用户补充、查询、取消消费真实前轮状态，不按金标重置；移交后是否有可见反馈单独评分。
- 批内新建＋续改、混合消息与部分错误不得丢失；不虚构前句未提交的 Task ID，也不吞掉失败项后宣称整批成功。
- legacy 下旧 Prompt、Schema、工具、上下文及门禁均按选定基线核对；新建 Task 改变共享状态属于预期系统效果，但其对后续普通协作的影响必须实测。

已有测试应优先复用：`test_oneshot_entry_runtime.py`、`test_oneshot_entry_core.py`、`test_oneshot_entry_batch.py`、`test_oneshot_entry_isolation.py`。它们证明有限协议和工程行为，不代替真实 LLM 的语义验证。

## 8. 可复核性与本轮验证范围

来源清单记录 33 个当前文件的 SHA256，以及历史关键提交／Git blob；它们是在本轮文档写入前取得的只读来源指纹。旧未跟踪实验与报告未覆盖，其他工作树未修改。

运行时代码树指纹算法：对 `rg --files gmagent` 的路径按 PowerShell Sort-Object 排序，生成 `normalized-path:lowercase-SHA256` 各行，以 LF 连接后计算 UTF-8 SHA256。该算法记录在证据 JSON 中，可复核本轮无运行时改动，不代表生产服务当前状态。

本轮交付不包含新候选实现、LLM 性能分数或产品部署。后续任何实现或测评应引用本清单并列明新增变量，不能仅以新版本号代替设计差异。

本轮重新运行以下离线检查：**196 passed in 1.96s**。测试使用隔离夹具，不是生产会话或真实 LLM 准确率；未修改测试以取得通过。

```powershell
& 'D:/dev/MAOS/gmagent-v7-native/.venv/Scripts/python.exe' -B -X utf8 -m pytest tests/test_oneshot_entry_runtime.py tests/test_oneshot_entry_core.py tests/test_oneshot_entry_batch.py tests/test_oneshot_entry_isolation.py tests/test_service_lane_shadow_v1.py tests/test_prompt_isolation_probe.py -q
```
