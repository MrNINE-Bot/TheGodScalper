import sys, json, numpy as np, bisect
from backtest import load, GRID, simulate
files=sys.argv[1:]
data,_,_=load(files); data.sort(key=lambda c:c["created"])
rows=json.load(open("regime_rows.json"))
EX=(300,30,20,60,30)
def at(c,t):
    tr=c["tr"]; j=bisect.bisect_right([x[0] for x in tr],t); past=tr[:j]
    p=past[-1][4] if past else 27.96; pk=max((x[4] for x in past),default=p)
    p30=next((x[4] for x in reversed(past) if x[0]<=t-0.5),27.96)
    sells=sum(x[1] for x in past if not x[2] and x[0]>t-1); buys=sum(x[1] for x in past if x[2] and x[0]>t-1)
    big=max((x[1] for x in past if x[2]),default=0)
    return dict(dd=p/pk-1, mom30=p/p30-1, sellratio=sells/(buys+sells+1e-9), bigbuy=big, mc=p)
for r in rows: r.update(at(data[r["i"]],GRID[r["gi"]]))
R=np.array([r["ret"] for r in rows]); S=np.array([r["s"] for r in rows])
def show(name,f):
    sel=np.array([f(r) for r in rows])
    print(f"{name:26s}", " ".join(f"{R[sel&(S==k)].mean() if (sel&(S==k)).any() else 0:+6.1f}({(sel&(S==k)).sum()})" for k in range(5)), f"| all {R[sel].mean():+.1f}% n={sel.sum()} win {100*(R[sel]>0).mean():.0f}%")
show("all",lambda r:True)
for a in [-0.1,-0.2,-0.3]: show(f"dd > {a:.0%}",lambda r,a=a:r["dd"]>a)
show("dd <= -10% (bought a dip)",lambda r:r["dd"]<=-0.1)
for a in [0,0.05,0.1]: show(f"mom30 > {a:.0%}",lambda r,a=a:r["mom30"]>a)
show("mom30 <= 0",lambda r:r["mom30"]<=0)
for a in [0.3,0.4,0.5]: show(f"sellratio(1m) < {a}",lambda r,a=a:r["sellratio"]<a)
for a in [1,2,3]: show(f"biggest buy <= {a} SOL",lambda r,a=a:r["bigbuy"]<=a)
for a in [60,80]: show(f"mcap <= {a}",lambda r,a=a:r["mc"]<=a)
print("---")
for r in rows:
    c=data[r["i"]]; t=GRID[r["gi"]]; dev=c["dev"][:10]
    nd=[x[1] for x in c["tr"] if x[2] and x[0]<=t and x[3]!=dev]
    r["bignd"]=max(nd,default=0); r["devb"]=sum(x[1] for x in c["tr"] if x[2] and x[0]<=t and x[3]==dev)
    byw={}
    for x in c["tr"]:
        if x[2] and x[0]<=t: byw[x[3]]=byw.get(x[3],0)+x[1]
    r["bigw"]=max(byw.values(),default=0)
for a in [1.5,2,3,4,5]: show(f"biggest non-dev buy <= {a}",lambda r,a=a:r["bignd"]<=a)
for a in [2,3,4,5]: show(f"biggest wallet total <= {a}",lambda r,a=a:r["bigw"]<=a)
show("bigbuy<=3 & dd>-20%",lambda r:r["bigbuy"]<=3 and r["dd"]>-0.2)
print("dev buy of trades with bigbuy>3:",sorted(round(r["devb"],1) for r in rows if r["bigbuy"]>3)[:30])
print("=== combos")
show("dd>-20% & wallet<=5",lambda r:r["dd"]>-0.2 and r["bigw"]<=5)
show("dd>-20% & nondev<=5",lambda r:r["dd"]>-0.2 and r["bignd"]<=5)
for a in [-0.15,-0.25]: show(f"dd > {a:.0%}",lambda r,a=a:r["dd"]>a)
s5=[r for r in rows if r["s"]==4]
for r in s5: print(round(r["ret"],1), "dd",round(r["dd"],2),"bigw",round(r["bigw"],1),"mc",round(r["mc"]))
