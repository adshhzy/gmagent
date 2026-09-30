// Browser races controlled by route gates, using an isolated synthetic test host.
const { chromium } = require('playwright');
const { spawn } = require('node:child_process');
const assert = require('node:assert/strict');

const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done; }); return { promise, resolve }; };

(async () => {
  const child = spawn(process.env.REPLY_TEST_PYTHON || 'python', ['-m', 'reply_assistant.tests.browser_host'],
    { windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
  let browser;
  try {
    const url = await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('race test host startup timeout')), 15000);
      child.stdout.on('data', b => { const match = b.toString().match(/http:\/\/127\.0\.0\.1:\d+/); if (match) { clearTimeout(timer); resolve(match[0]); } });
      child.stderr.on('data', b => process.stderr.write(b));
      child.once('exit', code => { clearTimeout(timer); reject(new Error('host exited ' + code)); });
    });
    browser = await chromium.launch({ headless: true, ...(process.env.REPLY_TEST_BROWSER ? { executablePath: process.env.REPLY_TEST_BROWSER } : {}) });
    const config = async value => assert.equal((await fetch(url + '/test-config', { method: 'POST',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(value) })).status, 200);
    const stats = async () => (await fetch(url + '/stats')).json();
    async function scenario(name, body) {
      await config({ delay: .03, fail: false });
      const context = await browser.newContext(), page = await context.newPage();
      const errors = [], requests = [];
      page.on('pageerror', error => errors.push(error.message));
      page.on('request', request => {
        if (/\/sessions\/[^/]+\/runs$/.test(request.url()) && request.method() === 'POST') {
          requests.push({ url: request.url(), body: request.postDataJSON(), group: request.headers()['x-reply-group'] });
        }
      });
      try {
        await page.goto(url);
        await page.waitForSelector('.ra-launch');
        const el = selector => page.locator('body > form ' + selector);
        const idle = async () => page.waitForFunction(() => !document.querySelector('body > form [data-action=run]').disabled);
        const ready = async () => page.waitForFunction(() => !document.querySelector('body > form [data-action=run]').disabled && !document.querySelector('body > form [data-action=insert]').disabled);
        const generate = async () => {
          const accepted = page.waitForResponse(response => /\/sessions\/[^/]+\/runs$/.test(response.url()) && response.request().method() === 'POST');
          await el('[data-action=run]').click();
          assert.equal((await accepted).status(), 202);
          await ready();
        };
        await el('.ra-launch').click();
        await ready();
        const seed = { text: await el('[data-field=draft]').textContent(), request: requests[0],
          sessionUrl: requests[0].url.replace(/\/runs$/, '') };
        await body({ page, el, idle, ready, generate, seed, requests });
        assert.deepEqual(errors, []);
        console.log('PASS race: ' + name);
      } finally { await context.close(); }
    }

    // Gate the first matching request; later requests pass through normally.
    async function gate(page, pattern, predicate, { captureResponse = false, failure = null } = {}) {
      const entered = deferred(), released = deferred(), finished = deferred();
      let used = false;
      await page.route(pattern, async route => {
        if (used || !predicate(route.request())) return route.continue();
        used = true;
        const response = captureResponse ? await route.fetch() : null;
        entered.resolve(route.request());
        await released.promise;
        try {
          if (failure) await route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify(failure) });
          else if (response) await route.fulfill({ response });
          else await route.continue();
        } finally { finished.resolve(); }
      });
      return { entered: entered.promise, release: () => released.resolve(), finished: finished.promise };
    }

    await scenario('stop during workspace save prevents the generation request', async ({ page, el, idle, seed, requests }) => {
      const barrier = await gate(page, '**/workspace', request => request.method() === 'PUT');
      const before = (await stats()).calls;
      await el('[data-action=run]').click();
      await barrier.entered;
      await el('[data-action=cancel]').click();
      await idle();
      assert.match(await el('[data-field=status]').textContent(), /已停止/);
      barrier.release();
      await barrier.finished;
      await page.waitForTimeout(500);
      assert.equal(requests.length, 1, 'Stopping in preparation must not call POST /runs');
      assert.equal((await stats()).calls, before);
      assert.equal(await el('[data-field=draft]').textContent(), seed.text);
      assert.equal(await el('[data-action=insert]').isEnabled(), true);
    });

    await scenario('starting a new reply while restore waits does not revive the old session', async ({ page, el, ready, generate, seed, requests }) => {
      await page.reload();
      const barrier = await gate(page, seed.sessionUrl, request => request.method() === 'GET', { captureResponse: true });
      await el('.ra-launch').click();
      await barrier.entered;
      await el('[data-action=new]').click();
      barrier.release();
      await barrier.finished;
      await page.waitForTimeout(200);
      assert.equal(await el('[data-field=draft]').isVisible(), false);
      assert.match(await el('[data-field=status]').textContent(), /开始新回复/);
      await generate();
      assert.notEqual(requests.at(-1).url, seed.request.url);
      assert.equal(requests.at(-1).body.base_revision, 0);
      assert.equal(requests.at(-1).body.base_run_id, null);
      await ready();
    });

    await scenario('typing before reopening preserves the new composer text and generation input', async ({ page, el, ready, generate, requests }) => {
      await page.reload();
      const replacement = '刚写的新原稿：条件还没有确认，请先等反馈。';
      await el('textarea').fill(replacement);
      await el('.ra-launch').click();
      await ready();
      assert.equal(await el('textarea').inputValue(), replacement);
      await el('[data-action=insert]').click();
      await page.waitForFunction(() => document.querySelector('body > form [data-field=status]').textContent.includes('输入框已修改'));
      assert.equal(await el('textarea').inputValue(), replacement);
      await generate();
      assert.equal(requests.at(-1).body.draft, replacement);
    });

    await scenario('explicitly clearing the composer before reopening does not restore old text', async ({ page, el, ready }) => {
      await page.reload();
      await el('textarea').fill('');
      await el('.ra-launch').click();
      await ready();
      assert.equal(await el('textarea').inputValue(), '');
      await el('[data-action=insert]').click();
      await page.waitForFunction(() => document.querySelector('body > form [data-field=status]').textContent.includes('输入框已修改'));
      assert.equal(await el('textarea').inputValue(), '');
    });

    await scenario('edits made while restore waits survive and are sent to the next run', async ({ page, el, ready, generate, seed, requests }) => {
      const fixed = '始终保留测试通过的前提。';
      await el('[data-field=requirement-input]').fill(fixed);
      const saved = page.waitForResponse(response => response.url().endsWith('/workspace') && response.request().method() === 'PUT' && response.status() === 200);
      await el('[data-action=requirement-add]').click();
      await saved;
      await page.reload();
      const barrier = await gate(page, seed.sessionUrl, request => request.method() === 'GET', { captureResponse: true });
      await el('.ra-launch').click();
      await barrier.entered;
      const instruction = '这是恢复过程中新增的要求：不提高承诺。';
      const draft = '这是恢复过程中写的新原稿。';
      await el('[data-field=instruction]').fill(instruction);
      await el('textarea').fill(draft);
      barrier.release();
      await barrier.finished;
      await ready();
      assert.equal(await el('[data-field=instruction]').inputValue(), instruction);
      assert.equal(await el('textarea').inputValue(), draft);
      assert.match(await el('[data-field=requirements]').textContent(), /始终保留测试通过的前提/);
      await el('[data-field=mode]').selectOption('polish');
      await generate();
      assert.equal(requests.at(-1).body.instruction, instruction);
      assert.equal(requests.at(-1).body.draft, draft);
      assert.deepEqual(requests.at(-1).body.requirements, [fixed]);
    });

    await scenario('a delayed error from the previous group does not stop the new group run', async ({ page, el, ready, requests }) => {
      const old = await gate(page, '**/sessions/*/runs', request => request.method() === 'POST' && request.headers()['x-reply-group'] === 'g',
        { failure: { code: 'old_group_test_failure', message: '旧群延迟请求失败' } });
      await el('[data-action=run]').click();
      await old.entered;
      await page.evaluate(() => { window.testHost.context.groupId = 'other'; window.testHost.widget.update(); });
      // Delay the new group's terminal result so the old error lands during an active new run.
      const newer = await gate(page, '**/runs/*/progress', request => request.headers()['x-reply-group'] === 'other');
      await el('.ra-launch').click();
      await newer.entered;
      old.release();
      await old.finished;
      await page.waitForTimeout(100);
      assert.equal(await el('[data-action=run]').isDisabled(), true);
      assert.equal(await el('[data-action=cancel]').isVisible(), true);
      assert.doesNotMatch(await el('[data-field=status]').textContent(), /旧群延迟请求失败/);
      newer.release();
      await newer.finished;
      await ready();
      assert.equal(requests.at(-1).group, 'other');
      assert.equal(await el('[data-field=draft]').isVisible(), true);
    });
  } finally {
    if (browser) await browser.close();
    child.kill();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
