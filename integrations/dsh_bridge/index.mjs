/** A local channel on the Desktop's existing Agent runtime; never starts a second agent process. */
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';

export const name='bluefish-desktop-channel';
export const inject=['sessionController','agents','sessions'];
const clean=s=>String(s??'').replace(/\bsk-[A-Za-z0-9_-]{16,}/gi,'[密钥已隐藏]');
const textOf=blocks=>(Array.isArray(blocks)?blocks:[]).filter(b=>b.type==='text').map(b=>b.text??'').join('');
const fromQQ=source=>source?.kind==='user'&&String(source.rpcId??'').startsWith('bluefish:');

export function createBridge(ctx,config){
 const directory=path.resolve(config.directory),root=path.resolve(config.workspaces);
 fs.mkdirSync(directory,{recursive:true});fs.mkdirSync(root,{recursive:true});
 const stateFile=path.join(directory,'desktop-channel.json');
 const state=fs.existsSync(stateFile)?JSON.parse(fs.readFileSync(stateFile,'utf8')):{sessions:{},runs:{}};
 for(const run of Object.values(state.runs))if(['running','admitting'].includes(run.state)&&!ctx.agents.get(run.sessionId))run.state='uncertain';
 const save=()=>{const temp=stateFile+'.tmp';fs.writeFileSync(temp,JSON.stringify(state));fs.renameSync(temp,stateFile);};
 const inside=cwd=>{const real=fs.realpathSync(cwd),base=fs.realpathSync(root),rel=path.relative(base,real);if(!rel||rel.startsWith('..')||path.isAbsolute(rel))throw new Error('Workspace is outside the registered task root');return real;};
 const session=id=>{const s=state.sessions[id];if(!s)throw new Error('Session is not registered for BlueFish');return s;};
 const getAgent=async id=>{
  const result=await ctx.sessionController.resolveAgent(id);
  if(result.error)throw new Error('DSH session cannot be resumed');
  return result.agent;
 };
 const push=(s,event)=>{s.events.push({...event,at:Date.now()/1000});if(s.events.length>1000)s.events.splice(0,s.events.length-1000);};
 function removePendingQQ(agent,id){
  if(!agent)return;
  for(const message of [...agent.inbox.nextTurn,...agent.inbox.nextStep])if(message.source?.rpcId==='bluefish:'+id)agent.inbox.remove(message.id);
 }
 function processEvent(agentSession,event){
  const s=state.sessions[agentSession.id];if(!s||event.seq<s.cursor)return;
  s.cursor=event.seq+1;
  if(event.type==='turn/start')s.lastText='';
  if(event.type==='user/message'&&event.data.source?.kind==='user'){
   s.turnOrigin=fromQQ(event.data.source)?'qq':'desktop';s.rpcId=event.data.source?.rpcId??'';
   s.lastUser=clean(textOf(event.data.content)).slice(0,12000);s.lastUserSeq=event.seq;
   if(s.turnOrigin==='desktop'){
    s.mode='desktop';s.modeChangedAt=Date.now();
    for(const run of Object.values(state.runs))if(run.sessionId===s.id&&['running','admitting'].includes(run.state)){run.state='handed_off';removePendingQQ(ctx.agents.get(s.id),run.id);}
   }
   push(s,{seq:event.seq,kind:'user',origin:s.turnOrigin,text:clean(textOf(event.data.content)).slice(0,12000)});
  }
  if(event.type==='assistant/message')s.lastText=clean(textOf(event.data.message?.content)).slice(0,16000);
  if(event.type==='tool/call'){
   for(const run of Object.values(state.runs))if(run.sessionId===s.id&&run.state==='running')run.tools=(run.tools??0)+1;
  }
  if(event.type==='turn/end'){
   const reason=event.data.reason?.kind??'unknown';
   push(s,{seq:event.seq,kind:'assistant',origin:s.turnOrigin??'desktop',text:s.lastText??'',reason,user_text:s.lastUser??'',user_seq:s.lastUserSeq});
   for(const run of Object.values(state.runs))if(run.sessionId===s.id&&['running','admitting'].includes(run.state)&&s.rpcId==='bluefish:'+run.id){
    run.text=s.lastText??'';run.endSeq=event.seq;run.reason=reason;
    run.state=reason==='completed'?'completed':run.cancelRequested?'cancelled':'handed_off';
    if(run.state==='handed_off')s.mode='desktop';
   }
  }
 }
 function catchUp(id){
  const s=session(id),live=ctx.sessions.get(id);if(!live)return;
  for(let seq=s.cursor;seq<live.seq;seq++){const event=live.eventAt(seq);if(event)processEvent(live,event);}
 }
 async function open(body){
  const id=body.sessionId||'session-bluefish-'+body.conversationId;
  if(!/^session-[A-Za-z0-9_-]{1,160}$/.test(id))throw new Error('Invalid session identity');
  const cwd=inside(body.workspace);
  if(state.sessions[id]){if(state.sessions[id].workspace!==cwd)throw new Error('Session workspace cannot change');return state.sessions[id];}
  let observed;
  try{observed=await ctx.sessionController.inspect(id,new AbortController().signal);}
  catch(error){if(body.sessionId||!(error.constructor?.name==='ApiSessionNotFound'||error.code==='session/not-found'||error.code==='SESSION_QUERY_SESSION_NOT_FOUND'))throw error;}
  if(observed){if(inside(observed.meta.cwd)!==cwd)throw new Error('Persisted workspace does not match');}
  else{
   const result=await ctx.sessionController.create({sessionId:id,cwd});
   if(result.sessionId!==id)throw new Error('DSH created an unexpected session identity');
   observed=await ctx.sessionController.inspect(id,new AbortController().signal);
  }
  const live=ctx.agents.get(id);
  state.sessions[id]={id,workspace:cwd,mode:live?.status==='running'?'desktop':'qq',modeChangedAt:Date.now(),cursor:(observed.events.at(-1)?.seq??-1)+1,events:[],lastText:'',turnOrigin:'desktop'};
  if(body.title)await ctx.sessionController.rename({sessionId:id,title:String(body.title).slice(0,80)});
  save();return state.sessions[id];
 }
 async function dispatch(body){
  if(body.action==='health')return {ok:true,protocol:2,build:path.basename(new URL(import.meta.url).pathname),engine:'DSH Desktop shared runtime',sessions:Object.keys(state.sessions).length};
  if(body.action==='open'){const s=await open(body);return {sessionId:s.id,workspace:s.workspace,mode:s.mode,modeChangedAt:s.modeChangedAt??0,cursor:s.cursor};}
  const s=session(body.sessionId);catchUp(s.id);
  if(body.action==='status'){
   if(body.requestId&&state.runs[body.requestId]?.state==='running')s.leaseUntil=Date.now()+15000;
   const agent=ctx.agents.get(s.id);return {sessionId:s.id,mode:s.mode,busy:agent?.status==='running',cursor:s.cursor,run:body.requestId?state.runs[body.requestId]??null:null};
  }
  if(body.action==='events'){
   const pending=s.events.filter(e=>e.seq>=(body.cursor??0)),events=pending.slice(0,100);
   return {events,cursor:pending.length>100?events.at(-1).seq+1:s.cursor,mode:s.mode,busy:ctx.agents.get(s.id)?.status==='running',gap:s.events.length>0&&(body.cursor??0)<s.events[0].seq};
  }
  if(body.action==='handoff'){
   if(!['qq','desktop'].includes(body.mode))throw new Error('Invalid control mode');
   if(body.mode==='qq'&&body.inputTime&&s.modeChangedAt>body.inputTime*1000)throw new Error('A newer desktop handoff superseded this queued QQ input');
   const agent=ctx.agents.get(s.id);
   if(body.mode==='qq'&&(agent?.status==='running'||agent?.inbox.nextTurn.length||agent?.inbox.nextStep.length))throw new Error('DSH is still running; stop or finish its current turn before returning control');
   const wasQQ=s.mode==='qq';s.mode=body.mode;s.modeChangedAt=Date.now();
   if(body.mode==='desktop'){
    for(const run of Object.values(state.runs))if(run.sessionId===s.id&&['admitting','running'].includes(run.state)){run.state='handed_off';removePendingQQ(agent,run.id);}
    if(wasQQ&&agent?.status==='running')ctx.sessionController.cancel({sessionId:s.id});
   }
   save();return {mode:s.mode,sessionId:s.id};
  }
  if(body.action==='cancel'){
   const run=state.runs[body.requestId];
   if(!run||run.sessionId!==s.id)throw new Error('Unknown run');
   if(!['admitting','running'].includes(run.state)||s.mode!=='qq')return {accepted:true,state:run.state};
   run.cancelRequested=true;const agent=ctx.agents.get(s.id);removePendingQQ(agent,run.id);
   if(agent?.status==='running')ctx.sessionController.cancel({sessionId:s.id});
   else run.state='cancelled';save();
   return {accepted:true};
  }
  if(body.action==='send'){
   if(typeof body.requestId!=='string'||!/^[A-Za-z0-9_-]{1,160}$/.test(body.requestId)||typeof body.text!=='string'||!body.text.trim()||body.text.length>40000)throw new Error('Invalid turn');
   const digest=crypto.createHash('sha256').update(body.text).digest('hex'),old=state.runs[body.requestId];
   if(old){if(old.sessionId!==s.id||old.digest!==digest)throw new Error('Request identity cannot replace input');return {accepted:true,run:old};}
   if(s.mode!=='qq')throw new Error('Desktop owns this session');
   const agent=await getAgent(s.id);
   if(agent.status==='running'||agent.inbox.nextTurn.length||agent.inbox.nextStep.length)throw new Error('DSH is busy; no concurrent turn was admitted');
   const run={id:body.requestId,sessionId:s.id,digest,state:'admitting',startSeq:agent.session.seq,tools:0,text:''};state.runs[run.id]=run;s.leaseUntil=Date.now()+15000;save();
   try{
    await ctx.sessionController.prompt({sessionId:s.id,requestId:'bluefish:'+run.id,content:[{type:'text',text:body.text}],mode:'followup',clientTimeZone:'Asia/Shanghai'},new AbortController().signal);
    if(s.mode!=='qq'){removePendingQQ(agent,run.id);run.state='handed_off';}
    else if(run.state==='admitting')run.state='running';save();return {accepted:true,run};
   }catch(error){run.state='uncertain';save();throw error;}
  }
  throw new Error('Unknown bridge operation');
 }
 // Detect a native prompt waiting behind a QQ turn. The native runtime remains the only writer.
 function tick(){
  for(const s of Object.values(state.sessions)){
   catchUp(s.id);const agent=ctx.agents.get(s.id);
   if(!agent)continue;
   if(s.mode==='qq'&&s.leaseUntil&&s.leaseUntil<Date.now()&&Object.values(state.runs).some(r=>r.sessionId===s.id&&['running','admitting'].includes(r.state))){
    s.mode='desktop';s.modeChangedAt=Date.now();
    for(const run of Object.values(state.runs))if(run.sessionId===s.id&&['running','admitting'].includes(run.state)){run.state='handed_off';run.reason='channel_lost';removePendingQQ(agent,run.id);}
    if(agent.status==='running')ctx.sessionController.cancel({sessionId:s.id});
   }
   const nativePending=[...agent.inbox.nextTurn,...agent.inbox.nextStep].some(message=>message.source?.kind==='user'&&!fromQQ(message.source));
   if(nativePending&&s.mode==='qq'){
    s.mode='desktop';s.modeChangedAt=Date.now();
    for(const run of Object.values(state.runs))if(run.sessionId===s.id&&['running','admitting'].includes(run.state)){run.state='handed_off';removePendingQQ(agent,run.id);}
    if(agent.status==='running')ctx.sessionController.cancel({sessionId:s.id});
   }
  }
 }
 const server=http.createServer(async(req,res)=>{
  const supplied=String(req.headers.authorization??'').replace(/^Bearer /,'');let expected;
  try{expected=fs.readFileSync(config.tokenFile,'utf8').trim();}catch{res.writeHead(503);res.end('{}');return;}
  if(!expected||req.headers.host!==`127.0.0.1:${config.port}`||req.method!=='POST'||req.url!=='/v1/channel'||Buffer.byteLength(supplied)!==Buffer.byteLength(expected)||!crypto.timingSafeEqual(Buffer.from(supplied),Buffer.from(expected))){res.writeHead(403);res.end('{}');return;}
  try{
   req.setEncoding('utf8');let raw='';for await(const chunk of req){raw+=chunk;if(Buffer.byteLength(raw)>128*1024)throw new Error('Request too large');}
   const result=await dispatch(JSON.parse(raw));save();res.writeHead(200,{'Content-Type':'application/json','Cache-Control':'no-store'});res.end(JSON.stringify(result));
  }catch(error){res.writeHead(409,{'Content-Type':'application/json'});res.end(JSON.stringify({error:clean(error.message).slice(0,400)}));}
 });
 return {server,dispatch,tick,save,state,processEvent};
}

export async function apply(ctx,config){
 const bridge=createBridge(ctx,config);
 ctx.on('session/event',(session,event)=>{bridge.processEvent(session,event);});
 const timer=setInterval(()=>{try{bridge.tick();}catch(error){ctx.logger.warn('BlueFish session observation failed: '+error.name);}},200);
 ctx.effect(()=>async()=>{clearInterval(timer);bridge.save();await new Promise(resolve=>bridge.server.close(resolve));});
 await new Promise((resolve,reject)=>{bridge.server.once('error',reject);bridge.server.listen(config.port,'127.0.0.1',resolve);});
 ctx.logger.info('BlueFish QQ channel attached to Desktop session runtime');
}
