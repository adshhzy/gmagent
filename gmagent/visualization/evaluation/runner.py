"""Run real projection and frontend helpers on fixture snapshots, offline."""
from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import subprocess
from time import perf_counter

from ..service import GroupStateGraphService
from .dataset import validate_dataset
from .metrics import DEFINITIONS, aggregate_metrics, check_thresholds, evaluate_checkpoint
from .study import evaluate_performance, evaluate_study


def fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def evaluator_hashes() -> dict:
    directory = Path(__file__).resolve().parent
    return {name: hashlib.sha256((directory / name).read_bytes()).hexdigest()
            for name in ("metrics.py", "dataset.py", "runner.py", "study.py")}


def checkpoints(dataset: dict):
    for case in dataset["cases"]:
        for point in case["checkpoints"]:
            # JSON tuple encoding is collision-free even when IDs contain '/'.
            yield json.dumps([case["id"], point["id"]], ensure_ascii=False, separators=(",", ":")), case, point


def observe_current(dataset: dict, *, code_root: Path, node_executable: str = "node") -> dict:
    """Gold is never passed to either projector or frontend process."""
    validate_dataset(dataset)
    service = GroupStateGraphService(cache_size=0)
    items = []
    projection_times = {}
    for key, _, point in checkpoints(dataset):
        before = fingerprint(point["snapshot"])
        start = perf_counter()
        graph = service.project(point["snapshot"], representation="workstreams", scope="all",
                                include_evidence=True, max_nodes=10000).model_dump(mode="json", by_alias=True)
        projection_times[key] = (perf_counter() - start) * 1000
        if fingerprint(point["snapshot"]) != before:
            raise RuntimeError("Projection mutated the evaluation input")
        items.append({"id": key, "graph": graph})
    command = [node_executable, "--experimental-default-type=module", str(code_root / "scripts" / "observe_visualization.mjs")]
    try:
        result = subprocess.run(command, input=json.dumps(items, ensure_ascii=False), text=True, encoding="utf-8",
                                capture_output=True, check=False, timeout=60, cwd=code_root)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Frontend observation exceeded the 60-second limit") from exc
    if result.returncode:
        raise RuntimeError(f"Frontend observation failed: {result.stderr.strip()}")
    observed = json.loads(result.stdout)
    if not isinstance(observed, list) or len(observed) != len(items):
        raise ValueError("Frontend observer returned an incomplete batch")
    by_id = {item["id"]: item for item in observed}
    if len(by_id) != len(items) or set(by_id) != {item["id"] for item in items}:
        raise ValueError("Frontend observer returned duplicate or mismatched ids")
    for item in items:
        item["observation"] = by_id[item["id"]]
        item["projectionMs"] = projection_times[item["id"]]
    source_files = [
        "gmagent/visualization/workstreams.py", "gmagent/visualization/state_adapter.py",
        "gmagent/visualization/business_state_readmodel.py", "gmagent/visualization/evidence_selection.py",
        "gmagent/visualization/business_history.py", "gmagent/visualization/evidence_availability.py",
        "gmagent/visualization/service.py", "gmagent/visualization/contracts.py",
        "gmagent/visualization/status_registry.py", "gmagent/visualization/identity.py",
        "web/workstream-brief.js", "web/workstream-layout.js", "web-src/workstream-card.js",
        "web/business-changes.js",
        "scripts/observe_visualization.mjs", "gmagent/visualization/evaluation/metrics.py",
        "gmagent/visualization/evaluation/dataset.py", "gmagent/visualization/evaluation/runner.py",
        "gmagent/visualization/evaluation/study.py", "scripts/evaluate_visualization.py",
    ]
    hashes = {name: hashlib.sha256((code_root / name).read_bytes()).hexdigest() for name in source_files}
    return {"schemaVersion": "1.0", "datasetId": dataset["datasetId"], "datasetSha256": fingerprint(dataset),
            "producer": "local_production_projection_and_frontend_helpers", "sourceHashes": hashes, "items": items}


