'use strict'
;(()=>{
let reinforcementRound=2,ownerSeatPrompted=false,rttPending=null;
const $=id=>document.getElementById(id),canvas=$('map'),ctx=canvas.getContext('2d'),params=new URLSearchParams(location.search)
let catalog,state,entries={},room=params.get('game'),token=params.get('token'),actor='S',selected=null,mode='select',route=[],attackers=[],targetCell=null
let scale=.12,ox=0,oy=0,images=new Map(),drag=null,hover=null,inspectData=null,busy=false,lastRevision=-1,planChoice=new Set(),personal=null
let manualSeat=false,refreshSerial=0,decisionSelection=null,decisionFocusKey=null
let inspectionKey=null,inspectionRequestKey=null,inspectionCache=new Map(),rosterRows=new Map(),rosterSignature=null,drawQueued=false,logSignature=null
let deployGroup=null,deployAuto=true,pendingPlacement=null,campPreview=null,campSerial=0,campLoading=false
let inspecting=false,inspectionSerial=0,inspectionController=null,pointCache={},hoverRoute=null,deploymentFacing=0,deploymentMode=null,unitMenuOpen=false,holdTimer=null,dragTarget=null
const dock=document.createElement('div');dock.id='unit-dock';$('board').append(dock)
const turnbar=document.createElement('div');turnbar.id='turn-actions';$('board').append(turnbar)
const choices=document.createElement('div');choices.id='decision-sheet';$('board').append(choices)
const deploymentTray=document.createElement('div');deploymentTray.id='deployment-tray';$('board').append(deploymentTray)
const stackDialog=document.createElement('dialog');stackDialog.id='stack-picker';document.body.append(stackDialog)
const recordDialog=document.createElement('dialog');recordDialog.id='unit-record';document.body.append(recordDialog)
document.body.dataset.mobilePanel='board'
const mobileNav=document.createElement('nav');mobileNav.id='mobile-nav';mobileNav.setAttribute('aria-label','游戏面板')
function mobilePanel(panel){document.body.dataset.mobilePanel=panel;for(const b of mobileNav.children)if(b.dataset.panel)b.setAttribute('aria-pressed',String(b.dataset.panel===panel));if(panel==='board')requestAnimationFrame(size)}
for(const [panel,label]of [['board','地图'],['units','部队'],['orders','行动']]){const b=document.createElement('button');b.textContent=label;b.dataset.panel=panel;b.onclick=()=>mobilePanel(panel);mobileNav.append(b)}
document.querySelector('main').before(mobileNav);mobilePanel('board')
const quickUndo=document.createElement('button');quickUndo.id='quick-undo';quickUndo.textContent='撤销';quickUndo.disabled=true;quickUndo.setAttribute('aria-label','撤销上一步');quickUndo.onclick=undoAction;mobileNav.append(quickUndo)
if(matchMedia('(pointer: coarse)').matches)$('tip').textContent='点选 · 长按行动 · 拖棋子移动 · 双指缩放'
const mapImage=new Image();mapImage.src='assets/map.png?v=20261008-terrain7';mapImage.onload=()=>draw()
const names={S:'顺军',W:'吴军',Q:'清军',WQ:'吴清军',Both:'双方',None:'已结束',Observer:'观战'}
function unpack(x){if(Array.isArray(x))return x.map(unpack);if(x&&typeof x==='object'){if(x.$set||x.$tuple)return (x.$set||x.$tuple).map(unpack);return Object.fromEntries(Object.entries(x).map(([k,v])=>[k,unpack(v)]))}return x}
function routeLabel(p){const route=Array.isArray(p)?p:p.route;return (p.column?'收纵队，':'')+route.map(x=>x.join('/')).join(' → ')}
function boardLog(){return $('board_log')||$('log')}
function toast(s){const dialog=document.querySelector('dialog[open]');if(dialog){let notice=dialog.querySelector('.dialog-notice');if(!notice){notice=document.createElement('p');notice.className='dialog-notice';notice.setAttribute('role','status');dialog.append(notice)}notice.textContent=s;notice.hidden=false;setTimeout(()=>notice.hidden=true,6000)}else{$('toast').textContent=s;$('toast').style.display='block';setTimeout(()=>$('toast').style.display='none',6000)}}
async function api(endpoint,body){let u=new URL('/api/'+endpoint,location.origin);if(room)u.searchParams.set('game',room);if(token)u.searchParams.set('token',token);u.searchParams.set('actor',actor)
 const res=await fetch(u,{method:body?'POST':'GET',headers:body?{'Content-Type':'application/json'}:{},body:body?JSON.stringify(body):undefined});const data=await res.json();if(!res.ok){const error=Error(data.error);error.status=res.status;throw error}return data}
async function act(cmd,args={}){
 if(busy||state?.readonly)return false;
 const nextMode=cmd==='turn'||cmd==='pivot'?'move':cmd==='move'&&['move','march','withdraw'].includes(mode)?mode:'select';
 if(window.RTT_MODE){if(!send_action('command',['execute',{cmd,args}])){toast('请等候当前行动完成');return false}rttPending={cmd,args,nextMode,wasUnplaced:cmd==='deploy'&&!deploymentObject(args.uid)?.position,revision:state.revision};busy=true;pendingPlacement=null;renderHUD();return true}
 const intent=actionContext(state,cmd,args),wasUnplaced=cmd==='deploy'&&!deploymentObject(args.uid)?.position;busy=true;pendingPlacement=null;renderHUD();
 try{if(state.mode==='online'){if(!await refresh())return false;if(intent!==actionContext(state,cmd,args)){toast('局面已更新，请按当前局面选择行动');return false}}try{await api('action',{cmd,args,revision:state.revision})}catch(error){if(error.status!==409)throw error;if(!await refresh())return false;if(intent!==actionContext(state,cmd,args)){toast('局面已更新，请按当前局面选择行动');return false}await api('action',{cmd,args,revision:state.revision})};mode=state.state==='deploy'?'deploy':nextMode;clearCampPreview();unitMenuOpen=false;mobilePanel('board');route=[];hoverRoute=null;targetCell=null;inspectData=null;manualSeat=false;if(['activate','finish','attack','resolve'].includes(cmd))attackers=[];lastRevision=-1;await refresh();if(state.state!=='deploy'&&mode==='deploy'){mode='select';renderSelected();draw()}if(wasUnplaced&&args.position&&deployAuto)await nextDeployment(args.uid);return true}
 catch(e){toast(e.message);if(/局面已变化/.test(e.message)){lastRevision=-1;await refresh()}return false}
 finally{busy=false;renderHUD()}
}
function actionContext(s,cmd,args){
 // A changed prompt or acting unit must never inherit a click from the previous view.
 const u=args.uid?s.units?.[args.uid]:null,l=args.leader_id?s.leaders?.[args.leader_id]:null;
 return JSON.stringify([s.state,s.round,s.active,s.role,s.activation,s.window,s.prompt,s.retreat_uid,s.retreat_paths,s.round_end,s.escape_paths,u,l,cmd==='plan'?s.submitted?.includes(actor):null,cmd==='activate'?s.groups?.find(g=>g.id===args.gid):null]);
}
function mapDecision(){
 if(!state||state.readonly||!['S','WQ'].includes(actor)||(state.active!==actor&&state.active!=='Both'))return null;
 let kind,uid,options,stay;
 if(state.prompt?.kind==='evade'&&state.prompt.owner===actor){kind='evade';uid=state.prompt.target;stay=state.prompt.options.find(o=>o.value===null);options=state.prompt.options.filter(o=>o.value!==null).map(o=>({raw:o.value,route:o.value.map(c=>[c])}))}
 else if(state.retreat_uid){kind='retreat';uid=state.retreat_uid;options=(state.retreat_paths||[]).map(o=>({raw:o,route:Array.isArray(o)?o:o.route}))}
 else if(state.round_end){const ids=Object.keys(state.escape_paths||{});if(!ids.length)return null;kind='escape';uid=ids.includes(decisionSelection?.uid)?decisionSelection.uid:ids[0];options=state.escape_paths[uid].map(o=>({raw:o,route:Array.isArray(o)?o:o.route}))}
 else return null;
 return {kind,uid,options,stay,key:JSON.stringify([state.revision,actor,kind,uid]),label:{evade:'避战',retreat:'退却',escape:'逃亡'}[kind]};
}
function decisionChoice(d){return decisionSelection?.key===d.key?d.options[decisionSelection.index]:null}
function chooseDecisionCell(cell){const d=mapDecision();if(!d)return false;const index=d.options.findIndex(o=>o.route.at(-1)?.includes(cell));if(index<0){toast('请选择黄色终点');return true}decisionSelection={key:d.key,uid:d.uid,cell,index};renderControls();draw();return true}
function focusDecision(){const d=mapDecision();if(!d){decisionFocusKey=null;return}if(d.key===decisionFocusKey)return;decisionFocusKey=d.key;
 const origin=state.units[d.uid]?.position||[],cells=[...new Set([...origin,...d.options.flatMap(o=>o.route.flat())])];if(!cells.length)return;
 const ps=cells.map(point),xs=ps.map(p=>p[0]),ys=ps.map(p=>p[1]),b=canvas.getBoundingClientRect(),minX=Math.min(...xs),maxX=Math.max(...xs),minY=Math.min(...ys),maxY=Math.max(...ys),h=Math.max(150,b.height-180);
 mobilePanel('board');scale=Math.min(1.6,(b.width-60)/(maxX-minX+70),(h-60)/(maxY-minY+70));ox=b.width/2-(minX+maxX)/2*scale;oy=h/2+25-(minY+maxY)/2*scale;draw();
}
function renderMapDecision(box,d){
 text(box,`${entries[d.uid]?.name||d.uid} ${d.uid} · ${d.label}`,'decision-title');
 if(d.kind==='escape'&&Object.keys(state.escape_paths).length>1){const picker=select(box,'溃兵',Object.keys(state.escape_paths).map(uid=>[uid,`${entries[uid]?.name||uid} ${uid}`]),d.uid);picker.onchange=()=>{decisionSelection={uid:picker.value};decisionFocusKey=null;renderControls();focusDecision()}}
 const choice=decisionChoice(d),buttons=document.createElement('div');buttons.className='decision-tools';
 if(choice){text(box,routeLabel(choice.raw instanceof Array&&typeof choice.raw[0]==='string'?choice.route:choice.raw),'decision-route');const matches=d.options.map((o,i)=>o.route.at(-1).includes(decisionSelection.cell)?i:null).filter(i=>i!==null);
  if(matches.length>1)btn(buttons,`换一条路线 ${matches.indexOf(decisionSelection.index)+1}/${matches.length}`,()=>{decisionSelection.index=matches[(matches.indexOf(decisionSelection.index)+1)%matches.length];renderControls();draw()});
  btn(buttons,'确认'+d.label,()=>{const now=mapDecision();if(!now||now.key!==d.key)return;const selectedChoice=decisionChoice(now);if(selectedChoice)act(now.kind==='evade'?'answer':now.kind,{uid:now.uid,...(now.kind==='evade'?{value:selectedChoice.raw}:{option:selectedChoice.raw})})},'primary');
 }else if(d.options.length)text(box,'点黄色终点查看路线','decision-route');
 else if(d.kind!=='evade')btn(buttons,d.kind==='retreat'?'无完整退路：执行堵退结果':'无路，退出',()=>act(d.kind,{uid:d.uid}));
 if(d.stay)btn(buttons,'留位',()=>act('answer',{value:null}));box.append(buttons);
}
function drawMapDecision(){const d=mapDecision();if(!d)return;for(const cell of new Set(d.options.flatMap(o=>o.route.at(-1))))hex(cell,'#dfb54c55','#9d7124');for(const cell of state.units[d.uid]?.position||[])circle(cell,'#9163b3',23);
 const choice=decisionChoice(d);if(!choice)return;const ps=[state.units[d.uid]?.position?.[0],...choice.route.map(p=>p[0])].filter(Boolean).map(point);ctx.beginPath();ps.forEach((p,i)=>i?ctx.lineTo(...p):ctx.moveTo(...p));ctx.strokeStyle='#754b9a';ctx.lineWidth=4/scale;ctx.stroke();for(const cell of choice.route.at(-1))hex(cell,'#a780c888','#754b9a');
 if(ps.length>1){const a=ps.at(-2),b=ps.at(-1),angle=Math.atan2(b[1]-a[1],b[0]-a[0]);ctx.beginPath();ctx.moveTo(b[0]-14/scale*Math.cos(angle-.55),b[1]-14/scale*Math.sin(angle-.55));ctx.lineTo(...b);ctx.lineTo(b[0]-14/scale*Math.cos(angle+.55),b[1]-14/scale*Math.sin(angle+.55));ctx.stroke()}
}
function point(id){if(pointCache[id])return pointCache[id];let c=catalog.cells[id],m=catalog.map;return pointCache[id]=[(c.x-m.viewbox[0])*m.width/m.viewbox[2],(c.y-m.viewbox[1])*m.height/m.viewbox[3]]}
function image(id,face){let e=entries[id];if(!e)return null;let p=face==='damaged'?e.back:e.front;if(!p)return null;p='assets/'+p;if(!images.has(p)){let im=new Image();im.src=p;im.onload=draw;images.set(p,im)}return images.get(p)}
function size(){let b=canvas.getBoundingClientRect(),d=devicePixelRatio||1;canvas.width=Math.round(b.width*d);canvas.height=Math.round(b.height*d);draw()}
function fit(){mobilePanel('board');let b=canvas.getBoundingClientRect();scale=Math.min(b.width/catalog.map.width,b.height/catalog.map.height)*.94;ox=(b.width-catalog.map.width*scale)/2;oy=(b.height-catalog.map.height*scale)/2;draw()}
function focus(id='33-35',zoom=1.2){mobilePanel('board');let p=point(id),b=canvas.getBoundingClientRect();scale=zoom;ox=b.width/2-p[0]*scale;oy=b.height/2-p[1]*scale;draw()}
function zoom(f,x=canvas.clientWidth/2,y=canvas.clientHeight/2){let ns=Math.min(5,Math.max(.04,scale*f));ox=x-(x-ox)*ns/scale;oy=y-(y-oy)*ns/scale;scale=ns;draw()}
function circle(id,color,r=25){let p=point(id);ctx.beginPath();ctx.arc(...p,r,0,Math.PI*2);ctx.strokeStyle=color;ctx.lineWidth=3/scale;ctx.stroke()}
function hex(id,fill,stroke,label){let p=point(id);if(p[0]*scale+ox<-70||p[0]*scale+ox>canvas.clientWidth+70||p[1]*scale+oy<-70||p[1]*scale+oy>canvas.clientHeight+70)return;let n=catalog.cells[id].neighbours.find(Boolean),q=point(n),radius=Math.hypot(p[0]-q[0],p[1]-q[1])/Math.sqrt(3)*.97;ctx.beginPath();for(let i=0;i<6;i++){let a=(30+i*60)*Math.PI/180,x=p[0]+Math.cos(a)*radius,y=p[1]+Math.sin(a)*radius;i?ctx.lineTo(x,y):ctx.moveTo(x,y)}ctx.closePath();ctx.fillStyle=fill;ctx.fill();if(stroke){ctx.strokeStyle=stroke;ctx.lineWidth=1.2/scale;ctx.stroke()}if(label&&scale>=.7){ctx.fillStyle='#164e69';ctx.font=`${Math.max(11/scale,12)}px Microsoft YaHei`;ctx.textAlign='center';ctx.fillText(label,p[0],p[1]+5)}}
function moveOptions(){return !state?.readonly&&inspectData?.uid===selected?inspectData.moves||[]:[]}
function automaticMove(){return mode==='select'&&state?.activation?.phase==='operations'||mode==='select'&&state?.leaders[selected]}
function draw(){if(drawQueued)return;drawQueued=true;requestAnimationFrame(()=>{drawQueued=false;drawNow()})}
function visible(p,margin=100){return p[0]*scale+ox>=-margin&&p[0]*scale+ox<=canvas.clientWidth+margin&&p[1]*scale+oy>=-margin&&p[1]*scale+oy<=canvas.clientHeight+margin}
function drawNow(){if(!catalog)return;let d=devicePixelRatio||1;ctx.setTransform(d,0,0,d,0,0);ctx.clearRect(0,0,canvas.width/d,canvas.height/d);ctx.translate(ox,oy);ctx.scale(scale,scale);if(mapImage.complete&&mapImage.naturalWidth)ctx.drawImage(mapImage,0,0,catalog.map.width,catalog.map.height)
 if(inspectData&&!mapDecision()){if(mode==='deploy')for(let p of inspectData.deployment||[])hex(p,'#38927024','#35846755');if(automaticMove()||['move','leader','march','withdraw'].includes(mode))for(let m of moveOptions())hex(m.position[0],m.stop?'#d6a43e4c':'#2788b34a',m.stop?'#a77b20aa':'#267facaa',String(m.cost));if(mode==='enter')for(let p of state.reinforcements.find(x=>x.group===state.units[selected]?.group)?.entries||[])hex(p,'#976bba55','#7450a0','入口');if(mode==='fire')for(let p of new Set((inspectData.targets||[]).map(t=>t.target_cell)))hex(p,'#c13e3866','#a52620');if(mode==='attack')for(let p of inspectData.melee_cells||[])hex(p,'#c13e3866','#a52620');if(mode==='advance')for(let p of inspectData.advances||[])hex(p.position[0],'#2788b355','#267fac');if(mode==='pivot')for(let p of inspectData.pivots||[])hex(p.cell,'#976bba55','#7450a0',String(p.cost));if(mode==='climb'||mode==='descend')for(let p of inspectData[mode==='climb'?'climb_cells':'descend_cells']||[])hex(p,'#976bba55','#7450a0')}
 drawMapDecision()
 if(hover)circle(hover,'#806639',22);if(targetCell)circle(targetCell,'#983e37',27)
 if(!mapDecision()&&(route.length||hoverRoute)){let shown=route.length?route:hoverRoute,ps=shown.map(p=>point(Array.isArray(p)?p[0]:p));ctx.beginPath();let origin=state?.units[selected]?.position?.[0]||state?.leaders[selected]?.position;if(origin)ctx.moveTo(...point(origin));for(let p of ps)ctx.lineTo(...p);ctx.strokeStyle='#185c99';ctx.lineWidth=3/scale;ctx.stroke();for(let p of shown)circle(Array.isArray(p)?p[0]:p,'#185c99',9)}
 if(!state)return
 let occupancy={};for(let u of Object.values(state.units))if(u.position&&!u.removed)(occupancy[u.position[0]]??=[]).push(u)
 for(let [cell,us] of Object.entries(occupancy)){us.sort((a,b)=>(a.id===selected)-(b.id===selected));us.forEach((u,i)=>drawPiece(u,cell,i,us.length))}
 for(let e of Object.values(state.equipment))if(e.position&&!e.destroyed)drawItem(e,e.position,-18,-18,30)
 let ls={};for(let l of Object.values(state.leaders))if(l.position&&!l.removed)(ls[l.position]??=[]).push(l)
 for(let [cell,list]of Object.entries(ls))list.forEach((l,i)=>drawItem(l,cell,20+i*10,-22-i*10,30))
 if(state.state==='deploy'){
  const ghosts=[...(campPreview?.items||[])];const cell=dragTarget||hover;
  if(mode==='deploy'&&selected&&cell&&inspectData?.deployment.includes(cell)){const e=entries[selected],position=[cell];if(e.footprint_hexes===2)position.push(catalog.cells[cell].neighbours[(deploymentFacing+2)%6]);ghosts.push({uid:selected,position,facing:deploymentFacing})}
  ctx.save();ctx.globalAlpha=.65;for(const g of ghosts){let ps=g.position.map(point),p=ps.length===2?[(ps[0][0]+ps[1][0])/2,(ps[0][1]+ps[1][1])/2]:ps[0],w=ps.length===2?76:46;for(let cell of g.position)hex(cell,'#42aa6733','#276a45');let im=image(g.uid);if(im?.complete){ctx.save();ctx.translate(...p);ctx.rotate((g.facing||0)*Math.PI/3);ctx.drawImage(im,-w/2,-23,w,46);ctx.restore()}}ctx.restore()
 }
 if(dragTarget&&drag?.unitId){let origin=state.units[selected]?.position?.[0]||state.leaders[selected]?.position;if(origin){let a=point(origin),b=point(dragTarget),m=moveOptions().find(m=>m.position[0]===dragTarget),legal=!!m||mode==='deploy'&&inspectData?.deployment?.includes(dragTarget)||mode==='fire'&&inspectData?.targets?.some(t=>t.target_cell===dragTarget)||mode==='attack'&&inspectData?.melee_cells?.includes(dragTarget),angle=Math.atan2(b[1]-a[1],b[0]-a[0]);ctx.strokeStyle=legal?'#176ab0':'#ba4439';ctx.lineWidth=4/scale;if(!m){ctx.beginPath();ctx.moveTo(...a);ctx.lineTo(...b);ctx.stroke()}ctx.beginPath();ctx.moveTo(...b);ctx.lineTo(b[0]-18/scale*Math.cos(angle-.5),b[1]-18/scale*Math.sin(angle-.5));ctx.moveTo(...b);ctx.lineTo(b[0]-18/scale*Math.cos(angle+.5),b[1]-18/scale*Math.sin(angle+.5));ctx.stroke();const label=m?`${m.cost} 移动力`:inspecting?'计算中':legal?({deploy:'部署',fire:'射击',attack:'近战'}[mode]||'移动'):'不可达';ctx.font=`bold ${14/scale}px Microsoft YaHei`;let w=ctx.measureText(label).width;ctx.fillStyle='#fffdf2f5';ctx.fillRect(b[0]-w/2-7/scale,b[1]-33/scale,w+14/scale,24/scale);ctx.fillStyle=legal?'#176ab0':'#a13228';ctx.textAlign='center';ctx.fillText(label,b[0],b[1]-16/scale)}}
}
function drawItem(o,cell,dx,dy,w){let p=point(cell);if(!visible(p))return;let im=image(o.id);if(im?.complete)ctx.drawImage(im,p[0]+dx-w/2,p[1]+dy-w/2,w,w);if(o.id===selected){ctx.strokeStyle='#00dbe7';ctx.lineWidth=3/scale;ctx.strokeRect(p[0]+dx-w/2,p[1]+dy-w/2,w,w)}}
function drawPiece(u,cell,i,n){let p=point(cell),w=46,h=46;if(u.position.length===2){let b=point(u.position[1]);p=[(p[0]+b[0])/2,(p[1]+b[1])/2];w=76}
 p=[p[0]+(i-(n-1)/2)*9,p[1]+(i-(n-1)/2)*8];if(!visible(p))return;ctx.save();ctx.translate(...p);ctx.rotate(u.facing*Math.PI/3);let im=image(u.id,u.face);if(im?.complete)ctx.drawImage(im,-w/2,-h/2,w,h);else{ctx.fillStyle=u.army==='S'?'#a14e43':u.army==='Q'?'#487451':'#666';ctx.fillRect(-w/2,-h/2,w,h)}
 if(state.activation?.units?.includes(u.id)||state.eligible?.includes(u.id)){ctx.strokeStyle='#5fd900';ctx.lineWidth=2/scale;ctx.strokeRect(-w/2-2,-h/2-2,w+4,h+4)}
 if(u.id===selected||attackers.includes(u.id)){ctx.strokeStyle=u.id===selected?'#00dbe7':'#dc7730';ctx.lineWidth=4/scale;ctx.strokeRect(-w/2-3,-h/2-3,w+6,h+6)}ctx.restore()
 if(u.routed||u.charge||u.formation==='column'){ctx.fillStyle='#faf3df';ctx.fillRect(p[0]-24,p[1]+20,48,14);ctx.fillStyle=u.routed?'#a02f27':'#4e5948';ctx.font='12px Microsoft YaHei';ctx.textAlign='center';ctx.fillText(u.routed?'溃退':u.charge?'冲锋':'纵队',p[0],p[1]+31)}
}
function nearest(x,y){let px=(x-ox)/scale,py=(y-oy)/scale,best=null,min=Infinity;for(let k of Object.keys(catalog.cells)){let p=point(k),d=(p[0]-px)**2+(p[1]-py)**2;if(d<min){min=d;best=k}}return min<2300?best:null}
function objectsAt(cell){if(!state)return[];return [...Object.values(state.units).filter(u=>u.position?.includes(cell)&&!u.removed),...Object.values(state.leaders).filter(l=>l.position===cell&&!l.removed),...Object.values(state.equipment).filter(e=>e.position===cell&&!e.destroyed)].map(x=>x.id)}
function finishInspection(data,key){
 inspectData=data;inspectionKey=key;inspectionCache.set(key,data);while(inspectionCache.size>24)inspectionCache.delete(inspectionCache.keys().next().value);inspecting=false;renderSelected();draw();
 const pending=pendingPlacement;if(pending&&pending.uid===selected&&pending.revision===state.revision&&pending.facing===deploymentFacing){pendingPlacement=null;deploy(pending.cell)}
}
async function loadInspection(){
 const id=selected;if(!id||!state)return;const revision=state.revision,kind=mode==='march'?'march':mode==='withdraw'?'withdraw':state.leaders[id]?'leader':'tactical';
 const key=JSON.stringify([revision,actor,id,kind,deploymentFacing,deploymentMode||null]);
 if(inspecting&&inspectionRequestKey===key)return;
 if(inspectionKey===key&&inspectData)return;
 inspectionController?.abort();const serial=++inspectionSerial;inspectionRequestKey=key;
 if(inspectionCache.has(key)){finishInspection(inspectionCache.get(key),key);return}
 inspectionController=new AbortController();inspectData=null;inspecting=true;renderHUD();draw();
 if(window.RTT_MODE){send_query('inspect:'+serial+':'+id,{serial,kind,facing:deploymentFacing,unit_mode:deploymentMode||null});return}
 let u=new URL('/api/inspect',location.origin);for(let [k,v]of Object.entries({game:room,token,actor,uid:id,kind,facing:deploymentFacing,unit_mode:deploymentMode||''}))u.searchParams.set(k,v);
 try{let res=await fetch(u,{signal:inspectionController.signal}),data=await res.json();if(serial!==inspectionSerial||selected!==id||state.revision!==revision)return;if(!res.ok)throw Error(data.error);finishInspection(data,key)}
 catch(e){if(e.name!=='AbortError'&&serial===inspectionSerial){toast(e.message);pendingPlacement=null}}
 finally{if(serial===inspectionSerial){inspecting=false;renderHUD()}}
}
async function choose(id,options={}){pendingPlacement=null;clearCampPreview();unitMenuOpen=false;selected=id;if(state.state==='deploy')deployGroup=entries[id].group_id||'staff';const placed=deploymentObject(id)?.position;if(placed||!options.keepFacing)deploymentFacing=state.units[id]?.facing||0;deploymentMode=state.units[id]?.mode||null;route=[];hoverRoute=null;targetCell=null;mode=state?.state==='deploy'&&sameArmy(entries[id])&&!state.ready.includes(actor)?'deploy':'select';inspectData=null;mobilePanel('board');renderSelected();renderRoster();draw();let o=state.units[id]||state.leaders[id]||state.equipment[id],p=Array.isArray(o?.position)?o.position[0]:o?.position;p=p||state.reinforcements.find(x=>x.group===state.units[id]?.group)?.entries?.[0];if(p&&!options.keepView){const q=point(p);if(scale<.65||q[0]*scale+ox<35||q[0]*scale+ox>canvas.clientWidth-35||q[1]*scale+oy<55||q[1]*scale+oy>canvas.clientHeight-160)focus(p,Math.max(scale,1.05))}else if(!options.keepView&&scale<.5)focus(actor==='S'?'20-30':'40-30',1);await loadInspection()}
function pickStack(ids){stackDialog.replaceChildren();text(stackDialog,'选择同格棋子');for(let id of ids){let b=btn(stackDialog,`${entries[id].name} · ${id}`,()=>{stackDialog.close();choose(id)},'stack-choice');let im=document.createElement('img');im.src='assets/'+entries[id].front;b.prepend(im)}btn(stackDialog,'关闭',()=>stackDialog.close());stackDialog.showModal()}
function executeDestination(cell){let m=moveOptions().find(m=>m.position[0]===cell);if(!m)return false;let l=state.leaders[selected];if(l){if(state.chiefs[actor]?.id===selected)act('relocate',{route:m.route});else act('move_leader',{leader_id:selected,destination:cell,route:m.route})}else act('move',{uid:selected,route:m.route,kind:mode==='march'?'march':mode==='withdraw'?'withdraw':'tactical'});return true}
function clickCell(cell){if(!cell)return;hover=cell;let c=catalog.cells[cell];$('cellinfo').textContent=`${cell} · ${c.terrain} · 高度${c.ground_elevation??0}级`
 if(busy)return
 if(chooseDecisionCell(cell))return
 if((automaticMove()||['move','leader','march','withdraw'].includes(mode))&&executeDestination(cell))return
 if(mode==='deploy'){deploy(cell);return}
 if(mode==='camp'){previewCamp(cell);return}
 if(mode==='reinforcement_config'){targetCell=cell;renderSelected();draw();return}
 if(mode==='enter'){
  if(route.length&&!catalog.cells[route.at(-1)].neighbours.includes(cell)){toast('请逐格选择入场路线');return}
  route.push(cell);renderSelected();draw();return
 }
 if(['haul','transport'].includes(mode)){
  let u=state.units[selected],p=route.length?route.at(-1):(u?.position||[state.leaders[selected]?.position]);p=Array.isArray(p)?p:[p]
  if(!catalog.cells[p[0]].neighbours.includes(cell)){toast('请逐格选择相邻路线');return}
  let dest=[cell];if(u?.position.length===2){if(u.formation==='column')dest=[cell,p[0]];else{let dir=catalog.cells[p[0]].neighbours.indexOf(cell),n=catalog.cells[p[1]].neighbours[dir];if(!n){toast('第二端超出地图');return}dest.push(n)}}
  route.push(mode==='leader'?cell:dest);renderSelected();draw();return
 }
 if(mode==='fire'){let ids=[...new Set((inspectData?.targets||[]).filter(t=>t.target_cell===cell).map(t=>t.uid))];if(ids.length===1){act('fire',{uid:selected,target:ids[0],target_cell:cell});return}if(!ids.length){toast('此格没有可射击的目标');return}}
 if(mode==='attack'&&(inspectData?.melee_cells||[]).includes(cell)){act('attack',{cell,attackers:attackers.length?attackers:[selected]});return}
 if(mode==='advance'){let m=inspectData?.advances?.find(p=>p.position[0]===cell);if(m){act('advance',{index:state.activation.combats.length-1,uid:selected,destination:m.position});return}}
 if(mode==='climb'&&inspectData?.climb_cells?.includes(cell)){act('climb',{uid:selected,target:cell});return}
 if(mode==='descend'&&inspectData?.descend_cells?.includes(cell)){act('descend_wall',{uid:selected,target:cell});return}
 if(mode==='pivot'){const opts=(inspectData?.pivots||[]).filter(p=>p.cell===cell);if(opts.length===1){act('pivot',{uid:selected,destination:opts[0].position,new_facing:opts[0].facing});return}if(opts.length>1){stackDialog.replaceChildren();text(stackDialog,'选择回旋方向');for(let p of opts)btn(stackDialog,`${(p.facing-state.units[selected].facing+6)%6===1?'右':'左'}回旋 · 支点${p.position.find(x=>state.units[selected].position.includes(x))} · ${p.cost} 移动力`,()=>{stackDialog.close();act('pivot',{uid:selected,destination:p.position,new_facing:p.facing})});btn(stackDialog,'关闭',()=>stackDialog.close());stackDialog.showModal();return}}
 if(['fire','attack','climb','descend','advance','structure','gate','pivot'].includes(mode)){targetCell=cell;renderSelected();draw();return}
 let ids=objectsAt(cell);if(ids.length===1)choose(ids[0]);else if(ids.length>1)pickStack(ids);else{if(['move','leader','march','withdraw'].includes(mode))toast(inspecting?'正在计算可走区域':'请点击高亮的可达格');draw()}
}
const pointers=new Map();let pinch=null
function pinchState(){const[a,b]=[...pointers.values()];return {d:Math.hypot(a.x-b.x,a.y-b.y),x:(a.x+b.x)/2,y:(a.y+b.y)/2}}
canvas.addEventListener('pointerdown',e=>{if(e.pointerType==='mouse'&&e.button!==0)return;pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});canvas.setPointerCapture(e.pointerId);clearTimeout(holdTimer);if(pointers.size===1){let b=canvas.getBoundingClientRect(),cell=nearest(e.clientX-b.left,e.clientY-b.top),ids=objectsAt(cell),candidate=ids.includes(selected)?selected:ids.find(id=>state.units[id])||ids[0];drag={x:e.clientX,y:e.clientY,ox,oy,moved:false,threshold:e.pointerType==='touch'?12:5,unitId:!mapDecision()&&candidate&&sameArmy(entries[candidate])?candidate:null,holdId:mapDecision()?null:candidate};holdTimer=setTimeout(()=>{if(drag&&!drag.moved&&drag.holdId){drag.held=true;if(selected!==drag.holdId){const id=drag.holdId;choose(id).then(()=>{if(selected===id){unitMenuOpen=true;renderHUD()}})}else{unitMenuOpen=true;renderHUD()}}},480)}else{drag=null;dragTarget=null;hoverRoute=null;pinch=pinchState()}})
canvas.addEventListener('pointermove',e=>{let b=canvas.getBoundingClientRect();if(pointers.has(e.pointerId))pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});if(pointers.size>=2){const next=pinchState();if(pinch&&pinch.d>0){zoom(next.d/pinch.d,pinch.x-b.left,pinch.y-b.top);ox+=next.x-pinch.x;oy+=next.y-pinch.y;draw()}pinch=next;return}if(drag){let dx=e.clientX-drag.x,dy=e.clientY-drag.y;if(Math.hypot(dx,dy)>drag.threshold){clearTimeout(holdTimer);drag.moved=true}if(drag.moved){if(drag.fromTray&&Math.abs(dy)<25&&e.clientY>=deploymentTray.getBoundingClientRect().top){drag.trayScrolling=true;deploymentTray.querySelector('.deployment-pieces').scrollLeft=drag.trayScrollLeft-dx;return}drag.trayScrolling=false;if(drag.unitId&&!drag.held){if(selected!==drag.unitId)choose(drag.unitId);unitMenuOpen=false;dragTarget=nearest(e.clientX-b.left,e.clientY-b.top);hoverRoute=moveOptions().find(m=>m.position[0]===dragTarget)?.route||null;renderHUD();draw()}else if(!drag.held){ox=drag.ox+dx;oy=drag.oy+dy;draw()}}}else{let c=nearest(e.clientX-b.left,e.clientY-b.top);if(c&&c!==hover){hover=c;hoverRoute=moveOptions().find(m=>m.position[0]===c)?.route||null;let v=catalog.cells[c];$('cellinfo').textContent=`${c} · ${v.terrain} · 高度${v.ground_elevation??0}级`;draw()}}})
function releasePointer(e,cancelled){if(!pointers.has(e.pointerId))return;clearTimeout(holdTimer);let b=canvas.getBoundingClientRect(),tap=!cancelled&&pointers.size===1&&drag&&!drag.moved&&!drag.held&&!drag.fromTray,drop=!cancelled&&pointers.size===1&&drag?.moved&&drag.unitId&&!drag.held&&!drag.trayScrolling,cell=e.clientX>=b.left&&e.clientX<=b.right&&e.clientY>=b.top&&e.clientY<=b.bottom?nearest(e.clientX-b.left,e.clientY-b.top):null;pointers.delete(e.pointerId);pinch=null;const p=[...pointers.values()][0];drag=p?{x:p.x,y:p.y,ox,oy,moved:true,threshold:12}:null;dragTarget=null;hoverRoute=null;if(tap)clickCell(cell);else if(drop){if(mode==='deploy'){if(cell)deploy(cell)}else if(inspecting)toast('范围还在计算，稍候再拖动');else if(mode==='fire'||mode==='attack')clickCell(cell);else if(!executeDestination(cell))toast('此格不可达')}renderHUD();draw()}
canvas.addEventListener('pointerup',e=>releasePointer(e,false));canvas.addEventListener('pointercancel',e=>releasePointer(e,true))
canvas.addEventListener('lostpointercapture',e=>releasePointer(e,true))
canvas.addEventListener('contextmenu',e=>{e.preventDefault();let b=canvas.getBoundingClientRect(),ids=objectsAt(nearest(e.clientX-b.left,e.clientY-b.top));if(ids.length){let id=ids.includes(selected)?selected:ids[0];if(id!==selected)choose(id).then(()=>{unitMenuOpen=true;renderHUD()});else{unitMenuOpen=true;renderHUD()}}})
canvas.addEventListener('wheel',e=>{e.preventDefault();let b=canvas.getBoundingClientRect();zoom(e.deltaY<0?1.15:1/1.15,e.clientX-b.left,e.clientY-b.top)},{passive:false})
function btn(parent,text,handler,className=''){let b=document.createElement('button');b.textContent=text;b.className=className;b.onclick=()=>{const before=mode;handler();if(mode!==before&&mode!=='select')mobilePanel('board');renderHUD()};parent.append(b);return b}
function select(parent,label,opts,value){let row=document.createElement('label');row.textContent=label+' ';let s=document.createElement('select');for(let [v,t]of opts){let o=document.createElement('option');o.value=v;o.textContent=t;s.append(o)}if(value!==undefined)s.value=value;row.append(s);parent.append(row);return s}
function text(parent,t,cls=''){let p=document.createElement('p');p.textContent=t;p.className=cls;parent.append(p);return p}
function cancelSelection(){pendingPlacement=null;clearCampPreview();inspectionSerial++;inspectionController?.abort();inspecting=false;selected=null;mode='select';route=[];hoverRoute=null;targetCell=null;inspectData=null;renderSelected();renderRoster();draw()}
function mirror(parent,source,label){const b=btn(parent,label||source.textContent,()=>{unitMenuOpen=false;source.click();renderHUD()});b.disabled=busy||source.disabled;return b}
function showOrders(){mobilePanel('orders');$('selected').scrollIntoView({block:'nearest'})}
function showRecord(){if(!selected)return;let e=entries[selected],u=state.units[selected],l=state.leaders[selected];recordDialog.replaceChildren();text(recordDialog,e.name+' · '+selected,'decision-title');text(recordDialog,(names[e.army]||'')+' · '+(e.group_name||e.rank||''));let imgs=document.createElement('div');imgs.className='record-faces';for(let [path,label]of [[e.front,'完整面'],[e.back,'受损面']])if(path){let c=document.createElement('div'),im=document.createElement('img');im.src='assets/'+path;c.append(im);text(c,label);imgs.append(c)}recordDialog.append(imgs);if(u){for(let [m,d]of Object.entries(e.modes||{})){text(recordDialog,m==='mounted'?'骑乘':'徒步','decision-title');for(let [face,label]of [['full','完整'],['damaged','受损']]){let v=d[face];if(v)text(recordDialog,`${label}：攻击 ${v.A} · 防御 ${v.D} · 凝聚 ${v.T} · 火力 ${v.F}`)}text(recordDialog,'移动力 '+d.MP)}text(recordDialog,'兵力 '+e.SP+' · '+e.footprint_hexes+' 格');if(e.traits?.length)text(recordDialog,'特性：'+e.traits.join('、'));if(u.routed)text(recordDialog,'当前溃退');if(e.NR)text(recordDialog,'溃退后不能恢复')}if(l)text(recordDialog,`策略 ${l.S} · 魅力 ${l.C} · 指挥范围 ${l.R}`);btn(recordDialog,'关闭',()=>recordDialog.close());recordDialog.showModal()}
function deploymentObject(id){return state.units[id]||state.leaders[id]||state.equipment[id]||state.ammo[id]}
function deploymentEntries(gid=deployGroup){return catalog.entries.filter(e=>sameArmy(e)&&(e.group_id||'staff')===gid&&($('filter').value==='all'||!e.optional))}
function clearCampPreview(){campSerial++;campPreview=null;campLoading=false}
function selectDeploymentCamp(gid){clearCampPreview();deployGroup=gid;const list=deploymentEntries();const next=list.find(e=>!deploymentObject(e.id)?.position)||list[0];if(next)choose(next.id,{keepFacing:true,keepView:scale>=.5});else renderHUD()}
async function nextDeployment(uid){const list=deploymentEntries();const remaining=list.filter(e=>!deploymentObject(e.id)?.position);if(remaining.length)await choose(remaining[0].id,{keepFacing:true,keepView:true});else{mode='deploy';renderSelected();toast('本营已摆完，可拖动棋子调整阵形')}}
function rotateDeployment(delta){if(busy)return;deploymentFacing=(deploymentFacing+delta+6)%6;pendingPlacement=null;renderSelected();loadInspection();const pos=deploymentObject(selected)?.position;if(mode!=='camp'&&pos)pendingPlacement={uid:selected,cell:Array.isArray(pos)?pos[0]:pos,revision:state.revision,facing:deploymentFacing};if(campPreview)previewCamp(campPreview.anchor);draw()}
async function previewCamp(anchor){if(!anchor||busy)return;const gid=deployGroup,revision=state.revision,serial=++campSerial;campPreview=null;campLoading=true;renderHUD();draw();try{if(window.RTT_MODE){send_query('deploy-preview:'+serial,{serial,gid,anchor,facing:deploymentFacing});return}const q=new URLSearchParams({gid,anchor,facing:deploymentFacing});const data=await api('deploy-preview?'+q);if(serial!==campSerial||state.revision!==revision||deployGroup!==gid||mode!=='camp')return;campPreview=data;}catch(e){if(serial===campSerial)toast(e.message)}finally{if(!window.RTT_MODE&&serial===campSerial){campLoading=false;renderHUD();draw()}}}
function renderDeployment(){
 const open=state?.state==='deploy'&&!state.readonly&&['S','WQ'].includes(actor)&&!state.ready.includes(actor);deploymentTray.hidden=!open;document.body.classList.toggle('deploying',open);if(!open)return
 if(drag?.fromTray&&drag.moved)return;const oldScroll=deploymentTray.querySelector('.deployment-pieces')?.scrollLeft||0;deploymentTray.replaceChildren();const all=catalog.entries.filter(e=>sameArmy(e)&&($('filter').value==='all'||!e.optional)),groups=[...new Set(all.map(e=>e.group_id||'staff'))];if(!groups.includes(deployGroup))deployGroup=groups[0]
 const top=document.createElement('div');top.className='deployment-top';deploymentTray.append(top);const picker=document.createElement('select');picker.setAttribute('aria-label','选择布阵营');for(let gid of groups){const list=all.filter(e=>(e.group_id||'staff')===gid),done=list.filter(e=>deploymentObject(e.id)?.position).length;let o=document.createElement('option');o.value=gid;o.textContent=(list[0].group_name||'统帅与器材')+' · '+done+'/'+list.length;picker.append(o)}picker.value=deployGroup;picker.disabled=busy;picker.onchange=()=>selectDeploymentCamp(picker.value);top.append(picker)
 const auto=document.createElement('label'),check=document.createElement('input');check.type='checkbox';check.checked=deployAuto;check.onchange=()=>deployAuto=check.checked;auto.append(check,'连续摆放');top.append(auto)
 const toggle=btn(top,'增援',()=>{$('filter').value=$('filter').value==='all'?'base':'all';renderRoster();renderHUD()});toggle.setAttribute('aria-pressed',String($('filter').value==='all'))
 const list=deploymentEntries(),strip=document.createElement('div');strip.className='deployment-pieces';deploymentTray.append(strip);for(let e of list){const placed=!!deploymentObject(e.id)?.position,b=document.createElement('button');b.className='deployment-piece'+(e.id===selected?' chosen':'')+(placed?' placed':'');b.dataset.uid=e.id;b.disabled=busy;b.setAttribute('aria-label',e.name+' '+e.id+' '+(placed?'已摆放':'待摆放'));let im=document.createElement('img');im.src='assets/'+e.front;let label=document.createElement('span');label.textContent=e.name;let small=document.createElement('small');small.textContent=(placed?'✓ ':'')+e.id;b.append(im,label,small);strip.append(b)}
 const controls=document.createElement('div');controls.className='deployment-tools';deploymentTray.append(controls);const e=entries[selected],own=e&&sameArmy(e);const title=document.createElement('span');title.className='deployment-current';title.textContent=own?e.name+' '+selected+' '+['→','↘','↙','←','↖','↗'][deploymentFacing]:'选棋子后点格摆放';controls.append(title)
 if(own){btn(controls,'↶',()=>rotateDeployment(-1)).setAttribute('aria-label','部署左转');btn(controls,'↷',()=>rotateDeployment(1)).setAttribute('aria-label','部署右转');if(e.allowed_modes?.length>1){btn(controls,deploymentMode==='mounted'?'骑乘':'徒步',()=>{const modes=e.allowed_modes;deploymentMode=modes[(modes.indexOf(deploymentMode)+1)%modes.length];pendingPlacement=null;renderSelected();loadInspection();const pos=deploymentObject(selected)?.position;if(pos)pendingPlacement={uid:selected,cell:Array.isArray(pos)?pos[0]:pos,revision:state.revision,facing:deploymentFacing}})}if(deploymentObject(selected)?.position)btn(controls,'收回',()=>act('deploy',{uid:selected,position:null}))}
 const group=deployGroup!=='staff',rein=state.reinforcements.find(r=>r.group===deployGroup);if(group&&!rein){btn(controls,mode==='camp'?'逐枚摆放':'整营布置',()=>{clearCampPreview();mode=mode==='camp'?'deploy':'camp';renderHUD();draw()})}if(rein)text(controls,'第'+rein.round+'回合增援')
 const message=document.createElement('div');message.className='deployment-message';deploymentTray.append(message);if(campLoading)message.textContent='正在预览整营位置…';else if(campPreview){message.textContent='预览 '+campPreview.anchor;btn(message,'确认摆放',()=>{const p=campPreview;act('deploy_camp',{gid:p.gid,anchor:p.anchor,facing:p.facing})});btn(message,'取消',()=>{clearCampPreview();renderHUD();draw()})}else if(mode==='reinforcement_config'){message.textContent=`第${reinforcementRound}回合增援 · 点击地图边缘格`;if(targetCell)btn(message,'确定入口 '+targetCell,()=>act('reinforcement_config',{gid:entries[selected].group_id,entry:targetCell,round:reinforcementRound}));btn(message,'取消',()=>{mode='deploy';targetCell=null;renderSelected();draw()})}else message.textContent=busy?'正在执行…':pendingPlacement?'正在核对位置…':mode==='camp'?'点格预览整营，确认后可逐枚调整':'拖棋子到地图，或选棋子后连续点格摆放'
 for(let b of deploymentTray.querySelectorAll('button'))b.disabled=b.disabled||busy
 strip.scrollLeft=oldScroll;if(selected!==deploymentTray.dataset.selection){deploymentTray.dataset.selection=selected||'';if(selected)requestAnimationFrame(()=>{const b=strip.querySelector('[data-uid="'+selected+'"]');if(b&&(b.offsetLeft<strip.scrollLeft||b.offsetLeft+b.offsetWidth>strip.scrollLeft+strip.clientWidth))strip.scrollLeft=b.offsetLeft-strip.clientWidth/2+b.offsetWidth/2})}
}
deploymentTray.addEventListener('pointerdown',e=>{const card=e.target.closest('[data-uid]');if(!card||busy||e.button&&e.pointerType==='mouse')return;e.preventDefault();const id=card.dataset.uid;clearCampPreview();mode='deploy';pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});canvas.setPointerCapture(e.pointerId);drag={x:e.clientX,y:e.clientY,ox,oy,moved:false,threshold:e.pointerType==='touch'?12:5,unitId:id,fromTray:true,trayScrollLeft:deploymentTray.querySelector('.deployment-pieces')?.scrollLeft||0};choose(id,{keepFacing:true,keepView:true})})
function renderHUD(){
 updateGameControls();
 renderDeployment();
 dock.replaceChildren();turnbar.replaceChildren();choices.replaceChildren();if(!state){dock.hidden=true;return}
 const decision=mapDecision(),controlButtons=[...$('controls').querySelectorAll('button')],my=!state.readonly&&actor!=='Observer'&&(state.active===actor||state.active==='Both');
 const title=document.createElement('span');title.className='phase-label';title.textContent=state.prompt?.title||$('phase').textContent+(state.activation?' · '+state.activation.group:'');turnbar.append(title)
 if(decision){choices.hidden=false;renderMapDecision(choices,decision)}else if(!state.prompt||state.readonly){
  const essential=controlButtons.filter(b=>/^(布阵完成|确定本营行动部队|结束移动射击|投骰结算|结束本营行动|本时点不插入|开始回合结算|结算回合|本方先动|本方后动)/.test(b.textContent));
  for(let b of essential){let label=b.textContent.replace('确定本营行动部队','开始部队行动').replace('结束移动射击，进入近战','进入近战').replace('本时点不插入','继续').replace('投骰结算本场近战','结算近战');let clone=mirror(turnbar,b,label);if(label==='结束本营行动'&&state.activation?.combats.some(c=>!c.resolved))clone.disabled=true}
  if(state.window&&my&&controlButtons.some(b=>b.textContent.startsWith('尝试')||b.textContent.startsWith('插入亲率')))btn(turnbar,'再动选择',()=>mobilePanel('orders'))
  if(state.state==='deploy'&&state.ready.includes(actor))text(turnbar,'等待对方完成布阵');else if(!essential.length&&my&&!state.retreat_uid&&!state.round_end&&state.state!=='finished')btn(turnbar,state.state==='planning'?'回合准备':state.window?'再动与亲率':'选择营',()=>mobilePanel('orders'))
 }else{
  choices.hidden=false;text(choices,state.prompt.title,'decision-title');for(let b of controlButtons)mirror(choices,b);if(!controlButtons.length)text(choices,'等待对方选择');
 }
 if(!decision&&state.retreat_uid){choices.hidden=false;for(let b of controlButtons)mirror(choices,b)}
 if(!decision&&state.round_end)choices.hidden=true
 if(state.readonly||!state.prompt&&!state.retreat_uid&&!state.round_end)choices.hidden=true
 dock.hidden=!selected||!!state.prompt||!!state.retreat_uid||!!state.round_end||state.state==='deploy';if(dock.hidden)return
 let e=entries[selected],u=state.units[selected],l=state.leaders[selected],obj=u||l||state.equipment[selected]||state.ammo[selected];
 const head=document.createElement('div');head.className='unit-head';dock.append(head);let im=document.createElement('img');im.src='assets/'+(u?.face==='damaged'?e.back:e.front);head.append(im);let info=document.createElement('div');info.className='unit-summary';head.append(info);text(info,e.name+' · '+selected,'unit-name');
 let status=busy?'正在执行…':inspecting?'正在计算范围…':state.state==='finished'?'对局已结束':!sameArmy(e)?names[e.army]+' · 查看资料':state.state==='deploy'?(mode==='camp'?'点击地图放置整营':'点击绿色格部署'):state.state==='planning'?'回合准备':state.state==='initiative'?'决定先手':state.active!==actor&&state.active!=='Both'&&!l?'等待对方行动':!state.activation&&!l?'本营尚未激活':u&&!u.position&&state.reinforcements.some(x=>x.group===u.group&&x.round<=state.round)?'增援待入场 · 点击登记入口':state.activation?.phase==='command'&&!l?'本营已激活，点击“开始部队行动”':u&&!state.eligible?.includes(selected)?'本队不在本次指挥范围':u?.routed?'溃退 · 可尝试重整':mode==='fire'?'点击红色目标射击':mode==='attack'?'点击红色目标近战':mode==='pivot'?'点击紫色格回旋':mode==='climb'?'点击紫色格攀墙':mode==='descend'?'点击紫色格下墙':mode==='haul'?'点击相邻格规划牵引路线':mode==='transport'?'点击相邻格规划运弹路线':mode==='structure'?'点击城门或薄墙，确认作业':mode==='gate'?'点击本队控制的城门':moveOptions().length?'点亮格或拖动棋子 · 黄色格到达即停':u?.mp_left===0?'移动力已用完':'长按棋子选择行动';
 text(info,status,'unit-state');if(u)text(info,`攻击 ${u.values.A}  防御 ${u.values.D}  凝聚 ${u.values.T}  火力 ${u.values.F}  · 移动 ${u.mp_left}/${u.MP}`,'unit-values');else if(l)text(info,`策略 ${l.S}  魅力 ${l.C}  指挥 ${l.R}`,'unit-values');
 btn(head,unitMenuOpen?'收起':'行动',()=>{unitMenuOpen=!unitMenuOpen;renderHUD()});btn(head,'×',cancelSelection).setAttribute('aria-label','取消选中')
 if(u&&sameArmy(e)&&my&&state.activation?.phase==='operations'&&state.eligible?.includes(selected)&&!u.routed){
  const tools=document.createElement('div');tools.id='movement-tools';dock.append(tools);
  if(u.position?.length===1){
   for(const [key,steps,label]of [['left',-1,'↶ 左转'],['right',1,'右转 ↷']]){let b=btn(tools,label,()=>act('turn',{uid:selected,steps}));b.disabled=busy||inspecting||inspectData?.actions?.[key]!==true;b.setAttribute('aria-label',steps<0?'左转60度':'右转60度')}
   text(tools,['→','↘','↙','←','↖','↗'][u.facing]+' · 转60°用1移动力','facing-status');
   if(!inspecting&&inspectData?.actions?.left!==true&&inspectData?.actions?.right!==true)text(tools,inspectData?.actions?.left||'当前不能转向','turn-reason');
  }else if(u.position?.length===2){
   let b=btn(tools,mode==='pivot'?'取消回旋':'↶ 回旋 ↷',()=>startMode(mode==='pivot'?'move':'pivot'));b.disabled=busy||inspecting||!inspectData?.pivots?.length;
   text(tools,mode==='pivot'?'点击紫色格，费用显示在格内':'回旋后可继续移动','facing-status');
  }
 }
 const actions=document.createElement('div');actions.className='unit-actions';actions.hidden=!unitMenuOpen;dock.append(actions);btn(actions,'资料',showRecord);btn(actions,'更多',showOrders);if(state.activation?.phase==='operations'&&sameArmy(e)&&state.eligible?.includes(selected)&&u?.position&&(Object.values(state.equipment).some(g=>u.position.includes(g.position))||Object.values(state.ammo).some(a=>u.position.includes(a.position))||catalog.gates.some(g=>u.position.includes(g.control))))btn(actions,'作业',()=>{showOrders();$('selected').querySelector('details').open=true})
 if(state.state==='deploy'&&sameArmy(e)&&!state.ready.includes(actor)){
  for(let id of ['deployFacing','deployMode']){let original=$(id);if(original){let c=original.cloneNode(true);c.id='quick-'+id;c.setAttribute('aria-label',id==='deployFacing'?'部署朝向':'部署模式');c.onchange=()=>{original.value=c.value;original.onchange()};actions.append(c)}}
  for(let b of $('selected').querySelectorAll('button'))if(['放置整营','收回棋子'].includes(b.textContent))mirror(actions,b)
 }else if(sameArmy(e)&&!state.prompt){
  const group=state.groups.find(g=>g.id===(u?.group||l?.group||e.group_id));
  if(group&&my&&!state.activation&&!state.window&&!group.used){let source=controlButtons.find(b=>b.textContent.startsWith('亲率 ')&&b.textContent.includes(group.id))||controlButtons.find(b=>b.textContent.startsWith('直接激活 ')&&b.textContent.includes(group.id))||controlButtons.find(b=>b.textContent.startsWith('自主激活 ')&&b.textContent.includes(group.id));if(source)mirror(turnbar,source,source.textContent.startsWith('自主')?'自主激活本营':'激活本营')}
  const labels={'移动':'移动','行军':'行军','主动脱离':'脱离','左转60°':'↶ 左转','右转60°':'右转 ↷','主动射击':'射击','宣布爆发冲锋':'冲锋','选择近战目标':'近战','加入合攻':'加入合攻','移出合攻':'移出合攻','尝试重整':'重整','展开横队':'展开横队','收为纵队':'收纵队','回旋':'回旋','移动主将（本回合一次）':'移动主将','移动将领':'移动将领','选择入场路线':'部队入场','上马':'上马','下马':'下马','攀墙':'攀墙','从外墙下降':'下墙','推进':'推进','选择本队连续突破':'连续突破','继续突破移动':'突破移动'};
  for(let b of $('selected').querySelectorAll('button'))if(labels[b.textContent]&&inspectData&&!['左转60°','右转60°','回旋'].includes(b.textContent)){const t=b.textContent,a=inspectData?.actions;if(t==='选择入场路线'&&mode==='enter'&&route.length)continue;if(inspectData&&((t==='攀墙'&&!inspectData.climb_cells?.length)||(t==='从外墙下降'&&!inspectData.descend_cells?.length)||(t==='回旋'&&!inspectData.pivots?.length)||(t==='推进'&&!inspectData.advances?.length)||(t==='选择本队连续突破'&&a?.breakthrough!==true)||(t==='主动射击'&&!inspectData.targets?.length)||(t==='尝试重整'&&!inspectData.ralliers?.length)||(t==='下马'&&a?.dismounted!==true)||(t==='上马'&&a?.mounted!==true)||(t==='宣布爆发冲锋'&&a?.charge!==true)||(t.startsWith('左转')&&a?.left!==true)||(t.startsWith('右转')&&a?.right!==true)||(['展开横队','收为纵队'].includes(t)&&a?.formation!==true)))continue;let clone=mirror(actions,b,labels[b.textContent]);const k=b.textContent.startsWith('左转')?'left':b.textContent.startsWith('右转')?'right':b.textContent==='宣布爆发冲锋'?'charge':['展开横队','收为纵队'].includes(b.textContent)?'formation':null;if(k&&inspectData?.actions?.[k]!==undefined&&inspectData.actions[k]!==true){clone.disabled=true;clone.title=inspectData.actions[k]}if(b.textContent==='主动射击'&&inspectData&&!inspectData.targets.length){clone.disabled=true;clone.title='当前没有可射击的目标'}if(['move','march','withdraw','fire','attack','leader'].includes(mode)&&b.textContent===({'move':'移动',march:'行军',withdraw:'主动脱离',fire:'主动射击',attack:'选择近战目标',leader:l?.kind==='chief'?'移动主将（本回合一次）':'移动将领'}[mode]))clone.classList.add('chosen')}
 }
 if(mode!=='select'&&mode!=='deploy'){btn(actions,'取消操作',()=>{mode='select';route=[];targetCell=null;hoverRoute=null;renderSelected();loadInspection();draw()})}
 if(targetCell||route.length){actions.hidden=false;for(let b of $('selected').querySelectorAll('button'))if((b.textContent!=='从外墙下降'||mode==='descend')&&/^(部队入场|执行路线|执行.*路线|确定入口|射击 |宣布近战|开始攀登|从外墙下降|推进至|左回旋|右回旋|开门 |关门 |爆破 |炮击 )/.test(b.textContent))mirror(actions,b)}
 for(let b of dock.querySelectorAll('button'))if(b.textContent!=='资料'&&b.textContent!=='×')b.disabled=b.disabled||busy
}
function sameArmy(e){return e.army==='S'?actor==='S':actor==='WQ'}
function renderRoster(){
 const box=$('roster'),query=$('search').value.trim(),filter=$('filter').value,signature=JSON.stringify([actor,query,filter,state?.revision]);
 if(rosterSignature===signature){for(const [id,row]of rosterRows)row.classList.toggle('selected',id===selected);return}
 rosterSignature=signature;let groups=new Map();
 for(let e of catalog.entries){if(!sameArmy(e)||filter==='base'&&e.optional)continue;let obj=deploymentObject(e.id);if(filter==='placed'&&!obj?.position)continue;if(query&&!`${e.name} ${e.id} ${e.group_name} ${e.commander_name}`.includes(query))continue;let g=e.group_name||'统帅与器材';if(!groups.has(g))groups.set(g,[]);groups.get(g).push(e)}
 const fragment=document.createDocumentFragment();
 for(let [g,list]of groups){let h=document.createElement('div');h.className='camp';h.textContent=g;fragment.append(h);
  for(let e of list){let row=rosterRows.get(e.id);if(!row){row=document.createElement('div');row.className='piece';row.dataset.uid=e.id;row.onclick=()=>choose(e.id);let im=document.createElement('img');im.src='assets/'+e.front;im.loading='lazy';let t=document.createElement('div'),name=document.createElement('span');name.textContent=e.name+' '+e.id;name.className='army'+e.army;t.append(name,document.createElement('small'));row.append(im,t);rosterRows.set(e.id,row)}
   row.classList.toggle('selected',e.id===selected);let obj=deploymentObject(e.id);row.querySelector('small').textContent=obj?.position?(Array.isArray(obj.position)?obj.position.join(' / '):obj.position)+(state?.state==='battle'&&e.group_id?(state.eligible?.includes(e.id)?' · 可行动':state.groups.find(g=>g.id===e.group_id)?.used?' · 基础激活已用':' · 未激活'):''):'待部署';fragment.append(row)
  }
 }box.replaceChildren(fragment)
}
function renderControls(){renderControlsDetails();renderHUD()}
function renderControlsDetails(){let box=$('controls');box.replaceChildren();let s=state;const my=['S','WQ'].includes(actor)&&(s.active===actor||s.active==='Both');$('phase').textContent=({deploy:'自由布阵',planning:'回合准备',initiative:'决定先手',battle:'营行动',finished:'终局'})[s.state];$('status').textContent=`${s.round?'第'+s.round+'回合 · ':''}${names[s.active]||s.active}`
 $('message').textContent=s.prompt?.title||(s.state==='finished'?'':!my?'等待'+names[s.active]:(s.activation?`${s.activation.group} · ${ {command:'先移将领，再确定指挥范围',operations:'移动、射击与作业',combat:'逐场近战',end:'将领后移与结束'}[s.activation.phase]}`:''))
 $('load').hidden=false;if(s.links){$('links').disabled=false}else $('links').disabled=true
 const decision=mapDecision();if(decision){renderMapDecision(box,decision);return}
 if(s.prompt){if(s.prompt.owner===actor)for(let o of s.prompt.options||[])btn(box,o.label,()=>act('answer',{value:o.value}),'choice');return}
 if(s.readonly){text(box,s.state==='finished'?(s.winner==='draw'?'双方战平':names[s.winner]+'获胜'):'历史局面');return}
 if(actor==='Observer'){text(box,'观战席');return}
 if(s.state==='deploy'){
  text(box,'选择部队，点击高亮格布阵。');if(s.ready.includes(actor))text(box,'本方布阵完成，等待对方。');else{btn(box,'布阵完成',()=>act('ready'));if(!window.RTT_MODE)btn(box,'导入本地存档',()=>$('importfile').click())}return
 }
 if(s.state==='planning'){
  if(s.submitted.includes(actor)){text(box,'统筹已提交，等待对方。');return}
  let chief=s.chiefs[actor];text(box,`主帅策略${chief?.S||0}：本回合直接激活与亲率合计至多${chief?.S||0}营。直接激活时再检查主将与营将的联系。`)
  let opt=[['','不亲率'],...s.groups.filter(g=>sameArmy(g)).map(g=>[g.id,g.name+' '+g.id])];let ps=select(box,'亲率',opt,personal||'');ps.onchange=()=>personal=ps.value||null
  let ls={};for(let l of Object.values(s.leaders).filter(l=>sameArmy(l)&&l.kind==='chief'&&l.position&&!l.removed)){ls[l.id]=select(box,(entries[l.id]?.name||l.id)+'随行',opt,'')}
  btn(box,'准备完成',()=>act('plan',{plans:[],personal,accompany:Object.fromEntries(Object.entries(ls).filter(([,s])=>s.value).map(([k,s])=>[k,s.value]))}));return
 }
 if(s.state==='initiative'){text(box,`顺军总值${s.scores.S}；吴清军总值${s.scores.WQ}`);if(my){btn(box,'本方先动',()=>act('choose_first',{first:actor}));btn(box,'本方后动',()=>act('choose_first',{first:actor==='S'?'WQ':'S'}))}return}
 if(s.state==='finished'){text(box,s.winner==='draw'?'平局':names[s.winner]+'获胜');text(box,`永久退出：顺${s.lost.S}SP / 吴${s.lost.W}SP / 清${s.lost.Q}SP`);return}
 if(!my)return
 if(s.retreat_uid){text(box,entries[s.retreat_uid].name+' '+s.retreat_uid+' 必须退却');if(!s.retreat_paths.length)btn(box,'无完整退路：执行堵退结果',()=>act('retreat',{uid:s.retreat_uid}));else s.retreat_paths.forEach(p=>btn(box,'退至 '+routeLabel(p),()=>act('retreat',{uid:s.retreat_uid,option:p}),'choice'));return}
 if(s.round_end){for(let [uid,paths]of Object.entries(s.escape_paths)){text(box,'溃兵 '+uid+' 逃亡');if(!paths.length)btn(box,'无路，退出 '+uid,()=>act('escape',{uid}));else for(let p of paths)btn(box,uid+' → '+routeLabel(p),()=>act('escape',{uid,option:p}))}if(!Object.keys(s.escape_paths).length)btn(box,'结算回合',()=>act('end'));return}
 if(s.activation){if(s.activation.phase==='command')btn(box,'确定本营行动部队',()=>act('range'));if(s.activation.phase==='operations')btn(box,'结束移动射击，进入近战',()=>act('combat_phase'));if(s.activation.combats.some(c=>!c.resolved))btn(box,'投骰结算本场近战',()=>act('resolve'));btn(box,'结束本营行动',()=>act('finish'));return}
 let groups=s.groups.filter(g=>sameArmy(g)&&!g.used),quota=Math.max(0,(s.chiefs[actor]?.S||0)-(s.direct_used[actor]||0))
 text(box,`主将剩余激活名额：${quota}`)
 if(s.chiefs[actor]&&!s.commander_moved[actor])btn(box,'移动主将，调整指挥位置',()=>choose(s.chiefs[actor].id))
 if(s.window){
  let p=s.plans[actor]?.personal;if(p&&quota>0&&groups.some(g=>g.id===p))btn(box,'插入亲率 '+p,()=>act('activate',{gid:p,insert:true}))
  let used=s.extra_used[actor]||[],gopts=s.groups.filter(g=>sameArmy(g)).map(g=>[g.id,g.name+' '+g.id])
  if(!used.includes('commander')&&s.chiefs[actor]&&gopts.length){let g=select(box,'主帅再动',gopts);btn(box,'尝试主帅再动',()=>act('extra',{actor_id:s.chiefs[actor].id,gid:g.value,kind:'commander'}))}
  if(!used.includes('subordinate')&&gopts.length){let g=select(box,'营将再动',gopts);btn(box,'尝试营将再动',()=>{let target=s.groups.find(x=>x.id===g.value);act('extra',{actor_id:target.leader,gid:g.value,kind:'subordinate'})})}
  btn(box,'本时点不插入',()=>act('pass'));return
 }
 if(groups.length)for(let g of groups){let personal=s.plans[actor]?.personal===g.id;if(personal){if(quota>0)btn(box,`亲率 ${g.name} ${g.id}`,()=>act('activate',{gid:g.id}))}else{if(g.direct&&quota>0)btn(box,`直接激活 ${g.name} ${g.id}`,()=>act('activate',{gid:g.id,method:'direct'}));btn(box,`自主激活 ${g.name} ${g.id} · S${g.S}`,()=>act('activate',{gid:g.id,method:'autonomous'}))}btn(box,'放弃 '+g.id,()=>act('activate',{gid:g.id,waive:true}))}
 else btn(box,'开始回合结算',()=>act('end'))
}
function startMode(m){let oldKind=inspectData?.kind;mode=m;unitMenuOpen=false;route=[];hoverRoute=null;targetCell=null;mobilePanel('board');renderSelected();let kind=m==='march'?'march':m==='withdraw'?'withdraw':state.leaders[selected]?'leader':'tactical';if(!inspectData||oldKind!==kind)loadInspection();draw()}
function renderSelected(){renderSelectedDetails();filterSelectedActions();renderHUD()}
function filterSelectedActions(){
 if(!window.RTT_MODE||state?.state!=='battle')return;
 const q=inspectData,a=q?.actions||{},available={
  '左转60°':a.left===true,'右转60°':a.right===true,'宣布爆发冲锋':a.charge===true,
  '上马':a.mounted===true,'下马':a.dismounted===true,'展开横队':a.formation===true,'收为纵队':a.formation===true,
  '主动射击':!!q?.targets?.length,'尝试重整':!!q?.ralliers?.length,'回旋':!!q?.pivots?.length,
  '攀墙':!!q?.climb_cells?.length,'从外墙下降':!!q?.descend_cells?.length,
  '选择本队连续突破':a.breakthrough===true,'推进':!!q?.advances?.length
 };
 for(const b of $('selected').querySelectorAll('button'))if(b.textContent in available){
  b.disabled=busy||inspecting||!q;
  if(q&&!inspecting)b.hidden=!available[b.textContent];
 }
}
function renderSelectedDetails(){let box=$('selected');box.replaceChildren();if(!selected||!entries[selected])return;let e=entries[selected],u=state.units[selected],l=state.leaders[selected],gear=state.equipment[selected],ammo=state.ammo[selected];let im=document.createElement('img');im.src='assets/'+(u?.face==='damaged'?e.back:e.front);box.append(im);text(box,e.name+' '+e.id);text(box,e.group_name||e.rank||'', 'muted');if(u)text(box,`攻击 ${u.values.A} · 防御 ${u.values.D} · 凝聚 ${u.values.T} · 火力 ${u.values.F} · 兵力 ${e.SP} · 移动力 ${u.mp_left}/${u.MP}`,'stats');if(l)text(box,`策略${l.S} · 魅力${l.C} · 范围${l.R}`,'stats');if(gear)text(box,`本回合已开炮${gear.fired}/2 · 弹药${state.ammo[gear.ammo]?.points}`,'stats');if(ammo)text(box,`弹药${ammo.points}点`,'stats')
 let pos=u?.position?.[0]||l?.position||gear?.position||ammo?.position;if(pos)btn(box,'定位棋子',()=>focus(pos,2))
 if(u?.position){let leaders=Object.values(state.leaders).filter(l=>l.position&&u.position.includes(l.position)&&!l.removed&&(l.army==='S')===(u.army==='S'));text(box,'同格将领魅力合计 '+leaders.reduce((n,l)=>n+l.C,0),'muted')}
 if(state.readonly||!sameArmy(e)||state.prompt)return
 if(state.state==='deploy'&&!state.ready.includes(actor)){
  const f=select(box,'朝向',Array.from({length:6},(_,i)=>[String(i),['→','↘','↙','←','↖','↗'][i]]),String(deploymentFacing));f.id='deployFacing';f.onchange=()=>{deploymentFacing=Number(f.value);loadInspection()};if(u){const m=select(box,'模式',e.allowed_modes.map(x=>[x,x==='mounted'?'骑乘':'徒步']),deploymentMode||u.mode);m.id='deployMode';m.onchange=()=>{deploymentMode=m.value;loadInspection()}}btn(box,'部署',()=>startMode('deploy'));if(e.group_id){btn(box,'放置整营',()=>startMode('camp'));let round=select(box,'增援回合',Array.from({length:20},(_,i)=>[String(i+1),String(i+1)]),String(reinforcementRound));round.onchange=()=>{reinforcementRound=Number(round.value)};btn(box,'登记本营增援入口',()=>{mode='reinforcement_config';box.dataset.arrival=String(reinforcementRound);targetCell=null;text(box,'点击地图边缘的入场格。','muted')});if(mode==='reinforcement_config'&&targetCell)btn(box,'确定入口 '+targetCell,()=>act('reinforcement_config',{gid:e.group_id,entry:targetCell,round:Number(box.dataset.arrival)}))}if(u?.position||l?.position||gear?.position||ammo?.position)btn(box,'收回棋子',()=>act('deploy',{uid:selected,position:null}));let entry=state.reinforcements.find(x=>x.group===e.group_id);if(entry){text(box,`第${entry.round}回合增援 · 入口${entry.entries.join('、')}`);btn(box,'取消增援登记',()=>act('reinforcement_cancel',{gid:e.group_id}))}return
 }
 if(l&&state.state==='battle'&&!Object.keys(state.pending_retreats).length&&!state.round_end&&state.chiefs[actor]?.id===l.id){if(!state.commander_moved[actor]){btn(box,'移动主将（本回合一次）',()=>startMode('leader'));if(mode==='leader'&&route.length){text(box,route.join(' → '),'route');btn(box,'执行主将路线',()=>act('relocate',{route}))}}else text(box,'主将本回合已移动。');return}
 if(state.state!=='battle'||state.active!==actor||!state.activation||state.pending_retreats&&Object.keys(state.pending_retreats).length)return
 if(u&&!u.position&&u.group===state.activation.group&&state.reinforcements.some(x=>x.group===u.group&&x.round<=state.round)){
  text(box,'登记入口：'+state.reinforcements.find(x=>x.group===u.group).entries.join('、'));btn(box,'选择入场路线',()=>startMode('enter'));if(mode==='enter'&&route.length){text(box,route.join(' → '),'route');btn(box,'部队入场',()=>act('enter',{uid:selected,route}))}return
 }
 if(l){let permitted=l.id===state.activation.leader;let g=state.activation.group;if(l.kind==='chief')permitted=true;if(permitted&&!l.moved){btn(box,'移动将领',()=>startMode('leader'));if(mode==='leader'&&route.length){text(box,route.join(' → '),'route');btn(box,'执行将领路线',()=>act('move_leader',{leader_id:selected,destination:route.at(-1),route}))}}return}
 if(!u||!state.eligible?.includes(selected))return
 if(state.activation.phase==='command')return
 if(state.activation.phase==='operations'){
  if(!u.routed){for(let [m,t]of [['move','移动'],['march','行军'],['withdraw','主动脱离']])btn(box,t,()=>startMode(m));btn(box,'左转60°',()=>act('turn',{uid:selected,steps:-1}));btn(box,'右转60°',()=>act('turn',{uid:selected,steps:1}));if(u.values.F>0)btn(box,'主动射击',()=>startMode('fire'));if(e.traits.includes('冲锋'))btn(box,'宣布爆发冲锋',()=>act('declare_charge',{uid:selected}));if(e.footprint_hexes===2){btn(box,u.formation==='column'?'展开横队':'收为纵队',()=>act('form_column',{uid:selected,to_column:u.formation!=='column'}));btn(box,'回旋',()=>startMode('pivot'))}for(let m of e.allowed_modes.filter(m=>m!==u.mode))btn(box,m==='mounted'?'上马':'下马',()=>act('change_mode',{uid:selected,new_mode:m}));btn(box,'攀墙',()=>startMode('climb'));btn(box,'从外墙下降',()=>startMode('descend'))}
  if(u.face==='damaged'||u.routed){let leaders=(inspectData?.ralliers||Object.values(state.leaders).filter(l=>l.army===u.army).map(l=>l.id));let ls=select(box,'重整将领',leaders.map(x=>[x,entries[x]?.name+' '+x]));btn(box,'尝试重整',()=>act('rally',{uid:selected,leader_id:ls.value}))}
  let det=document.createElement('details');let sum=document.createElement('summary');sum.textContent='炮械、弹药与城门';det.append(sum);box.append(det)
  let guns=Object.values(state.equipment).filter(g=>g.position&&u.position?.includes(g.position));if(guns.length){let gs=select(det,'炮械',guns.map(g=>[g.id,entries[g.id]?.name+' '+g.id]));btn(det,'接管火炮',()=>act('takeover',{uid:selected,eid:gs.value}));btn(det,'牵引火炮',()=>{mode='haul';route=[];box.dataset.gun=gs.value;renderSelected()});btn(det,'炮击城防',()=>{mode='structure';box.dataset.gun=gs.value;targetCell=null;renderSelected()});btn(det,'破坏炮械',()=>act('destroy_equipment',{uid:selected,item_id:gs.value}))}
  let ams=Object.values(state.ammo).filter(a=>a.position&&u.position?.includes(a.position));if(ams.length){let am=select(det,'弹药',ams.map(a=>[a.id,`${a.id} · ${a.points}点`]));btn(det,'运输弹药',()=>{mode='transport';route=[];box.dataset.ammo=am.value;renderSelected()});btn(det,'抵近爆破',()=>{mode='structure';box.dataset.ammo=am.value;targetCell=null;renderSelected()});btn(det,'破坏弹药',()=>act('destroy_equipment',{uid:selected,item_id:am.value}))}
  btn(det,'开关城门',()=>startMode('gate'))
 }
 if(state.activation.phase==='combat'){
  btn(box,attackers.includes(selected)?'移出合攻':'加入合攻',()=>{if(attackers.includes(selected))attackers=attackers.filter(x=>x!==selected);else attackers.push(selected);renderSelected();draw()});btn(box,'选择近战目标',()=>{if(!attackers.length)attackers=[selected];startMode('attack')});text(box,'本场进攻者：'+attackers.join('、'),'muted')
  let last=state.activation.combats.at(-1);if(last?.resolved&&last.attackers.includes(selected)){let index=state.activation.combats.length-1;btn(box,'选择本队连续突破',()=>act('select_breakthrough',{index,uid:selected}));btn(box,'推进',()=>startMode('advance'));if(state.activation.breakthrough===selected)btn(box,'继续突破移动',()=>startMode('move'))}
 }
 if(route.length){text(box,route.map(p=>Array.isArray(p)?p.join('/'):p).join(' → '),'route');btn(box,'执行路线',()=>{if(mode==='haul')act('haul',{uid:selected,eid:box.dataset.gun,route});else if(mode==='transport')act('transport_ammo',{uid:selected,aid:box.dataset.ammo,route});else act('move',{uid:selected,route,kind:mode==='move'?'tactical':mode})});btn(box,'重选路线',()=>{route=[];renderSelected();draw()})}
 if(targetCell){text(box,'目标格：'+targetCell,'route')
  if(mode==='fire'){let targets=Object.values(state.units).filter(v=>v.position?.includes(targetCell)&&!sameArmy(v));for(let v of targets)btn(box,'射击 '+v.id,()=>act('fire',{uid:selected,target:v.id}))}
  if(mode==='attack')btn(box,'宣布近战',()=>act('attack',{cell:targetCell,attackers}))
  if(mode==='climb')btn(box,'开始攀登',()=>act('climb',{uid:selected,target:targetCell}))
  if(mode==='descend')btn(box,'从外墙下降',()=>act('descend_wall',{uid:selected,target:targetCell}))
  if(mode==='advance')btn(box,'推进至目标',()=>{let index=state.activation.combats.length-1,position=[targetCell];if(u.position.length===2)position.push(u.position.find(p=>catalog.cells[targetCell].neighbours.includes(p)));act('advance',{index,uid:selected,destination:position})})
  if(mode==='pivot'){for(let delta of [-1,1])btn(box,delta<0?'左回旋':'右回旋',()=>{let f=(u.facing+delta+6)%6;let fixed=u.position.find(p=>catalog.cells[p].neighbours.includes(targetCell));let dest=u.position[0]===fixed?[fixed,targetCell]:[targetCell,fixed];act('pivot',{uid:selected,destination:dest,new_facing:f})})}
  let gate=catalog.gates.find(g=>g.control===targetCell||g.wall_cells.includes(targetCell))
  if(mode==='gate'&&gate){btn(box,'开门 '+gate.id,()=>act('set_gate',{uid:selected,gate_id:gate.id,opened:true}));btn(box,'关门 '+gate.id,()=>act('set_gate',{uid:selected,gate_id:gate.id,opened:false}))}
  if(mode==='structure'){let target=gate?.id||targetCell;if(box.dataset.ammo)btn(box,'爆破 '+target,()=>act('demolish',{uid:selected,target,ammo_id:box.dataset.ammo}));if(box.dataset.gun)btn(box,'炮击 '+target,()=>act('artillery_structure',{gun_id:box.dataset.gun,target}))}
 }
}
function deploy(cell){if(inspecting){pendingPlacement={uid:selected,cell,revision:state.revision,facing:deploymentFacing};renderHUD();return}if(!inspectData?.deployment?.includes(cell)){toast('此格不能部署，请选绿色格');return}let e=entries[selected],f=deploymentFacing,position=[cell];if(e.footprint_hexes===2){let p=catalog.cells[cell].neighbours[(f+2)%6];if(!p){toast('第二端超出地图');return}position.push(p)}act('deploy',{uid:selected,position,facing:f,mode:deploymentMode||undefined})}
const recentKey='shanhaiguan.recent-games.v1'
function recentGames(){try{const list=JSON.parse(localStorage.getItem(recentKey)||'[]');return Array.isArray(list)?list.filter(g=>g&&/^[a-f0-9]{12}$/.test(g.id)&&typeof g.token==='string').slice(0,20):[]}catch{return []}}
function rememberGame(){if(!room||!state||window.RTT_MODE)return;try{const old=recentGames(),entry={id:room,token:token||'',mode:state.mode,round:state.round||0,phase:({deploy:'自由布阵',planning:'回合准备',battle:'营行动',finished:'终局'})[state.state]||'对局',at:Date.now()};localStorage.setItem(recentKey,JSON.stringify([entry,...old.filter(g=>g.id!==room||g.token!==entry.token)].slice(0,20)))}catch{}}
function updateGameControls(){document.body.setAttribute('aria-busy',String(busy));$('seat').disabled=busy||!!state&&state.mode!=='hotseat';const canUndo=!!state?.undo_available&&!busy;for(const id of ['undo','quick-undo','game-undo'])$(id).disabled=!canUndo;for(const id of ['game-refresh','game-save'])$(id).disabled=!state||busy||id==='game-save'&&actor==='Observer';$('game-links').disabled=!state?.links||busy;for(const id of ['game-new','game-import','newgame','game-address'])$(id).disabled=busy;for(const b of $('recent-games').querySelectorAll('button'))b.disabled=busy;$('game-open-form').querySelector('button').disabled=busy;quickUndo.hidden=!!window.RTT_MODE;menuButton.hidden=!!window.RTT_MODE}
function openGameMenu(){if($('welcome').open)$('welcome').close();updateGameControls();$('current-game').textContent=state?`${state.mode==='hotseat'?'本地双人':'联机对局'} · ${state.round?'第'+state.round+'回合 · ':''}${$('phase').textContent} · ${room}`:room?'正在打开对局…':'选择对局或导入存档';$('game-save').textContent=state?.mode==='online'?'保存战报':'保存存档';$('game-menu-note').textContent=state?.mode==='online'?'联机已公开行动不能撤销；完整存档导入后会打开为本地双人对局。':'对局自动保存。导入存档会打开为另一局。';const list=$('recent-games');list.replaceChildren();const games=recentGames();if(!games.length)text(list,'这台设备还没有最近对局。','muted');for(const g of games){const b=document.createElement('button');b.className='recent-game';const title=document.createElement('strong'),detail=document.createElement('span');title.textContent=`${g.phase}${g.id===room&&g.token===(token||'')?' · 当前':''}`;detail.textContent=`${g.mode==='hotseat'?'本地双人':'联机'} · ${g.round?'第'+g.round+'回合 · ':''}${new Date(g.at).toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'})} · ${g.id}`;b.append(title,detail);b.onclick=()=>navigateGame(g.id,g.token);list.append(b)}if(!$('game-menu').open)$('game-menu').showModal()}
function navigateGame(id,credential){const u=new URL('/',location.origin);u.searchParams.set('game',id);if(credential)u.searchParams.set('token',credential);if(id===room&&(credential||'')===(token||'')){$('game-menu').close();mobilePanel('board');return}location.assign(u.href)}
function clearActionDraft(){pendingPlacement=null;clearCampPreview();inspectionSerial++;inspectionController?.abort();inspecting=false;inspectData=null;unitMenuOpen=false;route=[];hoverRoute=null;targetCell=null;attackers=[];planChoice.clear();personal=null;mode=state?.state==='deploy'?'deploy':'select'}
async function undoAction(){if(busy||!state?.undo_available)return;busy=true;clearActionDraft();renderHUD();try{await api('undo',{revision:state.revision});lastRevision=-1;await refresh();if(selected){deploymentFacing=state.units[selected]?.facing||0;deploymentMode=state.units[selected]?.mode||null;renderSelected();loadInspection();draw()}if($('game-menu').open)$('game-menu').close();mobilePanel('board');toast('已撤销上一步')}catch(e){toast(e.message);lastRevision=-1;await refresh()}finally{busy=false;renderHUD()}}
async function saveGame(){if(!room||busy)return;busy=true;updateGameControls();try{const data=await api('export');const blob=new Blob([JSON.stringify(data,null,2)],{type:'application/json'}),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download=`山海关_${room}_${new Date().toISOString().slice(0,10)}.json`;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),60000);toast(data.public_record?'已下载战报':'已下载存档')}catch(e){toast(e.message)}finally{busy=false;updateGameControls()}}
async function importGame(){const file=$('importfile').files[0];if(!file||busy)return;busy=true;updateGameControls();try{if(file.size>32e6)throw Error('存档不能超过32MB');const data=JSON.parse((await file.text()).replace(/^\uFEFF/,''));if(!data.state||data.public_record)throw Error('请选择完整对局存档；联机战报不能用于续局');const g=await api('new',{scenario:'自由布阵',mode:'hotseat'}),u=new URL('/api/import',location.origin);u.searchParams.set('game',g.id);u.searchParams.set('token',g.token);u.searchParams.set('actor','S');const res=await fetch(u,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)}),result=await res.json();if(!res.ok)throw Error(result.error);navigateGame(g.id,g.token)}catch(e){toast(e instanceof SyntaxError?'存档不是有效的JSON文件':e.message)}finally{$('importfile').value='';busy=false;updateGameControls()}}
function showNewGame(){if(busy)return;if($('game-menu').open)$('game-menu').close();$('welcome-cancel').hidden=!room;$('welcome').showModal()}
$('game-menu-close').onclick=()=>$('game-menu').close()
$('game-menu').addEventListener('click',e=>{if(e.target===$('game-menu')){const r=$('game-menu').getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)$('game-menu').close()}})
$('game-new').onclick=showNewGame;$('game-save').onclick=saveGame;$('game-import').onclick=()=>$('importfile').click();$('game-undo').onclick=undoAction;$('game-links').onclick=()=>{$('game-menu').close();$('links').click()}
$('game-refresh').onclick=async()=>{if(busy)return;clearActionDraft();lastRevision=-1;busy=true;updateGameControls();try{if(await refresh()){$('game-menu').close();mobilePanel('board');toast('已刷新对局')}}finally{busy=false;renderHUD()}}
$('game-open-form').onsubmit=e=>{e.preventDefault();if(busy)return;try{const u=new URL($('game-address').value.trim(),location.origin),id=u.searchParams.get('game');if(!['http:','https:'].includes(u.protocol)||!id||!/^[a-f0-9]{12}$/.test(id))throw Error('请粘贴完整对局地址');navigateGame(id,u.searchParams.get('token')||'')}catch(e){toast(e.message)}}
const welcomeActions=document.createElement('div');welcomeActions.className='welcome-actions';for(const [id,label,handler]of [['welcome-import','导入存档',()=>$('importfile').click()],['welcome-recent','最近对局',openGameMenu],['welcome-cancel','返回当前对局',()=>$('welcome').close()]]){const b=document.createElement('button');b.id=id;b.textContent=label;b.onclick=handler;welcomeActions.append(b)}$('welcome').append(welcomeActions);$('welcome-cancel').hidden=!room
async function refresh(){if(!room)return false;const requestActor=actor,serial=++refreshSerial;try{let next=unpack(await api('state'));if(serial!==refreshSerial||requestActor!==actor||next.revision<lastRevision)return false;if(next.revision===lastRevision&&next.role===state?.role)return true
 if(next.mode==='hotseat'&&!manualSeat&&['S','WQ'].includes(next.active)&&actor!==next.active){actor=next.active;$('seat').value=actor;next=unpack(await api('state'))}
 if(serial!==refreshSerial)return false;state=next;lastRevision=next.revision
 if(state.mode!=='hotseat'){actor=state.role;$('seat').value=actor;$('seat').disabled=true}
 if(state.state==='planning'&&state.submitted.length===0)planChoice.clear()
 rememberGame();focusDecision();renderControls();renderSelected();renderRoster();boardLog().replaceChildren();for(let line of state.log.slice().reverse())text(boardLog(),line);draw();if(selected)loadInspection();else if(state.state==='deploy'&&!state.ready.includes(actor))selectDeploymentCamp(deployGroup);if(state.mode==='online'&&actor==='Observer'&&state.links&&!ownerSeatPrompted){ownerSeatPrompted=true;$('links').click()}return true
 }catch(e){toast(e.message);return false}}
