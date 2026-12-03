"""Walk-forward: smart wallets / copycats / speed / concentration, learned only from the past."""
import sys, re, bisect, numpy as np
from collections import Counter, defaultdict
from backtest import load, features, simulate, GRID, FEATS
EARLY = 2.0
def is_runner(c):
    at=[x[4] for x in c["tr"] if x[0]<=EARLY]; after=[x[4] for x in c["tr"] if x[0]>EARLY]
    m0=at[-1] if at else 27.96; return max(after,default=0)>=max(2*m0,80)
def early_buyers(c):
    dev=c["dev"][:10]; return {x[3] for x in c["tr"] if x[2] and x[0]<=EARLY and x[3]!=dev}
def norm(s): return re.sub(r"[^a-z0-9]", "", s.lower())

seen=set(); data=[]
for p in sys.argv[1:]:
    d,_,_=load([p],exclude=seen); seen|={c["mint"] for c in d}; data+=d
data.sort(key=lambda c:c["created"])
_, bot_from, devs = load([]) if False else (None, None, None)
# recompute bots/devs over combined set (past-only inside features)
from backtest import load as _l
import json
allpaths=sys.argv[1:]
data2, bot_from, devs = _l(allpaths)
byid={c["mint"]:c for c in data2}; data=[byid[c["mint"]] for c in data if c["mint"] in byid]
# walk forward: credit a coin's early buyers when its outcome is known (45 min after launch)
events=sorted((c["created"]+45*60, i) for i,c in enumerate(data))
hits, tries = Counter(), Counter(); ei=0
sym_times=defaultdict(list)
rows=[]
for i,c in enumerate(data):
    now=c["created"]+EARLY*60
    while ei<len(events) and events[ei][0]<=now:
        j=events[ei][1]; r=is_runner(data[j])
        for w in early_buyers(data[j]):
            if not (w in bot_from and bot_from[w]<=events[ei][0]):
                tries[w]+=1; hits[w]+=r
        ei+=1
    eb=early_buyers(c)
    smart=sum(1 for w in eb if hits[w]>=1 and hits[w]/tries[w]>=0.25)
    key=norm(c["symbol"]) or norm(c["name"])
    copies=sum(1 for t in sym_times[key] if c["created"]-3600<=t<c["created"]); sym_times[key].append(c["created"])
    buys=[x for x in c["tr"] if x[2] and x[0]<=EARLY]
    firsts=sorted({x[3]:x[0] for x in buys}.values())
    byw=Counter()
    for x in buys: byw[x[3]]+=x[1]
    tot=sum(byw.values()) or 1
    rows.append(dict(smart=smart, copies=copies, speed10=(firsts[9]*60 if len(firsts)>=10 else 999),
                     top3=sum(v for _,v in byw.most_common(3))/tot, runner=is_runner(c), i=i))
R=[r for r in rows if r["runner"]]
print(f"{len(rows)} coins, {len(R)} runners (2x after min 2, 80+ SOL)")
def rate(f):
    s=[r for r in rows if f(r)]; return f"{len(s):5d} coins -> {100*sum(r['runner'] for r in s)/max(len(s),1):5.1f}% runners ({sum(r['runner'] for r in s)})"
print("  base                    ", rate(lambda r: True))
print("  smart wallet early >=1  ", rate(lambda r: r["smart"]>=1))
print("  smart wallet early >=2  ", rate(lambda r: r["smart"]>=2))
print("  copycat name (>=2 prior)", rate(lambda r: r["copies"]>=2))
print("  10 buyers in <10s       ", rate(lambda r: r["speed10"]<10))
print("  top3 share < 40%        ", rate(lambda r: r["top3"]<0.4))
print("  speed<10s & top3<40%    ", rate(lambda r: r["speed10"]<10 and r["top3"]<0.4))
print("  ... & smart>=1          ", rate(lambda r: r["speed10"]<10 and r["top3"]<0.4 and r["smart"]>=1))
json.dump(rows, open("walk_rows.json","w"))
