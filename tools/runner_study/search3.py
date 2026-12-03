import sys, json, numpy as np
from search import Sim
from search2 import prep, ev, RULES, EX
trp=sys.argv[1].split(","); tep=sys.argv[2].split(",")
seen=set()
for p in trp: seen|={c["mint"] for c in json.load(open(p))}
tr,Ft=prep(trp); te,Fe=prep(tep,exclude=seen)
st,se=Sim(tr),Sim(te)
print("train coins",len(tr),"test coins",len(te))
fixed={"current":(3,6,40,8,0.1,999,1),"A speed+top3":(2,4,20,8,0.25,10,0.3),"B speed+top3":(3,4,20,8,0.1,10,0.3),
 "current+speed+top3":(3,6,40,8,0.1,10,0.3),"current+speed10":(3,6,40,8,0.1,10,1),"current+top3 .3":(3,6,40,8,0.1,999,0.3),
 "current+top3 .4":(3,6,40,8,0.1,999,0.4)}
for k,rule in fixed.items():
    for name,(d,F,s) in {"train":(tr,Ft,st),"test":(te,Fe,se)}.items():
        r=ev(d,F,s,rule,EX)
        print(f"{k:20s} {name:5s} n={len(r):3d} avg {r.mean() if len(r) else 0:+6.1f}% win {100*(r>0).mean() if len(r) else 0:3.0f}% med {np.median(r) if len(r) else 0:+.1f}")
res=[]
for rule in RULES:
    r=ev(tr,Ft,st,rule,EX)
    if len(r)<15: continue
    res.append((r.mean()-60/np.sqrt(len(r)), r.mean(), len(r), rule))
res.sort(key=lambda x:-x[0])
print("top on train -> test")
for sc,m,n,rule in res[:15]:
    r=ev(te,Fe,se,rule,EX)
    print(f"  train {m:+6.1f}% n={n:3d} | test {r.mean() if len(r) else 0:+6.1f}% n={len(r):3d} win {100*(r>0).mean() if len(r) else 0:3.0f}% | {rule}")
