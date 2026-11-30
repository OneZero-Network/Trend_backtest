"""v1.83 LOT VALUER — "what is this lot worth to us, and what is the most we should pay?"

A lot (customs auction, e-commerce returns, overstock, export surplus, a dealer's WhatsApp list) is valued line by line
against what Bazaar Radar sees selling on Amazon.in, then every cost between the bid and the money is taken off:
GST on the bid, handling, freight, repair, the selling channel's fees, unsold stock dumped at salvage, and the capital
tied up while it sells. Out comes a MAXIMUM BID at the target margin — the walk-away price — and, once lots are bought
and sold, the valuer learns its sell-through from what actually happened.

Reverse logic built in:
  • A cheap lot is cheap for a reason → every line carries its flags (certification, season, unmatched).
  • You have not seen most units → unseen lots get the source's typical condition and a 15% haircut.
  • An unmatched line is not worth its MRP → MRP lines get half value and low sell-through; lines with neither: zero.
  • A lot whose value rests on guesses is not a bid → over 40% of value from low-confidence lines = CHECK, not BID.
  • A seasonal lot bought after its season locks capital for a year → sell-through cut, flagged with the next date.
  • Winning is not the goal → the verdict is a walk-away price, and the stop rule for a bought lot is set at purchase.
  • Assumptions are guesses until lots close → after 3 closed lots, sell-through is scaled by what really sold.
"""
import io
import math
import re
from datetime import date

import pandas as pd

import compliance
import fees
import season

LOT_COLS = ["lot_id", "name", "client", "email", "source", "asking", "channel", "gst_pct", "gst_reclaim", "handling",
            "freight", "repair", "months", "inspected", "target", "status", "created", "max_bid", "nrv", "pred_sell",
            "units", "bought_price", "bought_on", "units_sold", "revenue", "extra_costs", "verdict", "notes"]
LINE_COLS = ["lot_id", "line", "desc", "qty", "condition", "mrp"]
DEFAULTS = {"source": "other", "channel": "", "gst_pct": "18", "gst_reclaim": "no", "handling": "0", "freight": "0",
            "repair": "0", "months": "2", "inspected": "no", "target": "25", "status": "valued", "units_sold": "0",
            "revenue": "0", "extra_costs": "0"}
SETTABLE = {"asking": "asking", "source": "source", "channel": "channel", "gst": "gst_pct", "reclaim": "gst_reclaim",
            "handling": "handling", "freight": "freight", "repair": "repair", "months": "months", "inspected": "inspected",
            "target": "target", "client": "client", "email": "email", "name": "name"}
NUMERIC = {"asking", "gst_pct", "handling", "freight", "repair", "months", "target"}
OPEN = ("valued", "bid")
HELD = ("won",)

# Condition → share of the matched Amazon price a buyer will pay for this unit. ASSUMED, editable here.
CONDITION = {"new": 1.0, "sealed": 1.0, "fresh": 1.0, "open box": 0.8, "open-box": 0.8, "openbox": 0.8, "grade a": 0.75,
             "a grade": 0.75, "grade b": 0.55, "b grade": 0.55, "grade c": 0.35, "c grade": 0.35, "used": 0.5,
             "refurbished": 0.6, "returns": 0.55, "return": 0.55, "damaged": 0.15, "defective": 0.1, "scrap": 0.05}
SOURCE_DEFAULT = {"customs": 0.5, "returns": 0.55, "surplus": 0.9, "overstock": 0.9, "liquidation": 0.6, "other": 0.35}
UNSEEN_HAIRCUT = 0.85
# Sell-through within the lot's months, by what our lists show. ASSUMED until 3 lots close (then calibrated).
SELL_THROUGH = {"lasting": 0.8, "on_list": 0.6, "slipping": 0.4, "mrp_only": 0.3, "none": 0.0}
SALVAGE = 0.10            # unsold units dumped to a stock-lot dealer at 10% of resale
MRP_VALUE = 0.5           # an unmatched line with an MRP: half of MRP before condition
CAPITAL_RATE = 0.02       # 2% a month: what tied-up money costs (or earns elsewhere)
LOW_CONF_MAX = 0.40
CERT_MAX = 0.30           # over 30% of value needing a certification check → CHECK (an unmarked toy is not sellable)
CONCENTRATION = 0.40      # one item over 40% of the value → say so: inspect that one first
CAL_MIN_LOTS, CAL_BOUNDS = 3, (0.5, 1.2)
STOP_DAYS, STOP_SELL, STOP_MARGIN = 30, 0.60, 0.15
# Channel → (price you get as a share of Amazon's, fee share of the ex-GST price). Amazon uses fees.py instead.
CHANNELS = {"amazon": (1.0, None), "meesho": (0.8, 0.05), "local": (0.75, 0.03), "whatsapp": (0.75, 0.03),
            "b2b": (0.6, 0.0), "dealer": (0.45, 0.0)}
DELIVERY = {"meesho": 70.0, "local": 40.0, "whatsapp": 40.0, "b2b": 10.0, "dealer": 0.0}   # ASSUMED ₹/unit to reach the buyer
STOP = {"pcs", "pc", "nos", "no", "units", "unit", "pieces", "piece", "qty", "quantity", "lot", "set", "sets", "of", "the",
        "and", "with", "for", "x", "mrp", "rs", "inr", "assorted", "mixed", "brand", "new", "pack"}


def _f(v):
    try:
        x = float(str(v).replace(",", "").replace("₹", "").replace("%", "").strip())
        return None if x != x else x
    except (TypeError, ValueError):
        return None


def _s(v):
    v = "" if v is None else str(v)
    return "" if v.lower() in ("nan", "none") else v.strip()


