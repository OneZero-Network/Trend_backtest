"""v1.84 DECISION CARD — one product, seven answers, each with its evidence grade.

  1 WHAT        demand on the lists + how often that signal has been right (scoreboard) + season + certification
  2 HOW MANY    units a month at this rank (estimate.py's sales curve from "bought in past month" anchors) × the share a
                new seller can expect → a range for YOU, not for the listing
  3 FROM WHOM   landed cost: written quote > a cost you give > IndiaMART listed price > nothing
  4 HOW MUCH    newsvendor: stock the quantity whose chance of selling out equals
                (profit per unit sold) ÷ (profit per unit sold + loss per unit left over); first a TEST BATCH
  5 UNTIL WHEN  the last day to order: season date − selling window − supplier lead time; non-seasonal: re-check in
                14 days, stop re-ordering when it starts slipping
  6 WHERE       profit per unit on Amazon (2026 fee model), Meesho, local/WhatsApp, B2B; the demand estimate describes
                Amazon, so other channels get a test batch only
  7 RISK        certification, crowding, a demand number that rests on few anchors

Grades: A (measured) · B (estimated) · C (thin) · D (none). The verdict can only be as strong as the weakest of
demand, units and cost — a GO needs a WRITTEN quote, because a listed price is not a price.
"""
import math
from datetime import date, timedelta
from statistics import NormalDist

import pandas as pd

import compliance
import estimate
import fees
import season

SHARE = estimate.DEFAULTS["seller_share"]              # a new seller's share of the listing's sales (ASSUMED range)
SHARE_MID = math.sqrt(SHARE[0] * SHARE[1])
SHARE_SIGMA = (math.log(SHARE[1]) - math.log(SHARE[0])) / math.sqrt(12)
WINDOW = 45                 # days a non-seasonal stock is planned to sell in
LEAD_DEFAULT = 7            # supplier lead time when no quote says
SALVAGE = 0.10              # left-over units cleared at 10% of the net price
GO_MARGIN, MIN_MARGIN = 0.20, 0.10
TEST_WEEKS = 2
CHANNELS = {"amazon": (1.0, None), "meesho": (0.8, 0.05), "local": (0.75, 0.03), "b2b": (0.6, 0.0)}   # ASSUMED, as lots.py
DELIVERY = {"meesho": 70.0, "local": 40.0, "b2b": 10.0}  # ASSUMED ₹ per unit you pay to get it to the buyer (Amazon's is in fees.py)
ND = NormalDist()


def _f(v):
    try:
        x = float(str(v).replace(",", "").replace("₹", "").strip())
        return None if x != x else x
    except (TypeError, ValueError):
        return None


def _s(v):
    v = "" if v is None else str(v)
    return "" if v.lower() in ("nan", "none") else v.strip()


def worst(*grades):
    return max(g for g in grades if g)                # 'A' < 'B' < 'C' < 'D'


# ─── 2 HOW MANY ────────────────────────────────────────────────────────
def units(rank, cat, anc):
    """→ dict listing units/month (P10/P50/P90), yours, sigma, grade, source; or grade D."""
    curve = estimate.sales_curve(anc, cat) if anc is not None and len(anc) and rank else None
    if not curve:
        return {"grade": "D", "source": "no 'bought in past month' anchors yet — no unit number is invented"}
    a, b, sigma, n, src = curve
    med = math.exp(a + b * math.log(rank))
    s_you = math.sqrt(sigma ** 2 + SHARE_SIGMA ** 2)
    you = med * SHARE_MID
    z = 1.2816
    grade = "A" if n >= 5 and "other categories" not in src else "B" if "other categories" not in src else "C"
    return {"grade": grade, "source": src, "listing_p50": med, "listing_p10": med * math.exp(-z * sigma),
            "listing_p90": med * math.exp(z * sigma), "you_p50": you, "you_p10": you * math.exp(-z * s_you),
            "you_p90": you * math.exp(z * s_you), "sigma": s_you}


