"""v1.85 GROWTH SIMULATOR — "how likely is 2× · 10× · 100× · 1000× from ₹10,000 in 12 months?" as numbers, not hope.

5,000 simulated years, month by month, under the Capital Guard's rules and one person's capacity:
  STOCK     each open bet ≤ 30% of cash, ≤ 2 open, capped by what one product can sell (a new seller's share of a
            lasting listing); a cycle returns a profit or a loss drawn from OUR closed bets when there are ≥ 3,
            otherwise from stated assumptions. Realised losses ≥ 40% of the seed freeze the lane.
  SERVICES  audits (₹10,000 each, at most 4 a month) arriving at a rate taken from OUR paid audits when there are
            any, otherwise an assumed ramp; lot checks (₹2,500).
  AFFILIATE today's monthly run-rate from MONEY, growing at an assumed rate.
  COSTS     a fixed monthly cost (phone, data).

What it is for: seeing which lever moves the result (one more audit a month vs five points of margin) and how far
1000× is from anything the lanes can carry. What it is not: a forecast. Every assumption is printed with the result
and replaced by our own numbers as soon as they exist.
"""
import math
import random

ASSUME = {
    "months": 12, "sims": 5000, "seed_rs": 10000.0,
    # stock lane
    "cycle_months": 1.0, "p_win": 0.6, "win_roi": (0.15, 0.45), "loss_roi": (-0.60, -0.10),
    "per_product_cap": 15000.0, "products": {1: 1, 4: 2, 7: 3, 10: 4},      # month → products one person can run
    "bet_share": 0.30, "max_open": 2, "reserve_share": 0.20, "stop_loss": 0.40,
    # services
    "audit_fee": 10000.0, "audit_rate": {1: 0.2, 3: 0.5, 6: 1.0, 9: 1.5}, "audit_cap": 4,
    "lotcheck_fee": 2500.0, "lotcheck_rate": {1: 0.0, 3: 0.3, 6: 0.8},
    # affiliate + costs
    "affiliate_month": 5.0, "affiliate_growth": 0.10, "fixed_cost": 500.0,
}
MULTIPLES = (2, 10, 100, 1000)


def _step(table, m):
    v = None
    for k in sorted(table):
        if m >= k:
            v = table[k]
    return v if v is not None else 0


def _poisson(rng, lam):
    if lam <= 0:
        return 0
    l, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= l:
            return k
        k += 1


def calibrate(st=None, audits=None, money=None, assume=None):
    """Replace assumptions with our own numbers where they exist → (params, notes)."""
    a = dict(ASSUME if assume is None else assume)
    notes = []
    if st is not None:
        rois = [b["roi"] for b in st.get("closed", []) if b.get("roi") is not None]
        if len(rois) >= 3:
            a["stock_rois"] = rois
            notes.append(f"stock returns from our {len(rois)} closed bets (median {sorted(rois)[len(rois) // 2] * 100:+.0f}%)")
        else:
            notes.append(f"stock returns ASSUMED: {a['p_win'] * 100:.0f}% of bets win {a['win_roi'][0] * 100:.0f}–"
                         f"{a['win_roi'][1] * 100:.0f}%, the rest lose {-a['loss_roi'][1] * 100:.0f}–{-a['loss_roi'][0] * 100:.0f}% "
                         f"({len(rois)} closed bets so far, need 3)")
        if st.get("seed"):
            a["seed_rs"] = st["seed"]
    no_audit_note = "audits ASSUMED: 0.2 a month now, rising to 1.5 by month 9 (none paid yet)"
    if audits is None or not len(audits) or "paid_inr" not in audits:
        notes.append(no_audit_note)
    if audits is not None and len(audits) and "paid_inr" in audits:
        import pandas as pd
        paid = audits[pd.to_numeric(audits["paid_inr"], errors="coerce").fillna(0) > 0]
        if len(paid):
            months = max(1, paid["created"].astype(str).str[:7].nunique())
            rate = len(paid) / months
            a["audit_rate"] = {1: rate}
            notes.append(f"audits: our rate {rate:.1f} a month ({len(paid)} paid)")
        else:
            notes.append(no_audit_note)
    if money is not None and len(money) and "earnings" in money:
        import pandas as pd
        e = pd.to_numeric(money["earnings"], errors="coerce").fillna(0)
        if e.sum() > 0:
            a["affiliate_month"] = float(e.tail(4).sum())
            notes.append(f"affiliate: ₹{a['affiliate_month']:,.0f} a month now (from MONEY)")
    notes.append(f"fixed costs ASSUMED ₹{a['fixed_cost']:,.0f} a month; one person runs {a['products'][1]}→{max(a['products'].values())} products")
    return a, notes


