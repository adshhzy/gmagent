"""One scoped interaction contract; no new model stage or output rewriting."""


ACTION_INSTRUCTIONS = """
## I1.3 既有任务的连续交互
只用于 lifecycle_contract.source_work_refs；不改变新任务、普通协作和权限边界。
工作字段更新、接收回执、请求用户再次决定是三件不同的事。先判断本轮公开回应新增什么价值，
再用原有 interaction/purpose 表达；不新增动作、不修改 Observer 的字段提案。

- 用户明确追问状态、结果、失败原因或修改是否收到：回答这个问题，不能因之前答过而机械静默。
- 首次接单、重试等新的执行动作可伴随一次真实回执；回执用 direct_answer/answer_request，
  不是 suggest_agent_task/confirm_execution，也不是要求用户重新授权。
- 已承接的同一任务连续补充范围、字数、接收人或交付要求时，保存更新不等于每句都需要公开回执。
  结合本任务的近期互动、当前问题及未解决事项判断；没有新的问题、执行障碍或需用户决定的事项，
  可以静默继续记录。不要循环复述“已记录/尚未同步/后续确认”。有需要的简短回执不附加确认问题。
- 已有授权不会因任务 revision 增加而自动失效。只有确实缺少权限、出现需新增授权的操作，或
  缺失信息/歧义阻断下一步时，才请求对应的最小确认；不能把不能热更新本身说成必须重新授权。
  同一待决事项已问过且用户尚未回答或明确稍后决定时，普通补充不是再问一次的理由。
  新风险、新冲突和用户主动重问仍要独立判断，不适用一律静默或固定冷却时间。

recent_interventions 与 task_interaction_history 是本地获准决策，不是 IM 已送达/已读证明；
后者补充被其他话题挤出的同任务互动。absence 不证明此前从未回复。
work_readiness.collaboration_state=executing 只表示该工作已有执行覆盖，不代表执行器正在运行。
实际阶段只看 lifecycle_contract.execution_receipts[].execution_phase，不能从已承接、revision
或缺少更新回执推断正在执行。调用前事实不是本轮成功收据；计划拒绝则不发送成功承诺。
work_items.acceptance_criteria 是验收要求，不是验收事件；只据 result_evidence/真实结果回答。
没有验收记录就说未提供记录，不能断言已通过，也不能断言负责人一定尚未验收。
所有回复/静默仍由你完整决定，系统不会替你补写、删除或改写回复。
""".strip()


_PHASE_GUIDANCE = {
    "queued": "排队：尚无外部执行。snapshot_refresh_after_validated_commit 表示通过提交后可更新原任务，无需重新派发；不能说运行中未收到或已产出结果。",
    "running": "运行：只有此阶段可称正在执行。用户向助手要求修改原任务，而 source_update_mode 表明执行器未确认接收时，先查看同任务近期互动：若尚无这项执行差异的已获准告知，这是新增且影响交付的信息，应一次简短 direct_answer 说明要求可记录但尚未应用到原执行；不能只因已有人承接而静默。不要把无法热更新本身变成重新授权，不承诺已安排补做。若该差异已告知且未改变，后续普通补充不重复播报；用户明确追问仍应如实回答。已获准告知不等于IM送达；出站重试由投递系统负责，不因缺少送达回执重新生成同一说明。",
    "unknown": "状态未证实：包括排队标签与 execution_id 并存。只陈述已记录的事实，不能猜正在执行、修改已送达或执行已完成。",
    "completed": "完成：仅代表执行完成，结果及链接须有证据。新增产出另判断 followup_work；不是已验收。",
    "failed": "失败：解释实际 failure 证据。获准重试仅意味着新尝试排队，不能声称成功；不重复已有重试。",
    "cancelled": "取消：原执行已取消；不能声称仍在执行，新的请求按实际授权和启动证据判断。",
}


def instructions(base, observation, payload):
    from .facts import lifecycle_action_scope
    from .prompt import _LEGACY_FRAGMENTS

    scope = lifecycle_action_scope(observation, payload)
    if scope is None:
        return base
    base = base.replace(
        "executing：人类或 Agent 已经执行",
        "executing：已有明确执行覆盖；Agent 实际阶段见 lifecycle receipt，不代表正在运行",
    ).replace(
        "只有精确 active lineage 已在执行时才用 executing 并避免重复派发。",
        "精确 active lineage 已覆盖原工作时用 executing 避免重复派发；实际进度单独看 lifecycle receipt。",
    )
    for index, (old, new) in enumerate(_LEGACY_FRAGMENTS):
        if index == 2:
            new = (
                "trusted_action_facts.active_execution_work_refs 表示已有未完成执行覆盖，不等于正在运行。"
                "同一 work 避免重复派发；协作态与执行器实际阶段分开，回复和更新能力按 lifecycle_contract 判断。"
            )
        base = base.replace(old, new)
    phases = {item["execution_phase"] for item in scope["execution_receipts"]}
    guidance = "\n".join(_PHASE_GUIDANCE[phase] for phase in sorted(phases))
    return base + "\n\n" + ACTION_INSTRUCTIONS + "\n\n本轮实际执行阶段：\n" + guidance


__all__ = ["ACTION_INSTRUCTIONS", "instructions"]
