"""Launch isolated loopback services and run a real-model HTTP integration suite.

Examples (credentials read into child memory, never printed):
 python scripts/run_group_formation_im_benchmark.py --out <new-directory> --env-file <local-env>
 python scripts/run_group_formation_im_benchmark.py --out <new-directory> --env-file <local-env> --serve
Add --legacy-checkout <path> for matched old v2 service measurements.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import time
import zipfile

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.group_formation_local_lab import event, roster


FIRST = "帮我建个Agent群，用来调研数据库迁移方案，推荐两个Agent"
COMPLEX = "帮我建个Agent群，调研数据库迁移方案。比较 PostgreSQL 和 MySQL 的兼容性、运维成本和安全风险，输出中文对比报告和迁移步骤。最多四个Agent，给三套方案，先给我看看。"
CASES = [
    ("first-1", "first-1", FIRST), ("first-2", "first-2", FIRST), ("first-3", "first-3", FIRST),
    ("complex-1", "complex-1", COMPLEX), ("complex-2", "complex-2", COMPLEX),
    ("flow-1", "flow", FIRST), ("flow-2", "flow", "拉上韩舟"),
    ("flow-3", "flow", "群名改为迁移评审组"), ("flow-4", "flow", "选择第1个Agent方案"),
    ("flow-5", "flow", "看看当前名单"),
    ("human-1", "human", "拉韩舟和何嘉建一个销售复盘群，分析销售数据"),
    ("human-2", "human", "加入两个Agent"),
    ("mixed-1", "mixed", "拉韩舟建个群讨论数据库迁移，再推荐两个Agent"),
    ("mixed-2", "mixed", "拉上何嘉"), ("mixed-3", "mixed", "用途改为讨论服务迁移"),
]
SUPPLEMENTAL = [
    ("simple-1", "simple", "帮我建个Agent群，用来讨论工作安排"),
    ("simple-2", "simple", "拉上韩舟"),
    ("tech-human-1", "tech-human", "拉韩舟和何嘉建一个数据库迁移讨论群"),
    ("tech-human-2", "tech-human", "推荐两个Agent，上限保持三个"),
]


def available_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def snapshot_product(destination):
    """Freeze committed product bytes so concurrent prompt edits cannot leak in."""
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    archive = subprocess.check_output(["git", "archive", "--format=zip", revision, "gmagent"], cwd=ROOT)
    destination.mkdir(parents=True)
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        for item in bundle.infolist():
            target = (destination / item.filename).resolve()
            if not target.is_relative_to(destination.resolve()):
                raise RuntimeError("product_snapshot_path_outside_destination")
        bundle.extractall(destination)
    return revision


def credential(path):
    value = os.environ.get("DEEPSEEK_API_KEY")
    if not value and path:
        for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, candidate = line.split("=", 1)
                if key.strip() == "DEEPSEEK_API_KEY":
                    value = candidate.strip().strip('"').strip("'")
    if not value:
        raise RuntimeError("DEEPSEEK_API_KEY is unavailable")
    return value


def environment(output, key, token, *, max_output_tokens=None):
    if max_output_tokens is not None and not 128 <= max_output_tokens <= 1024:
        raise ValueError("max_output_tokens must be within 128..1024")
    output.mkdir(parents=True)
    catalog = output / "synthetic-catalog.json"
    # New participant recommendations read their trusted directory independently
    # of IM event.members. Both systems receive identical synthetic identities.
    agents = [{"id": p["id"], "displayName": p["displayName"], "roles": p["roles"],
               "description": p["metadata"]["description"], "capabilities": p["metadata"]["capabilities"],
               "tenantScopes": ["formation-local-lab"], "platforms": ["synthetic-im"]}
              for p in roster() if p["actorType"] == "agent"]
    catalog.write_text(json.dumps({"version": "local-lab", "agents": agents}, ensure_ascii=False), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith((
        "GM_", "GMAGENT_", "OPENAI_", "DEEPSEEK_", "MODELARTS_", "BAILIAN_", "HUAWEI_", "DASHSCOPE_", "SQL_"))}
    env.update({"GF_LAB_OUTPUT": str(output), "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
        "GM_AGENT_ENV_FILE": str(output / "unused.env"), "GM_AGENT_ENVIRONMENT": "production",
        "GM_AGENT_MOCK_LLM": "false", "GM_AGENT_FALLBACK_TO_MOCK": "false",
        "GM_AGENT_MODEL": "deepseek:deepseek-v4-flash", "DEEPSEEK_API_KEY": key,
        "GM_GROUP_FORMATION_LLM_MODEL": "deepseek:deepseek-v4-flash",
        "GM_GROUP_FORMATION_MODEL": "deepseek:deepseek-v4-flash",
        "GM_GROUP_FORMATION_LLM_ENABLED": "true", "GM_PARTICIPANT_FORMATION_ENABLED": "true",
        "GM_AGENT_ORCHESTRATION_TOKEN": token, "GM_AGENT_DIRECTORY_PATH": str(catalog),
        "GM_AGENT_DB_PATH": str(output / "backend.sqlite3"), "GM_AGENT_TEST_STORE_PATH": str(output / "backend.sqlite3"),
        "GM_AGENT_ASYNC_PROCESSING_ENABLED": "false", "GM_AGENT_EMBEDDED_WORKERS": "0",
        "GM_GROUP_PROVISIONING_ASYNC_ENABLED": "false", "GM_TASK_GRAPH_DIR": str(output / "graphs"),
        "GM_TASK_GRAPH_S3_BUCKET": "", "GM_AGENT_DECISION_LOG": str(output / "decisions.jsonl"),
        "GM_AGENT_LLM_IO_LOG": str(output / "llm-metadata.jsonl"), "GM_AGENT_LLM_IO_MODE": "metadata",
        "GM_AGENT_LOG_PAYLOAD_MODE": "metadata"})
    # Follow the loaded product default unless explicitly running a budget control.
    if max_output_tokens is not None:
        env["GM_PARTICIPANT_OPERATION_MAX_OUTPUT_TOKENS"] = str(max_output_tokens)
    return env


def launch(role, checkout, env, port, processes):
    # Pass paths as argv, never interpolate shell code or credentials.
    code = ("import sys,runpy;sys.path.insert(0,sys.argv[1]);"
            "module=runpy.run_path(sys.argv[2]);import uvicorn;"
            "uvicorn.run(module[sys.argv[3]](),host='127.0.0.1',port=int(sys.argv[4]),log_level='warning',access_log=False)")
    log = (Path(env["GF_LAB_OUTPUT"]) / (role + ".log")).open("w", encoding="utf-8")
    process = subprocess.Popen([sys.executable, "-X", "utf8", "-c", code, str(checkout),
        str(ROOT / "scripts" / "group_formation_local_lab.py"), role + "_app", str(port)],
        cwd=checkout, env=env, stdout=log, stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    processes.append((process, log, port))
    with httpx.Client(trust_env=False, timeout=1) as client:
        for _ in range(160):
            if process.poll() is not None:
                raise RuntimeError(f"{role} exited; inspect its local log")
            try:
                if client.get(f"http://127.0.0.1:{port}/healthz").status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
    raise RuntimeError(f"{role} did not become ready")


def run_new(base, output, *, supplemental=False):
    rows = []
    with httpx.Client(base_url=base, timeout=40, trust_env=False) as client:
        cases = SUPPLEMENTAL if supplemental else CASES + [("first-1", "first-1", FIRST)]
        for message_id, channel, text in cases:
            started = time.perf_counter()
            started_unix = time.time()
            response = client.post("/lab/messages", json={"messageId": message_id, "channel": channel, "text": text})
            response.raise_for_status()
            accepted = response.json()
            deadline = time.monotonic() + 60
            state = None
            while time.monotonic() < deadline:
                status = client.get("/lab/messages/" + message_id)
                status.raise_for_status()
                state = status.json()
                if state["disposition"] in {"unhandled", "failed", "discarded"}:
                    break
                if state["disposition"] == "handled" and state["deliveries"]:
                    break
                time.sleep(0.05)
            elapsed = (time.perf_counter() - started) * 1000
            result = (state.get("receipt") or {}).get("result") or {}
            draft = (result.get("analysis") or {}).get("groupDraft")
            persisted = None
            if draft:
                with sqlite3.connect(output / "backend.sqlite3") as conn:
                    saved = conn.execute("SELECT payload_json FROM participant_draft_sessions WHERE draft_id=?", (draft["id"],)).fetchone()
                    if saved:
                        persisted = json.loads(saved[0])
            row = {"case": message_id, "channel": channel, "input": text,
                   "startedUnix": started_unix, "completedUnix": time.time(),
                   "acceptanceMs": accepted["acceptanceMs"], "observedMs": round(elapsed, 3),
                   "state": state, "persistedDraft": persisted, "duplicate": not supplemental and len(rows) == len(CASES)}
            rows.append(row)
            (output / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({"case": message_id, "disposition": state["disposition"], "ms": round(elapsed),
                              "draftStatus": draft.get("status") if draft else None,
                              "recommendationError": draft.get("agentRecommendationError") if draft else None}), flush=True)
    return rows


def run_old(base, output, token):
    rows = []
    with httpx.Client(base_url=base, timeout=65, trust_env=False,
                      headers={"Authorization": "Bearer " + token}) as client:
        for message_id, channel, text in CASES[:5]:
            payload = event(message_id, channel, text)
            members = payload.pop("members")
            started = time.perf_counter()
            response = client.post("/api/v2/orchestration/intent-decisions", headers={"X-Lab-Trace": message_id}, json={
                "schemaVersion": "1.0", "event": payload, "members": members, "recentMessages": [], "groupContext": "",
                "routingHints": {"mentionRoute": "none", "mentionedAgentIds": [], "addressingMode": "none", "directConversation": False}})
            try:
                body = response.json()
            except ValueError:
                body = {"nonJson": True}
            rows.append({"case": message_id, "input": text, "status": response.status_code,
                         "observedMs": round((time.perf_counter() - started) * 1000, 3), "response": body})
            print(json.dumps({"legacyCase": message_id, "ms": rows[-1]["observedMs"], "status": response.status_code}), flush=True)
            (output / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True)
    parser.add_argument("--env-file")
    parser.add_argument("--legacy-checkout")
    parser.add_argument("--max-output-tokens", type=int, choices=range(128, 1025), metavar="128..1024",
                        help="Explicit parser budget control; omitted uses the loaded product default")
    parser.add_argument("--supplemental", action="store_true", help="Additional diagnostic utterances; kept separate from the paired suite")
    parser.add_argument("--serve", action="store_true", help="Keep the local card UI running until Ctrl+C; no automatic suite")
    args = parser.parse_args()
    output = Path(args.out).resolve()
    if output.exists():
        raise SystemExit("Choose a new output directory; previous evidence is read-only")
    key, token = credential(args.env_file), secrets.token_urlsafe(32)
    processes = []
    try:
        new_output = output / "new"
        env = environment(new_output, key, token, max_output_tokens=args.max_output_tokens)
        product_root = output / "product-source"
        product_revision = snapshot_product(product_root)
        backend_port, host_port = available_port(), available_port()
        while host_port == backend_port:
            host_port = available_port()
        env.update(GF_LAB_BACKEND=f"http://127.0.0.1:{backend_port}", GF_LAB_HOST=f"http://127.0.0.1:{host_port}")
        manifest = {"model": "deepseek-v4-flash", "realRecommender": True, "realIM": False,
                    "backendWorkers": 2, "debounceMs": 0, "database": "isolated SQLite",
                    "rosterSha256": hashlib.sha256(json.dumps(roster(), sort_keys=True).encode()).hexdigest(),
                    "newCommit": product_revision, "productSourceMode": "immutable-git-archive",
                    "harnessSha256": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in (
                        "scripts/group_formation_local_lab.py", "scripts/run_group_formation_im_benchmark.py",
                        "gmagent/group_formation/im_client.py", "web/participant-im-card.mjs", "web/participant-im-lab.html")},
                    "hostURL": env["GF_LAB_HOST"], "backendURL": env["GF_LAB_BACKEND"]}
        (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        launch("backend", product_root, env, backend_port, processes)
        with httpx.Client(trust_env=False, timeout=5) as probe:
            manifest["backendRuntime"] = probe.get(env["GF_LAB_BACKEND"] + "/healthz").json()
        manifest["parserBudgetOverride"] = args.max_output_tokens
        (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        launch("host", ROOT, env, host_port, processes)
        print(json.dumps({"ready": env["GF_LAB_HOST"], "pids": [p.pid for p, _, _ in processes]}), flush=True)
        if args.serve:
            while all(p.poll() is None for p, _, _ in processes) and not (output / "stop").exists():
                time.sleep(0.5)
        else:
            run_new(env["GF_LAB_HOST"], new_output, supplemental=args.supplemental)
            if args.legacy_checkout:
                legacy = Path(args.legacy_checkout).resolve()
                old_output = output / "old"
                old_env = environment(old_output, key, token)
                old_env["GM_PARTICIPANT_FORMATION_ENABLED"] = "false"
                port = available_port()
                manifest["oldCommit"] = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=legacy, text=True).strip()
                (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
                launch("legacy_backend", legacy, old_env, port, processes)
                run_old(f"http://127.0.0.1:{port}", old_output, token)
    finally:
        for process, log, port in reversed(processes):
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            log.close()
        print(json.dumps({"stoppedPids": [p.pid for p, _, _ in processes]}), flush=True)


if __name__ == "__main__":
    main()
