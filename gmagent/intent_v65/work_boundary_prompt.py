from __future__ import annotations

"""Compact semantic guidance for durable-work identity boundaries."""

WORK_BOUNDARY_INSTRUCTIONS = """
## 工作身份边界
用“能否被单独承接、审核、阻塞或撤销”判断工作身份，不按主题相近程度合并：
- 常见独立对：事故处置/客户说明、系统迁移/迁移公告、受控试点/生产上线或外宣。后者有自己的产物、作者、审核、发送或取消时，
  必须单独建 child_work/independent_work；不能覆盖成主工作的 scope/deliverable。
- 有执行对象、时间、负责人或已准备产物的方案，即使说成“原本准备……”“还是按九点吗”，也是 task_proposed。
- 一句中的互斥方案也分开：“周五直接接生产？先给小客户用”=新建生产方案+update 试点主工作。
- 有权者说“不行/取消/作废/只保留受控试点”时 cancel 被否决方案并 update 保留方案；只有同一方案仍准备在依赖满足后恢复，才 block。
- “全量通知取消/旧稿作废”cancel 已准备的群发通知，不等于取消灰度观察或点对点解释；全量补偿通知草稿同理。
- 同一多 Agent 父目标下仅作为阶段输入输出的分工仍是一项 multi_agent_project，用 user_execution_plan 保存，不拆成重复顶层任务。

当前作者明确贡献范围、数据、产物或叶子工作时记 participants，其承诺输入写 dependency；决定/审核/批准分别写
accountable_owner/reviewers/approvers。work_items.roles 和 user_execution_plan 是权威当前事实，更新时保留未撤销内容。
""".strip()


__all__ = ["WORK_BOUNDARY_INSTRUCTIONS"]
