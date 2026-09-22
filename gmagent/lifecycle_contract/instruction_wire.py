"""Typed complete-instruction replacement and lossless legacy DTO projection.

Never infer text, identity, actions, or choose between conflicting model fields.
An inconsistent native proposal is rejected whole by the ordinary retry path.
"""
from copy import deepcopy
from .instruction_context import CONTRACT, marked_ids


def constrain(schema, payload):
    ids = marked_ids(payload)
    if not ids:
        return schema
    delta = schema['properties']['message_results']['items']['properties']['task_deltas']['items']
    delta['properties']['current_instruction'] = {
        'type': ['string', 'null'], 'minLength': 1, 'maxLength': 6000,
        'description': 'Complete replacement for a marked text task; field_ops must be empty.'}
    delta['required'].append('current_instruction')  # Strict tools: no update is explicit null.
    delta.setdefault('allOf', []).append({
        'if': {'properties': {'link_type': {'const': 'task'}, 'link_id': {'enum': ids}},
            'required': ['link_type', 'link_id']},
        'then': {'properties': {'field_ops': {'maxItems': 0}, 'user_execution_plan': {'type': 'null'}}},
        'else': {'properties': {'current_instruction': {'type': 'null'}}},
    })
    delta['allOf'].append({'if': {'required': ['current_instruction'],
        'properties': {'current_instruction': {'type': 'string'}}},
        'then': {'properties': {'event_type': {'const': 'update'}}}})
    return schema


def projected_operations(raw, payload):
    """Explicit protocol aliases, not repairs to omitted model decisions."""
    ops = raw.get('field_ops') or []
    instruction = raw.get('current_instruction')
    marked = raw.get('link_type') == 'task' and raw.get('link_id') in marked_ids(payload)
    if marked and (ops or raw.get('user_execution_plan') is not None):
        raise ValueError('complete_instruction_contract_requires_empty_field_ops')
    if instruction is None:
        return deepcopy(ops)
    if not marked or not isinstance(instruction, str) or not instruction.strip() or ops:
        raise ValueError('invalid_complete_instruction_target_or_value')
    if raw.get('event_type') != 'update':
        raise ValueError('complete_instruction_requires_update_delta')
    return [{'field': field, 'operation': 'set', 'value': instruction,
        'projection_contract': CONTRACT} for field in ('title', 'objective', 'deliverable')]


def compact_constraints(original_delta, compact_delta):
    """Translate native identity constraints before compact-key renaming."""
    if 'current_instruction' not in original_delta['properties']:
        return
    for rule in original_delta.get('allOf', []):
        condition = rule.get('if', {}).get('properties', {})
        ids = condition.get('link_id', {}).get('enum')
        if ids and rule.get('then', {}).get('properties', {}).get('field_ops') == {'maxItems': 0}:
            translated = deepcopy(rule)
            translated['if'] = {'properties': {'work_ref': {'enum': [f'task:{i}' for i in ids]}},
                'required': ['work_ref']}
            compact_delta['allOf'].append(translated)
        elif 'current_instruction' in condition:
            compact_delta['allOf'].append(deepcopy(rule))
