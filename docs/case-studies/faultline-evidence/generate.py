"""Generate anonymized evidence and an editable SVG from two executed Faultline checks."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import subprocess
from xml.etree import ElementTree as ET

SHA = 'f381f565984938e172ab0eb4465f6e6411bf1632'
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--repo', required=True,type=Path)
parser.add_argument('--raw', required=True,type=Path, help='Native --out directory plus matched.json')
parser.add_argument('--out', required=True,type=Path)
args=parser.parse_args()
args.out.mkdir(parents=True,exist_ok=True)
assert subprocess.check_output(['git','-C',str(args.repo),'rev-parse','HEAD'],text=True).strip()==SHA
read=lambda name:json.loads((args.raw/name).read_text())
native=read('integration.json')
traces=read('traces.json')
matched=read('matched.json')
checks={r['check']:r for r in native['checks']}
assert len(checks)==19
rows={}
for job in traces:
    fault=job['fault']
    rows[fault]={'first_worker_exit':native['exitcodes'][fault], **{k:job[k] for k in ('state','attempt','outbox','effects','token')},
                 'events':[{k:e[k] for k in ('seq','kind','token')} for e in job['events']]}
crash=rows['crash_after_commit_before_ack']
control=rows['none']
before=rows['crash_before_commit']
def position(row,kind):
    return next(e['seq'] for e in row['events'] if e['kind']==kind)
assert (crash['attempt'],crash['outbox'],crash['effects'],crash['first_worker_exit'])==(2,1,1,-9)
assert (control['attempt'],control['outbox'],control['effects'],control['first_worker_exit'])==(1,1,1,0)
assert position(crash,'OUTBOX_COMMITTED') < position(crash,'CRASH_WINDOW') < position(crash,'OUTBOX_REUSED') < position(crash,'SUCCEEDED')
assert position(control,'SUCCEEDED') < position(control,'EFFECT_RECORDED')
assert position(crash,'EFFECT_RECORDED') < position(crash,'OUTBOX_REUSED')
assert position(before,'CRASH_WINDOW') < position(before,'OUTBOX_COMMITTED')
for role,pair in matched.items():
    expected=(1,0,'SUCCEEDED') if role=='control' else (2,-9,'RUNNING')
    assert (pair['final']['attempt'],pair['worker_exit'],pair['after_first_worker']['state'])==expected
    assert (pair['work_ms'],pair['max_attempts'],pair['after_first_worker']['effects'],pair['final']['effects'])==(0,3,0,1)
digest=lambda path:hashlib.sha256(path.read_bytes()).hexdigest()
model=next((x.split(':',1)[1].strip() for x in Path('/proc/cpuinfo').read_text().splitlines() if x.startswith('model name')),'unavailable') if Path('/proc/cpuinfo').exists() else 'unavailable'
result={'source_sha':SHA,'time_utc':native['time_utc'],'evidence_level':'native JVM and disposable PostgreSQL integration, synthetic effects',
        'runtime':{'java':native['java'],'postgresql':native['postgres'],'os':platform.freedesktop_os_release().get('PRETTY_NAME'),
                   'kernel':platform.release(),'architecture':platform.machine(),'reported_cpu':model,'python':platform.python_version()},
        'jar_sha256':digest(args.repo/'target/faultline-queue-1.0.0.jar'),
        'input_sha256':{k:digest(args.raw/k) for k in ('integration.json','traces.json','matched.json')},
        'native_check_names':list(checks), 'native_scenarios':rows,'matched_pairs':matched}
(args.out/'run.json').write_text(json.dumps(result,indent=2)+'\n')

# Sequence numbers come from the captured job's journal. Screen spacing carries no duration.
stages=[('OUTBOX_COMMITTED','Intent committed'),('CRASH_WINDOW','First worker exits'),
        ('LEASE_EXPIRED','Lease expires'),('EFFECT_RECORDED','Recipient records effect'),
        ('OUTBOX_REUSED','Retry finds intent'),('SUCCEEDED','Retry acknowledges')]
selected=[next(e for e in crash['events'] if e['kind']==kind) for kind,_ in stages]
assert [e['seq'] for e in selected]==sorted(e['seq'] for e in selected)
svg=ET.Element('svg',{'xmlns':'http://www.w3.org/2000/svg','viewBox':'0 0 430 322','role':'img','aria-labelledby':'title desc'})
ET.SubElement(svg,'title',id='title').text='Recovery after the outbox commit'
ET.SubElement(svg,'desc',id='desc').text='Six selected entries from one recorded job. '+'. '.join(f"Entry {e['seq']}: {label} (token {e['token']})" for e,(_,label) in zip(selected,stages))+'. Rows follow journal order, not elapsed time.'
ET.SubElement(svg,'rect',{'x':'0','y':'0','width':'430','height':'322','rx':'9','fill':'#25332b'})
def text(x,y,value,size=14,fill='#f7f5eb',mono=False):
    el=ET.SubElement(svg,'text',{'x':str(x),'y':str(y),'font-size':str(size),'font-family':'monospace' if mono else 'system-ui,sans-serif','fill':fill})
    el.text=value
text(18,31,'CRASH AFTER COMMIT',15,'#e1edaa',True)
text(19,58,'Journal',13);text(92,58,'Observation',13);text(363,58,'Token',13)
for i,(e,(_,label)) in enumerate(zip(selected,stages)):
    y=87+i*36
    ET.SubElement(svg,'line',{'x1':'18','y1':str(y-18),'x2':'410','y2':str(y-18),'stroke':'#536458','stroke-width':'1'})
    text(18,y,f"#{e['seq']}",14,'#e1edaa',True);text(92,y,label,15);text(378,y,str(e['token']),15,'#ffd7af',True)
text(18,304,'Selected events in journal order',13,'#d7dfd7')
ET.indent(svg)
(args.out/'faultline.svg').write_bytes(ET.tostring(svg,encoding='utf-8',xml_declaration=True))
