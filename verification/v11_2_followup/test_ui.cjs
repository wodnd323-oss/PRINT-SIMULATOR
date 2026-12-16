// Fresh review of the released V11.2 functions. DOM and I/O are controlled;
// production scripts are read verbatim, with only the automatic init call omitted.
const fs=require('fs'),path=require('path'),vm=require('vm'),crypto=require('crypto'),assert=require('assert/strict');
const {File}=require('buffer');
const OUT=__dirname,APP=path.resolve(process.env.HARDYS_APP||path.join(OUT,'../released_app'));
const names=['web/viewer.js','web/gradient.js','web/gradient_compare.js','web/clipboard.js','web/app.js'];
const sources=Object.fromEntries(names.map(n=>[n,fs.readFileSync(path.join(APP,n),'utf8')]));
const report={review:'Published V11.2 UI state/contracts, independent controlled-response execution',environment:{node:process.version,platform:process.platform,browser_used:false},source_sha256:Object.fromEntries(names.map(n=>[n,crypto.createHash('sha256').update(fs.readFileSync(path.join(APP,n))).digest('hex')])),checks:[],findings:[]};
const clone=x=>JSON.parse(JSON.stringify(x));
function deferred(){let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return{promise,resolve,reject};}
function record(name,passed,evidence){report.checks.push({name,passed:!!passed,evidence});assert(passed,name);}
function finding(id,severity,title,evidence,source){report.findings.push({id,severity,title,evidence,source});}

