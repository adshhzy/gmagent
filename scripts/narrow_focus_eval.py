"""Independent frozen focus evaluation; never edits runtime or old ledgers.

Reuses narrow_entry_eval.run_one for continuous-state replay and raw evidence.
The new budget and scoring adapter remove the historical 12-case assumptions.
All prepare/score/self-test operations are offline; run-one requires opt-in.
"""
from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import time

import narrow_entry_eval as legacy

MAX_REQUESTS = 400
MAX_TOKENS = 4_000_000


class FocusBudgetCircuit(legacy.BudgetCircuit):
    """Separate run identity; old stopped budgets can never be reset/imported."""

    def __init__(self, ledger, output, *, run_id, bundle_sha256):
        self.ledger, self.output = ledger, output
        self.deadline_seconds = 180.0
        identity = {"schema": "narrow-focus-budget.1", "run_id": run_id,
                    "bundle_sha256": bundle_sha256,
                    "maximum_requests": MAX_REQUESTS, "maximum_tokens": MAX_TOKENS}
        if ledger.exists():
            self.state = legacy.read(ledger)
            if any(self.state.get(key) != value for key, value in identity.items()):
                raise ValueError("focus_budget_identity_or_caps_mismatch_no_old_ledger_reuse")
        else:
            self.state = {**identity, "physical_requests": 0, "charged_tokens": 0,
                          "reported_total_tokens": 0, "blocked_attempts": 0,
                          "stop_reason": None}

    def stop(self, reason):
        # This new diagnostic round preserves model-invalid submissions but
        # continues other complete fixtures. No semantic refusal is bypassed.
        # Transport, ingest/runtime exceptions and budget failures still stop.
        if reason == "runtime_or_model_failure_requires_review":
            self.state.setdefault("review_events", []).append({
                "reason": reason, "output": str(self.output),
                "timestamp": datetime.now(timezone.utc).isoformat()})
            legacy.save(self.ledger, self.state)
            return
        super().stop(reason)

    async def send(self, original, client, request, **kwargs):
        if request.method != "POST" or request.url.host != "api.deepseek.com":
            raise RuntimeError("only_official_deepseek_posts_allowed")
        body = json.loads(request.content)
        if (body.get("model") != "deepseek-v4-flash"
                or body.get("thinking") != {"type": "disabled"}
                or body.get("temperature") != 0):
            raise RuntimeError("provider_model_thinking_temperature_mismatch")
        # Identical reservation policy/deadline to the historical harness.
        # No generation cap or runtime request field is injected or rewritten.
        reserve = len(request.content) + 4096 + int(
            body.get("max_tokens") or body.get("max_completion_tokens") or 393216)
        if not self.state["stop_reason"]:
            if self.state["physical_requests"] >= MAX_REQUESTS:
                self.stop("physical_request_cap")
            elif self.state["charged_tokens"] + reserve > MAX_TOKENS:
                self.stop("token_reservation_cap")
        if self.state["stop_reason"]:
            self.state["blocked_attempts"] += 1
            legacy.save(self.ledger, self.state)
            raise RuntimeError("focus_budget_circuit_open_" + self.state["stop_reason"])
        self.state["physical_requests"] += 1
        self.state["charged_tokens"] += reserve
        legacy.save(self.ledger, self.state)
        row = {"sequence": self.state["physical_requests"],
               "timestamp": datetime.now(timezone.utc).isoformat(),
               "request_sha256": hashlib.sha256(request.content).hexdigest(),
               "reserved_tokens": reserve}
        legacy.append(self.output / "pending_request.jsonl", {**row, "request": body,
            "endpoint": str(request.url), "absolute_deadline_seconds": self.deadline_seconds,
            "httpx_timeout": request.extensions.get("timeout"), "headers_recorded": False})
        started, response_payload = time.perf_counter(), None
        try:
            async with asyncio.timeout(self.deadline_seconds):
                response = await original(client, request, **kwargs)
                row["status"] = response.status_code
                if response.status_code >= 400:
                    self.stop("http402" if response.status_code == 402
                              else "http_error_" + str(response.status_code))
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
            self.stop("absolute_post_deadline" if isinstance(exc, TimeoutError)
                      else "transport_exception_" + type(exc).__name__)
            raise
        except asyncio.CancelledError:
            row["exception_type"] = "CancelledError"
            self.stop("transport_cancelled_usage_unknown")
            raise
        finally:
            row["duration_ms"] = round((time.perf_counter() - started) * 1000, 3)
            legacy.save(self.ledger, self.state)
            legacy.append(self.output / "network_audit.jsonl", row)
            legacy.append(self.output / "transport_raw_io.jsonl", {
                "sequence": row["sequence"], "request": body, "response": response_payload})


