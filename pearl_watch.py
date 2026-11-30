"""v1.83 PEARL WATCH — new public auction / disposal notices, read for the goods you care about.

Sources are pages YOU choose (PEARL_SOURCES: a customs house's auction-notice page, a PSU's disposal page …): public
pages only, never a login or a captcha. Each run: new PDF links whose text or address says auction / tender /
disposal → the PDF's text → lines mentioning your words (open client radars' families + PEARL_WORDS) → you get the
notice, the hits and the conditions that decide it (EMD, inspection days, who may bid).

Reverse logic: most notices are vehicles for registered scrappers, scrap for licensed recyclers, or land — the watcher
says so and moves on rather than calling them pearls. A notice is a lead; the Lot Valuer decides (forward the PDF to
the bot with '/lot new …' as the caption).
"""
import io
import re
from urllib.parse import urljoin

DEFAULT_WORDS = ["mobile", "laptop", "tablet", "television", "led tv", "speaker", "headphone", "earphone", "smart watch",
                 "garment", "apparel", "t-shirt", "shoes", "footwear", "bag", "toy", "cosmetic", "perfume", "watch",
                 "kitchen", "utensil", "furniture", "electronics", "power bank", "charger", "packaging"]
NOTICE = re.compile(r"auction|tender|disposal|e-?auction|sale\s+notice", re.I)
SKIP_RULES = [(re.compile(r"vehicle\s+scrapp|registered\s+scrapper", re.I), "vehicles — registered scrappers only"),
              (re.compile(r"\b(recycler|re-?processor)s?\b.*\b(only|registered)\b", re.I), "scrap — licensed recyclers only"),
              (re.compile(r"\bre-?export\b", re.I), "re-export condition — cannot be sold in India")]
CONDITIONS = [(re.compile(r"\bEMD\b[^\n]{0,60}?(?:rs\.?|₹|inr)?\s*([\d,]{3,})", re.I), "EMD"),
              (re.compile(r"inspection[^\n]{0,40}?(\d{1,2}[./-]\d{1,2}[./-]\d{2,4})", re.I), "inspection"),
              (re.compile(r"(?:auction|e-auction)\s+(?:on|date)[^\n]{0,20}?(\d{1,2}[./-]\d{1,2}[./-]\d{2,4})", re.I), "auction date"),
              (re.compile(r"\b(4th|fourth)\s+(?:and final\s+)?auction|without\s+reserve|irrespective of (?:the )?reserve", re.I),
               "may sell below reserve")]
MAX_PDFS, MAX_BYTES = 6, 8 * 1024 * 1024


def links(html, base):
    """Notice PDFs on a listing page → [(url, link text)]."""
    out, seen = [], set()
    for m in re.finditer(r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', html or "", re.I | re.S):
        href, txt = m.group(1), re.sub(r"<[^>]+>|\s+", " ", m.group(2)).strip()
        url = urljoin(base, href)
        if not url.lower().split("?")[0].endswith(".pdf"):
            continue
        if not (NOTICE.search(txt) or NOTICE.search(href)):
            continue
        if url not in seen:
            seen.add(url)
            out.append((url, txt[:120]))
    return out


def pdf_text(data):
    try:
        import pdfplumber
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            return "\n".join((p.extract_text() or "") for p in pdf.pages[:30])
    except Exception:
        return ""


def read_notice(text, words):
    """→ {'hits': [lines], 'skip': reason or '', 'conditions': {name: value}, 'scanned': bool}."""
    if not text.strip():
        return {"hits": [], "skip": "", "conditions": {}, "scanned": True}
    ws = [w.lower() for w in words if w]
    hits = []
    for line in text.splitlines():
        l = line.strip()
        if len(l) > 6 and any(re.search(r"\b" + re.escape(w) + r"s?\b", l.lower()) for w in ws):
            hits.append(re.sub(r"\s+", " ", l)[:140])
    skip = next((why for rx, why in SKIP_RULES if rx.search(text)), "")
    cond = {}
    for rx, name in CONDITIONS:
        m = rx.search(text)
        if m:
            cond[name] = (m.group(1) if m.groups() and m.group(1) else m.group(0))[:40]
    return {"hits": hits[:12], "skip": skip, "conditions": cond, "scanned": False}


def sweep(sources, seen, words, get, today):
    """sources: listing-page URLs · seen: set of notice URLs already read · get(url) → (status, bytes|str).
    → (new notices [{url, title, source, hits, skip, conditions, scanned}], problems)."""
    found, problems = [], []
    budget = MAX_PDFS
    for src in [s.strip() for s in sources if s.strip()]:
        try:
            st, body = get(src)
        except Exception as exc:
            problems.append(f"{src}: {exc}")
            continue
        if st != 200:
            problems.append(f"{src}: HTTP {st}")
            continue
        html = body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body)
        for url, title in links(html, src):
            if url in seen or budget <= 0:
                continue
            budget -= 1
            try:
                st, data = get(url)
            except Exception as exc:
                problems.append(f"{url}: {exc}")
                continue
            if st != 200 or not data or len(data) > MAX_BYTES:
                problems.append(f"{url}: {'HTTP ' + str(st) if st != 200 else 'too large or empty'}")
                continue
            r = read_notice(pdf_text(data if isinstance(data, (bytes, bytearray)) else data.encode()), words)
            found.append({"url": url, "title": title, "source": src, "date": today, **r})
    return found, problems


def message(found, problems=(), esc=lambda s: s):
    if not found and not problems:
        return "🔎 Pearl watch: no new notices on your sources this week."
    L = ["🔎 <b>Pearl watch</b> — new public notices"]
    good = [f for f in found if f["hits"] and not f["skip"]]
    for f in sorted(found, key=lambda f: (bool(f["skip"]), -len(f["hits"]))):
        tag = ("⏭ " + f["skip"]) if f["skip"] else ("📄 scanned PDF — read it yourself" if f["scanned"] else
               f"✨ {len(f['hits'])} lines match your words" if f["hits"] else "no lines match your words")
        L.append(f"• <a href=\"{esc(f['url'])}\">{esc(f['title'] or 'notice')}</a> — {tag}")
        if f["hits"] and not f["skip"]:
            L += [f"   › {esc(h)}" for h in f["hits"][:4]]
        if f["conditions"] and not f["skip"]:
            L.append("   " + " · ".join(f"{k}: {esc(v)}" for k, v in f["conditions"].items()))
    if good:
        L.append("<i>A notice is a lead, not a deal: forward the PDF to the bot with '/lot new <name> | source=customs' "
                 "as the caption to get a walk-away price.</i>")
    for p in list(problems)[:3]:
        L.append(f"⚠️ {esc(p)}")
    return "\n".join(L)