def frame(df, cols=LOT_COLS):
    if df is None or getattr(df, "empty", True):
        return pd.DataFrame(columns=cols)
    df = df.copy().astype(str)
    for c in cols:
        if c not in df:
            df[c] = ""
    return df[cols].replace({"nan": "", "None": ""})


# ─── reading a manifest ────────────────────────────────────────────────
_QTY = re.compile(r"(?:^|\s)(?:qty[:\s]*)?(\d{1,6})\s*(?:x|×|pcs?|nos?|units?|pieces?|qty)\b|(?:qty|quantity)[:\s]*(\d{1,6})|^\s*(\d{1,6})\s+", re.I)
_MRP = re.compile(r"(?:mrp|₹|rs\.?|inr)\s*[:\-]?\s*([\d,]+(?:\.\d+)?)", re.I)
_COND = re.compile(r"\b(" + "|".join(sorted((re.escape(k) for k in CONDITION), key=len, reverse=True)) + r")\b", re.I)


def parse_line(text):
    """'120 x boAt Stone 350 speaker, open box, MRP 1999' → {'desc','qty','condition','mrp'} or None."""
    t = str(text or "").strip().strip("-•*·").strip()
    if len(t) < 3 or not re.search(r"[a-z]", t, re.I):
        return None
    mrp = None
    m = _MRP.search(t)
    if m:
        mrp = _f(m.group(1))
        t2 = t[:m.start()] + " " + t[m.end():]
    else:
        t2 = t
    q = _QTY.search(t2)
    if not q:
        return None
    qty = int(next(g for g in q.groups() if g))
    t3 = (t2[:q.start()] + " " + t2[q.end():]).strip()
    c = _COND.search(t3)
    cond = c.group(1).lower() if c else ""
    if c:
        t3 = t3[:c.start()] + " " + t3[c.end():]
    desc = re.sub(r"\s+", " ", re.sub(r"[|,;:()\[\]]+", " ", t3)).strip(" -–")
    if not desc or qty <= 0:
        return None
    return {"desc": desc[:120], "qty": qty, "condition": cond, "mrp": mrp}


def parse_text(text):
    return [x for x in (parse_line(l) for l in str(text or "").splitlines()) if x]


def _pick(cols, *names):
    for c in cols:
        lc = str(c).strip().lower()
        if any(n == lc or lc.startswith(n) or n in lc for n in names):
            return c
    return None


DESC_NAMES = ("description", "item", "product", "goods", "particular", "name")
QTY_NAMES = ("qty", "quantity", "pcs", "nos", "units")


def parse_table(df):
    """A spreadsheet / CSV manifest → lines. Finds the description, quantity, condition and MRP columns by name; the
    header row may sit below a title row (catalogues often have one)."""
    if df is None or df.empty:
        return []
    cols = [str(c) for c in df.columns]
    if not (_pick(cols, *DESC_NAMES) and _pick(cols, *QTY_NAMES)):
        for k in range(min(6, len(df))):
            row = [str(x) for x in df.iloc[k].tolist()]
            if _pick(row, *DESC_NAMES) and _pick(row, *QTY_NAMES):
                df = df.iloc[k + 1:].reset_index(drop=True)
                df.columns = row
                break
        else:
            return []
    cols = [str(c) for c in df.columns]
    d, q = _pick(cols, *DESC_NAMES), _pick(cols, *QTY_NAMES)
    cnd, mr = _pick(cols, "condition", "grade", "status"), _pick(cols, "mrp", "price", "value", "rate")
    out = []
    for _, r in df.iterrows():
        desc, qty = _s(r.get(d)), _f(r.get(q))
        if not desc or not qty or qty <= 0:
            continue
        cond = _s(r.get(cnd)).lower() if cnd else ""
        out.append({"desc": desc[:120], "qty": int(qty), "condition": cond if cond in CONDITION else "",
                    "mrp": _f(r.get(mr)) if mr else None})
    return out


def parse_file(name, data):
    """(file name, bytes or text) → (lines, note). CSV/TSV/TXT, XLSX, PDF (text PDFs; scanned ones are said so)."""
    n = str(name or "").lower()
    try:
        if n.endswith((".xlsx", ".xlsm")):
            sheets = pd.read_excel(io.BytesIO(data), sheet_name=None, header=0, dtype=str)
            lines = []
            for df in sheets.values():
                lines += parse_table(df)
            return lines, "" if lines else "no sheet had description + quantity columns"
        if n.endswith(".pdf"):
            import pdfplumber
            text, tables = [], []
            with pdfplumber.open(io.BytesIO(data)) as pdf:
                for p in pdf.pages[:40]:
                    text.append(p.extract_text() or "")
                    for t in p.extract_tables() or []:
                        if t and len(t) > 1:
                            tables.append(pd.DataFrame(t[1:], columns=[str(c) for c in t[0]]))
            lines = []
            for t in tables:
                lines += parse_table(t)
            if not lines:
                lines = parse_text("\n".join(text))
            if not "".join(text).strip():
                return [], "scanned PDF (no text inside): send the lines as text or CSV"
            return lines, "" if lines else "no lines with a quantity found in the PDF"
        text = data.decode("utf-8", "replace") if isinstance(data, (bytes, bytearray)) else str(data)
        for sep in (",", "\t", ";"):
            try:
                df = pd.read_csv(io.StringIO(text), sep=sep, dtype=str)
                if len(df.columns) >= 2:
                    got = parse_table(df)
                    if got:
                        return got, ""
            except Exception:
                pass
        got = parse_text(text)
        return got, "" if got else "no lines with a quantity found"
    except Exception as exc:
        return [], f"could not read {name}: {exc}"


