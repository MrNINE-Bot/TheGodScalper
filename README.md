# memebot: Solana memecoin trading bot

Scans DexScreener for trending or new Solana tokens and filters them on liquidity,
volume, age, buy pressure and momentum. It screens the survivors with RugCheck,
then buys. Positions are managed with take-profit, stop-loss, trailing stop and
max-hold exits. It trades **paper** (simulated) by default. **Live** mode swaps
through Jupiter.

## Does it make money? What every strategy scored
Each strategy's own rules, replayed on recorded coins (December 2026), after fees and realistic delays:

| Strategy | Past buys | Average per trade | Won |
|---|---|---|---|
| 🚀 New launches (`/focus launch`) | 107 | **-13%** (±4) | 30% |
| 🔥 Degen mode | 449 | **-11%** (±2) | 28% |
| 🎓 Just graduated (`/focus graduated`) | 181 | **-11%** (±4) | 37% |
| 👑 Copying wallets that had made money before | 3,177 | **-7%** | |
| 📈 Momentum (`/focus momentum`) | 110 | **-6%** (±4) | 37% |
| 📉 Dip caller's small-coin dips | | **-5%** | |
| Default filters in `config.toml` | 58 | **-4%** (±4) | 43% |
| 🏃 Runner mode | 185 | **-1%** (±7) | 28% |
| 🎓 Graduation mode, past coins it was built on | 104 | +11% (±3) | 76% |
| 🎓 Graduation mode, **new coins** | 106 | **-1%** (±4) | 62% |

**None of these is proven to make money, so keep the bot in paper mode.** The number in brackets is the
margin of error. The replays leave out RugCheck, which would have skipped some of these coins. `/focus`
shows the same results next to each choice.

**What a memecoin does after you see it trading.** I took 100 random hours between July and December 2026, and every
pump.fun coin worth more than 3,000 SOL (about $180,000) that was trading at that moment: 2,083 coins. Bought then and
sold later, after costs:

| | 6 hours | 1 day | 3 days | 7 days |
|---|---|---|---|---|
| All of them | -21% | **-59%** | -72% | **-85%** |
| From a smaller sample: older than 10 days (50) | -10% | -5% | -24% | -30% |
| Up 37% or more in a day, and near their high (33) | -22% | -33% | -65% | -74% |
| Climbing in a straight line (45) | -17% | -39% | -89% | -100% |

So there is no size, age or chart shape of memecoins that paid, and running after the strong ones was the worst.