# ─── 3 FROM WHOM ───────────────────────────────────────────────────────
def cost(asin, quotes_df=None, audits=None, ind_cost=None, given=None, freight_pct=6.0, quotes_mod=None):
    """→ dict landed, grade, source, moq, lead, supplier."""
    if given is not None:
        return {"landed": given * (1 + freight_pct / 100), "grade": "B", "source": f"your cost ₹{given:,.0f} + {freight_pct:.0f}% freight",
                "moq": None, "lead": None, "supplier": ""}
    if quotes_df is not None and len(quotes_df) and quotes_mod is not None:
        jobs = set()
        if audits is not None and len(audits) and "asin" in audits:
            jobs = set(audits.loc[audits["asin"].astype(str) == asin, "job_id"].astype(str))
        q = quotes_df[quotes_df["job_id"].astype(str).isin(jobs) | quotes_df.get("notes", pd.Series("", index=quotes_df.index)).astype(str).str.contains(asin)]
        w = q[q["written"].astype(str) == "yes"] if "written" in q else q.iloc[0:0]
        if len(w):
            best = min(((quotes_mod.landed(dict(r))["landed"], r) for _, r in w.iterrows()), key=lambda x: x[0])
            r = best[1]
            return {"landed": best[0], "grade": "A", "source": f"written quote from {r.get('supplier', '')}",
                    "moq": _f(r.get("moq")), "lead": _f(r.get("lead_days")), "supplier": _s(r.get("supplier"))}
    if ind_cost:
        return {"landed": ind_cost * (1 + freight_pct / 100), "grade": "B",
                "source": f"IndiaMART listed ~₹{ind_cost:,.0f} + {freight_pct:.0f}% freight (not a quote)",
                "moq": None, "lead": None, "supplier": ""}
    return {"landed": None, "grade": "D", "source": "no supplier price yet", "moq": None, "lead": None, "supplier": ""}


# ─── 6 WHERE ───────────────────────────────────────────────────────────
def channels(price, landed, kg=None, gst=0.18):
    """Profit per unit and margin per channel at this Amazon price (ex-GST, after fees)."""
    out = {}
    for ch, (pf, fee) in CHANNELS.items():
        sell = price * pf
        ex = sell / (1 + gst)
        if ch == "amazon":
            e = fees.economics(sell, cost=0, kg=kg)
            net = e["profit"] if e.get("profit") is not None else None
            note = "2026 fee model" + ("" if e.get("profit") is not None else " (add the weight for the shipping fee)")
            if net is None:
                net = ex - e["fees"] - 75 * (1 + 2 * 0.08 / 0.92)
                note = "2026 fee model, ₹75 shipping assumed (weight unknown)"
        else:
            dl = DELIVERY.get(ch, 0.0)
            net, note = ex * (1 - fee) - dl, f"ASSUMED: {pf * 100:.0f}% of Amazon's price, {fee * 100:.0f}% fees, ₹{dl:.0f} delivery"
        prof = None if landed is None else net - landed
        out[ch] = {"net": net, "profit": prof, "margin": None if prof is None or not ex else prof / ex, "note": note,
                   "demand_measured": ch == "amazon"}
    return out


# ─── 4 HOW MUCH ────────────────────────────────────────────────────────
def expected_profit(q, net, landed, med, sigma, salvage):
    """E[profit] of stocking q when demand over the window is lognormal(median med, sigma): sold units earn `net`,
    left-overs earn `salvage`, every unit costs `landed`. 400-point quantile grid (deterministic)."""
    if q <= 0:
        return 0.0
    tot = 0.0
    for i in range(400):
        d = med * math.exp(sigma * ND.inv_cdf((i + 0.5) / 400))
        sold = min(d, q)
        tot += sold * net + (q - sold) * salvage
    return tot / 400 - q * landed


