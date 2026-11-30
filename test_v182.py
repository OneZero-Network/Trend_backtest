#!/usr/bin/env python3
"""v1.82 CUSTOM RADAR: a client's own Radar on Bazaar Radar's data — find, track, analyse, insight — and the reverse-logic
guards: client categories never reach public posts, listed prices are not quotes, credit caps the business, traders
get no 45-day protection, no bot commands in the client's report."""
import os, sys, re, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp()
os.environ.update({"BR_OUTPUT_DIR": TMP, "BR_CATEGORIES": "kitchen,computers,shoes", "BR_MODE": "daily"})
for k in ("AFFILIATE_SHEET_ID", "GOOGLE_CREDENTIALS_JSON", "SMTP_HOST"):
    os.environ.pop(k, None)
import pandas as pd
import trend_fetcher as tf, custom_radar as CR, quotes as Q, operator_agent as OA

FAILS = []
def check(name, ok, info=""):
    print(("PASS " if ok else "FAIL ") + name + ("  " + str(info)[:600] if not ok else ""))
    if not ok: FAILS.append(name)

T = "2026-11-29"
NAMES = {"industrial": "Industrial & Scientific", "office": "Office Products", "shoes": "Shoes", "computers": "Computers"}
def sig(asin, title, cat, price, durable="True", exit_flag="", rank=5, days=14, first="2026-11-10", comp="not flagged"):
    return {"asin": asin, "title": title, "category_slug": cat, "durable": durable, "exit_flag": exit_flag,
            "bs_rank_today": str(rank), "days_on_list_14d": str(days), "first_seen": first, "price_inr": str(price), "compliance": comp}
SIG = pd.DataFrame([sig("B1", "Bubble Wrap Roll 1 Meter x 50 Meter", "industrial", 599, rank=3),
                    sig("B2", "Bubble Wraps 40 micron roll", "industrial", 549, rank=9, days=13),
                    sig("B3", "Nitrile Gloves Box of 100", "industrial", 499, rank=2),
                    sig("B4", "Safety Shoes Steel Toe", "shoes", 899, "False", "falling", 40, 6, "2026-11-20",
                        "REVIEW: BIS (safety footwear QCO) — IS 15298"),
                    sig("B5", "Packing Tape 48mm Brown 6 rolls", "office", 299, rank=4),
                    sig("B6", "Packing Tape Clear 2 inch", "office", 249, rank=8),
                    sig("B7", "Packing Tape Transparent Heavy", "office", 279, "False", "falling", 30),
                    sig("B8", "Packing Tapes Brown Pack", "office", 269, "False", "falling", 33),
                    sig("B9", "Lenovo ThinkPad T480 Renewed Laptop", "computers", 17999, rank=6),
                    sig("B10", "Dell Latitude 7490 Renewed Laptop", "computers", 18999, rank=11)])
HIST = pd.DataFrame([{"date": d, "category_slug": c, "asin": "x"} for d in pd.date_range("2026-11-16", T).strftime("%Y-%m-%d")
                     for c in ("industrial", "office")])

# ══ owner commands ═════════════════════════════════════════════════════
R, qdf, rep, _ = CR.command(None, None, ("new FitPack Supplies | supplies | bubble wrap, nitrile gloves, safety shoes, a4 paper, "
                                         "packing tape | budget=50000 terms=45 email=ops@fitpack.in city=Pune").split(), T, Q)
r1 = R.iloc[0]
check("/radar new: R1, model alias 'supplies' → consumables, defaults filled, settings applied, categories announced",
      r1["radar_id"] == "R1" and r1["model"] == "consumables" and r1["sell_pct"] == "90" and r1["budget_inr"] == "50000"
      and r1["email"] == "ops@fitpack.in" and r1["status"] == "pilot" and "Industrial & Scientific" in rep and "14 days" in rep, rep)
check("/radar new rejects an unknown model and empty families",
      "Unknown model" in CR.command(R, qdf, "new X | crypto | a".split(), T, Q)[2]
      and "Use:" in CR.command(R, qdf, "new X | consumables".split(), T, Q)[2])
