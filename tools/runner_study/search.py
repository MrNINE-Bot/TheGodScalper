import sys, itertools, json
import numpy as np
from backtest import load, features, simulate, GRID, FEATS
fi = {f: i for i, f in enumerate(FEATS)}

def prep(paths, exclude=()):
    data, bot_from, devs = load(paths, exclude)
    F = np.stack([features(c, bot_from, devs) for c in data])
    return data, F

def entries(F, rule):
    minage, maxage, buyers, real, devbuy, devsold, snipe, devlaunch, avgbuy, net, netshare = rule
    m = ((F[:, fi["buyers"]] >= buyers) & (F[:, fi["real"]] >= real) & (F[:, fi["devbuy"]] <= devbuy)
         & ((F[:, fi["devsold"]] == 0) | bool(devsold)) & (F[:, fi["snipe"]] <= snipe)
         & (F[:, fi["devlaunch"]] <= devlaunch) & (F[:, fi["avgbuy"]] <= avgbuy) & (F[:, fi["net"]] >= net) & (F[:, fi["netshare"]] >= netshare))
    m &= ((GRID >= minage) & (GRID <= maxage))[None, :]
    hit = m.any(1)
    return np.nonzero(hit)[0], m.argmax(1)[hit]

class Sim:
    def __init__(self, data): self.data, self.cache = data, {}
    def run(self, ci, gi, ex):
        k = (ci, gi, ex)
        if k not in self.cache: self.cache[k] = simulate(self.data[ci], GRID[gi], *ex)
        return self.cache[k]

def evaluate(data, F, sim, rule, ex):
    cs, gs = entries(F, rule)
    r = np.array([sim.run(c, g, ex) for c, g in zip(cs, gs)])
    return r

RULES = list(itertools.product([1, 2, 3], [5, 8], [10, 20, 40], [0, 5, 10], [0.5, 99], [0, 1], [1, 99], [1, 99],
                               [0.1, 0.3, 99], [-99, 0.5, 1, 2, 4, 8], [-99, 0.1, 0.25]))
EX0 = (100, 30, 25, 40, 30)          # tp, sl, trail, trailstart, maxhold

if __name__ == "__main__":
    data, F = prep([sys.argv[1]])
    sim = Sim(data)
    base = np.array([sim.run(i, 4, EX0) for i in range(len(data))])   # buy everything at 2 min
    print(f"{len(data)} coins | buy-everything-at-2min avg {base.mean():+.1f}% per trade")
    res = []
    for rule in RULES:
        r = evaluate(data, F, sim, rule, EX0)
        if len(r) < 12: continue
        score = r.mean() - r.std() / np.sqrt(len(r))
        res.append((score, r.mean(), len(r), (r > 0).mean(), rule))
    res.sort(key=lambda x: -x[0])
    print("top rules (minage,maxage,buyers,real,devbuy,devsold_ok,snipe,devlaunch,avgbuy,net,netshare):")
    for s, m, n, w, rule in res[:25]:
        print(f"  score {s:+6.1f} avg {m:+6.1f}% n={n:3d} win {w*100:3.0f}% {rule}")
    json.dump([x[4] for x in res[:200]], open(sys.argv[1] + ".top.json", "w"))
