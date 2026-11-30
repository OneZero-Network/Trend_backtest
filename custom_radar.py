"""v1.82 CUSTOM RADAR — a client's own Radar, built on Bazaar Radar's daily data.

FIND     the client's product families (their keywords) on every Amazon.in list we track, plus the categories
         their business model needs (added to the daily fetch while the radar is open).
TRACK    one row per family per run in RADAR_LOG: found / lasting / slipping / price band / IndiaMART cost / verdict,
         so each report says what changed.
ANALYSE  per business model, the numbers that decide it: margin at the price an SME buyer would pay (below
         Amazon's, which is the buyer's alternative), the cash cycle that caps turnover, the commission a broker
         can earn, the compliance that costs money.
INSIGHT  a verdict per family, a pilot scoreboard with a stop rule agreed up front, and the next steps.

Reverse logic built in (each line is a way a radar like this misleads, and what we do instead):
  • Amazon lists see shoppers and small offices, not factory procurement → "no data" is reported as "not visible
    here", never as "no demand".
  • For B2B the Amazon price is the buyer's alternative, not your price → margin is taken at sell_pct (90%) of it.
  • A pack of 100 and a single piece share one keyword → a cost under 10% or over 100% of the price is a unit
    mismatch, not a margin.
  • Listed IndiaMART prices are not quotes → the pilot counts only WRITTEN quotes.
  • Credit, not product, kills the beginner's consumables business → the cash cycle is in every report.
  • The 45-day MSME payment rule (s.43B(h)) does not cover traders → we never promise it to a trading client.
  • New categories need 14 days of history before "lasting" means anything → BUILDING, with the date it is ready.
"""
import math
import re
from datetime import date, timedelta

import pandas as pd

RADAR_COLS = ["radar_id", "client", "email", "model", "keywords", "categories", "budget_inr", "terms_days", "lead_days",
              "freight_pct", "sell_pct", "gst_pct", "unit_margin", "city", "status", "created", "paid", "buyer_calls",
              "last_sent", "notes"]
LOG_COLS = ["date", "radar_id", "family", "found", "lasting", "slipping", "new_held", "price_low", "price_high",
            "ind_cost", "margin", "verdict"]
DEFAULTS = {"budget_inr": "50000", "terms_days": "45", "lead_days": "7", "freight_pct": "6", "sell_pct": "90",
            "gst_pct": "18", "unit_margin": "", "status": "pilot", "paid": "no", "buyer_calls": "0"}
SETTABLE = {"budget": "budget_inr", "terms": "terms_days", "lead": "lead_days", "freight": "freight_pct",
            "sell": "sell_pct", "gst": "gst_pct", "margin": "unit_margin", "email": "email", "city": "city",
            "client": "client", "cats": "categories", "model": "model"}
NUMERIC = {"budget_inr", "terms_days", "lead_days", "freight_pct", "sell_pct", "gst_pct", "unit_margin"}
OPEN = ("pilot", "active")
PURSUE_MARGIN, TEST_MARGIN = 0.20, 0.10
PILOT_DAYS, PILOT_LINES, PILOT_CALLS = 14, 5, 3
HISTORY_NEEDED = 14
MAX_EXTRA_CATS = 4            # each extra category = 3 more Amazon list pages a day for everyone; keep it small
FAMILIES_MAX = 8

# Amazon.in store slugs. "industrial" and "office" are Amazon.in's Industrial & Scientific and Office Products
# best-seller stores; the daily run logs a category that returns nothing, so a wrong slug shows on day one.
MODELS = {
    "consumables": {
        "name": "B2B consumables supply", "fit": "strong", "economics": "resale", "trader": True,
        "cats": {"industrial": "Industrial & Scientific", "office": "Office Products"},
        "fit_note": "Lasting bestsellers in packaging, safety, cleaning and office stock are the repeat-order items. "
                    "Amazon Business sells the same lines with GST invoices, so the edge is service (one monthly "
                    "delivery, mixed orders, credit you control), not price.",
        "script": "Hi, I supply {items} to businesses in {city} with GST invoices and one consolidated monthly delivery. "
                  "What do you reorder every month, and from whom? If I can match the quality and save you the "
                  "running around, would you try one order on advance or cash on delivery?",
    },
    "brokerage": {
        "name": "Zero-inventory B2B brokerage", "fit": "partial", "economics": "commission", "trader": True,
        "cats": {"industrial": "Industrial & Scientific", "office": "Office Products"},
        "fit_note": "The Radar shows where supplier prices sit far below what buyers pay on Amazon. It cannot find the "
                    "buyer or stop the buyer and supplier dealing directly after the first order.",
        "script": "Hi, I source {items} for businesses in {city} from verified suppliers, with written quotes. "
                  "What are you paying today, and how much do you order a month?",
    },
    "refurb": {
        "name": "Graded refurbished IT", "fit": "partial", "economics": "units", "trader": True,
        "cats": {"computers": "Computers & Accessories"},
        "fit_note": "The Radar shows which laptop and monitor models keep selling. It cannot see battery health, "
                    "hidden defects or warranty cost, which decide this model.",
        "script": "Hi, I sell graded, tested {items} with a written grade report and a 3-month warranty. "
                  "Do you buy laptops for staff or interns? How many a year?",
    },
    "service": {
        "name": "Asset-light local services", "fit": "poor", "economics": "none", "trader": False, "cats": {},
        "fit_note": "Amazon lists cannot see local service demand. This Radar reports only what it can see and does "
                    "not pretend otherwise; for services, demand is tested with calls and local listings.",
        "script": "Hi, we provide {items} in {city}. How often do you need it, and what do you pay today?",
    },
}
ALIASES = {"consumable": "consumables", "supply": "consumables", "supplies": "consumables", "b2b": "consumables",
           "broker": "brokerage", "sourcing": "brokerage", "refurb_it": "refurb", "refurbished": "refurb", "it": "refurb",
           "services": "service", "local": "service", "local_service": "service"}