function harness(){
  const nodes=new Map(),requests=[],jobs=[],downloads=[],fetches=[],saved=[];
  class Element{
    constructor(id=''){this.id=id;this.value='';this.textContent='';this.style={};this.dataset={};this.children=[];this.options=[];this.listeners={};this.open=false;this.hidden=false;this.disabled=false;this.checked=false;this.naturalWidth=200;this.naturalHeight=100;this.clientWidth=500;this.clientHeight=300;this.scrollLeft=0;this.scrollTop=0;this.scrollWidth=500;this.scrollHeight=300;this.rect={left:0,top:0,width:200,height:100};this.classes=new Set();this.classList={add:x=>this.classes.add(x),remove:x=>this.classes.delete(x),contains:x=>this.classes.has(x),toggle:(x,on)=>{if(on===undefined)on=!this.classes.has(x);on?this.classes.add(x):this.classes.delete(x);}};}
    append(...items){items.forEach(x=>{if(x&&typeof x==='object')x.parentElement=this;this.children.push(x);});}
    prepend(...items){this.children.unshift(...items);}
    replaceChildren(...items){this.children=[];this.options=[];this.append(...items);}
    add(option){this.options.push(option);this.append(option);}
    addEventListener(name,fn){(this.listeners[name]??=[]).push(fn);}
    async emit(name,event={}){event.currentTarget??=this;event.target??=this;event.preventDefault??=()=>{};if(this['on'+name])await this['on'+name](event);for(const fn of this.listeners[name]||[])await fn(event);}
    showModal(){this.open=true;} close(){this.open=false;for(const fn of this.listeners.close||[])fn({target:this});}
    setAttribute(k,v){this[k]=v;} getAttribute(k){return this[k]??null;}
    hasAttribute(k){return this[k]!=null;} removeAttribute(k){delete this[k];}
    getBoundingClientRect(){return this.rect;}
    querySelector(sel){return sel==='img'?this.children.find(x=>x instanceof Element):this.options.find(x=>x.dataset.custom);}
    closest(){return this.textField?this:null;} select(){} scrollIntoView(){} setPointerCapture(){}
    getContext(){return new Proxy({}, {get:()=>()=>{}});} click(){return this.onclick?.();}
  }
  const $=id=>{if(!nodes.has(id))nodes.set(id,new Element(id));return nodes.get(id);};
  const document={getElementById:$,createElement:tag=>new Element(tag),createTextNode:text=>text,querySelector:selector=>$(selector),querySelectorAll:selector=>selector==='dialog[open]'?[...nodes.values()].filter(n=>n.id.endsWith('Dialog')&&n.open):[],addEventListener(){},fullscreenElement:null};
  const window={innerHeight:900,HARDYS_TOKEN:'test-token',addEventListener(){},location:{reload(){}},open(){}};
  const ctx={document,window,Element,File,Blob,console,URL,JSON,Math,Number,String,Error,TypeError,Array,Date,Promise,Uint8Array,AbortController,setTimeout,clearTimeout,navigator:{},requestAnimationFrame:fn=>fn(),getComputedStyle:()=>({paddingLeft:'0',paddingRight:'0',paddingTop:'0',paddingBottom:'0'}),Option:function(text='',value=''){const x=new Element('option');x.textContent=text;x.value=value;return x;}};
  vm.createContext(ctx);
  for(const n of names)vm.runInContext(n==='web/app.js'?sources[n].replace(/\binit\(\);\s*$/,''):sources[n],ctx,{filename:n});
  vm.runInContext('globalThis.auditState=state;globalThis.auditGradient=gradientState;globalThis.auditClipboard=clipboardState;',ctx);
  const state=ctx.auditState,g=ctx.auditGradient;
  const cases=['A','B'].map(id=>({id,name:'case '+id,kind:'rgb',pages:[{source:'assets/'+id+'_source.png',relative:'assets/'+id+'_proof.png',TAC300:'assets/'+id+'_gamut.png'}]}));
  state.catalog={cases};state.current=cases[0];state.calibration={pipeline:'source_srgb_photo_v11',schema_version:11,anchors:[{id:'a',label:'a',group:'g',enabled:true,source_rgb:[18,121,141],target_rgb:[20,110,120]},{id:'b',label:'b',group:'g',enabled:true,source_rgb:[224,186,124],target_rgb:[210,180,120]}]};state.photo='assets/photoA.png';
  $('strength').value='100';$('strengthValue').textContent='100%';$('viewSelect').value='matched';$('viewSelect').options=[{},{},{},{}];$('inverseMode').value='photo';$('inverseTac').value='300';$('inverseHex').value='#123456';$('colorMode').value='photo';$('hexInput').value='#00B941';$('pickMode').checked=true;$('zoomSelect').value='fit';
  for(const side of ['before','after'])$(side+'Stage').append($(side+'Image'));
  for(const side of ['Target','Output'])$('gradientCompare'+side).parentElement=$('gradientCompare'+(side==='Target'?'Before':'After')+'Stage');
  const preview=(asset,strength=1)=>({matched:'exports/'+asset.replace(/\W/g,'_')+'_matched.png',range:'exports/range.png',statistics:{strength,near_reference_percent:10,transition_percent:20,unsupported_percent:70,reference_support:{chromatic_samples:1}},export_name:'output.png'});
  let autoPreview=true;
  ctx.request=(route,options={})=>{const d=deferred(),row={route,payload:options.payload===undefined?undefined:clone(options.payload),...d};requests.push(row);if(route==='/api/preview'&&autoPreview){const job='auto-'+requests.length;row.resolve({job});jobs.push({job,auto:preview(row.payload.asset,row.payload.strength)});}return row.promise;};
  ctx.waitJob=id=>{const existing=jobs.find(x=>x.job===id);if(existing?.auto)return Promise.resolve(existing.auto);const d=deferred();jobs.push({job:id,...d});return d.promise;};
  ctx.fetch=async url=>{fetches.push(url);return{ok:true,blob:async()=>new Blob([url])};};
  ctx.saveBlob=async(blob,name,mime)=>downloads.push({name,mime,content:await blob.text()});
  ctx.bind();
  return{ctx,$,nodes,state,g,requests,jobs,downloads,fetches,saved,preview,setAutoPreview:x=>{autoPreview=x;},Element};
}
const tick=()=>new Promise(resolve=>setImmediate(resolve));
function inverseResult(rgb=[18,52,86]){return{target_rgb:rgb,rgb_result:{input_rgb:rgb,predicted_rgb:rgb,cmyk:[10,20,30,40],delta_e76:0,total_ink_percent:100,reference_support:{chromatic_samples:1,near_samples:1}},cmyk_result:{input_rgb:rgb,predicted_rgb:rgb,cmyk:[10,20,30,40],delta_e76:0,total_ink_percent:100,reference_support:{chromatic_samples:1,near_samples:1}},assessment:'close',model_mode:'photo',strength:1,tac_limit:300,input_cmyk_profile:'GRACoL2013_CRPC6.icc',calibration_sha256:'snapshot'};}
function gradientResult(){const rec=(n,color)=>({stops:Array.from({length:n},(_,i)=>({position_percent:i*100/(n-1),input_rgb:color,target_rgb:color,predicted_rgb:color,delta_e76:0})),mean_delta_e76:n===3?1:10,max_delta_e76:n===3?2:20,max_ink_percent:150,input_preview:'exports/'+n+'_input.png',predicted_preview:'exports/'+n+'_predicted.png',reference_support:{total_samples:33,neutral_samples:0,chromatic_samples:33,near_samples:n===3?33:0,transition_samples:0,extrapolated_samples:n===3?0:33,near_percent:n===3?100:0,transition_percent:0,extrapolated_percent:n===3?0:100,neutral_chroma_max:16,near_delta_e76_max:12,extrapolated_delta_e76_min:26}});return{analysis:{selection:'line',direction:'p1 to p2',style:'selected line',css_angle:null,source_points:[[11,15],[180,60]],source_points_normalized:[[11/199,15/99],[180/199,60/99]],source_image_size:[200,100],source_line_css_angle:104.9,preview_css_angle:90,spatial_residual_delta_e76:0},two_stop:rec(2,[10,20,30]),three_stop:rec(3,[50,60,70]),target_preview:'assets/target.png',model_mode:'photo',strength:1,tac_limit:300,input_cmyk_profile:'GRACoL2013_CRPC6.icc',icc_gamut_warning_percent:0,note:'fixture'};}