def newsvendor(net, landed, u, window_days, moq=None):
    """→ dict cr, q_star, test, expected profits, cash, reorder, warnings. Demand over the window is lognormal around
    your P50. A supplier minimum above the best quantity is judged on expected profit, not refused by rule."""
    if net is None or landed is None or net <= landed:
        return {"q_star": 0, "test": 0, "cr": None, "warn": ["no profit per unit at this price — do not stock"]}
    salvage = net * SALVAGE
    cr = (net - landed) / (net - salvage)
    warn = []
    if u.get("grade") == "D":
        t = int(moq or 0)
        return {"q_star": None, "test": t, "cr": cr, "reorder": "", "warn": ["no demand number: test with the supplier's minimum only"
                                                                            + ("" if moq else " (ask for it)")]}
    med = u["you_p50"] * window_days / 30
    q_star = max(0, round(med * math.exp(ND.inv_cdf(min(max(cr, 0.01), 0.99)) * u["sigma"])))
    test = max(math.ceil(u["you_p10"] * 7 * TEST_WEEKS / 30), 1)
    test = min(test, max(q_star, 1))
    blocked = False
    if moq and moq > test:
        e_moq = expected_profit(moq, net, landed, med, u["sigma"], salvage)
        if moq > q_star:
            if e_moq > 0:
                warn.append(f"the supplier's minimum ({moq:.0f}) is above the best quantity (~{q_star}); still ~₹{e_moq:,.0f} "
                            "profit expected over the window, but negotiate a smaller first order")
            else:
                warn.append(f"the supplier's minimum ({moq:.0f}) loses ~₹{-e_moq:,.0f} on expectation — negotiate or pass")
                blocked = True
        test = int(moq)
    e_test = expected_profit(test, net, landed, med, u["sigma"], salvage)
    reorder = (f"when {math.ceil(0.6 * test)} of the {test} sell within 21 days, top up to ~{q_star}" if q_star > test
               else "no top-up planned in this window: re-check after it sells")
    return {"q_star": q_star, "test": test, "cr": cr, "warn": warn, "blocked": blocked, "e_test": e_test,
            "e_best": expected_profit(q_star, net, landed, med, u["sigma"], salvage), "cash": test * landed, "reorder": reorder,
            "med": med, "sigma": u["sigma"], "net": net, "landed": landed, "salvage": salvage}


# ─── 5 UNTIL WHEN ──────────────────────────────────────────────────────
def timing(title, today, lead, falling):
    t = date.fromisoformat(str(today)[:10])
    flag = compliance.seasonal_flag(title)
    if falling:
        return {"last_buy": None, "window": 0, "note": "it has started slipping: do not order new stock; sell what you have"}
    if flag:
        w = season.window(flag, today)
        if w.get("days_to"):
            event = t + timedelta(days=w["days_to"])
            sell = min(WINDOW, max(w["days_to"] - lead, 0))
            last = event - timedelta(days=sell + lead)
            if last < t:
                return {"last_buy": None, "window": max(w["days_to"] - lead, 0),
                        "note": f"{w['event']} on {event}: too late to order stock for it (lead {lead:.0f} days)"}
            return {"last_buy": last.isoformat(), "window": sell, "note": f"{w['event']} on {event}: order by {last}"}
        return {"last_buy": None, "window": 0, "note": w["note"]}
    return {"last_buy": (t + timedelta(days=14)).isoformat(), "window": WINDOW,
            "note": "not seasonal: re-check in 14 days; stop re-ordering the day it starts slipping"}


