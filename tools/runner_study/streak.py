import sys,json,numpy as np
from backtest import load, GRID
files=sys.argv[1:]
data,_,_=load(files); data.sort(key=lambda c:c["created"])
exec(open("v6_entry.py").read().split("def show")[0].split("rows=json.load")[1].join(["rows=json.load",""]) if False else "")
rows=json.load(open("regime_rows.json"))
import bisect
def dd(c,t):
    tr=c["tr"]; j=bisect.bisect_right([x[0] for x in tr],t); past=tr[:j]
    p=past[-1][4] if past else 27.96; pk=max((x[4] for x in past),default=p); return p/pk-1
for sel_name,flt in [("all",lambda r:True),("default(dd>-20%)",lambda r:dd(data[r["i"]],GRID[r["gi"]])>-0.2)]:
    rs=[r for r in rows if flt(r)]
    rs.sort(key=lambda r:data[r["i"]]["created"]+GRID[r["gi"]]*60)
    for k in [3,5,8]:
        prev=[];nxt=[]
        for s in set(r["s"] for r in rs):
            ss=[r["ret"] for r in rs if r["s"]==s]
            for j in range(k,len(ss)):
                prev.append(np.mean(ss[j-k:j])); nxt.append(ss[j])
        prev=np.array(prev); nxt=np.array(nxt)
        if len(prev)<5: continue
        print(sel_name,k,"n",len(nxt),"corr %.2f"%np.corrcoef(prev,nxt)[0,1],
              "after bad (prev<0): %+.1f n=%d | after good: %+.1f n=%d"%(nxt[prev<0].mean(),(prev<0).sum(),nxt[prev>=0].mean(),(prev>=0).sum()))
