"""Isolated PostgreSQL + three JVMs: HTTP, permissions, transactions and recovery."""
from pathlib import Path
import os,subprocess,socket,time,json,secrets,http.client,hashlib,concurrent.futures,traceback,collections,sys,argparse,tempfile,shutil
repo=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(repo/'scripts'))
from qa_paths import prepare_results
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--out',type=Path,default=None)
parser.add_argument('--browser',action='store_true')
parser.add_argument('--operations',action='store_true')
parser.add_argument('--streaming',action='store_true')
parser.add_argument('--store-benchmark',action='store_true')
parser.add_argument('--backup',action='store_true')
args=parser.parse_args()
output=prepare_results(args.out,'store-integration')
output.mkdir(parents=True,exist_ok=False)
temporary=tempfile.TemporaryDirectory(prefix='pbl4-store-qa-')
root=Path(temporary.name)
(root/'AuditSql.java').write_text('import java.nio.file.*;import java.sql.*;import java.util.*;\nclass AuditSql {public static void main(String[] a)throws Exception {\n var p=new Properties();p.setProperty("user",System.getenv("SHOP_DB_USER"));p.setProperty("password",System.getenv("SHOP_DB_PASSWORD"));p.setProperty("connectTimeout","1");p.setProperty("socketTimeout","3");\n try(var c=DriverManager.getConnection(System.getenv("SHOP_DB_URL"),p);var s=c.createStatement()){\n if(s.execute(Files.readString(Path.of(a[0]))))try(var r=s.getResultSet()){while(r.next())System.out.println(r.getString(1));}\n }\n}}\n',encoding='utf-8')
from app_runtime import java as java21
java=Path(java21())
pg=repo/'.runtime/postgres/bin'
cp=os.pathsep.join(map(str,(root,repo/'target/standalone/classes',repo/'src/main/resources',repo/'lib/postgresql-42.7.14.jar')))
env={k:v for k,v in os.environ.items() if not k.startswith(('SHOP_','STORE_','PBL4_','PG')) and k not in ('JAVA_TOOL_OPTIONS','JDK_JAVA_OPTIONS','_JAVA_OPTIONS')}
password=secrets.token_hex(24)
def port():
    with socket.socket() as s:s.bind(('127.0.0.1',0));return s.getsockname()[1]
pgport=port(); bports=[port() for _ in range(3)]; pport=port()
env.update(SHOP_DB_URL=f'jdbc:postgresql://127.0.0.1:{pgport}/postgres',SHOP_DB_USER='pbl4_audit',SHOP_DB_PASSWORD=password,SHOP_FILES_DIR=str(root/'files'),STORE_ENV='test',STORE_ORIGIN=f'http://127.0.0.1:{pport}',STORE_ENABLED='true',SHOP_ENABLED='false',STORE_ADMIN_EMAIL='admin@audit.invalid',STORE_ADMIN_PASSWORD=secrets.token_hex(16),PBL4_PDF_LAB_ENABLED='false',PGPASSWORD=password,STORE_FAULTS_ENABLED='true',STORE_TEST_FAULT_TOKEN=secrets.token_hex(32))
results={'base_commit':subprocess.check_output(['git','-c','safe.directory='+str(repo),'rev-parse','HEAD'],cwd=repo,text=True).strip(),'source_sha256':{str(p.relative_to(repo)):hashlib.sha256(p.read_bytes()).hexdigest() for p in (repo/'src/main').rglob('*') if p.is_file()},'root':str(root),'ports':{'postgres':pgport,'backends':bports,'proxy':pport},'checks':[]}
children=[]; logs=[]; pgstarted=False

def run(args,name,timeout=40):
    p=subprocess.run([str(x) for x in args],cwd=repo,env=env,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=timeout,creationflags=subprocess.CREATE_NO_WINDOW)
    (root/(name+'.log')).write_text(p.stdout+p.stderr,encoding='utf-8')
    if p.returncode:raise RuntimeError(name+' exit '+str(p.returncode)+': '+p.stderr[-1200:])
    return p.stdout

def check(name,ok,**detail):
    results['checks'].append(dict(name=name,passed=bool(ok),**detail));print(json.dumps(results['checks'][-1],ensure_ascii=True),flush=True)

