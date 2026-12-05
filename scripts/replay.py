"""Produce a standalone, explicitly labeled replay from actual committed integration traces."""
from pathlib import Path
import json,sys
def build(traces,output):
    web=Path(__file__).resolve().parents[1]/'src/main/resources/web'
    jobs=json.loads(Path(traces).read_bytes())
    if not jobs or any(not j.get('events') for j in jobs):raise ValueError('Recorded job events required')
    snapshot=json.dumps(jobs,ensure_ascii=True,separators=(',',':')).replace('<','\\u003c')
    html=(web/'index.html').read_text().replace('<link rel="stylesheet" href="/app.css">','<style>'+(web/'app.css').read_text()+'</style>')
    tag='<script defer src="/app.js"></script>'
    html=html.replace(tag,'').replace('</body>','<script>window.FAULTLINE_REPLAY='+snapshot+';</script><script>'+(web/'app.js').read_text()+'</script></body>')
    vendor=web/'vendor/labs-ui'
    html=html.replace('</head>','<style>'+(vendor/'styles.css').read_text()+'</style></head>')
    html=html.replace('<script>window.FAULTLINE_REPLAY=', '<script>'+(vendor/'browser.js').read_text()+'</script><script>window.FAULTLINE_REPLAY=')
    # Derive the no-script table directly from the supplied recording.
    import html as markup
    rows=''.join('<tr><th>'+markup.escape(j['fault'])+'</th><td>'+str(j['attempt'])+'</td><td>'+str(j['effects'])+'</td></tr>' for j in jobs)
    fallback='<noscript><style>body>header,body>main{display:none}</style><section><h1>Faultline recorded runs</h1><table><caption>Final PostgreSQL checks</caption><thead><tr><th>Recording</th><th>Attempts</th><th>Effects</th></tr></thead><tbody>'+rows+'</tbody></table><p>Enable JavaScript for replay controls.</p></section></noscript>'
    html=html.replace('<body>','<body>'+fallback)
    Path(output).write_text(html)
if __name__=='__main__':build(sys.argv[1],sys.argv[2])
