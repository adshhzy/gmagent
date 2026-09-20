"""Offline preregistration checks: identity and profile separation."""
from scripts import i15_eval as e


def test_selected_cases_are_original_and_complete():
    data=e.cohort();full=e.checked(e.reused.FULL)
    assert len(data['case_ids'])==35
    assert len(data['i15_provenance']['directory11'])==11
    for cid in data['case_ids']:
        for field in ('cases','contracts','clocks'):
            assert data[field][cid]==full[field][cid]


def test_rotating_three_arm_schedule_and_scoped_flags(tmp_path):
    data=e.cohort();rows=e.schedule(tmp_path,data['case_ids'])
    assert len(rows)==105 and len({r['output'] for r in rows})==105
    for i in range(0,105,3):
        assert {r['arm'] for r in rows[i:i+3]}==set(e.ARMS)
        assert len({r['case_id'] for r in rows[i:i+3]})==1
    assert e.FLAGS['GUARDED_OFF']==e.FLAGS['ENTRY_ONLY']
    assert e.ARMS['GUARDED_OFF']=='off' and e.ARMS['ENTRY_ONLY']=='i11'
    assert e.FLAGS['ENTRY_ONLY']['GM_AGENT_LIFECYCLE_CONTRACT_VERSION']=='legacy'
    assert e.FLAGS['ENTRY_ONLY']['GM_AGENT_EXECUTION_CONTROL_VERSION']=='legacy'
