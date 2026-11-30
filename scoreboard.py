"""v1.84 SCOREBOARD — does each signal actually know something? Graded on our own history, against simple rules.

The test (no look-ahead): for every past day D whose outcome day D+14 has been observed, take every product on a
bestseller list on D. Each rule decides on D using only rows up to D (durable.durability / exit_flags already drop
later rows). 14 days later we look: is it still on its category's list?

Rules graded
  lasting   durable.durability(...).durable              (what the bot and posts call "lasting")
  naive     on the list ≥ 7 of the last 14 observed days  (the simple rule a smart beginner would use)
  top20     rank ≤ 20 today                               (the other simple rule)
  all       every product on the list                     (the base rate)
  falling   durable.exit_flags(...) == 'falling'          (graded on the opposite outcome: gone 14 days later)

Honesty rules
  • Item-days are autocorrelated (the same product counts on 30 consecutive days), so intervals use the number of
    UNIQUE products, not item-days — wider, and closer to the truth.
  • A comparison is "beats" only when the difference holds at 95%; otherwise "no better yet" or "worse".
  • An outcome day that was not observed (a failed fetch) is looked for up to 2 days later, else the item is skipped,
    never counted as a miss.
"""
import math
from datetime import date, timedelta

import pandas as pd

import durable

HORIZON = 14
LOOKBACK = 30            # cohorts graded: the last 30 days that have an outcome
TOLERANCE = 2            # days after D+14 an outcome may be read from when D+14 itself was not fetched
MIN_UNIQUE = 30          # fewer unique products than this → the rule is "not enough evidence"
Z = 1.959964


def wilson(k, n, z=Z):
    if not n:
        return (None, None)
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    r = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return ((c - r) / d, (c + r) / d)


def _d(x):
    return x if isinstance(x, date) else date.fromisoformat(str(x)[:10])


def outcome_day(cat_days, d, horizon=HORIZON, tol=TOLERANCE):
    """First observed day for the category in [D+h, D+h+tol] → str, or None."""
    t = _d(d) + timedelta(days=horizon)
    for k in range(tol + 1):
        s = (t + timedelta(days=k)).isoformat()
        if s in cat_days:
            return s
    return None


def records(hist, today, horizon=HORIZON, lookback=LOOKBACK):
    """→ DataFrame rule, day, asin, category_slug, hit (1/0) for every graded item-day."""
    b = durable._bs(hist, today)
    cols = ["rule", "day", "asin", "category_slug", "hit"]
    if b.empty:
        return pd.DataFrame(columns=cols)
    on = set(zip(b["asin"], b["category_slug"], b["date"]))
    cat_days = {}
    for c, d in zip(b["category_slug"], b["date"]):
        cat_days.setdefault(c, set()).add(d)
    last_ok = (_d(today) - timedelta(days=horizon)).isoformat()
    days = sorted(d for d in b["date"].unique() if d <= last_ok)[-lookback:]
    out = []
    for D in days:
        dur = durable.durability(hist, D)
        ex = durable.exit_flags(hist, D)
        fall = set(ex.index[ex["exit_flag"] == "falling"]) if len(ex) and "exit_flag" in ex else set()
        today_rows = b[b["date"] == D]
        for a, c, r in zip(today_rows["asin"], today_rows["category_slug"], today_rows["rank"]):
            od = outcome_day(cat_days.get(c, set()), D, horizon)
            if od is None:
                continue
            stay = int((a, c, od) in on)
            out.append(("all", D, a, c, stay))
            if r <= 20:
                out.append(("top20", D, a, c, stay))
            if a in dur.index:
                row = dur.loc[a]
                if bool(row.get("durable")):
                    out.append(("lasting", D, a, c, stay))
                if (row.get("durable_window") or 0) >= durable.MIN_WINDOW and (row.get("presence") or 0) >= 0.5:
                    out.append(("naive", D, a, c, stay))
            if a in fall:
                out.append(("falling", D, a, c, 1 - stay))           # a slipping warning is right when it is gone
    return pd.DataFrame(out, columns=cols)


def _rule_stats(rec, rule):
    r = rec[rec["rule"] == rule]
    n, k = len(r), int(r["hit"].sum()) if len(r) else 0
    u = r["asin"].nunique() if len(r) else 0
    rate = k / n if n else None
    lo, hi = wilson(round(rate * u), u) if u and rate is not None else (None, None)
    return {"rule": rule, "item_days": n, "unique": int(u), "rate": rate, "lo": lo, "hi": hi,
            "enough": u >= MIN_UNIQUE}


def compare(a, b):
    """a vs b on hit rate, with unique-product standard errors → ('beats' | 'no better yet' | 'worse' | 'not enough', diff)."""
    if not (a["enough"] and b["enough"]) or a["rate"] is None or b["rate"] is None:
        return "not enough evidence", None
    diff = a["rate"] - b["rate"]
    se = math.sqrt(a["rate"] * (1 - a["rate"]) / a["unique"] + b["rate"] * (1 - b["rate"]) / b["unique"])
    if diff - Z * se > 0:
        return "beats", diff
    if diff + Z * se < 0:
        return "worse", diff
    return "no better yet", diff


def board(hist, today, horizon=HORIZON, lookback=LOOKBACK):
    """→ dict: rules {name: stats}, comparisons, cohort range, and the base 'gone' rate for 'falling'."""
    rec = records(hist, today, horizon, lookback)
    rules = {r: _rule_stats(rec, r) for r in ("lasting", "naive", "top20", "all", "falling")}
    allr = rules["all"]
    gone = dict(allr)
    if allr["rate"] is not None:
        gone.update(rate=1 - allr["rate"], lo=1 - allr["hi"], hi=1 - allr["lo"])
    days = sorted(rec["day"].unique()) if len(rec) else []
    return {"rules": rules, "horizon": horizon, "from": days[0] if days else "", "to": days[-1] if days else "",
            "cohorts": len(days), "today": str(today),
            "vs_naive": compare(rules["lasting"], rules["naive"]), "vs_top20": compare(rules["lasting"], rules["top20"]),
            "vs_all": compare(rules["lasting"], allr), "falling_vs_all": compare(rules["falling"], gone),
            "gone_base": gone}