# ─── matching a line to what sells ─────────────────────────────────────
def _stem(w):
    w = w.lower()
    if len(w) > 4 and w.endswith(("ches", "shes", "sses", "xes")):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def _tok(text):
    return {_stem(t) for t in re.findall(r"[a-z][a-z0-9]+|\d+[a-z]+", str(text).lower()) if _stem(t) not in STOP and len(t) > 1}


def match(desc, signals, min_share=0.6):
    """Products whose titles hold ≥60% of the line's words (at least 2, or 1 for one-word lines)."""
    if signals is None or signals.empty or "title" not in signals:
        return pd.DataFrame()
    need = _tok(desc)
    if not need:
        return signals.iloc[0:0]
    k = max(1 if len(need) == 1 else 2, math.ceil(len(need) * min_share))
    s = signals
    if "non_product" in s:
        s = s[s["non_product"].fillna("").astype(str).isin(["", "nan"])]
    keep = [len(need & _tok(t)) >= k for t in s["title"].astype(str)]
    return s[keep]


def evidence(m):
    if m is None or m.empty:
        return "none"
    dur = m["durable"].astype(str).str.lower().isin(["true", "1"]) if "durable" in m else pd.Series(False, index=m.index)
    fall = m["exit_flag"].fillna("").astype(str).eq("falling") if "exit_flag" in m else pd.Series(False, index=m.index)
    if (dur & ~fall).any():
        return "lasting"
    if fall.all():
        return "slipping"
    return "on_list"


# ─── valuation ─────────────────────────────────────────────────────────
def calibration(lots):
    """→ (multiplier, closed lots used). Actual sell-through ÷ predicted, over closed lots, bounded; 1.0 until 3 lots."""
    l = frame(lots)
    c = l[l["status"].isin(["sold", "closed"])]
    ratios = []
    for _, r in c.iterrows():
        u, s, p = _f(r["units"]), _f(r["units_sold"]), _f(r["pred_sell"])
        if u and p:
            ratios.append((s or 0) / u / p)
    if len(ratios) < CAL_MIN_LOTS:
        return 1.0, len(ratios)
    m = sum(ratios) / len(ratios)
    return max(CAL_BOUNDS[0], min(CAL_BOUNDS[1], m)), len(ratios)


def _p(lot, col):
    v = _f(lot.get(col))
    return v if v is not None else _f(DEFAULTS.get(col)) or 0.0


def channel_for(lot):
    """The channel you set, else the legal default for the source: returns / customs / liquidation stock is not new,
    so it goes to local, WhatsApp and dealer buyers; surplus and overstock can go on Meesho."""
    ch = _s(lot.get("channel")).lower()
    if ch:
        return ch
    return "local" if (_s(lot.get("source")).lower() or "other") in ("returns", "customs", "liquidation", "other") else "meesho"


def value_line(ln, signals, lot, today, cal=1.0, radars=None):
    src = _s(lot.get("source")).lower() or "other"
    ch = channel_for(lot)
    pf, fee_share = CHANNELS.get(ch, CHANNELS["meesho"])
    gst = _p(lot, "gst_pct") / 100
    m = match(ln["desc"], signals)
    ev = evidence(m)
    prices = pd.to_numeric(m.get("price_inr", pd.Series(dtype=float)), errors="coerce").dropna() if len(m) else pd.Series(dtype=float)
    amz = float(prices.median()) if len(prices) else None
    cond = CONDITION.get(_s(ln.get("condition")).lower(), SOURCE_DEFAULT.get(src, SOURCE_DEFAULT["other"]))
    if _s(lot.get("inspected")).lower() not in ("yes", "true", "1"):
        cond *= UNSEEN_HAIRCUT
    conf = "high" if amz and ev == "lasting" else "medium" if amz else "low"
    if amz:
        resale = amz * cond * pf
    elif ln.get("mrp"):
        resale, ev = float(ln["mrp"]) * MRP_VALUE * cond * pf, "mrp_only"
    else:
        resale = 0.0
    st = SELL_THROUGH.get(ev, 0.0) * cal
    flags = []
    comp = compliance.compliance_flags(ln["desc"], str(m["category_slug"].mode().iloc[0]) if len(m) and "category_slug" in m else "")
    cert = ""
    if comp.startswith("REVIEW"):
        seen, tags = set(), []
        for t in comp.replace("REVIEW: ", "").split(";"):
            key = re.sub(r"\W+", " ", t.split("—")[0].split("(")[0]).strip().lower()[:12]
            if key and key not in seen:
                seen.add(key)
                tags.append(t.split("—")[0].strip())
        cert = ", ".join(tags)[:60]
        flags.append(f"check the mark on each unit: {cert}")
    sf = compliance.seasonal_flag(ln["desc"])
    if sf:
        w = season.window(sf, today)
        months = _p(lot, "months")
        if not w["affiliate_ok"] and not w["stock_ok"] and not (w.get("days_to") and w["days_to"] <= months * 30):
            st *= 0.3
            nxt = f"next {w['event']} in {w['days_to']} days" if w.get("days_to") else f"{w['event']} is over"
            flags.append(f"off-season ({nxt}): most of it waits, capital locked")
    if ev == "slipping":
        flags.append("slipping on Amazon lists")
    if ch in ("amazon", "meesho") and cond < 0.99 * (UNSEEN_HAIRCUT if _s(lot.get("inspected")).lower() not in ("yes", "true", "1") else 1):
        flags.append("not new: listing it as new on Amazon/Meesho misdescribes it — sell as open-box (local, WhatsApp, "
                     "dealers) or apply for Amazon Renewed")
    # what one unit brings in after the channel takes its share
    ex = resale / (1 + gst) if resale else 0.0
    if ch == "amazon" and resale:
        e = fees.economics(resale, cost=0, kg=fees.weight_kg(ln["desc"]))
        net = e["profit"] if e.get("profit") is not None else (ex - e["fees"] - 75 * (1 + 2 * 0.08 / 0.92))
        if e.get("profit") is None:
            flags.append("weight unknown: ₹75 Easy Ship fee assumed")
    else:
        net = ex * (1 - (fee_share or 0)) - (DELIVERY.get(ch, 0.0) if resale else 0.0)
    net = max(0.0, net - _p(lot, "repair"))
    qty = int(ln["qty"])
    nrv = qty * (st * net + (1 - st) * net * SALVAGE)
    rad = []
    if radars is not None and len(radars):
        import custom_radar
        one = pd.DataFrame([{"title": ln["desc"]}])
        for _, r in radars[radars["status"].isin(custom_radar.OPEN)].iterrows():
            if any(len(custom_radar.matches(one, k)) for k in custom_radar.keywords(r)):
                rad.append(f"{r['radar_id']} {r['client']}")
    return {"desc": ln["desc"], "qty": qty, "condition": ln.get("condition") or f"{src} default", "mrp": ln.get("mrp"),
            "match_n": int(len(m)), "match": str(m.iloc[0]["title"])[:60] if len(m) else "", "amz": amz, "evidence": ev,
            "cond": round(cond, 3), "resale": resale, "net": net, "st": st, "nrv": nrv, "conf": conf, "flags": flags,
            "cert": cert, "radar": rad}


