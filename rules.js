'use strict'
// RTT module entrypoint. The Python rule kernel is shared with the standalone server.
const browserReplay=typeof window!=='undefined'
let spawnSync,path,Worker
if(!browserReplay){
 ({spawnSync}=require ('node:child_process'));path=require ('node:path');({Worker}=require ('node:worker_threads'))
}
let kernelWorker=null
const roles=['顺军','吴清军']
const toSide=r=>r==='顺军'?'S':r==='吴清军'?'WQ':'Observer'
const active=r=>r==='S'?'顺军':r==='WQ'?'吴清军':r
function publicActive(g){
 if(g.state==='battle'&&!g.pending&&!g.ref.round_end_started&&!Object.keys(g.ref.pending_retreats).length&&Object.values(g.ref.commander_moved||{}).some(x=>!x))return 'Both'
 return active(g.active)
}
function call(request){
 if(browserReplay)return window.RTTReplayKernel(request)
 const python=process.env.SHANHAIGUAN_PYTHON||'python3'
 const json=JSON.stringify(request)
 let response
 if(process.env.SHANHAIGUAN_SINGLE_SHOT==='1'){
  const p=spawnSync(python,['-X','utf8',path.join(__dirname,'bridge.py')],{input:json,encoding:'utf8',maxBuffer:64*1024*1024,timeout:60000,windowsHide:true})
  if(p.error)throw p.error
  if(p.status)throw Error(p.stderr)
  response=p.stdout
 }else{
  if(!kernelWorker){
   const worker=new Worker(path.join(__dirname,'rtt/kernel_worker.cjs'),{workerData:{python}})
   kernelWorker=worker;worker.unref()
   worker.on('error',()=>{if(kernelWorker===worker)kernelWorker=null})
   worker.on('exit',()=>{if(kernelWorker===worker)kernelWorker=null})
  }
  const control=new SharedArrayBuffer(8),signal=new Int32Array(control)
  const capacity=Math.min(64*1024*1024,Math.max(1024*1024,Buffer.byteLength(json)*4+1024*1024)),data=new SharedArrayBuffer(capacity)
  kernelWorker.postMessage({json,control,data})
  if(Atomics.wait(signal,0,0,60000)==='timed-out'){kernelWorker.terminate();kernelWorker=null;throw Error('规则处理超时')}
  response=Buffer.from(data,0,Atomics.load(signal,1)).toString('utf8')
 }
 const result=JSON.parse(response)
 if(result.fatal&&kernelWorker){kernelWorker.terminate();kernelWorker=null}
 if(!result.ok)throw Error(result.error);return result.value
}
exports.roles=roles
exports.scenarios=['自由布阵','教学接战']
exports.default_scenario='自由布阵'
exports.setup=(seed,scenario,options)=>{let g=call({op:'setup',seed,scenario,options});g.active=publicActive(g);return g}
exports.action=(game,role,action,arg)=>{
 if(!roles.includes(role))throw Error('观战席不能操作')
 if(Array.isArray(arg)&&arg[0]==='execute')arg=arg[1]
 if(action!=='command'||!arg||typeof arg.cmd!=='string')throw Error('Invalid action')
 const g=call({op:'action',game,actor:toSide(role),cmd:arg.cmd,args:arg.args});g.active=publicActive(g)
 if(g.state==='finished'){g.state='game_over';g.result=g.winner==='draw'?'Draw':active(g.winner)}
 return g
}
exports.resign=(game,role)=>{
 if(!roles.includes(role))throw Error('观战席不能认输')
 const winner=roles.find(r=>r!==role)
 return {...game,state:'game_over',active:'None',winner:toSide(winner),result:winner,victory:role+'认输',log:[...game.log,role+'认输']}
}
exports.finish=(game,result,message)=>({...game,state:'game_over',active:'None',winner:result==='Draw'?'draw':toSide(result),result,victory:message,log:[...game.log,message]})
exports.query=(game,role,q,arg)=>{
 const source=game.state==='game_over'?{...game,state:'finished'}:game
 const actor=toSide(role)
 if(q.startsWith('inspect:')){
  const uid=q.slice(q.lastIndexOf(':')+1)
  const request=arg&&typeof arg==='object'?arg:{}
  try{
   const inspection=call({op:'inspect',game:source,actor,uid,kind:request.kind||'tactical',facing:request.facing||0,unit_mode:request.unit_mode})
   return request.serial===undefined?inspection:{serial:request.serial,inspection}
  }catch(e){return {serial:request.serial,error:e.message}}
 }
 if(q==='inspect'){
  const request=arg&&typeof arg==='object'?arg:{}
  return call({op:'inspect',game:source,actor,uid:typeof arg==='string'?arg:request.uid,kind:request.kind||'tactical',facing:request.facing||0,unit_mode:request.unit_mode})
 }
 if(q.startsWith('deploy-preview:')){
  const request=arg&&typeof arg==='object'?arg:{}
  try{
   if(!roles.includes(role))throw Error('观战席不能部署')
   const preview=call({op:'deploy_preview',game:source,actor,gid:request.gid,anchor:request.anchor,facing:request.facing||0})
   return {serial:request.serial,preview}
  }catch(e){return {serial:request.serial,error:e.message}}
 }
 throw Error('Unknown query')
}
exports.view=(game,role)=>{
 let source=game.state==='game_over'?{...game,state:'finished'}:game
 const v=call({op:'view',game:source,actor:toSide(role)}),turn=roles.includes(role)&&(v.active==='Both'||v.active===toSide(role))
 const mayMove=roles.includes(role)&&v.state==='battle'&&!v.prompt&&!v.round_end&&!Object.keys(v.pending_retreats).length&&!v.commander_moved[toSide(role)]
 const phase={deploy:'自由布阵',planning:'回合准备',initiative:'决定先手',battle:'营行动',finished:'终局'}[v.state]||v.state
 const prompt=v.state==='finished'?(v.winner==='draw'?'双方战平':active(v.winner)+'获胜'):(v.prompt?.title||`${v.round?'第'+v.round+'回合 · ':''}${phase} · ${v.active==='Both'?'双方':active(v.active)}`)
 return {state:game.state,active:game.active,prompt,log:game.log,
         actions:(turn||mayMove)&&v.state!=='finished'?{command:['execute']}:null,board:v}
}
