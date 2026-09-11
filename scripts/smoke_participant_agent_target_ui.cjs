// Synthetic-only live-LLM + browser test of the explicit target alignment button.
const {chromium} = require(process.argv[2] || 'playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const BASE = 'http://127.0.0.1:3034';

(async () => {
  const token = `strict-target-ui-${Date.now()}`;
  const report = {passed:false,syntheticOnly:true,productionReadinessEvidence:false};
  let browser;
  async function request(url, body) {
    const response = await fetch(BASE + url, body ? {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)} : {});
    const result = await response.json();
    assert.equal(response.ok, true, JSON.stringify(result));
    return result;
  }
  try {
    const health = await request('/healthz');
    assert.equal(health.runtimePolicy.environment, 'development');
    assert.equal(health.runtimePolicy.mockExecutionAllowed, true);
    const members = [{id:'strict-owner',displayName:'合成发起人',actorType:'human'},
      {id:'strict-cheng',displayName:'程雨',actorType:'human'}];
    let index = 0;
    async function say(text) {
      index++;
      const result = await request('/api/v1/special-scenarios/group-formation/events?wait=true', {
        eventId:`${token}-${index}`,messageId:`${token}-${index}`,tenantId:'target-ui-test',platform:'gm-chat-simulator',
        conversation:{id:token,name:'严格数量按钮验收（合成测试）'},sender:members[0],members,content:{text},forceMock:false});
      report.groupKey = result.group.groupKey;
      return result.analysis.groupDraft;
    }
    await say('建一个群讨论产品发布会规划，拉上程雨');
    let draft = await say('必须恰好两个Agent');
    assert.equal(draft.agentTargetPolicy,'strict');
    assert.equal(draft.targetAgents,2);
    draft = await say('选第1个方案');
    assert.equal(draft.selectedAgentIds.length,2);
    const cap = draft.maxAgents;
    report.draftId = draft.id;
    browser = await chromium.launch({headless:true,executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});
    const page = await browser.newPage({viewport:{width:1440,height:1080}});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(`${BASE}/chat-simulator?groupKey=${report.groupKey}`);
    await page.locator('[data-member-edit="remove"][data-kind="agent"]').first().click();
    const align = page.getByRole('button',{name:'以当前 1 个 Agent 为准',exact:true});
    await align.waitFor();
    await page.screenshot({path:path.resolve(__dirname,'../reports/20260911_agent_target_alignment.png')});
    await Promise.all([page.waitForResponse(r => r.url().includes('/actions?') && r.status() === 200),align.click()]);
    const query = `?groupKey=${report.groupKey}&requesterId=strict-owner`;
    draft = (await request(`/api/v1/special-scenarios/group-formation/drafts/${draft.id}/candidates${query}`)).draft;
    assert.equal(draft.targetAgents,1);
    assert.equal(draft.maxAgents,cap);
    assert.equal(draft.status,'ready');
    assert.equal(draft.groupKey,null);
    assert.equal(draft.selectedAgentIds.length,1);
    await page.reload();
    await page.getByRole('button',{name:'＋ 添加成员',exact:true}).waitFor();
    assert.equal(await page.locator('[data-member-edit="align"]').count(),0);
    assert.deepEqual(errors,[]);
    report.passed = true;
  } catch (error) { report.error = String(error); }
  finally {
    if (browser) await browser.close();
    fs.writeFileSync(path.resolve(__dirname,'../reports/20260911_agent_target_alignment_ui.json'),JSON.stringify(report,null,2));
  }
  console.log(JSON.stringify(report));
  process.exitCode = report.passed ? 0 : 1;
})();
