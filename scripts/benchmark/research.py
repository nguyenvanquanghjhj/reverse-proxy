"""Summarize retained CSV/JSON experiments. Quantiles are per run; bars show mean +/- sample SD across repeats."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

import argparse,csv,hashlib,json,statistics,sys
from pathlib import Path
from datetime import datetime,timezone

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('directory',type=Path);p.add_argument('--bulkhead',type=Path);args=p.parse_args()
    root=args.directory.resolve();results=json.loads((root/'results.json').read_text(encoding='utf-8'));env=json.loads((root/'environment.json').read_text(encoding='utf-8'))
    rows=[]
    for run in results:
        if 'measured' not in run:continue
        m=run['measured'];snapshot=json.loads((root/(run['label']+'-snapshots.json')).read_text(encoding='utf-8'))
        with (root/(run['label']+'.csv')).open(encoding='utf-8',newline='') as file:raw_csv=list(csv.DictReader(file))
        measured=[row for row in raw_csv if row['kind']=='measured']
        starts=[float(row['started_s']) for row in measured]
        assert len(measured)==m['count']==run['n']
        assert sum(200<=int(row['status'])<400 for row in measured)==m['success']
        assert abs(sorted(float(row['latency_ms']) for row in measured)[__import__('math').ceil(len(measured)*.95)-1]-m['p95_ms'])<.000001
        waits=samples=0
        for before,after in zip(snapshot.get('backend_raw_before',[]),snapshot.get('backend_raw_after',[])):
            waits+=float(after['queueWaitTotalMs'])-float(before['queueWaitTotalMs']);samples+=int(after['queueWaitSamples'])-int(before['queueWaitSamples'])
        raw=[sample for s in snapshot['samples'] for sample in s.get('backend_raw',[])]
        processes=[proc for s in snapshot['samples'] for proc in s.get('processes',{}).values()]
        background=run.get('background-pdf',{})
        rows.append({'experiment':run['experiment'],'repeat':run['repeat'],'strategy':run['strategy'],
            'count':m['count'],'success':m['success'],'success_rps':m['successful_rps'],'attempted_rps':run['attempted_rps'],
            'configured_offered_rps':run.get('configured_offered_rps'),'errors':m['http_errors']+m['client_errors'],'timeouts':m['timeouts'],
            'observed_start_rps':(len(starts)-1)/(max(starts)-min(starts)) if len(starts)>1 else None,
            'proxy_503':m['proxy_rejected_503'],'backend_503':m['backend_http503'],'p50_ms':m['p50_ms'],'p95_ms':m['p95_ms'],'p99_ms':m['p99_ms'],
            'success_p95_ms':m['successful_p95_ms'],'queue_wait_mean_ms':waits/samples if samples else None,
            'peak_backend_heap_bytes':max([int(r['heapUsedBytes']) for r in raw] or [0]),
            'peak_backend_queued':max([int(r['queuedRequests']) for r in raw] or [0]),
            'peak_os_threads':max([r.get('os_thread_count',0) for r in processes] or [0]),
            'peak_working_set_bytes':max([r.get('working_set_bytes',0) for r in processes] or [0]),
            'peak_exchange_sockets':snapshot['after']['transport']['peakSockets'],
            'active_exchange_sockets_after':snapshot['after']['transport']['activeSockets'],
            'background_pdf_count':background.get('count',0),'background_pdf_success':background.get('success',0),
            'background_pdf_errors':background.get('http_errors',0)+background.get('client_errors',0),
            'max_schedule_lag_ms':run.get('max_schedule_lag_ms'),
            'observation_errors':len(snapshot.get('observation_errors',[]))})
    with (root/'runs.csv').open('w',newline='',encoding='utf-8') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    groups={}
    for row in rows:groups.setdefault((row['experiment'],row['strategy']),[]).append(row)
    summary=[]
    for (experiment,strategy),runs in groups.items():
        item={'experiment':experiment,'strategy':strategy,'repeats':len(runs),'count':sum(r['count'] for r in runs),'errors':sum(r['errors'] for r in runs),'timeouts':sum(r['timeouts'] for r in runs)}
        for key in ('p50_ms','p95_ms','p99_ms','success_p95_ms','success_rps','queue_wait_mean_ms','background_pdf_success','background_pdf_errors','peak_backend_queued'):
            values=[r[key] for r in runs if r[key] is not None]
            item[key]={'mean':statistics.mean(values),'sd':statistics.stdev(values) if len(values)>1 else 0,'min':min(values),'max':max(values)} if values else None
        summary.append(item)
    provenance={'generated_utc':datetime.now(timezone.utc).isoformat(),'started_utc':env['started_utc'],
        'source_digest':hashlib.sha256(json.dumps(env['source'],sort_keys=True).encode()).hexdigest(),
        'results_sha256':hashlib.sha256((root/'results.json').read_bytes()).hexdigest(),
        'conditions':'One Windows host, loopback. Four backend workers; -Xms64m -Xmx192m. Fresh backend JVMs each repeat, fresh proxy per condition/strategy; the same accumulating private database and OS caches persist. 30 warm-up requests. RR/LC/Adaptive order rotated.',
        'latency':'All outcomes, including rejections and timeouts. Mean of per-run quantiles, not pooled percentiles; sample SD across repeats. Success-only p95 retained separately.',
        'load':'Fixed closed-loop concurrency 12 except overload: independently paced 30/100/300 RPS, finite 240 requests and <=96 generator workers. Generator scheduling lag retained. Backend delay is application sleep, not TCP RTT.',
        'limitations':['Single host and shared PostgreSQL; not LAN or production capacity.','Short runs and only three repeats; no confidence interval or causal bottleneck proof.','Resource polling adds matched observer traffic.','Queue wait is cumulative worker-admission mean, not p95 or database lock wait.','OS working set/private bytes are distinct from JVM heap.','PDF background workers are closed-loop; their completed count changes with foreground duration.']}
    status=root/'execution-status.json'
    if status.exists():provenance['execution_status']=json.loads(status.read_text(encoding='utf-8'))
    publishable=provenance.get('execution_status',{}).get('publishable',True)
    output={'provenance':provenance,'summary':summary,'failures':[r for r in results if r['experiment']=='failure-recovery']}
    if args.bulkhead:
        location=args.bulkhead.resolve()
        output['bulkhead']={'source':str(location),'summary':json.loads((location/'summary.json').read_text(encoding='utf-8')),
            'results_sha256':hashlib.sha256((location/'results.json').read_bytes()).hexdigest()}
    (root/'summary.json').write_text(json.dumps(output,indent=2),encoding='utf-8')
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    strategies=['ROUND_ROBIN','LEAST_CONNECTIONS','ADAPTIVE'];colors=['#167d68','#bc5426','#7054ab'];lookup={(r['experiment'],r['strategy']):r for r in summary}
    plt.rcParams.update({'font.size':10,'figure.dpi':130,'axes.spines.top':False,'axes.spines.right':False})
    def save(fig,name):
        if not publishable:fig.suptitle('CALIBRATION / SUPERSEDED — see execution-status.json',fontsize=10,color='#a63232')
        fig.tight_layout();fig.savefig(root/(name+'.png'));fig.savefig(root/(name+'.svg'));plt.close(fig)
    fig,axes=plt.subplots(1,2,figsize=(12,4.6));experiments=['homogeneous','heterogeneous','slow-backend','mixed']
    for ax,key,title in zip(axes,['p95_ms','success_rps'],['All-outcome p95 (ms)','Successful requests / second']):
        for j,strategy in enumerate(strategies):
            values=[lookup[(e,strategy)][key] for e in experiments]
            ax.bar([i+(j-1)*.24 for i in range(4)],[v['mean'] for v in values],.23,yerr=[v['sd'] for v in values],capsize=3,label=strategy,color=colors[j])
        ax.set_xticks(range(4),['Equal','Unequal delay','One slow','Mixed']);ax.set_title(title);ax.set_ylim(bottom=0);ax.grid(axis='y',alpha=.2)
    axes[0].legend(fontsize=8);save(fig,'algorithm-comparison')
    for prefix,xs,key,title,name in [('overload-rps',[30,100,300],'success_rps','Overload: achieved successful throughput','overload'),('interference-pdf',[0,4,8,16],'p95_ms','Order all-outcome p95 under background PDF workers','interference')]:
        fig,ax=plt.subplots(figsize=(8,4.6))
        for j,strategy in enumerate(strategies):
            values=[lookup[(prefix+str(x),strategy)][key] for x in xs]
            ax.errorbar(xs,[v['mean'] for v in values],yerr=[v['sd'] for v in values],marker='o',capsize=4,label=strategy,color=colors[j])
        ax.set_xlabel('Configured offered RPS' if prefix=='overload-rps' else 'Background PDF workers');ax.set_ylabel('Successful RPS' if key=='success_rps' else 'p95 (ms)');ax.set_title(title);ax.set_ylim(bottom=0);ax.legend(fontsize=8);ax.grid(alpha=.2);save(fig,name)
    print('Summarized',len(rows),'runs;',len(summary),'groups:',root/'summary.json')

if __name__=='__main__':main()
