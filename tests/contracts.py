"""Generate and validate the exchange contract beside the classpath dashboard."""
import json
from pathlib import Path
web=Path(__file__).resolve().parents[1]/'src/main/resources/web/openapi.json'
state=['QUEUED','LEASED','RUNNING','SUCCEEDED','RETRY_WAIT','DEAD_LETTER','CANCELLED']
fault=['none','crash_before_commit','crash_after_commit_before_ack','timeout','duplicate_delivery','db_disconnect','poison_job']
def obj(props,required=None,**extra): return dict(type='object',properties=props,required=list(props) if required is None else required,**extra)
def string(**kw): return dict(type='string',**kw)
def integer(lo=0,**kw): return dict(type='integer',minimum=lo,**kw)
def ref(name):return {'$ref':'#/components/schemas/'+name}
uuid=string(format='uuid')
dt=string(format='date-time')
event=obj({'seq':integer(1),'job_id':uuid,'token':integer(),'kind':string(),'detail':string(),'at':dt})
summary={'id':uuid,'state':string(enum=state),'token':integer(),'created_at':dt,'fault':string(enum=fault),'message':string()}
job=obj({**summary,'correlation_id':uuid,'attempt':integer(),'max_attempts':integer(1,maximum=6),'lease_until':{'anyOf':[dt,{'type':'null'}]},'available_at':dt,'outbox':integer(0,maximum=1),'effects':integer(0,maximum=1),'events':{'type':'array','items':event}})
submission=obj({'message':string(minLength=1,maxLength=160),'fault':string(enum=fault,default='none'),'max_attempts':integer(1,maximum=6,default=3),'work_ms':integer(0,maximum=5000,default=0)},['message'],additionalProperties=False)
def param(name,where,schema,required=True):return {'name':name,'in':where,'required':required,'schema':schema}
client=param('X-Client-Id','header',string(pattern='^[A-Za-z0-9._:-]{1,48}$'))
key=param('Idempotency-Key','header',string(pattern='^[A-Za-z0-9._:-]{1,96}$'))
ident=param('id','path',uuid)
def op(oid,params,success,errors,**extra):
 rsp={str(code):{'description':label,'content':{typ:{'schema':schema}}} for code,label,typ,schema in success}
 for code in errors:rsp[str(code)]={'description':'Request rejected or service unavailable','content':{'application/json':{'schema':ref('Error')}}}
 return {'operationId':oid,'parameters':params,'responses':rsp,**extra}
def ok(shape,status=200):return(status,'Success','application/json',shape)
paths={
 '/healthz':{'get':op('health',[],[ok(obj({'status':{'const':'ready'},'database':{'const':'postgresql'}}))],[503])},
 '/metrics':{'get':op('metrics',[],[(200,'Prometheus exposition','text/plain',string())],[503])},
 '/v1/jobs':{'post':op('enqueue',[client,key,param('X-Correlation-Id','header',uuid,False)],[ok(ref('Job'),201),ok(ref('Job'))],[400,403,409,413,415,422,503],requestBody={'required':True,'content':{'application/json':{'schema':ref('Submission')}}}),'get':op('recent',[client],[ok({'type':'array','items':ref('Summary')})],[400,403,503])},
 '/v1/jobs/{id}':{'get':op('getJob',[ident,client],[ok(ref('Job'))],[400,403,404,503])},
 '/v1/jobs/{id}/cancel':{'post':op('cancel',[ident,client],[ok(ref('Job'))],[400,403,404,409,503])},
 '/v1/jobs/{id}/requeue':{'post':op('repairAndRequeue',[ident,client],[ok(ref('Job'))],[400,403,404,409,503],security=[{'operator':[]}])}}
spec={'openapi':'3.1.0','info':{'title':'Faultline queue lab','version':'1.0.0','description':'Loopback development lab with a synthetic recipient.'},'paths':paths,'components':{'securitySchemes':{'operator':{'type':'http','scheme':'bearer'}},'schemas':{'Submission':submission,'Job':job,'Summary':obj(summary),'Error':obj({'error':string()})}}}
if __name__=='__main__':web.write_text(json.dumps(spec,indent=2)+'\n')