def req(path,method='GET',data=None,headers=None,target=None):
    h=dict(headers or {})
    if isinstance(data,dict):data=json.dumps(data).encode();h['Content-Type']='application/json'
    c=http.client.HTTPConnection('127.0.0.1',target or pport,timeout=12)
    try:
        c.request(method,path,body=data,headers=h);r=c.getresponse();body=r.read();rh={k.lower():v for k,v in r.getheaders()}
        try:j=json.loads(body)
        except Exception:j=None
        return r.status,rh,body,j
    finally:c.close()

def wait(predicate,seconds=30):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        try:
            value=predicate()
            if value:return value
        except (OSError,ValueError,TypeError,KeyError,RuntimeError):pass
        time.sleep(.1)
    raise TimeoutError('wait condition')

def launch(name,args):
    f=(root/(name+'.log')).open('w',encoding='utf-8');logs.append(f)
    p=subprocess.Popen([str(java),'-Xms16m','-Xmx96m','-XX:ActiveProcessorCount=4','-cp',cp,*map(str,args)],cwd=repo,env=env,stdout=f,stderr=f,stdin=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW);children.append(p);return p

def sql(query):
    label='sql-'+str(time.time_ns());file=root/(label+'.sql');file.write_text(query,encoding='utf-8')
    return run([java,'-Xmx96m','-cp',cp,'AuditSql',file],label).strip()

def auth(register=False,admin=False,email=None):
    wait(lambda: all(b['state']=='UP' and b.get('capabilities',{}).get('catalog')=='AVAILABLE' for b in req('/__proxy/metrics')[3]['backends']))
    s,h,b,j=req('/api/store/session');cookie=h['set-cookie'].split(';')[0];csrf=j['csrf']
    payload={'email':env['STORE_ADMIN_EMAIL'] if admin else (email or 'customer@audit.invalid'),'password':env['STORE_ADMIN_PASSWORD'] if admin else 'Customer-Audit-Secret-12345'}
    if register:payload['name']='Audit Customer'
    began=time.perf_counter()
    s,h,b,j=req('/api/store/auth/'+('register' if register else 'login'),'POST',payload,{'Cookie':cookie,'X-CSRF-Token':csrf})
    results.setdefault('authentication_requests',[]).append({'register':register,'admin':admin,'status':s,'latency_ms':round((time.perf_counter()-began)*1000,3),'backend':h.get('x-proxy-backend')})
    if s!=200:raise RuntimeError('Authentication fixture failed '+str(s)+' '+str(j))
    return {'Cookie':h['set-cookie'].split(';')[0],'X-CSRF-Token':j['csrf']}