COMPLIANCE = {
    "trader": "The 45-day MSME payment rule (s.43B(h) Income Tax Act) does NOT cover wholesale or retail traders: a "
              "buyer has no tax reason to pay a trader on time. Use a written order with advance or cash on delivery "
              "for the first orders, and a credit limit per buyer.",
    "gst": "B2B buyers need your GSTIN on the invoice to claim input credit: without GST registration most SME "
           "buyers will not order.",
    "refurb": "Repairing used electronics and selling them needs registration as a refurbisher on CPCB's e-waste "
              "portal (₹15,000 fee + ₹5,000 a year) and the state board's consent to operate. Whether grading and "
              "reselling without repair counts as refurbishing is a question for an e-waste consultant.",
    "margin_gst": "Second-hand goods can be taxed on your margin only (GST rule 32(5)) if you claim no input credit on "
                  "them; a negative margin is ignored.",
    "service": "A micro or small SERVICE enterprise registered on Udyam is covered by the MSME payment rule: buyers "
               "must pay within 15 days, or within the agreed date up to 45 days.",
}


# ─── small helpers ─────────────────────────────────────────────────────
def _f(v):
    try:
        x = float(str(v).replace(",", "").replace("₹", "").replace("%", "").strip())
        return None if x != x else x
    except (TypeError, ValueError):
        return None


def _s(v):
    v = "" if v is None else str(v)
    return "" if v.lower() in ("nan", "none") else v.strip()


def _true(v):
    return str(v).strip().lower() in ("true", "1", "yes")


def frame(df, cols=RADAR_COLS):
    if df is None or getattr(df, "empty", True):
        return pd.DataFrame(columns=cols)
    df = df.copy().astype(str)
    for c in cols:
        if c not in df:
            df[c] = ""
    return df[cols].replace({"nan": "", "None": ""})


def model_key(m):
    m = _s(m).lower().replace("-", "_").replace(" ", "_")
    return m if m in MODELS else ALIASES.get(m, "")


def keywords(r):
    return [k.strip().lower() for k in _s(r.get("keywords")).split(",") if k.strip()][:FAMILIES_MAX]


def _stem(w):
    w = w.lower()
    if len(w) > 4 and w.endswith(("ches", "shes", "sses", "xes")):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def _tokens(text):
    return {_stem(t) for t in re.findall(r"[a-z0-9]+", str(text).lower())}


def matches(signals, kw):
    """Products on our lists whose title holds every word of the keyword (plurals folded)."""
    if signals is None or signals.empty or "title" not in signals:
        return signals.iloc[0:0] if signals is not None else pd.DataFrame()
    need = _tokens(kw)
    if not need:
        return signals.iloc[0:0]
    s = signals
    if "non_product" in s:
        s = s[s["non_product"].fillna("").astype(str).isin(["", "nan"])]
    keep = [need <= _tokens(t) for t in s["title"].astype(str)]
    return s[keep]


def history_days(hist, slug):
    if hist is None or hist.empty or "category_slug" not in hist or "date" not in hist:
        return 0
    return int(hist.loc[hist["category_slug"].astype(str) == str(slug), "date"].astype(str).nunique())


def categories_needed(radars):
    """Categories the open radars need → {slug: name}, at most MAX_EXTRA_CATS beyond the defaults (caller merges)."""
    out = {}
    for _, r in frame(radars).iterrows():
        if r["status"] not in OPEN:
            continue
        m = MODELS.get(model_key(r["model"]), {})
        for slug, name in m.get("cats", {}).items():
            out.setdefault(slug, name)
        for slug in _s(r["categories"]).split(","):
            slug = slug.strip().lower()
            if re.fullmatch(r"[a-z0-9-]+", slug or "-") and slug:
                out.setdefault(slug, slug.replace("-", " ").title())
    return out


def family_key(rid, kw):
    return f"{rid}|{kw}"


def sourcing_rows(radars, signals, recent=(), per_radar=5):
    """One IndiaMART search per family (the generic keyword, not a branded title), for open radars, not searched
    recently. Keyed '<radar>|<keyword>' in SOURCING_HISTORY so the calculator is never touched."""
    rows = []
    for _, r in frame(radars).iterrows():
        if r["status"] not in OPEN or MODELS.get(model_key(r["model"]), {}).get("economics") not in ("resale", "commission"):
            continue
        n = 0
        kws = sorted(keywords(r), key=lambda k: len(matches(signals, k)) == 0)    # families seen on Amazon first
        for kw in kws:
            key = family_key(r["radar_id"], kw)
            if key in recent or n >= per_radar:
                continue
            m = matches(signals, kw)
            prices = pd.to_numeric(m.get("price_inr", pd.Series(dtype=float)), errors="coerce").dropna()
            rows.append({"asin": key, "product": kw, "search_words": kw, "price": float(prices.median()) if len(prices) else "",
                         "category": str(m["category_slug"].mode().iloc[0]) if len(m) and "category_slug" in m else "",
                         "compliance": "", "_radar": r["radar_id"]})
            n += 1
    return rows


# ─── owner commands ────────────────────────────────────────────────────
HELP = ("Custom Radar:\n/radar new <client> | consumables · brokerage · refurb · service | kw1, kw2, kw3 [| budget=50000 "
        "terms=45 email=a@b.in city=Pune]\n/radar R1 set budget= terms= lead= freight= sell= gst= margin= email= city=\n"
        "/radar R1 add <keyword> · /radar R1 drop <keyword> · /radar R1 calls 2 · /radar R1 paid\n"
        "/radar R1 quote <supplier> for=\"<keyword>\" price= moq= [gst= freight= written=yes]\n"
        "/radar R1 send · /radar R1 pause · active · close · /radar list · /radars")


