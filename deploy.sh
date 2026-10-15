#!/usr/bin/env bash
# Copy this project to the server, rebuild the image there (the build runs the
# tests), and restart the bot if it already has a token.
#
#   ./deploy.sh                                     # -> t14:~/GitHub/DiscordCounter
#   DEPLOY_HOST=myserver DEPLOY_DIR=bots/counter ./deploy.sh
set -euo pipefail
cd "$(dirname "$0")"
host="${DEPLOY_HOST:-t14}"
dir="${DEPLOY_DIR:-GitHub/DiscordCounter}"

echo "==> Copying files to $host:~/$dir"
ssh "$host" "mkdir -p $dir"
rsync -az --delete \
  --include .env.example --exclude '.env*' \
  --exclude .venv --exclude .git --exclude data --exclude __pycache__ \
  --exclude .DS_Store --exclude handover.json \
  ./ "$host:$dir/"

echo "==> Building on $host (the build runs the tests)"
ssh "$host" "cd $dir && docker compose build"

if ssh "$host" "grep -qs '^DISCORD_TOKEN=.' $dir/.env"; then
  echo "==> Restarting the bot"
  ssh "$host" "cd $dir && docker compose up -d && docker compose ps"
else
  echo
  echo "Built. The bot has no token yet. Add it with:"
  echo "  ssh -t $host $dir/set-token.sh"
fi
