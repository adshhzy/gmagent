// Isolated browser checks for the private reply editing workspace. No real LLM or GM writes.
const { chromium } = require('playwright');
const { spawn } = require('node:child_process');
const assert = require('node:assert/strict');

(async () => {
  const child = spawn(process.env.REPLY_TEST_PYTHON || 'python', ['-m', 'reply_assistant.tests.browser_host'],
    { windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
  let browser;
  try {
    const url = await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('workspace test host startup timeout')), 15000);
      child.stdout.on('data', b => { const match = b.toString().match(/http:\/\/127\.0\.0\.1:\d+/); if (match) { clearTimeout(timer); resolve(match[0]); } });
      child.stderr.on('data', b => process.stderr.write(b));
      child.once('exit', code => { clearTimeout(timer); reject(new Error('host exited ' + code)); });
    });
    const stats = async () => (await fetch(url + '/stats')).json();
    const config = async value => {
      assert.equal((await fetch(url + '/test-config', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(value) })).status, 200);
    };
    browser = await chromium.launch({ headless: true, ...(process.env.REPLY_TEST_BROWSER ? { executablePath: process.env.REPLY_TEST_BROWSER } : {}) });
    const page = await browser.newPage({ viewport: { width: 1100, height: 1000 } });
    const errors = [], runRequests = [], deletedSessions = [], progressResponses = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('request', req => {
      if (/\/sessions\/[^/]+\/runs$/.test(req.url()) && req.method() === 'POST') runRequests.push({ url: req.url(), body: req.postDataJSON() });
      if (/\/sessions\/[^/]+$/.test(req.url()) && req.method() === 'DELETE') deletedSessions.push(req.url());
    });
    page.on('response', response => { if (response.url().endsWith('/progress')) progressResponses.push(response.url()); });
    await page.goto(url);
    await page.waitForSelector('.ra-launch');
    let host = page.locator('body > form');
    const draft = () => host.locator('[data-field=draft]');
    const ready = async () => page.waitForFunction(() => {
      const form = document.querySelector('body > form');
      return !form.querySelector('[data-action=run]').disabled && !form.querySelector('[data-action=insert]').disabled;
    });
    const generate = async () => {
      const accepted = page.waitForResponse(response => /\/sessions\/[^/]+\/runs$/.test(response.url()) && response.request().method() === 'POST');
      await host.locator('[data-action=run]').click();
      assert.equal((await accepted).status(), 202);
      await ready();
    };
    await host.locator('.ra-launch').click();
    await ready();
    const firstText = await draft().textContent();
    const firstRun = await host.locator('[data-field=versions]').inputValue();
    assert.ok(firstRun);
    assert.equal((await stats()).calls, 2);
    assert.equal(await host.locator('[data-field=versions] option').count(), 1);

    // Explicit requirements save without another model call.
    const requirement = '保留测试通过的前提。';
    await host.locator('[data-field=requirement-input]').fill(requirement);
    const added = page.waitForResponse(response => response.url().endsWith('/workspace') && response.request().method() === 'PUT' && response.status() === 200);
    await host.locator('[data-action=requirement-add]').click();
    await added;
    assert.match(await host.locator('[data-field=requirements]').textContent(), /保留测试通过/);
    assert.equal((await stats()).calls, 2);

    // Slow generation leaves version A visible. Polling must not re-read the group.
    await config({ delay: 30, fail: false });
    await host.locator('[data-field=instruction]').fill('补充测试窗口，但不要提高承诺。');
    await host.locator('[data-action=run]').click();
    await page.waitForFunction(() => !document.querySelector('body > form [data-action=cancel]').hidden);
    await page.waitForTimeout(900); // Let the worker finish its initial context read.
    const readsBeforePoll = (await stats()).reads;
    const progressBefore = progressResponses.length;
    await page.waitForTimeout(1700);
    assert.ok(progressResponses.length > progressBefore, 'Pending work uses the progress route');
    assert.equal((await stats()).reads, readsBeforePoll, 'Repeated progress polls do not load full group context');
    assert.equal(await draft().textContent(), firstText);
    assert.equal(await draft().isVisible(), true);
    const callsWhilePending = (await stats()).calls;
    await page.reload();
    host = page.locator('body > form');
    await host.locator('.ra-launch').click();
    await page.waitForFunction(() => !document.querySelector('body > form [data-action=cancel]').hidden);
    assert.equal(await draft().textContent(), firstText);
    assert.equal((await stats()).calls, callsWhilePending, 'Refresh resumes observation of the existing run');
    assert.equal(runRequests.length, 2, 'Pending recovery must not create another generation request');
    await host.locator('[data-action=cancel]').click();
    await ready();
    assert.equal(await draft().textContent(), firstText);
    assert.equal(await host.locator('[data-field=instruction]').inputValue(), '补充测试窗口，但不要提高承诺。');
    assert.deepEqual(deletedSessions, [], 'Stopping cancels only the pending run');
    assert.equal(runRequests.length, 2);

    // Refresh and reopen restores the selected draft and unsatisfied editing instruction.
    await config({ delay: .03 });
    const callsBeforeRefresh = (await stats()).calls;
    await page.reload();
    host = page.locator('body > form');
    await host.locator('.ra-launch').click();
    await ready();
    assert.equal((await stats()).calls, callsBeforeRefresh, 'Restoring never starts an LLM run');
    assert.equal(await draft().textContent(), firstText);
    assert.equal(await host.locator('[data-field=versions]').inputValue(), firstRun);
    assert.equal(await host.locator('[data-field=instruction]').inputValue(), '补充测试窗口，但不要提高承诺。');
    assert.match(await host.locator('[data-field=requirements]').textContent(), /保留测试通过/);
    await host.locator('[data-action=insert]').click();
    await page.waitForFunction(expected => document.querySelector('body > form textarea').value === expected, firstText);
    assert.equal(await page.evaluate(() => window.testHost.sent), 0);
    await host.locator('[data-action=undo]').click();

    // A failed new attempt does not replace or erase the approved previous version.
    await config({ fail: true });
    await host.locator('[data-field=instruction]').fill('这轮失败后仍然保留这条要求');
    await host.locator('[data-action=run]').click();
    await page.waitForFunction(() => document.querySelector('body > form [data-field=status]').textContent.includes('超时'));
    await ready();
    assert.equal(await draft().textContent(), firstText);
    assert.equal(await host.locator('[data-field=instruction]').inputValue(), '这轮失败后仍然保留这条要求');
    assert.equal(await host.locator('[data-field=versions] option').count(), 1);

    // Create alternatives, then deliberately branch the next edit from the first approved version.
    await config({ fail: false });
    await host.locator('[data-field=instruction]').fill('对比自然与正式两种风格');
    await generate();
    assert.equal(await host.locator('[data-field=versions] option').count(), 2);
    await host.locator('[data-field=variant]').selectOption('friendly');
    await page.waitForFunction(() => document.querySelector('body > form [data-field=draft]').textContent.includes('咱们'));
    await host.locator('[data-field=versions]').selectOption(firstRun);
    await page.waitForFunction(expected => document.querySelector('body > form [data-field=draft]').textContent === expected, firstText);
    await host.locator('[data-field=instruction]').fill('补充：请对方确认测试窗口。');
    await generate();
    assert.equal(runRequests.at(-1).body.base_run_id, firstRun);
    assert.equal(runRequests.at(-1).body.draft, firstText);
    assert.deepEqual(runRequests.at(-1).body.requirements, [requirement]);
    assert.equal(runRequests[0].url, runRequests.at(-1).url, 'History selection keeps the same session');
    assert.match(await draft().textContent(), /确认测试窗口/);

    // Group switching cannot display the previous group's private draft; returning recovers it.
    const beforeSwitch = await draft().textContent();
    const callsBeforeSwitch = (await stats()).calls;
    await page.evaluate(() => { window.testHost.context.groupId = 'other'; window.testHost.widget.update(); });
    await page.waitForFunction(() => document.querySelector('body > form [data-field=draft]').hidden);
    await page.evaluate(() => { window.testHost.context.groupId = 'g'; window.testHost.widget.update(); });
    await host.locator('.ra-launch').click();
    await ready();
    assert.equal(await draft().textContent(), beforeSwitch);
    assert.equal((await stats()).calls, callsBeforeSwitch);

    // New synthetic fixture loads without a model action and restores revision 1 at step 3.
    await host.locator('.ra-examples-launch').click();
    const practice = page.locator('.ra-examples');
    await practice.locator('[data-case=select]').selectOption('workspace-recovery');
    const callsBeforeLoad = (await stats()).calls;
    await practice.locator('[data-case=load]').click();
    await page.waitForFunction(() => document.querySelector('[data-case=step]').textContent.includes('1/3'));
    assert.equal((await stats()).calls, callsBeforeLoad);
    async function generatePractice() {
      const accepted = page.waitForResponse(response => /\/sessions\/[^/]+\/runs$/.test(response.url()) && response.request().method() === 'POST');
      await practice.locator('[data-action=run]').click();
      assert.equal((await accepted).status(), 202);
      await page.waitForFunction(() => !document.querySelector('.ra-examples [data-action=run]').disabled && !document.querySelector('.ra-examples [data-action=insert]').disabled);
    }
    await generatePractice();
    const practiceFirst = await practice.locator('[data-field=versions]').inputValue();
    await practice.locator('[data-case=next]').click();
    await page.waitForFunction(() => document.querySelector('[data-case=step]').textContent.includes('2/3'));
    assert.match(await practice.locator('[data-field=requirements]').textContent(), /确认方便配合测试的时间窗口/);
    await generatePractice();
    await practice.locator('[data-case=next]').click();
    await page.waitForFunction(() => document.querySelector('[data-case=step]').textContent.includes('3/3'));
    await page.waitForFunction(expected => document.querySelector('.ra-examples [data-field=versions]').value === expected, practiceFirst);
    await generatePractice();
    assert.equal(runRequests.at(-1).body.base_run_id, practiceFirst);
    assert.deepEqual(runRequests.at(-1).body.requirements, ['请对方确认方便配合测试的时间窗口。']);
    assert.deepEqual(errors, []);
    console.log('PASS workspace browser: cancel/failure preserve previous version, lightweight polling, refresh/group recovery, requirement persistence, historical selection, synthetic case 14');
  } finally {
    if (browser) await browser.close();
    child.kill();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