def _row(radars, rid):
    idx = radars.index[radars["radar_id"].str.upper() == str(rid).upper()]
    return idx[0] if len(idx) else None


def _set_pairs(radars, i, pairs):
    bad = []
    for p in pairs:
        if "=" not in p:
            continue
        k, v = p.split("=", 1)
        col = SETTABLE.get(k.strip().lower())
        v = v.strip().strip('"')
        if not col:
            bad.append(f"unknown setting '{k}'")
            continue
        if col in NUMERIC and v != "" and _f(v) is None:
            bad.append(f"{k} must be a number")
            continue
        if col == "email" and v and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", v, re.I):
            bad.append("email looks wrong")
            continue
        if col == "model":
            if not model_key(v):
                bad.append("model is one of " + ", ".join(MODELS))
                continue
            v = model_key(v)
        radars.at[i, col] = v
    return bad


def command(radars, qdf, args, today, quotes_mod=None):
    """/radar … (and /quote R1 …) → (radars, qdf, reply, actions). actions: [('send', radar_id)]."""
    radars, acts = frame(radars), []
    args = " ".join(args).translate(str.maketrans({"“": '"', "”": '"', "„": '"', "‘": "'", "’": "'"})).split()   # phone keyboards
    text = " ".join(args).strip()
    if not args or args[0].lower() in ("help", "?"):
        return radars, qdf, HELP, acts
    if args[0].lower() == "list":
        if radars.empty:
            return radars, qdf, "No custom radars yet. " + HELP.split("\n")[1], acts
        return radars, qdf, "\n".join(f"{r['radar_id']} {r['client']} · {r['model']} · {r['status']} · {r['keywords']}"
                                      for _, r in radars.iterrows()), acts
    if args[0].lower() == "new":
        parts = [p.strip() for p in text[3:].split("|")]
        if len(parts) < 3 or not parts[0]:
            return radars, qdf, "Use: /radar new <client> | <model> | kw1, kw2 [| budget=50000 terms=45 email=…]", acts
        mk = model_key(parts[1])
        if not mk:
            return radars, qdf, f"Unknown model '{parts[1]}'. Use one of: " + ", ".join(MODELS), acts
        kws = [k.strip().lower() for k in parts[2].split(",") if k.strip()]
        if not kws:
            return radars, qdf, "Give at least one product family, e.g. bubble wrap, nitrile gloves", acts
        n = max([int(re.sub(r"\D", "", x) or 0) for x in radars["radar_id"]] + [0]) + 1
        rid = f"R{n}"
        row = {c: "" for c in RADAR_COLS}
        row.update(DEFAULTS)
        row.update({"radar_id": rid, "client": parts[0][:60], "model": mk, "keywords": ", ".join(kws[:FAMILIES_MAX]),
                    "created": str(today)})
        radars = pd.concat([radars, pd.DataFrame([row])], ignore_index=True)
        bad = _set_pairs(radars, radars.index[-1], " ".join(parts[3:]).split()) if len(parts) > 3 else []
        m = MODELS[mk]
        extra = (f" Adds {', '.join(m['cats'].values())} to the daily fetch." if m["cats"] else "")
        return radars, qdf, (f"{rid} {parts[0]}: {m['name']} radar opened ({m['fit']} fit), {len(kws[:FAMILIES_MAX])} "
                             f"families.{extra} First report tonight; 'lasting' verdicts need {HISTORY_NEEDED} days of "
                             f"history." + (" ⚠️ " + "; ".join(bad) if bad else "")
                             + ("" if row.get("email") or "email=" in text else f" Add the client's email: /radar {rid} set email=…")), acts
    rid = args[0].upper()
    i = _row(radars, rid)
    if i is None:
        return radars, qdf, f"No radar {rid}. /radar list", acts
    sub = args[1].lower() if len(args) > 1 else "show"
    rest = args[2:]
    if sub == "set":
        bad = _set_pairs(radars, i, rest)
        return radars, qdf, (f"{rid} updated." + (" ⚠️ " + "; ".join(bad) if bad else "")), acts
    if sub in ("add", "drop"):
        kw = " ".join(rest).strip().strip('"').lower()
        if not kw:
            return radars, qdf, f"Use: /radar {rid} {sub} <keyword>", acts
        ks = keywords(radars.loc[i])
        if sub == "add":
            if kw in ks:
                return radars, qdf, f"{rid} already tracks '{kw}'.", acts
            if len(ks) >= FAMILIES_MAX:
                return radars, qdf, f"{rid} tracks {FAMILIES_MAX} families already: drop one first.", acts
            ks.append(kw)
        else:
            if kw not in ks:
                return radars, qdf, f"{rid} does not track '{kw}'. Families: {', '.join(ks)}", acts
            ks.remove(kw)
        radars.at[i, "keywords"] = ", ".join(ks)
        return radars, qdf, f"{rid}: {', '.join(ks) or 'no families'}.", acts
    if sub == "calls":
        n = _f(rest[0]) if rest else None
        if n is None:
            return radars, qdf, f"Use: /radar {rid} calls 2 (buyer conversations held since the last count)", acts
        tot = int((_f(radars.at[i, "buyer_calls"]) or 0) + n)
        radars.at[i, "buyer_calls"] = str(tot)
        return radars, qdf, f"{rid}: {tot} buyer conversations so far (pilot target {PILOT_CALLS}).", acts
    if sub == "paid":
        radars.at[i, "paid"] = "yes"
        return radars, qdf, f"{rid}: marked paid. Reports go to {radars.at[i, 'email'] or '(no email yet)'} every Monday.", acts
    if sub in ("pause", "active", "close"):
        radars.at[i, "status"] = {"pause": "paused", "active": "active", "close": "closed"}[sub]
        return radars, qdf, f"{rid}: {radars.at[i, 'status']}." + (" Its categories leave the daily fetch." if sub != "active" else ""), acts
    if sub == "send":
        if not radars.at[i, "email"]:
            return radars, qdf, f"{rid} has no email: /radar {rid} set email=…", acts
        acts.append(("send", rid))
        return radars, qdf, f"{rid}: report will be emailed to {radars.at[i, 'email']} on this run.", acts
    if sub == "quote":
        if quotes_mod is None:
            return radars, qdf, "Quotes are not available here.", acts
        fam = ""
        toks = []
        for t in re.findall(r'\w+="[^"]*"|\S+', " ".join(rest)):
            if t.lower().startswith(("for=", "kw=")):
                fam = re.sub(r"[-_]+", " ", t.split("=", 1)[1].strip('"\'')).strip().lower()
            else:
                toks.append(t)
        ks = keywords(radars.loc[i])
        if fam not in ks:
            return radars, qdf, (f"Say which family the quote is for: for=\"{ks[0] if ks else 'keyword'}\". "
                                 f"Families: {', '.join(ks)}"), acts
        row, err = quotes_mod.parse_quote([rid] + toks, today)
        if err:
            return radars, qdf, err.replace("/quote A1", f"/radar {rid} quote"), acts
        row["notes"] = (f"for: {fam} · " + row.get("notes", "")).strip(" ·")
        qdf = pd.concat([qdf, pd.DataFrame([row])], ignore_index=True) if qdf is not None and len(qdf) else pd.DataFrame([row])
        jq = family_quotes(qdf, rid, fam)
        nw = int((jq["written"] == "yes").sum()) if len(jq) else 0
        return radars, qdf, f"{rid} · {fam}: quote from {row['supplier']} saved ({len(jq)} quotes, {nw} written).", acts
    if sub == "show":
        r = radars.loc[i]
        return radars, qdf, (f"{rid} {r['client']} · {r['model']} · {r['status']} · paid {r['paid']} · calls {r['buyer_calls']}\n"
                             f"Families: {r['keywords']}\nBudget ₹{_f(r['budget_inr']) or 0:,.0f} · terms {r['terms_days']} d · "
                             f"lead {r['lead_days']} d · freight {r['freight_pct']}% · sell at {r['sell_pct']}% of Amazon"
                             + (f"\nEmail {r['email']}" if r["email"] else "")), acts
    return radars, qdf, HELP, acts


