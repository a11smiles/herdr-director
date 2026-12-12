"""Read-only process inventory. Run from the audit directory. Source files are never executed."""
import argparse, ast, collections, csv, hashlib, json, os, pathlib, re, subprocess
from pathlib import Path
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument("--repo",type=Path,required=True)
parser.add_argument("--output",type=Path,required=True)
args=parser.parse_args()
R=args.repo.resolve(strict=True)
OUT=args.output.resolve(strict=True)
if OUT.is_relative_to(R):
 parser.error("audit output must be outside the observed repository")
os.environ["GIT_OPTIONAL_LOCKS"]="0"
def git(*args):return subprocess.check_output(['git','-C',str(R),*args])
def table(name,header,rows):
 with (OUT/name).open('w') as f:
  w=csv.writer(f,delimiter='\t');w.writerow(header);w.writerows(rows)
def domain(p):
 if p.startswith(('.process/plans/','.process/evidence/','.process-records/','.coaching/evidence/','.process/project/verification/')):return 'evidence'
 if '/tests/' in p or '/fixtures/' in p:return 'verification'
 if '/skills/' in p:return 'skills'
 if 'hook' in p:return 'hooks'
 if '/agents/' in p or '/roles/' in p:return 'roles'
 if 'metadata' in p:return 'pr metadata'
 if '/adapters/' in p:return 'adapters'
 if '/scripts/' in p:return 'commands'
 if p.startswith('.process/project'):return 'project contract'
 if p.startswith(('.github/workflows/','.claude/scheduled')):return 'automation'
 return 'policy and integration'
def scope(p):
 return p.startswith(('.process/','.process-records/','.claude/','.github/','.githooks/','.coaching/','wiki/','context/','tools/')) or p in ('AGENTS.md','CLAUDE.md','package.json') or Path(p).name in ('AGENTS.md','CLAUDE.md','SKILL.md','package.json') or '/tools/' in p or '/scripts/' in p
def index(s):
 if not s:return ''
 headings=re.findall(r'(?m)^#{1,5} (.+)$',s)
 if headings:return ' | '.join(headings)
 funcs=re.findall(r'(?m)^(?:async )?(?:def|class|function) ([\w-]+)',s)
 if funcs:return ', '.join(funcs)
 return next((l.strip()[:180] for l in s.splitlines() if l.strip() and not l.startswith('#!')),'')
def tree(ref):
 raw=git('ls-tree','-rz',ref).decode()
 return {p:meta.split()[-1] for line in raw.split('\0') if line for meta,p in [line.split('\t',1)]}
trees=tree('origin/main'); base=tree('HEAD'); objs={}
def blob(sha):
 if sha not in objs:objs[sha]=git('cat-file','blob',sha)
 return objs[sha]
rows=[]; headings=[]; deps=[]; selected={p for p in {*trees,*base} if scope(p)}
for p in sorted(selected):
 a,b=base.get(p),trees.get(p)
 for src,sha in [('origin/main',b),('checkout HEAD',a if a!=b else None)]:
  if not sha:continue
  data=blob(sha);s=data.decode('utf8','replace') if b'\0' not in data else ''
  group=domain(p)
  rows.append((src,p,sha,group,len(data),index(s)[:4000] if group!='evidence' else 'preserve historical evidence'))
  if group=='evidence':continue
  for n,line in enumerate(s.splitlines(),1):
   if p.endswith('.md') and re.match(r'^(?:#{1,5} |\d+\. |\| [^ -])',line):
    headings.append((p,n,line.strip()[:1500]))
  for t in set(re.findall(r'(?:\.process|\.claude|\.github|\.githooks)/[\w./-]+',s)):
   if t.rstrip('.,/') in trees:deps.append((p,t.rstrip('.,/')))
table('source-inventory.tsv',['revision','path','git blob','family','bytes','sections or symbols'],rows)
table('rule-index.tsv',['path','line','heading, numbered rule or table row'],headings)
table('calls-and-references.tsv',['caller','literal repository target'],sorted(set(deps)))
# Include committed branch variants and working changes. Shared blobs are indexed once.
wr=[]; variants=set(); failures=[]
for block in git('worktree','list','--porcelain').decode().strip().split('\n\n'):
 rec=dict(x.partition(' ')[::2] for x in block.splitlines()); wd=Path(rec['worktree']);head=rec.get('HEAD')
 if not head:continue
 if not wd.is_dir(): failures.append((str(wd),'checkout absent'));continue
 changes=subprocess.run(['git','-C',str(wd),'status','--porcelain=v1','-z','--untracked-files=normal','--','.process','.claude','.github','.githooks','.coaching','AGENTS.md','CLAUDE.md'],capture_output=True)
 diff=git('diff','--name-only','origin/main',head,'--','.process','.claude','.github','.coaching','.githooks','AGENTS.md','CLAUDE.md').decode().splitlines()
 wr.append((str(wd),head,rec.get('branch',''),len(diff),changes.stdout.decode(errors='replace').replace('\0',' | '),changes.returncode))
 if diff:
  bt=tree(head)
  for p in diff:
   sha=bt.get(p)
   if sha and domain(p)!='evidence' and sha!=trees.get(p):variants.add((p,sha))
table('worktrees.tsv',['worktree','head','branch','changed tracked paths vs main','working changes','status exit'],wr)
table('branch-variants.tsv',['path','blob','sections or symbols'],((p,h,index(blob(h).decode(errors='replace'))[:1000]) for p,h in sorted(variants)))
table('unavailable-worktrees.tsv',['path','reason'],failures)
print(len(rows),'source rows;',len(wr),'present worktrees;',len(failures),'absent;',len(variants),'distinct branch file variants')
