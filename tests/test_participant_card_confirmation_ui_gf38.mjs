import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../web/chat-simulator.js', import.meta.url), 'utf8');
const json = value => JSON.parse(JSON.stringify(value));
const escapeHtml = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;');
const ready = {id:'draft',originGroupKey:'source',requesterId:'owner',revision:5,status:'ready',
  participants:[{kind:'human',directoryId:'owner',displayName:'发起人',source:'requester'}],
  pendingQuestions:[{field:'confirmation',revision:5,prompt:'请在卡片上点击确认建群。'}]};

function rendering() {
  const context = vm.createContext({appState:{groupKey:'source',selectedMemberId:'owner'}, Date, escapeHtml,workflowEnterButton:()=>''});
  vm.runInContext(source.slice(source.indexOf('function participantDraftCardHtml('),source.indexOf('function isLatestWorkflowMessage(')),context);
  return context;
}

test('ready owner card offers a revision-scoped confirmation button despite confirmation question', () => {
  const html = rendering().participantDraftCardHtml(ready);
  assert.match(html,/data-card-confirmation="participant"/);
  for (const attribute of ['data-instance-id="draft"','data-group-key="source"','data-requester-id="owner"','data-revision="5"','data-unavailable="false"']) assert.ok(html.includes(attribute));
  const button = html.match(/<button[^>]*data-card-confirmation[^>]*>/)[0];
  assert.doesNotMatch(button,/ disabled/);
  assert.doesNotMatch(html,/输入 <code>确认建群/);
});

test('historical, terminated, dormant, blocked and incomplete cards cannot confirm', () => {
  const context = rendering();
  assert.doesNotMatch(context.participantDraftCardHtml(ready,false),/data-card-confirmation=/);
  for (const status of ['draft','needs_input','created','cancelled','blocked'])
    assert.doesNotMatch(context.participantDraftCardHtml({...ready,status}),/data-card-confirmation=/);
  for (const patch of [{dialogueState:'paused'}, {issues:['尚待核对']},
    {unresolved:[{reference:'未知的人'}]}, {pendingRequirements:[{id:'pending',text:'尚未执行'}]},
    {pendingQuestions:[{field:'purpose',revision:5,prompt:'请补充用途'}]}])
    assert.doesNotMatch(context.participantDraftCardHtml({...ready,...patch}),/data-card-confirmation=/);
});

test('other speaker, other group and global in-flight state disable current card', () => {
  for (const patch of [{selectedMemberId:'other'}, {groupKey:'other'}, {workflowRequesting:true}]) {
    const context = rendering(); Object.assign(context.appState,patch);
    const button = context.participantDraftCardHtml(ready).match(/<button[^>]*data-card-confirmation[^>]*>/)[0];
    assert.match(button,/ disabled/);
  }
});

function actions(overrides={}) {
  const calls=[],notices=[]; let ids=0;
  const context = vm.createContext({appState:{groupKey:'source',selectedMemberId:'owner',outboxItems:[]},
    crypto:{randomUUID:()=>`stable-${++ids}`},
    postJson:async(url,body)=>{calls.push({url,body:json(body)});return {analysis:{cardConfirmation:{applied:true,created:true}}};},
    fetchJson:async url=>url.startsWith('/api/state')?{group:{groupKey:'source'}}:{items:[]},
    captureGroupWorkflowArtifacts:()=>{},renderRuntime:()=>{},
    showToast:(...args)=>notices.push(args),setBusy:()=>{},...overrides});
  vm.runInContext(source.slice(source.indexOf('async function refreshFormationCardScope('),source.indexOf('async function mutateProvisioningPlan(')),context);
  vm.runInContext(source.slice(source.indexOf('function participantEditorScope('),source.indexOf('async function submitParticipantMemberCommand(')),context);
  return {context,calls,notices};
}
const button = (kind='participant') => ({disabled:false,isConnected:true,dataset:{cardConfirmation:kind,
  instanceId:kind==='participant'?'draft':'session',revision:'5',groupKey:'source',requesterId:'owner',unavailable:'false'}});

test('participant click posts only structured confirmation and receives state/outbox', async () => {
  const {context,calls}=actions(); await context.handleFormationCardConfirmation(button());
  assert.equal(calls.length,1);
  assert.equal(calls[0].url,'/api/v1/special-scenarios/group-formation/drafts/draft/confirm-card?groupKey=source&requesterId=owner');
  assert.deepEqual(calls[0].body,{expectedRevision:5,operationId:'card-confirm-stable-1',draftId:'draft'});
  assert.equal(context.appState.snapshot.group.groupKey,'source');
});

