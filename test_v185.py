#!/usr/bin/env python3
"""v1.85 CAPITAL GUARD + GROWTH SIMULATOR: ₹10,000 counted rupee by rupee, every bet sized by rule, and an honest
answer to 'how likely is 1000×?'."""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp()
os.environ.update({"BR_OUTPUT_DIR": TMP, "BR_CATEGORIES": "kitchen", "BR_MODE": "daily"})
for k in ("AFFILIATE_SHEET_ID", "GOOGLE_CREDENTIALS_JSON", "SMTP_HOST"):
    os.environ.pop(k, None)
import pandas as pd
import trend_fetcher as tf, capital as CP, simulate as SM, decision as DC, lots as LV, quotes as Q, operator_agent as OA

FAILS = []
def check(name, ok, info=""):
    print(("PASS " if ok else "FAIL ") + name + ("  " + str(info)[:600] if not ok else ""))
    if not ok: FAILS.append(name)

T = "2026-11-30"
def cmds(*lines, cash=None):
    for l in lines:
        w = l.split()
        cash, rep = CP.command(cash, w[0].lstrip("/"), w[1:], T)
    return cash, rep

# ══ the cash ledger ════════════════════════════════════════════════════
c, _ = cmds("/seed 10000", "/spend 2500 stock B0SAMPLE01 first batch", "/spend 500 sample S1 flask samples")
check("a stock spend without a reference is refused (a bet must be closable)", "needs a reference" in cmds("/spend 900 stock", cash=c)[1])
check("lots and audit fees are not typed twice", "counted from /lot" in cmds("/spend 900 lot L1", cash=c)[1]
      and "counted from the audit" in cmds("/earn 5000 audit", cash=c)[1])
check("unknown lane → usage", "lanes:" in cmds("/spend 100 crypto x", cash=c)[1])
audits = pd.DataFrame([{"job_id": "A1", "paid_inr": "5000", "status_at": "2026-11-29", "created": "2026-11-20", "client": "FitCo"}])
money = pd.DataFrame([{"from": "2026-11-20", "to": "2026-11-26", "source": "amazon", "channel": "telegram", "earnings": "45"}])
lots = pd.DataFrame([{"lot_id": "L1", "status": "won", "bought_on": "2026-11-25", "bought_price": "2000", "extra_costs": "200", "revenue": "900"}])
st = CP.status(CP.flows(c, audits, money, lots))
check("one view: seed 10,000 − 2,500 − 500 + audit 5,000 + affiliate 45 − lot 2,200 + lot sales 900 = ₹10,745",
      round(st["cash"]) == 10745, st["cash"])
check("by lane, including derived lanes", st["lanes"]["audit"]["net"] == 5000 and round(st["lanes"]["lot"]["net"]) == -1300
      and st["lanes"]["affiliate"]["earn"] == 45)
check("3 open bets (stock, sample, lot) > limit 2 → next bet ₹0 with the reason", st["max_bet"] == 0
      and any("3 bets open" in r for r in st["reasons"]), st["reasons"])
c2, _ = cmds("/earn 1200 stock B0SAMPLE01 sold 4", "/close stock B0SAMPLE01", "/close sample S1", cash=c)
st2 = CP.status(CP.flows(c2, audits, money, lots))
check("closing bets frees the limit: next bet = 30% of cash (cash − reserve allows it)", len(st2["open"]) == 1
      and abs(st2["max_bet"] - 0.30 * st2["cash"]) < 1 and not st2["reasons"], (st2["max_bet"], st2["cash"], st2["reasons"]))
check("realised loss is NET of finished bets: −1,300 stock −500 sample = 1,800", round(st2["realised_loss"]) == 1800)
cw = None
cw, _ = cmds("/seed 10000", cash=cw)
for i in range(6):
    cw, _ = cmds(f"/spend 1000 stock W{i} x", f"/earn 1400 stock W{i} x", f"/close stock W{i}", cash=cw)
for i in range(4):
    cw, _ = cmds(f"/spend 1000 stock L{i} x", f"/close stock L{i}", cash=cw)
stw = CP.status(CP.flows(cw))
check("6 wins + 4 total losses = net −1,600: no freeze (gross losses would have frozen it)", not stw["frozen"] and round(stw["realised_loss"]) == 1600)
cf = None
cf, _ = cmds("/seed 10000", "/spend 4500 stock F1 x", "/earn 300 stock F1 x", "/close stock F1", cash=cf)
stf = CP.status(CP.flows(cf))
check("net losses ≥ 40% of the seed → FROZEN, next bet ₹0, reason says services", stf["frozen"] and stf["max_bet"] == 0
      and any("services" in r for r in stf["reasons"]))
check("Live Floor puts the freeze at the top of Today", OA.todos({"cash_frozen": True})[0].startswith("Stock and lot buying is frozen"))
check("no capital recorded → the cash view asks for /seed", "/seed 10000" in CP.owner_text(CP.status(CP.flows(None))))
r = CP.status(CP.flows(cmds("/seed 10000", "/spend 8100 tools laptop")[0]))
check("cash at the 20% reserve → no bet", r["max_bet"] == 0 and any("reserve" in x for x in r["reasons"]))

# ══ cards and lots obey the limit ═════════════════════════════════════
sig = pd.DataFrame([{"asin": "B1", "title": "Steel Flask 1000 ml", "category_slug": "kitchen", "price_inr": "899", "median_rank": "12",
                     "durable": "True", "exit_flag": "", "days_on_list_14d": "14"}])