def value(lot, lines, signals, today, lots=None, radars=None, budget=None, budget_reasons=()):
    """→ dict with the lines, NRV, costs, maximum bid, verdict, and the stop rule."""
    lot = {c: _s(v) for c, v in dict(lot).items()}
    cal, ncal = calibration(lots)
    vals = [value_line(l, signals, lot, today, cal, radars) for l in lines]
    nrv = sum(v["nrv"] for v in vals)
    units = sum(v["qty"] for v in vals)
    low = sum(v["nrv"] for v in vals if v["conf"] == "low")
    certv = sum(v["nrv"] for v in vals if v["cert"])
    top = max(vals, key=lambda x: x["nrv"]) if vals else None
    gst = _p(lot, "gst_pct") / 100
    reclaim = _s(lot.get("gst_reclaim")).lower() in ("yes", "true", "1", "reclaim")
    g_cost = 0.0 if reclaim else gst                   # GST is a cost unless you claim it back on GST invoices
    H, F, months = _p(lot, "handling"), _p(lot, "freight"), _p(lot, "months")
    target = _p(lot, "target") / 100
    cap = CAPITAL_RATE * months
    def profit(b):
        return nrv - b * (1 + g_cost) - H - F - cap * (b * (1 + gst) + H + F)
    denom = 1 + g_cost + cap * (1 + gst)
    max_bid = max(0.0, (nrv * (1 - target) - H - F - cap * (H + F)) / denom)
    breakeven = max(0.0, (nrv - H - F - cap * (H + F)) / denom)
    asking = _f(lot.get("asking"))
    worst_nrv = sum(v["qty"] * (0.75 * v["st"] * v["net"] + (1 - 0.75 * v["st"]) * v["net"] * SALVAGE) for v in vals)
    out = {"lot": lot, "lines": vals, "nrv": nrv, "units": units, "low_share": (low / nrv) if nrv else 1.0, "max_bid": max_bid,
           "cert_value": certv, "cert_share": (certv / nrv) if nrv else 0.0,
           "top": ({"desc": top["desc"], "share": top["nrv"] / nrv} if top and nrv else None),
           "breakeven": breakeven, "asking": asking, "cal": cal, "ncal": ncal, "pred_sell": (sum(v["qty"] * v["st"] for v in vals) / units) if units else 0,
           "costs": {"gst": g_cost, "gst_cash": gst, "handling": H, "freight": F, "capital_rate": cap, "target": target,
                     "months": months, "reclaim": reclaim}}
    if asking:
        out["profit_at_asking"] = profit(asking)
        out["profit_worst"] = worst_nrv - asking * (1 + g_cost) - H - F - cap * (asking * (1 + gst) + H + F)
        out["margin_at_asking"] = out["profit_at_asking"] / nrv if nrv else None
    if not vals:
        verdict, why = "NO LINES", "nothing in the list could be read as 'quantity + item'"
    elif nrv <= 0:
        verdict, why = "PASS", "nothing in it matches what sells, and no MRPs to fall back on"
    elif out["low_share"] > LOW_CONF_MAX:
        verdict, why = "CHECK", (f"{out['low_share'] * 100:.0f}% of the value rests on unmatched lines — get model names, "
                                 "photos or an inspection before bidding")
    elif out["cert_share"] > CERT_MAX and _s(lot.get("inspected")).lower() not in ("yes", "true", "1"):
        verdict, why = "CHECK", (f"₹{certv:,.0f} ({out['cert_share'] * 100:.0f}%) of the value needs a BIS/ISI mark check — "
                                 "units without the mark cannot be sold. Inspect a sample; once you have seen the marks, "
                                 f"/lot {lot.get('lot_id', 'L1')} set inspected=yes")
    elif asking and asking > max_bid:
        verdict, why = "PASS", f"asking ₹{asking:,.0f} is above the ₹{max_bid:,.0f} walk-away price"
    else:
        verdict, why = "BID", f"bid up to ₹{max_bid:,.0f}" + (f" (asking ₹{asking:,.0f} leaves ₹{max_bid - asking:,.0f} of room)" if asking else "")
    if budget is not None and verdict == "BID":                 # v1.85: the Capital Guard's next-bet limit
        outlay = (asking or max_bid) * (1 + g_cost) + H + F
        if budget <= 0:
            verdict, why = "HOLD", "capital rule: " + (budget_reasons[0] if budget_reasons else "no bet allowed now")
        elif outlay > budget:
            verdict, why = "PASS", (f"₹{outlay:,.0f} all-in is over your next-bet limit of ₹{budget:,.0f} — a good lot, "
                                    "but not one this capital can carry; offer it to a client radar or a dealer instead")
    out["budget"] = budget
    out["verdict"], out["why"] = verdict, why
    out["radar_hits"] = sorted({r for v in vals for r in v["radar"]})
    out["stop"] = stop_rule(lot, units, today)
    return out


