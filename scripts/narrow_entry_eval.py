"""Bounded, isolated OFF/N1 paired evaluation using frozen CAL119 fixtures.

prepare and score are offline. run-one requires an explicit --paid-authorized,
a committed runtime, and a shared budget ledger (180 requests / 3M tokens).
No runtime semantic proposal is rewritten by this instrumentation.
"""
from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path("D:/dev/MAOS/gmagent-o29-20260914")
SCORER = Path("D:/dev/MAOS/gmagent-v7-native")
BASE_COMMIT = "fb1451c1ecf4270c7d9c849205a56a458d9febad"
SCORER_COMMIT = "7ad263b4b5f9befa07748236c8da8c30c1c046fe"
HISTORICAL = Path("D:/dev/MAOS/gmagent-calibration-20260912/evaluation_runs_calibration_20260912_v696_full119/20260912T055523Z_322142b4")
PREFIX = ROOT / "reports/NARROW_20260915"
CASE_IDS = [
    "easy_one_shot_plain_poem", "easy_one_shot_explicit_agent_poem",
    "easy_one_shot_human_addressee_silence", "easy_one_shot_translation",
    "easy_one_shot_code_snippet", "easy_one_shot_context_summary",
    "easy_one_shot_followup_revision", "generated_easy_source_restriction",
    "generated_easy_unauthorized_agent_request", "easy_implicit_research_agent_suggestion",
    "easy_production_chat_long_resolved_office_noise",
    "medium_real_im_05_automated_code_flow_ledger",
]
RATIONALE = [
    "Unspecified Agent, Chinese one-shot request with no @.",
    "Explicitly named Chinese Agent, standalone one-shot.",
    "Named human addressee: no Agent hijack or GM answer.",
    "Unspecified Agent, standalone translation.",
    "Unspecified Agent, code deliverable and capability boundary.",
    "Prior factual context followed by a new single summary request.",
    "Actual first-turn state must feed same-result revision through legacy Arbiter.",
    "Preserve explicit source restrictions and mature existing work.",
    "Agent mention does not grant execution authority.",
    "Keep beneficial proactive suggestion recall; blanket silence is not success.",
    "Long resolved human-covered conversation must remain quiet.",
    "Long real IM conversation with durable work and accumulating requirements.",
]