_, _, bad, _ = CR.command(R, qdf, "R1 set budget=lots email=nope".split(), T, Q)
check("/radar set validates numbers and email", "budget must be a number" in bad and "email looks wrong" in bad, bad)
R, qdf, rep, _ = CR.command(R, qdf, "R1 add floor cleaner".split(), T, Q)
R, qdf, rep2, _ = CR.command(R, qdf, "R1 drop floor cleaner".split(), T, Q)
check("/radar add / drop families", "floor cleaner" in rep and "floor cleaner" not in rep2, (rep, rep2))
R, qdf, rep, _ = CR.command(R, qdf, "R1 calls 2".split(), T, Q)
check("/radar calls adds up", R.iloc[0]["buyer_calls"] == "2" and "target 3" in rep, rep)
R, qdf, rep, _ = CR.command(R, qdf, 'R1 quote Shree Packaging for=“bubble wrap” price=240 moq=50 freight=1500 written=yes'.split(), T, Q)
check("/radar quote: phone-keyboard quotes work, saved against the family", "1 written" in rep and qdf.iloc[-1]["job_id"] == "R1"
      and qdf.iloc[-1]["notes"].startswith("for: bubble wrap"), rep)
check("/radar quote must name a family it tracks", "Say which family" in CR.command(R, qdf, "R1 quote X price=1 moq=1".split(), T, Q)[2])
check("/radar quote with for=bubble-wrap (no spaces) also works",
      "saved" in CR.command(R, qdf, "R1 quote Y for=bubble-wrap price=250 moq=10".split(), T, Q)[2])
_, _, _, acts = CR.command(R, qdf, "R1 send".split(), T, Q)
check("/radar send asks for an email first, then queues the send", acts == [("send", "R1")]
      and "no email" in CR.command(CR.frame(pd.DataFrame([{**R.iloc[0].to_dict(), "email": ""}])), qdf, "R1 send".split(), T, Q)[2])
check("/radar list and unknown ids", "R1 FitPack" in CR.command(R, qdf, ["list"], T, Q)[2]
      and "No radar R9" in CR.command(R, qdf, "R9 show".split(), T, Q)[2])
check("operator parses /radar", OA.parse_command("/radar R1 calls 1") == ("radar", ["R1", "calls", "1"]))

# ══ find ═══════════════════════════════════════════════════════════════
check("matching: every word, plurals folded ('bubble wrap' finds 'Bubble Wraps'; 'packing tape' finds 'Packing Tapes')",
      set(CR.matches(SIG, "bubble wrap")["asin"]) == {"B1", "B2"} and len(CR.matches(SIG, "packing tape")) == 4
      and CR.matches(SIG, "bubble gloves").empty)
check("categories an open radar needs; a paused one adds none",
      CR.categories_needed(R) == {"industrial": "Industrial & Scientific", "office": "Office Products"}
      and CR.categories_needed(CR.command(R, qdf, "R1 pause".split(), T, Q)[0]) == {})
rows = CR.sourcing_rows(R, SIG, recent={"R1|nitrile gloves"})
check("IndiaMART: one generic search per family, keyed R1|keyword, families seen on Amazon first, recent ones skipped",
      [x["asin"] for x in rows][:3] == ["R1|bubble wrap", "R1|safety shoes", "R1|packing tape"] and rows[-1]["asin"] == "R1|a4 paper"
      and rows[0]["search_words"] == "bubble wrap" and rows[0]["price"] == 574.0, [x["asin"] for x in rows])
svc = CR.command(None, None, "new CleanCo | service | deep cleaning".split(), T, Q)[0]
check("no IndiaMART searches for a service radar", CR.sourcing_rows(svc, SIG) == [])

# ══ analyse ════════════════════════════════════════════════════════════
IND = {"R1|bubble wrap": 210.0, "R1|nitrile gloves": 3.0, "R1|packing tape": 200.0}
a = CR.analyse(R.iloc[0], SIG, HIST, IND, qdf, T, NAMES, quotes_mod=Q)
V = {f["kw"]: f for f in a["families"]}
check("written quote beats listed price: bubble wrap PURSUE at 38% (₹240 + ₹1,500/50 vs 90% of ₹574 ex-GST)",
      V["bubble wrap"]["verdict"] == "PURSUE" and round(V["bubble wrap"]["q_margin"], 2) == 0.38, V["bubble wrap"])
