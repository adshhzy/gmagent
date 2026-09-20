import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../web/chat-simulator.js', import.meta.url), 'utf8');
function createContext() {
  const context = vm.createContext({
    appState: { formationSession: null, provisioningPlan: null, selectedMemberId: 'alice' },
    activeMembers: () => [{ id: 'alice', metadata: {} }],
    escapeHtml: (value) => String(value ?? ''),
    shortIdentifier: (value) => value,
    initials: (value) => value,
    provisioningStepLabel: (value) => value,
    workflowEnterButton: () => 'enter',
  });
  vm.runInContext(source.slice(source.indexOf('function adoptFormationSession('),
    source.indexOf('async function hydrateGroupWorkflowArtifacts(')), context);
  // GF38 renderer also uses the card-only execution control helper.
  vm.runInContext(source.slice(source.indexOf('function planCardConfirmationButton('),
    source.indexOf('function workflowEnterButton(')), context);
  return context;
}

test('late same-object responses never roll cards back to an older revision', () => {
  const context = createContext();
  for (const [method, key] of [['adoptFormationSession', 'formationSession'], ['adoptProvisioningPlan', 'provisioningPlan']]) {
    context[method]({ id: 'same', revision: 8 });
    context[method]({ id: 'same', revision: 3 });
    assert.equal(context.appState[key].revision, 8);
    context[method]({ id: 'same', revision: 9 });
    assert.equal(context.appState[key].revision, 9);
  }
});

test('ordinary card confirmation, non-executing privileged approval and reconciliation stay distinct', () => {
  const context = createContext();
  context.appState.groupKey = 'source';
  context.appState.formationSession = {id:'session',originGroupKey:'source',requesterId:'alice',
    status:'selected',revision:5,selectedRecommendationId:'selected',selectedAgentIds:['agent']};
  const plan = { id:'plan',sessionId:'session',revision:8,status:'pending_approval',requesterId:'alice',
    selectedRecommendationId:'selected',selectedAgentIds:['agent'],adapterPayload:{approvedInput:{session:{revision:5}}} };
  context.appState.provisioningPlan = plan;
  let html = context.provisioningPlanCardHtml({ planId: 'plan' });
  assert.match(html, /等待确认/);
  assert.match(html, /确认建群/);
  assert.match(html, /data-card-confirmation="legacy"/);
  assert.match(html, /data-plan-revision="8"/);
  assert.doesNotMatch(html, /等待审批/);
  plan.highRisk = true;
  plan.requiredApprovalPermission = 'approve-risk';
  context.activeMembers = () => [{id:'alice',metadata:{permissions:['approve-risk']}}];
  html = context.provisioningPlanCardHtml({ planId: 'plan' });
  assert.match(html, /等待审批/);
  assert.match(html, /审批通过（不创建群）/);
  assert.match(html, /data-formation-action="approve-plan"/);
  assert.doesNotMatch(html, /审批并创建|data-card-confirmation=/);
  plan.status = 'needs_reconciliation';
  html = context.provisioningPlanCardHtml({ planId: 'plan' });
  assert.match(html, /确认核对结果/);
  assert.match(html, /data-card-confirmation="legacy"/);
  assert.doesNotMatch(html, /data-formation-action="(?:retry-plan|reconcile-plan)"/);
  plan.status = 'queued';
  html = context.provisioningPlanCardHtml({ planId: 'plan' });
  assert.match(html, /建群请求已受理/);
});

test('browser timings distinguish receipt acceptance from matching card rendering', () => {
  const context = vm.createContext({});
  vm.runInContext(source.slice(source.indexOf('function formationClientTimingDetail('),
    source.indexOf('function observeFormationCardRender(')), context);
  const measured = context.formationClientTimingDetail(
    { receiptId: 'receipt', formationTimings: { serverTotalMs: 800 } },
    { requestStartedAt: 10, acceptedAt: 30 }, 1010,
  );
  assert.equal(measured.clientAcceptanceMs, 20);
  assert.equal(measured.clientRecommendationRenderMs, 1000);
  assert.equal(measured.acceptedToRenderMs, 980);
  assert.equal(measured.cardDeliveryMs, null);
  const resumed = context.formationClientTimingDetail({ receiptId: 'resumed' }, undefined, 500);
  assert.equal(resumed.clientAcceptanceMs, null);
  assert.equal(resumed.clientRecommendationRenderMs, null);
  const readOnly = context.formationClientTimingDetail(
    { receiptId: 'readonly', result: { analysis: { groupFormationDialogue: { kind: 'explanation' } } } },
    { requestStartedAt: 10, acceptedAt: 30 }, 210,
  );
  assert.equal(readOnly.clientCardRenderMs, 200);
  assert.equal(readOnly.clientRecommendationRenderMs, null);
  assert.equal(readOnly.recommendationGenerated, false);
});

