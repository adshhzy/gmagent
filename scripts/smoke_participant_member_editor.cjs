// Headless browser acceptance against an isolated synthetic group on the demo.
// Usage: node script.cjs <playwright-package-path> [base-url]
const {chromium} = require(process.argv[2] || 'playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const BASE = process.argv[3] || 'http://127.0.0.1:3034';
if (BASE !== 'http://127.0.0.1:3034') throw new Error('This smoke is explicitly scoped to demo port 3034');
const ROOT = path.resolve(__dirname, '..');

(async () => {
  const token = `member-editor-ui-${Date.now()}`;
  const members = [{id:'editor-owner',displayName:'演示发起人',actorType:'human'},
    {id:'editor-supply',displayName:'演示采购',actorType:'human'},
    {id:'editor-finance',displayName:'演示财务',actorType:'human'},
    {id:'editor-qa',displayName:'演示品控',actorType:'human'}];
  async function request(url, body) {
    const response = await fetch(BASE + url, body ? {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)} : {});
    const result = await response.json();
    assert.equal(response.ok, true, JSON.stringify(result));
    return result;
  }
  const event = {eventId:token,messageId:token,tenantId:'member-editor-ui-test',platform:'gm-chat-simulator',
    conversation:{id:token,name:'成员编辑独立验收（合成测试）'},sender:members[0],members,
    content:{text:'拉演示采购、演示财务建一个销售复盘群'},forceMock:true};
  const initial = await request('/api/v1/special-scenarios/group-formation/events?wait=true', event);
  const groupKey = initial.group.groupKey, draftId = initial.analysis.groupDraft.id;
  const scope = `/api/v1/special-scenarios/group-formation/drafts/${draftId}`;
  const query = `?groupKey=${groupKey}&requesterId=editor-owner`;
  const browser = await chromium.launch({headless:true, executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});
  const page = await browser.newPage({viewport:{width:1440,height:1080}});
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  const steps = [];
  try {
    await page.goto(`${BASE}/chat-simulator?groupKey=${groupKey}`);
    await page.getByRole('button',{name:'＋ 添加成员',exact:true}).waitFor();
    await page.getByRole('button',{name:'＋ 添加成员',exact:true}).click();
    const dialog = page.getByRole('dialog');
    await dialog.getByLabel('搜索成员').fill('演示品控');
    await dialog.locator('label').filter({hasText:'演示品控'}).getByRole('checkbox').check();
    await dialog.getByRole('button',{name:'Agent',exact:true}).click();
    await dialog.locator('label').filter({hasText:'AI'}).first().waitFor();
    await dialog.getByRole('checkbox').first().check();
    await dialog.getByRole('checkbox').nth(1).check();
    await page.screenshot({path:path.join(ROOT,'reports/20260911_member_editor_modal.png'),fullPage:false});
    await dialog.getByRole('button',{name:'取消',exact:true}).click();
    let stored = (await request(scope + '/candidates' + query)).draft;
    assert.equal(stored.revision, initial.analysis.groupDraft.revision);
    steps.push('cancel_keeps_persisted_draft');

    await page.getByRole('button',{name:'＋ 添加成员',exact:true}).click();
    await dialog.locator('label').filter({hasText:'演示品控'}).getByRole('checkbox').check();
    await dialog.getByRole('button',{name:'Agent',exact:true}).click();
    await dialog.locator('label').filter({hasText:'AI'}).first().waitFor();
    await dialog.getByRole('checkbox').first().check();
    await dialog.getByRole('checkbox').nth(1).check();
    await dialog.getByRole('button',{name:'保存修改',exact:true}).click();
    await dialog.waitFor({state:'detached'});
    stored = (await request(scope + '/candidates' + query)).draft;
    assert.equal(stored.participants.filter(p => p.kind === 'human').length, 4);
    assert.equal(stored.selectedAgentIds.length, 2);
    assert.equal(stored.agentSelectionMode,'custom');
    steps.push('batch_human_and_two_agents_persisted');
    await Promise.all([page.waitForResponse(response => response.url().includes('/actions?') && response.status() === 200),
      page.getByRole('button',{name:'移除演示财务',exact:true}).click()]);
    stored = (await request(scope + '/candidates' + query)).draft;
    assert.equal(stored.participants.some(p => p.directoryId === 'editor-finance'),false);
    steps.push('card_remove_persisted');
    await page.reload();
    await page.getByRole('button',{name:'＋ 添加成员',exact:true}).waitFor();
    assert.equal(await page.getByRole('button',{name:'移除演示财务',exact:true}).count(),0);
    steps.push('reload_matches_backend');
    await page.getByRole('button',{name:'＋ 添加成员',exact:true}).click();
    await dialog.locator('label').filter({hasText:'演示财务'}).getByRole('checkbox').check();
    await request(scope + '/actions' + query, {draftId,operationId:token+'-concurrent',expectedRevision:stored.revision,
      remove:[{kind:'human',id:'editor-qa'}]});
    await dialog.getByRole('button',{name:'保存修改',exact:true}).click();
    await dialog.getByRole('button',{name:'载入最新名单（丢弃本地选择）',exact:true}).waitFor();
    await page.waitForFunction(() => document.querySelector('.participant-editor [data-save]').disabled);
    assert.equal(await dialog.locator('label').filter({hasText:'演示财务'}).getByRole('checkbox').isChecked(),true);
    stored = (await request(scope + '/candidates' + query)).draft;
    assert.equal(stored.participants.some(p => p.directoryId === 'editor-finance'),false);
    steps.push('conflict_preserves_local_choices_without_overwrite');
    await dialog.getByRole('button',{name:'取消',exact:true}).click();
    await page.reload();
    await page.getByRole('button',{name:'＋ 添加成员',exact:true}).waitFor();
    await page.getByLabel('选择发言人').selectOption('editor-supply');
    await page.waitForFunction(() => !document.querySelector('[data-member-edit="add"]'));
    steps.push('speaker_switch_removes_edit_authority');
    await page.getByLabel('选择发言人').selectOption('editor-owner');
    await page.getByRole('button',{name:'＋ 添加成员',exact:true}).waitFor();
    await page.getByRole('button',{name:'＋ 添加成员',exact:true}).scrollIntoViewIfNeeded();
    await page.screenshot({path:path.join(ROOT,'reports/20260911_member_editor_card.png'),fullPage:false});
    assert.deepEqual(pageErrors,[]);
    console.log(JSON.stringify({passed:true,groupKey,draftId,url:`${BASE}/chat-simulator?groupKey=${groupKey}`,steps}));
    fs.writeFileSync(path.join(ROOT,'reports/20260911_member_editor_browser.json'),JSON.stringify({passed:true,groupKey,draftId,steps,pageErrors},null,2));
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode=1; });