hi = CR.analyse(R.iloc[0], SIG, HIST, {**IND, "R1|packing tape": 300.0}, qdf, T, NAMES, quotes_mod=Q)
check("a supplier price above Amazon's is 'bigger pack or no room' → QUOTE, not a fake margin",
      {f["kw"]: f for f in hi["families"]}["packing tape"]["why"].startswith("the listed supplier price is above Amazon's"))
check("a supplier price under 10% of Amazon's is a pack-size mismatch → QUOTE, no margin",
      V["nitrile gloves"]["verdict"] == "QUOTE" and V["nitrile gloves"]["unit_flag"] and V["nitrile gloves"]["margin"] is None)
check("one product is too thin to drop a family → WATCH", V["safety shoes"]["verdict"] == "WATCH", V["safety shoes"]["why"])
check("not on our lists → NO DATA, worded as 'not visible', never 'no demand'", V["a4 paper"]["verdict"] == "NO DATA"
      and any("not 'no demand'" in s.lower() for s in a["steps"]))
check("thin margin on the listed price → DROP (₹200 + 6% freight vs ~₹209 selling price)", V["packing tape"]["verdict"] == "DROP", V["packing tape"])
check("certification flag reaches the rules section", any("BIS (safety footwear QCO)" in c for c in a["compliance"]))
check("traders are told the 45-day MSME rule does not protect them, and GSTIN is needed", any("does NOT cover" in c for c in a["compliance"])
      and any("GSTIN" in c for c in a["compliance"]))
cyc = a["money"]["cycle"]
check("cash cycle: ₹50,000, 45-day terms + 7-day lead at 38% → ~₹46.5k sales / ~₹17.7k gross a month; twice as late ~halves it",
      a["money"]["example"] is False and 46000 < cyc["terms"]["sales"] < 47500 and 17000 < cyc["terms"]["gross"] < 18200
      and cyc["late"]["gross"] < cyc["terms"]["gross"] * 0.6, cyc)
check("pilot: 1 of 5 lines on written quotes, 2 of 3 calls, day 1", a["pilot"]["lines"] == 1 and a["pilot"]["calls"] == 2
      and a["pilot"]["state"] == "day 1 of 14", a["pilot"])
check("next steps: quotes for the right families, credit terms, one more call", any("bubble wrap, nitrile gloves" in s for s in a["steps"])
      and any("advance or cash on delivery" in s for s in a["steps"]) and any("1 more buyer conversation" in s for s in a["steps"]))
late = CR.frame(pd.DataFrame([{**R.iloc[0].to_dict(), "created": "2026-11-10"}]))
check("day 14 without the goal → stop or change families, as agreed up front",
      CR.analyse(late.iloc[0], SIG, HIST, IND, qdf, T, NAMES, quotes_mod=Q)["pilot"]["state"].startswith("NOT MET"))
young = HIST[HIST["date"] >= "2026-11-25"]
sig_new = pd.concat([SIG, pd.DataFrame([sig("B11", "Floor Cleaner 5 L", "industrial", 399, "False", rank=12, days=4, first="2026-11-26")])])
R2 = CR.command(R, qdf, "R1 add floor cleaner".split(), T, Q)[0]
ab = CR.analyse(R2.iloc[0], sig_new, young, IND, qdf, T, NAMES, quotes_mod=Q)
check("new categories: BUILDING with the date lasting verdicts start", {f["kw"]: f["verdict"] for f in ab["families"]}["floor cleaner"] == "BUILDING"
      and ab["ready_on"] == "2026-12-08" and ab["building"].get("Industrial & Scientific") == 5, (ab["ready_on"], ab["building"]))
log = pd.DataFrame(CR.log_rows(a)).astype(str)
log["date"] = "2026-11-22"
log.loc[log["family"] == "nitrile gloves", "verdict"] = "BUILDING"
ch = {f["kw"]: f["change"] for f in CR.analyse(R.iloc[0], SIG, HIST, IND, qdf, T, NAMES, log=log, quotes_mod=Q)["families"]}
check("what changed since the last report", ch["nitrile gloves"] == "BUILDING → QUOTE" and ch["bubble wrap"] == "no change", ch)

