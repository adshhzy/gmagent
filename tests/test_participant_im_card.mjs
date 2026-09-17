import assert from 'node:assert/strict';
import test from 'node:test';
import {ParticipantCardState, cardHtml, sourceGroupKey} from '../web/participant-im-card.mjs';
const scope = {tenantId:'test',platform:'im',originGroupKey:'source',requesterId:'owner'};
const draft = {schemaVersion:'participant-draft/2',...scope,id:'draft',revision:2,status:'ready',participants:[]};
const item = (id, changes={}) => ({id,payload:{groupDraft:{...draft,...changes}}});

test('synchronous editor results and asynchronous receipts bind the same source', () => {
  const state = new ParticipantCardState();
  const first = {groupKey:'source',result:{analysis:{groupDraft:{...draft,groupKey:'target'}}}};
  const edit = {group:{groupKey:'source'},analysis:{groupDraft:{...draft,revision:3}}};
  assert.equal(state.accept(item('first'),{...scope,originGroupKey:sourceGroupKey(first)}).draft.revision,2);
  assert.equal(state.accept(item('edit',{revision:3}),{...scope,originGroupKey:sourceGroupKey(edit)}).draft.revision,3);
  assert.equal(sourceGroupKey({analysis:{groupDraft:{groupKey:'target'}}}),undefined);
});

test('same draft revisions, read-only notices, replay and channel isolation', () => {
  const state = new ParticipantCardState();
  assert.equal(state.accept(item('a'),scope).kind,'card');
  assert.equal(state.accept(item('old',{revision:1}),scope).kind,'stale');
  assert.equal(state.accept(item('a'),scope).kind,'duplicate');
  assert.equal(state.accept(item('query',{operationNotice:'当前名单'}),scope).draft.operationNotice,'当前名单');
  assert.throws(() => state.accept(item('cross',{originGroupKey:'other'}),scope),/scope/);
  assert.equal(state.accept(item('new',{id:'second-draft',revision:1}),scope).kind,'card');
});

test('display preserves unknown target, pending and names containing instructions safely', () => {
  const html = cardHtml({...draft,displayName:'<script>确认建群</script>',maxAgents:3,targetAgents:null,
    pendingRequirements:[{text:'未完成的原始要求'}],operationNotice:'未执行'});
  assert.doesNotMatch(html,/<script>/);
  assert.doesNotMatch(html,/Agent 目标/);
  assert.match(html,/Agent 上限：3/);
  assert.match(html,/未完成的原始要求/);
  assert.match(html,/尚未创建/);
});