def validate_bundle(path):
    bundle = legacy.checked_bundle(path)
    ids = bundle["case_ids"]
    if not ids or len(ids) != len(set(ids)):
        raise ValueError("focus_requires_unique_nonempty_cases")
    if any(set(bundle[field]) != set(ids) for field in ("cases", "contracts", "clocks")):
        raise ValueError("focus_case_contract_clock_keys_mismatch")
    for layer in bundle["calibration"]["layers"].values():
        selected = layer["case_ids"]
        if not set(selected).issubset(ids) or len(selected) != len(set(selected)):
            raise ValueError("focus_layer_contains_unknown_or_duplicate_cases")
        if layer["cases"] != len(selected) or layer["messages"] != sum(
                len(bundle["cases"][cid]["messages"]) for cid in selected):
            raise ValueError("focus_layer_denominator_mismatch")
    for required in ("one_shot_agent_first11", "commercial47"):
        if required not in bundle["calibration"]["layers"]:
            raise ValueError("focus_missing_frozen_parent_layer_" + required)
    return bundle


async def run_one(args):
    if not args.paid_authorized and not args.dry_run:
        raise ValueError("paid_calls_require_explicit_authorization_after_offline_gates")
    bundle = validate_bundle(args.bundle)
    if not args.dry_run and "api.deepseek.com" not in {
            host.strip() for host in os.environ.get("NO_PROXY", "").split(",")}:
        raise ValueError("focus_requires_process_NO_PROXY_for_official_host")
    args.ledger = args.ledger.resolve()
    args.output = args.output.resolve()
    if not args.dry_run and args.output.exists() and any(args.output.iterdir()):
        raise FileExistsError("fresh_output_required_first_attempts_are_never_overwritten")
    # Verify identity even before the balance request and for a dry run.
    FocusBudgetCircuit(args.ledger, args.output, run_id=args.run_id,
                       bundle_sha256=bundle["sha256"])
    original = legacy.BudgetCircuit
    legacy.BudgetCircuit = lambda ledger, output: FocusBudgetCircuit(
        ledger, output, run_id=args.run_id, bundle_sha256=bundle["sha256"])
    try:
        return await legacy.run_one(args)
    finally:
        legacy.BudgetCircuit = original
        if not args.dry_run and args.output.exists():
            source_files = [Path(__file__), Path(legacy.__file__)]
            legacy.save(args.output / "focus_harness_manifest.json", {
                "run_id": args.run_id, "bundle_sha256": bundle["sha256"],
                "budget_scope": "new_round_only_no_prior_usage_imported",
                "maximum_requests": MAX_REQUESTS, "maximum_tokens": MAX_TOKENS,
                "semantic_failure_policy": "retain_and_review_no_same_case_rerun; continue_other_fixtures",
                "process_NO_PROXY": "api.deepseek.com",
                "scripts": {str(path.resolve()): hashlib.sha256(path.read_bytes()).hexdigest()
                            for path in source_files}}, exclusive=True)


def artifact_paths(root):
    return sorted(path for path in root.rglob("*.json")
                  if path.parent.name == "cases")


def unique_rows(rows):
    keys = [(row["case_id"], row.get("repeat_index", 1)) for row in rows]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate_case_repeat_refuse_best_attempt_selection")
    if any(repeat != 1 for _, repeat in keys):
        raise ValueError("focus_round_is_once_per_case_do_not_pool_repeats")


