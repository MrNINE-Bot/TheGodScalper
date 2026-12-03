import sys, itertools, json, numpy as np
from search import Sim
from backtest import load, features, GRID, FEATS
fi={f:i for i,f in enumerate(FEATS)}
def prep(paths, exclude=()):
    d,b,dv=load(paths, exclude); return d, np.stack([features(c,b,dv) for c in d])
def entries(F, rule):
    minage,maxage,buyers,net,share,speed,top3=rule
    m=((F[:,fi["buyers"]]>=buyers)&(F[:,fi["net"]]>=net)&(F[:,fi["netshare"]]>=share)
       &(F[:,fi["speed10"]]<=speed)&(F[:,fi["top3"]]<=top3))
    m&=((GRID>=minage)&(GRID<=maxage))[None,:]
    hit=m.any(1); return np.nonzero(hit)[0], m.argmax(1)[hit]
def ev(d,F,sim,rule,ex):
    return np.array([sim.run(c,g,ex) for c,g in zip(*entries(F,rule))])
RULES=list(itertools.product([1,1.5,2,3],[4,6],[10,20,40],[-99,2,4,8],[-99,0.1,0.25],[5,10,20,999],[0.3,0.4,0.6,1]))
EX=(300,30,20,60,30)
if __name__=="__main__":
    seen={c["mint"] for c in json.load(open(sys.argv[1]))}
    tr,Ft=prep([sys.argv[1]]); te,Fe=prep([sys.argv[2]],exclude=seen)
    st,se=Sim(tr),Sim(te)
    cur=(3,6,40,8,0.1,999,1)
    for name,(d,F,s) in {"train":(tr,Ft,st),"test":(te,Fe,se)}.items():
        r=ev(d,F,s,cur,EX); print(f"current rule on {name}: n={len(r)} avg {r.mean():+.1f}% win {100*(r>0).mean():.0f}%")
    res=[]
    for rule in RULES:
        r=ev(tr,Ft,st,rule,EX)
        if len(r)<10: continue
        res.append((r.mean()-60/np.sqrt(len(r)), r.mean(), len(r), rule))
    res.sort(key=lambda x:-x[0])
    print("top on train -> checked on test  (minage,maxage,buyers,net,share,speed10s,top3):")
    for sc,m,n,rule in res[:12]:
        r=ev(te,Fe,se,rule,EX)
        print(f"  train avg {m:+6.1f}% n={n:3d} | test avg {r.mean() if len(r) else 0:+6.1f}% n={len(r):3d} win {100*(r>0).mean() if len(r) else 0:3.0f}% | {rule}")