try:
    run([java.parent/'javac.exe','--release','21','-d',root,root/'AuditSql.java'],'compile-sql-helper')
    pw=root/'pg-password.txt';pw.write_text(password,encoding='ascii')
    run([pg/'initdb.exe','-D',root/'pgdata','-U','pbl4_audit','--auth=scram-sha-256','--pwfile',pw,'--encoding=UTF8','--locale=C'],'initdb')
    pglog=(root/'postgres-direct.log').open('w',encoding='utf-8');logs.append(pglog)
    pgproc=subprocess.Popen([str(pg/'postgres.exe'),'-D',str(root/'pgdata'),'-h','127.0.0.1','-p',str(pgport)],cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=pglog,stderr=pglog,creationflags=subprocess.CREATE_NO_WINDOW);children.append(pgproc)
    wait(lambda: sql('SELECT 1')=='1',15)
    for action in ('migrate','seed','admin'):run([java,'-Xms16m','-Xmx96m','-XX:ActiveProcessorCount=4','-cp',cp,'com.example.store.StoreAdmin',action],'store-'+action)
    check('isolated_postgresql_migrate_seed_admin',True,postgres_version=run([pg/'postgres.exe','--version'],'postgres-version').strip())
    bs=[launch('backend-'+str(i),['com.example.backend.BackendApplicationServer',p,8,0,0,8]) for i,p in enumerate(bports)]
    for p in bports:wait(lambda p=p:req('/ready',target=p)[0]==200)
    cfg=(repo/'config/application.properties').read_text(encoding='utf-8')
    cfg+='\nproxy.port='+str(pport)+'\nbackend.servers='+','.join(f'127.0.0.1:{p}:8' for p in bports)+'\n'
    (root/'proxy.properties').write_text(cfg,encoding='utf-8')
    proxy=launch('proxy',['com.example.proxy.Main',root/'proxy.properties'])
    wait(lambda: all(b['state']=='UP' for b in req('/__proxy/metrics')[3]['backends']))
    check('three_backend_jvms_ready',True,pids=[p.pid for p in bs],proxy_pid=proxy.pid)
    auth(register=True,email='startup@audit.invalid')
    check('first_registration_after_startup',True,**results['authentication_requests'][-1])
    for expected in ('ROUND_ROBIN','LEAST_CONNECTIONS','ADAPTIVE'):
        s,h,b,j=req('/__proxy/strategy','POST',b'',{'X-Proxy-Action':'cycle-strategy'})
        rs=[req('/work?cost=1') for _ in range(12)]
        counts=dict(collections.Counter(r[1].get('x-proxy-backend') for r in rs))
        check('strategy_'+expected,s==200 and j['strategy']==expected and all(r[0]==200 for r in rs),responses=counts,statuses=dict(collections.Counter(r[0] for r in rs)))
    parallel_start=time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:rs=list(pool.map(lambda _:req('/work?cost=1'),range(96)))
    check('concurrent_http_96_at_16',all(r[0]==200 for r in rs),statuses=dict(collections.Counter(r[0] for r in rs)),elapsed_seconds=round(time.monotonic()-parallel_start,4))
    check('shop_page',req('/shop')[0]==200)
    r=req('/store/assets/app.js');conditional=req('/store/assets/app.js',headers={'If-None-Match':'*'})
    check('store_asset_conditional_304',r[0]==200 and 'etag' not in r[1] and conditional[0]==304,first_status=r[0],etag=r[1].get('etag'),conditional_status=conditional[0],cache_control=r[1].get('cache-control'),body_sha256=hashlib.sha256(r[2]).hexdigest())
    r=req('/admin');rs=req('/admin/shop')
    check('admin_page_anonymous',r[0]==303,admin_status=r[0],location=r[1].get('location'),admin_shop_status=rs[0])
    r=req('/api/store/admin/dashboard');check('admin_api_anonymous_denied',r[0]==401,status=r[0])
    customer=auth(register=True);admin=auth(admin=True)
    r=req('/api/store/admin/dashboard',headers=customer);w=req('/api/store/admin/categories','POST',{'name':'Must Not Exist','slug':'forbidden-audit','active':True},customer);a=req('/api/store/admin/dashboard',headers=admin)
    check('admin_api_customer_denied_admin_allowed',r[0]==403 and w[0]==403 and a[0]==200,customer_get=r[0],customer_post=w[0],admin_get=a[0],forbidden_category_count=sql("SELECT count(*) FROM st_categories WHERE slug='forbidden-audit'"))
    products=req('/api/store/products')[3]['items'];pid=products[0]['id'];detail=req('/api/store/products/'+str(pid))[3]
    variant=detail['variants'][0]['id'];initial=int(sql(f'SELECT stock FROM st_variants WHERE id={variant}'))
    base={'recipient':'Audit Customer','phone':'0901234567','address':'Isolated audit address 123','note':'','payment_method':'COD','guest_token':secrets.token_hex(32),'items':[{'variant_id':variant,'quantity':1}]}
    key=secrets.token_hex(16);oh={**customer,'Idempotency-Key':key}
    first=req('/api/store/orders','POST',base,oh);again=req('/api/store/orders','POST',base,oh);changed=req('/api/store/orders','POST',{**base,'note':'changed'},oh)
    remaining=int(sql(f'SELECT stock FROM st_variants WHERE id={variant}'))
    check('order_idempotency',first[0]==201 and again[0]==200 and again[3].get('replayed') and changed[0]==409 and remaining==initial-1,first=first[0],replay=again[0],conflict=changed[0],initial_stock=initial,remaining_stock=remaining,first_backend=first[1].get('x-proxy-backend'),replay_backend=again[1].get('x-proxy-backend'),same_order=first[3].get('id')==again[3].get('id'))
    second_variant=detail['variants'][1]['id'];sql(f'UPDATE st_variants SET stock=3 WHERE id={second_variant}')
    def order(_):return req('/api/store/orders','POST',{**base,'items':[{'variant_id':second_variant,'quantity':1}]},{**customer,'Idempotency-Key':secrets.token_hex(16)})
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:rs=list(pool.map(order,range(8)))
    counts=dict(collections.Counter(r[0] for r in rs));stock=int(sql(f'SELECT stock FROM st_variants WHERE id={second_variant}'));sold=int(sql(f'SELECT coalesce(sum(quantity),0) FROM st_order_items WHERE variant_id={second_variant}'))
    check('postgresql_concurrent_stock_transaction',counts=={201:3,409:5} and stock==0 and sold==3,statuses=counts,remaining_stock=stock,sold_quantity=sold,responding_backends=sorted(set(r[1].get('x-proxy-backend') for r in rs)))
    # RR distributes eight concurrent requests over all three independent JVMs.
    # Both cases use the fresh QA cluster, never the application's own schema.
    with_req=req('/__proxy/strategy','POST',b'',{'X-Proxy-Action':'cycle-strategy'})
    check('cross_jvm_rr_selected',with_req[0]==200 and with_req[3]['strategy']=='ROUND_ROBIN')
    sql(f'UPDATE st_variants SET stock=3 WHERE id={variant}')
    before=int(sql(f'SELECT coalesce(sum(quantity),0) FROM st_order_items WHERE variant_id={variant}'))
    def cross_order(key): return req('/api/store/orders','POST',base,{**customer,'Idempotency-Key':key})
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        rs=list(pool.map(lambda _:cross_order(secrets.token_hex(16)),range(8)))
    counts=dict(collections.Counter(r[0] for r in rs));backends=set(r[1].get('x-proxy-backend') for r in rs)
    stock=int(sql(f'SELECT stock FROM st_variants WHERE id={variant}'))
    after=int(sql(f'SELECT coalesce(sum(quantity),0) FROM st_order_items WHERE variant_id={variant}'))
    check('cross_jvm_last_stock',counts=={201:3,409:5} and stock==0 and after-before==3 and len(backends)==3,statuses=counts,stock=stock,sold_delta=after-before,backend_count=len(backends))
    sql(f'UPDATE st_variants SET stock=1 WHERE id={variant}')
    before=int(sql('SELECT count(*) FROM st_orders'));same_key=secrets.token_hex(16)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        rs=list(pool.map(lambda _:cross_order(same_key),range(8)))
    counts=dict(collections.Counter(r[0] for r in rs));backends=set(r[1].get('x-proxy-backend') for r in rs)
    after=int(sql('SELECT count(*) FROM st_orders'));stock=int(sql(f'SELECT stock FROM st_variants WHERE id={variant}'))
    ids={r[3].get('id') for r in rs if r[3]}
    check('cross_jvm_same_key',counts=={201:1,200:7} and after-before==1 and stock==0 and len(ids)==1 and len(backends)==3,statuses=counts,new_orders=after-before,stock=stock,backend_count=len(backends))
    pdf=next(x for x in detail['files'] if x['kind']=='PDF');r=req(pdf['url']);head=req(pdf['url'],'HEAD')
    check('shared_pdf_download',r[0]==200 and hashlib.sha256(r[2]).hexdigest()==pdf['sha256'] and head[0]==200 and not head[2],status=r[0],bytes=len(r[2]),sha256=hashlib.sha256(r[2]).hexdigest(),head_status=head[0])
    upload=req('/api/store/admin/products/'+str(pid)+'/files?kind=PDF','POST',r[2],{**admin,'Content-Type':'application/pdf','X-File-Name':'audit.pdf'})
    down=req(upload[3]['url']) if upload[0]==201 else (0,{},b'',None)
    check('admin_pdf_upload_download',upload[0]==201 and down[0]==200 and hashlib.sha256(down[2]).hexdigest()==hashlib.sha256(r[2]).hexdigest(),upload_status=upload[0],download_status=down[0],upload_backend=upload[1].get('x-proxy-backend'),download_backend=down[1].get('x-proxy-backend'))
    # Stop only a child Popen handle created above; never touch the real application.
    bs[0].terminate();bs[0].wait(timeout=10)
    wait(lambda:req('/__proxy/metrics')[3]['backends'][0]['state']=='DOWN')
    rs=[req('/work') for _ in range(15)]
    check('owned_backend_process_death',all(r[0]==200 and r[1].get('x-proxy-backend')!=f'127.0.0.1:{bports[0]}' for r in rs),statuses=dict(collections.Counter(r[0] for r in rs)),distribution=dict(collections.Counter(r[1].get('x-proxy-backend') for r in rs)))
    bs[0]=launch('backend-recovered',['com.example.backend.BackendApplicationServer',bports[0],8,0,0,8]);wait(lambda:req('/__proxy/metrics')[3]['backends'][0]['state']=='UP')
    check('owned_backend_recovery',True,recovery_count=req('/__proxy/metrics')[3]['backends'][0]['recoveries'])
    for p in bports:req('/__test/store-fault?scope=PDF&pdf_failure=true','POST',b'',{'X-Test-Token':env['STORE_TEST_FAULT_TOKEN']},p)
    r=req(pdf['url']);other=req('/api/store/products')
    check('pdf_service_failure_isolation',r[0]==503 and other[0]==200,pdf_status=r[0],outcome=r[1].get('x-service-outcome'),catalog_status=other[0])
    for p in bports:req('/__test/store-fault?scope=PDF&pdf_failure=false','POST',b'',{'X-Test-Token':env['STORE_TEST_FAULT_TOKEN']},p)
    run([pg/'pg_ctl.exe','-D',root/'pgdata','-m','fast','-w','stop'],'postgres-stop-test');pgstarted=False
    wait(lambda:not req('/__proxy/metrics')[3]['backends'][0]['capabilities'].get('catalog')=='AVAILABLE')
    time.sleep(1)
    catalog=req('/api/store/products');page=req('/shop');core=req('/work')
    check('isolated_database_down',catalog[0]==503 and page[0]==200 and core[0]==200,catalog_status=catalog[0],shop_status=page[0],core_status=core[0])
    results['final_metrics']=req('/__proxy/metrics')[3]
    if args.browser or args.operations or args.streaming or args.store_benchmark or args.backup:
        # Reuse the existing full Store/browser suite, after releasing the first JVM set.
        for child in reversed(children):
            if child is not pgproc and child.poll() is None:
                child.terminate(); child.wait(timeout=12)
        pglog=(root/'postgres-extended.log').open('w',encoding='utf-8');logs.append(pglog)
        pgproc=subprocess.Popen([str(pg/'postgres.exe'),'-D',str(root/'pgdata'),'-h','127.0.0.1','-p',str(pgport)],cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=pglog,stderr=pglog,creationflags=subprocess.CREATE_NO_WINDOW);children.append(pgproc)
        wait(lambda:sql('SELECT 1')=='1',15)
        private=root/'qa.env'
        private.write_text('\n'.join(k+'='+env[k] for k in ('SHOP_DB_URL','SHOP_DB_USER','SHOP_DB_PASSWORD','SHOP_FILES_DIR','STORE_ENV','STORE_ORIGIN')),encoding='utf-8')
        suites=[]
        if args.browser:suites.append(('browser','scripts/verify.py','acceptance.json'))
        if args.operations:suites.append(('operations','scripts/ops/acceptance_live.py','result.json'))
        if args.streaming:suites.append(('streaming','scripts/ops/acceptance_streaming.py','result.json'))
        if args.store_benchmark:suites.append(('store_benchmark','scripts/benchmark/store_runner.py','results.json'))
        for label,script,result_name in suites:
            try:
                run([sys.executable,'-B',repo/script,'--env-file',private,'--out',root/label],label,timeout=1200)
            finally:
                result_file=root/label/result_name
                if result_file.exists():results[label]=json.loads(result_file.read_text(encoding='utf-8'))
            extended=results[label]
            if label=='streaming':extended['memory']=json.loads((root/label/'memory.json').read_text(encoding='utf-8'))
            if label=='store_benchmark':check('store_benchmark_completed',extended['completed'],trials=len(extended['trials']))
            else:check('extended_'+label,extended['passed'],checks=len(extended['checks']))
            results[label]=extended

        if args.backup:
            sys.path.insert(0,str(repo/'scripts/ops'))
            import consistent_bundle
            check('backup_source_writers_stopped',all(c.poll() is not None for c in children if c is not pgproc))
            def table_fingerprint():
                tables=sql("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename").splitlines()
                fingerprints={}
                for name in tables:
                    if not name.replace('_','').isalnum():raise ValueError('Unexpected SQL table identifier')
                    fingerprints[name]=sql("SELECT count(*)||':'||md5(coalesce(string_agg(j::text,E'\\n' ORDER BY j::text),'')) FROM (SELECT row_to_json(t) j FROM public."+name+" t) q")
                return fingerprints
            original=table_fingerprint()
            archive=root/'qa-backup.tar.gz'
            consistent_bundle.backup_offline(private,archive,'STOPPED_ALL_WRITERS')
            manifest=consistent_bundle.verify(archive)
            check('backup_bundle_checksum',True,files=len(manifest['files']))
            restored=consistent_bundle.restore_new(private,archive,'restored_qa',root/'restored-files','CREATE_NEW_DATABASE_AND_FILES')
            old_url=env['SHOP_DB_URL'];old_files=env['SHOP_FILES_DIR']
            try:
                env['SHOP_DB_URL']=old_url.rsplit('/',1)[0]+'/restored_qa'
                env['SHOP_FILES_DIR']=str(root/'restored-files')
                restored_fingerprint=table_fingerprint()
                check('restored_database_matches_all_public_tables',original==restored_fingerprint,tables=len(original))
                for action in ('check','audit'):
                    run([java,'-Xmx96m','-cp',cp,'com.example.store.StoreAdmin',action],'restored-store-'+action)
                check('restored_store_check_and_file_audit',True,files=restored['file_count'])
                results['backup_restore']={'passed':original==restored_fingerprint,'tables':len(original),'files':restored['file_count']}
            finally:
                env['SHOP_DB_URL']=old_url;env['SHOP_FILES_DIR']=old_files