def transport_metrics(root):
    def rows(name):
        return [json.loads(line) for path in root.rglob(name)
                for line in path.read_text("utf-8").splitlines() if line]
    network, messages = rows("network_audit.jsonl"), rows("message_effects.jsonl")
    usages = [row["usage"] for row in network if row.get("usage")]
    cache = [usage for usage in usages if "prompt_cache_hit_tokens" in usage]
    observable = sum(usage.get("prompt_tokens", 0) for usage in cache)
    hit = sum(usage.get("prompt_cache_hit_tokens", 0) for usage in cache)
    return {"physical_requests": len(network), "messages": len(messages),
        "http200": sum(row.get("status") == 200 for row in network),
        "request_latency_ms": {"p50": legacy.percentile([r["duration_ms"] for r in network], .5),
                               "p90": legacy.percentile([r["duration_ms"] for r in network], .9)},
        "message_latency_ms": {"p50": legacy.percentile([r["wall_duration_ms"] for r in messages], .5),
                               "p90": legacy.percentile([r["wall_duration_ms"] for r in messages], .9)},
        "input_tokens": sum(u.get("prompt_tokens", 0) for u in usages),
        "output_tokens": sum(u.get("completion_tokens", 0) for u in usages),
        "reported_total_tokens": sum(u.get("total_tokens", 0) for u in usages),
        "usage_coverage": len(usages) / len(network) if network else None,
        "cache_telemetry_coverage": len(cache) / len(network) if network else None,
        "cache_hit_ratio_observable_tokens": hit / observable if observable else None,
        "cache_read_tokens": hit, "cache_observable_input_tokens": observable,
        "warning": "Actual message processing latency, not IM delivery/Agent completion. Shared cache and run ordering are not controlled causal evidence."}


def score(args):
    bundle = validate_bundle(args.bundle)
    if legacy.git(legacy.SCORER, "rev-parse", "HEAD") != legacy.SCORER_COMMIT:
        raise ValueError("scorer_revision_mismatch")
    sys.path.insert(0, str(legacy.SOURCE / "scripts"))
    from o1_compare import load_scorer, restored_context
    from calibration_compare import summarize_rows, effects
    scorer = load_scorer(legacy.SCORER)
    commercial = set(bundle["calibration"]["layers"]["commercial47"]["case_ids"])
    runs = {}
    for historical, entries in ((False, args.run), (True, args.historical)):
        for entry in entries:
            label, value = entry.split("=", 1)
            if not label or label in runs:
                raise ValueError("duplicate_or_empty_run_label")
            root = Path(value).resolve()
            if not root.is_dir():
                raise ValueError("run_root_not_found")
            rows, source_paths, supplemental = [], [], []
            for path in artifact_paths(root):
                artifact = legacy.read(path)
                cid = artifact["summary"]["case_id"]
                if cid not in bundle["case_ids"]:
                    continue
                job = legacy.read(path.parent.parent / "job.json")
                snapshot = deepcopy(artifact["snapshot"])
                snapshot["evaluation_context"] = restored_context(
                    snapshot.get("evaluation_context") or {}, job, bundle, cid, historical)
                evaluation = scorer.evaluate_case(bundle["cases"][cid], snapshot,
                                                   bundle["contracts"][cid])
                rows.append(scorer._build_rescored_case_summary(
                    artifact["summary"], bundle["cases"][cid], snapshot, evaluation))
                source_paths.append(str(path))
                if not historical:
                    single_bundle = deepcopy(bundle)
                    one = bundle["calibration"]["layers"]["one_shot_agent_first11"]["case_ids"]
                    single_bundle["calibration"]["layers"]["one_shot_agent_first11"]["case_ids"] = [cid] if cid in one else []
                    supplemental.append(effects(path.parent.parent, single_bundle))
            unique_rows(rows)
            runs[label] = {"case_results": rows, "source_artifacts": source_paths,
                "all_submissions": summarize_rows(rows, commercial),
                "layers": {name: {"expected_case_ids": layer["case_ids"],
                    "missing_cases": [cid for cid in layer["case_ids"]
                                      if cid not in {r["case_id"] for r in rows}],
                    "all_submissions": summarize_rows(
                        [r for r in rows if r["case_id"] in layer["case_ids"]], commercial)}
                    for name, layer in bundle["calibration"]["layers"].items()},
                "missing_cases": [cid for cid in bundle["case_ids"]
                                  if cid not in {r["case_id"] for r in rows}],
                "effect_audits": supplemental,
                "transport": None if historical else transport_metrics(root),
                "comparison_role": "historical_descriptive_only" if historical
                                   else "current_same_frozen_input"}
    comparisons = {}
    if args.reference:
        if args.reference not in runs:
            raise ValueError("reference_run_missing")
        reference = {row["case_id"]: row for row in runs[args.reference]["case_results"]}
        for label, run in runs.items():
            if label == args.reference:
                continue
            candidate = {row["case_id"]: row for row in run["case_results"]}
            shared = [cid for cid in bundle["case_ids"] if cid in reference and cid in candidate]
            comparisons[label] = {"reference": args.reference, "same_case_ids": shared,
                "reference_same_cases": summarize_rows([reference[cid] for cid in shared], commercial),
                "run_same_cases": summarize_rows([candidate[cid] for cid in shared], commercial),
                "warning": "Same IDs only; historical timings/context remain historical. Not a same-time causal comparison."}
    report = {"evaluation_schema_version": "2.19", "evaluation_contracts_version": "2.9",
        "scorer_commit": legacy.SCORER_COMMIT, "scorer_source": legacy.source_manifest(legacy.SCORER),
        "fixture_bundle_sha256": bundle["sha256"], "llm_calls_performed_by_scoring": 0,
        "runs": runs, "same_case_comparisons": comparisons,
        "stop_policy": "No automatic score-based restart or semantic relabeling. Review raw proposals and actual effects; retain failed and incomplete submissions.",
        "contract_warning": "Frozen one-shot ephemeral/formal-task contract differences remain raw violations. Supplemental effects never replace strict scores; persisted envelopes are not external execution."}
    legacy.save(args.report, report, exclusive=True)
    print(json.dumps({"runs": {label: run["all_submissions"] for label, run in runs.items()},
                      "llm_calls_performed": 0}, ensure_ascii=False))


