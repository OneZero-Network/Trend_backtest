#!/usr/bin/env python3
"""v1.83 PEARL HUNTER: the Lot Valuer (walk-away price, learns from what sold), the stock-now calendar and the pearl
watch — with their reverse-logic guards."""
import os, sys, io, shutil, subprocess, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp()
os.environ.update({"BR_OUTPUT_DIR": TMP, "BR_CATEGORIES": "kitchen,electronics,toys,home", "BR_MODE": "daily"})
for k in ("AFFILIATE_SHEET_ID", "GOOGLE_CREDENTIALS_JSON", "SMTP_HOST"):
    os.environ.pop(k, None)
import pandas as pd
import trend_fetcher as tf, lots as LV, season_buy as SB, pearl_watch as PW, custom_radar as CR, quotes as Q, operator_agent as OA

FAILS = []
def check(name, ok, info=""):
    print(("PASS " if ok else "FAIL ") + name + ("  " + str(info)[:700] if not ok else ""))
    if not ok: FAILS.append(name)

T = "2026-11-29"
def sig(asin, title, cat, price, durable="True", exit_flag=""):
    return {"asin": asin, "title": title, "category_slug": cat, "durable": durable, "exit_flag": exit_flag,
            "price_inr": str(price), "compliance": "not flagged"}
SIG = pd.DataFrame([sig("A1", "boAt Stone 350 Bluetooth Speaker 10W", "electronics", 1299),
                    sig("A2", "boAt Stone 352 Bluetooth Speaker", "electronics", 1499),
                    sig("A3", "Milton Thermosteel Flip Lid Flask 1000 ml Steel Bottle", "kitchen", 899),
                    sig("A4", "Nitrile Gloves Box of 100", "industrial", 499),
                    sig("A5", "Diwali LED String Lights 10 m", "home", 299, "False", "falling"),
                    sig("A6", "Kids Remote Control Car Toy", "toys", 999)])
MSG = """/lot new Returns pallet Nov | asking=60000 source=returns channel=meesho handling=2000 freight=3500
120 x boAt Stone 350 bluetooth speaker open box MRP 2999
80 x Milton steel bottle 1000 ml new
200 x diwali string lights 10m
50 x kids remote control car
40 x nitrile gloves box of 100
30 x unknown gadget model ZX-9 MRP 1500
15 x Generic phone covers
this line has no quantity"""

# ══ reading lot lists ══════════════════════════════════════════════════
P = LV.parse_line
check("lines: '120 x … open box MRP 2999', '… - 120 pcs - MRP ₹1,999 - grade b', 'Qty: 40 …'",
      P("120 x boAt Stone 350 speaker open box MRP 2999") == {"desc": "boAt Stone 350 speaker", "qty": 120, "condition": "open box", "mrp": 2999.0}
      and P("Bluetooth speaker - 120 pcs - MRP ₹1,999 - grade b")["qty"] == 120 and P("Bluetooth speaker - 120 pcs - MRP ₹1,999 - grade b")["mrp"] == 1999.0
      and P("Bluetooth speaker - 120 pcs - MRP ₹1,999 - grade b")["condition"] == "grade b" and P("Qty: 40 nitrile gloves")["qty"] == 40
      and P("this line has no quantity") is None and P("1234") is None, [P("Bluetooth speaker - 120 pcs - MRP ₹1,999 - grade b")])
tbl = pd.DataFrame([["Lot 7 — Chennai CFS", "", "", ""], ["Description of goods", "Qty", "Condition", "MRP"],
                    ["Steel bottle 1 litre", "80", "new", "499"], ["Bluetooth speaker", "120", "grade b", ""]], columns=list("ABCD"))
got = LV.parse_table(tbl)
check("a table with a title row above the header still reads", [(g["desc"], g["qty"], g["condition"]) for g in got]
      == [("Steel bottle 1 litre", 80, "new"), ("Bluetooth speaker", 120, "grade b")], got)
