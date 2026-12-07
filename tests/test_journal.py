from memebot.journal import TradeJournal
from memebot.learner import FEATS, Dataset, simulate


def feats(**kw):
    base = dict(zip(FEATS, [50, 10, 0.1, 0, 0, 0, 0.1, 10, 0.3, 5, 0.2, 0, 5, 1, 5]))
    base.update(kw)
    return [base[k] for k in FEATS]


def test_journal_records_and_measures_costs(tmp_path):
    j = TradeJournal(tmp_path)
    assert j.cost_pct() == (5.0, 0)
    for i in range(6):
        j.opened(f"m{i}", "X", 1.0, 1.05, 0.1, True, feats(), FEATS, "why")
        # price doubled on the chart, the bot got +80% after fees and slippage
        rec = j.closed(f"m{i}", 2.0, 1.9, 0.18, "tp")
        assert rec["chart_pct"] == 100 and rec["real_pct"] == 80 and rec["cost_pct"] == 20
    cost, n = j.cost_pct()
    assert (cost, n) == (20, 6)
    assert "real cost 20.0%" in j.summary()
    # open trades survive a restart; unknown sells are ignored
    j.opened("held", "H", 1.0, 1.0, 0.1, False, feats(), FEATS)
    j2 = TradeJournal(tmp_path)
    assert "held" in j2.open and j2.closed("nope", 1, 1, 0.1, "x") is None
    j2.forget("held")
    assert TradeJournal(tmp_path).open == {}


def test_paper_trades_do_not_set_costs(tmp_path):
    j = TradeJournal(tmp_path)
    for i in range(8):
        j.opened(f"p{i}", "P", 1.0, 1.0, 0.1, False, feats(), FEATS)
        j.closed(f"p{i}", 1.0, 1.0, 0.05, "sl")
    assert j.cost_pct() == (5.0, 0)


def test_clue_report(tmp_path):
    j = TradeJournal(tmp_path)
    for i in range(12):
        fast = i % 2 == 0
        j.opened(f"c{i}", "C", 1.0, 1.0, 0.1, False, feats(speed10=3 if fast else 9), FEATS)
        j.closed(f"c{i}", 1.0, 1.0, 0.2 if fast else 0.07, "x")   # fast coins won
    txt = j.report()
    assert "✅ 10 buyers fast: +100% (n=6) vs -30% (n=6)" in txt


def test_learner_uses_measured_cost():
    up = [(0, 0), (3, 10), (4, 60)]
    ex = (100, 30, 20, 60, 30)
    assert simulate(up, 3.0, ex) == 95 and simulate(up, 3.0, ex, cost=20) == 80
    rec = {"snaps": {"3": feats()}, "path": up, "created": 0}
    assert Dataset([rec], cost=20).cost == 20