anc = pd.DataFrame([{"category_slug": "kitchen", "rank": r, "units": u} for r, u in ((2, 5000), (5, 2000), (10, 1000), (20, 500), (40, 200), (60, 100))])
sb = {"rules": {"lasting": {"rate": 0.86, "lo": 0.82, "hi": 0.89, "unique": 412}}, "vs_naive": ("beats", 0.1)}
au = pd.DataFrame([{"job_id": "A1", "asin": "B1"}])
qq = lambda moq: pd.DataFrame([{"job_id": "A1", "supplier": "S", "price": "260", "moq": moq, "freight": "300", "written": "yes", "notes": ""}])
k1 = DC.card("B1", sig, T, sb, anc, qq("100"), au, {}, quotes_mod=Q, budget=3000)
check("a 100-unit minimum (₹26,300) over a ₹3,000 limit → NO — OVER BUDGET, with the sample size to ask for",
      k1["verdict"] == "NO — OVER BUDGET" and "paid sample of up to 11 units" in k1["why"], k1["why"])
k2 = DC.card("B1", sig, T, sb, anc, qq("10"), au, {}, quotes_mod=Q, budget=3000)
check("a 10-unit minimum fits → GO, batch ≤ limit", k2["verdict"] == "GO — TEST BATCH" and k2["qty"]["cash"] <= 3000
      and "Budget: next bet ≤ ₹3,000" in DC.owner_text(k2))
k3 = DC.card("B1", sig, T, sb, anc, qq("2"), au, {}, quotes_mod=Q, budget=1000)
check("a batch bigger than the limit is cut to what it can buy; expected profit and the re-order rule follow the cut",
      k3["qty"]["test"] == 2 and any("cut to 2 units" in w for w in k3["qty"]["warn"]) and k3["qty"]["e_test"] < k2["qty"]["e_test"]
      and "of the 2 sell" in k3["qty"]["reorder"], k3["qty"])
k4 = DC.card("B1", sig, T, sb, anc, qq("10"), au, {}, quotes_mod=Q, budget=0, budget_reasons=["2 bets open (limit 2): close one first"])
check("no bet allowed → HOLD — CAPITAL RULE with the reason", k4["verdict"] == "HOLD — CAPITAL RULE" and "close one first" in k4["why"])
check("without a recorded seed the card is unchanged (no budget)", DC.card("B1", sig, T, sb, anc, qq("10"), au, {}, quotes_mod=Q)["budget"] is None)
L, ln, _, _ = LV.command(None, None, "/lot new X | asking=3000 inspected=yes\n50 x steel flask 1000 ml", T)
check("(the lot is good on its own: BID without a limit)", LV.value(L.iloc[0], LV.lines_for(ln, "L1"), sig, T)["verdict"] == "BID")
lv = LV.value(L.iloc[0], LV.lines_for(ln, "L1"), sig, T, budget=2000)
check("a good lot over the limit (₹3,540 all-in vs ₹2,000) → PASS, pointing to a client radar or dealer instead",
      lv["verdict"] == "PASS" and "next-bet limit of ₹2,000" in lv["why"] and "client radar" in lv["why"], lv["why"])
check("a lot with no bet allowed → HOLD", LV.value(L.iloc[0], LV.lines_for(ln, "L1"), sig, T, budget=0)["verdict"] == "HOLD")

# ══ the simulator ══════════════════════════════════════════════════════
a, notes = SM.calibrate({"closed": [], "seed": 10000})
text, s = SM.text(dict(a, sims=2000), notes)
check("assumptions are printed, not hidden (stock, audits, fixed costs)", any("stock returns ASSUMED" in n for n in notes)
      and any("audits ASSUMED" in n for n in notes) and any("fixed costs ASSUMED" in n for n in notes))
check("1000× in 12 months: 0% — and the text says what it would need", s["p_multiple"][1000] == 0 and "~83 audits a month" in text)
check("the no-services case is shown: most of the result rests on audits selling", s["no_services"]["p50"] < s["p50"] / 5
      and "If no audit or lot check ever sells" in text, (s["no_services"]["p50"], s["p50"]))
check("deterministic: same inputs, same answer", SM.summary(SM.run(dict(a, sims=500)), 10000)["p50"] == SM.summary(SM.run(dict(a, sims=500)), 10000)["p50"])
better = SM.summary(SM.run(dict(a, sims=1500, audit_rate={1: 2.0})), 10000)["p50"]
check("more audits → higher median (the lever the sensitivity line names)", better > s["p50"])
cal, cn = SM.calibrate({"closed": [{"roi": 0.2}, {"roi": -0.5}, {"roi": 0.1}], "seed": 10000}, audits, money)
check("our own results replace assumptions: 3 closed bets → their returns; 1 paid audit → our rate; MONEY → affiliate run-rate",
      cal["stock_rois"] == [0.2, -0.5, 0.1] and cal["audit_rate"] == {1: 1.0} and cal["affiliate_month"] == 45
      and any("our 3 closed bets" in n for n in cn), cn)
need = SM.needed_for(1000, 10000)
check("1000× arithmetic: ₹9,990,000 over 12 months = ₹832,500 a month", round(need["per_month"]) == 832500)

# ══ the machine ════════════════════════════════════════════════════════
check("operator parses the cash commands", [OA.parse_command(x)[0] for x in ("/seed 10000", "/spend 1 stock X y", "/earn 1 stock X",
                                                                            "/withdraw 1 x", "/close stock X")]
      == ["seed", "spend", "earn", "withdraw", "close"])
fl = OA.floor({"today": T, "cash_text": CP.owner_text(st2)}, lambda x: x)
check("Live Floor shows cash and the next-bet limit", "Cash ₹" in fl and "next bet up to" in fl, fl[:300])
check("version is 1.85 or later", float(tf.VERSION) >= 1.85, tf.VERSION)
print(f"\n{len(FAILS)} FAILED" if FAILS else "\nALL PASS")
sys.exit(1 if FAILS else 0)
