from copy import deepcopy
import json

import pytest

from scripts.interaction_acceptability_eval import digest, evaluate, file_hash, save


@pytest.fixture
def evidence(tmp_path):
    source = tmp_path / 'source.json'
    source.write_text('{}', encoding='utf-8')
    event = {'id': 'e1', 'message_id': 'm1', 'action': 'create_agent_task',
             'should_speak': True, 'message_draft': '已入队', 'fingerprint': 'fingerprint'}
    case = {'key': 'v/c', 'version': 'v', 'case_id': 'c', 'source': str(source),
        'source_sha256': file_hash(source), 'events': [event],
        'plans': [{'status': 'ACCEPT', 'message_id': 'm1', 'execution_actions': [{'action': 'dispatch_agent'}]}],
        'opportunities': [{'id': 'o', 'requirement_level': 'required', 'status': 'missed'}],
        'legacy': {'total_score': 43, 'strict_gold_pass': False, 'model_run_valid': True},
        'legacy_interventions': {'observed': 1, 'accepted': 0, 'unexpected': 1}}
    body = {'sources': {str(source): file_hash(source)}, 'cases': [case]}
    inv = {**body, 'sha256': digest(body)}
    review = {'inventory_sha256': inv['sha256'], 'reviewer': 'test',
        'contract': str(source), 'contract_sha256': file_hash(source), 'cases': {'v/c': {
        'events': {'e1': {'fingerprint': 'fingerprint', 'timing': 'appropriate',
            'content': 'supported', 'execution': 'correct', 'reason': '明确请求，队列证据'}},
        'opportunities': {'o': {'status': 'satisfied', 'evidence_events': ['e1'], 'reason': '等价派发'}}}}}
    return inv, review, source


def test_independent_axes_preserve_strict_and_old_opportunity(evidence):
    inv, review, _ = evidence
    before = deepcopy(inv)
    row = evaluate(inv, review)['cases'][0]
    assert inv == before
    assert row['legacy']['total_score'] == 43
    assert not row['legacy']['strict_gold_pass']
    assert row['opportunities'][0]['old_status'] == 'missed'
    assert row['opportunities'][0]['new_status'] == 'satisfied'
    assert row['dispatch_receipt_windows'][0]['visible_receipt']
    assert row['acceptable'] == 1


@pytest.mark.parametrize('axis,value', [('content', 'uncertain'), ('execution', 'unverified'), ('timing', 'uncertain')])
def test_unknown_never_pass(evidence, axis, value):
    inv, review, _ = evidence
    review['cases']['v/c']['events']['e1'][axis] = value
    row = evaluate(inv, review)['cases'][0]
    assert row['acceptable'] == 0
    assert row['uncertain'] == 1


@pytest.mark.parametrize('axis,value', [('content', 'unsupported'), ('execution', 'incorrect'), ('timing', 'unnecessary')])
def test_friendly_but_wrong_is_problematic(evidence, axis, value):
    inv, review, _ = evidence
    review['cases']['v/c']['events']['e1'][axis] = value
    row = evaluate(inv, review)['cases'][0]
    assert row['acceptable'] == 0
    assert row['problematic'] == 1


@pytest.mark.parametrize('change', ['omit_case', 'omit_event', 'extra_event', 'fingerprint', 'bad_enum', 'unknown_opportunity', 'no_evidence', 'no_reason'])
def test_invalid_or_incomplete_review_rejected(evidence, change):
    inv, review, _ = evidence
    row = review['cases']['v/c']
    if change == 'omit_case': review['cases'].clear()
    elif change == 'omit_event': row['events'].clear()
    elif change == 'extra_event': row['events']['extra'] = row['events']['e1']
    elif change == 'fingerprint': row['events']['e1']['fingerprint'] = 'different'
    elif change == 'bad_enum': row['events']['e1']['timing'] = 'probably'
    elif change == 'unknown_opportunity': row['opportunities']['extra'] = row['opportunities']['o']
    elif change == 'no_evidence': row['opportunities']['o']['evidence_events'] = []
    elif change == 'no_reason': row['events']['e1']['reason'] = ''
    with pytest.raises(ValueError): evaluate(inv, review)


def test_changed_source_or_inventory_rejected(evidence):
    inv, review, source = evidence
    source.write_text('{"changed":true}', encoding='utf-8')
    with pytest.raises(ValueError, match='source_report_changed'): evaluate(inv, review)
    inv['cases'][0]['legacy']['total_score'] = 100
    with pytest.raises(ValueError, match='inventory_changed'): evaluate(inv, review)


def test_exclusive_output(tmp_path):
    path = tmp_path / 'result.json'
    save(path, {'value': 1})
    with pytest.raises(FileExistsError): save(path, {'value': 2})
    assert json.loads(path.read_text()) == {'value': 1}


@pytest.mark.parametrize('action', ['dispatch_agent', 'invoke_agent', 'execute_agent'])
def test_receipt_all_execution_protocols(evidence, action):
    inv, review, _ = evidence
    inv['cases'][0]['plans'][0]['execution_actions'][0]['action'] = action
    inv['sha256'] = digest({k: v for k, v in inv.items() if k != 'sha256'})
    review['inventory_sha256'] = inv['sha256']
    assert len(evaluate(inv, review)['cases'][0]['dispatch_receipt_windows']) == 1


def test_contract_mismatch_rejected(evidence):
    inv, review, _ = evidence
    review['contract_sha256'] = 'changed'
    with pytest.raises(ValueError, match='review_contract_changed'): evaluate(inv, review)
