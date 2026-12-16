'use strict';
const $=id=>document.getElementById(id);
const state={catalog:null,calibration:null,current:null,page:0,preview:null,photo:null,photoName:'7번 파란 케이스',sourcePick:null,targetPick:null,busy:false,busyOperations:0,selectionSequence:0,openingSelection:null,photoSequence:0,replacingPhoto:false,pendingCalibration:0,sequence:0,inverseSequence:0,colorSequence:0,colorKind:'rgb',pickSequence:{source:0,target:0},calibrationSequence:0,calibrationReadSequence:0,changingCalibration:false,calibrationQueue:Promise.resolve(),confirmedCalibration:null};
const assetURL=p=>'/'+p.split('/').map(encodeURIComponent).join('/');
const safeText=value=>String(value??'');
function status(text,busy=false){$('status').textContent=text;$('status').classList.toggle('busy',busy);}
function error(message){$('error').hidden=!message;$('error').textContent=message||'';}
function beginBusy(message){
  state.busyOperations++;
  const update=()=>{
    state.busy=state.busyOperations>0;
    ['addAnchor','resetModel','quitBtn'].forEach(id=>$(id).disabled=state.busy);
    updateExportButtons();
  };
  update();status(message,true);
  return ()=>{state.busyOperations--;update();};
}
async function session(){
  const controller=new AbortController();const timer=setTimeout(()=>controller.abort(),3500);
  try{
    const response=await fetch('/api/session',{cache:'no-store',signal:controller.signal});
    if(!response.ok)throw Error('현재 창은 이전 실행 버전입니다. START.cmd로 새로 열린 창을 사용해 주세요.');
    const data=await response.json();
    if(window.HARDYS_ROOT&&data.root_id!==window.HARDYS_ROOT)throw Error('다른 프로그램 폴더에 연결됐습니다. START.cmd로 새 창을 열어 주세요.');
    window.HARDYS_TOKEN=data.token;return data;
  }catch(e){if(e instanceof TypeError||e.name==='TimeoutError'||e.name==='AbortError')throw connectionError();throw e;}
  finally{clearTimeout(timer);}
}
function connectionError(){return Error('이미지 처리 프로그램과 연결이 끊겼습니다. START.cmd를 다시 실행하고 자동으로 열리는 새 창을 사용해 주세요.');}
async function request(route,{payload,body,type}={}){
  const posting=payload!==undefined||body!==undefined;
  if(body instanceof Blob)await session();
  for(let attempt=0;attempt<2;attempt++){
    const opts=posting?{method:'POST',headers:{'X-Hardys-Token':window.HARDYS_TOKEN,'Content-Type':type||'application/json'},body:body??JSON.stringify(payload)}:{};
    let response;try{response=await fetch(route,opts);}catch(e){throw connectionError();}
    let data;try{data=await response.json();}catch(e){throw Error('처리 응답을 읽지 못했습니다. [다시 연결]을 눌러 주세요.');}
    if(response.status===403&&data.code==='SESSION_EXPIRED'&&attempt===0){await session();continue;}
    if(!response.ok||data.error)throw Error(data.error||'요청을 처리하지 못했습니다.');return data;
  }
}
async function waitJob(id){
  for(let count=0;count<1600;count++){
    const result=await request('/api/job?id='+encodeURIComponent(id));
    if(result.status==='done')return result.result;
    if(result.status==='cancelled')return null;
    if(result.status==='error')throw Error(result.error);
    await new Promise(resolve=>setTimeout(resolve,600));
  }throw Error('변환 시간이 길어지고 있습니다. 파일을 다시 선택하기 전에 잠시 기다려 주세요.');
}
// The bundled server has a single image-processing worker. Keep only the newest
// pending task while an older one still needs its server-side completion receipt.
function latestJobRunner(){
  let running=false,pending=null;
  async function drain(){
    running=true;
    try{
      while(pending){
        const task=pending;pending=null;
        try{task.resolve(await task.work());}catch(err){task.reject(err);}
      }
    }finally{running=false;}
  }
  return work=>new Promise((resolve,reject)=>{
    if(pending)pending.resolve(null);
    pending={work,resolve,reject};
    if(!running)void drain();
  });
}
const runPreviewJob=latestJobRunner(),runInverseJob=latestJobRunner(),runCanvasSample=latestJobRunner();
// Receipts can arrive after the input that started the job has changed.
const inverseTickets={single:null,gradient:null};
function sendInverseCancellation(ticket){
  if(!ticket.obsolete||!ticket.receipt?.cancel_key||ticket.sent)return;
  ticket.sent=true;
  const {job,cancel_key}=ticket.receipt;
  void request('/api/cancel-inverse',{payload:{job,cancel_key}}).catch(()=>{});
}
function cancelInverse(kind){
  const ticket=inverseTickets[kind];
  if(ticket){ticket.obsolete=true;sendInverseCancellation(ticket);}
}
async function submitInverse(kind,route,payload){
  const ticket={obsolete:false,receipt:null,sent:false};
  inverseTickets[kind]=ticket;
  try{
    ticket.receipt=await request(route,{payload:{...payload,_cancellable:true}});
    sendInverseCancellation(ticket);
    return await waitJob(ticket.receipt.job);
  }finally{if(inverseTickets[kind]===ticket)inverseTickets[kind]=null;}
}
function currentPage(){return state.current?.pages[state.page];}
function cmykImage(item=state.current){return item?.gamut_info?.working_mode==='CMYK';}
function fillCases(){const select=$('caseSelect');select.replaceChildren();state.catalog.cases.forEach(c=>{const option=new Option(c.name,c.id);select.add(option);});if(state.current)select.value=state.current.id;}
function fitImages(){return fitViewerImages();}
function canExport(){
  return !!state.displayOutput&&state.openingSelection!==state.selectionSequence;
}
function updateExportButtons(){
  ['savePng','openPng'].forEach(id=>$(id).disabled=!canExport());
}
function showAsset(id,path){
  const image=$(id);
  if(!path){
    image.hidden=true;
    if(image.hasAttribute('src'))image.removeAttribute('src');
    return;
  }
  const url=assetURL(path);
  if(image.getAttribute('src')!==url)image.src=url;
  image.hidden=false;
}
function paintView(){
  if(!state.current)return;
  const mode=$('viewSelect').value,page=currentPage(),preview=state.preview;
  const stats=preview?.statistics;
  let path=preview?.matched,title='전체색 추정 보정 후',tag=stats?'차이 반영 '+Math.round(stats.strength*100)+'%':'사진 보정 준비 중';
  if(mode==='range'){path=preview?.range;title='기준색과 새 색의 구분';tag='자주색: 새 색 외삽';}
  if(mode==='paper'){path=page?.relative;title=state.current.kind==='rgb'?(cmykImage()?'CMYK 원본의 FOGRA39 예상색':'RGB 원본의 FOGRA39 예상색'):'FOGRA39 표준 소프트 프루핑';tag='사진 보정 미적용';}
  if(mode==='ink'){path=page?.TAC300;title=state.current.kind==='rgb'?(cmykImage()?'CMYK 입력 · RGB 색역 검사 해당 없음':'CMYK 색역 초과 예상'):'총 잉크량 300% 초과';tag=cmykImage()?'CMYK에서 변환 전 RGB 색역은 판정할 수 없습니다':'자주색: 경고 표시';}
  $('afterTitle').textContent=title;$('afterTag').textContent=path?tag:'결과 대기';showAsset('afterImage',path);
  const percentage=value=>value==null?'—':value+'%';
  $('nearStat').textContent=percentage(stats?.near_reference_percent);$('transitionStat').textContent=percentage(stats?.transition_percent);$('unknownStat').textContent=percentage(stats?.unsupported_percent);
  ['nearStat','transitionStat','unknownStat'].forEach(id=>$(id).title=!stats?'':stats.reference_support?.chromatic_samples?'유채색 표본 중 기준색과의 근접도입니다. 정확도나 신뢰확률이 아닙니다.':'유채색 표본이 없어 사진 기준색 지원 비율을 계산하지 않습니다.');
  state.displayOutput=path?{path,name:mode==='matched'?preview.export_name:mode==='paper'?'HARDYS_FOGRA39_standard.png':mode==='range'?'HARDYS_reference_range.png':state.current.kind==='rgb'?'HARDYS_gamut_warning.png':'HARDYS_TAC300.png'}:null;
  updateExportButtons();$('savePng').textContent=title+' PNG · 다른 이름으로 저장';$('openPng').textContent=title+' 열기 · 직접 저장';
}
async function refreshPreview(){
  if(!state.current)return;
  const sequence=++state.sequence;
  state.preview=null;paintView();
  // Never expose the previous model's photo output while a new one is pending.
  // ICC proof and ink views are independent and can still be displayed/saved.
  if(state.changingCalibration){status('보정 기준 저장 중…',true);return;}
  const source=currentPage()?.source;
  if(!source){status(state.current.progressive?.error?'PDF 처리 확인 필요':'PDF 원본 페이지 대기 중');return;}
  const finish=beginBusy('사진 차이 반영 중…');error('');
  const payload={asset:source,strength:Number($('strength').value)/100};
  try{const result=await runPreviewJob(async()=>{
    if(sequence!==state.sequence)return null;
    const j=await request('/api/preview',{payload});return waitJob(j.job);
  });if(sequence!==state.sequence||!result)return;state.preview=result;paintView();status('비교 준비 완료');}
  catch(e){if(sequence!==state.sequence)return;error(e.message);status('처리 확인 필요');}
  finally{finish();}
}
function renderProfile(item){
  $('profileNote').textContent='사진 예측 입력: '+(item.source_profile_description||item.gamut_info?.source_profile||'sRGB')+' → sRGB · FOGRA39 표준 검사는 별도'+(item.source_profile_note?' · '+item.source_profile_note:'')+(item.gamut_info?.profile_assumed?' · 내장 ICC 없음/부적합: 표시한 프로파일 가정':'');
  if(item.warnings?.length)$('profileNote').textContent+=' · '+item.warnings.join(' ');
  if(item.gamut_info?.input_warnings?.length)$('profileNote').textContent+=' · '+item.gamut_info.input_warnings.join(' ');
}
function renderPdfProgress(item,notice=''){
  const progress=item.progressive,display=$('pdfProgress');
  display.hidden=!progress;
  if(!progress){display.textContent='';return;}
  const pages=item.pages;
  const options=$('pageSelect').options;
  pages.forEach((page,i)=>{
    const option=options[i];if(!option)return;
    const stage=page.relative&&page.TAC300?'준비됨':page.source?'원본 준비됨':'대기';
    const label=(i+1)+' / '+pages.length+' · '+stage;
    if(option.textContent!==label)option.textContent=label;
  });
  const details=['준비 완료 '+progress.ready_pages+' / '+pages.length+'쪽'];
  if(progress.error)details.push('PDF 처리 오류: '+progress.error);
  else if(notice)details.push(notice);
  else if(progress.active_page)details.push(progress.active_page+'쪽 처리 중');
  const page=pages[state.page];
  details.push((state.page+1)+'쪽 '+(page?.relative&&page?.TAC300?'프루프·잉크량 준비됨':page?.source?'원본 준비됨 · 프루프 대기':'원본 대기'));
  const summary=details.join(' · ');
  if(display.textContent!==summary)display.textContent=summary;
}
let pdfWatch=0;
async function watchPdf(id,watch){
  let delay=600;
  while(watch===pdfWatch&&state.current?.id===id&&state.current.progressive&&!state.current.progressive.complete&&!state.current.progressive.error){
    await new Promise(resolve=>setTimeout(resolve,delay));
    if(watch!==pdfWatch)return;
    try{
      const next=await request('/api/pdf-status?id='+encodeURIComponent(id));
      if(watch!==pdfWatch||state.current?.id!==id||next.id!==id)return;
      const previous=currentPage(),index=state.catalog.cases.findIndex(item=>item.id===id);
      if(index>=0)state.catalog.cases[index]=next;
      state.current=next;renderPdfProgress(next);delay=600;
      if(previous?.source!==currentPage()?.source){
        showAsset('beforeImage',currentPage()?.source);void refreshPreview();
      }else if(previous?.relative!==currentPage()?.relative||previous?.TAC300!==currentPage()?.TAC300){paintView();}
      if(next.progressive?.error||next.progressive?.complete||!next.progressive)renderProfile(next);
    }catch(e){
      if(watch!==pdfWatch)return;
      renderPdfProgress(state.current,'진행 상태 재연결 중 · '+e.message);
      delay=Math.min(delay*2,8000);
    }
  }
}
function showSelectedPage(){
  clearPicks();showAsset('beforeImage',currentPage()?.source);renderPdfProgress(state.current);
  return refreshPreview();
}
async function changePage(index){
  const item=state.current;
  if(!item?.pages[index])return;
  state.selectionSequence++;state.page=index;
  if(item.progressive&&!item.progressive.complete&&!item.progressive.error&&!currentPage().TAC300){
    queuePdfPriority(item.id,index+1);
  }
  await showSelectedPage();
}
const runPriority=latestJobRunner();
function queuePdfPriority(id,page){
  const watch=pdfWatch;
  void runPriority(async()=>{
    if(watch!==pdfWatch||state.current?.id!==id||state.page+1!==page)return;
    await request('/api/pdf-priority',{payload:{id,page}});
  }).catch(e=>{
    if(watch===pdfWatch&&state.current?.id===id&&state.page+1===page)renderPdfProgress(state.current,e.message);
  });
}
async function selectCase(id){
  const item=state.catalog.cases.find(c=>c.id===id);if(!item)return;
  state.selectionSequence++;state.current=item;state.page=0;state.preview=null;$('caseSelect').value=id;$('fileTitle').textContent=item.name;
  $('pageSelect').replaceChildren();item.pages.forEach((p,i)=>$('pageSelect').add(new Option((i+1)+' / '+item.pages.length,i)));
  $('pageSelect').value='0';renderProfile(item);
  $('viewSelect').options[3].textContent=item.kind==='rgb'?(cmykImage(item)?'CMYK 입력 · RGB 색역 검사 해당 없음':'RGB 원본의 CMYK 색역 초과'):'총 잉크량 300% 초과';
  const watch=++pdfWatch;
  void watchPdf(id,watch);await showSelectedPage();
}
async function importFile(file,kind='auto'){
  if(!file)return;
  if(kind==='auto')kind=/\.pdf$/i.test(file.name)?'pdf':/\.(png|jpe?g)$/i.test(file.name)?'rgb':null;
  if(!kind){error('PDF, PNG 또는 JPG 파일을 선택해 주세요.');return;}
  if(file.size>220*1024*1024){error('220MB 이하 파일을 선택해 주세요.');return;}
  const selection=++state.selectionSequence;state.openingSelection=selection;clearPick('source');
  const finish=beginBusy(kind==='pdf'?'원본 프로파일 해석 및 별도 표준 프루핑 중…':'이미지 형식 및 인쇄색 확인 중…');error('');
  try{const j=await request('/api/'+kind+(kind==='pdf'?'?progressive=1&name=':'?name=')+encodeURIComponent(file.name),{body:file,type:kind==='pdf'?'application/pdf':file.type||'application/octet-stream'});const record=await waitJob(j.job);const prior=state.catalog.cases.findIndex(c=>c.id===record.id);if(prior>=0)state.catalog.cases[prior]=record;else state.catalog.cases.push(record);fillCases();if(selection!==state.selectionSequence)return true;await selectCase(record.id);if(state.current===record&&record.gamut_info)status(record.gamut_info.gamut_check_applicable===false?'CMYK 이미지 비교 준비 완료':'색역 초과 예상 '+record.gamut_info.gamut_alarm_percent+'%');return true;}
  catch(e){if(selection===state.selectionSequence){error(e.message);status('파일 확인 필요');}return false;}finally{if(state.openingSelection===selection)state.openingSelection=null;finish();}
}
function clearPick(side){
  state.pickSequence[side]++;state[side+'Pick']=null;
  $(side+'Swatch').style.background='white';
  $(side+'Value').textContent=side==='source'?'왼쪽 그림을 클릭하세요':'기준 사진을 클릭하세요';
}
function clearPicks(){clearPick('source');clearPick('target');}
function paintAnchors(){
  if(!state.confirmedCalibration)state.confirmedCalibration=JSON.parse(JSON.stringify(state.calibration));
  const tbody=$('anchorRows');tbody.replaceChildren();let enabled=0;
  state.calibration.anchors.forEach((a,index)=>{
    if(a.enabled!==false)enabled++;const tr=document.createElement('tr');tr.classList.toggle('disabled',a.enabled===false);
    const use=document.createElement('input');use.type='checkbox';use.checked=a.enabled!==false;use.setAttribute('aria-label',a.label+' 사용');use.onchange=async()=>{a.enabled=use.checked;await saveCalibration();};
    const tdu=document.createElement('td');tdu.append(use);tr.append(tdu);const name=document.createElement('td');name.append(document.createTextNode(a.label));const group=document.createElement('small');group.textContent=a.group||'';name.append(group);tr.append(name);
    ['source_rgb','target_rgb'].forEach(key=>{const td=document.createElement('td');const chip=document.createElement('i');chip.className='chip';chip.style.background='rgb('+a[key].join(',')+')';td.append(chip,document.createTextNode(a[key].join(' · ')));tr.append(td);});
    const n=document.createElement('td');n.textContent=a.sample_count||'직접 선택';tr.append(n);tbody.append(tr);
  });
  $('anchorCount').textContent=enabled+'개 기준 사용';
  const hasGreen=state.calibration.anchors.some(a=>a.enabled!==false&&/녹색|초록|green/i.test(a.label+' '+a.group));
  document.querySelector('.unverified').textContent=hasGreen?'녹색 기준 추가됨 · 전체색 추정에 반영':'녹색 기준 미등록 · 전체 경향으로 추정';
  const s=state.calibration.comparison_statistics;$('modelStats').textContent=s?'초기 기준 구성: '+s.patches+'개 사진 대응 표본을 '+s.anchors+'개 색 기준으로 묶었습니다. 이 통계는 같은 사진을 사용한 비교이며, 독립적인 인쇄 검증 결과가 아닙니다.':'';
}
async function saveCalibration(document=state.calibration,route='/api/calibration'){
  const sequence=++state.calibrationSequence;
  state.calibrationReadSequence++; // Ordinary edits and reset supersede slower file reads.
  const snapshot=JSON.parse(JSON.stringify(document));
  state.pendingCalibration++;state.changingCalibration=true;invalidatePredictions();error('');
  ++state.sequence;state.preview=null;paintView();
  status('보정 기준 저장 중…',true);
  // One writer: server persistence follows user order, including slow responses.
  const save=state.calibrationQueue.then(async()=>{
    try{
      const result=await request(route,{payload:snapshot});
      state.confirmedCalibration=JSON.parse(JSON.stringify(result.calibration));
      if(sequence===state.calibrationSequence){
        state.changingCalibration=false;state.calibration=result.calibration;
        paintAnchors();await refreshPreview();
      }
      return true;
    }catch(e){
      if(sequence===state.calibrationSequence){
        state.calibration=JSON.parse(JSON.stringify(state.confirmedCalibration));
        state.changingCalibration=false;paintAnchors();await refreshPreview();
        if(sequence===state.calibrationSequence)error(e.message);
      }
      return false;
    }finally{state.pendingCalibration--;}
  });
  state.calibrationQueue=save.catch(()=>false);return save;
}
async function pick(event,side){
  if(!$('pickMode').checked||(side==='source'&&(!currentPage()?.source||state.openingSelection===state.selectionSequence))||(side==='target'&&state.replacingPhoto))return;const im=event.currentTarget,rect=im.getBoundingClientRect();if(im.complete===false||!im.naturalWidth||!rect.width||!rect.height)return;
  const x=Math.floor((event.clientX-rect.left)/rect.width*im.naturalWidth),y=Math.floor((event.clientY-rect.top)/rect.height*im.naturalHeight);
  const asset=side==='source'?currentPage().source:state.photo,sequence=++state.pickSequence[side];
  state[side+'Pick']=null;
  const current=()=>sequence===state.pickSequence[side]&&asset===(side==='source'?currentPage().source:state.photo);
  try{
    const result=await request('/api/pick',{payload:{asset,x,y}});
    if(!current())return;
    state[side+'Pick']={...result,asset};
    $(side+'Swatch').style.background='rgb('+result.rgb.join(',')+')';$(side+'Value').textContent=result.rgb.join(' · ');
  }catch(e){if(current())error(e.message);}
}
async function saveBlob(blob,name,mime){
  if('showSaveFilePicker' in window){
    try{const handle=await window.showSaveFilePicker({suggestedName:name,types:[{description:mime==='image/png'?'PNG 이미지':mime==='text/plain'?'텍스트 결과':'보정 기준 JSON',accept:{[mime]:['.'+name.split('.').pop()]}}]});const writable=await handle.createWritable();await writable.write(blob);await writable.close();status('저장 완료');return;}
    catch(e){if(e.name==='AbortError')return;if(e.name!=='SecurityError')throw e;}
  }
  const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),15000);status('브라우저 저장 창을 확인하세요');
}
function resetInverseResult(){cancelInverse('single');state.inverseSequence++;state.inverse=null;$('inverseResult').hidden=true;$('inverseError').textContent='';}
function invalidatePredictions(){resetInverseResult();gradientResetResult();resetColorResult();}
function correctionLabel(r){return r.model_mode==='icc'?'사진 보정 미적용':'사진 보정 '+Math.round(r.strength*100)+'%';}
function predictionModeLabel(r){return r.model_mode==='icc'?'FOGRA39 표준 프루프':'전달본 기준 사진 모델';}
function hex(rgb){return '#'+rgb.map(v=>Math.round(v).toString(16).padStart(2,'0')).join('');}
function colorInputKey(kind){
  return JSON.stringify({kind,mode:$('colorMode').value,strength:$('strength').value,values:kind==='cmyk'?['c','m','y','k'].map(k=>$(k+'Input').value):$('hexInput').value.trim().toUpperCase()});
}
function resetColorResult(message='입력값과 계산 기준을 확인한 뒤 색상을 조회하세요.'){
  state.colorSequence++;
  ['input','basic','global'].forEach(id=>{$(id+'Color').style.background='';$(id+'ColorValue').textContent='—';});
  $('colorDetail').textContent='';$('colorScope').textContent=message;$('colorScope').className='small';
}
function updateColorModeDescription(){
  const standard=$('colorMode').value==='icc';
  $('colorModeDescription').textContent=standard?'FOGRA39 표준 프루프입니다. CMYK도 FOGRA39로 해석하며 사진 보정은 적용하지 않습니다.':'RGB는 sRGB 원본에 사진 모델을 한 번 적용합니다. CMYK는 GRACoL2013_CRPC6로 해석합니다. 새 색은 사진에서 배운 전체 경향의 외삽 추정입니다.';
  $('basicColorLabel').textContent=standard?'FOGRA39 표준 프루프':'모델 입력 해석색';
  $('globalColorLabel').textContent=standard?'표준 예상색 · 사진 보정 없음':'사진 경향 예상색';
}
function singleSupportText(s){
  if(!s)return '기준색 지원 정보를 확인할 수 없습니다.';
  if(!s.chromatic_samples)return '중성·저채도 구간으로 지원 비율에서 제외합니다. 회색·흰색의 사진 응답을 학습했다는 뜻은 아닙니다.';
  if(s.near_samples)return '기존 사진 기준색 근처입니다. 실제 인쇄 정확도나 합격 여부를 뜻하지 않습니다.';
  if(s.transition_samples)return '기준색과 외삽 사이의 전환 구간입니다. 전체 경향과 기준색 주변 보정이 함께 적용됩니다.';
  return '기존 사진 기준색에서 먼 미검증 외삽입니다. 전체 채도·색조·밝기 경향으로 추정합니다.';
}
async function checkColor(kind='rgb',verification=null){
  state.colorKind=kind;resetColorResult('현재 조건의 색상을 계산하고 있습니다…');updateColorModeDescription();
  const sequence=state.colorSequence,key=colorInputKey(kind);
  try{
    const mode=$('colorMode').value;
    const payload={model_mode:mode,strength:mode==='icc'?0:Number($('strength').value)/100};
    if(kind==='cmyk')payload.cmyk=['c','m','y','k'].map(k=>Number($(k+'Input').value));
    else{const value=$('hexInput').value.trim();if(!/^#[0-9a-f]{6}$/i.test(value))throw Error('HEX를 #00b941 형식으로 입력해 주세요.');payload.rgb=[1,3,5].map(n=>parseInt(value.slice(n,n+2),16));$('colorPicker').value=value;}
    if(verification)payload.calibration_sha256=verification.calibration_sha256;
    if(state.pendingCalibration)await state.calibrationQueue;
    if(sequence!==state.colorSequence||key!==colorInputKey(kind))return null;
    const result=await request('/api/color',{payload});
    if(sequence!==state.colorSequence||key!==colorInputKey(kind))return null;
    [['input',result.input_rgb],['basic',result.baseline_rgb],['global',result.matched_rgb]].forEach(([id,rgb])=>{$(id+'Color').style.background=hex(rgb);$(id+'ColorValue').textContent=hex(rgb).toUpperCase()+' · '+rgb.join(', ');});
    $('inputColorLabel').textContent=kind==='cmyk'?'입력 CMYK의 해석색':'원본 sRGB';
    let detail=predictionModeLabel(result)+' · '+correctionLabel(result)+' · CMYK 프로파일: '+result.input_cmyk_profile+' · '+['C','M','Y','K'].map((n,i)=>n+' '+result.cmyk[i]+'%').join(' / ');
    if(kind==='rgb')detail+=' · 이 CMYK는 참고 변환값입니다. CMYK로 다시 사용하면 예상색이 달라질 수 있습니다.';
    detail+=result.outside_cmyk_gamut===true?' · FOGRA39 색역 경고 있음.':result.outside_cmyk_gamut===false?' · FOGRA39 색역 경고 없음. 실제 4도 재현 보장은 아닙니다.':'';
    if(verification){
      const same=result.model_mode===verification.model_mode&&result.input_cmyk_profile===verification.input_cmyk_profile&&result.strength===verification.strength&&result.calibration_sha256===verification.calibration_sha256&&JSON.stringify(result.matched_rgb)===JSON.stringify(verification.predicted_rgb);
      detail+=same?' · 같은 조건 재확인: 추천의 예상색과 일치합니다.':' · 추천 결과와 다릅니다. 현재 보정 기준으로 다시 역산해 주세요.';
    }
    $('colorDetail').textContent=detail;
    $('colorScope').textContent=mode==='icc'?'FOGRA39 표준 조건의 예상입니다. 사진 기반 지원 범위와 외삽 비율은 적용하지 않습니다.':singleSupportText(result.reference_support);
    $('colorScope').className=mode==='icc'||result.reference_support?.near_samples?'near-color':'extrapolated-color';
    return result;
  }catch(e){if(sequence===state.colorSequence&&key===colorInputKey(kind)){$('colorScope').textContent=e.message;$('colorScope').className='extrapolated-color';}return null;}
}
async function verifyRecommendedColor(kind){
  const r=state.inverse;if(!r)return;
  const record=kind==='cmyk'?r.cmyk_result:r.rgb_result;
  $('colorMode').value=r.model_mode;
  if(r.model_mode==='photo'){$('strength').value=String(Math.round(r.strength*100));$('strengthValue').textContent=$('strength').value+'%';}
  if(kind==='cmyk')['c','m','y','k'].forEach((name,i)=>$(name+'Input').value=String(record.cmyk[i]));
  else{$('hexInput').value=hex(record.input_rgb).toUpperCase();$('colorPicker').value=hex(record.input_rgb);}
  if(!$('colorDialog').open)$('colorDialog').showModal();
  return checkColor(kind,{predicted_rgb:record.predicted_rgb,model_mode:r.model_mode,input_cmyk_profile:r.input_cmyk_profile,strength:r.strength,calibration_sha256:r.calibration_sha256});
}
function setupPresets(){
  const presets=[['하디스 빨강','#d80202'],['녹색','#00b941'],['청록','#009baa'],['파랑','#176bc1'],['보라','#8a43bf'],['주황','#ef7d21'],['금색','#e3c084'],['연두','#9bc830'],['분홍','#db76a5'],['남색','#243c78'],['갈색','#8b5941'],['회색','#808080']];
  presets.forEach(([name,value])=>{const button=document.createElement('button');button.type='button';button.textContent=name;const chip=document.createElement('i');chip.style.background=value;button.prepend(chip);button.onclick=()=>{$('hexInput').value=value;$('colorPicker').value=value;checkColor();};$('colorPresets').append(button);});
}

function inverseText(r){
  const c=r.cmyk_result,g=r.rgb_result;
  return ['HARDYS 목표색 역산 결과','목표 HEX: '+hex(r.target_rgb).toUpperCase(),'기준: '+predictionModeLabel(r)+' / CMYK 프로파일 '+r.input_cmyk_profile+' / '+correctionLabel(r)+' / 잉크량 상한 '+r.tac_limit+'%',
    'CMYK 추천: '+['C','M','Y','K'].map((n,i)=>n+' '+c.cmyk[i]+'%').join(' / '),'CMYK 예상 결과: '+hex(c.predicted_rgb).toUpperCase()+' / 색차 ΔE76 '+c.delta_e76+' / 총 잉크량 '+c.total_ink_percent+'%',
    'RGB 디자인 입력용 HEX: '+hex(g.input_rgb).toUpperCase(),'RGB 경로 예상 결과: '+hex(g.predicted_rgb).toUpperCase()+' / 색차 ΔE76 '+g.delta_e76+' / 변환 후 총 잉크량 '+g.total_ink_percent+'%',
    '목표색 FOGRA39 색역 경고: '+(r.icc_gamut_warning?'있음':'없음'),'보정 기준 식별값: '+r.calibration_sha256,
    r.model_mode==='photo'?'RGB 추천 근거: '+singleSupportText(g.reference_support)+' / CMYK 추천 근거: '+singleSupportText(c.reference_support):'FOGRA39 표준 모드: 사진 기준색 지원 범위는 적용하지 않습니다.',
    '사진 모드의 RGB 추천은 sRGB 원본 입력 기준입니다. CMYK 추천은 표시한 프로파일을 지정해야 합니다. 최종 PDF로 다시 확인하세요.',
    '수치 검색에서 찾은 가까운 후보이며, 실제 인쇄의 정확도나 전역 최적해를 보장하지 않습니다. 새 색의 사진 보정은 외삽 추정입니다. ΔE76의 2·5 구분은 프로그램 안내 기준입니다.'].join('\n');
}
async function runInverse(){
  if(gradientState.running)gradientResetResult();
  resetInverseResult();
  const sequence=state.inverseSequence;
  try{
    const value=$('inverseHex').value.trim();if(!/^#[0-9a-f]{6}$/i.test(value))throw Error('목표색을 #D80202 형식으로 입력해 주세요.');
    $('inversePicker').value=value;$('inverseError').textContent='목표색에 가까운 입력색을 계산하고 있습니다…';$('inverseResult').hidden=true;
    const rgb=[1,3,5].map(n=>parseInt(value.slice(n,n+2),16));
    const payload={rgb,model_mode:$('inverseMode').value,strength:Number($('strength').value)/100,tac:Number($('inverseTac').value)};
    const r=await runInverseJob(async()=>{
      if(state.pendingCalibration)await state.calibrationQueue;
      if(sequence!==state.inverseSequence)return null;
      return submitInverse('single','/api/inverse',payload);
    });
    if(sequence!==state.inverseSequence||!r)return;
    state.inverse=r;const c=r.cmyk_result,g=r.rgb_result;
    const messages={close:'계산상 목표색에 가까운 CMYK 후보를 찾았습니다.',approximate:'근사 재현 후보입니다. 목표색과 예상색의 차이를 확인하세요.',gamut_warning:'목표색에 FOGRA39 색역 경고가 있습니다. 아래의 가까운 예상색을 확인하세요.',difficult:'현재 조건에서 목표색과 가까운 4도 후보를 찾지 못했습니다. 아래는 검색에서 찾은 가장 가까운 후보입니다.'};
    $('inverseAssessment').textContent=messages[r.assessment];$('inverseAssessment').dataset.state=r.assessment;
    [['Target',r.target_rgb],['Cmyk',c.predicted_rgb],['Rgb',g.predicted_rgb]].forEach(([id,color])=>{$('inverse'+id+'Swatch').style.background=hex(color);$('inverse'+id+'Value').textContent=hex(color).toUpperCase();});
    $('inverseCmykValue').textContent+=' · ΔE76 '+c.delta_e76;$('inverseRgbValue').textContent+=' · ΔE76 '+g.delta_e76+(g.delta_e76>5?' · 이 RGB 변환 경로에서는 차이가 큽니다':'');
    $('inverseCmykInput').value=['C','M','Y','K'].map((n,i)=>n+' '+c.cmyk[i]+'%').join(' / ');$('inverseRgbInput').value=hex(g.input_rgb).toUpperCase();
    $('inverseDetail').textContent='CMYK 입력 프로파일: '+r.input_cmyk_profile+' · 총 잉크량: CMYK 추천 '+c.total_ink_percent+'% / RGB 변환 후 '+g.total_ink_percent+'% · '+correctionLabel(r)+' · 목표색 FOGRA39 색역 경고 '+(r.icc_gamut_warning?'있음':'없음');
    $('inverseScope').textContent=r.model_mode==='icc'?'별도 FOGRA39 ICC 표준 예상색을 기준으로 역산했습니다.': 'RGB 추천: '+singleSupportText(g.reference_support)+' CMYK 추천: '+singleSupportText(c.reference_support);
    $('inverseError').textContent='';$('inverseResult').hidden=false;
  }catch(e){if(sequence===state.inverseSequence)$('inverseError').textContent=e.message;}
}

function bind(){
  bindClipboard();bindGradientCompare();
  bindViewer();
  bindGradient();
  $('inverseDialogBtn').onclick=()=>{$('inverseDialog').showModal();invalidatePredictions();};$('closeInverse').onclick=()=>$('inverseDialog').close();
  $('inverseDialog').addEventListener('close',()=>{resetInverseResult();gradientResetResult();});
  $('calculateInverse').onclick=runInverse;$('inversePicker').oninput=()=>{$('inverseHex').value=$('inversePicker').value;runInverse();};
  $('inverseHex').oninput=()=>{if(gradientState.running)gradientResetResult();resetInverseResult();if(/^#[0-9a-f]{6}$/i.test($('inverseHex').value.trim()))runInverse();};$('inverseHex').onkeydown=e=>{if(e.key==='Enter')runInverse();};
  ['inverseMode','inverseTac'].forEach(id=>$(id).onchange=resetInverseResult);
  $('saveInverseTxt').onclick=async()=>{try{if(state.inverse)await saveBlob(new Blob([inverseText(state.inverse)],{type:'text/plain'}),'HARDYS_inverse_color.txt','text/plain');}catch(e){$('inverseError').textContent=e.message;}};
  $('checkRecommendedRgb').onclick=()=>verifyRecommendedColor('rgb');$('checkRecommendedCmyk').onclick=()=>verifyRecommendedColor('cmyk');

  $('reconnectBtn').onclick=async()=>{try{await session();error('');if(!state.current){window.location.reload();return;}await refreshPreview();}catch(e){error(e.message);}};
  $('quitBtn').onclick=async()=>{try{await request('/api/shutdown',{payload:{}});status('프로그램 종료됨');error('프로그램을 종료했습니다. 다음에는 START.cmd를 실행해 주세요.');}catch(e){error(e.message);}};
  $('pdfInput').onchange=e=>{const file=e.target.files[0];e.target.value='';importFile(file);};$('rgbInput').onchange=e=>{const file=e.target.files[0];e.target.value='';importFile(file,'rgb');};
  $('caseSelect').onchange=e=>selectCase(e.target.value);$('pageSelect').onchange=e=>changePage(Number(e.target.value));
  $('zoomSelect').onchange=fitImages;['beforeImage','afterImage'].forEach(id=>$(id).onload=fitImages);
  $('strength').oninput=()=>{$('strengthValue').textContent=$('strength').value+'%';invalidatePredictions();};$('strength').onchange=()=>{resetInverseResult();refreshPreview();if($('colorDialog').open)checkColor(state.colorKind);};$('viewSelect').onchange=paintView;
  $('rangeBtn').onclick=()=>{$('viewSelect').value=$('viewSelect').value==='range'?'matched':'range';paintView();};
  $('pickMode').onchange=()=>{const value=$('pickMode').checked;['beforeImage','photoImage'].forEach(id=>$(id).classList.toggle('pick',value));};
  $('beforeImage').onclick=e=>pick(e,'source');$('photoImage').onclick=e=>pick(e,'target');
  $('photoInput').onchange=async e=>{
    const file=e.target.files[0];e.target.value='';if(!file)return;
    const sequence=++state.photoSequence;state.replacingPhoto=true;
    clearPick('target');
    const finish=beginBusy('기준 사진의 색상 프로파일 해석 중…');
    try{
      const r=await request('/api/photo?name='+encodeURIComponent(file.name),{body:file,type:file.type});
      if(sequence!==state.photoSequence)return;
      state.photo=r.photo;state.photoName=r.name;$('photoImage').src=assetURL(r.photo);
      $('photoCaption').textContent=r.name+' · '+r.info.source_profile+' → sRGB'+(r.info.profile_assumed?' (프로파일 가정)':'')+(r.info.input_warnings?.length?' · '+r.info.input_warnings.join(' '):'');
      status('사진 변경 완료 · 기준점을 새로 추가하세요');
    }catch(err){if(sequence===state.photoSequence){error(err.message);status('파일 확인 필요');}}
    finally{if(sequence===state.photoSequence)state.replacingPhoto=false;finish();}
  };
  $('addAnchor').onclick=async()=>{
    if(!state.sourcePick||!state.targetPick){error('색 선택 모드를 켠 뒤 왼쪽 예상색과 기준 사진에서 같은 인쇄 요소를 각각 클릭해 주세요.');return;}
    if(state.sourcePick.asset!==currentPage().source||state.targetPick.asset!==state.photo){clearPicks();error('파일이 바뀌었습니다. 같은 위치의 색을 다시 선택해 주세요.');return;}
    if(state.calibration.anchors.length>=128){error('기준점은 최대 128개입니다. 기존 점을 편집해 주세요.');return;}
    const label=$('anchorLabel').value.trim()||'직접 선택한 색 '+(state.calibration.anchors.length+1);
    state.calibration.anchors.push({id:'user_'+Date.now(),label,group:state.current.name+' / '+state.photoName,source_rgb:state.sourcePick.rgb,target_rgb:state.targetPick.rgb,source_xy:state.sourcePick.xy,target_xy:state.targetPick.xy,reference_asset:currentPage().source,photo_asset:state.photo,enabled:true,sample_count:1,sample_method:'median7x7_srgb_v1'});
    const sourceSequence=state.pickSequence.source,targetSequence=state.pickSequence.target;
    if(await saveCalibration()&&sourceSequence===state.pickSequence.source&&targetSequence===state.pickSequence.target){
      $('anchorLabel').value='';clearPicks();
    }
  };
  $('savePng').onclick=async()=>{if(!canExport())return;const selected=state.displayOutput,selection=state.selectionSequence;try{const response=await fetch(assetURL(selected.path));if(!response.ok)throw Error('결과 PNG를 읽지 못했습니다. 다시 계산해 주세요.');const blob=await response.blob();if(selection!==state.selectionSequence||!canExport()||selected.path!==state.displayOutput.path||selected.name!==state.displayOutput.name)return;await saveBlob(blob,selected.name,'image/png');}catch(e){error(e.message);}};
  $('openPng').onclick=()=>{if(canExport())window.open(assetURL(state.displayOutput.path),'_blank','noopener');};
  $('saveModel').onclick=async()=>{try{if(state.pendingCalibration)await state.calibrationQueue;await saveBlob(new Blob([JSON.stringify(state.calibration,null,2)],{type:'application/json'}),'HARDYS_photo_calibration.json','application/json');}catch(e){error(e.message);}};
  $('loadModel').onchange=async e=>{
    const f=e.target.files[0];e.target.value='';if(!f)return;
    const read=++state.calibrationReadSequence;
    try{
      const text=await f.text();
      if(read!==state.calibrationReadSequence)return;
      const doc=JSON.parse(text);
      if(!Array.isArray(doc?.anchors))throw Error('올바른 보정 기준 JSON이 아닙니다.');
      await saveCalibration(doc);
    }catch(e){if(read===state.calibrationReadSequence)error(e.message);}
  };
  $('resetModel').onclick=async()=>{try{await saveCalibration({},'/api/reset');}catch(e){error(e.message);}};
  $('colorDialogBtn').onclick=()=>{$('colorDialog').showModal();checkColor(state.colorKind);};$('closeColor').onclick=()=>$('colorDialog').close();
  $('colorDialog').addEventListener('close',()=>resetColorResult());
  $('colorMode').onchange=()=>{updateColorModeDescription();checkColor(state.colorKind);};
  $('checkHex').onclick=()=>checkColor();$('checkCmyk').onclick=()=>checkColor('cmyk');
  $('colorPicker').oninput=()=>{$('hexInput').value=$('colorPicker').value;state.colorKind='rgb';resetColorResult();};$('colorPicker').onchange=()=>checkColor();
  $('hexInput').oninput=()=>{state.colorKind='rgb';resetColorResult();};$('hexInput').onkeydown=e=>{if(e.key==='Enter')checkColor();};
  ['c','m','y','k'].forEach(name=>{$(name+'Input').oninput=()=>{state.colorKind='cmyk';resetColorResult();};$(name+'Input').onkeydown=e=>{if(e.key==='Enter')checkColor('cmyk');};});
  setupPresets();updateColorModeDescription();
  $('helpBtn').onclick=()=>$('help').showModal();$('closeHelp').onclick=()=>$('help').close();
  const drop=$('drop');drop.ondragover=e=>{e.preventDefault();drop.classList.add('drag');};drop.ondragleave=()=>drop.classList.remove('drag');drop.ondrop=e=>{e.preventDefault();drop.classList.remove('drag');importFile(e.dataTransfer.files[0]);};
  let syncing=false;['beforeStage','afterStage'].forEach(id=>$(id).onscroll=()=>{if(syncing)return;const from=$(id),to=$(id==='beforeStage'?'afterStage':'beforeStage');syncing=true;to.scrollTop=from.scrollTop;to.scrollLeft=from.scrollLeft;requestAnimationFrame(()=>syncing=false);});
}
async function init(){try{bind();const result=await request('/api/state');state.catalog=result.catalog;state.calibration=result.calibration;if(result.migration_notice){$('migrationNotice').hidden=false;$('migrationNotice').textContent=result.migration_notice.message;}state.photo=state.catalog.photo;$('photoImage').src=assetURL(state.photo);fillCases();paintAnchors();await selectCase(state.catalog.cases[0].id);}catch(e){error(e.message);status('START.cmd로 다시 실행해 주세요');}}
init();

