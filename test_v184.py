#!/usr/bin/env python3
"""v1.84 DECISION ENGINE: the scoreboard (signals graded against simple rules, no look-ahead), the claims ledger
(append-only, graded once, never edited) and the Decision Card (what · how many · from whom · how much · until when ·
where · risk) — plus the reverse-logic guards each one carries."""
import os, sys, random, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp()
os.environ.update({"BR_OUTPUT_DIR": TMP, "BR_CATEGORIES": "kitchen,toys", "BR_MODE": "daily"})
for k in ("AFFILIATE_SHEET_ID", "GOOGLE_CREDENTIALS_JSON", "SMTP_HOST"):
    os.environ.pop(k, None)
import pandas as pd
import trend_fetcher as tf, scoreboard as SB, ledger as LG, decision as DC, quotes as Q, operator_agent as OA, durable

FAILS = []
def check(name, ok, info=""):
    print(("PASS " if ok else "FAIL ") + name + ("  " + str(info)[:700] if not ok else ""))
    if not ok: FAILS.append(name)

# ══ a world with a known answer ═══════════════════════════════════════
# per category: 40 sticky products (always on the list, ranks shuffled), 30 "semi" products (on ~70% of days, so the
# naive rule catches them but 'lasting' does not; half of them vanish for good on day 30), and churners.
random.seed(11)
days = list(pd.date_range("2026-10-01", "2026-11-28").strftime("%Y-%m-%d"))
rows = []
for cat in ("kitchen", "toys"):
    sticky = [f"{cat}-S{i}" for i in range(40)]
    semi = [f"{cat}-M{i}" for i in range(30)]
    pool = 0
    for j, d in enumerate(days):
        if d == "2026-10-20":
            continue                                             # a failed fetch: never a miss
        today = sticky[:]
        today += [m for k, m in enumerate(semi) if random.random() < 0.7 and not (j >= 30 and k % 2 == 0)]
        churn = [f"{cat}-C{pool + i}" for i in range(100 - len(today))]
        pool += 20
        random.shuffle(today)
        allp = today + churn
        for r, a in enumerate(allp[:100], 1):
            rows.append({"date": d, "list": "bestsellers", "category_slug": cat, "asin": a, "rank": r, "title": a})
H = pd.DataFrame(rows)
T = "2026-11-28"
sb = SB.board(H, T)
R = sb["rules"]
check("lasting = the sticky products plus semi products that happened to hit 80%+ presence: right 90%+ of the time",
      R["lasting"]["rate"] > 0.9 and 80 <= R["lasting"]["unique"] <= 140, R["lasting"])
check("the naive rule also catches the semi products, half of which vanish → lower", R["naive"]["rate"] < R["lasting"]["rate"] - 0.05, R["naive"])
check("verdict: 'lasting' BEATS the simple rule, and the base rate", sb["vs_naive"][0] == "beats" and sb["vs_all"][0] == "beats", (sb["vs_naive"], sb["vs_all"]))
check("random rank shuffles make 'slipping' warnings useless here — and the scoreboard says so (worse than base)",
      sb["falling_vs_all"][0] == "worse", sb["falling_vs_all"])
check("intervals use unique products, not item-days (wider)", R["all"]["item_days"] > 5 * R["all"]["unique"] or R["all"]["unique"] > 500)
check("30 graded days, ending 14 days before today", sb["cohorts"] == 30 and sb["to"] == "2026-11-14", (sb["cohorts"], sb["from"], sb["to"]))
# no look-ahead: scrambling everything AFTER day D cannot change what the rules decided ON day D
D = "2026-11-01"
rec = SB.records(H, T)
H2 = H.copy()
late = H2["date"] > D
H2.loc[late, "asin"] = H2.loc[late, "asin"] + "-x"
rec2 = SB.records(H2, T)
dec = lambda r: set(map(tuple, r[(r["day"] == D) & (r["rule"].isin(["lasting", "naive", "top20", "falling"]))][["rule", "asin"]].values))
check("no look-ahead: the rules' decisions on a day do not change when later data changes", dec(rec) == dec(rec2) and dec(rec))
check("a failed fetch on the outcome day is read from the next 2 days, not counted as a miss",
      SB.outcome_day({"2026-10-21"}, "2026-10-06") == "2026-10-21" and SB.outcome_day({"2026-10-24"}, "2026-10-06") is None)
