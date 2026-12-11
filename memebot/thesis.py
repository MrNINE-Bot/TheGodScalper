"""A short, honest thesis for every buy: why, risks, exit plan, plus a copy-ready post.

Sent privately to your Telegram. Nothing is posted anywhere by the bot; the copy text
is there so you can post it yourself if you decide to (with the disclosure kept in).
"""
from __future__ import annotations

import html

IDEA = {
    "runner": "brand-new launch that looks like past runners: fast real buyers, spread-out holders",
    "momentum": "coin already moving up with volume and more buys than sells",
    "kol": "wallets you follow just bought it",
    "": "passed the coin filters",
}
RISK = {
    "runner": "most new launches die within minutes; fast bots sell into the first buyers",
    "momentum": "buying after a pump: it can reverse hard",
    "kol": "the KOL may be selling to followers; copying is always late",
    "": "memecoins can drop to zero fast",
}


def esc(s) -> str:
    return html.escape(str(s or ""), quote=False)


def _signals(why: str) -> list[str]:
    parts = [p.strip() for p in why.replace("\n", " | ").split("|")]
    out = []
    for p in parts:
        for lead in ("🏃 runner pattern:", "📈 momentum:", "👑", "🔥"):
            if p.startswith(lead):
                p = p[len(lead):].strip()
        if p and not p.startswith("score"):
            out.append(p)
    return out[:8]


def build(symbol: str, token: str, why: str, safety: str, risk, source: str, mode: str) -> tuple[str, str]:
    """Returns (private Telegram text, copy-ready post)."""
    kind = source if source in IDEA and source else ("kol" if "KOL" in why or "👑" in why else "")
    sig = _signals(why)
    plan = (f"take profit +{risk.take_profit_pct:.0f}%, stop -{risk.stop_loss_pct:.0f}%, "
            f"trailing {risk.trailing_stop_pct:.0f}% once up {risk.trailing_activate_pct:.0f}%, "
            f"out within {risk.max_hold_min:.0f} min")
    private = (
        f"🧠 <b>Thesis ${esc(symbol)}</b>\n"
        f"<b>Idea:</b> {esc(IDEA[kind])}\n"
        f"<b>Signals:</b>\n" + "".join(f"• {esc(s)}\n" for s in sig) +
        f"<b>Safety:</b> {esc(safety)}\n"
        f"<b>Risk:</b> {esc(RISK[kind])}\n"
        f"<b>Plan:</b> {esc(plan)}\n"
        f"<b>Track record:</b> backtests of this strategy are negative lately; "
        f"{'this is a paper trade' if mode != 'live' else 'real SOL at risk'}"
    )
    post = (f"${symbol}: {IDEA[kind]}. "
            f"Signals: {'; '.join(sig[:4]) or 'filters passed'}. "
            f"Plan: TP +{risk.take_profit_pct:.0f}%, SL -{risk.stop_loss_pct:.0f}%. "
            f"Disclosure: my bot bought this{' (paper trade)' if mode != 'live' else ''}. "
            f"High risk, not financial advice. CA: {token}")
    return private, post
