"""Shared quantity relations. Language evidence is not an executable plan.

The model, compiler and follow-up recovery use the same mode/number contract.
Only the compiler supplies trusted identities, arithmetic bases and persistence.
"""
from dataclasses import dataclass
import re

NUMBER = r"[0-9零〇一二两三四五六七八九十百千]+"
CAP = r"上限|最多|至多|顶多|(?:不|别|不要|不能|不得|不可)超过|(?:不|不要|不得)多于|不超|封顶|以内|≤|<="
FIELDS = {"agent": ("target_agents", "max_agents"), "human": ("target_humans", "max_humans"),
          "total": ("target_total_members", "max_total_members")}


@dataclass(frozen=True)
class QuantityRelation:
    ceiling: bool
    absolute: bool
    assignment: bool
    increase: bool
    decrease: bool
    blocked: bool

    def accepts(self, mode, value):
        if self.blocked:
            return False
        if mode == "max":
            return value >= 0 and self.ceiling
        if mode == "exact":
            return value >= 0 and not self.ceiling and (self.absolute or self.assignment)
        if mode == "delta":
            return (not self.ceiling and not self.absolute and value != 0
                    and self.increase != self.decrease
                    and ((value > 0 and self.increase) or (value < 0 and self.decrease)))
        return False


def relation(text):
    relative = bool(re.search(r"再(?:拉|配|用|放)|额外|另外|增加|减少|多加|少用|多放|少放|多配|少配", text))
    assignment = bool(re.search(rf"(?:恰好|正好|固定|必须|需要|要|配齐|凑齐|总共|一共)|"
        rf"(?:配|用|放|拉|安排|保留|保持|维持|就|还是|推荐|找)\s*{NUMBER}|"
        rf"(?:每套|各套|每个方案)(?:配|用|安排)?\s*{NUMBER}(?:个|位|名)?(?:agent|智能体|机器人|助手)|"
        rf"{NUMBER}(?:个|位|名)?(?:合适的?)?(?:agent|智能体|机器人|助手)的?方案", text, re.I))
    return QuantityRelation(bool(re.search(CAP, text)),
        bool(re.search(rf"(?:到|至|为|成)\s*{NUMBER}", text)), assignment and not relative,
        bool(re.search(r"增|加|多|补|添|再拉|再配|再用|再放", text)),
        bool(re.search(r"减|少|降|去掉|移除", text)),
        bool(re.search(r"(?:别|不要|不用|不必).{0,3}(?:增|加|减|少|降|改|调整|配|用|放|拉|保留|推荐|找)", text)))


def literal_agent_count_operation(text, integer):
    """Whole-source proof for one reversible quantity request, never a router.

    Deliberately excludes implicit subjects, quoted/reported speech, questions,
    extra responsibilities, compound tails and creation. Shared relation rules
    still decide exact/delta/max; the compiler supplies the trusted count base.
    """
    source = text.strip()
    entity = r"(?:Agent|智能体|机器人|助手)"
    action = r"(?:再)?(?:增加|减少|加入|加|拉|配|用|安排|推荐|找)|总共(?:要)?|一共(?:要)?"
    number = rf"(?P<number>{NUMBER})\s*(?:个|位|名)?"
    prefix, suffix = r"(?:请|帮我|麻烦)?\s*", r"(?:吧|就行|即可)?[。！! ]*"
    patterns = [
        rf"{prefix}(?:{action})\s*{number}(?:合适的?)?{entity}{suffix}",
        rf"{prefix}{entity}(?:的)?(?:数量|数目)?(?:就|先)?(?:{action}|最多|上限(?:调整为|改为|为)?)\s*{number}{suffix}",
    ]
    match = next((m for pattern in patterns if (m := re.fullmatch(pattern, source, re.I))), None)
    if not match:
        return None
    value = integer(match["number"])
    if value is None or not 1 <= value <= 8:
        return None
    meaning = relation(source)
    value = -value if meaning.decrease else value
    modes = [mode for mode in ("max", "exact", "delta") if meaning.accepts(mode, value)]
    if len(modes) != 1:
        return None
    return {"op": "count", "target": "agent", "mode": modes[0], "value": value, "evidence": source}


def current_quantity_questions(draft, target=None):
    if not draft:
        return []
    targets = [target] if target else FIELDS
    accepted = {field for kind in targets for field in (*FIELDS[kind], kind + "_count")}
    return [q for q in draft.pending_questions if q.get("field") in accepted
            and q.get("revision", draft.revision) == draft.revision]


