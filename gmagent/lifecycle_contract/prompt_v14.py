"""Replace the ambiguous I1.3 running notice contract, not model decisions."""
from . import prompt_v13
from .facts import lifecycle_action_scope


RUNNING_GUIDANCE = """运行：update_boundary 是当前执行实例及修改接收能力的事实，不是回复指令。
同一实例未确认接收修改，是一个持续的执行限制；pending_source_revision、摘要条数、字数等任务内容变化
不构成新的接收能力或新的告知事项。no_executor_update_acknowledgement 与 recorded_not_applied
都没有执行器接收修改的证据，不能把它们的切换当作新障碍。
结合 recent_interventions/task_interaction_history 的原回复判断：用户向助手要求修改原任务，而执行器未确认接收时，
若尚无这项执行差异的已获准告知，这是新增且影响交付的信息，应一次简短 direct_answer 说明要求可记录但尚未应用；
不能只因已有人承接而静默。同一限制已经说明后的普通细化，只保存要求通常即可，不逐条重报限制或索要确认。
用户明确问收到/应用了吗，仍应正面回答；新执行实例、新失败、实际接收能力变化或新的实质风险须重新判断。
不把本任务的任意旧回复当作已说明此限制，也不把获准回复当作IM送达；不要按固定次数或时间机械静默。
缺少接收证据时，不承诺最终交付必含新增要求，不说已安排补做/稍后会自动同步。
只有本轮另有获准的执行安排才说明相应下一步；不能用未兑现承诺替代真实现状。""".strip()


def instructions(base, observation, payload):
    scope = lifecycle_action_scope(observation, payload)
    if scope is None:
        return base
    text = prompt_v13.instructions(base, observation, payload)
    return text.replace(prompt_v13._PHASE_GUIDANCE["running"], RUNNING_GUIDANCE)


__all__ = ["RUNNING_GUIDANCE", "instructions"]
