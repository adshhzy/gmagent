from copy import deepcopy

from scripts import i15_analysis as analysis


def test_request_audit_distinguishes_prompt_schema_and_context(monkeypatch):
    record = {'request': {'messages': [
        {'role': 'system', 'content': 'frozen system'},
        {'role': 'user', 'content': 'state A'}], 'tools': [{'function': {'name': 'observer'}}]},
        'response': {'choices': [{'message': {'content': 'response A'}}]}}
    other = deepcopy(record)
    other['request']['messages'][-1]['content'] = 'state B'
    other['response']['choices'][0]['message']['content'] = 'response B'
    monkeypatch.setattr(analysis, 'requests', lambda path: {('m1', ('observer',)): record if path.name == 'a' else other})
    plan = {'case_ids': ['case1'], 'schedule': [
        {'arm': 'A', 'case_id': 'case1', 'output': 'a'},
        {'arm': 'B', 'case_id': 'case1', 'output': 'b'}]}
    result = analysis.compare_requests(plan, 'A', 'B')['counts']['observer']
    assert result['same_system_prompt'] == result['same_schema'] == 1
    assert result['same_full_request'] == result['identical_request_different_output'] == 0
    other['request'] = deepcopy(record['request'])
    result = analysis.compare_requests(plan, 'A', 'B')['counts']['observer']
    assert result['same_full_request'] == result['identical_request_different_output'] == 1


def test_analysis_rejects_an_incomplete_campaign(tmp_path):
    (tmp_path/'schedule.jsonl').write_text('', encoding='utf-8')
    import pytest
    with pytest.raises(ValueError, match='all105_first_attempts_required'):
        analysis.analyze({'output': str(tmp_path), 'schedule': [
            {'arm': 'A', 'case_id': 'unrun'}]})


def test_analysis_rejects_an_active_campaign(tmp_path):
    (tmp_path/'scheduler.lock').touch()
    import pytest
    with pytest.raises(ValueError, match='campaign_still_running'):
        analysis.analyze({'output': str(tmp_path)})