check("Wilson interval sanity", SB.wilson(0, 0) == (None, None) and SB.wilson(50, 100)[0] < 0.5 < SB.wilson(50, 100)[1])
pl = SB.public_line(sb)
import re as _re
check("public /trust line: the rate, the products, the dates, the comparison, and what it does not mean",
      bool(_re.search(r"14 days later \d+% of the time \(\d+ products", pl)) and "is better than the simple rule" in pl
      and "not price or quality" in pl and "nothing is edited after the fact" in pl, pl)
thin = SB.board(H[H["date"] <= "2026-10-12"], "2026-10-12")
check("too little history → the public line says the record is still building (no claim)", "still building" in SB.public_line(thin))
rt = SB.from_rows(pd.DataFrame(SB.rows(sb)).astype(str))
check("the SCOREBOARD tab round-trips (Operator, cards, /trust use it)", rt["vs_naive"][0] == "beats"
      and abs(rt["rules"]["lasting"]["rate"] - R["lasting"]["rate"]) < 1e-3 and rt["cohorts"] == 30 and SB.from_rows(None) is None)
check("owner lines show the comparison in points", any("beats (+" in l for l in SB.owner_lines(sb)))

# ══ claims ledger ══════════════════════════════════════════════════════
ix = {"top": {"kitchen": ["kitchen-S1", "kitchen-M2"]}, "items": {"kitchen-S1": {"d": 14, "w": 14, "r": 3}, "kitchen-M2": {"d": 9, "w": 14, "r": 40}}}
led, n = LG.record(None, LG.from_index(ix, "2026-11-01", sb, "1.84"))
check("claims carry the scoreboard's rate as the stated probability, a resolve date and the model version",
      n == 2 and led.iloc[0]["p"] == f"{R['lasting']['rate']:.4f}" and led.iloc[0]["resolve_on"] == "2026-11-15" and led.iloc[0]["version"] == "1.84")
led, n2 = LG.record(led, LG.from_index(ix, "2026-11-02", sb, "1.84"))
check("the same open claim is not recorded twice", n2 == 0 and len(led) == 2)
led, r1 = LG.resolve(led, H, "2026-11-10")
check("nothing resolves before its date", r1 == 0)
led, r1 = LG.resolve(led, H, T)
o = dict(zip(led["subject"], led["outcome"]))
check("graded from history: the sticky product stayed (1); the semi product's outcome is read, not guessed",
      r1 == 2 and o["kitchen-S1"] == "1" and o["kitchen-M2"] in ("0", "1"), o)
before = led.copy()
H3 = H.copy(); H3 = H3[H3["asin"] != "kitchen-S1"]
led, r2 = LG.resolve(led, H3, T)
check("a graded row is never changed, even if history changes later", r2 == 0 and led.equals(before))
gap = LG.claim("lasting_14", "kitchen-S2", "2026-11-05", "kitchen", 0.9)
gl, _ = LG.record(None, [gap])
hgap = H[~((H["category_slug"] == "kitchen") & (H["date"].isin(["2026-11-19", "2026-11-20", "2026-11-21"])))]
gl, _ = LG.resolve(gl, hgap, "2026-11-22")
check("an outcome day never observed (± 2 days) → 'unresolvable', left out of every score",
      gl.iloc[0]["outcome"] == "unresolvable" and LG.summary(gl)["lasting_14"]["resolved"] == 0)
lots = pd.DataFrame([{"lot_id": "L1", "units": "200", "units_sold": "90", "status": "won"}])
ll, _ = LG.record(None, [LG.claim("lot_sell_30", "L1", "2026-10-20", "", 0.6)])
ll, rr = LG.resolve(ll, None, T, lots=lots, kinds=("lot_sell_30",))
check("a lot's predicted sell-through (60%) is graded against what really sold (45%)", rr == 1 and ll.iloc[0]["outcome"] == "0.4500"
      and ll.iloc[0]["score"] == "0.0225")
kl, _ = LG.record(None, [LG.claim("lasting_14", "X", "2026-10-01", "kitchen", 0.9)])
kl, kr = LG.resolve(kl, None, T, kinds=("lot_sell_30",))
check("a pass restricted to some kinds leaves the others untouched (the Operator has no history)", kr == 0 and kl.iloc[0]["outcome"] == "")
sm = LG.summary(led)["lasting_14"]
check("summary: rate, stated probability, calibration gap, Brier and skill", sm["resolved"] == 2 and sm["stated"] is not None
      and sm["brier"] is not None and "said" in LG.owner_line(LG.summary(led)))