def family_quotes(qdf, rid, fam):
    if qdf is None or len(qdf) == 0 or "job_id" not in qdf:
        return pd.DataFrame(columns=["written"])
    q = qdf[(qdf["job_id"].astype(str).str.upper() == rid.upper())
            & qdf["notes"].astype(str).str.lower().str.startswith(f"for: {fam}")]
    return q


# ─── analysis ──────────────────────────────────────────────────────────
def _num(r, col):
    v = _f(r.get(col))
    return v if v is not None else _f(DEFAULTS.get(col))


def resale_margin(price_incl_gst, cost_ex_gst, gst_pct, sell_pct, freight_pct):
    """Margin selling to an SME at sell_pct of Amazon's ex-GST price, buying at cost + freight. → (margin, sell, landed)."""
    if not price_incl_gst or cost_ex_gst is None:
        return None, None, None
    amz_ex = price_incl_gst / (1 + gst_pct / 100)
    sell = amz_ex * sell_pct / 100
    landed = cost_ex_gst * (1 + freight_pct / 100)
    return (sell - landed) / sell, sell, landed


def cash_cycle(budget, terms, lead, margin):
    """What the capital can carry in a month. The stock is bought at landed cost; money comes back after lead + terms.
    → dict for the given terms, for advance payment and for a buyer who pays twice as late."""
    if not budget or margin is None or margin >= 1:
        return None
    def at(days):
        days = max(days, 1)
        cost_month = budget * 30 / days
        sales = cost_month / (1 - margin)
        return {"days": days, "sales": sales, "gross": sales * margin}
    return {"terms": at(lead + terms), "advance": at(lead), "late": at(lead + 2 * terms), "margin": margin}


