# 三轮迭代交付记录（2026-09-14）

基线提交：480a4bc3。用户明确授权先修订“注入错误模型输出却要求后端纠正”的 pytest，再执行三轮代码迭代。不改通用意图、不切默认协议、不重启服务，不改冻结语言数据、基线或历史报告。

## 前置：测试契约修订（不是产品收益）

46 个测试函数逐项审查，原函数和理由保存在 20260914_three_rounds_test_contract_review.json；错误提案不执行替代动作，正确提案仍验证真实前轮、待办和 CAS。没有删除测试或 xfail。

全量结果：2697 passed / 46 failed / 3 skipped（原来 2579 / 164 / 3，总数 2746 不变）。118 个节点转绿来自用户授权的契约修订，不能计为模型或产品改善。

冻结门禁仍失败：core 86/99、boundaries 91/93、历史专项 28/28；既有两个能力场景仍未执行。没有扩大豁免。

重新实测同一 core 集：legacy 65/99，typed_repair 75/99，各 27 段/99 轮、单次重复、推荐桩/Mock 创建。legacy 有 7 次 timeout/4 次 provider_error，typed 有 6 次 timeout/4 次 provider_error；仅作为本次观测基线，不能直接与上次三重复测评作因果比较。P95 分别 3272/3273 ms（整轮观测含框架开销）。

原始证据：20260914_three_rounds_contract_full.xml、20260914_three_rounds_contract_gate.json、20260914_three_rounds_baseline_legacy.json、20260914_three_rounds_baseline_typed_repair.json。

## 代码迭代

各轮结果将在完成验证后追加；当前不宣称三轮完成或发布验收通过。
