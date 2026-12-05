import csv,json,os,platform,subprocess,sys,time,urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright,expect
ROOT=Path(__file__).resolve().parents[1]
def run_extras(env,tmp,out,base,stack,process,wait,api,scalar,jar,port):
    # Exercise the actual supervisor and live Java API with a real browser.
    e={**env,'PORT':str(port()),'WORKERS':'2'}
    bbase='http://127.0.0.1:'+e['PORT']
    open_local=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with process(['java','-jar',str(jar),'all'],e,tmp/'supervisor.log'):
        wait(lambda:open_local.open(bbase+'/healthz',timeout=2).status==200)
        with sync_playwright() as pw:
            opts={'headless':True}
            if os.environ.get('CHROMIUM_BIN'):opts['executable_path']=os.environ['CHROMIUM_BIN']
            browser=pw.chromium.launch(**opts)
            try:
                page=browser.new_page(viewport={'width':1280,'height':820});page.goto(bbase)
                page.get_by_role('button',name='Enqueue job').click()
                expect(page.locator('#feedback')).to_contain_text('Created')
                job=page.locator('#identity').inner_text().split(' · ')[0]
                page.get_by_role('button',name='Repeat same request').click()
                expect(page.locator('#feedback')).to_contain_text('Same request returned '+job)
                expect(page.locator('#state')).to_have_text('SUCCEEDED',timeout=20000)
                expect(page.locator('#effects')).to_have_text('1',timeout=12000)
                expect(page.locator('#events')).to_contain_text('OUTBOX_REUSED')
                page.set_viewport_size({'width':390,'height':844});assert page.evaluate('document.documentElement.scrollWidth')<=390
                page.get_by_label('Failure scenario').select_option('poison_job');page.get_by_role('button',name='Enqueue job').click()
                expect(page.locator('#state')).to_have_text('DEAD_LETTER',timeout=20000)
                page.get_by_text('Dead-letter recovery',exact=True).click()
                page.get_by_label('Operator token').fill(env['ADMIN_TOKEN']);page.get_by_role('button',name='Repair and requeue').click()
                expect(page.locator('#state')).to_have_text('SUCCEEDED',timeout=18000);expect(page.locator('#effects')).to_have_text('1',timeout=12000)
                sys.path.insert(0,str(ROOT/'scripts'));from replay import build
                replay=out/'Faultline_Replay_MP-11.html';build(out/'traces.json',replay)
                page.goto(replay.as_uri());expect(page.get_by_text('Recorded trace replay')).to_be_visible()
                page.get_by_label('Failure scenario').select_option('crash_before_commit')
                page.get_by_role('slider').press('Home');expect(page.locator('#state')).to_have_text('QUEUED')
                page.get_by_role('slider').press('End');expect(page.locator('#effects')).to_have_text('1')
                version=browser.version
            finally:browser.close()
    supervisor=(tmp/'supervisor.log').read_text()
    assert 'worker_restarted exit=137' in supervisor
    (out/'browser.json').write_text(json.dumps({'chromium':version,'live_http':200,'supervisor_child_exit':137,'tests':['duplicate submit same job ID','real supervised crash, outbox reuse, single effect','mobile 390px','dead-letter repair via operator UI','offline recorded replay, keyboard seek']},indent=2))
    print('PASS live dashboard, automatic worker restart, repaired job and offline keyboard replay',flush=True)
    results=[]
    for workers in (1,3):
        from contextlib import ExitStack
        with ExitStack() as children:
            client='bench-'+str(workers)
            for i in range(workers):children.enter_context(process(['java','-jar',str(jar),'worker'],env,tmp/f'benchworker-{workers}-{i}.log'))
            prefix=str(tmp/f'locust-{workers}')
            e2={**env,'BENCH_CLIENT':client,'BENCH_RECEIPT':prefix+'-final.json','NO_PROXY':'127.0.0.1,localhost','no_proxy':'127.0.0.1,localhost'}
            with open(tmp/'load.log','ab') as log:
                subprocess.run([sys.executable,'-m','locust','-f',str(ROOT/'tests/locustfile.py'),'--headless','--users','3','--spawn-rate','3','--run-time','6s','--host',base,'--csv',prefix,'--only-summary','--stop-timeout','4'],check=True,env=e2,stdout=log,stderr=subprocess.STDOUT,timeout=40)
            row=json.loads(Path(prefix+'-final.json').read_text());count=row['samples'];assert count>8 and row['failures']==0
            admitted=scalar(env,'select count(*) from jobs where client_id=%s',client)
            print('Load sample:',workers,'workers,',count,'HTTP acknowledgments,',admitted,'database admissions',flush=True)
            assert count<=admitted<=count+3,(count,admitted)
            try:
                wait(lambda:scalar(env,'select count(*) from effects e join jobs j on j.id=e.job_id where j.client_id=%s',client)==admitted,timeout=60)
            except AssertionError:
                print('Failed drain:',scalar(env,'select jsonb_object_agg(state,n) from (select state,count(*) n from jobs where client_id=%s group by state) s',client),flush=True)
                for log in tmp.glob(f'benchworker-{workers}-*.log'):
                    print(log.read_text().splitlines()[-4:])
                raise
            latency=scalar(env,"select json_build_array(percentile_cont(.5) within group (order by ms),percentile_cont(.95) within group (order by ms)) from (select extract(epoch from e.recorded_at-j.created_at)*1000 ms from jobs j join effects e on e.job_id=j.id where j.client_id=%s) q",client)
            results.append({'workers':workers,'http_acknowledged':count,'unique_jobs':admitted,'effects':admitted,'failures':0,'enqueue_http_ms_p50':row['p50'],'enqueue_http_ms_p95':row['p95'],'enqueue_rps':round(row['rps'],2),'effect_latency_ms_p50':round(latency[0],2),'effect_latency_ms_p95':round(latency[1],2)})
    receipt={'load_tool':'Locust','platform':platform.machine(),'python':platform.python_version(),'clients':3,'target_pacing_seconds':.22,'seconds_per_trial':6,'work_ms':20,'clock':'database created_at to recipient recorded_at','trials':results}
    (out/'benchmarks.json').write_text(json.dumps(receipt,indent=2,default=str))
    print('PASS two real Locust trials',results,flush=True)
