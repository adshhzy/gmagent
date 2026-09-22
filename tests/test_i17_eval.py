from pathlib import Path
from scripts import i17_eval as e, i16_fixtures as old


def test_registered_cohort_preserves_old_inputs_and_completes_both_arms():
    b=e.cohort(); previous=old.cohort()
    assert len(b['case_ids'])==41 and len(set(b['case_ids']))==41
    assert sum(len(c['messages']) for c in b['cases'].values())==171
    for cid in previous['case_ids']:
        for key in ('cases','contracts','clocks'): assert b[key][cid]==previous[key][cid]
    s=e.schedule(Path('campaign'),b['case_ids'])
    assert len(s)==82 and len({(r['arm'],r['case_id']) for r in s})==82
    assert len(b['diagnostics_only'])==6
    assert e.FLAGS['I16_CONTROL']['GM_AGENT_LIFECYCLE_CONTRACT_VERSION']=='i16'
    assert e.FLAGS['I17_INSTRUCTION']['GM_AGENT_LIFECYCLE_CONTRACT_VERSION']=='i17'