def evaluate_observations(dataset: dict, observations: dict, *, thresholds: dict | None = None,
                          study_records: list | None = None, performance_records: list | None = None,
                          study_questions: dict | None = None) -> dict:
    validate_dataset(dataset)
    if observations.get("schemaVersion") != "1.0" or observations.get("datasetId") != dataset["datasetId"] or observations.get("datasetSha256") != fingerprint(dataset):
        raise ValueError("Observation dataset identity/hash mismatch; do not rescore against changed gold")
    items = observations.get("items")
    if not isinstance(items, list):
        raise ValueError("Observation items must be an array")
    by_id = {item["id"]: item for item in items}
    points = list(checkpoints(dataset))
    if len(by_id) != len(items) or set(by_id) != {key for key, _, _ in points}:
        raise ValueError("Observations must cover all checkpoints exactly once; partial batches are not scored")
    previous: dict[str, set[str]] = {}
    results = []
    for key, case, point in points:
        item = by_id[key]
        graph = item["graph"]
        if graph.get("groupKey") != point["snapshot"]["group"]["groupKey"]:
            raise ValueError(f"{key}: graph group identity mismatch")
        if graph.get("scope") != "all" or graph.get("representation") != "workstreams":
            raise ValueError(f"{key}: evaluation requires all-scope workstream graphs")
        if graph.get("stateToken") != GroupStateGraphService.state_token(point["snapshot"]):
            raise ValueError(f"{key}: graph snapshot state token mismatch")
        observation = item["observation"]
        if observation.get("id") != key:
            raise ValueError(f"{key}: reading-model observation id mismatch")
        evaluated = evaluate_checkpoint(point, graph, observation, previously_blocked=previous.get(case["id"], set()))
        previous.setdefault(case["id"], set()).update(g["id"] for g in point["gold"]["workstreams"] if g["blocker"]["active"])
        evaluated.update({"caseId": case["id"], "caseTitle": case["title"], "tags": case.get("tags", []),
                          "asOfMessageId": point["asOfMessageId"],
                          "localHelperTimingMs": {"projection": item.get("projectionMs"), **observation.get("timings", {})}})
        results.append(evaluated)
    metrics = aggregate_metrics(results)
    return {"schemaVersion": "1.0", "kind": "visualization_evaluation", "generatedAt": datetime.now(UTC).isoformat(),
            "datasetId": dataset["datasetId"], "datasetSha256": fingerprint(dataset), "provenance": dataset["provenance"],
            "producer": observations.get("producer", "external_observations"), "sourceHashes": observations.get("sourceHashes", {}),
            "evaluationSourceHashes": evaluator_hashes(),
            "caseCount": len(dataset["cases"]), "checkpointCount": len(results),
            "goldWorkstreamCount": sum(len(point["gold"]["workstreams"]) for _, _, point in points),
            "metrics": metrics, "metricDefinitions": DEFINITIONS, "checkpoints": results,
            "cases": [{"id": case["id"], "title": case["title"], "metrics": aggregate_metrics([r for r in results if r["caseId"] == case["id"]])} for case in dataset["cases"]],
            "thresholds": check_thresholds(metrics, thresholds) if thresholds is not None else {"status": "not_configured", "checks": []},
            "readingStudy": evaluate_study(study_records, questions=study_questions),
            "browserPerformance": evaluate_performance(performance_records),
            "externalInputHashes": {"studyRecords": fingerprint(study_records) if study_records is not None else None,
                                    "studyQuestions": fingerprint(study_questions) if study_questions is not None else None,
                                    "performanceRecords": fingerprint(performance_records) if performance_records is not None else None},
            "limitations": [
                "Synthetic, AI-authored draft annotations are not independent human validation or a production accuracy estimate.",
                "Typed exact-alias metrics are reproducible proxies; they do not grade unrestricted semantic paraphrases.",
                "A quote fallback is traceable but does not count as extraction of a typed owner, deadline or blocker.",
                "Input snapshots are fixtures, not a new live intent-recognition run. Gaps are not automatically attributed to an LLM.",
                "Attention and geometry use real frontend helpers, not browser screenshots, font rendering or measured human attention.",
                "Card content scores use full helper input strings. Headless text-layout proxies do not establish actual screen visibility or browser-font accuracy.",
                "Blocker reason coverage only measures displayed structured reasons, not the usefulness of quoted messages or dependency clues.",
                "Helper timings are local calculations, not first-paint/interaction latency. Human and browser metrics require separately collected observations.",
                "Checkpoint micro counts include repeated evolving workstreams; they are not independent statistical samples.",
                "Missing denominators are null, never 100%. No composite score hides critical errors.",
            ]}