async function main(){
  // Latest image pick and latest inverse each supersede their predecessor.
  {
    const h=harness();h.g.asset='assets/target.png';h.g.image={naturalWidth:200,naturalHeight:100};h.$('targetImageTool').value='color';
    const canvas=h.$('targetImageCanvas');
    const first=canvas.onpointerdown({clientX:10,clientY:10});
    h.requests[0].resolve({rgb:[10,20,30],xy:[10,10]});await tick();
    const old=h.requests.find(x=>x.route==='/api/inverse');old.resolve({job:'old'});await tick();
    const second=canvas.onpointerdown({clientX:150,clientY:60});
    h.requests.filter(x=>x.route==='/api/pick').at(-1).resolve({rgb:[210,220,230],xy:[150,60]});await tick();
    assert.equal(h.requests.filter(x=>x.route==='/api/inverse').length,1);
    h.jobs.find(x=>x.job==='old').resolve(inverseResult([10,20,30]));await first;await tick();
    const latest=h.requests.filter(x=>x.route==='/api/inverse').at(-1);assert.notEqual(latest,old);
    latest.resolve({job:'new'});await tick();h.jobs.find(x=>x.job==='new').resolve(inverseResult([210,220,230]));await second;
    record('UI-04_latest_inverse',h.$('inverseHex').value==='#d2dce6'&&JSON.stringify(h.state.inverse.target_rgb)==='[210,220,230]'&&!h.$('inverseResult').hidden);
  }
  {
    const h=harness(),first=h.ctx.pick({currentTarget:h.$('beforeImage'),clientX:20,clientY:10},'source'),req=h.requests.at(-1);
    await h.ctx.selectCase('B');req.resolve({rgb:[7,8,9],xy:[20,10]});await first;
    record('UI-01_old_file_pick_ignored',h.state.sourcePick===null);
    const a=h.ctx.pick({currentTarget:h.$('beforeImage'),clientX:10,clientY:10},'source'),r1=h.requests.at(-1);
    const b=h.ctx.pick({currentTarget:h.$('beforeImage'),clientX:150,clientY:60},'source'),r2=h.requests.at(-1);
    r2.resolve({rgb:[150,60,1],xy:[150,60]});await b;r1.resolve({rgb:[10,10,1],xy:[10,10]});await a;
    record('UI-01_latest_pick_and_provenance',h.state.sourcePick.xy[0]===150&&h.state.sourcePick.asset==='assets/B_source.png');
    h.state.targetPick={rgb:[1,2,3],xy:[1,2],asset:'assets/old_photo.png'};
    await h.$('addAnchor').onclick();record('UI-01_mismatched_provenance_not_saved',!h.requests.some(x=>x.route==='/api/calibration'));
  }
  {
    const h=harness();h.ctx.paintAnchors();const rows=h.$('anchorRows').children;
    const a=rows[0].children[0].children[0],b=rows[1].children[0].children[0];
    a.checked=false;const first=a.onchange();b.checked=false;const second=b.onchange();await tick();
    let calls=h.requests.filter(x=>x.route==='/api/calibration');record('UI-02_single_writer',calls.length===1);
    let persisted=clone(calls[0].payload);calls[0].resolve({calibration:persisted});await first;await tick();
    calls=h.requests.filter(x=>x.route==='/api/calibration');assert.equal(calls.length,2);
    persisted=clone(calls[1].payload);calls[1].resolve({calibration:persisted});await second;
    record('UI-02_latest_server_and_ui',JSON.stringify(persisted.anchors.map(x=>x.enabled))==='[false,false]'&&JSON.stringify(h.state.calibration)===JSON.stringify(persisted));
  }
  {
    const h=harness();h.state.calibration.anchors=Array.from({length:128},(_,i)=>({...clone(h.state.calibration.anchors[0]),id:'a'+i}));h.ctx.paintAnchors();
    h.state.sourcePick={rgb:[11,22,33],xy:[4,5],asset:'assets/A_source.png'};
    h.state.targetPick={rgb:[21,32,43],xy:[14,15],asset:'assets/photoA.png'};
    await h.$('addAnchor').onclick();record('UI-03_capacity_guard',h.state.calibration.anchors.length===128&&!h.requests.some(x=>x.route==='/api/calibration'));
    // Also exercise a rejection from the server, not just the capacity guard.
    h.state.calibration.anchors.push({...clone(h.state.calibration.anchors[0]),id:'rejected'});
    const rejected=h.ctx.saveCalibration();await tick();h.requests.filter(x=>x.route==='/api/calibration').at(-1).reject(new Error('기준점은 최대 128개입니다.'));assert.equal(await rejected,false);
    record('UI-03_rejected_state_rollback',h.state.calibration.anchors.length===128);
    h.state.calibration.anchors[0].enabled=false;const retry=h.ctx.saveCalibration();await tick();
    const req=h.requests.filter(x=>x.route==='/api/calibration').at(-1);assert.equal(req.payload.anchors.length,128);req.resolve({calibration:clone(req.payload)});assert.equal(await retry,true);
    record('UI-03_existing_point_can_save',h.state.calibration.anchors[0].enabled===false);
  }
  // A direct HEX edit takes priority even while the canvas sample is still in flight.
  {
    const h=harness();h.g.asset='assets/target.png';h.g.image={naturalWidth:200,naturalHeight:100};
    h.$('targetImageTool').value='color';
    const pick=h.$('targetImageCanvas').onpointerdown({clientX:10,clientY:10}),old=h.requests.at(-1);
    h.$('inverseHex').value='#D2DCE6';h.$('inverseHex').oninput();
    h.requests.at(-1).resolve({job:'typed'});await tick();
    h.jobs.find(j=>j.job==='typed').resolve(inverseResult([210,220,230]));await tick();
    old.resolve({rgb:[10,20,30],xy:[10,10]});await tick();
    record('Mixed canvas and HEX use the last user action',h.$('inverseHex').value==='#D2DCE6'&&h.requests.filter(r=>r.route==='/api/inverse').length===1&&!!h.state.inverse);
    await pick;
  }
  {
    const h=harness(),photo=h.$('photoInput');
    const upload=name=>photo.onchange({target:{files:[{name:name+'.png',type:'image/png'}]}});
    const first=upload('first'),last=upload('last');
    const response=name=>({photo:'assets/'+name+'.png',name,info:{source_profile:'sRGB'}});
    h.requests[1].resolve(response('last'));await last;
    record('Busy remains active while the older upload is pending',h.state.busy);
    h.requests[0].resolve(response('first'));await first;
    record('Last selected reference photo survives reverse completion',h.state.photo==='assets/last.png'&&!h.state.busy);
  }
  {
    const h=harness();await h.ctx.selectCase('A');h.setAutoPreview(false);
    h.state.current.pages.push({source:'assets/second.png',relative:'assets/proof.png',TAC300:'assets/ink.png'});
    const second=h.$('pageSelect').onchange({target:{value:'1'}});
    await h.$('savePng').onclick();
    record('Pending page preview cannot export the previous page',h.downloads.length===0&&h.state.preview===null&&h.$('afterImage').hidden);
    h.requests.at(-1).resolve({job:'page2'});await tick();h.jobs.find(j=>j.job==='page2').resolve(h.preview('assets/second.png'));
    await second;await h.$('savePng').onclick();
    record('Page export resumes on its own preview',h.downloads.length===1&&h.fetches.at(-1).includes('second'));
  }
  {
    const h=harness();h.ctx.paintAnchors();
    const save=h.ctx.saveCalibration(),inverse=h.ctx.runInverse();await tick();
    record('Inverse waits for pending server calibration',!h.requests.some(r=>r.route==='/api/inverse'));
    const req=h.requests.find(r=>r.route==='/api/calibration');req.resolve({calibration:req.payload});await save;await tick();
    h.requests.find(r=>r.route==='/api/inverse').resolve({job:'confirmed'});await tick();
    h.jobs.find(j=>j.job==='confirmed').resolve(inverseResult());await inverse;
    record('Inverse completes after server calibration confirmation',!!h.state.inverse);
  }
  {
    const h=harness(),canvas=h.$('targetImageCanvas');
    h.g.image={naturalWidth:4000,naturalHeight:2};h.ctx.paintTargetImage();
    record('Extreme aspect target retains a clickable canvas',canvas.width>0&&canvas.height>0);
    h.$('targetImageTool').value='rect';canvas.rect={left:0,top:0,width:740,height:1};
    await canvas.onpointerdown({clientX:0,clientY:0,pointerId:1});canvas.onpointermove({clientX:740,clientY:1});canvas.onpointerup();
    record('Drag across the full image includes the final pixel',JSON.stringify(h.g.rect)==='[0,0,4000,2]');
  }
  {
    const h=harness(),pending=[];
    for(let i=0;i<20;i++){
      h.$('inverseHex').value='#0000'+i.toString(16).padStart(2,'0');
      pending.push(h.ctx.runInverse());
    }
    const requests=()=>h.requests.filter(r=>r.route==='/api/inverse');
    assert.equal(requests().length,1);
    requests()[0].resolve({job:'first'});await tick();h.jobs.find(j=>j.job==='first').resolve(inverseResult([0,0,0]));await tick();
    assert.equal(requests().length,2);assert.equal(requests()[1].payload.rgb[2],19);
    requests()[1].resolve({job:'last'});await tick();h.jobs.find(j=>j.job==='last').resolve(inverseResult([0,0,19]));await Promise.all(pending);
    record('20 rapid inverse inputs compute only first and last',requests().length===2&&h.state.inverse.target_rgb[2]===19);
  }
  {
    const h=harness(),pending=[];h.g.asset='target';h.g.image={naturalWidth:200,naturalHeight:100};h.$('targetImageTool').value='color';
    for(let i=0;i<20;i++)pending.push(h.$('targetImageCanvas').onpointerdown({clientX:i,clientY:10}));
    const picks=()=>h.requests.filter(r=>r.route==='/api/pick');
    assert.equal(picks().length,1);picks()[0].resolve({rgb:[0,0,0]});await tick();
    assert.equal(picks().length,2);assert.equal(picks()[1].payload.x,19);picks()[1].resolve({rgb:[1,2,19]});await tick();
    h.requests.find(r=>r.route==='/api/inverse').resolve({job:'pick'});await tick();h.jobs.find(j=>j.job==='pick').resolve(inverseResult([1,2,19]));await Promise.all(pending);
    record('20 rapid canvas clicks require two samples and one inverse',picks().length===2&&h.requests.filter(r=>r.route==='/api/inverse').length===1&&h.state.inverse.target_rgb[2]===19);
  }
  {
    const h=harness(),pending=[];h.setAutoPreview(false);
    for(let i=0;i<20;i++){h.$('strength').value=String(i);pending.push(h.ctx.refreshPreview());}
    const previews=()=>h.requests.filter(r=>r.route==='/api/preview');
    assert.equal(previews().length,1);previews()[0].resolve({job:'initial'});await tick();h.jobs.find(j=>j.job==='initial').resolve(h.preview('initial',0));await tick();
    assert.equal(previews().length,2);assert.equal(previews()[1].payload.strength,0.19);previews()[1].resolve({job:'latest'});await tick();h.jobs.find(j=>j.job==='latest').resolve(h.preview('latest',0.19));await Promise.all(pending);
    record('20 rapid preview strengths compute only first and last',previews().length===2&&h.state.preview.statistics.strength===0.19&&!h.state.busy);
  }
  {
    const h=harness();
    const old=h.ctx.runInverse();
    h.$('inverseHex').value='#D2DCE6';
    const latest=h.ctx.runInverse();
    const first=h.requests.find(row=>row.route==='/api/inverse');
    assert.equal(first.payload._cancellable,true);
    assert(!h.requests.some(row=>row.route==='/api/cancel-inverse'));
    first.resolve({job:'first',cancel_key:'first-key'});await tick();
    const cancels=h.requests.filter(row=>row.route==='/api/cancel-inverse');
    assert.deepEqual(cancels.map(row=>row.payload),[{job:'first',cancel_key:'first-key'}]);
    cancels[0].resolve({accepted:true});h.jobs.find(row=>row.job==='first').resolve(null);
    await old;await tick();
    const second=h.requests.filter(row=>row.route==='/api/inverse').at(-1);
    second.resolve({job:'final',cancel_key:'final-key'});await tick();
    h.jobs.find(row=>row.job==='final').resolve(inverseResult([210,220,230]));await latest;
    record('Late submission receipt cancels only obsolete single-color job',h.requests.filter(row=>row.route==='/api/cancel-inverse').length===1&&h.$('inverseTargetValue').textContent==='#D2DCE6');
  }
  {
    const h=harness();h.g.asset='assets/target.png';h.g.image={naturalWidth:200,naturalHeight:100};
    h.$('targetImageTool').value='auto';
    const running=h.ctx.runGradient(),submission=h.requests.at(-1);
    assert.equal(submission.route,'/api/inverse-gradient');assert.equal(submission.payload._cancellable,true);
    submission.resolve({job:'gradient',cancel_key:'gradient-key'});await tick();
    assert(!h.$('inverseTac').disabled&&!h.$('targetImageTool').disabled);
    h.$('inverseTac').value='212.55';await h.$('inverseTac').emit('change');
    const cancellation=h.requests.filter(row=>row.route==='/api/cancel-inverse');
    assert.deepEqual(cancellation.map(row=>row.payload),[{job:'gradient',cancel_key:'gradient-key'}]);
    cancellation[0].resolve({accepted:true});h.jobs.find(row=>row.job==='gradient').resolve(gradientResult());await running;
    record('Changing TAC cancels an active gradient and drops its late result',!h.g.running&&!h.g.result&&h.$('gradientResult').hidden);
  }
  {
    const h=harness(),timers=[];
    h.ctx.setTimeout=fn=>{timers.push(fn);};
    const pdf={id:'pdf',kind:'pdf',name:'three-page.pdf',pages:[{}, {}, {}],progressive:{complete:false,ready_pages:0,active_page:1,error:null}};
    h.state.catalog.cases.push(pdf);await h.ctx.selectCase(pdf.id);
    assert(h.$('beforeImage').hidden&&h.$('afterImage').hidden&&h.$('savePng').disabled);
    const turn=async()=>{assert(timers.length);timers.shift()();await tick();return h.requests.filter(row=>row.route.startsWith('/api/pdf-status?')).at(-1);};
    const firstStatus=await turn();
    await h.ctx.changePage(2);
    assert.deepEqual(h.requests.at(-1).payload,{id:'pdf',page:3});h.requests.at(-1).resolve({});
    h.$('viewSelect').value='paper';h.ctx.paintView();h.setAutoPreview(false);
    const ready=clone(pdf);ready.progressive.ready_pages=1;ready.pages[2]={source:'page3.png',relative:'page3-proof.png',TAC300:'page3-ink.png'};
    firstStatus.resolve(ready);await tick();
    assert.equal(h.state.page,2);assert.equal(h.$('beforeImage').src,'/page3.png');assert.equal(h.$('afterImage').src,'/page3-proof.png');assert.equal(h.state.preview,null);
    await h.$('savePng').onclick();assert.equal(h.downloads.length,1);assert.equal(h.fetches.at(-1),'/page3-proof.png');
    h.$('viewSelect').value='matched';h.ctx.paintView();
    record('Progressive PDF exports only selected ready output while the photo job is pending',h.$('savePng').disabled&&h.$('afterImage').hidden&&h.$('pdfProgress').textContent.includes('1 / 3'));
    const statusRequest=await turn();
    const switchCase=h.ctx.selectCase('B');
    statusRequest.resolve({...ready,progressive:{...ready.progressive,error:'failed page'}});await tick();
    const preview=h.requests.find(row=>row.route==='/api/preview'&&row.payload.asset==='page3.png');
    preview.resolve({job:'old-page'});await tick();h.jobs.find(row=>row.job==='old-page').resolve(h.preview('page3.png'));await tick();
    const latest=h.requests.find(row=>row.route==='/api/preview'&&row.payload.asset==='assets/B_source.png');
    latest.resolve({job:'B-page'});await tick();h.jobs.find(row=>row.job==='B-page').resolve(h.preview('assets/B_source.png'));await switchCase;
    record('A late PDF status response cannot change the selected case or output',h.state.current.id==='B'&&h.$('pdfProgress').hidden&&h.state.displayOutput.path.includes('B_source'));
  }
  {
    const h=harness();
    const pick=()=>h.ctx.pick({currentTarget:h.$('photoImage'),clientX:10,clientY:20},'target');
    const old=pick(),oldRequest=h.requests.at(-1);
    const upload=h.$('photoInput').onchange({target:{files:[{name:'B.png',type:'image/png'}]}});
    const receipt=h.requests.at(-1);
    await pick();
    assert.equal(h.requests.at(-1),receipt);
    oldRequest.resolve({rgb:[111,1,1],xy:[10,20]});await old;
    receipt.resolve({photo:'assets/B.png',name:'B',info:{source_profile:'sRGB'}});await upload;
    assert.equal(h.state.targetPick,null);
    const fresh=pick(),newRequest=h.requests.at(-1);assert.equal(newRequest.payload.asset,'assets/B.png');
    newRequest.resolve({rgb:[1,111,1],xy:[10,20]});await fresh;
    record('Reference replacement excludes old-photo clicks through upload and accepts the new photo',h.state.targetPick.asset==='assets/B.png'&&h.state.targetPick.rgb[1]===111);
  }
  {
    const h=harness();await h.ctx.selectCase('A');
    const pick=h.ctx.pick({currentTarget:h.$('beforeImage'),clientX:6,clientY:7},'source'),sample=h.requests.at(-1);
    const upload=h.ctx.importFile({name:'new.pdf',type:'application/pdf',size:10}),submission=h.requests.at(-1);
    assert.equal(submission.route,'/api/pdf?progressive=1&name=new.pdf');assert(h.$('savePng').disabled);
    await h.$('savePng').onclick();assert.equal(h.downloads.length,0);
    await h.ctx.pick({currentTarget:h.$('beforeImage'),clientX:30,clientY:10},'source');
    assert.equal(h.requests.at(-1),submission);
    sample.resolve({rgb:[1,2,3],xy:[6,7]});await pick;
    submission.reject(Error('invalid PDF'));assert.equal(await upload,false);
    record('Opening a new file immediately invalidates old picks and holds export until preparation ends',h.state.sourcePick===null&&!h.$('savePng').disabled&&h.state.current.id==='A');
  }
  // Reading the JSON file is asynchronous; only the newest user action may save it.
  {
    const h=harness(),slow=deferred();h.ctx.paintAnchors();
    const load=(reader)=>h.$('loadModel').onchange({target:{files:[{text:reader}]}});
    const old=load(()=>slow.promise),last=load(async()=>JSON.stringify({...h.state.calibration,name:'B'}));await tick();
    const saves=()=>h.requests.filter(r=>r.route==='/api/calibration');
    assert.equal(saves().length,1);assert.equal(saves()[0].payload.name,'B');
    saves()[0].resolve({calibration:clone(saves()[0].payload)});await last;
    slow.resolve(JSON.stringify({...h.state.calibration,name:'A'}));await tick();
    record('Late calibration file cannot overwrite a newer file',saves().length===1&&h.state.calibration.name==='B');await old;
    const invalid=deferred(),stale=load(()=>invalid.promise),reset=h.$('resetModel').onclick();await tick();
    h.requests.filter(r=>r.route==='/api/reset').at(-1).resolve({calibration:clone(h.state.calibration)});await reset;
    invalid.resolve('bad json');await stale;
    record('Stale calibration read cannot replace reset status with an error',h.$('error').hidden);
  }
  {
    const h=harness();h.ctx.paintAnchors();await h.ctx.selectCase('A');
    const save=h.ctx.saveCalibration();await tick();
    const req=h.requests.filter(r=>r.route==='/api/calibration').at(-1);
    await h.$('savePng').onclick();
    record('Pending calibration blocks stale matched export',h.downloads.length===0&&h.$('savePng').disabled&&h.$('afterImage').hidden);
    h.$('viewSelect').value='paper';h.ctx.paintView();await h.$('savePng').onclick();
    record('An independent ICC proof remains exportable during calibration',h.downloads.length===1&&h.fetches.at(-1)==='/assets/A_proof.png');
    h.$('viewSelect').value='range';h.ctx.paintView();await h.ctx.selectCase('B');
    record('A page change during calibration cannot show the old range',h.$('savePng').disabled&&h.$('afterImage').hidden);
    req.reject(new Error('Rejected calibration'));assert.equal(await save,false);
    record('Rejected calibration restores the current page and leaves a visible error',!h.$('savePng').disabled&&h.$('error').textContent==='Rejected calibration'&&h.state.current.id==='B');
  }

  {
    const h=harness(),canvas=h.$('targetImageCanvas'),dots=[];
    h.g.image={naturalWidth:400,naturalHeight:200};h.g.asset='line.png';
    h.$('targetImageTool').value='line';
    canvas.getContext=()=>new Proxy({arc:(x,y)=>dots.push([x,y])},{get:(obj,k)=>obj[k]||(()=>{})});
    await canvas.onpointerdown({clientX:2.75,clientY:2.85});
    await canvas.onpointerdown({clientX:99.85,clientY:2.85});
    record('Manual line samples containing source pixels, not nearest cell boundaries',JSON.stringify(h.g.line)==='[[5,5],[199,5]]');
    record('Manual line markers align with source pixel centers',JSON.stringify(dots.slice(-2))==='[[5.5,5.5],[199.5,5.5]]');
  }
  report.completed=true;
}
main().catch(e=>{report.completed=false;report.failure=e.stack;process.exitCode=1;}).finally(()=>{fs.writeFileSync(path.join(OUT,'ui_state_results.json'),JSON.stringify(report,null,2));console.log(JSON.stringify(report));});
