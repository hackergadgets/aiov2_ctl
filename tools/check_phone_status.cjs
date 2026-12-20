// Optional offline smoke test. Run node tools/check_phone_status.cjs from the repo root with Playwright and Chromium installed.
const {chromium}=require('playwright');
const assert=require('node:assert/strict'), fs=require('fs');
(async()=>{
 const browser=await chromium.launch({headless:true});
 try {
 const page=await browser.newPage({viewport:{width:320,height:640}});
 const errors=[]; page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/*',r=>r.abort());
 await page.clock.install({time:new Date('2026-12-19T20:00:00Z')});
 await page.setContent(fs.readFileSync('ops_gui/web/index.html','utf8').replace(/<link [^>]+>|<script.*?<\/script>/g,''));
 await page.addStyleTag({path:'ops_gui/web/phone.css'});
 await page.evaluate(()=>{
   window.fetch=async()=>({ok:true,status:200,json:async()=>({
     ok:true,window_left:120,display_grant:'test-only',
     display_state:{reduce_motion:true,edge_glow:false},
     battery:{percent:45,estimated:true,volts:3.72,amps:0.95,watts:3.53,runtime_minutes:109,charging:false},
     guard:{reading:true,warning:'low',load_shed:false,safe_shutdown:true},
     supply:{undervoltage_now:false,undervoltage_since_boot:true},rails:{USB:true,GPS:false}
   })});
 });
 await page.addScriptTag({path:'ops_gui/web/phone.js'});
 const content=async id=>await page.locator('#'+id).innerText();
 assert.match(await content('battery'),/Estimated charge/);
 assert.match(await content('battery'),/1 h 49 min/);
 assert.match(await content('battery'),/0.95 A/);
 assert.match(await content('guard'),/Low/);
 await page.evaluate(()=>render({battery:{charging:true,runtime_minutes:18}}));
 assert.doesNotMatch(await content("battery"),/18 min/);
 await page.evaluate(()=>render({battery:{charging:false,gauge_warning:true,runtime_minutes:23}}));
 assert.doesNotMatch(await content("battery"),/23 min/);
 await page.evaluate(()=>tick());
 assert.match(await content('gps'),/No position shared/);
 assert.equal(await page.locator('#display').isVisible(),true);
 assert.equal(await page.locator('#motion-on').getAttribute('aria-pressed'),'true');
 assert.equal(await page.locator('#glow-on').getAttribute('aria-pressed'),'false');
 for (const width of [320,375,480,720]) {
   await page.setViewportSize({width,height:640});
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
 }
 await page.evaluate(()=>{window.fetch=()=>new Promise(()=>{});});
 await page.clock.fastForward(16000);
 assert.equal(await content('guard'),'Unavailable');
 assert.equal(await content('battery'),'Unavailable');
 assert.equal(await page.locator('#display').isVisible(),false);
 assert.equal(await page.locator('#motion-on').getAttribute('aria-pressed'),null);
 assert.deepEqual(errors,[]);
 console.log('Offline Chromium: 4 widths, load and runtime, stale status and permission expiry passed');
 } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exit(1)});
