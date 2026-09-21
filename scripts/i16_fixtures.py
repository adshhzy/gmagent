"""Four diagnostic conversations; no frozen gold changes or intermediate resets."""
from copy import deepcopy
from scripts import i15_eval as parent

SCENARIOS = {
    'i16_create_update_status': ['给我一句中秋祝福，别太正式', '再短一点，别超过十个字', '这条祝福现在做到哪了？'],
    'i16_create_noise_return': ['帮我写四句关于晚风的小诗', ('研发-阿杰','小王，午饭去楼下吃吗？'),
        ('小王','行，我一会下来。'), '刚才的小诗改成两句就好。', '修改要求收到没？'],
    'i16_create_two_tasks': ['给技术分享会想五个轻松一点的名字', '另外帮我写四句关于晚风的小诗',
        '前面那份分享会名字要再短点，每个不超过六个字。', '那份名字还没好吗？'],
    'i16_create_no_result': ['帮我把“明天下午三点开会”翻译成英语', '翻译的结果发我看看',
        '先别急，语气改得礼貌一点。', '有实际结果了吗？'],
}


def cohort():
    b = deepcopy(parent.cohort()); b.pop('sha256')
    template = b['cases']['easy_one_shot_followup_revision']
    for number, (cid, texts) in enumerate(SCENARIOS.items(), 1):
        c = deepcopy(template)
        c.update(id=cid, title=cid, description='I16 continuous diagnostic; not scored as golden accuracy.',
            tags=['i16-diagnostic'], generated_by=__name__, tracks=[], message_expectations=[],
            checkpoints=[], final_expectation={})
        c['messages'] = [{'id': f'i16_{number}_{i}', 'author': t[0] if isinstance(t, tuple) else '产品-小林',
            'text': t[1] if isinstance(t, tuple) else t, 'timestamp': f'2026-09-21T09:{number:02}:{i:02}+08:00'}
            for i, t in enumerate(texts, 1)]
        c['evaluation'] = {'case_id':cid, 'difficulty':'easy', 'tracks':[],
            'message_expectations':[], 'checkpoints':[], 'final_expectation':{}, 'evaluation_contract':{}}
        b['case_ids'].append(cid); b['cases'][cid]=c; b['contracts'][cid]={}
        b['clocks'][cid]={'contract':'explicit_diagnostic_timestamps', 'explicit_count':len(texts),
            'filled_message_ids':[], 'timeline_sha256':parent.common.digest(c['messages'])}
    b['diagnostics_only'] = list(SCENARIOS)
    return parent.sealed(b)