import openpyxl
wb = openpyxl.Workbook(); ws = wb.active
for r in [["Item", "Quantity", "Grade"], ["Kids remote control car", 50, "returns"], ["Nitrile gloves box of 100", 40, ""]]:
    ws.append(r)
bio = io.BytesIO(); wb.save(bio)
xl, why = LV.parse_file("lot.xlsx", bio.getvalue())
check("XLSX lot list", len(xl) == 2 and xl[0]["qty"] == 50 and not why, (xl, why))
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
def pdf(lines, text=True):
    b = io.BytesIO(); c = canvas.Canvas(b, pagesize=A4); y = 800
    for l in lines:
        if text: c.drawString(40, y, l)
        else: c.rect(40, y, 200, 10, fill=1)
        y -= 18
    c.save(); return b.getvalue()
pl, why = LV.parse_file("catalogue.pdf", pdf(["E-AUCTION CATALOGUE", "Lot 12: 120 x Bluetooth speaker grade b", "Lot 13: 300 pcs steel bottle MRP 499"]))
check("text PDF catalogue", [(g["qty"], g["mrp"]) for g in pl] == [(120, None), (300, 499.0)], (pl, why))
check("scanned PDF is said so, not guessed", LV.parse_file("scan.pdf", pdf(["x", "y"], text=False)) == ([], "scanned PDF (no text inside): send the lines as text or CSV"))

# ══ commands ═══════════════════════════════════════════════════════════
lots, lines, rep, acts = LV.command(None, None, MSG, T)
check("/lot new: 7 item lines (the junk line skipped), settings applied, sheet queued", lots.iloc[0]["lot_id"] == "L1"
      and "7 lines, 535 units" in rep and lots.iloc[0]["asking"] == "60000" and lots.iloc[0]["source"] == "returns"
      and acts == [("sheet", "L1")], rep)
check("/lot new without item lines is refused and not saved", "No item lines" in LV.command(lots, lines, "/lot new X | asking=1", T)[2]
      and len(LV.command(lots, lines, "/lot new X | asking=1", T)[0]) == 1)
check("bad settings are named", "channel is one of" in LV.command(lots, lines, "/lot L1 set channel=ebay asking=lots", T)[2]
      and "asking must be a number" in LV.command(lots, lines, "/lot L1 set channel=ebay asking=lots", T)[2])
R = CR.command(None, None, "new FitPack | consumables | nitrile gloves, bubble wrap".split(), T, Q)[0]

# ══ valuation ══════════════════════════════════════════════════════════
v = LV.value(lots.iloc[0], LV.lines_for(lines, "L1"), SIG, T, lots, R)
V = {x["desc"].split()[0].lower() + ("" if x["desc"].split()[0].lower() != "kids" else ""): x for x in v["lines"]}
check("not inspected and ~2/3 of the value needs a BIS/ISI mark check → CHECK, with how to clear it",
      v["verdict"] == "CHECK" and "66%" in v["why"] and "set inspected=yes" in v["why"], v["why"])
lotsI = lots.copy(); lotsI.loc[0, "inspected"] = "yes"
vi = LV.value(lotsI.iloc[0], LV.lines_for(lines, "L1"), SIG, T, lots, R)
check("after inspection: BID, walk-away above the asking price, no unseen haircut", vi["verdict"] == "BID"
      and vi["max_bid"] > 60000 and vi["max_bid"] > v["max_bid"] and vi["asking"] == 60000, (vi["verdict"], round(vi["max_bid"])))
check("unseen units: the source's condition less 15% (returns 0.55 × 0.85); open box 0.8 × 0.85",
      V["kids"]["cond"] == round(0.55 * 0.85, 3) and V["boat"]["cond"] == round(0.8 * 0.85, 3))
check("unmatched with an MRP: half MRP, low sell-through; unmatched without: zero",
      V["unknown"]["evidence"] == "mrp_only" and V["unknown"]["st"] == 0.3 and V["generic"]["nrv"] == 0)
check("off-season Diwali lights: sell-through cut, next date named", V["diwali"]["st"] < 0.15
      and any("next Diwali in 334 days" in f for f in V["diwali"]["flags"]), V["diwali"]["flags"])
