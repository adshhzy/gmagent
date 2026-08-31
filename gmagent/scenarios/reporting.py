from __future__ import annotations

import json
import re
from typing import Any


REPORT_ENVELOPE_VERSION = "1.1"
REPORT_STATUSES = {"reported", "no_activity", "failed"}


def natural_report_response_schema(
    *,
    min_chars: int,
    max_chars: int,
) -> dict[str, Any]:
    """Small machine envelope whose content is directly publishable to IM."""

    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["status", "content", "evidenceRefs"],
        "properties": {
            "status": {
                "type": "string",
                "enum": ["reported", "no_activity", "failed"],
            },
            "content": {
                "type": "string",
                "minLength": 1,
                "maxLength": max_chars,
            },
            "evidenceRefs": {
                "type": "array",
                "items": {"type": "string"},
                "uniqueItems": True,
            },
            "signals": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "blockers": {"type": "array", "items": {"type": "string"}},
                    "risks": {"type": "array", "items": {"type": "string"}},
                    "decisionsNeeded": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
            },
            "error": {"type": ["string", "null"]},
        },
        "allOf": [{
            "if": {
                "properties": {"status": {"const": "reported"}},
                "required": ["status"],
            },
            "then": {
                "properties": {
                    "content": {
                        "type": "string",
                        "minLength": min_chars,
                        "maxLength": max_chars,
                    },
                },
            },
        }],
    }


def natural_report_prompt(
    source_prompt: str,
    *,
    min_chars: int,
    max_chars: int,
) -> str:
    retained_lines = [
        line
        for line in source_prompt.splitlines()
        if "noActivity=true" not in line and "严格按 response_schema 返回" not in line
    ]
    base = "\n".join(retained_lines).strip()
    return (
        f"{base}\n"
        "Use only the requester/Agent shared-conversation evidence supplied in "
        ".agent_context/im_context.json at "
        "scenario_context.cross_channel_context. Never access or infer other "
        "conversations. If no authorized evidence is present, state that explicitly.\n"
        "这是持久化执行图中的固定汇报节点。不要拆解、转派或创建新任务。\n"
        "请生成可以直接发送到项目群的自然语言工作汇报；可以使用一段话或 3～5 个短条目。\n"
        "优先说明已完成、当前进展、下一步，以及实际存在的阻塞、风险或待决策事项；"
        "不存在的类别不要机械罗列。\n"
        f"正常汇报正文控制在 {min_chars}～{max_chars} 个中文字符，硬上限为 "
        f"{max_chars} 个字符。没有相关工作时用一句简短自然语言说明。\n"
        "请以当前汇报角色分析授权共享频道中的项目事实。"
        "不要推测未提供的成员工作，不要编造任务、数据、结论或证据。\n"
        "遵循运行时统一输出契约；其中 message 字段只放自然语言汇报正文，"
        "不要在 message 中嵌套 JSON、status/content/evidenceRefs 等第二层协议。"
    )


def execution_node_results(body: dict[str, Any]) -> dict[str, Any]:
    """Read completed-node payloads from supported Execution Core projections."""

    result: dict[str, Any] = {}
    top_result = body.get("result") if isinstance(body.get("result"), dict) else {}
    nested_state = (
        top_result.get("state")
        if isinstance(top_result.get("state"), dict)
        else {}
    )
    state = body.get("state") if isinstance(body.get("state"), dict) else {}
    for candidate in (
        nested_state.get("results"),
        top_result.get("results"),
        state.get("results"),
    ):
        if isinstance(candidate, dict):
            result.update({str(key): value for key, value in candidate.items()})
    return result


