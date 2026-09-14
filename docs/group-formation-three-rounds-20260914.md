# 三轮迭代：决策保真、身份回答与接入错误

2026-09-14。本增量优先于各阶段历史恢复说明；仍是开发候选。结果见[三轮验证记录](../reports/20260914_three_rounds_validation.md)，不能把测试契约调整算成准确率提升。

## 1. 不改变的边界

- 通用意图识别、HTTP 路径、客户端建群卡片协议、数据库结构不变。
- 默认解析协议仍是 legacy。typed/typed_repair 是显式配置的实验协议，没有自动切换。
- 原模型的 route、动作、对象、数字不可由后处理替换。可以拒绝、安全检查、执行模型声明的算术和引用映射、识别已满足的无副作用操作。
- 原始提案和有效操作分开审计。错误兄弟动作不能删掉后提交“部分成功”。
- 草稿切换、候选目录、发起人、权限、revision 和幂等依旧由宿主维护。

## 2. 执行完整性

“名单不动/名单留着”无明确范围时保护真人和 Agent。明确“真人名单不动”只保护真人，允许本轮独立修改 Agent；否定、假设、转述或引用不能变成保护命令。

旧反馈接口遇到“预算减半并安排独立复核”，模型只提复核、遗漏预算时整体拒绝，不提交半个结果。模型明确给出 scale/factor/basis 时才执行对应预算算术。

目标和上限不同。目标高于上限时明确展示两个值、说明未执行，请用户调整目标/上限或明确撤回目标。不因上限下降自动撤销目标，不因目标增加自动抬上限。新草稿 maxAgentsSource=default 的有效硬顶仍为 8；兼容 maxAgents=3 只是默认推荐大小。

明确 clear_target 是数量操作，复用已有用途与能力解释，不再无故重调一次推荐解释 LLM。缓存仍按既有目录/安全上下文校验。

## 3. 原生身份回答（内部 typed 协议）

当前活动草稿的身份问题在模型输入中新增可选 identityQuestions：

```json
{"id":"iq_<scope-revision-reference-hash>","reference":"季晨","candidateCount":2,
 "choices":[{"ref":"p4","name":"季晨-测试","roles":["测试"]},
            {"ref":"p5","name":"季晨-设计","roles":["设计"]}]}
```

模型对“测试那个”的合法输出示例：

```json
{"route":"related","draft":1,"ask":null,"actions":[
  {"kind":"answer_identity","question":"iq_<actual-id>","candidate":"p4","evidence":"测试那个"}
]}
```

示例中的 ID 必须取自当轮实际输入，不能照抄。ID 绑定租户、平台、来源群、发起人、草稿和 revision；p 引用仅本次请求有效，不是持久身份。缺失或裁剪不能当作不存在其他候选的证据。

内部机械翻译为 op=answer_identity,target=human,mode=null,value=[question,candidate]。原 kind/问题/候选/evidence 均留在审计中，不转换错误 replace，也不把 ambiguous 改成 related。

编译只读验证问题仍有效、所选候选属于当前完整名录、原文确实支持该对象；保存事务再校验一次。过期、暂停、跨群/发起人、错误问题、角色不唯一、目录变动、非法兄弟操作均不可落库。多个未决同名人同时存在时，裸“测试那个”仍不足以指明问题；需说“季晨要测试的”。解决一人不能抹掉另一人待办，更不能兑现历史受阻的创建命令。

客户端不调用这个内部模型操作。仍发送自然语言事件或现有卡片操作，收到最新 revision 后整体刷新草稿。不要在客户端缓存 question/p 引用并自动重试。

## 4. 暂缓与语义重读

- 仅暂缓/还需自己核对：pause。
- 同时选择/修改/查询，但本轮不创建：defer + 对应操作。
- 仅保护原名单不算修改；“我还要核对”不是要求系统查名单。
- typed schema 拒绝单独 defer，不把它改成 pause；可由 LLM 在同一总时限内重读一次。

typed_repair 两次尝试共用 GM_PARTICIPANT_CONTINUATION_TIMEOUT_SECONDS 的总预算，每次最多 256 output tokens（现有输出配置不变）。因此两次调用仍可能总输出至 512 tokens；不是每轮合计 256。二次调用仅在余量内进行，不增加总时限、不扩大输出预算。

已证明的数量状态冲突和字段保护冲突直接澄清，不付费重读。超时、HTTP/认证错误、输出截断不重试。JSON/schema 或操作验证拒绝最多重读一次，原草稿不变，第二提案仍受同样校验。首轮合法 unrelated/ambiguous 不因追求命中率而强迫重读。

## 5. Python 接口的准备错误

GroupFormationService.recommend_async、prepare_session_async 及其调用链中，已识别的解释超时/供应商失败/无效模型提案抛出 FormationPreparationError（ValueError 子类）。既有未触发返回路径不变；未知编程错误不伪装成业务结果。

```python
from gmagent.group_formation.preparation_errors import FormationPreparationError

try:
    response = await service.recommend_async(request)
except FormationPreparationError as error:
    detail = error.public_detail()
    # 宿主按 detail 返回失败/待重试状态；不要伪造推荐或普通闲聊承诺。
```

public_detail 示例：

```json
{"code":"formation_preparation_failed","reason":"semantic_timeout",
 "retryable":true,"stateChanged":false}
```

reason 为固定代码：semantic_timeout、semantic_provider_error、invalid_model_proposal，或已知 unknown_model_reference / llm_initial_decision_not_start / llm_constraint_conflicts_with_explicit_source / llm_lower_bound_not_authorized / llm_quantity_conflict / protocol_unknown_business_id。

超时、供应商 429/5xx 标记 retryable=true；认证失败、非法提案为 false。retryable 是提示，不授权后台无限重试或复用旧 revision。stateChanged=false 指该准备操作没有提交新建群方案，不承诺宿主自己写的受理任务/消息记录没有变化。

这是 **Python 错误契约，不是新增 HTTP 返回封装**。主干适配层可映射为 503（暂时不可用）或 422（提案拒绝），保留 draft/revision 并提示重试/补充；如既有 HTTP 包装只捕获 ValueError，需按子类细分。异步受理后的后台失败也需回填失败状态，不保留永远“生成中”。不要把异常 cause/供应商原文/完整名录直接返回给用户或写公开报告。

## 6. 测试与评测口径

错误模型输出的 pytest 改为验证拒绝、不执行替代动作；正确提案用例验证真实状态、后续待办、事务与重试。不删除测试、不加 xfail、不改冻结数据集。审查清单保留原函数、原因和基线提交。

连续评测新增 executionValidation：首轮执行校验接受/拒绝、末轮校验接受、重读恢复为可执行的次数。它不是语义正确率，仍要看 operation/state/route 和整段通过率。legacy 未观测到逐次审计时记 unknown，不能报零失败。

tokenUsage 保留历史 unknownTurns，但新增 notCalledTurns 与 unknownCalledTurns，区分没调用模型和调用后用量未知。不能把 unknown 当零成本。真实测评仍记录提供方故障、上游失败污染和逐轮退化；测试桩/Mock IM 不构成商用验收。

完整命令与逐轮证据见验证记录。冻结门禁未通过时禁止宣称上线达标；GitHub 同步不代表默认配置变更或运行服务已加载。
