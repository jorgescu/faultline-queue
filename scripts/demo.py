"""Submit one controlled failure and its duplicate, then read the live result from localhost."""
import json,sys,time,urllib.request,uuid
BASE='http://127.0.0.1:8080'
fault=sys.argv[1] if len(sys.argv)>1 else 'crash_after_commit_before_ack'
headers={'X-Client-Id':'cli-demo','Idempotency-Key':uuid.uuid4().hex,'Content-Type':'application/json'}
opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
def request(path,data=None):
    with opener.open(urllib.request.Request(BASE+path,data=data,headers=headers),timeout=10) as r:return r.status,json.load(r)
data=json.dumps({'message':'Build notification','fault':fault}).encode()
first,job=request('/v1/jobs',data)
second,repeat=request('/v1/jobs',data)
assert first==201 and second==200 and job['id']==repeat['id']
for _ in range(90):
    _,job=request('/v1/jobs/'+job['id'])
    if job['state']=='DEAD_LETTER' or job['state']=='SUCCEEDED' and job['effects']==1:break
    time.sleep(.25)
else:raise SystemExit('Timed out waiting for final state')
print(json.dumps({k:job[k] for k in ('id','state','token','outbox','effects','events')},indent=2))
