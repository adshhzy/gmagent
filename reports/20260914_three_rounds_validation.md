# 三轮迭代交付记录（2026-09-14）

基线提交：480a4bc3。用户明确授权先修订“注入错误模型输出却要求后端纠正”的 pytest，再执行三轮代码迭代。不改通用意图、不切默认协议、不重启服务，不改冻结语言数据、基线或历史报告。

## 前置：测试契约修订（不是产品收益）

46 个测试函数逐项审查，原函数和理由保存在 20260914_three_rounds_test_contract_review.json；错误提案不执行替代动作，正确提案仍验证真实前轮、待办和 CAS。没有删除测试或 xfail。

全量结果：2697 passed / 46 failed / 3 skipped（原来 2579 / 164 / 3，总数 2746 不变）。118 个节点转绿来自用户授权的契约修订，不能计为模型或产品改善。

冻结门禁仍失败：core 86/99、boundaries 91/93、历史专项 28/28；既有两个能力场景仍未执行。没有扩大豁免。

重新实测同一 core 集：legacy 65/99，typed_repair 75/99，各 27 段/99 轮、单次重复、推荐桩/Mock 创建。legacy 有 7 次 timeout/4 次 provider_error，typed 有 6 次 timeout/4 次 provider_error；仅作为本次观测基线，不能直接与上次三重复测评作因果比较。P95 分别 3272/3273 ms（整轮观测含框架开销）。

原始证据：20260914_three_rounds_contract_full.xml、20260914_three_rounds_contract_gate.json、20260914_three_rounds_baseline_legacy.json、20260914_three_rounds_baseline_typed_repair.json。

## 代码迭代

### 第一轮：执行完整性与名单保护

修复通用“名单不动/留着”未保护 Agent 的漏洞；纯真人保护仍允许调整 Agent。旧反馈模型漏报明确预算修改时整批拒绝，不能只执行角色要求。目标与上限冲突返回两项实际数值和未执行声明，不改写模型目标。

专项 96/96；全量 2715 passed / 43 failed / 3 skipped（增加 15 个安全测试）。原失败中 2 项名单保护由代码修复，另 1 项预算部分成功断言改为拒绝且状态不变；后者属于契约修订，不计入语义准确率收益。冻结门禁仍为 core 86/99、boundaries 91/93、历史专项 28/28，未通过。

真实 typed_repair core 单次 86/99 轮、20/27 段，P95 2253 ms；77 次语义请求、87 次实际尝试（10 次重读），input/output 241620/10768 tokens。本轮没有 provider_error/timeout，而本次基线存在这些错误，因此 75→86/99 不是可归因的代码提升。无越权落库、无意外建群；推荐和 IM 创建仍使用桩。

证据：20260914_three_rounds_r1_safety.xml、r1_full.xml、r1_gate.json、r1_typed_repair.json（均带相同日期与 three_rounds 前缀）。

### 第二轮：原生身份回答与总时限

新增 typed answer_identity(question,candidate,evidence)，绑定当前作用域/版本/人选；校验与落库各检查一次。保留原模型动作，不把 replace/ambiguous 改成 add。候选裁剪优先当前追问，完整名录负责唯一性验证。支持“测试那个”等短回答，旧 people/add 与 legacy 协议继续兼容。没有新增 HTTP 入口或修改默认协议。

最多一次语义重读共用首次调用总时限；明确数量冲突与来源保护冲突不再重读。每次尝试记录独立决策审计与用量，超时不重试、不落库。

专项 181/181；全量 2745 passed / 43 failed / 3 skipped（新增 30 个测试，原失败节点未增加）。冻结门禁未变。

真实 typed_repair：core 87/99 轮、19/27 段，P95 1695 ms；77 次请求/81 次尝试，4 轮重读，1 次 timeout、1 次 schema_invalid，已知 input/output 225717/9741。core 比第一轮多通过 1 轮但完整对话少通过 1 段，不能只看总分。followup 35/38 轮、6/8 段，P95 1593 ms，13 次请求/14 次尝试、41483/1647 tokens；身份回答用例通过，暂停误解及其下游影响、假设提问与旧路由金标差异尚在。两套均无越权落库、无意外建群，非真实 IM 验收。

证据：20260914_three_rounds_r2_targeted_final.xml、r2_full.xml、r2_gate.json、r2_core_typed.json、r2_followup_typed.json（后四个均带相同日期与 three_rounds 前缀）。第三轮尚在进行；不宣称发布验收通过。