check("toys and electronics need a mark check; the value at stake is shown", "BIS (toys QCO)" in V["kids"]["cert"]
      and v["cert_value"] > 60000, (V["kids"]["cert"], v["cert_value"]))
check("a client radar wants the gloves", v["radar_hits"] == ["R1 FitPack"] and V["nitrile"]["radar"] == ["R1 FitPack"])
check("worst case (25% fewer sell) is shown and lower", v["profit_worst"] < v["profit_at_asking"])
ot = LV.owner_text(v)
check("owner view: verdict, walk-away, break-even, mark check, concentration, client match, 'assumption until 3 lots'",
      "CHECK" in ot and "walk-away ₹" in ot and "break-even" in ot and "mark check" in ot and "a client wants some of this" in ot
      and "assumption until 3 lots close (0 so far)" in ot, ot)
lots2 = lotsI.copy(); lots2.loc[0, "gst_reclaim"] = "yes"
check("claiming GST back raises the walk-away price", LV.value(lots2.iloc[0], LV.lines_for(lines, "L1"), SIG, T)["max_bid"] > vi["max_bid"])
lots3 = lotsI.copy(); lots3.loc[0, "asking"] = "120000"
check("asking above the walk-away price → PASS", LV.value(lots3.iloc[0], LV.lines_for(lines, "L1"), SIG, T)["verdict"] == "PASS")
toy = LV.command(None, None, "/lot new Toys | asking=10000\n200 x kids remote control car\n10 x milton steel bottle 1000 ml", T)
vt = LV.value(toy[0].iloc[0], LV.lines_for(toy[1], "L1"), SIG, T)
toy[0].loc[0, "inspected"] = "yes"
vti = LV.value(toy[0].iloc[0], LV.lines_for(toy[1], "L1"), SIG, T)
check("mostly-toys lot → CHECK until you have seen the ISI marks; inspected=yes clears it and lifts value",
      vt["verdict"] == "CHECK" and "set inspected=yes" in vt["why"] and vti["verdict"] == "BID" and vti["nrv"] > vt["nrv"], (vt["why"], vti["verdict"]))
gx = LV.command(None, None, "/lot new Guess | asking=5000\n100 x mystery gadget MRP 2000\n5 x milton steel bottle 1000 ml", T)
check("value resting on unmatched lines → CHECK", LV.value(gx[0].iloc[0], LV.lines_for(gx[1], "L1"), SIG, T)["verdict"] == "CHECK")
amz = LV.command(None, None, "/lot new A | channel=amazon\n10 x milton steel bottle 1000 ml", T)
va = LV.value(amz[0].iloc[0], LV.lines_for(amz[1], "L1"), SIG, T)
check("Amazon channel uses the 2026 fee model; unknown weight is flagged", va["lines"][0]["net"] > 0
      and any("weight unknown" in f for f in va["lines"][0]["flags"]))
ret = LV.command(None, None, "/lot new R | source=returns\n10 x milton steel bottle 1000 ml", T)
check("returns stock defaults to local/WhatsApp selling (not new); surplus to Meesho",
      LV.channel_for(ret[0].iloc[0]) == "local" and LV.channel_for({"source": "surplus"}) == "meesho")
check("open-box units on Meesho are warned: listing them as new misdescribes them",
      any("misdescribes" in f for f in v["lines"][0]["flags"]) and not any("misdescribes" in f for f in
          LV.value(ret[0].iloc[0], LV.lines_for(ret[1], "L1"), SIG, T)["lines"][0]["flags"]))
check("nothing readable → NO LINES; nothing sellable → PASS", LV.value({"lot_id": "L9"}, [], SIG, T)["verdict"] == "NO LINES"
      and LV.value({"lot_id": "L9", "asking": "100"}, [{"desc": "zzz qqq", "qty": 5, "condition": "", "mrp": None}], SIG, T)["verdict"] == "PASS")