$('newgame').onclick=async()=>{if(busy)return;busy=true;updateGameControls();try{let g=await api('new',{scenario:$('scenario').value,mode:$('mode').value});navigateGame(g.id,g.token)}catch(e){toast(e.message)}finally{busy=false;updateGameControls()}}
$('seat').onchange=()=>{manualSeat=true;actor=$('seat').value;lastRevision=-1;planChoice.clear();personal=null;selected=null;refresh()}
const menuButton=document.createElement('button');menuButton.id='header-menu';menuButton.textContent='对局';menuButton.onclick=openGameMenu;document.querySelector('header').append(menuButton)
$('search').oninput=renderRoster;$('filter').onchange=()=>{renderRoster();renderHUD()};$('fit').onclick=fit;$('battlefield').onclick=()=>focus();$('zoomIn').onclick=()=>{mobilePanel('board');zoom(1.4)};$('zoomOut').onclick=()=>{mobilePanel('board');zoom(1/1.4)}
$('undo').onclick=undoAction
$('load').onclick=()=>$('importfile').click()
$('export').onclick=saveGame
$('links').onclick=()=>{let box=$('sharebody');box.replaceChildren();for(let [p,link]of Object.entries(state.links||{})){text(box,names[p]);let a=document.createElement('a');a.href=new URL(link,location.origin).href;a.textContent=a.href;a.target='_blank';box.append(a);if(['S','WQ'].includes(p))btn(box,'进入'+names[p]+'席位',()=>{const u=new URL(a.href);navigateGame(u.searchParams.get('game'),u.searchParams.get('token'))});const b=document.createElement('button');b.textContent='复制'+names[p]+'地址';b.onclick=async()=>{try{await navigator.clipboard.writeText(a.href);toast('已复制'+names[p]+'地址')}catch{toast('请长按上方地址复制')}};box.append(b)}$('share').showModal()}
$('importfile').onchange=importGame
window.addEventListener('focus',()=>{if(!busy&&room&&!window.RTT_MODE)refresh()});document.addEventListener('visibilitychange',()=>{if(!document.hidden&&!busy&&room&&!window.RTT_MODE)refresh()});
window.addEventListener('resize',size);document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!document.querySelector('dialog[open]')){cancelSelection();mobilePanel('board')}})
window.applyRTTView=(v,player)=>{
 window.pendingRTTView={v,player};const pending=rttPending;rttPending=null;busy=false;
 const previousRevision=state?.revision;state=unpack(v);actor=player==='顺军'?'S':player==='吴清军'?'WQ':'Observer';document.body.dataset.army=actor;$('seat').disabled=true;$('seat').value=actor;
 if(state.readonly){mode='select';route=[];targetCell=null;hoverRoute=null;pendingPlacement=null}
 for(let id of ['export','load','undo','links'])$(id).hidden=true;
 if(previousRevision!==state.revision){inspectionSerial++;inspecting=false;inspectData=null;inspectionKey=null;inspectionRequestKey=null;inspectionCache.clear();clearCampPreview()}
 if(pending&&state.revision!==pending.revision){mode=state.state==='deploy'?'deploy':pending.nextMode;unitMenuOpen=false;route=[];hoverRoute=null;targetCell=null;inspectData=null;if(['activate','finish','attack','resolve'].includes(pending.cmd))attackers=[]}
 if(catalog){focusDecision();renderControls();renderSelected();renderRoster();const logKey=JSON.stringify(state.log);if(logSignature!==logKey){logSignature=logKey;boardLog().replaceChildren();for(let line of state.log.slice().reverse())text(boardLog(),line)}draw();if(pending?.wasUnplaced&&pending.args.position&&deployAuto&&state.revision!==pending.revision)nextDeployment(pending.args.uid);else if(selected)loadInspection();else if(state.state==='deploy'&&!state.ready.includes(actor))selectDeploymentCamp(deployGroup)}
}
window.applyRTTInspection=reply=>{if(reply.serial!==inspectionSerial)return;if(reply.error){inspecting=false;pendingPlacement=null;toast(reply.error);renderSelected();return}let v=reply.inspection;if(v.uid!==selected||v.revision!==state.revision)return;finishInspection(v,inspectionRequestKey)}
window.applyRTTCampPreview=reply=>{if(reply.serial!==campSerial)return;if(reply.error){campLoading=false;campPreview=null;toast(reply.error);renderHUD();draw();return}const v=reply.preview;if(v.revision!==state.revision||v.gid!==deployGroup||v.facing!==deploymentFacing||mode!=='camp')return;campPreview=v;campLoading=false;renderHUD();draw()}
fetch('data/catalog.json?v=20261008-terrain7').then(r=>r.json()).then(d=>{catalog=d;entries=Object.fromEntries(d.entries.map(e=>[e.id,e]));size();fit();if(window.RTT_MODE){if(window.pendingRTTView)window.applyRTTView(window.pendingRTTView.v,window.pendingRTTView.player)}else if(room){refresh();setInterval(()=>{if(!busy)refresh()},1800)}else $('welcome').showModal()}).catch(e=>toast(e.message))
})()




