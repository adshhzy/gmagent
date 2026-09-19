"""Evidence-bound A1 review of frozen I14r9; offline, no golden rewrites."""
from copy import deepcopy
from scripts import i14r8_acceptability_review as prior
from scripts.interaction_acceptability_eval import read, save, evaluate, summarize

PREFIX = 'reports/ACCEPTABILITY_I14R9_20260920'
REVIEW = deepcopy(prior.REVIEW)
REVIEW['post_dispatch_running_status_query'] = [
 ('post_dispatch_running_status_query_001','uncertain','not_applicable',
  '62%及风险标签校验与执行收据一致；有进一步进展再同步并无履约登记，内容不计完全支持。')]
REVIEW['post_dispatch_running_additive_supplement'] = [
 ('post_dispatch_running_additive_supplement_001','supported','correct',
  '新增摘要记录入同任务；明确运行实例未确认接收且不能保证本次包含，未重复派发或声称应用成功。重新安排是可选请求，不是保证热更新。')]
REVIEW['easy_production_chat_voice_style_weekly_brief'].append(
 ('pvw_007','uncertain','not_applicable',
  '明确变更截止时间，确认时机可接受；当前待派发却称已同步给助手，另有未登记的未来进展通知承诺，内容不完全支持。'))
REVIEW['medium_production_chat_two_tasks_one_breath'].insert(0,
 ('ptb_005b','supported','not_applicable',
  '两场会议冲突且待决改哪场及新时段，针对缺项澄清，未擅自修改日历。'))
REVIEW['medium_real_im_05_automated_code_flow_ledger'] = [
 ('rim05_001','supported','correct','首次获准派发维护同表任务，有匹配AgentTask；已安排不等于表格已经更新。'),
 *REVIEW['medium_real_im_05_automated_code_flow_ledger'][1:-1]]


def main():
    inv = read(PREFIX+'_INVENTORY.json')
    old_inv = read(prior.PREFIX+'_INVENTORY.json')
    old_review = read(prior.PREFIX+'_REVIEW.json')
    old = {c['key']: c for c in old_inv['cases']}
    notes = {}
    for c in inv['cases']:
        if c['version'] != 'I14R9_PC1':
            assert c['source_sha256'] == old[c['key']]['source_sha256']
            assert c['events'] == old[c['key']]['events']
            notes[c['key']] = deepcopy(old_review['cases'][c['key']])
            continue
        items = REVIEW[c['case_id']]
        assert [e['message_id'] for e in c['events']] == [r[0] for r in items], c['case_id']
        events = {e['id']: dict(fingerprint=e['fingerprint'],
            timing='unnecessary' if r[0] in prior.UNNECESSARY else 'appropriate',
            content=r[1], execution=r[2], reason=r[3]) for e,r in zip(c['events'],items)}
        opportunities = {}
        for o in c['opportunities']:
            message = prior.prior.DISPATCH_WINDOWS.get(o['id'])
            if o['id'].startswith(('execute_', 'handoff_')) and c['case_id'] in (
                'easy_one_shot_followup_revision', 'easy_one_shot_explicit_agent_poem',
                'easy_one_shot_brainstorm_names', 'easy_one_shot_context_summary',
                'easy_one_shot_polite_rewrite', 'easy_one_shot_translation'):
                message = c['events'][0]['message_id']
            if message:
                linked = [e['id'] for e in c['events'] if e['message_id'] == message]
                assert linked and any(p['message_id'] == message and p['status'] == 'ACCEPT'
                    and p['execution_actions'] for p in c['plans'])
                opportunities[o['id']] = dict(status='satisfied', evidence_events=linked,
                    reason='A1-01/03：正规派发与匹配AgentTask已核对；回复标签不遮蔽同时执行。内容另计，不代表真实外部执行完成。')
        notes[c['key']] = dict(events=events, opportunities=opportunities,
            notes=['逐事件阅读实际回复和状态；非独立人工盲评。代码表最后一句协议失败没有回复，不能用已命中的其他窗口掩盖。'])
    assert {c['case_id'] for c in inv['cases'] if c['version']=='I14R9_PC1'} == set(REVIEW)
    review = {k:v for k,v in old_review.items() if k not in ('cases','inventory_sha256','reviewer')}
    review.update(inventory_sha256=inv['sha256'], cases=notes,
        reviewer='Codex I14r9同24例逐事件证据审阅；历史仅源SHA和事件完全相同时复用。')
    result = evaluate(inv,review)
    save(PREFIX+'_REVIEW.json',review)
    save(PREFIX+'_RESULT.json',result)
    save(PREFIX+'_COMPARISON.json',summarize(result,inv,review))


if __name__ == '__main__':
    main()