def status_query(text):
    """Whole present-state question; no unmatched edit tail may be discarded."""
    return bool(re.fullmatch(r"(?:目前|现在|当前)(?:(?:Agent|agent|真人|总成员)(?:的)?)?"
        r"(?:目标|上限|最多)(?:是)?(?:几名|几个|几位|多少)(?:[、，,](?:目标|上限|最多)(?:是)?(?:几名|几个|几位|多少))*"
        r"(?:[，,](?:请|给我)?(?:说清楚|说明|解释)(?:一下|就行)?)?[?？。！! ]*", text.strip()))


def normalize_assignment(op, context, draft):
    """Narrow equivalent repair: an explicit assignment mislabelled delta.

    No conversion of maxima, relative instructions or zero/base guesses. The
    compiler revalidates full clauses, number and subject after normalization.
    """
    if op.op != "count" or op.mode != "delta" or type(op.value) is not int or op.value <= 0:
        return op
    text = op.evidence
    if (text not in context.text or re.search(r"[，,；;。！？!?\n]", text)
            or re.search(r"再|加|增|补|添|额外|另外|多|少|减|降|不|别|勿", text)):
        return op
    if relation(text).accepts("exact", op.value):
        return op.model_copy(update={"mode": "exact"})
    return op


def preserved_limit(op, draft, integer):
    """An explicit reaffirmed ceiling protects the ceiling, not actual count."""
    if not draft or op.op != "count" or op.mode != "max" or op.target not in FIELDS:
        return None
    if not re.search(r"照旧|不变|不动|还是|仍然|保持|维持", op.evidence):
        return None
    field = FIELDS[op.target][1]
    value = integer(op.value)
    if value is None or value != getattr(draft, field):
        return None
    if not any(integer(m[0]) == value for m in re.finditer(NUMBER, op.evidence)):
        return None
    return field, value


def repair_slot(text, integer):
    """A whole explicit but relation-ambiguous request, not historical authority."""
    match = re.fullmatch(rf"(?:请|帮我|给我)?(?:来|弄)(?:上)?({NUMBER})(?:个|位|名)?"
        r"(?:合适的)?(?:Agent|agent|智能体|机器人)(?:吧|就行)?[。！! ]*", text.strip())
    if not match:
        return None
    value = integer(match[1])
    if value is None or not 1 <= value <= 8:
        return None
    return {"field": "agent_count", "missing": "relation", "value": value}


def quantity_questions(draft):
    from .participant_operations import _base_count, _integer
    # Derive base questions from existing durable requirements and real state;
    # do not migrate old records or turn a classifier's count_base guess into a
    # permanent exact-only blocker (pure-human zero remains a known base).
    def missing_base(item):
        operation = literal_agent_count_operation(str(item.get("text", "")), _integer)
        return (item.get("reason") == "count_base" and draft.agent_policy == "requested"
                and _base_count(draft, "agent", {}) is None
                and operation is not None and operation["mode"] == "delta")
    slots = [p for p in draft.pending_requirements
             if p.get("repair", {}).get("missing") == "relation" or missing_base(p)]
    counts = [p for p in draft.pending_requirements if p.get("reason") in {"count", "count_base"}]
    if len(slots) != 1 or len(counts) != 1:
        return []
    item = slots[0]
    base_question = missing_base(item)
    if (not base_question and item.get("repair", {}).get("field") != "agent_count") or not item.get("id"):
        return []
    if base_question:
        prompt = "当前还没有确定Agent目标数量，不能按上限累加；你希望总共几个Agent？请回复“总共N个Agent”，尚未修改或建群。"
    else:
        value = item["repair"]["value"]
        prompt = f"你需要总共{value}个Agent，还是再增加{value}个？请明确回复总数或增量；尚未修改或建群。"
    return [{"id": f"{draft.id}:{draft.revision}:agent_count", "field": "agent_count",
        "revision": draft.revision, "requirementId": item["id"],
        "prompt": prompt}]


def answer_operation(context, draft, integer):
    """Only a current unique slot plus an explicit current number can fast-answer."""
    if not draft:
        return None
    questions = quantity_questions(draft)
    if not questions or not any(q.get("id") == questions[0]["id"]
        and q.get("requirementId") == questions[0]["requirementId"]
        and q.get("revision") == draft.revision for q in draft.pending_questions):
        return None
    match = re.fullmatch(rf"(?:就是|我是说)?(总共|一共|再增加|再加)({NUMBER})(?:个|位|名)?"
                         r"(?:Agent|agent|机器人|智能体)?(?:吧|就行)?[。！! ]*", context.text.strip())
    if not match:
        return None
    item = next(p for p in draft.pending_requirements if p.get("id") == questions[0]["requirementId"])
    if item.get("repair", {}).get("missing") != "relation" and match[1] not in {"总共", "一共"}:
        return None
    return {"op": "count", "target": "agent", "mode": "exact" if match[1] in {"总共", "一共"} else "delta",
            "value": integer(match[2]), "evidence": context.text.strip()}
