"""v1.85 CAPITAL GUARD — ₹10,000 is the whole business, so every rupee is counted and every bet is sized.

One cash view from:
  • the CASH tab: what you type — /seed, /spend, /earn, /withdraw, /close (samples, stock bought from a Decision Card,
    tools, ads, travel …)
  • what the machine already knows — audit fees received (AUDITS.paid_inr), affiliate earnings (MONEY), lots bought
    and sold (LOTS) — so nothing is typed twice.

Rules (the reverse logic of a small fund: the way to lose ₹10,000 is one confident bet):
  MAX BET     one stock or lot bet ≤ 30% of cash
  RESERVE     20% of the seed is never spent on stock or lots
  OPEN BETS   at most 2 at a time — finish one before starting a third
  FREEZE      net realised losses on finished bets ≥ 40% of the seed → stock and lot buying stops; services (audits, radars, lot checks,
              affiliate) carry on. Unfreezing is a deliberate act: /seed again with fresh money.
"""
import re
from datetime import date

import pandas as pd

CASH_COLS = ["date", "kind", "lane", "ref", "amount", "note"]
KINDS = ("seed", "spend", "earn", "withdraw", "close")
BET_LANES = ("stock", "lot", "sample")
LANES = BET_LANES + ("audit", "radar", "lotcheck", "affiliate", "tools", "ads", "travel", "other")
RULES = {"bet_share": 0.30, "reserve_share": 0.20, "max_open": 2, "stop_loss": 0.40}


def _f(v):
    try:
        x = float(str(v).replace(",", "").replace("₹", "").strip())
        return None if x != x else x
    except (TypeError, ValueError):
        return None


def frame(df):
    if df is None or getattr(df, "empty", True):
        return pd.DataFrame(columns=CASH_COLS)
    df = df.copy().astype(str)
    for c in CASH_COLS:
        if c not in df:
            df[c] = ""
    return df[CASH_COLS].replace({"nan": "", "None": ""})


# ─── commands ──────────────────────────────────────────────────────────
HELP = ("Cash: /seed 10000 · /spend <₹> <lane> [ref] <note> · /earn <₹> <lane> [ref] <note> · /close <lane> <ref> · "
        "/withdraw <₹> <note> · /cash · /plan\nLanes: " + ", ".join(LANES) + ". Audits, affiliate earnings and /lot are "
        "counted automatically — don't type them again.")


def command(cash, cmd, args, today):
    """/seed /spend /earn /withdraw /close → (cash, reply)."""
    cash = frame(cash)
    cmd = cmd.lower().lstrip("/")
    def add(kind, lane, ref, amount, note):
        nonlocal cash
        row = {"date": str(today), "kind": kind, "lane": lane, "ref": ref, "amount": f"{amount:.2f}", "note": note[:80]}
        cash = pd.concat([cash, pd.DataFrame([row])], ignore_index=True)
    if cmd == "seed":
        amt = _f(args[0]) if args else None
        if not amt or amt <= 0:
            return cash, "Use: /seed 10000 (the money you are putting in)"
        add("seed", "", "", amt, " ".join(args[1:]) or "capital in")
        return cash, f"₹{amt:,.0f} added as capital."
    if cmd == "withdraw":
        amt = _f(args[0]) if args else None
        if not amt or amt <= 0:
            return cash, "Use: /withdraw 2000 <note>"
        add("withdraw", "", "", amt, " ".join(args[1:]))
        return cash, f"₹{amt:,.0f} taken out."
    if cmd in ("spend", "earn"):
        amt = _f(args[0]) if args else None
        lane = args[1].lower() if len(args) > 1 else ""
        if not amt or amt <= 0 or lane not in LANES:
            return cash, f"Use: /{cmd} 1500 <lane> [ref] <note> — lanes: {', '.join(LANES)}"
        if lane in ("lot",):
            return cash, "Lots are counted from /lot (won, sold, cost) — no need to type them here."
        if lane == "audit" and cmd == "earn":
            return cash, "Audit fees are counted from the audit's payments — no need to type them here."
        rest = args[2:]
        ref = rest[0] if rest and re.fullmatch(r"[A-Za-z0-9_-]{2,20}", rest[0]) and (lane in BET_LANES or rest[0][:1].isupper()) else ""
        note = " ".join(rest[1:] if ref else rest)
        if cmd == "spend" and lane in BET_LANES and not ref:
            return cash, f"A {lane} spend needs a reference (the ASIN or a name) so the bet can be closed: /spend {amt:.0f} {lane} B0XXXXXXX first batch"
        add(cmd, lane, ref, amt, note)
        return cash, f"{'Spent' if cmd == 'spend' else 'Received'} ₹{amt:,.0f} · {lane}{' · ' + ref if ref else ''}."
    if cmd == "close":
        if len(args) < 2 or args[0].lower() not in BET_LANES:
            return cash, "Use: /close stock B0XXXXXXX (the bet is over: what it earned is final)"
        add("close", args[0].lower(), args[1], 0.0, " ".join(args[2:]) or "closed")
        return cash, f"{args[0].lower()} {args[1]} closed. Its result now counts for the loss limit and the simulator."
    return cash, HELP


