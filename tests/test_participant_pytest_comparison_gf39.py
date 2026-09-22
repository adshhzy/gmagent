from pathlib import Path

import pytest

from scripts.compare_participant_pytest_gf39 import compare, read_cases


def report(tmp_path: Path, name: str, rows: str):
    path = tmp_path / name
    path.write_text('<testsuites><testsuite>' + rows + '</testsuite></testsuites>', encoding='utf-8')
    return path


def test_failed_error_skipped_and_new_are_not_passes(tmp_path):
    before = report(tmp_path, 'before.xml', '<testcase classname="tests.a" name="a"/><testcase classname="tests.a" name="b"><failure>old</failure></testcase>')
    after = report(tmp_path, 'after.xml', '<testcase classname="tests.a" name="a"><error>boom</error></testcase><testcase classname="tests.a" name="b"/><testcase classname="tests.a" name="c"><skipped/></testcase>')
    result = compare(before, after)
    assert result['before'] == {'passed': 1, 'failed': 1}
    assert result['after'] == {'error': 1, 'passed': 1, 'skipped': 1}
    assert result['newSharedFailures'] == 1
    assert result['newCases'][0]['status'] == 'skipped'
    assert result['transitions'][0]['failure'] == 'boom'


def test_only_exact_legacy_timestamp_parameter_is_normalized(tmp_path):
    cls = 'tests.test_participant_semantic_guard'
    name = 'test_guard_requires_current_actor_scope_and_live_draft'
    before = report(tmp_path, 'before.xml', f'<testcase classname="{cls}" name="{name}[last_related_at-123.4]"/><testcase classname="tests.a" name="n[123.4]"/>')
    after = report(tmp_path, 'after.xml', f'<testcase classname="{cls}" name="{name}[last_related_at-456.7]"/><testcase classname="tests.a" name="n[456.7]"/>')
    result = compare(before, after)
    assert result['sharedCases'] == 1
    assert len(result['newCases']) == len(result['removedCases']) == 1


def test_duplicate_identity_is_rejected(tmp_path):
    path = report(tmp_path, 'duplicate.xml', '<testcase classname="tests.a" name="a"/><testcase classname="tests.a" name="a"/>')
    with pytest.raises(ValueError, match='duplicate_test_identity'):
        read_cases(path)


def test_empty_report_is_not_success(tmp_path):
    with pytest.raises(ValueError, match='empty_junit_report'):
        read_cases(report(tmp_path, 'empty.xml', ''))
