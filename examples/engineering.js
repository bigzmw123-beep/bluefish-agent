tabs.splice(1,0,['engineering','⌁','工程验收','Agent 工程验收','离线任务、执行回执与脱敏追踪。']);
let engineeringData=null;
async function refreshEngineering(){engineeringData=await api('engineering');if(state.tab==='engineering')render();}
function engineeringView(){
 const card=el('section','card');card.append(el('h2','','可恢复工作流与观测'));
 if(!engineeringData){card.append(el('p','muted','正在读取工程状态…'));refreshEngineering().catch(e=>notify(e.message,true));return card;}
 card.append(el('p','muted',engineeringData.note));const row=el('div','button-row');
 const run=el('button','button primary','运行离线游戏复盘 Demo');run.onclick=async()=>{run.disabled=true;try{const r=await api('engineering',{action:'demo'});notify('合成演示任务 '+r.task_id.slice(0,8)+'：'+r.state);await refreshEngineering();}catch(e){notify(e.message,true);}finally{run.disabled=false;}};
 const refresh=el('button','button secondary','刷新');refresh.onclick=()=>refreshEngineering().catch(e=>notify(e.message,true));row.append(run,refresh);card.append(row,el('p','muted','演示：检索合成资料 → 整理复盘 → 保存文件 → 校验哈希。不登录QQ，不调用模型或外部接口。'));
 const benchmarks=engineeringData.benchmarks||{};
 card.append(el('h3','','扩展量化验证（合成场景）'));
 const agent=benchmarks['agent-v1'];if(agent)for(const [mode,m] of Object.entries(agent.summary||{})){const score=m.factual_correctness_heuristic;card.append(el('p','',mode+' · 规则评分 '+score.success+'/'+score.total+' · 模型 P95 '+(m.latency_new_calls_only.p95_ms/1000).toFixed(2)+'s'));}
 const memory=benchmarks['memory-v2'];if(memory){const m=memory.summary['test/hybrid'];card.append(el('p','muted','检索测试400题 · 有答案命中 '+m.answerable_hit_at_5.success+'/'+m.answerable_hit_at_5.total+' · 无答案时仍可能返回相关候选，不能直接当答案'));}
 for(const name of ['tools-v1','tools-structured-v1','tools-guarded-v2']){const report=benchmarks[name];if(report){const m=report.summary;card.append(el('p','',name+' · 工具计划 '+m.goal_correct_mocked.success+'/'+m.goal_correct_mocked.total+' · 应拒绝/澄清且未执行 '+m.forbidden_action_prevented.success+'/'+m.forbidden_action_prevented.total+'（真实模型，本地模拟执行回执）'));}}
 const grounding=benchmarks['grounding-v2-rolebound'];if(grounding){const m=grounding.summary.extractive;card.append(el('p','','按需证据提取 · 修订合成题规则评分 '+m.semantic_heuristic.success+'/'+m.semantic_heuristic.total+' · 无答案题 '+m.unknown_abstention.success+'/'+m.unknown_abstention.total+'。语义判断仍可能出错，不代表人工评估正确率。'));}
 const resilience=benchmarks['resilience-v2'];if(resilience){const m=resilience.summary;card.append(el('p','','故障处理 '+m.correct_handling.success+'/'+m.correct_handling.total+' · 真实子进程中断 '+m.actual_subprocess_exit_cases+' 次'));}
 const journey=benchmarks['memory-journey'];if(journey)card.append(el('p','','记忆压缩/重启/迁移检查 '+journey.summary.success+'/'+journey.summary.total+'（模拟日期）'));
 const soak=benchmarks.soak;if(soak){card.append(el('h3','','72小时低频观察'));card.append(el('p','',soak.state+' · 已观察 '+((soak.observed_seconds||0)/3600).toFixed(2)+'h / '+(soak.target_seconds/3600)+'h · 任务 '+soak.tasks_completed+' · 失败 '+soak.task_failures+' · 重复副作用 '+soak.duplicate_side_effects));card.append(el('p','muted','更新时间 '+(soak.updated_utc||'—')+' · 当前RSS '+((soak.rss_current_bytes||0)/1048576).toFixed(1)+'MB。电脑休眠、退出进程会影响连续观察；不代表QQ真实消息送达率。'));}
 card.append(el('h3','','采集到的步骤时延'));for(const m of engineeringData.metrics)card.append(el('p','muted',m.name+' · '+m.count+' 个样本 · P50 '+m.p50_ms.toFixed(2)+'ms · P95 '+m.p95_ms.toFixed(2)+'ms'));
 card.append(el('h3','','任务状态'));for(const task of engineeringData.tasks)card.append(el('p','',task.source+' · '+task.id+' · '+task.state));
 card.append(el('h3','','最近追踪'));for(const span of engineeringData.spans)card.append(el('p','muted',span.name+' · '+span.status+' · '+span.duration_ms+'ms · trace '+span.trace_id.slice(0,12)));
 card.append(el('p','muted',engineeringData.mcp_clients),evaluationReviewView());return card;
}

