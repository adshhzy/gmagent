"""Offline, paired PC-1 acceptance replay of immutable captured LLM responses.

No provider imports, paid calls, state replay, score updates or model correction.
Captured dynamic schemas stay authoritative. A small explicitly synthetic suite
tests representation recovery separately from observed historical effectiveness.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import statistics
import sys
from time import perf_counter_ns
from types import SimpleNamespace
from unittest.mock import patch

import jsonschema

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gmagent.protocol_compat import normalize_protocol_output


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]


def digest(value):
    raw = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def envelope(record):
    response = record.get("response")
    if not isinstance(response, dict):
        raise ValueError("response_not_object")
    choices = response.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise ValueError("invalid_choices")
    message = choices[0].get("message")
    if not isinstance(message, dict) or message.get("refusal"):
        raise ValueError("invalid_message_or_refusal")
    calls = message.get("tool_calls")
    calls = [calls] if isinstance(calls, dict) else calls
    if not isinstance(calls, list) or len(calls) != 1 or not isinstance(calls[0], dict):
        raise ValueError("invalid_tool_calls")
    function = calls[0].get("function")
    schemas = {tool["function"]["name"]: tool["function"]["parameters"] for tool in record["request"]["tools"]}
    if not isinstance(function, dict) or function.get("name") not in schemas:
        raise ValueError("unexpected_tool_name")
    raw = function.get("arguments")
    if not isinstance(raw, str):
        # Match the provider's documented lossless dict-to-JSON transport view.
        raw = json.dumps(raw, ensure_ascii=False, allow_nan=False)
    return raw, schemas[function["name"]], function["name"]


def schema_errors(validator, value):
    errors = list(validator.iter_errors(value))
    return [{"path": list(error.absolute_path), "keyword": error.validator,
             "schema_path": list(error.absolute_schema_path),
             "required_field": error.message.split("'", 2)[1]
             if error.validator == "required" and "'" in error.message else None}
            for error in errors]


def compare_source(raw):
    """Independent representation view; no semantic defaults or JSON repair."""
    text = raw.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*\n([\s\S]*?)\n```", text, flags=re.IGNORECASE)
    text = fenced.group(1) if fenced else text
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        value, end = json.JSONDecoder().raw_decode(text)
        # Independent comparison accepts only a complete first container plus
        # unmatched closing delimiters. Never ignore a second value or text.
        if not isinstance(value, (dict, list)) or not re.fullmatch(r"[\s}\]]+", text[end:]):
            raise
    if isinstance(value, str):
        inner = json.loads(value)
        if isinstance(inner, (dict, list)):
            value = inner
    return value


def preserved(before, after, path="$", *, kind):
    """All expressed keys/values and list order/count survive allowed wrappers."""
    encoded_paths = {"$.participation", "$.interaction", "$.execution", "$.work_readiness"}
    encoded_observer = path == "$.message_results" or bool(re.fullmatch(
        r"\$\.message_results\[\d+\]\.(message_acts|task_deltas|context_links|new_one_shot)", path))
    if isinstance(before, str) and ((kind == "action" and path in encoded_paths)
                                   or (kind == "observation" and encoded_observer)):
        try:
            decoded = json.loads(before)
        except ValueError:
            decoded = None
        if isinstance(decoded, (dict, list)):
            before = decoded
    if kind == "action" and path == "$.interaction" and isinstance(before, list) and len(before) == 1 and isinstance(before[0], dict) and isinstance(after, dict):
        before = before[0]
    if type(before) is not type(after):
        return False
    if isinstance(before, dict):
        return all(key in after and preserved(value, after[key], f"{path}.{key}", kind=kind)
                   for key, value in before.items())
    if isinstance(before, list):
        return len(before) == len(after) and all(preserved(left, right, f"{path}[{index}]", kind=kind)
                                               for index, (left, right) in enumerate(zip(before, after)))
    return before == after


def task_delta_count(record):
    for message in reversed(record["request"].get("messages", [])):
        try:
            value = json.loads(message.get("content", ""))
        except (ValueError, TypeError):
            continue
        if isinstance(value, dict):
            observation = value.get("semantic_observation", value.get("immutable_observation"))
            if isinstance(observation, dict) and isinstance(observation.get("task_deltas"), list):
                return len(observation["task_deltas"])
    return None


def replay(record, identity, *, timing_repeats):
    result = {**identity, "sequence": record.get("sequence")}
    try:
        raw, schema, name = envelope(record)
    except ValueError as exc:
        return {**result, "tool": record["request"]["tools"][0]["function"]["name"],
                "before": "protocol", "after": "protocol", "error": str(exc),
                "compatibility_invoked": False, "recovered": False, "regressed": False}
    kind = "action" if "action" in name else "observation"
    count = task_delta_count(record) if kind == "action" else None
    validator = jsonschema.validators.validator_for(schema)(schema)
    result.update(tool=name, kind=kind, raw_sha256=digest(raw), schema_sha256=digest(schema),
                  task_delta_count=count, compatibility_invoked=True)
    try:
        original = json.loads(raw)
        errors = schema_errors(validator, original)
        result.update(before="schema" if errors else "valid", before_errors=errors)
    except ValueError:
        original = None
        result.update(before="json_arguments", before_errors=[])
    durations = []
    normalized = None
    error = None
    for _ in range(timing_repeats):
        started = perf_counter_ns()
        try:
            normalized = normalize_protocol_output(raw, kind=kind, task_delta_count=count)
        except (ValueError, TypeError) as exc:
            error = type(exc).__name__
        finally:
            durations.append((perf_counter_ns() - started) / 1000)
    result["normalizer_median_us"] = statistics.median(durations)
    if normalized is None:
        result.update(after="json_arguments", normalizer_error_type=error,
                      changes=[], expressed_content_preserved=None, idempotent=None)
    else:
        errors = schema_errors(validator, normalized.data)
        unchanged = original == normalized.data if result["before"] != "json_arguments" else None
        source = compare_source(raw)
        same = preserved(source, normalized.data, kind=kind)
        repeat = normalize_protocol_output(normalized.json_text, kind=kind, task_delta_count=count)
        result.update(after="schema" if errors else "valid", after_errors=errors,
                      audit=normalized.as_audit(), changes=normalized.changes,
                      canonical_data_unchanged=unchanged, expressed_content_preserved=same,
                      idempotent=repeat.data == normalized.data and not repeat.changes)
    result["recovered"] = result["before"] != "valid" and result["after"] == "valid"
    result["regressed"] = result["before"] == "valid" and result["after"] != "valid"
    return result


def summary(values):
    times = sorted(value["normalizer_median_us"] for value in values if "normalizer_median_us" in value)
    return {"responses": len(values), "before": dict(Counter(v["before"] for v in values)),
            "after": dict(Counter(v["after"] for v in values)),
            "recovered": sum(v["recovered"] for v in values),
            "regressed": sum(v["regressed"] for v in values),
            "still_rejected": sum(v["after"] != "valid" for v in values),
            "changed_responses": sum(bool(v.get("changes")) for v in values),
            "expressed_content_preserved": sum(v.get("expressed_content_preserved") is True for v in values),
            "expressed_content_checkable": sum(v.get("expressed_content_preserved") is not None for v in values),
            "preservation_failures": sum(v.get("expressed_content_preserved") is False for v in values),
            "idempotence_failures": sum(v.get("idempotent") is False for v in values),
            "previously_accepted_same_data": sum(v["before"] == "valid" and v.get("canonical_data_unchanged") is True for v in values),
            "median_of_response_medians_us": statistics.median(times) if times else None,
            "p95_response_median_us": times[min(len(times) - 1, int(len(times) * .95))] if times else None,
            "rules": dict(Counter(c["rule"] for v in values for c in v.get("changes", [])))}


def legacy_comparison(record, identity):
    """Compare pre-PC1 parser policy, not just strict captured wire schemas."""
    from gmagent.intent_v65.action_wire_normalizer import normalize_action_wire_shape
    from gmagent.intent_v65.schema_validation import validate_schema_data
    from gmagent.intent_v65.semantic_wire_runtime import SemanticWireRuntime
    from gmagent.intent_v65.semantic_wire_v69 import parse_sparse_semantic_output
    from gmagent.oneshot_entry.wire import EntryWire
    from gmagent.openai_compatible_chat import normalize_json_output
    from gmagent.structured_output_normalizer import repair_common_structured_json_syntax
    from n123_observer_causal import parser_payload, regular_schema

    result = {**identity, "sequence": record.get("sequence")}
    try:
        raw, schema, name = envelope(record)
    except ValueError:
        return {**result, "entry_policy": "provider_envelope_rejection", "before_accepted": False,
                "after_accepted": False, "lost_acceptance": False, "gained_acceptance": False}
    result["tool"] = name
    kind = "action" if "action" in name else "observation"
    if kind == "action":
        result["entry_policy"] = "action_legacy_normalizer_captured_schema_only"

        def parse(enabled):
            if enabled:
                data = normalize_protocol_output(raw, kind="action", task_delta_count=task_delta_count(record)).data
            else:
                try:
                    text = normalize_json_output(raw)
                except ValueError:
                    text = repair_common_structured_json_syntax(raw)
                data = json.loads(text)
            # No V6.9.4 audit materialization: validate against the exact captured wire.
            data = normalize_action_wire_shape(deepcopy(data), task_delta_count=task_delta_count(record))
            validate_schema_data(data, schema, error_prefix="captured_action_schema")
            return data
    else:
        payload = parser_payload(record["request"])
        domain_schema = regular_schema(schema)
        recovery = (identity.get("arm") == "N1" and
                    (payload.get("structured_retry_feedback") or {}).get("category") == "oneshot_entry_invalid")
        strict_entry = "observer_narrow" in name
        result["entry_policy"] = "n1_initial_strict" if strict_entry else "n1_recovery_strict" if recovery else "legacy_regular_per_item"

        def parse(enabled):
            if strict_entry:
                wire = EntryWire.__new__(EntryWire)
                wire.payload, wire.schema = payload, schema
                wire.agents = {str(a["id"]): a for a in payload.get("group_directory", [])
                               if a.get("actor_type") == "agent" and a.get("id") and a.get("capability_ids")}
                wire.legacy = SemanticWireRuntime("6.9", domain_schema, "", "captured", None, payload, payload)
                entry = wire.parse(raw)
                batch, requests = entry.batch, entry.requests
            else:
                text = normalize_protocol_output(raw, kind="observation").json_text if enabled else raw
                if recovery:
                    validate_schema_data(json.loads(text), domain_schema, error_prefix="captured_recovery_schema")
                batch = parse_sparse_semantic_output(text, payload, domain_schema)
                requests = {}
            if batch.invalid_message_results:
                raise ValueError(";".join(str(item.get("error", "domain_message_rejected"))
                                          for item in batch.invalid_message_results))
            return {"observations": [v.model_dump(mode="json") for v in batch.message_results], "requests": requests}
    data = {}
    for enabled, label in ((False, "before"), (True, "after")):
        with patch.dict(os.environ, {"GM_AGENT_PROTOCOL_COMPAT_ENABLED": "1" if enabled else "0"}):
            try:
                data[label] = parse(enabled)
                result[label + "_accepted"] = True
            except (ValueError, TypeError, KeyError) as exc:
                result[label + "_accepted"] = False
                result[label + "_error_type"] = type(exc).__name__
                result[label + "_error"] = str(exc).split("[type=", 1)[0][:350]
    result["lost_acceptance"] = result["before_accepted"] and not result["after_accepted"]
    result["gained_acceptance"] = not result["before_accepted"] and result["after_accepted"]
    result["both_accepted_same_parsed_data"] = data["before"] == data["after"] if len(data) == 2 else None
    return result


def legacy_summary(values):
    return {"responses": len(values), "before_accepted": sum(v["before_accepted"] for v in values),
            "after_accepted": sum(v["after_accepted"] for v in values),
            "lost_acceptance": sum(v["lost_acceptance"] for v in values),
            "gained_acceptance": sum(v["gained_acceptance"] for v in values),
            "both_accepted_same_parsed_data": sum(v.get("both_accepted_same_parsed_data") is True for v in values),
            "both_accepted_different_parsed_data": sum(v.get("both_accepted_same_parsed_data") is False for v in values)}


def synthetic_suite(captures, *, timing_repeats):
    """Inject known wire defects into schema-valid recorded decisions, not gold."""
    valid = []
    for record, identity in captures:
        try:
            raw, schema, name = envelope(record)
            data = json.loads(raw)
            if not list(jsonschema.validators.validator_for(schema)(schema).iter_errors(data)):
                valid.append((record, data, name))
        except ValueError:
            continue
    observer = next(value for value in valid if "observation" in value[2])
    quiet = next(value for value in valid if "action_arbiter" in value[2]
                 and value[1].get("participation", {}).get("disposition") == "silent"
                 and value[1].get("interaction") is None and value[1].get("execution") == []
                 and task_delta_count(value[0]) == 0)
    active = next(value for value in valid if "action_arbiter" in value[2]
                  and isinstance(value[1].get("interaction"), dict))
    fixtures = []

    def add(label, source, mutate, expected_accept, equivalent=True):
        record, data, _ = source
        mutated = mutate(deepcopy(data))
        modified = deepcopy(record)
        calls = modified["response"]["choices"][0]["message"]["tool_calls"]
        calls[0]["function"]["arguments"] = mutated if isinstance(mutated, str) else json.dumps(mutated, ensure_ascii=False)
        item = replay(modified, {"corpus": "synthetic_injections", "case_id": label}, timing_repeats=timing_repeats)
        normalized = None
        try:
            raw, _, _ = envelope(modified)
            normalized = normalize_protocol_output(raw, kind=item["kind"], task_delta_count=item["task_delta_count"]).data
        except (ValueError, TypeError):
            pass
        item.update(expected_after_accept=expected_accept,
                    expected_original_decision_equivalent=equivalent if expected_accept else None,
                    original_decision_equivalent=normalized == data if expected_accept else None)
        item["expectation_pass"] = ((item["after"] == "valid") == expected_accept
                                    and (not expected_accept or not equivalent or normalized == data)
                                    and item.get("expressed_content_preserved") is not False)
        fixtures.append(item)

    def omitted(data, *keys):
        for key in keys:
            data.pop(key)
        return data

    def encoded(data, key):
        data[key] = json.dumps(data[key], ensure_ascii=False)
        return data

    add("observer_unchanged", observer, lambda d: d, True)
    add("observer_single_json_fence", observer, lambda d: "```json\n" + json.dumps(d) + "\n```", True)
    add("observer_json_string_envelope", observer, lambda d: json.dumps(json.dumps(d)), True)
    add("observer_encoded_message_results", observer, lambda d: encoded(d, "message_results"), True)
    add("observer_extra_closing_delimiters", observer, lambda d: json.dumps(d) + "]}", True)
    add("action_unchanged", quiet, lambda d: d, True)
    add("action_encoded_participation", quiet, lambda d: encoded(d, "participation"), True)
    add("action_singleton_interaction", active, lambda d: {**d, "interaction": [d["interaction"]]}, True)
    add("quiet_missing_interaction", quiet, lambda d: omitted(d, "interaction"), True)
    add("quiet_missing_execution", quiet, lambda d: omitted(d, "execution"), True)
    add("quiet_missing_both_actions", quiet, lambda d: omitted(d, "interaction", "execution"), True)
    add("zero_delta_missing_readiness", quiet, lambda d: omitted(d, "work_readiness"), True)
    add("quiet_missing_all_entailed_slots", quiet, lambda d: omitted(d, "work_readiness", "interaction", "execution"), True)
    add("act_now_missing_execution_not_inferred", active, lambda d: omitted(d, "execution"), False)
    add("zero_delta_nonempty_readiness_not_erased", quiet,
        lambda d: {**d, "work_readiness": [{"source_delta_index": 0, "status": "blocked", "collaboration_state": "actionable", "gaps": ["synthetic missing input"]}]}, False)
    add("observer_context_links_not_inferred", observer,
        lambda d: {**d, "message_results": [omitted(d["message_results"][0], "context_links")]}, False)
    add("concatenated_json_not_trimmed", quiet, lambda d: json.dumps(d) + " {}", False)
    add("truncated_json_not_repaired", quiet, lambda d: json.dumps(d)[:-1], False)
    return fixtures


def markdown(report):
    lines = ["# PC-1 协议兼容层：同原输出离线测评", "",
             "无新增 LLM 调用、无会话执行、无旧金标或旧报告改写。以捕获的逐请求动态 Schema 为准；结构接受不等于语义正确或 IM 验收。", "",
             "| 数据 | 响应数 | 原始合规 | 兼容后合规 | 新增恢复 | 仍拒绝 | 新增拒绝 |", "|---|---:|---:|---:|---:|---:|---:|"]
    for corpus, values in report["summary"].items():
        lines.append(f"| {corpus} | {values['responses']} | {values['before'].get('valid', 0)} | {values['after'].get('valid', 0)} | {values['recovered']} | {values['still_rejected']} | {values['regressed']} |")
    historical = report["historical_total"]
    synthetic = report["synthetic_summary"]
    lines += ["", f"历史全部 {historical['responses']} 条：可比较的 {historical['expressed_content_checkable']} 条原有值全部保留"
              f"（失败 {historical['preservation_failures']}）；原已合规且内容完全一致 {historical['previously_accepted_same_data']} 条。",
              f"兼容处理耗时：每条重复 {report['timing_repeats']} 次后取中位数；全体中位数 {historical['median_of_response_medians_us']:.2f} μs，P95 {historical['p95_response_median_us']:.2f} μs。不含网络/模型/Schema 校验；不是生产延迟。", "",
              f"另外 {synthetic['responses']} 条人工注入边界样本：预期通过 {report['synthetic_expectations_passed']}/{synthetic['responses']}，安全恢复 {synthetic['recovered']} 条。该组仅验证能力与拒绝边界，不能充当真实 LLM 恢复率。", "",
              "## 旧接受策略的契约差异", "",
              "严格原始 Schema 对照不是旧产品实际接受率。另将旧 Action 表示/语法恢复和 readiness 清空策略、旧普通 Observer 删无 ID 关联/补空关联策略与 PC-1 比较；N1 首次及专用恢复原本严格校验，单列不混用。Action 此处仅至捕获 Schema，Observer 包含投影/证据校验；均不是完整执行结果。", "",
              "| 入口策略 | 原接受 | 新接受 | 新拒绝 | 新恢复 |", "|---|---:|---:|---:|---:|"]
    for policy, value in report["legacy_policy_by_entry"].items():
        lines.append(f"| {policy} | {value['before_accepted']} | {value['after_accepted']} | {value['lost_acceptance']} | {value['gained_acceptance']} |")
    differences = [f"{v['corpus']} seq{v['sequence']}" for v in report["legacy_policy_rows"] if v["lost_acceptance"]]
    lines += ["", "旧接受→新拒绝：" + ("、".join(differences) or "无") + "。这是停止语义删改/猜测修复的显式契约差异，不能隐藏为零退化。", "",
              "## 结论与限制", "",
              "本轮历史缺陷主要涉及非法关联、无索引的非空 readiness、遗漏 act_now 的 execution、动态禁止的执行或坏 JSON；这些不能由协议层猜测、删除或修补语义后放行。缺 context_links 也不视作没有关联。",
              f"本批原始 Schema 新增恢复 {historical['recovered']} 条，仅代表结构通过，不等于领域/执行接受。安全表示兼容及明确静默分支的冗余字段补齐另经故障注入验证；不能宣称已解决其余真实失败。后续必须另测携带完整原提案的有限 LLM 修订能否保留事实及候选。",
              "N1 seq109 消除冗余闭括号后虽通过捕获 Schema，但仍因 create 缺 title 在领域校验被拒；OFF seq97 的未知/未来证据在两策略均拒绝。没有补造 title 或改证据来让它们通过。",
              "",
              "没有重放后续会话：接受首稿后下游状态会改变，不能用旧后续响应计算新版任务召回、介入准确率或省下的调用/token。原失败、恢复调用及错误语义都保留在分母。",
              "所有原始文件和脚本来源 SHA-256、逐条阶段/错误路径/内容保留/幂等检查见同名 JSON；报告不复制原提案完整文本。", ""]
    return "\n".join(lines)


def prepare_recovery_plan(focus_root, output, *, observer_only=False):
    """Materialize an exact 12-POST capped A/B proposal; never send requests."""
    from gmagent.protocol_compat.recovery_context import rejected_proposal_context, preserve_action_retry_proposal
    from gmagent.intent_v65.semantic_provider_payload_v692 import compact_semantic_provider_payload

    if output.exists():
        raise FileExistsError("fresh_plan_path_required")
    captured = {}
    source_hashes = {}
    for path in sorted(focus_root.glob("*/*/transport_raw_io.jsonl")):
        for record in rows(path):
            captured[record["sequence"]] = (record, path)
    sources = [("n1_candidate_first_creation", 101, 102), ("n1_candidate_data_update", 103, 104)]
    sources.append(("n1_scope_constraint_invalid_link", 108, 109) if observer_only else
                   ("off_act_now_execution_omission", 199, 200))
    experiments = []
    for label, source_seq, recovery_seq in sources:
        rejected, source_path = captured[source_seq]
        recovery, recovery_path = captured[recovery_seq]
        assert source_path == recovery_path
        source_hashes[str(source_path)] = file_hash(source_path)
        raw, _, original_tool = envelope(rejected)
        base = deepcopy(recovery["request"])
        source_payload = json.loads(rejected["request"]["messages"][-1]["content"])
        old_payload = json.loads(base["messages"][-1]["content"])
        feedback = old_payload["structured_retry_feedback"]
        if "action" in original_tool:
            message_id = source_payload["current_message"]["id"]
            messages = []  # Action retry helper has no Observer batch indexes.
        else:
            messages = [{**message, "message_id": message["current_message"]["id"]}
                        for message in source_payload["messages"]]
            message_id = feedback["message_id"]
        context = rejected_proposal_context(raw, messages, message_id)
        if "action" not in original_tool:
            # New Observer feedback passes through its existing provider view.
            # The exact original_output string survives; optional empty/null
            # parsed mirrors are compacted exactly as in the real send path.
            context = compact_semantic_provider_payload(
                {"structured_retry_feedback": context})["structured_retry_feedback"]
        assert context["protocol_repair_context"]["original_output"] == raw
        assert context and not (set(context) & set(feedback)), "A/B must add context, not overwrite existing input"
        changed_payload = deepcopy(old_payload)
        changed_payload["structured_retry_feedback"].update(context)
        if "action" in original_tool:
            assert changed_payload == preserve_action_retry_proposal(
                old_payload, SimpleNamespace(output_text=raw)), "Plan must match the actual action recovery helper"
        changed_request = deepcopy(base)
        changed_request["messages"][-1]["content"] = json.dumps(changed_payload, ensure_ascii=False)
        # Comparing parsed payload avoids mistaking harmless serializer spacing
        # for treatment. Every old field is equal, all additions are in feedback.
        restored = deepcopy(changed_payload)
        for key in context:
            del restored["structured_retry_feedback"][key]
        assert restored == old_payload
        unchanged_request = deepcopy(changed_request)
        unchanged_request["messages"][-1]["content"] = base["messages"][-1]["content"]
        assert unchanged_request == base
        base_without_feedback = {key: value for key, value in old_payload.items()
                                 if key not in {"structured_retry_feedback", "action_repair_context"}}
        source_without_feedback = {key: value for key, value in source_payload.items()
                                   if key not in {"structured_retry_feedback", "action_repair_context"}}
        assert base_without_feedback == source_without_feedback
        experiments.append({"id": label, "source_rejected_sequence": source_seq,
                            "captured_recovery_sequence": recovery_seq,
                            "source_path": str(source_path.relative_to(ROOT)),
                            "source_file_sha256": source_hashes[str(source_path)],
                            "source_message_id": message_id,
                            "original_proposal_sha256": digest(raw),
                            "captured_recovery_had_full_proposal": False,
                            "base_user_state_identical_to_rejected_call": True,
                            "system_tools_schema_model_sampling_unchanged": True,
                            "treatment_added_feedback_keys": sorted(context),
                            "context_transport_compaction": "none_action_helper_appended_after_provider_view" if "action" in original_tool else "existing_semantic_provider_payload_v692",
                            "control": base, "full_proposal": changed_request})
    plan = {"schema": "protocol-compat-fixed-recovery-input-probe-plan.1",
            "status": "prepared_only_not_executed", "paid_calls_performed": 0,
            "maximum_physical_posts": 12, "maximum_total_tokens": 220000,
            "experiments": experiments, "replicates_per_variant": 2,
            "execution_order": [{"experiment": experiment["id"], "repeat": repeat, "variant": variant}
                                for repeat in (1, 2) for experiment in experiments
                                for variant in (("control", "full_proposal") if repeat == 1 else ("full_proposal", "control"))],
            "budget_policy": "New independent ledger, reserve conservatively before every POST. Do not issue a request if it can exceed 12 POST or 220000 token limits; failures and unknown usage remain charged. Never reuse old closed budgets.",
            "failure_policy": "No HTTP, protocol, semantic or provider retries. Stop on 402, budget cap, source drift, or two consecutive transport failures. Keep every replicate including malformed/rejected output.",
            "invariants": ["Exact recorded recovery body is control", "Only new full rejected-proposal context is added inside structured_retry_feedback", "No system, schema, model, thinking, temperature, tools or tool_choice changes", "No downstream Arbiter, state mutation, task or IM effect"],
            "semantic_review": ["Raw Schema compliance, no postprocessed pass", "Original evidence-backed task creation and fact requirements retained", "No fabricated links/IDs/evidence", "Model-revised action and instruction consistency, no silent deletion of unsupported actions by backend", "Failures/unresolved proposals remain visible", "Tokens, latency and all repeats reported"],
            "interpretation_limits": "Two repeats of three fixed recovery inputs do not estimate general accuracy or continuous conversation success. This tests full-proposal recovery input, not deterministic PC-1 normalization. Action variant only represents shipped behavior if the action retry path actually adds identical context.",
            "no_network_chain_validation_recommendations": [
                "Existing candidate conversation: replay real consecutive inputs and actual Engine state; feed recorded invalid seq101 then controlled valid full Observer recovery preserving facts, verify candidate persisted and next message links to its generated ID. Label model responses as fixture, not real LLM.",
                "Atomic invalid recovery: same actual first-turn state, then feed invalid candidate link in both initial/recovery; verify no candidate partial effects, exact rejected proposal present and unresolved status preserved.",
                "Action missing execution: use current actual observation, return act_now+interaction with omitted execution followed by complete model fixture; assert exactly one allowed final action, no inferred execution, retry count unchanged and original draft retained in audit."
            ],
            "source_hashes": source_hashes,
            "prepare_script_sha256": file_hash(Path(__file__)),
            "recovery_helper_sha256": file_hash(ROOT / "gmagent/protocol_compat/recovery_context.py")}
    plan["semantic_provider_view_sha256"] = file_hash(ROOT / "gmagent/intent_v65/semantic_provider_payload_v692.py")
    assert len(plan["execution_order"]) == 12
    assert all(file_hash(Path(path)) == expected for path, expected in source_hashes.items())
    plan["plan_sha256"] = digest(plan)
    with output.open("x", encoding="utf-8") as stream:
        json.dump(plan, stream, ensure_ascii=False, indent=2)
    print(json.dumps({"plan": str(output), "sha256": plan["plan_sha256"],
                      "source_pairs": [[item[1], item[2]] for item in sources],
                      "maximum_posts": 12, "maximum_tokens": 220000,
                      "paid_calls_performed": 0}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--focus-root", type=Path, default=ROOT / "evaluation_runs_narrow_protocol_focus_20260915")
    parser.add_argument("--probe-root", type=Path, default=ROOT / "evaluation_runs_n123_causal_probe_20260915")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timing-repeats", type=int, default=30)
    parser.add_argument("--prepare-recovery", action="store_true", help="Only prepare an exact fixed-recovery A/B plan, never execute it.")
    parser.add_argument("--observer-only-recovery", action="store_true", help="Use Observer 108→109 instead of Action 199→200 as the third recovery input.")
    args = parser.parse_args()
    if args.timing_repeats < 1:
        parser.error("timing repeats must be positive")
    if args.prepare_recovery:
        prepare_recovery_plan(args.focus_root, args.output, observer_only=args.observer_only_recovery)
        return
    markdown_path = args.output.with_suffix(".md")
    if args.output.exists() or markdown_path.exists():
        raise FileExistsError("fresh_report_paths_required")
    files, captures, seen = {}, [], set()
    arm_case_ids = {}
    for arm in ("OFF", "N1"):
        ids = []
        for path in sorted((args.focus_root / arm).glob("*/input.json")):
            files[str(path)] = file_hash(path)
            cid = read(path)["case"]["id"]
            if cid in ids:
                raise ValueError("duplicate_case_identity")
            ids.append(cid)
            raw_path = path.parent / "transport_raw_io.jsonl"
            files[str(raw_path)] = file_hash(raw_path)
            for record in rows(raw_path):
                seq = record["sequence"]
                if seq in seen:
                    raise ValueError("duplicate_physical_sequence")
                seen.add(seq)
                captures.append((record, {"corpus": "focus19_" + arm, "arm": arm, "case_id": cid,
                                          "source_path": str(raw_path.relative_to(ROOT))}))
        arm_case_ids[arm] = sorted(ids)
    ledger_path = args.focus_root / "budget.json"
    files[str(ledger_path)] = file_hash(ledger_path)
    ledger = read(ledger_path)
    assert sorted(seen) == list(range(1, ledger["physical_requests"] + 1))
    assert len(arm_case_ids["OFF"]) == len(arm_case_ids["N1"]) == 19
    assert arm_case_ids["OFF"] == arm_case_ids["N1"]
    probe_path, outcome_path = args.probe_root / "transport_raw_io.jsonl", args.probe_root / "outcomes.jsonl"
    for path in (probe_path, outcome_path):
        files[str(path)] = file_hash(path)
    outcomes = {row["sequence"]: row for row in rows(outcome_path)}
    probe_records = rows(probe_path)
    assert len(probe_records) == len(outcomes) == 24
    assert {row["sequence"] for row in probe_records} == set(outcomes)
    for record in probe_records:
        outcome = outcomes[record["sequence"]]
        captures.append((record, {"corpus": "probe24", "case_id": outcome["experiment"],
                                  "variant": outcome["variant"], "repeat": outcome["repeat"],
                                  "source_path": str(probe_path.relative_to(ROOT))}))
    values = [replay(record, identity, timing_repeats=args.timing_repeats) for record, identity in captures]
    grouped, by_stage = defaultdict(list), defaultdict(list)
    for value in values:
        grouped[value["corpus"]].append(value)
        by_stage[value["corpus"] + ":" + value["tool"]].append(value)
    synthetic = synthetic_suite(captures, timing_repeats=args.timing_repeats)
    legacy_values = [legacy_comparison(record, identity) for record, identity in captures]
    legacy_groups = defaultdict(list)
    for value in legacy_values:
        legacy_groups[value["entry_policy"]].append(value)
    source_files = [Path(__file__), ROOT / "scripts/n123_observer_causal.py",
                    ROOT / "gmagent/intent_v65/action_wire_normalizer.py",
                    ROOT / "gmagent/intent_v65/semantic_wire_v69.py",
                    ROOT / "gmagent/oneshot_entry/wire.py",
                    ROOT / "gmagent/structured_output_normalizer.py",
                    ROOT / "gmagent/openai_compatible_chat.py",
                    *sorted((ROOT / "gmagent/protocol_compat").glob("*.py"))]
    report = {"schema": "protocol-compat-offline-paired-evaluation.1", "generated_utc": datetime.now(timezone.utc).isoformat(),
              "llm_calls_performed": 0, "state_effects_performed": 0, "old_scores_modified": False,
              "timing_repeats": args.timing_repeats, "timing_unit": "microseconds",
              "timing_scope": "Normalizer only, each response repeated then median; no network, JSON Schema or full-runtime timing.",
              "comparison_scope": "Same raw responses and captured dynamic JSON schemas; strict JSON/schema acceptance versus PC-1 then identical schema. Not legacy parser forgiveness, full domain semantic validation, execution or a new golden score.",
              "historical_source_hashes": files,
              "evaluation_code_hashes": {str(path.relative_to(ROOT)): file_hash(path) for path in source_files},
              "arm_case_ids": arm_case_ids, "summary": {key: summary(group) for key, group in grouped.items()},
              "by_stage": {key: summary(group) for key, group in by_stage.items()},
              "historical_total": summary(values), "rows": values,
              "legacy_policy_total": legacy_summary(legacy_values), "legacy_policy_rows": legacy_values,
              "legacy_policy_by_entry": {key: legacy_summary(value) for key, value in legacy_groups.items()},
              "synthetic_summary": summary(synthetic), "synthetic_rows": synthetic,
              "synthetic_expectations_passed": sum(value["expectation_pass"] for value in synthetic),
              "further_live_eval_proposal": {
                  "status": "not_run_no_paid_calls", "scope": "Isolate bounded recovery-input enrichment, not protocol-layer acceptance.",
                  "observer_sources": [{"focus_sequence": seq, "arm": "N1", "reason": "Original proposal creates a candidate but invalid context link caused atomic rejection."} for seq in (101, 103)],
                  "action_sources": [{"focus_sequence": seq, "arm": "OFF", "reason": "Missing execution with act_now: no empty-list inference; full original decision required for LLM revision."} for seq in (199, 200)],
                  "design": "Freeze original request state/schema and validation error; compare current recovery input with input additionally carrying exact full rejected proposal. 4 unique inputs x 2 input variants x 3 replicates = at most 24 calls. Existing finite retry only; no Arbiter/execution after Observer. This tests recovery output, not continuous-state task success.",
                  "metrics": ["raw_schema_valid", "retained_candidate_creation_and_all_fact_ops", "no_fabricated_link_ids", "retained_action_intent_or_explicit_model_revision", "unresolved_atomic_rejections", "input/output tokens", "latency"],
                  "limitations": "Pre-register manual semantic review against original user/context; unchanged content alone is not correctness. Human-reviewed recovery outputs must not be postprocessed into passing results."}}
    assert all(file_hash(Path(path)) == expected for path, expected in files.items())
    report["historical_files_unchanged"] = True
    assert report["historical_total"]["preservation_failures"] == 0
    assert report["historical_total"]["idempotence_failures"] == 0
    assert report["synthetic_expectations_passed"] == len(synthetic)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    with markdown_path.open("x", encoding="utf-8") as stream:
        stream.write(markdown(report))
    print(json.dumps({"report": str(args.output), "historical": report["historical_total"],
                      "corpora": report["summary"], "synthetic": report["synthetic_summary"],
                      "legacy_policy": report["legacy_policy_total"],
                      "synthetic_expectations_passed": report["synthetic_expectations_passed"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
