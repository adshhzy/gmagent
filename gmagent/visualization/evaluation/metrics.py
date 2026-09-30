"""Deterministic, inspectable proxy metrics; never an LLM grading its own text.

Facts are closed-world, typed exact aliases authored in the gold set. These
scores measure structured information, not unrestricted semantic equivalence or
human comprehension. Citations and quoted speech have separate denominators.
"""
from __future__ import annotations

from collections import Counter
from itertools import combinations
import unicodedata


DEFINITIONS = {
    "track_precision": "One-to-one aligned displayed workstreams / all displayed workstreams.",
    "track_recall": "One-to-one aligned gold workstreams / all gold workstreams.",
    "grouping_pair_precision": "Correct co-grouped record pairs / predicted co-grouped record pairs.",
    "grouping_pair_recall": "Correct co-grouped record pairs / gold co-grouped record pairs.",
    "duplicate_membership_rate": "Record memberships beyond one per source record / all predicted memberships.",
    "evidence_assignment_precision": "Correct (aligned workstream, message) links / predicted visible evidence links.",
    "evidence_assignment_recall": "Correct links / gold workstream-message links.",
    "unavailable_evidence_rate": "Absent or withdrawn message ids exposed as readable evidence / exposed evidence links.",
    "evidence_text_integrity": "Displayed evidence entries whose text exactly equals the active cited source text / displayed entries with an active cited source. No whitespace, case or Unicode normalization; ID availability is measured separately.",
    "structured_fact_coverage": "Gold typed facts present in the reading model / gold typed facts; quote fallback is not typed extraction.",
    "critical_fact_coverage": "Covered critical typed facts / gold critical typed facts.",
    "unsupported_assertion_rate": "Unmatched typed reading-model assertions / all typed assertions, using closed-world exact aliases.",
    "fact_evidence_coverage": "Covered facts with an expected citation available in that workstream / covered facts with gold citations; not sentence-level citation binding.",
    "progress_accuracy": "Correct structured progress / all gold workstreams, including explicit unknown labels.",
    "known_owner_accuracy": "Correct owner, including explicitly authored owner fact aliases / gold workstreams with a known owner (abstention does not earn credit).",
    "known_deadline_accuracy": "Correct deadline, including explicitly authored deadline fact aliases / gold workstreams with a known deadline; no relative-date inference.",
    "blocker_precision": "Correct currently-blocked workstreams / workstreams displayed as blocked.",
    "blocker_recall": "Correct currently-blocked workstreams / gold currently-blocked workstreams.",
    "blocker_reason_coverage": "Correct displayed reasons bound to the structured blockingReason field / gold active blockers with an annotated reason. Attributed quotes and unverified dependencies do not count as structured reasons.",
    "stale_blocker_rate": "Previously blocked, now resolved gold workstreams still displayed blocked / previously blocked, now resolved gold workstreams.",
    "attention_hit_rate": "Correct attention kind AND exact title/body alternative (if specified) / gold workstreams. Reading-model proxy, not eye-tracking.",
    "summary_target_hit_rate": "Summary matches a critical objective/deliverable/scope fact / gold workstreams with such a fact.",
    "quote_fallback_rate": "Summaries explicitly quoting a message / displayed workstreams.",
    "quote_integrity": "Quoted summaries matching their attributed active source text and gold topic / quoted summaries.",
    "card_generic_attention_rate": "Nonterminal observed cards with an exact registered generic attention template, or no useful attention AND no useful summary / nonterminal observed cards. A specific summary with intentionally empty attention is not generic; quotes/conditions are not reclassified by keywords. Missing card observations or an empty population are not applicable.",
    "card_key_fact_coverage": "Independently annotated cardFacts whose complete text alias and optional qualification label match the actual card-content helper input / annotated cardFacts, including missing predictions. Full content input only, not on-screen visibility or a claim of confirmed business state; absent card observations or annotations are not applicable.",
    "card_overlap_rate": "Overlapping axis-aligned workstream pairs / possible pairs in the deterministic orbit layout.",
    "evidence_ring_violation_rate": "Evidence centers violating the inner-ring clearance / rendered evidence nodes.",
    "dangling_edge_rate": "Edges with an unavailable endpoint / graph edges.",
}
LOWER_IS_BETTER = {name for name in DEFINITIONS if name in {
    "duplicate_membership_rate", "unavailable_evidence_rate", "unsupported_assertion_rate", "stale_blocker_rate",
    "card_overlap_rate", "evidence_ring_violation_rate", "dangling_edge_rate", "card_generic_attention_rate"}}