old = LG.record(None, [LG.claim("lasting_14", "Y", "2025-06-01", "kitchen", 0.9)])[0]
check("rows older than 400 days leave the sheet", len(LG.trim(old, T)) == 0)
sig_ex = pd.DataFrame([{"asin": "A", "category_slug": "kitchen", "exit_flag": "falling", "durable": "True", "durable_score": "80", "exit_note": "fell 12"},
                       {"asin": "B", "category_slug": "kitchen", "exit_flag": "", "durable": "True", "durable_score": "90", "exit_note": ""}])
check("exit warnings become 'off the list within 14 days' claims", [c["subject"] for c in LG.from_exits(sig_ex, T, sb)] == ["A"])

# ══ Decision Card ══════════════════════════════════════════════════════
sig = pd.DataFrame([{"asin": "B1", "title": "Milton Thermosteel Flask 1000 ml", "category_slug": "kitchen", "price_inr": "899",
                     "median_rank": "12", "durable": "True", "exit_flag": "", "days_on_list_14d": "14"},
                    {"asin": "B2", "title": "Kids Remote Control Car", "category_slug": "toys", "price_inr": "999", "median_rank": "30",
                     "durable": "True", "exit_flag": "falling", "days_on_list_14d": "12"},
                    {"asin": "B3", "title": "Steel Lunch Box", "category_slug": "kitchen", "price_inr": "450", "median_rank": "50",
                     "durable": "False", "exit_flag": "", "days_on_list_14d": "6"},
                    {"asin": "B4", "title": "Valentine Teddy Bear 2 ft", "category_slug": "toys", "price_inr": "699", "median_rank": "20",
                     "durable": "True", "exit_flag": "", "days_on_list_14d": "14"}])
anc = pd.DataFrame([{"category_slug": "kitchen", "rank": r, "units": u} for r, u in ((2, 5000), (5, 2000), (10, 1000), (20, 500), (40, 200), (60, 100))])
sbd = {"rules": {"lasting": {"rate": 0.86, "lo": 0.82, "hi": 0.89, "unique": 412}, "falling": {"rate": 0.55, "unique": 90}, "all": {"rate": 0.6}},
       "vs_naive": ("beats", 0.1)}
audits = pd.DataFrame([{"job_id": "A1", "asin": "B1"}])
qdf = pd.DataFrame([{"job_id": "A1", "supplier": "Shree Steel", "price": "260", "moq": "100", "freight": "1500", "written": "yes",
                     "lead_days": "10", "notes": ""}])
k = DC.card("B1", sig, T, sbd, anc, qdf, audits, {"B1": 240}, quotes_mod=Q, cat_names={"kitchen": "Home & Kitchen"})
check("GO on a written quote: lasting, measured units, 46% Amazon margin, grade A", k["verdict"] == "GO — TEST BATCH"
      and k["grade"] == "A" and round(k["channels"]["amazon"]["margin"], 2) == 0.46 and k["units"]["grade"] == "A", (k["verdict"], k["why"]))
check("units: listing ~745/month at #12 from the anchors; a new seller's share is a range around ~41",
      700 < k["units"]["listing_p50"] < 800 and 35 < k["units"]["you_p50"] < 45 and k["units"]["you_p10"] < k["units"]["you_p50"] < k["units"]["you_p90"])
q = k["qty"]
check("quantity: a 100-unit minimum above the best quantity (~72) is judged on expected profit (+), with 'negotiate'",
      q["test"] == 100 and 60 < q["q_star"] < 85 and q["e_test"] > 0 and any("negotiate" in w for w in q["warn"]) and not q["blocked"], q)
qdf4 = qdf.copy(); qdf4.loc[0, "moq"] = "400"
k4 = DC.card("B1", sig, T, sbd, anc, qdf4, audits, {}, quotes_mod=Q)
check("a 400-unit minimum loses money on expectation → NO", k4["verdict"] == "NO" and "loses" in k4["why"], k4["why"])
check("expected profit: zero stock earns zero; more stock past the best quantity earns less",
      DC.expected_profit(0, 350, 275, 60, 0.6, 35) == 0 and DC.expected_profit(72, 354, 275, 61, 0.6, 35) > DC.expected_profit(200, 354, 275, 61, 0.6, 35))
check("delivery is charged on Meesho/local/B2B, so Amazon is not unfairly beaten",
      k["channels"]["meesho"]["profit"] < k["channels"]["amazon"]["profit"] and "delivery" in k["channels"]["meesho"]["note"])
