"""Name values are data, never participant operations or routing addresses."""
from __future__ import annotations

from dataclasses import dataclass
import re

MAX_NAME_LENGTH = 40
_LABEL = re.compile(r"(?:群名(?!单)|群的名字|名字)(?:\s*(?:也|先|就|还是))*\s*(?:(?:不要|别)?(?:叫(?:做)?|改为|改成|换成|为|是)|[：:])|(?:这个群|该群|群)(?:就|还是)?叫(?:做)?|(?:命名为|改名为|改名叫)")
_CALLED = re.compile(r"(?:建|创建|组建|新建)(?:一个|个)?(?:叫(?:做)?|名为)")
_QUOTES = {'“': '”', '「': '」', '『': '』', '‘': '’', '"': '"', "'": "'", '《': '》'}
_SEP = re.compile(r"[，,。；;！!？?\r\n]")
_BLOCK = re.compile(r"(?:他|她|有人|客户|老板)说|转述|听说|假如|假设|要是|例如|比如|如果(?!方便|可以|有空)|不要|不用|无需|不必|先不|暂不|别|保持.*不变|不改|不动")


@dataclass(frozen=True)
class NameValue:
    value: str
    start: int
    end: int
    command_start: int
    command_end: int
    prefix: str
    quoted: bool = False
    called: bool = False


@dataclass(frozen=True)
class NameExtraction:
    values: tuple[NameValue, ...] = ()

    @property
    def value(self):
        return self.values[-1].value if self.values else None

    @property
    def explicit(self):
        return bool(self.values)

    @property
    def spans(self):
        return tuple((v.start, v.end) for v in self.values)

    @property
    def error(self):
        if any(not v.value or len(v.value) > MAX_NAME_LENGTH for v in self.values):
            return "name_length"
        return "multiple_names" if len(self.values) > 1 else None


def extract_name(text: str, fresh: bool = False) -> NameExtraction:
    """Extract explicit full values without truncating; unquoted separators end values.

    Offsets include surrounding quotes, so masking also removes quotation marks
    that would otherwise make a legitimate rename look like a reported command.
    Implicit '建个Agent群' is deliberately NOT masked: it requests an Agent group.
    """
    values = []
    matches = sorted([(m, False) for m in _LABEL.finditer(text)] +
                     [(m, True) for m in _CALLED.finditer(text)], key=lambda p: p[0].start())
    for match, called in matches:
        if any(match.start() < v.end for v in values):
            continue
        start = match.end()
        while start < len(text) and text[start].isspace() and text[start] not in "\r\n":
            start += 1
        quoted = start < len(text) and text[start] in _QUOTES
        if quoted:
            close = text.find(_QUOTES[text[start]], start + 1)
            if close < 0:
                # An unterminated quote is invalid, not permission to execute
                # anything inside the attempted name.
                end, value = len(text), ""
            else:
                end, value = close + 1, text[start + 1:close].strip()
        else:
            separator = _SEP.search(text, start)
            end = separator.start() if separator else len(text)
            if called:
                suffix = re.search(r"的群", text[start:end])
                if not suffix:
                    continue
                end = start + suffix.start()
            raw = text[start:end]
            # Unambiguous conjunctions introduce another operation. Otherwise
            # action-looking text is a literal name, including '移除张三'.
            next_command = re.search(r"\s*(?:然后|并且|并|顺便)(?=把|拉|邀请|加入|移除|群名|用途)", raw)
            if next_command:
                end = start + next_command.start()
                raw = text[start:end]
            value = raw.strip()
            value = re.sub(r"(?:就行|即可|就好)$", "", value).strip()
            value = re.sub(r"(?<=[群组队营室会])(?:吧|呀|呗)$", "", value).strip()
        values.append(NameValue(value, start, end, match.start(), end,
                                text[match.start():start].rstrip(), quoted, called))
    return NameExtraction(tuple(values))


def mask_name_values(text: str) -> str:
    chars = list(text)
    for start, end in extract_name(text).spans:
        chars[start:end] = " " * (end - start)
    return "".join(chars)


def name_command_blocked(text: str) -> bool:
    masked = mask_name_values(text)
    # Modality is checked outside literal name values, on each naming clause.
    clauses = re.split(r"[，,。；;！!？?\r\n]", masked)
    return any(_BLOCK.search(c) for c in clauses if _LABEL.search(c) or _CALLED.search(c))


