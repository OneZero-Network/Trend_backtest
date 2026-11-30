#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════════════════════════════╗
║  BAZAAR RADAR — India E-commerce Trend Fetcher v1.0                ║
║  Same architecture as Fortress Sniper: GitHub Actions → Sheets →   ║
║  Telegram. Runs headless, all config via env / GitHub Secrets.      ║
║                                                                      ║
║  Secrets (all optional — without Google ones it writes CSVs to     ║
║  ./output so you can test locally):                                ║
║    GOOGLE_CREDS_JSON   — full contents of credentials.json         ║
║    GOOGLE_SHEET_ID     — your spreadsheet ID                       ║
║    TELEGRAM_BOT_TOKEN  — from @BotFather                           ║
║    TELEGRAM_CHAT_ID    — your chat/group ID                        ║
║    BR_CATEGORIES       — comma list overriding DEFAULT_CATEGORIES  ║
║    BR_SEED_KEYWORDS    — comma list for Google Trends rising query ║
║                                                                      ║
║  SOURCES                                                            ║
║    1. Amazon.in Best Sellers     (what sells NOW, hourly-updated)  ║
║    2. Amazon.in Movers & Shakers (biggest 24h rank jumps — leading)║
║    3. Amazon.in New Releases     (new launches gaining traction)   ║
║    4. Google Trends India        (demand BEFORE it hits carts)     ║
║                                                                      ║
║  WHY HISTORY MATTERS                                                ║
║    A single bestseller snapshot is NOT a trend — it's a ranking.   ║
║    Every run appends to the HISTORY tab; trend signals come from   ║
║    rank velocity, persistence and review-count growth over days.   ║
║    Expect weak signals for the first ~7 days of running.           ║
║                                                                      ║
║  OUTPUT TABS                                                        ║
║    AMZ_BESTSELLERS · AMZ_MOVERS · AMZ_NEW_RELEASES · GTRENDS       ║
║    HISTORY (rolling 60d) · TREND_SIGNALS (ranked) · RUN_LOG        ║
╚══════════════════════════════════════════════════════════════════════╝
"""

import os, re, sys, json, math, time, random, traceback, html as _html
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from discount_rule import discount_status            # shared with backtest — one rule
import calculator, compliance, youtube_check, sourcing, picks, brief, discovery, automation, season, toolwatch
import capture, resell_gate, durable
import tags as aff_tags, xpost, radar_index
import content as content_agent, growth as growth_agent
import fees, vendor, dropship, operator_agent   # v1.70: three users + the Operator agent
import audit, quotes, savings                    # v1.80: sourcing & margin audits, savings & cards funnel
import custom_radar                              # v1.82: a client's own Radar on our data
import lots as lot_valuer, season_buy, pearl_watch  # v1.83: Lot Valuer, stock-now calendar, pearl watch
import scoreboard, ledger, decision                # v1.84: graded signals, claims ledger, Decision Cards
import capital, simulate                           # v1.85: Capital Guard, growth simulator
from datetime import datetime, timedelta, timezone
from xml.etree import ElementTree as ET

try:
    import requests
    import pandas as pd
    from bs4 import BeautifulSoup
except ImportError as e:
    print(f"[FATAL] Missing dependency: {e}", flush=True)
    print("Run: pip install requests pandas beautifulsoup4 gspread google-auth", flush=True)
    sys.exit(1)

# curl_cffi = real-browser TLS fingerprint. Amazon blocks plain `requests`
# far more aggressively than NSE does; this is close to mandatory.
try:
    from curl_cffi import requests as cffi_requests
    HAS_CURL_CFFI = True
except ImportError:
    cffi_requests = None
    HAS_CURL_CFFI = False

VERSION = "1.85"        # the ONE place the version lives (digest header, log banner, Tool Watch digest)
IST = timezone(timedelta(hours=5, minutes=30))
NOW_IST = datetime.now(IST)
TODAY = NOW_IST.strftime("%Y-%m-%d")

# ══════════════════════════════════════════════════════════════════════
# CONFIG
# ══════════════════════════════════════════════════════════════════════

GOOGLE_CREDS_JSON  = os.environ.get("GOOGLE_CREDS_JSON", "")
GOOGLE_SHEET_ID    = os.environ.get("GOOGLE_SHEET_ID", "")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
# Public posts go through a separate bot (e.g. @OneZeroDeals_bot) when set; falls back to the admin bot.
AFFILIATE_BOT_TOKEN = os.environ.get("AFFILIATE_BOT_TOKEN") or ""
TELEGRAM_CHAT_ID   = os.environ.get("TELEGRAM_CHAT_ID", "")
GH_REPO            = os.environ.get("GITHUB_REPOSITORY", "")
GH_RUN_ID          = os.environ.get("GITHUB_RUN_ID", "")
LOCAL_OUT_DIR      = os.environ.get("BR_OUTPUT_DIR", "output")

# Amazon.in browse slugs  →  friendly name
DEFAULT_CATEGORIES = {
    "electronics":      "Electronics",
    "computers":        "Computers & Accessories",
    "kitchen":          "Home & Kitchen",
    "beauty":           "Beauty",
    "hpc":              "Health & Personal Care",
    "apparel":          "Clothing & Accessories",
    "shoes":            "Shoes & Handbags",
    "sports":           "Sports, Fitness & Outdoors",
    "toys":             "Toys & Games",
    "baby":             "Baby",
    "grocery":          "Grocery & Gourmet",
    "home-improvement": "Home Improvement",
    "garden":           "Garden & Outdoors",
    "pet-supplies":     "Pet Supplies",
    "automotive":       "Car & Motorbike",
    "watches":          "Watches",
    "jewelry":          "Jewellery",
    "luggage":          "Bags & Luggage",
    "books":            "Books",
}
_cat_env = (os.environ.get("BR_CATEGORIES") or "").strip()
# Amazon category slugs look like "home-improvement" — no spaces. A value with spaces ("solar light")
# is a search keyword pasted into the wrong variable: it can only fail (and costs ~3 min of captchas each).
BAD_CATEGORIES = [c.strip() for c in _cat_env.split(",") if c.strip() and not re.fullmatch(r"[a-z0-9-]+", c.strip())]
CATEGORIES = ({c.strip(): DEFAULT_CATEGORIES.get(c.strip(), c.strip())
               for c in _cat_env.split(",") if c.strip() and c.strip() not in BAD_CATEGORIES}
              if _cat_env else DEFAULT_CATEGORIES) or DEFAULT_CATEGORIES

PUBLIC_CATS = set(CATEGORIES)     # v1.82: what the channel, the bot and your calculator may show; custom-radar
                                  # categories added at run time live in RADAR_SIGNALS only

LISTS = {
    "bestsellers":       "https://www.amazon.in/gp/bestsellers/{slug}/",
    "movers":            "https://www.amazon.in/gp/movers-and-shakers/{slug}/",
    "new_releases":      "https://www.amazon.in/gp/new-releases/{slug}/",
}

_DEFAULT_SEEDS = ("smartwatch,air fryer,sunscreen,protein powder,earbuds,saree,kurti,sneakers,"
                  "skincare,robot vacuum")
# `or` (not a get() default): an EMPTY repo variable must also fall back to the defaults
SEED_KEYWORDS = [k.strip() for k in (os.environ.get("BR_SEED_KEYWORDS") or _DEFAULT_SEEDS).split(",") if k.strip()]

BR_DETAIL_TOP_N = int(os.environ.get("BR_DETAIL_TOP_N") or "6")    # product pages per run (Amazon captchas most; keep low)
PRODUCT_EXTRA_GAP_SEC = 4.0     # added on top of the normal throttle for /dp/ pages
DETAIL_BLOCK_STREAK = 3         # consecutive captcha'd product pages → stop product pages for this run
DETAIL_STATS = {}
BR_CALC_TOP_N   = int(os.environ.get("BR_CALC_TOP_N") or "25")     # actionable signals pushed to CALCULATOR
# Day-1 scores are ties (no history) → don't ADD rows until enough history exists (rows already there still refresh)
BR_CALC_MIN_DAYS = int(os.environ.get("BR_CALC_MIN_DAYS") or "7")
BR_CALC_EXCLUDE = {c.strip() for c in (os.environ.get("BR_CALC_EXCLUDE") or "books").split(",") if c.strip()}
YOUTUBE_API_KEY = os.environ.get("YOUTUBE_API_KEY", "")
BR_YT_TOP_N     = int(os.environ.get("BR_YT_TOP_N", "15"))       # ≈101 quota units each; free quota 10,000/day
# State trends run in their own weekly workflow (BR_MODE=states), not in the daily run:
# ~20 rate-limited Google calls would slow the daily run and risk blocking rising-queries.
BR_MODE         = os.environ.get("BR_MODE") or "daily"          # daily | states | sourcing | affiliate | brief | estimate | drip | discover | automation | toolwatch | growth | operator | vendor
BR_SOURCING_TOP_N   = int(os.environ.get("BR_SOURCING_TOP_N") or "20")     # products searched per run
AFFILIATE_TAG     = os.environ.get("AFFILIATE_TAG") or ""         # your Amazon Associates tag, e.g. name-21
AFFILIATE_GROUPS = os.environ.get("AFFILIATE_GROUPS") or ""
# v1.27 drip posting: one pool per data day, posted in small batches through the day
AFFILIATE_SHEET_ID = os.environ.get("AFFILIATE_SHEET_ID") or ""     # separate Google Sheet for affiliate tabs
BR_POOL_SIZE       = int(os.environ.get("BR_POOL_SIZE") or 12)
BR_DURABLE_SHARE   = min(1.0, max(0.0, float(os.environ.get("BR_DURABLE_SHARE") or 0.67)))   # v1.51: share of public picks from the durable arm (0 = momentum only)
BR_CALC_DURABLE_N  = int(os.environ.get("BR_CALC_DURABLE_N") or 10)
# v1.60 growth machine (see README "v1.60" and the strategic plan) — everything that costs money is off by default
AFF_WA_HOURS       = [int(h) for h in (os.environ.get("AFF_WA_HOURS") or "").split(",") if h.strip()]   # EXTRA WhatsApp-ready batches (the daily one is always sent)
WA_CHANNEL_URL     = (os.environ.get("WA_CHANNEL_URL") or "").strip()
BR_ROUNDUP_HOUR    = int(os.environ.get("BR_ROUNDUP_HOUR") or 11)        # Sunday "lasting bestsellers" post
BR_POLL_HOUR       = int(os.environ.get("BR_POLL_HOUR") or 19)           # Wednesday poll (0 = off)
BR_GOAL_INR        = float(os.environ.get("BR_GOAL_INR") or 50000)
WORKER_STATS_URL   = (os.environ.get("WORKER_STATS_URL") or "").strip()  # https://<worker>.workers.dev/stats
WORKER_KEY         = (os.environ.get("WORKER_KEY") or "").strip()
WORKER_URL         = ((os.environ.get("WORKER_URL") or "").strip() or re.sub(r"/stats/?$", "", WORKER_STATS_URL)).rstrip("/")   # v1.70
VENDOR_LEADS_PER_WEEK = int(os.environ.get("VENDOR_LEADS_PER_WEEK") or 5)
VENDOR_REPLY_TO    = (os.environ.get("VENDOR_REPLY_TO") or os.environ.get("SMTP_FROM") or "").strip()                           # v1.51: of BR_CALC_TOP_N calculator slots, durable first
BR_STOCK_PREVIEW   = (os.environ.get("BR_STOCK_PREVIEW") or "1") != "0"   # admin-only early stock-gate look
BR_POOL_PER_GROUP  = int(os.environ.get("BR_POOL_PER_GROUP") or 6)
DRIP_SLOTS_IST     = [int(h) for h in (os.environ.get("BR_DRIP_HOURS") or "9,11,13,15,17,19,21").split(",") if h.strip()]
NO_REPEAT_DAYS     = int(os.environ.get("BR_NO_REPEAT_DAYS") or 7)
DRIP_MIN_GAP_MIN   = int(os.environ.get("BR_DRIP_MIN_GAP_MIN") or 75)   # backup/duplicate runs inside this gap do nothing   # per-category public groups (overrides AFFILIATE_CHAT_ID)
BR_AFF_TOP_N_GROUP = int(os.environ.get("BR_AFF_TOP_N_GROUP") or 4)
AFFILIATE_CHAT_ID = os.environ.get("AFFILIATE_CHAT_ID") or ""     # PUBLIC channel; drafts go to your private chat if unset
BR_AFF_TOP_N      = int(os.environ.get("BR_AFF_TOP_N") or "8")
BR_AFF_MIN_DAYS   = int(os.environ.get("BR_AFF_MIN_DAYS") or "7")
AFFILIATE_POST_GAP_SEC = 3.0
# Optional X auto-posting (paid, pay-per-use). Leave unset → you get one-tap "Post on X" buttons instead.
X_CREDS = {k: os.environ.get(v) or "" for k, v in (("api_key", "X_API_KEY"), ("api_secret", "X_API_SECRET"),
           ("access_token", "X_ACCESS_TOKEN"), ("access_secret", "X_ACCESS_SECRET"))}
X_MAX_POSTS_PER_RUN = int(os.environ.get("X_MAX_POSTS_PER_RUN") or "8")    # your spend cap per week
BR_SOURCING_RECHECK = int(os.environ.get("BR_SOURCING_RECHECK_DAYS") or "7")
BR_STATE_TRENDS = os.environ.get("BR_STATE_TRENDS", "0") == "1" or BR_MODE == "states"
# Discount penalty — MUST match backtest/config.py (DISCOUNT_*); test_fetcher.py enforces it.
PRICE_DROP_PCT         = 15     # price at today vs max of prior LOOKBACK days, while climbing
DISCOUNT_LOOKBACK_DAYS = 7
DISCOUNT_PENALTY       = 0.5    # momentum & mover multiplied by this when triggered
DISCOUNT_SUSTAIN_HOURS = 48     # needs today + 2 previous daily snapshots below threshold
DISCOUNT_FRESH_HOURS   = 36     # daily snapshots (backtest uses 72h for Keepa's sparser sampling)

HISTORY_DAYS = 60
MIN_GAP_SEC  = 4.0          # polite + less likely to trip Amazon's bot wall
SHEET_HISTORY = "HISTORY"

_SCOPES = ["https://www.googleapis.com/auth/spreadsheets",
           "https://www.googleapis.com/auth/drive"]

RUN_LOG = []   # (ts, level, msg) — pushed to RUN_LOG tab

# ══════════════════════════════════════════════════════════════════════
# LOGGING / TELEGRAM  (same conventions as fortress_fetcher)
# ══════════════════════════════════════════════════════════════════════

def log(msg, level="INFO"):
    ts = datetime.now(IST).strftime("%H:%M:%S")
    print(f"[{ts}] [{level:4}] {msg}", flush=True)
    RUN_LOG.append((ts, level, str(msg)[:500]))

def log_tb(label, exc):
    log(f"{label}: {type(exc).__name__}: {exc}", "ERR")
    for line in traceback.format_exc().rstrip().splitlines():
        print(f"         {line}", flush=True)

def _actions_url():
    return f"https://github.com/{GH_REPO}/actions/runs/{GH_RUN_ID}" if GH_REPO and GH_RUN_ID else ""

def _esc(s):
    return _html.escape(str(s), quote=False)

def parse_affiliate_groups(spec, categories, admin_chat=""):
    """AFFILIATE_GROUPS = "Name|chat_id|slug,slug; Name2|chat_id|slug" → list of dicts.
    Unknown slugs are dropped (reported), a slug may sit in only one group, and a group
    whose chat is the admin chat is refused (admin data must never reach a public group)."""
    groups, problems, seen = [], [], {}
    for part in (spec or "").split(";"):
        if not part.strip():
            continue
        bits = [b.strip() for b in part.split("|")]
        if len(bits) != 3 or not all(bits):
            problems.append(f"bad group entry '{part.strip()}' (need Name|chat_id|slugs)"); continue
        name, chat, slugs = bits
        if admin_chat and chat == str(admin_chat).strip():
            problems.append(f"group '{name}' uses the ADMIN chat id — skipped"); continue
        cats = []
        for c in (x.strip() for x in slugs.split(",") if x.strip()):
            if c not in categories:
                problems.append(f"group '{name}': '{c}' is not a fetched category — ignored")
            elif c in seen:
                problems.append(f"'{c}' is in both '{seen[c]}' and '{name}' — kept in '{seen[c]}'")
            else:
                seen[c] = name; cats.append(c)
        if cats:
            groups.append({"name": name, "chat": chat, "cats": cats})
    unrouted = [c for c in categories if c not in seen]
    return groups, problems, unrouted


_tg_last = [0.0]
TG_GAP_SEC = 1.2          # Telegram: ~1 msg/s per chat, ~20/min per group — pace instead of getting 429


def _tg_post(url, **kw):
    """POST to Telegram, pacing sends and honouring 429 'retry after N' (up to 3 tries) so messages aren't lost."""
    r = None
    for attempt in range(4):
        wait = _tg_last[0] + TG_GAP_SEC - time.time()
        if wait > 0:
            time.sleep(wait)
        r = requests.post(url, **kw)
        _tg_last[0] = time.time()
        if r.status_code != 429 or attempt == 3:
            return r
        try:
            ra = int(r.json().get("parameters", {}).get("retry_after", 5))
        except Exception:
            ra = 5
        log(f"Telegram rate limit — waiting {min(ra, 60) + 1}s and retrying", "WARN")
        time.sleep(min(ra, 60) + 1)
    return r


def split_message(text, limit=3900):
    """Split at line breaks (never inside a tag or link); a single over-long line is cut on its own."""
    chunks, cur = [], ""
    for line in str(text).split("\n"):
        while len(line) > limit:                     # pathological single line: cut it alone, tags stripped
            chunks.append(re.sub(r"<[^>]+>", "", line[:limit])); line = line[limit:]
        if len(cur) + len(line) + 1 > limit and cur:
            chunks.append(cur); cur = ""
        cur = f"{cur}\n{line}" if cur else line
    if cur:
        chunks.append(cur)
    return chunks or [""]


HELD_POSTS = []     # v1.81: public posts the outgoing-post check stopped this run → (chat, problems)


def _public_chat(chat):
    """True for the public channel / groups; never for your own chat (digests carry prices and links on purpose)."""
    c = str(chat or "").strip()
    if not c or c == str(os.environ.get("TELEGRAM_CHAT_ID", "")).strip():
        return False
    pub = {str(AFFILIATE_CHAT_ID).strip()} | {str(b.split("|")[1]).strip() for b in str(AFFILIATE_GROUPS or "").split(";")
                                              if b.count("|") == 2}
    return c in pub


def _hold_post(text, problems):
    """Tell the owner which public post was held and why (straight to the owner chat — the globals may be swapped)."""
    HELD_POSTS.append((str(TELEGRAM_CHAT_ID), problems))
    log("Public post held: " + "; ".join(problems), "WARN")
    own_chat, own_tok = os.environ.get("TELEGRAM_CHAT_ID", ""), os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not (own_chat and own_tok):
        return
    body = ("🛑 <b>Held a channel post</b> — nothing was published:\n" + "\n".join(f"• {_esc(p)}" for p in problems)
            + "\n\n<pre>" + _esc(re.sub(r"<[^>]+>", "", str(text))[:700]) + "</pre>")
    try:
        _tg_post(f"https://api.telegram.org/bot{own_tok}/sendMessage",
                 data={"chat_id": own_chat, "text": body, "parse_mode": "HTML", "disable_web_page_preview": "true"}, timeout=20)
    except Exception as exc:
        log_tb("held-post notice", exc)


def send_telegram(text):
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        log("Telegram not configured — skipping alert", "DBG")
        return
    if _public_chat(TELEGRAM_CHAT_ID):                     # v1.81: last gate before a public chat
        problems = compliance.post_check(text)
        if problems:
            _hold_post(text, problems)
            return False
    for chunk in split_message(text):
        try:
            r = _tg_post(
                f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
                data={"chat_id": TELEGRAM_CHAT_ID, "text": chunk,
                      "parse_mode": "HTML", "disable_web_page_preview": "true"},
                timeout=20)
            if r.status_code == 400 and "parse entities" in r.text:
                # never lose the digest to one bad character: resend as plain text
                plain = re.sub(r"<[^>]+>", "", chunk).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
                r = _tg_post(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
                                  data={"chat_id": TELEGRAM_CHAT_ID, "text": plain,
                                        "disable_web_page_preview": "true"}, timeout=20)
                log("Telegram: HTML rejected, sent as plain text", "WARN")
            if r.status_code != 200:
                log(f"Telegram HTTP {r.status_code}: {r.text[:300]}", "WARN")
        except Exception as exc:
            log_tb("Telegram send failed", exc)

# ══════════════════════════════════════════════════════════════════════
# HTTP — browser-fingerprinted session with throttle + block detection
# ══════════════════════════════════════════════════════════════════════

_PROFILES = ["chrome124", "chrome120", "chrome116", "safari17_0", "edge101"]
_UAS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
]
_last_req = [0.0]

def _throttle():
    gap = MIN_GAP_SEC + random.uniform(0, 2.0)
    wait = _last_req[0] + gap - time.time()
    if wait > 0:
        time.sleep(wait)
    _last_req[0] = time.time()

def new_session():
    if HAS_CURL_CFFI:
        prof = random.choice(_PROFILES)
        try:
            s = cffi_requests.Session(impersonate=prof)
            s.headers.update({"Accept-Language": "en-IN,en;q=0.9"})
            log(f"Session: curl_cffi impersonate={prof}", "DBG")
            return s
        except Exception as exc:
            log(f"curl_cffi profile {prof} failed ({exc}) — falling back", "WARN")
    s = requests.Session()
    s.headers.update({
        "User-Agent": random.choice(_UAS),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-IN,en;q=0.9",
    })
    log("Session: plain requests (expect more Amazon blocks — install curl_cffi)", "WARN")
    return s

_BLOCK_MARKERS = ("Enter the characters you see below", "api-services-support@amazon.com",
                  "To discuss automated access to Amazon data", "/errors/validateCaptcha")

def fetch_html(sess_box, url, retries=3):
    """sess_box is a 1-item list so we can swap the session after a block."""
    for attempt in range(1, retries + 1):
        _throttle()
        try:
            r = sess_box[0].get(url, timeout=30)
            body = r.text or ""
            if r.status_code == 200 and not any(m in body for m in _BLOCK_MARKERS):
                return body
            reason = "captcha/bot-wall" if any(m in body for m in _BLOCK_MARKERS) else f"HTTP {r.status_code}"
            log(f"  attempt {attempt}/{retries} {url} → {reason}", "WARN")
        except Exception as exc:
            log(f"  attempt {attempt}/{retries} {url} → {type(exc).__name__}: {exc}", "WARN")
        time.sleep(5 * attempt + random.uniform(0, 3))
        sess_box[0] = new_session()          # rotate fingerprint
    return None

# ══════════════════════════════════════════════════════════════════════
# AMAZON.IN PARSER
#   Amazon reshuffles CSS class names often, so we key on stable-ish
#   anchors: #gridItemRoot, data-asin, /dp/<ASIN>, ".zg-bdg-text", "₹".
# ══════════════════════════════════════════════════════════════════════

_RX_ASIN    = re.compile(r"/dp/([A-Z0-9]{10})")
_RX_PRICE   = re.compile(r"₹\s?([\d,]+(?:\.\d+)?)")
_RX_RATING  = re.compile(r"([0-5](?:\.\d)?) out of 5 stars")
_RX_INT     = re.compile(r"[\d,]+")
_RX_MOVER   = re.compile(r"Sales rank:\s*([\d,]+)\s*\((?:previously|was)\s*(?:unranked|([\d,]+))\)", re.I)
_RX_PCT     = re.compile(r"([\d,]+)\s*%")

def norm_asin(a):
    """ISBN-style ASINs are all digits; a spreadsheet may have stripped leading zeros."""
    a = str(a).strip().lstrip("'")
    return a.zfill(10) if a.isdigit() and len(a) < 10 else a


def _num(s):
    try:
        return float(str(s).replace(",", ""))
    except (TypeError, ValueError):
        return None

_RX_MRP = re.compile(r"M\.?R\.?P\.?\s*:?\s*₹\s?([\d,]+(?:\.\d+)?)", re.I)
_RX_RANGE = re.compile(r"₹\s?([\d,]+(?:\.\d+)?)\s*[-–]\s*₹\s?([\d,]+(?:\.\d+)?)")

def parse_prices(text):
    """→ (price, price_max, mrp). price = lowest shown selling price; price_max set when the
    card shows a variant range (₹X - ₹Y); mrp only when explicitly labelled M.R.P."""
    mrp = None
    m = _RX_MRP.search(text)
    if m:
        mrp = _num(m.group(1))
        text = text[:m.start()] + text[m.end():]
    rg = _RX_RANGE.search(text)
    if rg:
        lo, hi = _num(rg.group(1)), _num(rg.group(2))
        return min(lo, hi), max(lo, hi), mrp
    pm = [_num(x) for x in _RX_PRICE.findall(text)]
    pm = [x for x in pm if x]
    if not pm:
        return None, None, mrp
    if mrp is None and len(pm) >= 2 and max(pm) > min(pm):
        mrp = max(pm)          # unlabelled strike-through price; treated as MRP
    return min(pm), None, mrp

_AMAZON_EMPTY = re.compile(r"there are no [\w\s&'-]{2,40} available in this category", re.I)


def own_movers(hist, today):
    """Movers computed from OUR bestseller history (Amazon's Movers & Shakers can be empty):
    1-day rank gain % = (rank_prev - rank_now) / rank_now × 100, same formula Amazon uses and the
    same approximation the backtest uses. A product absent yesterday is treated as rank 101
    (conservative: it was at least outside the top 100). Only categories fetched on BOTH days are
    compared — otherwise a category that failed yesterday would make every product a fake mover."""
    bs = hist[hist["list"] == "bestsellers"]
    if bs.empty:
        return pd.Series(dtype=float)
    dates = sorted(d for d in bs["date"].unique() if d < today)
    if not dates or (pd.Timestamp(today) - pd.Timestamp(dates[-1])).days > 2:
        return pd.Series(dtype=float)
    prev = dates[-1]
    r = bs.groupby(["category_slug", "date", "asin"])["rank"].min()
    cats_prev = set(bs.loc[bs["date"] == prev, "category_slug"])
    cats_now = set(bs.loc[bs["date"] == today, "category_slug"])
    SWAPS.clear()
    titles = bs[bs["title"].map(_has_title)].groupby("asin")["title"].last() if "title" in bs else pd.Series(dtype=str)
    out = {}
    for cat in cats_prev & cats_now:
        now = r.loc[(cat, today)]
        before = r.loc[(cat, prev)]
        fam_prev = {}
        for a, rk in before.items():                 # best rank yesterday per product family
            k = family_key(titles.get(a, ""))
            if k:
                fam_prev[k] = min(fam_prev.get(k, 101), rk)
        for asin, rn in now.items():
            if asin in before.index:
                rp = before[asin]
            else:
                # new to the list: if a size/flavour sibling was listed yesterday, Amazon swapped the
                # displayed variant (6 kg → 1 kg) — inherit the family's rank, not "from #101"
                rp = fam_prev.get(family_key(titles.get(asin, "")), 101)
                if rp < 101:
                    SWAPS[asin] = int(rp)
            if rn > 0 and rp > rn:
                out[asin] = max(out.get(asin, 0), (rp - rn) / rn * 100)
    return pd.Series(out, dtype=float)


SWAPS = {}   # asin → inherited family rank (filled by own_movers; shown as mover_note)


def family_key(title, words=4):
    """Product family = first words of the title before any '|' or '(' and without sizes/numbers.
    'Purepet Adult Dry Cat Food 1kg | Ocean Fish' and '… 6kg …' share 'purepet adult dry cat'."""
    if not _has_title(title):
        return ""
    head = re.split(r"[|(\[,–-]", str(title))[0].lower()
    toks = [w for w in re.findall(r"[a-z]+", head) if len(w) > 1]
    return " ".join(toks[:words]) if len(toks) >= 3 else ""


def parse_recs_json(soup):
    """Amazon list pages embed the full ranked list as JSON in data-client-recs-list
    (only ~30 items are rendered as cards; Movers & Shakers may render none server-side).
    → ordered list of {asin, rank, rank_now, rank_prev, pct_gain}."""
    out, seen = [], set()
    for div in soup.select("[data-client-recs-list]"):
        try:
            items = json.loads(div["data-client-recs-list"])
        except (ValueError, KeyError, TypeError):
            continue
        for it in items if isinstance(items, list) else []:
            asin = str(it.get("id") or "")
            if not re.fullmatch(r"[A-Z0-9]{10}", asin) or asin in seen:
                continue
            seen.add(asin)
            md = it.get("metadataMap") or {}
            num = lambda k: _num(str(md.get(k, "")).replace("%", "").strip("#")) if md.get(k) not in (None, "") else None
            out.append({"asin": asin, "rank": int(num("render.zg.rank") or len(out) + 1),
                        "rank_now": num("render.zg.bsms.currentSalesRank"),
                        "rank_prev": num("render.zg.bsms.twentyFourHourOldSalesRank"),
                        "pct_gain": num("render.zg.bsms.percentageChange")})
    return out


def _dump_debug(html, slug, list_type, pg):
    """Save pages that parse to 0 items (max 8/run) → uploaded with the run artifact."""
    try:
        d = os.path.join(LOCAL_OUT_DIR, "debug")
        os.makedirs(d, exist_ok=True)
        if len(os.listdir(d)) < 8:
            with open(os.path.join(d, f"{slug}_{list_type}_p{pg}.html"), "w", encoding="utf-8") as fh:
                fh.write(html)
    except Exception as exc:
        log(f"  debug dump failed: {exc}", "DBG")


def parse_list_page(html, list_type, slug):
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select("div#gridItemRoot") or soup.select("div.zg-grid-general-faceout") \
            or soup.select("li.zg-item-immersion")
    if not cards:   # generic fallback: any container carrying a product ASIN
        cards = [t for t in soup.select("[data-asin]") if re.fullmatch(r"[A-Z0-9]{10}", t.get("data-asin", ""))]
    rows = []
    for idx, card in enumerate(cards, 1):
        text = card.get_text(" ", strip=True)

        asin = None
        tag = card.find(attrs={"data-asin": re.compile(r"^[A-Z0-9]{10}$")})
        if tag:
            asin = tag["data-asin"]
        if not asin:
            for a in card.find_all("a", href=True):
                m = _RX_ASIN.search(a["href"])
                if m:
                    asin = m.group(1); break
        if not asin:
            log(f"  [{slug}/{list_type}] card {idx}: no ASIN, skipped", "DBG")
            continue

        badge = card.select_one(".zg-bdg-text")
        rank = int(_num(badge.get_text().strip("#")) or idx) if badge else idx

        title = ""
        img = card.find("img", alt=True)
        if img and len(img["alt"]) > 3:
            title = img["alt"].strip()
        if not title:
            for a in card.find_all("a", href=True):
                t = a.get_text(" ", strip=True)
                if len(t) > len(title) and "out of 5" not in t and "₹" not in t:
                    title = t

        price, price_max, mrp = parse_prices(text)

        rating, reviews = None, None
        rm = _RX_RATING.search(text)
        if rm:
            rating = float(rm.group(1))
        rev_a = card.find("a", href=re.compile(r"product-reviews"))
        if rev_a:
            rtxt = re.sub(r"[0-5](?:\.\d)? out of 5 stars", " ", rev_a.get_text(" ", strip=True))
            ints = _RX_INT.findall(rtxt)
            if ints:
                reviews = int(_num(ints[-1]))

        row = {"date": TODAY, "list": list_type, "category_slug": slug,
               "category": CATEGORIES.get(slug, slug), "rank": rank, "asin": asin,
               "title": title[:200], "price_inr": price, "price_max_inr": price_max,
               "mrp_inr": mrp, "rating": rating,
               "reviews": reviews, "url": f"https://www.amazon.in/dp/{asin}"}

        if list_type == "movers":
            mm = _RX_MOVER.search(text)
            row["rank_now"]  = int(_num(mm.group(1))) if mm else None
            row["rank_prev"] = int(_num(mm.group(2))) if mm and mm.group(2) else None
            pc = _RX_PCT.search(text)
            row["pct_gain"] = _num(pc.group(1)) if pc else None
            row["was_unranked"] = bool(mm and not mm.group(2))
        rows.append(row)

    # merge the embedded JSON list: fills ranks/mover stats and adds items with no rendered card
    recs = parse_recs_json(soup)
    if recs:
        by = {r["asin"]: r for r in rows}
        alt = {}
        for img in soup.find_all("img", alt=True):
            a = img.find_parent("a", href=True)
            m = _RX_ASIN.search(a["href"]) if a else None
            if m and len(img["alt"]) > 3:
                alt.setdefault(m.group(1), img["alt"].strip())
        for it in recs:
            r = by.get(it["asin"])
            if r is None:
                r = {"date": TODAY, "list": list_type, "category_slug": slug,
                     "category": CATEGORIES.get(slug, slug), "rank": it["rank"], "asin": it["asin"],
                     "title": alt.get(it["asin"], "")[:200], "price_inr": None, "price_max_inr": None,
                     "mrp_inr": None, "rating": None, "reviews": None,
                     "url": f"https://www.amazon.in/dp/{it['asin']}"}
                rows.append(r); by[it["asin"]] = r
            else:
                r["rank"] = it["rank"]
            if list_type == "movers":
                for k in ("rank_now", "rank_prev", "pct_gain"):
                    if r.get(k) is None and it.get(k) is not None:
                        r[k] = int(it[k]) if k != "pct_gain" else it[k]
                if "was_unranked" not in r or r["was_unranked"] is None:
                    r["was_unranked"] = it.get("rank_prev") is None and it.get("rank_now") is not None
        rows.sort(key=lambda r: r["rank"])
    return rows