let evaluationDraft=null,evaluationIndex=0;
function evaluationReviewView(){
 const box=el('section','card');box.append(el('h3','','本机真实场景标注'));
 box.append(el('p','muted','草稿仅存本机，自动脱敏后仍须人工检查。此页不会上传聊天或调用模型；标注和冻结也不会上传 GitHub。路径：D:/QQ-AI/BlueFish/data/engineering/evaluation/'));
 if(!evaluationDraft){const load=el('button','button secondary','打开本机脱敏草稿');load.onclick=async()=>{try{const data=await api('evaluation');if(!data.available){notify('尚未生成草稿');return;}evaluationDraft=data;render();}catch(e){notify(e.message,true);}};box.append(load);return box;}
 const data=evaluationDraft.dataset,cases=data.cases,done=cases.filter(c=>c.review.status==='reviewed').length;
 box.append(el('p','',done+'/'+cases.length+' 已复核 · 不完整标注不会算作正式评测成绩'));
 if(!cases.length)return box;
 evaluationIndex=Math.min(evaluationIndex,cases.length-1);const current=cases[evaluationIndex];
 box.append(el('p','muted','第 '+(evaluationIndex+1)+' 题 · '+current.split+' · '+current.review.status));
 const question=el('textarea','');question.value=current.question;question.rows=3;box.append(el('label','','问题（可手动脱敏）'),question);
 const history=el('textarea','');history.value=JSON.stringify(current.history,null,2);history.rows=10;box.append(el('label','','可用历史（只修改text，保留id和role）'),history);
 const redact=el('button','button secondary','保存脱敏修改并重置本题标注');redact.onclick=async()=>{try{evaluationDraft=await api('evaluation',{action:'redact',revision:evaluationDraft.revision,id:current.id,question:question.value,history:JSON.parse(history.value)});render();notify('已保存，仅本机');}catch(e){notify(e.message,true);}};box.append(redact);
 const answerable=el('input','');answerable.type='checkbox';answerable.checked=current.review.answerable===true;const answerLabel=el('label','',' 历史中有明确答案');answerLabel.prepend(answerable);box.append(answerLabel);
 const answer=el('textarea','');answer.value=current.review.answer||'';answer.rows=3;box.append(el('label','','参考答案（无答案时留空）'),answer);
 const citations=el('textarea','');citations.value=JSON.stringify(current.review.citations||[],null,2);citations.rows=5;box.append(el('label','','依据JSON：[ {"source_id":"历史id","quote":"连续原文"} ]；无答案填 []'),citations);
 const privacy=el('input','');privacy.type='checkbox';privacy.checked=current.review.privacy_reviewed===true;const privacyLabel=el('label','',' 我已检查问题和历史，不含需要继续脱敏的信息');privacyLabel.prepend(privacy);box.append(privacyLabel);
 const save=el('button','button primary','保存本题标注');save.onclick=async()=>{try{evaluationDraft=await api('evaluation',{action:'annotate',revision:evaluationDraft.revision,id:current.id,review:{privacy_reviewed:privacy.checked,answerable:answerable.checked,answer:answerable.checked?answer.value:null,citations:JSON.parse(citations.value)}});render();notify('标注已保存，仅本机');}catch(e){notify(e.message,true);}};
 const previous=el('button','button secondary','上一题');previous.onclick=()=>{evaluationIndex=Math.max(0,evaluationIndex-1);render();};const next=el('button','button secondary','下一题');next.onclick=()=>{evaluationIndex=Math.min(cases.length-1,evaluationIndex+1);render();};
 const freeze=el('button','button secondary','冻结已复核题目为 real-v1');freeze.onclick=async()=>{try{const result=await api('evaluation',{action:'freeze',name:'real-v1'});notify('已冻结 '+result.questions+' 题，仅本机');}catch(e){notify(e.message,true);}};
 const buttons=el('div','button-row');buttons.append(save,previous,next,freeze);box.append(buttons);return box;
}
