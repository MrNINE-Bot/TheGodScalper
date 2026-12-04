"""Exits and market-heat checks for the default runner rule, across sessions (leave-one-session-out for exits)."""
import sys, json, itertools, numpy as np, bisect
from backtest import load, features, simulate, GRID, FEATS
files=sys.argv[1:]
data,bot_from,devs=load(files)
sess={}
for k,p in enumerate(files):
    for c in json.load(open(p)): sess.setdefault(c["mint"],k)
data.sort(key=lambda c:c["created"])
S=np.array([sess[c["mint"]] for c in data])
fi={f:i for i,f in enumerate(FEATS)}
F=np.stack([features(c,bot_from,devs) for c in data])
LIVE=np.zeros((len(data),len(GRID)))
for i,c in enumerate(data):
    for gi,t in enumerate(GRID):
        LIVE[i,gi]=len({x[3] for x in c["tr"] if x[2] and t-1<x[0]<=t})
m=((F[:,fi["buyers"]]>=40)&(F[:,fi["net"]]>=8)&(F[:,fi["net"]]<=32.2)&(F[:,fi["netshare"]]>=0.1)
   &(F[:,fi["speed10"]]<=10)&(F[:,fi["top3"]]<=0.4)&(LIVE>=2))
m&=((GRID>=3)&(GRID<=6))[None,:]
hit=m.any(1); idx=np.nonzero(hit)[0]; gis=m.argmax(1)[hit]
print("trades",len(idx))
# market heat at entry: coins created in the previous 30 min whose net SOL passed 20 (past info only: by entry time)
created=np.array([c["created"] for c in data])
def heat(i,gi,win=1800,thr=20):
    t=data[i]["created"]+GRID[gi]*60
    lo=bisect.bisect_left(created,t-win); n=0; tot=0
    for j in range(lo,len(data)):
        if created[j]>=t: break
        tot+=1
        net=0
        for x in data[j]["tr"]:
            if data[j]["created"]+x[0]*60>t: break
            net+= x[1] if x[2] else -x[1]
            if net>=thr: n+=1; break
    return n, tot
EX0=(300,30,20,60,30)
rows=[]
for i,gi in zip(idx,gis):
    h,tot=heat(i,gi)
    rows.append(dict(i=int(i),gi=int(gi),s=int(S[i]),ret=simulate(data[i],GRID[gi],*EX0),heat=h,launches=tot))
R=np.array([r["ret"] for r in rows]); H=np.array([r["heat"] for r in rows]); L=np.array([r["launches"] for r in rows]); SS=np.array([r["s"] for r in rows])
for k in range(len(files)):
    sel=SS==k; print(f"session {k+1}: n={sel.sum()} avg {R[sel].mean():+.1f}% heat(med) {np.median(H[sel]):.0f} launches/30m {np.median(L[sel]):.0f}")
for name,v in [("heat",H),("launches",L)]:
    q=np.quantile(v,[1/3,2/3])
    print(name, f"low<={q[0]:.0f} {R[v<=q[0]].mean():+.1f}% n={(v<=q[0]).sum()} | mid {R[(v>q[0])&(v<=q[1])].mean():+.1f}% | high>{q[1]:.0f} {R[v>q[1]].mean():+.1f}% n={(v>q[1]).sum()}")
# exits leave-one-session-out
EXG=list(itertools.product([50,100,200,300],[15,20,30,50],[10,15,20,30],[20,30,60],[10,20,30]))
cache={}
def run(ex,sel):
    out=[]
    for r in rows:
        if not sel(r): continue
        k=(r["i"],r["gi"],ex)
        if k not in cache: cache[k]=simulate(data[r["i"]],GRID[r["gi"]],*ex)
        out.append(cache[k])
    return np.array(out)
tot=[];tot0=[]
for k in range(len(files)):
    best=max(EXG,key=lambda ex:run(ex,lambda r:r["s"]!=k).mean())
    t=run(best,lambda r:r["s"]==k); t0=run(EX0,lambda r:r["s"]==k); tot+=list(t); tot0+=list(t0)
    print(f"hold out {k+1}: best exits on others {best} -> held-out {t.mean():+.1f}% vs default {t0.mean():+.1f}%")
print(f"held-out all: learned exits {np.mean(tot):+.1f}% vs default {np.mean(tot0):+.1f}%")
for ex in [(300,30,20,60,30),(100,30,20,60,30),(300,20,20,60,30),(300,30,15,30,30),(200,30,20,30,20),(300,30,20,60,10)]:
    r=run(ex,lambda r:True); print(ex, " ".join(f"{run(ex,lambda r,k=k:r['s']==k).mean():+.1f}" for k in range(len(files))), f"all {r.mean():+.1f}%")
json.dump(rows,open("regime_rows.json","w"))
