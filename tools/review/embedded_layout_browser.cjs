// SPDX-License-Identifier: Apache-2.0
// Player component regression. The auto-sizing parent is a test fixture, not Reporter code.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const base=process.argv[2];
if(!base || !['127.0.0.1','localhost'].includes(new URL(base).hostname)) throw Error('Pass the loopback URL of a generated recorded-replay preview');
(async()=>{
 const browser=await chromium.launch({executablePath:'/usr/bin/chromium',headless:true,args:['--no-sandbox']});
 for(const width of [390,1280]) {
  const page=await browser.newPage({viewport:{width,height:844},isMobile:width===390,hasTouch:true});
  await page.goto(base);
  const href=await page.getByRole('link',{name:'Open replay',exact:true}).getAttribute('href');
  await page.getByRole('link',{name:'Open replay',exact:true}).click();
  await page.waitForSelector('main:not([hidden])');
  const csp=await page.locator('meta[http-equiv="Content-Security-Policy"]').getAttribute('content');
  await page.locator('summary').filter({hasText:'Input identity'}).click();
  assert.equal(await page.locator('#identity').evaluate(e=>getComputedStyle(e).maxHeight),'420px');
  assert.equal(await page.locator('html').evaluate(e=>e.classList.contains('embedded')),false);
  const host=new URL('embed-fixture.html',base).href;
  // Test-only generic same-origin auto-size host. It never edits child styles or permissions.
  await page.route(host,route=>route.fulfill({contentType:'text/html',body:`<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><style>body{margin:16px}iframe{display:block;width:100%;box-sizing:border-box;border:1px solid #bcc}</style><h1>Generic report host fixture</h1><iframe title="Recorded replay" sandbox="allow-scripts allow-same-origin"></iframe><a href="data/health.json">Recorded data</a><script>
  const f=document.querySelector('iframe');let observer;
  f.addEventListener('load',()=>{observer?.disconnect();const b=f.contentDocument.body;observer=new ResizeObserver(()=>{const h=Math.ceil(b.getBoundingClientRect().height);if(h>0&&h<100000)f.style.height=(h+2)+'px';});observer.observe(b);});
  f.src=${JSON.stringify(href)};
  </script>`}));
  await page.goto(host);
  const iframe=page.locator('iframe');const frame=await (await iframe.elementHandle()).contentFrame();
  await frame.waitForSelector('main:not([hidden])');
  assert.equal(await frame.locator('meta[http-equiv="Content-Security-Policy"]').getAttribute('content'),csp);
  assert.equal(await iframe.getAttribute('sandbox'),'allow-scripts allow-same-origin');
  await frame.locator('summary').filter({hasText:'Input identity'}).click();
  await frame.locator('details').evaluateAll(nodes=>nodes.forEach(n=>n.open=true));
  await page.waitForTimeout(150);
  assert.equal(await frame.locator('#identity').evaluate(e=>getComputedStyle(e).maxHeight),'none');
  assert.deepEqual(await frame.evaluate(()=>Array.from(document.querySelectorAll('*')).filter(e=>e.getClientRects().length&&['auto','scroll'].includes(getComputedStyle(e).overflowY)&&e.scrollHeight>e.clientHeight+1).map(e=>e.id)),[]);
  const timeline=frame.locator('#timeline');await timeline.scrollIntoViewIfNeeded();
  const before=await timeline.inputValue(),box=await timeline.boundingBox();const cdp=await page.context().newCDPSession(page);
  for(const [type,x] of [['touchStart',box.x+box.width*.3],['touchMove',box.x+box.width*.7],['touchEnd',0]]) await cdp.send('Input.dispatchTouchEvent',{type,touchPoints:type==='touchEnd'?[]:[{x,y:box.y+box.height/2}]});
  const after=await timeline.inputValue();assert.notEqual(after,before);
  await timeline.focus();await page.keyboard.press('ArrowRight');assert.equal(Number(await timeline.inputValue()),Number(after)+1);
  const identity=frame.locator('#identity');await identity.scrollIntoViewIfNeeded();
  const bounds=await identity.boundingBox();const x=bounds.x+bounds.width*.7,y=550;
  const parentBefore=await page.evaluate(()=>scrollY);
  await cdp.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x,y}]});
  for(let d=30;d<=180;d+=30)await cdp.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x,y:y-d}]});
  await cdp.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});await page.waitForTimeout(250);
  const parentAfter=await page.evaluate(()=>scrollY);assert(parentAfter>parentBefore);
  assert.equal(await frame.evaluate(()=>scrollY),0);assert.equal(await identity.evaluate(e=>e.scrollTop),0);
  assert.equal(await frame.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  await page.getByRole('link',{name:'Recorded data',exact:true}).scrollIntoViewIfNeeded();
  const raw=await page.request.get(new URL('data/health.json',base).href);assert.equal(raw.status(),200);
  console.log(JSON.stringify({width,touchBefore:before,touchAfter:after,keyboardNext:true,parentBefore,parentAfter,innerScroll:0,standaloneCap:420,cspUnchanged:true,rawStatus:raw.status()}));
  await page.close();
 }
 await browser.close();
})().catch(e=>{console.error(e);process.exit(1)});
