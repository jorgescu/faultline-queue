"""Package precisely the configured build output for private Actions retention."""
from pathlib import Path
import hashlib,json,os,re,shutil,subprocess,sys,tarfile,urllib.request
root=Path(__file__).resolve().parents[1]
config=json.loads((root/'ci/project.json').read_text())
sha=subprocess.check_output(['git','rev-parse','HEAD'],cwd=root,text=True).strip()
if '--approval' in sys.argv:
    if not re.fullmatch(r'v\d+\.\d+\.\d+',os.environ.get('RELEASE_TAG','')) or os.environ.get('GITHUB_SHA')!=sha:
        raise SystemExit('A matching version tag and checked-out revision are required.')
    tag_target=subprocess.check_output(['git','rev-parse','--verify','refs/tags/'+os.environ['RELEASE_TAG']+'^{commit}'],cwd=root,text=True).strip()
    if tag_target!=sha:
        raise SystemExit('Tag target differs from the checked-out revision.')
    path='/repos/'+os.environ['GITHUB_REPOSITORY']+'/actions/runs/'+os.environ['GITHUB_RUN_ID']+'/approvals'
    req=urllib.request.Request(os.environ['GITHUB_API_URL']+path,headers={'Authorization':'Bearer '+os.environ['GH_TOKEN'],'Accept':'application/vnd.github+json'})
    with urllib.request.urlopen(req,timeout=25) as response:
        reviews=json.load(response)
    if not any(r['state'].lower()=='approved' and any(e['name']=='release-review' for e in r['environments']) for r in reviews):
        raise SystemExit('No recorded approval for the release-review environment on this run.')
dest=root/'release-bundle';dest.mkdir(parents=True,exist_ok=False)
files=[]
for pattern in config['artifacts']:
    matches=sorted(root.glob(pattern))
    if not matches:raise SystemExit('Missing build output: '+pattern)
    for p in matches:
        if p.is_symlink():raise SystemExit('Symlink excluded from artifact.')
        files.extend(sorted(p.rglob('*')) if p.is_dir() else [p])
with tarfile.open(dest/'build.tar.gz','w:gz') as archive:
    for p in sorted(set(files)):
        if p.is_symlink() or not p.resolve().is_relative_to(root):raise SystemExit('Unsafe output path.')
        if p.is_file():archive.add(p,arcname=str(p.relative_to(root)),recursive=False)
for f in ['sbom.cdx.json','advisories.json','secrets.json']:
    shutil.copyfile(root/'.ci-output'/f,dest/f)
(dest/'provenance.json').write_text(json.dumps({'project':config['project'],'commit':sha,'approved_tag':os.environ.get('RELEASE_TAG'),'workflow_run':os.environ.get('GITHUB_RUN_ID'),'build_paths':config['artifacts']},indent=2)+'\n')
(dest/'SHA256SUMS').write_text(''.join(hashlib.sha256(p.read_bytes()).hexdigest()+'  '+p.name+'\n' for p in sorted(dest.iterdir())))
