/* Trusted diagnostic, run only by kin site check on an isolated local copy. */
'use strict';
(async()=>{
 const pause=ms=>new Promise(r=>setTimeout(r,ms));
 const report={states:[],galleries:[],errors:[],files:[],complete:false};
 const error=(where,message)=>report.errors.push({where,message:String(message)});
 const loaded=new Map();
 async function checkFile(g,where){
  const url='docs/'+encodeURIComponent(g.a)+'/'+encodeURIComponent(g.f);
  if(loaded.has(url))return loaded.get(url);
  loaded.set(url,null);
  try{
   const r=await fetch(url);if(!r.ok)throw Error('HTTP '+r.status);
   const bytes=await r.arrayBuffer();if(!bytes.byteLength)throw Error('empty file');
   if(g.k==='img'){
    const img=new Image();img.src=url;
    await Promise.race([img.decode(),pause(8000).then(()=>{throw Error('image timeout');})]);
    if(!img.naturalWidth)throw Error('image has no dimensions');
   }
   report.files.push({url,kind:g.k,bytes:bytes.byteLength});
   const detail={text:g.k==='txt'?new TextDecoder().decode(bytes):null};loaded.set(url,detail);return detail;
  }catch(e){error(where,url+': '+e);}
 }
 async function gallery(person,tab){
  S.sel=person;S.tab='person';S.ptab=tab;renderPanel();$(tab==='family'?'t-fam':'t-res').click();
  const pane=$(tab==='family'?'pf':'pr'),seen=new Set();
  for(const button of pane.querySelectorAll('[data-doc]')){
   const key=button.dataset.doc;if(seen.has(key))continue;seen.add(key);
   const expected=(DOCREF.get(key)?.docs||[]).flatMap(d=>d.f.map(f=>({...d,f})));
   if(!expected.length){error(key,'document button has no files');continue;}
   button.click();
   const actual=G.map(g=>[g.a,g.f,g.pdf_page||null,g.locator||'',g.role||'']);
   const wanted=expected.map(g=>[g.a,g.f,g.pdf_page||null,g.locator||'',g.role||'']);
   if(JSON.stringify(actual)!==JSON.stringify(wanted))error(key,'gallery differs from the binding');
   if($('vthumbs').querySelectorAll('[data-k]').length!==expected.length)error(key,'thumbnail count');
   for(let i=0;i<G.length;i++){
    const g=G[i];$('vthumbs').querySelector('[data-k="'+i+'"]').click();
    if(gi!==i)error(key,'thumbnail does not select its document');
    const expectedUrl='docs/'+encodeURIComponent(g.a)+'/'+encodeURIComponent(g.f)+(g.k==='pdf'&&g.pdf_page?'#page='+g.pdf_page:'');
    if(g.k==='pdf'){
     const frame=$('stage').querySelector('iframe');
     if(!frame||frame.getAttribute('src')!==expectedUrl)error(key,'PDF artifact/file/page');
    }
    if(g.k==='img'&&($('vimg').hidden||$('vimg').getAttribute('src')!==expectedUrl))error(key,'image artifact/file');
    if(!['pdf','img','txt'].includes(g.k)&&$('stage').querySelector('.other a')?.getAttribute('href')!==expectedUrl)error(key,'download artifact/file');
    if(g.locator&&!$('vcap').textContent.includes(g.locator))error(key,'locator missing from caption');
    if(g.role&&!$('vcap').querySelector('.doc-role'))error(key,'support/opposition role missing');
    const detail=await checkFile(g,key);
    if(g.k==='txt'&&detail){
     const deadline=Date.now()+5000;while($('stage').querySelector('pre')?.textContent!==detail.text&&Date.now()<deadline)await pause(20);
     if($('stage').querySelector('pre')?.textContent!==detail.text)error(key,'text viewer differs from document');
    }
   }
   if(G.length>1){$('vnext').click();if(gi!==0)error(key,'next does not wrap');$('vprev').click();if(gi!==G.length-1)error(key,'previous does not wrap');}
   document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));
   if(!$('viewer').hidden)error(key,'Escape does not close viewer');
   report.galleries.push({person,tab,key,documents:expected.length});
  }
 }
 try{
  const start=Date.now();while(typeof D==='undefined'||!D?.persons||!LAY||!CL){if(Date.now()-start>20000)throw Error('tree did not initialise');await pause(50);}
  const ids=D.persons.filter(p=>!p.pot).map(p=>p.id),matrix=window.KIN_CHECK_OPTIONS.matrix;
  const families=(D.families||[]).map(f=>f.key);
  for(const mode of ['hyp','conf','rej']){
   const states=matrix?[{name:'initial'},{name:'expanded'},...ids.map(focus=>({name:'focus',focus})),...families.map(family=>({name:'family',family}))]:[{name:'initial'},{name:'expanded'}];
   for(const state of states){
    S.sel=null;S.expanded.clear();S.forced.clear();applyFamFilter(null);setMode(mode,false);
    if(state.name==='expanded')for(const p of D.persons)if(!p.pot)S.expanded.add(p.id);
    if(state.focus&&allowed(P.get(state.focus))){revealPath(state.focus);S.sel=state.focus;}
    if(state.family){setFamMode(true,false);applyFamFilter(state.family);}
    relayout(null,false);if(S.sel)focusPerson(S.sel,false);
    await pause(30); // includes queued row-height recalculation; no animations
    const metrics=layoutMetrics();
    const where=[mode,state.name,state.focus||state.family||''].join('/');
    for(const key of ['notAllowed','cardOverlap','nonfinite'])if(metrics[key]?.length)error(where,key+': '+JSON.stringify(metrics[key].slice(0,8)));
    for(const key of ['under','overlap'])if(metrics[key])error(where,key+': '+metrics[key]+' '+JSON.stringify(metrics[key+'Ex']));
    const edges=$('edges');if(+edges.getAttribute('width')<=0||+edges.getAttribute('height')<=0)error(where,'SVG has no dimensions');
    report.states.push({mode,...state,...metrics});
   }
   if(matrix||mode==='rej')for(const id of ids){await gallery(id,'family');await gallery(id,'research');}
  }
  report.complete=true;
 }catch(e){error('runner',e.stack||e);}
 await fetch('/__kin_check',{method:'POST',headers:{'Content-Type':'application/json','X-Kin-Check':window.KIN_CHECK_OPTIONS.token},body:JSON.stringify(report)});
})();
