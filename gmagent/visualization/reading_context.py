"""Source-bound identities and dependencies for reading, never semantic inference."""
from collections import defaultdict


def text(value):
    return value.strip() if isinstance(value, str) else ""


def member_directory(members):
    directory = {}
    duplicates = set()
    for member in members or []:
        if not isinstance(member, dict) or not text(member.get("id")):
            continue
        key = text(member["id"])
        if key in directory:
            duplicates.add(key)
        aliases = [text(member.get(field)) for field in ("displayName", "display_name", "name")]
        aliases += [text(value) for value in member.get("aliases", [])] if isinstance(member.get("aliases"), list) else []
        directory[key] = {"id": key, "label": next((value for value in aliases if value), key),
                          "aliases": set(filter(None, aliases))}
    return {key: member for key, member in directory.items() if key not in duplicates}


def actor_identity(actor, directory):
    if isinstance(actor, dict):
        explicit_id = text(actor.get("id") or actor.get("memberId") or actor.get("member_id"))
        if explicit_id:
            return {"memberId": explicit_id if explicit_id in directory else "", "basis": "id" if explicit_id in directory else "unresolved_id"}
        value = next((text(actor.get(key)) for key in ("displayName", "display_name", "name") if text(actor.get(key))), "")
    else:
        value = text(actor)
    if value in directory:
        return {"memberId": value, "basis": "id"}
    matches = [key for key, member in directory.items() if value and value in member["aliases"]]
    return {"memberId": matches[0] if len(matches) == 1 else "",
            "basis": "unique_recorded_alias" if len(matches) == 1 else "ambiguous" if matches else "unresolved"}


def dependency_links(node, all_work, messages):
    """Only exact task references. Text similarity and shared evidence are not links."""
    targets = defaultdict(list)
    for work in all_work:
        for ref in work.data["recordRefs"]:
            if ref["type"] == "task":
                targets[ref["id"]].append(work)
    raw = node.data.get("dependencies") or []
    resolved = node.data.get("resolvedDependencies") or []
    def condition_key(item):
        if isinstance(item, str):
            return (text(item), "", "")
        return (text(item.get("task_id") or item.get("taskId") or item.get("id")), text(item.get("scope")), text(item.get("stage")))
    closed_keys = {condition_key(item) for item in resolved if isinstance(item, (str, dict))}
    inactive = {"resolved", "completed", "withdrawn", "cancelled", "superseded", "rejected"}
    for item in raw:
        if isinstance(item, dict) and text(item.get("status")) in inactive:
            closed_keys.add(condition_key(item))
    links = []
    for index, item in enumerate(raw):
        record = item if isinstance(item, dict) else {}
        target_id = text(record.get("task_id") or record.get("taskId") or record.get("id")) if record else text(item)
        # A free-text bucket only counts as a reference if it is exactly an existing task ID.
        explicit_target = text(record.get("task_id") or record.get("taskId"))
        if not target_id or (not explicit_target and target_id not in targets):
            continue
        source = f"{node.data['sourceRecordKind']}.dependencies"
        # Native intent descriptions store dependencies as strings. An exact
        # task ID can take its own lifecycle/provenance from a matching field
        # item; never borrow the task's latest message or parse prose into IDs.
        if not record:
            facts = [fact for fact in node.data.get("conditionFacts", {}).get("dependencies", [])
                     if text(fact.get("text")) == target_id]
            fact = next((fact for fact in facts if fact.get("status") in inactive),
                        next((fact for fact in facts if fact.get("status") == "active"), None))
            if fact:
                record = {"status": fact["status"], "evidenceMessageIds": fact.get("evidenceMessageIds", []),
                          "sourceMessageId": fact.get("sourceMessageId", "")}
                source = fact["source"]
        matches = targets.get(target_id, [])
        target = matches[0] if len(matches) == 1 else None
        if target and target.id == node.id:
            continue
        evidence = record.get("evidence_message_ids") or record.get("evidenceMessageIds") or []
        evidence = [text(mid) for mid in evidence if text(mid)] if isinstance(evidence, list) else []
        source_mid = text(record.get("source_message_id") or record.get("sourceMessageId"))
        evidence = list(dict.fromkeys([*evidence, *([source_mid] if source_mid else [])]))
        status = text(record.get("status")) or "unverified"
        if condition_key(item) in closed_keys:
            status = "resolved" if status not in inactive else status
        available = bool(evidence) and all(mid in messages for mid in evidence)
        links.append({"id": f"{node.id}:dependency:{index}", "targetTaskId": target_id,
                      "targetWorkstreamId": target.id if target else "", "targetLabel": target.label if target else target_id,
                      "status": status, "source": source,
                      "evidenceMessageIds": evidence, "evidenceAvailable": available,
                      "reason": text(record.get("reason") or record.get("text") or record.get("value")) if available else "",
                      "waitingFor": text(record.get("waiting_for") or record.get("waitingFor")) if available else "",
                      "releaseCondition": text(record.get("release_condition") or record.get("releaseCondition")) if available else "",
                      "scope": text(record.get("scope")), "stage": text(record.get("stage")) if available else "",
                      "targetTerminal": bool(target and target.terminal),
                      "verified": status == "active" and available and target is not None and not target.terminal and not node.terminal})
    return links
