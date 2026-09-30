"""Capped live-model replay into a NEW isolated recording directory, never the application DB."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def save_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def recording_database(path, results, *, run_meta):
    """One immutable group snapshot per recorded turn; preview has no replay writes."""
    with path.open("xb"):
        pass
    with sqlite3.connect(path) as connection:
        connection.execute("""CREATE TABLE group_state(group_key TEXT PRIMARY KEY,tenant_id TEXT,platform TEXT,group_id TEXT,
            display_name TEXT,group_members_json TEXT,metadata_json TEXT,model TEXT,created_at TEXT,updated_at TEXT,snapshot_json TEXT)""")
        for case in results:
            case_meta = case.get("recordingMeta", run_meta)
            for frame in case["frames"]:
                group_key = f"replay_{case['id']}_{frame['turn']:03d}"
                snapshot = frame["snapshot"]
                snapshot["group"]["groupKey"] = group_key
                frame["groupKey"] = group_key
                metadata = {"simulatorPresetSource": "synthetic_historical_replay" if case_meta.get("recordingKind") == "historical_receipts" else "synthetic_live_replay", "replay": {
                    **case_meta, "caseId": case["id"], "title": case["title"], "turn": frame["turn"],
                    "message": frame["message"], "checks": frame["checks"], "error": frame["error"],
                    "physicalCalls": frame["physicalCalls"], "latencyMs": frame["latencyMs"],
                    **({"archive": frame["archive"]} if frame.get("archive") else {})}}
                stamp = frame["message"]["timestamp"]
                connection.execute("INSERT INTO group_state VALUES(?,?,?,?,?,?,?,?,?,?,?)", (group_key, "isolated-replay", "recording", group_key,
                    f"{case['title']} · 第 {frame['turn']} 句", json.dumps(snapshot["group"]["members"], ensure_ascii=False),
                    json.dumps(metadata, ensure_ascii=False), case_meta["model"], stamp, stamp, json.dumps(snapshot, ensure_ascii=False)))


async def run(args, dataset, target):
    from gmagent.visualization.evaluation.live_replay import ReplayTransport, replay_case
    from gmagent.runtime_policy import global_mock_requested
    if global_mock_requested():
        raise RuntimeError("Live replay refuses mock configuration")
    transport = ReplayTransport(max_calls=args.max_calls, max_output_tokens=args.max_output_tokens)
    results = []
    cases = [case for case in dataset["cases"] if not args.case or case["id"] in args.case]
    if args.case and set(args.case) != {case["id"] for case in cases}:
        raise ValueError("Unknown case")
    send_patch, provider_patch = transport.patches()
    with send_patch, provider_patch:
        for case in cases:
            if transport.calls >= transport.max_calls:
                break
            case_path = target / case["id"]
            case_path.mkdir()
            def persist(frame):
                save_json(case_path / f"turn-{frame['turn']:03d}.json", frame)
                print(json.dumps({"case": case["id"], "turn": frame["turn"], "calls": transport.calls,
                                  "error": frame["error"], "checks": frame["checks"]}, ensure_ascii=False), flush=True)
            results.append(await replay_case(case, model=args.model, transport=transport, on_frame=persist))
    checks = [check for case in results for frame in case["frames"] for check in frame["checks"]]
    meta = {"model": args.model, "synthetic": True, "liveModel": True, "annotationStatus": dataset["annotationStatus"],
            "datasetSha256": hashlib.sha256(args.dataset.read_bytes()).hexdigest(), "physicalCalls": transport.calls,
            "callLimit": args.max_calls, "maxOutputTokensPerCall": args.max_output_tokens,
            "scope": dataset["scope"], "dispatchedTasks": 0}
    expected = sum(len(case["checks"]) for case in cases)
    report = {**meta, "requestedCases": len(cases), "completedCases": sum(case["completed"] for case in results),
              "successfulTurns": sum(not frame["error"] for case in results for frame in case["frames"]),
              "observedChecks": len(checks), "expectedChecks": expected,
              "layers": {layer: {"passed": sum(check[layer] for check in checks), "total": expected} for layer in ("proposed", "accepted", "displayed")},
              "checks": checks, "cases": [{"id": case["id"], "completed": case["completed"]} for case in results],
              "limitations": ["Synthetic dialogue, not human-chat accuracy.", "Seeded task tracking, not task discovery.",
                              "Alias checks are not a semantic judge; proposed facts and retained current state have different denominators.",
                              "Browser readability/usability and production execution are not measured."]}
    save_json(target / "report.json", report)
    recording_database(target / "recording.db", results, run_meta=meta)
    lines = ["# 脑图真实模型受控回放", "", "合成对话 · AI 草稿标注 · 已知任务跟踪 · 非真人群聊准确率", "",
             f"模型：{args.model}；实际请求 {transport.calls}/{args.max_calls}；派发任务 0。", "",
             "| 层级 | 命中 / 计划检查数 |", "| --- | --- |"]
    lines += [f"| {layer} | {data['passed']} / {data['total']} |" for layer, data in report["layers"].items()]
    lines += ["", "分母包含未完成的检查，不能将调用失败或预算耗尽当成通过。proposed 只检查当轮明确观察；accepted/displayed 检查当前保留状态，不能直接相减当作准确率损耗。",
              "", "逐句原始响应、解析结果、授权计划、接受快照和图投影位于各案例 turn-*.json。没有把评测标签或未来发言提供给模型。"]
    (target / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(target), "report": report}, ensure_ascii=False), flush=True)


def main():
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=False)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=ROOT / "visualization_eval/replay_cases_v1.json")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--case", action="append")
    parser.add_argument("--model", default=os.getenv("GM_AGENT_MODEL"))
    parser.add_argument("--max-calls", type=int, default=32)
    parser.add_argument("--max-output-tokens", type=int, default=4096)
    args = parser.parse_args()
    if not args.model or not 1 <= args.max_calls <= 40 or not 512 <= args.max_output_tokens <= 8192:
        parser.error("Explicit model, 1..40 requests and 512..8192 output tokens required")
    target = args.output.resolve()
    allowed = (ROOT / "outputs/visualization_replay").resolve()
    if target.parent != allowed or target.exists():
        parser.error("Output must be a NEW run directory directly in outputs/visualization_replay")
    dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
    if dataset.get("provenance") != "synthetic":
        parser.error("This runner currently accepts synthetic inputs only; real chat requires a separately authorized import")
    target.mkdir(parents=True, exist_ok=False)
    # No hidden retries that bypass the physical transport budget.
    os.environ["GM_AGENT_V6_TRANSPORT_RETRY_LIMIT"] = "0"
    asyncio.run(run(args, dataset, target))


if __name__ == "__main__":
    main()