except Exception as e:
    results['fatal']=type(e).__name__+': '+str(e);traceback.print_exc()
    # Keep bounded diagnostics before stopping only this runner's child processes.
    for child in children:
        if child is not globals().get('pgproc') and child.poll() is None:
            try:run([java.parent/'jcmd.exe',child.pid,'Thread.print'],'threads-'+str(child.pid),timeout=12)
            except Exception:pass
    try:
        results['failure_database_activity']=sql("SELECT coalesce(json_agg(json_build_object('pid',pid,'state',state,'wait_type',wait_event_type,'wait_event',wait_event,'transaction_age_s',extract(epoch FROM now()-xact_start),'query_age_s',extract(epoch FROM now()-query_start)))::text,'[]') FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid()")
    except Exception:pass
    try:results['failure_metrics']=req('/__proxy/metrics')[3]
    except Exception:pass
    results['failure_backend_readiness']=[]
    for backend_port in bports:
        try:results['failure_backend_readiness'].append(req('/ready',target=backend_port)[3])
        except Exception:pass
finally:
    if 'pgproc' in globals() and pgproc.poll() is None:
        try:run([pg/'pg_ctl.exe','-D',root/'pgdata','-m','fast','-w','stop'],'postgres-graceful-final')
        except Exception as e:results['postgres_stop_error']=str(e)
    for p in reversed(children):
        if p.poll() is None:
            p.terminate()
            try:p.wait(timeout=12)
            except subprocess.TimeoutExpired:p.kill();p.wait(timeout=5)
    if pgstarted:
        try:run([pg/'pg_ctl.exe','-D',root/'pgdata','-m','fast','-w','stop'],'postgres-stop-final')
        except Exception as e:results['cleanup_error']=str(e)
    for f in logs:f.close()
    results['children_stopped']=all(p.poll() is not None for p in children)
    results['passed']=not results.get('fatal') and not results.get('postgres_stop_error') and results['children_stopped'] and all(c['passed'] for c in results['checks'])
    (output/'results.json').write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf-8')
    if not results['passed']:
        (output/'failure.log').write_text('\n'.join(p.name+':\n'+p.read_text(encoding='utf-8',errors='replace')[-4000:] for p in root.glob('*.log')),encoding='utf-8')
    if results['children_stopped']:
        temporary.cleanup()
    else:
        temporary._finalizer.detach()
        print('Retained QA directory because a child did not stop: '+str(root))
    print('Integration '+('PASS' if results['passed'] else 'FAIL')+': '+str(output/'results.json'),flush=True)
sys.exit(0 if results['passed'] else 1)
