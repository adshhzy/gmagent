import asyncio
import json
from dataclasses import replace

import pytest

from gmagent.group_formation.participant_semantic_retry import bounded_typed_proposal
from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participants import ParticipantEdit
from gmagent.openai_compatible_chat import OpenAICompatibleAPIError
from tests.test_participant_operation_iteration import compiler
from tests.test_group_formation_participants import setup
from tests.test_participant_name_contracts import seed


def response(actions, route="related", ask=None):
    return json.dumps(dict(route=route, draft=1, ask=ask, actions=actions), ensure_ascii=False)


def query():
    return {"kind":"query", "mode":"status", "proposalIndices":None, "evidence":"看看名单"}


def invoke(caller, validate, repair=True):
    return asyncio.run(bounded_typed_proposal({"text":"看看名单"}, caller=caller,
        compile_proposal=validate, model="synthetic", timeout=1, budget=256, repair=repair))


def test_schema_reread_is_bounded_and_accounts_for_both_calls():
    calls=[]
    async def caller(payload, **kwargs):
        calls.append((payload,kwargs))
        raw = "{}" if len(calls)==1 else response([query()])
        try:
            parsed=kwargs["parse_output"](raw)
        except ValueError as e:
            e.response_meta={"usage":{"input_tokens":100,"output_tokens":20}}
            raise
        return parsed, {"usage":{"input_tokens":120,"output_tokens":30}}
    parsed,meta=invoke(caller,lambda p:(ParticipantEdit(action="query"),"llm"))
    assert len(calls)==2 and calls[1][0]["text"]==calls[0][0]["text"]
    assert calls[1][0]["validation"]["stateChanged"] is False
    assert all(c[1]["max_output_tokens"]==256 and c[1]["retry_limit"]==0 for c in calls)
    assert meta["usage"] == {"input_tokens":220,"output_tokens":50}
    assert [a["rawSchemaValid"] for a in meta["semanticAttempts"]] == [False,True]


@pytest.mark.parametrize("error", [TimeoutError(), OpenAICompatibleAPIError("synthetic",400,"schema rejected")])
def test_transport_failure_never_enters_semantic_retry(error):
    calls=[]
    async def caller(*args,**kwargs):
        calls.append(1)
        raise error
    with pytest.raises(type(error)):
        invoke(caller,lambda p:None)
    assert len(calls)==1 and len(error.semantic_attempts)==1


def test_ambiguity_not_guessed_and_feature_off_stays_one_call():
    calls=[]
    async def caller(payload,**kwargs):
        calls.append(payload)
        return kwargs["parse_output"](response([],route="ambiguous",ask="identity")), {}
    parsed,meta=invoke(caller,lambda p:(ParticipantEdit(action="clarify",semantic_metrics={"rejectionCode":"identity"}),"llm"))
    assert parsed.route=="ambiguous" and len(calls)==1
    calls.clear()
    invoke(caller,lambda p:(ParticipantEdit(action="clarify",semantic_metrics={"rejectionCode":"identity"}),"llm"),repair=False)
    assert len(calls)==1


def test_second_proposal_still_needs_current_confirmation_authority(compiler):
    context,draft,resolver=compiler
    calls=[]
    async def caller(payload,**kwargs):
        calls.append(payload)
        return kwargs["parse_output"](response([{"kind":"control","mode":"create","evidence":"看看名单"}])),{}
    parsed,meta=invoke(caller,lambda p:compile_operations(p,replace(context,text="看看名单"),[draft],resolver))
    edit,_=compile_operations(parsed,replace(context,text="看看名单"),[draft],resolver)
    assert len(calls)==2 and edit.action=="clarify" and not edit.confirm_after_edit
    assert all(a["rejectionCode"]=="control" for a in meta["semanticAttempts"])


def test_retry_has_no_partial_write_and_keeps_revision_cas(setup,monkeypatch):
    service,context,groups=setup
    prior=seed(service,context)
    original=service.repository.load(context).model_dump()
    calls=[]
    async def caller(payload,**kwargs):
        assert service.repository.load(context).model_dump()==original
        calls.append(payload)
        # Wrong evidence on first call; next call translates the actual source.
        evidence="名字都对" if len(calls)==1 else "群名改成对齐群"
        return kwargs["parse_output"](response([{"kind":"name","value":"对齐群","evidence":evidence}])),{}
    monkeypatch.setenv("GM_PARTICIPANT_OPERATION_PROTOCOL","typed_repair")
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill",caller)
    current=replace(context,text="群名改成对齐群",message_id="bounded-retry")
    edit,mode=asyncio.run(service.interpret(current,prior,route_candidates=[prior]))
    assert len(calls)==2 and edit.display_name=="对齐群" and not groups
    saved=service.apply(current,edit,mode,draft_id=prior.id,expected_revision=prior.revision)
    assert saved.display_name=="对齐群" and saved.purpose==prior.purpose
    assert saved.revision==prior.revision+1 and saved.routing_trace["semanticCalls"]==2
    with pytest.raises(ValueError,match="draft_revision_conflict"):
        service.apply(replace(current,message_id="stale-retry"),edit,mode,draft_id=prior.id,expected_revision=prior.revision)


