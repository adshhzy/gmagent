"""Opt-in, single-factor generation experiments; never inspect or repair output.

Each profile replaces one complete instruction clause. The wire protocol and
all unrelated clauses remain identical. These are not language-based routers.
"""

from copy import deepcopy

CONTROL_BASELINE = (
    "control:target/value=null,mode=start新草稿/create创建/cancel取消/pause暂停/resume恢复/defer暂不创建。仅暂缓=pause；选择/查询/修改但别创建=defer。无草稿先start。按现在的建=create，未决由宿主门禁阻断；选方案建群须select+create。"
)
MEMBERS_BASELINE = (
    "members只管真人：op固定members，target=human，value姓名/p引用数组。mode=add添加/remove删除/replace替换[旧,新]/keep仅留所列/preserve保留所列不删其他。别删A=preserve；A不用拉了=remove；A还是算进来且当前不在=add。preserve是mode不是op，禁止set/members。"
)
CONTROL_V1 = (
    "control的target/value=null。mode=start另起新草稿，draft=null，并列出本句全部用途/群名/成员/数量操作，不继承旧稿。"
    "resume继续所指旧稿的筹备，active/paused都可；create将所指方案正式提交建群，不是筹备或另建。"
    "接着弄刚才那个群→resume；另建个群讨论值班→start+set/purpose/讨论值班；按现在方案正式建群→create；选方案建群→select+create。"
    "cancel取消，pause暂停筹备，defer本批不创建：与选择/查询/修改搭配；恢复但不创建可resume+defer，其他多个control不可混用。"
    "仅暂缓用pause；无草稿只在确要新建时start，恢复不存在的草稿须ambiguous/draft；未决由宿主门禁阻断，不省略本句动作。"
)
MEMBERS_V1 = (
    "members只管真人：op固定members，target=human，value始终为姓名/p引用数组，单人也用数组。"
    "mode=add添加/remove删除/replace替换[退出者,加入者]。"
    "preserve保留所列人员，不删除其他人；keep仅留所列人员及发起人，会删除其他已选真人，两者不可混淆。"
    "不要剔除A/别删A→preserve[A]；只留A，其他人不要→keep[A]；A不用拉了→remove[A]；A还是算进来且当前不在→add[A]。"
    "保留草稿不是删减名单；名字/用途里的保留或删除也不是成员动作。preserve是mode不是op，禁止set/members。"
)
PROFILES = frozenset({"baseline", "control_v1", "members_v1", "decisions_v1"})


def requester_context(payload: dict, profile: str = "baseline") -> dict:
    """Select input-only requester experiments without mutating factual context."""
    if profile not in {"baseline", "requester_v1"}:
        raise ValueError("unsupported_participant_requester_context")
    projected = deepcopy(payload)
    if profile == "baseline":
        projected.pop("requesterRef", None)
    return projected


def generation_instructions(base: str, profile: str = "baseline") -> str:
    if profile not in PROFILES:
        raise ValueError("unsupported_participant_generation_profile")
    replacements = []
    if profile in {"control_v1", "decisions_v1"}:
        replacements.append((CONTROL_BASELINE, CONTROL_V1))
    if profile in {"members_v1", "decisions_v1"}:
        replacements.append((MEMBERS_BASELINE, MEMBERS_V1))
    for old, new in replacements:
        if base.count(old) != 1:
            raise ValueError("generation_profile_base_clause_changed")
        base = base.replace(old, new, 1)
    return base
