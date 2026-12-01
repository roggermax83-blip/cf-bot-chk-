#!/bin/bash
# VPS pe bot start karo (tmux mein — SSH band karne pe bhi chalta rahega)
set -e
cd "$(dirname "$0")"

if [ -f .botenv ]; then
    set -a; source .botenv; set +a
fi
if [ -z "$BOT_TOKEN" ]; then
    echo "❌ BOT_TOKEN nahi mila — .botenv file mein daalo (BotFather se)"
    exit 1
fi

export BROWSER=${BROWSER:-webkit}
export HEADLESS=${HEADLESS:-1}

if ! command -v tmux >/dev/null 2>&1; then
    echo "tmux install kar raha hoon..."
    apt-get update -qq && apt-get install -y tmux
fi

tmux kill-session -t cfb 2>/dev/null || true
tmux new-session -d -s cfb "cd $(pwd) && python3 -u tg_cf_full.py 2>&1 | tee -a bot.log"
echo "✅ Bot chalu (tmux session: cfb) | browser: $BROWSER | headless: $HEADLESS"
echo "   attach : tmux attach -t cfb"
echo "   log    : tail -f bot.log"
echo "   band   : tmux kill-session -t cfb"