def _pct(x):
    return "–" if x is None else f"{x * 100:.0f}%"


def owner_lines(sb):
    """Live Floor / digest lines."""
    r = sb["rules"]
    if not sb["cohorts"]:
        return ["🎯 Track record: not enough history yet (needs 14 days after the first fetch)."]
    l = r["lasting"]
    head = (f"🎯 <b>Track record</b> ({sb['cohorts']} days graded, {sb['from']}→{sb['to']}, {sb['horizon']}-day horizon): "
            f"'lasting' calls still on the list {_pct(l['rate'])} (95% {_pct(l['lo'])}–{_pct(l['hi'])}, {l['unique']} products)")
    verdict, diff = sb["vs_naive"]
    pts = "" if diff is None else f" ({diff * 100:+.0f} pts)"
    vs = (f"   vs 'on the list 7+ of 14 days' {_pct(r['naive']['rate'])} → {verdict}{pts}"
          f" · top-20 {_pct(r['top20']['rate'])} · all {_pct(r['all']['rate'])}")
    f = r["falling"]
    fall = (f"   'slipping' warnings: gone within {sb['horizon']} days {_pct(f['rate'])} vs {_pct(sb['gone_base']['rate'])} for all "
            f"→ {sb['falling_vs_all'][0]} ({f['unique']} products)")
    return [head, vs, fall]


def public_line(sb):
    """For /trust — only when the evidence is enough; never a claim the numbers do not hold."""
    r = sb["rules"]
    l, a = r["lasting"], r["all"]
    if not sb["cohorts"] or not l["enough"]:
        return ("📊 Our track record is still building: we grade every 'lasting' call 14 days later and will publish "
                "the result once it covers enough products.")
    verdict = {"beats": "better than", "no better yet": "not yet clearly better than", "worse": "worse than"}.get(sb["vs_naive"][0], "compared with")
    return (f"📊 <b>How often we were right</b> — products we called 'lasting' on Amazon.in bestseller lists were still on "
            f"the list 14 days later {_pct(l['rate'])} of the time ({l['unique']} products, {sb['from']} to {sb['to']}; "
            f"95% range {_pct(l['lo'])}–{_pct(l['hi'])}). All listed products: {_pct(a['rate'])}. That is {verdict} the simple "
            f"rule 'on the list most of the last two weeks' ({_pct(r['naive']['rate'])}).\n<i>Staying on the list is about "
            f"demand, not price or quality. Graded automatically from our daily data; nothing is edited after the fact.</i>")


def rows(sb):
    """SCOREBOARD tab rows."""
    out = []
    for name, s in sb["rules"].items():
        out.append({"date": sb["today"], "rule": name, "horizon": sb["horizon"], "from": sb["from"], "to": sb["to"],
                    "cohorts": sb["cohorts"],
                    "item_days": s["item_days"], "unique": s["unique"], "rate": "" if s["rate"] is None else round(s["rate"], 4),
                    "lo": "" if s["lo"] is None else round(s["lo"], 4), "hi": "" if s["hi"] is None else round(s["hi"], 4),
                    "verdict": {"lasting": sb["vs_naive"][0], "falling": sb["falling_vs_all"][0]}.get(name, "")})
    return out


def from_rows(df):
    """SCOREBOARD tab → the dict board() returns (enough for cards, the Live Floor and /trust); None if empty."""
    if df is None or getattr(df, "empty", True) or "rule" not in df:
        return None
    f = lambda v: None if str(v) in ("", "nan", "None") else float(v)
    rules = {}
    for _, r in df.iterrows():
        u = int(float(r.get("unique") or 0))
        rules[str(r["rule"])] = {"rule": r["rule"], "item_days": int(float(r.get("item_days") or 0)), "unique": u,
                                 "rate": f(r.get("rate")), "lo": f(r.get("lo")), "hi": f(r.get("hi")), "enough": u >= MIN_UNIQUE}
    for k in ("lasting", "naive", "top20", "all", "falling"):
        rules.setdefault(k, {"rule": k, "item_days": 0, "unique": 0, "rate": None, "lo": None, "hi": None, "enough": False})
    first = df.iloc[0]
    verdict = lambda name: str(df.loc[df["rule"] == name, "verdict"].iloc[0]) if (df["rule"] == name).any() and "verdict" in df else ""
    diff = lambda a, b: (rules[a]["rate"] - rules[b]["rate"]) if rules[a]["rate"] is not None and rules[b]["rate"] is not None else None
    allr = rules["all"]
    gone = dict(allr)
    if allr["rate"] is not None:
        gone.update(rate=1 - allr["rate"], lo=None if allr["hi"] is None else 1 - allr["hi"], hi=None if allr["lo"] is None else 1 - allr["lo"])
    return {"rules": rules, "horizon": int(float(first.get("horizon") or HORIZON)), "from": str(first.get("from", "")),
            "to": str(first.get("to", "")), "cohorts": int(float(first.get("cohorts") or (1 if str(first.get("from", "")) else 0))),
            "today": str(first.get("date", "")), "vs_naive": (verdict("lasting") or "not enough evidence", diff("lasting", "naive")),
            "falling_vs_all": (verdict("falling") or "not enough evidence", None), "gone_base": gone}