def stop_rule(lot, units=None, today=None):
    """For a bought lot: by day 30, ≥60% of units sold and ≥15% real margin — agreed at purchase, not after."""
    if _s(lot.get("status")) not in ("won", "sold", "closed") or not _s(lot.get("bought_on")):
        return None
    try:
        day = (date.fromisoformat(str(today or date.today())[:10]) - date.fromisoformat(_s(lot["bought_on"])[:10])).days
    except ValueError:
        return None
    u = units or _f(lot.get("units")) or 0
    sold, rev = _f(lot.get("units_sold")) or 0, _f(lot.get("revenue")) or 0
    cost = (_f(lot.get("bought_price")) or 0) + (_f(lot.get("extra_costs")) or 0)
    st = sold / u if u else 0
    mg = (rev - cost) / rev if rev else None
    ok = st >= STOP_SELL and mg is not None and mg >= STOP_MARGIN
    if ok:
        state = "MET — the next lot is allowed"
    elif day >= STOP_DAYS:
        state = "STOP — do not buy the next lot until this one clears; sell the rest as a lot to a dealer"
    else:
        state = f"day {day} of {STOP_DAYS}"
    return {"day": day, "sell": st, "margin": mg, "state": state, "met": ok}


# ─── owner commands ────────────────────────────────────────────────────
HELP = ("Lot Valuer:\n/lot new <name> | asking=50000 source=customs·returns·surplus·other [channel=local·meesho·amazon·b2b·dealer] "
        "handling=2000 freight=3000 [inspected=yes reclaim=yes months=2 repair=0 target=25]\n<one line per item: 120 x boAt "
        "Stone 350 speaker open box MRP 1999>\n(or send the list as CSV / XLSX / PDF with that first line as the caption)\n"
        "/lot L1 add <line> · set k=v · bid <₹> · won <₹> · lost · pass · sold <units> <₹> · cost <₹> <note> · close · "
        "sheet · send · show · /lot list · /lots")


def _row(lots, lid):
    idx = lots.index[lots["lot_id"].str.upper() == str(lid).upper()]
    return idx[0] if len(idx) else None


def _set(lots, i, pairs):
    bad = []
    for p in pairs:
        if "=" not in p:
            continue
        k, v = p.split("=", 1)
        col, v = SETTABLE.get(k.strip().lower()), v.strip().strip('"')
        if not col:
            bad.append(f"unknown setting '{k}'")
        elif col in NUMERIC and v and _f(v) is None:
            bad.append(f"{k} must be a number")
        elif col == "channel" and v.lower() not in CHANNELS:
            bad.append("channel is one of " + ", ".join(CHANNELS))
        else:
            lots.at[i, col] = v.lower() if col in ("source", "channel", "gst_reclaim", "inspected") else v
    return bad


