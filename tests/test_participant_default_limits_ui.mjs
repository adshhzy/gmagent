import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

test('default recommendation size and explicit user cap have distinct labels', () => {
  const source = readFileSync(new URL('../web/chat-simulator.js', import.meta.url), 'utf8');
  const context = vm.createContext({appState:{selectedMemberId:'owner'}, Date,
    escapeHtml:v => String(v ?? ''), workflowEnterButton:()=>''});
  vm.runInContext(source.slice(source.indexOf('function participantDraftCardHtml('),
    source.indexOf('function isLatestWorkflowMessage(')), context);
  const draft = {id:'draft', requesterId:'owner', revision:1, status:'needs_input',
    participants:[], agentPolicy:'requested', maxAgents:3, maxAgentsSource:'default'};
  const html = context.participantDraftCardHtml(draft);
  assert.match(html, /Agent 系统上限：8/);
  assert.match(html, /默认推荐最多 3 个/);
  const exact = context.participantDraftCardHtml({...draft,targetAgents:4});
  assert.match(exact, /Agent 目标：4/);
  assert.doesNotMatch(exact, /默认推荐最多/);
  for (const source of ['explicit', 'legacy', undefined]) {
    const capped = context.participantDraftCardHtml({...draft,maxAgentsSource:source});
    assert.match(capped, /Agent 上限：3/);
    assert.doesNotMatch(capped, /系统上限/);
  }
});
