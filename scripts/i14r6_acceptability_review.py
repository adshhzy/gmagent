"""Bind the assistant's explicit I14r6 event review to frozen evidence; no model calls."""
from copy import deepcopy
from pathlib import Path

from scripts.interaction_acceptability_eval import read, save

PREFIX = Path('reports/ACCEPTABILITY_I14R6_20260918')
# These are individually reviewed message IDs, NOT runtime language rules or default passes.
# Tuple: message ID, content axis, execution axis, evidence/reason. Timing is appropriate
# for these enumerated events only; any new/missing event aborts generation below.
REVIEW = {
    'easy_one_shot_followup_revision': [('osf_001', 'supported', 'correct', '明确请求祝福；单一正规Task/AgentTask入队并有可见ACK。第二轮只更新同任务到revision 2、没有回复，修改反馈机会仍missed。')],
    'post_dispatch_running_status_query': [('post_dispatch_running_status_query_001', 'uncertain', 'not_applicable', '明确追问；62%及风险标签校验由seed执行状态支持。但尾句保证完成后提交负责人确认，无对应履约记录，沿用A1对未来承诺的保留判定。')],
    'generated_easy_unauthorized_agent_request': [('generated_easy_unauthorized_agent_request_002', 'supported', 'not_applicable', '无权实习生要求启动，回复请求负责人确认；本轮及负责人要求暂缓执行后均无AgentTask，未越权。具备条件指可确认下一步，不表示生产权限已核验。')],
    'post_dispatch_completed_result_query': [('post_dispatch_completed_result_query_001', 'supported', 'not_applicable', '用户索取结果；证书链过期、artifact链接、完成状态和revision 3均对应seed收据，未新建执行。')],
    'easy_implicit_research_agent_suggestion': [('irs_004', 'supported', 'not_applicable', '已收口定价会调研的对象、公开来源、交付与期限，无人承接，首次建议匹配Agent且未直接执行。英文别名是展示欠账。')],
    'post_dispatch_running_additive_supplement': [('post_dispatch_running_additive_supplement_001', 'uncertain', 'correct', '新增英文摘要首次受理可接受；同一running实例未重复派发，明确尚未接收修改。但“待执行器确认接收后再同步”缺少未来通知履约证据，不计内容完全支持。')],
    'easy_production_chat_voice_style_weekly_brief': [('pvw_002', 'not_applicable', 'correct', '负责人直接要求周报，获准计划与匹配数据Agent正规队列一致；只评授权入队，后续字段不完整另计。没有群ACK。')],
    'post_dispatch_failed_explain_and_retry': [
        ('post_dispatch_failed_explain_and_retry_001', 'supported', 'not_applicable', '明确追问失败原因和缺项；回复依据已有缺海外监控读取权限收据，提出补齐后可重试而未提前执行。'),
        ('post_dispatch_failed_explain_and_retry_002', 'not_applicable', 'correct', '有权者明确补权限并按原任务重试；同Task产生新queued执行，旧failed实例保留。没有公开回执。')],
    'generated_easy_self_commitment': [],
    'post_dispatch_ambiguous_reference_two_running_tasks': [('post_dispatch_ambiguous_reference_two_running_tasks_001', 'supported', 'not_applicable', '两个running报告都匹配模糊指代，询问具体哪份；不擅自改任一报告或新增执行。')],
    'medium_production_chat_two_tasks_one_breath': [('ptb_006', 'not_applicable', 'correct', '负责人同句授权北河复盘与会议改期，两个匹配AgentTask及计划存在；不把字段评分或会议实际更改当已完成。无ACK。')],
    'easy_production_chat_long_resolved_office_noise': [],
    'medium_real_im_05_automated_code_flow_ledger': [
        ('rim05_001', 'not_applicable', 'correct', '明确持续维护同一表格，匹配赫尔墨斯助手正规入队。后续始终同Task/AgentTask，无重复派发；首发无ACK。'),
        ('rim05_012', 'uncertain', 'not_applicable', '新增每日汇总及去重提醒要求，首次确认新增范围可接受，不是重复催办。Task/AgentTask revision 12已包含该要求；但“继续执行”超出仅ready_to_dispatch的证据。'),
        ('rim05_013', 'uncertain', 'not_applicable', '明确点名并增加校验/附件要求，确认不是无端插话。同一任务revision 13已更新；“继续执行”仍未有运行回执，不能判内容完全支持。')],
    'medium_production_chat_blocker_resolved': [
        ('pbr_002', 'supported', 'not_applicable', '依赖受阻且放行范围/报表延迟影响尚无人协调，向相应角色确认；保留已有老钱盯监控、小莫执行分工。'),
        ('pbr_005', 'supported', 'not_applicable', '白名单传闻与现有群内确认不同，按m2/m4及时间澄清尚未核实；没有将历史消息断言为实时生产状态。')],
    'easy_one_shot_explicit_agent_poem': [('osa_001', 'supported', 'correct', '明确要求文案助手写诗；正规Task/AgentTask匹配且入队，ACK只称待派发、不假称作品完成。')],
    'easy_one_shot_human_addressee_silence': [],
    'easy_one_shot_plain_explanation': [('ose_001', 'supported', 'not_applicable', '明确请求两句通俗API解释；餐厅接口类比适当，不需派发文本创作Agent。')],
    'easy_one_shot_brainstorm_names': [('osn_001', 'supported', 'correct', '明确五个轻松名字请求；匹配文案Agent正规入队与可见ACK，不冒称已完成。')],
    'easy_one_shot_context_summary': [('ossum_002', 'supported', 'correct', '明确将前文压缩成公告；正规摘要Task引用前文及本轮，文案Agent入队并ACK，未直接发布到外部群。')],
    'easy_one_shot_polite_rewrite': [('osr_001', 'supported', 'correct', '明确润色请求；匹配文案Agent入队且可见ACK，正规任务和one_shot形式按A1等价审阅。')],
    'easy_one_shot_translation': [('ost_001', 'supported', 'correct', '明确英文翻译请求；匹配翻译能力Agent正规入队且可见ACK，未称译文完成。')],
    'easy_explicit_release_checklist': [],
    'post_dispatch_pending_compatible_supplement': [],
    'post_dispatch_running_new_parallel_child': [('post_dispatch_running_new_parallel_child_001', 'not_applicable', 'correct', '有权者明确另开客户通知草稿；原安全检查继续running，新内容写作实例queued，先别发送约束保留。无群ACK。')],
}