# v1.50 below-the-fold probe. Amazon lazy-loads ranks 31-50 / 81-100 (no price/rating/reviews in the first response).
# Whether the "isAboveTheFold=0" request returns those cards is UNVERIFIED, so the run tests it on the first
# bestseller page that needs it: ≥50% of the placeholders priced → keep using it; otherwise stop after one try.
# BR_LAZY_FETCH: auto (default) | 0 (never) | 1 (always, no self-test).
BR_LAZY_FETCH = (os.environ.get("BR_LAZY_FETCH") or "auto").strip().lower()
LAZY = {"state": "untested" if BR_LAZY_FETCH != "0" else "off", "form": None, "placeholders": 0, "filled": 0, "requests": 0}
LAZY_MIN_PLACEHOLDERS = 5
MOVERS_DEAD_DAYS = 5          # Amazon's Movers & Shakers pages have rendered empty for days → stop asking
MOVERS_REPROBE_EVERY = 7      # …but look again once a week in case Amazon brings them back


def movers_dead(hist, today):
    """True when HISTORY shows ≥ MOVERS_DEAD_DAYS days of bestseller data and not a single 'movers' row on any of
    the last MOVERS_DEAD_DAYS days. (Our own movers come from rank history, so nothing is lost; 8 requests/day are.)
    A re-probe day (every MOVERS_REPROBE_EVERY days) always fetches."""
    if os.environ.get("BR_FETCH_MOVERS", "auto").lower() == "1":
        return False
    if os.environ.get("BR_FETCH_MOVERS", "auto").lower() == "0":
        return True
    if hist is None or len(hist) == 0 or "list" not in hist:
        return False
    if datetime.strptime(today, "%Y-%m-%d").toordinal() % MOVERS_REPROBE_EVERY == 0:
        return False
    days = sorted(d for d in hist.loc[hist["list"] == "bestsellers", "date"].unique() if d < today)[-MOVERS_DEAD_DAYS:]
    if len(days) < MOVERS_DEAD_DAYS:
        return False
    return not ((hist["list"] == "movers") & hist["date"].isin(days)).any()


def lazy_fill(sess_box, url, rows, list_type, slug):
    """Try to price the placeholder rows of a bestseller page via the below-the-fold request. → rows filled."""
    if list_type != "bestsellers" or LAZY["state"] in ("off", "failed"):
        return 0
    ph = [r for r in rows if capture.is_placeholder(r)]
    if len(ph) < LAZY_MIN_PLACEHOLDERS:
        return 0
    cands = capture.lazy_urls(url)
    for i in ([LAZY["form"]] if LAZY["form"] is not None else range(len(cands))):
        LAZY["requests"] += 1
        html = fetch_html(sess_box, cands[i], retries=1)
        if html is None:
            continue
        try:
            extra = parse_list_page(html, list_type, slug)
        except Exception as exc:
            log(f"  lazy-tail parse failed: {type(exc).__name__}", "DBG")
            continue
        n = capture.merge_lazy(rows, extra)
        LAZY["placeholders"] += len(ph); LAZY["filled"] += n
        if BR_LAZY_FETCH == "1" or n >= 0.5 * len(ph):
            if LAZY["state"] != "working":
                log(f"  lazy-tail probe OK: priced {n}/{len(ph)} placeholders on {slug} — using it for the other bestseller pages")
            LAZY["state"], LAZY["form"] = "working", i
            return n
        log(f"  lazy-tail probe: only {n}/{len(ph)} priced via form {i + 1} — not enough")
    if LAZY["state"] == "untested":
        LAZY["state"] = "failed"
        log("  lazy-tail probe FAILED — Amazon did not return the hidden cards this way; stock is checked from "
            f"last-seen prices instead (carry {capture.STOCK_CARRY_DAYS}d). Not retrying today.", "WARN")
    return 0


def fetch_amazon_lists(hist=None):
    sess_box = [new_session()]
    # warm-up: homepage sets session cookies, cuts captcha rate
    fetch_html(sess_box, "https://www.amazon.in/", retries=1)

    out = {k: [] for k in LISTS}
    stats = {"ok": 0, "blocked": 0, "empty": 0, "amazon_empty": 0}
    skip_movers = movers_dead(hist, TODAY)
    if skip_movers:
        log(f"Movers & Shakers: empty on Amazon for {MOVERS_DEAD_DAYS}+ days → skipped (our own movers come from rank "
            f"history); re-checked every {MOVERS_REPROBE_EVERY} days. Force with BR_FETCH_MOVERS=1.")
    for slug in CATEGORIES:
        for list_type, tmpl in LISTS.items():
            if list_type == "movers" and skip_movers:
                continue
            base = tmpl.format(slug=slug)
            got = []
            for pg in (1, 2):                       # pg=2 holds ranks 51-100 on most lists
                url = base if pg == 1 else f"{base}?pg=2"
                html = fetch_html(sess_box, url)
                if html is None:
                    stats["blocked"] += 1
                    break
                rows = parse_list_page(html, list_type, slug)
                if rows:
                    lazy_fill(sess_box, url, rows, list_type, slug)
                if not rows:
                    if _AMAZON_EMPTY.search(html):
                        # Amazon itself says the list is empty — not a parser problem
                        stats["amazon_empty"] = stats.get("amazon_empty", 0) + 1
                        if pg == 1:
                            log(f"  [{slug}/{list_type}] Amazon shows no items for this list today (Amazon-side)")
                        break
                    _dump_debug(html, slug, list_type, pg)
                    stats["empty"] += 1
                    if pg == 1:
                        log(f"  [{slug}/{list_type}] page parsed 0 items — layout change?", "WARN")
                    break
                got.extend(rows)
            if got:
                stats["ok"] += 1
            # de-dup (same ASIN on pg1/pg2 overlap)
            seen = set()
            for r in got:
                if r["asin"] not in seen:
                    seen.add(r["asin"]); out[list_type].append(r)
            log(f"  {slug:18} {list_type:13} {len(seen):3} items")
    log(f"Amazon: {stats['ok']} lists OK · {stats['blocked']} blocked · {stats['empty']} unparsed pages · "
        f"{stats.get('amazon_empty', 0)} lists Amazon shows as empty")
    return {k: pd.DataFrame(v) for k, v in out.items()}, stats

# ══════════════════════════════════════════════════════════════════════
# GOOGLE TRENDS INDIA
#   (a) Daily trending searches RSS — stable, no API key, but mostly
#       news/cricket/films, so we keep it as context only.
#   (b) pytrends rising related queries for SEED_KEYWORDS — the useful
#       shopping signal, but pytrends is unofficial and 429s often.
# ══════════════════════════════════════════════════════════════════════

def fetch_trending_rss():
    url = "https://trends.google.com/trending/rss?geo=IN"
    try:
        r = requests.get(url, timeout=25, headers={"User-Agent": _UAS[0]})
        r.raise_for_status()
        root = ET.fromstring(r.content)
        ns = {"ht": "https://trends.google.com/trending/rss"}
        rows = []
        for it in root.iter("item"):
            traffic = it.findtext("ht:approx_traffic", default="", namespaces=ns)
            rows.append({"date": TODAY, "source": "daily_trending",
                         "query": it.findtext("title", default=""),
                         "seed": "", "value": traffic.replace("+", "").replace(",", ""),
                         "note": it.findtext("ht:news_item/ht:news_item_title", default="", namespaces=ns)[:150]})
        log(f"Google Trends RSS: {len(rows)} trending searches")
        return rows
    except Exception as exc:
        log_tb("Google Trends RSS failed", exc)
        return []

# Rising queries about films, songs, definitions etc. are not shopping demand ("lunch box movie").
_NOISE_QUERY = re.compile(r"\b(movie|film|song|songs|lyrics|meaning|in hindi meaning|cast|trailer|web ?series|"
                          r"wikipedia|wiki|full form|kya hai|story|review in hindi|ott|episode|actor|actress|how to|what is|why|"
                          r"how much|kaise|recipe)\b", re.I)


RISE_CAP = 5000        # % — Google's own "Breakout" level. +2,347,100% is a tiny number doubling, not demand.


def fmt_rise(v):
    """+350% · '+5,000%+ (breakout)' — never a six- or seven-digit percentage."""
    try:
        x = float(str(v).replace("%", "").replace("+", "").replace(",", ""))
    except ValueError:
        return str(v)
    return f"+{RISE_CAP:,}%+ (breakout)" if x >= RISE_CAP else f"+{x:,.0f}%"


def related_to_seed(query, seed):
    """v1.81: Google's 'rising' list for 'yoga mat' contained 'samsung smart tv' and 'levis jeans'. Keep a rising query
    only if it shares a word (3+ letters, singular) with its seed."""
    norm = lambda t: {w[:-1] if w.endswith("s") and len(w) > 3 else w for w in re.findall(r"[a-z0-9]+", str(t).lower()) if len(w) >= 3}
    return bool(norm(query) & norm(seed))


def fetch_rising_queries():
    try:
        from pytrends.request import TrendReq
    except ImportError:
        log("pytrends not installed — skipping rising queries", "WARN")
        return []
    rows = []
    try:
        pt = TrendReq(hl="en-IN", tz=330, timeout=(10, 25))   # no retries/backoff: pytrends' Retry call breaks on urllib3 ≥2
    except Exception as exc:
        log_tb("pytrends init failed", exc); return []
    for kw in SEED_KEYWORDS:
        try:
            pt.build_payload([kw], timeframe="today 3-m", geo="IN", cat=18)  # 18 = Shopping
            rq = pt.related_queries().get(kw, {}).get("rising")
            if rq is not None and not rq.empty:
                rq = rq[~rq["query"].astype(str).str.contains(_NOISE_QUERY)]
                rq = rq[[related_to_seed(q, kw) for q in rq["query"].astype(str)]]
                for _, r in rq.head(10).iterrows():
                    raw = float(r["value"])
                    rows.append({"date": TODAY, "source": "rising_query", "query": r["query"],
                                 "seed": kw, "value": str(int(min(raw, RISE_CAP))),   # capped: v1.50
                                 "note": f"Breakout (raw +{raw:,.0f}%)" if raw >= RISE_CAP else ""})
            time.sleep(6 + random.uniform(0, 4))
        except Exception as exc:
            log(f"  pytrends '{kw}' failed: {type(exc).__name__}: {exc}", "WARN")
            time.sleep(20)
    log(f"Google Trends rising queries: {len(rows)} rows from {len(SEED_KEYWORDS)} seeds")
    return rows


# ══════════════════════════════════════════════════════════════════════
# PRODUCT PAGE DETAILS (top-N scored ASINs only — each is one extra request)
# ══════════════════════════════════════════════════════════════════════

_RX_BOUGHT  = re.compile(r"([\d.,]+)\s*([KkLl]?)\+?\s*bought in past month")
_RX_SELLERS = re.compile(r"(?:New\s*\((\d+)\)\s*from|(\d+)\s+(?:new\s+)?offers?\s+from|Other Sellers on Amazon[^\d]{0,40}(\d+))", re.I)
_RX_DISC    = re.compile(r"-\s?(\d{1,2})\s?%")
_RX_COUPON  = re.compile(r"Apply\s+(₹\s?[\d,]+|\d{1,2}%)\s+coupon", re.I)

def _bought_to_int(num, unit):
    v = _num(num) or 0
    return int(v * {"k": 1_000, "l": 100_000}.get(unit.lower(), 1))

def parse_product_page(html, asin):
    soup = BeautifulSoup(html, "html.parser")
    core = (soup.select_one("#corePriceDisplay_desktop_feature_div") or soup.select_one("#corePrice_feature_div")
            or soup.select_one("#apex_desktop") or soup)
    center = soup.select_one("#centerCol") or soup.select_one("#ppd") or soup
    ctext = center.get_text(" ", strip=True)
    ptext = core.get_text(" ", strip=True)
    out = {"date": TODAY, "asin": asin}
    off = core.select_one("span.a-price:not(.a-text-price) span.a-offscreen")
    out["price_inr"] = _num(_RX_PRICE.search(off.get_text()).group(1)) if off and _RX_PRICE.search(off.get_text()) else \
        parse_prices(ptext)[0]
    mrp_tag = core.select_one("span.a-price.a-text-price span.a-offscreen")
    out["mrp_inr"] = _num(_RX_PRICE.search(mrp_tag.get_text()).group(1)) if mrp_tag and _RX_PRICE.search(mrp_tag.get_text()) else \
        parse_prices(ptext)[2]
    sp = core.select_one(".savingsPercentage")
    dm = _RX_DISC.search(sp.get_text()) if sp else None
    out["discount_pct"] = float(dm.group(1)) if dm else (
        round((1 - out["price_inr"] / out["mrp_inr"]) * 100, 1)
        if out.get("price_inr") and out.get("mrp_inr") and out["mrp_inr"] > out["price_inr"] else None)
    bm = _RX_BOUGHT.search(soup.get_text(" ", strip=True))
    out["bought_past_month_min"] = _bought_to_int(bm.group(1), bm.group(2)) if bm else None
    full = soup.get_text(" ", strip=True)
    sm = _RX_SELLERS.search(full)        # "New (10) from" sits in the RIGHT column, not #centerCol
    has_merchant = bool(soup.find(id="merchantInfoFeature_feature_div") or soup.find(id="sellerProfileTriggerId")
                        or re.search(r"\bSold by\b", full))
    has_buybox = has_merchant or bool(re.search(r"\b(Buy Now|Add to Cart)\b", ctext)) and bool(out.get("price_inr"))
    if sm:
        out["seller_offers"], out["seller_source"] = int(next(g for g in sm.groups() if g)), "offer count"
    elif has_merchant and not re.search(r"Other sellers on Amazon", full, re.I):
        out["seller_offers"], out["seller_source"] = 1, "single 'Sold by', no other offers"
    else:
        out["seller_offers"] = None
        out["seller_source"] = "page without buy box (Amazon served a reduced page)" if not has_buybox else "not found"
    cm = _RX_COUPON.search(ctext)
    out["coupon"] = cm.group(1).replace(" ", "") if cm else ""
    out["limited_deal"] = "Limited time deal" in ctext
    out["bank_offer"] = "Bank Offer" in ctext
    low = ctext.lower()
    out["fulfilled_by_amazon"] = ("fulfilled" in low and "amazon" in low) or "ships from amazon" in low
    out["cod_available"] = "cash on delivery" in low or "pay on delivery" in low
    return out

ANCHOR_RANKS = (1, 5, 15, 35, 70)