# ─── the card ──────────────────────────────────────────────────────────
def apply_budget(nv, landed, moq, budget, reasons=()):
    """v1.85: the Capital Guard's next-bet limit → (nv, block reason or ''). Never lets a card ask for more cash than
    the rules allow; a supplier minimum above it is a NO unless the supplier agrees to a smaller paid sample."""
    if budget is None or not landed:
        return nv, ""
    aff = int(budget // landed)
    nv = dict(nv, affordable=aff, budget=budget)
    if budget <= 0:
        return nv, "capital rule: " + (reasons[0] if reasons else "no bet allowed now")
    if moq and moq > aff:
        return nv, (f"the supplier's minimum ({moq:.0f} units, ₹{moq * landed:,.0f}) is over your next-bet limit of ₹{budget:,.0f} "
                    f"({aff} units) — ask for a paid sample of up to {aff} units, or pass")
    if nv.get("test", 0) > aff:
        nv["test"], nv["cash"] = aff, aff * landed
        if nv.get("med") is not None:
            nv["e_test"] = expected_profit(aff, nv["net"], landed, nv["med"], nv["sigma"], nv["salvage"])
        nv["warn"] = list(nv.get("warn", [])) + [f"first batch cut to {aff} units to stay within your ₹{budget:,.0f} next-bet limit"]
        q = nv.get("q_star") or 0
        nv["reorder"] = (f"when {math.ceil(0.6 * aff)} of the {aff} sell within 21 days, top up to ~{q} (if the limit allows)"
                         if q > aff else "no top-up planned in this window: re-check after it sells")
    return nv, ""


def card(asin, signals, today, sb=None, anc=None, quotes_df=None, audits=None, ind_costs=None, given_cost=None,
         quotes_mod=None, cat_names=None, budget=None, budget_reasons=()):
    """→ dict with the seven answers, grades and a verdict, or {'verdict': 'UNKNOWN'} when the product is not on our lists."""
    s = signals[signals["asin"].astype(str) == asin] if signals is not None and len(signals) else pd.DataFrame()
    if s.empty:
        return {"asin": asin, "verdict": "UNKNOWN", "why": "not on the Amazon.in lists we track in the last 14 days — "
                "no demand evidence, so no card (send a product that is)"}
    r = s.iloc[0]
    title, cat = _s(r.get("title")), _s(r.get("category_slug"))
    price = _f(r.get("price_inr"))
    rank = _f(r.get("median_rank")) or _f(r.get("bs_rank_today"))
    lasting = _s(r.get("durable")).lower() == "true"
    falling = _s(r.get("exit_flag")) == "falling"
    days = _s(r.get("days_on_list_14d"))
    rules = (sb or {}).get("rules", {})
    track = rules.get("falling") if falling else rules.get("lasting") if lasting else rules.get("all")
    beats = (sb or {}).get("vs_naive", ("", None))[0] == "beats"
    d_grade = "D" if falling else ("A" if lasting and beats else "B" if lasting else "C")
    comp = compliance.compliance_flags(title, cat)
    if comp.startswith("REVIEW"):
        seen, tags = set(), []
        for t_ in comp.replace("REVIEW: ", "").split(";"):
            key = t_.split("—")[0].split("(")[0].strip().lower()[:12]
            if key and key not in seen:
                seen.add(key)
                tags.append(t_.split("—")[0].strip())
        comp = "REVIEW: " + "; ".join(tags)
    kg = fees.weight_kg(title)
    u = units(rank, cat, anc)
    c = cost(asin, quotes_df, audits, (ind_costs or {}).get(asin), given_cost, quotes_mod=quotes_mod)
    ch = channels(price, c["landed"], kg) if price else {}
    am = ch.get("amazon", {})
    best = max(ch.items(), key=lambda kv: (kv[1]["profit"] or -1e9)) if ch and c["landed"] is not None else (None, {})
    lead = c["lead"] or LEAD_DEFAULT
    tm = timing(title, today, lead, falling)
    nv = newsvendor(am.get("net"), c["landed"], u, tm["window"] or WINDOW, c["moq"]) if price and tm["window"] else \
         {"q_star": 0, "test": 0, "cr": None, "warn": [tm["note"]]}
    nv, budget_block = apply_budget(nv, c["landed"], c["moq"], budget, budget_reasons)
    overall = worst(d_grade, u["grade"], c["grade"])
    m = am.get("margin")
    if falling or (m is not None and m < MIN_MARGIN and (best[1].get("margin") or 0) < MIN_MARGIN):
        verdict, why = "NO", ("it has started slipping" if falling else
                              f"{(m or 0) * 100:.0f}% margin on Amazon and no channel reaches {MIN_MARGIN * 100:.0f}%")
    elif not tm["window"]:
        verdict, why = "NO", tm["note"]
    elif nv.get("blocked"):
        verdict, why = "NO", nv["warn"][-1]
    elif c["grade"] == "D":
        verdict, why = "QUOTE FIRST", "no supplier price yet: get 3 written quotes"
    elif c["grade"] != "A":
        verdict, why = "QUOTE FIRST", (f"{(m or 0) * 100:.0f}% margin on a price that is not a quote ({c['source']}) — "
                                       "get written quotes before money moves")
    elif d_grade == "C":
        verdict, why = "WATCH", "on the lists but not lasting yet"
    elif m is not None and m >= GO_MARGIN:
        verdict, why = "GO — TEST BATCH", (f"{m * 100:.0f}% margin on Amazon on a written quote; demand grade {d_grade}"
                                          + ("; certification needed: " + comp.replace("REVIEW: ", "")[:60] if comp.startswith("REVIEW") else ""))
    else:
        verdict, why = "WATCH", f"{(m or 0) * 100:.0f}% margin on Amazon — under {GO_MARGIN * 100:.0f}%"
    if budget_block and verdict.startswith("GO"):
        verdict, why = ("HOLD — CAPITAL RULE" if budget_block.startswith("capital rule") else "NO — OVER BUDGET"), budget_block
    return {"asin": asin, "title": title, "category": (cat_names or {}).get(cat, cat), "price": price, "rank": rank,
            "days": days, "lasting": lasting, "falling": falling, "track": track, "beats": beats, "d_grade": d_grade,
            "comp": comp if comp.startswith("REVIEW") else "", "units": u, "cost": c, "channels": ch, "best": best[0],
            "timing": tm, "qty": nv, "grade": overall, "verdict": verdict, "why": why, "today": str(today), "budget": budget,
            "seller_offers": _s(r.get("seller_offers"))}


def candidates(signals, ind_costs, n=5):
    """Tonight's best candidates for a card: lasting, not slipping, not seasonal-out, priced on IndiaMART or quoted."""
    if signals is None or signals.empty:
        return []
    s = signals.copy()
    keep = (s.get("durable", pd.Series("", index=s.index)).astype(str).str.lower() == "true") \
        & (s.get("exit_flag", pd.Series("", index=s.index)).fillna("").astype(str) != "falling") \
        & (s.get("non_product", pd.Series("", index=s.index)).fillna("").astype(str).isin(["", "nan"]))
    s = s[keep & s["asin"].astype(str).isin(set((ind_costs or {}).keys()))]
    if "durable_score" in s:
        s = s.assign(_d=pd.to_numeric(s["durable_score"], errors="coerce")).sort_values("_d", ascending=False)
    return list(s["asin"].astype(str).head(n))


# ─── outputs ───────────────────────────────────────────────────────────
ICON = {"GO — TEST BATCH": "🟢", "QUOTE FIRST": "🧾", "WATCH": "👀", "NO": "🔴", "UNKNOWN": "⚪", "HOLD — CAPITAL RULE": "🧊",
        "NO — OVER BUDGET": "💸"}


def _rs(x):
    return "–" if x is None else f"₹{x:,.0f}"


def _pct(x):
    return "–" if x is None else f"{x * 100:.0f}%"


def _rank(r):
    return "–" if r is None else f"{r:.0f}"


def owner_text(k, esc=lambda s: s):
    if k["verdict"] == "UNKNOWN":
        return f"⚪ {esc(k['asin'])}: {esc(k['why'])}"
    u, c, q, t = k["units"], k["cost"], k["qty"], k["timing"]
    tr = k.get("track") or {}
    L = [f"{ICON.get(k['verdict'], '•')} <b>{esc(k['title'][:70])}</b> — {k['verdict']} (grade {k['grade']})",
         f"   {esc(k['why'])}",
         f"1 What: {'📉 slipping (was lasting)' if k['falling'] and k['lasting'] else '📉 slipping' if k['falling'] else '🏆 lasting' if k['lasting'] else 'on the list'} · #{_rank(k['rank'])} in "
         f"{esc(k['category'])} · {k['days']} of 14 days" + (f" · {'warnings' if k['falling'] else 'calls'} like this were right "
                                                            f"{_pct(tr.get('rate'))} of the time ({tr.get('unique', 0)} products)"
                                                            if tr.get("rate") is not None else ""),
         ("2 How many: " + (f"listing ~{u['listing_p50']:,.0f}/month ({u['listing_p10']:,.0f}–{u['listing_p90']:,.0f}); "
                            f"you ~{u['you_p50']:,.0f}/month ({u['you_p10']:,.0f}–{u['you_p90']:,.0f}) [{u['grade']}]"
                            if u["grade"] != "D" else esc(u["source"]))),
         f"3 From whom: {_rs(c['landed'])} landed — {esc(c['source'])} [{c['grade']}]",
         ("4 How much: " + (f"first batch {q['test']} (cash ~{_rs(q.get('cash'))}, expected profit ~{_rs(q.get('e_test'))}), "
                            + (f"plan up to {q['q_star']} ({esc(q.get('reorder', ''))})" if q["q_star"] > q["test"]
                               else f"best quantity for the window ~{q['q_star']}") if q.get("q_star")
                            else f"first batch {q['test']}" if q.get("test") else "none")
          + ("" if not q.get("warn") else " ⚠️ " + esc("; ".join(q["warn"])))),
         f"5 Until when: {esc(t['note'])}",
         "6 Where: " + " · ".join(f"{ch} {_rs(v['profit'])}/unit ({_pct(v['margin'])})" for ch, v in k["channels"].items())
         + ("" if not k["channels"] else " — only Amazon's demand is measured")]
    if k["comp"]:
        L.append(f"7 Risk: ⚖ {esc(k['comp'].replace('REVIEW: ', '')[:90])}")
    if k.get("budget") is not None:
        L.append(f"💰 Budget: next bet ≤ ₹{k['budget']:,.0f}" + (f" → up to {q.get('affordable')} units" if q.get("affordable") is not None else ""))
    return "\n".join(L)


def cards_message(cards, esc=lambda s: s):
    if not cards:
        return "No Decision Cards tonight: no lasting product has a supplier price yet. /decide <link> builds one on demand."
    return "\n\n".join(owner_text(k, esc) for k in cards)


def html(k):
    from html import escape as H
    u, c, q, t = k["units"], k["cost"], k["qty"], k["timing"]
    tr = k.get("track") or {}
    rows = [("1 · What sells", f"{'Slipping' if k['falling'] else 'Lasting bestseller' if k['lasting'] else 'On the list'}: "
             f"#{_rank(k['rank'])} in {k['category']}, {k['days']} of the last 14 days."
             + (f" Products we called this way stayed on the list {_pct(tr.get('rate'))} of the time over 14 days "
                f"({tr.get('unique', 0)} products; 95% range {_pct(tr.get('lo'))}–{_pct(tr.get('hi'))})." if tr.get("rate") is not None else ""),
             k["d_grade"]),
            ("2 · How many", (f"The listing sells about {u['listing_p50']:,.0f} a month (range {u['listing_p10']:,.0f}–{u['listing_p90']:,.0f}). "
                              f"A new seller can expect about {u['you_p50']:,.0f} a month ({u['you_p10']:,.0f}–{u['you_p90']:,.0f}), "
                              f"assuming a {SHARE[0] * 100:.0f}–{SHARE[1] * 100:.0f}% share. Based on {u['source']}." if u["grade"] != "D" else u["source"]),
             u["grade"]),
            ("3 · From whom", f"{_rs(c['landed'])} per unit landed: {c['source']}.", c["grade"]),
            ("4 · How much", (f"First batch {q['test']} units (cash about {_rs(q.get('cash'))}, expected profit over the window about "
                              f"{_rs(q.get('e_test'))}). "
                              + (f"Plan up to {q['q_star']} for the selling window: {q.get('reorder', '')}." if q["q_star"] > q["test"]
                                 else f"The best quantity for the window is about {q['q_star']}.")
                              if q.get("q_star") else f"First batch {q.get('test', 0)} units.")
             + "".join(" " + w[0].upper() + w[1:] + "." for w in q.get("warn", [])), ""),
            ("5 · Until when", t["note"], ""),
            ("6 · Where to sell", "; ".join(f"{ch}: {_rs(v['profit'])} a unit ({_pct(v['margin'])}) — {v['note']}" for ch, v in k["channels"].items())
             + ". Only Amazon's demand is measured; other channels get a test batch.", "B")]
    if k["comp"]:
        rows.append(("7 · Risk", "Certification: " + k["comp"].replace("REVIEW: ", ""), ""))
    body = "".join(f"<tr><th>{H(a)}</th><td>{H(b)}</td><td class='g'>{H(g)}</td></tr>" for a, b, g in rows)
    return (f"<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>Decision card</title><style>body{{font-family:Arial,sans-serif;max-width:760px;margin:auto;padding:16px;"
            f"color:#1f2328;line-height:1.45}}table{{border-collapse:collapse;width:100%;font-size:14px}}th,td{{border:1px solid #ddd;"
            f"padding:8px;text-align:left;vertical-align:top}}th{{width:26%;background:#f4f4f2}}.g{{width:6%;text-align:center;"
            f"font-weight:bold}}.v{{font-size:18px;font-weight:bold}}.m{{color:#59636e;font-size:13px}}</style></head><body>"
            f"<h1>{H(k['title'][:90])}</h1><p class='m'>{H(k['asin'])} · {H(k['today'])} · OneZero Bazaar Radar</p>"
            f"<p class='v'>{ICON.get(k['verdict'], '')} {H(k['verdict'])} — overall grade {H(k['grade'])}</p><p>{H(k['why'])}</p>"
            f"<table>{body}</table><p class='m'>Grades: A measured · B estimated · C thin · D none. The verdict is only as strong as "
            f"the weakest of demand, units and cost. Amazon ranks show what keeps selling, not unit sales; unit numbers come from "
            f"'bought in past month' anchors. Prices observed on the date above. Not financial advice.</p></body></html>")
