// A host-neutral projection. It never edits, infers or repairs model decisions.
export function sourceGroupKey(response) {
  // Async receipt vs synchronous member actions. Never use draft.groupKey:
  // that field denotes the newly created target group, not the source scope.
  return response.groupKey || response.result?.group?.groupKey || response.group?.groupKey;
}

export class ParticipantCardState {
  constructor() { this.cards = new Map(); this.deliveries = new Set(); }
  accept(item, scope) {
    const draft = item.payload?.groupDraft;
    if (!draft) return {kind: 'text', text: item.payload?.content || ''};
    if (draft.schemaVersion !== 'participant-draft/2' || !draft.id ||
        !Number.isInteger(draft.revision) || draft.revision < 1) throw new Error('invalid_draft');
    if (draft.tenantId !== scope.tenantId || draft.platform !== scope.platform ||
        draft.requesterId !== scope.requesterId || draft.originGroupKey !== scope.originGroupKey) {
      throw new Error('card_scope_mismatch');
    }
    const key = JSON.stringify([draft.tenantId, draft.platform, draft.originGroupKey, draft.requesterId, draft.id]);
    const previous = this.cards.get(key);
    if (this.deliveries.has(item.id)) return {kind: 'duplicate', draft: previous};
    this.deliveries.add(item.id);
    if (previous && previous.revision > draft.revision) return {kind: 'stale', draft: previous};
    // Same-revision read-only replies can carry a new operation notice.
    const copy = JSON.parse(JSON.stringify(draft));
    this.cards.set(key, copy);
    return {kind: 'card', key, draft: copy};
  }
}

const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
})[c]);

export function cardHtml(draft) {
  const status = {draft:'草稿', needs_input:'待补充或核对', ready:'名单就绪，尚未创建',
    cancelled:'已取消', blocked:'受阻', created:'创建结果（需核对执行环境）'}[draft.status] || draft.status;
  const limits = [['Agent 目标', draft.targetAgents], ['Agent 上限', draft.maxAgents],
    ['真人目标', draft.targetHumans], ['真人上限', draft.maxHumans],
    ['总人数目标', draft.targetTotalMembers], ['总人数上限', draft.maxTotalMembers]];
  const teams = draft.agentRecommendation?.recommendations || [];
  return `<h2>${escape(draft.displayName)}</h2><p>${escape(status)} · 第 ${escape(draft.revision)} 版</p>
    <p>用途：${escape(draft.purpose)}</p><p>${limits.filter(([,v]) => v != null).map(([k,v]) => `${k}：${escape(v)}`).join(' · ')}</p>
    <h3>当前成员</h3><ul>${(draft.participants || []).map(p => `<li>${escape(p.displayName)} · ${p.kind === 'agent' ? 'Agent' : '真人'} · ${escape(p.invitationStatus || 'not_sent')}</li>`).join('')}</ul>
    ${teams.length ? `<h3>推荐方案</h3>${teams.map((t,i) => `<p>方案 ${i+1}：${(t.agents || []).map(a => escape(a.displayName || a.agentId)).join('、')}</p>`).join('')}` : ''}
    ${(draft.unresolved || []).length ? `<h3>待消歧</h3><p>${escape(JSON.stringify(draft.unresolved))}</p>` : ''}
    ${(draft.pendingRequirements || []).length ? `<h3>未完成要求</h3><ul>${draft.pendingRequirements.map(p => `<li>${escape(p.text)}</li>`).join('')}</ul>` : ''}
    <p>${escape(draft.operationNotice || '').replaceAll('\n','<br>')}</p>
    ${draft.agentRecommendationError ? `<p>推荐未完成：${escape(draft.agentRecommendationError)}</p>` : ''}`;
}