# spreadsheet = code
v = vi                                           # the rest uses the inspected valuation
p = LV.sheet(v, os.path.join(TMP, "lot_L1.xlsx"))
if shutil.which("soffice"):
    out = os.path.join(TMP, "calc"); subprocess.run(["soffice", "--headless", "--calc", "--convert-to", "xlsx", "--outdir", out, p],
                                                    capture_output=True, timeout=180)
    w = openpyxl.load_workbook(os.path.join(out, "lot_L1.xlsx"), data_only=True)["Summary"]
    check("the sheet's live formulas give the same NRV, walk-away, break-even and profit as the valuer",
          abs(w["B2"].value - v["nrv"]) < 1 and abs(w["B5"].value - v["max_bid"]) < 1 and abs(w["B6"].value - v["breakeven"]) < 1
          and abs(w["B7"].value - v["profit_at_asking"]) < 1, [w[f"B{r}"].value for r in range(2, 8)])
else:
    print("SKIP LibreOffice parity")

# outcomes: bid, won, stop rule, calibration
lots, lines, rep, _ = LV.command(lots, lines, "/lot L1 bid 70000", T)
check("a bid above the walk-away price is warned (once valued)", "noted" in rep)
lots.loc[0, "max_bid"] = f"{v['max_bid']:.0f}"
check("…with the number", f"above your ₹{v['max_bid']:,.0f}" in LV.command(lots, lines, f"/lot L1 bid {v['max_bid'] + 5000:.0f}", T)[2])
lots, lines, rep, _ = LV.command(lots, lines, "/lot L1 won 58000 2026-10-25", T)
check("/lot won: price, date, and the stop rule stated at purchase", lots.iloc[0]["status"] == "won" and "Stop rule, agreed now" in rep
      and lots.iloc[0]["bought_on"] == "2026-10-25", rep)
lots.loc[0, "units"] = "535"
lots, lines, rep, _ = LV.command(lots, lines, "/lot L1 sold 150 40000", T)
lots, lines, rep, _ = LV.command(lots, lines, "/lot L1 sold 50 15000", T)
lots, lines, _, _ = LV.command(lots, lines, "/lot L1 cost 2500 transport", T)
st = LV.stop_rule(lots.iloc[0].to_dict(), today=T)
check("day 35, 37% sold → STOP: no next lot until this clears", lots.iloc[0]["units_sold"] == "200" and st["day"] == 35
      and st["state"].startswith("STOP") and round(st["sell"], 2) == 0.37, st)
lots.loc[0, ["units_sold", "revenue"]] = ["400", "90000"]
check("70%+ sold at ≥15% margin → MET", LV.stop_rule(lots.iloc[0].to_dict(), today=T)["met"])
check("Live Floor puts a missed stop rule at the top of Today", OA.todos({"lot_steps": ["L1 X: stop rule — STOP"]})[0].startswith("L1 X"))
closed = pd.DataFrame([{"lot_id": f"L{i}", "status": "closed", "units": "100", "units_sold": "30", "pred_sell": "0.6"} for i in range(3)])
check("calibration: none until 3 lots close; then actual ÷ predicted (here 0.5), bounded",
      LV.calibration(closed.iloc[:2]) == (1.0, 2) and LV.calibration(closed) == (0.5, 3))
vc = LV.value(lots.iloc[0], LV.lines_for(lines, "L1"), SIG, T, closed)
check("a calibrated valuer halves sell-through and says so", vc["cal"] == 0.5 and "calibrated on 3 closed lots" in LV.owner_text(vc)
      and vc["nrv"] < v["nrv"])
html = LV.client_html(v, "hello@onezero.in")
check("client lot check: no commands, method stated", "/lot" not in html and "inspect before you bid" in html and "Walk-away price" in html)

