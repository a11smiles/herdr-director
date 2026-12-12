"""Inventory relevant installed integration files without copying credentials, prompts, or log contents."""
from pathlib import Path
import json,hashlib,csv,sqlite3,subprocess,collections,os
h=Path.home();r=h/'projects/multipli';d=h/'projects/herdr-director';i=h/'.config/herdr-app'
out=Path(__file__).parent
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
for label,p in [('checkout',r/'.claude/settings.json'),('main',Path('/private/tmp/multipli-herdr-only/.claude/settings.json')),('local overrides',r/'.claude/settings.local.json'),('personal',h/'.claude/settings.json')]:
 for event,groups in json.loads(p.read_text()).get('hooks',{}).items():
  for group in groups:
   for hook in group.get('hooks',[]):hooks.append((label,event,group.get('matcher','*'),hook.get('type'),hook.get('command','')))
write('hook-routing.tsv',['configuration','event','matcher','type','target'],hooks)
con=sqlite3.connect(f'file:{h}/.pane/sessions.db?mode=ro',uri=True)
write('legacy-timers.tsv',['name','cron','enabled','harness','last slot UTC','last outcome'],con.execute("""select name,cron,enabled,agent,(select datetime(max(slot_at_ms)/1000,'unixepoch') from loop_runs where loop_id=l.id),(select status from loop_runs where loop_id=l.id order by slot_at_ms desc limit 1) from loops l"""))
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
