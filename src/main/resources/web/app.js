'use strict';
const by=id=>document.getElementById(id);
const cases={
 none:['Clean run','The worker commits an intent and the recipient records its synthetic effect.'],
 crash_before_commit:['Crash before commit','The first worker dies while the outbox transaction is open. PostgreSQL rolls it back.'],
 crash_after_commit_before_ack:['Crash after commit','The worker dies after writing the intent. The next attempt discovers the existing intent.'],
 timeout:['Lease timeout','The first attempt stops renewing. A later token can claim the job.'],
 duplicate_delivery:['Duplicate delivery','The recipient is called twice with the same job ID. Its unique key guards the effect.'],
 db_disconnect:['Database disconnect','The worker loses its own database session with an open intent transaction.'],
 poison_job:['Poison job','Every attempt rejects the payload until the retry budget expires. An operator can repair and requeue it.']
};
const replay=Array.isArray(window.FAULTLINE_REPLAY);
const phases=new Set(['QUEUED','LEASED','RUNNING','RETRY_WAIT','DEAD_LETTER','SUCCEEDED','CANCELLED','REQUEUED']);
let replayPlayer=null;
let active=null,lastRequest=null,snapshot=null,epoch=0;
function text(id,s){by(id).textContent=s;}
function el(tag,content,cls){const node=document.createElement(tag);node.textContent=content;if(cls)node.className=cls;return node;}
async function api(path,options={}){
 const response=await fetch(path,{...options,headers:{'X-Client-Id':'workbench',...options.headers}});
 const data=await response.json();if(!response.ok)throw Error(data.error||'Request failed');return {data,status:response.status};
}
function feedback(s){text('feedback',s);}
function show(job,cut){
 snapshot=job;
 const partial=cut!==undefined, events=job.events.slice(0,cut), states=events.filter(e=>phases.has(e.kind));
 const state=partial?(states.at(-1)?.kind||'QUEUED'):job.state;
 const token=partial?(events.at(-1)?.token||0):job.token;
 const attempt=partial?events.slice(events.findLastIndex(e=>e.kind==='REQUEUED')+1).filter(e=>e.kind==='LEASED').length:job.attempt;
 text('jobTitle',cases[job.fault]?.[0]||'Job details');text('identity',job.id+' · '+job.message);
 text('state',state);by('state').className='badge'+(state==='DEAD_LETTER'?' bad':'');
 text('attempt',attempt+' / '+job.max_attempts);text('token',token);
 text('outbox',partial?Number(events.some(e=>e.kind==='OUTBOX_COMMITTED')):job.outbox);
 text('effects',partial?Number(events.some(e=>e.kind==='EFFECT_RECORDED')):job.effects);
 by('path').replaceChildren(...states.map((e,i)=>el('span',e.kind,'node'+(i===states.length-1?' current':''))));
 text('explain',events.at(-1)?.detail||'No committed events yet.');text('count',events.length+' events');
 if(replay){
  const reader={length:events.length,at(i){const e=events[i];return {id:String(e.seq),cells:[String(e.seq),e.kind,String(e.token),e.detail]};}};
  LabsUI.EventList(by('events'),reader,{start:0,end:events.length,selected:events.length-1},index=>replayPlayer.dispatch({type:'seek',index}));
 }else{
 by('events').replaceChildren(...events.map(e=>{const row=el('tr','');for(const v of [e.seq,e.kind,e.token,e.detail])row.append(el('td',v));return row;}));
 }
 by('cancel').disabled=!['QUEUED','RETRY_WAIT'].includes(state)||job.outbox>0;by('repair').disabled=state!=='DEAD_LETTER';
}
function replayCase(){
 const job=window.FAULTLINE_REPLAY.find(j=>j.fault===by('scenario').value);if(!job)return;
 snapshot=job;
 replayPlayer.dispatch({type:'load',length:job.events.length,index:job.events.length-1});
 // Equal-length cases can have the same cursor. Refresh their independent job data too.
 show(job,replayPlayer.getSnapshot().index+1); replayControls.update();
}
let replayControls;
function hint(){text('scenarioHint',cases[by('scenario').value][1]);if(replay)replayCase();}
async function refresh(){
 const ticket=epoch;
 try{
  const {data:list}=await api('/v1/jobs');if(ticket!==epoch)return;
  text('health','Connected · PostgreSQL');
  by('recent').replaceChildren(...list.slice(0,5).map(j=>{const b=el('button',j.state+' · '+j.id.slice(0,8));b.onclick=()=>{active=j.id;epoch++;refresh();};return b;}));
  if(!active&&list.length)active=list[0].id;
  if(active){const id=active;const {data}=await api('/v1/jobs/'+id);if(ticket===epoch&&active===id)show(data);}
 }catch(e){if(ticket===epoch)text('health','Disconnected · retrying');}
}
async function submit(req){
 try{const r=await api('/v1/jobs',{method:'POST',headers:{'Content-Type':'application/json','Idempotency-Key':req.key},body:JSON.stringify(req.body)});
  epoch++;active=r.data.id;lastRequest=req;by('repeat').disabled=false;feedback(r.status===201?'Created '+active:'Same request returned '+active);show(r.data);await refresh();
 }catch(e){feedback(e.message);}
}
for(const [value,[name]] of Object.entries(cases)){if(!replay||window.FAULTLINE_REPLAY.some(j=>j.fault===value)){const o=el('option',name);o.value=value;by('scenario').append(o);}}
by('scenario').value='crash_after_commit_before_ack';by('scenario').onchange=hint;
if(replay){
 text('mode','Recorded trace replay');text('controlTitle','Choose a recording');text('health','Offline · recorded PostgreSQL traces');
 text('subtitle','Replay committed events captured during the verified PostgreSQL integration run.');
 for(const id of ['liveFields','actions','recentBox'])by(id).hidden=true;
 by('replayCtl').hidden=false;
 replayPlayer=LabsUI.createPlayback();
 replayControls=LabsUI.TracePlayer(by('replayCtl'),replayPlayer,{describe(i){
   const event=snapshot?.events[i];return event?'Seq. '+event.seq+' · '+event.kind:'No events';
 }},{base:1,label:'Replay events',ids:{prev:'prev',next:'next',range:'step'}});
 replayPlayer.subscribe(()=>{if(snapshot)show(snapshot,replayPlayer.getSnapshot().index+1);});
}else{
 by('key').value='demo-'+crypto.randomUUID().slice(0,8);
 by('form').onsubmit=e=>{e.preventDefault();submit({key:by('key').value,body:{message:by('message').value,fault:by('scenario').value}});};
 by('scenario').addEventListener('change',()=>{by('key').value='demo-'+crypto.randomUUID().slice(0,8);});
 by('repeat').onclick=()=>{if(lastRequest)submit(lastRequest);};
 for(const [button,op] of [['cancel','cancel'],['repair','requeue']])by(button).onclick=async()=>{
  try{const {data}=await api('/v1/jobs/'+active+'/'+op,{method:'POST',headers:op==='requeue'?{Authorization:'Bearer '+by('admin').value}:{}});show(data);feedback('Committed '+data.state);await refresh();}catch(e){feedback(e.message);}
 };
 refresh();setInterval(refresh,1200);
}
hint();