def command(lots, lines_df, text, today, file_lines=None):
    """Full message text (first line = command, then manifest lines) → (lots, lines_df, reply, actions)."""
    lots, lines_df, acts = frame(lots), frame(lines_df, LINE_COLS), []
    text = str(text or "").translate(str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'"}))
    first, _, rest = text.partition("\n")
    words = first.split()[1:]                         # drop "/lot"
    if not words or words[0].lower() in ("help", "?"):
        return lots, lines_df, HELP, acts
    if words[0].lower() == "list":
        if lots.empty:
            return lots, lines_df, "No lots yet.\n" + HELP.split("\n")[1], acts
        return lots, lines_df, "\n".join(f"{r['lot_id']} {r['name']} · {r['source']} · {r['status']} · max ₹{_f(r['max_bid']) or 0:,.0f}"
                                         f" · {r['verdict']}" for _, r in lots.iterrows()), acts
    if words[0].lower() == "new":
        parts = [p.strip() for p in " ".join(words[1:]).split("|")]
        if not parts or not parts[0]:
            return lots, lines_df, "Use: /lot new <name> | asking=50000 source=returns … then one line per item", acts
        n = max([int(re.sub(r"\D", "", x) or 0) for x in lots["lot_id"]] + [0]) + 1
        lid = f"L{n}"
        row = {c: "" for c in LOT_COLS}
        row.update(DEFAULTS)
        row.update({"lot_id": lid, "name": parts[0][:60], "created": str(today)})
        lots = pd.concat([lots, pd.DataFrame([row])], ignore_index=True)
        bad = _set(lots, lots.index[-1], " ".join(parts[1:]).split())
        got = list(file_lines or []) + parse_text(rest)
        if not got:
            lots = lots.iloc[:-1]
            return lots, lines_df, ("No item lines found. Put one per line under the command, e.g.\n120 x boAt Stone 350 speaker "
                                    "open box MRP 1999\n(or send a CSV / XLSX / PDF with the command as the caption)"), acts
        new = pd.DataFrame([{"lot_id": lid, "line": str(k + 1), "desc": g["desc"], "qty": str(g["qty"]),
                             "condition": g["condition"], "mrp": "" if g["mrp"] is None else str(g["mrp"])} for k, g in enumerate(got)])
        lines_df = pd.concat([lines_df, new], ignore_index=True)
        acts.append(("sheet", lid))
        return lots, lines_df, (f"{lid} {parts[0]}: {len(got)} lines, {sum(g['qty'] for g in got):,} units read. Valued on this run; "
                                f"the sheet comes as a file." + (" ⚠️ " + "; ".join(bad) if bad else "")), acts
    lid = words[0].upper()
    i = _row(lots, lid)
    if i is None:
        return lots, lines_df, f"No lot {lid}. /lot list", acts
    sub = words[1].lower() if len(words) > 1 else "show"
    args = words[2:]
    if sub == "set":
        bad = _set(lots, i, args)
        acts.append(("sheet", lid))
        return lots, lines_df, f"{lid} updated; re-valued on this run." + (" ⚠️ " + "; ".join(bad) if bad else ""), acts
    if sub == "add":
        g = parse_line(" ".join(args))
        if not g:
            return lots, lines_df, "Use: /lot L1 add 40 x steel bottle 1 litre new MRP 499", acts
        k = int(lines_df[lines_df["lot_id"] == lid]["line"].astype(int).max() or 0) + 1 if (lines_df["lot_id"] == lid).any() else 1
        lines_df = pd.concat([lines_df, pd.DataFrame([{"lot_id": lid, "line": str(k), "desc": g["desc"], "qty": str(g["qty"]),
                                                       "condition": g["condition"], "mrp": "" if g["mrp"] is None else str(g["mrp"])}])],
                             ignore_index=True)
        return lots, lines_df, f"{lid}: line {k} added ({g['qty']} × {g['desc']}).", acts
    money = _f(args[0]) if args else None
    if sub == "bid":
        if money is None:
            return lots, lines_df, f"Use: /lot {lid} bid 42000", acts
        lots.at[i, "status"], lots.at[i, "notes"] = "bid", (lots.at[i, "notes"] + f" bid ₹{money:,.0f} {today};").strip()
        mx = _f(lots.at[i, "max_bid"])
        warn = f" ⚠️ above your ₹{mx:,.0f} walk-away price" if mx and money > mx else ""
        return lots, lines_df, f"{lid}: bid ₹{money:,.0f} noted.{warn}", acts
    if sub == "won":
        if money is None:
            return lots, lines_df, f"Use: /lot {lid} won 42000 [yyyy-mm-dd]", acts
        on = args[1] if len(args) > 1 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", args[1]) else str(today)
        lots.loc[i, ["status", "bought_price", "bought_on"]] = ["won", str(money), on]
        return lots, lines_df, (f"{lid}: bought for ₹{money:,.0f} on {on}. Stop rule, agreed now: by day {STOP_DAYS}, "
                                f"{STOP_SELL * 100:.0f}% of units sold and {STOP_MARGIN * 100:.0f}% real margin, or no next lot. "
                                f"Log sales: /lot {lid} sold <units> <₹>"), acts
    if sub in ("lost", "pass"):
        lots.at[i, "status"] = "lost" if sub == "lost" else "passed"
        return lots, lines_df, f"{lid}: {lots.at[i, 'status']}.", acts
    if sub == "sold":
        u, rev = _f(args[0]) if args else None, _f(args[1]) if len(args) > 1 else None
        if u is None or rev is None:
            return lots, lines_df, f"Use: /lot {lid} sold <units> <₹ received> (adds to the totals)", acts
        lots.at[i, "units_sold"] = str(int((_f(lots.at[i, "units_sold"]) or 0) + u))
        lots.at[i, "revenue"] = str((_f(lots.at[i, "revenue"]) or 0) + rev)
        if lots.at[i, "status"] == "won" and (_f(lots.at[i, "units"]) or 0) and _f(lots.at[i, "units_sold"]) >= _f(lots.at[i, "units"]):
            lots.at[i, "status"] = "sold"
        return lots, lines_df, (f"{lid}: {lots.at[i, 'units_sold']} of {lots.at[i, 'units'] or '?'} units sold, "
                                f"₹{_f(lots.at[i, 'revenue']):,.0f} in."), acts
    if sub == "cost":
        if money is None:
            return lots, lines_df, f"Use: /lot {lid} cost 1500 transport", acts
        lots.at[i, "extra_costs"] = str((_f(lots.at[i, "extra_costs"]) or 0) + money)
        lots.at[i, "notes"] = (lots.at[i, "notes"] + f" cost ₹{money:,.0f} {' '.join(args[1:])[:30]};").strip()
        return lots, lines_df, f"{lid}: costs so far ₹{_f(lots.at[i, 'extra_costs']):,.0f} on top of the price.", acts
    if sub == "close":
        lots.at[i, "status"] = "closed"
        return lots, lines_df, f"{lid}: closed. It now counts towards calibrating the valuer.", acts
    if sub in ("sheet", "show"):
        acts.append(("sheet", lid))
        return lots, lines_df, f"{lid}: the valuation sheet comes as a file on this run.", acts
    if sub == "send":
        if not lots.at[i, "email"]:
            return lots, lines_df, f"{lid} has no client email: /lot {lid} set client=\"…\" email=…", acts
        acts.append(("send", lid))
        return lots, lines_df, f"{lid}: the client report goes to {lots.at[i, 'email']} on this run.", acts
    return lots, lines_df, HELP, acts


def lines_for(lines_df, lid):
    l = frame(lines_df, LINE_COLS)
    l = l[l["lot_id"].str.upper() == lid.upper()]
    return [{"desc": r["desc"], "qty": int(_f(r["qty"]) or 0), "condition": r["condition"], "mrp": _f(r["mrp"])}
            for _, r in l.iterrows() if _f(r["qty"])]


# ─── outputs ───────────────────────────────────────────────────────────
ICON = {"BID": "🟢", "PASS": "🔴", "CHECK": "🟡", "NO LINES": "⚪", "HOLD": "🧊"}
EV = {"lasting": "lasting", "on_list": "on list", "slipping": "slipping", "mrp_only": "MRP only", "none": "no match"}


def owner_text(v, esc=lambda s: s):
    l, c = v["lot"], v["costs"]
    L = [f"{ICON.get(v['verdict'], '•')} <b>{esc(l.get('lot_id', ''))} {esc(l.get('name', ''))}</b> — {v['verdict']}: {esc(v['why'])}",
         f"   {v['units']:,} units · value if sold ₹{v['nrv']:,.0f} via {esc(channel_for(l))} in {c['months']:.0f} months "
         f"(expected {v['pred_sell'] * 100:.0f}% sold) · walk-away ₹{v['max_bid']:,.0f} · break-even ₹{v['breakeven']:,.0f}"]
    if v.get("asking"):
        L.append(f"   at ₹{v['asking']:,.0f}: profit ~₹{v['profit_at_asking']:,.0f}; if 25% fewer sell ~₹{v['profit_worst']:,.0f}")
    best = sorted(v["lines"], key=lambda x: -x["nrv"])[:3]
    for x in best:
        L.append(f"   • {x['qty']} × {esc(x['desc'][:40])}: {EV[x['evidence']]}, ₹{x['nrv']:,.0f}" + (f" ⚠️ {esc('; '.join(x['flags']))[:80]}" if x["flags"] else ""))
    flagged = [x for x in v["lines"] if x["flags"]][:3]
    for x in flagged:
        if x not in best:
            L.append(f"   ⚠️ {esc(x['desc'][:40])}: {esc('; '.join(x['flags']))[:90]}")
    if v.get("cert_value"):
        L.append(f"   ⚖ ₹{v['cert_value']:,.0f} of the value needs a mark check (BIS/ISI): count it as zero for units without one")
    if v.get("top") and v["top"]["share"] > CONCENTRATION:
        L.append(f"   🎯 {v['top']['share'] * 100:.0f}% of the value is one item ({esc(v['top']['desc'][:40])}): inspect that first")
    if v["radar_hits"]:
        L.append("   📡 a client wants some of this: " + esc(", ".join(v["radar_hits"])))
    cal = (f"sell-through calibrated on {v['ncal']} closed lots (×{v['cal']:.2f})" if v["ncal"] >= CAL_MIN_LOTS
           else f"sell-through is an assumption until {CAL_MIN_LOTS} lots close ({v['ncal']} so far)")
    L.append(f"   <i>{cal}</i>")
    if v.get("stop"):
        L.append(f"   ⏱ stop rule: {esc(v['stop']['state'])} · {v['stop']['sell'] * 100:.0f}% sold"
                 + (f" · {v['stop']['margin'] * 100:.0f}% margin" if v['stop']['margin'] is not None else ""))
    return "\n".join(L)


def lots_message(vals, esc=lambda s: s):
    if not vals:
        return "No open lots. " + HELP.split("\n")[1][:120]
    return "\n\n".join(owner_text(v, esc) for v in vals)


def sheet(v, path):
    """The valuation as an .xlsx with live formulas: change an assumption, the walk-away price moves."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill
    wb = openpyxl.Workbook()
    a = wb.active
    a.title = "Assumptions"
    c = v["costs"]
    rows = [("Asking price ₹", v.get("asking") or 0), ("GST on the price (%)", c["gst_cash"] * 100),
            ("GST claimed back? (1 = yes)", 1 if c["reclaim"] else 0), ("Handling ₹", c["handling"]), ("Freight ₹", c["freight"]),
            ("Months to sell", c["months"]), ("Cost of capital per month (%)", CAPITAL_RATE * 100), ("Target margin (%)", c["target"] * 100),
            ("Salvage for unsold (% of net)", SALVAGE * 100), ("Calibration (× sell-through)", v["cal"])]
    a.append(["Assumption", "Value", "Note"])
    for k, x in rows:
        a.append([k, x])
    a["C2"] = "what the seller asks"
    a["C4"] = "1 only if you are GST-registered and resell on GST invoices"
    a["C11"] = "1.0 until 3 lots have closed"
    for cell in a[1]:
        cell.font = Font(bold=True)
    a.column_dimensions["A"].width, a.column_dimensions["B"].width, a.column_dimensions["C"].width = 34, 14, 52
    s = wb.create_sheet("Lines")
    hdr = ["Item", "Qty", "Condition", "MRP", "Matched products", "Example match", "Demand", "Amazon price ₹",
           "Condition factor", "Resale ₹/unit", "Net ₹/unit (after channel, repair)", "Sell-through", "Value ₹", "Flags", "Client radar"]
    s.append(hdr)
    for x in v["lines"]:
        s.append([x["desc"], x["qty"], x["condition"], x["mrp"] or "", x["match_n"], x["match"], EV[x["evidence"]],
                  round(x["amz"], 2) if x["amz"] else "", x["cond"], round(x["resale"], 2), round(x["net"], 2),
                  round(x["st"] / (v["cal"] or 1), 4), None, "; ".join(x["flags"]), ", ".join(x["radar"])])
    n = len(v["lines"])
    for r in range(2, n + 2):
        s[f"M{r}"] = f"=B{r}*(L{r}*Assumptions!$B$11*K{r}+(1-L{r}*Assumptions!$B$11)*K{r}*Assumptions!$B$10/100)"
    for cell in s[1]:
        cell.font, cell.fill = Font(bold=True), PatternFill("solid", fgColor="F0EFEC")
    for col, w in zip("ABCDEFGHIJKLMNO", (38, 6, 14, 8, 9, 40, 10, 11, 9, 11, 14, 10, 12, 40, 16)):
        s.column_dimensions[col].width = w
    t = wb.create_sheet("Summary", 0)
    last = n + 1
    # Assumptions: B2 asking · B3 GST % · B4 reclaim (1/0) · B5 handling · B6 freight · B7 months · B8 capital %/month ·
    # B9 target % · B10 salvage % · B11 calibration
    t.append(["Lot", f"{v['lot'].get('lot_id', '')} {v['lot'].get('name', '')}"])
    t.append(["Value if sold ₹ (NRV)", f"=SUM(Lines!M2:M{last})"])
    t.append(["GST cost factor", "=IF(Assumptions!B4=1,0,Assumptions!B3/100)"])
    t.append(["Capital cost factor", "=Assumptions!B7*Assumptions!B8/100"])
    t.append(["Walk-away (maximum bid) ₹", "=MAX(0,(B2*(1-Assumptions!B9/100)-Assumptions!B5-Assumptions!B6-B4*(Assumptions!B5+Assumptions!B6))"
                                            "/(1+B3+B4*(1+Assumptions!B3/100)))"])
    t.append(["Break-even bid ₹", "=MAX(0,(B2-Assumptions!B5-Assumptions!B6-B4*(Assumptions!B5+Assumptions!B6))/(1+B3+B4*(1+Assumptions!B3/100)))"])
    t.append(["Profit at the asking price ₹", "=B2-Assumptions!B2*(1+B3)-Assumptions!B5-Assumptions!B6-B4*(Assumptions!B2*(1+Assumptions!B3/100)+Assumptions!B5+Assumptions!B6)"])
    t.append(["Verdict (from the valuer)", f"{v['verdict']}: {v['why']}"])
    t.append([])
    t.append(["Read me", "Values come from Amazon.in bestseller lists (ranks, not unit sales) and ASSUMED condition, channel and "
                         "sell-through factors. Change the Assumptions sheet; inspect before you bid."])
    for r in range(1, 9):
        t[f"A{r}"].font = Font(bold=True)
    t.column_dimensions["A"].width, t.column_dimensions["B"].width = 30, 90
    wb.save(path)
    return path


def client_html(v, reply_to=""):
    """For a client's Lot Check: no commands, every assumption stated."""
    from html import escape as H
    l, c = v["lot"], v["costs"]
    rows = "".join(f"<tr><td>{x['qty']} × {H(x['desc'])}</td><td>{H(EV[x['evidence']])}</td><td>₹{x['nrv']:,.0f}</td>"
                   f"<td>{H('; '.join(x['flags']))}</td></tr>" for x in sorted(v["lines"], key=lambda x: -x["nrv"]))
    ask = (f"<p>At the asking price of ₹{v['asking']:,.0f}: about ₹{v['profit_at_asking']:,.0f} profit; if a quarter fewer units "
           f"sell, about ₹{v['profit_worst']:,.0f}.</p>") if v.get("asking") else ""
    return (f"<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>Lot check</title><style>body{{font-family:Arial,sans-serif;max-width:760px;margin:auto;padding:16px;color:#1f2328;"
            f"line-height:1.45}}table{{border-collapse:collapse;width:100%;font-size:13px}}td,th{{border:1px solid #ddd;padding:6px;"
            f"text-align:left;vertical-align:top}}th{{background:#f4f4f2}}.m{{color:#59636e;font-size:13px}}.v{{font-size:18px;font-weight:bold}}"
            f"</style></head><body><h1>Lot check: {H(l.get('name', ''))}</h1><p class='m'>{H(v['lot'].get('created', ''))} · prepared by "
            f"OneZero Bazaar Radar</p><p class='v'>{ICON.get(v['verdict'], '')} {H(v['verdict'])}: {H(v['why'])}</p>"
            f"<p>Walk-away price <b>₹{v['max_bid']:,.0f}</b> (at {c['target'] * 100:.0f}% margin) · break-even ₹{v['breakeven']:,.0f} · "
            f"value if sold ₹{v['nrv']:,.0f} over {c['months']:.0f} months, about {v['pred_sell'] * 100:.0f}% of units sold.</p>{ask}"
            f"<div style='overflow-x:auto'><table><tr><th>Item</th><th>Demand on Amazon.in</th><th>Value</th><th>Watch out</th></tr>"
            f"{rows}</table></div><p class='m'>How this is worked out: each line is matched to products on Amazon.in bestseller "
            f"lists (ranks show what keeps selling, not how many). Unseen units are valued at the source's typical condition less "
            f"15%. Unmatched lines with an MRP count at half of MRP; lines with neither count as zero. GST on the price "
            f"({c['gst_cash'] * 100:.0f}%) is {'reclaimed' if c['reclaim'] else 'a cost'}, plus handling, freight and 2% a month "
            f"for the money tied up. Unsold units are valued at {SALVAGE * 100:.0f}% (sold on as a lot). These are estimates, not "
            f"a promise: inspect before you bid. Not legal or tax advice."
            + (f" Questions: reply to {H(reply_to)}." if reply_to else "") + "</p></body></html>")