LABELS = {
    "track_precision": "轨迹展示准确率", "track_recall": "轨迹展示召回率",
    "grouping_pair_precision": "记录聚合配对准确率", "grouping_pair_recall": "记录聚合配对召回率",
    "duplicate_membership_rate": "重复归属率", "evidence_assignment_precision": "证据归属准确率",
    "evidence_assignment_recall": "证据归属召回率", "unavailable_evidence_rate": "不可用证据泄出率",
    "evidence_text_integrity": "可读证据原文一致率",
    "structured_fact_coverage": "结构化事实覆盖率", "critical_fact_coverage": "关键事实覆盖率",
    "unsupported_assertion_rate": "未获黄金标注支持的断言率", "fact_evidence_coverage": "已覆盖事实的轨迹级证据覆盖率",
    "progress_accuracy": "业务进展准确率", "known_owner_accuracy": "已知负责人正确呈现率",
    "known_deadline_accuracy": "已知约定时间正确呈现率", "blocker_precision": "当前阻塞准确率",
    "blocker_recall": "当前阻塞召回率", "blocker_reason_coverage": "结构化阻塞原因展示覆盖率",
    "stale_blocker_rate": "过期阻塞误报率", "attention_hit_rate": "关注点命中率（阅读模型）",
    "summary_target_hit_rate": "摘要主目标命中率", "quote_fallback_rate": "原话兜底占比（描述项）",
    "quote_integrity": "原话兜底完整性", "card_overlap_rate": "环图卡片重叠率",
    "card_generic_attention_rate": "通用空泛卡片提示率（未终结卡片）",
    "card_key_fact_coverage": "卡片关键事实覆盖率（完整输入文本）",
    "evidence_ring_violation_rate": "内外环分离违规率", "dangling_edge_rate": "悬空边比例",
}


def markdown_report(report: dict) -> str:
    def cell(value):
        return str(value).replace("|", "\\|").replace("\n", " ")
    lines = ["# 脑图离线评测报告", "", f"数据集：`{report['datasetId']}`；{report['caseCount']} 个场景 / {report['checkpointCount']} 个时间检查点。", "",
             "构造型测试集、AI 草拟标注，待人工复核。以下为确定性代理指标，不是独立真实群聊准确率或用户研究结果。", "",
             f"阈值检查：**{report['thresholds']['status']}**。空分母显示 N/A，不视为通过。", "",
             "| 指标 | 数值 | 分子 / 分母 |", "| --- | ---: | ---: |"]
    for name, metric in report["metrics"].items():
        value = "N/A" if metric["value"] is None else f"{metric['value']:.2%}"
        lines.append(f"| {LABELS[name]} | {value} | {metric['numerator']} / {metric['denominator']} |")
    lines.extend(["", "## 阈值明细", ""])
    if not report["thresholds"]["checks"]:
        lines.append("未配置阈值；报告指标不等于发布验收通过。")
    for check in report["thresholds"]["checks"]:
        lines.append(f"- {LABELS[check['metric']]}：`{check['status']}`，目标 {'≤' if check['direction'] == 'lower' else '≥'} {check['target']:.2%}。")
    lines.extend(["", "## 逐检查点问题", "", "未定位到输入中的精确值时标为未确定，需检查识别输入或标注；不能自动归因于模型。", ""])
    for result in report["checkpoints"]:
        lines.extend([f"### {cell(result['caseTitle'])} · {cell(result['checkpointId'])}", ""])
        if not result["failures"] and not result["unmatchedWorkstreams"]:
            lines.append("没有发现本评测契约定义的内容缺口；不代表所有质量维度通过。")
        for failure in result["failures"]:
            lines.append(f"- `{failure['type']}`：{cell(json.dumps(failure, ensure_ascii=False))}")
        if result["unmatchedWorkstreams"]:
            lines.append(f"- 未匹配轨迹：{cell(', '.join(result['unmatchedWorkstreams']))}")
        if result["unexpectedNodes"]:
            lines.append(f"- 多余轨迹节点：{cell(', '.join(result['unexpectedNodes']))}")
        for name in ("card_overlap_rate", "evidence_ring_violation_rate", "dangling_edge_rate", "unavailable_evidence_rate"):
            metric = result["metrics"][name]
            if metric["numerator"]:
                lines.append(f"- {LABELS[name]}：{metric['numerator']} / {metric['denominator']}。")
        lines.append("")
    lines.extend(["## 用户实验与真实浏览器性能", "", f"用户实验：`{report['readingStudy']['status']}`；真实浏览器性能：`{report['browserPerformance']['status']}`。", "",
                  "未提供观测数据时不生成准确率、节时率或浏览器 P95。JSON 中保留全部统计、分母和计算定义。", "", "## 解释边界", ""])
    lines.extend(f"- {limitation}" for limitation in report["limitations"])
    return "\n".join(lines) + "\n"