DESCRIPTIVE_ONLY = {"quote_fallback_rate"}
_CARD_TERMINAL = {"completed", "cancelled", "superseded"}
_GENERIC_ATTENTION = {
    "已记录受阻，具体原因待确认", "已记录失败，具体原因待确认", "有条件需要核对", "当前进展还需要确认",
    "这条意图还需要确认", "GM 执行需要关注", "GM 执行正在等待授权", "继续关注下一次交付",
    "状态已标记受阻，但没有可直接说明业务卡点的原因记录。",
    "状态已标记失败，但没有可直接说明失败原因的原因记录。",
}
_GENERIC_SUMMARY = {"还没有足够的内容记录，可以先查看关联原话。", "讨论内容待补充", "时间未记录"}
_QUALIFIED_CARD_CONTEXT = {"关联原话", "依赖记录", "风险记录", "记录原因"}


def normalize(value) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())


def ratio(numerator: int, denominator: int, name: str) -> dict:
    return {"value": numerator / denominator if denominator else None, "numerator": numerator,
            "denominator": denominator,
            "direction": "descriptive" if name in DESCRIPTIVE_ONLY else "lower" if name in LOWER_IS_BETTER else "higher",
            "status": "measured" if denominator else "not_applicable"}


def _refs(work: dict) -> set[tuple[str, str]]:
    return {(r.get("type", ""), r.get("id", "")) for r in work.get("recordRefs", []) if r.get("id")}


