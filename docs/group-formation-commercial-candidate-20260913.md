# 自然语言建群：商用质量改造候选（2026-09-13）

状态：开发候选，默认不启用新语义协议；不代表商用验收通过，不代表运行服务已加载。结果见[本轮测评](../reports/20260913_typed_protocol_validation.md)。旧集、冻结金标和基线均未修改。

## 1. 为什么不能继续只追单轮总分

用户真正要完成的是一段建群会话：说清目的、组织真人和可选 Agent、处理消歧、调整名单和数量、被闲聊打断后恢复、确认正确方案并完成邀请。单轮有95%的成功率也不表示十轮会话有95%的成功率；一次失败的状态还会影响后续请求，不能逐轮重置为正确草稿。

原协议让模型自由组合 op/target/mode/value；非法组合、错误包装、多报清理动作、少报选择动作都会造成失败。仅增加 Prompt 例子、取消安全校验、放宽金标或增加无界重试，均不能作为商用解法。

本轮验证的方案是：**类型化语义提案、可信编译与独立完整性检查、仅失败时一次有界重读、严格会话级晋级门禁**。这是一条待实验证明的工程路线，不保证当前模型已达到目标。

## 2. 实现范围

| 部件 | 责任 | 不能做什么 |
| --- | --- | --- |
| participant_typed_protocol.py | 为姓名替换、数量、方案选择、查询等定义封闭字段；机械转换为既有 OperationResult | 不生成缺失身份、证据或执行授权 |
| participant_semantic_retry.py | 可选第二次完整重读，反馈编译错误；两次都不落库 | 不自动换模型，不重试网络/鉴权故障，不部分执行第一稿 |
| participant_operations.py | 原文、否定、身份、数量关系、草稿范围、选择和创建校验 | 不把模型JSON有效当作用户授权 |
| participants.py / repository | 同一草稿、CAS、幂等、最终名单与创建门禁 | 不绕过未决要求，不进入通用意图掩盖建群异常 |
| participant_commercial_metrics.py | 从逐轮持久状态测评记录重新计算会话质量、稳定性、成本观测和样本界限 | 不把模拟器创建计为真实IM成功，不用重复样本抬高独立样本数 |

卡片、HTTP端点、participant-draft/2和数据库结构均不变。真人/Agent/混合群仍共享草稿和成员编辑器，不修改通用意图模块。

### 2.1 类型化协议

仅内部实验调用使用 `participant-typed-proposals/1`，顶层仍含 `route/draft/ask`，操作列表为 `actions`。例如：

```json
{"route":"related","draft":1,"ask":null,"actions":[
  {"kind":"select","index":2,"create":true,"evidence":"按方案2建群"}
]}
```

`select.create`为必填布尔，机械展开为选择加创建提案，随后各自校验。`replace_person`分别含old/new字符串；`preserve_people`不会退化为仅保留并删除其他成员。quantity区分目标、上限、增量、取消限制和保持；keep可保留当前明确数字作为待验证断言，不作为新目标。related不得携带ask，未决旧要求由宿主继续保存。

