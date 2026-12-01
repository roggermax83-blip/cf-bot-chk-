#!/bin/bash
# VPS SETUP — Ubuntu/Debian. Chalao: bash setup.sh
set -e
cd "$(dirname "$0")"

echo "── 1/5: Python + system deps ──"
apt-get update -qq
apt-get install -y python3 python3-pip tmux curl unzip \
    libnss3 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 libxkbcommon0 \
    libxcomposite1 libxdamage1 libxfixes3 libxrandr2 libgbm1 libasound2 2>/dev/null || \
  apt-get install -y python3 python3-pip tmux curl unzip \
    libnss3 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 libxkbcommon0 \
    libxcomposite1 libxdamage1 libxfixes3 libxrandr2 libgbm1 libasound2t64

echo "── 2/5: Python packages ──"
pip3 install --break-system-packages playwright python-telegram-bot requests 2>/dev/null || \
  pip3 install playwright python-telegram-bot requests

echo "── 3/5: Browsers (webkit + chromium, ~300MB, 2-4 min) ──"
python3 -m playwright install webkit chromium
python3 -m playwright install-deps webkit chromium 2>/dev/null || true

echo "── 4/5: BIN database ──"
if [ -f bin_db.json.gz ] && [ ! -f bin_db.json ]; then
    python3 -c "
import gzip, json
with gzip.open('bin_db.json.gz','rt',encoding='utf-8') as f: d=json.load(f)
with open('bin_db.json','w',encoding='utf-8') as f: json.dump(d,f,separators=(',',':'))
print('  BIN DB ready:', len(d), 'entries')
"
fi

echo "── 5/5: Smoke test ──"
python3 - <<'PY'
import asyncio, sys
try:
    from playwright.async_api import async_playwright
except ImportError:
    print("❌ playwright install fail"); sys.exit(1)
async def t():
    async with async_playwright() as pw:
        for eng in ('webkit','chromium'):
            try:
                b = await (pw.webkit.launch(headless=True) if eng=='webkit' else pw.chromium.launch(headless=True, args=['--no-sandbox']))
                p = await b.new_page()
                await p.goto('https://example.com', timeout=30000)
                print(f'  ✅ {eng} OK:', await p.title())
                await b.close()
                return
            except Exception as e:
                print(f'  ⚠️ {eng} fail: {str(e)[:70]}')
    print('  ❌ koi browser nahi chala — RAM check karo (1GB+)')
asyncio.run(t())
PY

echo ""
echo "════════════════════════════════════════"
echo " SETUP DONE ✅"
echo ""
echo " AB: nano .botenv   → BOT_TOKEN daalo"
echo "     bash start-vps.sh"
echo "════════════════════════════════════════"
