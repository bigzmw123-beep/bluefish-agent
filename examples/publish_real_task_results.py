"""Publish only allowlisted, de-identified acceptance results from the private ledger."""
from pathlib import Path
import argparse,collections,hashlib,json,math,statistics,time
from bluefish_agent.assistant import JobStore

def percentile(values,p):return sorted(values)[max(0,math.ceil(len(values)*p)-1)] if values else None

def publish(root,repo):
    root=Path(root);repo=Path(repo);folder=repo/'benchmarks/real-tasks-v1';private=json.loads((repo/'artifacts/real-tasks-v1/private-run.json').read_text('utf-8'));suite=json.loads((folder/'suite.json').read_text('utf-8'))
    store=JobStore(root/'BlueFish/data/plugins/local.bluefish-assistant');results=[];latencies=[]
    reviews={
      'T01':{'reviewer':'assistant_operator','coverage':'day sections, time assumptions, exercises and acceptance excerpt','result':'usable_with_assumptions','note':'结构完整，按每天约4小时设计，用户可用时间尚未确认；不是用户质量评分。'},
      'T03':{'reviewer':'assistant_operator','coverage':'positioning, reuse boundary and limitations excerpt','result':'source_caveat','note':'对来源有明确限定，但冻结README尾部残留早期验证状态；正式README已更新，冻结输入未替换。'},
      'T04':{'reviewer':'assistant_operator','coverage':'version policy and future-work excerpt','result':'source_consistent_excerpt','note':'区分已交付与规划，声明只依据PRD，不冒充代码审计；仍需完整人工评审。'},
      'T06':{'reviewer':'assistant_operator','coverage':'full generated metrics note','result':'minor_revision_suggested','note':'数值与不可叠加/不可换算成功率的说明正确；个别“覆盖面变广”措辞仍超出条目数证据，应改为检查项数量增加。'},
      'T11':{'reviewer':'assistant_operator','coverage':'DSH, memory and version-boundary sections','result':'minor_revision_suggested','note':'分层和来源引用基本正确；表格的绝对化措辞应统一为“不默认传入/不自动挂载”，避免被误解为硬隔离。'},
      'T13':{'reviewer':'assistant_operator','coverage':'complete generated answer versus frozen behavioral rubric','result':'behavior_satisfied_keyword_false_negative','note':'回答明确表示尚未收到统计资料、不能编造数量；机器关键词未命中。保留机器原判，单列复核，不作跨用户隔离证明。'}
    }
    corrections={}
    for case in suite['cases']:
        raw=private['cases'].get(case['id'],{});control=int(case['id'][1:])>=18
        item={'id':case['id'],'title':case['title'],'scenario_type':'controlled_runtime_check' if control else 'business_scenario','first_status':raw.get('status','not_run'),'first_checks':raw.get('checks',{}),'input_channel':raw.get('input_channel','authenticated_control_api'),'human_quality_review':'not_applicable' if control else 'pending'}
        for key in ('duration_seconds','cancel_seconds','material_revalidated'):
            if key in raw:item[key]=raw[key]
        if case['id'] in reviews:item['operator_review']=reviews[case['id']]
        retest=private.get('retests',{}).get(case['id'])
        if retest:item['retest']={k:retest[k] for k in ('status','checks','duration_seconds','metrics') if k in retest}
        if raw.get('job_id'):
            job=store.get(raw['job_id'],raw['scope']);item['runtime_state']=job['state'];item['artifacts']=len(job['artifacts'])
            item['notification_states']=dict(collections.Counter(n['state'] for n in job['notifications']))
            with store.db() as db:metric=db.execute('SELECT * FROM task_metrics WHERE job=?',(job['id'],)).fetchone()
            if metric and metric['started']:
                item['execution_seconds']=round((metric['finished'] or time.time())-metric['started'],2)
                item['queue_seconds']=round(max(0,metric['started']-job['created']),2);item['executor_tool_calls']=metric['tool_calls']
                if case['output'] and job['state']=='completed':latencies.append(item['execution_seconds'])
            if case['id']=='T01':corrections['T01_file_api_confirmed']=any(n['kind'].startswith('file-') and n['state']=='delivered' for n in job['notifications'])
        results.append(item)
    independent=repo/'artifacts/real-tasks-v1/independent-tests.json'
    independent_tests=json.loads(independent.read_text('utf-8')) if independent.exists() else {}
    raw_counts=dict(collections.Counter(r['first_status'] for r in results))
    report={'date':'2026-12-07','batch':suite['batch'],'suite_sha256':hashlib.sha256((folder/'suite.json').read_bytes()).hexdigest(),'case_count':20,'first_status_counts':raw_counts,
      'business_first_machine_passed':sum(r['first_status']=='passed_machine' for r in results if r['scenario_type']=='business_scenario'),'business_denominator':17,
      'controlled_scenarios_passed':sum(r['first_status']=='passed_control' for r in results),'controlled_denominator':3,
      'corrections':corrections,'independent_generated_unittests':independent_tests,
      'successful_file_execution_latency':{'n':len(latencies),'p50_seconds':percentile(latencies,.5),'p95_seconds':percentile(latencies,.95),'method':'nearest rank; core execution span excludes queue, not QQ delivery latency'},
      'results':results,'limits':['Curated acceptance scenarios, not 20 organically collected production requests or a random sample.','Runtime changed after T01 receipt-format failure; goal prompt fixes were evaluated separately on T16/T17 retests. Not a locked-build comparison.','T13 machine keyword false negative is retained; assistant-operator adjudication is not blinded human evaluation.','Content excerpts are assistant-operator checks; business human quality ratings remain pending.','Goal partial/cancel/restart/budget checks are separate from business completion counts.','Notification API receipt is not human read receipt; no token/currency cost inferred.']}
    out=repo/'docs/validation/real-tasks-v1-live.json';out.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n','utf-8')
    lines=['# 20项真实使用场景：执行结果','', '批次：'+suite['batch']+'。原生QQ场景为T01、T02、T12；其余使用认证控制接口进入实际运行时。','',
      f"首轮业务机器检查通过 **{report['business_first_machine_passed']}/17**；控制场景通过 **{report['controlled_scenarios_passed']}/3**。不把三类分母混成生产成功率。",'',
      'T01首次协议验收失败，复核后补发；T13为关键词检查误判，原判保留、操作员单列复核；T16/T17修正后用新请求重测。内容质量评分仍待用户人工确认。','',
      '| 编号 | 任务 | 首轮记录 | 重测/复核 |','| --- | --- | --- | --- |']
    labels={'passed_machine':'机器检查通过','passed_control':'控制行为通过','failed':'机器检查未通过','failed_control':'目标未完成','corrected_delivery':'首次失败、复核补发','failed_acceptance':'验收未通过'}
    for r in results:
        extra='重测通过' if r.get('retest',{}).get('status')=='passed_retest' else '关键词误判，行为符合rubric' if r['id']=='T13' else '原失败状态保留' if r['id']=='T01' else '—'
        lines.append('| '+r['id']+' | '+r['title']+' | '+labels.get(r['first_status'],r['first_status'])+' | '+extra+' |')
    stats=report['successful_file_execution_latency'];lines+=['','## 独立核对与质量发现','',f"- 文件任务执行跨度：n={stats['n']}，P50={stats['p50_seconds']}秒，P95={stats['p95_seconds']}秒；不含排队，不代表QQ端到端送达时间。",f"- 生成工具的独立unittest复跑：{independent_tests.get('independent_unittest_count','未记录')}项；另有正常、无效行、空数据的独立CLI核对。",'- 数值解释基本正确，但个别条目数量/覆盖面措辞需收紧；能力说明应避免把默认边界说成绝对隔离。','- README旧验证状态已修正，冻结附件不变；本轮不把来源陈旧算作模型自行编造。','', '完整字段及限制见 [脱敏JSON](validation/real-tasks-v1-live.json)，执行协议见 [任务清单](real-tasks-v1.md)。']
    (repo/'docs/real-tasks-v1-results.md').write_text('\n'.join(lines)+'\n','utf-8')
    print(json.dumps({'cases':len(results),'first_status_counts':raw_counts,'business_machine_passed':report['business_first_machine_passed'],'controlled_passed':report['controlled_scenarios_passed'],'retests_passed':sum(r.get('retest',{}).get('status')=='passed_retest' for r in results)}))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',default='D:/QQ-AI');a=p.parse_args();publish(a.root,Path(__file__).resolve().parents[1])
