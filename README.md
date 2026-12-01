# Cashfree Merchant Lead Pipeline

Cashfree use karne wali **international-selling** Indian e-commerce sites
dhundhne ka automated pipeline. Sirf **public pages** scan hote hain.

## Ek command

```bash
bash run.sh                 # full cycle: discover → verify → export
bash run.sh 40              # sirf 40 sites is run mein (chunk-wise)
bash run.sh --loop 3600     # har 1 ghante naya cycle (auto)
bash run.sh --export-only   # sirf CSV banao
```

Ya seedha:
```bash
python3 pipeline.py --limit 40
python3 pipeline.py --no-discover --export-only
```

## Workers (parallel scanning)

Verify stage `worker_pool.py` pe chalta hai — 8 workers default.

```bash
python3 pipeline.py --workers 8          # 8 sites parallel
python3 pipeline.py --workers 0          # auto (CPU ke hisaab se, max 16)
python3 pipeline.py --workers 12 --rate 1.0   # zyada workers, zyada gap
python3 pipeline.py --proxy-file proxies.txt  # proxy rotation
```

| Flag | Default | Kya |
|---|---|---|
| `--workers` | 8 | parallel sites (0 = auto) |
| `--rate` | 0.6 | ek hi domain pe do requests ke beech gap (sec) |
| `--retries` | 2 | blocked/timeout pe retry |
| `--proxy-file` | `proxies.txt` | proxy list, ek line pe ek |
| `--proxy-mode` | `smart` | `smart` = direct pehle, block pe proxy · `always` = har request proxy · `off` = proxy nahi |

### Proxy kab use karo — measured

223 sites ka real data:

| | Result |
|---|---|
| Direct success | **93.7%** (197/223) |
| Direct blocked (403/429) | **6.3%** (14) |
| Proxy success | 100% (8/8 test sites) |
| Proxy latency | **2x slower** (4601ms vs 2327ms) |

Matlab: **zyadatar sites ke liye proxy ki zaroorat hi nahi**. Isliye
`smart` default hai — direct try karo, sirf block hone pe proxy pe jao.
`always` tab use karo jab pata ho ki target IP-based blocking karta hai.

Measured: 6 sites, 4 workers, smart mode → **24s** (4s/site).
`--proxy-mode always` se wahi 13s/site tha.

### Pehle proxies test karo

Dead proxy har site ko fail karta hai — pipeline usko "blocked" samajh ke
retry karta rehta hai, waqt barbaad. Isliye:

```bash
python3 check_proxies.py                 # kaunse zinda hain, exit IP, country, latency
python3 check_proxies.py --replace       # dead hata do, sirf working bache
python3 check_proxies.py -c 40           # 40 parallel checks (bade list ke liye)
```

Output:
```
  ✓ 203.0.113.10:8080    203.0.113.10    SG    412ms
  ✗ 203.0.113.11:8080    connect timeout
  ── working 12/15 (80%) │ exits: SG×5, US×4, IN×3 │ avg 480ms
```

Phir scan:
```bash
python3 pipeline.py --workers 12 --proxy-file proxies.txt
```

**Teen cheezein jo workers ko safe rakhti hain:**

1. **Host rate limit** — ek domain pe ek waqt mein ek request, phir gap.
   8-10 workers chalane pe bhi koi single site flood nahi hoti (wahi 429 laata hai).
2. **Proxy rotation** — har site ko pool se agla proxy. 2 baar fail hone pe
   120s cooldown.
3. **Retry + backoff** — 403/429/5xx/timeout pe naya proxy + badhta intezaar
   (3s → 9s → 20s + jitter). Permanent block ko "CF nahi mila" nahi kehte.

**Measured:** 10 sites, 8 workers, direct connection → **22s**
(sequential ~150-200s tha). ~7-9x.

Live progress (TTY pe):
```
  ████████████░░░░░░  68.0%  17/25 │ ✓15 CF12 ⚠2 ↻1 │ 41s  0.41/s  ETA 20s
```


## Stages

| Stage | File | Kya karta hai |
|---|---|---|
| 1. DISCOVER | `discover.py` | Seeds (7 JSON) + Exa search (`queries.json`) + Cashfree payment-link forms se naye hosts |
| 2. VERIFY | `cf_detector.py` + `worker_pool.py` | Har site ka homepage + `/products.json` + 11 policy/FAQ pages scan. Cashfree detect + international score. 8 workers parallel, rate-limited |
| 3. EXPORT | `pipeline.py` + `export_finder.py` | Ranked `leads.csv` + auto-generated static finder site + extension seed |