⚠️ **The trap: most of these coins belong to their own maker.** Somebody creates a coin and buys all of it in the same
second, before anybody else can. I looked up how 2,488 such coins began: **2,114 (85%) were bought out like this**, and
above 50,000 SOL ($3 million) it was 98%. Then the maker's own 14 to 33 wallets paint a slow, steady climb (about 0.5% to
3% an hour) with thousands of tiny buys, up to a market cap of 96 million SOL, often under names that sound official
("United States Quantum Reserve", "Federal Crypto Reserve"). In the end the maker takes out all the money in one blow. I
followed 268 of them: **92% lost more than 90% within a week.** Don't buy them, however good the chart looks, and don't try
to ride the climb: 57% of 375 tries won something in 6 hours, but the blows made it -23% on average. Not sure about a coin?
[Send its address to the dip caller](#-trap-check). The memebot looks it up by itself before it buys, and skips them.

The coins that many people bought aren't a good buy either. 135 purchases in their first three days made -22% after 6
hours and -41% after a day, costs included. Those that were just rising made -15% and -32%. Older coins lose more slowly:
163 purchases of coins older than a day made -17% after a day and -37% after a week.

💡 **The one way memecoins did earn:** old, big ones, bought within minutes after a [quick crash](#-quick-crashes), while
Bitcoin fell, too, and sold 90 minutes later. DOGE and PEPE: 36 purchases since November 2023, +5% each after costs, 3 of
4 won, on about 6 days a year. SHIB, FLOKI and three others did the same (55 purchases, +5%), but they have no real market
on Solana. Solana's younger memecoins like WIF, FARTCOIN and TRUMP made nothing (31 purchases, the worst one -35%). The
[crash trader](#-crash-trader-buys-and-sells-by-itself) already buys DOGE and PEPE.

**What did hold up, over years of data:** four ideas with bigger coins. All run in the
[dip caller](#-dip-caller-separate-alert-only-bot), with practice money. The
[crash trader](#-crash-trader-buys-and-sells-by-itself) buys and sells by itself: only the first one, or all four together.
- ⚡ [Quick crashes](#-quick-crashes): when a big coin crashes within an hour while Bitcoin falls, too, buy it within
  minutes and sell it 90 minutes later. After costs about +4% per call, 3 out of 4 won, on about 12 days a year. The
  only idea here that also earned in falling markets (+3%), though not in every one of them.
- 💥 [Crash calls](#-crash-calls): when Bitcoin, ETH and SOL crash together within hours, in a rising market, buy SOL
  or the coins that fell hardest, and sell 4 hours later. After costs about +4% per call with SOL (3 of 4 won) and
  +8% with the coins that fell hardest (9 of 10 won), but only about 5 times a year. The rule also passed a test on
  years it had never seen.
- 🟢 [Good dips](#-good-dips-calls-for-bigger-coins): when many strong coins fall hard at once in a rising market,
  buy them and sell 3 days later. About +4% to +7% per call after costs, 7 out of 10 won, but only 5 to 18 times a
  year, and never while the market is falling.
- 📈 [Trend accounts](#-trend-accounts-practice-money): follow the trends of big coins, once a day.

**A young idea, with too few cases to trust yet:** 🪙 [token sales](#-token-sales-young-idea). Join the sale of a new coin
that people want to pay 3 times too much into, and sell the coin a day later. 12 of 16 won. Calls and practice money in the
dip caller.

**Not a money maker so far:** 💱 [arbitrage](#-arbitrage-finder-separate-alert-only-bot), buying a coin on one exchange
and selling it on another. In its first hour +0.1% per trade after costs (8 trades). Calls and practice money only.

💵 **The other three wait in dollars while the whole market falls** (Bitcoin below its average price of the last 200
days), and that alone makes a big difference. Keep money that waits in USDC then, not in SOL. $100 became, in tests:

| | Always held | Held only in rising markets, dollars in falling ones | Held only in falling markets |
|---|---|---|---|
| SOL, since August 2021 | $166, worst drop -96% | **$1,049**, worst drop -65% | $15 |
| ETH, since July 2016 | $13,513, worst drop -94% | **$63,532**, worst drop -70% | $20 |
| BTC, since July 2016 | $6,905, worst drop -84% | **$11,358**, worst drop -65% | $56 |

It isn't magic: the difference comes from the long falls of 2018, 2022 and 2026, it switched about 8 times a year,
and often a little too late. In 2023 and 2024 just holding made more. Averages of 50 to 300 days gave the same
picture. Waiting dollars can also be lent out: USDC on Solana earned about 4% a year in December 2026
([DefiLlama](https://defillama.com/yields)). The risks: such a program can be hacked, and when everybody wants their money
back at once, you can't have yours. On October 30, 2026, one day after a big theft at Binance, Jupiter Lend's $414 million
USDC pot had [almost nothing left to pay out](https://unchainedcrypto.com/jupiter-lends-414-million-usdc-vault-still-has-almost-nothing-free-to-withdraw/)
for more than nine hours. Nobody lost money, but such days are the ones you wait for. So keep the money for crash calls and
quick crashes in plain USDC.

Also tried and dropped:
- buying coins 30 minutes to 6 hours after they graduate (-6% to -22% within the hour)
- buying slow climbers just before they graduate (about 0%, ±6)
- buying dips in older pump.fun coins (the bounce only just covers the fees)
- buying one bigger coin after it fell hard for a day (a coin toss, unless many others drop at the same time). Within
  an hour it's different: [quick crashes](#-quick-crashes)
- quick crashes of Solana's memecoins (12 coins: 0% in falling markets, and single calls lost 36%), of Bitcoin (only +1%
  on average), and of a coin that crashes alone (0% on average over 687 coins, and up to -74%)
- waiting until a crashed coin turns around before buying it (every version made less than buying at once)
- betting markets like Polymarket and Kalshi (the known edges are thin, and they are blocked in many countries)
- buying a day after the whole market fell hard (about 0% in rising markets, and a loss in falling ones: from 2017
  to 2020 only 1 in 5 of those won). Within minutes of a sudden crash it's different: [crash calls](#-crash-calls)
- buying smaller market dips within hours (they made nothing in 2025; all of the gain came from the hard ones), or
  smaller and faster crashes within 5 to 30 minutes (they bounce too, but with three times as many calls the total
  stayed the same)
- deep buy orders far below the price (they earned on the same days as the good dips, otherwise a coin toss)
- the good-dip rule on 4 to 8 hours instead of a day, for more calls (the bounce is too small for the costs)
- quick crashes that are big in percent, but not unusual for that coin (+5% to +6% on average, but in one of the two
  hardest tests the account got worse), and selling later than after 90 minutes (no gain in the whole plan)
- in a crash, moving money from one coin to another that fell further (too rarely possible to matter), quick crashes with
  more of Solana's coins (nothing gained since 2025), or also using the coins of the trend part for them (+5% a year,
  but the worst drop grew from 14% to 18%)
- grid bots on BTC, ETH and SOL, which buy a little every 1% lower and sell a little every 1% higher (since 2019, SOL
  since 2021: -5% to +2% a year after costs of only 0.05% per swap, but just holding half coins, half dollars made +15%
  to +25%). With steps of 0.5% they lost 13% to 39% a year
- "DCA bots", which buy more and more while the price falls and sell everything 1% above their average price. Every round
  they finish is a win, but in 2022 they lost 61% to 94%, because they hold on all the way down
- trading by the time of day, breakouts, and following trends every few hours (good for years, gone in 2025 and 2026)
- betting on falling prices of BTC, ETH and SOL (+0.5% a year, worst drop -60%)
- betting on falling prices of newly listed coins (nothing on average: 1 in 5 doubled first, and the whole bet was
  gone). But worth knowing: 2 out of 3 new coins are lower 30 days later, the middle one by about 25%. So don't buy
  coins that were just listed
- futures that pay you because so many bet on a fall (2,673 trades: 40% won, the account lost 60% a year), and betting
  against the coins that most people bet on (2,378 trades: -0.8% each)
- earning the fees of futures traders without a bet on the price: own a coin and sell as many futures of it. +18% a year
  on paper, but more than 1 in 3 pairs had to be closed early, because the coin shot up. That leaves about 5% a year, and
  nothing without the two best pairs
- every week the 5 strongest of the 30 biggest coins (no better than chance, worst drop -87%)
- well-known signals for Bitcoin and other big coins. Most of them worked once and then stopped:
  - the turn of the month (+3.4% a month until 2019, nothing since), the day before the Fed's decisions (nothing
    since 2021), and the days around the monthly end of options (no better than chance)
  - Monday after a weekend that fell 3% or more (+1.4% until 2021, -0.5% since)
  - extreme fear (12 times, 58% won, worse than buying on any other day)
  - lots of attention (page views on Wikipedia: good until 2020, a bad sign since)
  - miners switching off their machines (52% won, worse than buying on any other day)
  - higher prices in the USA or in Korea than elsewhere (no better than chance)
  - more money from the central bank, or more dollar coins (since 2021 worse than the 200-day average, or no better)
  - good and bad days of the US stock market (Bitcoin's next day was the same after both). After the first day with
    Wall Street's fear index VIX at 30 or more, Bitcoin rose 2.9% on average (21 times), but at 25, 27 or 40 there was
    nothing like it, so it was probably luck
- big coins that jump up within an hour, the mirror image of a quick crash (268 jumps: 0% after 90 minutes). Worth
  knowing: half an hour later they were cheaper in 2 of 3 cases, so don't run after a jump
- things that are cheaper than what's behind them: coins of projects with more cash than the coin is worth (only in
  pools too small for more than $100), staked SOL (the gap is gone within minutes), dollar coins below a dollar (about
  +1%, and some never came back)
- coins that are cheaper on Solana than on an exchange (it was the exchange's price that came back, so nothing to earn),
  and coins somebody paid DexScreener to promote (70 paid profiles: -8% after 15 minutes, -34% after an hour)
- following the best traders of big coins (539 public futures accounts: the best tenth until March 2026 made nothing
  after that. Only losers stayed losers)
- the big coin that fell most in the last 1 to 3 days (it went on doing worse than the others), the first coins to
  recover after a crash (better than the rest in only 1 of 3 cases), the year's biggest losers in January (no better)
- owning big coins only while Wall Street is closed (in 2026 it lost 40% with Bitcoin, 48% with SOL)
- stock tokens that fell over the weekend (27 trades on 10 weekends: 70% won, but too few to tell it from luck)
- coins that pay the most to their holders, compared with what they cost (90 coins, one year: no better than the rest)
- dips in stock indexes (Nasdaq-100 since 1986: about +2% a year)
- holding memecoins only while they rise (+9% a year, no better than luck)
- collecting pump.fun's holder rewards: a few fast bots with 2+ SOL per coin earned from it, until others
  started taking a share of their payouts on Dec 23, 2026. Buying ahead of those bots lost about 3%
- providing liquidity to earn the fees of fake volume (-13% an hour)
- providing liquidity on Meteora, for coins of any size or age, or like the best providers do (about 0% per
  position: the fees only just cover the losses)
- holding only SOL, while it is above its 50-day average (since 2024 -10%, against -42% for just holding
  it: a brake, not a money maker)
- buying just before a coin graduates (new coins: -1% to +2%, ±5), or looking at who holds its supply by then (no
  clue in it, 305 coins)
- relaunches of the same coin, stop losses of 10-50% on graduated coins, and "smart" early buyers
- a ticket in every coin that graduates, kept for days (748 coins: 6 days later the middle one had lost everything, and
  1 in 40 was above its price at graduation. The few giant winners were the traps from above, already pushed up)
- coins of StonkFun and Raydium's other launchpads right after they graduate (108 random ones: -9% per trade)
- riding the climb of a maker's coin and getting out in time (375 tries: the blow came at every age, most often in the
  first two hours; held for 2 hours 61% won, but the average was -11%). Nothing gives the blow away: in most of 10
  cases the painting went on as usual until that very second
- buying a maker's coin before the maker pushes it up (85 coins, bought 10 seconds after they appeared: -19% within an
  hour). It can't be done: the big ones are up at 50,000 SOL and more from the second they appear
- coins that only their maker could sell, while pump.fun's "boost" money buys them after graduation (the makers sell into
  it: -8% per trade)
- the crowd's coins that still stand above their start an hour after graduation (28 coins: -48% within the next hour, 1 of
  4 won), so the losses of young coins don't come from the traps alone
- old pump.fun coins that suddenly wake up with 8 times their usual trading (54 times: -8% within an hour, -20% within a
  day, 1 of 4 won)
- dead coins that somebody brings back. When nearly all tokens of a graduated coin are back in its pool, it is worth
  about 20 SOL and can't fall any further, so buying it risks only the costs (4%). Some do come back: one operator buys
  such a coin in a single go, up to 4 times its price, waits for other bots to jump on and sells again after 10 seconds
  to a few minutes. But it picks about 1 dead coin in 80, nothing shows which one or announces it, and of 175 that lay
  there on December 24, 2026 none came back in the next 6 days: about -1% per ticket. Tickets in all dead coins, bought
  only on the mornings when it was at work: about 0%
- half-dead coins (26 to 57 SOL), which the same operator pushes up by about 50% on most days, mostly for less than a
  minute (86 purchases: -14%, because everybody else goes on selling)
- for graduation mode: waiting for a lower price after the pick, or selling as soon as somebody big sells (no better)
- Solana's and other known memecoins at weekends, in weeks after they did better than Bitcoin, while pump.fun earns more
  than usual, or right after DOGE or another big one jumps (nothing on average). After a jump of SOL they do follow a few
  minutes late, but only by 0.1%, and the costs are 0.3%
- memecoins that crash together while Bitcoin is calm (12 times since 2024: +2.7% on average, but it gained the crash
  trader nothing: its extra purchases made -0.2% each)
- betting against small memecoins: they fall so reliably that it should pay, but you'd have to borrow them, and the two
  services on Solana that offer it held less than $100,000 together

## Quick start
```bash
pip install -r requirements.txt
cp config.example.toml config.toml
python -m memebot            # paper trading loop (Ctrl+C to stop; state resumes)
python -m memebot --once -v  # one cycle, show why each token was skipped
python -m memebot --stats    # PnL summary and recent trades
python -m pytest -q
```

## Telegram progress & control
1. In Telegram, message **@BotFather**, send `/newbot`, and copy the token.
2. Put it in `.env` as `MEMEBOT_TELEGRAM_TOKEN=...` (or `export` it) and start memebot.
3. Open your bot in Telegram and send `/start`. The first chat to do so becomes
   the owner (saved in `telegram_owner.txt` next to the state file). Everyone else
   is ignored. To re-link, delete that file and send `/start` again.

You get messages for every buy and sell (with PnL and reason), errors, the
daily loss limit, and a status summary every `summary_min` minutes.

Commands (accepted only from your chat id): `/status` `/positions` `/trades`
`/pause` `/resume` `/closeall` `/help`.

Change settings from Telegram: `/settings` lists them, `/set tp 80` sets take
profit to 80%, `/set sl 15`, `/set size 0.05`, `/set maxopen 2` and so on.
Changes apply at once (also to open positions) and are saved in
`settings_override.json`. `/resetsettings` goes back to `config.toml`.

Choose which coins to trade with `/focus` (tap a button):
| Focus | Trades |
|---|---|
| 🚀 New launches | pump.fun coins still on the bonding curve, $8k-70k mcap, heavy buying |
| 🎓 Just graduated | coins that moved to PumpSwap, $30k-2M mcap, real liquidity |
| 📈 Momentum | any pump.fun coin pumping hard with high volume |
| 🛡 Safer | bigger, older coins on any DEX (trades rarely) |

Fine-tune single filters with `/set`, e.g. `/set minfdv 20000`, `/set dex pumpswap`
(`pumpfun`, `pumpswap`, `pump` = both, `all`). `/filters` shows them.
Coins come from DexScreener plus GeckoTerminal new/trending pools.

### 🎓 Graduation mode (`/grad on`, `/grad off`)
**It looked good on the coins it was built on, but on new coins it breaks even at best. Paper only.**
It trades the dip caller's [graduation calls](#-graduation-calls) by itself, within seconds, day and night:
- 20 seconds after a coin moves from pump.fun to PumpSwap, it scores the demand on six clues (many
  different buyers, few tiny or bot-sized trades, no single big buyer) and buys about the best fifth:
  2-3 coins an hour.
- It sells at **+30%, or 4:15 after graduation**, whichever comes first. The price comes straight from
  the chain and is checked twice a second.
- **No stop loss, on purpose.** Many of these crashes take one second, and every stop tested (10% to
  50%) made the results worse: coins that were down 15-30% usually came back.
- RugCheck is skipped (no time for it). Only pools made by pump.fun itself are bought: those coins
  can't be minted or frozen and their liquidity is locked. That does not stop the maker from dumping.

The same 104 picks out of 510 recorded graduations (Dec 11-23, 2026), after all fees:

| Speed | Average | Won | Lost more than half |
|---|---|---|---|
| You, tapping (buy 15 s after the call, sell 10 s after the alert) | +10% (±3) | 75% | 9% |
| The bot (3 s and 2 s) | **+11%** (±3) | 76% | 6% |
| Coins it skipped | -1% to -3% | | |

The rule was built on these coins, so this table flatters it. **The first 106 new coins** (66 live, 40 rebuilt from
the chain for days it never saw) averaged **-1% for the bot and -2% for a person**, and 21 of them lost more than
half. Another 24 picks until December 29 averaged -2%. The coins it skipped did about as well, so the score hardly
finds better coins: the pattern it learned belonged to the two days it was built on. `/grad` shows your own score.

**Real SOL is locked until it's proven.** With `mode = "live"` it only practises, without spending
anything, until 100 finished practice calls average clearly above zero (more than twice their margin of
error), and it locks again if later calls go badly. That takes about two days of running (2-3 picks an
hour). `/set gradlive 1` skips the lock at your own risk. In paper mode it trades simulated SOL right
away, with PumpSwap's real fees and the time a real swap needs to land.

It replaces the normal scanner while it's on. The daily loss limit, `/pause`, buy size and max open
positions still apply. You don't need the dip caller running at the same time.

### 🔥 Degen mode (`/degen on`, `/degen off`)
Maximum-risk sniping of brand-new pump.fun launches:
- Live launch feed from PumpPortal; each launch is checked about 1 minute after creation,
  and coins with real buying stay on a "hot" list re-checked every 5 seconds.
- Buys 1-30 minute old coins at a $4k-30k market cap with at least $2k volume and 20 buys
  in 5 minutes, 5-60% along the bonding curve. It skips coins whose chart price is stale
  (the pump already dumped).
- Exact on-chain price for held coins. Sells at +35% / -15% / 10% trailing / 8 minutes,
  and **always before graduation** once the curve reaches 80%.
- Every value can be changed with `/set` (e.g. `/set exitprogress 70`, `/set size 0.02`).
  `/degen off` restores your previous settings.

Reality check: replayed on 449 buys (Dec 3-10), these rules lost **11% per trade** and lost in 20 of 21
recordings. New launches often dump 50-90% within a second: the -15% stop sold at -30% on average.
Paper mode only.

### 🏃 Runner mode (`/runner on`, `/runner off`)
Buys fresh pump.fun launches whose first minutes look like the coins that ran.
The bot streams **every pump.fun launch and trade straight from the Solana chain**
(RPC `logsSubscribe`, free) and keeps live stats per coin: unique buyers, net SOL
in, dev buy, snipers, launches by the same dev, bot wallets.

**What runners had in common** (live study of ~4,400 launches over 3 sessions, December 2026).
At 3 minutes old, the coins that went on to 2x+ and 100+ SOL market cap vs the rest:

| at minute 3 | runners | everything else |
|---|---|---|
| unique buyers | ~106 | ~4 |
| net SOL in (buys − sells) | ~+14 SOL | 0 |
| real money share of volume | ~26% | ~0% |
| launches by the same dev in 1h | 1 | 3 (serial launchers) |

Coins with lots of wallets but ~0 net SOL are **fake volume** (bots buying and
selling to each other); they never moved. Dev buy size, snipers and average
buy size did **not** separate runners once net inflow was required.

Two more clues held up in all sessions (checked only on coins they weren't
learned from; normally 0.5% of launches run):

| clue | runners among those coins |
|---|---|
| 10 different buyers within 10 s of launch (real hype) | 3.3% |
| top 3 wallets under 40% of all buying (broad demand, not 1-2 pumpers) | 1.5% |
| both together (caught 16 of 20 runners) | **5.4%** |
| a "smart wallet" (early in past runners) bought early | 4.3% |
| copycat names (same name launched before) | 0.3% (worse than average) |

The bot learns smart wallets by itself (`smart_wallets.json`); `/set rsmart 1`
requires one, off by default until it has seen more runners.

**Default rule:** 3-6 min old, ≥ 40 buyers, ≥ 8 SOL net buying, ≥ 10% of volume
is net buying, 10 buyers within 10 s, top 3 wallets ≤ 40% of buying,
≥ 2 different buyers in the last minute, price no more than 20% below its high,
bonding curve ≤ 70%, RugCheck OK.
**Default exits:** TP +300%, SL -30%, trailing 20% after +60%, max 30 min.

Backtest (fees + slippage included, ~5% per round trip):

| | trades | avg per trade | winners |
|---|---|---|---|
| buy every launch at 3 min | all | -5% | - |
| runner rule, study data | 17 | +36% | 47% |
| runner rule, **fresh data** (2nd study) | 31 | **+10%** | 16% |
| same, without the net-SOL filter | 55 | +2% | 9% |

**Nine live sessions** (Dec 3-8, ~14,000 launches), rule as the bot trades it
(70% curve cap), average per trade. Sessions 5-9 were collected after the
filters were chosen, so they are a fair test. Session 8 is thin: the public RPC
dropped the stream 461 times and caught only a fifth of the trades.

| | s1 | s2 | s3 | s4 | s5 | s6 | s7 | s8 | s9 | all |
|---|---|---|---|---|---|---|---|---|---|---|
| ≥ 2 buyers in the last minute | +39% | +38% | -1% | -4% | -7% | +3% | -1% | +5% | -30% | +1% (148 trades) |
| **default** (+ price ≤ 20% below its high) | +46% | +35% | +17% | +1% | **+22%** | **+9%** | **+11%** | **+15%** | **-21%** | **+14%** (70 trades, 36% win) |
| + no wallet over 5 SOL (`rwhale 5`) | +46% | +78% | +38% | +11% | +9% | -8% | -10% | +2% | -23% | +16% (46 trades) |

**Not dumping** (price no more than 20% below its high at entry) was found on
sessions 1-4, then beat the plain rule on all five fresh sessions (-7% → +22%,
+3% → +9%, -1% → +11%, +5% → +15%, -30% → -21%). It is **on** by default
(`/set rdip 100` turns it off). 20% is the cutoff to keep: 25% was weaker and
15% lost money on session 7. Buying a dip on these coins usually lost money:
the dip keeps going.

**Latest (Dec 8, 11 sessions).** Replayed exactly as the bot trades (checked
every 15 s, buys the first moment every check passes), the default rule made
**+3.9% per trade** over 106 trades, and the last three sessions all lost
(-25%, -8%, -11%). Rules picked by searching 9 sessions and judged on the 10th
lost -5% per trade, so the learner's suggestions should not be applied blindly.
Runner mode finds runners far better than chance, but after fees the edge is
small and currently negative: use paper mode or the smallest size.

**All 21 recordings together (Dec 3-10):** 185 buys, **-1% per trade** (±7), 28% won. About 1 in 17
was crashed by dozens of wallets selling in the same second (-65% on average): one person often controls
hundreds of wallets. Without those the rest made about +3%, but nothing visible before the buy gave
them away.

**Bad days happen.** Session 9 (Dec 8) lost on every filter: only 0.6% of
launches graduated that day, against 1-2% on the others. Nothing measured before
entry (launches per hour, how many coins were pumping in the last 30 min)
predicted it reliably, so the daily loss limit is what protects you on such a
day. Keep it on.

**Whales** (no single wallet over 5 SOL) looked great on sessions 1-4 but
failed the fresh sessions (-5%, -10%, -7% on its own, and lost on session 9 too), so it stays **off**
(`/set rwhale 5` to try it). "Market cap ≤ 80" and "price rising in the last
30 s" also failed fresh tests.

Honest picture: rules learned on some sessions and judged on another made far
less than on their own data (+4% per trade before the dip filter). The clues
pick runners ~12x better than chance (6.1% vs 0.5%), but profit depends on the
market that hour. Smart wallets pick runners (8% with 2+ early) but did **not**
improve trading on top of this rule. Tuning the sell settings did **not** help,
so the exits stay TP +300% / SL -30% / trail 20% after +60%.

So expect **many small losses and a few big winners** (+100-300%). Small sample,
one day of data: market conditions change; treat it as an edge to test in
paper mode first, not a promise. Tune with `/set` (`rbuyers`, `rnet`, `rnetshare`,
`rspeed`, `rtop3`, `rsmart`, `rlive`, `rdip`, `rwhale`, `rminage`, `rmaxage`, `rdevbuy`, `rsnipe`, `rdevlaunch`,
`ravgbuy`, `rreal`).
Waits 10 min after start (to learn which wallets are bots) before buying.
The public RPC drops the stream now and then (the bot reconnects). Every drop
misses trades, so buyer counts, net SOL and the dip check go wrong. After 5
drops in 5 minutes the bot pauses runner buys until the stream is steady
(`/status` shows the drop count). A free Helius/QuickNode RPC
(`MEMEBOT_RPC_URL`) fixes this. Re-run the study with
`tools/runner_study/` (collect → `search.py`).

**📚 It keeps learning** (`/learn`). While runner mode is on, the bot records
every launch that reaches 20+ buyers: its stats every 15 s for 8 minutes and its
price for the next 45 minutes (`runner_data/`, last 7 days kept, a few MB/day).
Every 6 hours it replays those coins against ~300,000 rule combinations and many
sell settings, learning on the **older 65%** and judging on the **newest 35%**
it never saw. Only if a rule beats the current one on that unseen part does it
message you with **✅ Apply**. `/learn auto on` applies such rules by itself;
`/learn now` runs it immediately; `/learn always on` keeps recording outside
runner mode. The live feed uses ~5 Mbps (~50 GB/day) while it runs; skip
`always on` if your internet has a data cap.

**📒 It learns from its own trades** (`/learn trades`). Every runner trade is
saved (`runner_data/trades.jsonl`) with the coin's stats at entry, the price the
bot saw and the price it really got. Two things come out of it:
- **Real costs.** Replays assume ~5% per trade for fees and slippage. After 5
  live trades the learner uses your wallet's real cost instead (median of the
  last 30 live trades), so the rules it suggests are judged on what trading
  really costs you. Paper trades don't change this.
- **Clue check.** For each clue (fast buyers, top-3 share, near its high,
  whales...), how your trades with a better value did against the rest. A
  report only: a few dozen trades are too few to change the rule safely, so
  rule changes still come from replays of thousands of launches.

Checked and **not** added: pausing after a losing streak. On six live sessions
the next trade after a losing run did no worse than after a winning run, so a
pause would have skipped winners. The daily loss limit still applies.

### 📈 Runner + Momentum (`/set rmomentum 1`)
In runner mode the bot can also buy coins that are pumping **right now** (the
`/focus momentum` filters: pump.fun coins, 5 min pump ≥ 8%, ≥ 50 buys, buy/sell
≥ 1.5, ≥ $50k volume). Momentum trades get their **own quicker exits**, while
runner trades keep theirs (+300% TP):

| Key | Momentum trades | Default |
|---|---|---|
| `mtp` | take profit | 40% |
| `msl` | stop loss | 20% |
| `mtrail` / `mtrailstart` | trailing stop / once up | 15% / 20% |
| `mmaxhold` | max hold | 60 min |

Both share max open positions, buy size and the daily loss limit. Momentum
trades are recorded in the trade journal (`/learn trades`) as "momentum".
Untested on history (DexScreener has no replay), so try it in paper mode first.
Few coins pass the momentum filters, so expect only a few momentum trades a day.

### 👑 KOL copy mode (`/kol`)
Follows wallets you choose (KOLs, traders you trust) and buys pump.fun coins
right after they buy, straight from the chain feed.
- Add wallets: `/kol add WALLET_ADDRESS Name` (find addresses on public KOL
  leaderboards; the bot does not scrape them). `/kol remove Name`.
- `/kol on` / `/kol off`. Works next to any other mode.
- Copies a buy only if it is **fresh** (seen within 15 s, `/set kolfresh`), at
  least **0.3 SOL** (`kolsol`, skips test buys), the price has not already risen
  **30%+** since their buy (`kolchase`, no chasing) and the coin is below 85% of
  its bonding curve (`kolprogress`). `/set kolmin 2` waits for two KOLs.
- **Sells when the KOL you copied sells** (`/set kolsell 0` to use your normal
  TP/SL instead; those still apply either way).
- `/kol` shows each wallet's copy results (trades, average, win rate), so you
  can drop the ones that lose money for you.

Be realistic: this is copy trading, not front-running. The bot only sees a buy
after it lands on chain (1-3 s on a public RPC) and then needs a few seconds to
swap, so you buy after the KOL and usually after the fast copy bots too. Many
KOLs are copied by thousands and sell into that buying. Use a fast RPC
(`MEMEBOT_RPC_URL`), test in paper mode first, and keep only KOLs whose `/kol`
results stay positive. Coins that already left pump.fun's bonding curve
(PumpSwap/Raydium) are not copied.

### 🐦 What's viral on X (J7Tracker)
Uses the [J7Tracker](https://docs.j7tracker.io) live X feed: posts from the
accounts J7 tracks (plus your custom accounts), with any contract addresses in them.
- **Buzz score** per coin: one vote per account, weighted by followers
  (10k followers = 1, 100k = 2, 1M = 3, +0.5 if verified).
- **Narrative match**: a coin whose ticker or name is a word several big accounts
  are posting about right now.
- `/set xmode boost` makes coins with buzz easier to buy: half the volume and buy
  requirements, and no minimum 5m pump. `/set xmode only` buys **only** coins with buzz.
  `/set xminbuzz 2` needs about a 100k-follower account. `/xtrend` shows what's hot.

**Setup** (needs a J7Tracker account, issued via their Discord):
1. On your computer, open a **private/incognito** window and log in at j7tracker.io.
2. Press F12 -> Application (Chrome) / Storage (Firefox) -> Cookies ->
   `https://core.j7tracker.io` -> copy the value of **`__Host-j7_rt`**.
3. Paste it into a file **`j7_refresh_token.txt`** in the bot folder, then close the
   private window **without logging out**.
4. Restart the bot and send `/set xmode boost`.

The bot renews the token by itself and saves each new one to that file. J7 rotates it,
so don't reuse an old copy, and don't use that login in a browser at the same time.

### 📣 pump.fun callouts (official pump.fun Developer API)
The official [pump.fun API](https://docs.pump.fun) streams every new **callout**
(a pump.fun user publicly calling a coin) and ranks callers by how often their
calls go up. The bot adds this to the same social-buzz score as X:
- any caller: 0.5; a caller in the 7-day top 100: 1.5 + bonus for their 2x hit rate
  (30% 2x rate = +1.5); caller who bought at least $50 of the coin: +0.25. One vote per caller.
- `xmode`, `xminbuzz` and `xwindow` apply to X and callouts together; `/xtrend` shows both.

**Setup** (free, approved automatically when you verify your email):
1. Go to developers.pump.fun, sign in with your pump.fun account and apply
   (use case: e.g. "personal trading bot reading callouts").
2. Verify the email code, then **Create key** and copy it (shown once, starts with `pf_live_`).
3. Save it as **`pumpfun_api_key.txt`** in the bot folder (or env `MEMEBOT_PUMPFUN_API_KEY`).
4. Restart the bot and send `/set xmode boost`.

With the same key the bot also uses:
- **Trending** (`/home-feed`): pump.fun's trending coins become extra candidates (checked every 2 min).
- **Smart money** (`/pnl-leaderboard/top-trader-trades`): for coins that already pass
  (or, in boost mode, nearly pass) the filters, it checks what **pump.fun's top-50 PnL traders**
  did in the last `xwindow` minutes. Each one net-buying adds +1 buzz (+1.5 if top 10);
  if 2+ of them are net-selling (and outnumber buyers) the buy is **skipped**. Cached 60 s.

Uses the live stream, one leaderboard page every 30 min, trending every 2 min and a few
smart-money checks (a few thousand requests/day at most; the free limit is 50,000, max 2/s,
which the bot respects). The API is read-only: it can't trade.

## 📈 Trend accounts (practice money)
**The first idea here that held up over years of data, not just over days.** It trades once a day, and mostly
big coins. The [dip caller](#-dip-caller-separate-alert-only-bot) runs two practice accounts of $1,000 with it,
on Hyperliquid's free public prices. It has no way to place real orders. You get one message a day, and
`/trend` shows both accounts.

- **Full version** (for real it would need a futures account)
  - **Trends**: in the 30 most traded coins, it bets on a rise if a coin has been rising over the last 2-8
    weeks, and on a fall if it has been falling. Jumpy coins get less money.
  - **New coins** 🆕: it bets on a fall of every coin listed 4-63 days ago, because most of them sink once the
    hype is over. The same money goes into BTC, ETH and SOL, so a rise of the whole market doesn't hurt.
- **Simple version** (plain coins are enough, any amount): holds BTC, ETH and SOL only while they're rising.
  The rest waits in dollars. All of it waits while the whole market is falling, which means: while Bitcoin is below
  its average price of the last 200 days.

Tested on past prices, after fees, slippage and funding:

| Year | Full version | Simple version | Just holding BTC |
|---|---|---|---|
| 2016 | | +58% | +126% |
| 2017 | | +602% | +1324% |
| 2018 | | -2% | -73% |
| 2019 | | +19% | +94% |
| 2020 | +14% | +143% | +305% |
| 2021 | +26% | +83% | +59% |
| 2022 | +5% | 0% | -64% |
| 2023 | +41% | +79% | +156% |
| 2024 | +22% | +28% | +121% |
| 2025 | +35% | +7% | -6% |
| 2026 | +20% | +10% | -46% |
| **Worst drop on the way** | **-18%** | **-27%** | **-84%** |

Full version: a $1,000 account on Gate.io prices until 2022 (only coins that still exist, funding unknown) and
on KuCoin prices from 2023 (717 coins, including the 208 that were removed later). Simple version: Coinbase
prices, 0.3% per trade.

**Why trust it more than the other ideas?**
- It was built on 2023-2026, and it also made money in the years before and on other exchanges.
- On Hyperliquid's own prices, with the funding really paid there and the coins removed since then, the full version
  made +35% a year since April 2023 (2023 +13%, 2024 +39%, 2025 +54%, 2026 +24%). Its worst drop was 12%.
- It still works when it trades a day late, or when every trade costs three times as much.
- 00:00 UTC is no lucky pick. Traded at each of the 24 hours of the day, the full version always made money: +18% to
  +32% a year since October 2024, +24% on average (+29% at 00:00). The simple version made +50% to +59% since 2016.
- The simple version's rule for falling markets (added on December 24, before its first trade) hardly changed the
  yearly result, but its worst drop was 41% without it. It helped with 100 to 300 days, at every hour, and also with
  the coins that were the most traded ones at the time instead of today's big three.
- Other researchers found that following trends worked in the 20 most traded coins, after fees:
  [Catching Crypto Trends](https://ideas.repec.org/p/chf/rpseri/rp2580.html).

**What to expect**
- Tests look better than real life. Half of these results would already be good.
- It's slow: the full version lost money in about 1 month out of 4, so one month proves nothing. The rule is
  frozen in `memebot/trend.py` since December 24, 2026. Only results after that day count, and it takes about
  a year to be sure.
- In falling markets the simple version waits in dollars, all of 2022 for example. The price for that: it's late when
  a new rise begins (2019, 2021). On the day it started here, it was 100% in dollars.
- The full version needs about $1,000. With $300-500 many bets are smaller than the smallest order ($10), and
  the results got much worse. The simple version works with any amount, but +10% of $50 is still only $5.
- For real, the full version means a futures exchange: borrowed money, and losses if a coin shoots up.
  Hyperliquid isn't open to US residents, and any exchange can be hacked or go bankrupt.

Commands: `/trend`, `/trend off`, `/trend on`, `/trend reset 500` (start again with 500 dollars each).
Without Telegram: `python -m memebot.trend`. The accounts are saved in `trend_account.json`.

## 🟢 Good dips (calls for bigger coins)
**One coin that drops is a coin toss. Many strong coins that drop hard together, in a rising market, usually bounce
within 3 days.** The [dip caller](#-dip-caller-separate-alert-only-bot) looks at about 450 coins once an hour
(KuCoin's free prices):

1. 🌤 **Is the market rising?** Only while Bitcoin is above its average price of the last 200 days. Below it, dips
   lost money, so there are no calls. It tells you when that changes.
2. 🟢 **First half:** at least a third of all strongly rising coins (and at least 5) lost far more in 24 hours than
   they usually move in a day. It names **5 coins to buy in equal parts**, the most traded ones that dropped.
3. 🟢🟢 **Second half:** at least half of them did. This is the stronger call. Sometimes both come at once.
4. ⏰ **3 days later** it tells you to **sell them**.

**With a Solana wallet, SOL itself is the simplest choice**, if the call says that SOL is rising strongly. In tests
that made +6% on average, 7 of 10 won (at random moments +1%). If SOL isn't, better leave it: only 4 of 10 won. The
call also lists which of the dropped coins you can buy there, with their addresses; those made +3% to +4%.

Every call is followed with a practice account of $1,000 (half of it per step), so `/gooddip` shows how the calls
really do.

Tested on KuCoin's prices, bought 1 hour after the call, 0.3% cost per trade:

| Year | First half: calls, average | Second half: calls, average | Account |
|---|---|---|---|
| 2020 | 9, +1.0% | 8, +3.9% | +20% |
| 2021 | 18, +4.0% | 15, +10.5% | +189% |
| 2022 | none (falling market) | none | 0% |
| 2023 | 16, +5.6% | 9, +4.6% | +84% |
| 2024 | 12, +8.2% | 7, +11.5% | +129% |
| 2025 | 14, +1.2% | 7, +3.4% | +20% |
| 2026 | 5, +5.2% | 2, -4.8% | +7% |
| **All** | **74, +4.2%, 69% won** | **48, +6.7%, 69% won** | worst drop **-21%** |

The same kind of coins bought at random moments in rising markets made nothing (+0.3%).

**Why trust it more than the other ideas?**
- It gave about the same result on two other sets of prices. **KuCoin's futures since September 2024, with all the
  coins that were removed later:** first half 22 calls, +4.1%, second half 9 calls, +7.8% (random moments: -0.5%).
  **Coinbase from 2017 to 2019, years never used to build it:** 20 calls, +4.4%, and 19 calls, +5.3% (random
  moments: +2.7% in those good years).
- It doesn't hang on the exact settings: I tried 38 others (limits, number of coins, trading volume, 1 to 7 days
  instead of 3, 100 to 300 days for Bitcoin's average) and every one stayed positive. The harder and wider the
  drop, the stronger the bounce was.
- Every part is needed. The same drop in a falling market lost 2% to 3%, a market crash without the strong coins
  made nothing, and a strong coin that dropped alone was a coin toss. Which of the strong coins you buy matters
  less: the ones that hadn't dropped did about as well.

**What to expect**
- **It's rare, and there are none in falling markets.** The longest wait was over a year (2022). `/gooddip` shows
  how the market is and how close a call is.
- **3 calls in 10 lose**, the worst one lost 16%. 2025 and 2026 were weaker than the years before.
- **The tests are kinder than real life.** I found the rule by looking at these same years, and I added the part about
  Bitcoin's average last, after 2022 and 2026 had lost money without it. Count on clearly less.
- **Be there within 6 hours.** 12 hours late, about half of the bounce is gone.
- **No stop-loss**: at 5% to 15% it made the results worse, at 20% no better. Selling each coin at +3% wins 8 out of
  10, but earns less than half as much.
- The money is only at work on about 1 day in 9, so it fits well with a
  [trend account](#-trend-accounts-practice-money). In tests, with half of the money in each:

  | | A year | Worst drop |
  |---|---|---|
  | Good dips + full version (futures), since 2023 | +42% | -7% |
  | Good dips + simple version (plain coins), since July 2019 | +43% | -15% |
  | The same, but buying only SOL on dips, since September 2021 | +24% | -14% |
  | Just holding BTC, since July 2019 | +22% | -77% |
  | Just holding BTC, since September 2021 | 0% | -77% |

- The rule is frozen in `memebot/gooddip.py` since December 24, 2026. Only calls after that day count as proof, so
  follow them with practice money first.

Commands: `/gooddip`, `/gooddip off`, `/gooddip on`, `/gooddip reset 500` (start again with 500 dollars).
Without Telegram: `python -m memebot.gooddip`. The account is saved in `good_dips.json`.

## 🧩 The plan: all four together
What these results suggest (with practice money first). The [crash trader](#-crash-trader-buys-and-sells-by-itself) can
follow it all by itself:
- **Half of the money** follows the simple [trend account](#-trend-accounts-practice-money): BTC, ETH and SOL, looked at
  once a day.
- **The other half** waits in dollars (USDC) for [quick crashes](#-quick-crashes), [crash calls](#-crash-calls) and
  [good dips](#-good-dips-calls-for-bigger-coins).
- **While the whole market falls** (Bitcoin below its average price of the last 200 days), only the quick crashes are
  bought. Everything else stays in dollars. That is so now, in December 2026.

| In tests, after costs | A year | Worst drop | 2019 (half) | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 | 2026 |
|---|---|---|---|---|---|---|---|---|---|---|
| **The plan**, crash calls with SOL | **+64%** | **-14%** | -10% | +109% | +180% | +18% | +107% | +112% | +26% | +19% |
| The plan, crash calls with the 3 coins that fell hardest | +71% | -14% | -11% | +120% | +182% | +18% | +117% | +125% | +45% | +20% |
| The plan without quick crashes | +53% | -15% | -10% | +72% | +192% | 0% | +98% | +92% | +27% | +10% |
| Only the quick crashes | +42% | -12% | -8% | +79% | +75% | +39% | +33% | +85% | +2% | +28% |
| Just holding BTC | +22% | -77% | -34% | +305% | +59% | -64% | +156% | +121% | -6% | -45% |

Good dips were bought an hour after the call, crash calls in two halves, quick crashes 1 to 10 minutes after the call, and
every dollar was used only once. The worst drop is measured once a day; within a crash the money of the call was down
more for some hours. **Count on clearly less than that:** the rules were found by looking at these same years, it was the
wild ones (2020, 2021, 2023, 2024) that made most of it, and nobody catches every call. 2025 and 2026 are the better
guide.

## ⚡ Quick crashes
**When a big coin crashes within an hour because the whole market falls, many traders are forced to sell at any price.
Part of the fall usually comes back within the next hour or two, in rising markets and often in falling ones, too.** The
[dip caller](#-dip-caller-separate-alert-only-bot) checks eight coins once a minute (KuCoin's free prices): SOL, ETH,
DOGE, ZEC, NEAR, SUI, PEPE and HYPE. All of them swap cheaply on Solana (at most 0.1% there and back for $1,000).

1. 📉 **Is it a crash?** The coin is 10 times its usual hourly move below its highest price of the last hour. In calm
   times that is about -5%, in wild ones -15% or more. `/quick` shows how close each coin is.
2. 🌊 **Does the market fall with it?** Bitcoin by at least 3 of its own usual moves. And if the coin fell 4 times as far
   as the others (the middle one of them) or more, hands off: a coin that crashes alone often has a reason (a hack, a big
   owner who sells everything), and on average nothing came back.
3. 🛒 **Buy it within minutes. The bigger the fall, the more came back, so the more you buy:** an eighth of your money
   after a fall of less than 10%, a quarter after 10% to 15%, half after 15% or more. Pay no more than 1% above the price
   of the call. If it's dearer, wait up to 10 minutes for that price, then leave it.
4. ⬇️ **If it falls much deeper** (14, then 18 usual moves) within the next hour, buy again, by the same sizes.
5. ⏰ **90 minutes after the first call** it tells you to **sell all of it**, win or lose.
6. 🧺 At most three quarters of the money in one coin. If several crash in the same minute, those that fell most go first.
   When all the money is in use, further calls are skipped.

**Have dollars (USDC) ready in your wallet, and swap on [jup.ag](https://jup.ag) in
[Manual mode](https://docs.jup.ag/user-docs/trade/swap/manual-mode), where Jupiter takes no fee.** The swap button inside
the Phantom app takes [0.85% per swap](https://help.phantom.com/hc/en-us/articles/5985106844435-Swap-tokens-in-Phantom),
1.7% there and back: almost half of the average gain. Every call has links that open the right swap, in the browser or on
jup.ag inside the Phantom app. Use them: by name, jup.ag offered a fake "NEAR" that had lost 92% that day.

Tested on 1-minute prices since August 2019, bought by hand 1 to 10 minutes after the call at no more than 1% above it,
0.2% cost (a call = all the purchases of a coin together):

| Year | Days with calls | Calls | In rising markets | In falling markets |
|---|---|---|---|---|
| 2019 (from August) | 5 | 7 | -5.7% (3 calls) | +1.6% (4) |
| 2020 | 10 | 17 | +6.5% (12) | +11.4% (5) |
| 2021 | 15 | 23 | +6.6% (23) | none |
| 2022 | 12 | 28 | none | +3.4% (28) |
| 2023 | 16 | 44 | +2.7% (41) | +0.1% (3) |
| 2024 | 11 | 36 | +7.0% (22) | +3.2% (14) |
| 2025 | 5 | 13 | -0.1% (12) | +1.8% (1) |
| 2026 | 9 | 18 | +6.5% (3) | +3.5% (15) |
| **All** | **83** | **186** | **+4.3%, 80% won, worst -14%** | **+3.7%, 73% won, worst -15%** |

Without the three best days it was still +3.6%. All of that in one account made +42% a year, worst drop -12%. What
decides is how far the coin fell below its high of the last hour:

| Fall | Purchases | Made on average | Won |
|---|---|---|---|
| less than 10% | 98 | +0.6% | 65% |
| 10% to 15% | 80 | +2.8% | 74% |
| 15% or more | 47 | **+10.9%** | **89%** |

**Why trust it?** I found the rule with SOL and ETH, wrote it down, and then tried it on data it had never seen (these
numbers: first, second and third purchase, with the same money each, bought at the moment of the call):
- **Eight other big coins** (XRP, DOGE, ADA, AVAX, LINK, LTC, BNB, DOT): +2.6%, +5.0%, +7.3%. All eight positive, in
  rising and in falling markets.
- **Six more coins** (ZEC, NEAR, SUI, PEPE, HYPE, TRX), looked at last: +2.7%, +5.6%, +6.9%.
- **The years before** (Coinbase, 2016 to July 2019, ETH and LTC): +6.1%, +9.3%, +12.3%.
- **A second exchange:** the same calls at Coinbase's prices made +2.3%, +4.3%, +6.0%, and every year but 2025 (-0.3% for
  the first purchase) was positive there.
- **The sizes** came last. I chose them with 20 other coins, wrote them down, and then compared them on the eight coins
  with four equal quarters: +59% against +49% a year in 2019 to 2021, +31% against +32% in 2022 and 2023, +34% against
  +23% since 2024. At Coinbase, 2016 to July 2019, it was +25% against +24%.
- **Coins picked without hindsight** (the hardest test, made last): on each day since August 2019 the 30 coins with the
  most trading *at that time*, without any coin I had used before. 1,112 purchases of 84 coins on 106 days made +6.3% on
  average after 0.3% costs (+4.5% if every day counts the same), 81% won. Only 2019 (-3.2%) and 2025 (-0.7%) lost. The
  size of the fall decided there, too: less than 10% made +0.7%, 10% to 15% +3.4%, more +10.6%.
- **Being late costs little:** 3 minutes late the account still made +38% a year, 5 minutes late +36%.

**What to expect**
- **In the falling market of 2018 and early 2019 it made nothing** (28 purchases, +0.4% on average). Since then falling
  markets earned less than rising ones.
- **It often gets worse first.** In 1 of 3 calls the coin fell another 5% or more before the sale, in 1 of 6 another
  10%. On October 10, 2025, SUI was down another 77% for some minutes (90 minutes after the call: -17%). So never use
  borrowed money, and no stop-loss: it would sell at the worst moment.
- **Don't skip the next call after a loss.** Within a week after a call that lost more than 5%, the next call of the same
  coin won 14 of 14 times (15 big coins). The panic was only bigger than the first call thought.
- **A coin can collapse.** On June 14, 2022, the coin XCN fell 71% within an hour, and after the purchase another 72%.
  That one coin made the worst drop of the test without hindsight -61%. Since December 28 the rule keeps its hands off
  coins that fall 4 times as far as the others. With that, the same test made **+61% a year instead of +43%, worst drop
  -17%**, and on the eight coins it cost nothing (+41% a year both times). But I found this rule by looking at two
  collapses, and the next one can slip through: one purchase of FTT (15% down when the others were 4% down) would still
  have lost half of its value. So use only money you can lose.
- **It comes in bunches.** On half of the days there was only one call, on a few about ten. Then the money isn't enough
  for all of them, and one bad hour hits all of it at once. In between, months can pass without any call.
- **You'll miss some.** In the crashes since August 2026 the pools on Solana stayed close to the exchange (mostly within
  1% at the call and 0.3% at the sale), but within a minute or two many coins had bounced by 3% to 5%. 12 of the 18
  purchases were possible within the 1% limit, and made +4.7% at the pools' own prices. The other six ran away.
- **All coins but SOL are copies there**, issued by a bridge that could be hacked. SOL, ETH, ZEC and HYPE have big pools.
  DOGE, NEAR, PEPE and above all SUI have small ones, so don't put thousands of dollars into those.
- **The tests are kinder than real life.** I picked these coins knowing that they are big today, left Bitcoin out because
  it did worst, and added the second step last. The rule is frozen in `memebot/quick.py` since December 24, 2026, its
  sizes since December 28. Only calls after that count as proof.

**Too fast for you?** The [crash trader](#-crash-trader-buys-and-sells-by-itself) does it by itself.

The practice account ($1,000) pays real prices: Jupiter's offer for the same swap at that moment. When a
[crash call](#-crash-calls) is open after the 90 minutes, it tells you to keep the coin and sell it with that call. That
made about 1% more in tests.
Commands: `/quick`, `/quick off`, `/quick on`, `/quick reset 500` (start again with 500 dollars).
Without Telegram: `python -m memebot.quick`. The account is saved in `quick_calls.json`.

## 🤖 Crash trader (buys and sells by itself)
A separate program with its own Telegram bot. It follows [the plan](#-the-plan-all-four-together) and does what a person
can't: it buys within seconds, at any hour of the day. **It starts with practice money** ($1,000, at the prices Jupiter
offers at that moment) and uses real money only after you switch it on.

| Its four parts | What it buys | When it sells | With how much |
|---|---|---|---|
| ⚡ [Quick crashes](#-quick-crashes) | the coin that crashed, within seconds | after 90 minutes | an eighth, a quarter or half of the free money: the bigger the fall, the more |
| 💥 [Crash calls](#-crash-calls) | SOL, half at once and half 10 minutes later | 4 hours after the call | up to half |
| 🟢 [Good dips](#-good-dips-calls-for-bigger-coins) | SOL, if it's one of the strongly rising coins | after 3 days | a quarter, or half at a strong call |
| 📈 [Trend](#-trend-accounts-practice-money) | Bitcoin, ETH and SOL while they rise | when they stop rising, it looks once a day | up to half |

No dollar is used twice, and quick crashes come first. **The last three buy only while Bitcoin is above its average price
of the last 200 days.** At the end of December 2026 it's about 27% below, so for now they wait in dollars. `/plan` switches
between all four parts and only the quick crashes.

**Start it**
1. In Telegram, make a third bot with @BotFather (`/newbot`) and copy its token.
2. Double-click `start_trader.bat` and paste the token. (Mac, Linux: put the token into `trader_token.txt`, then
   `python -m memebot.trader`.)
3. Send `/start` to the new bot. `/status` shows how close a crash is.

Leave it on: a PC that sleeps can't buy or sell. The program keeps Windows awake, but not with the lid closed. Run it on
one PC only. Calls are rare, so **once a week it tells you that it's still running**: how close a crash was, how many hours
the PC was off, and the account. If that message stops coming, the program isn't running any more.

**Real money, only if you want that**
1. On the PC, in the Phantom extension of your browser, [add a new account](https://help.phantom.com/hc/en-us/articles/28355310978067-How-to-add-a-new-account-or-wallet-to-Phantom-after-initial-setup)
   just for the trader. Never use your main account or the memebot's.
2. Send it dollars (USDC on Solana) and about 0.05 SOL for the network fees, or 0.2 SOL if you use more than $1,000.
3. In Phantom, open Manage Accounts, the new account,
   [Show Private Key](https://help.phantom.com/articles/how-to-view-your-secret-recovery-phrase-or-private-keys-25334064171795),
   Solana. Copy it into a new file `trader_wallet_key.txt` in the bot's folder: one line, nothing else. A wallet made with
   Google or Apple can't show a key: make a new one with a recovery phrase for this.
   **Whoever has this key has the money.** Never paste it into a chat or upload the file anywhere.
4. Send `/test`. It swaps $2 into SOL and back, for a few cents. If that works, all of it works.
5. Send `/live 100` to let it use at most $100. Then it asks what it may do with it: only quick crashes (from $20), or the
   whole plan (from $50).

**You already use real money with an older version?** Your limit stays, and the three new parts stay off until you send
`/plan on`. Only the sizes of the quick crashes' purchases are new: no longer always a quarter of the money, but more after
big falls and less after small ones.

To get your money back, send `/off`, wait until it holds nothing (`/status`), and move it in Phantom. The trader itself
has no command that sends money anywhere.

| Command | |
|---|---|
| `/status` | how close a crash is, what it holds, the results |
| `/plan` | what the four parts do, and a button for all of them or only quick crashes |
| `/live 100` | real money, at most $100 |
| `/practice` | back to practice money |
| `/test` | swap $2 of real money into SOL and back |
| `/off`, `/on` | buy nothing new, start again. What it holds is still sold on time |
| `/sell` | sell everything now |
| `/reset 1000` | a new practice account |

**What the tests say** (minute prices since September 2021, 0.15% costs for each swap, half a minute late, purchases at
most 1% above the price of the call):

| | A year | Worst drop | 2022 | 2023 | 2024 | 2025 | 2026 |
|---|---|---|---|---|---|---|---|
| 🧩 **The whole plan** | **+59%** | -14% | +38% | +124% | +131% | +16% | +41% |
| ⚡ Only quick crashes | +37% | -11% | +38% | +31% | +82% | +2% | +27% |

Then I let the finished program itself run through these five years, minute by minute. The whole plan made the same (+60% a
year), only quick crashes a little less (+29%).
- **In the middle of a crash it looks much worse.** On October 10, 2025, the plan was 37% below its best for a few minutes,
  with only quick crashes 53%. After the sale it was 13% and 10%. Don't sell by hand at such a moment.
- **Real life costs a little more.** With twice the costs the plan made +54% a year, with a PC that is off for eight
  hours every night +37% to +50%.
- **Expect clearly less.** I found these rules by looking at the same years, and 2023 and 2024 made most of it. Since
  January 2025 the finished program made +24% a year with the whole plan and +8% with only quick crashes.
- **What one year can look like.** I put together 20,000 years from random months of the test. With the whole plan, 1 year
  in 50 lost money, and half of them made between +33% and +89%. If only half of the gain holds up in real life, a
  normal year makes +25%, and 1 in 6 loses. If nothing of it holds up, every second year loses, and 1 in 10 loses 27% or
  more.
- **It doesn't hang on one lucky number.** With an average of 150 or 250 days instead of 200 the plan made nearly the
  same (+58% and +57% a year), without any such condition +49%, with a worst drop of 22%.
- The plan makes about 230 swaps a year, only quick crashes about 65. In many countries each one counts for your taxes.

**Only quick crashes, over all years** (since August 2019): 186 calls on 83 days, **+3.9% per call, 76% won, worst -15%**,
in rising markets +4.2%, in falling ones +3.5%. The account made +40% a year: 2019 (from August) -8%, 2020 +76%, 2021 +73%.

**Do Solana's prices follow?** Those are an exchange's prices, and the trader buys on Solana. So I replayed the calls of
the last 180 days with the real past prices of Solana's pools: 16 calls on five days, 14 of them with known prices. Bought
about 10 seconds after the call, 11 were still within the 1% limit, and **all 11 won: +3.5% on average** after costs, the
worst +1.1%. The same calls at the exchange's prices made +3.6%. It's a good sign, but only a few cases.

**Do seconds matter?** Hardly. I looked at every single trade on Coinbase around 248 calls: 10 seconds after the call the
price was on average the same, after a minute 0.3% lower. But don't be faster than the call: buying before its minute is over
made only +2.0% instead of +3.6%, because the fall usually goes on.

All warnings of the [quick crashes](#-quick-crashes) count here, too: months can pass without a call, a year can bring
nothing, and if a coin collapses, half of the money or more can be gone at once. The whole plan also holds
Bitcoin, ETH and SOL for days or weeks. Only use money you can lose.

**How it takes care of real money**
- **It can't lose track of a swap.** Before a swap is sent, its name on the blockchain is saved. After a power cut or
  without internet, it first looks up what became of it, and only then goes on. In a simulation with thousands of lost
  answers, failed swaps and power cuts, it never bought anything twice and never forgot a coin.
- **It pays no silly prices.** It buys at most 1% above the price of the call, and not at all if the coin is over 10%
  cheaper on Solana than on the exchange (then something is wrong with it there). It doesn't sell more than 3% below the
  exchange price (10% after five minutes), and tells you if that takes long.
- **Safety stop:** when a quarter of your limit is lost since the best moment, it stops buying and tells you. It doesn't
  judge in the middle of a crash, only when those coins are sold. In the tests it was never more than 15%.
- **If the PC was off when a sale was due,** it sells as soon as it's back. In the tests that made no difference on
  average, but it got wilder: the worst drop of the account was 12% on time, 21% one hour late and 25% a day late.
- It always keeps 0.02 SOL for the network fees, if needed from the SOL it bought.
- **Bitcoin on Solana is cbBTC**, Coinbase's token of it, with a big pool (0.2% there and back). If Coinbase or one of the
  bridges behind the other coins had serious trouble, such a token could lose its value.

**Good to know:** I could only test the swaps in simulations, not with real money. So do `/test` first, and start small.
The dip caller announces the same crashes: if you buy those by hand, too, you have the risk twice. [Get a new
version](#get-a-new-version) while no quick crash or crash call is open (`/status`): it can't sell while its window is
closed. Coins of the trend part don't mind a few minutes.

## 💥 Crash calls
**When Bitcoin, ETH and SOL crash together within a few hours, many traders are forced to sell at any price. In a rising
market the price usually springs back within 4 hours.** The [dip caller](#-dip-caller-separate-alert-only-bot) checks
the three coins once a minute (KuCoin's free prices):

1. 📉 **Is it a crash?** All three together, on average: a fall of 10 times their usual hourly move within 1 hour, or
   about 11 times within 2 hours, or 14 times within 4 hours. Right now that would be about -8% in one hour. One coin
   that falls alone doesn't count, however deep it falls.
2. 🌤 **Is the market rising?** Only while Bitcoin is above its average price of the last 200 days. Then it says
   **buy now**. In a falling market it shows the crash only to watch.
3. 🪙 **What to buy?** Choose one way, and stay with it:
   - 1️⃣ **SOL**: the simplest. The swap costs almost nothing (about 0.02% there and back for $1,000).
   - 2️⃣ **Three big Solana coins**: the ones that fell hardest in the last 4 hours, of BONK, WIF, JUP, PENGU, FARTCOIN,
     PUMP, TRUMP, RAY, PYTH, POPCAT, MEW and RENDER (0.1% to 0.7% there and back for $1,000). The message links to
     the right swaps, so you can't catch a fake.
   - 3️⃣ **Three of the 20 most traded coins** on an exchange: again the ones that fell hardest.
4. ✌️ **Buy half at once and half 10 minutes later.** It reminds you. Nobody hits the lowest price, and two purchases
   miss it by less (see below).
5. ⏰ **4 hours after the call** it tells you to **sell everything**.

**Have dollars (USDC) ready in your wallet and be quick:** the bounce starts within minutes.

Tested on 1-minute prices since July 2019, after costs (way 2: 0.6% per call, the others 0.3%). SOL's prices start in
August 2021, before that way 1 bought ETH:

| Year | Calls | 1️⃣ SOL | 3️⃣ The 3 that fell hardest | All 20 most traded |
|---|---|---|---|---|
| 2019 (from July) | 2 | +0.6% | -0.1% | -0.6% |
| 2020 | 8 | +0.8% | +2.8% | +1.6% |
| 2021 | 10 | +8.5% | +12.8% | +8.5% |
| 2022 | none (falling market) | | | |
| 2023 | 9 | +2.3% | +3.8% | +1.5% |
| 2024 | 5 | +6.5% | +10.5% | +6.6% |
| 2025 | 2 | +9.6% | +25.2% | +17.6% |
| 2026 | 2 | +0.6% | +1.7% | +1.4% |
| **All** | **38** | **+4.4%, 79% won** | **+7.7%, 92% won** | **+4.8%, 89% won** |
| All the money in each call | | +23% a year | +44% a year | +26% a year |

2️⃣ There were only 8 calls with enough trading in three of the big Solana coins (since February 2024). All 8 won, +12%
on average. That's too few to be sure, and the list holds the coins that are still big today, which flatters it.

SOL bought at random moments in rising markets lost 0.2% in 4 hours, which is just the cost.

**Why in two halves?** On October 10, 2025, the three coins fell another 60% to 80% within minutes after the call, and
most of it was back soon after. All bought within a minute, that call lost 15%; in two halves it made +39%. Over all
calls both make about the same, but the worst call is far better:

| Bought | 1️⃣ SOL | worst call | 3️⃣ The 3 that fell hardest | worst call |
|---|---|---|---|---|
| **half after 1 minute, half after 10** | **+4.4%, 79% won** | **-4%** | **+7.7%, 92% won** | **-2%** |
| all after 1 minute | +5.1%, 82% won | -5% | +7.7%, 89% won | -15% |
| all after 5 minutes | +4.2%, 74% won | -2% | +7.1%, 87% won | -2% |
| all after 20 minutes | +3.5%, 63% won | -2% | +5.9%, 79% won | -4% |

**Why trust it more than the other ideas?**
- **It passed the honest exam.** After the rule was frozen, I tried it on the years before, which it had never seen:
  July 2016 to June 2019, with Coinbase's prices, buying ETH. The 26 crashes in rising markets (none in 2018) made:

  | Years it had never seen | Calls | In two halves | All after 5 minutes |
  |---|---|---|---|
  | 2016 (from July) | 2 | -4.5% | -4.3% |
  | 2017 | 17 | +5.3% | +6.4% |
  | 2019 (until June) | 7 | +1.3% | +1.9% |
  | **All** | **26** | **+3.5%, 69% won** | **+4.4%, 65% won** |

- **Every coin did it.** The same 38 calls, 5 minutes late: ETH +2.8%, SOL +3.6%, XRP +4.1%, LINK +5.0%, ADA +5.2%,
  AVAX +5.3%, DOGE +7.1%.
- **The harder a coin fell, the more it sprang back.** Of the 20 most traded coins, the three that fell least made +2.0%,
  the three that fell most +7.7%. It was the same with 10, 15, 30 or 40 coins to choose from (+7.0% to +8.1%), and
  without the best three calls (+5.8%, 91% won).
- **A second exchange agrees.** With Coinbase's own prices, in the 30 calls with enough coins there, the three that fell
  hardest made +6.3% (93% won) and SOL or ETH +4.4% (77% won).
- **SOL has the same prices on Solana.** In the latest crashes the big SOL pool was within 1% of the exchange. The other
  Solana coins (way 2) were mostly within 1% too, but only 5 minutes after the call: in the first minute of the crash on
  August 22, 2026 they were still about 5% dearer in the pools. So way 2 may well earn less than the test says.
- **It doesn't hang on the exact settings.** 15 other versions (1, 2, 4 or 8 hours, other limits, one coin instead of
  three) made +2.3% to +6.9%, and selling after 1, 2, 8, 12, 24 or 72 hours was positive too. If you miss the time to
  sell, later that day was about as good.
- **The deeper the crash, the stronger the bounce:** with SOL, 30% beyond the limit, +7.5% and 17 of 19 won.

**What to expect**
- **It's rare:** about 5 calls a year, none in 2022, at any hour of the day or night. The dip caller must be running at
  that moment, so [keep the computer awake](#run-247-on-your-own-computer).
- **It often gets worse first.** In 1 of 5 crashes it fell another 8% or more after the call, three times by more than
  20% (4 hours after the call, those three stood at -8%, -1% and +9%). Stop-losses of 3% to 8% took away almost the
  whole gain, so only use money that can sit through that, and never borrowed money.
- **Some calls lose a lot.** The worst of all 64 lost 13% (January 2017), the second worst 9%. A single coin can lose far
  more than SOL.
- **In falling markets it made about nothing:** 18 crashes since 2019, +0.6% on average over 7 coins, half of them won,
  and +0.3% in the 10 before that. SOL alone made +2%, and so did the coins that fell hardest, which may well be luck.
  So these are only shown and scored, to see whether it holds up.
- **The tests are kinder than real life.** I found the rule, the coins and the two halves by looking at the years since
  2019. Wild years (2017, 2021) did a good part of the work, and 64 calls are not many. It's all frozen in
  `memebot/crash.py` since December 24, 2026. Only calls after that day count as proof.

Three practice accounts of $1,000, one for each way, follow every call: `/crash` shows them, and how close the next one
is.
Commands: `/crash`, `/crash off`, `/crash on`, `/crash reset 500` (start again with 500 dollars).
Without Telegram: `python -m memebot.crash`. The account is saved in `crash_calls.json`.

## 🪙 Token sales (young idea)
**A new project sells its coins to everybody at one price. When people want to pay in much more than it needs, that
price was too low, and most of these coins jumped when trading started.** Every 10 minutes the
[dip caller](#-dip-caller-separate-alert-only-bot) reads all sales of MetaDAO's launchpad from the blockchain. They run on
metadao.fi (projects MetaDAO picked) and on backable.biz (anybody can start one; its name was Futardio until October
2026).

How such a sale works ([the program](https://github.com/metaDAOproject/programs/tree/develop/programs/v07_launchpad)):
- The project names the least it needs, in dollars (USDC). For 1 to 7 days everybody can pay in, and **nobody can take
  the money back before the end**.
- Less than the least came in: everybody gets everything back.
- More came in: only a part is accepted. The more you pay in and the earlier, the more of it. The rest comes back.
- The accepted dollars buy 10 million coins, all at one price, and trading starts at just that price. A fifth of the
  money goes into the trading pool, the rest into a treasury that pays the team a fixed sum a month.

The rule:
1. 📣 **Call** when people have paid in 3 times the least. At least 20 people, and still the least without the three
   biggest, because a team could pay into its own sale.
2. 💵 **Pay in by hand**, at most the part of your money the call names. Then no more than about a tenth of it ends up
   in the coin.
3. ⏰ **Sell 24 hours after trading started**, win or lose. It tells you when.

All sales since October 2025, sold 24 hours after trading started:

| People paid in | Sales | Average | Middle | Went up |
|---|---|---|---|---|
| at least 3 times the least | 24 | +70% | +44% | 17 of 24 |
| less than that | 10 | +63% (-16% without one small coin that made +772%) | -19% | 2 of 10 |

For the last 16 of the 24 the blockchain shows who paid in when, so I could test the rule the way a person would have done
it with $1,000: 12 won, **+1.8% of all the money per sale on average**, the worst -4.8%. From March to November 2026
$1,000 became $1,300, while Bitcoin ended where it began. Two of the 16 sales made most of that; without them it was +0.5%
per sale.

**What to expect**
- **Only a small part of the money works.** Of $1,000, between $2 and $73 bought coins. The rest was locked for 1 to 7
  days and came back. So use only dollars you don't need for [quick crashes](#-quick-crashes) in that time.
- **16 sales on one launchpad are few.** I tried three forms of the rule on the same sales and kept this one. Only sales
  that start after December 24, 2026 count as proof (`memebot/sales.py` is frozen since then).
- **It's an idea for small money.** With $5,000 it was +1.4% per sale, with $20,000 +0.7%: the pools are small.
- **Don't buy the coin when trading starts.** That's too late: 5 minutes after the start, only 1 in 3 still went up within
  the next 24 hours, and the middle one lost 15%. The gain belongs to those who paid in. Selling earlier than 24 hours
  didn't help either.
- **A coin can crash at once.** The worst lost 72% in a day. With 2 times the least instead of 3, one more loss would
  have taken 15% of all the money.
- **MetaDAO has the last word** on how much is accepted and how it's shared. In those 16 sales everybody who paid in $50
  to $5,000 got something.
- **Nobody checks the teams for you.** On backable.biz anybody can start a sale. The program that holds the money could
  have a mistake, too.
- **Read the site's rules first.** People from some countries may not be allowed to join. I couldn't check that from here.

It isn't a new idea: [a study of the token sales of 2017 and 2018](https://papers.ssrn.com/abstract=3182169) found that they
were sold too cheaply on average, too.

The practice account ($1,000) gets what a normal person who paid in at the same moment got, and sells at Jupiter's real
offer. Commands: `/sales`, `/sales off`, `/sales on`, `/sales reset 500` (start again with 500 dollars).
Without Telegram: `python -m memebot.sales`. The account is saved in `token_sales.json`.

## 📉 Dip caller (separate alert-only bot)
A second, separate Telegram bot that **only sends alerts, it never buys or sells**.
- ⚡ [Quick crashes](#-quick-crashes), 💥 [crash calls](#-crash-calls) and
  🟢 [good dips](#-good-dips-calls-for-bigger-coins): the best tested calls here
- 🎓 Graduation calls and 📉 small-coin dips: pump.fun coins **after they graduate to PumpSwap** (straight from
  the chain, free RPC). Tests: about zero, or a loss
- 📈 The practice [trend accounts](#-trend-accounts-practice-money), one message a day
- 🪙 [Token sales](#-token-sales-young-idea): the youngest idea, one or two calls a month
- 🔎 [Trap check](#-trap-check): send it a coin's address, and it tells you if the coin looks like a trap

### 🔎 Trap check
**Send the dip caller a coin's address, a link to the coin (DexScreener, pump.fun, Jupiter), or forward a post that holds
one.** Within seconds it answers with 🚨 trap, ⚠️ careful or ✅ no sign of a trap, and says why. (Without your own RPC node an
old coin can take half a minute.) `/check ADDRESS` does the same, and without Telegram there is
`python -m memebot.trapcheck ADDRESS`. It looks for three signs:
1. **Who bought it first?** A normal coin gets hundreds of purchases on pump.fun before it moves to PumpSwap. A trap was
   created, bought out by its maker alone and moved within seconds, nearly always within one. The blockchain keeps that
   forever. (Only what happened before the move counts: the biggest traps get hundreds of transactions right after it.)
   If more transactions than that bought it up within 15 seconds, those were programs, and you get a ⚠️.
2. **Does the chart climb in a straight line?** 11 of the last 12 hours up, none down by more than 1%, at least +3%
   together. Normal coins do that in about 1 of 1,000 hours, traps that are older than 12 hours in 6 of 10.
3. **Do many of the biggest holders own nearly the same amount?** That's typical of wallets that all belong to one
   person. [RugCheck](https://rugcheck.xyz) saw it in all 17 big traps that were trading on December 30, 2026, and in
   none of 100 normal coins.

How good are they? In 349 busy coins from 100 random hours of July to December 2026, bought then and held for a week:

| | Coins | Lost more than 90% | Average |
|---|---|---|---|
| Bought out by their maker, younger than 10 days | 258 | **95%** | -95% |
| Climbing in a straight line | 68 | **96%** | -95% |
| Neither of the two | 81 | 26% | -23% |

**✅ doesn't mean "buy".** It only means that these three signs are missing. A coin can still crash because its maker or a
few big holders sell. A coin that is still on pump.fun can't be checked yet. If a coin that was bought out by its maker
still lives after 10 days, you only get a ⚠️: there were just 10 of those, and 2 of them lost more than 90%.

The memebot asks the first question, too, before it buys a coin that has left pump.fun (`skip_maker_owned` in
`config.toml`). RugCheck's score already kept it out of the big traps, but not out of the small ones. Of 175 busy coins
younger than 3 days and worth less than $20 million, 146 belonged to their maker. With the memebot's usual exits those
lost 20% per purchase after costs, the others 5.5%. The dip caller's own calls for pump.fun coins and the graduation mode
leave out such coins, too.

### 🎓 Graduation calls
For about 5 minutes after a coin graduates, pump.fun's own "boost" money (about 17.6 SOL)
keeps buying it. Coins with **real demand** usually climb during those minutes and then
collapse: half of them are down 42% by minute 10 and 85% by minute 15. So:
1. **20 seconds after graduation** the bot scores the coin on six clues: many different wallets
   buying in the first 2 seconds, few tiny trades, normal trade sizes, few same-size bot trades,
   no single big buyer, no small group of big buyers. The best fifth gets a call. A coin that its maker
   bought alone never does (see [trap check](#-trap-check): 4 of 205 picks were such coins, -22% on average).
2. **Buy within 30 seconds or skip it.**
3. **Sell when the bot says SELL NOW**: at +30%, or 4:15 after graduation no matter what.

`/grads` shows the scorecard. It assumes you buy 15 s after the call and sell 10 s after the alert,
with fees and slippage taken off, and it also follows every coin it skipped, so you can see
whether the calls really beat the rest. `/grads off` stops these calls.

**🧪 Test calls: don't use real money on them yet.** On 510 recorded graduations (Dec 11-23, 2026)
the 104 calls averaged +10% after fees with 75% winners, and the skipped coins averaged -3%. But:
- the rule was built on those same coins, and **the first 106 new coins averaged -2%**
- **it does not win every day**: on Dec 11 the 11 calls lost 21% on average, while Dec 21, 22 and
  23 averaged +10%, +11% and +21%
- about 1 call in 10 crashed 50% or more before the sell alert

The rule is frozen in `memebot/grad_rule.json`; only new coins count as proof. Every call says it's a
test until your own scorecard has 100 finished calls that average clearly above zero.

### 📉 Small-coin dip calls
**Watch only: replayed on past coins, these lost about 5% each after fees.** `/dips off` stops them.
A dip is called when a coin that ran up has pulled back and buyers are coming back:
- it graduated at least 10 min ago and ran to at least 1.5x its graduation market cap
- it's now 35-70% below its high, and bouncing at least 5% off the low
- in the last 3 min: at least 6 different **real** buyers and more real SOL in than out
- **fake volume is ignored**: wallets that buy AND sell (wash trading / volume bots), dust buys
  under 0.05 SOL, and lots of same-size bot trades don't count; if over 40% of the volume is
  fake, no call (`/set maxfake 100` turns this off, `/set minbuy 0.1` raises the dust limit)
- at least 40 SOL in the pool
- its maker didn't buy the whole coin alone ([trap check](#-trap-check)): 3 of the 32 coins that were called in a week of
  practice were such coins. If the blockchain doesn't answer, the call says so

Every call is **scored**: a win if it goes +20% before -20% (within 60 min). You get a
follow-up after 15 min and when it's scored, and `/stats` shows the running scorecard.
Trust the scorecard, not the alert.

*Prices were wrong before Dec 23, 2026:* PumpSwap adds a hidden "virtual" reserve to graduated
coins and the bot ignored it, so dips and bounces looked bigger than they were. That's fixed, and
calls made with the old prices no longer count in the scorecard.

**Setup (Windows):**
1. In Telegram open **@BotFather**, send `/newbot`, and copy the token. It must be a
   **new** bot, not the memebot one (Telegram lets only one program read a bot's messages).
2. Double-click **`start_dipcaller.bat`** and paste the new token when asked
   (saved in `dipcaller_token.txt`, git-ignored).
3. Open your new bot in Telegram and send `/start`.

Other systems: put the token in `dipcaller_token.txt` (or env `MEMEBOT_DIPCALLER_TOKEN`)
and run `python -m memebot.dipcaller`. It can run at the same time as memebot.
It only sees coins that graduate while it's running: roughly 8-14 an hour, so expect about
2 graduation calls an hour.

**Disconnecting every few seconds** ("Invalid close opcode 1006")? That's the free public
RPC cutting the stream. Get a free RPC (no card) at **helius.dev**: sign up, copy your
**Mainnet RPC URL** (`https://mainnet.helius-rpc.com/?api-key=...`), and save it as
**`rpc_url.txt`** in the bot folder (one line, git-ignored). Restart; both bots use it.

**Automatic backup:** if your RPC times out or rate-limits you ("429 Too Many Requests",
common on the free Helius plan when both bots share one key), or drops 3 times in 2 min,
both bots switch by themselves to the free public Solana RPC and try yours again after
10 min. `/status` shows which one is in use ("via ... (backup)").

Commands: `/check ADDRESS`, `/status`, `/crash`, `/gooddip`, `/trend`, `/grads`, `/dips`, `/stats`, `/rules`,
`/set NAME VALUE` (e.g. `/set dipmin 40`;
names: minage, run, dipmin, dipmax, bounce, buyers, window, liq, minbuy, maxfake, cooldown), `/pause`, `/resume`.

## 💱 Arbitrage finder (separate alert-only bot)
Looks for coins that cost less on one exchange than buyers pay on another: buy here, send the coins over, sell there. It
compares all prices of **KuCoin, Gate, Bitget and HTX** every 20 seconds. **It only tells you and never trades.** It
follows each call with practice money, so you see what would have come out of it.

**Start it**
1. In Telegram, make a bot of its own with @BotFather (`/newbot`) and copy its token.
2. Double-click `start_arbitrage.bat` and paste the token. (Mac, Linux: put the token into `arbitrage_token.txt`, then
   `python -m memebot.arbitrage`.) No exchange account or key is needed.
3. Send `/start` to the new bot, wait a minute, then try `/now`.

| Command | |
|---|---|
| `/now` | the gaps of this moment, how long they have been open, and why most of them aren't real |
| `/status` | what it does, and how the practice money did |
| `/money 500` | work with at most $500 for each trade (at first $200) |
| `/least 0.5` | call from so many percent after all costs (at first 0.5%, and at least $1) |
| `/use kucoin gate` | only the exchanges where you have an account, `/use all` for all |
| `/off`, `/on` | no new calls, start again |
| `/reset 1000` | a new practice account |

**Most gaps aren't real.** At any moment on December 30, 2026, about 200 coins seemed to cost at least 1% less on one of
the four exchanges than on another. So each gap has to pass these questions first:

| Question | Of 200 gaps above 1% |
|---|---|
| Is it the same coin? Many share a name. It compares the coin's address on the blockchain, and the network | about 80 aren't, or nobody can tell |
| Can it be sent and received right now? Many gaps are only there because that is switched off | about 65 can't |
| Does anybody trade it on both sides ($10,000 a day), is the gap below 30%, and is there enough for sale to be worth it after all fees? | nearly all of the other 55 fail here |

The fees it counts: both trades (0.1% to 0.3% each, as a new customer pays), sending the coin, a tax that some coins take
from each transfer, and bringing the dollars back. Gate doesn't publish its fee for sending, so there it takes the
highest one of the others. Its price list says 0.2% for a trade and its fee page 0.1%; the finder counts 0.2%.

**What is left is small, and about nothing after the transfer.** I let it run for one hour in the afternoon of
December 30, 2026, with at most $200 for each trade:

| | |
|---|---|
| Calls | 13 |
| Gone a minute later, before a person could buy | 5 |
| Bought, sent and sold | 8, of which 5 won |
| Hoped for at the purchase | +$10.64 |
| **What came out** | **+$2.03, or +0.1% per trade** |

One hour is far too short to prove anything, but it shows where the money goes: the gap closes while the coins are on the
way. A second recording in the same hour had 59 gaps that were real after all costs, most of them for a few cents. After
one minute only 19 were still open. So use it to learn and to watch, **not as a proven way to earn**, and let the practice
account run for some weeks first.

**What didn't work at all**
- **Loops within one exchange** (dollars into Bitcoin, Bitcoin into another coin, that one back into dollars): in that
  hour I worked out 2,021 of them with the real offers on seven exchanges. Not one paid.
- **Big coins between exchanges:** the best prices of seven exchanges for Bitcoin, ETH, SOL, XRP and DOGE were usually
  0.04% to 0.2% apart. Two trades cost at least 0.2%. Fast bots take everything above that.

⚠️ **Before you use real money**
- **The gap can close while your coins are on the way.** They take 5 to 45 minutes, and then you own a small coin that
  may be falling.
- **The buyers can be gone, too.** In the recording, $500 of BANANA should have brought $1. When it arrived on HTX, the
  price was only a little lower, but so few buyers were left that selling all of it at once would have lost $211. Look at
  the offers before you sell, and sell in small parts.
- **A gap that stays open for hours often has a reason that isn't public:** the exchange is slow with this coin, or checks
  each transfer. Otherwise somebody would have taken it. Send a small amount first.
- Exchanges can hold your money for days to check who you are, most of all after your first big transfer.
- **Not every exchange takes customers from your country.** KuCoin and Bitget, for example, aren't open to people in the
  USA and Canada, and the rules in Europe changed in 2026. Look at their terms first.
- In many countries each trade counts for your taxes.
- It loads about 2.5 GB a day, so don't run it on a mobile connection.

## 🧠 Thesis on every buy
Each BUY message in Telegram now includes a short thesis: the idea, the signals that fired,
safety check, main risk, exit plan and an honest track-record line. Below it is a
**copy-ready post** (tap to copy) with a disclosure that your bot holds the coin, in case you
want to post a call yourself. The bot never posts anything publicly. Graduation-mode buys come without
a post: the bot sells within 4 minutes, so your readers would be buying what you are selling.

## Live mode (real money)
1. Create a **new, separate wallet** in Phantom just for the bot (never your main wallet).
   Send it only what you can afford to lose, e.g. 0.3-0.5 SOL.
2. Phantom: Settings -> Manage Accounts -> (bot account) -> Show Private Key -> copy.
3. In the bot folder create **`wallet_key.txt`** and paste the key into it (one line, nothing else).
   It is git-ignored. Never share it, upload it, or paste it into chats.
4. In `config.toml` set `mode = "live"` and start small: `position_size_sol = 0.05`.
5. Start with `start_windows.bat` / `./start_mac_linux.sh`. Telegram shows each real trade with a Solscan link.

To go back to simulated trading set `mode = "paper"`. To stop instantly: `/closeall` in Telegram, then close the bot.

**Your locked deposits.** Solana keeps a small deposit in every token account: 0.00077 SOL per
pump.fun coin (December 2026), which is 1.5% of a 0.05 SOL trade. Selling a coin does not give it
back, so it stayed locked for every coin the bot traded. The bot now closes the emptied accounts of
coins it sold (all in one cheap transaction, when it holds nothing) and the SOL returns to your wallet.
`/reclaim` shows what is still locked in the whole wallet and gets it back with one tap. Only empty accounts are
closed, nothing is sold. Turn the automatic part off with `reclaim_deposits = false` under `[execution]`.

Optional: a free RPC key from Helius (`MEMEBOT_RPC_URL`) is faster and more reliable than the public RPC.

## Layout
| file | role |
|---|---|
| `dexscreener.py` | token discovery + pair stats |
| `safety.py` | RugCheck, and who bought the coin first (fails closed) |
| `trapcheck.py` | the dip caller's trap check |
| `strategy.py` | entry filters / exit rules (pure, tested) |
| `executor.py` | paper fills or Jupiter swaps + RPC |
| `reclaim.py` | closes empty token accounts, returns their deposits |
| `gradmode.py`, `gradcalls.py` | graduation mode and the rule it trades |
| `dipcaller.py` | the separate alert-only bot |
| `quick.py`, `crash.py`, `gooddip.py` | quick crashes, crash calls and good-dip calls (practice money) |
| `sales.py` | token-sale calls (practice money) |
| `trend.py` | trend accounts (practice money) |
| `trader.py`, `parts.py`, `jupiter.py` | the crash trader, its four parts, and its swaps (practice or real money) |
| `arbitrage.py`, `exchanges.py` | the arbitrage finder (alerts and practice money), and the prices it reads |
| `portfolio.py` | positions, PnL, daily loss limit, JSON state |
| `telegram.py` | alerts + remote commands |
| `bot.py` | main loop |

## Run 24/7 on a server
**Docker** (simplest):
```bash
cp .env.example .env              # fill in your Telegram token / chat id
cp config.example.toml data/config.toml
docker compose up -d --build
docker compose logs -f            # watch logs
docker compose down               # stop (state is saved in data/)
```
**systemd** (no Docker): copy the project to `/opt/memebot`, create
`.venv` with `pip install -r requirements.txt`, put secrets in `/opt/memebot/.env`,
then follow the comments in `deploy/memebot.service`.

Both restart the bot automatically if it crashes or the server reboots.

## Run 24/7 on your own computer
1. Install Python from https://python.org (Windows: tick **"Add Python to PATH"**).
2. Download this repo (green **Code** button → **Download ZIP**, then unzip it).
3. Start it:
   - **Windows:** double-click `start_windows.bat`
   - **Mac/Linux:** run `./start_mac_linux.sh` in a terminal
4. Paste your BotFather token when asked (asked only the first time).
5. Send `/start` to your bot in Telegram.

Keep the computer awake. On Windows: Settings → System → Power → Sleep = **Never**.
On a Mac: System Settings → Energy → **Prevent automatic sleeping**.

### Get a new version
1. Close the windows of all bots.
2. Double-click `update.bat` (Mac, Linux: `python -m memebot.update`). It brings the newest version from GitHub into your
   folder. **Your tokens, keys, settings and results stay.** What it replaces is kept in `before_update.zip`.
3. Start your bots again.

No `update.bat` in your folder yet? Do it by hand once: download the ZIP, open it, and copy everything from inside its
folder `TheGodScalper-main` into your old folder ("Replace the files"). Your own files aren't in the ZIP, so they stay, too.

## Run on an Android phone (free, no server)
1. Install **Termux** from F-Droid (the Play Store version is outdated).
2. In Termux:
   ```bash
   pkg update && pkg install -y python git
   git clone https://github.com/MrNINE-Bot/TheGodScalper.git && cd TheGodScalper
   pip install requests
   cp config.example.toml config.toml
   export MEMEBOT_TELEGRAM_TOKEN=<token from BotFather>
   termux-wake-lock          # keep running with the screen off
   python -m memebot
   ```
3. Send `/start` to your bot in Telegram.

The bot only runs while the phone is on, online and Termux is open. Use a server for 24/7.

## Risks
Most memecoins go to zero. Rugs, honeypots, sandwich/MEV bots and slippage
will eat edge that looks good on paper. Paper results overstate live results.
Run paper mode for a while before risking anything. Nothing here is financial advice.

## Troubleshooting
- **"DLL load failed ... An Application Control policy has blocked this file"** (Windows):
  Windows Smart App Control / Application Control blocks unsigned compiled add-ons.
  The bot no longer needs any for trading: wallet keys and transaction signing are
  plain Python (`memebot/solkeys.py`). Download the latest version and start it again.
  If numpy is also blocked, everything still runs except `/learn`.