生成 schema 时内联有限的 action 定义：实测当前 DeepSeek strict tools 拒绝 anyOf 内只有 `$ref` 的分支，返回 HTTP 400 missing type。修正只影响实验schema，不修改共享LLM客户端。遵循[结构化输出的类型约束设计](https://developers.openai.com/api/docs/guides/structured-outputs)，但不同供应商的支持范围必须实测；JSON结构合法仍不保证语义正确。

### 2.2 有界重读

第一稿只读编译；仅 JSON/schema 失败或非空 related 提案被编译拒绝时，允许一次完整重读。输入仍是同一条原句、同一份实际草稿和名录快照，追加 `validation={rejection,previousProposal,constraint,stateChanged:false}`。错误说明是编译约束，不含测试金标。

真正 ambiguous/无动作不自动猜测；网络、HTTP、超时、输出截断不自动重试。第二稿仍不合格就澄清，保留原草稿。不会删除非法兄弟项执行合法前缀。成功理解但遗漏动作仍可能漏过重读，因此创建还需要独立的原句完整性校验。

默认每次256输出token、每次3秒，最多两次，最坏等待约6.5秒（含每次0.25秒异步超时宽限）；不是所有消息都增加一次LLM。低风险确定性快路和闲聊归属层保持原状。重读增加输入、输出和尾时延，必须和成功率一同测量。

### 2.3 本轮必须保留的默认路径安全修正

实测“直接用第四个方案建起来吧”被模型只翻译为control/create。编译器现在独立检查当前原句要求的方案编号；若未有对应已验证选择，整批拒绝为proposal，不能沿用之前选择。名称/用途中的“按方案4建群”是数据，不构成方案选择权限。

“成员先原封不动/一个都别删”保护现有真人，和明确新增可并存，和删除受保护成员冲突时澄清；“查询名单，先别邀请”不暂停会话，也不排除Agent。这些为源句可证的等价处理，保留非法批次原子拒绝。

v5全量实验进一步发现：模型可能彻底漏报保护，只留下删除。本轮v6因此将这些明确的整体真人保护从原句独立提取为**执行约束**，只收紧删除权限，绝不补生成动作；legacy和typed都适用。模型误将“别改配置”报为preserve时归为证据失败，而非身份不明，避免纯查询错误持久化为人选待办。该措施不能代替任意复杂自然语言的完整性证明，未识别的复杂约束仍是后续验收重点。

## 3. 配置与集成

新增仅服务端配置 `GM_PARTICIPANT_OPERATION_PROTOCOL`：

| 值 | 行为 | 默认/发布政策 |
| --- | --- | --- |
| legacy | 原紧凑协议，一次解析 | 默认；本轮不自动切换 |
| typed | 类型化提案，一次解析 | 仅隔离实验 |
| typed_repair | 类型化提案，失败可再读一次 | 仅隔离实验，未达标不得替换默认 |

值不受客户端请求控制；无效值失败关闭。沿用原模型配置，不修改.env、不重启服务。本轮新增诊断字段可选：`semanticCalls`、`semanticAttempts`、`repairEnabled`、`firstPassRawSchemaValid`。每次attempt保留原输出、schema状态、rejectionCode、时延和用量；含用户原文，宿主须按原有隐私规则限制留存和访问，不能将诊断字段作为执行命令。

对外仍发events并等待receipt，按最终 `groupDraft` 渲染。202不表示已建群；中间第一稿不发布成员变更。重读结束后仍由原宿主只应用一次，revision冲突或来源群重置必须拒绝。不要根据raw输出自行邀请人员。

## 4. 候选商用门槛（待产品方确认）

目前未收到客户签署的明确门槛，以下为新增**候选晋级**指标，不改旧评测阈值：

| 指标 | 候选阈值 |
| --- | --- |
| 每个完整数据集逐轮严格成功率 | ≥98% |
| 每个完整数据集整段会话成功率 | ≥95% |
| 每个数据集所有重复都成功的会话比例 | ≥95%，至少3次重复 |
| 意外创建、越权持久修改、额外修改 | 0次，缺少观测不能当0 |
| 首次原始schema有效率 | ≥99%，观测覆盖100% |
| 模拟器解析/状态回放P95 | ≤2500ms，不能冒充IM端到端时延 |
| 预算 | 每次输出≤256token，每轮最多2次，所有调用用量完整记录 |
| 样本量 | ≥100个不重复场景；重复稳定成功率Wilson95%下界≥95% |
| 防退化 | 冻结门禁严格干净，配对无pass→fail；不得由总分抵消 |

离线/筛选子集/缺重复/缺token/缺配对/重叠样本/未全量通过都会明确阻断。调用失败没有真实usage时记unknown，不能把供应商空白0占位当零费用。两次调用的总成本与首次格式质量分开，不用最后一次覆盖第一次。

同一scenario的多次运行不当成独立客户样本。当前曾称holdout的语料已经用于调优，属于暴露的开发集，不能继续充当盲测；这一点参考[评测设计指导](https://developers.openai.com/api/docs/guides/evaluation-best-practices#design-your-eval-process)。真实盲测应由未参与调优的业务同事编写与冻结，按业务/口语/连续操作/身份与权限风险分层采样。

## 5. 执行命令

```powershell
# 小解析器实验：临时SQLite、合成名录、真实LLM，推荐/创建仍为stub
python scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_core_v1.json --live --env-file .env --repeat 3 --concurrency 2 --parser-protocol typed_repair --output reports/typed-core-live.json
# 用同一模型、预算和数据跑legacy，逐轮配对；报告不覆盖旧证据
python scripts/compare_participant_evaluations.py --pair reports/legacy-core-live.json reports/typed-core-live.json --output reports/protocol-paired.json
# 商用候选门禁（预期在证据不足时非零退出；不会生成商用通过）
python scripts/evaluate_participant_commercial.py --reports reports/typed-core-live.json --paired reports/protocol-paired.json --frozen reports/group-formation-regression-gate.json --output reports/commercial-candidate.json
```

安全新增集为 `conversations_typed_protocol_safety_20260913_v1.json`：6段24轮，涵盖旧选择后指定不存在方案、模型漏选择、只读不邀请、保护加人/冲突、失败后改名。离线固定坏输出用于检验宿主保护，真实LLM测试不读取这些夹具作为答案。

## 6. 如何从候选走到商用

1. 在暴露开发集上定位根因并配对验证；每次只改变可追溯的一项协议/编译行为，保留回退开关。
2. 用未暴露业务盲集验证完整会话和零错误邀请，达标才考虑切换默认。模型/schema反复不遵约时，再单独批准模型对照或专项训练，不能直接靠加长输出/无限重试上线。
3. 补齐真实IM适配器：幂等执行ID、成员ACL再校验、部分成功、失败重试、未知结果对账、撤销与审计。当前统一participant创建仍为Mock，不能跳过这项。
4. 宿主BFF可信身份、逐租户授权、receipt/outbox/SSE鉴权和部署访问控制完成后，再做并发与故障验收。
5. 受控灰度时先影子解析、不邀请；随后只有当前卡片确认才执行。观测首个受理响应、异步卡片P95、整段完成率、每次成功建群成本及反馈；出现误邀/越权立即停用新路径。

本轮没有操作其他checkout/端口、没有部署/重启、没有真实通讯录或邀请写入。GitHub同步表示可审查的候选代码，不是上线批准。
