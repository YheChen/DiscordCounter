#!/usr/bin/env bash
# Save the Discord bot token on this machine and start the bot.
#
#   ssh -t t14 GitHub/DiscordCounter/set-token.sh
#
# The token goes into .env next to this script (mode 600) and is never printed.
# If Discord rejects the token or the Message Content intent is off, this says
# what to fix and tries again.
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -t 0 ]]; then
  echo "Run this in an interactive terminal, e.g.: ssh -t t14 $0" >&2
  exit 1
fi

ask_token() {
  local token="" tmp
  while [[ -z "$token" ]]; do
    read -rsp "Paste your bot token (input stays hidden): " token
    echo
    token="${token//[[:space:]]/}"
  done
  umask 077
  tmp="$(mktemp .env.XXXXXX)"
  { grep -sv '^DISCORD_TOKEN=' .env || true; printf 'DISCORD_TOKEN=%s\n' "$token"; } >"$tmp"
  mv "$tmp" .env
  echo "Saved to $PWD/.env"
}

# Watch the freshly started bot. Returns 0 once it's online, 2 if the token
# was rejected, 3 if the Message Content intent is off, 1 otherwise.
wait_for_bot() {
  local logs link fatal
  for _ in $(seq 90); do
    sleep 1
    logs="$(docker compose logs --no-log-prefix bot 2>&1)"
    link="$(grep -o 'https://discord\.com/oauth2/authorize[^ ]*' <<<"$logs" | tail -n1 || true)"
    if [[ -n "$link" ]]; then
      echo
      echo "✅ The bot is online. Open this link to add it to your server:"
      echo "$link"
      echo
      echo "Then in Discord: /track add word:cat"
      return 0
    fi
    fatal="$(grep -o 'FATAL: .*' <<<"$logs" | tail -n1 || true)"
    if [[ -n "$fatal" ]]; then
      docker compose stop bot >/dev/null 2>&1 || true
      echo
      echo "❌ ${fatal#FATAL: }"
      case "$fatal" in
        *token*) return 2 ;;
        *Intent*) return 3 ;;
        *) return 1 ;;
      esac
    fi
  done
  echo "The bot didn't come online within 90 seconds. Recent logs:"
  docker compose logs --tail 20 bot
  return 1
}

ask_token
while true; do
  echo "Starting the bot..."
  docker compose up -d --force-recreate bot
  status=0
  wait_for_bot || status=$?
  case "$status" in
    0) exit 0 ;;
    2) ask_token ;;
    3) read -rp "Press Enter once it's switched on to try again (Ctrl+C to stop) " ;;
    *) exit 1 ;;
  esac
done
