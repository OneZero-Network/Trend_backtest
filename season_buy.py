"""v1.83 STOCK-NOW CALENDAR — buying ahead of a season, when goods are cheap and suppliers have time.

Reverse logic first: our bestseller history is 60 days (the archive started Oct 2026), so it cannot show last year's
Holi or summer peak. This calendar therefore rests on three things, each labelled:
  1. the date — season.py's festival calendar (STOCK window = 45–120 days ahead: time to quote, sample, order and
     receive; earlier than 120 days locks capital for months, later than 45 is too late for bulk orders);
  2. the size — Google Trends India, 5 years, per family: which month peaks and how high above a normal month
     (cached; a family Google cannot measure is reported as unmeasured, not as small);
  3. the cost — one IndiaMART search per family (keyed S|event|family), so quotes start from a known range.
What it cannot know before the season: the selling price. That appears on the lists ~30 days before the event; the
calendar says so instead of inventing a margin.
"""
from datetime import date, timedelta

import pandas as pd

import compliance
import season

# Families worth stocking per event, with the trap that comes with each (ASSUMED from domain knowledge; edit freely).
EVENT_FAMILIES = {
    "Makar Sankranti/Lohri/Pongal": (["kite", "kite charkhi", "cotton kite thread"],
                                     "Nylon / 'Chinese' and glass-coated manja is banned (NGT, 2017): plain cotton thread only."),
    "Republic/Independence Day": (["paper national flag", "tricolour badge", "tricolour wristband", "desk flag stand"],
                                  "Follow the Flag Code of India (2002, amended 2022) for material, size and use."),
    "Valentine's": (["teddy bear", "couple mug", "heart cushion", "rose gift box", "photo frame"],
                    "Soft toys are toys: BIS toys QCO (ISI mark) applies even to a teddy sold as a gift."),
    "Holi": (["herbal gulal", "pichkari", "water balloon"],
             "Sell only labelled, skin-safe colours; pichkaris are toys (BIS toys QCO)."),
    "Eid": (["attar", "prayer mat", "kurta pajama", "eid gift box"],
            "Dates, sweets and dry fruit are food: FSSAI licence needed."),
    "Rakhi": (["rakhi", "rakhi gift hamper"], "Hampers with sweets are food: FSSAI licence needed."),
    "Mother's/Father's Day": (["photo frame", "personalised mug"], ""),
    "Christmas/New Year": (["christmas tree", "santa cap", "party props"], ""),
    "Ganesh Chaturthi": (["eco friendly ganesh idol", "ganpati decoration"], "Plaster of Paris idols face state bans: clay only."),
    "Navratri/Durga Puja": (["dandiya sticks", "chaniya choli"], ""),
    "Karwa Chauth": (["karwa chauth thali", "sargi box"], ""),
    "Diwali": (["diya", "rangoli colours", "string lights", "gift box"], "Crackers are explosives: never."),
    "Summer": (["table fan", "neck fan", "air cooler", "ice pack", "insulated water bottle", "cotton towel"],
               "Fans and coolers are household electrical appliances: BIS QCO."),
    "Monsoon": (["raincoat", "umbrella", "shoe cover waterproof"], ""),
    "Winter": (["room heater", "thermal wear", "electric blanket"], "Heaters and blankets are electrical: BIS QCO."),
}
ACTION = {"stock": "BUY WINDOW", "prepare": "LOCAL STOCK ONLY", "promote": "PROMOTE / SELL", "early": "WATCH",
          "too_late": "OVER"}
TREND_MAX_AGE = 60        # days before a family's 5-year Trends shape is fetched again
TREND_PER_RUN = 6


def _d(x):
    return x if isinstance(x, date) else date.fromisoformat(str(x)[:10])


def season_start(name, today):
    first, last = season.SEASONS[name]
    t = _d(today)
    if season._in_season(t.month, first, last):
        return None                                        # in season now
    y = t.year if first > t.month else t.year + 1
    return date(y, first, 1)


def events(today):
    """Every event with its next date, days to it, phase and the order-by date (45 days before)."""
    t = _d(today)
    out = []
    for name in EVENT_FAMILIES:
        if name in season.SEASONS:
            st = season_start(name, t)
            if st is None:
                out.append({"event": name, "date": None, "days": 0, "phase": "promote", "order_by": None,
                            "note": f"{name} season now"})
                continue
            nxt = st
        else:
            fut = sorted(_d(x) for x in season.FESTIVALS.get(name, []) if _d(x) >= t)
            if not fut:
                continue
            nxt = fut[0]
        dt = (nxt - t).days
        ph = season.phase(dt)[0]
        out.append({"event": name, "date": nxt.isoformat(), "days": dt, "phase": ph,
                    "order_by": (nxt - timedelta(days=season.STOCK_MIN_LEAD)).isoformat() if ph == "stock" else None,
                    "opens": (nxt - timedelta(days=season.STOCK_MAX_LEAD)).isoformat() if ph == "early" else None})
    return sorted(out, key=lambda e: e["days"])


