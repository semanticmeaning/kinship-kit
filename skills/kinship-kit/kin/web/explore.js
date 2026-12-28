'use strict';
const W=window.EXPLORE_I18N, $=id=>document.getElementById(id), lang=document.documentElement.lang;
const params=new URLSearchParams(location.search), isMap=params.get('view')==='map';
const text=(tag,value,cls)=>{const n=document.createElement(tag);n.textContent=value??'';if(cls)n.className=cls;return n;};
const link=(label,href)=>{const a=text('a',label);a.href=href;return a;};
const normal=s=>String(s??'').normalize('NFKC').toLocaleLowerCase().replace(/ё/g,'е');
const docLevel=v=>v==='doc1'||v==='doc2';
let D,people,places,land=[],page=0,zoom=1,currentEvents=[];
$('tree-link').href='index.'+lang+'.html';
$('index-link').href='explore.'+lang+'.html?view=index';
$('map-link').href='explore.'+lang+'.html?view=map';
$(isMap?'map-link':'index-link').setAttribute('aria-current','page');
$('language-link').href='explore.'+(lang==='ru'?'en':'ru')+'.html?view='+(isMap?'map':'index');
$('language-link').onclick=()=>{try{localStorage.setItem('kin-lang',lang==='ru'?'en':'ru');}catch(e){}};
$('page-title').textContent=isMap?W.mapTitle:W.indexTitle;
$('intro').textContent=isMap?W.mapIntro:W.indexIntro;
$('index-view').hidden=isMap;$('map-view').hidden=!isMap;
$('status-label').hidden=isMap;$('person-label').hidden=!isMap;$('mode-label').hidden=!isMap;
function profile(pid,label){return link(label||people.get(pid)?.name||pid,'index.'+lang+'.html#'+encodeURIComponent(pid));}
function docs(node,items){
 const box=document.createElement('div');box.className='docs';
 for(const d of items||[])for(const f of d.f||[]){
  const label=(d.locator||d.note||W.openRecord)+(d.pdf_page?' · '+W.page+' '+d.pdf_page:((items||[]).reduce((n,x)=>n+(x.f||[]).length,0)>1?' · '+f:''))+(d.role?' · '+W['role_'+d.role]:'');
  const a=link(label,'docs/'+encodeURIComponent(d.a)+'/'+encodeURIComponent(f)+(d.pdf_page?'#page='+d.pdf_page:''));
  a.title=d.a+' · '+f;
  a.target='_blank';a.rel='noopener noreferrer';box.append(a);
 }
 if(box.childElementCount)node.append(box);else node.append(text('div',W.noFile,'meta'));
}
function pill(value,label){return text('span',label||W[value]||value,'pill '+value);}
function renderIndex(){
 const q=normal($('search').value),status=$('status').value;
 const rows=(D.document_index?.rows||[]).filter(r=>(!status||r.link_status===status)&&(!q||normal([r.name,r.place,r.date,r.source,r.reference,r.details,people.get(r.person)?.name].join(' ')).includes(q)));
 const count=Math.ceil(rows.length/50);page=Math.min(page,Math.max(0,count-1));
 $('result-count').textContent=W.results+' '+rows.length;
 const root=$('index-results');root.replaceChildren();
 if(!rows.length)root.append(text('li',(D.document_index?.rows||[]).length?W.emptyIndex:W.noIndex,'empty'));
 for(const r of rows.slice(page*50,(page+1)*50)){
  const row=document.createElement('li');row.className='ix-row';row.dataset.mention=r.id;
  const name=document.createElement('div');name.append(text('h2',r.name),text('div',r.id,'ref'));
  if(r.person&&people.has(r.person))name.append(profile(r.person),document.createElement('br'));
  name.append(pill(r.link_status));
  const details=document.createElement('div');
  if(r.role)details.append(text('div',W.role+': '+(r.role==='other'?W.role_other:W[r.role]||W.role_other),'meta'));
  if(r.date)details.append(text('div',W.date+': '+r.date,'meta'));
  if(r.age)details.append(text('div',W.age+': '+r.age,'meta'));
  if(r.place)details.append(text('div',r.place,'meta'));
  if(r.details)details.append(text('div',r.details,'meta'));
  const source=document.createElement('div');source.append(text('h2',r.source),text('div',r.artifact+(r.reference?' · '+r.reference:''),'ref'));
  if(!r.docs?.some(d=>d.locator||d.pdf_page))source.append(text('div',W.noLocator,'meta'));
  docs(source,r.docs);
  if(/^https?:\/\//.test(r.url||'')){const a=link(W.openRecord+' ↗',r.url);a.target='_blank';a.rel='noopener noreferrer';source.append(a);}
  row.append(name,details,source);root.append(row);
 }
 $('prev').disabled=page===0;$('next').disabled=!count||page>=count-1;
 $('page-count').textContent=W.page+' '+(count?page+1:0)+' '+W.of+' '+count;
}
const svgNS='http://www.w3.org/2000/svg';
function svg(tag,attrs={},value){const n=document.createElementNS(svgNS,tag);for(const[k,v]of Object.entries(attrs))n.setAttribute(k,String(v));if(value!==undefined)n.textContent=value;return n;}
function segment(a,b){
 const [lat1,lon1]=a,[lat2,lon2]=b;
 if(Math.abs(lon2-lon1)<=180)return `M${lon1},${-lat1}L${lon2},${-lat2}`;
 const adjusted=lon2+(lon2>lon1?-360:360);
 if(adjusted===lon1)return `M${lon1},${-lat1}L${lon1},${-lat2}M${lon2},${-lat1}L${lon2},${-lat2}`;
 const edge=adjusted>lon1?180:-180,t=(edge-lon1)/(adjusted-lon1),y=-(lat1+t*(lat2-lat1));
 return `M${lon1},${-lat1}L${edge},${y}M${-edge},${y}L${lon2},${-lat2}`;
}
function drawMap(){
 const root=$('map-svg');root.replaceChildren();
 const shown=new Map();for(const e of currentEvents){const p=places.get(e.place);if(p?.coordinates)shown.set(p.id,p);}
 const values=[...shown.values()],xs=values.map(p=>p.coordinates[1]),ys=values.map(p=>-p.coordinates[0]);
 let x=-180,y=-90,width=360,height=180;
 if(values.length){const minx=Math.min(...xs),maxx=Math.max(...xs),miny=Math.min(...ys),maxy=Math.max(...ys);width=Math.min(360,Math.max(12,(maxx-minx)*1.5));height=Math.min(180,Math.max(10,(maxy-miny)*1.6));x=Math.max(-180,Math.min(180-width,(minx+maxx-width)/2));y=Math.max(-90,Math.min(90-height,(miny+maxy-height)/2));}
 root.setAttribute('viewBox',[x,y,width,height].join(' '));root.style.width=100*zoom+'%';root.style.height=100*zoom+'%';
 const bounds=root.getBoundingClientRect(),pixels=Math.min(bounds.width/width,bounds.height/height)||1;
 const step=width>120?30:width>50?10:width>25?5:width>10?2:1;
 for(let lon=-180;lon<=180;lon+=step)root.append(svg('path',{class:'gridline',d:`M${lon},-90V90`}));
 for(let lat=-90;lat<=90;lat+=step)root.append(svg('path',{class:'gridline',d:`M-180,${-lat}H180`}));
 for(const ring of land)root.append(svg('path',{class:'land',d:ring.map(([lon,lat],i)=>(i?'L':'M')+lon+','+(-lat)).join('')+'Z'}));
 for(let lon=Math.ceil(x/step)*step;lon<x+width;lon+=step)root.append(svg('text',{class:'coordinate',x:lon,y:y+14/pixels,'font-size':10/pixels},lon+'°'));
 for(let lat=Math.ceil(y/step)*step;lat<y+height;lat+=step)root.append(svg('text',{class:'coordinate',x:x+4/pixels,y:lat,'font-size':10/pixels},(-lat)+'°'));
 const byId=new Map(currentEvents.map(e=>[e.id,e]));
 for(const m of D.place_map?.movements||[]){
  const a=byId.get(m.from),b=byId.get(m.to);if(!a||!b||($('mode').value==='conf'&&!docLevel(m.level)))continue;
  const pa=places.get(a.place),pb=places.get(b.place);if(!pa?.coordinates||!pb?.coordinates)continue;
  const p=svg('path',{class:'route'+(docLevel(m.level)?'':' weak'),d:segment(pa.coordinates,pb.coordinates)});p.append(svg('title',{},m.claim+' · '+m.text));root.append(p);
 }
 const radius=6/pixels;
 for(const p of values){
  const [lat,lon]=p.coordinates,g=svg('g',{role:'button',tabindex:'0','aria-label':p.name});
  const label=(p.precision==='approximate'?'≈ ':'')+p.name;
  const right=lon>x+width*.65;
  g.append(svg('circle',{fill:'transparent',cx:lon,cy:-lat,r:22/pixels}),svg('circle',{class:'point '+p.precision,cx:lon,cy:-lat,r:radius}),svg('title',{},label),svg('text',{class:'map-label',x:lon+radius*(right?-1.8:1.8),y:-lat-radius,'font-size':13/pixels,'text-anchor':right?'end':'start'},label));
  const choose=()=>{$('search').value=p.name;zoom=1;renderMap();};
  g.addEventListener('click',choose);g.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();choose();}});root.append(g);
 }
}
function renderMap(){
 const q=normal($('search').value),pid=$('person').value,confirmed=$('mode').value==='conf';
 currentEvents=(D.place_map?.events||[]).filter(e=>(!pid||e.person===pid)&&(!confirmed||docLevel(e.level))&&(!q||normal([people.get(e.person)?.name,places.get(e.place)?.name,e.date,e.text,e.claim].join(' ')).includes(q)));
 $('result-count').textContent=W.results+' '+currentEvents.length;
 const root=$('map-results');root.replaceChildren();
 if(!currentEvents.length)root.append(text('li',(D.place_map?.events||[]).length?W.emptyMap:W.noMap,'empty'));
 for(const e of [...currentEvents].sort((a,b)=>a.date.localeCompare(b.date)||a.id.localeCompare(b.id))){
  const p=places.get(e.place),row=document.createElement('li');row.className='event';row.dataset.event=e.id;
  row.append(profile(e.person),text('h2',(W[e.kind]||W.other)+(e.date?' · '+e.date:'')),text('div',p?.name||'','meta'),pill(e.level));
  row.append(text('div',!p?.coordinates?W.noCoordinates:p.precision==='approximate'?W.approximate:W.exact,'meta'));
  if(p?.jurisdictions)row.append(text('div',p.jurisdictions,'meta'));
  row.append(text('div',e.claim,'ref'),text('p',e.text,'meta'));docs(row,e.docs);root.append(row);
 }
 const ids=new Set(currentEvents.map(e=>e.id));
 const moves=(D.place_map?.movements||[]).filter(m=>ids.has(m.from)&&ids.has(m.to)&&(!confirmed||docLevel(m.level)));
 if(moves.length){const heading=text('li',W.movements,'event');root.append(heading);for(const m of moves){const row=document.createElement('li');row.className='event';row.append(text('div',m.claim,'ref'),pill(m.level),text('p',m.text,'meta'));docs(row,m.docs);root.append(row);}}
 drawMap();
}
function render(){if(!D)return;isMap?renderMap():renderIndex();}
$('search').addEventListener('input',()=>{page=0;zoom=1;render();});
for(const id of ['status','person','mode'])$(id).addEventListener('change',()=>{page=0;zoom=1;render();});
$('clear').onclick=()=>{$('search').value='';$('status').value='';$('person').value='';$('mode').value='research';page=0;zoom=1;render();};
$('prev').onclick=()=>{page--;renderIndex();};$('next').onclick=()=>{page++;renderIndex();};
$('zoom-in').onclick=()=>{zoom=Math.min(6,zoom*1.5);drawMap();};$('zoom-out').onclick=()=>{zoom=Math.max(1,zoom/1.5);drawMap();};$('fit').onclick=()=>{zoom=1;drawMap();};
(async()=>{
 try{
  const response=await fetch('tree.json',{cache:'no-store'});if(!response.ok)throw Error('tree');D=await response.json();
  people=new Map(D.persons.map(p=>[p.id,p]));places=new Map((D.place_map?.places||[]).map(p=>[p.id,p]));
  $('case-title').textContent=D.meta.title||'';$('scope').textContent=D.meta.profile==='public'?W.publicScope:W.privateScope;document.title=(isMap?W.mapTitle:W.indexTitle)+(D.meta.title?' · '+D.meta.title:'');
  for(const p of D.persons){const o=text('option',p.name);o.value=p.id;$('person').append(o);}
  if(people.has(params.get('person')))$('person').value=params.get('person');
  if(isMap){try{const r=await fetch('land.json');if(!r.ok)throw Error('land');land=await r.json();}catch(e){$('error').hidden=false;$('error').textContent=W.basemapError;}}
  render();window.__EXPLORE_READY=true;
 }catch(e){$('error').hidden=false;$('error').textContent=W.loadError;}
})();
