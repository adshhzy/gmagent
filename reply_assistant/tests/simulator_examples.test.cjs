// Full existing simulator page, isolated temporary GM database and loopback port.
const {chromium} = require('playwright');
const {spawn} = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
(async()=>{
  const runtime = path.resolve('reply_assistant/.runtime'); fs.mkdirSync(runtime,{recursive:true});
  const dir = fs.mkdtempSync(path.join(runtime,'simulator-examples-'));
  const child = spawn(process.env.REPLY_TEST_PYTHON || 'python',['-m','reply_assistant.tests.browser_host'],{
    windowsHide:true,stdio:['ignore','pipe','pipe'],env:{...process.env,
      REPLY_TEST_REAL_HOST:'1',GM_AGENT_ENV_FILE:path.join(dir,'absent.env'),GM_AGENT_DB_PATH:path.join(dir,'test.sqlite3'),
      GM_AGENT_ENVIRONMENT:'development',GM_AGENT_FORCE_MOCK:'true',GM_GROUP_FORMATION_LLM_ENABLED:'false',
      GM_GROUP_PROVISIONING_ASYNC_ENABLED:'false',GM_AGENT_ASYNC_PROCESSING_ENABLED:'false',REPLY_ASSIST_DB:':memory:',REPLY_ASSIST_ENABLED:'true'}});
  let browser;
  try {
    const url=await new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>reject(new Error('host startup timed out')),20000);
      child.stdout.on('data',b=>{const match=b.toString().match(/http:\/\/127\.0\.0\.1:\d+/);if(match){clearTimeout(timer);resolve(match[0]);}});
      child.stderr.on('data',b=>process.stderr.write(b));
      child.once('exit',code=>{clearTimeout(timer);reject(new Error('host exited '+code));});
    });
    browser=await chromium.launch({headless:true,...(process.env.REPLY_TEST_BROWSER?{executablePath:process.env.REPLY_TEST_BROWSER}:{})});
    const page=await browser.newPage({viewport:{width:1360,height:1000}});
    const errors=[]; page.on('pageerror',e=>errors.push(e.message));
    await page.goto(url+'/chat-simulator');
    await page.locator('.ra-examples-launch').click();
    const dialog=page.locator('.ra-examples');
    await dialog.locator('[data-case=select]').selectOption('conditional');
    await dialog.locator('[data-case=load]').click();
    await page.waitForFunction(()=>document.querySelector('[data-case=step]').textContent.includes('01 有条件'));
    assert.equal((await(await fetch(url+'/reply-test-stats')).json()).calls,0);
    const gmMutations=[];
    page.on('request',r=>{if(r.method()==='POST'&&new URL(r.url()).pathname.startsWith('/api/'))gmMutations.push(r.url());});
    await dialog.locator('[data-action=run]').click();
    await page.waitForFunction(()=>!document.querySelector('.ra-examples [data-action=insert]').disabled);
    await dialog.locator('[data-action=insert]').click();
    await page.waitForFunction(()=>document.querySelector('.ra-examples [data-action=insert]').disabled);
    assert.equal((await(await fetch(url+'/reply-test-stats')).json()).calls,2);
    await dialog.locator('[data-case=select]').selectOption('web-retry');
    await dialog.locator('[data-case=load]').click();
    await page.waitForFunction(()=>document.querySelector('[data-case=step]').textContent.includes('11 查官方'));
    assert.equal((await(await fetch(url+'/reply-test-stats')).json()).searches,0);
    await dialog.locator('[data-action=run]').click();
    await page.waitForFunction(()=>!document.querySelector('.ra-examples [data-action=insert]').disabled);
    await dialog.locator('[data-field=web-sources] summary').click();
    assert.equal(await dialog.locator('[data-field=web-evidence] a').count(),1);
    assert.equal((await(await fetch(url+'/reply-test-stats')).json()).searches,1);
    assert.deepEqual(gmMutations,[]);
    assert.deepEqual(errors,[]);
    await dialog.evaluate(el=>el.scrollTop=0);
    await page.screenshot({path:path.join(runtime,'simulator-examples.png'),fullPage:true});
    console.log('PASS full /chat-simulator: case load, mounted API, generate, insert, web research citations, zero GM mutation');
  } finally {if(browser)await browser.close();child.kill();}
})().catch(e=>{console.error(e);process.exitCode=1;});