test('duplicate SSE completion and polling render the same receipt only once', async () => {
  let applyCount = 0;
  let finish;
  const pending = new Promise((resolve) => { finish = resolve; });
  const context = vm.createContext({
    formationReceiptCompletions: new Map(),
    applyCompletedFormationReceipt: async () => { applyCount += 1; await pending; },
  });
  vm.runInContext(source.slice(source.indexOf('async function completePendingFormationReceipt('),
    source.indexOf('async function applyCompletedFormationReceipt(')), context);
  const first = context.completePendingFormationReceipt({ receiptId: 'same' });
  const second = context.completePendingFormationReceipt({ receiptId: 'same' });
  assert.equal(applyCount, 1);
  finish();
  await Promise.all([first, second]);
  await context.completePendingFormationReceipt({ receiptId: 'same' });
  assert.equal(applyCount, 1);
});

test('new reply without a revision change invalidates the old card render cache', () => {
  const context = vm.createContext({
    appState: {
      formationSession: { id: 'session', revision: 1 },
      outboxItems: [{ id: 'one', payload: { groupFormationSession: { sessionId: 'session' } } }],
    },
  });
  vm.runInContext(source.slice(source.indexOf('function workflowRenderSignature('),
    source.indexOf('function formationSessionCardHtml(')), context);
  const before = context.workflowRenderSignature();
  context.appState.outboxItems.push({ id: 'two', payload: { groupFormationSession: { sessionId: 'session' } } });
  assert.notEqual(context.workflowRenderSignature(), before);
  assert.equal(context.isLatestWorkflowMessage({ metadata: { outboxId: 'one' } }, 'formation', 'session'), false);
  assert.equal(context.isLatestWorkflowMessage({ metadata: { outboxId: 'two' } }, 'formation', 'session'), true);
});

test('completion notices distinguish clarification and explanation from updates', () => {
  const context = vm.createContext({});
  vm.runInContext(source.slice(source.indexOf('function formationCompletionNotice('),
    source.indexOf('function formationClientTimingDetail(')), context);
  for (const kind of ['clarification', 'explanation']) {
    const notice = context.formationCompletionNotice({ groupFormation: { id: 'session' }, groupFormationDialogue: { kind } });
    assert.doesNotMatch(notice.message, /已生成|已更新/);
    assert.match(notice.message, kind === 'clarification' ? /补充说明.*已保留/ : /未修改/);
    assert.notEqual(notice.tone, 'success');
  }
  assert.match(context.formationCompletionNotice({ groupFormationDialogue: { kind: 'updated' } }).message, /当前生效条件/);
  assert.match(context.formationCompletionNotice({ group_formation_dialogue: { kind: 'clarification' } }).message, /已保留/);
  assert.match(context.formationCompletionNotice({}).message, /后台消息处理完成/);
});

test('card labels old purpose as background and foregrounds effective constraints', () => {
  const context = vm.createContext({
    appState: { formationSession: {
      id: 'session', status: 'cancelled', revision: 4, recommendationRevision: 4,
      brief: { goal: '分析销售数据，最多2位Agent', constraints: { minAgents: 1, maxAgents: 4 } },
      currentRecommendation: { recommendations: [] },
    } },
    escapeHtml: (value) => String(value ?? ''), shortIdentifier: (value) => value,
    workflowActionButton: () => '', networkAccessLabel: () => '',
    dataClassificationLabel: () => '', optimizationLabel: () => '',
  });
  vm.runInContext(source.slice(source.indexOf('function formationSessionCardHtml('),
    source.indexOf('function formationTeamHtml(')), context);
  const html = context.formationSessionCardHtml({ sessionId: 'session' });
  assert.match(html, /当前生效条件/);
  assert.match(html, /最多 4 个 Agent/);
  assert.match(html, /需求背景（当前限制以本卡条件为准）/);
  assert.match(html, /上限不表示必须配满/);
});
