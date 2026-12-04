"""Leave-one-session-out: pick the best rule on 3 sessions, judge it on the 4th. Smart wallets walk-forward."""
import sys, json, runpy, itertools, numpy as np
from backtest import features, simulate, GRID, FEATS
files=sys.argv[1:]
sys.argv=["walk.py"]+files
g=runpy.run_path("walk.py")
data,rows,bot_from,devs=g["data"],g["rows"],g["bot_from"],g["devs"]
sess={}
for k,p in enumerate(files):
    for c in json.load(open(p)): sess.setdefault(c["mint"],k)
S=np.array([sess[c["mint"]] for c in data])
fi={f:i for i,f in enumerate(FEATS)}
F=np.stack([features(c,bot_from,devs) for c in data])
LIVE=np.zeros((len(data),len(GRID)))
for i,c in enumerate(data):
    tr=c["tr"]
    for gi,t in enumerate(GRID):
        LIVE[i,gi]=len({x[3] for x in tr if x[2] and t-1<x[0]<=t})
SM=np.array([r["smart"] for r in rows],float)
EX=(300,30,20,60,30); CAP=32.2
cache={}
def trades(rule, mask):
    minage,maxage,buyers,net,share,speed,top3,smart,live=rule
    m=((F[:,fi["buyers"]]>=buyers)&(F[:,fi["net"]]>=net)&(F[:,fi["net"]]<=CAP)&(F[:,fi["netshare"]]>=share)
       &(F[:,fi["speed10"]]<=speed)&(F[:,fi["top3"]]<=top3)&(LIVE>=live)&(SM[:,None]>=smart))
    m&=((GRID>=minage)&(GRID<=maxage))[None,:]; m&=mask[:,None]
    hit=m.any(1); out=[]
    for i,gi in zip(np.nonzero(hit)[0],m.argmax(1)[hit]):
        k=(i,gi)
        if k not in cache: cache[k]=simulate(data[i],GRID[gi],*EX)
        out.append(cache[k])
    return np.array(out)
fmt=lambda r:f"{r.mean() if len(r) else 0:+6.1f}% n={len(r):3d} win {100*(r>0).mean() if len(r) else 0:3.0f}%"
FIXED={"bot default":(3,6,40,8,0.1,10,0.4,0,0),"+live2":(3,6,40,8,0.1,10,0.4,0,2),
 "+smart1":(3,6,40,8,0.1,10,0.4,1,0),"+smart2":(3,6,40,8,0.1,10,0.4,2,0),
 "speed+top3+smart1 only":(2,6,20,-99,-99,10,0.4,1,0),"smart2 only":(2,6,20,-99,-99,999,1,2,0)}
for name,rule in FIXED.items():
    print(f"{name:24s}"," | ".join(fmt(trades(rule,S==k)) for k in range(len(files))),"| ALL",fmt(trades(rule,S>=0)))
GRIDR=list(itertools.product([2,3],[4,6],[20,40],[-99,4,8],[-99,0.1],[10,999],[0.4,1],[0,1,2],[0,2]))
print("leave-one-session-out:")
tot=[]
for k in range(len(files)):
    tr=S!=k; best=None
    for rule in GRIDR:
        r=trades(rule,tr)
        if len(r)<15: continue
        sc=r.mean()-60/np.sqrt(len(r))
        if best is None or sc>best[0]: best=(sc,rule,r)
    t=trades(best[1],S==k); tot+=list(t)
    print(f" hold out session {k+1}: best on others {fmt(best[2])} {best[1]} -> held-out {fmt(t)}")
print(" combined held-out:",fmt(np.array(tot)))
