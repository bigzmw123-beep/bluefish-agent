import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {createBridge} from './index.mjs';

class ApiSessionNotFound extends Error{}
function fixture(t){
 const dir=fs.mkdtempSync(path.join(os.tmpdir(),'bluefish-channel-')),root=path.join(dir,'work');fs.mkdirSync(root);const workspace=path.join(root,'conversation');fs.mkdirSync(workspace);
 const tokenFile=path.join(dir,'token');fs.writeFileSync(tokenFile,'synthetic-token');
 const sessions=new Map(),agents=new Map();let admitted=0,cancelled=0;
 let bridge;
 const emit=(id,type,data={})=>{const session=sessions.get(id),event={seq:session.log.length,type,data};session.log.push(event);bridge.processEvent(session,event);return event;};
 const ctx={sessions:{get:id=>sessions.get(id)},agents:{get:id=>agents.get(id)},sessionController:{
  inspect:async id=>{const s=sessions.get(id);if(!s)throw new ApiSessionNotFound();return {meta:{cwd:s.cwd},events:s.log};},
  create:async({sessionId:id,cwd})=>{const s={id,cwd,log:[],get seq(){return this.log.length;},eventAt(seq){return this.log[seq];}};sessions.set(id,s);agents.set(id,{id,session:s,status:'idle',inbox:{nextTurn:[],nextStep:[],remove(id){this.nextTurn=this.nextTurn.filter(x=>x.id!==id);this.nextStep=this.nextStep.filter(x=>x.id!==id);}}});return {sessionId:id};},
  resolveAgent:async id=>({agent:agents.get(id)}),rename:async()=>{},
  prompt:async request=>{admitted++;agents.get(request.sessionId).status='running';emit(request.sessionId,'turn/start');emit(request.sessionId,'user/message',{source:{kind:'user',rpcId:request.requestId},content:request.content});return {accepted:true};},
  cancel:({sessionId:id})=>{cancelled++;agents.get(id).status='idle';emit(id,'turn/end',{reason:{kind:'cancelled'}});}
 }};
 const config={directory:path.join(dir,'data'),workspaces:root,tokenFile,port:0};bridge=createBridge(ctx,config);
 t.after(async()=>{if(bridge.server.listening)await new Promise(r=>bridge.server.close(r));fs.rmSync(dir,{recursive:true,force:true});});
 return {bridge,workspace,root,emit,agents,sessions,config,admitted:()=>admitted,cancelled:()=>cancelled};
}
async function open(f){return f.bridge.dispatch({action:'open',conversationId:'test',workspace:f.workspace});}
const send=(f,sid,id='turn1',text='hello')=>f.bridge.dispatch({action:'send',sessionId:sid,requestId:id,text});

