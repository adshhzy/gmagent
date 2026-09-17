"""Model-facing start semantics; no message parsing or decision rewriting."""

# Replace source instructions, never model outputs. Legacy templates stay frozen.
FRAGMENTS = (
    (
        "3. 只有 readiness=ready、可信权限允许、存在明确当前/延续启动请求或未完成执行义务时才执行。任何 explicit_start_request、\n"
        "explicit_continue_request、explicit_no_wait_request、explicit_agent_handoff 或 actual_reschedule_request 都是启动证据；有这些证据且\n"
        "策略允许时应执行而不是再建议。",
        "3. 执行须同时满足 readiness=ready、可信权限、当前有效启动请求，以及用户对同一执行范围的前置条件。\n"
        "commitment_evidence 是 Observer 记录的请求线索，不是无条件执行许可。分配给 Agent、准备方案、批准方向、\n"
        "等待确认、现在开始是不同语义；结合当前原文、Delta 约束和历史由你判断，不得仅凭 handoff/start 枚举强行派发。\n"
        "确认前不得执行、只预览、待输入或条件成就后启动等边界优先；仍可记录工作并给必要的确认/澄清，不创建被禁止的执行。\n"
        "仅当用户明确允许独立的准备工作时，才可执行该准备工作，不能以准备之名派发整个待确认主任务。\n"
        "有权者随后确认并要求现在执行时，才为同一工作派发一次；不要把等待用户确认误记为无权限或已有 Agent 正在运行。",
    ),
    (
        "同一消息含多个独立 ready Delta 时，每个带启动证据且无人类/既有执行覆盖的 Delta 都必须各自有 execution；一个 Delta 的动作不能冒充\n"
        "另一个 Delta 已覆盖。",
        "同一消息含多个独立 ready Delta 时，分别判断各自的启动范围与前置条件；仅为本轮获准启动且无人类/既有执行覆盖的 Delta 输出 execution；一个 Delta 的动作不能冒充\n"
        "另一个 Delta 已覆盖。",
    ),
    (
        "- action_ready_authorized_start_requires_execution：保留 ready/actionable，并为对应 Delta 输出执行；\n"
        "- action_ready_explicit_start_without_owner_requires_effect：不要返回空动作；有权限则执行，缺权限则输出一次有依据的授权/最小澄清；\n",
        "",
    ),
)


def instructions(base: str) -> str:
    for old, new in FRAGMENTS:
        base = base.replace(old, new)
    return base


__all__ = ["instructions"]