k2 = DC.card("B2", sig, T, sbd, anc, None, None, {"B2": 300}, quotes_mod=Q)
check("slipping → NO, its warning track record shown, certification listed once", k2["verdict"] == "NO" and k2["track"]["rate"] == 0.55
      and k2["comp"].count("BIS (toys QCO)") == 1 and "slipping (was lasting)" in DC.owner_text(k2))
k3 = DC.card("B1", sig, T, sbd, None, None, None, {"B1": 240}, quotes_mod=Q)
check("listed IndiaMART price only → QUOTE FIRST; no anchors → no unit number invented", k3["verdict"] == "QUOTE FIRST"
      and k3["units"]["grade"] == "D" and k3["grade"] == "D")
k5 = DC.card("B3", sig, T, sbd, anc, None, None, {}, given_cost=150.0, quotes_mod=Q)
check("not lasting yet → never GO", k5["verdict"] in ("WATCH", "QUOTE FIRST") and k5["d_grade"] == "C")
k6 = DC.card("B4", sig, T, sbd, anc, None, None, {}, given_cost=150.0, quotes_mod=Q)
check("seasonal: Valentine's stock — order-by date from the event, lead time and selling window",
      "Valentine's on 2027-02-14: order by" in k6["timing"]["note"] and k6["timing"]["last_buy"] < "2027-02-14", k6["timing"])
check("a product not on our lists gets no card", DC.card("ZZZ", sig, T)["verdict"] == "UNKNOWN")
h = DC.html(k)
check("card page: seven answers with grades, no commands", h.count("<tr>") == 6 and "/decide" not in h and "Grades: A measured" in h)
check("tonight's candidates: lasting, not slipping, priced", DC.candidates(sig, {"B1": 240, "B2": 300, "B3": 100}) == ["B1"])

# ══ the machine ════════════════════════════════════════════════════════
store = tf.Store()
docs = []
tf.send_telegram_document = lambda path, caption="", ctype=None: docs.append((os.path.basename(path), caption))
tf.TODAY = T
tf.SCORE_LINES.clear()
led, added, resolved = tf._ledger_pass(store, H, sig_ex.assign(title="t"), ix, sb)
check("daily pass: records the bot's lists and exit warnings, writes the ledger, adds the digest line",
      added == 3 and len(store.read("PREDICTIONS")) == 3 and any("Claims ledger" in l for l in tf.SCORE_LINES))
store.write("SCOREBOARD", pd.DataFrame(SB.rows(sb)).astype(str))
store.write("HISTORY", H)
store.write("TREND_SIGNALS", sig)
store.write("QUOTES", qdf)
store.write("SOURCING_HISTORY", pd.DataFrame([{"date": T, "asin": "B1", "ind_cost": "240", "conf": "medium"}]))
store.write("SALES_ANCHORS", pd.DataFrame([{"date": d, "asin": "kitchen-S1", "bought_past_month": "1000"} for d in ("2026-11-20",)]))
lots_df = pd.DataFrame([{"lot_id": "L1", "status": "won", "bought_on": "2026-10-20", "pred_sell": "0.6", "max_bid": "50000",
                         "units": "200", "units_sold": "90"}])
cards, lines = tf._decision_pass(store, store, sig, [("B1", None)], True, qdf, audits, lots_df)
L2 = store.read("PREDICTIONS")
check("Operator pass: /decide sends the card as a file; GO becomes a claim; the lot's sell-through is recorded and graded",
      docs and docs[0][0].startswith("decision_B1") and "GO" in docs[0][1]
      and (L2["kind"] == "decision_go_14").sum() == 1 and (L2[L2["kind"] == "lot_sell_30"]["outcome"] == "0.4500").all(), (docs, L2["kind"].tolist()))
fl = OA.floor({"today": T, "score_lines": SB.owner_lines(sb)[:1], "card_lines": ["GO — TEST BATCH: Milton — 46% margin"]}, lambda s: s)
check("Live Floor shows the track record and tonight's cards", "Track record" in fl and "Decision Cards tonight" in fl)
check("operator parses /decide", OA.parse_command("/decide https://amzn.in/d/x cost=250")[0] == "decide")
check("version is 1.84 or later", float(tf.VERSION) >= 1.84, tf.VERSION)
print(f"\n{len(FAILS)} FAILED" if FAILS else "\nALL PASS")
sys.exit(1 if FAILS else 0)