# ══ stock-now calendar ═════════════════════════════════════════════════
E = {e["event"]: e for e in SB.events(T)}
check("29 Nov: Makar Sankranti in its buy window — order by 30 Nov; Valentine's by 31 Dec; Christmas = promote only",
      E["Makar Sankranti/Lohri/Pongal"]["phase"] == "stock" and E["Makar Sankranti/Lohri/Pongal"]["order_by"] == "2026-11-30"
      and E["Valentine's"]["order_by"] == "2026-12-31" and E["Christmas/New Year"]["phase"] == "promote"
      and E["Mother's/Father's Day"]["phase"] == "early" and E["Winter"]["phase"] == "promote")
idx = pd.date_range("2021-11-28", "2026-11-22", freq="W")
check("5-year Trends shape: peak month and how far above a normal month",
      SB.trend_shape(pd.DataFrame({"teddy bear": [80 if d.month == 2 else 20 for d in idx]}, index=idx), "teddy bear")
      == {"status": "ok", "peak_month": 2, "amplitude": 4.0, "months_high": "2"}
      and SB.trend_shape(pd.DataFrame({"x": [0] * len(idx)}, index=idx), "x")["status"] == "unmeasured")
cache = pd.DataFrame([{"kw": "kite", "fetched": T}, {"kw": "teddy bear", "fetched": "2026-08-01"}])
need = SB.to_refresh(cache, T, SB.events(T))
check("Trends refresh: only buy-window families, missing or stale, 6 a run", "kite" not in need and len(need) == 6
      and need[0] == "kite charkhi", need)
rows = SB.sourcing_rows(T, recent={"S|Makar Sankranti/Lohri/Pongal|kite"})
check("IndiaMART rows for buy-window families, keyed S|event|family", rows[0]["asin"] == "S|Makar Sankranti/Lohri/Pongal|kite charkhi"
      and all(r["asin"].startswith("S|") for r in rows))
ct = SB.text(SB.build(T, pd.DataFrame([{"kw": "teddy bear", "fetched": T, "status": "ok", "peak_month": "2", "amplitude": "4.0"}]),
                      {"S|Valentine's|teddy bear": 85.0}))
check("calendar text: order-by dates, sizes or 'not measured', IndiaMART cost, the trap, and no invented selling price",
      "order by 2026-11-30" in ct and "teddy bear: peaks Feb, ×4.0" in ct and "~₹85" in ct and "size not measured yet" in ct
      and "manja is banned" in ct and "selling price shows on the lists" in ct, ct)

# ══ pearl watch ════════════════════════════════════════════════════════
page = ('<a href="/notices/E-Auction-Notice-12.pdf">E-Auction Notice 12</a> <a href="/rti.pdf">RTI manual</a> '
        '<a href="https://x.gov.in/disposal/lot7.pdf">Disposal of seized goods</a> <a href="/notices/page.html">auction page</a>')
L = PW.links(page, "https://customs.example.gov.in/auctions/")
check("only notice PDFs, made absolute", [u for u, _ in L] == ["https://customs.example.gov.in/notices/E-Auction-Notice-12.pdf",
                                                              "https://x.gov.in/disposal/lot7.pdf"], L)
goods = pdf(["E-AUCTION OF UNCLEARED CARGO", "Lot 3: 1200 Bluetooth speakers (as is where is)", "Lot 4: 300 kids toy cars",
             "EMD Rs. 25,000 per lot", "Inspection on 02.12.2026", "This is the 4th auction: sold irrespective of reserve price"])
cars = pdf(["E-auction of vehicles", "Bidding allowed only for vehicle scrappers registered under the 2021 Rules", "Lot 1: old car"])
FILES = {"https://c.gov.in/list": (200, page.replace("/notices/E-Auction-Notice-12.pdf", "/goods.pdf").replace("https://x.gov.in/disposal/lot7.pdf", "/cars.pdf")),
         "https://c.gov.in/goods.pdf": (200, goods), "https://c.gov.in/cars.pdf": (200, cars)}
found, probs = PW.sweep(["https://c.gov.in/list", "https://down.gov.in/x"], set(), ["speaker", "toy"],
                        lambda u: FILES.get(u, (404, b"")), T)