# ─── one view of the money ─────────────────────────────────────────────
def flows(cash, audits=None, money=None, lots=None):
    """Every rupee in and out, typed or derived. → DataFrame date, kind, lane, ref, amount, note, source."""
    out = [dict(r, source="typed") for r in frame(cash).to_dict("records")]
    if audits is not None and len(audits) and "paid_inr" in audits:
        for _, r in audits.iterrows():
            p = _f(r.get("paid_inr"))
            if p and p > 0:
                out.append({"date": str(r.get("status_at") or r.get("created") or "")[:10], "kind": "earn", "lane": "audit",
                            "ref": str(r.get("job_id")), "amount": f"{p:.2f}", "note": str(r.get("client", ""))[:40], "source": "audits"})
    if money is not None and len(money) and "earnings" in money:
        for _, r in money.iterrows():
            e = _f(r.get("earnings"))
            if e and e > 0:
                out.append({"date": str(r.get("to") or r.get("added") or "")[:10], "kind": "earn", "lane": "affiliate",
                            "ref": str(r.get("source", "")), "amount": f"{e:.2f}", "note": str(r.get("channel", "")), "source": "money"})
    if lots is not None and len(lots):
        for _, r in lots.iterrows():
            if str(r.get("status")) not in ("won", "sold", "closed"):
                continue
            lid, on = str(r.get("lot_id")), str(r.get("bought_on") or "")[:10]
            for kind, col in (("spend", "bought_price"), ("spend", "extra_costs"), ("earn", "revenue")):
                v = _f(r.get(col))
                if v and v > 0:
                    out.append({"date": on, "kind": kind, "lane": "lot", "ref": lid, "amount": f"{v:.2f}", "note": col, "source": "lots"})
            if str(r.get("status")) == "closed":
                out.append({"date": on, "kind": "close", "lane": "lot", "ref": lid, "amount": "0", "note": "", "source": "lots"})
    return pd.DataFrame(out, columns=CASH_COLS + ["source"])


def status(fl, rules=RULES):
    """→ dict cash, seed, by lane, open bets, closed bets, realised loss, frozen, max bet, reasons."""
    f = fl.copy()
    f["amt"] = pd.to_numeric(f["amount"], errors="coerce").fillna(0.0)
    sumk = lambda k: float(f.loc[f["kind"] == k, "amt"].sum())
    seed, earn, spend, wd = sumk("seed"), sumk("earn"), sumk("spend"), sumk("withdraw")
    cash = seed + earn - spend - wd
    lanes = {}
    for lane, g in f[f["lane"] != ""].groupby("lane"):
        sp, ea = float(g.loc[g["kind"] == "spend", "amt"].sum()), float(g.loc[g["kind"] == "earn", "amt"].sum())
        lanes[lane] = {"spend": sp, "earn": ea, "net": ea - sp, "roi": (ea - sp) / sp if sp else None}
    bets = f[f["lane"].isin(BET_LANES) & (f["ref"] != "")]
    open_, closed = [], []
    for (lane, ref), g in bets.groupby(["lane", "ref"]):
        sp, ea = float(g.loc[g["kind"] == "spend", "amt"].sum()), float(g.loc[g["kind"] == "earn", "amt"].sum())
        b = {"lane": lane, "ref": ref, "spend": sp, "earn": ea, "net": ea - sp, "roi": (ea - sp) / sp if sp else None}
        (closed if (g["kind"] == "close").any() else open_).append(b)
    realised_loss = max(0.0, -sum(b["net"] for b in closed))          # NET loss of finished bets: wins offset losses
    reserve = rules["reserve_share"] * seed
    reasons = []
    if seed <= 0:
        reasons.append("no capital recorded yet: /seed 10000")
    if seed and realised_loss >= rules["stop_loss"] * seed:
        reasons.append(f"realised losses ₹{realised_loss:,.0f} ≥ {rules['stop_loss'] * 100:.0f}% of capital: stock and lot buying "
                       "paused — money must come from services until you /seed again")
    if seed and cash <= reserve:
        reasons.append(f"cash ₹{cash:,.0f} is at the ₹{reserve:,.0f} reserve")
    if len(open_) >= rules["max_open"]:
        reasons.append(f"{len(open_)} bets open (limit {rules['max_open']}): close one first")
    frozen = any("paused" in r for r in reasons)
    max_bet = 0.0 if reasons else max(0.0, min(rules["bet_share"] * cash, cash - reserve))
    return {"seed": seed, "cash": cash, "earn": earn, "spend": spend, "withdrawn": wd, "lanes": lanes, "open": open_,
            "closed": closed, "realised_loss": realised_loss, "reserve": reserve, "frozen": frozen, "reasons": reasons,
            "max_bet": max_bet, "multiple": (cash + wd) / seed if seed else None}


def owner_text(st, esc=lambda s: s):
    if not st["seed"]:
        return "💰 Cash: no capital recorded. /seed 10000 to start the Capital Guard."
    L = [f"💰 <b>Cash ₹{st['cash']:,.0f}</b> of ₹{st['seed']:,.0f} put in ({st['multiple']:.2f}×) · next bet up to "
         f"<b>₹{st['max_bet']:,.0f}</b>" + (" · 🧊 STOCK FROZEN" if st["frozen"] else "")]
    for r in st["reasons"]:
        L.append(f"   ⚠️ {esc(r)}")
    if st["lanes"]:
        L.append("   " + " · ".join(f"{k} {'+' if v['net'] >= 0 else '−'}₹{abs(v['net']):,.0f}" for k, v in
                                    sorted(st["lanes"].items(), key=lambda kv: -kv[1]["net"])))
    for b in st["open"][:3]:
        L.append(f"   ⏳ open {b['lane']} {esc(b['ref'])}: ₹{b['spend']:,.0f} in, ₹{b['earn']:,.0f} back")
    return "\n".join(L)


def budget(st):
    """The rupees the next stock or lot bet may use (0 = none allowed, with the reasons)."""
    return st["max_bet"], st["reasons"]
