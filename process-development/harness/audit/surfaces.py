"""Inventory relevant installed integration files without copying credentials, prompts, or log contents."""
from pathlib import Path
import argparse,json,hashlib,csv,sqlite3,subprocess,collections,os
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument("--home",type=Path,required=True)
parser.add_argument("--main-checkout",type=Path,required=True)
parser.add_argument("--output",type=Path,required=True)
args=parser.parse_args()
h=args.home.resolve(strict=True);r=h/'projects/multipli';d=h/'projects/herdr-director';i=h/'.config/herdr-app'
out=args.output.resolve(strict=True)
if any(out.is_relative_to(root) for root in (r,d,i,args.main_checkout.resolve())):
 parser.error("audit output must be outside the observed repositories and installation")
def write(p,cols,rows):
 with (out/p).open('w') as f:
  w=csv.writer(f,delimiter='\t');w.writerow(cols);w.writerows(rows)
def files(root):
 if root.is_file():yield root
 elif root.is_dir():
  for p in root.rglob('*'):
   if p.is_file() and not any(s in p.parts for s in ['__pycache__','.git','node_modules']):yield p
roots=[('theme source',d/x) for x in ('director/bin','director/agent-instructions.md','mods/director','layouts','themes','tests','README.md')]
roots += [('installed theme',i/x) for x in ('director/bin','director/agent-instructions.md','mods/director','layouts/director.json','themes/director.json','AGENTS.md','director/automations.json')]
roots += [('live project handoffs',r/'.plans/director'),('local project overrides',r/'.claude/settings.local.json')]
roots += [('machine integration',h/x) for x in ('.claude/hooks','.claude/skills','.claude/CLAUDE.md','.claude/settings.json','.codex/AGENTS.md','.codex/config.toml','.codex/rules','.codex/skills','.agents/skills','.copilot/copilot-instructions.md','.copilot/mcp-config.json','.config/director','Library/LaunchAgents/dev.herdr.director.automations.plist')]
rows=[]
for label,root in roots:
 for p in files(root):
  rows.append((label,str(p.relative_to(h)),p.stat().st_size, hashlib.sha256(p.read_bytes()).hexdigest()))
write('machine-surfaces.tsv',['surface','path from home','bytes','sha256'],rows)
hooks=[]
for label,p in [('checkout',r/'.claude/settings.json'),('main',args.main_checkout/'.claude/settings.json'),('local overrides',r/'.claude/settings.local.json'),('personal',h/'.claude/settings.json')]:
 if not p.exists():continue
 for event,groups in json.loads(p.read_text()).get('hooks',{}).items():
  for group in groups:
   for hook in group.get('hooks',[]):hooks.append((label,event,group.get('matcher','*'),hook.get('type'),hook.get('command','')))
write('hook-routing.tsv',['configuration','event','matcher','type','target'],hooks)
database=h/'.pane/sessions.db'
timers=[]
if database.exists():
 con=sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)
 try:
  timers=con.execute("""select name,cron,enabled,agent,(select datetime(max(slot_at_ms)/1000,'unixepoch') from loop_runs where loop_id=l.id),(select status from loop_runs where loop_id=l.id order by slot_at_ms desc limit 1) from loops l""").fetchall()
 finally:con.close()
write('legacy-timers.tsv',['name','cron','enabled','harness','last slot UTC','last outcome'],timers)
for k in ['director/bin','mods/director','layouts','themes']:
 prod=i/k;dev=d/k
 rr=[]
 for p in files(dev):
  q=prod/p.relative_to(dev)
  if not q.is_file() or p.read_bytes()!=q.read_bytes():rr.append(str(p.relative_to(dev)))
 print(k,'source paths differing or absent in installation:',len(rr))
a=json.loads((out/'2719-tree.json').read_text())['subIssues']
assert a['totalCount']==len(a['nodes'])
rows=[]
for n in a['nodes']:
 children=n['subIssues']
 assert children['totalCount']==len(children['nodes']) and not any(t['subIssues']['totalCount'] for t in children['nodes'])
 rows.append((n['number'],n['title'],n['state'],','.join(str(t['number']) for t in children['nodes'])))
write('2719-coverage.tsv',['requirement','title','state','child issues'],rows)
p=[x['data']['organization']['projectV2']['items'] for x in json.loads((out/'mvp1-board.json').read_text())]
items=[n for x in p for n in x['nodes']]
assert len(items)==p[0]['totalCount'] and not p[-1]['pageInfo']['hasNextPage']
print('MVP1 statuses',collections.Counter((n.get('status') or {}).get('name') for n in items))
print(len(rows),'requirements;',len(hooks),'hook routes.')
