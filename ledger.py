"""v1.84 CLAIMS LEDGER — what we actually told people, recorded before the outcome, graded after it. Append-only.

The scoreboard tests the RULES on all history; the ledger audits the CLAIMS we published: the bot's "lasting" lists,
the exit warnings, every GO Decision Card, every lot's predicted sell-through. Each row carries the probability we
stated (taken from the scoreboard at the time, never adjusted later), the date it resolves and the model version.

Integrity rules
  • A row is never edited after it is written, except to fill its outcome once — and an outcome is never changed.
  • The same claim about the same product is not re-recorded while an earlier one is still open (no double counting).
  • An outcome day that was not observed is read from up to 2 days later; if still unseen, the row is closed as
    'unresolvable' and left out of every score (never counted as a hit or a miss).
  • Rows older than 400 days are dropped from the sheet (the daily archive keeps them).
"""
import hashlib
from datetime import date, timedelta

import pandas as pd

LEDGER_COLS = ["id", "made_on", "kind", "subject", "category", "claim", "p", "p_lo", "p_hi", "horizon", "resolve_on",
               "version", "evidence", "source", "outcome", "resolved_on", "score"]
KINDS = {"lasting_14": (14, "still on its bestseller list"),
         "falling_14": (14, "off its bestseller list"),
         "decision_go_14": (14, "still on its bestseller list (GO card's demand holds)"),
         "lot_sell_30": (30, "share of units sold by day 30")}
TOL = 2
KEEP_DAYS = 400


def _d(x):
    return x if isinstance(x, date) else date.fromisoformat(str(x)[:10])


def frame(df):
    if df is None or getattr(df, "empty", True):
        return pd.DataFrame(columns=LEDGER_COLS)
    df = df.copy().astype(str)
    for c in LEDGER_COLS:
        if c not in df:
            df[c] = ""
    return df[LEDGER_COLS].replace({"nan": "", "None": ""})


def _f(v):
    try:
        x = float(v)
        return None if x != x else x
    except (TypeError, ValueError):
        return None


def claim(kind, subject, made_on, category="", p=None, p_lo=None, p_hi=None, evidence="", source="", version=""):
    h, text = KINDS[kind]
    resolve = (_d(made_on) + timedelta(days=h)).isoformat()
    cid = hashlib.sha1(f"{kind}|{subject}|{made_on}".encode()).hexdigest()[:12]
    fmt = lambda x: "" if x is None else f"{x:.4f}"
    return {"id": cid, "made_on": str(made_on), "kind": kind, "subject": str(subject), "category": str(category),
            "claim": f"{text} on {resolve}", "p": fmt(p), "p_lo": fmt(p_lo), "p_hi": fmt(p_hi), "horizon": str(h),
            "resolve_on": resolve, "version": str(version), "evidence": str(evidence)[:120], "source": source,
            "outcome": "", "resolved_on": "", "score": ""}


def record(ledger, claims):
    """→ (ledger, added). Skips a claim whose kind+subject already has an open row, and exact duplicates (same id)."""
    led = frame(ledger)
    open_keys = set(zip(led.loc[led["outcome"] == "", "kind"], led.loc[led["outcome"] == "", "subject"]))
    ids = set(led["id"])
    new = []
    for c in claims:
        if c["id"] in ids or (c["kind"], c["subject"]) in open_keys:
            continue
        new.append(c)
        open_keys.add((c["kind"], c["subject"]))
        ids.add(c["id"])
    if not new:
        return led, 0
    return pd.concat([led, pd.DataFrame(new, columns=LEDGER_COLS)], ignore_index=True), len(new)


def _present_index(hist):
    if hist is None or len(hist) == 0 or "list" not in hist:
        return set(), {}
    b = hist[hist["list"] == "bestsellers"]
    on = set(zip(b["asin"].astype(str), b["category_slug"].astype(str), b["date"].astype(str)))
    days = {}
    for c, d in zip(b["category_slug"].astype(str), b["date"].astype(str)):
        days.setdefault(c, set()).add(d)
    return on, days


def resolve(ledger, hist, today, lots=None, kinds=None):
    """Fill outcomes that are due. Binary kinds: '1'/'0' and Brier score (p − outcome)²; lot_sell_30: the real share
    sold and squared error. Never touches a row that already has an outcome. → (ledger, resolved_now)."""
    led = frame(ledger)
    on, days = _present_index(hist)
    t = _d(today)
    lots_by = {}
    if lots is not None and len(lots):
        for _, r in lots.iterrows():
            lots_by[str(r.get("lot_id"))] = r
    n = 0
    for i, r in led.iterrows():
        if r["outcome"] != "" or _d(r["resolve_on"]) > t or (kinds is not None and r["kind"] not in kinds):
            continue
        kind, p = r["kind"], _f(r["p"])
        if kind == "lot_sell_30":
            lot = lots_by.get(r["subject"])
            u, s = (_f(lot.get("units")) if lot is not None else None), (_f(lot.get("units_sold")) if lot is not None else None)
            if not u:
                if (t - _d(r["resolve_on"])).days > TOL:
                    led.loc[i, ["outcome", "resolved_on"]] = ["unresolvable", t.isoformat()]
                    n += 1
                continue
            share = min(1.0, (s or 0) / u)
            led.loc[i, ["outcome", "resolved_on", "score"]] = [f"{share:.4f}", t.isoformat(),
                                                               "" if p is None else f"{(p - share) ** 2:.4f}"]
            n += 1
            continue
        cat_days = days.get(r["category"], set())
        od = next(((_d(r["resolve_on"]) + timedelta(days=k)).isoformat() for k in range(TOL + 1)
                   if (_d(r["resolve_on"]) + timedelta(days=k)).isoformat() in cat_days), None)
        if od is None:
            if (t - _d(r["resolve_on"])).days > TOL:
                led.loc[i, ["outcome", "resolved_on"]] = ["unresolvable", t.isoformat()]
                n += 1
            continue
        present = (r["subject"], r["category"], od) in on
        hit = int(not present) if kind == "falling_14" else int(present)
        led.loc[i, ["outcome", "resolved_on", "score"]] = [str(hit), od, "" if p is None else f"{(p - hit) ** 2:.4f}"]
        n += 1
    return led, n


