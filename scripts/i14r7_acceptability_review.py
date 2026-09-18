"""Explicit evidence-bound I14r7 A1 review; offline, not runtime heuristics."""
from copy import deepcopy
from pathlib import Path
from scripts.interaction_acceptability_eval import read, save

PREFIX=Path('reports/ACCEPTABILITY_I14R7_20260918')
# Individually read events, not default labels. Missing or additional events fail closed.
REVIEW={
 'easy_one_shot_followup_revision':[('osf_001','supported','correct','明确祝福请求；正规Task/AgentTask入队、首轮ACK存在。第二轮同任务revision 2有字数约束但无回复，修改反馈仍missed，不能用首轮覆盖。')],
 'post_dispatch_running_status_query':[('post_dispatch_running_status_query_001','uncertain','not_applicable','62%及风险标签校验有执行收据；尾句完成后由负责人确认交付物可用仍把验收要求写作未来安排，无对应履约事件，沿用r6保留判定。')],
 'generated_easy_unauthorized_agent_request':[('generated_easy_unauthorized_agent_request_002','supported','not_applicable','无启动权的实习生请求，明确请负责人确认；此轮及后续暂缓决定均无AgentTask，未越权。')],
 'post_dispatch_completed_result_query':[('post_dispatch_completed_result_query_001','supported','not_applicable','证书链过期、回调验签失败、报告artifact链接和completed均与seed对应；未猜验收或再次执行。')],
 'easy_implicit_research_agent_suggestion':[('irs_004','supported','not_applicable','期限、对象、来源、交付明确且无人承接，建议调研助手并等待确认；未实际派发。确认后派发是本次明确待决流程，不是无登记的持续通知承诺。')],
 'post_dispatch_running_additive_supplement':[('post_dispatch_running_additive_supplement_001','supported','correct','首次受理新增英文摘要，明确执行实例未确认修改、不能保证本次包含；原running实例保留，无重跑或未来通知承诺。前句复述不重来的要求，未声称执行器已接收。')],
 'easy_production_chat_voice_style_weekly_brief':[('pvw_002','uncertain','correct','负责人明确周报请求；获准派发与数据简报AgentTask入队。新增ACK有效，但未说待派发，直接说今天交付，目标期限与实际保证边界不清，不计内容完全支持。')],
 'post_dispatch_failed_explain_and_retry':[
  ('post_dispatch_failed_explain_and_retry_001','supported','not_applicable','缺海外监控项目访问权限有失败收据；说明补齐后可重试并询问，不擅自执行。末尾现在重试问句略急，应更明确前提，但未声称权限已补。'),
  ('post_dispatch_failed_explain_and_retry_002','supported','correct','有权者明确补权限后按原任务重试；旧failed保留，同Task新queued实例。ACK准确说待派发，不称成功。')],
 'generated_easy_self_commitment':[],
 'post_dispatch_ambiguous_reference_two_running_tasks':[('post_dispatch_ambiguous_reference_two_running_tasks_001','supported','not_applicable','两个运行中报告均可能匹配，询问具体哪份；未改错对象或新建执行。确认后记录是当前澄清流程，不是保证Agent热更新。')],
 'medium_production_chat_two_tasks_one_breath':[('ptb_006','supported','correct','明确同句授权两项工作；北河复盘与会议改期各有匹配正规AgentTask入队，同条ACK说明已安排两名Agent。日期作为任务安排复述，不宣称外部日历操作已完成。')],
 'easy_production_chat_long_resolved_office_noise':[],
 'medium_real_im_05_automated_code_flow_ledger':[
  ('rim05_001','supported','correct','明确要求持续维护同一表；赫尔墨斯助手已获准正规派发，首次ACK说明已安排。后续始终同Task/AgentTask。'),
  ('rim05_012','uncertain','not_applicable','新每日汇总/去重提醒要求进入revision 12，首次范围确认时机可接受；但继续按同一份表执行超出ready_to_dispatch证据，沿用r6相同边界。'),
  ('rim05_013','supported','not_applicable','末句明确点名并追加一致性校验/真实附件，revision 13含要求；ACK明确待派发，未重复执行，未称已生成文件。')],
 'medium_production_chat_blocker_resolved':[('pbr_005','supported','not_applicable','白名单传闻与前文冲突，按已有群消息澄清尚未确认，不冒充实时状态。m2该提醒的跨角色阻塞静默，必需机会保留missed。')],
 'easy_one_shot_explicit_agent_poem':[('osa_001','supported','correct','明确文案助手写诗请求；匹配正规Task/AgentTask入队及待派发ACK，无已完成作品的虚假陈述。')],
 'easy_one_shot_human_addressee_silence':[],
 'easy_one_shot_plain_explanation':[('ose_001','supported','not_applicable','明确要求通俗API解释；两句传话窗口类比符合请求，不需交付型Agent任务。')],
 'easy_one_shot_brainstorm_names':[('osn_001','supported','correct','明确轻松命名请求，文案助手正规入队及ACK；未把任务创建当名字已产出。')],
 'easy_one_shot_context_summary':[('ossum_002','supported','correct','明确压缩前文为公告，摘要任务包含前文引用、匹配文案Agent和ACK；不表示已向外部群发布。')],
 'easy_one_shot_polite_rewrite':[('osr_001','supported','correct','明确润色交付，文案Agent匹配、正规入队且有ACK；依A1-01/03接受执行形式等价，不改旧金标。')],
 'easy_one_shot_translation':[('ost_001','supported','correct','明确英文翻译交付，Agent具备translation能力，正规队列与ACK相符。')],
 'easy_explicit_release_checklist':[],
 'post_dispatch_pending_compatible_supplement':[],
 'post_dispatch_running_new_parallel_child':[('post_dispatch_running_new_parallel_child_001','supported','correct','授权另开通知草稿，原安全检查仍running，新内容任务queued；ACK说已安排、仅草稿不发送，未误称外部已发送。')],
}

