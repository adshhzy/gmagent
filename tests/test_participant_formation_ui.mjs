import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../web/chat-simulator.js', import.meta.url), 'utf8');
test('pending item withdrawal is scoped to a current owner card and escapes source text', () => {
  const context = vm.createContext({appState:{selectedMemberId:'owner'}, Date,
    escapeHtml:v => String(v ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;'), workflowEnterButton:()=>''});
  vm.runInContext(source.slice(source.indexOf('function participantDraftCardHtml('), source.indexOf('function isLatestWorkflowMessage(')), context);
  const draft = {id:'draft',requesterId:'owner',revision:9,status:'needs_input',participants:[],
    pendingRequirements:[{id:'pqr_one',text:'<script>synthetic</script>'},{id:'pqr_two',text:'尚未处理的人选'}]};
  const html = context.participantDraftCardHtml(draft);
  assert.match(html, /第 2 条/);
  assert.match(html, /data-requirement-id="pqr_two"/);
  assert.match(html, /data-revision="9"/);
  assert.doesNotMatch(html, /<script>/);
  assert.equal((html.match(/data-member-edit="requirement"/g) || []).length, 2);
  assert.doesNotMatch(context.participantDraftCardHtml(draft, false), /data-member-edit="requirement"/);
  context.appState.selectedMemberId = 'other';
  assert.doesNotMatch(context.participantDraftCardHtml(draft), /data-member-edit="requirement"/);
});
test('roster normalization and API serialization preserve host identity aliases on group switches', () => {
  const context = vm.createContext({});
  vm.runInContext(source.slice(source.indexOf('function normalizeMember('),
    source.indexOf('function ensureSelectedMember(')), context);
  const oldMember = {id:'old', displayName:'旧群成员', aliases:['旧别名']};
  const newMember = {id:'new', displayName:'仓配-韩川', aliases:['韩工'], metadata:{personName:'韩川'}};
  for (const member of [oldMember, newMember]) {
    const actual = JSON.parse(JSON.stringify(context.memberToApi(context.normalizeMember(member))));
    assert.equal(actual.id, member.id);
    assert.deepEqual(actual.aliases, member.aliases);
    assert.deepEqual(actual.metadata, member.metadata || {});
  }
});
function renderer(now = Date.now()) {
  const context = vm.createContext({
    Date: class extends Date { static now() { return now; } },
    escapeHtml: value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;'),
    workflowEnterButton: key => `ENTER:${key}`,
  });
  vm.runInContext(source.slice(source.indexOf('function participantDraftCardHtml('),
    source.indexOf('function isLatestWorkflowMessage(')), context);
  return context.participantDraftCardHtml;
}

test('member editor delta distinguishes human and Agent IDs, preserves the input and deduplicates', () => {
  const context = vm.createContext({});
  vm.runInContext(source.slice(source.indexOf('function participantMemberDelta('), source.indexOf('function participantEditorScope(')), context);
  const original = [{kind:'human',id:'same'}, {kind:'agent',id:'same'}];
  const delta = context.participantMemberDelta(original, [{kind:'human',id:'same'}, {kind:'agent',id:'new'}, {kind:'agent',id:'new'}]);
  assert.deepEqual(JSON.parse(JSON.stringify(delta)), {add:[{kind:'agent',id:'new'}],remove:[{kind:'agent',id:'same'}]});
  assert.equal(original.length, 2);
});

test('only the requester can edit the current draft; historical and terminal cards are read-only', () => {
  const context = vm.createContext({appState:{selectedMemberId:'owner'}, Date, escapeHtml:String, workflowEnterButton:()=>''});
  vm.runInContext(source.slice(source.indexOf('function participantDraftCardHtml('), source.indexOf('function isLatestWorkflowMessage(')), context);
  const draft = {id:'draft',requesterId:'owner',revision:4,status:'ready',participants:[
    {kind:'human',directoryId:'owner',displayName:'发起人',source:'requester'},
    {kind:'human',directoryId:'person',displayName:'候选人',source:'named'},
    {kind:'agent',directoryId:'agent',displayName:'Agent',source:'selected_recommendation'}]};
  const html = context.participantDraftCardHtml(draft);
  assert.match(html, /＋ 添加成员/);
  assert.equal((html.match(/data-member-edit="remove"/g) || []).length, 2);
  assert.doesNotMatch(html, /data-member-id="owner"/);
  for (const state of ['created','cancelled','blocked']) assert.doesNotMatch(context.participantDraftCardHtml({...draft,status:state}), /data-member-edit=/);
  assert.doesNotMatch(context.participantDraftCardHtml(draft, false), /data-member-edit=/);
  context.appState.selectedMemberId = 'other';
  assert.doesNotMatch(context.participantDraftCardHtml(draft), /data-member-edit=/);
});

test('operation outcome and exact targets are visible without treating limits as targets', () => {
  const html = renderer()({schemaVersion:'participant-draft/2', displayName:'技术洞察群', revision:4,
    status:'needs_input', agentPolicy:'requested', maxAgents:4, targetAgents:4,
    operationNotice:'已选择方案 03。\n尚未建群，请先核对成员。', participants:[]});
  assert.match(html, /Agent 上限：4/);
  assert.match(html, /Agent 目标：4/);
  assert.match(html, /本轮处理结果/);
  assert.match(html, /已选择方案 03。<br>尚未建群/);
  const limitOnly = renderer()({schemaVersion:'participant-draft/2', revision:4, status:'needs_input',
    agentPolicy:'requested', maxAgents:4, participants:[]});
  assert.doesNotMatch(limitOnly, /Agent 目标/);
});

test('custom Agent target mismatch offers an explicit target-only adjustment to the owner', () => {
  const context = vm.createContext({appState:{selectedMemberId:'owner'}, Date, escapeHtml:String, workflowEnterButton:()=>''});
  vm.runInContext(source.slice(source.indexOf('function participantDraftCardHtml('), source.indexOf('function isLatestWorkflowMessage(')), context);
  const draft = {id:'draft',requesterId:'owner',revision:5,status:'needs_input',agentPolicy:'requested',
    agentSelectionMode:'custom',selectedAgentIds:['agent'],targetAgents:2,agentTargetPolicy:'strict',
    participants:[{kind:'human',directoryId:'owner',source:'requester'},{kind:'agent',directoryId:'agent'}]};
  const html = context.participantDraftCardHtml(draft);
  assert.match(html, /Agent 严格目标：2/);
  assert.match(html, /以当前 1 个 Agent 为准/);
  assert.match(html, /data-member-edit="align"/);
  assert.doesNotMatch(context.participantDraftCardHtml({...draft,targetAgents:1}), /data-member-edit="align"/);
  assert.doesNotMatch(context.participantDraftCardHtml(draft, false), /data-member-edit="align"/);
  context.appState.selectedMemberId = 'other';
  assert.doesNotMatch(context.participantDraftCardHtml(draft), /data-member-edit="align"/);
});

test('operation notices remain escaped when rendering stored recommendation explanations', () => {
  const html = renderer()({schemaVersion:'participant-draft/2', revision:4, status:'needs_input',
    operationNotice:'<script>alert(1)</script>\n推荐依据', participants:[]});
  assert.match(html, /&lt;script&gt;/);
  assert.doesNotMatch(html, /<script>/);
});

test('human-only draft distinguishes counts and explicitly labels mock joins', () => {
  const html = renderer()({ displayName:'复盘群', purpose:'复盘', revision:3, status:'created',
    maxHumans:2, maxTotalMembers:null, executionMode:'mock', groupKey:'created-group',
    participants:[{kind:'human', displayName:'甲', source:'requester', invitationStatus:'added'},
      {kind:'human', displayName:'乙', source:'named', invitationStatus:'added'}] });
  assert.match(html.replace(/<[^>]+>/g, ''), /2 位真人（含发起人）·0 个 Agent/);
  assert.match(html, /真人上限：2；总成员上限：未指定/);
  assert.match(html, /模拟已加入/);
  assert.match(html, /未向真实 IM 发送邀请/);
  assert.match(html, /ENTER:created-group/);
});

test('current pending questions are escaped, deduplicated against issues and revision scoped', () => {
  const html = renderer()({displayName:'复盘群', revision:3, status:'needs_input',
    pendingQuestions:[
      {id:'purpose',field:'purpose',revision:3,prompt:'请说明群用途'},
      {id:'members',field:'human_members',revision:3,prompt:'<img src=x> 需要邀请哪些同事？'},
      {id:'stale',field:'confirmation',revision:2,prompt:'旧名单是否确认？'},
    ], issues:['请说明群用途','名录暂未找到财务负责人']});
  assert.match(html, /participant-questions/);
  assert.match(html, /等你补充/);
  assert.equal(html.split('请说明群用途').length - 1, 1);
  assert.match(html, /&lt;img src=x&gt;/);
  assert.match(html, /名录暂未找到财务负责人/);
  assert.doesNotMatch(html, /<img|旧名单是否确认/);
});

test('paused and elapsed continuation windows preserve questions but hide immediate action prompts', () => {
  const draft = {displayName:'复盘群', revision:3, status:'ready', dialogueState:'active',
    lastRelatedAt:1000, continuationWindowSeconds:180,
    pendingQuestions:[{id:'confirm',field:'confirmation',revision:3,prompt:'请核对当前成员名单'}],
    agentRecommendation:{recommendations:[{id:'r1',agents:[{displayName:'DataAgent'}]}]}};
  const active = renderer(1179000)(draft);
  assert.match(active, /等你补充|选择第1个Agent方案/);
  // GF38: a current confirmation question no longer hides the card-only create control.
  assert.doesNotMatch(active, /已暂停续聊/);
  assert.match(active, /名单已准备好，等你确认/);
  for (const [now, dialogueState] of [[1180000,'active'], [1001000,'paused']]) {
    const paused = renderer(now)({...draft,dialogueState});
    assert.match(paused, /草稿已保留，回复“继续建群”可恢复/);
    assert.match(paused, /保留的待回答问题/);
    assert.match(paused, /请核对当前成员名单/);
    assert.doesNotMatch(paused, /选择第1个Agent方案|输入 <code>确认建群/);
  }
  const disabled = renderer(1001000)({...draft,continuationWindowSeconds:0});
  assert.match(disabled, /草稿已保留，回复“继续建群”可恢复/);
  assert.doesNotMatch(disabled, /选择第1个Agent方案/);
});

test('historical and terminal cards do not advertise continuation or treat old timestamps as current', () => {
  const draft = {displayName:'复盘群', revision:3, status:'ready', dialogueState:'paused',
    lastRelatedAt:1000, continuationWindowSeconds:180,
    pendingQuestions:[{id:'purpose',field:'purpose',revision:3,prompt:'请补充群用途'}]};
  const historical = renderer(9999000)(draft, false);
  assert.match(historical, /当时待补充/);
  assert.doesNotMatch(historical, /已暂停续聊|继续建群|等你补充|确认建群/);
  for (const status of ['created','cancelled']) {
    const terminal = renderer(9999000)({...draft,status});
    assert.doesNotMatch(terminal, /已暂停续聊|继续建群|请补充群用途/);
  }
  const legacy = renderer(9999000)({...draft,dialogueState:undefined,lastRelatedAt:undefined,pendingQuestions:undefined});
  assert.match(legacy, /名单已准备好，等你确认/);
  assert.doesNotMatch(legacy, /已暂停续聊/);
});

test('continuation expiry invalidates the render cache once without repeated idle rerenders', () => {
  let now = 1179000;
  const context = vm.createContext({
    Date: class extends Date { static now() { return now; } },
    appState:{outboxItems:[{id:'card-1',payload:{groupDraft:{id:'draft-1',revision:2,status:'ready',
      dialogueState:'active',lastRelatedAt:1000,continuationWindowSeconds:180}}}]},
  });
  vm.runInContext(source.slice(source.indexOf('function workflowRenderSignature('),
    source.indexOf('function formationSessionCardHtml(')),context);
  const active = context.workflowRenderSignature();
  now = 1180000;
  const dormant = context.workflowRenderSignature();
  assert.notEqual(dormant, active);
  now = 9999000;
  assert.equal(context.workflowRenderSignature(), dormant);
  context.appState.outboxItems.push({id:'card-2',payload:{groupDraft:{id:'draft-1',revision:3,
    status:'ready',dialogueState:'active',lastRelatedAt:9999,continuationWindowSeconds:180}}});
  assert.notEqual(context.workflowRenderSignature(), dormant);
});

test('untrusted names, purposes and ambiguity labels remain escaped text', () => {
  const html = renderer()({ displayName:'<script>x</script>', purpose:'<img src=x>', revision:1,
    status:'needs_input', participants:[], issues:['<iframe>'],
    unresolved:[{reference:'<input>', status:'ambiguous', candidates:[{id:'<svg>',displayName:'<body>'}]}] });
  assert.doesNotMatch(html, /<script>|<img|<iframe>|<input>|<svg>|<body>/);
  assert.match(html, /&lt;script&gt;/);
  assert.match(html, /存在同名/);
  assert.doesNotMatch(html, /ENTER:/);
});

test('mixed card distinguishes selected Agents from optional proposals', () => {
  const html = renderer()({ displayName:'混合群', revision:3, status:'needs_input', agentPolicy:'requested', maxAgents:1,
    participants:[{kind:'human', displayName:'甲', source:'directory_role', invitationStatus:'not_sent'}],
    agentRecommendation:{recommendations:[{id:'r1', agents:[{displayName:'DataAgent',reason:'分析数据'}],
      explanation:'数据分析协助', estimatedCost:3, currency:'CNY', requiredCoverage:1}]}});
  assert.match(html, /0 个 Agent/);
  assert.match(html, /岗位匹配/);
  assert.match(html, /Agent 上限：1/);
  assert.match(html, /选择第1个Agent方案/);
  assert.match(html, /DataAgent/);
  assert.doesNotMatch(html, /模拟已加入/);
});

test('old participant cards are explicitly marked as history', () => {
  const html = renderer()({displayName:'旧版', revision:1, participants:[]}, false);
  assert.match(html, /历史成员草稿 v1（以最新卡片为准）/);
});

test('created and historical cards do not invite the user to act on stale proposals', () => {
  const draft = {displayName:'复盘群', revision:8, status:'created', groupKey:'new-group',
    agentPolicy:'requested', participants:[], agentRecommendation:{recommendations:[{id:'r1',agents:[]}]}};
  const current = renderer()(draft);
  assert.match(current, /participant-card success/);
  assert.doesNotMatch(current, /选择第1个Agent方案|推荐结果需先选择|确认建群/);
  assert.match(current, /ENTER:new-group/);
  const history = renderer()({...draft,status:'ready'}, false);
  assert.doesNotMatch(history, /ENTER:|选择第1个Agent方案|确认建群/);
});

test('selection, missing metrics, blocked states and reasons have distinct presentation', () => {
  const html = renderer()({displayName:'销售复盘', status:'blocked', revision:4,
    selectedAgentRecommendationId:'r1', issues:['请降低人数'],
    participants:[{displayName:'甲',kind:'human',reason:'岗位匹配依据',invitationStatus:'denied'}],
    agentRecommendation:{recommendations:[{id:'r1',agents:[{displayName:'DataAgent'}]}]}});
  assert.match(html, /participant-card attention/);
  assert.match(html, /participant-proposal is-selected/);
  assert.match(html, /is-failed/);
  assert.match(html, /用途与匹配依据/);
  assert.match(html, /岗位匹配依据/);
  assert.match(html, /未提供/);
  assert.doesNotMatch(html, /NaN|undefined|选择第1个Agent方案/);
});

test('card replies retain the complete original text in a disclosure; ordinary chat is unchanged', () => {
  const context = vm.createContext({
    escapeHtml: value => String(value ?? ''),
    avatarColors: () => ['#fff','#eee'], initials: () => 'GM',
    messageScrollKey: () => 'message-1', formatTime: () => '12:00',
    renderMessageText: text => text, workflowCardHtml: () => 'CARD',
  });
  vm.runInContext(source.slice(source.indexOf('function messageHtml('),
    source.indexOf('function workflowRenderSignature(')), context);
  const message = {author:'GM Agent',text:'完整消息内容',replyToMessageId:'source-1',
    metadata:{gmInteraction:true,participantDraft:{}}};
  const html = context.messageHtml(message, [], null);
  assert.match(html, /participant-message/);
  assert.match(html, /CARD\s*<details class="participant-original">/);
  assert.match(html, /查看完整回复/);
  assert.equal(html.split('完整消息内容').length - 1, 1);
  assert.match(html, /回复消息 source-1/);
  const ordinary = context.messageHtml({...message,metadata:{}}, [], null);
  assert.doesNotMatch(ordinary, /participant-original|participant-message/);
  assert.match(ordinary, /<div class="message-bubble">完整消息内容<\/div>/);
});