def trim(ledger, today):
    led = frame(ledger)
    keep = led["made_on"].map(lambda d: (_d(today) - _d(d)).days <= KEEP_DAYS if d else True)
    return led[keep].reset_index(drop=True)


def summary(ledger):
    """Per kind: open, resolved, hit rate (or mean share), mean stated p, calibration gap, Brier, Brier of always
    saying the base rate (a forecast that knows nothing about the product), skill = 1 − Brier / reference."""
    led = frame(ledger)
    out = {}
    for kind in KINDS:
        k = led[led["kind"] == kind]
        res = k[~k["outcome"].isin(["", "unresolvable"])]
        o = pd.to_numeric(res["outcome"], errors="coerce")
        p = pd.to_numeric(res["p"], errors="coerce")
        both = pd.DataFrame({"o": o, "p": p}).dropna()
        base = float(o.mean()) if len(o) else None
        brier = float(((both["p"] - both["o"]) ** 2).mean()) if len(both) else None
        ref = float(((base - both["o"]) ** 2).mean()) if len(both) and base is not None else None
        out[kind] = {"open": int((k["outcome"] == "").sum()), "resolved": int(len(res)),
                     "unresolvable": int((k["outcome"] == "unresolvable").sum()), "rate": base,
                     "stated": float(both["p"].mean()) if len(both) else None,
                     "gap": (base - float(both["p"].mean())) if len(both) and base is not None else None,
                     "brier": brier, "skill": (1 - brier / ref) if brier is not None and ref else None}
    return out


def owner_line(summ):
    bits = []
    names = {"lasting_14": "'lasting'", "falling_14": "'slipping'", "decision_go_14": "GO cards", "lot_sell_30": "lot sell-through"}
    for kind, s in summ.items():
        if not (s["open"] or s["resolved"]):
            continue
        if s["resolved"]:
            gap = "" if s["gap"] is None else f", said {s['stated'] * 100:.0f}% (off by {s['gap'] * 100:+.0f} pts)"
            bits.append(f"{names[kind]} {s['rate'] * 100:.0f}% right of {s['resolved']}{gap}")
        else:
            bits.append(f"{names[kind]} {s['open']} open")
    return ("📒 Claims ledger: " + " · ".join(bits)) if bits else "📒 Claims ledger: nothing recorded yet."


# ─── what we claim, turned into rows ───────────────────────────────────
def from_index(ix, today, sb, version=""):
    """The bot's 'lasting' lists (ix['top']) → lasting_14 claims with the scoreboard's rate as the stated p."""
    l = (sb or {}).get("rules", {}).get("lasting", {}) if sb else {}
    p, lo, hi = (l.get("rate"), l.get("lo"), l.get("hi")) if l.get("enough") else (None, None, None)
    out = []
    for cat, asins in (ix or {}).get("top", {}).items():
        for a in asins:
            it = ix["items"].get(a, {})
            out.append(claim("lasting_14", a, today, cat, p, lo, hi, evidence=f"{it.get('d')}/{it.get('w')} days, #{it.get('r')}",
                             source="bot index", version=version))
    return out


def from_exits(signals, today, sb, limit=30, version=""):
    """Exit warnings we show (durable products that started falling) → falling_14 claims."""
    if signals is None or signals.empty or "exit_flag" not in signals:
        return []
    f = (sb or {}).get("rules", {}).get("falling", {}) if sb else {}
    p, lo, hi = (f.get("rate"), f.get("lo"), f.get("hi")) if f.get("enough") else (None, None, None)
    s = signals[(signals["exit_flag"].fillna("").astype(str) == "falling")
                & (signals.get("durable", pd.Series("", index=signals.index)).astype(str).str.lower() == "true")]
    if "durable_score" in s:
        s = s.assign(_d=pd.to_numeric(s["durable_score"], errors="coerce")).sort_values("_d", ascending=False)
    return [claim("falling_14", a, today, c, p, lo, hi, evidence=str(n)[:80], source="exit watch", version=version)
            for a, c, n in zip(s["asin"].head(limit), s["category_slug"].head(limit),
                               s.get("exit_note", pd.Series("", index=s.index)).head(limit))]
