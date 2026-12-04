"""Compare schedulers with real Store SQL/PDF traffic in one newly created QA schema."""
import argparse, csv, hashlib, json, shutil, statistics, sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from lab import Lab, ROOT, STRATEGIES, fingerprint, store
from qa_paths import prepare_results


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--env-file',type=Path,required=True)
    p.add_argument('--out',type=Path,default=None)
    p.add_argument('--requests',type=int,default=300)
    p.add_argument('--repeats',type=int,choices=range(2,11),default=3)
    args=p.parse_args()
    if args.requests<120:p.error('At least 120 requests per trial are required')
    store.configure(args.env_file)
    out=prepare_results(args.out,'store',benchmark=True)
    out.mkdir(parents=True,exist_ok=False)
    work=out/'work'
    lab=None;trials=[];source=fingerprint();completed=False
    try:
        lab=Lab.__new__(Lab);lab.__init__(work)
        paths=['/api/store/products?limit=24','ORDER',lab.pdf]
        lab.profile((0,0,0))
        for repeat in range(1,args.repeats+1):
            offset=(repeat-1)%len(STRATEGIES)
            for strategy in STRATEGIES[offset:]+STRATEGIES[:offset]:
                label='store-r'+str(repeat)+'-'+strategy
                lab.proxy(strategy,label)
                warm=lab.batch(label+'-warmup',paths,60,8,73)
                if warm['measured']['success']!=60:raise RuntimeError('Store warm-up failed')
                # Reset only this newly created QA schema to equal data volume and stock.
                lab.sql('TRUNCATE st_orders CASCADE')
                lab.sql('UPDATE st_variants SET stock=100000')
                row=lab.batch(label,paths,args.requests,8,20261204)
                with (work/(label+'.csv')).open(newline='') as stream:
                    raw=list(csv.DictReader(stream))
                row.update(strategy=strategy,repeat=repeat,mean_ms=statistics.mean(float(x['latency_ms']) for x in raw))
                snapshot=json.loads((work/(label+'-snapshots.json')).read_text())
                samples=[snapshot['processes_before'],snapshot['processes_after'],*[s['processes'] for s in snapshot['samples']]]
                labels=snapshot['processes_before']
                row['peak_rss_mib']={name:max(s.get(name,{}).get('working_set_bytes',0) for s in samples)/1048576 for name in labels}
                row['cpu_seconds']={name:max(0,snapshot['processes_after'].get(name,{}).get('cpu_seconds',0)-snapshot['processes_before'][name].get('cpu_seconds',0)) for name in labels}
                row['backend_dispatched_delta']={b['id']:b['dispatched']-snapshot['before']['backends'][i]['dispatched'] for i,b in enumerate(snapshot['after']['backends'])}
                trials.append(row)
                print(json.dumps({'strategy':strategy,'repeat':repeat,**row['measured']}),flush=True)
        if fingerprint()!=source:raise RuntimeError('Measured source changed')
        completed=True
    finally:
        if lab and hasattr(lab,'children'):lab.close()
        if out.exists():
            summary=[]
            for strategy in STRATEGIES:
                items=[t for t in trials if t['strategy']==strategy]
                if not items:continue
                item={'strategy':strategy,'trials':len(items),'attempts':sum(t['measured']['count'] for t in items),'failed':sum(t['measured']['http_errors']+t['measured']['client_errors'] for t in items),'timeouts':sum(t['measured']['timeouts'] for t in items)}
                for field in ('successful_rps','p50_ms','p95_ms','p99_ms'):
                    values=[t['measured'][field] for t in items]
                    item[field]={'mean':statistics.mean(values),'sd':statistics.stdev(values) if len(values)>1 else 0}
                summary.append(item)
            result={'runtime_source_sha256':hashlib.sha256(json.dumps(source,sort_keys=True).encode()).hexdigest(),'completed':completed,'trials':trials,'summary':summary,'source':source,'topology':'one Windows host, real isolated PostgreSQL, 3 backend JVMs and 1 proxy; no injected delay','concurrency':8,'requests_per_trial':args.requests,'paths':['catalog','create order','PDF'],'warmup_requests_per_trial':60,'schema_removed':not getattr(lab,'schema_created',True)}
            metadata=json.loads((work/'environment.json').read_text(encoding='utf-8')) if (work/'environment.json').exists() else {}
            result['environment']={k:metadata[k] for k in ('platform','cpu_count','java','jvm','backend_workers','transport') if k in metadata}
            # This work directory belongs to the new output root created above.
            # Verify its resolved boundary and reject links before recursive removal.
            if work.exists():
                assert work.resolve()==out.resolve()/'work'
                for item in (work,*work.rglob('*')):
                    if item.is_symlink() or getattr(item.lstat(),'st_file_attributes',0)&0x400:
                        raise ValueError('Refusing linked QA cleanup path')
                shutil.rmtree(work)
            (out/'results.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    return 0 if completed else 1

if __name__=='__main__':raise SystemExit(main())