F = {f["url"].rsplit("/", 1)[-1]: f for f in found}
check("sweep: goods notice read for your words and its conditions; the vehicle notice skipped with the reason; a dead source reported",
      len(F["goods.pdf"]["hits"]) == 2 and F["goods.pdf"]["conditions"].get("EMD") == "25,000"
      and "may sell below reserve" in F["goods.pdf"]["conditions"] and F["cars.pdf"]["skip"] == "vehicles — registered scrappers only"
      and probs == ["https://down.gov.in/x: HTTP 404"], (found, probs))
again, _ = PW.sweep(["https://c.gov.in/list"], {f["url"] for f in found}, ["speaker"], lambda u: FILES.get(u, (404, b"")), T)
check("notices already read are not read again", again == [])
pm = PW.message(found, probs)
check("message: hits first, skips named, 'a lead, not a deal' with the /lot caption", pm.index("goods.pdf") < pm.index("cars.pdf")
      and "⏭ vehicles" in pm and "/lot new" in pm and "HTTP 404" in pm, pm)

# ══ the machine ════════════════════════════════════════════════════════
store = tf.Store()
docs, mails = [], []
tf.send_telegram_document = lambda path, caption="", ctype=None: docs.append((os.path.basename(path), caption))
tf.vendor.smtp_ready = lambda: True
tf.vendor.send_email = lambda to, subj, html, text="", **k: mails.append((to, subj, html))
tf.TODAY = T
lots, lines, _, acts = LV.command(None, None, MSG, T)
lots.loc[0, ["email", "inspected"]] = ["buyer@shop.in", "yes"]
out, vals, ln = tf._lot_pass(store, lots, lines, R, SIG, acts + [("send", "L1")])
check("nightly pass: the lot is valued and stored, its sheet sent, the client's check emailed (only when asked)",
      out.iloc[0]["verdict"] == "BID" and float(out.iloc[0]["max_bid"]) > 60000 and docs and docs[0][0].startswith("lot_L1")
      and mails and mails[0][0] == "buyer@shop.in" and "/lot" not in mails[0][2], (docs, ln))
won = out.copy(); won.loc[0, ["status", "bought_price", "bought_on", "max_bid"]] = ["won", "58000", "2026-11-20", "1"]
o2, v2, _ = tf._lot_pass(store, won, lines, R, SIG, [])
check("a bought lot keeps the valuation it was bought on, and shows its stop rule", o2.iloc[0]["max_bid"] == "1" and v2[0]["stop"]["day"] == 9)
fl = OA.floor({"today": T, "lot_lines": [OA.lot_line(v2[0])]}, lambda s: s)
check("Live Floor lists the lot with its walk-away and stop-rule state", "📦 Lots:" in fl and "L1 Returns pallet Nov: BID" in fl and "day 9 of 30" in fl, fl)
check("operator parses /lot", OA.parse_command("/lot L1 sold 3 900")[0] == "lot")
# IndiaMART run prices the calendar's families (the '/' in the key is made safe for debug files)
import calculator as C
calc = os.path.join(TMP, "CALCULATOR.xlsx")
C.update_xlsx(calc, [{"asin": "B0LUNCH001", "title": "Steel Lunch Box 3 Containers", "category_slug": "kitchen", "trend_score": 70,
                      "signal": "📈", "price_inr": 450, "compliance": "not flagged", "url": "u"}], today=T)
store.write("SOURCING_HISTORY", pd.DataFrame([{"date": "2026-01-01", "asin": "OLD", "ind_cost": "1", "conf": "x"}]))
urls = []
tf.fetch_html = lambda sb, url, retries=3: (urls.append(url), "<html><body>nothing</body></html>")[1]
tf.new_session = lambda: None
tf.MIN_GAP_SEC = 0
tf.main_sourcing()
check("IndiaMART run searches the buy-window families (kite first) without breaking on the event names",
      any("kite" in u for u in urls[:2]), urls[:3])
check("version is 1.83 or later", float(tf.VERSION) >= 1.83, tf.VERSION)
print(f"\n{len(FAILS)} FAILED" if FAILS else "\nALL PASS")
sys.exit(1 if FAILS else 0)
