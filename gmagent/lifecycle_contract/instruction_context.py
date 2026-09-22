"""Complete-text instruction protocol for newly created, explicitly marked work."""
CONTRACT = 'complete_text_instruction.v1'


def creation_metadata():
    from . import selected_version
    return {'text_instruction_contract': CONTRACT} if selected_version() == 'i17' else {}


def attach_work_contract(view, record):
    if record.get('text_instruction_contract') == CONTRACT:
        view['text_instruction_contract'] = CONTRACT
        view['current_instruction'] = record.get('objective')
    return view


def marked_ids(payload):
    items = [*(payload.get('work_items') or []), *(payload.get('active_work_index') or [])]
    return sorted({str(item['id']) for item in items
        if item.get('type') == 'task' and item.get('text_instruction_contract') == CONTRACT
        and item.get('id')})


INSTRUCTIONS = '''## 已登记的完整文本指令合同
仅对上下文中 text_instruction_contract=complete_text_instruction.v1 的 task 适用。
这些任务的 current_instruction 是唯一当前执行指令；旧请求和历史消息只是追溯证据，不是并行的当前命令。
当本句明确修改这类任务时，沿用原 task ID，在该 Delta 输出 current_instruction：完整的新指令，
保留用户未撤销的主题、数量、语言、风格及其他边界，只替换本轮明确改变的要求。
field_ops 必须为空：不再让同一个文本要求分散写入 title/objective/deliverable/scope/constraints。
协议将这一份原文无损投影为旧接口的 title/objective/deliverable 三个镜像；不是三次语义判断。
查询、确认收到、闲聊、不修改任务时 current_instruction=null；它不代表启动、重试、授权或已经通知执行器。
其他任务、新任务、身份不明确的任务继续原合同，不可借此选择或猜测被修改的任务。
例如当前“写四句晚风小诗，不押韵”，本轮改两句，则完整指令须仍包含晚风、不押韵，仅把四句改为两句。
'''.strip()


def instructions(base, payload):
    return base + '\n\n' + INSTRUCTIONS if marked_ids(payload) else base


def planning_view(task):
    if task.get('text_instruction_contract') != CONTRACT:
        return task
    value = task.get('objective')
    if not isinstance(value, str) or not value.strip() or any(
        task.get(k) != value for k in ('title', 'deliverable')
    ):
        raise ValueError('complete_instruction_mirrors_inconsistent')
    if any(task.get(k) for k in ('scope', 'inputs', 'execution_steps', 'user_execution_plan',
        'acceptance_criteria', 'constraints', 'dependencies', 'risks')):
        raise ValueError('complete_instruction_has_parallel_semantic_fields')
    # Immutable entry provenance remains in storage, not the active planner input.
    return {k: v for k, v in task.items() if k != 'oneshot_request'}