# other models
br = CR.command(None, None, "new TradeLink | brokerage | bubble wrap | budget=30000".split(), T, Q)[0]
ab = CR.analyse(br.iloc[0], SIG, HIST, {"R1|bubble wrap": 210.0}, None, T, NAMES, quotes_mod=Q)
check("brokerage: commission maths (₹2,000–5,000 per lakh; ₹6–15 lakh of orders to earn back ₹30,000)",
      ab["money"]["per_lakh"] == (2000, 5000) and ab["money"]["orders_to_recover"] == (600000.0, 1500000.0))
rf = CR.command(None, None, "new ReBoot | refurb | thinkpad, latitude | margin=2500".split(), T, Q)[0]
ar = CR.analyse(rf.iloc[0], SIG, HIST, {}, None, T, NAMES, quotes_mod=Q)
check("refurb: lasting models found, CPCB registration cost sized against your unit margin (8 units), margin-scheme GST noted",
      {f["kw"]: f["verdict"] for f in ar["families"]} == {"thinkpad": "TEST", "latitude": "TEST"}
      and ar["money"]["units_for_registration"] == 8 and any("CPCB" in c for c in ar["compliance"])
      and any("32(5)" in c for c in ar["compliance"]))
asv = CR.analyse(svc.iloc[0], SIG, HIST, {}, None, T, NAMES, quotes_mod=Q)
check("service: honest 'not visible', calls-only pilot, MSME rule DOES cover a Udyam service provider",
      asv["families"][0]["verdict"] == "NOT VISIBLE" and asv["pilot"]["need_lines"] == 0
      and any("SERVICE enterprise" in c for c in asv["compliance"]) and not any("does NOT cover" in c for c in asv["compliance"]))

# ══ insight: owner text, Live Floor, client report ═════════════════════
ot = CR.owner_text(a)
check("owner view: verdict per family, capital ceiling, the next command", "PURSUE" in ot and "Capital ceiling" in ot
      and "on advance, buyers become the limit" in ot and "/radar R1 quote" in ot, ot)
fl = OA.floor({"today": T, "radar_lines": [OA.radar_line(a)], "radar_steps": ["R1 FitPack: get quotes"]}, lambda s: s)
check("Live Floor shows the radar and puts its next step in Today", "📡 Custom radars" in fl and "R1 FitPack Supplies: day 1 of 14" in fl
      and "R1 FitPack: get quotes" in fl, fl)
html = CR.client_html(a, lambda p, q, c: Q.rfq_message(p, q, c), "hello@onezero.in")
check("client report: no bot commands, no affiliate links, the margin basis stated, ceilings not forecasts",
      "/radar" not in html and "tag=" not in html and "at 90% of Amazon's price without GST" in html
      and "not a sales forecast" in html and "capital stops being the limit" in html)
check("client report: RFQ text, rules, CA note, one card per family", "written quotation" in html and "does NOT cover" in html
      and "check the rules with your CA" in html and html.count("class='card'") == 5)
check("client steps exist and differ from the owner's", a["client_steps"] and all("/radar" not in s for s in a["client_steps"])
      and len(a["client_steps"]) < len(a["steps"]) + 1)

# ══ the machine: public signals stay public; the pass emails, previews, logs ══
pub, priv = tf.split_public(SIG)
check("client categories (industrial, office) leave the public signals; shoes and computers stay",
      set(pub["category_slug"]) == {"shoes", "computers"} and set(priv["category_slug"]) == {"industrial", "office"})
store = tf.Store()
store.write("RADAR_SIGNALS", priv)
store.write("SOURCING_HISTORY", pd.DataFrame([{"date": T, "asin": k, "ind_cost": v, "conf": "medium"} for k, v in IND.items()]))
check("radar keys survive the sourcing history read", tf.ind_costs_from(store).get("R1|bubble wrap") == 210.0)
check("the radar sees public + private signals", len(tf._radar_signals(store, pub)) == len(SIG))
docs, mails = [], []
tf.send_telegram_document = lambda path, caption="", ctype=None: docs.append((os.path.basename(path), caption))
tf.vendor.smtp_ready = lambda: True
tf.vendor.send_email = lambda to, subj, html, text="", **k: mails.append((to, subj, html))
tf.TODAY = T
R1 = CR.command(R, qdf, "R1 calls 1".split(), T, Q)[0]
out, an, lines = tf._radar_pass(store, store, R1, qdf, pub, hist=HIST, weekly=True)
check("Monday, not paid: you get a preview, the client gets nothing", not mails and docs and "not paid" in docs[0][1] and an
      and an[0]["families"][0]["verdict"] == "PURSUE", (docs, mails))
