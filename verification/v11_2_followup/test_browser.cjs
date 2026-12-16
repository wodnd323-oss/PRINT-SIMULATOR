const {chromium}=require('playwright');
const fs=require('fs'),path=require('path'),assert=require('assert/strict'),cp=require('child_process');
const app=path.resolve(process.argv[2]),out=path.resolve(process.argv[3]);fs.mkdirSync(out,{recursive:true});
const python=path.join(app,'runtime/python/python.exe'),fixture=path.join(out,'target.png');
cp.execFileSync(python,['-c', "from PIL import Image; import sys; im=Image.new('RGB',(200,100),(10,20,30));im.paste((210,220,230),(100,0,200,100));im.save(sys.argv[1])",fixture]);
const delay=ms=>new Promise(r=>setTimeout(r,ms));
const startupId=require('crypto').randomBytes(16).toString('hex');
const server=cp.spawn(python,[path.join(app,'background_server.py'),'--no-open','--port','0','--startup-id',startupId],{cwd:app,env:{...process.env,PYTHONDONTWRITEBYTECODE:'1'}});
let logs='';server.stdout.on('data',b=>logs+=b);server.stderr.on('data',b=>logs+=b);
let browser,report={passed:[],all_pass:false};
async function main(){
 let url;for(let n=0;n<120;n++){const logFile=path.join(app,'state','startup_'+startupId+'.log');if(fs.existsSync(logFile))logs=fs.readFileSync(logFile,'utf8');const m=logs.match(/LOCAL_URL (http:\/\/[^\s]+)/);if(m){url=m[1];break;}if(server.exitCode!==null)throw Error(logs);await delay(250);}
 assert(url,'Server startup');
 browser=await chromium.launch({headless:true});const page=await browser.newPage({viewport:{width:1500,height:1000}});
 const scriptErrors=[];page.on('pageerror',err=>scriptErrors.push(String(err)));
 await page.goto(url);await page.waitForFunction(()=>state.preview&&!state.busy);
 await page.locator('#inverseDialogBtn').click();await page.locator('#targetImageInput').setInputFiles(fixture);
 await page.waitForFunction(()=>gradientState.image&&!gradientState.uploading);await page.locator('#targetImageTool').selectOption('color');
 let calls=0,release;const gate=new Promise(r=>release=r);
 await page.route('**/api/inverse',async route=>{const number=++calls;const response=await route.fetch();if(number===1)await gate;await route.fulfill({response});});
 await page.locator('#targetImageCanvas').click({position:{x:10,y:20}});
 for(let n=0;n<100&&calls<1;n++)await delay(20);assert.equal(calls,1);
 await page.locator('#targetImageCanvas').click({position:{x:150,y:20}});
 await page.waitForFunction(()=>$('inverseHex').value.toLowerCase()==='#d2dce6');
 assert.equal(calls,1);release();
 await page.waitForFunction(()=>state.inverse&&state.inverse.target_rgb.join(',')==='210,220,230');
 assert.equal(calls,2);
 assert.equal(await page.locator('#inverseHex').inputValue(),'#d2dce6');
 assert.deepEqual(await page.evaluate(()=>state.inverse.target_rgb),[210,220,230]);
 report.passed.push('UI-04 real canvas clicks and delayed inverse response');
 await page.screenshot({path:path.join(out,'latest-target.png'),fullPage:true});await page.unroute('**/api/inverse');
 // Hold one Windows response while 19 more real HEX edits reach the same control.
 let burstCalls=0,releaseBurst;
 const burstGate=new Promise(r=>releaseBurst=r);
 await page.route('**/api/inverse',async route=>{const n=++burstCalls;const result=await route.fetch();if(n===1)await burstGate;await route.fulfill({response:result});});
 await page.locator('#inverseHex').fill('#000000');
 for(let n=0;n<100&&!burstCalls;n++)await delay(20);assert.equal(burstCalls,1);
 for(let n=1;n<20;n++)await page.locator('#inverseHex').fill('#0000'+n.toString(16).padStart(2,'0'));
 assert.equal(burstCalls,1);releaseBurst();
 await page.waitForFunction(()=>state.inverse?.target_rgb.join(',')==='0,0,19');assert.equal(burstCalls,2);
 await page.unroute('**/api/inverse');report.passed.push('20 HEX edits issue exactly two Windows inverse jobs');
 // Delay a real canvas sample, then type a different target before the sample returns.
 let pickSeen=false,releaseSample,completedSample;
 const sampleGate=new Promise(r=>releaseSample=r),sampleDone=new Promise(r=>completedSample=r);
 await page.route('**/api/pick',async route=>{const response=await route.fetch();pickSeen=true;await sampleGate;await route.fulfill({response});completedSample();});
 await page.evaluate(()=>{const el=$('targetImageCanvas'),pick=el.onpointerdown;el.onpointerdown=function(event){window.lastSample=pick.call(this,event);return window.lastSample;};});
 await page.locator('#targetImageCanvas').click({position:{x:10,y:20}});
 for(let n=0;n<100&&!pickSeen;n++)await delay(20);assert(pickSeen);
 await page.locator('#inverseHex').fill('#ABCDEF');
 await page.waitForFunction(()=>state.inverse?.target_rgb.join(',')==='171,205,239');
 releaseSample();await sampleDone;await page.evaluate(()=>window.lastSample);
 await page.waitForFunction(()=>state.inverse?.target_rgb.join(',')==='171,205,239');
 assert.equal(await page.locator('#inverseHex').inputValue(),'#ABCDEF');
 await page.unroute('**/api/pick');report.passed.push('Typed target supersedes a delayed real canvas sample');
 await page.locator('#closeInverse').click();
 // Exercise the real image paste event and viewer controls on the imported image.
 const png=fs.readFileSync(fixture).toString('base64');
 await page.evaluate(encoded=>{
  const bytes=Uint8Array.from(atob(encoded),c=>c.charCodeAt(0));
  const transfer=new DataTransfer();transfer.items.add(new File([bytes],'case7-sample.png',{type:'image/png'}));
  document.body.dispatchEvent(new ClipboardEvent('paste',{clipboardData:transfer,bubbles:true,cancelable:true}));
 },png);
 await page.waitForFunction(()=>$('pasteImageMessage').textContent.includes('완료')&&!state.busy&&state.current?.kind==='rgb');
 await page.waitForFunction(()=>$('beforeImage').naturalWidth>0);
 await page.locator('#viewerZoomIn').click();
 assert.equal(await page.locator('#zoomSelect').inputValue()==='fit',false);
 await page.locator('#viewerFit').click();
 assert.equal(await page.locator('#zoomSelect').inputValue(),'fit');
 report.passed.push('Clipboard image paste event imports a PNG; zoom and fit use the real viewer');
 // A pending color pick must not cross source navigation.
 await page.locator('#rgbInput').setInputFiles(fixture);await page.waitForFunction(()=>!state.busy&&state.current?.kind==='rgb');
 await page.locator('#calibrationPanel > summary').click();await page.locator('#pickMode').check();
 let oldPick,releasePick;const pickGate=new Promise(r=>releasePick=r);
 await page.route('**/api/pick',async route=>{oldPick=true;const response=await route.fetch();await pickGate;await route.fulfill({response});});
 await page.locator('#beforeImage').click({position:{x:20,y:20}});
 for(let n=0;n<100&&!oldPick;n++)await delay(20);assert(oldPick);
 const other=await page.evaluate(()=>state.catalog.cases.find(c=>c.id!==state.current.id).id);
 await page.locator('#caseSelect').selectOption(other);releasePick();
 await page.waitForFunction(()=>!state.busy);await delay(300);
 assert.equal(await page.evaluate(()=>state.sourcePick),null);
 report.passed.push('UI-01 real source switch discards old pick');await page.unroute('**/api/pick');
 // Save a valid point and reject a color/provenance mismatch on the actual server.
 const provenance=await page.evaluate(async()=>{
  const asset=currentPage().source;
  state.sourcePick=await request('/api/pick',{payload:{asset,x:20,y:20}});
  state.targetPick=await request('/api/pick',{payload:{asset:state.photo,x:20,y:20}});
  await $('addAnchor').onclick();
  const saved=await request('/api/model'),anchor=saved.anchors.at(-1);
  if(anchor.reference_asset!==asset||anchor.photo_asset!==state.photo||anchor.sample_method!=='median7x7_srgb_v1')throw Error('Saved provenance mismatch');
  const bad=JSON.parse(JSON.stringify(saved));bad.anchors.at(-1).source_rgb[0]=(bad.anchors.at(-1).source_rgb[0]+1)%256;
  let rejected=false;try{await request('/api/calibration',{payload:bad});}catch(e){rejected=true;}
  const after=await request('/api/model');
  return {rejected,unchanged:JSON.stringify(saved)===JSON.stringify(after)};
 });
 assert(provenance.rejected&&provenance.unchanged);
 report.passed.push('UI-01 valid sample saved with provenance; tampered RGB rejected');
 // Sequential network writer persists latest choices, including after reload.
 let saves=0,releaseSave;const saveGate=new Promise(r=>releaseSave=r);
 await page.route('**/api/calibration',async route=>{const n=++saves;const response=await route.fetch();if(n===1)await saveGate;await route.fulfill({response});});
 const boxes=page.locator('#anchorRows input[type=checkbox]');
 await boxes.nth(0).uncheck();await boxes.nth(1).uncheck();await delay(100);assert.equal(saves,1);releaseSave();
 await page.waitForFunction(()=>!state.busy&&state.calibration.anchors.slice(0,2).every(a=>a.enabled===false));
 for(let n=0;n<100&&saves<2;n++)await delay(20);assert.equal(saves,2);
 await page.evaluate(()=>state.calibrationQueue);await page.reload();await page.waitForFunction(()=>state.preview&&!state.busy);
 assert.deepEqual(await page.evaluate(()=>state.calibration.anchors.slice(0,2).map(a=>a.enabled)),[false,false]);
 await page.locator('#calibrationPanel > summary').click();report.passed.push('UI-02 real server and reload preserve last toggles');await page.unroute('**/api/calibration');
 // Real 129-point HTTP rejection rolls client back; an existing point remains editable.
 await page.evaluate(async()=>{
  const anchor=state.calibration.anchors[0];state.calibration.anchors=Array.from({length:128},(_,i)=>({...anchor,id:'browser_'+i,enabled:true}));
  if(!await saveCalibration())throw Error('128 save failed');
  state.calibration.anchors.push({...anchor,id:'overflow'});
  if(await saveCalibration())throw Error('129 unexpectedly accepted');
 });
 assert.equal(await page.evaluate(()=>state.calibration.anchors.length),128);
 await page.locator('#anchorRows input[type=checkbox]').nth(0).uncheck();await page.evaluate(()=>state.calibrationQueue);
 const persisted=await page.evaluate(()=>request('/api/model'));assert.equal(persisted.anchors.length,128);assert.equal(persisted.anchors[0].enabled,false);
 await page.reload();await page.waitForFunction(()=>state.preview&&!state.busy);assert.equal(await page.evaluate(()=>state.calibration.anchors.length),128);
 report.passed.push('UI-03 server rejection rollback, edit and reload');
 await page.screenshot({path:path.join(out,'calibration-after-rejection.png'),fullPage:true});
 assert.deepEqual(scriptErrors,[]);
 report.all_pass=true;
}
main().catch(e=>{report.error=e.stack;process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();server.kill();fs.writeFileSync(path.join(out,'browser.json'),JSON.stringify(report,null,2));fs.writeFileSync(path.join(out,'server.log'),logs);console.log(JSON.stringify(report));});