def name_suggestion_requested(text: str) -> bool:
    if extract_name(text).explicit:
        return False
    if re.search(r"(?:给|为)(?!我|这个群|该群|群|它|这)[^，,]{1,20}(?:起|取|想|换)", text):
        return False  # Naming another object is not a group rename.
    return bool(re.search(r"(?:帮我|给我|请|麻烦|重新|换个|再|想|起|取|推荐).{0,35}(?:起|取|想|推荐|换).{0,12}(?:群名|名字)|"
                          r"(?:起|取|推荐|换)(?:一?个|几个|个)?(?:更.{0,8})?(?:群名|名字)", text)
                and not _BLOCK.search(text)
                and not re.search(r"怎么|如何|为什么|为何|是否已|有没有", text))


def suggested_name(purpose: str) -> str | None:
    """Bounded local fallback; no invented people, identifiers, or new LLM hop."""
    topic = purpose.strip()
    topic = re.sub(r"^(?:(?:帮我|帮忙|请|麻烦|我想|我要|给我)\s*)*(?:建|创建|组建)(?:一个|个)?群\s*(?:去|来|用于|用来|为了)?", "", topic)
    topic = re.sub(r"^(?:(?:主要|一起)?(?:用于|用来|为了))?(?:讨论|研讨|研究|聊聊|聊)(?:一下|下)?", "", topic).strip()
    topic = re.sub(r"(?:的事情|这件事|的事)[。！! ]*$", "", topic).strip()
    topic = re.split(r"[，,。；;\r\n]", topic)[0].strip()
    if not topic or re.fullmatch(r"(?:帮我|请|另外)?(?:建|拉|创建)(?:一个|个)?群", topic):
        return None
    suffix = "" if topic.endswith(("群", "组", "室", "队")) else "群"
    return topic[:MAX_NAME_LENGTH - len(suffix)] + suffix


def purpose_without_name(text: str) -> str:
    """Remove explicit naming clauses from an otherwise empty initial request."""
    info = extract_name(text)
    result = text
    for value in reversed(info.values):
        replacement = "建一个" if value.called else ""
        result = result[:value.command_start] + replacement + result[value.command_end:]
    result = re.sub(r"建一个的群", "建一个群", result)
    return result.strip(" ，,。；;！!\r\n")


def field_value_authorized(text: str, evidence: str, target: str, value: str) -> bool:
    """Bind each field to its own current clause and complete explicit value."""
    if not evidence or evidence not in text or not value.strip():
        return False
    info = extract_name(text)
    if target == "name":
        if info.error == "name_length" or name_command_blocked(text):
            return False
        if len(value) > MAX_NAME_LENGTH:
            return False
        return any(item.value == value and item.prefix.strip() in evidence
                   and value in evidence for item in info.values)
    if target != "purpose":
        return False
    semantic = mask_name_values(text)
    evidence_start = text.find(evidence)
    protected_evidence = semantic[evidence_start:evidence_start + len(evidence)]
    if value not in protected_evidence:
        return False
    clauses = re.split(r"[，,。；;！!？?\r\n]", semantic)
    if any(re.search(r"用途|目的", c) and _BLOCK.search(c.replace(value, "[value]")) for c in clauses):
        return False
    for clause in clauses:
        if value not in clause or not (clause.strip() in protected_evidence or protected_evidence in clause):
            continue
        prefix = clause.split(value, 1)[0]
        if _BLOCK.search(prefix):
            continue
        labelled = re.search(r"(?:群用途|用途|建群目的|目的|这个群(?:主要)?用于)(?:也|先|就|主要)?(?:改为|改成|换成|还是|仍是|是|为|[：:])?\s*(.+)", clause)
        if labelled:
            full = labelled[1].strip().strip('“”「」‘’"\'')
            full = re.sub(r"(?:吧|就行|即可)$", "", full).strip()
            return value == full
        # A stated purpose can also be an answer to a purpose question. Strip
        # only the linguistic frame, not part of the user's business objective.
        answer = re.fullmatch(r"\s*(?:我们|这个群)?(?:主要|就是)?(?:聊|做)(.+?)(?:的)?\s*", clause)
        if answer and value == answer[1].strip():
            return True
        if re.match(r"\s*(?:讨论|研讨|研究|分析|复盘|协调|跟进|解决|聊)", clause):
            return value == clause.strip()
        initial = re.search(r"(?:建|拉|组建|创建).{0,25}?群\s*(?:去|来|用于|用来|为了)?\s*(.+)", clause)
        if initial and value == initial[1].strip():
            return True
    return False