def _align(predicted: list[dict], expected: list[dict]) -> dict[int, int]:
    """Maximum-weight one-to-one assignment on explicit recordRef Jaccard.

    Hungarian assignment avoids greedy matching bias. Zero-overlap pairs never
    align; titles and gold facts are not used to massage a prediction into place.
    """
    size = max(len(predicted), len(expected))
    if not size:
        return {}
    weights = [[0.0] * size for _ in range(size)]
    for i, pred in enumerate(predicted):
        left = _refs(pred.get("data", {}))
        for j, gold in enumerate(expected):
            right = _refs(gold)
            weights[i][j] = len(left & right) / len(left | right) if left | right else 0
    u, v = [0.0] * (size + 1), [0.0] * (size + 1)
    p, way = [0] * (size + 1), [0] * (size + 1)
    for i in range(1, size + 1):
        p[0], j0 = i, 0
        mins, used = [float("inf")] * (size + 1), [False] * (size + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], float("inf"), 0
            for j in range(1, size + 1):
                if not used[j]:
                    current = 1 - weights[i0 - 1][j - 1] - u[i0] - v[j]
                    if current < mins[j]:
                        mins[j], way[j] = current, j0
                    if mins[j] < delta:
                        delta, j1 = mins[j], j
            for j in range(size + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    mins[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while j0:
            p[j0] = p[way[j0]]
            j0 = way[j0]
    return {p[j] - 1: j - 1 for j in range(1, size + 1)
            if 0 < p[j] <= len(predicted) and j <= len(expected) and weights[p[j] - 1][j - 1] > 0}


def _pairs(groups: list[set]) -> set:
    return {pair for group in groups for pair in combinations(sorted(group), 2)}


def _bound_business_blocker(data: dict, brief: dict, reason: str) -> bool:
    """Bind the selected reading gate to its unique accepted active record."""
    attention = brief.get("attention", {})
    if (attention.get("kind") != "gate" or attention.get("source") != "business_gate"
            or attention.get("scope") != "workstream"):
        return False
    gates = brief.get("gates")
    if not isinstance(gates, list):
        return False
    if "gateId" in attention:
        gate_id = attention["gateId"]
        if not isinstance(gate_id, str) or not gate_id.strip():
            return False
        matches = [gate for gate in gates if isinstance(gate, dict) and gate.get("id") == gate_id]
        if len(matches) != 1:
            return False  # An invalid ID never falls back to a coincident index.
        selected = matches[0]
    else:
        index = attention.get("gateIndex")
        if type(index) is not int or not 0 <= index < len(gates):
            return False
        selected = gates[index]
        if not isinstance(selected, dict):
            return False
        gate_id = selected.get("id")
        if (not isinstance(gate_id, str) or not gate_id.strip()
                or sum(isinstance(gate, dict) and gate.get("id") == gate_id for gate in gates) != 1):
            return False
    if (selected.get("scope") != "workstream" or selected.get("status", "active") != "active"
            or normalize(selected.get("reason")) != reason):
        return False
    # Brief.gates has already filtered out inactive records in production, but
    # imported observations must not fabricate a workstream scope or revive a
    # resolved gate merely by changing the attention label.
    state = data.get("businessState")
    if not isinstance(state, dict) or state.get("status") != "accepted":
        return False
    recorded = state.get("gates")
    if not isinstance(recorded, list):
        return False
    matches = [gate for gate in recorded if isinstance(gate, dict) and gate.get("id") == gate_id]
    return (len(matches) == 1 and matches[0].get("status") == "active"
            and matches[0].get("scope") == "workstream" and matches[0].get("evidenceAvailable") is True
            and normalize(matches[0].get("reason")) == reason)


def _displayed_blocking_reason(data: dict, brief: dict) -> str:
    """A stage gate or attributed clue is not a structured whole-work blocker.

    Retain legacy blocker observations without source labels. New business gates
    must bind to their active accepted workstream gate; matching prose or a
    self-declared workstream scope is insufficient.
    """
    reason = data.get("blockingReason")
    if not isinstance(reason, str) or not normalize(reason):
        return ""
    attention = brief.get("attention", {})
    legacy = attention.get("kind") == "blocker" and attention.get("source") not in {
        "message", "dependency", "risk", "business_gate", "business_gate_resolved"}
    gate = _bound_business_blocker(data, brief, normalize(reason))
    return reason if (legacy or gate) and normalize(attention.get("text")) == normalize(reason) else ""


def _units(node: dict, brief: dict) -> list[tuple[tuple[str, ...], str]]:
    """Only fields actually used by the production reading model, not raw JSON.

    Historical quotations, suggested actions and unverified risk records are not
    current assertions. A quote fallback therefore cannot 'fix' missing typed
    owners, deadlines or blocker reasons by substring matching.
    """
    units = []
    summary = brief.get("summary", {})
    source = summary.get("source", "")
    field = source.rsplit(".", 1)[-1]
    if "." in source and field in {"objective", "deliverable", "scope"}:
        units.append(((field,), summary.get("text", "")))
    # Only explicit, accepted reading surfaces count. The graph's raw
    # businessState may retain withheld/withdrawn fields for diagnostics.
    for surface, expected_source, field_name in (
        ("current", "business_state.current_summary", "current_summary"),
        ("next", "business_state.next_step", "next_step"),
    ):
        fact = brief.get(surface)
        if isinstance(fact, dict) and fact.get("source") == expected_source:
            units.append(((field_name,), fact.get("text", "")))
    for item in brief.get("points", []):
        units.append((("deliverable", "scope"), item))
    for item in brief.get("arrangements", []):
        units.append((("execution_steps",), item))
    for item in brief.get("constraints", []):
        units.append((("constraints", "acceptance_criteria"), item))
    for field in ("owner", "deadline"):
        if brief.get(field):
            units.append(((field,), brief[field]))
    data = node.get("data", {})
    progress = data.get("progressStatus", {}).get("value", "unknown")
    if progress != "unknown":
        units.append((("progress",), progress))
    execution = data.get("executionStatus", {}).get("value")
    if execution and execution not in {"unknown", "not_requested"}:
        units.append((("execution",), execution))
    attention = brief.get("attention", {})
    reason = _displayed_blocking_reason(data, brief)
    if reason:
        units.append((("blocking_reason",), reason))
    # Primary gate details are rendered by the attention panel. Extra gates
    # render reason (or waiting/release fallback) and release text in their
    # disclosure; an extra waitingFor hidden behind a reason is not displayed.
    gates = brief.get("gates") if isinstance(brief.get("gates"), list) else []
    selected_gate_id = attention.get("gateId") if attention.get("source") == "business_gate" else None
    for index, gate in enumerate(gates):
        if not isinstance(gate, dict) or gate.get("scope") not in {"stage", "workstream"}:
            continue
        selected = (selected_gate_id is not None and gate.get("id") == selected_gate_id) or (
            selected_gate_id is None and attention.get("source") == "business_gate"
            and index == attention.get("gateIndex"))
        if selected:
            # Use the rendered text, not the raw gate text. A changed assertion
            # must be evaluated (and may be unsupported), never silently hidden.
            if normalize(gate.get("reason")) and attention.get("text"):
                units.append((("gate_reason",), attention["text"]))
            for key, field_name in (("releaseCondition", "gate_release_condition"), ("waitingFor", "gate_waiting_for")):
                if attention.get(key):
                    units.append(((field_name,), attention[key]))
        else:
            if gate.get("reason"):
                units.append((("gate_reason",), gate["reason"]))
            elif gate.get("waitingFor"):
                units.append((("gate_waiting_for",), gate["waitingFor"]))
            if gate.get("releaseCondition"):
                units.append((("gate_release_condition",), gate["releaseCondition"]))
    return list(dict.fromkeys((fields, normalize(value)) for fields, value in units if normalize(value)))


def _matches(fact: dict, units: list) -> bool:
    aliases = {normalize(value) for value in fact["values"]}
    return any(fact["field"] in fields and value in aliases for fields, value in units)


def _supported(fields: tuple, value: str, gold: dict) -> bool:
    for fact in gold.get("facts", []):
        if fact["field"] in fields and value in {normalize(v) for v in fact["values"]}:
            return True
    for field in ("owner", "deadline", "progress", "execution"):
        if field in fields and gold.get(field) is not None and value == normalize(gold[field]):
            return True
    return "blocking_reason" in fields and gold.get("blocker", {}).get("active") and value in {
        normalize(v) for v in gold["blocker"].get("reasonValues", [])}


def _field_aliases(gold: dict, field: str) -> set[str]:
    """Accept only aliases explicitly authored for this workstream and field."""
    return {normalize(value) for value in [gold.get(field), *(
        value for fact in gold.get("facts", []) if fact["field"] == field for value in fact["values"])]
            if normalize(value)}


def _card_facts(gold: dict) -> list[dict]:
    """Optional presentation-only labels, never mixed into typed gold facts.

    Validation lives at the metric boundary so imported observations and old
    datasets use the same rules without changing the original gold schema.
    """
    facts = gold.get("cardFacts", [])
    if not isinstance(facts, list):
        raise ValueError("cardFacts must be an array")
    seen = set()
    for fact in facts:
        if not isinstance(fact, dict) or not isinstance(fact.get("id"), str) or not fact["id"].strip() or fact["id"] in seen:
            raise ValueError("cardFacts need unique nonempty ids")
        seen.add(fact["id"])
        if fact.get("surface") not in {"summary", "attention"}:
            raise ValueError("cardFacts surface must be summary or attention")
        for field in ["values", *(key for key in ("summaryLabels", "attentionLabels") if key in fact)]:
            values = fact.get(field)
            if (not isinstance(values, list) or not values or any(not isinstance(value, str) or not value.strip() for value in values)
                    or len(values) != len(set(values))):
                raise ValueError(f"cardFacts {field} must contain nonempty unique string aliases")
        wrong_label = "attentionLabels" if fact["surface"] == "summary" else "summaryLabels"
        if wrong_label in fact:
            raise ValueError("cardFacts qualification labels must correspond to their surface")
    return facts


def _card_matches(fact: dict, content: dict) -> bool:
    surface = fact["surface"]
    label_key = surface + "Labels"
    text_hit = normalize(content.get(surface)) in {normalize(value) for value in fact["values"]}
    label_hit = label_key not in fact or normalize(content.get(surface + "Label")) in {normalize(value) for value in fact[label_key]}
    return text_hit and label_hit


def _generic_card(content: dict) -> bool:
    attention, summary = normalize(content.get("attention")), normalize(content.get("summary"))
    if attention:
        # The display qualifier distinguishes an attributed quote from a UI
        # fallback even when a person literally said the same short sentence.
        if normalize(content.get("attentionLabel")) in {normalize(value) for value in _QUALIFIED_CARD_CONTEXT}:
            return False
        return attention in {normalize(value) for value in _GENERIC_ATTENTION}
    return not summary or summary in {normalize(value) for value in _GENERIC_SUMMARY}


def _observed_cards(observation: dict, predicted: list[dict]) -> dict | None:
    if "cards" not in observation:
        return None  # Old observations remain usable, but have no card scores.
    items = observation["cards"]
    if not isinstance(items, list):
        raise ValueError("Card observations must be an array")
    cards = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("nodeId"), str) or item["nodeId"] in cards:
            raise ValueError("Card observations need unique node ids")
        content = item.get("cardContent")
        if not isinstance(content, dict) or any(not isinstance(content.get(key), str) for key in ("summary", "attention", "attentionLabel", "attentionTone")):
            raise ValueError("cardContent requires string summary, attention, attentionLabel and attentionTone fields")
        if "summaryLabel" in content and not isinstance(content["summaryLabel"], str):
            raise ValueError("cardContent summaryLabel must be a string")
        cards[item["nodeId"]] = content
    if set(cards) != {node["id"] for node in predicted}:
        raise ValueError("Card observations must cover every predicted workstream exactly once")
    return cards


def _validate_geometry(graph: dict, geometry: dict) -> None:
    """Reject stale/inconsistent imported counts instead of diluting rates.

    Position correctness is still measured by the frontend observer; without
    positions this function cannot independently reconstruct its observations.
    """
    if not isinstance(geometry, dict):
        raise ValueError("Geometry observation must be an object")
    work_ids = {node["id"] for node in graph.get("nodes", []) if node.get("kind") == "workstream"}
    evidence_ids = {node["id"] for node in graph.get("nodes", []) if node.get("kind") == "message"}
    expected_counts = {"workstreamCount": len(work_ids), "cardPairCount": len(work_ids) * (len(work_ids) - 1) // 2,
                       "evidenceCount": len(evidence_ids)}
    for field, expected in expected_counts.items():
        if type(geometry.get(field)) is not int or geometry[field] != expected:
            raise ValueError(f"Geometry {field} must equal graph-derived count {expected}")
    pairs = geometry.get("cardOverlapPairs")
    if not isinstance(pairs, list):
        raise ValueError("Geometry cardOverlapPairs must be an array")
    seen_pairs = set()
    for pair in pairs:
        if (not isinstance(pair, list) or len(pair) != 2 or any(not isinstance(nid, str) for nid in pair)
                or pair[0] == pair[1] or not set(pair) <= work_ids):
            raise ValueError("Geometry overlap pairs must contain two distinct workstream node ids")
        key = tuple(sorted(pair))
        if key in seen_pairs:
            raise ValueError("Geometry overlap pairs must not repeat")
        seen_pairs.add(key)
    violations = geometry.get("evidenceRingViolations")
    if (not isinstance(violations, list) or any(not isinstance(nid, str) for nid in violations)
            or len(violations) != len(set(violations)) or not set(violations) <= evidence_ids):
        raise ValueError("Geometry evidenceRingViolations must contain unique evidence node ids")
    dangling = geometry.get("danglingEdges")
    node_ids = {node["id"] for node in graph.get("nodes", [])}
    expected_dangling = {edge["id"] for edge in graph.get("layoutEdges", []) + graph.get("relationEdges", [])
                         if edge.get("source") not in node_ids or edge.get("target") not in node_ids}
    if (not isinstance(dangling, list) or any(not isinstance(eid, str) for eid in dangling)
            or len(dangling) != len(set(dangling)) or set(dangling) != expected_dangling):
        raise ValueError("Geometry danglingEdges must match graph-derived dangling edge ids")


def _input_has_fact(snapshot: dict, gold: dict, fact: dict) -> bool:
    aliases = {normalize(v) for v in fact["values"]}
    collections = {"tasks": "task", "candidates": "intent", "goalTracks": "goal", "agentTasks": "agent_task"}
    refs = _refs(gold)
    for collection, kind in collections.items():
        for record in snapshot.get(collection, []):
            if (kind, record.get("id")) not in refs:
                continue
            field = fact["field"]
            business = record.get("business_state")
            business = business if isinstance(business, dict) else {}
            commit = business.get("commit")
            accepted_business = isinstance(commit, dict) and bool(commit.get("command_id"))
            if field == "progress":
                values = [record.get(k) for k in ("progress_status", "progressStatus", "business_status", "status")]
                progress = business.get("progress")
                if accepted_business and isinstance(progress, dict):
                    values.append({"in_progress": "running"}.get(progress.get("value"), progress.get("value")))
            elif field == "execution":
                values = [record.get("execution_status"), record.get("status")] if kind == "agent_task" else []
            elif field in {"current_summary", "next_step"}:
                item = business.get("summary" if field == "current_summary" else "next_step")
                values = [item.get("value")] if accepted_business and isinstance(item, dict) else []
            elif field in {"gate_reason", "gate_release_condition", "gate_waiting_for"}:
                key = field.removeprefix("gate_")
                values = [(gate.get(key) or {}).get("value") for gate in business.get("gates", [])
                          if isinstance(gate, dict) and gate.get("status") == "active"
                          and isinstance(gate.get(key), dict)] if accepted_business else []
            elif field == "blocking_reason":
                values = [record.get("blocking_reason")]
                if accepted_business:
                    values.extend(gate["reason"].get("value") for gate in business.get("gates", [])
                                  if isinstance(gate, dict) and gate.get("status") == "active"
                                  and gate.get("scope") == "workstream" and isinstance(gate.get("reason"), dict))
            else:
                raw = record.get(field)
                values = raw if isinstance(raw, list) else [raw]
            if any(normalize(value) in aliases for value in values if isinstance(value, str)):
                return True
    return False


def evaluate_checkpoint(checkpoint: dict, graph: dict, observation: dict, *, previously_blocked: set[str] | None = None) -> dict:
    gold = checkpoint["gold"]["workstreams"]
    predicted = [node for node in graph.get("nodes", []) if node.get("kind") == "workstream"]
    node_ids = [node.get("id") for node in graph.get("nodes", [])]
    if any(not isinstance(nid, str) or not nid for nid in node_ids) or len(node_ids) != len(set(node_ids)):
        raise ValueError("Observation graph has missing/duplicate node ids")
    brief_items = observation.get("briefs", [])
    briefs = {item["nodeId"]: item["brief"] for item in brief_items}
    if len(briefs) != len(brief_items) or set(briefs) != {node["id"] for node in predicted}:
        raise ValueError("Reading-model observations must cover each predicted workstream exactly once")
    cards = _observed_cards(observation, predicted)
    card_facts = [_card_facts(expected) for expected in gold]
    aligned = _align(predicted, gold)
    reverse = {j: i for i, j in aligned.items()}
    counts: dict[str, list[int]] = {name: [0, 0] for name in DEFINITIONS}
    failures = []

    def add(name, hit, total=1):
        counts[name][0] += int(hit)
        counts[name][1] += int(total)

    add("track_precision", len(aligned), len(predicted))
    add("track_recall", len(aligned), len(gold))
    pred_refs = [_refs(n.get("data", {})) for n in predicted]
    gold_pairs, pred_pairs = _pairs([_refs(g) for g in gold]), _pairs(pred_refs)
    add("grouping_pair_precision", len(gold_pairs & pred_pairs), len(pred_pairs))
    add("grouping_pair_recall", len(gold_pairs & pred_pairs), len(gold_pairs))
    memberships = Counter(ref for refs in pred_refs for ref in refs)
    add("duplicate_membership_rate", sum(max(0, n - 1) for n in memberships.values()), sum(memberships.values()))
    messages = {m["id"]: m for m in checkpoint["snapshot"].get("messages", [])
                if (m.get("metadata") or {}).get("lifecycleStatus", "active") == "active"}
    pred_evidence = set()
    gold_evidence = {(g["id"], mid) for g in gold for mid in g["evidenceIds"]}
    blocked_pred = set()
    blocked_gold = {g["id"] for g in gold if g["blocker"]["active"]}
    for i, node in enumerate(predicted):
        expected = gold[aligned[i]] if i in aligned else None
        gid = expected["id"] if expected else f"unmatched:{node['id']}"
        evidence = node.get("data", {}).get("evidence", [])
        for item in evidence:
            mid = item.get("id", "")
            pred_evidence.add((gid, mid))
            add("unavailable_evidence_rate", mid not in messages)
            if mid in messages:
                intact = isinstance(item.get("text"), str) and item["text"] == messages[mid].get("text")
                add("evidence_text_integrity", intact)
                if not intact:
                    failures.append({"type": "evidence_text_mismatch", "nodeId": node["id"], "evidenceId": mid})
        brief = briefs[node["id"]]
        if cards is not None and node.get("data", {}).get("progressStatus", {}).get("value") not in _CARD_TERMINAL:
            generic = _generic_card(cards[node["id"]])
            add("card_generic_attention_rate", generic)
            if generic:
                failures.append({"type": "generic_card_attention", "nodeId": node["id"], "content": cards[node["id"]]})
        for fields, value in _units(node, brief):
            supported = bool(expected and _supported(fields, value, expected))
            add("unsupported_assertion_rate", not supported)
            if not supported:
                failures.append({"type": "unsupported_assertion", "nodeId": node["id"], "fields": list(fields), "value": value})
        summary = brief.get("summary", {})
        quoted = summary.get("source") == "message"
        add("quote_fallback_rate", quoted)
        if quoted:
            message = messages.get(summary.get("evidenceId"), {})
            linked = expected and summary.get("evidenceId") in expected["evidenceIds"]
            add("quote_integrity", bool(linked and normalize(summary.get("text")) == normalize(message.get("text"))))
        if node.get("data", {}).get("progressStatus", {}).get("value") == "blocked":
            blocked_pred.add(gid)
    add("evidence_assignment_precision", len(pred_evidence & gold_evidence), len(pred_evidence))
    add("evidence_assignment_recall", len(pred_evidence & gold_evidence), len(gold_evidence))
    add("blocker_precision", len(blocked_pred & blocked_gold), len(blocked_pred))
    add("blocker_recall", len(blocked_pred & blocked_gold), len(blocked_gold))
    resolved = (previously_blocked or set()) & {g["id"] for g in gold if not g["blocker"]["active"]}
    add("stale_blocker_rate", len(blocked_pred & resolved), len(resolved))
    for j, expected in enumerate(gold):
        node = predicted[reverse[j]] if j in reverse else {}
        data = node.get("data", {})
        brief = briefs.get(node.get("id"), {})
        if cards is not None:
            content = cards.get(node.get("id"), {})
            for fact in card_facts[j]:
                hit = _card_matches(fact, content)
                add("card_key_fact_coverage", hit)
                if not hit:
                    failures.append({"type": "card_fact_missing", "workstreamId": expected["id"], "factId": fact["id"],
                                     "surface": fact["surface"], "expected": fact["values"], "measurementScope": "card_content_input"})
        units = _units(node, brief)
        available = {item["id"] for item in data.get("evidence", []) if item.get("id") in messages}
        for fact in expected["facts"]:
            covered = _matches(fact, units)
            # Explicitly unknown is a correct state label, not a positive claim.
            if fact["field"] == "progress" and node and normalize(data.get("progressStatus", {}).get("value")) in {normalize(v) for v in fact["values"]}:
                covered = True
            if fact["field"] == "execution" and node and normalize(data.get("executionStatus", {}).get("value")) in {normalize(v) for v in fact["values"]}:
                covered = True
            add("structured_fact_coverage", covered)
            if fact["critical"]:
                add("critical_fact_coverage", covered)
            if covered and fact["evidenceIds"]:
                add("fact_evidence_coverage", bool(available & set(fact["evidenceIds"])))
            if not covered:
                failures.append({"type": "missing_fact", "workstreamId": expected["id"], "factId": fact["id"],
                                 "field": fact["field"], "expected": fact["values"], "evidenceIds": fact["evidenceIds"],
                                 "gapLayer": "presentation_or_alignment" if _input_has_fact(checkpoint["snapshot"], expected, fact) else "undetermined_input_or_annotation"})
        add("progress_accuracy", bool(node and data.get("progressStatus", {}).get("value") == expected["progress"]))
        for field in ("owner", "deadline"):
            if expected.get(field):
                add(f"known_{field}_accuracy", normalize(brief.get(field)) in _field_aliases(expected, field))
        blocker = expected["blocker"]
        attention = brief.get("attention", {})
        if blocker["active"] and blocker.get("reasonValues"):
            recorded_reason = normalize(_displayed_blocking_reason(data, brief))
            hit = (expected["id"] in blocked_pred and bool(recorded_reason)
                   and recorded_reason in {normalize(v) for v in blocker["reasonValues"]})
            add("blocker_reason_coverage", hit)
        target = expected["attention"]
        exact_text = {normalize(attention.get("title")), normalize(attention.get("text"))}
        hit = attention.get("kind") in target["allowedKinds"] and (not target.get("requiredAny") or bool(exact_text & {normalize(v) for v in target["requiredAny"]}))
        add("attention_hit_rate", hit)
        if not hit:
            failures.append({"type": "attention_miss", "workstreamId": expected["id"], "expected": target, "actual": attention})
        primary = [f for f in expected["facts"] if f["critical"] and f["field"] in {"objective", "deliverable", "scope"}]
        if primary:
            summary = brief.get("summary", {})
            summary_field = summary.get("source", "").rsplit(".", 1)[-1]
            add("summary_target_hit_rate", any(_matches(f, [((summary_field,), normalize(summary.get("text")))]) for f in primary))
    edges = graph.get("layoutEdges", []) + graph.get("relationEdges", [])
    ids = set(node_ids)
    add("dangling_edge_rate", sum(e.get("source") not in ids or e.get("target") not in ids for e in edges), len(edges))
    geometry = observation.get("geometry")
    if geometry is not None:
        _validate_geometry(graph, geometry)
        add("card_overlap_rate", len(geometry["cardOverlapPairs"]), geometry["cardPairCount"])
        add("evidence_ring_violation_rate", len(geometry["evidenceRingViolations"]), geometry["evidenceCount"])
    metrics = {name: ratio(*values, name) for name, values in counts.items()}
    return {"checkpointId": checkpoint["id"], "metrics": metrics, "failures": failures,
            "alignment": [{"nodeId": predicted[i]["id"], "workstreamId": gold[j]["id"]} for i, j in aligned.items()],
            "unmatchedWorkstreams": [g["id"] for j, g in enumerate(gold) if j not in reverse],
            "unexpectedNodes": [n["id"] for i, n in enumerate(predicted) if i not in aligned],
            "measurementScope": observation.get("measurementScope", "external_read_model"),
            "geometryMeasured": geometry is not None, "cardContentMeasured": cards is not None}


def aggregate_metrics(results: list[dict]) -> dict:
    """Micro-average counts, never percentages with different denominators."""
    return {name: ratio(sum(r["metrics"][name]["numerator"] for r in results),
                        sum(r["metrics"][name]["denominator"] for r in results), name) for name in DEFINITIONS}


def check_thresholds(metrics: dict, thresholds: dict) -> dict:
    checks = []
    for name, config in thresholds.items():
        if name not in metrics:
            raise ValueError(f"Unknown threshold metric: {name}")
        if name in DESCRIPTIVE_ONLY:
            raise ValueError(f"{name} is descriptive-only and cannot be a one-sided quality threshold")
        minimum = config.get("minimumDenominator", 1)
        target = config.get("target")
        if isinstance(target, bool) or not isinstance(target, (int, float)) or not 0 <= target <= 1:
            raise ValueError(f"{name}: target must be a finite ratio between 0 and 1")
        if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum < 1:
            raise ValueError(f"{name}: minimumDenominator must be a positive integer")
        metric = metrics[name]
        if metric["denominator"] < minimum or metric["value"] is None:
            status = "insufficient_data"
        else:
            passed = metric["value"] <= target if metric["direction"] == "lower" else metric["value"] >= target
            status = "passed" if passed else "failed"
        checks.append({"metric": name, "status": status, "target": target, **metric})
        checks[-1]["status"] = status
    overall = "failed" if any(c["status"] == "failed" for c in checks) else "insufficient_data" if not checks or any(c["status"] == "insufficient_data" for c in checks) else "passed"
    return {"status": overall, "checks": checks}