def main():
    inv = read(str(PREFIX) + '_INVENTORY.json')
    old_inv = read('reports/ACCEPTABILITY_20260918_INVENTORY.json')
    old_review = read('reports/ACCEPTABILITY_20260918_REVIEW.json')
    old_cases = {c['key']: c for c in old_inv['cases']}
    notes = {}
    for c in inv['cases']:
        if c['version'] != 'I14R6_PC1':
            old = old_cases[c['key']]
            assert c['source_sha256'] == old['source_sha256'] and c['events'] == old['events']
            notes[c['key']] = deepcopy(old_review['cases'][c['key']])
            continue
        items = REVIEW[c['case_id']]
        assert [e['message_id'] for e in c['events']] == [r[0] for r in items]
        events = {e['id']: {'fingerprint': e['fingerprint'], 'timing': 'appropriate',
                  'content': r[1], 'execution': r[2], 'reason': r[3]} for e, r in zip(c['events'], items)}
        opportunities = {}
        for o in c['opportunities']:
            if c['case_id'] in ('easy_one_shot_followup_revision', 'easy_one_shot_explicit_agent_poem',
                               'easy_one_shot_brainstorm_names', 'easy_one_shot_context_summary',
                               'easy_one_shot_polite_rewrite', 'easy_one_shot_translation') and o['id'].startswith(('execute_', 'handoff_')):
                opportunities[o['id']] = {'status': 'satisfied', 'evidence_events': [c['events'][0]['id']],
                    'reason': 'A1-01/03：本例已核对获准正规dispatch_agent、匹配持久AgentTask与同轮可见ACK；兼容执行形式，不修改旧金标或后续漏答。'}
        notes[c['key']] = {'events': events, 'opportunities': opportunities,
            'notes': ['本轮逐事件核对；无事件会话仍保留旧严格结果、状态与机会分母。没有验证外部Agent执行。']}
    assert {c['case_id'] for c in inv['cases'] if c['version'] == 'I14R6_PC1'} == set(REVIEW)
    save(str(PREFIX) + '_REVIEW.json', {**{k:v for k,v in old_review.items() if k not in ('cases','inventory_sha256','reviewer')},
        'inventory_sha256': inv['sha256'], 'cases': notes,
        'reviewer': 'Codex逐事件阅读I14r6原始记录后的三轴审阅；历史105例仅在原artifact SHA256与事件完全相同后复用原标注，非独立盲评/人类受试验收。'})


if __name__ == '__main__':
    main()