def family_key(event, kw):
    return f"S|{event}|{kw}"


def trend_shape(df, kw):
    """A pytrends 5-year weekly frame → {peak_month, amplitude, months_high}. amplitude = peak month mean ÷ median month."""
    if df is None or getattr(df, "empty", True) or kw not in df:
        return {"status": "unmeasured"}
    s = pd.to_numeric(df[kw], errors="coerce").dropna()
    if s.sum() == 0 or len(s) < 52:
        return {"status": "unmeasured"}
    mon = s.groupby(s.index.month).mean()
    med = float(mon.median()) or 0.1
    peak = int(mon.idxmax())
    amp = float(mon.max()) / med
    high = [int(m) for m, v in mon.items() if v >= 0.6 * float(mon.max())]
    return {"status": "ok", "peak_month": peak, "amplitude": round(amp, 2), "months_high": ",".join(map(str, high))}


def to_refresh(cache, today, evs):
    """Families of BUY WINDOW / LOCAL STOCK events whose Trends shape is missing or older than TREND_MAX_AGE."""
    t = _d(today)
    have = {}
    if cache is not None and len(cache):
        for _, r in cache.iterrows():
            try:
                have[str(r["kw"])] = _d(r["fetched"])
            except Exception:
                pass
    need = []
    for e in evs:
        if e["phase"] not in ("stock", "prepare"):
            continue
        for kw in EVENT_FAMILIES[e["event"]][0]:
            if kw not in have or (t - have[kw]).days > TREND_MAX_AGE:
                need.append(kw)
    return list(dict.fromkeys(need))[:TREND_PER_RUN]


def sourcing_rows(today, recent=(), per_run=5):
    """IndiaMART searches for the families of events in the BUY WINDOW, not searched recently."""
    rows = []
    if per_run <= 0:
        return rows
    for e in events(today):
        if e["phase"] != "stock":
            continue
        for kw in EVENT_FAMILIES[e["event"]][0]:
            k = family_key(e["event"], kw)
            if k in recent:
                continue
            rows.append({"asin": k, "product": kw, "search_words": kw, "price": "", "category": "", "compliance": "",
                         "_season": e["event"]})
            if len(rows) >= per_run:
                return rows
    return rows


MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def build(today, cache=None, ind_costs=None, hist_titles=()):
    """→ list of events with their families, evidence and the action."""
    trends = {}
    if cache is not None and len(cache):
        for _, r in cache.iterrows():
            trends[str(r["kw"])] = r.to_dict()
    seen = [str(t).lower() for t in hist_titles]
    out = []
    for e in events(today):
        kws, trap = EVENT_FAMILIES[e["event"]]
        fams = []
        for kw in kws:
            tr = trends.get(kw, {})
            cost = (ind_costs or {}).get(family_key(e["event"], kw))
            comp = compliance.compliance_flags(kw, "")
            fams.append({"kw": kw, "trend": tr, "cost": cost, "seen": sum(1 for t in seen if kw.split()[-1] in t),
                         "flag": comp.replace("REVIEW: ", "").split("—")[0].strip() if comp.startswith("REVIEW") else ""})
        out.append({**e, "action": ACTION.get(e["phase"], e["phase"]), "families": fams, "trap": trap})
    return out


def text(cal, esc=lambda s: s, limit=6):
    """Owner view (/season): the next events that need action, biggest first within each."""
    L = ["📅 <b>Stock-now calendar</b> — order ahead of the season, while suppliers have time"]
    shown = 0
    for e in cal:
        if e["phase"] in ("too_late",) or (e["phase"] == "early" and shown >= 3):
            continue
        when = f"{e['date']} ({e['days']} days)" if e.get("date") else "now"
        head = f"{'🟢' if e['phase'] == 'stock' else '🟡' if e['phase'] == 'prepare' else '🔵' if e['phase'] == 'promote' else '⚪'} "
        head += f"<b>{esc(e['event'])}</b> {when} — {e['action']}"
        if e.get("order_by"):
            head += f": order by {e['order_by']}"
        if e.get("opens"):
            head += f": window opens {e['opens']}"
        L.append(head)
        if e["phase"] in ("stock", "prepare"):
            for f in e["families"]:
                tr = f["trend"]
                size = (f"peaks {MONTHS[int(float(tr['peak_month'])) - 1]}, ×{float(tr['amplitude']):.1f} a normal month"
                        if str(tr.get("status")) == "ok" else "size not measured yet")
                cost = f" · IndiaMART ~₹{f['cost']:,.0f}" if f["cost"] else ""
                L.append(f"   • {esc(f['kw'])}: {size}{cost}" + (f" ⚖ {esc(f['flag'])}" if f["flag"] else ""))
            if e["trap"]:
                L.append(f"   ⚠️ {esc(e['trap'])}")
        shown += 1
        if shown >= limit:
            break
    L.append("<i>The selling price shows on the lists ~30 days before the event; get 3 quotes and a sample now, "
             "and let the Radar confirm demand before the bulk order.</i>")
    return "\n".join(L)
