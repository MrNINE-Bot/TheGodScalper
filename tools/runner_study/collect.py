"""Record every pump.fun launch + all its trades from the chain (logsSubscribe)."""
import base64, json, struct, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
import requests, websocket, base58

OUT, COLLECT_MIN, TRACK_MIN = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])
PROG = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
CREATE, TRADE = bytes.fromhex("1b72a94ddeeb6376"), bytes.fromhex("bddb7fd34ee661ee")
coins = {}; lock = threading.Lock(); t0 = time.time(); pool = ThreadPoolExecutor(6)
stats = {"msgs": 0, "trades": 0, "reconnects": 0}

def rstr(b, o):
    n = struct.unpack_from("<I", b, o)[0]; return b[o+4:o+4+n].decode("utf8", "replace"), o + 4 + n

def meta(c):
    try:
        j = requests.get(c["uri"], timeout=10).json()
        c["meta"] = {k: (str(j.get(k) or "")[:200]) for k in ("twitter", "telegram", "website", "description")}
    except Exception as e:
        c["meta"] = {"err": type(e).__name__}

def on_create(b, now):
    name, o = rstr(b, 8); sym, o = rstr(b, o); uri, o = rstr(b, o)
    mint = base58.b58encode(b[o:o+32]).decode(); user = base58.b58encode(b[o+64:o+96]).decode()
    c = {"mint": mint, "name": name[:40], "symbol": sym[:20], "uri": uri, "dev": user,
         "created": now, "trades": [], "peak": 0.0, "peak_t": 0.0, "grad": False}
    with lock: coins[mint] = c
    if uri.startswith("http"): pool.submit(meta, c)

def on_trade(b, now):
    mint = base58.b58encode(b[8:40]).decode()
    c = coins.get(mint)
    if not c or now - c["created"] > TRACK_MIN * 60: return
    sol, tok, buy = struct.unpack_from("<QQB", b, 40)
    user = base58.b58encode(b[57:89]).decode()
    vs, vt, rs, rt = struct.unpack_from("<QQQQ", b, 97)
    mc = vs / vt * 1e6 if vt else 0
    t = round((now - c["created"]) / 60, 3)
    c["trades"].append((t, round(sol / 1e9, 4), buy, user[:10], round(mc, 2), round(rs / 1e9, 3)))
    stats["trades"] += 1
    if mc > c["peak"]: c["peak"], c["peak_t"] = mc, t
    if rt == 0 or rs / 1e9 >= 84.5: c["grad"] = True

def stream():
    while time.time() - t0 < (COLLECT_MIN + TRACK_MIN) * 60:
        try:
            ws = websocket.create_connection("wss://api.mainnet-beta.solana.com", timeout=30)
            ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "logsSubscribe",
                                "params": [{"mentions": [PROG]}, {"commitment": "confirmed"}]}))
            ws.recv()
            while time.time() - t0 < (COLLECT_MIN + TRACK_MIN) * 60:
                v = json.loads(ws.recv())["params"]["result"]["value"]
                stats["msgs"] += 1
                if v["err"]: continue
                now = time.time()
                for l in v["logs"]:
                    if not l.startswith("Program data: "): continue
                    try: b = base64.b64decode(l[14:])
                    except Exception: continue
                    if b[:8] == CREATE and now - t0 < COLLECT_MIN * 60: on_create(b, now)
                    elif b[:8] == TRADE and len(b) >= 129: on_trade(b, now)
        except Exception as e:
            stats["reconnects"] += 1; print("ws", str(e)[:100], flush=True); time.sleep(2)

threading.Thread(target=stream, daemon=True).start()
while time.time() - t0 < (COLLECT_MIN + TRACK_MIN) * 60:
    time.sleep(float(sys.argv[4]) if len(sys.argv) > 4 else 120)
    with lock: data = list(coins.values())
    json.dump(data, open(OUT, "w"))
    print(f"{(time.time()-t0)/60:.1f}m coins={len(data)} grad={sum(c['grad'] for c in data)} "
          f"peak>=100={sum(c['peak']>=100 for c in data)} {stats}", flush=True)
with lock: json.dump(list(coins.values()), open(OUT, "w"))
print("DONE", flush=True)