def analyse(radar, signals, hist, ind_costs, qdf, today, cat_names=None, log=None, quotes_mod=None):
    """One radar → everything the reports need."""
    r = {c: _s(v) for c, v in dict(radar).items()}
    rid, mk = r.get("radar_id", ""), model_key(r.get("model"))
    m = MODELS.get(mk, MODELS["consumables"])
    today = str(today)
    gst, sell_pct, freight = _num(r, "gst_pct"), _num(r, "sell_pct"), _num(r, "freight_pct")
    budget, terms, lead = _num(r, "budget_inr"), _num(r, "terms_days"), _num(r, "lead_days")
    unit_margin = _f(r.get("unit_margin"))
    cat_names = cat_names or {}
    hist_days = {slug: history_days(hist, slug) for slug in m["cats"]}
    building = {slug: d for slug, d in hist_days.items() if d < HISTORY_NEEDED}
    ready_on = (date.fromisoformat(today) + timedelta(days=HISTORY_NEEDED - min(building.values()))).isoformat() if building else ""
    prev = {}
    if log is not None and len(log) and "radar_id" in log:
        lg = log[(log["radar_id"].astype(str) == rid) & (log["date"].astype(str) < today)]
        if len(lg):
            last = lg[lg["date"] == lg["date"].max()]
            prev = {row["family"]: row for _, row in last.iterrows()}
    fams = []
    for kw in keywords(r):
        s = matches(signals, kw)
        dur = s[[_true(v) for v in s.get("durable", pd.Series("", index=s.index))]] if len(s) else s
        if len(dur) and "exit_flag" in dur:
            dur = dur[dur["exit_flag"].fillna("").astype(str) != "falling"]
        fall = s[s["exit_flag"].fillna("").astype(str) == "falling"] if len(s) and "exit_flag" in s else s.iloc[0:0]
        newh = s[pd.to_numeric(s.get("days_on_list_14d", pd.Series(dtype=float)), errors="coerce").fillna(0) >= 7] if len(s) else s
        if len(newh) and "first_seen" in newh:
            start = (date.fromisoformat(today) - timedelta(days=13)).isoformat()
            newh = newh[newh["first_seen"].astype(str) >= start]
        else:
            newh = s.iloc[0:0]
        pool = dur if len(dur) else s
        prices = pd.to_numeric(pool.get("price_inr", pd.Series(dtype=float)), errors="coerce").dropna()
        pmed = float(prices.median()) if len(prices) else None
        flags = sorted({str(c).replace("REVIEW:", "").split(";")[0].split("—")[0].strip()
                        for c in s.get("compliance", pd.Series(dtype=str)).astype(str) if c.startswith("REVIEW")}) if len(s) else []
        top = []
        if len(pool):
            p2 = pool.assign(_r=pd.to_numeric(pool.get("bs_rank_today"), errors="coerce")).sort_values("_r")
            for _, x in p2.head(3).iterrows():
                top.append({"title": str(x.get("title", ""))[:70], "rank": _f(x.get("bs_rank_today")),
                            "days": _s(x.get("days_on_list_14d")), "cat": cat_names.get(str(x.get("category_slug")), str(x.get("category_slug"))),
                            "lasting": _true(x.get("durable"))})
        cost = (ind_costs or {}).get(family_key(rid, kw))
        unit_flag = False
        if cost is not None and pmed:
            amz_ex = pmed / (1 + gst / 100)
            if cost < 0.1 * amz_ex or cost > amz_ex:
                unit_flag = True
        margin = None
        if m["economics"] in ("resale", "commission") and cost is not None and pmed and not unit_flag:
            margin = resale_margin(pmed, cost, gst, sell_pct, freight)[0]
        # written quotes beat listed prices
        fq = family_quotes(qdf, rid, kw)
        wq = fq[fq["written"] == "yes"] if len(fq) else fq
        q_margin, q_best = None, None
        if len(wq) and quotes_mod is not None and pmed:
            best = min((quotes_mod.landed(q)["landed"], q.get("supplier", "")) for _, q in wq.iterrows())
            q_best = best
            q_margin = resale_margin(pmed, best[0], gst, sell_pct, 0)[0]      # landed already includes freight
        use_margin = q_margin if q_margin is not None else margin
        n_found, n_last, n_fall = int(len(s)), int(len(dur)), int(len(fall))
        if m["economics"] == "none":
            verdict, why = ("NOT VISIBLE", "a local service: Amazon lists cannot see it") if n_found == 0 else \
                           ("SIDE SIGNAL", "products around this service are on the lists; that is not service demand")
        elif n_found == 0:
            verdict, why = "NO DATA", "not on the Amazon.in lists we track: sold offline (normal in B2B) or other words"
        elif n_last == 0:
            if building and any(str(x) in building for x in s.get("category_slug", pd.Series(dtype=str)).astype(str)):
                verdict, why = "BUILDING", f"history still building — lasting verdicts from {ready_on}"
            elif n_found < 3:
                verdict, why = "WATCH", f"only {n_found} product on the lists — too thin to judge"
            elif n_fall >= n_found / 2:
                verdict, why = "DROP", f"{n_fall} of {n_found} on the list are slipping"
            else:
                verdict, why = "WATCH", "on the lists, not lasting yet"
        elif m["economics"] == "units":
            verdict, why = ("TEST", f"{n_last} lasting models" + ("" if unit_margin else "; set your margin per unit to size it"))
        elif unit_flag:
            verdict, why = "QUOTE", ("the listed supplier price is above Amazon's — a bigger pack, or no room at all; a quote settles it"
                                     if cost > pmed / (1 + gst / 100) else
                                     "the listed supplier price looks like a different pack size or unit — quotes needed")
        elif use_margin is None:
            verdict, why = "QUOTE", "lasting demand; no supplier price yet"
        elif use_margin < TEST_MARGIN:
            verdict, why = "DROP", f"{use_margin * 100:.0f}% margin at {sell_pct:.0f}% of Amazon's price — too thin"
        elif n_last >= 2 and use_margin >= PURSUE_MARGIN and not flags:
            verdict, why = "PURSUE", f"{n_last} lasting, {use_margin * 100:.0f}% margin" + (" on a written quote" if q_margin is not None else " (listed price — confirm with quotes)")
        else:
            verdict, why = "TEST", (f"{n_last} lasting, {use_margin * 100:.0f}% margin" + (f"; check {', '.join(flags)} first" if flags else ""))
        was = prev.get(kw)
        change = ""
        if was is not None:
            if str(was.get("verdict")) != verdict:
                change = f"{was.get('verdict')} → {verdict}"
            else:
                d = n_last - int(_f(was.get("lasting")) or 0)
                change = f"lasting {d:+d}" if d else "no change"
        fams.append({"kw": kw, "found": n_found, "lasting": n_last, "slipping": n_fall, "new_held": int(len(newh)),
                     "price_low": float(prices.min()) if len(prices) else None, "price_high": float(prices.max()) if len(prices) else None,
                     "price_med": pmed, "ind_cost": cost, "unit_flag": unit_flag, "margin": margin, "q_margin": q_margin,
                     "q_best": q_best, "quotes": int(len(fq)), "written": int(len(wq)), "flags": flags, "top": top,
                     "verdict": verdict, "why": why, "change": change})
    # money: the cash cycle (resale, refurb) or the commission (brokerage)
    good = [f["q_margin"] if f["q_margin"] is not None else f["margin"] for f in fams
            if f["verdict"] in ("PURSUE", "TEST") and (f["q_margin"] is not None or f["margin"] is not None)]
    m_used = sorted(good)[len(good) // 2] if good else None
    money = {"kind": m["economics"]}
    if m["economics"] in ("resale", "units"):
        money["example"] = m_used is None
        money["cycle"] = cash_cycle(budget, terms, lead, m_used if m_used is not None else 0.15)
    if m["economics"] == "commission":
        money["per_lakh"] = (2000, 5000)
        money["orders_to_recover"] = (budget / 0.05, budget / 0.02) if budget else None
    if m["economics"] == "units" and unit_margin:
        money["units_for_registration"] = math.ceil(20000 / unit_margin)
    # pilot scoreboard (only written quotes count)
    created = r.get("created") or today
    try:
        day = (date.fromisoformat(today) - date.fromisoformat(created[:10])).days + 1
    except ValueError:
        day = 1
    lines_ok = sum(1 for f in fams if f["q_margin"] is not None and f["q_margin"] >= PURSUE_MARGIN)
    calls = int(_f(r.get("buyer_calls")) or 0)
    need_lines = 0 if m["economics"] in ("none", "units") else PILOT_LINES
    met = lines_ok >= need_lines and calls >= PILOT_CALLS
    if r.get("status") == "active":
        pstate = "active (paid monthly)"
    elif met:
        pstate = "MET — offer the monthly Radar"
    elif day >= PILOT_DAYS:
        pstate = "NOT MET at day 14 — stop, or change the families (as agreed at the start)"
    else:
        pstate = f"day {day} of {PILOT_DAYS}"
    pilot = {"day": day, "lines": lines_ok, "need_lines": need_lines, "calls": calls, "need_calls": PILOT_CALLS,
             "state": pstate, "met": met}
    comp = []
    if m["trader"]:
        comp += [COMPLIANCE["trader"], COMPLIANCE["gst"]]
    if mk == "refurb":
        comp += [COMPLIANCE["refurb"], COMPLIANCE["margin_gst"]]
    if mk == "service":
        comp.append(COMPLIANCE["service"])
    for f in fams:
        for fl in f["flags"]:
            comp.append(f"{f['kw']}: {fl} — products in this family carry a certification flag; check before stocking.")
    a = {"radar": r, "rid": rid, "model": mk, "m": m, "today": today, "families": fams, "money": money,
         "pilot": pilot, "compliance": comp, "building": {cat_names.get(k, m["cats"].get(k, k)): v for k, v in building.items()},
         "ready_on": ready_on, "params": {"gst": gst, "sell_pct": sell_pct, "freight": freight, "budget": budget,
                                          "terms": terms, "lead": lead, "unit_margin": unit_margin}}
    st = next_steps(a)
    a["steps"] = [x["owner"] for x in st]
    a["client_steps"] = [x["client"] for x in st if x["client"]]
    return a


def next_steps(a):
    """→ [{"owner": text with bot commands, "client": plain text for the client's report or None}]."""
    r, fams, p, money = a["radar"], a["families"], a["params"], a["money"]
    rid, steps = a["rid"], []
    if a["building"]:
        steps.append({"owner": "History is building for " + ", ".join(f"{k} (day {v} of {HISTORY_NEEDED})" for k, v in a["building"].items())
                      + f": lasting verdicts from {a['ready_on']}.", "client": None})          # the report shows a box
    q = [f["kw"] for f in fams if f["verdict"] == "QUOTE" or (f["verdict"] in ("PURSUE", "TEST") and f["written"] < 2
                                                               and a["m"]["economics"] in ("resale", "commission"))]
    if q:
        steps.append({"owner": f"Get 2+ written supplier quotes for: {', '.join(q[:4])} (IndiaMART enquiry, WhatsApp or email). "
                               f"Log each: /radar {rid} quote <supplier> for=\"{q[0]}\" price= moq= written=yes",
                      "client": f"Written supplier quotes are being collected for: {', '.join(q[:4])}. If a supplier quotes "
                                "you directly, forward it: only written quotes count towards the pilot."})
    nd = [f["kw"] for f in fams if f["verdict"] in ("NO DATA", "NOT VISIBLE")]
    if nd:
        steps.append({"owner": f"Not visible on Amazon.in lists: {', '.join(nd[:4])}. Not 'no demand' — test with buyer calls, "
                               f"or try broader words: /radar {rid} add <word>",
                      "client": f"{', '.join(nd[:4])}: not visible on the Amazon.in lists we track. That is not 'no demand' — "
                                "it is usually bought offline. Ask about it in your buyer conversations, or suggest other "
                                "words for it."})
    dr = [f"{f['kw']} ({f['why']})" for f in fams if f["verdict"] == "DROP"]
    if dr:
        steps.append({"owner": "Stop spending time on: " + "; ".join(dr[:3]) + ".",
                      "client": "Stop spending time on: " + "; ".join(dr[:3]) + "."})
    left = a["pilot"]["need_calls"] - a["pilot"]["calls"]
    if left > 0:
        items = ", ".join(f["kw"] for f in fams if f["verdict"] in ("PURSUE", "TEST", "QUOTE"))[:80] or ", ".join(f["kw"] for f in fams)[:80]
        script = a["m"]["script"].format(items=items or "these items", city=r.get("city") or "your city")
        steps.append({"owner": f"Client needs {left} more buyer conversation(s); log them: /radar {rid} calls 1. Script: \"{script}\"",
                      "client": f"Hold {left} buyer conversation(s) this week and tell us how they went. A way to open: \"{script}\""})
    cyc = money.get("cycle")
    if cyc and p["terms"] and p["terms"] >= 30:
        t = (f"Ask for advance or cash on delivery on each buyer's first 3 orders. At {p['terms']:.0f}-day terms your "
             f"₹{p['budget']:,.0f} can carry at most ~₹{cyc['terms']['sales']:,.0f} of sales a month (~₹{cyc['late']['sales']:,.0f} "
             f"if buyers pay twice as late); on advance, capital stops being the limit. Cap credit per buyer at ₹{p['budget'] / 3:,.0f}.")
        steps.append({"owner": t, "client": t})
    if a["model"] == "refurb" and not p["unit_margin"]:
        steps.append({"owner": f"Ask the client's expected margin per unit, then /radar {rid} set margin=2000",
                      "client": "Tell us the margin you expect per unit, so we can size the registration cost against it."})
    return steps


# ─── reports ───────────────────────────────────────────────────────────
VERDICT_ICON = {"PURSUE": "🟢", "TEST": "🟡", "QUOTE": "🧾", "WATCH": "👀", "BUILDING": "⏳", "DROP": "🔴",
                "NO DATA": "⚪", "NOT VISIBLE": "⚪", "SIDE SIGNAL": "⚪"}


def _rs(x):
    return "–" if x is None else f"₹{x:,.0f}"


def _pct(x):
    return "–" if x is None else f"{x * 100:.0f}%"


def owner_text(a, esc=lambda s: s):
    """Telegram HTML for the owner (/radars)."""
    r, p = a["radar"], a["pilot"]
    L = [f"📡 <b>{esc(a['rid'])} {esc(r.get('client', ''))}</b> — {esc(a['m']['name'])} ({a['m']['fit']} fit) · {esc(p['state'])}",
         f"   pilot: {p['lines']}/{p['need_lines']} lines on written quotes ≥{PURSUE_MARGIN * 100:.0f}% · "
         f"{p['calls']}/{p['need_calls']} buyer calls" + (" · not paid" if r.get("paid") != "yes" else "")]
    for f in a["families"]:
        L.append(f"{VERDICT_ICON.get(f['verdict'], '•')} <b>{esc(f['kw'])}</b>: {f['verdict']} — {esc(f['why'])}"
                 + (f" · {esc(f['change'])}" if f["change"] and f["change"] != "no change" else ""))
    cyc = a["money"].get("cycle")
    if cyc:
        L.append(f"💸 Capital ceiling{' (15% example margin)' if a['money'].get('example') else ''}: "
                 f"~{_rs(cyc['terms']['gross'])}/month gross at {a['params']['terms']:.0f}-day terms · "
                 f"~{_rs(cyc['late']['gross'])} if paid twice as late · on advance, buyers become the limit")
    if a["building"]:
        L.append("⏳ " + ", ".join(f"{esc(k)} day {v}/{HISTORY_NEEDED}" for k, v in a["building"].items())
                 + f" · lasting verdicts from {a['ready_on']}")
    act = [x for x in a["steps"] if not x.startswith("History is building")]
    if act:
        L.append("Next: " + esc(act[0])[:300])
    return "\n".join(L)


def radars_message(analyses, esc=lambda s: s):
    if not analyses:
        return "No open custom radars. /radar new <client> | consumables | kw1, kw2"
    return "\n\n".join(owner_text(a, esc) for a in analyses)


def log_rows(a):
    return [{"date": a["today"], "radar_id": a["rid"], "family": f["kw"], "found": f["found"], "lasting": f["lasting"],
             "slipping": f["slipping"], "new_held": f["new_held"], "price_low": f["price_low"] or "",
             "price_high": f["price_high"] or "", "ind_cost": f["ind_cost"] if f["ind_cost"] is not None else "",
             "margin": round(f["q_margin"] if f["q_margin"] is not None else (f["margin"] or 0), 4)
                       if (f["q_margin"] is not None or f["margin"] is not None) else "",
             "verdict": f["verdict"]} for f in a["families"]]


def client_html(a, rfq_fn=None, reply_to=""):
    """The client's report (email). No affiliate links, no rank-as-sales claims, every assumption stated."""
    from html import escape as H
    r, p, m, par = a["radar"], a["pilot"], a["m"], a["params"]
    css = ("body{font-family:Arial,Helvetica,sans-serif;color:#1f2328;max-width:760px;margin:auto;padding:16px;line-height:1.45}"
           "h1{font-size:20px;margin:0 0 4px}h2{font-size:16px;margin:22px 0 6px;border-bottom:1px solid #ddd;padding-bottom:4px}"
           ".m{color:#59636e;font-size:13px}table{border-collapse:collapse;width:100%;font-size:13px}"
           "td,th{border:1px solid #ddd;padding:6px;text-align:left;vertical-align:top}th{background:#f4f4f2}"
           ".v{font-weight:bold;white-space:nowrap}.box{background:#f7f7f5;border:1px solid #e5e5e0;padding:10px;border-radius:6px}"
           ".card{border:1px solid #ddd;border-radius:8px;padding:10px 12px;margin:10px 0}.card .h{font-size:15px}"
           ".card .why{color:#444;font-size:13px;margin:2px 0 8px}.card th{width:42%;font-weight:normal;color:#59636e;background:none}"
           ".tops{font-size:13px;margin:8px 0 0;padding-left:18px}")
    cards = []
    for f in a["families"]:
        tops = "".join(f"<li>#{t['rank']:.0f} {H(t['title'])} <span class='m'>— {H(t['cat'])}, {H(t['days'] or '?')} of 14 days on the list</span></li>"
                       for t in f["top"] if t["rank"] is not None)
        price = ("–" if f["price_low"] is None else _rs(f["price_low"]) if f["price_low"] == f["price_high"]
                 else f"{_rs(f['price_low'])}–{_rs(f['price_high'])}")
        cost = ("listed price looks like another pack size — quotes needed" if f["unit_flag"] else _rs(f["ind_cost"])) if f["ind_cost"] is not None else "not priced yet"
        mg = (f"{_pct(f['q_margin'])} on a written quote" if f["q_margin"] is not None else
              f"{_pct(f['margin'])} on a listed price (confirm with quotes)" if f["margin"] is not None else "–")
        kv = [("On Amazon.in lists", f"{f['found']} product{'' if f['found'] == 1 else 's'} · {f['lasting']} lasting · {f['slipping']} slipping"),
              ("Amazon price band", price), ("Supplier price (IndiaMART, listed)", cost), ("Your margin*", mg)]
        if f["quotes"]:
            kv.append(("Quotes", f"{f['quotes']} received, {f['written']} written"))
        if f["change"]:
            kv.append(("Since last report", f["change"]))
        cards.append(f"<div class='card'><div class='h'><b>{H(f['kw'])}</b> <span class='v'>{VERDICT_ICON.get(f['verdict'], '')} "
                     f"{H(f['verdict'])}</span></div><div class='why'>{H(f['why'])}</div><table>"
                     + "".join(f"<tr><th>{H(k)}</th><td>{H(v)}</td></tr>" for k, v in kv) + "</table>"
                     + (f"<ul class='tops'>{tops}</ul>" if tops else "") + "</div>")
    cyc = a["money"].get("cycle")
    money_html = ""
    if cyc:
        ex = " (using a 15% example margin — no family has a price yet)" if a["money"].get("example") else f" (at {_pct(cyc['margin'])} margin)"
        money_html = (f"<h2>What your capital can carry</h2><p>With ₹{par['budget']:,.0f} and money back after "
                      f"{par['lead']:.0f} days' lead time plus the buyer's payment terms{ex}:</p><table>"
                      f"<tr><th>Buyer pays</th><th>Cycle</th><th>Sales a month</th><th>Gross profit a month</th></tr>"
                      f"<tr><td>in {par['terms']:.0f} days (your setting)</td><td>{cyc['terms']['days']:.0f} d</td><td>{_rs(cyc['terms']['sales'])}</td><td>{_rs(cyc['terms']['gross'])}</td></tr>"
                      f"<tr><td>twice as late</td><td>{cyc['late']['days']:.0f} d</td><td>{_rs(cyc['late']['sales'])}</td><td>{_rs(cyc['late']['gross'])}</td></tr>"
                      f"<tr><td>in advance / on delivery</td><td>{cyc['advance']['days']:.0f} d</td><td colspan='2'>capital stops being the limit: the number of buyers is</td></tr></table>"
                      "<p class='m'>These are ceilings set by your capital, not a sales forecast: you only reach them if buyers order "
                      "that much. Payment terms, not the product, set the ceiling. Before your time, rent and any bad debt.</p>")
    if a["money"].get("per_lakh"):
        lo, hi = a["money"]["per_lakh"]
        rec = a["money"].get("orders_to_recover")
        money_html = (f"<h2>What a broker earns</h2><p>At 2–5% commission, every ₹1,00,000 of orders earns ₹{lo:,}–₹{hi:,}."
                      + (f" Earning back your ₹{par['budget']:,.0f} test budget takes ₹{rec[0]:,.0f}–₹{rec[1]:,.0f} of orders." if rec else "")
                      + " Put the commission in writing before you introduce a buyer and a supplier.</p>")
    if a["money"].get("units_for_registration"):
        money_html += (f"<p>At ₹{par['unit_margin']:,.0f} margin per unit, the first year's refurbisher registration "
                       f"(₹20,000) takes {a['money']['units_for_registration']} units to earn back.</p>")
    rfq = ""
    q = [f["kw"] for f in a["families"] if f["verdict"] in ("QUOTE", "PURSUE", "TEST")]
    if rfq_fn and q and m["economics"] in ("resale", "commission"):
        rfq = ("<h2>Quote request to send suppliers</h2><div class='box'><pre style='white-space:pre-wrap;margin:0'>"
               + H(rfq_fn(q[0], "your usual monthly quantity", r.get("city") or "your city")) + "</pre></div>")
    built = ""
    if a["building"]:
        built = (f"<p class='box'>⏳ History is building for {H(', '.join(f'{k} (day {v} of {HISTORY_NEEDED})' for k, v in a['building'].items()))}. "
                 f"'Lasting' verdicts in those categories start {H(a['ready_on'])}.</p>")
    steps = "".join(f"<li>{H(s)}</li>" for s in a["client_steps"])
    comp = "".join(f"<li>{H(c)}</li>" for c in a["compliance"])
    goal = (f"{p['lines']} of {p['need_lines']} product lines with a written quote at ≥{PURSUE_MARGIN * 100:.0f}% margin · " if p["need_lines"] else "") + \
           f"{p['calls']} of {p['need_calls']} buyer conversations"
    return (f"<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{H(r.get('client', ''))} Radar</title><style>{css}</style></head><body>"
            f"<h1>{H(r.get('client', ''))} — your Radar, {H(a['today'])}</h1>"
            f"<div class='m'>{H(m['name'])} · prepared by OneZero Bazaar Radar</div>"
            f"<p>{H(m['fit_note'])}</p>{built}"
            f"<h2>Pilot: {H(p['state'])}</h2><p>{H(goal)}. The pilot runs {PILOT_DAYS} days; if the goal is not met we stop or change the families.</p>"
            f"<h2>Your product families</h2>" + "".join(cards) +
            f"<p class='m'>* Margin if you sell to a business at {par['sell_pct']:.0f}% of Amazon's price without GST "
            f"(GST {par['gst']:.0f}% assumed), buying at the supplier price plus {par['freight']:.0f}% freight. Listed IndiaMART "
            "prices are not quotes; a supplier price under 10% or over 100% of Amazon's usually means a different pack size. "
            "Amazon ranks show what keeps selling, not how many units. Prices were observed on the date above.</p>"
            f"{money_html}{rfq}<h2>Next steps</h2><ol>{steps}</ol><h2>Rules that apply to this business</h2><ul>{comp}</ul>"
            f"<p class='m'>Not legal or tax advice: check the rules with your CA. "
            + (f"Questions: reply to {H(reply_to)}." if reply_to else "") + "</p></body></html>")