def extract_natural_report(
    payload: Any,
    *,
    min_chars: int,
    max_chars: int,
) -> dict[str, Any] | None:
    candidate = _structured_candidate(payload)
    if candidate is None:
        text = _output_text(payload)
        if not text:
            return None
        candidate = {"status": "reported", "content": text, "evidenceRefs": []}

    status = str(
        candidate.get("status")
        or candidate.get("reportStatus")
        or "reported"
    ).strip().lower()
    status = {
        "no-activity": "no_activity",
        "noactivity": "no_activity",
        "error": "failed",
        "timed_out": "failed",
        "timeout": "failed",
    }.get(status, status)
    if status not in REPORT_STATUSES:
        status = "reported"
    legacy_report = (
        candidate.get("report")
        if isinstance(candidate.get("report"), dict)
        else {}
    )
    content = str(
        candidate.get("content")
        or candidate.get("message")
        or candidate.get("displayText")
        or candidate.get("summary")
        or _legacy_report_content(legacy_report)
        or candidate.get("error")
        or ""
    ).strip()
    if not content:
        return None
    original_chars = len(content)
    content = _truncate_text(content, max_chars)
    evidence = candidate.get(
        "evidenceRefs",
        candidate.get(
            "evidence_refs",
            legacy_report.get("evidenceRefs", legacy_report.get("evidence_refs", [])),
        ),
    )
    if not isinstance(evidence, list):
        evidence = []
    normalized_evidence = list(dict.fromkeys(
        str(item).strip()
        for item in evidence
        if item is not None and str(item).strip()
    ))
    signals = candidate.get("signals") if isinstance(candidate.get("signals"), dict) else {}
    if not signals and legacy_report:
        signals = {
            "blockers": legacy_report.get("blockers") or [],
            "risks": legacy_report.get("risks") or [],
            "decisionsNeeded": legacy_report.get("decisionsNeeded")
            or legacy_report.get("decisions_needed")
            or [],
        }
    quality_issues: list[str] = []
    if status == "reported" and original_chars < min_chars:
        quality_issues.append("content_below_minimum")
    if original_chars > len(content):
        quality_issues.append("content_truncated")
    if status == "reported" and not normalized_evidence:
        quality_issues.append("evidence_not_supplied")
    return {
        "status": status,
        "content": content,
        "evidenceRefs": normalized_evidence,
        "signals": {
            key: [
                str(item).strip()
                for item in signals.get(key, [])
                if item is not None and str(item).strip()
            ]
            for key in ("blockers", "risks", "decisionsNeeded")
            if isinstance(signals.get(key), list)
        },
        "error": str(candidate.get("error") or "").strip() or None,
        "originalChars": original_chars,
        "publishedChars": len(content),
        "contentTruncated": original_chars > len(content),
        "lengthBelowMinimum": status == "reported" and original_chars < min_chars,
        "qualityStatus": "warning" if quality_issues else "passed",
        "qualityIssues": quality_issues,
    }


def extract_summary_markdown(payload: Any, *, max_chars: int = 4_000) -> str | None:
    candidate = _structured_candidate(payload)
    if candidate is not None:
        value = (
            candidate.get("summaryMarkdown")
            or candidate.get("summary_markdown")
            or candidate.get("content")
            or candidate.get("message")
        )
        if isinstance(value, str) and value.strip():
            return _truncate_text(value.strip(), max_chars)
    text = _output_text(payload)
    return _truncate_text(text, max_chars) if text else None


def _structured_candidate(payload: Any) -> dict[str, Any] | None:
    if isinstance(payload, dict):
        structured = payload.get("structured_output")
        if isinstance(structured, dict):
            # Multica's native-job result uses an execution envelope whose own
            # structured_output may wrap the agent's schema result once more.
            # Always prefer the innermost meaningful payload, while keeping the
            # outer envelope compatible with older execution-core responses.
            nested = _structured_candidate(structured)
            return nested or structured
        if any(
            key in payload
            for key in ("content", "displayText", "reportStatus", "summaryMarkdown")
        ):
            return payload
        report = payload.get("report")
        if isinstance(report, dict) and any(
            key in report for key in ("content", "status", "summaryMarkdown")
        ):
            return report
    text = _output_text(payload)
    return _parse_json_object(text) if text else None


def _output_text(payload: Any) -> str:
    if isinstance(payload, str):
        return payload.strip()
    if not isinstance(payload, dict):
        return ""
    for key in ("latest_comment", "stdout", "response", "output", "message"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _parse_json_object(text: str) -> dict[str, Any] | None:
    stripped = text.strip()
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", stripped, flags=re.DOTALL)
    if fence:
        stripped = fence.group(1).strip()
    candidates = [stripped]
    first = stripped.find("{")
    last = stripped.rfind("}")
    if 0 <= first < last:
        candidates.append(stripped[first:last + 1])
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except (TypeError, ValueError):
            continue
        if isinstance(value, dict):
            return value
    return None


def _truncate_text(value: str, max_chars: int) -> str:
    normalized = value.strip()
    if len(normalized) <= max_chars:
        return normalized
    return normalized[:max(1, max_chars - 1)].rstrip() + "…"


def _legacy_report_content(report: dict[str, Any]) -> str:
    if not report:
        return ""
    if report.get("noActivity") or report.get("no_activity"):
        return "指定时间范围内暂无相关工作进展。"
    sections = (
        ("已完成", report.get("completed")),
        ("进行中", report.get("inProgress", report.get("in_progress"))),
        ("下一步", report.get("nextActions", report.get("next_actions"))),
        ("阻塞", report.get("blockers")),
        ("风险", report.get("risks")),
        (
            "待决策",
            report.get("decisionsNeeded", report.get("decisions_needed")),
        ),
    )
    parts = [
        f"{label}：{'；'.join(str(item).strip() for item in values if str(item).strip())}"
        for label, values in sections
        if isinstance(values, list) and any(str(item).strip() for item in values)
    ]
    return "。".join(parts) + ("。" if parts else "")


__all__ = [
    "REPORT_ENVELOPE_VERSION",
    "execution_node_results",
    "extract_natural_report",
    "extract_summary_markdown",
    "natural_report_prompt",
    "natural_report_response_schema",
]
