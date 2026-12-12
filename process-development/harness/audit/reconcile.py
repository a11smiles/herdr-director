from pathlib import Path
import argparse,csv,json,re,subprocess,hashlib
parser=argparse.ArgumentParser(description="Reconcile repository state with the captured requirement tree.")
parser.add_argument("--repo",type=Path,required=True)
parser.add_argument("--output",type=Path,required=True)
args=parser.parse_args()
repo=args.repo.resolve(strict=True)
out=args.output.resolve(strict=True)
if out.is_relative_to(repo):
 parser.error("audit output must be outside the observed repository")
def rows(name):
 with (out/name).open() as source:
  return list(csv.DictReader(source,delimiter='\t'))
def save(name,head,entries):
 with (out/name).open('w') as f:
  w=csv.writer(f,delimiter='\t'); w.writerow(head);w.writerows(entries)
stale=[]
for wr in rows('worktrees.tsv'):
 if wr['status exit']=='0':continue
 p=Path(wr['worktree']); files=[]
 for s in ['.process','.claude','.coaching','.github','.githooks','AGENTS.md','CLAUDE.md']:
  d=p/s
  if d.is_file():files.append(d)
  elif d.is_dir():files.extend(x for x in d.rglob('*') if x.is_file())
 stale.append((str(p),(p/'.git').is_file(),len(files),'; '.join(str(s.relative_to(p)) for s in files)))
save('unreadable-worktree-status.tsv',['registered path','gitfile present','on-disk process files','paths'],stale)
areas={
 'Backlog and iteration management':[2772,2773,2774,2775,2776,2811,2879],
 'Project ownership and recovery':[2789,2871,2873,2881,2883,2885,2887,2898],
 'Plan, conformance and governor':[2791,2793,2875,2877,2900,2996,2998,3001,3003,3006,3008,3015,3024,3027],
 'Worker governance and escalation':[2810,2815,2869,2927,2933,2982],
 'Installation and instruction discovery':[2817]}
route={n:k for k,items in areas.items() for n in items}
feature=json.loads((out/'2719-tree.json').read_text());records=[]
for req in feature['subIssues']['nodes']:
 for issue in [req,*req['subIssues']['nodes']]:
  body=issue['body'] or ''
  chunks=re.split(r'(?im)^#{1,6}\s+',body)
  sections=[c for c in chunks if re.match(r'acceptance criteria\b',c,re.I)]
  checks='\n'.join(sections).splitlines()[1:]
  crit=[s.strip() for s in checks if s.strip()]
  records.append((route[req['number']],req['number'],issue['number'],issue['state'],issue['title'],' | '.join(crit) if crit else body))
save('requirements-to-plan.tsv',['plan section','direct requirement','issue','GitHub state','title','written criteria or original description'],records)
extra=[]
for x in ['.git/multipli-hook-runtime','.git/multipli-review-permits','.git/hooks']:
 for f in sorted((repo/x).rglob('*')):
  if f.is_file():extra.append((str(f.relative_to(repo)),f.stat().st_size,hashlib.sha256(f.read_bytes()).hexdigest()))
save('common-git-state.tsv',['path','bytes','sha256'],extra)
print(len(records),'requirements and tasks;',len(stale),'failed status calls;',sum(r[2] for r in stale),'visible files across those paths')
