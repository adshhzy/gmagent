"""Unambiguous JSON envelopes; never trim business text or incomplete values."""
import json
import re


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f"protocol_duplicate_json_key:{key}")
        result[key] = value
    return result


def _constant(value):
    raise ValueError(f"protocol_nonfinite_json:{value}")


def strict_json_loads(text):
    return json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant)


def json_container_text(value):
    def check(item):
        if isinstance(item, dict):
            if any(not isinstance(key, str) for key in item):
                raise ValueError("protocol_object_keys_must_be_strings")
            for child in item.values():
                check(child)
        elif isinstance(item, list):
            for child in item:
                check(child)
        elif item is not None and not isinstance(item, (str, int, float, bool)):
            raise ValueError("protocol_non_json_value")
    check(value)
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def load_envelope(raw, changes):
    text = raw.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*\n([\s\S]*?)\n```", text, flags=re.IGNORECASE)
    if fenced:
        text = fenced.group(1)
        changes.append({"path": "$", "rule": "single_json_fence"})
    try:
        data = strict_json_loads(text)
    except json.JSONDecodeError:
        # One COMPLETE root followed ONLY by up to four redundant closing
        # delimiters has no second value or business content to discard.
        decoder = json.JSONDecoder(object_pairs_hook=_pairs, parse_constant=_constant)
        data, end = decoder.raw_decode(text.lstrip())
        tail = text.lstrip()[end:].strip()
        if not isinstance(data, (dict, list)) or not re.fullmatch(r"[}\]]{1,4}", tail):
            raise ValueError("protocol_multiple_or_incomplete_json_values")
        changes.append({"path": "$", "rule": "redundant_closing_delimiters", "removed": tail})
    if isinstance(data, str):
        decoded = strict_json_loads(data)
        if isinstance(decoded, (dict, list)):
            changes.append({"path": "$", "rule": "json_encoded_container"})
            data = decoded
    return data
