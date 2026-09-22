"""I16 unchanged plus two continuous native-instruction diagnostics."""
from copy import deepcopy
from scripts import i16_fixtures as old
from scripts import i15_eval as parent

SCENARIOS = {
    'i17_retain_unchanged_requirements': ['写四句关于晚风的小诗，不要押韵，不要出现人名',
        '改成两句', '语气再轻松一点'],
    'i17_reverse_quantity_change': ['写四句关于晚风的小诗，不要押韵',
        '改成两句', '还是四句吧，不押韵这条不变'],
}


def cohort():
    b=deepcopy(old.cohort()); b.pop('sha256')
    template=b['cases']['easy_one_shot_followup_revision']
    for number,(cid,texts) in enumerate(SCENARIOS.items(),1):
        c=deepcopy(template)
        c.update(id=cid,title=cid,description='I17 continuous diagnostic; not golden accuracy.',
            tags=['i17-diagnostic'],generated_by=__name__,tracks=[],message_expectations=[],
            checkpoints=[],final_expectation={})
        c['messages']=[{'id':f'i17_{number}_{i}','author':'产品-小林','text':t,
            'timestamp':f'2026-09-22T09:{number:02}:{i:02}+08:00'} for i,t in enumerate(texts,1)]
        c['evaluation']={'case_id':cid,'difficulty':'easy','tracks':[],
            'message_expectations':[],'checkpoints':[],'final_expectation':{},'evaluation_contract':{}}
        b['case_ids'].append(cid);b['cases'][cid]=c;b['contracts'][cid]={}
        b['clocks'][cid]={'contract':'explicit_diagnostic_timestamps','explicit_count':len(texts),
            'filled_message_ids':[],'timeline_sha256':parent.common.digest(c['messages'])}
    b['diagnostics_only'] += list(SCENARIOS)
    return parent.sealed(b)
