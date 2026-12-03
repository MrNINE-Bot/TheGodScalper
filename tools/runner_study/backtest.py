"""Replay launches like the bot: check rules every 15s, buy first match, exit with TP/SL/trail/maxhold."""
import json, sys, itertools, bisect
import numpy as np
from collections import defaultdict

GRID = np.arange(1.0, 8.01, 0.25)                    # minutes after launch
COST = 5.0                                           # % round trip (fees + slippage)

def std_mcap(net): return (30 + max(net, 0)) ** 2 / 32.19

def load(paths, exclude=()):
    data = []
    for p in paths:
        data += [c for c in json.load(open(p)) if c["mint"] not in exclude]
    # absolute-time trades, clean
    for c in data:
        net, tr = 0.0, []
        for x in c["trades"]:
            if x[1] <= 0: continue
            net += x[1] if x[2] else -x[1]
            tr.append((x[0], x[1], x[2], x[3], std_mcap(net)))
        c["tr"] = tr
    # bot wallets: become "bot" once they traded 15 distinct coins (only past info)
    first = defaultdict(dict)
    for c in data:
        for x in c["tr"]:
            t = c["created"] + x[0] * 60
            if c["mint"] not in first[x[3]] or t < first[x[3]][c["mint"]]: first[x[3]][c["mint"]] = t
    bot_from = {w: sorted(ts.values())[14] for w, ts in first.items() if len(ts) >= 15}
    devs = defaultdict(list)
    for c in data: devs[c["dev"]].append(c["created"])
    for v in devs.values(): v.sort()
    return data, bot_from, devs

FEATS = ["buyers", "real", "devbuy", "devsold", "snipe", "devlaunch", "avgbuy", "net", "price", "netshare", "speed10", "top3"]

def features(c, bot_from, devs):
    """Feature values at each grid time."""
    out = np.full((len(FEATS), len(GRID)), np.nan)
    dev = c["dev"][:10]
    buyers, nb, bsol, ssol, devbuy, devsold, snipe = set(), 0, 0.0, 0.0, 0.0, 0, 0.0
    firsts, byw = [], {}
    i, tr = 0, c["tr"]
    for gi, g in enumerate(GRID):
        while i < len(tr) and tr[i][0] <= g:
            t, sol, buy, w, mc = tr[i]
            if buy:
                nb += 1; bsol += sol
                if w not in buyers and w != dev: firsts.append(t)
                buyers.add(w); byw[w] = byw.get(w, 0) + sol
                if w == dev: devbuy += sol
                elif t * 60 <= 3: snipe += sol
            else:
                ssol += sol
                if w == dev: devsold = 1
            i += 1
        now = c["created"] + g * 60
        real = sum(1 for w in buyers if w != dev and not (w in bot_from and bot_from[w] <= now))
        dl = devs[c["dev"]]
        nlaunch = bisect.bisect_right(dl, now) - bisect.bisect_left(dl, now - 3600)
        price = tr[i - 1][4] if i else 27.96
        out[:, gi] = [len(buyers), real, devbuy, devsold, snipe, nlaunch, bsol / max(nb, 1), bsol - ssol, price, (bsol - ssol) / bsol if bsol else 0,
                        firsts[9] * 60 if len(firsts) >= 10 else 999, sum(sorted(byw.values())[-3:]) / bsol if bsol else 1]
    return out

def simulate(c, entry_min, tp, sl, trail, trailstart, hold):
    tr = c["tr"]
    j = bisect.bisect_right([x[0] for x in tr], entry_min)
    entry = tr[j - 1][4] if j else 27.96
    peak, last = entry, entry
    for x in tr[j:]:
        if x[0] > entry_min + hold: break
        p = x[4]; last = p; peak = max(peak, p)
        r = (p / entry - 1) * 100
        if r <= -sl: return -sl - 5 - COST            # stop slips on dumps
        if r >= tp: return tp - COST
        if (peak / entry - 1) * 100 >= trailstart and (p / peak - 1) * 100 <= -trail:
            return r - COST
        if p >= 400: return r - COST                   # graduation: sell at migration
    return (last / entry - 1) * 100 - COST

if __name__ == "__main__":
    data, bot_from, devs = load(sys.argv[1:])
    F = np.stack([features(c, bot_from, devs) for c in data])     # coins x feats x grid
    print("coins", len(data), "bot wallets", len(bot_from))
    np.save(sys.argv[1] + ".F.npy", F)