## Output

| File | Kya hai |
|---|---|
| `candidates.json` | Discovery se aaye saare hosts (dedup, junk/vendor filtered) |
| `results.json` | Har site ka pura scan report (resume state + crash-safe) |
| `leads.csv` | Final ranked leads — outreach ke liye ready |
| `cashfree-finder/index.html` | Static finder site — **leads.csv se auto-generate**, har run pe refresh |

## Detection logic

**Cashfree markers** (raw HTML pe, kyunki SDK `<script>` ke andar hota hai):
`checkout.cashfree.com`, `sdk.cashfree.com`, `capi.cashfree.com`,
`payments.cashfree.com`, `cashfree-payment`...

**International score** — visible text pe (script/style strip karke,
isliye `moneyWithCurrencyFormat` jaise false positives nahi):

| Weight | Signal |
|---|---|
| 3.0 | "international card", "foreign card" |
| 2.5 | "international payment/transaction", "NRI", "ships to N countries" |
| 2.0 | "ships worldwide", "international shipping/orders" |
| 1.5 | country names (UAE, Saudi, Canada, Singapore...), currencies (USD/AED/EUR) |
| 0.5 | generic: "international", "worldwide", "currency" |
| NEG | "india only", "domestic only" → **LIKELY-OFF** |

Score ≥ 4 → `LIKELY-ON` · ≥ 1.5 → `POSSIBLE` · warna `UNKNOWN`

## Filters (noise removal)

- **VENDOR** — `cashfree.com`, `razorpay.com` jaise gateways khud lead nahi
- **VENDOR subdomain** — `secure.payu.in`, `test.payu.in`, `api.cashfree.com`
- **JUNK hosts** — `your-app.com`, `example.*`, `test.*`, `.tld`, raw IPs
- **HOSTING/PAAS** — `*.vercel.app`, `*.hf.space`, `*.onrender.com`, `raw.githubusercontent.com`
- **NOT-A-SHOP** — dev/tool/doc sites (koi cart/product/price marker nahi)
- **NON-MERCHANT** — plugin/agency sites jo Cashfree ka naam apne product page pe likhte hain (jaise `meetanshi.com`)
- **429/403** — honest "blocked, rescan karo" (pehle jhooth "CF nahi mila" bolta tha)

## Resume / crash-safety

- Har result pe `results.json` save (atomic write)
- Failed + blocked sites automatically retry
- `DETECTOR_VERSION` badalne pe **saare purane results stale** → auto rescan
  (detection logic improve karo, purane galat verdicts cache mein nahi rehte)

## Kya is pipeline ka hissa NAHI hai

Workspace mein purane card-test files pade hain — `tg_cf_full.py`,
`probe_minimal.py`, `cardtest_single.py`, `intl_card_checker*.py`,
`run_test.py`, `CashfreeIntel.py`, `dcards.json`, `bin_db.json`.
Ye pipeline inko **import nahi karta** aur main inko maintain nahi karta.
Ye checkout automation / card submission karte hain — public-surface
scanning se alag cheez hai.

## Config

| Env | Default | Kya |
|---|---|---|
| `EXA_API_KEY` | `fresh_hunt.py` se | Exa search key (na ho to `--no-exa`) |
| `PROXY` | none | `http://user:pass@host:port` (comma-separated bhi chalega) |
| `LIMIT` | 0 (saare) | `batch_runner.py` ke liye |

`PROXY` env aur `proxies.txt` dono support hain — `--proxy-file` se explicit path do.

## Telegram bot

`cashfree_tg_bot.py` — wahi detector, Telegram pe:
```bash
export BOT_TOKEN='...'   # BotFather
python3 cashfree_tg_bot.py
```
Commands: `/start`, `/chk <url>`, `/scan` + `/done`, `/proxyadd` / `/proxies` / `/proxydel`, `/bin <6+ digits>` (local BIN DB se, offline), `/guide`

## Note

Ye **public-surface signals** hain — strong hint, guarantee nahi. Final proof
sirf apni site pe khud checkout karke milta hai (manual, 30 sec).

Is repo mein koi card submission, checkout automation, ya payment probing
nahi hai — aur nahi hoga.
