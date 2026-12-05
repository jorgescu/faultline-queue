"""One unique synthetic job per request. Queue latency is calculated separately from PostgreSQL."""
import os,uuid
from locust import HttpUser,task,constant_pacing
class Producer(HttpUser):
    wait_time=constant_pacing(.22)
    @task
    def enqueue(self):
        self.client.post('/v1/jobs',name='enqueue',headers={'X-Client-Id':os.environ['BENCH_CLIENT'],'Idempotency-Key':uuid.uuid4().hex},
                         json={'message':'Synthetic benchmark event','work_ms':20})

# The periodic CSV can lag the last interval. Persist the final runner counters.
from locust import events
import json
from pathlib import Path
@events.quitting.add_listener
def final_stats(environment, **kwargs):
    entry=environment.stats.get('enqueue','POST')
    Path(os.environ['BENCH_RECEIPT']).write_text(json.dumps({
        'samples':entry.num_requests,'failures':entry.num_failures,
        'p50':entry.get_response_time_percentile(.50),'p95':entry.get_response_time_percentile(.95),
        'rps':entry.total_rps
    }))