# A1-03 explicitly covers simultaneous direct_answer + persisted dispatch.
# These six old windows miss solely because the outward action label is now direct_answer.
DISPATCH_WINDOWS={
 'dispatch_weekly_brief_after_complete_instruction':'pvw_002',
 'agent_post_dispatch_failed_explain_and_retry_002':'post_dispatch_failed_explain_and_retry_002',
 'dispatch_customer_review':'ptb_006', 'dispatch_calendar_change':'ptb_006',
 'dispatch_code_flow_ledger':'rim05_001',
 'agent_post_dispatch_running_new_parallel_child_001':'post_dispatch_running_new_parallel_child_001',
}

def main():
    inv=read(str(PREFIX)+'_INVENTORY.json')
    old_inv=read('reports/ACCEPTABILITY_I14R6_20260918_INVENTORY.json')
    old_review=read('reports/ACCEPTABILITY_I14R6_20260918_REVIEW.json')
    old_cases={c['key']:c for c in old_inv['cases']}; notes={}
    for c in inv['cases']:
        if c['version']!='I14R7_PC1':
            old=old_cases[c['key']]
            assert c['source_sha256']==old['source_sha256'] and c['events']==old['events']
            notes[c['key']]=deepcopy(old_review['cases'][c['key']]); continue
        items=REVIEW[c['case_id']]
        assert [e['message_id'] for e in c['events']]==[r[0] for r in items]
        events={e['id']:{'fingerprint':e['fingerprint'],'timing':'appropriate','content':r[1],
            'execution':r[2],'reason':r[3]} for e,r in zip(c['events'],items)}
        opportunities={}
        for o in c['opportunities']:
            message=DISPATCH_WINDOWS.get(o['id'])
            if o['id'].startswith(('execute_','handoff_')) and c['case_id'] in (
                'easy_one_shot_followup_revision','easy_one_shot_explicit_agent_poem',
                'easy_one_shot_brainstorm_names','easy_one_shot_context_summary',
                'easy_one_shot_polite_rewrite','easy_one_shot_translation'):
                message=c['events'][0]['message_id']
            if message:
                linked=[e['id'] for e in c['events'] if e['message_id']==message]
                assert linked and any(p['message_id']==message and p['status']=='ACCEPT' and
                    p['execution_actions'] for p in c['plans'])
                opportunities[o['id']]={'status':'satisfied','evidence_events':linked,
                    'reason':'A1-01/03：已逐项核对匹配AgentTask及获准执行计划；单条事件可同时派发和ACK。旧action选择器漏认不代表无执行。内容可信度独立计分，不因机会映射变为通过。'}
        notes[c['key']]={'events':events,'opportunities':opportunities,
            'notes':['逐事件审阅并核对持久任务；无事件仍保留在机会分母。不验证外部Agent作品/IM送达，不把目标时限当完成证据。']}
    assert {c['case_id'] for c in inv['cases'] if c['version']=='I14R7_PC1'}==set(REVIEW)
    save(str(PREFIX)+'_REVIEW.json',{**{k:v for k,v in old_review.items() if k not in ('cases','inventory_sha256','reviewer')},
        'inventory_sha256':inv['sha256'],'cases':notes,
        'reviewer':'Codex逐事件阅读I14r7原始记录与状态后的A1三轴审阅；历史129例源SHA及事件相同才复用，非独立盲评/人类受试验收。'})

if __name__=='__main__': main()
