// Run with NODE_PATH pointing to a Playwright installation and REPLY_TEST_PYTHON.
const { chromium } = require('playwright');
const { spawn } = require('node:child_process');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');

(async () => {
  const child = spawn(process.env.REPLY_TEST_PYTHON || 'python', ['-m', 'reply_assistant.tests.browser_host'], { windowsHide: true, stdio: ['ignore','pipe','pipe'] });
  let browser;
  try {
    const url = await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('test host startup timeout')), 15000);
      child.stdout.on('data', b => { const match = b.toString().match(/http:\/\/127\.0\.0\.1:\d+/); if(match){clearTimeout(timer);resolve(match[0]);} });
      child.stderr.on('data', b => process.stderr.write(b));
      child.once('exit', code => { clearTimeout(timer); reject(new Error('host exited '+code)); });
    });
    browser = await chromium.launch({ headless: true, ...(process.env.REPLY_TEST_BROWSER ? { executablePath: process.env.REPLY_TEST_BROWSER } : {}) });
    const page = await browser.newPage({ viewport: { width: 1080, height: 1000 } });
    const errors = []; page.on('pageerror', e => errors.push(e.message));
    await page.goto(url); await page.waitForSelector('.ra-launch');
    const host = page.locator('body > form');
    assert.equal((await (await fetch(url+'/stats')).json()).calls, 0);
    await page.click('.ra-launch');
    await page.waitForFunction(() => !document.querySelector('[data-action=insert]').disabled);
    assert.equal((await (await fetch(url+'/stats')).json()).calls, 2);
    assert.equal(await host.locator('textarea').inputValue(), '如果测试通过，我们争取周五给到。');
    await page.click('[data-action=insert]');
    await page.waitForFunction(() => document.querySelector('textarea').value.startsWith('我们争取'));
    assert.equal(await page.evaluate(() => window.testHost.sent), 0);
    await page.click('[data-action=undo]');
    assert.equal(await host.locator('textarea').inputValue(), '如果测试通过，我们争取周五给到。');
    await page.click('[data-instruction^="更简短"]');
    await page.waitForFunction(() => !document.querySelector('[data-action=insert]').disabled);
    assert.equal((await (await fetch(url+'/stats')).json()).calls, 4);
    await host.locator('[data-field=sources] summary').click();
    await host.locator('[data-field=evidence] button').click();
    await page.waitForFunction(() => document.querySelector('#source').dataset.located === 'm1');
    assert.equal(await page.locator('#source').getAttribute('data-located'), 'm1');
    const dir = path.join('reply_assistant','.runtime'); fs.mkdirSync(dir,{recursive:true});
    await page.screenshot({ path:path.join(dir,'browser-desktop.png'), fullPage:true });
    // Typing after generation must be preserved on insert.
    await host.locator('textarea').fill('用户正在写的新内容');
    await page.click('[data-action=insert]');
    await page.waitForFunction(() => document.querySelector('[data-field=status]').textContent.includes('输入框已修改'));
    assert.equal(await host.locator('textarea').inputValue(), '用户正在写的新内容');
    // Group switches cannot deliver or insert a previous group's pending result.
    await page.click('[data-action=run]');
    await page.evaluate(() => { window.testHost.context.groupId='other'; window.testHost.widget.update(); });
    await page.waitForTimeout(900);
    assert.equal(await host.locator('[data-field=draft]').isVisible(), false);
    assert.equal(await host.locator('[data-action=insert]').isDisabled(), true);
    await page.setViewportSize({ width:390,height:844 });
    await page.screenshot({ path:path.join(dir,'browser-mobile.png'),fullPage:true });
    // Same simulator extension: all fixtures load with zero model calls or GM writes.
    await page.setViewportSize({ width:1080,height:1000 });
    await page.click('.ra-examples-launch');
    const practice = page.locator('.ra-examples');
    const countBefore = (await (await fetch(url+'/stats')).json()).calls;
    const catalog = await (await fetch(url+'/reply-assist/v1/examples')).json();
    for (const fixture of catalog.cases) {
      await practice.locator('[data-case=select]').selectOption(fixture.id);
      await practice.locator('[data-case=load]').click();
      await page.waitForFunction(title => document.querySelector('[data-case=step]').textContent.startsWith(title), fixture.title);
      assert.equal(await practice.locator('textarea').inputValue(), fixture.draft);
      assert.equal(await practice.locator('.ra-case-timeline p').count(), fixture.messages.length);
      assert.equal(await practice.locator('[data-field=mode]').inputValue(), fixture.mode);
    }
    assert.equal((await (await fetch(url+'/stats')).json()).calls, countBefore);
    const requests = [];
    page.on('request', req => { if (/\/sessions\/[^/]+\/runs$/.test(req.url()) && req.method()==='POST') requests.push({url:req.url(),body:req.postDataJSON()}); });
    async function loadCase(id) {
      await practice.locator('[data-case=select]').selectOption(id);
      await practice.locator('[data-case=load]').click();
      const fixture = catalog.cases.find(c=>c.id===id);
      await page.waitForFunction(title => document.querySelector('[data-case=step]').textContent.startsWith(title), fixture.title);
    }
    async function generate() {
      await practice.locator('[data-action=run]').click();
      await page.waitForFunction(() => !document.querySelector('.ra-examples [data-action=insert]').disabled);
    }
    await loadCase('continuous');
    await generate();
    const prior = await practice.locator('[data-field=draft]').textContent();
    await practice.locator('[data-case=next]').click();
    await page.waitForFunction(() => document.querySelector('[data-case=step]').textContent.includes('2/3'));
    await generate();
    assert.equal(requests[0].url, requests[1].url);
    assert.equal(requests[1].body.draft, prior);
    assert.equal(requests[1].body.base_revision, 1);
    await practice.locator('[data-case=verdict]').selectOption('pass');
    const downloadEvent = page.waitForEvent('download');
    await practice.locator('[data-case=export]').click();
    const download = await downloadEvent;
    const report = JSON.parse(fs.readFileSync(await download.path(),'utf8'));
    assert.equal(report.records.length, 2);
    assert.equal(report.verdicts['1'], 'pass');
    assert.equal(report.records[1].result.cache_hit, true);
    for (const id of ['source-edited','source-recalled']) {
      await loadCase(id); await generate();
      await practice.locator('[data-case=next]').click();
      await page.waitForFunction(() => document.querySelector('[data-case=step]').textContent.includes('2/3'));
      await practice.locator('[data-action=insert]').click();
      await page.waitForFunction(() => document.querySelector('.ra-examples [data-field=status]').textContent.includes('不可插入'));
      assert.equal(await practice.locator('textarea').inputValue(), '');
      await practice.locator('[data-case=next]').click();
      await page.waitForFunction(() => document.querySelector('[data-case=step]').textContent.includes('3/3'));
      if (id === 'source-edited') {
        await generate();
        assert.match(await practice.locator('[data-field=draft]').textContent(), /周四下午四点/);
      } else {
        await practice.locator('[data-action=run]').click();
        await page.waitForFunction(() => document.querySelector('.ra-examples [data-field=status]').textContent.includes('请补充活动地点'));
        assert.equal(await practice.locator('[data-action=insert]').isDisabled(), true);
      }
    }
    await loadCase('conditional'); await generate();
    await practice.locator('[data-action=insert]').click();
    await page.waitForFunction(() => document.querySelector('.ra-examples [data-action=insert]').disabled);
    assert.equal(await page.evaluate(() => window.testHost.sent), 0);
    assert.equal(await host.locator('textarea').inputValue(), '用户正在写的新内容');
    await practice.evaluate(el=>el.scrollTop=0);
    await practice.screenshot({path:path.join(dir,'examples-desktop.png')});
    await page.setViewportSize({width:390,height:844});
    await practice.evaluate(el=>el.scrollTop=0);
    await practice.screenshot({path:path.join(dir,'examples-mobile.png')});
    assert.equal(await practice.evaluate(el=>el.scrollWidth <= el.clientWidth+1), true);
    await practice.locator('[data-case=close]').click();
    await page.waitForFunction(() => !document.querySelector('.ra-examples').open);
    await page.click('.ra-examples-launch');
    await loadCase('web-retry');
    assert.equal(await practice.locator('[data-field=research]').isChecked(), true);
    const searchesBefore = (await (await fetch(url+'/stats')).json()).searches;
    await practice.locator('.ra-web-launch').click();
    await page.waitForFunction(() => !document.querySelector('.ra-examples [data-action=insert]').disabled);
    await practice.locator('[data-field=web-sources] summary').click();
    assert.equal(await practice.locator('[data-field=web-evidence] a').count(), 1);
    assert.match(await practice.locator('[data-field=web-evidence] a').getAttribute('href'), /^https:\/\/www.rfc-editor.org\//);
    assert.equal(await practice.locator('[data-field=web-evidence] a').getAttribute('rel'), 'noopener noreferrer');
    assert.equal((await (await fetch(url+'/stats')).json()).searches, searchesBefore + 1);
    await practice.locator('[data-case=next]').click();
    await page.waitForFunction(() => document.querySelector('[data-case=step]').textContent.includes('2/3'));
    await generate();
    assert.equal((await (await fetch(url+'/stats')).json()).searches, searchesBefore + 1);
    assert.match(await practice.locator('[data-field=web-status]').textContent(), /复用资料/);
    await practice.locator('[data-case=next]').click();
    await page.waitForFunction(() => document.querySelector('[data-case=step]').textContent.includes('3/3'));
    assert.equal(await practice.locator('[data-field=refresh-research]').isChecked(), true);
    await generate();
    assert.equal((await (await fetch(url+'/stats')).json()).searches, searchesBefore + 2);
    await page.setViewportSize({width:1080,height:1000});
    await practice.locator('[data-field=web-evidence]').scrollIntoViewIfNeeded();
    await practice.screenshot({path:path.join(dir,'research-sources.png')});
    await loadCase('style-iteration'); await generate();
    const styleFirst = requests.at(-1);
    assert.equal(await practice.locator('[data-field=variant] option').count(), 3);
    await practice.locator('[data-field=variant]').selectOption('friendly');
    const friendly = await practice.locator('[data-field=draft]').textContent();
    assert.match(friendly, /咱们/);
    await practice.locator('[data-field=mode]').selectOption('polish');
    await practice.locator('[data-action=add-points]').click();
    await practice.locator('[data-field=instruction]').fill('补充：请确认测试窗口。');
    await generate();
    const styleSecond = requests.at(-1);
    assert.equal(styleFirst.url, styleSecond.url);
    assert.equal(styleSecond.body.base_variant_id, 'friendly');
    assert.equal(styleSecond.body.draft, friendly);
    assert.ok(styleSecond.body.base_run_id);
    assert.equal(styleSecond.body.mode, 'polish');
    assert.match(await practice.locator('[data-field=draft]').textContent(), /咱们.*确认测试窗口/s);
    await practice.locator('[data-action=insert]').click();
    await page.waitForFunction(() => document.querySelector('.ra-examples textarea').value.includes('确认测试窗口'));
    await loadCase('web-polish-skip'); await generate();
    assert.equal((await (await fetch(url+'/stats')).json()).searches, searchesBefore + 2);
    assert.equal(await practice.locator('[data-field=web-sources]').isVisible(), false);
    await practice.locator('[data-case=close]').click();
    assert.deepEqual(errors, []);
    console.log(`PASS browser: widget + ${catalog.cases.length} fixtures; style selection, mode switch, add points; web toggle, references, reuse, refresh, skip; zero-call load, continuation, export, edit/recall, no send, isolation, desktop/mobile`);
  } finally { if(browser) await browser.close(); child.kill(); }
})().catch(e => { console.error(e);process.exitCode=1; });