R1.loc[R1["radar_id"] == "R1", "paid"] = "yes"
docs.clear()
out, an, lines = tf._radar_pass(store, store, R1, qdf, pub, hist=HIST, weekly=True)
check("Monday, paid but never sent: still only a preview — you always see the first report before the client",
      not mails and "first report: you send it" in docs[0][1], docs)
out, an, lines = tf._radar_pass(store, store, R1, qdf, pub, hist=HIST, send=["R1"])
lg = store.read("RADAR_LOG")
check("/radar send: emailed, last_sent set, one log row per family", mails and mails[0][0] == "ops@fitpack.in"
      and "/radar" not in mails[0][2] and out.iloc[0]["last_sent"] == T and len(lg) == 5 and "emailed" in lines[0], lines)
mails.clear(); docs.clear()
out, an, lines = tf._radar_pass(store, store, out, qdf, pub, hist=HIST, weekly=True)
check("after that, Mondays email it automatically", len(mails) == 1 and not docs)
# ══ IndiaMART run: a radar family is priced, stored by its key, and kept out of your calculator ══
import calculator as C
def card(title, price_txt):
    return (f'<div class="card"><a href="https://www.indiamart.com/proddetail/{abs(hash(title))}.html">{title}</a>'
            f'<span class="price">{price_txt}</span><div class="companyname">Supplier {title[:5]}</div><span class="city">Pune</span></div>')
BW = "<html><body>" + "".join(card(t, p) for t, p in [("Bubble Wrap Roll 1 m x 50 m", "₹ 210 / Piece"),
     ("Air Bubble Wrap Roll 40 micron", "₹ 230 / Piece"), ("Bubble Wrap Packaging Roll", "₹ 250 / Piece"),
     ("Bubble Wrap Roll Heavy", "₹ 260 / Piece")]) + "</body></html>"
calc = os.path.join(TMP, "CALCULATOR.xlsx")
C.update_xlsx(calc, [{"asin": "B0LUNCH001", "title": "Steel Lunch Box 3 Containers", "category_slug": "kitchen", "trend_score": 70,
                      "signal": "📈", "price_inr": 450, "compliance": "not flagged", "url": "u"}], today=T)
store.write("CUSTOM_RADARS", CR.frame(R1.assign(keywords="bubble wrap")))
store.write("SOURCING_HISTORY", pd.DataFrame([{"date": "2026-01-01", "asin": "OLD", "ind_cost": "1", "conf": "x"}]))
urls = []
tf.fetch_html = lambda sb, url, retries=3: (urls.append(url), BW if "bubble" in url else "<html><body></body></html>")[1]
tf.new_session = lambda: None
tf.MIN_GAP_SEC = 0
tf.main_sourcing()
sh = store.read("SOURCING_HISTORY")
rows_c = C.read_xlsx(calc)
check("IndiaMART run: the family is searched by its generic words, first, and its cost saved as R1|bubble wrap",
      urls and "bubble" in urls[0] and "R1|bubble wrap" in set(sh["asin"])
      and float(sh.loc[sh["asin"] == "R1|bubble wrap", "ind_cost"].iloc[0]) > 0, (urls[:2], sh.tail(3).to_dict("records")))
check("…and your calculator gets no radar row", not any("|" in str(r.get("asin")) for r in rows_c) and len(rows_c) == 1,
      [r.get("asin") for r in rows_c])

check("version is 1.82 or later", float(tf.VERSION) >= 1.82, tf.VERSION)
print(f"\n{len(FAILS)} FAILED" if FAILS else "\nALL PASS")
sys.exit(1 if FAILS else 0)