def run(a=None, rng_seed=42):
    """→ list of final outcomes per simulated year: {'cash', 'stock', 'services', 'affiliate', 'frozen'}."""
    a = dict(ASSUME if a is None else a)
    rng = random.Random(rng_seed)
    seed = a["seed_rs"]
    out = []
    for _ in range(a["sims"]):
        cash, loss, frozen = seed, 0.0, False
        contrib = {"stock": 0.0, "services": 0.0, "affiliate": 0.0}
        aff = a["affiliate_month"]
        for m in range(1, a["months"] + 1):
            # services first: they need time, not capital
            n_aud = min(_poisson(rng, _step(a["audit_rate"], m)), a["audit_cap"])
            n_lc = _poisson(rng, _step(a["lotcheck_rate"], m))
            s = n_aud * a["audit_fee"] + n_lc * a["lotcheck_fee"]
            cash += s
            contrib["services"] += s
            cash += aff
            contrib["affiliate"] += aff
            aff *= 1 + a["affiliate_growth"]
            cash -= a["fixed_cost"]
            # stock: bets sized by the rules, capped by what the products can sell
            if not frozen:
                prods = min(_step(a["products"], m), a["max_open"])
                for _p in range(prods):
                    reserve = a["reserve_share"] * seed
                    bet = min(a["bet_share"] * cash, cash - reserve, a["per_product_cap"])
                    if bet <= 0:
                        break
                    if "stock_rois" in a:
                        roi = rng.choice(a["stock_rois"])
                    elif rng.random() < a["p_win"]:
                        roi = rng.uniform(*a["win_roi"])
                    else:
                        roi = rng.uniform(*a["loss_roi"])
                    gain = bet * roi / a["cycle_months"]
                    cash += gain
                    contrib["stock"] += gain
                    if contrib["stock"] <= -a["stop_loss"] * seed:     # NET realised loss, as the Capital Guard
                        frozen = True
                        break
        out.append({"cash": cash, **contrib, "frozen": frozen})
    return out


def summary(results, seed):
    xs = sorted(r["cash"] for r in results)
    n = len(xs)
    q = lambda p: xs[min(n - 1, int(p * n))]
    med = lambda k: sorted(r[k] for r in results)[n // 2]
    return {"p10": q(0.10), "p50": q(0.50), "p90": q(0.90), "max": xs[-1],
            "p_multiple": {m: sum(1 for x in xs if x >= m * seed) / n for m in MULTIPLES},
            "p_loss": sum(1 for x in xs if x < seed) / n, "p_frozen": sum(1 for r in results if r["frozen"]) / n,
            "lanes": {k: med(k) for k in ("services", "stock", "affiliate")}, "seed": seed}


def sensitivity(a):
    """The same 5,000 years with one lever moved at a time → median outcome change."""
    base = summary(run(a), a["seed_rs"])["p50"]
    levers = {
        "+1 audit a month": dict(a, audit_rate={k: v + 1 for k, v in a["audit_rate"].items()}),
        "+10 pts on stock wins": dict(a, p_win=min(0.95, a["p_win"] + 0.10)),
        "2× capital (₹ seed)": dict(a, seed_rs=a["seed_rs"] * 2),
        "2 more products to run": dict(a, products={k: v + 2 for k, v in a["products"].items()}, max_open=a["max_open"] + 2),
    }
    return base, {name: summary(run(dict(x, sims=min(a["sims"], 2000))), x["seed_rs"])["p50"] - base for name, x in levers.items()}


def needed_for(multiple, seed, months=12, a=None):
    """What 'multiple ×' needs per month, in the lanes' own units."""
    a = a or ASSUME
    per_month = (multiple - 1) * seed / months
    return {"per_month": per_month, "audits": per_month / a["audit_fee"],
            "stock_capital": per_month / 0.25}        # capital turning once a month at 25%


def no_services(a):
    return dict(a, audit_rate={1: 0.0}, lotcheck_rate={1: 0.0})


def text(a, notes, esc=lambda s: s):
    s = summary(run(a), a["seed_rs"])
    z = summary(run(no_services(a)), a["seed_rs"])
    base, sens = sensitivity(a)
    need = needed_for(1000, a["seed_rs"], a["months"], a)
    pm = s["p_multiple"]
    L = [f"📈 <b>12-month simulator</b> — ₹{a['seed_rs']:,.0f} start, {a['sims']:,} simulated years under the capital rules",
         f"   Cash after 12 months: P10 ₹{s['p10']:,.0f} · median ₹{s['p50']:,.0f} · P90 ₹{s['p90']:,.0f}",
         f"   Chance of ≥2× {pm[2] * 100:.0f}% · ≥10× {pm[10] * 100:.1f}% · ≥100× {pm[100] * 100:.1f}% · ≥1000× {pm[1000] * 100:.1f}% · "
         f"ending below ₹{a['seed_rs']:,.0f} {s['p_loss'] * 100:.0f}% · stock frozen {s['p_frozen'] * 100:.0f}%",
         f"   Median by lane: services ₹{s['lanes']['services']:,.0f} · stock ₹{s['lanes']['stock']:,.0f} · affiliate ₹{s['lanes']['affiliate']:,.0f}",
         "   What moves the median: " + " · ".join(f"{k} {'+' if v >= 0 else '−'}₹{abs(v):,.0f}" for k, v in
                                                   sorted(sens.items(), key=lambda kv: -kv[1])),
         f"   1000× in 12 months needs ~₹{need['per_month']:,.0f} profit every month: ~{need['audits']:.0f} audits a month, or "
         f"~₹{need['stock_capital']:,.0f} of stock turning at 25% monthly — beyond one person and ₹{a['seed_rs']:,.0f}."]
    zp = z["p_multiple"]
    L.insert(4, f"   ⚠️ If no audit or lot check ever sells: median ₹{z['p50']:,.0f} (P10 ₹{z['p10']:,.0f} · P90 ₹{z['p90']:,.0f}) · "
                f"≥2× {zp[2] * 100:.0f}% · below ₹{a['seed_rs']:,.0f} {z['p_loss'] * 100:.0f}% — the result above rests on services selling")
    L.append("   <i>" + esc("; ".join(notes)) + ". A model, not a forecast.</i>")
    return "\n".join(L), {**s, "no_services": z}