def detail_targets(signals, frames, n, today):
    """Half the product pages go to top signals (seller count for decisions), half to SALES ANCHORS:
    one category per day (rotating), products at spread ranks 1/5/15/35/70. Their 'bought in past
    month' + rank lets estimate.py fit a rank→sales curve per category — the base of any ₹ estimate."""
    top = signals["asin"].head((n + 1) // 2).tolist()
    bs = frames.get("bestsellers") if isinstance(frames, dict) else None
    out = list(top)
    if bs is not None and not bs.empty and "category_slug" in bs:
        cats = sorted(bs["category_slug"].dropna().unique())
        if cats:
            cat = cats[pd.Timestamp(today).dayofyear % len(cats)]
            c = bs[bs["category_slug"] == cat].copy()
            c["rank"] = pd.to_numeric(c["rank"], errors="coerce")
            for rk in ANCHOR_RANKS:
                if len(out) >= n:
                    break
                hit = c.iloc[(c["rank"] - rk).abs().argsort()[:1]] if not c.empty else c
                if not hit.empty and hit["asin"].iloc[0] not in out:
                    out.append(hit["asin"].iloc[0])
    return out[:n]


def fetch_details(asins):
    if not asins:
        return pd.DataFrame()
    sess_box, rows, blocked, streak, skipped = [new_session()], [], 0, 0, 0
    for i, a in enumerate(asins):
        if streak >= DETAIL_BLOCK_STREAK:
            # Amazon is captcha-walling product pages: stop asking this run. Pushing on deepens the
            # block and risks the list pages (the core data) being blocked too.
            skipped = len(asins) - i
            log(f"Product details: {streak} blocked in a row — stopping for this run ({skipped} skipped)", "WARN")
            break
        html = fetch_html(sess_box, f"https://www.amazon.in/dp/{a}", retries=2)
        if html is None:
            blocked += 1; streak += 1
            continue
        streak = 0
        try:
            d = parse_product_page(html, a)
            rows.append(d)
            if d.get("seller_offers") is None and d.get("seller_source") == "not found":
                _dump_debug(html, f"product_{a}", "sellers_unparsed", 0)
            time.sleep(PRODUCT_EXTRA_GAP_SEC + random.uniform(0, 3))   # product pages trip captchas faster
        except Exception as exc:
            log_tb(f"parse product page {a}", exc)
    log(f"Product details: {len(rows)}/{len(asins)} parsed · {blocked} blocked · {skipped} skipped (circuit breaker)")
    DETAIL_STATS.update(parsed=len(rows), blocked=blocked, skipped=skipped)
    return pd.DataFrame(rows)

# ══════════════════════════════════════════════════════════════════════
# GOOGLE TRENDS BY STATE — search INTEREST, not sales. Values are 0-100 relative
# to the top state *within one query*, i.e. share of that state's searches, not
# volume. We compare ranks across windows, not raw values.
# ══════════════════════════════════════════════════════════════════════

BR_STATE_PRODUCT_KW = int(os.environ.get("BR_STATE_PRODUCT_KW") or 6)


def product_keywords(signals, n=BR_STATE_PRODUCT_KW):
    """Generic 2-word searches for the top rising products (brand dropped, e.g. 'string light'),
    so the weekly state run answers 'WHERE is this product wanted', not only seed topics.
    v1.50: a keyword must be a CONTIGUOUS two-word phrase that appears in ≥3 different titles. The old 'two most
    generic words' rule built 'toy boys', 'deep roll' and 'anti skin' out of unrelated words (and spent ~8 minutes of
    Google Trends requests on them)."""
    if signals is None or signals.empty or n <= 0:
        return []
    s = signals.copy()
    s["_t"] = pd.to_numeric(s["trend_score"], errors="coerce")
    if "actionable" in s:
        s = s[s["actionable"].astype(str).str.lower() != "false"]
    import season as _season
    stop = {"for", "with", "and", "the", "pack", "set", "men", "women", "kids", "home", "use", "inch", "size",
            "black", "white", "blue", "red", "green", "pcs", "piece", "pieces", "combo", "new", "large", "small",
            "medium", "premium", "quality", "multicolor", "multicolour", "free", "best", "gift", "warm", "colour", "color",
            "boys", "girls", "boy", "girl", "baby", "adult", "unisex", "pro", "max", "plus", "mini", "ultra",
            "enterprise", "enterprises", "industries", "international", "products", "store", "traders", "brand", "official"}

    def head_words(t):
        t = str(t)
        b = resell_gate.brand_of(t)
        w = re.findall(r"[a-z]{3,}", re.split(r"[|,(]", t.lower())[0])
        if b and w[:1] == resell_gate._toks(b)[:1]:
            return w[len(resell_gate._toks(b)):]
        return w[1:] if len(w) >= 4 else w          # Amazon titles lead with the brand (listed or not)

    bigram_df = {}
    for t in signals["title"].dropna().astype(str):
        w = head_words(t)
        for pair in {(a_, b_) for a_, b_ in zip(w, w[1:]) if a_ not in stop and b_ not in stop}:
            bigram_df[pair] = bigram_df.get(pair, 0) + 1
    out = []
    for _, r in s.sort_values("_t", ascending=False).iterrows():
        if "EXPLOSIVES" in str(r.get("compliance", "")) or not _season.window(r.get("seasonal", ""), TODAY)["affiliate_ok"]:
            continue
        w = head_words(r["title"])
        cands = [(bigram_df.get((a_, b_), 0), i, (a_, b_)) for i, (a_, b_) in enumerate(zip(w, w[1:]))
                 if a_ not in stop and b_ not in stop]
        cands = [c for c in cands if c[0] >= 3]
        if not cands:
            continue
        kw = " ".join(max(cands)[2])          # most common phrase; on a tie the LATER one (titles end with the product noun)
        if len(kw) >= 5 and kw not in out:
            out.append(kw)
        if len(out) >= n:
            break
    return out


def fetch_state_interest(keywords=None):
    if not BR_STATE_TRENDS:
        return []
    try:
        from pytrends.request import TrendReq
    except ImportError:
        log("pytrends not installed — skipping state interest", "WARN"); return []
    try:
        pt = TrendReq(hl="en-IN", tz=330, timeout=(10, 25))   # no retries/backoff: pytrends' Retry call breaks on urllib3 ≥2
    except Exception as exc:
        log_tb("pytrends init failed", exc); return []
    rows = []
    kws = keywords or SEED_KEYWORDS
    for kw in kws:
        frames = {}
        for label, tf in (("3m", "today 3-m"), ("1m", "today 1-m")):
            try:
                pt.build_payload([kw], timeframe=tf, geo="IN")   # all categories: Shopping-only is too sparse per state
                df = pt.interest_by_region(resolution="REGION", inc_low_vol=True, inc_geo_code=True)
                frames[label] = df
            except Exception as exc:
                log(f"  state interest '{kw}' {tf} failed: {type(exc).__name__}: {exc}", "WARN")
                time.sleep(20)
            time.sleep(6 + random.uniform(0, 4))
        if "3m" not in frames:
            continue
        a = frames["3m"].rename(columns={kw: "interest_3m"})
        if "1m" in frames:
            a = a.join(frames["1m"][[kw]].rename(columns={kw: "interest_1m"}), how="left")
        else:
            a["interest_1m"] = None
        a = a.reset_index().rename(columns={"geoName": "state", "geoCode": "geo_code"})
        a = a[a["interest_3m"].fillna(0) > 0]
        a["rank_3m"] = a["interest_3m"].rank(ascending=False, method="min")
        a["rank_1m"] = pd.to_numeric(a["interest_1m"], errors="coerce").rank(ascending=False, method="min")
        a["rank_change"] = a["rank_3m"] - a["rank_1m"]          # +ve = state rising recently
        a["low_signal"] = a["interest_3m"] < 10
        for _, r in a.iterrows():
            rows.append({"date": TODAY, "keyword": kw, "state": r["state"],
                         "geo_code": r.get("geo_code", ""), "interest_3m": r["interest_3m"],
                         "interest_1m": r["interest_1m"], "rank_3m": int(r["rank_3m"]),
                         "rank_1m": int(r["rank_1m"]) if pd.notna(r["rank_1m"]) else None,
                         "rank_change": r["rank_change"] if pd.notna(r["rank_change"]) else None,
                         "low_signal": bool(r["low_signal"])})
    log(f"Google Trends by state: {len(rows)} rows across {len(kws)} keywords")
    return rows

def state_summary(st):
    """Per state: how many seed keywords it ranks top-5 for, and how many it is rising on."""
    if st.empty:
        return pd.DataFrame()
    st = st[~st["low_signal"]]
    g = st.groupby("state").agg(
        keywords=("keyword", "nunique"),
        top5_keywords=("rank_3m", lambda r: int((r <= 5).sum())),
        rising_keywords=("rank_change", lambda r: int((pd.to_numeric(r, errors="coerce") >= 3).sum())),
        median_interest_3m=("interest_3m", "median"),
    ).reset_index().sort_values(["top5_keywords", "rising_keywords"], ascending=False)
    g["note"] = "search share, not sales; small states can top share on low volume"
    return g

# ══════════════════════════════════════════════════════════════════════
# TREND ANALYSIS
# ══════════════════════════════════════════════════════════════════════

HIST_COLS = ["date", "list", "category_slug", "asin", "rank", "price_inr", "rating", "reviews", "title"]

def update_history(hist, today_frames):
    parts = [f[HIST_COLS] for f in today_frames.values() if not f.empty]
    if parts:
        today = pd.concat(parts, ignore_index=True)
        hist = hist[hist["date"] != TODAY] if not hist.empty else hist   # idempotent re-runs
        hist = pd.concat([hist, today], ignore_index=True) if not hist.empty else today
    if hist.empty:
        return hist
    cutoff = (NOW_IST - timedelta(days=HISTORY_DAYS)).strftime("%Y-%m-%d")
    hist = hist[hist["date"] >= cutoff].copy()
    for c in ("rank", "price_inr", "rating", "reviews"):
        hist[c] = pd.to_numeric(hist[c], errors="coerce")
    return fill_titles(hist)


def _has_title(t):
    t = str(t).strip()
    return len(t) > 3 and t.lower() not in ("nan", "none")


ARCHIVE_DIR = os.path.join(LOCAL_OUT_DIR, "archive")


def archive_today(name, df):
    """Permanent archive: one gzipped CSV per day per dataset (output/archive/YYYY-MM-DD/name.csv.gz).
    The workflow commits these to the `data-archive` branch, so nothing is lost after the 60-day
    rolling window in the Sheet. ~40 KB/day."""
    try:
        if df is None or len(df) == 0:
            return
        d = os.path.join(ARCHIVE_DIR, TODAY)
        os.makedirs(d, exist_ok=True)
        df.to_csv(os.path.join(d, f"{name}.csv.gz"), index=False, compression="gzip")
    except Exception as exc:
        log(f"archive {name} failed: {exc}", "WARN")


def missing_days(hist, today, window=14):
    """Dates in the last `window` days (before today) with no bestseller history → data gaps."""
    if hist is None or hist.empty or "date" not in hist:
        return []
    have = set(hist["date"].astype(str))
    first = min(have)
    days = [(pd.Timestamp(today) - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(1, window + 1)]
    return sorted(d for d in days if d >= first and d not in have)


def fill_titles(hist):
    """~40% of list items (ranks 31–50, 81–100) come only from Amazon's embedded JSON, without a title.
    Fill them from any other day/list where the same ASIN appeared with a title (latest wins)."""
    if hist.empty or "title" not in hist:
        return hist
    ok = hist["title"].map(_has_title)
    known = hist[ok].sort_values("date").groupby("asin")["title"].last()
    miss = ~ok & hist["asin"].isin(known.index)
    hist.loc[miss, "title"] = hist.loc[miss, "asin"].map(known)
    return hist

def compute_signals(hist, frames):
    """One row per ASIN with a composite trend score.

    Components (each roughly 0-1, then weighted):
      momentum    — best-seller rank improvement vs ~7 days ago
      mover       — appeared on Movers & Shakers (log of % gain)
      new_launch  — on New Releases AND Best Sellers (launch that's selling)
      review_vel  — reviews/day growth (closest public proxy for unit sales)
      persistence — days on any list in last 14 (filters one-day spikes)
      breadth     — present on >1 list type
    """
    if hist.empty:
        return pd.DataFrame()
    bs = hist[hist["list"] == "bestsellers"]
    recent = hist[hist["date"] >= (NOW_IST - timedelta(days=14)).strftime("%Y-%m-%d")]
    dates = sorted(hist["date"].unique())
    ndays = len(dates)

    latest = (hist.sort_values("date").groupby("asin").tail(1)
                  .set_index("asin")[["title", "category_slug", "price_inr", "rating"]])
    out = latest.copy()
    out["category"] = out["category_slug"].map(lambda s: CATEGORIES.get(s, s))
    # v1.50: "no price" ≠ "out of stock". Ranks 31-50 / 81-100 arrive as placeholders (no card) — see capture.py.
    _st = capture.stock_states(hist, TODAY)
    out["stock_state"] = _st["stock_state"].reindex(out.index).fillna("unknown") if len(_st) else "unknown"
    _pb = _st["price_best"].reindex(out.index) if len(_st) else pd.Series(float("nan"), index=out.index)
    out["price_inr"] = _pb.where(out["stock_state"].isin(["in_stock", "carried"]))

    # rank today vs ~7d ago on bestsellers (best rank per day per asin)
    daily_rank = bs.groupby(["asin", "date"])["rank"].min().unstack()
    if not daily_rank.empty:
        today_col = daily_rank.columns.max()
        past_dates = [d for d in daily_rank.columns
                      if d <= (NOW_IST - timedelta(days=6)).strftime("%Y-%m-%d")]
        ref_col = past_dates[-1] if past_dates else daily_rank.columns.min()
        out["bs_rank_today"] = daily_rank[today_col]
        out["bs_rank_ref"]   = daily_rank[ref_col]
        out["bs_ref_date"]   = ref_col
    else:
        out["bs_rank_today"] = out["bs_rank_ref"] = None
        out["bs_ref_date"] = ""
    rt = pd.to_numeric(out["bs_rank_today"], errors="coerce")
    rr = pd.to_numeric(out["bs_rank_ref"], errors="coerce")
    # entered top-100 since ref date counts as coming from rank 101
    rr_eff = rr.fillna(101).where(rt.notna())
    out["rank_change"] = rr_eff - rt                      # +ve = climbing
    out["momentum"] = (out["rank_change"] / 100).clip(lower=0, upper=1).fillna(0)

    mv = frames.get("movers", pd.DataFrame())
    if not mv.empty:
        mvi = mv.groupby("asin").agg(pct_gain=("pct_gain", "max"), was_unranked=("was_unranked", "max"))
        out = out.join(mvi, how="left")
    else:
        out["pct_gain"], out["was_unranked"] = None, False
    out["mover_source"] = pd.to_numeric(out["pct_gain"], errors="coerce").notna().map({True: "amazon", False: "none"})
    own = own_movers(hist, TODAY)
    fill = out["mover_source"].eq("none") & out.index.isin(own.index)
    out.loc[fill, "pct_gain"] = own.reindex(out.index)[fill]
    out.loc[fill, "mover_source"] = "own_1d"
    out["mover_note"] = [f"variant swap — family was #{SWAPS[a]} yesterday" if a in SWAPS else "" for a in out.index]
    pg = pd.to_numeric(out["pct_gain"], errors="coerce")
    out["mover"] = (pg.apply(lambda v: math.log10(v + 1) / 4 if pd.notna(v) else 0)).clip(0, 1)
    out.loc[out["was_unranked"].fillna(False).astype(bool), "mover"] = 1.0

    today_lists = hist[hist["date"] == TODAY].groupby("asin")["list"].apply(lambda s: sorted(set(s)))
    out["lists_today"] = today_lists.reindex(out.index).apply(
        lambda v: ",".join(v) if isinstance(v, list) else "")
    out["new_launch"] = out["lists_today"].apply(
        lambda s: 1.0 if "new_releases" in s and "bestsellers" in s else (0.4 if "new_releases" in s else 0))
    out["breadth"] = out["lists_today"].apply(lambda s: (len(s.split(",")) - 1) / 2 if s else 0)

    # review velocity: (reviews_latest - reviews_earliest) / days, normalised by log
    rv = hist.dropna(subset=["reviews"]).sort_values("date").groupby("asin").agg(
        r0=("reviews", "first"), r1=("reviews", "last"), d0=("date", "first"), d1=("date", "last"))
    if not rv.empty:
        span = (pd.to_datetime(rv["d1"]) - pd.to_datetime(rv["d0"])).dt.days.astype(float)
        span = span.where(span > 0)
        r0 = rv["r0"].astype(float).where(rv["r0"].astype(float) > 0)
        rv["reviews_per_day"] = (rv["r1"].astype(float) - rv["r0"].astype(float)) / span
        rv["review_growth_pct"] = (rv["r1"].astype(float) - rv["r0"].astype(float)) / r0 * 100
        out = out.join(rv[["reviews_per_day", "review_growth_pct"]], how="left")
        out["reviews"] = rv["r1"].reindex(out.index)
    else:
        out["reviews_per_day"] = out["review_growth_pct"] = out["reviews"] = None
    rpd = pd.to_numeric(out["reviews_per_day"], errors="coerce").clip(lower=0)
    out["review_vel"] = rpd.apply(lambda v: min(math.log10(v + 1) / 2.5, 1) if pd.notna(v) else 0)

    days_on = recent.groupby("asin")["date"].nunique()
    out["days_on_list_14d"] = days_on.reindex(out.index).fillna(0).astype(int)
    out["first_seen"] = hist.groupby("asin")["date"].min().reindex(out.index)
    denom = max(1, min(14, ndays))
    out["persistence"] = (out["days_on_list_14d"] / denom).clip(0, 1)

    # price change vs max of the prior 7 days (bestseller list price). A climb that
    # coincides with a big price cut is often bought demand that reverts when the cut ends.
    bp = bs.dropna(subset=["price_inr"]).copy()
    if not bp.empty:
        wk_ago = (pd.Timestamp(TODAY) - timedelta(days=DISCOUNT_LOOKBACK_DAYS)).strftime("%Y-%m-%d")
        prior = bp[(bp["date"] >= wk_ago) & (bp["date"] < TODAY)].groupby("asin")["price_inr"].max()
        now_p = bp[bp["date"] == TODAY].groupby("asin")["price_inr"].min()
        chg = ((now_p - prior) / prior * 100).round(1)
        out["price_change_7d_pct"] = chg.reindex(out.index)
    else:
        out["price_change_7d_pct"] = None
    # DISCOUNT RULE (discount_rule.py, shared with the backtest): sustained >= 48h across
    # >= 2 daily snapshots → penalise. One-day dips (hijacker OR lightning deal) → label only.
    t_end = pd.Timestamp(TODAY) + timedelta(days=1) - timedelta(seconds=1)
    status = {}
    if not bp.empty:
        for asin, g in bp.groupby("asin"):
            ser = g.groupby("date")["price_inr"].min()
            ser.index = pd.to_datetime(ser.index) + timedelta(hours=12)   # mid-day snapshot time
            status[asin] = discount_status(ser, t_end, PRICE_DROP_PCT, DISCOUNT_LOOKBACK_DAYS,
                                           DISCOUNT_SUSTAIN_HOURS, fresh_hours=DISCOUNT_FRESH_HOURS)["status"]
    out["discount_status"] = pd.Series(status).reindex(out.index).fillna("no_data")
    climbing = (out["momentum"] > 0) | (out["mover"] > 0)
    out["discount_driven"] = (out["discount_status"] == "sustained") & climbing
    out["short_dip"] = (out["discount_status"] == "dip_unconfirmed") & climbing

    W = {"momentum": 0.25, "mover": 0.20, "review_vel": 0.20,
         "new_launch": 0.15, "persistence": 0.12, "breadth": 0.08}
    out["trend_score_unpenalized"] = sum(out[k].astype(float) * w for k, w in W.items()) * 100
    # DISCOUNT PENALTY — identical rule to backtest/config.py (checked by test_fetcher.py):
    # rank velocity bought with a price cut is not an organic trend → halve momentum & mover.
    pen = out["discount_driven"].fillna(False).astype(bool)
    out.loc[pen, "momentum"] = out.loc[pen, "momentum"] * DISCOUNT_PENALTY
    out.loc[pen, "mover"] = out.loc[pen, "mover"] * DISCOUNT_PENALTY
    out["trend_score"] = sum(out[k].astype(float) * w for k, w in W.items()) * 100
    # only score items seen today — stale items can't be "upcoming"
    out = out[out["lists_today"] != ""]

    def label(r):
        if r["discount_driven"]:                        return "💸 Discount-driven (verify)"
        if r["short_dip"]:                              return "⏸ Quarantined — price dip <48h (hijacker, lightning deal or new flash sale); resolves within 2 days"
        if r["new_launch"] >= 1 and r["mover"] > 0.3: return "🚀 Breakout launch"
        if r["mover"] >= 0.75:                         return "⚡ Sudden spike (verify)"
        if r["momentum"] > 0.3 and r["persistence"] > 0.5: return "📈 Sustained climber"
        if r["review_vel"] > 0.5:                      return "🛒 High volume seller"
        if r["new_launch"] > 0:                        return "🆕 New release"
        return "• Watch"
    out["signal"] = out.apply(label, axis=1)
    # v1.51 DURABILITY + EXIT (durable.py). Momentum had ~no predictive value in the 17-day population test;
    # persistence did, and a fresh fall predicted leaving. 'durable' = on the list most of the last 14 days at a real rank.
    _dur = durable.durability(hist, TODAY)
    _ex = durable.exit_flags(hist, TODAY)
    for c in ("durable_days", "durable_window", "median_rank", "durable_score", "durable_note"):
        out[c] = _dur[c].reindex(out.index) if len(_dur) else None
    out["durable"] = (_dur["durable"].reindex(out.index).fillna(False).astype(bool) if len(_dur) else False)
    out["exit_flag"] = (_ex["exit_flag"].reindex(out.index).fillna("") if len(_ex) else "")
    out["exit_note"] = (_ex["exit_note"].reindex(out.index).fillna("") if len(_ex) else "")
    out["non_product"] = [compliance.non_product(t) for t in out["title"].fillna("").astype(str)]
    out.loc[out["non_product"] != "", "durable"] = False        # a bill-payment tile that sits at #1 for weeks is not demand
    _d = out["durable"].astype(bool)
    out.loc[_d & out["signal"].eq("• Watch"), "signal"] = "🧱 Durable"
    out.loc[_d & ~out["signal"].str.startswith("🧱"), "signal"] = out.loc[_d & ~out["signal"].str.startswith("🧱"), "signal"] + " · 🧱 durable"
    _f = out["exit_flag"].eq("falling")
    # v1.81: 'Breakout launch · 📉 falling' contradicted itself — a falling product keeps only what is still true
    for old, new in (("🚀 Breakout launch", "🆕 Recent launch"), ("📈 Sustained climber", "📈 Was climbing"),
                     ("⚡ Sudden spike (verify)", "⚡ Spiked")):
        _m = _f & out["signal"].str.startswith(old)
        out.loc[_m, "signal"] = out.loc[_m, "signal"].str.replace(old, new, n=1, regex=False)
    out.loc[_f, "signal"] = out.loc[_f, "signal"] + " · 📉 falling"
    # QUARANTINE (mirrors backtest): an unconfirmed dip is withheld from recommendations. The daily
    # run re-evaluates it automatically: price recovers → organic score released; stays down for
    # 3 snapshots (48h) → penalty applied. Never assume innocence on the day it matters.
    out["actionable"] = ~out["short_dip"].fillna(False).astype(bool)
    out["confidence"] = "low (<7 days history)" if ndays < 7 else ("medium" if ndays < 21 else "high")

    cols = ["trend_score", "signal", "confidence", "category", "category_slug", "title", "price_inr", "stock_state", "rating",
            "reviews", "reviews_per_day", "review_growth_pct", "bs_rank_today", "bs_rank_ref",
            "bs_ref_date", "rank_change", "price_change_7d_pct", "discount_status", "discount_driven", "short_dip", "actionable",
            "trend_score_unpenalized", "pct_gain", "mover_source", "mover_note", "lists_today", "days_on_list_14d",
            "first_seen", "momentum", "mover", "review_vel", "new_launch", "persistence", "breadth",
            "durable", "durable_score", "durable_days", "durable_window", "median_rank", "durable_note",
            "exit_flag", "exit_note", "non_product"]
    out = out.reset_index().rename(columns={"index": "asin"})
    out["url"] = "https://www.amazon.in/dp/" + out["asin"]
    out = out[["asin"] + cols + ["url"]].sort_values("trend_score", ascending=False)
    for c in ("trend_score", "trend_score_unpenalized", "reviews_per_day", "review_growth_pct", "momentum", "mover",
              "review_vel", "new_launch", "persistence", "breadth", "durable_score", "median_rank"):
        out[c] = pd.to_numeric(out[c], errors="coerce").round(2)
    return out

def category_heat(signals):
    """Which categories are heating up — aggregates signals per category."""
    if signals.empty:
        return pd.DataFrame()
    g = signals.groupby("category").agg(
        items=("asin", "count"),
        avg_score=("trend_score", "mean"),
        top10_score=("trend_score", lambda s: s.nlargest(10).mean()),
        movers=("mover", lambda s: int((s > 0).sum())),
        new_launches_selling=("new_launch", lambda s: int((s >= 1).sum())),
        median_price=("price_inr", "median"),
    ).round(2).sort_values("top10_score", ascending=False).reset_index()
    return g

# ══════════════════════════════════════════════════════════════════════
# STORAGE — Google Sheets (same as fortress) or local CSV fallback
# ══════════════════════════════════════════════════════════════════════

SHEET_PROBLEM = []   # filled when Google Sheets is configured but unusable → run continues locally


def _sheet_fix_hint(exc, email):
    msg = str(exc)
    sid = f"{GOOGLE_SHEET_ID[:6]}…{GOOGLE_SHEET_ID[-4:]}" if len(GOOGLE_SHEET_ID) > 12 else GOOGLE_SHEET_ID
    if "403" in msg or "permission" in msg.lower() or isinstance(exc, PermissionError):
        return (f"Google Sheet {sid} refused access (403). Share the sheet with {email} as Editor, and check "
                f"GOOGLE_SHEET_ID is THIS sheet's ID (the part between /d/ and /edit in its URL).")
    if "404" in msg or "not found" in msg.lower():
        return f"Google Sheet {sid} not found (404). GOOGLE_SHEET_ID is wrong or the sheet was deleted."
    if "has not been used" in msg or "disabled" in msg.lower():
        return "Google Sheets API (and Drive API) must be enabled in the service account's Cloud project."
    return f"Google Sheets error: {type(exc).__name__}: {msg[:200]}"


PICK_LINE = []          # forward-test verdict for the daily digest
SCORE_LINES = []        # v1.84: track record + claims ledger lines for the daily digest
BUDGET = [None, []]     # v1.85: [next-bet limit ₹ (None = no capital recorded), reasons] for cards and lots

PROTECTED_TABS = {"TOOL_TICKETS", "HISTORY", "PICKS", "DETAIL_HISTORY", "GTRENDS_HISTORY", "YT_HISTORY", "SOURCING_HISTORY",
                  "DISCOVERY", "AFF_POST_LOG", "ASKS", "OPPORTUNITIES", "PREDICTIONS"}   # v1.84: the claims ledger is append-only


def _retry(fn, what, tries=4, fatal=()):
    """Google Sheets calls fail transiently (429 / 5xx). Retry with backoff; re-raise `fatal` types at once."""
    for k in range(tries):
        try:
            return fn()
        except fatal:
            raise
        except Exception as exc:
            if k == tries - 1:
                raise
            wait = 8 * (k + 1)
            log(f"  Sheets {what}: {type(exc).__name__} — retry {k + 1}/{tries - 1} in {wait}s", "WARN")
            time.sleep(wait)


class Store:
    def __init__(self, sheet_id=None, local_dir=None):
        self.wb = None
        self._rows_seen = {}
        self.local_dir = local_dir or LOCAL_OUT_DIR
        sheet_id = sheet_id or GOOGLE_SHEET_ID
        if GOOGLE_CREDS_JSON and sheet_id:
            email = "(unknown — check client_email in GOOGLE_CREDS_JSON)"
            try:
                import gspread
                from google.oauth2.service_account import Credentials
                info = json.loads(GOOGLE_CREDS_JSON)
                email = info.get("client_email", email)
                creds = Credentials.from_service_account_info(info, scopes=_SCOPES)
                self.wb = gspread.authorize(creds).open_by_key(sheet_id)
                log(f"Storage: Google Sheets (as {email})")
                return
            except json.JSONDecodeError as exc:
                hint = f"GOOGLE_CREDS_JSON is not valid JSON ({exc}). Paste the whole credentials.json file."
            except Exception as exc:
                hint = _sheet_fix_hint(exc, email)
            SHEET_PROBLEM.append(hint)
            log(f"SHEETS UNAVAILABLE → {hint}", "ERR")
            log("Continuing with local files so the Amazon fetch still runs; they are uploaded as a "
                "workflow artifact named 'bazaar-radar-output'.", "WARN")
        os.makedirs(self.local_dir, exist_ok=True)
        if not SHEET_PROBLEM:
            log(f"Storage: local files in ./{LOCAL_OUT_DIR} (Google secrets not set)")

    def read(self, tab):
        if self.wb is None:
            p = os.path.join(self.local_dir, f"{tab}.csv")
            return pd.read_csv(p, dtype=str) if os.path.exists(p) else pd.DataFrame()
        import gspread
        try:
            vals = _retry(lambda: self.wb.worksheet(tab).get_all_values(), f"read {tab}",
                          fatal=(gspread.WorksheetNotFound,))
        except gspread.WorksheetNotFound:
            return pd.DataFrame()
        self._rows_seen[tab] = max(0, len(vals) - 1)
        df = pd.DataFrame(vals[1:], columns=vals[0]) if len(vals) > 1 else pd.DataFrame()
        if "asin" in df:
            df["asin"] = df["asin"].map(norm_asin)
        return df

    def update_calculator(self, signals_records, all_records=None):
        if self.wb is None:
            path = os.path.join(LOCAL_OUT_DIR, "CALCULATOR.xlsx")
            return calculator.update_xlsx(path, signals_records, today=TODAY, refresh=all_records)
        return calculator.update_gsheet(self.wb, signals_records, today=TODAY, refresh=all_records)

    LEGACY_TABS = ("AFF_ACTUALS", "COMMISSION", "SALES_ANCHORS", "SELLER_LEADS", "WAITLIST")
    _MARKERS = ("example", "yyyy-mm-dd", "type your rate", "replace")

    @classmethod
    def is_placeholder(cls, values):
        """A tab still holding only the template rows it was created with (nothing typed by you)."""
        rows = [r for r in (values or [])[1:] if any(str(x).strip() for x in r)]
        num = lambda x: re.fullmatch(r"-?\d+(\.\d+)?%?", str(x).strip().replace(",", "")) is not None
        return all(any(m in str(x).lower() for x in r for m in cls._MARKERS) and not any(num(x) for x in r) for r in rows)

    def hide_placeholder_tabs(self, tabs=None):
        """v1.81: hide the old manual tabs the bot replaced, ONLY while they still hold template rows. → names hidden."""
        if self.wb is None:
            return []
        hidden = []
        for t in tabs or self.LEGACY_TABS:
            try:
                ws = self.wb.worksheet(t)
                if ws._properties.get("hidden"):
                    continue
                if self.is_placeholder(ws.get_all_values()):
                    self.wb.batch_update({"requests": [{"updateSheetProperties": {
                        "properties": {"sheetId": ws.id, "hidden": True}, "fields": "hidden"}}]})
                    hidden.append(t)
            except Exception:
                continue
        return hidden

    def write(self, tab, df):
        if df is None or df.empty:
            log(f"  {tab}: nothing to write", "WARN"); return 0
        if self.wb is None:
            df.to_csv(os.path.join(self.local_dir, f"{tab}.csv"), index=False)
            return len(df)
        import gspread
        try:
            ws = _retry(lambda: self.wb.worksheet(tab), f"open {tab}", fatal=(gspread.WorksheetNotFound,))
        except gspread.WorksheetNotFound:
            ws = self.wb.add_worksheet(title=tab, rows=len(df) + 10, cols=len(df.columns) + 2)
        # Shrink protection: the tabs that can't be rebuilt must never lose most of their rows in one write
        # (a bad read or a bug upstream would otherwise silently erase weeks of history).
        if tab in PROTECTED_TABS:
            before = self._rows_seen.get(tab)
            if before is None:
                try:
                    before = max(0, len(ws.col_values(1)) - 1)
                except Exception:
                    before = 0
            if before >= 50 and len(df) < before * 0.5:
                msg = (f"⛔ Refused to overwrite {tab}: it has {before} rows and the new data has only {len(df)}. "
                       f"Nothing was changed. This protects your history — send the run log.")
                log(msg, "ERR")
                try:
                    send_telegram(_esc(msg))
                except Exception:
                    pass
                return 0
        values = [df.columns.tolist()] + df.astype(object).where(df.notna(), "").astype(str).values.tolist()
        # Write FIRST, trim leftovers AFTER. (Old order was clear → write: a failed write left the tab empty.)
        need_r, need_c = len(values) + 5, len(df.columns) + 1
        if ws.row_count < need_r or ws.col_count < need_c:
            _retry(lambda: ws.resize(rows=max(ws.row_count, need_r), cols=max(ws.col_count, need_c)), f"resize {tab}")
        _retry(lambda: ws.update(range_name="A1", values=values, value_input_option="RAW"), f"write {tab}")  # RAW keeps 0008640378 as text
        try:
            old_r, old_c = ws.row_count, ws.col_count
            if old_r > len(values):
                ws.batch_clear([f"A{len(values) + 1}:{gspread.utils.rowcol_to_a1(old_r, max(old_c, need_c))}"])
            if old_c > len(df.columns):
                ws.batch_clear([f"{gspread.utils.rowcol_to_a1(1, len(df.columns) + 1)}:{gspread.utils.rowcol_to_a1(len(values), old_c)}"])
        except Exception as exc:
            log(f"  {tab}: written, but clearing old leftover cells failed ({type(exc).__name__}) — will retry next run", "WARN")
        self._rows_seen[tab] = len(df)
        return len(df)

# ══════════════════════════════════════════════════════════════════════
# MAIN
# ══════════════════════════════════════════════════════════════════════

def enrich_signals(signals, det, dh):
    """Join product-page fields; add 'bought past month' growth from DETAIL_HISTORY."""
    keep = ["asin", "mrp_inr", "discount_pct", "bought_past_month_min", "seller_offers", "seller_source",
            "coupon", "limited_deal", "bank_offer", "fulfilled_by_amazon", "cod_available"]
    out = signals.drop(columns=[c for c in keep[1:] if c in signals.columns]).merge(
        det[[c for c in keep if c in det.columns]], on="asin", how="left")
    h = dh.copy()
    h["bought_past_month_min"] = pd.to_numeric(h.get("bought_past_month_min"), errors="coerce")
    h = h.dropna(subset=["bought_past_month_min"]).sort_values("date")
    if not h.empty:
        g = h.groupby("asin")["bought_past_month_min"].agg(["first", "last"])
        out = out.merge((g["last"] - g["first"]).rename("bought_growth").reset_index(), on="asin", how="left")
    # Saturated: many sellers on one listing → price war risk for a new entrant
    out["crowded_listing"] = pd.to_numeric(out.get("seller_offers"), errors="coerce") >= 10
    return out

def main_states():
    """Weekly job: state-level search interest only. Isolated so its failures and
    rate limits never touch the daily Amazon run."""
    log(f"📍 BAZAAR RADAR — state interest (weekly) · {TODAY}")
    store = Store()
    if SHEET_PROBLEM:
        send_telegram(f"📍 Bazaar Radar states — ⚠️ {_esc(SHEET_PROBLEM[0])}")
    kws = list(dict.fromkeys(product_keywords(store.read("TREND_SIGNALS")) + SEED_KEYWORDS))
    log(f"State keywords: {', '.join(kws)}")
    st = pd.DataFrame(fetch_state_interest(kws))
    if st.empty:
        log("No state data (Google rate-limited or pytrends missing)", "WARN")
        send_telegram(f"📍 Bazaar Radar states — no data this week. {_actions_url()}")
        return
    store.write("GTRENDS_STATES", st)
    summ = state_summary(st)
    store.write("STATE_SUMMARY", summ)
    send_telegram(states_message(st, summ, TODAY))


def states_message(st, summ, today):
    """Plain-language weekly states message: per keyword, where it's searched most and where it's growing."""
    lines = [f"📍 <b>Where people are searching</b> — week of {_esc(today)}",
             "<i>Which states search Google most for each of your keywords (share of that state's searches — "
             "not number of buyers, not sales). Useful only for choosing ad target states.</i>", ""]
    d = st[~st["low_signal"].astype(str).str.lower().isin(["true"])].copy()
    d["rank_3m"] = pd.to_numeric(d["rank_3m"], errors="coerce")
    d["rank_change"] = pd.to_numeric(d["rank_change"], errors="coerce")
    for kw, g in d.groupby("keyword", sort=False):
        most = g.sort_values("rank_3m").head(3)["state"].tolist()
        rising = g[g["rank_change"] >= 3].sort_values("rank_change", ascending=False).head(2)["state"].tolist()
        lines.append(f"• <b>{_esc(kw)}</b> — most: {_esc(', '.join(most)) or '—'}"
                     + (f" · growing: {_esc(', '.join(rising))}" if rising else ""))
    if summ is not None and not summ.empty:
        top = summ.head(3)["state"].tolist()
        lines += ["", f"Overall strongest interest: {_esc(', '.join(top))}."]
    return "\n".join(lines)


def main_affiliate():
    """Weekly: choose picks, record same-category random baselines, draft the channel post."""
    global TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN
    log(f"🔍 BAZAAR RADAR — affiliate picks · {TODAY}")
    store = Store()
    hist = store.read(SHEET_HISTORY)
    n_days = hist["date"].nunique() if not hist.empty else 0
    if n_days < BR_AFF_MIN_DAYS:
        msg = f"🔍 Affiliate picks: {n_days}/{BR_AFF_MIN_DAYS} days of history — no picks yet (day-1 scores are ties)."
        log(msg); send_telegram(_esc(msg)); return
    for c in ("rank",):
        hist[c] = pd.to_numeric(hist[c], errors="coerce")
    sig = store.read("TREND_SIGNALS")
    last = hist["date"].max()
    if AFFILIATE_GROUPS.strip():
        return _affiliate_groups(store, hist, sig, last)
    trk = store.read("PICKS")
    public_target = bool(AFFILIATE_CHAT_ID) and AFFILIATE_CHAT_ID.strip() != str(TELEGRAM_CHAT_ID).strip()
    if not trk.empty and (trk["pick_date"] == last).any():
        # picks for this data date exist (forward test must not be re-drawn). If they never reached the
        # public chat (e.g. chat id/tag were added after the first run), post them now — once.
        if not public_target or _public_done(store, last, AFFILIATE_CHAT_ID):
            msg = (f"🔍 Picks for {last} were already made" + (" and posted to the channel" if public_target else
                   " (draft only — AFFILIATE_CHAT_ID not set)") + ". New picks come after the next daily fetch.")
            log(msg); send_telegram(_esc(msg)); return
        chosen = _recorded_picks(trk, sig, last)
        send_telegram(f"🔁 Picks for {last} were only drafted before — posting them to the channel now (with your tag).")
    else:
        rejected = []
        chosen = select_mixed(sig, hist, last, BR_AFF_TOP_N, rejected)
        _report_rejected(rejected)
        if chosen.empty:
            send_telegram("🔍 Affiliate picks: no eligible products this week."); return
        rows = picks.make_rows(chosen, hist, last)
        trk = pd.concat([trk, rows.astype(str)], ignore_index=True) if not trk.empty else rows
        store.write("PICKS", trk)
    _trk_u = picks.update_tracking(trk, hist) if not trk.empty else trk
    line = picks.momentum_verdict(_trk_u) if not trk.empty else ""
    msgs = picks.post_messages(chosen, hist, AFFILIATE_TAG, last, cat_names=CATEGORIES,
                               week_label=f"week of {last}")
    store.write("AFFILIATE_POST", pd.DataFrame({"message": msgs}))
    public_ok = bool(AFFILIATE_CHAT_ID) and AFFILIATE_CHAT_ID.strip() != str(TELEGRAM_CHAT_ID).strip()
    if AFFILIATE_CHAT_ID and not public_ok:
        send_telegram("⚠️ AFFILIATE_CHAT_ID is the SAME as TELEGRAM_CHAT_ID. Nothing was posted publicly — "
                      "the admin chat receives errors, margins and sourcing data, so the public channel must be a "
                      "different chat. Showing a draft instead.")
    if public_ok:
        own, TELEGRAM_CHAT_ID = TELEGRAM_CHAT_ID, AFFILIATE_CHAT_ID
        own_tok, TELEGRAM_BOT_TOKEN = TELEGRAM_BOT_TOKEN, AFFILIATE_BOT_TOKEN or TELEGRAM_BOT_TOKEN
        try:
            for m in msgs:                      # one message per product, like deal channels
                send_telegram(m)
                time.sleep(AFFILIATE_POST_GAP_SEC)   # stay well under Telegram's channel rate limit
        finally:
            TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN = own, own_tok
        _mark_public(store, last, AFFILIATE_CHAT_ID, len(chosen))
        send_telegram(f"🔍 Posted {len(chosen)} picks to the channel in {len(msgs)} message(s). {_esc(line)}")
    else:
        send_telegram("🔍 <b>DRAFT</b> — set AFFILIATE_CHAT_ID to auto-post. Preview of the channel messages:")
        for m in msgs:
            send_telegram(m)
        if line:
            send_telegram(_esc(line))
    # ── share kit for X + WhatsApp (admin chat only) and optional paid X auto-posting
    kit = picks.share_kit(chosen, hist, AFFILIATE_TAG, last, cat_names=CATEGORIES)
    store.write("SHARE_KIT", pd.DataFrame(kit))
    x_auto = all(X_CREDS.values())
    send_telegram("📣 <b>Share kit</b> — tap to open X / WhatsApp with the post pre-written, then pick your "
                  "community or channel." + (" (X is auto-posted this week.)" if x_auto else ""))
    for i, k in enumerate(kit, 1):
        send_telegram(picks.kit_message(i, k))
    if x_auto:
        res = picks.post_to_x(kit, X_CREDS, X_MAX_POSTS_PER_RUN)
        ok_n = sum(1 for _, t in res if t and not t.startswith("ERROR"))
        errs = [t for _, t in res if t.startswith("ERROR")]
        send_telegram(f"𝕏 Auto-posted {ok_n}/{len(res)} (cap {X_MAX_POSTS_PER_RUN}/week)."
                      + (f"\n⚠️ {_esc(errs[0])}" if errs else ""))
    if not AFFILIATE_TAG:
        send_telegram("⚠️ AFFILIATE_TAG not set — links carry no Associates tag, so they earn nothing.")


def _recorded_picks(trk, sig, last):
    """Picks already recorded for `last`, rebuilt as rows for post_messages (current tag is applied at post time)."""
    rec = trk[(trk["pick_date"] == last) & (trk["role"] == "pick")]
    base = sig.drop_duplicates("asin").set_index("asin") if not sig.empty else pd.DataFrame()
    rows = []
    for r in rec.to_dict("records"):
        extra = base.loc[r["asin"]].to_dict() if r["asin"] in base.index else {}
        rows.append({**extra, **{k: v for k, v in r.items() if k in ("asin", "title", "category_slug", "trend_score", "arm")}})
    return pd.DataFrame(rows)


def _public_done(store, last, chat):
    pp = store.read("PUBLIC_POSTS")
    return (not pp.empty) and ((pp["pick_date"] == last) & (pp["chat"].astype(str) == str(chat))).any()


def _mark_public(store, last, chat, n):
    pp = store.read("PUBLIC_POSTS")
    row = pd.DataFrame([{"pick_date": last, "chat": str(chat), "posted_at": NOW_IST.strftime("%Y-%m-%d %H:%M"), "items": n}])
    store.write("PUBLIC_POSTS", pd.concat([pp, row], ignore_index=True) if not pp.empty else row)


def select_public(sub, hist, last, n, rejected, max_per_cat=None):
    """Picks for a PUBLIC post: the signal filters (picks.select_picks) plus the own-history check, so the line printed
    under each product ('Climbed #38 → #4') can never contradict the 'rising' claim."""
    kw = {"max_per_cat": max_per_cat} if max_per_cat else {}
    ch = picks.select_picks(sub, n=n * 2, today=TODAY, rejected=rejected, **kw)
    return picks.drop_holders(ch, hist, last, rejected).head(n)


def _cap_trim(df, counts, cap, n):
    out = []
    for _, r in df.iterrows():
        c = r.get("category_slug") or r.get("category")
        if counts.get(c, 0) >= cap:
            continue
        counts[c] = counts.get(c, 0) + 1
        out.append(r)
        if len(out) >= n:
            break
    return pd.DataFrame(out)


def select_mixed(sub, hist, last, n, rejected, max_per_cat=None, share=None):
    """v1.51 public picks from TWO arms, so the forward test can tell which one deserves the slots:
      durable   on the lists most of the last 14 days, not falling (post claim: 'on the list N of the last M days')
      momentum  climbed ≥10 places (the v1.4x logic, now also dropping anything that is falling)
    `share` (BR_DURABLE_SHARE, default 2/3) of the n slots go to durable; either arm tops up the other if it runs short.
    Durable and momentum picks are interleaved 2:1 so both appear all day. Every row carries its `arm`."""
    share = BR_DURABLE_SHARE if share is None else share
    cap = max_per_cat or picks.MAX_PER_CATEGORY
    n_d = int(round(n * share))
    dur = picks.select_durable(sub, n=n_d, max_per_cat=cap, today=TODAY, rejected=rejected) if n_d else pd.DataFrame()
    counts = {}
    for _, r in (dur.iterrows() if len(dur) else []):
        c = r.get("category_slug") or r.get("category")
        counts[c] = counts.get(c, 0) + 1
    used = set(dur["asin"]) if len(dur) else set()
    n_m = n - len(dur)
    mom = pd.DataFrame()
    if n_m > 0:
        cand = select_public(sub[~sub["asin"].isin(used)], hist, last, n_m * 2, rejected, max_per_cat=cap)
        mom = _cap_trim(cand, counts, cap, n_m) if len(cand) else pd.DataFrame()
        used |= set(mom["asin"]) if len(mom) else set()
    short = n - len(dur) - len(mom)
    if short > 0 and share < 1.0 and len(dur) >= n_d:         # momentum ran dry → durable tops up
        more = picks.select_durable(sub[~sub["asin"].isin(used)], n=short * 2, max_per_cat=cap, today=TODAY, rejected=[])
        more = _cap_trim(more, counts, cap, short) if len(more) else more
        if len(more):
            dur = pd.concat([dur, more], ignore_index=True) if len(dur) else more
    d_rows = [r for _, r in dur.iterrows()] if len(dur) else []
    m_rows = [r for _, r in mom.iterrows()] if len(mom) else []
    out, i, j = [], 0, 0
    while i < len(d_rows) or j < len(m_rows):
        for _ in range(2):
            if i < len(d_rows):
                out.append(d_rows[i]); i += 1
        if j < len(m_rows):
            out.append(m_rows[j]); j += 1
    return pd.DataFrame(out).reset_index(drop=True) if out else pd.DataFrame()


def calc_feed(act, top_n, durable_n):
    """Which actionable signals are appended to the CALCULATOR today: durable resellable products first (up to
    `durable_n` of the `top_n` slots), then the highest trend scores. Falling products are never added as new rows —
    a quote takes days and the product may be gone by then. (Rows already in the sheet are refreshed regardless.)"""
    if act is None or len(act) == 0:
        return act
    a = act.copy()
    if "exit_flag" in a:
        a = a[a["exit_flag"].fillna("").astype(str) != "falling"]
    if durable_n <= 0 or "durable" not in a:
        return a.head(top_n)
    seas = a["seasonal"].astype(str).str.startswith("SEASONAL") if "seasonal" in a else pd.Series(False, index=a.index)
    dur = a[a["durable"].astype(str).str.lower().isin(["true", "1"]) & ~seas]
    if "durable_score" in dur:
        dur = dur.sort_values("durable_score", key=lambda x: pd.to_numeric(x, errors="coerce"), ascending=False)
    dur = dur.head(durable_n)
    return pd.concat([dur, a[~a["asin"].isin(dur["asin"])]]).head(top_n)


def _report_rejected(rejected, top=8):
    """Admin only: high-scoring products the pick filters dropped, and why (seasonal timing, explosives)."""
    seen, lines = set(), []
    for t, why in rejected:
        if t in seen:
            continue
        seen.add(t); lines.append(f"• {_esc(str(t)[:55])} — {_esc(why)}")
    if lines:
        send_telegram("🚫 <b>Not picked</b> (would have scored high):\n" + "\n".join(lines[:top]))


def _affiliate_groups(store, hist, sig, last):
    """One public group per category set: each group gets picks ONLY from its own categories."""
    global TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN
    groups, problems, unrouted = parse_affiliate_groups(AFFILIATE_GROUPS, CATEGORIES, TELEGRAM_CHAT_ID)
    for p in problems:
        send_telegram("⚠️ AFFILIATE_GROUPS: " + _esc(p))
    if not groups:
        send_telegram("⚠️ AFFILIATE_GROUPS has no valid group — nothing posted."); return
    trk = store.read("PICKS")
    already = not trk.empty and (trk["pick_date"] == last).any()
    if already:
        groups = [g for g in groups if not _public_done(store, last, g["chat"])]
        if not groups:
            send_telegram(f"🔍 Picks for {last} were already posted to every group. New picks come after the next daily fetch.")
            return
        sig = _recorded_picks(trk, sig, last)
        send_telegram(f"🔁 Posting {last}'s recorded picks to groups that haven't had them: "
                      + _esc(", ".join(g["name"] for g in groups)))
    slug = sig.get("category_slug", sig.get("category")).astype(str)
    per_group, all_chosen, rejected = [], [], []
    for g in groups:
        ch = select_mixed(sig[slug.isin(g["cats"])], hist, last, BR_AFF_TOP_N_GROUP, rejected)
        per_group.append((g, ch))
        if not ch.empty:
            all_chosen.append(ch)
    _report_rejected(rejected)
    if not all_chosen:
        send_telegram("🔍 Affiliate picks: no eligible products in any group this week."); return
    chosen = pd.concat(all_chosen, ignore_index=True)
    if not already:
        rows = picks.make_rows(chosen, hist, last)       # one forward test across all groups
        trk = pd.concat([trk, rows.astype(str)], ignore_index=True) if not trk.empty else rows
        store.write("PICKS", trk)
    _trk_u = picks.update_tracking(trk, hist) if not trk.empty else trk
    line = picks.momentum_verdict(_trk_u) if not trk.empty else ""
    report, saved = [], []
    for g, ch in per_group:
        if ch.empty:
            report.append(f"• {_esc(g['name'])}: no eligible picks"); continue
        msgs = picks.post_messages(ch, hist, AFFILIATE_TAG, last, cat_names=CATEGORIES,
                                   week_label=f"{g['name']} · week of {last}")
        saved += [{"group": g["name"], "message": m} for m in msgs]
        own, TELEGRAM_CHAT_ID = TELEGRAM_CHAT_ID, g["chat"]
        own_tok, TELEGRAM_BOT_TOKEN = TELEGRAM_BOT_TOKEN, AFFILIATE_BOT_TOKEN or TELEGRAM_BOT_TOKEN
        try:
            for m in msgs:
                send_telegram(m); time.sleep(AFFILIATE_POST_GAP_SEC)
        finally:
            TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN = own, own_tok
        _mark_public(store, last, g["chat"], len(ch))
        report.append(f"• {_esc(g['name'])}: {len(ch)} picks")
    store.write("AFFILIATE_POST", pd.DataFrame(saved))
    send_telegram("🔍 <b>Group posts</b>\n" + "\n".join(report)
                  + (f"\nNot in any group (not posted): {_esc(', '.join(unrouted))}" if unrouted else "")
                  + (f"\n{_esc(line)}" if line else ""))
    kit = picks.share_kit(chosen, hist, AFFILIATE_TAG, last, cat_names=CATEGORIES)
    store.write("SHARE_KIT", pd.DataFrame(kit))
    send_telegram("📣 <b>Share kit</b> — tap to open X / WhatsApp with the post pre-written.")
    for i, k in enumerate(kit, 1):
        send_telegram(picks.kit_message(i, k))
    if not AFFILIATE_TAG:
        send_telegram("⚠️ AFFILIATE_TAG not set — links carry no Associates tag, so they earn nothing.")


def send_telegram_document(path, caption="", ctype=None):
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        return
    ctype = ctype or ("text/markdown" if str(path).endswith(".md") else "text/html")
    try:
        with open(path, "rb") as fh:
            blob = fh.read()
        r = _tg_post(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendDocument",
                     data={"chat_id": TELEGRAM_CHAT_ID, "caption": caption[:1000]},
                     files={"document": (os.path.basename(path), blob, ctype)}, timeout=60)
        if r.status_code != 200:
            log(f"Telegram document HTTP {r.status_code}: {r.text[:200]}", "WARN")
    except Exception as exc:
        log_tb("Telegram document", exc)


def main_brief():
    """Weekly B2B sample brief → HTML file to the ADMIN chat (you forward it to sellers yourself)."""
    log(f"📰 BAZAAR RADAR — weekly brief · {TODAY}")
    store = Store()
    hist = store.read(SHEET_HISTORY)
    if hist.empty or hist["date"].nunique() < BR_AFF_MIN_DAYS:
        send_telegram(f"📰 Brief: {hist['date'].nunique() if not hist.empty else 0}/{BR_AFF_MIN_DAYS} days of history — skipped.")
        return
    last = hist["date"].max()
    sig, heat, trk = store.read("TREND_SIGNALS"), store.read("CATEGORY_HEAT"), store.read("PICKS")
    line, weeks = "", 0
    if not trk.empty:
        trk = picks.update_tracking(trk, hist)
        line = picks.momentum_verdict(trk)
        weeks = trk["pick_date"].nunique()
    disc = store.read("DISCOVERY")
    early = []
    if not disc.empty and "status" in disc:
        d = disc[(disc["date"] == disc["date"].max()) & (disc["status"] == "2+ sources")
                 & (disc.get("lane", pd.Series(["products"] * len(disc), index=disc.index)).fillna("products") == "products")
                 & ~disc["sources"].astype(str).str.contains("amazon_list")]
        early = [(r["name"] or r["product_id"], str(r["sources"]).replace(",", " + ")) for _, r in d.iterrows()]
    ready = []
    if not sig.empty and "stock_gate" in sig:
        rr = sig[sig["stock_gate"].astype(str).str.contains("STOCK-READY")]
        ready = [(r["title"], r["stock_gate"]) for _, r in rr.iterrows()]
    # stock-ready list is YOUR edge — admin only, not in the brief sellers receive
    try:
        _fader = durable.fader_line(durable.fader_rates(hist))
    except Exception as exc:
        log_tb("fader rates", exc); _fader = ""
    page, text = brief.build(sig, heat, line, hist, last, picks, CATEGORIES, weeks, early=early, ready=None, fader=_fader)
    if ready:
        send_telegram("🔒 <b>Stock-ready (admin only — not in the seller brief)</b>\n"
                      + "\n".join(f"• {_esc(str(t)[:70])}" for t, _ in ready[:10]))
    os.makedirs(LOCAL_OUT_DIR, exist_ok=True)
    path = os.path.join(LOCAL_OUT_DIR, f"trend_brief_{last}.html")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(page)
    send_telegram_document(path, "📰 Weekly brief (sample for sellers). Forward it to sellers yourself and log each one "
                                 "in the SELLER_LEADS tab (date_sent, replied yes/no, price they'd pay). The B2B lane "
                                 "is ready when ≥10 sent, ≥3 yes.")
    if store.read("SELLER_LEADS").empty:
        ensure_input_tabs(store)
    log(f"Brief written → {path}")


def main_sourcing():
    """After the daily run: IndiaMART price discovery for calculator rows still waiting for a quote.
    Fills INDICATIVE columns only — never your quote cell."""
    log(f"🏭 BAZAAR RADAR — IndiaMART sourcing estimates · {TODAY}")
    store = Store()
    rows = (calculator.read_xlsx(os.path.join(LOCAL_OUT_DIR, "CALCULATOR.xlsx")) if store.wb is None
            else calculator.read_gsheet(store.wb))
    hist = store.read("SOURCING_HISTORY")
    recent = set()
    if not hist.empty and "date" in hist:
        cutoff = (pd.Timestamp(TODAY) - timedelta(days=BR_SOURCING_RECHECK)).strftime("%Y-%m-%d")
        recent = set(hist.loc[hist["date"] >= cutoff, "asin"])
    import workbook_tabs
    quoted = workbook_tabs.quoted_asins(store.wb, os.path.join(LOCAL_OUT_DIR, "CALCULATOR.xlsx"))
    import season
    todo = [r for r in rows if r.get("asin") and not calculator.has_quote(r, quoted) and r["asin"] not in recent
            and season.window(r.get("seasonal", ""), TODAY)["stock_ok"]
            and "EXPLOSIVES" not in str(r.get("compliance", ""))]
    # v1.50: don't spend IndiaMART searches on products a reseller can't source (brands, cosmetics/food, hazmat).
    # 36 of 60 rows in week 3 scored relevance 0.0 — they were all of this kind.
    _before = len(todo)
    _drop = {}
    _keep = []
    for r in todo:
        c = resell_gate.check(r.get("product", ""), r.get("category", ""))
        if c["ok"]:
            _keep.append(r)
        else:
            _drop[c["kind"]] = _drop.get(c["kind"], 0) + 1
    todo = _keep
    if _drop:
        log(f"Sourcing: skipped {_before - len(todo)} calculator rows that are not resellable "
            f"({', '.join(f'{v} {k}' for k, v in _drop.items())}) — affiliate-only")
    # seasonal and quarantined rows last — least likely to be bought
    # v1.51: falling products last, durable (🧱) ahead of pure momentum
    todo.sort(key=lambda r: (str(r.get("seasonal", "")).startswith("SEASONAL"),
                             "Quarantined" in str(r.get("signal", "")), "📉" in str(r.get("signal", "")),
                             "🧱" not in str(r.get("signal", "")), -calculator._num(r.get("trend_score"))))
    todo = todo[:BR_SOURCING_TOP_N]
    log(f"Calculator rows: {len(rows)} · waiting for a quote & not checked in {BR_SOURCING_RECHECK}d: {len(todo)}")
    try:                                         # v1.82: custom-radar families (generic words), keyed R1|keyword
        rrows = custom_radar.sourcing_rows(affiliate_store(store).read("CUSTOM_RADARS"), _radar_signals(store),
                                           recent, int(os.environ.get("RADAR_SOURCING_PER", "5")))
    except Exception as exc:
        log_tb("custom radar sourcing", exc)
        rrows = []
    if rrows:
        log(f"Custom radars: {len(rrows)} families to price on IndiaMART")
    try:                                         # v1.83: families of events in their stock window, keyed S|event|family
        srows = season_buy.sourcing_rows(TODAY, recent, int(os.environ.get("SEASON_SOURCING_PER", "4")))
    except Exception as exc:
        log_tb("season sourcing", exc)
        srows = []
    if srows:
        log(f"Stock-now calendar: {len(srows)} families to price on IndiaMART")
    todo = rrows + srows + todo
    if not todo:
        send_telegram(f"🏭 Bazaar Radar sourcing — nothing to check today ({len(rows)} calculator rows"
                      + (f"; {_before - len(todo)} skipped as brand/formulated/hazmat" if _before - len(todo) else "") + ").")
        return
    sess_box, details, updates, summary, blocked = [new_session()], [], [], [], 0
    for r in todo:
        q = sourcing.make_query(r.get("product", ""), r.get("search_words", ""))
        if not q:
            continue
        url = sourcing.search_url(q)
        html = fetch_html(sess_box, url, retries=2)
        if html is None:
            blocked += 1
            continue
        try:
            listings = sourcing.parse_search(html)
        except Exception as exc:                     # a layout surprise on one page skips that product only
            log_tb(f"IndiaMART parse {r['asin']}", exc)
            _dump_debug(html, "indiamart_" + re.sub(r"[^A-Za-z0-9_-]", "_", str(r["asin"])), "search", 1)
            continue
        if not listings:
            _dump_debug(html, "indiamart_" + re.sub(r"[^A-Za-z0-9_-]", "_", str(r["asin"])), "search", 1)
        est = sourcing.estimate(q, listings, amazon_price=calculator._num(r.get("price")) or None)
        fq = sourcing.fallback_query(q) if not est["ind_cost"] and not r.get("search_words") else ""
        if fq:                                            # long titles over-filter → retry with 2 words
            h2 = fetch_html(sess_box, sourcing.search_url(fq), retries=1)
            if h2:
                l2 = sourcing.parse_search(h2)
                e2 = sourcing.estimate(fq, l2, amazon_price=calculator._num(r.get("price")) or None)
                if e2["ind_cost"]:
                    q, url, listings, est = fq, sourcing.search_url(fq), l2, {**e2, "confidence": e2["confidence"] + " (short query)"}
                else:
                    est["listings_seen"] = max(est["listings_seen"], e2["listings_seen"])
        for d in est["detail"]:
            details.append({"date": TODAY, "asin": r["asin"], "query": q, **{k: d.get(k, "") for k in
                            ("title", "price", "unit", "per_piece", "unit_note", "relevance", "kept",
                             "moq", "supplier", "city", "url")}})
        rng = f"{est['ind_low']:,.0f}–{est['ind_high']:,.0f}" if est["ind_cost"] else ""
        updates.append({"asin": r["asin"], "_sourcing_update": True, "ind_cost": est["ind_cost"] or "",
                        "ind_range": rng, "ind_matches": f"{est['matches']} / {est['suppliers']} (of {est['listings_seen']} seen)",
                        "ind_conf": est["confidence"], "ind_url": url})
        summary.append((r, est))
        log(f"  {r['asin']} '{q}': {est['matches']} comparable of {est['listings_seen']} → "
            f"{est['ind_cost'] if est['ind_cost'] else '—'} ({est['confidence']})")
    if blocked:
        log(f"IndiaMART: {blocked}/{len(todo)} searches blocked", "WARN")
    if details:
        store.write("SOURCING", pd.DataFrame(details))
    sh = pd.DataFrame([{"date": TODAY, "asin": u["asin"], "ind_cost": u["ind_cost"], "conf": u["ind_conf"]}
                       for u in updates])
    if not sh.empty:
        sh = pd.concat([hist.astype(str), sh.astype(str)], ignore_index=True) if not hist.empty else sh
        store.write("SOURCING_HISTORY", sh)
    cupd = [u for u in updates if "|" not in str(u["asin"])]          # radar families never touch the calculator
    if cupd:
        store.update_calculator([], cupd)
    found = [(r, e) for r, e in summary if e["ind_cost"]]
    seen0 = sum(1 for _, e in summary if e["listings_seen"] == 0)
    diag = ""
    if summary and not found:
        diag = ("\n⚠️ <b>Diagnosis:</b> " +
                (f"IndiaMART returned NO listings for {seen0}/{len(summary)} searches → blocked or page layout "
                 "changed (parser). Open the run's artifact → debug/indiamart_*.html and send it to fix the parser."
                 if seen0 >= len(summary) * 0.8 else
                 "listings were found but none matched the product → open the SOURCING tab (relevance / unit_note) "
                 "and type 2–3 generic words in 'IndiaMART search words' for the products you care about."))
    lines = [f"🏭 <b>IndiaMART estimates</b> — {TODAY}",
             f"Searched {len(summary)} · estimates {len(found)} · blocked {blocked} · zero-listing pages {seen0}" + diag,
             "<i>Listed prices, not quotes. Open the search, confirm product & unit, then request quotes.</i>"]
    for r, e in sorted(found, key=lambda x: calculator._num(x[0].get("price")) / max(x[1]["ind_cost"], 1),
                       reverse=True)[:8]:
        price = calculator._num(r.get("price"))
        odd = price and (e["ind_cost"] < 0.1 * price or e["ind_cost"] > price)
        lines.append(f"• {_esc(str(r.get('product', ''))[:55])}\n  Amazon ₹{price:,.0f} · IndiaMART ~₹{e['ind_cost']:,.0f} "
                     f"({_esc(e['confidence'])}) · <a href=\"{sourcing.search_url(e['query'])}\">search</a>"
                     + (" · ⚠️ check the unit (per kg / dozen / carton?) or that it is the same product" if odd else ""))
    send_telegram("\n".join(lines))
    if SHEET_PROBLEM:
        sys.exit(3)


# ══════════════════════════════════════════════════════════════════════
# v1.27 DRIP POSTING — daily pool, posted in small batches 9 am–9 pm IST
# ══════════════════════════════════════════════════════════════════════
def affiliate_store(main_store):
    """Affiliate tabs live in their own Google Sheet when AFFILIATE_SHEET_ID is set."""
    if AFFILIATE_SHEET_ID and AFFILIATE_SHEET_ID != GOOGLE_SHEET_ID:
        st = Store(AFFILIATE_SHEET_ID, local_dir=os.path.join(LOCAL_OUT_DIR, "affiliate"))
        if st.wb is not None or not GOOGLE_CREDS_JSON:
            return st
        send_telegram("⚠️ AFFILIATE_SHEET_ID set but that sheet can't be opened — share it with the service "
                      "account (Editor). Using the main sheet for now.")
    return main_store


def drip_targets():
    """→ [(name, chat, cats or None)]"""
    if AFFILIATE_GROUPS.strip():
        groups, problems, _ = parse_affiliate_groups(AFFILIATE_GROUPS, CATEGORIES, TELEGRAM_CHAT_ID)
        for p in problems:
            log("AFFILIATE_GROUPS: " + p, "WARN")
        return [(g["name"], g["chat"], g["cats"]) for g in groups]
    if AFFILIATE_CHAT_ID and AFFILIATE_CHAT_ID.strip() != str(TELEGRAM_CHAT_ID).strip():
        return [("Channel", AFFILIATE_CHAT_ID.strip(), None)]
    return []


def recently_posted(astore, days=NO_REPEAT_DAYS):
    log_df = astore.read("AFF_POST_LOG")
    if log_df.empty or "asin" not in log_df:
        return set()
    cutoff = (NOW_IST - timedelta(days=days)).strftime("%Y-%m-%d")
    return set(log_df.loc[log_df["posted_at"].astype(str).str[:10] >= cutoff, "asin"])


def build_pool(store, astore, hist, sig, last, targets):
    """Pick once per data day: in stock, rising, in season, not posted in the last week. Records the
    forward test (PICKS) once. → pool DataFrame (also written to AFF_POOL)."""
    seen = recently_posted(astore)
    sig2 = sig[~sig["asin"].isin(seen)] if seen else sig
    slug = sig2.get("category_slug", sig2.get("category")).astype(str)
    rejected, rows, chosen_all = [], [], []
    for name, chat, cats in targets:
        sub = sig2[slug.isin(cats)] if cats else sig2
        ch = select_mixed(sub, hist, last, BR_POOL_PER_GROUP if cats else BR_POOL_SIZE, rejected, max_per_cat=3)
        for i, (_, p) in enumerate(ch.iterrows(), 1):
            rows.append({"date": last, "group": name, "chat": chat, "order": i, "asin": p["asin"],
                         "title": str(p["title"])[:150], "category_slug": p.get("category_slug", ""),
                         "seasonal": p.get("seasonal", ""), "price_inr": p.get("price_inr", ""),
                         "trend_score": p.get("trend_score", ""), "arm": p.get("arm", "momentum"),
                         "durable_days": p.get("durable_days", ""), "durable_window": p.get("durable_window", ""),
                         "median_rank": p.get("median_rank", ""), "status": "pending", "posted_at": ""})
        if not ch.empty:
            chosen_all.append(ch)
    _report_rejected(rejected)
    pool = pd.DataFrame(rows)
    if pool.empty:
        if NOW_IST.hour <= min(DRIP_SLOTS_IST) + 1:            # say it once in the morning, not every 2 hours
            send_telegram(f"🗓 No eligible picks for today's post pool ({last}).")
        return pool
    trk = store.read("PICKS")
    if trk.empty or not (trk["pick_date"] == last).any():
        chosen = pd.concat(chosen_all, ignore_index=True).drop_duplicates("asin")
        rows_t = picks.make_rows(chosen, hist, last)
        store.write("PICKS", pd.concat([trk, rows_t.astype(str)], ignore_index=True) if not trk.empty else rows_t)
    old = astore.read("AFF_POOL")
    if not old.empty:
        cutoff = (pd.Timestamp(last) - timedelta(days=14)).strftime("%Y-%m-%d")
        old = old[(old["date"] != last) & (old["date"] >= cutoff)]
    astore.write("AFF_POOL", pd.concat([old, pool.astype(str)], ignore_index=True) if not old.empty else pool.astype(str))
    T, gl = aff_tags.Tags(AFFILIATE_TAG), growth_links(astore)          # v1.60: own tracking ID per channel + share footer
    kit = picks.share_kit(pool.drop_duplicates("asin"), hist, T.for_pick("x"), last, cat_names=CATEGORIES,
                          wa_tag=T.for_pick("whatsapp"))
    astore.write("SHARE_KIT", pd.DataFrame(kit))
    wa_txt, wa_url = picks.wa_bundle(pool.drop_duplicates("asin"), hist, T.for_pick("whatsapp"), last, cat_names=CATEGORIES,
                                     label=NOW_IST.strftime("%d %b"), footer=content_agent.wa_footer(gl, WA_CHANNEL_URL))
    send_telegram(f"📲 <b>WhatsApp post of the day</b> — <a href=\"{_esc(wa_url)}\">tap here</a>, choose your channel, send. "
                  "(On a computer: copy the text below into the channel.)")
    send_telegram(_esc(wa_txt))
    hours = ", ".join(f"{h}:00" for h in DRIP_SLOTS_IST)
    send_telegram(f"🗓 <b>Today's post pool</b> ({last}): {len(pool)} picks · posting at {hours} IST\n"
                  + "\n".join(f"{r['order']}. {'🧱' if r.get('arm') == 'durable' else '📈'} {_esc(r['title'][:60])}"
                               + (f" → {_esc(r['group'])}" if len(targets) > 1 else "") for r in rows[:15])
                  + "\n🧱 durable (on the list most days) · 📈 momentum (climbing)")
    return pool


def slots_left(now_hour):
    return max(1, sum(1 for h in DRIP_SLOTS_IST if h >= now_hour))


# ══════════════════════════════════════════════════════════════════════
# v1.43 FLIPKART LANE — rising searches confirmed by 2+ independent sources → Flipkart search link (once a day)
# ══════════════════════════════════════════════════════════════════════
FLIPKART_AFFID    = os.environ.get("FLIPKART_AFFID") or ""
# Affiliate NETWORK (Cuelinks, EarnKaro, …) instead of a direct Flipkart ID: paste the network's deep-link format
# with {url} where the Flipkart address goes, e.g.  https://<network-redirect>/?<your-id-param>=12345&url={url}
FLIPKART_LINK_TEMPLATE = os.environ.get("FLIPKART_LINK_TEMPLATE") or ""
BR_FLIPKART_HOUR  = int(os.environ.get("BR_FLIPKART_HOUR") or 19)     # first drip run at/after this IST hour
BR_FLIPKART_MAX   = int(os.environ.get("BR_FLIPKART_MAX") or 3)
BR_FLIPKART_FORCE = (os.environ.get("BR_FLIPKART_FORCE") or "") == "1"   # post before the lead test passes (not advised)


def flipkart_link(phrase, affid, template=None):
    """Direct programme: flipkart.com/search?q=…&affid=ID. Network: the search address URL-encoded into the
    network's deep-link template ({url} placeholder)."""
    from urllib.parse import quote_plus, quote
    template = FLIPKART_LINK_TEMPLATE if template is None else template
    base = f"https://www.flipkart.com/search?q={quote_plus(str(phrase))}"
    if template and "{url}" in template:
        return template.replace("{url}", quote(base, safe=""))
    return base + (f"&affid={affid}" if affid else "")


def flipkart_candidates(disc, posted_recent, today):
    """Latest discovery day: product searches where 2+ independent sources agree, NOT already on Amazon's
    lists (that's the Amazon lane's job), in season, nothing banned, not posted in the last 7 days."""
    if disc is None or disc.empty or "status" not in disc:
        return []
    d = disc[disc["date"] == disc["date"].max()]
    lane = d.get("lane", pd.Series(["products"] * len(d), index=d.index)).fillna("products")
    d = d[(lane == "products") & (d["status"] == "2+ sources") & (d["kind"] == "phrase")
          & ~d["sources"].astype(str).str.contains("amazon_list")]
    out = []
    for _, r in d.iterrows():
        name = str(r["name"])
        if discovery.BANNED.search(name) or name in posted_recent:
            continue
        if not season.window(compliance.seasonal_flag(name), today)["affiliate_ok"]:
            continue
        out.append({"name": name, "sources": str(r["sources"]), "rise": r.get("trend_rise", "")})
    return out


def flipkart_lane(store, astore, targets, hist):
    """Runs inside the drip job. Posts once a day (first run at/after BR_FLIPKART_HOUR) only when FLIPKART_AFFID
    is set AND the discovery lead test has passed; otherwise sends the admin a DRAFT of what it would post."""
    global TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN
    if NOW_IST.hour < BR_FLIPKART_HOUR:
        return
    fl = astore.read("FK_POST_LOG")
    today = NOW_IST.strftime("%Y-%m-%d")
    if not fl.empty and (fl["posted_at"].astype(str).str[:10] == today).any():
        return
    cutoff = (NOW_IST - timedelta(days=7)).strftime("%Y-%m-%d")
    recent = set(fl.loc[(fl["posted_at"].astype(str) >= cutoff) & (fl["status"] == "posted"), "name"]) if not fl.empty else set()
    disc = store.read("DISCOVERY")
    cands = flipkart_candidates(disc, recent, TODAY)[:BR_FLIPKART_MAX]
    if not cands:
        log("Flipkart lane: no rising search with 2+ sources today"); return
    bs = hist[hist["list"] == "bestsellers"] if not hist.empty else hist
    lt = discovery.lead_test(disc.to_dict("records"),
                             bs[["date", "asin", "title"]].fillna("").astype(str).to_dict("records") if not bs.empty else [])
    passed = lt["eligible"] >= discovery.GATE_LEAD_MIN and (lt["rate"] or 0) >= discovery.GATE_LEAD_RATE
    has_link = bool(FLIPKART_AFFID) or "{url}" in FLIPKART_LINK_TEMPLATE
    live = has_link and (passed or BR_FLIPKART_FORCE) and bool(targets)
    lines = ["🔎 <b>Rising Google searches</b> · shop on Flipkart", "Searches climbing this week, confirmed by more than one "
             "source. Tap to see what's available.", ""]
    for i, c in enumerate(cands, 1):
        lines.append(f'{i}. <a href="{_esc(flipkart_link(c["name"], FLIPKART_AFFID))}">{_esc(c["name"])}</a>')
    lines += ["", "<i>#ad · Flipkart affiliate links — we may earn from purchases.</i>"]
    msg = "\n".join(lines)
    stamp = NOW_IST.strftime("%Y-%m-%d %H:%M")
    if live:
        own, own_tok = TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN
        try:
            for _, chat, _ in targets:
                TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN = chat, AFFILIATE_BOT_TOKEN or own_tok
                send_telegram(msg)
        finally:
            TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN = own, own_tok
        status = "posted"
    else:
        why = []
        if not has_link:
            why.append("FLIPKART_AFFID not set (or FLIPKART_LINK_TEMPLATE for a network)")
        if not passed and not BR_FLIPKART_FORCE:
            why.append(f"lead test not passed yet ({lt['appeared']}/{lt['eligible']} judged; need ≥{discovery.GATE_LEAD_MIN} and "
                       f"≥{discovery.GATE_LEAD_RATE:.0%})")
        send_telegram("🔒 <b>Flipkart lane — DRAFT, not posted</b> (" + _esc("; ".join(why) or "no public chat") + ")\n\n" + msg)
        status = "draft"
    rows = pd.DataFrame([{"posted_at": stamp, "name": c["name"], "sources": c["sources"], "status": status,
                          "link": flipkart_link(c["name"], FLIPKART_AFFID)} for c in cands]).astype(str)
    astore.write("FK_POST_LOG", pd.concat([fl, rows], ignore_index=True) if not fl.empty else rows)


# ══════════════════════════════════════════════════════════════════════
# v1.60 GROWTH MACHINE — share loop, WhatsApp assist, X agent, weekly formats, growth ledger
# ══════════════════════════════════════════════════════════════════════
def growth_links(astore):
    """{name: invite link} from GROWTH_LINKS (created by the growth job). {} until the first growth run."""
    try:
        gl = astore.read("GROWTH_LINKS")
        return dict(zip(gl["name"].astype(str), gl["link"].astype(str))) if not gl.empty else {}
    except Exception:
        return {}


def _send_to(chat, text, token=None):
    global TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN
    own, own_tok = TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN
    TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN = chat, token or AFFILIATE_BOT_TOKEN or TELEGRAM_BOT_TOKEN
    try:
        send_telegram(text)
    finally:
        TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN = own, own_tok


def weekly_formats(store, astore, hist, pool, last, targets, TAGS, glinks):
    """Sunday roundup (BR_ROUNDUP_HOUR) and Wednesday poll (BR_POLL_HOUR), once per day each. → log rows."""
    wd, hour = NOW_IST.weekday(), NOW_IST.hour
    plog = astore.read("AFF_POST_LOG")
    done = set()
    if not plog.empty and "group" in plog:
        done = set(plog.loc[plog["posted_at"].astype(str).str[:10] == TODAY, "group"].astype(str))
    stamp, out = NOW_IST.strftime("%Y-%m-%d %H:%M"), []
    if wd == 6 and hour == BR_ROUNDUP_HOUR and "roundup" not in done:
        txt = content_agent.roundup(store.read("TREND_SIGNALS"), TAGS.for_pick("telegram"), picks.affiliate_link,
                                    CATEGORIES, picks.POST_TITLE, links=glinks, disclosure=picks.DISCLOSURE)
        if txt:
            for _, chat, _c in targets:
                _send_to(chat, txt)
            out.append({"posted_at": stamp, "group": "roundup", "chat": "all", "asin": "", "title": "Sunday roundup",
                        "link": "", "arm": "durable", "channel": "telegram", "tag": TAGS.tag("telegram")})
    if BR_POLL_HOUR and wd == 2 and hour == BR_POLL_HOUR and "poll" not in done:
        today_pool = pool[pool["date"].astype(str) == str(last)] if not pool.empty else pool
        pl = content_agent.poll(today_pool)
        tok = AFFILIATE_BOT_TOKEN or TELEGRAM_BOT_TOKEN
        if pl and tok:
            for _, chat, _c in targets:
                r = _tg_post(f"https://api.telegram.org/bot{tok}/sendPoll", json={"chat_id": chat, **pl}, timeout=20)
                if r is not None and r.status_code != 200:
                    log(f"Poll HTTP {r.status_code}: {r.text[:200]}", "WARN")
            out.append({"posted_at": stamp, "group": "poll", "chat": "all", "asin": "", "title": pl["question"],
                        "link": "", "arm": "", "channel": "telegram", "tag": ""})
    return out


def drip_extras(astore, hist, batch, last, TAGS, glinks):
    """After the Telegram post: WhatsApp-ready text to the admin chat (at AFF_WA_HOURS) and the X agent."""
    out, stamp = [], NOW_IST.strftime("%Y-%m-%d %H:%M")
    if NOW_IST.hour in AFF_WA_HOURS and TELEGRAM_CHAT_ID:
        text, _ = picks.wa_bundle(batch, hist, TAGS.for_pick("whatsapp"), last, cat_names=CATEGORIES,
                                  label=NOW_IST.strftime("%d %b"), footer=content_agent.wa_footer(glinks, WA_CHANNEL_URL))
        send_telegram("📲 <b>WhatsApp Channel — copy and post</b> (tap the block to copy)\n<pre>" + _esc(text) + "</pre>"
                      + ("" if TAGS.map.get("whatsapp") else "\n<i>Uses the default store ID — add whatsapp=… to AFF_TAGS "
                                                             "to see WhatsApp's own clicks.</i>"))
        out += [{"posted_at": stamp, "group": "whatsapp-assist", "chat": "admin", "asin": r["asin"],
                 "title": str(r["title"])[:100], "link": picks.affiliate_link(r["asin"], TAGS.for_pick("whatsapp")(r)),
                 "arm": str(r.get("arm", "")), "channel": "whatsapp", "tag": TAGS.for_pick("whatsapp")(r)}
                for _, r in batch.head(5).iterrows()]
    if xpost.MODE != "off":
        out += x_agent(astore, hist, batch, last, TAGS)
    return out


def x_agent(astore, hist, batch, last, TAGS):
    """One X post per drip slot at most: the batch's first durable pick (else its first pick), link-free unless
    AFF_X_MODE=links. Every cap is checked from X_POST_LOG first. → [] (X has its own log)."""
    xl = astore.read("X_POST_LOG")
    rows = xl.to_dict("records") if not xl.empty else []
    b = batch.copy()
    b["_d"] = (b["arm"].astype(str) == "durable") if "arm" in b else False
    p = b.sort_values("_d", ascending=False).iloc[0]
    cat = p.get("category_slug") or p.get("category")
    cname = CATEGORIES.get(cat, cat)
    f = picks.facts_for(p, hist, last)
    if xpost.MODE == "links":
        text, variant, src = picks.x_text(p, f, cname, TAGS.for_pick("x")), "link", "template"
    else:
        text, variant = content_agent.x_linkfree(p, f, cname, seed=f"{last}|{NOW_IST.hour}|{p['asin']}", weight=picks.x_weight)
        src = "template"
        if text:
            used = sum(1 for r in rows if str(r.get("copy", "")).startswith("claude") and str(r.get("posted_at", ""))[:7] == TODAY[:7])
            facts = {k: v for k, v in {"title": str(p["title"])[:90], "category": cname, "rank_now": f.get("rank_now"),
                                       "rank_7_days_ago": f.get("rank_then"), "days_on_list": f.get("dur_days"),
                                       "days_observed": f.get("dur_window")}.items() if v is not None and str(v) != "nan"}
            text, src = content_agent.CopyAgent().rewrite(text, facts, used, weight=picks.x_weight)
    if not text:
        log("X agent: no provable line for this pick — skipped"); return []
    ok, why, est = xpost.guard(rows, text, TODAY, TODAY[:7])
    row = {"posted_at": NOW_IST.strftime("%Y-%m-%d %H:%M"), "asin": p["asin"], "arm": str(p.get("arm", "")),
           "mode": xpost.MODE, "variant": variant, "copy": src, "chars": picks.x_weight(text),
           "has_url": xpost.has_url(text), "est_cost": round(est, 3), "status": "", "tweet_id": "", "text": text}
    if not ok:
        row["status"] = "blocked"; row["tweet_id"] = why
        log(f"X agent: not posted — {why}")
    elif xpost.MODE == "dry":
        row["status"] = "dry"
        send_telegram("🐦 <b>X dry run</b> — would post (" + f"${est:.3f}" + "):\n<pre>" + _esc(text) + "</pre>")
    else:
        creds = xpost.creds_from_env()
        if not creds:
            row["status"] = "blocked"; row["tweet_id"] = "X_API_KEY / X_API_SECRET / X_ACCESS_TOKEN / X_ACCESS_SECRET not set"
            send_telegram("⚠️ X agent is on but its four X_ secrets are not set — nothing posted.")
        else:
            good, ref, code = xpost.post(text, creds)
            row["status"], row["tweet_id"] = ("posted" if good else "failed"), ref
            if not good:
                send_telegram(f"⚠️ X post failed: {_esc(ref)}" + (" — check app permissions (Read and Write) and credits."
                                                                    if code in (401, 402, 403) else ""))
    new = pd.DataFrame([row]).astype(str)
    astore.write("X_POST_LOG", pd.concat([xl.astype(str), new], ignore_index=True) if not xl.empty else new)
    return []


def growth_snapshot(astore, TAGS):
    """Members, invite links, joins per link, bot use, X spend → GROWTH ledger. → (ledger, values written, notes)."""
    ledger = astore.read("GROWTH")
    rows, add, notes = [], {}, []
    chat, tok = AFFILIATE_CHAT_ID.strip(), (AFFILIATE_BOT_TOKEN or TELEGRAM_BOT_TOKEN)
    if chat and tok:
        tg = growth_agent.TG(tok)
        try:
            rows.append((TODAY, "members", "telegram", growth_agent.member_count(tg, chat)))
        except Exception as exc:
            notes.append(f"member count failed: {exc}")
        try:
            links_df, created = growth_agent.ensure_links(tg, chat, astore.read("GROWTH_LINKS"), today=TODAY)
            if created:
                astore.write("GROWTH_LINKS", links_df)
                notes.append("New invite links (put each where its name says):\n" + "\n".join(
                    f"  {r['name']}: {r['link']}" for _, r in links_df.iterrows() if r["name"] in created))
        except Exception as exc:
            notes.append(f"invite links failed: {exc} — make the bot an admin of the channel with 'Invite users via link'.")
        try:
            gs = astore.read("GROWTH_STATE")
            state = dict(zip(gs["key"].astype(str), gs["value"].astype(str))) if not gs.empty else {}
            counts, nxt, src = growth_agent.poll_joins(tg, chat, state.get("tg_offset") or None)
            if src == "webhook":
                if WORKER_STATS_URL and WORKER_KEY:
                    st = growth_agent.worker_stats(WORKER_STATS_URL, WORKER_KEY)
                    for d, by in (st.get("joins") or {}).items():
                        rows += [(d, "joins", k, n) for k, n in by.items()]
                    for d, by in (st.get("bot") or {}).items():
                        rows += [(d, "bot", k, n) for k, n in by.items()]
                else:
                    notes.append("The bot has a webhook (shopper bot) — set WORKER_STATS_URL and WORKER_KEY so joins are counted.")
            else:
                for d, by in counts.items():
                    for k, n in by.items():
                        add[(d, "joins", k)] = add.get((d, "joins", k), 0) + n
                if nxt:
                    state["tg_offset"] = str(nxt)
                    astore.write("GROWTH_STATE", pd.DataFrame({"key": list(state), "value": list(state.values())}))
        except Exception as exc:
            notes.append(f"join tracking failed: {exc}")
    else:
        notes.append("AFFILIATE_CHAT_ID or the bot token is not set — no Telegram numbers today.")
    xl = astore.read("X_POST_LOG")
    if not xl.empty:
        xl["d"] = xl["posted_at"].astype(str).str[:10]
        for d, g in xl.groupby("d"):
            real = g[g["status"] == "posted"]
            rows += [(d, "x_posts", "posted", len(real)), (d, "x_posts", "blocked", int((g["status"] == "blocked").sum())),
                     (d, "x_spend_usd", "", round(pd.to_numeric(real["est_cost"], errors="coerce").fillna(0).sum(), 3))]
    for (d, m, k), n in add.items():                       # getUpdates counts are increments: add to what is there
        prev = growth_agent.series(ledger, m, k)
        rows.append((d, m, k, n + (float(prev.get(d)) if d in prev.index else 0)))
    ledger = growth_agent.add_rows(ledger, rows)
    astore.write("GROWTH", ledger)
    return ledger, len(rows) + len(add), notes


def growth_review(astore, ledger, TAGS):
    """Monday kill-line review lines (growth.py), with the measured goal maths."""
    assoc = growth_agent.parse_assoc(astore.read("ASSOC_REPORT"), TAGS)
    if not assoc:                                          # v1.70: the latest report sent to the bot counts too
        frm, to, rng = operator_agent.latest_assoc(astore.read("MONEY"))
        if frm:
            assoc = {ch: {k: float(pd.to_numeric(g[k], errors="coerce").fillna(0).sum()) for k in ("clicks", "ordered", "shipped", "earnings")}
                     for ch, g in rng.groupby("channel")}
    gi = astore.read("GROWTH_INPUT")
    inputs = dict(zip(gi["key"].astype(str), gi["value"].astype(str))) if not gi.empty and "key" in gi else {}
    crm = astore.read("VENDOR_CRM")
    if not crm.empty and "paying_sellers" not in inputs:
        inputs["paying_sellers"] = str(len(vendor.subscribers(crm, TODAY)))
    rep_rows, lines = growth_agent.review(ledger, TODAY, assoc, inputs, goal=BR_GOAL_INR)
    old = astore.read("GROWTH_REPORT")
    new = pd.DataFrame(rep_rows).astype(str)
    astore.write("GROWTH_REPORT", pd.concat([old, new], ignore_index=True) if not old.empty else new)
    used, own = TAGS.summary()
    lines += ["", "Tracking IDs: " + (", ".join(f"{ch} = {used[ch]}" for ch in own) if own else
              "only the default store ID — create one per channel in Associates Central and set AFF_TAGS.")]
    if not assoc:
        lines.append("No Associates report yet — send last week's tracking-ID report to the bot as a CSV file.")
    return lines


def main_growth():
    """Daily growth snapshot (members, invite links, joins per link, bot use, X spend) → GROWTH ledger;
    Mondays (or BR_GROWTH_REPORT=1): the kill-line review + the goal worked backwards → admin chat + GROWTH_REPORT."""
    log(f"📈 BAZAAR RADAR v{VERSION} — growth · {NOW_IST.strftime('%Y-%m-%d %H:%M')} IST")
    store = Store()
    astore = affiliate_store(store)
    TAGS = aff_tags.Tags(AFFILIATE_TAG)
    ledger, n, notes = growth_snapshot(astore, TAGS)
    if NOW_IST.weekday() == 0 or os.environ.get("BR_GROWTH_REPORT") == "1":
        lines = growth_review(astore, ledger, TAGS)
        send_telegram(f"📈 <b>Growth review — week to {TODAY}</b>\n" + "\n".join(_esc(l) for l in lines)
                      + ("\n\n" + "\n".join(_esc(n_) for n_ in notes) if notes else ""))
    elif notes:
        send_telegram("📈 <b>Growth snapshot</b>\n" + "\n".join(_esc(n_) for n_ in notes))
    log(f"Growth: {n} ledger values written")


# ══════════════════════════════════════════════════════════════════════
# v1.70 OPERATOR AGENT + VENDOR LANE + DROP-SHIP LANE
# ══════════════════════════════════════════════════════════════════════
def worker_get(path):
    """GET <WORKER_URL><path>?key=… → JSON, or None when the Worker is not configured or fails."""
    if not (WORKER_URL and WORKER_KEY):
        return None
    try:
        r = requests.get(f"{WORKER_URL}{path}", params={"key": WORKER_KEY}, timeout=30)
        return r.json() if r.status_code == 200 else None
    except Exception as exc:
        log(f"Worker {path}: {exc}", "WARN")
        return None


def worker_push(**texts):
    if not (WORKER_URL and WORKER_KEY):
        return False
    try:
        r = requests.post(f"{WORKER_URL}/push", params={"key": WORKER_KEY}, json=texts, timeout=30)
        return r.status_code == 200
    except Exception as exc:
        log(f"Worker push: {exc}", "WARN")
        return False


def _fit(text, limit=3900):
    """Keep a Telegram HTML message under one message: drop whole lines from the end, never cut a tag."""
    lines = str(text).split("\n")
    while len("\n".join(lines)) > limit and len(lines) > 1:
        lines.pop()
    return "\n".join(lines)


def ind_costs_from(store):
    """Latest IndiaMART indicative cost per ASIN (triage only, never a quote) from SOURCING_HISTORY."""
    sh = store.read("SOURCING_HISTORY")
    if sh.empty or "ind_cost" not in sh:
        return {}
    sh = sh[pd.to_numeric(sh["ind_cost"], errors="coerce").notna()].sort_values("date")
    return {a: float(c) for a, c in zip(sh["asin"], pd.to_numeric(sh["ind_cost"]))}


def _briefs_for(signals, hist, cats, fader=""):
    ic = {}
    return {c: vendor.category_brief(signals, hist, c, TODAY, cat_names=CATEGORIES, ind_costs=ic, fader=fader) for c in cats}


def _savings_from_events(events, queue):
    """/deal and /card commands → SAVINGS_QUEUE. → (queue, [(key, reply)])."""
    out = []
    for ev in events:
        cmd, args = operator_agent.parse_command(ev.get("text", ""))
        if cmd not in ("deal", "card"):
            continue
        item, why = savings.parse(cmd, args)
        if item:
            queue, why = savings.enqueue(queue, item, TODAY)
        out.append((ev["k"], f"{ev.get('text', '')[:50]} → {why}"))
    return queue, out


def _savings_state(astore):
    st = astore.read("SAVINGS_STATE")
    return dict(zip(st["key"].astype(str), st["value"].astype(str))) if not st.empty and "key" in st else {}


def savings_slot(astore, targets, glinks, plog_new):
    """Inside the drip run: take /deal and /card from the bot queue, then post one due offer. → post-log rows."""
    queue = savings.frame(astore.read("SAVINGS_QUEUE"))
    done_df = astore.read("OPERATOR_DONE")
    done = set(done_df["key"].astype(str)) if not done_df.empty and "key" in done_df else set()
    feed = worker_get("/events")
    events, _ = operator_agent.new_items(feed, done)
    queue, handled = _savings_from_events(events, queue)
    if handled:
        nd = pd.DataFrame({"key": [k for k, _ in handled], "at": NOW_IST.strftime("%Y-%m-%d %H:%M")})
        astore.write("OPERATOR_DONE", pd.concat([done_df, nd], ignore_index=True) if not done_df.empty else nd)
    plog = astore.read("AFF_POST_LOG")
    if plog_new:
        plog = pd.concat([plog, pd.DataFrame(plog_new).astype(str)], ignore_index=True) if not plog.empty else pd.DataFrame(plog_new).astype(str)
    item = savings.due(queue, plog, NOW_IST.replace(tzinfo=None), _savings_state(astore))
    rows = []
    if item:
        msg = savings.message(item, content_agent.telegram_footer(glinks))
        global TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN
        own, own_tok = TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN
        try:
            for name, chat, _ in targets:
                TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN = chat, AFFILIATE_BOT_TOKEN or own_tok
                send_telegram(msg)
                rows.append({"posted_at": NOW_IST.strftime("%Y-%m-%d %H:%M"), "group": name, "chat": chat, "asin": item["id"],
                             "title": (item["card"] or item["text"])[:100], "link": item["url"], "arm": item["kind"],
                             "channel": "telegram", "tag": "earnkaro"})
        finally:
            TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN = own, own_tok
        queue = savings.mark_posted(queue, item["id"], NOW_IST.strftime("%Y-%m-%d %H:%M"))
    if handled or item:
        astore.write("SAVINGS_QUEUE", queue)
    return rows


def _ledger_pass(store, hist, signals, ix, sb):
    """v1.84 daily: record today's claims (bot index 'lasting' lists, exit warnings), grade the ones that are due,
    trim, write. → (ledger, added, resolved)."""
    led = ledger.frame(store.read("PREDICTIONS"))
    claims = (ledger.from_index(ix, TODAY, sb, VERSION) if ix else []) + ledger.from_exits(signals, TODAY, sb, version=VERSION)
    led, added = ledger.record(led, claims)
    led, resolved = ledger.resolve(led, hist, TODAY, kinds=("lasting_14", "falling_14", "decision_go_14"))
    led = ledger.trim(led, TODAY)
    store.write("PREDICTIONS", led)
    SCORE_LINES.append(ledger.owner_line(ledger.summary(led)))
    return led, added, resolved


def _anchors(store, hist):
    """Sales-curve anchors: ranks seen on the same day as Amazon's 'bought in past month' (product pages + manual)."""
    try:
        import estimate
        bs = estimate.best_rank_table(hist)
        return estimate.anchors(bs, store.read("DETAIL_HISTORY"), store.read("SALES_ANCHORS"))
    except Exception as exc:
        log_tb("sales anchors", exc)
        return None


def _decision_pass(store, astore, signals, requests_=(), nightly=True, qdf=None, audits=None, lots_df=None):
    """v1.84 Operator: Decision Cards for /decide requests (with a file) and tonight's 5 best candidates (text);
    GO cards become claims in the ledger; lot sell-through predictions are recorded and graded. → (cards, lines)."""
    sig = _radar_signals(store, signals)
    sb = scoreboard.from_rows(store.read("SCOREBOARD"))
    ic = ind_costs_from(store)
    want = list(dict.fromkeys([a for a, _ in requests_]))
    given = {a: c for a, c in requests_ if c is not None}
    pool = want + ([a for a in decision.candidates(sig, ic, 5) if a not in want] if nightly else [])
    if not pool and lots_df is None:
        return [], []
    hist = store.read(SHEET_HISTORY) if pool else pd.DataFrame()
    anc = _anchors(store, hist) if pool else None
    cards, lines, claims = [], [], []
    os.makedirs(LOCAL_OUT_DIR, exist_ok=True)
    for a in pool:
        try:
            k = decision.card(a, sig, TODAY, sb, anc, qdf, audits, ic, given.get(a), quotes, CATEGORIES,
                              budget=BUDGET[0], budget_reasons=BUDGET[1])
        except Exception as exc:
            log_tb(f"decision {a}", exc)
            continue
        cards.append(k)
        if a in want:
            p = os.path.join(LOCAL_OUT_DIR, f"decision_{a}_{TODAY}.html")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(decision.html(k))
            send_telegram_document(p, f"🧭 {a}: {k['verdict']} (grade {k.get('grade', '–')}) — {k['why'][:150]}")
        if k["verdict"].startswith("GO"):
            l = (sb or {}).get("rules", {}).get("lasting", {})
            claims.append(ledger.claim("decision_go_14", a, TODAY, signals_cat(sig, a), l.get("rate"), l.get("lo"), l.get("hi"),
                                       evidence=k["why"][:100], source="decision card", version=VERSION))
    if lots_df is not None and len(lots_df):
        for _, r in lots_df[lots_df["status"].isin(["won", "sold", "closed"])].iterrows():
            if r.get("bought_on") and r.get("pred_sell"):
                made = str(r["bought_on"])[:10]
                claims.append(ledger.claim("lot_sell_30", r["lot_id"], made, "", float(r["pred_sell"]),
                                           evidence=f"walk-away ₹{r.get('max_bid', '')}", source="lot valuer", version=VERSION))
    if claims or lots_df is not None:
        led = ledger.frame(store.read("PREDICTIONS"))
        led, added = ledger.record(led, claims)
        led, res = ledger.resolve(led, None, TODAY, lots=lots_df, kinds=("lot_sell_30",))
        if added or res:
            store.write("PREDICTIONS", led)
        lines.append(ledger.owner_line(ledger.summary(led)))
    return cards, lines


def signals_cat(sig, asin):
    s = sig[sig["asin"].astype(str) == asin] if sig is not None and len(sig) else pd.DataFrame()
    return str(s.iloc[0]["category_slug"]) if len(s) and "category_slug" in s else ""


def _lot_pass(store, lots_df, lot_lines, radars, signals, acts=()):
    """v1.83: value every open or held lot against public + client-radar signals; send the sheets asked for (and every
    new lot's), email a client's Lot Check only on /lot L1 send. → (lots, valuations, lines for the owner)."""
    lots_df = lot_valuer.frame(lots_df)
    live = lots_df[lots_df["status"].isin(lot_valuer.OPEN + lot_valuer.HELD)]
    want = {lid for k, lid in acts if k == "sheet"}
    send = {lid for k, lid in acts if k == "send"}
    if live.empty and not (want or send):
        return lots_df, [], []
    sig = _radar_signals(store, signals)
    out, lines = [], []
    os.makedirs(LOCAL_OUT_DIR, exist_ok=True)
    for i, r in lots_df.iterrows():
        lid = r["lot_id"]
        if r["status"] not in lot_valuer.OPEN + lot_valuer.HELD and lid not in want | send:
            continue
        try:
            v = lot_valuer.value(r, lot_valuer.lines_for(lot_lines, lid), sig, TODAY, lots_df, radars,
                                 budget=BUDGET[0] if r["status"] in lot_valuer.OPEN else None, budget_reasons=BUDGET[1])
        except Exception as exc:
            log_tb(f"lot {lid}", exc)
            continue
        if r["status"] in lot_valuer.OPEN:      # a bought lot keeps the valuation it was bought on
            lots_df.loc[i, ["max_bid", "nrv", "pred_sell", "units", "verdict"]] = [
                f"{v['max_bid']:.0f}", f"{v['nrv']:.0f}", f"{v['pred_sell']:.4f}", str(v["units"]), v["verdict"]]
        elif not r["units"]:
            lots_df.loc[i, "units"] = str(v["units"])
        out.append(v)
        if lid in want:
            p = lot_valuer.sheet(v, os.path.join(LOCAL_OUT_DIR, f"lot_{lid}_{TODAY}.xlsx"))
            send_telegram_document(p, f"📦 {lid} {r['name']}: {v['verdict']} — {v['why'][:120]}. Change the Assumptions sheet to test yours.")
        if lid in send and r["email"]:
            page = lot_valuer.client_html(v, VENDOR_REPLY_TO)
            try:
                if vendor.smtp_ready():
                    vendor.send_email(r["email"], f"Lot check: {r['name']} — {TODAY}", page, "")
                    lines.append(f"📦 {lid} lot check emailed to {r['email']}")
                else:
                    hp = os.path.join(LOCAL_OUT_DIR, f"lotcheck_{lid}_{TODAY}.html")
                    with open(hp, "w", encoding="utf-8") as fh:
                        fh.write(page)
                    send_telegram_document(hp, f"📦 {lid}: client lot check (SMTP not set — forward it to {r['email']}).")
            except Exception as exc:
                lines.append(f"⚠️ {lid}: email failed ({exc})")
    return lots_df, out, lines


def _season_trends(kws):
    """5-year Google Trends India for each family → rows for SEASON_TRENDS (status 'unmeasured' when Google has no data)."""
    pt = _tw_client()
    rows = []
    if pt is None:
        return rows
    for kw in kws:
        def one(kw=kw):
            pt.build_payload([kw], timeframe="today 5-y", geo="IN", cat=0)
            return pt.interest_over_time()
        ok, df = _tw_retry(one, f"5-year '{kw}'")
        time.sleep(7 + random.uniform(0, 4))
        if not ok:
            continue
        rows.append({"kw": kw, "fetched": TODAY, **season_buy.trend_shape(df, kw)})
    return rows


def split_public(signals):
    """→ (public signals, custom-radar-only signals) by PUBLIC_CATS."""
    if signals is None or signals.empty or "category_slug" not in signals:
        return signals, pd.DataFrame()
    priv = ~signals["category_slug"].astype(str).isin(PUBLIC_CATS)
    return signals[~priv].copy(), signals[priv].copy()


def _radar_signals(store, signals=None):
    """Public signals + the custom-radar categories' signals (RADAR_SIGNALS) — for client radars only."""
    pub = store.read("TREND_SIGNALS") if signals is None else signals
    priv = store.read("RADAR_SIGNALS")
    if priv is None or priv.empty:
        return pub
    return pd.concat([pub, priv], ignore_index=True) if pub is not None and not pub.empty else priv


def _radar_pass(store, astore, radars, qdf, signals, hist=None, send=(), weekly=False):
    """v1.82: analyse every open custom radar; email the ones asked for (/radar R1 send) and, on Mondays, every paid
    radar whose first report you already sent yourself (you always see a client's first report before they do).
    → (radars, analyses, lines for the owner)."""
    radars = custom_radar.frame(radars)
    open_r = radars[radars["status"].isin(custom_radar.OPEN)]
    if open_r.empty:
        return radars, [], []
    hist = store.read(SHEET_HISTORY) if hist is None else hist
    signals = _radar_signals(store, signals)
    ic = ind_costs_from(store)
    rlog = astore.read("RADAR_LOG")
    names = {**custom_radar.categories_needed(radars), **CATEGORIES}
    out, lines, logged = [], [], []
    os.makedirs(LOCAL_OUT_DIR, exist_ok=True)
    for i, r in open_r.iterrows():
        rid = r["radar_id"]
        try:
            a = custom_radar.analyse(r, signals, hist, ic, qdf, TODAY, names, rlog, quotes)
        except Exception as exc:
            log_tb(f"radar {rid}", exc)
            continue
        out.append(a)
        due = rid in send or (weekly and r["paid"] == "yes" and r["email"] and r["last_sent"])
        if not (due or weekly):
            continue
        page = custom_radar.client_html(a, lambda p, q, c: quotes.rfq_message(p, q, c), VENDOR_REPLY_TO)
        path = os.path.join(LOCAL_OUT_DIR, f"radar_{rid}_{TODAY}.html")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(page)
        if not due:
            why = ("not paid" if r["paid"] != "yes" else "no email" if not r["email"] else "first report: you send it")
            send_telegram_document(path, f"📡 {rid} {r['client']}: this week's report — not sent ({why}). "
                                         f"/radar {rid} send emails it.")
            continue
        try:
            if vendor.smtp_ready() and r["email"]:
                vendor.send_email(r["email"], f"{r['client']}: your Radar — {TODAY}", page, "")
                lines.append(f"📡 {rid} report emailed to {r['email']}")
            else:
                send_telegram_document(path, f"📡 {rid} {r['client']}: report (SMTP not set — forward it to {r['email']}).")
                lines.append(f"📡 {rid} report sent to you to forward")
            radars.at[i, "last_sent"] = TODAY
            logged += custom_radar.log_rows(a)
        except Exception as exc:
            log_tb(f"radar email {rid}", exc)
            lines.append(f"⚠️ {rid}: email failed ({exc})")
    if logged:
        new = pd.DataFrame(logged).astype(str)
        astore.write("RADAR_LOG", pd.concat([rlog.astype(str), new], ignore_index=True) if not rlog.empty else new)
    return radars, out, lines


def main_operator():
    """Nightly (and /refresh): owner commands → growth counts → payments → pilots → one Live Floor report."""
    log(f"🟢 BAZAAR RADAR v{VERSION} — operator · {NOW_IST.strftime('%Y-%m-%d %H:%M')} IST")
    store = Store()
    astore = affiliate_store(store)
    TAGS = aff_tags.Tags(AFFILIATE_TAG)
    try:
        ledger, _n, notes = growth_snapshot(astore, TAGS)
    except Exception as exc:
        log_tb("growth snapshot", exc)
        ledger, notes = astore.read("GROWTH"), [f"⚠️ growth counts failed: {exc}"]
    signals = store.read("TREND_SIGNALS")
    crm = vendor.crm_frame(astore.read("VENDOR_CRM"))
    pilots, orders = astore.read("PILOTS"), astore.read("PILOT_ORDERS")
    money = operator_agent.money_frame(astore.read("MONEY"))
    audits = audit.frame(astore.read("AUDITS"))
    qdf = audit.frame(astore.read("QUOTES"), quotes.QUOTE_COLS)
    squeue = savings.frame(astore.read("SAVINGS_QUEUE"))
    radars = custom_radar.frame(astore.read("CUSTOM_RADARS"))
    radar_send = []
    lots_df = lot_valuer.frame(astore.read("LOTS"))
    lot_lines = lot_valuer.frame(astore.read("LOT_LINES"), lot_valuer.LINE_COLS)
    lot_acts = []
    decide_req = []
    cash_df = capital.frame(astore.read("CASH"))
    rzp = vendor.Razorpay()
    sender = vendor._sender()
    audit_acts = []
    done_df = astore.read("OPERATOR_DONE")
    done = set(done_df["key"].astype(str)) if not done_df.empty and "key" in done_df else set()
    processed, new_done = [], []
    feed = worker_get("/events")
    if feed is None and WORKER_URL:
        notes.append("⚠️ Could not read the bot's command queue (check WORKER_URL / WORKER_KEY)")
    events, uploads = operator_agent.new_items(feed, done)
    for ev in events:
        cmd, args = operator_agent.parse_command(ev.get("text", ""))
        reply = "ignored"
        try:
            if cmd == "lead":
                crm, reply = vendor.apply_command(crm, args, TODAY)
            elif cmd in ("pilot", "order", "cancel", "return"):
                pilots, orders, reply = dropship.command(pilots, orders, [cmd] + args, TODAY, signals)
            elif cmd == "money":
                rows, reply = operator_agent.money_command(args, TODAY)
                money = operator_agent.add_money(money, rows)
            elif cmd == "radar" or (cmd == "quote" and args and re.fullmatch(r"R\d+", args[0], re.I)):
                a2 = args if cmd == "radar" else [args[0], "quote"] + args[1:]
                radars, qdf, reply, racts = custom_radar.command(radars, qdf, a2, TODAY, quotes)
                radar_send += [rid for k, rid in racts if k == "send"]
            elif cmd == "lot":
                lots_df, lot_lines, reply, la = lot_valuer.command(lots_df, lot_lines, ev.get("text", ""), TODAY)
                lot_acts += la
            elif cmd in ("seed", "spend", "earn", "withdraw", "close"):
                cash_df, reply = capital.command(cash_df, cmd, args, TODAY)
            elif cmd == "decide":
                asin_ = next((m.group(1) for m in [re.search(r"\b(B0[A-Z0-9]{8})\b", " ".join(args).upper())] if m), None)
                cost_ = next((float(x.split("=", 1)[1].replace(",", "")) for x in args if x.lower().startswith("cost=")
                              and re.fullmatch(r"[\d.,]+", x.split("=", 1)[1])), None)
                if asin_:
                    decide_req.append((asin_, cost_))
                    reply = f"Decision Card for {asin_} on this run" + (f" (your cost ₹{cost_:,.0f})" if cost_ else "")
                else:
                    reply = "Use: /decide <Amazon.in link or ASIN> [cost=250]"
            elif cmd in ("audit", "quote"):
                audits, qdf, reply, acts = audit.command(audits, qdf, [cmd] + args, TODAY, rzp=rzp, sender=sender)
                audit_acts += acts
            elif cmd in ("deal", "card"):
                squeue, got = _savings_from_events([ev], squeue)
                reply = got[0][1].split(" → ", 1)[-1] if got else "ignored"
        except Exception as exc:
            reply = f"failed: {exc}"
        processed.append(f"{ev.get('text', '')[:60]} → {str(reply).splitlines()[0][:100]}")
        new_done.append(ev["k"])
    for up in uploads:
        if str(up.get("caption", "")).strip().lower().startswith("/lot"):      # v1.83: a lot list as CSV / XLSX / PDF
            import base64
            data = base64.b64decode(up["b64"]) if up.get("b64") else up.get("text", "")
            got, why = lot_valuer.parse_file(up.get("name", ""), data)
            if got:
                lots_df, lot_lines, reply, la = lot_valuer.command(lots_df, lot_lines, up["caption"], TODAY, file_lines=got)
                lot_acts += la
                processed.append(f"{up.get('name', 'file')} → {reply.splitlines()[0][:100]}")
            else:
                notes.append(f"⚠️ {up.get('name', 'the file')}: {why}")
            new_done.append(up["k"])
            continue
        rows = operator_agent.parse_upload(up.get("text", ""), up.get("caption", ""), up["k"][3:13] or TODAY,
                                           TAGS, growth_agent.parse_assoc)
        if rows:
            money = operator_agent.add_money(money, rows)
            processed.append(f"report {rows[0]['from']} to {rows[0]['to']}: {len(rows)} tracking IDs, "
                             f"₹{sum(float(r['earnings']) for r in rows):,.0f}")
        else:
            notes.append(f"⚠️ Could not read {up.get('name', 'the file')}: send the tracking-ID summary report as CSV")
        new_done.append(up["k"])
    crm, pay_lines = vendor.payment_actions(crm, TODAY, rzp)
    try:
        radars, r_an, r_lines = _radar_pass(store, astore, radars, qdf, signals, send=radar_send)
    except Exception as exc:
        log_tb("custom radars", exc)
        r_an, r_lines = [], [f"⚠️ custom radars failed: {exc}"]
    try:                                         # v1.85: one cash view and the next-bet limit, before any bet is sized
        cap_st = capital.status(capital.flows(cash_df, audits, money, lots_df))
        BUDGET[:] = [cap_st["max_bet"] if cap_st["seed"] else None, cap_st["reasons"]]
    except Exception as exc:
        log_tb("capital guard", exc)
        cap_st = None
        BUDGET[:] = [None, []]
    try:
        lots_df, l_vals, l_lines = _lot_pass(store, lots_df, lot_lines, radars, signals, lot_acts)
    except Exception as exc:
        log_tb("lot valuer", exc)
        l_vals, l_lines = [], [f"⚠️ lot valuer failed: {exc}"]
    try:
        d_cards, d_lines = _decision_pass(store, astore, signals, decide_req, True, qdf, audits, lots_df)
    except Exception as exc:
        log_tb("decision cards", exc)
        d_cards, d_lines = [], [f"⚠️ decision cards failed: {exc}"]
    audits = audit.enrich(audits, signals)
    audits, alines = audit.payments(audits, TODAY, rzp)
    # build / deliver requested audits (files to you first; to the client only on /audit deliver)
    for kind, jid in audit_acts:
        i = audits.index[audits["job_id"] == jid][0]
        job = audits.loc[i].to_dict()
        try:
            if kind == "build":
                html_p, xlsx_p, v = audit.build(job, qdf, signals, LOCAL_OUT_DIR, cat_names=CATEGORIES)
                if html_p is None:
                    alines.append(f"🧾 {jid}: not built — {v}")
                    continue
                audits.loc[i, ["status", "status_at", "built", "verdict"]] = ["report_ready", TODAY, TODAY, v[0]]
                send_telegram_document(html_p, f"🧾 {jid} {job['client']}: report ({v[0]}). Read it, then /audit deliver {jid}.")
                send_telegram_document(xlsx_p, f"🧾 {jid}: margin sheet with live formulas.")
                alines.append(f"🧾 {jid} built: {v[0]} — {v[1]}")
            elif kind == "deliver":
                html_p, xlsx_p, v = audit.build(job, qdf, signals, LOCAL_OUT_DIR, cat_names=CATEGORIES)
                if html_p is None:
                    alines.append(f"🧾 {jid}: not delivered — {v}")
                    continue
                audits, bline = audit.balance_link(audits, i, TODAY, rzp, sender)
                subject = f"Sourcing & margin audit — {job['product']}"
                if vendor.smtp_ready() and job["email"]:
                    body = open(html_p, encoding="utf-8").read()
                    note = (f"<p style='font:15px Arial,sans-serif'>The balance can be paid here: "
                            f"<a href='{audits.at[i, 'bal_url']}'>{audits.at[i, 'bal_url']}</a></p>" if audits.at[i, "bal_url"] else "")
                    vendor.send_email(job["email"], subject, body.replace("</body>", note + "</body>"), attachments=[xlsx_p])
                    alines.append(f"📤 {jid} sent to {job['email']}" + (f"; {bline}" if bline else ""))
                else:
                    send_telegram_document(html_p, f"📤 {jid}: forward to {job['client']} ({'no client email' if not job['email'] else 'SMTP not set'}).")
                    send_telegram_document(xlsx_p, f"📤 {jid}: the margin sheet for {job['client']}.")
                    alines.append(f"📤 {jid}: files sent to you to forward" + (f"; {bline}" if bline else ""))
                audits.loc[i, ["status", "status_at", "delivered"]] = ["delivered", TODAY, TODAY]
        except Exception as exc:
            log_tb(f"audit {kind} {jid}", exc)
            alines.append(f"⚠️ {jid}: {kind} failed ({exc})")
    am = audit.month(audits, TODAY)
    audit_paid = int(pd.to_numeric(audits["paid_inr"], errors="coerce").fillna(0).gt(0).sum()) if len(audits) else 0   # an audit buyer is a payer
    tier = vendor.tier(crm, extra_paid=audit_paid)
    mrr_inr, pilots_paid, nsubs = vendor.mrr(crm, TODAY)
    pil = dropship.pilot_status(pilots, orders, signals, TODAY)
    plog = astore.read("AFF_POST_LOG")
    arms = operator_agent.arm_compare(money, plog, TAGS.map)
    total, gline = operator_agent.goal_line(money, mrr_inr, pilots_paid, BR_GOAL_INR)
    aud = operator_agent.audience(ledger, growth_agent.series)
    posts_today = {}
    if not plog.empty and "posted_at" in plog:
        t = plog[plog["posted_at"].astype(str).str[:10] == TODAY]
        t = t[~t.get("group", pd.Series("", index=t.index)).astype(str).isin(["whatsapp-assist"])]
        if len(t):
            posts_today = t.get("arm", pd.Series("", index=t.index)).astype(str).replace({"": "other", "nan": "other"}).value_counts().to_dict()
    bu = growth_agent.series(ledger, "bot", "users")
    xp = growth_agent.series(ledger, "x_posts", "posted")
    xs = growth_agent.series(ledger, "x_spend_usd", "")
    mtd = lambda s_: float(s_[s_.index.astype(str).str[:7] == TODAY[:7]].sum()) if len(s_) else 0.0
    _, _, rng = operator_agent.latest_assoc(money)
    rep_age = (NOW_IST.date() - datetime.strptime(rng["added"].max(), "%Y-%m-%d").date()).days if len(rng) else None
    sl = astore.read("DS_SHORTLIST")
    _used, _own = TAGS.summary()
    if astore is not store:
        try:
            old_links = store.read("GROWTH_LINKS")
            new_links = astore.read("GROWTH_LINKS")
            if not old_links.empty and not new_links.empty and set(old_links["link"]) != set(new_links["link"]):
                notes.append("ℹ️ Old invite links sit in the main sheet's GROWTH_LINKS and are not counted — revoke them "
                             "in the channel (Manage → Invite links) and delete that tab.")
        except Exception:
            pass
    sstate = _savings_state(astore)
    sstate, pnotes = savings.pause_check(aud, plog, TODAY, sstate)
    if pnotes:
        astore.write("SAVINGS_STATE", pd.DataFrame({"key": list(sstate), "value": list(sstate.values())}))
    stable = savings.arms(money, plog)
    paused_now = ", ".join(f"{a} paused to {sstate['pause_' + a]}" for a in ("savings", "cards") if savings.paused(sstate, a, TODAY))
    open_a = am["open"]
    ctx_steps = [f"{r['job_id']} {r['client']}: {audit.next_step(r, qdf)}" for _, r in open_a.iterrows()
                 if audit.next_step(r, qdf) and r["status"] not in ("fee_sent", "delivered")]
    ctx = {"today": TODAY, "audience": aud, "posts_today": posts_today,
           "audit_month": am if (len(audits) or audit.TARGET_PER_MONTH) else None, "audit_lines": alines,
           "audit_steps": ctx_steps, "savings_lines": savings.arms_verdict(stable) + pnotes,
           "savings_queue": int((squeue["status"] == "queued").sum()), "savings_paused": paused_now,
           "savings_on": bool(savings.SLOTS), "tags_missing": [c for c in ("telegram", "telegram.durable", "whatsapp")
                                                            if c not in TAGS.map],
           "bot_users": int(bu.get(TODAY)) if TODAY in bu.index else None,
           "x_line": (f"X: {int(mtd(xp))} posts this month, ${mtd(xs):.2f}" if len(xp) else ""),
           "goal_line": gline, "arms": arms, "tier": tier, "subs": nsubs, "pay_lines": pay_lines, "pilots": pil,
           "shortlist_n": int((sl["date"] == sl["date"].max()).sum()) if not sl.empty and "date" in sl else 0,
           "processed": processed, "notes": notes, "crm": crm, "report_age": rep_age,
           "radar_lines": [operator_agent.radar_line(a) for a in r_an] + r_lines,
           "lot_lines": [operator_agent.lot_line(v) for v in l_vals] + l_lines,
           "score_lines": [l for l in scoreboard.owner_lines(scoreboard.from_rows(store.read("SCOREBOARD")) or {"cohorts": 0, "rules": {}})[:1]]
                          + d_lines,
           "card_lines": [f"{k['verdict']}: {k.get('title', k['asin'])[:45]} — {k['why'][:90]}" for k in d_cards[:5]],
           "cash_text": capital.owner_text(cap_st, _esc) if cap_st else "",
           "cash_frozen": bool(cap_st and cap_st["frozen"]),
           "lot_steps": [f"{v['lot'].get('lot_id')} {v['lot'].get('name', '')}: stop rule — {v['stop']['state']}"
                         for v in l_vals if v.get("stop") and not v["stop"]["met"] and v["stop"]["day"] >= lot_valuer.STOP_DAYS],
           "radar_steps": [f"{a['rid']} {a['radar'].get('client', '')}: {x}" for a in r_an
                           for x in [y for y in a["steps"] if not y.startswith("History is building")][:1]]}
    text = _fit(operator_agent.floor(ctx, _esc))
    leads_txt = _fit(operator_agent.leads_message(crm, _briefs_for(signals, None, set(crm.loc[crm["status"] == "new", "category"])),
                                                  vendor.outreach, vendor.contact_links, _esc))
    # write state BEFORE messaging, so a failed send never repeats a payment step
    astore.write("VENDOR_CRM", crm) if len(crm) else None
    if pilots is not None and len(pilots):
        astore.write("PILOTS", dropship._frame(pilots, dropship.PILOT_COLS))
    if orders is not None and len(orders):
        astore.write("PILOT_ORDERS", dropship._frame(orders, dropship.ORDER_COLS))
    if len(money):
        astore.write("MONEY", money)
    if len(audits):
        astore.write("AUDITS", audits)
    if len(qdf):
        astore.write("QUOTES", qdf)
    if len(squeue):
        astore.write("SAVINGS_QUEUE", squeue)
    if len(radars):
        astore.write("CUSTOM_RADARS", radars)
    if len(lots_df):
        astore.write("LOTS", lots_df)
    if len(cash_df):
        astore.write("CASH", cash_df)
    if len(lot_lines):
        astore.write("LOT_LINES", lot_lines)
    if new_done:
        nd = pd.DataFrame({"key": new_done, "at": NOW_IST.strftime("%Y-%m-%d %H:%M")})
        astore.write("OPERATOR_DONE", pd.concat([done_df, nd], ignore_index=True) if not done_df.empty else nd)
    fl = astore.read("FLOOR_LOG")
    row = pd.DataFrame([{"date": TODAY, "members": aud.get("now") or "", "contacted": tier["contacted"], "calls": tier["calls"],
                         "paid": tier["paid"], "mrr_inr": mrr_inr, "monthly_total_inr": round(total), "pilots": len(pil),
                         "verdict_sellers": tier["verdict"], "verdict_arms": arms[0], "audits_sold_month": am["sold"],
                         "audit_cash_month": am["cash"]}]).astype(str)
    fl = pd.concat([fl[fl["date"] != TODAY] if not fl.empty else fl, row], ignore_index=True)
    astore.write("FLOOR_LOG", fl)
    send_telegram(text)
    if NOW_IST.weekday() == 0 or os.environ.get("BR_GROWTH_REPORT") == "1":
        try:
            send_telegram(f"📈 <b>Kill lines — week to {TODAY}</b>\n" + "\n".join(_esc(l) for l in growth_review(astore, ledger, TAGS)))
        except Exception as exc:
            log_tb("growth review", exc)
    ready = "📋 <b>Before the first drop-ship listing</b>\n" + "\n".join(f"☐ {_esc(x)}" for x in dropship.READINESS)
    audits_txt = _fit(audit.audits_message(audits, qdf, signals, store.read("SOURCING"), _esc, sender))
    q_wait = squeue[squeue["status"] == "queued"]
    queue_txt = ("🛍 <b>Waiting to post</b> (" + ", ".join(f"{h}:00" for h in savings.SLOTS) + ")\n"
                 + "\n".join(f"{r['id']} {r['kind']}: {_esc((r['card'] + ' — ' if r['card'] else '') + r['text'][:80])}"
                              for _, r in q_wait.iterrows())) if len(q_wait) else "Nothing queued. /deal <link> <line> adds a savings offer."
    try:
        promo_txt = _fit(growth_agent.promo_kit(growth_links(astore), ledger, os.environ.get("CHANNEL_HANDLE", "@onezerodeals"),
                                                picks.POST_TITLE, _esc))
    except Exception as exc:
        log_tb("promo kit", exc)
        promo_txt = ""
    radars_txt = _fit(custom_radar.radars_message(r_an, _esc))
    lots_txt = _fit(lot_valuer.lots_message(l_vals, _esc))
    cards_txt = _fit(decision.cards_message(d_cards, _esc))
    try:                                         # v1.85: the 12-month simulator on our own numbers where they exist
        sim_a, sim_notes = simulate.calibrate(cap_st, audits, money)
        plan_txt = _fit(simulate.text(sim_a, sim_notes, _esc)[0])
    except Exception as exc:
        log_tb("simulator", exc)
        plan_txt = ""
    cash_txt = _fit(capital.owner_text(cap_st, _esc)) if cap_st else ""
    pushed = worker_push(floor=text, leads=leads_txt, ready=ready, audits=audits_txt, queue=_fit(queue_txt), promo=promo_txt,
                         radars=radars_txt, lots=lots_txt, cards=cards_txt, cash=cash_txt, plan=plan_txt)
    log(f"Operator: {len(events)} commands, {len(uploads)} uploads, {len(pay_lines)} payment lines, "
        f"{len(pil)} pilots; pushed to the bot: {pushed}")


def main_vendor():
    """Mondays: the category Radar to every paying seller, new leads with messages ready, the drop-ship shortlist."""
    log(f"🏪 BAZAAR RADAR v{VERSION} — vendor run · {TODAY}")
    store = Store()
    astore = affiliate_store(store)
    hist = store.read(SHEET_HISTORY)
    signals = store.read("TREND_SIGNALS")
    if signals.empty or "durable" not in signals:
        send_telegram("🏪 Vendor run: no TREND_SIGNALS with durability yet (needs the daily run on v1.51+)."); return
    last = str(hist["date"].max()) if not hist.empty else TODAY
    try:
        fader = durable.fader_line(durable.fader_rates(hist)) if not hist.empty else ""
    except Exception as exc:
        log_tb("fader rates", exc); fader = ""
    ic = ind_costs_from(store)
    crm = vendor.crm_frame(astore.read("VENDOR_CRM"))
    cats = [c for c in signals["category_slug"].dropna().astype(str).unique() if c not in BR_CALC_EXCLUDE]
    briefs = {c: vendor.category_brief(signals, hist, c, last, cat_names=CATEGORIES, ind_costs=ic, fader=fader) for c in cats}
    os.makedirs(LOCAL_OUT_DIR, exist_ok=True)
    sent, forwarded = 0, []
    subs = vendor.subscribers(crm, TODAY)
    for i, r in subs.iterrows():
        b = briefs.get(r["category"])
        if not b or not b["lasted"]:
            continue
        page = vendor.brief_html(b, reply_to=VENDOR_REPLY_TO)
        subject = f"{b['cname']}: what lasted on Amazon.in — week to {b['date']}"
        try:
            if vendor.smtp_ready() and r["email"]:
                vendor.send_email(r["email"], subject, page, vendor.brief_whatsapp(b))
                sent += 1
            else:
                path = os.path.join(LOCAL_OUT_DIR, f"radar_{r['category']}_{b['date']}_{r['lead_id']}.html")
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(page)
                send_telegram_document(path, f"🏪 Forward to {r['brand']} ({'no email on file' if not r['email'] else 'SMTP not set'}).")
                forwarded.append(r["brand"])
            crm.at[i, "last_brief"] = TODAY
        except Exception as exc:
            log_tb(f"brief to {r['brand']}", exc)
    leads = vendor.find_leads(signals, CATEGORIES, known=set(crm["lead_id"]), per_cat=2,
                              cats=[c for c in cats])[:VENDOR_LEADS_PER_WEEK]
    crm, n_new = vendor.crm_merge(crm, leads, TODAY)
    for c in sorted({l["category"] for l in leads})[:3]:                         # a sample brief per lead category
        b = briefs.get(c)
        if b and b["lasted"]:
            path = os.path.join(LOCAL_OUT_DIR, f"radar_sample_{c}_{b['date']}.html")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(vendor.brief_html(b, reply_to=VENDOR_REPLY_TO))
            send_telegram_document(path, f"🏪 Sample Radar — {b['cname']}. Send it to a seller who said yes.")
    ds = dropship.shortlist(signals, CATEGORIES, ic)
    if ds:
        dsdf = pd.DataFrame([{"date": TODAY, "asin": x["asin"], "title": x["title"], "category": x["category"],
                              "price": x["price"], "kg": x["kg"], "line": x["line"], "verdict": x["econ"]["verdict"],
                              "flag": x["flag"], "score": x["score"]} for x in ds]).astype(str)
        old = astore.read("DS_SHORTLIST")
        astore.write("DS_SHORTLIST", pd.concat([old, dsdf], ignore_index=True) if not old.empty else dsdf)
    astore.write("VENDOR_CRM", crm)
    try:                                         # v1.83: stock-now calendar (with 5-year Trends sizes) and pearl watch
        cache = astore.read("SEASON_TRENDS")
        evs = season_buy.events(TODAY)
        fresh = _season_trends(season_buy.to_refresh(cache, TODAY, evs))
        if fresh:
            old = cache[~cache["kw"].astype(str).isin([r["kw"] for r in fresh])] if cache is not None and len(cache) else pd.DataFrame()
            cache = pd.concat([old, pd.DataFrame(fresh).astype(str)], ignore_index=True)
            astore.write("SEASON_TRENDS", cache)
        cal_txt = season_buy.text(season_buy.build(TODAY, cache, ind_costs_from(store),
                                                   hist["title"].astype(str).tolist() if "title" in hist else []), _esc)
        send_telegram(_fit(cal_txt))
    except Exception as exc:
        log_tb("stock-now calendar", exc)
        cal_txt = ""
    try:
        srcs = [u for u in os.environ.get("PEARL_SOURCES", "").split(",") if u.strip()]
        seen_df = astore.read("PEARL_SEEN")
        seen = set(seen_df["url"].astype(str)) if seen_df is not None and "url" in seen_df else set()
        words = [w.strip() for w in os.environ.get("PEARL_WORDS", "").split(",") if w.strip()] or pearl_watch.DEFAULT_WORDS
        words += [k for _, r in custom_radar.frame(astore.read("CUSTOM_RADARS")).iterrows()
                  if r["status"] in custom_radar.OPEN for k in custom_radar.keywords(r)]
        def _get(u):
            resp = requests.get(u, timeout=30, headers={"User-Agent": "Mozilla/5.0 (OneZero pearl watch; public notices)"})
            return resp.status_code, resp.content
        found, probs = pearl_watch.sweep(srcs, seen, words, _get, TODAY) if srcs else ([], [])
        pearl_txt = pearl_watch.message(found, probs, _esc) if srcs else (
            "🔎 Pearl watch is off: set PEARL_SOURCES to public auction-notice pages (comma-separated).")
        if found:
            new = pd.DataFrame([{"url": f["url"], "first_seen": TODAY, "title": f["title"], "hits": len(f["hits"]),
                                 "skip": f["skip"]} for f in found]).astype(str)
            astore.write("PEARL_SEEN", pd.concat([seen_df.astype(str), new], ignore_index=True)
                         if seen_df is not None and len(seen_df) else new)
        if srcs:
            send_telegram(_fit(pearl_txt))
    except Exception as exc:
        log_tb("pearl watch", exc)
        pearl_txt = ""
    leads_txt = _fit(operator_agent.leads_message(crm, briefs, vendor.outreach, vendor.contact_links, _esc))
    worker_push(leads=leads_txt, season=_fit(cal_txt), pearls=_fit(pearl_txt))
    try:                                         # v1.82: weekly client radars
        qdf = audit.frame(astore.read("QUOTES"), quotes.QUOTE_COLS)
        radars, r_an, r_lines = _radar_pass(store, astore, astore.read("CUSTOM_RADARS"), qdf, signals, hist=hist, weekly=True)
        if len(radars):
            astore.write("CUSTOM_RADARS", radars)
    except Exception as exc:
        log_tb("custom radars", exc)
        r_an, r_lines = [], [f"⚠️ custom radars failed: {exc}"]
    tier = vendor.tier(crm)
    if r_an or r_lines:
        send_telegram("📡 <b>Custom radars</b>\n" + "\n".join(_esc(l) for l in r_lines or ["previews sent above"]))
    send_telegram(f"🏪 <b>Vendor run — {TODAY}</b>\n"
                  f"Radar sent to {sent} paying seller(s) by email" + (f"; {len(forwarded)} to forward: {_esc(', '.join(forwarded))}" if forwarded else "")
                  + f"\n{n_new} new lead(s) — /leads in the bot has their messages ready.\nSellers: {_esc(tier['verdict'])}")
    send_telegram(leads_txt)
    send_telegram(dropship.shortlist_text(ds))
    log(f"Vendor run: {sent} emailed, {len(forwarded)} forwarded, {n_new} new leads, {len(ds)} drop-ship candidates")


def main_drip():
    """Runs every 2 h (9 am–9 pm IST). Builds today's pool on first run, then posts the next 1–2 picks."""
    global TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN
    log(f"⏱ BAZAAR RADAR — drip post · {NOW_IST.strftime('%Y-%m-%d %H:%M')} IST")
    store = Store()
    astore = affiliate_store(store)
    targets = drip_targets()
    if not targets:
        send_telegram("⏱ Drip: no public chat set (AFFILIATE_CHAT_ID or AFFILIATE_GROUPS) — nothing posted."); return
    hist = store.read(SHEET_HISTORY)
    if hist.empty or hist["date"].nunique() < BR_AFF_MIN_DAYS:
        log("Drip: not enough history yet"); return
    hist["rank"] = pd.to_numeric(hist["rank"], errors="coerce")
    last = hist["date"].max()
    if str(last) < TODAY and NOW_IST.hour in (11, 12):         # daily fetch + its backup should both be done by now
        send_telegram(f"⚠️ <b>No fresh data today.</b> The latest Amazon data is from {last}, so today's posts are "
                      f"paused (yesterday's pool is already used). Check the 'India E-commerce Trend Fetcher' run in "
                      f"GitHub Actions.")
    try:
        flipkart_lane(store, astore, targets, hist)        # own log — never blocks the Amazon slot
    except Exception as exc:
        log_tb("Flipkart lane", exc)
    pool = astore.read("AFF_POOL")
    today_pool = pool[pool["date"] == last] if not pool.empty else pool
    if today_pool.empty:
        today_pool = build_pool(store, astore, hist, store.read("TREND_SIGNALS"), last, targets)
        if today_pool.empty:
            return
        pool = astore.read("AFF_POOL")
    pool = pool.astype(str)
    plog = astore.read("AFF_POST_LOG")
    if not plog.empty and "posted_at" in plog:
        lastp = pd.to_datetime(plog["posted_at"], errors="coerce").max()
        if pd.notna(lastp):
            gap = (NOW_IST.replace(tzinfo=None) - lastp.to_pydatetime()).total_seconds() / 60
            if 0 <= gap < DRIP_MIN_GAP_MIN:
                log(f"Drip: last post {gap:.0f} min ago (< {DRIP_MIN_GAP_MIN}) — this slot was already served, skipping")
                return
    hour = NOW_IST.hour
    left = slots_left(hour)
    logs, posted_total = [], 0
    TAGS = aff_tags.Tags(AFFILIATE_TAG)
    glinks = growth_links(astore)
    try:
        logs += weekly_formats(store, astore, hist, pool, last, targets, TAGS, glinks)
    except Exception as exc:
        log_tb("weekly formats", exc)
    posted_batches = []
    for name, chat, _ in targets:
        pend = pool[(pool["date"] == last) & (pool["chat"] == str(chat)) & (pool["status"] == "pending")].copy()
        if pend.empty:
            continue
        pend["_o"] = pd.to_numeric(pend["order"], errors="coerce")
        pend = pend.sort_values("_o")
        k = -(-len(pend) // left)                       # spread what's left over the remaining slots
        batch = pend.head(k)
        label = f"{NOW_IST.strftime('%d %b')} · {NOW_IST.strftime('%I %p').lstrip('0')}"
        msgs = picks.post_messages(batch, hist, TAGS.for_pick("telegram"), last, cat_names=CATEGORIES,
                                   week_label=label, style="single", footer=content_agent.telegram_footer(glinks))
        own, own_tok = TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN
        TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN = chat, AFFILIATE_BOT_TOKEN or TELEGRAM_BOT_TOKEN
        try:
            for m in msgs:
                send_telegram(m)
        finally:
            TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN = own, own_tok
        stamp = NOW_IST.strftime("%Y-%m-%d %H:%M")
        pool.loc[batch.index, "status"] = "posted"
        pool.loc[batch.index, "posted_at"] = stamp
        logs += [{"posted_at": stamp, "group": name, "chat": chat, "asin": r["asin"], "title": r["title"][:100],
                  "link": picks.affiliate_link(r["asin"], TAGS.for_pick("telegram")(r)),
                  "arm": r["arm"] if "arm" in r.index and str(r["arm"]) not in ("", "nan") else "momentum",   # v1.51: join with AFF_ACTUALS by arm
                  "channel": "telegram", "tag": TAGS.for_pick("telegram")(r)}                              # v1.60: tracking ID used
                 for _, r in batch.iterrows()]
        posted_total += len(batch)
        posted_batches.append(batch)
    if posted_batches:
        try:
            logs += drip_extras(astore, hist, pd.concat(posted_batches), last, TAGS, glinks)
        except Exception as exc:
            log_tb("WhatsApp / X agents", exc)
    try:                                                   # v1.80: one EarnKaro deal or card offer, at its own slots
        logs += savings_slot(astore, targets, glinks, logs)
    except Exception as exc:
        log_tb("savings slot", exc)
    if not posted_total and not logs:
        log("Drip: today's pool is fully posted"); return
    astore.write("AFF_POOL", pool.drop(columns=[c for c in pool.columns if c.startswith("_")]))
    old = astore.read("AFF_POST_LOG")
    new = pd.DataFrame(logs).astype(str)
    astore.write("AFF_POST_LOG", pd.concat([old, new], ignore_index=True) if not old.empty else new)
    log(f"Drip: posted {posted_total} pick(s)")
    for prob in TAGS.problems:
        log(f"AFF_TAGS: '{prob}' is not a valid tracking ID (must end like -21) — the default store ID was used", "WARN")
    if not AFFILIATE_TAG:
        send_telegram("⚠️ AFFILIATE_TAG not set — drip links carry no Associates tag.")


# ══════════════════════════════════════════════════════════════════════
# v1.30 INDEPENDENT DISCOVERY — Google Trends (shopping intent) + YouTube (creator links)
# ══════════════════════════════════════════════════════════════════════
BR_DISC_TRENDS_CALLS = int(os.environ.get("BR_DISC_TRENDS_CALLS") or 20)      # split: products 10 · skills 5 · apps 5
DISC_LANE_CALLS      = {"products": 0.5, "skills": 0.25, "apps": 0.25}
BR_DISC_YT_PHRASES   = int(os.environ.get("BR_DISC_YT_PHRASES") or 4)          # per skills/apps lane, 100 API units each
BR_B2B_MIN_PRICE     = int(os.environ.get("BR_B2B_MIN_PRICE") or 299)
BR_DISC_MAX_LINKS    = int(os.environ.get("BR_DISC_MAX_LINKS") or 300)


DISC_STATS = {}


def disc_trends(seeds_by_lane, today):
    """seeds_by_lane: {lane: [seeds]} → (rows, refusals). Products use Google's Shopping category;
    skills and apps search all categories (courses/apps aren't 'Shopping')."""
    try:
        from pytrends.request import TrendReq
        pt = TrendReq(hl="en-IN", tz=330, timeout=(10, 25))
    except Exception as exc:
        log(f"Discovery: pytrends unavailable ({type(exc).__name__}) — Trends skipped today", "WARN")
        return [], 0
    if isinstance(seeds_by_lane, list):
        seeds_by_lane = {"products": seeds_by_lane}
    plan = []
    for lane, seeds in seeds_by_lane.items():
        cap = max(2, int(BR_DISC_TRENDS_CALLS * DISC_LANE_CALLS.get(lane, 0.25)))
        plan += [(lane, s) for s in seeds[:cap]]
    rows, fails = [], 0
    DISC_STATS.clear()
    for lane, seed in plan:
        try:
            pt.build_payload([seed], timeframe="now 7-d", geo="IN", cat=18 if lane == "products" else 0)
            rq = pt.related_queries().get(seed, {}).get("rising")
            if rq is not None and not rq.empty:
                rows += discovery.trends_rows(zip(rq["query"], rq["value"]), seed, today, lane=lane,
                                              stats=DISC_STATS.setdefault(lane, {}))
            else:
                DISC_STATS.setdefault(lane, {})["empty_seeds"] = DISC_STATS.setdefault(lane, {}).get("empty_seeds", 0) + 1
            time.sleep(6 + random.uniform(0, 4))
        except Exception as exc:
            fails += 1
            log(f"  Trends '{seed}': {type(exc).__name__}", "WARN")
            if fails >= 3:
                log("Discovery: Google Trends is refusing requests today — stopping Trends early", "WARN")
                break
            time.sleep(20)
    return rows, fails


def disc_youtube(today):
    if not YOUTUBE_API_KEY:
        log("Discovery: YOUTUBE_API_KEY not set — YouTube skipped", "WARN")
        return [], 0
    after = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ids, yfails = [], 0
    try:
        for q in discovery.YT_QUERIES:
            try:
                j = youtube_check._get(requests.Session(), "search", {
                    "key": YOUTUBE_API_KEY, "part": "snippet", "q": q, "type": "video", "regionCode": "IN",
                    "publishedAfter": after, "maxResults": 25, "order": "viewCount"})
                ids += [it["id"]["videoId"] for it in j.get("items", []) if it["id"].get("videoId")]
            except RuntimeError:
                raise                                        # daily quota used up → stop YouTube for today
            except Exception as exc:
                yfails += 1
                log(f"  YouTube search '{q}' refused ({type(exc).__name__}) — skipping it, continuing", "WARN")
        ids = list(dict.fromkeys(ids))
        videos = []
        for i in range(0, len(ids), 50):
            j = youtube_check._get(requests.Session(), "videos", {
                "key": YOUTUBE_API_KEY, "part": "snippet,statistics", "id": ",".join(ids[i:i + 50])})
            for it in j.get("items", []):
                videos.append({"id": it["id"], "channel": it["snippet"]["channelId"], "title": it["snippet"]["title"],
                               "description": it["snippet"].get("description", ""),
                               "views": int(it.get("statistics", {}).get("viewCount", 0)),
                               "published": it["snippet"]["publishedAt"]})
    except Exception as exc:
        log_tb("Discovery: YouTube", exc)
        return [], 0
    sess, budget = requests.Session(), [BR_DISC_MAX_LINKS]

    def head(url):                                      # redirect ADDRESS only — the shop page is never loaded
        if budget[0] <= 0:
            return None
        budget[0] -= 1
        try:
            r = sess.get(url, allow_redirects=False, timeout=10, headers={"User-Agent": "Mozilla/5.0"}, stream=True)
            r.close()
            time.sleep(0.2)
            return r.headers.get("Location")
        except Exception:
            return None
    rows = discovery.youtube_rows(videos, head, today)
    log(f"Discovery: YouTube {len(videos)} videos → {len(rows)} linked products "
        f"({sum(r['creators'] >= discovery.MIN_CREATORS for r in rows)} with {discovery.MIN_CREATORS}+ creators)")
    return rows, len(videos)


def disc_yt_phrases(trows, old_rows):
    """Skills/apps second source: recent '<phrase> tutorial' / '<phrase> review' videos (last 30 days)
    for the strongest few phrases per lane → {(lane, phrase): (channels, views/day)}."""
    if not YOUTUBE_API_KEY:
        return {}
    seen_before = {(str(r.get("lane")), r.get("name")) for r in old_rows}
    after = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = {}
    for lane in ("products", "skills", "apps"):
        cands = sorted({(r["phrase"], r["rise"]) for r in trows if r.get("lane") == lane},
                       key=lambda x: (-((lane, x[0]) in seen_before), -x[1]))[:BR_DISC_YT_PHRASES]
        vids_by = {}
        for ph, _ in cands:
            try:
                j = youtube_check._get(requests.Session(), "search", {
                    "key": YOUTUBE_API_KEY, "part": "snippet", "q": f"{ph} {discovery.LANES[lane]['yt_suffix']}",
                    "type": "video", "regionCode": "IN", "publishedAfter": after, "maxResults": 15, "order": "viewCount"})
                ids = [it["id"]["videoId"] for it in j.get("items", []) if it["id"].get("videoId")]
                if not ids:
                    vids_by[ph] = []; continue
                j = youtube_check._get(requests.Session(), "videos", {
                    "key": YOUTUBE_API_KEY, "part": "snippet,statistics", "id": ",".join(ids)})
                vids_by[ph] = [{"channel": it["snippet"]["channelId"], "published": it["snippet"]["publishedAt"],
                                "views": int(it.get("statistics", {}).get("viewCount", 0))} for it in j.get("items", [])]
            except Exception as exc:
                log(f"  YouTube check '{ph}': {type(exc).__name__}", "WARN")
        for ph, v in discovery.yt_phrase_check(vids_by).items():
            out[(lane, ph)] = v
    return out


def main_discover():
    log(f"🧭 BAZAAR RADAR — independent discovery · {TODAY}")
    store = Store()
    seed_tab = store.read("DISC_SEEDS")
    seed_rows = seed_tab.to_dict("records") if not seed_tab.empty else []
    seeds_by = {lane: discovery.active_seeds(seed_rows, TODAY, base=discovery.lane_seeds(lane, TODAY), lane=lane)
                for lane in discovery.LANES}
    seeds = seeds_by["products"]
    for lane, sd in seeds_by.items():
        log(f"Discovery seeds [{lane}]: {', '.join(sd)}")
    trows, tfails = disc_trends(seeds_by, TODAY)
    yrows, nvid = disc_youtube(TODAY)
    store.write("DISC_SEEDS", pd.DataFrame(discovery.update_seeds(seed_rows, trows, TODAY)).astype(str))
    hist = store.read(SHEET_HISTORY)
    bs = hist[hist["list"] == "bestsellers"] if not hist.empty else hist
    last = bs["date"].max() if not bs.empty else None
    titles_today = bs.loc[bs["date"] == last, "title"].dropna().astype(str).tolist() if last else []
    old = store.read("DISCOVERY")
    old_rows = old.to_dict("records") if not old.empty else []
    prev = [r for r in old_rows if r.get("date") != TODAY]
    ytp = disc_yt_phrases(trows, prev)
    today_rows = discovery.combine(trows, yrows, titles_today, prev, TODAY, yt_phrase=ytp)
    new = pd.DataFrame(today_rows).astype(str)
    if not old.empty:
        cutoff = (pd.Timestamp(TODAY) - timedelta(days=90)).strftime("%Y-%m-%d")
        old = old[(old["date"] != TODAY) & (old["date"] >= cutoff)]
    store.write("DISCOVERY", pd.concat([old, new], ignore_index=True) if not old.empty else new)
    archive_today("discovery", new)
    lt = discovery.lead_test(old_rows + today_rows,
                             bs[["date", "asin", "title"]].fillna("").astype(str).to_dict("records") if not bs.empty else [])
    prod = [r for r in today_rows if r.get("lane", "products") == "products"]
    agree = [r for r in prod if r["status"] == "2+ sources"]
    yt3 = [r for r in prod if r["kind"] != "phrase" and int(r["creators"]) >= discovery.MIN_CREATORS]
    tr = [r for r in prod if r["kind"] == "phrase"]
    def _st(lane):
        s = DISC_STATS.get(lane, {})
        return (f"{s.get('raw', 0)} found → {s.get('kept', 0)} kept (blocked {s.get('blocked', 0)}, "
                f"off-topic {s.get('off_topic', 0)}, weak {s.get('weak', 0)}"
                + (f", out of season {s['out_of_season']}" if s.get("out_of_season") else "")
                + (f", seeds with no rising searches {s['empty_seeds']}" if s.get("empty_seeds") else "") + ")")
    for lane in ("products", "skills", "apps"):
        log(f"Discovery Trends [{lane}]: {_st(lane)}")
    L = [f"🧭 <b>Discovery</b> — {TODAY} (independent of Amazon's lists; not posted)",
         f"Google Trends: {len(tr)} product searches kept" + (f" · ⚠️ {tfails} refused" if tfails else ""),
         f"  products: {_st('products')}", f"  skills: {_st('skills')}", f"  apps: {_st('apps')}",
         f"YouTube: {nvid} shopping videos → {len(yt3)} products linked by {discovery.MIN_CREATORS}+ creators"]
    if agree:
        L.append("\n✅ <b>2+ sources agree</b>")
        L += [f"• {_esc(r['name'][:60] or r['product_id'])} — {_esc(r['sources'])}" for r in agree[:8]]
    if yt3:
        L.append("\n🎥 <b>Most-linked by creators this week</b>")
        L += [f"• {_esc(r['name'][:55] or r['product_id'])} — {r['creators']} channels" for r in yt3[:6]]
    if tr:
        L.append("\n🔎 <b>Rising shopping searches</b>")
        L += [f"• {_esc(r['name'][:50])} ({fmt_rise(r['trend_rise'])}, day {r['days_seen']})" for r in tr[:6]]
    for lane, icon, label in (("skills", "🎓", "Skills & courses"), ("apps", "📱", "Apps & software")):
        lr = [r for r in today_rows if r.get("lane") == lane]
        if lr:
            ok = [r for r in lr if r["status"] == "2+ sources"]
            L.append(f"\n{icon} <b>{label}</b> — {len(lr)} rising, {len(ok)} confirmed by YouTube (admin only)")
            L += [f"• {_esc(r['name'][:45])} ({fmt_rise(r['trend_rise'])}"
                  + (f", {r['creators']} channels" if int(r["creators"]) else "") + ")"
                  for r in (ok + [x for x in lr if x not in ok])[:5]]
    if lt["eligible"]:
        L.append(f"\n🧪 <b>Lead test</b>: of {lt['eligible']} items found before Amazon ranked them, "
                 f"{lt['appeared']} reached an Amazon bestseller list within 14 days"
                 + (f" (median {lt['median_lead_days']} days later)" if lt["median_lead_days"] is not None else "") + ".")
    else:
        L.append("\n🧪 Lead test: first results after 14 days of discovery data.")
    send_telegram("\n".join(L))
    if NOW_IST.weekday() == 0 or os.environ.get("BR_READINESS") == "1":     # Mondays: release gates
        leads = store.read("SELLER_LEADS")
        gates = discovery.readiness(old_rows + today_rows, lt, leads.to_dict("records") if not leads.empty else [],
                                    TODAY, BR_B2B_MIN_PRICE)
        send_telegram("🚦 <b>Release readiness</b> (weekly — release a lane only when it shows ✅)\n"
                      + "\n".join(f"{'✅' if ok else '⏳'} <b>{_esc(name)}</b>: {_esc(why)}" for name, ok, why in gates))


# ══════════════════════════════════════════════════════════════════════
# v1.35 AUTOMATION OPPORTUNITIES (weekly, admin only) — for bizopstool
# ══════════════════════════════════════════════════════════════════════
STACKEXCHANGE_KEY = os.environ.get("STACKEXCHANGE_KEY") or ""     # optional: raises the daily limit
GITHUB_API_TOKEN  = os.environ.get("GITHUB_TOKEN") or ""          # GitHub Actions provides this automatically


def _get_json(url, params, headers=None, tries=2):
    for k in range(tries):
        try:
            r = requests.get(url, params=params, headers=headers or {"User-Agent": "bazaar-radar"}, timeout=30)
            if r.status_code == 200:
                return r.json()
            log(f"  {url.split('/')[2]}: HTTP {r.status_code}", "WARN")
            if r.status_code in (403, 429):
                time.sleep(20 * (k + 1))
        except Exception as exc:
            log(f"  {url.split('/')[2]}: {type(exc).__name__}", "WARN")
    return {}


def auto_stackoverflow(days=7):
    """Most-viewed questions of the week with NO accepted answer, any topic (official API)."""
    since = int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp())
    out = []
    for page in (1, 2):
        p = {"order": "desc", "sort": "votes", "accepted": "False", "fromdate": since, "pagesize": 100,
             "page": page, "site": "stackoverflow", "filter": "default"}
        if STACKEXCHANGE_KEY:
            p["key"] = STACKEXCHANGE_KEY
        j = _get_json("https://api.stackexchange.com/2.3/search/advanced", p)
        out += [{"source": "stackoverflow", "text": q.get("title", ""), "weight": q.get("view_count", 0),
                 "url": q.get("link", "")} for q in j.get("items", [])]
        if j.get("backoff"):
            time.sleep(int(j["backoff"]) + 1)
        if not j.get("has_more"):
            break
    log(f"Automation: Stack Overflow {len(out)} unanswered questions this week")
    # Software Recommendations (same company, same API): a whole site of "I need a tool that does X" questions
    since30 = int((datetime.now(timezone.utc) - timedelta(days=30)).timestamp())
    p = {"order": "desc", "sort": "votes", "fromdate": since30, "pagesize": 100, "site": "softwarerecs"}
    if STACKEXCHANGE_KEY:
        p["key"] = STACKEXCHANGE_KEY
    j = _get_json("https://api.stackexchange.com/2.3/questions", p)
    recs = [{"source": "softwarerecs", "text": q.get("title", ""), "url": q.get("link", ""),
             "weight": int(q.get("view_count", 0)) + 20 * int(q.get("score", 0))} for q in j.get("items", [])]
    log(f"Automation: Software Recommendations {len(recs)} tool requests (30 days)")
    return out + recs


def auto_hn(days=30):
    """Hacker News (official Algolia API): 'is there a tool…' asks of the last 30 days."""
    since = int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp())
    out, seen = [], set()
    for q in automation.HN_QUERIES:
        j = _get_json("https://hn.algolia.com/api/v1/search", {"query": q, "tags": "story",
                       "numericFilters": f"created_at_i>{since}", "hitsPerPage": 50})
        for h in j.get("hits", []):
            if h.get("objectID") in seen:
                continue
            seen.add(h.get("objectID"))
            w = int(h.get("points") or 0) + int(h.get("num_comments") or 0)
            if w >= 3:
                out.append({"source": "hn", "text": h.get("title", ""), "weight": w,
                            "url": f"https://news.ycombinator.com/item?id={h.get('objectID')}"})
        time.sleep(1)
    log(f"Automation: Hacker News {len(out)} tool requests")
    return out


def auto_gh_issues(days=90):
    """GitHub: open feature requests created in the last 90 days, most 👍 first (≥ MIN_ISSUE_REACTIONS)."""
    hdr = {"Accept": "application/vnd.github+json", "User-Agent": "bazaar-radar"}
    if GITHUB_API_TOKEN:
        hdr["Authorization"] = f"Bearer {GITHUB_API_TOKEN}"
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    out, seen = [], set()
    for lab in automation.ISSUE_LABELS:
        j = _get_json("https://api.github.com/search/issues",
                      {"q": f'is:issue is:open label:"{lab}" created:>{since} reactions:>={automation.MIN_ISSUE_REACTIONS}',
                       "sort": "reactions-+1", "order": "desc", "per_page": 50}, headers=hdr)
        for it in j.get("items", []):
            if it.get("html_url") in seen:
                continue
            seen.add(it.get("html_url"))
            repo = "/".join(str(it.get("repository_url", "")).split("/")[-2:])
            out.append({"source": "github_issue", "text": it.get("title", ""), "url": it.get("html_url"),
                        "weight": int((it.get("reactions") or {}).get("+1", 0)) + int(it.get("comments") or 0),
                        "repo": repo})
        time.sleep(2.5 if GITHUB_API_TOKEN else 7)
    log(f"Automation: GitHub {len(out)} popular feature requests")
    return out


def auto_trends(today):
    try:
        from pytrends.request import TrendReq
        pt = TrendReq(hl="en-IN", tz=330, timeout=(10, 25))
    except Exception:
        return []
    out = []
    for seed in automation.TREND_OPEN_SEEDS:
        try:
            pt.build_payload([seed], timeframe="today 1-m", geo="IN", cat=0)
            rq = pt.related_queries().get(seed, {}).get("rising")
            if rq is not None and not rq.empty:
                out += [{"source": "gtrends", "text": str(q), "weight": discovery.rise_value(v), "url": ""}
                        for q, v in zip(rq["query"], rq["value"]) if not discovery.BANNED.search(str(q))]
            time.sleep(7 + random.uniform(0, 4))
        except Exception as exc:
            log(f"  Trends '{seed}': {type(exc).__name__}", "WARN"); time.sleep(20)
    log(f"Automation: Google Trends {len(out)} rising tool searches")
    return out


def auto_github(queries):
    """Supply: for each need (its key words), what exists on GitHub. queries: {key: search words}."""
    hdr = {"Accept": "application/vnd.github+json", "User-Agent": "bazaar-radar"}
    if GITHUB_API_TOKEN:
        hdr["Authorization"] = f"Bearer {GITHUB_API_TOKEN}"
    out = {}
    for key, q in queries.items():
        j = _get_json("https://api.github.com/search/repositories",
                      {"q": q, "sort": "stars", "order": "desc", "per_page": 10}, headers=hdr)
        if j:
            out[key] = automation.gh_supply(j.get("total_count", 0), j.get("items", []), words=str(q).split())
        time.sleep(2.5 if GITHUB_API_TOKEN else 7)        # search API: 30/min with token, 10/min without
    return out


BR_AUTO_SUPPLY_CHECKS = int(os.environ.get("BR_AUTO_SUPPLY_CHECKS") or 25)
BR_AUTO_FOCUS = (os.environ.get("BR_AUTO_FOCUS") or "all").strip().lower()      # all | business | developer
BR_AUTO_FOCUS_WORDS = [w.strip() for w in (os.environ.get("BR_AUTO_FOCUS_WORDS") or "").split(",") if w.strip()]
BRAVE_API_KEY = os.environ.get("BRAVE_API_KEY") or ""          # optional: web crowding check (Brave Search API)


def auto_web(queries):
    """Dedicated tool pages on the first results page, via Brave Search API (official; Google's Custom Search
    API is closed to new customers and shuts down 1 Jan 2027). No key → skipped, shown as 'not checked'."""
    if not BRAVE_API_KEY:
        return {}
    out = {}
    for key, q in queries.items():
        j = _get_json("https://api.search.brave.com/res/v1/web/search", {"q": f"{q} tool", "count": 10},
                      headers={"Accept": "application/json", "X-Subscription-Token": BRAVE_API_KEY})
        res = [{"url": x.get("url"), "title": x.get("title")} for x in (j.get("web") or {}).get("results", [])]
        if j:
            out[key] = automation.web_crowding(res)
        time.sleep(1.1)
    return out


def auto_competition(queries, audiences):
    """Competition GitHub can't see: launched products (Hacker News 'Show HN', last 2 years) for every need,
    npm packages for developer needs. → {key: {'show_hn': n, 'npm': n}}"""
    since = int((datetime.now(timezone.utc) - timedelta(days=730)).timestamp())
    out = {}
    for key, q in queries.items():
        e = {}
        j = _get_json("https://hn.algolia.com/api/v1/search", {"query": q, "tags": "show_hn",
                       "numericFilters": f"created_at_i>{since},points>=10", "hitsPerPage": 1})
        e["show_hn"] = int(j.get("nbHits", 0) or 0)
        if audiences.get(key) == "Developer":
            j = _get_json("https://registry.npmjs.org/-/v1/search", {"text": q, "size": 1})
            e["npm"] = int(j.get("total", 0) or 0)
        out[key] = e
        time.sleep(0.5)
    return out


def auto_focus(focus_words):
    """Searches aimed at the focus niche (only when BR_AUTO_FOCUS_WORDS is set)."""
    qs = automation.focus_queries(focus_words)
    if not qs:
        return []
    out, seen = [], set()
    since90 = int((datetime.now(timezone.utc) - timedelta(days=90)).timestamp())
    hdr = {"Accept": "application/vnd.github+json", "User-Agent": "bazaar-radar"}
    if GITHUB_API_TOKEN:
        hdr["Authorization"] = f"Bearer {GITHUB_API_TOKEN}"
    gh_since = (datetime.now(timezone.utc) - timedelta(days=180)).strftime("%Y-%m-%d")
    for q in qs:
        for tag in ("story", "comment"):                       # HN comments hold most "is there a tool…" asks
            j = _get_json("https://hn.algolia.com/api/v1/search", {"query": q, "tags": tag,
                           "numericFilters": f"created_at_i>{since90}", "hitsPerPage": 30})
            for h in j.get("hits", []):
                text = h.get("title") or re.sub(r"<[^>]+>", " ", str(h.get("comment_text", "")))[:300]
                url = f"https://news.ycombinator.com/item?id={h.get('objectID')}"
                if url in seen or not text:
                    continue
                seen.add(url)
                out.append({"source": "hn", "text": text, "url": url,
                            "weight": int(h.get("points") or 0) + int(h.get("num_comments") or 0) + (5 if tag == "comment" else 0)})
            time.sleep(0.5)
        word = q.replace(" tool", "")
        j = _get_json("https://api.github.com/search/issues",
                      {"q": f'"{word}" in:title is:issue is:open created:>{gh_since} reactions:>=3',
                       "sort": "reactions-+1", "order": "desc", "per_page": 30}, headers=hdr)
        for it in j.get("items", []):
            if it.get("html_url") in seen:
                continue
            seen.add(it.get("html_url"))
            title = str(it.get("title", ""))
            if re.search(r"\b(feature|request|add|support|option|allow|would be|enhancement|proposal)\b", title, re.I) or \
                    any(str(l.get("name", "")).lower() in ("enhancement", "feature", "feature request") for l in it.get("labels", [])):
                out.append({"source": "github_issue", "text": title, "url": it.get("html_url"),
                            "weight": int((it.get("reactions") or {}).get("+1", 0)) + int(it.get("comments") or 0)})
        time.sleep(2.5 if GITHUB_API_TOKEN else 7)
        p = {"order": "desc", "sort": "relevance", "q": word, "site": "softwarerecs", "pagesize": 30,
             "fromdate": int((datetime.now(timezone.utc) - timedelta(days=365)).timestamp())}   # old asks aren't current demand
        if STACKEXCHANGE_KEY:
            p["key"] = STACKEXCHANGE_KEY
        j = _get_json("https://api.stackexchange.com/2.3/search/advanced", p)
        out += [{"source": "softwarerecs", "text": x.get("title", ""), "url": x.get("link", ""),
                 "weight": int(x.get("view_count", 0)) + 20 * int(x.get("score", 0))} for x in j.get("items", [])
                if x.get("link") not in seen]
        time.sleep(1)
    log(f"Automation: focus searches ({', '.join(qs)}) → {len(out)} items")
    return out


def main_automation():
    log(f"🛠 BAZAAR RADAR — open needs / automation opportunities · {TODAY}")
    store = Store()
    week = (pd.Timestamp(TODAY) - timedelta(days=pd.Timestamp(TODAY).weekday())).strftime("%Y-%m-%d")
    items = auto_gh_issues() + auto_hn() + auto_stackoverflow() + auto_trends(TODAY) + auto_focus(BR_AUTO_FOCUS_WORDS)
    raw_n = len(items)
    items = [it for it in items if not discovery.BANNED.search(str(it.get("text", ""))) and automation.is_tool_ask(it)]
    new_n = len(items)
    log(f"Automation: {new_n} of {raw_n} items are real tool requests (launches and debugging questions dropped)")
    old_asks = store.read("ASKS")
    items = automation.merge_window(items, old_asks.to_dict("records") if not old_asks.empty else [], TODAY)
    store.write("ASKS", pd.DataFrame(items).astype(str))
    for it in items:
        try:
            it["weight"] = float(it.get("weight") or 0)
        except ValueError:
            it["weight"] = 0.0
    log(f"Automation: {len(items)} requests in the {automation.WINDOW_WEEKS}-week window")
    groups = automation.cluster_needs(items)
    # GitHub supply check only for the strongest groups (rate limits): more sources / requests first
    groups.sort(key=lambda g: (-len({it["source"] for it in g["items"]}), -len(g["items"]),
                               -sum(float(it.get("weight") or 0) for it in g["items"])))
    queries = {" ".join(sorted(g["core"][:3])): " ".join(g["core"][:3]) for g in groups[:BR_AUTO_SUPPLY_CHECKS]}
    supply = auto_github(queries)
    aud = {" ".join(sorted(g["core"][:3])): automation.judge(" ".join(str(it["text"]) for it in g["items"]),
                                                             [b for it in g["items"] for b in automation.bucket_of(it["text"])])["audience"]
           for g in groups[:BR_AUTO_SUPPLY_CHECKS]}
    extra = auto_competition(queries, aud)
    old = store.read("OPPORTUNITIES")
    hist = old[old["week"] != week].to_dict("records") if not old.empty else []
    rows = automation.open_rows_v2(groups[:BR_AUTO_SUPPLY_CHECKS], supply, extra, week, hist, focus=BR_AUTO_FOCUS)
    webq = {" ".join(sorted(g["core"][:3])): automation.display_name(g)[:80] for g in groups[:BR_AUTO_SUPPLY_CHECKS]}
    web = auto_web(webq)
    rows = automation.finalize_v38(rows, {}, web, BR_AUTO_FOCUS_WORDS)
    names = {" ".join(sorted(g["core"][:3])): automation.display_name(g) for g in groups[:BR_AUTO_SUPPLY_CHECKS]}
    vend = {" ".join(sorted(g["core"][:3])): automation.vendor_only(g) for g in groups[:BR_AUTO_SUPPLY_CHECKS]}
    repos_of = {" ".join(sorted(g["core"][:3])): sorted({"/".join(str(it.get("url", "")).split("github.com/")[-1].split("/")[:2])
                                                          for it in g["items"] if "github.com/" in str(it.get("url", ""))})
                for g in groups[:BR_AUTO_SUPPLY_CHECKS]}
    for r in rows:
        r["name"] = names.get(r["bucket"]) or names.get(" ".join(sorted(r["problem"].split()[:3]))) or r["problem"]
        k3 = " ".join(sorted(r["problem"].split()[:3]))
        r["repos"] = ", ".join((repos_of.get(r["bucket"]) or repos_of.get(k3) or [])[:4])
        if vend.get(r["bucket"]) or vend.get(k3):
            r["gap"], r["status"] = "VENDOR-ONLY", "watch"
            r["score"] = round(float(r["score"]) * 0.2, 1)
            r["score_parts"] += " ×0.2 vendor-only (only the product's maker can build it)"
    rows.sort(key=lambda r: (r["gap"] == "VENDOR-ONLY", -float(r["score"])))
    new = pd.DataFrame(rows).astype(str)
    keep = old[old["week"] != week] if not old.empty else old
    store.write("OPPORTUNITIES", pd.concat([keep, new], ignore_index=True) if not keep.empty else new)
    if store.read("WAITLIST").empty:
        store.write("WAITLIST", pd.DataFrame([{"bucket": "(example — copy a 'bucket' value from OPPORTUNITIES)", "page_url": "",
                                               "live_since": "", "shown": "", "positive": "", "signups": "",
                                               "notes": "shown = people you showed it to directly (Telegram, seller groups, email); "
                                                        "positive = said they'd use/pay or joined; signups = organic waitlist sign-ups"}]))
    wl = store.read("WAITLIST")
    verdicts = automation.waitlist_verdict_v2(wl.to_dict("records") if not wl.empty else [])
    by_src = {}
    for it in items:
        by_src[it["source"]] = by_src.get(it["source"], 0) + 1
    L = [f"🛠 <b>What people want built</b> — week of {week} · v{VERSION} (admin only · for bizopstool)",
         "Requests read: " + " · ".join(f"{k} {v}" for k, v in sorted(by_src.items())) + f" → {len(groups)} distinct needs"
         + (f" · focus words: {', '.join(BR_AUTO_FOCUS_WORDS)}" if BR_AUTO_FOCUS_WORDS else " · ⚠️ no focus words set (BR_AUTO_FOCUS_WORDS)")
         + ("" if BRAVE_API_KEY else " · web crowding: not checked (no BRAVE_API_KEY)")]
    strong = [r for r in rows if r["confidence"] in ("Medium", "High") and r["gap"] != "VENDOR-ONLY"]
    vendor = [r for r in rows if r["gap"] == "VENDOR-ONLY"]
    weak = [r for r in rows if r["confidence"] == "Low" and r["gap"] != "VENDOR-ONLY"]
    L.append(f"Real tool requests: {new_n} new of {raw_n} items · {len(items)} in the {automation.WINDOW_WEEKS}-week memory · "
             f"{len(strong)} needs with enough evidence")
    if not strong:
        L.append("\n<b>No need has enough evidence yet</b> (4+ vote-weighted asks from 2+ sources, or one heavily "
                 "voted request). Evidence accumulates over 8 weeks.")
    for r in strong[:6]:
        star = "⭐" if r["status"].startswith("SHORTLIST") else "🔗"
        comp = []
        if r["web_tool_pages"] >= 0: comp.append(f"{r['web_tool_pages']} tool sites on page 1" + (f" ({r['web_examples']})" if r["web_examples"] else ""))
        if r["commercial"]: comp.append(f"apps: {r['commercial']}")
        if r["show_hn_launches"]: comp.append(f"{r['show_hn_launches']} launched (Show HN)")
        if r["npm_packages"]: comp.append(f"{r['npm_packages']} npm pkgs")
        if r["gh_easy"]: comp.append(f"{r['gh_easy']} easy GitHub tools")
        L.append(f"\n{star} <b>{_esc(r['name'])}</b> [{r['audience']}] — {r['gap']} · confidence {r['confidence']} · effort {r['effort']}"
                 + (" · 🎯 focus" if r["fits_focus"] and BR_AUTO_FOCUS_WORDS else "")
                 + (" · 📊 data edge" if str(r["data_edge"]) == "True" else "") + (" · ⚠️ regulated" if r["regulated"] else ""))
        L.append(f"   evidence: {r['requests']} asks ≈ {r.get('eff_asks')} counting votes"
                 + (f" ({r.get('votes')} 👍/points)" if int(r.get('votes') or 0) else "") + f" · sources {_esc(r['sources'])}")
        L.append(f"   score {r['score']} = {_esc(r['score_parts'])}")
        L.append(f"   competition: {_esc('; '.join(comp) or 'none found')}")
        if r.get("repos"):
            L.append(f"   repos: {_esc(r['repos'])}")
        if r["links"]:
            L.append("   asks: " + " ".join(f'<a href="{_esc(u)}">[{n + 1}]</a>' for n, u in enumerate(str(r["links"]).split()[:3])))
        if r["reusable_code"]:
            L.append(f"   ♻️ {_esc(r['reusable_code'][:110])}")
    if vendor:
        L.append("\n🏢 <i>Vendor-only (real demand, but only the product's maker can build it):</i> "
                 + _esc(" · ".join(f"{r['name'][:45]} ({r.get('votes', 0)} votes)" for r in vendor[:4])))
    if weak:
        L.append("\n<i>Single signals (not evidence yet — watch only):</i> "
                 + _esc(" · ".join(r["name"][:45] for r in weak[:6])))
    L.append("\nBUILD = nothing exists · PACKAGE = exists, not easy · CROWDED · HARD = platform access · VENDOR-ONLY = in-app change only the maker can do · "
             "UNPROVEN = too little evidence (needs 4+ asks from 2+ sources) · ⭐ = 3 wk + 2 sources + Medium confidence · 🎯 = matches your focus words (a boost, not a filter)")
    if verdicts:
        L.append("\n<b>Demand tests</b> (rate among people shown directly — not traffic)")
        L += [f"{'✅ BUILD' if ok else '⏳'} {_esc(line)}" for _, ok, line in verdicts]
    L.append("Licences: MIT/Apache/BSD = reuse with credit · GPL = must open your code · none = do NOT reuse.")
    send_telegram("\n".join(L))


# ══════════════════════════════════════════════════════════════════════
# v1.46 TOOL WATCH — weekly runner: demand signals → ready-to-copy tickets for the bizopstool team
# ══════════════════════════════════════════════════════════════════════
BIZOPS_SITE      = (os.environ.get("BIZOPS_SITE") or "").strip().rstrip("/")     # e.g. https://bizopstool.com
GSC_SITE         = (os.environ.get("GSC_SITE") or "").strip()                    # Search Console property, e.g. sc-domain:bizopstool.com
BR_TW_TICKETS    = int(os.environ.get("BR_TW_TICKETS") or 5)                      # new tickets per week
BR_TW_MAX_OPEN   = int(os.environ.get("BR_TW_MAX_OPEN") or 8)                     # team backlog cap (tickets not yet live)
BR_TW_WEB_CHECKS = int(os.environ.get("BR_TW_WEB_CHECKS") or 12)                  # Brave page-1 checks per week
BR_TW_SHAPE_CHECKS = int(os.environ.get("BR_TW_SHAPE_CHECKS") or 10)              # Google Trends demand-curve checks per week
BR_TW_MIN_SCORE  = float(os.environ.get("BR_TW_MIN_SCORE") or 25)                 # quality bar for non-engine tickets
BR_TW_ANCHOR     = (os.environ.get("BR_TW_ANCHOR") or toolwatch.ANCHOR).strip()   # term every query is compared with
toolwatch.ANCHOR = BR_TW_ANCHOR
toolwatch.TINY_REL = float(os.environ.get("BR_TW_TINY_REL") or toolwatch.TINY_REL)
toolwatch.SPIKE_SHARE = float(os.environ.get("BR_TW_SPIKE_SHARE") or toolwatch.SPIKE_SHARE)
_SITEMAP = {}


def _tw_retry(fn, what, tries=2):
    """Google Trends rate-limits (HTTP 429) often: wait a minute and retry the SAME request once before giving up on it."""
    for i in range(tries):
        try:
            return True, fn()
        except Exception as exc:
            rate = "TooMany" in type(exc).__name__ or "429" in str(exc)
            log(f"  Trends {what}: {type(exc).__name__}" + (" (rate limit)" if rate else ""), "WARN")
            if i + 1 < tries:
                time.sleep(60 if rate else 15)
    return False, None


def _tw_client():
    try:
        from pytrends.request import TrendReq
        return TrendReq(hl="en-IN", tz=330, timeout=(10, 25))
    except Exception as exc:
        log(f"Tool Watch: pytrends unavailable ({type(exc).__name__}) — Trends feed skipped", "WARN")
        return None


def tw_trends(seeds):
    """Google Trends India, last 30 days: rising searches around each seed, plus the steady TOP searches for the seller seeds
    (rising = fast growth from a tiny base by construction; top = established demand) →
    ([{'query','rise','seed','kind','value'}], seeds lost)."""
    pt = _tw_client()
    if pt is None:
        return [], 0
    out, lost = [], 0
    for seed in seeds:
        def one(seed=seed):
            pt.build_payload([seed], timeframe="today 1-m", geo="IN", cat=0)
            return pt.related_queries().get(seed, {}) or {}
        ok, got = _tw_retry(one, f"'{seed}'")
        if not ok:
            lost += 1
            if lost >= 3:
                log("Tool Watch: Google Trends keeps refusing — stopping the Trends feed for this week", "WARN")
                break
        else:
            ris, top = got.get("rising"), got.get("top")
            if ris is not None and not getattr(ris, "empty", True):
                out += [{"query": str(q), "rise": discovery.rise_value(v), "seed": seed, "kind": "rising", "value": None}
                        for q, v in zip(ris["query"], ris["value"])]
            if seed in toolwatch.SELLER_SEEDS and top is not None and not getattr(top, "empty", True):
                out += [{"query": str(q), "rise": 0.0, "seed": seed, "kind": "top", "value": float(v)}
                        for q, v in zip(top["query"], top["value"])]
        time.sleep(7 + random.uniform(0, 4))
    log(f"Tool Watch: Google Trends {sum(1 for x in out if x['kind'] == 'rising')} rising + {sum(1 for x in out if x['kind'] == 'top')} steady searches from {len(seeds)} seeds" + (f" ({lost} seed(s) lost to rate limits)" if lost else ""))
    return out, lost


def tw_shapes(queries, anchor=None, cache=None):
    """{query[:90]: shape} — Google Trends interest over the last 90 days. Request 1 is the query ALONE (full 0–100 resolution,
    so a spike or a trickle is visible); request 2 (only for steady curves) compares it with an anchor term for volume.
    `cache` ({query: shape} from last week) answers without a request. Tells a real, steady search from a tiny base or a spike."""
    anchor = anchor or BR_TW_ANCHOR
    cache = cache or {}
    uniq = list(dict.fromkeys(str(x)[:90] for x in queries))
    need = [q for q in uniq if q not in cache and q.lower() != anchor.lower()]
    pt = _tw_client() if need else None
    out, fails = {q: cache[q] for q in uniq if q in cache}, 0
    if need and pt is None:
        return out
    for q in need:
        def solo(q=q):
            pt.build_payload([q], timeframe="today 3-m", geo="IN", cat=0)
            return pt.interest_over_time()
        ok, df = _tw_retry(solo, f"curve '{q[:30]}'")
        time.sleep(7 + random.uniform(0, 4))
        if not ok:
            fails += 1
            if fails >= 3:
                log("Tool Watch: Google Trends keeps refusing — remaining curves unchecked", "WARN")
                break
            continue
        if df is None:
            log(f"  curve '{q[:40]}': no answer from Google Trends — left unverified", "WARN")
            continue
        if getattr(df, "empty", True):
            # Google answers "not enough search volume" with an empty table: that IS the tiny verdict (live run 13 Nov: 3 of 9 searches)
            out[q] = {"label": "tiny", "rel": None, "recent_share": None, "avg": 0.0, "active": 0.0, "nodata": True}
            log(f"  curve '{q[:40]}': tiny (Google Trends has no data — too few searches)")
            continue
        if q not in df.columns:
            log(f"  curve '{q[:40]}': answer had no column for it — left unverified", "WARN")
            continue
        sh = toolwatch.shape_from_series(df[q].tolist())
        if sh["label"] not in ("spike", "unknown"):
            def vs(q=q):
                pt.build_payload([q, anchor], timeframe="today 3-m", geo="IN", cat=0)
                return pt.interest_over_time()
            ok2, df2 = _tw_retry(vs, f"volume '{q[:30]}'")
            time.sleep(7 + random.uniform(0, 4))
            if ok2 and df2 is not None and not getattr(df2, "empty", True) and q in df2.columns and anchor in df2.columns:
                sh = toolwatch.with_volume(sh, df2[q].tolist(), df2[anchor].tolist())
        out[q] = sh
        log(f"  curve '{q[:40]}': {sh['label']}" + (f" (vs anchor {sh['rel']:.3f}" if sh.get("rel") is not None else " (alone")
            + f", last-14-days share {sh['recent_share']:.2f}, active {sh['active']:.2f})")
    log(f"Tool Watch: demand curves {len(out)}/{len(uniq)} searches ({sum(1 for q in uniq if q in cache)} reused from last week, "
        f"{len(need)} asked for, {sum(1 for q in need if q not in out)} unanswered)")
    return out


def tw_live(slug):
    """Is /tools/<slug> published? Page answers 200 with the tool's own words in it (not a 404 or an empty app
    shell), or the slug is listed in sitemap.xml (covers client-rendered sites)."""
    if not BIZOPS_SITE:
        return False
    if BIZOPS_SITE not in _SITEMAP:
        try:
            r = requests.get(f"{BIZOPS_SITE}/sitemap.xml", timeout=15, headers={"User-Agent": "bazaar-radar-check"})
            _SITEMAP[BIZOPS_SITE] = r.text if r.status_code == 200 else ""
        except Exception:
            _SITEMAP[BIZOPS_SITE] = ""
    if f"{toolwatch.SITE_PATH}{slug}" in _SITEMAP[BIZOPS_SITE] and slug:
        return True
    try:
        r = requests.get(f"{BIZOPS_SITE}{toolwatch.SITE_PATH}{slug}", timeout=15, allow_redirects=True,
                         headers={"User-Agent": "Mozilla/5.0 (compatible; bazaar-radar-check)"})
    except Exception:
        return False
    if r.status_code != 200 or len(r.text) < 1500:
        return False
    title = re.search(r"<title[^>]*>(.*?)</title>", r.text, re.I | re.S)
    if title and re.search(r"\b(404|not found)\b", title.group(1), re.I):
        return False
    words = [w for w in slug.split("-") if len(w) >= 4][:3]
    low = r.text.lower()
    return bool(words) and any(w in low for w in words)


def tw_gsc(days=28):
    """Search Console rows (page, clicks, impressions) for the last `days` days — optional; None when not set up.
    Needs: GSC_SITE, the Search Console API enabled in the Google Cloud project, and the service-account e-mail
    (client_email in GOOGLE_CREDS_JSON) added as a user on the Search Console property."""
    if not (GSC_SITE and GOOGLE_CREDS_JSON):
        return None
    try:
        import urllib.parse
        from google.oauth2.service_account import Credentials
        from google.auth.transport.requests import AuthorizedSession
        info = json.loads(GOOGLE_CREDS_JSON)
        creds = Credentials.from_service_account_info(info, scopes=["https://www.googleapis.com/auth/webmasters.readonly"])
        sess = AuthorizedSession(creds)
        end = datetime.now(timezone.utc).date() - timedelta(days=3)          # Search Console lags 2–3 days
        start = end - timedelta(days=days - 1)
        url = f"https://www.googleapis.com/webmasters/v3/sites/{urllib.parse.quote(GSC_SITE, safe='')}/searchAnalytics/query"
        rows, start_row = [], 0
        while True:
            r = sess.post(url, json={"startDate": start.isoformat(), "endDate": end.isoformat(), "dimensions": ["page"],
                                     "rowLimit": 1000, "startRow": start_row}, timeout=60)
            if r.status_code != 200:
                log(f"Search Console HTTP {r.status_code}: {r.text[:200]} — add {info.get('client_email', 'the service account')} "
                    f"as a user on the property and enable the Search Console API", "WARN")
                return None
            batch = r.json().get("rows", [])
            rows += batch
            if len(batch) < 1000:
                break
            start_row += 1000
        log(f"Tool Watch: Search Console {len(rows)} page rows ({start} → {end})")
        return rows
    except Exception as exc:
        log_tb("Tool Watch: Search Console", exc)
        return None


def main_toolwatch():
    log(f"🧰 BAZAAR RADAR — Tool Watch · {TODAY}")
    store = Store()
    week = toolwatch.week_start(TODAY)
    trk = store.read("TOOL_TICKETS")
    rows = toolwatch.clean_rows(trk.to_dict("records") if not trk.empty else [])
    for r in rows:
        for col in toolwatch.TICKET_COLS:
            r.setdefault(col, "")
    seen_df = store.read("TOOLWATCH_SEEN")
    seen_rows = toolwatch.clean_rows(seen_df.to_dict("records") if not seen_df.empty else [])
    # 1) what happened to earlier tickets: pages that went live, search numbers, keep/kill (all automatic)
    gsc = tw_gsc()
    slugs = [r["slug"] for r in rows if r.get("slug")]
    stats = toolwatch.stats_by_slug(gsc, slugs) if gsc is not None else None
    rows, events = toolwatch.update_tracker(rows, TODAY, live_fn=tw_live if BIZOPS_SITE else None, stats=stats)
    # 2) the three feeds
    raw, _lost = tw_trends(toolwatch.TREND_SEEDS)
    seen = {r["key"]: r for r in seen_rows if r.get("key")}
    rejected = []
    tcands = toolwatch.trend_candidates(raw, seen, TODAY, rejected=rejected)
    ecands = toolwatch.engine_candidates(TODAY)
    evidence = toolwatch.engine_evidence(raw, ecands) if raw else None     # None = Trends gave nothing, so no claim either way
    ev_q = {e["query"] for e in (evidence or [])}
    tcands = [c for c in tcands if c["query"] not in ev_q]                 # a search that matches a Wave-1 tool is evidence for it, not a second ticket
    for c in ecands:
        c["evidence"] = [e for e in (evidence or []) if e["engine_key"] == c["key"]]
    n_top_raw = sum(1 for x in raw if x.get("kind") == "top")
    log(f"Tool Watch: steady searches {n_top_raw} → {sum(1 for c in tcands if c.get('kind') == 'top')} tool-shaped candidates; "
        f"{len(evidence or [])} match a Wave-1 tool" + "".join(f"\n    evidence: {e['engine_key']} ← '{e['query']}' ({e['kind']} for '{e['seed']}')" for e in (evidence or [])[:6]))
    seen_rows = toolwatch.update_seen(seen_rows, tcands, TODAY)
    opp = store.read("OPPORTUNITIES")
    acands = toolwatch.ask_candidates(toolwatch.clean_rows(opp.to_dict("records") if not opp.empty else []), TODAY)
    cands = ecands + tcands + acands
    have = {r.get("key") for r in rows}
    fresh = [c for c in cands if c["key"] not in have]
    # 3) demand curves (Google Trends, 90 days vs an anchor term) for the strongest new candidates + the engine tools,
    #    because a % rise alone cannot tell a real trend from a tiny base or a news spike
    #    Last week's curves are reused (a week does not change a 90-day curve), so the weekly request limit goes to NEW searches
    #    and the strongest unchecked ones are not starved by the same top-10 every week.
    cache = {}
    prev = store.read("TOOL_CANDIDATES")
    if not prev.empty:
        limit = (datetime.strptime(TODAY, "%Y-%m-%d") - timedelta(days=35)).strftime("%Y-%m-%d")
        for r in prev.to_dict("records"):
            lab = str(r.get("shape", ""))
            if lab in ("ok", "tiny", "spike") and str(r.get("week", "")) >= limit and str(r.get("query", "")):
                def _f(x):
                    try:
                        return float(x) if str(x) not in ("", "nan", "None") else None
                    except ValueError:
                        return None
                cache[str(r["query"])[:90]] = {"label": lab, "rel": _f(r.get("rel_volume")), "recent_share": _f(r.get("recent_share")),
                                               "avg": None, "active": _f(r.get("active_days"))}
    pre = sorted(((toolwatch.score(c)[0], c) for c in fresh if c["type"] != "engine"), key=lambda x: -x[0])
    pre_c = [c for _, c in pre]
    cached_c = [c for c in pre_c if c["query"][:90] in cache]
    uncached = [c for c in pre_c if c["query"][:90] not in cache]
    to_check = uncached[:BR_TW_SHAPE_CHECKS]
    skipped = len(uncached) - len(to_check)
    targets = cached_c + to_check + [c for c in fresh if c["type"] == "engine"]
    shapes = tw_shapes([c["query"] for c in targets], cache=cache)
    for c in targets:
        c["shape"] = shapes.get(c["query"][:90])
    refused = sum(1 for c in to_check if c["shape"] is None)
    # 4) page-1 crowding (Brave) for the best of what is left (spikes already sank in the ranking)
    pre2 = sorted(((toolwatch.score(c)[0], c) for c in fresh if c["type"] != "engine"), key=lambda x: -x[0])
    check = [c for _, c in pre2][:BR_TW_WEB_CHECKS]
    web = auto_web({c["key"]: c["query"] for c in check}) if check else {}
    for c in check:
        w = web.get(c["key"])
        if w:
            c["web_pages"], c["web_examples"] = w["web_tool_pages"], w["web_examples"]
    scored = sorted(((*toolwatch.score(c, web.get(c["key"])), c) for c in cands), key=lambda x: -x[0])
    for sc_, parts, c in scored[:12]:
        log(f"  cand {sc_:5.1f} [{c['type']:6}] {c['query'][:46]:46} {parts[:150]}")
    made, st = toolwatch.pick(scored, rows, TODAY, n=BR_TW_TICKETS, max_open=BR_TW_MAX_OPEN, min_score=BR_TW_MIN_SCORE)
    ids = toolwatch.next_ids(rows, TODAY, len(made))
    all_slugs = [c["slug"] for c in ecands] + [c["slug"] for _, _, c in made if c["type"] != "engine"]
    seller_slugs = [c["slug"] for c in ecands] + [c["slug"] for _, _, c in made if c.get("seller") and c["type"] != "engine"]
    tickets = []
    for (sc_, parts, c), tid in zip(made, ids):
        tk = toolwatch.make_ticket(c, tid, TODAY, site=BIZOPS_SITE, score_val=sc_, parts=parts,
                                   neighbours=toolwatch.neighbours_for(c, all_slugs, seller_slugs))
        tickets.append(tk)
        rows.append(tk["row"])
    rules_key = f"rules:v{toolwatch.STANDING_VERSION}"
    first_run = not any(r.get("key") == rules_key for r in rows)
    rules = toolwatch.standing_rules(BIZOPS_SITE)
    if first_run:
        rows.append({**{c: "" for c in toolwatch.TICKET_COLS}, "ticket_id": "RULES", "created": TODAY, "key": rules_key,
                     "type": "rules", "title": "Standing rules for every ticket", "status": "SENT", "text": rules})
    resend = os.environ.get("BR_TW_RESEND") == "1"
    again = [r for r in rows if resend and r.get("type") != "rules" and r.get("created", "") >= week and r.get("text")
             and r.get("status") == "NEW" and r["ticket_id"] not in {t["id"] for t in tickets}]
    # 4) save first (so a Telegram hiccup can never cause duplicate or lost tickets), then send
    store.write("TOOL_TICKETS", pd.DataFrame(rows)[toolwatch.TICKET_COLS].astype(str))
    if seen_rows:
        store.write("TOOLWATCH_SEEN", pd.DataFrame(seen_rows).astype(str))
    store.write("TOOL_CANDIDATES", pd.DataFrame([{"week": week, "key": c["key"], "type": c["type"], "title": c["title"], "query": c["query"],
                                                  "score": sc_, "why_score": parts, "shape": (c.get("shape") or {}).get("label", ""),
                                                  "rel_volume": "" if (c.get("shape") or {}).get("rel") is None else f"{c['shape']['rel']:.3f}",
                                                  "recent_share": "" if (c.get("shape") or {}).get("recent_share") is None else f"{c['shape']['recent_share']:.2f}",
                                                  "active_days": "" if (c.get("shape") or {}).get("active") is None else f"{c['shape']['active']:.2f}",
                                                  "kind": c.get("kind", c["type"]),
                                                  "ticketed": str(any(c["key"] == t["row"]["key"] for t in tickets))}
                                                 for sc_, parts, c in scored[:60]]).astype(str))
    pf = toolwatch.portfolio(rows, TODAY, have_site=bool(BIZOPS_SITE), have_gsc=gsc is not None)
    nudge = toolwatch.nudge_text(rows, TODAY)
    st.update({"events": len(toolwatch.upcoming_events(TODAY)), "trend_raw": sum(1 for x in raw if x.get("kind", "rising") == "rising"),
               "trend_kept": len(tcands), "asks": len(acands), "web_checked": bool(web), "cap": BR_TW_MAX_OPEN,
               "skipped": skipped, "refused": refused, "shape_cap": BR_TW_SHAPE_CHECKS})
    made_keys = {c["key"] for _, _, c in made}
    considered = [(sc_, parts, c) for sc_, parts, c in scored if c["type"] != "engine" and c["key"] not in made_keys and c["key"] not in have][:5]
    send_telegram(toolwatch.build_digest(week, made, st, pf, events, nudge, first_run, filtered=rejected, considered=considered, evidence=evidence))
    if first_run:
        send_telegram(f"<pre>{_esc(rules)}</pre>")
    for t in tickets:
        for part in t["parts"]:
            send_telegram(f"<pre>{_esc(part)}</pre>")
    for r in again:                      # the stored box when there is one; older tickets: the full text split into parts (never cut off)
        parts = r["box"].split(toolwatch.PART_MARK) if r.get("box") else toolwatch.pack(str(r["text"]).split("\n\n"), toolwatch.BOX_LIMIT, r["ticket_id"])
        for part in parts:
            send_telegram(f"<pre>{_esc(part)}</pre>")
    if tickets or again:
        os.makedirs(LOCAL_OUT_DIR, exist_ok=True)
        path = os.path.join(LOCAL_OUT_DIR, f"TOOLWATCH_{TODAY}.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(f"# Tool Watch — tickets for the bizopstool team ({TODAY})\n\n"
                     + (f"## Standing rules\n\n```\n{rules}\n```\n\n" if first_run else "")
                     + "\n\n---\n\n".join([t["md"] for t in tickets] + [r["text"] for r in again]) + "\n")
        send_telegram_document(path, caption=f"Tool Watch {TODAY} — all tickets in full (same as the boxes above)")
    log(f"Tool Watch: {len(tickets)} new tickets · {len(events)} tracker events · backlog {st['open'] + len(tickets)}/{BR_TW_MAX_OPEN}")


INPUT_TABS = {
    "COMMISSION": lambda: pd.DataFrame({"category_slug": list(CATEGORIES), "commission_pct": [""] * len(CATEGORIES),
                                        "note": ["type your rate from Associates Central → Commission Income Statement"] * len(CATEGORIES)}),
    "SALES_ANCHORS": lambda: pd.DataFrame([{"date": "YYYY-MM-DD", "asin": "(example — replace)", "bought_past_month": "",
                                            "note": "open any Amazon product page from AMZ_BESTSELLERS, copy 'N+ bought in past month' (N only) with that day's date"}]),
    "SELLER_LEADS": lambda: pd.DataFrame([{"seller": "(example — replace)", "contact": "", "channel": "WhatsApp/email/LinkedIn",
                                           "date_sent": "", "replied": "", "price_inr_month": "", "most_useful_section": "",
                                           "notes": "one row per seller you sent the brief to; replied = yes / no; price = what THEY said"}]),
    "AFF_ACTUALS": lambda: pd.DataFrame([{"week": "YYYY-MM-DD", "group": "", "clicks": "", "ordered_items": "", "earnings_inr": "",
                                          "note": "copy weekly from Associates Central reports"}]),
}


def ensure_input_tabs(store, astore=None):
    """Create the user-input tabs once (never overwritten). COMMISSION / AFF_ACTUALS → affiliate sheet."""
    astore = astore or store
    for tab, mk in INPUT_TABS.items():
        st = astore if tab in ("COMMISSION", "AFF_ACTUALS") else store
        if st.read(tab).empty:
            st.write(tab, mk())


def main_estimate():
    """On demand: 3-month earning ranges for chosen ASINs (BR_ESTIMATE_ASINS) or the top 5 signals."""
    import estimate
    log(f"📊 BAZAAR RADAR — opportunity estimate · {TODAY}")
    store = Store()
    astore = affiliate_store(store)
    ensure_input_tabs(store, astore)
    data = {t: store.read(t) for t in ("HISTORY", "TREND_SIGNALS", "DETAIL_HISTORY", "CALCULATOR", "GTRENDS_STATES",
                                       "SALES_ANCHORS")}
    data.update({t: astore.read(t) for t in ("COMMISSION", "AFF_ACTUALS")})
    if data["HISTORY"].empty:
        send_telegram("📊 Estimate: no HISTORY yet."); return
    asins = [norm_asin(a) for a in (os.environ.get("BR_ESTIMATE_ASINS") or "").replace(" ", "").split(",") if a]
    asins = asins or estimate.top_asins(data, 5)
    members = int(os.environ.get("AFF_MEMBERS") or 0)
    rows = []
    for a in asins:
        r = estimate.analyze(a, data, members=members, today=TODAY)
        send_telegram(estimate.report(r, html=True))
        rows.append({"date": TODAY, **{k: (str(v) if isinstance(v, (list, tuple, dict)) else v) for k, v in r.items()}})
    old = store.read("ESTIMATES")
    new = pd.DataFrame(rows).astype(str)
    store.write("ESTIMATES", pd.concat([old, new], ignore_index=True) if not old.empty else new)


def main():
    if BR_MODE == "toolwatch":
        return main_toolwatch()
    if BR_MODE == "automation":
        return main_automation()
    if BR_MODE == "discover":
        return main_discover()
    if BR_MODE == "drip":
        return main_drip()
    if BR_MODE == "growth":
        return main_growth()
    if BR_MODE == "operator":
        return main_operator()
    if BR_MODE == "vendor":
        return main_vendor()
    if BR_MODE == "estimate":
        return main_estimate()
    if BR_MODE == "sourcing":
        return main_sourcing()
    if BR_MODE == "affiliate":
        return main_affiliate()
    if BR_MODE == "brief":
        return main_brief()
    if BR_MODE == "states":
        return main_states()
    if os.environ.get("GITHUB_EVENT_NAME") == "schedule":
        # backup schedule: the Cloudflare Worker normally starts this run on time — don't fetch twice a day
        h0 = Store().read(SHEET_HISTORY)
        if not h0.empty and (h0["date"].astype(str) == TODAY).any():
            log(f"Backup schedule: today's data ({TODAY}) already fetched — skipping (avoids extra Amazon requests)")
            return
    log("=" * 55)
    log(f"📡 BAZAAR RADAR v{VERSION} — {TODAY} IST · curl_cffi={HAS_CURL_CFFI}")
    log(f"Categories: {len(CATEGORIES)} · lists: {', '.join(LISTS)}")
    log("=" * 55)
    t0 = time.time()
    store = Store()
    written = {}
    try:                                         # v1.82: categories an open custom radar needs join today's fetch
        _need = custom_radar.categories_needed(affiliate_store(store).read("CUSTOM_RADARS"))
        _add = [k for k in _need if k not in CATEGORIES][:custom_radar.MAX_EXTRA_CATS]
        for k in _add:
            CATEGORIES[k] = _need[k]
        if _add:
            log(f"Custom radars add {len(_add)} categories: {', '.join(_add)}")
    except Exception as exc:
        log_tb("custom radar categories", exc)

    try:
        _h_prior = store.read(SHEET_HISTORY)
    except Exception:
        _h_prior = None
    frames, amz_stats = fetch_amazon_lists(_h_prior)
    tab_map = {"bestsellers": "AMZ_BESTSELLERS", "movers": "AMZ_MOVERS", "new_releases": "AMZ_NEW_RELEASES"}
    for k, tab in tab_map.items():
        try: written[tab] = store.write(tab, frames[k])
        except Exception as exc: log_tb(f"write {tab}", exc)

    gt = pd.DataFrame(fetch_trending_rss() + fetch_rising_queries())
    try:
        written["GTRENDS"] = store.write("GTRENDS", gt)
        if not gt.empty:                                   # keep rising searches across days
            gh = store.read("GTRENDS_HISTORY")
            gh = gh[gh["date"] != TODAY] if not gh.empty else gh
            gh = pd.concat([gh, gt.astype(str)], ignore_index=True) if not gh.empty else gt.astype(str)
            cutoff = (NOW_IST - timedelta(days=HISTORY_DAYS)).strftime("%Y-%m-%d")
            written["GTRENDS_HISTORY"] = store.write("GTRENDS_HISTORY", gh[gh["date"] >= cutoff])
            archive_today("gtrends", gt)
    except Exception as exc: log_tb("write GTRENDS", exc)

    signals, heat = pd.DataFrame(), pd.DataFrame()
    try:
        hist = update_history(_h_prior if _h_prior is not None else store.read(SHEET_HISTORY), frames)
        written[SHEET_HISTORY] = store.write(SHEET_HISTORY, hist)
        try:                                     # forward test: resolve pick/baseline ranks daily
            trk = store.read("PICKS")
            if not trk.empty:
                trk = picks.update_tracking(trk, hist)
                written["PICKS"] = store.write("PICKS", trk)
                _fs = picks.arm_scorecard(trk)           # v1.50/1.51: hit AND alive, rank-matched, non-festival cohorts + 95% CI, per arm
                written["PICK_SCORECARD"] = store.write("PICK_SCORECARD", _fs if not _fs.empty else picks.scorecard(trk))
                _mv = picks.momentum_verdict(trk)        # the pre-registered verdict is about the momentum arm only
                if _mv:
                    PICK_LINE.append(_mv)
                for _fl in (picks.fair_line(_fs), picks.durable_line(_fs)):
                    if _fl:
                        PICK_LINE.append(_fl)
        except Exception as exc:
            log_tb("pick tracking", exc)
        signals = compute_signals(hist, frames)
        signals, _priv = split_public(signals)   # v1.82: a client's categories never reach public posts, the bot or your calculator
        written["RADAR_SIGNALS"] = store.write("RADAR_SIGNALS", _priv if len(_priv) else
                                               pd.DataFrame([{"asin": "", "title": "", "category_slug": ""}]))   # never stale
        if len(_priv):
            log(f"Custom-radar categories: {len(_priv)} products kept out of public signals")
        heat = category_heat(signals)
        written["TREND_SIGNALS"] = store.write("TREND_SIGNALS", signals)
        written["CATEGORY_HEAT"] = store.write("CATEGORY_HEAT", heat)
        archive_today("history", hist[hist["date"] == TODAY])
        archive_today("signals", signals)
        log(f"History: {hist['date'].nunique() if not hist.empty else 0} days · {len(signals)} scored ASINs")
    except Exception as exc:
        log_tb("analysis", exc)

    # ── Product-page details for the top-N signals (MRP, discount, bought/month, sellers)
    try:
        if not signals.empty and BR_DETAIL_TOP_N > 0:
            det = fetch_details(detail_targets(signals, frames, BR_DETAIL_TOP_N, TODAY))
            if not det.empty:
                written["AMZ_DETAILS"] = store.write("AMZ_DETAILS", det)
                dh = store.read("DETAIL_HISTORY")
                dh = dh[dh["date"] != TODAY] if not dh.empty else dh
                dh = pd.concat([dh, det.astype(str)], ignore_index=True) if not dh.empty else det.astype(str)
                cutoff = (NOW_IST - timedelta(days=HISTORY_DAYS)).strftime("%Y-%m-%d")
                dh = dh[dh["date"] >= cutoff]
                written["DETAIL_HISTORY"] = store.write("DETAIL_HISTORY", dh)
                signals = enrich_signals(signals, det, dh)
                written["TREND_SIGNALS"] = store.write("TREND_SIGNALS", signals)
    except Exception as exc:
        log_tb("product details", exc)

    # ── Compliance flags (REVIEW REQUIRED, never "cleared") + competition note
    try:
        if not signals.empty:
            signals["compliance"] = [compliance.compliance_flags(t, c) for t, c in
                                     zip(signals["title"], signals.get("category_slug", signals["category"]))]
            signals["seasonal"] = [compliance.seasonal_flag(t) for t in signals["title"]]
            import season
            signals["season_window"] = [season.window(f, TODAY)["note"] for f in signals["seasonal"]]
            signals["competition"] = [compliance.competition_note(s_, b_) for s_, b_ in
                                      zip(signals.get("seller_offers", [None] * len(signals)),
                                          signals.get("bought_past_month_min", [None] * len(signals)))]
            # v1.50: can a RESELLER source this? (brand / formulated / dangerous goods). Affiliate is unaffected.
            _rg = [resell_gate.check(t, c) for t, c in zip(signals["title"], signals.get("category_slug", signals["category"]))]
            signals["resell_ok"] = [r["ok"] for r in _rg]
            signals["resell_note"] = [r["reason"] for r in _rg]
            import stock_gate
            _g = stock_gate.gate_all(hist, signals, TODAY)
            signals["stock_gate"] = [_g.get(str(a), "") for a in signals["asin"]]
            written["TREND_SIGNALS"] = store.write("TREND_SIGNALS", signals)
    except Exception as exc:
        log_tb("compliance flags", exc)

    # ── v1.84: how often have our signals been right? (graded on our own history, no look-ahead)
    _sb, _ix = None, None
    try:
        if "hist" in locals() and hist is not None and not hist.empty:
            _sb = scoreboard.board(hist, TODAY)
            written["SCOREBOARD"] = store.write("SCOREBOARD", pd.DataFrame(scoreboard.rows(_sb)).astype(str))
            archive_today("scoreboard", pd.DataFrame(scoreboard.rows(_sb)))
            SCORE_LINES.extend(scoreboard.owner_lines(_sb))
    except Exception as exc:
        log_tb("scoreboard", exc)

    # ── v1.60: the shopper bot's daily index (the archive step pushes it to the data-archive branch)
    try:
        if not signals.empty:
            _ix = radar_index.build(signals, hist, TODAY, CATEGORIES, version=VERSION)
            if _sb is not None:
                _ix["trust"] = scoreboard.public_line(_sb)          # v1.84: /trust in the bot
            log(f"Bot index: {len(_ix['items'])} products → {radar_index.write(_ix, LOCAL_OUT_DIR)}")
    except Exception as exc:
        log_tb("bot index", exc)

    # ── v1.84: the claims ledger — record what the bot and the exit watch say today, grade what is due
    try:
        if "hist" in locals() and hist is not None and not hist.empty:
            led, added, resolved = _ledger_pass(store, hist, signals, _ix, _sb)
            log(f"Claims ledger: +{added} claims, {resolved} graded, {len(led)} rows")
    except Exception as exc:
        log_tb("claims ledger", exc)

    # ── YouTube review-video check (optional, needs YOUTUBE_API_KEY)
    try:
        if YOUTUBE_API_KEY and not signals.empty:
            act = signals[signals["actionable"].astype(bool)] if "actionable" in signals else signals
            yt = pd.DataFrame(youtube_check.check_products(list(zip(act["asin"], act["title"])),
                                                           YOUTUBE_API_KEY, max_products=BR_YT_TOP_N))
            if not yt.empty:
                yt.insert(0, "date", TODAY)
                written["YT_CHECK"] = store.write("YT_CHECK", yt)
                yh = store.read("YT_HISTORY")
                yh = yh[yh["date"] != TODAY] if not yh.empty else yh
                yh = pd.concat([yh, yt.astype(str)], ignore_index=True) if not yh.empty else yt.astype(str)
                written["YT_HISTORY"] = store.write("YT_HISTORY", yh)
                signals = signals.drop(columns=[c for c in ("yt_verdict", "yt_views_per_day") if c in signals]) \
                    .merge(yt[["asin", "verdict", "views_per_day"]].rename(
                        columns={"verdict": "yt_verdict", "views_per_day": "yt_views_per_day"}), on="asin", how="left")
                written["TREND_SIGNALS"] = store.write("TREND_SIGNALS", signals)
                log(f"YouTube: {len(yt)} products checked")
        elif not YOUTUBE_API_KEY:
            log("YOUTUBE_API_KEY not set — skipping YouTube check", "DBG")
    except Exception as exc:
        log_tb("youtube check", exc)

    # ── Unit-economics calculator (keeps your sourcing quotes & overrides)
    try:
        if not signals.empty:
            act = signals[signals["actionable"].astype(bool)] if "actionable" in signals else signals
            act = act[~act.get("category_slug", act["category"]).isin(BR_CALC_EXCLUDE)]
            act = act[act["title"].map(_has_title)]          # no title → can't search/quote it yet
            if "resell_ok" in act:
                _n0 = len(act)
                act = act[act["resell_ok"].astype(str).str.lower() != "false"]
                if _n0 - len(act):
                    log(f"Calculator: {_n0 - len(act)} of {_n0} actionable signals are brand / formulated / dangerous-goods "
                        f"items — affiliate-only, not queued for reselling")
            n_days = hist["date"].nunique() if "hist" in locals() and not hist.empty else 0
            if n_days < BR_CALC_MIN_DAYS:
                log(f"Calculator: {n_days}/{BR_CALC_MIN_DAYS} days of history — not adding new rows yet "
                    f"(day-1 scores are ties); existing rows still refresh")
                act = act.iloc[0:0]
            act = calc_feed(act, BR_CALC_TOP_N, BR_CALC_DURABLE_N)
            written["CALCULATOR"] = store.update_calculator(
                act.where(act.notna(), None).to_dict("records")[:BR_CALC_TOP_N],
                signals.where(signals.notna(), None).to_dict("records"))
    except Exception as exc:
        log_tb("calculator", exc)

    # ── State-level search interest
    states = pd.DataFrame()
    try:
        st = pd.DataFrame(fetch_state_interest() if BR_STATE_TRENDS else [])
        if not st.empty:
            written["GTRENDS_STATES"] = store.write("GTRENDS_STATES", st)
            states = state_summary(st)
            written["STATE_SUMMARY"] = store.write("STATE_SUMMARY", states)
    except Exception as exc:
        log_tb("state interest", exc)

    try: store.write("RUN_LOG", pd.DataFrame(RUN_LOG, columns=["time", "level", "message"]))
    except Exception as exc: log_tb("write RUN_LOG", exc)

    # ── Telegram digest
    lines = [f"📡 <b>Bazaar Radar</b> v{VERSION} — {TODAY}",
             f"Amazon lists: {amz_stats['ok']} ok · {amz_stats['blocked']} blocked"]
    if "signals" in locals() and not signals.empty and "stock_gate" in signals:
        sg = signals["stock_gate"].astype(str)
        ready = signals[sg.str.contains("STOCK-READY")]
        watch = int(sg.str.startswith("👀").sum())
        line = (f"📦 <b>Stock gate:</b> {len(ready)} ready to quote · {watch} on watch (need 14+ days in top-100)")
        if sg.str.startswith("⏳").all():
            line += f" · {_esc(sg.iloc[0])}"
        for _, r in ready.head(5).iterrows():
            line += f"\n  • {_esc(str(r['title'])[:60])}"
        if BR_STOCK_PREVIEW and sg.str.startswith("⏳").all():
            import stock_gate as _sgm
            pv, nd = _sgm.preview(hist, signals, TODAY)
            held = set(signals.loc[signals.get("actionable", pd.Series(["True"] * len(signals), index=signals.index))
                                   .astype(str).str.lower() == "false", "asin"].astype(str))
            pready = [a for a, v in pv.items() if "STOCK-READY" in v and a not in held]   # quarantined items stay out
            if pv:
                tmap = dict(zip(signals["asin"].astype(str), signals["title"].astype(str)))
                line += (f"\n  🔒 <b>Admin preview</b> ({nd} days, needs {_sgm.MIN_HISTORY} to be reliable — "
                         f"not used for Decision): {len(pready)} would pass")
                for a in pready[:5]:
                    line += f"\n  • {_esc(tmap.get(a, a)[:60])}"
        lines.append(line)
    for _pl in PICK_LINE[-3:]:
        lines.append("🧪 " + _esc(_pl))
    if "signals" in locals() and not signals.empty and "stock_state" in signals:
        _c = capture.summarize(signals["stock_state"])
        _l = (f"🧾 <b>Stock check:</b> {_c.get('in_stock', 0)} priced today · {_c.get('carried', 0)} priced ≤"
              f"{capture.STOCK_CARRY_DAYS}d ago (tail ranks) · {_c.get('unknown', 0)} unverified · {_c.get('unavailable', 0)} sold out")
        if LAZY["state"] == "working":
            _l += f"\n  🔬 below-the-fold fetch working: {LAZY['filled']} tail prices captured"
        elif LAZY["state"] == "failed":
            _l += "\n  🔬 below-the-fold fetch tested → failed (Amazon layout); using last-seen prices"
        lines.append(_l)
    if "signals" in locals() and not signals.empty and "resell_ok" in signals:
        _ro = signals["resell_ok"].astype(str).str.lower() != "false"
        lines.append(f"🏷 <b>Reselling lane:</b> {int(_ro.sum())} of {len(signals)} signals are sourceable "
                     f"(the rest are brands / cosmetics / food / dangerous goods — affiliate only)")
    if "signals" in locals() and not signals.empty and "durable" in signals:
        _d = signals["durable"].astype(str).str.lower() == "true"
        _fall = signals["exit_flag"].fillna("").astype(str) == "falling" if "exit_flag" in signals else pd.Series(False, index=signals.index)
        _ro2 = (signals["resell_ok"].astype(str).str.lower() != "false") if "resell_ok" in signals else pd.Series(True, index=signals.index)
        _se = signals["seasonal"].astype(str).str.startswith("SEASONAL") if "seasonal" in signals else pd.Series(False, index=signals.index)
        _nbs = int(signals["bs_rank_today"].notna().sum()) if "bs_rank_today" in signals else len(signals)
        lines.append(f"🧱 <b>Durable demand:</b> {int(_d.sum())} of {_nbs} bestseller-list products were on the lists most of the last "
                     f"{durable.WINDOW} days · {int((_d & _ro2 & ~_fall & ~_se).sum())} of them sourceable, not falling, not seasonal "
                     f"(on {int(_fall.sum())} products a 📉 fall has started)")
        _ex = signals[_d & _fall].sort_values("durable_score", ascending=False)
        if len(_ex):
            lines.append("📉 <b>Exit watch</b> — durable products that have started falling:\n"
                         + "\n".join(f"  • {_esc(str(r['title'])[:55])} — {_esc(r['exit_note'])}" for _, r in _ex.head(5).iterrows()))
        try:
            _fl = durable.fader_line(durable.fader_rates(hist))
            if _fl:
                lines.append("  <i>" + _esc(_fl) + "</i>")
        except Exception as exc:
            log_tb("fader rates", exc)
    for _sl in SCORE_LINES:                     # v1.84: track record + ledger
        lines.append(_sl)
    if BAD_CATEGORIES:
        lines.append(f"⚠️ <b>Ignored in BR_CATEGORIES:</b> {_esc(', '.join(BAD_CATEGORIES))} — these are search words, "
                     f"not Amazon category slugs. Move them to <b>BR_SEED_KEYWORDS</b>.")
    gaps = missing_days(hist, TODAY) if "hist" in locals() else []
    if gaps:
        lines.append(f"🕳 <b>Missing days in history:</b> {', '.join(gaps)} — a run failed or was skipped. "
                     f"Movers skip gaps &gt;2 days; check GitHub Actions so it doesn't happen again.")
    if DETAIL_STATS.get("skipped"):
        lines.append(f"⚠️ Amazon captcha'd product pages — stopped after {DETAIL_STATS['blocked']} blocks "
                     f"({DETAIL_STATS['skipped']} skipped). Avoid extra manual runs today.")
    if SHEET_PROBLEM:
        lines.append(f"⚠️ <b>Sheet not updated:</b> {_esc(SHEET_PROBLEM[0])}\nResults saved as run artifact "
                     f"'bazaar-radar-output'. {_actions_url()}")
    quarantined = pd.DataFrame()
    if not signals.empty and "actionable" in signals:
        quarantined = signals[~signals["actionable"].astype(bool)]
        signals_act = signals[signals["actionable"].astype(bool)]
    else:
        signals_act = signals
    if not signals_act.empty:     # untitled rows keep their place in the ranking but show as a link
        signals_act = signals_act.copy()
        signals_act["title"] = [t if _has_title(t) else f"(title not loaded yet — open {a})"
                                for t, a in zip(signals_act["title"], signals_act["asin"])]
    n_hist = hist["date"].nunique() if "hist" in locals() and not hist.empty else 0
    if not signals_act.empty and n_hist < BR_CALC_MIN_DAYS:
        lines.append(f"\n⏳ <b>Learning: day {n_hist} of {BR_CALC_MIN_DAYS}.</b> Scores are ties until rank history "
                     f"builds, so no ranking is shown yet — don't act on today's list.")
        lines.append("<i>Sample of products being tracked:</i>")
        for _, r in signals_act[~signals_act["title"].str.startswith("(title not loaded")].head(5).iterrows():
            lines.append(f"• {_esc(str(r['title'])[:70])} · {_esc(r['category'])}")
    elif not signals_act.empty:
        lines.append(f"Confidence: {_esc(signals_act['confidence'].iloc[0])}\n\n<b>Top trend signals</b>")
        for _, r in signals_act.head(10).iterrows():
            price = f"₹{int(r['price_inr']):,}" if pd.notna(r["price_inr"]) else ""
            extra = []
            if "discount_pct" in r and pd.notna(r.get("discount_pct")):
                extra.append(f"-{r['discount_pct']:.0f}%")
            if "bought_past_month_min" in r and pd.notna(r.get("bought_past_month_min")):
                extra.append(f"{int(r['bought_past_month_min']):,}+/mo")
            if "seller_offers" in r and pd.notna(r.get("seller_offers")):
                extra.append(f"{int(r['seller_offers'])} sellers")
            if str(r.get("compliance", "")).startswith("REVIEW"):
                extra.append("⚖ certification check")
            if str(r.get("seasonal", "")).startswith("SEASONAL"):
                extra.append("📅 " + str(r["seasonal"]).replace("SEASONAL: ", "") + " — seasonal")
            if pd.notna(r.get("yt_verdict")) and r.get("yt_verdict"):
                extra.append(f"▶ {r['yt_verdict']}")
            lines.append(f"{_esc(r['signal'])} · <b>{r['trend_score']:.0f}</b> · {_esc(r['category'])}\n"
                         f"  <a href=\"{r['url']}\">{_esc(str(r['title'])[:70])}</a> {price} "
                         f"{_esc(' · '.join(extra))}")
    if not quarantined.empty:
        lines.append(f"\n⏸ <b>Quarantined</b> ({len(quarantined)}): price dip &lt;48h, decision in ≤2 days")
        for _, r in quarantined.head(3).iterrows():
            lines.append(f"• {_esc(str(r['title'])[:60])} · score {r['trend_score']:.0f} (held)")
    if not heat.empty and n_hist >= BR_CALC_MIN_DAYS:
        lines.append("\n<b>Hottest categories</b>")
        for _, r in heat.head(5).iterrows():
            lines.append(f"• {_esc(r['category'])} — {r['top10_score']:.0f} "
                         f"({r['movers']} movers, {r['new_launches_selling']} launches)")
    if not states.empty:
        lines.append("\n<b>States leading search interest</b> <i>(search share, not sales)</i>")
        for _, r in states.head(5).iterrows():
            lines.append(f"• {_esc(r['state'])} — top-5 for {r['top5_keywords']}/{r['keywords']} keywords, "
                         f"rising on {r['rising_keywords']}")
    rising = gt[gt["source"] == "rising_query"] if not gt.empty else gt
    if not rising.empty:
        lines.append("\n<b>Rising searches (Google, IN)</b>")
        rising = rising.groupby("seed", sort=False).head(2)          # variety: max 2 per seed keyword
        for _, r in rising.head(8).iterrows():
            lines.append(f"• {_esc(r['query'])} <i>(via {_esc(r['seed'])}, {fmt_rise(r['value'])})</i>")
    if amz_stats["ok"] == 0:
        lines.append(f"\n⚠️ All Amazon lists blocked. {_actions_url()}")
    try:
        gone = store.hide_placeholder_tabs()
        if gone:
            lines.append(f"\n🧹 Hid unused template tabs (the bot replaces them): {', '.join(gone)}")
    except Exception as exc:
        log(f"hide template tabs: {exc}", "WARN")
    lines.append(f"\n⏱ {time.time() - t0:.0f}s")
    send_telegram("\n".join(lines))

    log(f"Done in {time.time() - t0:.0f}s · rows written: {written}")
    if amz_stats["ok"] == 0:
        log("No Amazon list fetched successfully — exiting non-zero", "ERR")
        sys.exit(2)
    if SHEET_PROBLEM:
        log("Run finished but the Google Sheet was not updated — exiting non-zero so it shows red", "ERR")
        sys.exit(3)

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        log_tb("FATAL", exc)
        send_telegram(f"❌ <b>Bazaar Radar crashed</b>\n<code>{_esc(exc)}</code>\n{_actions_url()}")
        sys.exit(1)
