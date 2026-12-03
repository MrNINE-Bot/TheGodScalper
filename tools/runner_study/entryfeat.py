"""For each trade the current rule takes, measure entry-moment features and see what separates winners."""
import sys, numpy as np, bisect
from search2 import prep, entries, EX
from search import Sim
from backtest import GRID
RULE=(3,6,40,8,0.1,10,0.4)
rows=[]
for run,p in enumerate(sys.argv[1:]):
    d,F=prep([p]); s=Sim(d)
    idx,g=entries(F,RULE)
    for i,gi in zip(idx,g):
        c=d[i]; t=GRID[gi]; tr=c["tr"]
        j=bisect.bisect_right([x[0] for x in tr],t)
        past=tr[:j]; price=past[-1][4] if past else 27.96
        peak=max(x[4] for x in past) if past else price
        def win(sec):
            w=[x for x in past if x[0]>=t-sec/60]
            b=sum(x[1] for x in w if x[2]); sl=sum(x[1] for x in w if not x[2])
            nb=len({x[3] for x in w if x[2]}); ns=len({x[3] for x in w if not x[2]})
            p0=next((x[4] for x in reversed(past) if x[0]<t-sec/60),27.96)
            return b,sl,nb,ns,price/p0-1
        b30,s30,nb30,ns30,m30=win(30); b60,s60,nb60,ns60,m60=win(60)
        sellers=len({x[3] for x in past if not x[2]})
        r=s.run(i,gi,EX)
        rows.append(dict(run=run,ret=r,t=t,price=price,dd=price/peak-1,mom30=m30,mom60=m60,
            netflow60=b60-s60,sellshare60=s60/(b60+s60+1e-9),buyers60=nb60,sellers60=ns60,
            sellers=sellers,n=len(past),created=c["created"]+t*60))
rows.sort(key=lambda r:r["created"])
# regime: outcome of previous trades already closed (past only, ~approx: previous trades' results)
for k,r in enumerate(rows):
    prev=[x["ret"] for x in rows[max(0,k-5):k] if x["created"]+30*60<r["created"]]
    r["prev5"]=np.mean(prev) if prev else np.nan
    r["recent_entries"]=sum(1 for x in rows[:k] if r["created"]-x["created"]<1800)
R=np.array([r["ret"] for r in rows]); print("trades",len(R),"avg",R.mean().round(1))
for f in ["t","price","dd","mom30","mom60","netflow60","sellshare60","buyers60","sellers60","sellers","prev5","recent_entries"]:
    v=np.array([r[f] for r in rows],float); ok=~np.isnan(v)
    q=np.nanquantile(v,[1/3,2/3]); lo=v<=q[0]; hi=v>q[1]; mid=ok&~lo&~hi
    print(f"{f:14s} low(<={q[0]:.3g}) {R[lo&ok].mean():+6.1f}% n={(lo&ok).sum():3d} | mid {R[mid].mean():+6.1f}% | high(>{q[1]:.3g}) {R[hi&ok].mean():+6.1f}% n={(hi&ok).sum():3d}")
import json; json.dump(rows,open("entry_rows.json","w"))
