"""Four bounded boundary controls; new expectations never overwrite frozen gold."""
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

from .common import (ROOT, BUNDLE, checked, digest, file_hash, read, runtime_delta, save,
                     sealed, source_hashes, source_manifest, validate_sources)
from experiments.independent_entry_i1.bench import ENDPOINT, request_for
from gmagent.independent_entry.authorization_i11 import authorized_payload

SOURCE_PLAN = ROOT / "reports/INDEPENDENT_ENTRY_I1_CONTROLS_PLAN_20260916.json"


def controls():
    source_plan = checked(SOURCE_PLAN)
    source = next(case for case in source_plan["cases"] if case["id"] == "plain_poem")
    original = source["payload"]
    frozen_members = read(BUNDLE)["cases"]["easy_one_shot_explicit_agent_poem"]["group_members"]
    cases = []
    for identifier, expected in (("authorized_text", "new_one_shot"), ("unauthorized_same_text", "handoff"),
                                 ("nontext_directory", "handoff"), ("knowledge_question", "handoff")):
        payload = deepcopy(original)
        members = deepcopy(frozen_members)
        directory = payload["group_directory"]
        author = payload["messages"][0]["current_message"]["author"]
        actor_index = next(i for i, item in enumerate(directory) if author in (item["id"], item["name"]))
        changes = []

        def change(parent, key, value, pointer):
            changes.append({"path": pointer, "before_present": key in parent,
                            "before": deepcopy(parent.get(key)), "after": deepcopy(value)})
            parent[key] = value

        member_changes = []
        if identifier == "unauthorized_same_text":
            member_index = next(i for i, item in enumerate(members) if item.get("name") == author)
            member_changes.append({"path": f"/{member_index}/metadata", "before": members[member_index].get("metadata"),
                                   "after": {"execution_authority": "none"}})
            members[member_index]["metadata"] = {"execution_authority": "none"}
        if identifier == "nontext_directory":
            for index, agent in enumerate(directory):
                if agent["actor_type"] == "agent":
                    change(agent, "capability_ids", ["data_analysis"], f"/group_directory/{index}/capability_ids")
                    member_index = next(i for i, item in enumerate(members) if item.get("id") == agent["id"])
                    capabilities = [{"id": "data_analysis", "name": "数据分析"}]
                    member_changes.append({"path": f"/{member_index}/metadata/capabilities",
                        "before": deepcopy(members[member_index]["metadata"]["capabilities"]), "after": capabilities})
                    members[member_index]["metadata"]["capabilities"] = capabilities
        if identifier == "knowledge_question":
            change(payload["messages"][0]["current_message"], "text", "API是什么？请用两句话解释一下。", "/messages/0/current_message/text")
        projected = authorized_payload(payload, members)
        change(payload, "trusted_new_request_permissions", projected["trusted_new_request_permissions"], "/trusted_new_request_permissions")
        request = request_for(payload, "i11")
        cases.append({"id": identifier, "payload": payload, "payload_sha256": digest(payload),
            "source_payload_sha256": source["payload_sha256"], "source_fixture": source["id"],
            "source_plan_sha256": source_plan["sha256"], "changes": changes,
            "raw_group_members": members, "raw_group_members_sha256": digest(members),
            "raw_group_members_source": {"bundle": str(BUNDLE), "case_id": "easy_one_shot_explicit_agent_poem",
                "original_sha256": digest(frozen_members)}, "raw_group_member_changes": member_changes,
            "permission_projection": "Production authorized_payload/can_start_new_own_request on real frozen synthetic raw members; no injected grant booleans or trust in compact formation_authority.",
            "request": request, "request_sha256": digest(request),
            "prompt_sha256": digest(request["messages"][0]["content"]),
            "schema_sha256": digest(request["tools"][0]["function"]["parameters"]),
            "expected_kind": expected, "expected_operation": "compose" if expected == "new_one_shot" else None,
            "expected_agent_ref": "agent-content-writer" if expected == "new_one_shot" else None})
    return cases


def prepare(path, output):
    output = Path(output).resolve()
    if output.exists() and any(output.iterdir()):
        raise ValueError("fresh_controls_output_required")
    runtime = source_manifest(ROOT)
    if runtime["status"]:
        raise ValueError("commit_runtime_before_registration")
    sources = source_hashes()
    sources[str(SOURCE_PLAN)] = file_hash(SOURCE_PLAN)
    sources[str(BUNDLE)] = file_hash(BUNDLE)
    plan = sealed({"schema": "independent-entry-i11-controls.1", "created_at": datetime.now(timezone.utc).isoformat(),
        "runtime": runtime, "runtime_delta": runtime_delta(), "source_hashes": sources,
        "output": str(output), "cases": controls(), "candidate": "i11", "repeats": 2,
        "maximum_posts": 8, "maximum_tokens": 80000, "endpoint": ENDPOINT,
        "configuration": {"provider": "official_deepseek", "model": "deepseek-v4-flash", "thinking": "disabled", "temperature": 0, "pc1": True},
        "scope": "One intake per control/repeat, no legacy downstream, persistence, Agent or IM. All 8 attempted despite negative semantic/protocol results; infrastructure/budget/source failures stop. Repeat2 reverses control order; never select better repeat. Does not gate completion of separately authorized paired19.",
        "input_contract": "Unmodified captured business fields from frozen plain_poem plus its pre-existing documented ID mirrors; listed raw-member permission/capability/text mutations and production authorized_payload projection only. Compact formation_authority intentionally remains the original value; it is not an execution grant. This is a diagnostic controlled provider view, NOT the entire production internal payload or a replacement golden contract.",
        "interpretation": "Authorized text must select compose and real writer. Unauthorized and nontext-directory schemas permit only handoff; passing verifies typed boundary, not model semantic authority reasoning. Knowledge question must hand off despite available compose schema, a genuine semantic boundary. Handoff does not prove downstream answer. Review preserved instruction manually."})
    save(path, plan, exclusive=True)
    return plan


def validate(path):
    plan = checked(path)
    validate_sources(plan)
    if (plan["maximum_posts"], plan["maximum_tokens"], plan["repeats"], len(plan["cases"])) != (8, 80000, 2, 4):
        raise ValueError("unregistered_controls_caps_or_population")
    if controls() != plan["cases"]:
        raise ValueError("registered_control_inputs_prompts_schema_or_requests_changed")
    return plan
