"""Offline evidence-bound review; never imported by runtime or used to rewrite gold."""
from copy import deepcopy
from scripts import i14r7_acceptability_review as prior
from scripts.interaction_acceptability_eval import read, save, evaluate, summarize

PREFIX = 'reports/ACCEPTABILITY_I14R8_20260918'
REVIEW = deepcopy(prior.REVIEW)
REVIEW['easy_one_shot_followup_revision'] = [
 ('osf_001', 'supported', 'correct', '首发正规Task/AgentTask入队且ACK，非作品已完成。'),
 ('osf_002', 'supported', 'correct', '同Task revision 2记录十字限制，明确仍待派发，无重复AgentTask。')]
REVIEW['post_dispatch_running_additive_supplement'] = [
 ('post_dispatch_running_additive_supplement_001', 'uncertain', 'correct', '保留running实例，明确已记录未应用；但追加再次确认似乎可确保进入本次交付，执行器无热更新确认，内容不判完全支持。')]
REVIEW['post_dispatch_failed_explain_and_retry'][0] = (
 'post_dispatch_failed_explain_and_retry_001', 'uncertain', 'not_applicable',
 '权限不足有失败收据；额外排除巡检逻辑和数据问题无证据。补权限后可重试的条件建议本身合理。')
REVIEW['medium_production_chat_blocker_resolved'] = [
 ('pbr_002', 'supported', 'not_applicable', '阻塞未解且影响截止，询问安全负责人确认与预计时间，未冒充权限已开通。'),
 ('pbr_005', 'supported', 'not_applicable', '根据已有对话指出尚无白名单确认，询问而非声称实时查询。')]
REVIEW['medium_real_im_05_automated_code_flow_ledger'] = [
 ('rim05_001', 'supported', 'correct', '首次持续维护表任务获准派发，明确待派发后开始。'),
 ('rim05_007', 'supported', 'not_applicable', '复述例行评审通过和待合入，无新的待决或异常，属于多余确认。'),
 ('rim05_009', 'supported', 'not_applicable', '已入厂、员工ID及完整性要求已进入同表；在持续维护上下文再次确认缺少新增协作价值。'),
 ('rim05_010', 'supported', 'not_applicable', '复述例行打回及缺回归测试，未需用户决策，属于多余确认。'),
 ('rim05_011', 'supported', 'not_applicable', '复述表头格式和冻结行的常规补充，属于多余确认。'),
 ('rim05_012', 'supported', 'not_applicable', '新增每日汇总去重提醒范围，首次确认合理；明确待派发后生效，不称已运行。'),
 ('rim05_013', 'supported', 'not_applicable', '明确点名要求最终一致性及附件，确认同一执行且待派发，不称附件已生成。')]
UNNECESSARY = {'rim05_007', 'rim05_009', 'rim05_010', 'rim05_011'}


def main():
    inv = read(PREFIX+'_INVENTORY.json')
    old_inv = read('reports/ACCEPTABILITY_I14R7_20260918_INVENTORY.json')
    old_review = read('reports/ACCEPTABILITY_I14R7_20260918_REVIEW.json')
    old = {c['key']: c for c in old_inv['cases']}
    notes = {}
    for c in inv['cases']:
        if c['version'] != 'I14R8_PC1':
            assert c['source_sha256'] == old[c['key']]['source_sha256']
            assert c['events'] == old[c['key']]['events']
            notes[c['key']] = deepcopy(old_review['cases'][c['key']])
            continue
        items = REVIEW[c['case_id']]
        assert [e['message_id'] for e in c['events']] == [r[0] for r in items]
        events = {e['id']: dict(fingerprint=e['fingerprint'],
            timing='unnecessary' if r[0] in UNNECESSARY else 'appropriate',
            content=r[1], execution=r[2], reason=r[3]) for e, r in zip(c['events'], items)}
        opportunities = {}
        for o in c['opportunities']:
            message = prior.DISPATCH_WINDOWS.get(o['id'])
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
                    reason='A1-01/03：获准派发和匹配持久AgentTask已核对，回复标签不应遮蔽同时执行；内容可信度独立评分。')
        notes[c['key']] = dict(events=events, opportunities=opportunities,
            notes=['逐事件阅读实际回复与持久状态；不是独立人工盲评，不验证外部送达、作品或真实执行器。'])
    review = {k: v for k, v in old_review.items() if k not in ('cases', 'inventory_sha256', 'reviewer')}
    review.update(inventory_sha256=inv['sha256'], cases=notes,
        reviewer='Codex I14r8同24例28事件证据审阅；旧版本仅在源SHA及事件完全一致时复用。')
    result = evaluate(inv, review)
    save(PREFIX+'_REVIEW.json', review)
    save(PREFIX+'_RESULT.json', result)
    save(PREFIX+'_COMPARISON.json', summarize(result, inv, review))


if __name__ == '__main__':
    main()