test('execution bridge never imports or mounts QQ and global memory MCP',async t=>{
 const f=fixture(t);f.config.mcpClientModule='file:///deliberately-unavailable-client.mjs';
 const s=await open(f);f.agents.get(s.sessionId).ctx={plugin(){throw Error('social MCP must not mount');}};
 await send(f,s.sessionId);assert.equal(f.admitted(),1);
});
test('same session, stable request key, conflicting replay refused',async t=>{
 const f=fixture(t),s=await open(f);await send(f,s.sessionId);await send(f,s.sessionId);assert.equal(f.admitted(),1);
 await assert.rejects(send(f,s.sessionId,'turn1','changed'));assert.equal((await open(f)).sessionId,s.sessionId);
});
test('runtime user-role context is not a desktop takeover',async t=>{
 const f=fixture(t),s=await open(f);await send(f,s.sessionId);
 for(const kind of ['runtime-context','skill-catalog','time-context'])f.emit(s.sessionId,'user/message',{source:{kind},content:[{type:'text',text:'internal'}]});
 f.emit(s.sessionId,'assistant/message',{message:{content:[{type:'text',text:'done'}]}});f.emit(s.sessionId,'turn/end',{reason:{kind:'completed'}});f.agents.get(s.sessionId).status='idle';
 const v=await f.bridge.dispatch({action:'status',sessionId:s.sessionId,requestId:'turn1'});assert.equal(v.mode,'qq');assert.equal(v.run.state,'completed');assert.equal(v.run.text,'done');
 const e=await f.bridge.dispatch({action:'events',sessionId:s.sessionId});assert.equal(e.events.length,2);assert.ok(e.events.every(x=>x.origin==='qq'));
});
test('pending native input takes over without spawning another runtime',async t=>{
 const f=fixture(t),s=await open(f);await send(f,s.sessionId);const a=f.agents.get(s.sessionId);
 a.inbox.nextTurn.push({source:{kind:'user',rpcId:'desktop-1'}});f.bridge.tick();assert.equal(f.cancelled(),1);
 let v=await f.bridge.dispatch({action:'status',sessionId:s.sessionId,requestId:'turn1'});assert.equal(v.mode,'desktop');assert.equal(v.run.state,'handed_off');await assert.rejects(send(f,s.sessionId,'turn2'));
 await assert.rejects(f.bridge.dispatch({action:'handoff',sessionId:s.sessionId,mode:'qq'}));
 a.inbox.nextTurn=[];await f.bridge.dispatch({action:'handoff',sessionId:s.sessionId,mode:'qq'});await send(f,s.sessionId,'turn2');assert.equal(f.admitted(),2);
});
test('desktop completed reply keeps user source and a replay cursor',async t=>{
 const f=fixture(t),s=await open(f);
 f.emit(s.sessionId,'turn/start');f.emit(s.sessionId,'user/message',{source:{kind:'user',rpcId:'native'},content:[{type:'text',text:'native question'}]});
 f.emit(s.sessionId,'assistant/message',{message:{content:[{type:'text',text:'native answer'},{type:'reasoning',text:'not exported'}]}});f.emit(s.sessionId,'turn/end',{reason:{kind:'completed'}});
 const v=await f.bridge.dispatch({action:'events',sessionId:s.sessionId,cursor:0});assert.equal(v.events[1].text,'native answer');assert.equal(v.events[1].user_text,'native question');assert.equal(v.mode,'desktop');
 assert.equal((await f.bridge.dispatch({action:'events',sessionId:s.sessionId,cursor:v.cursor})).events.length,0);
});
test('unregistered sessions and workspace escape are rejected',async t=>{
 const f=fixture(t);await assert.rejects(f.bridge.dispatch({action:'open',conversationId:'outside',workspace:path.dirname(f.root)}));
 await assert.rejects(f.bridge.dispatch({action:'status',sessionId:'session-somebody-else'}));
});
test('large event batches advance only through returned events',async t=>{
 const f=fixture(t),s=await open(f);
 for(let i=0;i<120;i++)f.emit(s.sessionId,'user/message',{source:{kind:'user'},content:[{type:'text',text:'message '+i}]});
 const a=await f.bridge.dispatch({action:'events',sessionId:s.sessionId,cursor:0});assert.equal(a.events.length,100);
 const b=await f.bridge.dispatch({action:'events',sessionId:s.sessionId,cursor:a.cursor});assert.equal(b.events.length,20);
});
test('HTTP denies missing credentials before admitting a prompt',async t=>{
 const f=fixture(t);await new Promise(r=>f.bridge.server.listen(0,'127.0.0.1',r));f.config.port=f.bridge.server.address().port;
 const url=`http://127.0.0.1:${f.config.port}/v1/channel`;
 const denied=await fetch(url,{method:'POST',body:JSON.stringify({action:'health'})});assert.equal(denied.status,403);assert.equal(f.admitted(),0);
 const accepted=await fetch(url,{method:'POST',headers:{Authorization:'Bearer synthetic-token'},body:JSON.stringify({action:'health'})});assert.equal(accepted.status,200);
 fs.writeFileSync(f.config.tokenFile,'');const empty=await fetch(url,{method:'POST',body:JSON.stringify({action:'health'})});assert.equal(empty.status,403);
});
test('a stale QQ cancel cannot cancel a later native desktop turn',async t=>{
 const f=fixture(t),s=await open(f);await send(f,s.sessionId);await f.bridge.dispatch({action:'handoff',sessionId:s.sessionId,mode:'desktop'});
 f.agents.get(s.sessionId).status='running';const count=f.cancelled();
 await f.bridge.dispatch({action:'cancel',sessionId:s.sessionId,requestId:'turn1'});await f.bridge.dispatch({action:'handoff',sessionId:s.sessionId,mode:'desktop'});
 assert.equal(f.cancelled(),count);
});
test('channel lease loss stops only the owned QQ turn',async t=>{
 const f=fixture(t),s=await open(f);await send(f,s.sessionId);f.bridge.state.sessions[s.sessionId].leaseUntil=Date.now()-1;f.bridge.tick();
 const result=await f.bridge.dispatch({action:'status',sessionId:s.sessionId,requestId:'turn1'});assert.equal(result.mode,'desktop');assert.equal(result.run.state,'handed_off');assert.equal(result.run.reason,'channel_lost');
});
test('a newer explicit desktop handoff fences an older queued QQ input',async t=>{
 const f=fixture(t),s=await open(f);await f.bridge.dispatch({action:'handoff',sessionId:s.sessionId,mode:'desktop'});
 await assert.rejects(f.bridge.dispatch({action:'handoff',sessionId:s.sessionId,mode:'qq',inputTime:(Date.now()-2000)/1000}));
 assert.equal((await f.bridge.dispatch({action:'handoff',sessionId:s.sessionId,mode:'qq',inputTime:(Date.now()+1000)/1000})).mode,'qq');
});
test('cancel removes only the pending QQ input, never a native queued message',async t=>{
 const f=fixture(t),s=await open(f);await send(f,s.sessionId);const agent=f.agents.get(s.sessionId);agent.status='idle';
 agent.inbox.nextTurn=[{id:'qq',source:{kind:'user',rpcId:'bluefish:turn1'}},{id:'native',source:{kind:'user',rpcId:'native'}}];
 await f.bridge.dispatch({action:'cancel',sessionId:s.sessionId,requestId:'turn1'});
 assert.deepEqual(agent.inbox.nextTurn.map(x=>x.id),['native']);assert.equal(f.bridge.state.runs.turn1.state,'cancelled');assert.equal(f.cancelled(),0);
});
test('a cold runtime restart retains unknown admission without replaying it',async t=>{
 const f=fixture(t),s=await open(f);await send(f,s.sessionId);f.bridge.save();f.agents.delete(s.sessionId);
 const restored=createBridge({sessions:{get:()=>undefined},agents:{get:()=>undefined}},f.config);
 assert.equal(restored.state.runs.turn1.state,'uncertain');assert.equal(f.admitted(),1);
});
