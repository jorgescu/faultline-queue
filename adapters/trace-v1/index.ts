export const version = '1.0.0';
interface Row { at:string; seq:number; kind:string; token:number }
interface Run { fault:string; state:string; events:Row[];check:{attempts:number;effects:number;outbox:number;first_worker_exit:number} }
const labels = {
  QUEUED:'Job entered the queue', LEASED:'Worker acquired a lease', RUNNING:'Attempt started',
  HEARTBEAT:'Worker renewed its lease', OUTBOX_COMMITTED:'One intent committed', CRASH_WINDOW:'Post-commit crash window entered',
  LEASE_EXPIRED:'Lease expired before acknowledgement', RETRY_WAIT:'Retry scheduled', EFFECT_RECORDED:'Sink recorded the effect',
  OUTBOX_REUSED:'Retry found the existing intent', SUCCEEDED:'Job acknowledged'
};
export type Kind = keyof typeof labels;
function known(value:string):value is Kind { return Object.hasOwn(labels,value); }
export function adapt(run:Run) {
  const events=run.events.map((row,index) => {
    if (!known(row.kind)) throw Error('Unknown journal kind');
    return {id:'e'+index,source_id:'faultline' as const,type:row.kind,
      clock:{domain:'database' as const,timestamp:row.at,sequence:row.seq},status:'observed' as const,
      evidence_ref:index,label:labels[row.kind]+' · token '+row.token};
  });
  const {attempts,effects,outbox,first_worker_exit} = run.check;
  return {events,summary:{attempts,effects,outbox,first_worker_exit,state:run.state}};
}