def test_evaluator_retains_first_error_and_sums_reread_usage():
    from tests.test_participant_conversations_evaluation import evaluate,scenario,turn
    calls=[]
    async def caller(payload,**kwargs):
        calls.append(payload)
        raw="{}" if len(calls)==1 else response([{**query(),"evidence":payload["text"]}])
        try:
            parsed=kwargs["parse_output"](raw)
        except ValueError as e:
            e.response_meta={"usage":{"input_tokens":100,"output_tokens":20}}
            raise
        return parsed,{"provider":"synthetic-test","usage":{"input_tokens":200,"output_tokens":40}}
    report=evaluate(scenario(turn("把现在这份名单念一下",action="query",mutation=False,fields={"queryKind":"status"})),
        live=True,caller=caller,parser_protocol="typed_repair")
    row=report["turns"][0]
    assert row["passed"] and row["semanticAttemptCount"]==2
    assert row["firstPassRawSchemaValid"] is False and row["rawSchemaValid"] is True
    assert row["semanticAttemptRecords"][0]["semanticError"]=="schema_invalid"
    assert row["inputTokens"]==300 and row["outputTokens"]==60


def test_evaluator_http_error_zero_placeholder_is_unknown_usage():
    from tests.test_participant_conversations_evaluation import evaluate,scenario,turn
    async def caller(*args,**kwargs):
        e=OpenAICompatibleAPIError("synthetic",400,"schema rejected")
        e.planner_meta={"usage":{"input_tokens":0,"output_tokens":0}}
        raise e
    report=evaluate(scenario(turn("把现在这份名单念一下",action="query",mutation=False,fields={"queryKind":"status"})),
        live=True,caller=caller,parser_protocol="typed_repair")
    row=report["turns"][0]
    assert not row["passed"] and row["usageAvailable"] is False and row["inputTokens"] is None
    assert row["semanticAttemptCount"]==1


def test_two_attempts_share_one_deadline(monkeypatch):
    from types import SimpleNamespace
    from gmagent.group_formation import participant_semantic_retry as module
    elapsed = [0.0]
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: elapsed[0]))
    calls = []
    async def caller(payload, **kwargs):
        calls.append(kwargs["timeout_seconds"])
        elapsed[0] += 0.6 if len(calls) == 1 else 0.1
        return kwargs["parse_output"](response([query()])), {"usage": {"input_tokens": 2, "output_tokens": 1}}
    count = [0]
    def validate(parsed):
        count[0] += 1
        return ParticipantEdit(action="clarify" if count[0] == 1 else "query",
            semantic_metrics={"rejectionCode": "evidence"} if count[0] == 1 else {}), "llm"
    _, meta = invoke(caller, validate)
    assert calls == pytest.approx([1.0, 0.4])
    assert meta["usage"] == {"input_tokens": 4, "output_tokens": 2}


def test_state_conflict_does_not_buy_a_second_interpretation():
    calls = []
    async def caller(payload, **kwargs):
        calls.append(payload)
        return kwargs["parse_output"](response([query()])), {}
    _, meta = invoke(caller, lambda p: (ParticipantEdit(action="clarify",
        semantic_metrics={"rejectionCode": "count", "stateConflict": True}), "llm"))
    assert len(calls) == 1 and meta["semanticAttempts"][0]["stateConflict"] is True


def test_deadline_exhausted_does_not_start_second_call(monkeypatch):
    from types import SimpleNamespace
    from gmagent.group_formation import participant_semantic_retry as module
    elapsed = [0.0]
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: elapsed[0]))
    calls = []
    async def caller(payload, **kwargs):
        calls.append(1)
        elapsed[0] = 1.1
        return kwargs["parse_output"](response([query()])), {"usage": {"input_tokens": 2, "output_tokens": 1}}
    with pytest.raises(TimeoutError) as failure:
        invoke(caller, lambda p: (ParticipantEdit(action="clarify",
            semantic_metrics={"rejectionCode": "evidence"}), "llm"))
    assert len(calls) == 1 and len(failure.value.semantic_attempts) == 1
    assert failure.value.planner_meta["usage"] == {"input_tokens": 2, "output_tokens": 1}
