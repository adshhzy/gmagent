"""Expose input ambiguity before model selection, never guess or merge identities."""
from collections import Counter

INSTRUCTIONS = """## 本次独立文本入口的可用性
independent_entry_availability只描述本入口的可信输入条件，不是群聊语义。
目录有重复身份ID时，本入口不具备独立派发资格，new_one_shot分支不可用。
按Schema逐条完整输出handoff，将原始消息交给原语义观察器和动作仲裁器继续处理。
不得合并同名成员、猜测真人与Agent身份、借用角色授予权限或丢弃消息。
handoff不是静默，不表示旧链已经执行、问题已解决或目录身份已确认。"""


def ambiguous_ids(directory):
    counts = Counter(item['id'] for item in directory if item.get('id'))
    return sorted(identity for identity, count in counts.items() if count > 1)


def attach_unavailability(payload, identities):
    # The caller owns its private copy. Keep every original directory row intact.
    payload['independent_entry_availability'] = {
        'new_text_dispatch_available': False,
        'reason': 'ambiguous_directory_identity',
        'ambiguous_member_refs': identities,
        'directory_modified': False,
    }