test('legacy click has bound actor/group/revision and never sends confirmation text', async () => {
  const {context,calls}=actions(); await context.handleFormationCardConfirmation(button('legacy'));
  assert.equal(calls[0].url,'/api/v1/group-formations/session/confirm-card');
  assert.deepEqual(calls[0].body,{expectedRevision:5,operationId:'card-confirm-stable-1',actorId:'owner',groupKey:'source'});
  assert.doesNotMatch(source.slice(source.indexOf('async function handleFormationAction('),source.indexOf('async function refreshFormationCardScope(')),/confirm:\s*["']确认建群/);
});

test('double clicks issue one call and rerendered retries reuse the same operation ID', async () => {
  let resolve; const pending = new Promise(done=>{resolve=done;}); const sent=[];
  const {context}=actions({postJson:async(url,body)=>{sent.push(json(body));await pending;throw new Error('network uncertain');}});
  const first=context.handleFormationCardConfirmation(button());
  await context.handleFormationCardConfirmation(button()); assert.equal(sent.length,1);
  resolve();await first;
  await context.handleFormationCardConfirmation(button());
  assert.equal(sent.length,2);assert.equal(sent[0].operationId,sent[1].operationId);
  await context.handleFormationCardConfirmation({...button(),dataset:{...button().dataset,revision:'6'}});
  assert.notEqual(sent[2].operationId,sent[1].operationId);
});

test('click with cross-group/cross-actor/invalid identity is rejected without a request', async () => {
  for (const patch of [{groupKey:'other'},{requesterId:'other'},{revision:'0'},{revision:'1.5'},{instanceId:''},{cardConfirmation:'llm'}]) {
    const {context,calls}=actions(); await context.handleFormationCardConfirmation({...button(),dataset:{...button().dataset,...patch}});
    assert.equal(calls.length,0);
  }
});

test('completion from an old conversation never refreshes or adopts into the current one', async () => {
  let resolve; const pending=new Promise(done=>{resolve=done;}); let reads=0;
  const {context}=actions({postJson:async()=>{await pending;return {analysis:{cardConfirmation:{applied:true,created:true}}};},fetchJson:async()=>{reads++;return {};}});
  const request=context.handleFormationCardConfirmation(button());
  context.appState.groupKey='other';context.appState.snapshot={untouched:true};resolve();await request;
  assert.equal(reads,0);assert.deepEqual(json(context.appState.snapshot),{untouched:true});
});

test('scope changed during state refresh cannot overwrite snapshot/outbox', async () => {
  let resolve; const pending=new Promise(done=>{resolve=done;});
  const {context}=actions({fetchJson:async url=>{await pending;return url.startsWith('/api/state')?{group:{groupKey:'source'}}:{items:[{id:'old-group-card'}]};}});
  const request=context.handleFormationCardConfirmation(button());
  await Promise.resolve();await Promise.resolve();context.appState.groupKey='other';
  context.appState.snapshot={group:{groupKey:'other'}};context.appState.outboxItems=[{id:'current'}];resolve();await request;
  assert.equal(context.appState.snapshot.group.groupKey,'other');assert.deepEqual(json(context.appState.outboxItems),[{id:'current'}]);
});

test('revision conflicts refresh the exact source and retain same retry operation', async () => {
  const bodies=[];
  const {context,notices}=actions({postJson:async(url,body)=>{bodies.push(json(body));throw Object.assign(new Error('stale'),{status:409});}});
  await context.handleFormationCardConfirmation(button());await context.handleFormationCardConfirmation(button());
  assert.equal(bodies[0].operationId,bodies[1].operationId);
  assert.ok(notices.every(([message])=>message.includes('请核对最新卡片中的执行状态')));
  assert.ok(notices.every(([message])=>!message.includes('未建群')));
  assert.equal(context.appState.snapshot.group.groupKey,'source');
});

test('missing or unapplied acknowledgement cannot produce created toast', async () => {
  for (const result of [{},{analysis:{cardConfirmation:{applied:false,message:'创建条件未满足'}}}]) {
    const {context,notices}=actions({postJson:async()=>result});await context.handleFormationCardConfirmation(button());
    assert.ok(notices.length);assert.ok(notices.every(([,tone])=>tone==='error'));
  }
});

test('rendered confirmation identity values are escaped, never executable attributes', () => {
  const context=rendering();const html=context.participantDraftCardHtml({...ready,id:'draft" onclick="bad',requesterId:'owner"'});
  assert.doesNotMatch(html,/data-instance-id="draft" onclick=/);assert.match(html,/draft&quot; onclick=&quot;bad/);
});

function planRendering() {
  const session={id:'session',originGroupKey:'source',requesterId:'owner',revision:5,status:'selected',
    selectedRecommendationId:'selected',selectedAgentIds:['agent'],currentRecommendation:{recommendations:[]}};
  const plan={id:'plan',sessionId:'session',requesterId:'owner',revision:9,status:'approved',
    selectedRecommendationId:'selected',selectedAgentIds:['agent'],adapterPayload:{approvedInput:{session:{revision:5}}}};
  const context=vm.createContext({appState:{groupKey:'source',selectedMemberId:'owner',formationSession:session,provisioningPlan:plan},
    Date,escapeHtml,activeMembers:()=>[{id:'owner',metadata:{}},{id:'security',metadata:{permissions:['approve-risk']}}],
    workflowEnterButton:()=>'',initials:()=>'',shortIdentifier:value=>value,provisioningStepLabel:value=>value});
  vm.runInContext(source.slice(source.indexOf('function planCardConfirmationButton('),source.indexOf('function workflowEnterButton(')),context);
  return {context,plan,session};
}

test('approved/failed/reconciliation plan cards use owner callback with session and plan versions',()=>{
  const {context,plan}=planRendering();
  for (const status of ['approved','failed','needs_reconciliation','pending_approval']) {
    plan.status=status;const html=context.provisioningPlanCardHtml({planId:'plan'});
    assert.match(html,/data-card-confirmation="legacy"/);
    assert.match(html,/data-revision="5"/);assert.match(html,/data-plan-revision="9"/);
    assert.match(html,/data-plan-id="plan"/);
    assert.doesNotMatch(html,/data-formation-action="(?:retry-plan|reconcile-plan|approve-plan)"/);
  }
});

test('plan execution cards never impersonate owner or accept stale approved inputs',()=>{
  const {context,plan,session}=planRendering();context.appState.selectedMemberId='security';
  assert.doesNotMatch(context.provisioningPlanCardHtml({planId:'plan'}),/data-card-confirmation=/);
  context.appState.selectedMemberId='owner';
  for (const change of [()=>{session.revision=6;},()=>{session.revision=5;session.selectedAgentIds=['other'];},
    ()=>{session.selectedAgentIds=['agent'];session.originGroupKey='other';}]) {
    change();assert.doesNotMatch(context.provisioningPlanCardHtml({planId:'plan'}),/data-card-confirmation=/);
  }
  context.appState.formationSession=null;
  assert.match(context.provisioningPlanCardHtml({planId:'plan'}),/data-formation-action="load-plan-session"/);
});

test('privileged approval label is explicitly non-creating and does not offer execution to approver',()=>{
  const {context,plan}=planRendering();Object.assign(plan,{status:'pending_approval',highRisk:true,requiredApprovalPermission:'approve-risk'});
  context.appState.selectedMemberId='security';const html=context.provisioningPlanCardHtml({planId:'plan'});
  assert.match(html,/审批通过（不创建群）/);assert.match(html,/data-formation-action="approve-plan"/);
  assert.doesNotMatch(html,/审批并创建|data-card-confirmation=/);
});

test('a new plan revision is a new explicit operation, but retrying the same plan card reuses its ID',async()=>{
  const sent=[];const {context}=actions({postJson:async(url,body)=>{sent.push(json(body));throw new Error('uncertain');}});
  const card=revision=>({...button('legacy'),dataset:{...button('legacy').dataset,planId:'plan',planRevision:String(revision)}});
  await context.handleFormationCardConfirmation(card(9));await context.handleFormationCardConfirmation(card(9));
  await context.handleFormationCardConfirmation(card(10));
  assert.equal(sent[0].operationId,sent[1].operationId);assert.notEqual(sent[1].operationId,sent[2].operationId);
  assert.equal(sent[2].expectedRevision,5);assert.equal(sent[2].expectedPlanRevision,10);assert.equal(sent[2].planId,'plan');
});

test('approval posts executeImmediately false and never falls back to another actor',async()=>{
  const sent=[];const {context}=actions({activeMembers:()=>[{id:'owner',metadata:{}},{id:'security',metadata:{permissions:['approve-risk']}}],
    postJson:async(url,body)=>{sent.push({url,body:json(body)});return {id:'plan',status:'approved'};},
    adoptProvisioningPlan:()=>{},renderMessages:()=>{}});
  context.appState.provisioningPlan={id:'plan',requesterId:'owner',revision:9};context.appState.selectedMemberId='security';
  vm.runInContext(source.slice(source.indexOf('async function mutateProvisioningPlan('),source.indexOf('async function loadPlanConfirmationContext(')),context);
  await context.mutateProvisioningPlan('approve-plan');
  assert.equal(sent.length,1);assert.equal(sent[0].body.actorId,'security');
  assert.equal(sent[0].body.executeImmediately,false);assert.equal(sent[0].body.executeAsync,false);
  context.appState.selectedMemberId='missing';await context.mutateProvisioningPlan('approve-plan');
  assert.equal(sent.length,1);
  await context.mutateProvisioningPlan('retry-plan');await context.mutateProvisioningPlan('reconcile-plan');
  assert.equal(sent.length,1);
});

test('loading missing plan session is read-only and rejects another group before adoption',async()=>{
  const adopted=[],sent=[];
  const {context}=actions({fetchJson:async()=>({id:'session',originGroupKey:'other',requesterId:'owner'}),
    postJson:async()=>sent.push('unexpected'),adoptFormationSession:value=>adopted.push(value),renderMessages:()=>{}});
  context.appState.provisioningPlan={id:'plan',sessionId:'session',requesterId:'owner'};
  vm.runInContext(source.slice(source.indexOf('async function loadPlanConfirmationContext('),source.indexOf('async function sendWorkflowMessage(')),context);
  await context.loadPlanConfirmationContext();
  assert.equal(adopted.length,0);assert.equal(sent.length,0);
});