async def self_test():
    import tempfile
    import httpx
    request = httpx.Request("POST", "https://api.deepseek.com/beta/chat/completions", json={
        "model": "deepseek-v4-flash", "thinking": {"type": "disabled"}, "temperature": 0})
    seen = []
    async def good(client, req, **kwargs):
        seen.append(req)
        return httpx.Response(200, json={"usage": {"total_tokens": 100}})
    with tempfile.TemporaryDirectory(prefix="narrow-focus-offline-") as temp:
        root = Path(temp)
        kwargs = {"run_id": "offline-test", "bundle_sha256": "fixture"}
        circuit = FocusBudgetCircuit(root / "budget.json", root, **kwargs)
        await circuit.send(good, None, request)
        assert circuit.state["charged_tokens"] == 100
        assert FocusBudgetCircuit(root / "budget.json", root, **kwargs).state == circuit.state
        circuit.stop("runtime_or_model_failure_requires_review")
        assert circuit.state["stop_reason"] is None and len(circuit.state["review_events"]) == 1
        for changed in ({**kwargs, "run_id": "wrong"}, {**kwargs, "bundle_sha256": "wrong"}):
            try:
                FocusBudgetCircuit(root / "budget.json", root, **changed)
                raise AssertionError("identity_not_checked")
            except ValueError:
                pass
        circuit.state.update(physical_requests=399, charged_tokens=100)
        await circuit.send(good, None, request)
        assert circuit.state["physical_requests"] == 400
        try:
            await circuit.send(good, None, request)
            raise AssertionError("request_cap_not_checked")
        except RuntimeError:
            pass
        assert circuit.state["stop_reason"] == "physical_request_cap"
        circuit.state.update(physical_requests=2, charged_tokens=3_900_000, stop_reason=None)
        try:
            await circuit.send(good, None, request)
            raise AssertionError("token_cap_not_checked")
        except RuntimeError:
            pass
        assert circuit.state["stop_reason"] == "token_reservation_cap"
        circuit.state.update(physical_requests=2, charged_tokens=100, stop_reason=None)
        circuit.deadline_seconds = .01
        async def slow(client, req, **kw):
            await asyncio.sleep(10)
        try:
            await circuit.send(slow, None, request)
            raise AssertionError("deadline_not_checked")
        except TimeoutError:
            pass
        assert circuit.state["stop_reason"] == "absolute_post_deadline"
        assert circuit.state["charged_tokens"] > 100
        assert circuit.state["reported_total_tokens"] == 200
        pending = [json.loads(line) for line in (root / "pending_request.jsonl").read_text("utf-8").splitlines()]
        assert pending[-1]["request"] == json.loads(request.content)
        assert all(row["headers_recorded"] is False for row in pending)
        circuit.state.update(physical_requests=3, charged_tokens=100, stop_reason=None)
        async def no_funds(client, req, **kw):
            return httpx.Response(402, json={"error": {"message": "offline fixture"}})
        await circuit.send(no_funds, None, request)
        assert circuit.state["stop_reason"] == "http402"
        try:
            await circuit.send(good, None, request)
            raise AssertionError("http402_not_sticky")
        except RuntimeError:
            pass
        assert circuit.state["stop_reason"] == "http402"
        legacy.save(root / "old.json", {"physical_requests": 169, "stop_reason": "old_stopped"})
        try:
            FocusBudgetCircuit(root / "old.json", root, **kwargs)
            raise AssertionError("old_ledger_was_imported")
        except ValueError:
            pass
        unique_rows([{"case_id": "outside_old12", "repeat_index": 1}])
        try:
            unique_rows([{"case_id": "duplicate"}, {"case_id": "duplicate"}])
            raise AssertionError("duplicate_not_rejected")
        except ValueError:
            pass
        fixture = {"case_ids": ["outside_old12"],
            "cases": {"outside_old12": {"messages": [{}]}},
            "contracts": {"outside_old12": {}}, "clocks": {"outside_old12": {}},
            "calibration": {"layers": {
                name: {"case_ids": ["outside_old12"], "cases": 1, "messages": 1}
                for name in ("one_shot_agent_first11", "commercial47", "custom_focus")}}}
        fixture["sha256"] = legacy.digest(fixture)
        legacy.save(root / "bundle.json", fixture)
        assert validate_bundle(root / "bundle.json")["case_ids"] == ["outside_old12"]
        fixture["calibration"]["layers"]["custom_focus"]["messages"] = 2
        fixture["sha256"] = legacy.digest({key: value for key, value in fixture.items() if key != "sha256"})
        legacy.save(root / "bundle.json", fixture)
        try:
            validate_bundle(root / "bundle.json")
            raise AssertionError("incorrect_layer_denominator_not_rejected")
        except ValueError:
            pass
    print(json.dumps({"offline_checks": 15, "passed": True,
                      "physical_network_requests": 0, "llm_calls_performed": 0}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("self-test")
    run = commands.add_parser("run-one")
    run.add_argument("--arm", choices=["OFF", "N1"], required=True)
    run.add_argument("--case-id", required=True)
    run.add_argument("--commit", required=True)
    run.add_argument("--bundle", type=Path, required=True)
    run.add_argument("--run-id", required=True)
    run.add_argument("--env-file", type=Path, default=Path("D:/dev/MAOS/gmagent/.env"))
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--ledger", type=Path, required=True)
    run.add_argument("--paid-authorized", action="store_true")
    run.add_argument("--dry-run", action="store_true")
    scoring = commands.add_parser("score")
    scoring.add_argument("--bundle", type=Path, required=True)
    scoring.add_argument("--run", action="append", default=[], help="label=current_output_root")
    scoring.add_argument("--historical", action="append", default=[], help="label=saved_job_or_root")
    scoring.add_argument("--reference", help="Reference label; comparison uses same-case intersections only")
    scoring.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "self-test":
        return asyncio.run(self_test())
    if args.command == "score":
        return score(args)
    if args.dry_run:
        return asyncio.run(run_one(args))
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
