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
     display_state:{reduce_motion:true,edge_glow:false,high_contrast:true,depth_controls:false,edge_glow_theme:true},
     battery:{percent:45,estimated:true,volts:3.72,amps:0.95,watts:3.53,runtime_minutes:109,charging:false},
     health:{uptime_seconds:93780,gauge_ignored:2,gauge_taken:8,volts_min:3.65,
       predicted_min_volts:3.19,cutout_floor:3.25,under_floor:true},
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
 assert.match(await content('health-values'),/1 d 2 h 3 min/);
 assert.match(await content('health-values'),/2 of 8/);
 assert.match(await content('health-values'),/Measured minimum\s*3.65 V/);
 assert.match(await content('health-values'),/Predicted minimum.*?\s*3.19 V/);
 assert.match(await content('health-values'),/Cut-out threshold\s*3.25 V/);
 assert.match(await content('health-values'),/Cut-out warning\s*yes/);
 await page.evaluate(()=>render({health:{uptime_seconds:0,gauge_ignored:0,gauge_taken:8,under_floor:false}}));
 assert.match(await content('health-values'),/< 1 min/);
 assert.match(await content('health-values'),/0 of 8/);
 assert.doesNotMatch(await content('health-values'),/minimum/);
 await page.evaluate(()=>render({health:{volts_min:'private',gauge_ignored:4,gauge_taken:2}}));
 assert.equal(await page.locator('#health').isVisible(),false);
 await page.evaluate(()=>render({battery:{charging:true,runtime_minutes:18}}));
 assert.equal(await page.locator('#health-link').isVisible(),false);
 assert.equal(await page.locator('#health-values').textContent(),'');
 assert.doesNotMatch(await content("battery"),/18 min/);
 await page.evaluate(()=>render({battery:{charging:false,gauge_warning:true,runtime_minutes:23}}));
 assert.doesNotMatch(await content("battery"),/23 min/);
 await page.evaluate(()=>tick());
 assert.match(await content('gps'),/No position shared/);
 assert.equal(await page.locator('#display').isVisible(),true);
 assert.equal(await page.locator('#motion-on').getAttribute('aria-pressed'),'true');
 assert.equal(await page.locator('#glow-on').getAttribute('aria-pressed'),'false');
 assert.equal(await page.locator('#contrast-on').getAttribute('aria-pressed'),'true');
 assert.equal(await page.locator('#contrast-off').getAttribute('aria-pressed'),'false');
 const checkPrefs=async(depth,theme)=>{
   for (const [id,value] of [['depth',depth],['theme',theme]]) {
     for (const option of ['on','off']) {
       const button=page.locator('#'+id+'-'+option);
       const selected=value===(option==='on');
       assert.equal(await button.getAttribute('aria-pressed'),value===null?null:String(selected));
       assert.equal(await button.evaluate(b=>getComputedStyle(b,'::before').content.includes('✓')),selected);
     }
   }
 };
 await checkPrefs(false,true);
 for (const width of [280,320,375,480,720]) {
   await page.setViewportSize({width,height:640});
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
   assert.equal(await page.locator('.pref button').evaluateAll(buttons=>buttons.length===10 &&
     buttons.every(b=>b.offsetWidth>=44 && b.offsetHeight>=44 && b.scrollWidth<=b.clientWidth)),true);
   await page.locator('#health-link').click();
   assert.equal(await page.evaluate(()=>{
     const box=document.querySelector('#health').getBoundingClientRect();
     return box.top>=document.querySelector('.access').getBoundingClientRect().bottom && box.top<innerHeight;
   }),true);
   assert.equal(await page.evaluate(()=>[...document.querySelectorAll('nav a')].every(a=>a.offsetHeight>=44)),true);
 }
 await page.evaluate(()=>{
   window.changes=[];
   window.fetch=async(path,options)=>{
     if(options.method!=='POST')return new Promise(()=>{});
     window.changes.push([path,options.body,options.headers['X-Ops-Display']]);
     return {status:202};
   };
   document.querySelector('#contrast-off').click();
   document.querySelector('#depth-on').click();
   document.querySelector('#theme-off').click();
 });
 assert.deepEqual(await page.evaluate(()=>window.changes),[
   ['/api/display/high-contrast','false','test-only'],
   ['/api/display/depth-controls','true','test-only'],
   ['/api/display/glow-theme','false','test-only']
 ]);
 // A queued request must not change the tick before the kit reports back.
 assert.equal(await page.locator('#contrast-on').getAttribute('aria-pressed'),'true');
 await checkPrefs(false,true);
 await page.evaluate(async()=>{
   const stalled=window.fetch;
   window.fetch=async()=>({ok:true,status:200,json:async()=>({
     ok:true,window_left:90,display_grant:'test-only',health:{uptime_seconds:30},
     display_state:{depth_controls:true,edge_glow_theme:false,high_contrast:false,reduce_motion:true}
   })});
   await tick();
   window.fetch=stalled;
 });
 await checkPrefs(true,false);
 assert.equal(await page.locator('#health').isVisible(),true);
 await page.clock.fastForward(16000);
 assert.equal(await page.locator('#health').isVisible(),false);
 assert.equal(await page.locator('#health-link').isVisible(),false);
 assert.equal(await page.locator('#health-values').textContent(),'');
 assert.equal(await content('guard'),'Unavailable');
 assert.equal(await content('battery'),'Unavailable');
 assert.equal(await page.locator('#display').isVisible(),false);
 assert.equal(await page.locator('#motion-on').getAttribute('aria-pressed'),null);
 assert.equal(await page.locator('#contrast-on').getAttribute('aria-pressed'),null);
 await checkPrefs(null,null);
 await page.evaluate(()=>['contrast-on','depth-off','theme-on'].forEach(id=>$(id).click()));
 assert.equal(await page.evaluate(()=>window.changes.length),3);
 // Advance each clock independently, without timer callbacks between a wake and the first tap.
 const scenarios=await page.evaluate(async()=>{
   let wall=100000,mono=10000,left=120,delay=0,sends=0;
   Date.now=()=>wall;
   Object.defineProperty(performance,'now',{value:()=>mono});
   window.fetch=async(path,options)=>{
     if(options.method==='POST'){sends++;return {status:202};}
     return {ok:true,status:200,json:async()=>{
       wall-=delay;mono+=delay;
       return {ok:true,window_left:left,display_grant:'fixture',display_state:{edge_glow:true,depth_controls:true,edge_glow_theme:false}};
     }};
   };
   const state=()=>[$('left').textContent,$('display').hidden,$('access-mode').textContent,
     $('glow-on').getAttribute('aria-pressed'),sends];
   await tick();
   mono+=3000;wall-=60000;countdown();
   const rollback=state();
   mono+=13000;window.dispatchEvent(new Event('pageshow'));
   const stale=state();
   await tick();
   wall+=16000;
   document.dispatchEvent(new Event('visibilitychange'));
   const sleep=state();
   left=4;
   await tick();
   mono+=4100;wall-=30000;
   $('depth-off').click();
   $('theme-on').click();
   $('glow-off').click();
   const expiredTicks=document.querySelectorAll('.pref [aria-pressed]').length;
   const expired=state();
   left=120;delay=16000;
   await tick();
   const late=state();
   delay=0;
   await tick();
   const recovered=state();
   window.fetch=async()=>{mono+=16000;wall-=30000;return {status:202};};
   await changeDisplay('/api/display/edge-glow',false);
   return {expiredTicks,rollback,stale,sleep,expired,late,recovered,afterReply:state(),message:$('requested').textContent};
 });
 const unavailable=['Waiting for fresh status',true,'Read only',null,0];
 assert.deepEqual(scenarios.rollback,['Closes in 1:57',false,'Kit display enabled','true',0]);
 assert.deepEqual(scenarios.stale,unavailable);
 assert.deepEqual(scenarios.sleep,unavailable);
 assert.equal(scenarios.expiredTicks,0);
 assert.deepEqual(scenarios.expired,['Access expired',true,'Read only',null,0]);
 assert.deepEqual(scenarios.late,unavailable);
 assert.deepEqual(scenarios.recovered,['Closes in 2:00',false,'Kit display enabled','true',0]);
 assert.deepEqual(scenarios.afterReply,unavailable);
 assert.equal(scenarios.message,'');
 assert.deepEqual(errors,[]);
 console.log('Offline Chromium: 5 widths, display requests and confirmed ticks, Health navigation, load and runtime, clock rollback, sleep, stale replies and permission expiry passed');
 } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exit(1)});
