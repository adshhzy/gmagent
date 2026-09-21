from scripts import i16_eval as e


def test_primary35_untouched_and_four_diagnostics_have_continuous_messages():
    b=e.cohort();old=e.old.cohort()
    assert len(b['case_ids'])==39 and len(b['diagnostics_only'])==4
    for cid in old['case_ids']:
        for field in ('cases','contracts','clocks'):
            assert b[field][cid]==old[field][cid]
    for cid in b['diagnostics_only']:
        c=b['cases'][cid]
        assert len(c['messages'])>=3 and not c.get('initial_snapshot')
        assert len({m['id'] for m in c['messages']})==len(c['messages'])
        assert not c['checkpoints'] and not b['contracts'][cid]


def test_paired_plan_does_not_enable_broad_lifecycle(tmp_path):
    b=e.cohort();rs=e.schedule(tmp_path,b['case_ids'])
    assert len(rs)==78 and len({r['output'] for r in rs})==78
    for i in range(0,78,2):
        assert rs[i]['case_id']==rs[i+1]['case_id']
        assert {rs[i]['arm'],rs[i+1]['arm']}==set(e.ARMS)
    assert e.FLAGS['I16_NARROW']['GM_AGENT_RECEIPT_CONTRACT']=='0'
    assert e.FLAGS['I16_NARROW']['GM_AGENT_EXECUTION_CONTROL_VERSION']=='legacy'
    assert e.FLAGS['ENTRY_ONLY']['GM_AGENT_LIFECYCLE_CONTRACT_VERSION']=='legacy'
    assert e.FLAGS['I16_NARROW']['GM_AGENT_LIFECYCLE_CONTRACT_VERSION']=='i16'