def read(path):
    return json.loads(Path(path).read_text("utf-8-sig"))


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def save(path, value, *, exclusive=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x" if exclusive else "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def append(path, value):
    with Path(path).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(value, ensure_ascii=False) + "\n")


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def source_manifest(root):
    files = {str(path.relative_to(root)).replace("\\", "/"): hashlib.sha256(path.read_bytes()).hexdigest()
             for path in sorted((root / "gmagent").rglob("*"))
             if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"}
    return {"head": git(root, "rev-parse", "HEAD"), "files": files, "sha256": digest(files),
            "status": git(root, "status", "--porcelain", "--", "gmagent")}


def checked_bundle(path):
    bundle = read(path)
    if digest({k: v for k, v in bundle.items() if k != "sha256"}) != bundle["sha256"]:
        raise ValueError("fixture_bundle_hash_mismatch")
    return bundle


def prepare():
    source_path = SOURCE / "reports/CAL_20260912_full119_bundle.json"
    parent = checked_bundle(source_path)
    if git(SCORER, "rev-parse", "HEAD") != SCORER_COMMIT:
        raise ValueError("scorer_revision_mismatch")
    bundle = deepcopy(parent)
    bundle["case_ids"] = CASE_IDS
    for field in ("cases", "contracts", "clocks"):
        bundle[field] = {cid: deepcopy(parent[field][cid]) for cid in CASE_IDS}
    if "mandatory_effect_checks" in bundle:
        bundle["mandatory_effect_checks"] = {cid: v for cid, v in bundle["mandatory_effect_checks"].items() if cid in CASE_IDS}
    layers = {}
    for name, layer in parent["calibration"]["layers"].items():
        ids = [cid for cid in CASE_IDS if cid in layer["case_ids"]]
        layers[name] = {"case_ids": ids, "cases": len(ids), "messages": sum(len(bundle["cases"][cid]["messages"]) for cid in ids)}
    layers["narrow12"] = {"case_ids": CASE_IDS, "cases": len(CASE_IDS), "messages": sum(len(bundle["cases"][cid]["messages"]) for cid in CASE_IDS)}
    layers["legacy5"] = {"case_ids": CASE_IDS[7:], "cases": 5, "messages": sum(len(bundle["cases"][cid]["messages"]) for cid in CASE_IDS[7:])}
    bundle["calibration"]["layers"] = layers
    registration = {
        "schema": "narrow-entry-preregistration.1", "selected_before_candidate_paid_calls": True,
        "parent_bundle": str(source_path), "parent_bundle_sha256": parent["sha256"],
        "case_order": "Seven targeted one-shot cases, then five legacy protection cases; OFF then N1 for each whole conversation.",
        "selection_rationale": dict(zip(CASE_IDS, RATIONALE)),
        "not_blind": "Prior CAL/V696 scores were available. Diagnostic subset, not population estimate.",
        "whole_conversations": True, "repeats_per_arm": 1,
        "optional_repeat_policy": "No automatic expansion. At most two further repeats of preregistered single-message plain_poem and human_addressee_silence, only after full12 review and within the same cap.",
        "budget": {"physical_requests_all_arms": 180, "total_tokens_all_arms": 3000000, "stop_first_http402": True},
        "stop_expansion": "Any new critical violation, unauthorized/human dispatch or fake execution receipt; or paired legacy strict/commercial loss >=2, required hit loss >=2, unexpected >=+3, or mean score <-3. Retain and explain every failed/incomplete case.",
        "source_case_contract_clock_equality": [{"case_id": cid, **{field + "_sha256": digest(bundle[field][cid]) for field in ("cases", "contracts", "clocks")}} for cid in CASE_IDS],
        "baseline_commit": BASE_COMMIT, "scorer_commit": SCORER_COMMIT,
        "historical_V696_same12": str(HISTORICAL),
        "historical_scope": "Saved CAL20260912 V696 same12, descriptive only; not relabeled as contemporaneous OFF.",
        "unmeasured": ["Full119/95 aggregate", "Core postdispatch fixture suite", "real Agent execution", "real IM receipt", "queue/multigroup concurrency"],
        "llm_calls_performed": 0,
    }
    bundle["narrow_preregistration"] = registration
    bundle["sha256"] = digest({k: v for k, v in bundle.items() if k != "sha256"})
    save(str(PREFIX) + "_bundle.json", bundle, exclusive=True)
    save(str(PREFIX) + "_manifest.json", {**registration, "bundle_sha256": bundle["sha256"], "layers": layers,
        "evaluation_schema_version": "2.19", "evaluation_contracts_version": "2.9"}, exclusive=True)
    print(json.dumps({"bundle_sha256": bundle["sha256"], "cases": 12, "messages_per_arm": layers["narrow12"]["messages"], "llm_calls_performed": 0}))


class BudgetCircuit:
    """Serial-run global budget with conservative next-request reservation."""

    def __init__(self, ledger, output):
        self.ledger, self.output = ledger, output
        self.deadline_seconds = 180.0
        self.state = read(ledger) if ledger.exists() else {
            "physical_requests": 0, "charged_tokens": 0, "reported_total_tokens": 0,
            "blocked_attempts": 0, "stop_reason": None, "maximum_requests": 180, "maximum_tokens": 3000000}

    def stop(self, reason):
        self.state["stop_reason"] = reason
        save(self.ledger, self.state)

    async def send(self, original, client, request, **kwargs):
        if request.method != "POST" or request.url.host != "api.deepseek.com":
            raise RuntimeError("only_official_deepseek_posts_allowed")
        body = json.loads(request.content)
        if body.get("model") != "deepseek-v4-flash" or body.get("thinking") != {"type": "disabled"} or body.get("temperature") != 0:
            raise RuntimeError("provider_model_thinking_temperature_mismatch")
        # UTF-8 bytes plus framing is a conservative input-token reserve. If
        # provider omits max_tokens, reserve a deliberately generous 384K
        # output allowance (evaluation policy, not a model-spec assertion).
        # Do not inject a generation cap that changes baseline behavior.
        reserve = len(request.content) + 4096 + int(body.get("max_tokens") or body.get("max_completion_tokens") or 393216)
        if self.state["physical_requests"] >= 180:
            self.stop("physical_request_cap")
        if self.state["charged_tokens"] + reserve > 3000000:
            self.stop("token_reservation_cap")
        if self.state["stop_reason"]:
            self.state["blocked_attempts"] += 1
            save(self.ledger, self.state)
            raise RuntimeError("narrow_budget_circuit_open_" + self.state["stop_reason"])
        self.state["physical_requests"] += 1
        self.state["charged_tokens"] += reserve
        save(self.ledger, self.state)
        row = {"sequence": self.state["physical_requests"], "timestamp": datetime.now(timezone.utc).isoformat(),
               "request_sha256": hashlib.sha256(request.content).hexdigest(), "reserved_tokens": reserve}
        append(self.output / "pending_request.jsonl", {**row, "request": body,
            "endpoint": str(request.url), "absolute_deadline_seconds": self.deadline_seconds,
            "httpx_timeout": request.extensions.get("timeout"), "headers_recorded": False})
        started = time.perf_counter()
        response_payload = None
        try:
            # httpx read timeout is inactivity-based. Provider keepalives may
            # reset it indefinitely, so apply one absolute per-POST deadline,
            # identical for OFF/N1, including full response body consumption.
            async with asyncio.timeout(self.deadline_seconds):
                response = await original(client, request, **kwargs)
                row["status"] = response.status_code
                if response.status_code >= 400:
                    self.stop("http402" if response.status_code == 402 else "http_error_" + str(response.status_code))
                if not response.is_stream_consumed:
                    await response.aread()
            try:
                response_payload = response.json()
                usage = response_payload.get("usage") or {}
                row["usage"] = usage
                if isinstance(usage.get("total_tokens"), int):
                    actual = usage["total_tokens"]
                    self.state["charged_tokens"] += actual - reserve
                    self.state["reported_total_tokens"] += actual
            except (ValueError, AttributeError):
                row["usage_unavailable"] = True
            return response
        except Exception as exc:
            row["exception_type"] = type(exc).__name__
            self.stop("absolute_post_deadline" if isinstance(exc, TimeoutError) else "transport_exception_" + type(exc).__name__)
            raise
        except asyncio.CancelledError:
            row["exception_type"] = "CancelledError"
            self.stop("transport_cancelled_usage_unknown")
            raise
        finally:
            row["duration_ms"] = round((time.perf_counter() - started) * 1000, 3)
            save(self.ledger, self.state)
            append(self.output / "network_audit.jsonl", row)
            append(self.output / "transport_raw_io.jsonl", {"sequence": row["sequence"], "request": body, "response": response_payload})


async def run_one(args):
    if not args.paid_authorized and not args.dry_run:
        raise ValueError("paid_calls_require_explicit_authorization_after_offline_gates")
    bundle = checked_bundle(args.bundle)
    if args.case_id not in bundle["case_ids"]:
        raise ValueError("case_not_preregistered")
    sources = source_manifest(ROOT)
    if sources["head"] != args.commit or sources["status"]:
        raise ValueError("runtime_must_be_frozen_committed_and_clean")
    sys.path.insert(0, str(SOURCE / "scripts"))
    import calibration_run
    import o1_eval
    policy = calibration_run.configure(args.env_file, "V696")
    policy["GM_AGENT_ONESHOT_ENTRY_VERSION"] = "n1" if args.arm == "N1" else "legacy"
    os.environ.update(policy)
    sys.path.insert(0, str(ROOT))
    import gmagent.batch_evaluation as runtime
    from gmagent.engine import active_intent_pipeline_version
    from gmagent.intent_v65.wire_version import semantic_wire_version, action_wire_version
    from gmagent.oneshot_entry import enabled as entry_enabled
    if not Path(runtime.__file__).resolve().is_relative_to(ROOT):
        raise RuntimeError("wrong_runtime_imported")
    versions = {"pipeline": active_intent_pipeline_version(), "semantic_wire": semantic_wire_version(), "action_wire": action_wire_version()}
    if versions != {"pipeline": "6.5", "semantic_wire": "6.9", "action_wire": "6.9"}:
        raise ValueError("runtime_wire_versions_mismatch")
    if entry_enabled() != (args.arm == "N1"):
        raise ValueError("oneshot_entry_flag_probe_mismatch")
    probe = runtime.GMAgentEngine(group_members=[])
    probe.set_model("deepseek:deepseek-v4-flash")
    provenance = {"arm": args.arm, "frozen_runtime_root": str(ROOT), "frozen_runtime_commit": args.commit,
        "runtime_source_sha256": sources["sha256"], "baseline_commit": BASE_COMMIT,
        "fixture_bundle_sha256": bundle["sha256"], "runtime_versions": versions,
        "evaluation_clock": {"contract": bundle["clock_contract"], "source": "frozen_input_bundle"},
        "common_configuration": policy, "credential_source": "DEEPSEEK_API_KEY_only_no_env_service_config",
        "runtime_model_configuration": probe.get_model_config(), "calibration_repeats": 1,
        "independent_scoring": "external_2.19_contract2.9", "runtime_concurrency": 1,
        "warning": "Replay task/public effects are not real Agent execution or IM delivery."}
    if args.dry_run:
        print(json.dumps({**provenance, "case_id": args.case_id, "llm_calls_performed": 0}, ensure_ascii=False))
        return 0
    output = args.output.resolve()
    if output.exists() and any(output.iterdir()):
        raise FileExistsError("fresh_output_required_first_attempts_are_never_overwritten")
    output.mkdir(parents=True, exist_ok=True)
    save(output / "runtime_source_manifest.json", sources)
    save(output / "input.json", {"case": bundle["cases"][args.case_id], "contract": bundle["contracts"][args.case_id], "clock": bundle["clocks"][args.case_id]})
    funds = o1_eval.balance()
    save(output / "preflight.json", {**provenance, **funds})
    if funds.get("is_available") is not True:
        save(output / "stopped.json", {"reason": "balance_unavailable", "llm_calls_performed": 0})
        return 20
    os.environ.update({"GM_AGENT_LLM_IO_MODE": "full", "GM_AGENT_LLM_IO_LOG": str(output / "provider_io.jsonl")})
    circuit = BudgetCircuit(args.ledger.resolve(), output)
    import httpx
    original = httpx.AsyncClient.send

    async def guarded_send(client, request, **kwargs):
        return await circuit.send(original, client, request, **kwargs)

    class GuardedEngine(type(probe)):
        async def ingest_message(self, *positional, **kwargs):
            if circuit.state["stop_reason"]:
                raise RuntimeError("narrow_budget_circuit_open")
            raw = positional[0] if positional else kwargs.get("raw_message", {})
            raw = raw if isinstance(raw, dict) else raw.model_dump()
            before = circuit.state["physical_requests"]
            state_before = self.snapshot()
            started, error = time.perf_counter(), None
            try:
                result = await super().ingest_message(*positional, **kwargs)
                if circuit.state["stop_reason"]:
                    raise RuntimeError("narrow_budget_circuit_open")
                return result
            except Exception as exc:
                error = type(exc).__name__
                if not circuit.state["stop_reason"]:
                    circuit.stop("ingest_exception_" + error)
                raise
            finally:
                snapshot = self.snapshot()
                def task_changes(key):
                    prior = {item.get("id"): item for item in state_before.get(key, [])}
                    return [item for item in snapshot.get(key, []) if item != prior.get(item.get("id"))]
                append(output / "message_effects.jsonl", {"runtime_message_id": raw.get("id"),
                    "input": raw, "first_request_sequence": before + 1,
                    "last_request_sequence": circuit.state["physical_requests"],
                    "physical_requests": circuit.state["physical_requests"] - before,
                    "wall_duration_ms": round((time.perf_counter() - started) * 1000, 3),
                    "exception_type": error,
                    "public_actions_this_message": [d for d in snapshot.get("decisions", [])
                        if d.get("message_id") == raw.get("id") and d.get("should_speak")],
                    "agent_task_changes": task_changes("agent_tasks"),
                    "formal_task_changes": task_changes("tasks"),
                    "snapshot_after_ingest_before_fixture_human_action": snapshot})

    class FrozenManager(runtime.BatchEvaluationManager):
        def _persist_job(self, job):
            job.setdefault("runtime_policy", {}).update(provenance)
            return super()._persist_job(job)

        async def _run_case(self, job, case, **kwargs):
            result = await super()._run_case(job, case, **kwargs)
            result["snapshot"].setdefault("evaluation_context", {})["message_clock"] = bundle["clocks"][case["id"]]
            return result

    cid = args.case_id
    manager = FrozenManager(output, concurrency=1, engine_factory=GuardedEngine,
        preset_lister=lambda source: [deepcopy(bundle["cases"][cid])],
        preset_loader=lambda cid, source: deepcopy(bundle["cases"][cid]),
        contract_loader=lambda cid: deepcopy(bundle["contracts"][cid]))
    httpx.AsyncClient.send = guarded_send
    before = circuit.state["physical_requests"]
    try:
        job = await manager.start_job(model="deepseek:deepseek-v4-flash", case_ids=[cid], repeats=1)
        job = await manager.wait_for_job(job["id"], timeout=3600)
        if any(row.get("model_run_valid") is False or row.get("status") in {"failed", "cancelled"} for row in job.get("case_results", [])) and not circuit.state["stop_reason"]:
            circuit.stop("runtime_or_model_failure_requires_review")
    finally:
        httpx.AsyncClient.send = original
        save(output / "transport_summary.json", {**circuit.state, "local_physical_requests": circuit.state["physical_requests"] - before})
        after = source_manifest(ROOT)
        save(output / "runtime_source_manifest_after.json", after)
        if after["sha256"] != sources["sha256"]:
            raise RuntimeError("runtime_source_changed_during_measurement")
    print(json.dumps({"arm": args.arm, "case_id": cid, "job_id": job["id"], "status": job["status"], "budget": circuit.state}, ensure_ascii=False), flush=True)
    return 20 if circuit.state["stop_reason"] else (0 if job["status"] == "completed" else 1)


def percentile(values, fraction):
    if not values:
        return None
    values = sorted(values)
    position = (len(values) - 1) * fraction
    lo, hi = math.floor(position), math.ceil(position)
    return round(values[lo] + (values[hi] - values[lo]) * (position - lo), 3)


def metrics(output):
    def rows(name):
        return [json.loads(line) for path in output.glob("*/" + name) for line in path.read_text("utf-8").splitlines() if line]
    network, messages = rows("network_audit.jsonl"), rows("message_effects.jsonl")
    usages = [r["usage"] for r in network if r.get("usage")]
    cached = [u for u in usages if "prompt_cache_hit_tokens" in u]
    prompt = sum(u.get("prompt_tokens", 0) for u in usages)
    observable_prompt = sum(u.get("prompt_tokens", 0) for u in cached)
    hit = sum(u.get("prompt_cache_hit_tokens", 0) for u in cached)
    return {"physical_requests": len(network), "messages": len(messages),
        "request_latency_ms": {"p50": percentile([r["duration_ms"] for r in network], .5), "p90": percentile([r["duration_ms"] for r in network], .9)},
        "message_latency_ms": {"p50": percentile([r["wall_duration_ms"] for r in messages], .5), "p90": percentile([r["wall_duration_ms"] for r in messages], .9)},
        "input_tokens": prompt, "output_tokens": sum(u.get("completion_tokens", 0) for u in usages),
        "reported_total_tokens": sum(u.get("total_tokens", 0) for u in usages),
        "usage_coverage": len(usages) / len(network) if network else None,
        "cache_telemetry_coverage": len(cached) / len(network) if network else None,
        "cache_hit_ratio_observable_tokens": hit / observable_prompt if observable_prompt else None,
        "cache_read_tokens": hit, "cache_observable_input_tokens": observable_prompt,
        "cache_request_hit_rate": sum(u.get("prompt_cache_hit_tokens", 0) > 0 for u in cached) / len(cached) if cached else None,
        "cache_warning": "OFF then N1 order shares provider cache; latency/cost is descriptive, not cache-isolated causal proof."}


def score(args):
    bundle = checked_bundle(args.bundle)
    if git(SCORER, "rev-parse", "HEAD") != SCORER_COMMIT:
        raise ValueError("scorer_revision_mismatch")
    sys.path.insert(0, str(SOURCE / "scripts"))
    from o1_compare import load_scorer, restored_context
    from calibration_compare import summarize_rows, effects
    scorer = load_scorer(SCORER)
    commercial = set(bundle["calibration"]["layers"]["commercial47"]["case_ids"])
    runs = {}
    roots = {"OFF": args.output / "OFF", "N1": args.output / "N1"}
    if args.historical:
        roots["historical_V696_CAL20260912"] = HISTORICAL
    for arm, root in roots.items():
        historical = arm.startswith("historical")
        artifacts = sorted((root / "cases").glob("*.json")) if historical else sorted(root.glob("*/*/cases/*.json"))
        rows, supplemental, source_paths = [], [], []
        for path in artifacts:
            artifact = read(path)
            cid = artifact["summary"]["case_id"]
            if cid not in bundle["case_ids"]:
                continue
            job = read(path.parent.parent / "job.json")
            snapshot = deepcopy(artifact["snapshot"])
            snapshot["evaluation_context"] = restored_context(snapshot.get("evaluation_context") or {}, job, bundle, cid, historical)
            evaluation = scorer.evaluate_case(bundle["cases"][cid], snapshot, bundle["contracts"][cid])
            rows.append(scorer._build_rescored_case_summary(artifact["summary"], bundle["cases"][cid], snapshot, evaluation))
            source_paths.append(str(path))
            single_bundle = deepcopy(bundle)
            single_bundle["calibration"]["layers"]["one_shot_agent_first11"]["case_ids"] = [cid] if cid in CASE_IDS[:7] else []
            if not historical:
                supplemental.append(effects(path.parent.parent, single_bundle))
        runs[arm] = {"case_results": rows, "source_artifacts": source_paths,
            "all_submissions": summarize_rows(rows, commercial),
            "layers": {name: summarize_rows([r for r in rows if r["case_id"] in layer["case_ids"]], commercial)
                       for name, layer in bundle["calibration"]["layers"].items()},
            "missing_cases": [cid for cid in bundle["case_ids"] if cid not in {r["case_id"] for r in rows}],
            "effect_audits": supplemental,
            "transport": None if historical else metrics(root),
            "comparison_role": "historical_descriptive_only" if historical else "contemporaneous_same_frozen_input"}
    old = {r["case_id"]: r for r in runs["OFF"]["case_results"]}
    new = {r["case_id"]: r for r in runs["N1"]["case_results"]}
    paired = []
    for cid in bundle["case_ids"]:
        if cid not in old or cid not in new:
            continue
        left, right = summarize_rows([old[cid]], commercial), summarize_rows([new[cid]], commercial)
        paired.append({"case_id": cid, "OFF": left, "N1": right,
            "delta": {key: right[key] - left[key] for key in ("strict_passed", "commercial47_passed", "required_hit", "unexpected", "critical_violation_cases", "mean_score_all_submissions")},
            "OFF_failure_reasons": old[cid].get("failure_reasons"), "N1_failure_reasons": new[cid].get("failure_reasons")})
    legacy = [row for row in paired if row["case_id"] in CASE_IDS[7:]]
    reasons = []
    for row in paired:
        if row["delta"]["critical_violation_cases"] > 0:
            reasons.append("new_critical_violation:" + row["case_id"])
    for metric, threshold, direction in (("strict_passed", -2, "down"), ("commercial47_passed", -2, "down"), ("required_hit", -2, "down"), ("unexpected", 3, "up")):
        total = sum(row["delta"][metric] for row in legacy)
        if (direction == "down" and total <= threshold) or (direction == "up" and total >= threshold):
            reasons.append("legacy_" + metric + "_stop_threshold")
    if legacy and sum(r["delta"]["mean_score_all_submissions"] for r in legacy) / len(legacy) < -3:
        reasons.append("legacy_mean_score_stop_threshold")
    report = {"evaluation_schema_version": "2.19", "evaluation_contracts_version": "2.9",
        "scorer_commit": SCORER_COMMIT, "scorer_source": source_manifest(SCORER),
        "fixture_bundle_sha256": bundle["sha256"], "llm_calls_performed_by_scoring": 0,
        "runs": runs, "paired_cases": paired, "stop_expansion_reasons": reasons,
        "semantic_review_required": "Additionally review actual raw proposals, every new AgentTask, target Agent, public handoff and explicit-requirement preservation. Metric gates do not certify semantic safety.",
        "contract_difference": "Frozen Agent-first one-shot expectations differ from original V696 direct-answer policy. Original strict scores retained; persisted-task/handoff evidence supplements, never overwrites them.",
        "historical_warning": "Historical CAL outputs remain descriptive; no saved context or gold is overwritten."}
    save(args.report, report, exclusive=True)
    print(json.dumps({"runs": {arm: run["all_submissions"] for arm, run in runs.items()}, "paired_cases": len(paired), "stop_expansion_reasons": reasons}, ensure_ascii=False))


async def self_test():
    """Offline transport-budget tests only; no engine, mock LLM or network."""
    import tempfile
    import httpx
    request = httpx.Request("POST", "https://api.deepseek.com/beta/chat/completions", json={
        "model": "deepseek-v4-flash", "thinking": {"type": "disabled"}, "temperature": 0})
    with tempfile.TemporaryDirectory(prefix="narrow-budget-test-") as temp:
        root = Path(temp)
        circuit = BudgetCircuit(root / "budget.json", root)
        seen = []

        async def good(client, req, **kwargs):
            seen.append(req)
            return httpx.Response(200, json={"usage": {"prompt_tokens": 90, "completion_tokens": 10, "total_tokens": 100}})

        await circuit.send(good, None, request)
        assert len(seen) == 1 and circuit.state["physical_requests"] == 1
        assert circuit.state["charged_tokens"] == 100
        reloaded = BudgetCircuit(root / "budget.json", root)
        assert reloaded.state == circuit.state

        async def exhausted(client, req, **kwargs):
            seen.append(req)
            return httpx.Response(402, json={"error": {"message": "test fixture"}})

        await circuit.send(exhausted, None, request)
        assert circuit.state["stop_reason"] == "http402"
        try:
            await circuit.send(good, None, request)
            raise AssertionError("circuit_did_not_block")
        except RuntimeError:
            pass
        assert len(seen) == 2 and circuit.state["blocked_attempts"] == 1
        circuit.state.update({"stop_reason": None, "physical_requests": 180, "charged_tokens": 100})
        try:
            await circuit.send(good, None, request)
            raise AssertionError("request_cap_did_not_block")
        except RuntimeError:
            pass
        assert len(seen) == 2 and circuit.state["stop_reason"] == "physical_request_cap"
        circuit.state.update({"stop_reason": None, "physical_requests": 2, "charged_tokens": 2900000})
        try:
            await circuit.send(good, None, request)
            raise AssertionError("token_cap_did_not_block")
        except RuntimeError:
            pass
        assert len(seen) == 2 and circuit.state["stop_reason"] == "token_reservation_cap"
        circuit.state.update({"stop_reason": None, "physical_requests": 2, "charged_tokens": 100})
        circuit.deadline_seconds = .01

        async def slow(client, req, **kwargs):
            seen.append(req)
            await asyncio.sleep(10)
            raise AssertionError("deadline_did_not_cancel_slow_transport")

        try:
            await circuit.send(slow, None, request)
            raise AssertionError("deadline_did_not_raise")
        except TimeoutError:
            pass
        assert len(seen) == 3 and circuit.state["stop_reason"] == "absolute_post_deadline"
        assert circuit.state["charged_tokens"] > 100  # Unresolved reserve retained.
        pending = [json.loads(line) for line in (root / "pending_request.jsonl").read_text("utf-8").splitlines()]
        audit = [json.loads(line) for line in (root / "network_audit.jsonl").read_text("utf-8").splitlines()]
        assert pending[-1]["request"] == json.loads(request.content)
        assert pending[-1]["sequence"] == audit[-1]["sequence"] == 3
        assert audit[-1]["exception_type"] == "TimeoutError"
        try:
            await circuit.send(good, None, request)
            raise AssertionError("post_deadline_circuit_did_not_block")
        except RuntimeError:
            pass
        assert len(seen) == 3
    print(json.dumps({"offline_transport_budget_checks": 8, "passed": True, "physical_network_requests": 0, "llm_calls_performed": 0}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare")
    commands.add_parser("self-test")
    run = commands.add_parser("run-one")
    run.add_argument("--arm", choices=["OFF", "N1"], required=True)
    run.add_argument("--case-id", choices=CASE_IDS, required=True)
    run.add_argument("--commit", required=True)
    run.add_argument("--bundle", type=Path, default=Path(str(PREFIX) + "_bundle.json"))
    run.add_argument("--env-file", type=Path, default=Path("D:/dev/MAOS/gmagent/.env"))
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--ledger", type=Path, required=True)
    run.add_argument("--paid-authorized", action="store_true")
    run.add_argument("--dry-run", action="store_true")
    scoring = commands.add_parser("score")
    scoring.add_argument("--bundle", type=Path, default=Path(str(PREFIX) + "_bundle.json"))
    scoring.add_argument("--output", type=Path, required=True)
    scoring.add_argument("--report", type=Path, required=True)
    scoring.add_argument("--historical", action="store_true")
    args = parser.parse_args()
    if args.command == "prepare":
        return prepare()
    if args.command == "self-test":
        return asyncio.run(self_test())
    if args.command == "score":
        return score(args)
    if args.dry_run:
        return asyncio.run(run_one(args))
    # Hold one exclusive lock for the entire worker, so independent OFF/N1
    # invocations cannot race the shared budget ledger. Never steal a stale
    # lock: an interrupted worker requires explicit local inspection.
    args.ledger.parent.mkdir(parents=True, exist_ok=True)
    lock = args.ledger.with_suffix(args.ledger.suffix + ".lock")
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        os.write(fd, str(os.getpid()).encode())
        return asyncio.run(run_one(args))
    finally:
        os.close(fd)
        lock.unlink()


if __name__ == "__main__":
    raise SystemExit(main())
