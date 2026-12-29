# Discord Word Counter

A Discord bot that counts how many times each member of a server says the words you choose.
Capitalization doesn't matter: `CAT`, `cat`, `CaT` and `cAt` all count as "cat".

## Commands

| Command | Who can use it | What it does |
| --- | --- | --- |
| `/track add word [inside_words]` | Manage Server | Start counting a word or short phrase. By default only whole words count (`cat`, `Cat!`, `cat's`, but not `cats` or `concatenate`). Set `inside_words: True` to count it anywhere. |
| `/track remove word` | Manage Server | Stop counting a word and delete its counts. |
| `/track reset word member` | Manage Server | Set one member's count back to 0. |
| `/track backfill` | Manage Server | Also count messages sent before a word was added, by scanning channel history. Runs once per word. |
| `/count [member] [word]` | Everyone | How many times someone (default: you) has said the tracked words. |
| `/leaderboard [word]` | Everyone | Top 10 for a word, plus your own rank. |
| `/words` | Everyone | The words this server counts, with totals. |

Admins can change who sees `/track` under Server Settings → Integrations.

**How counting works**

- Every occurrence counts: "cat cat CAT" adds 3.
- Messages from bots and webhooks are ignored. Edits and deletions don't change counts.
- Counting starts when a word is added. Messages sent while the bot is offline aren't counted.
- Each server has its own words (up to 25) and counts.

## Setup

1. **Create the bot.** At <https://discord.com/developers/applications>, click **New Application**. On its **Bot** page:
   - click **Reset Token** and copy the token;
   - turn on **Message Content Intent**, then **Save Changes**.
2. **Store the token on the server** (from the Mac):

   ```bash
   ssh -t t14 GitHub/DiscordCounter/set-token.sh
   ```

   Paste the token when asked (input stays hidden). The script starts the bot and prints an invite link.
3. **Invite the bot**: open the link, pick your server, and click Authorize.
4. In Discord, run `/track add word:cat`.

## Deploying changes

`./deploy.sh` copies the project to `t14:~/GitHub/DiscordCounter`, builds the Docker image there
(the build runs the tests and stops if any fail), and restarts the bot. The database lives in the
`discord-counter_data` Docker volume, so it survives rebuilds.

On the T14, from `~/GitHub/DiscordCounter`:

```bash
docker compose logs -f        # follow logs
docker compose restart        # restart
docker compose stop           # stop
# back up the database to ./counter-backup.db
docker compose exec bot python -c "import sqlite3; sqlite3.connect('data/counter.db').backup(sqlite3.connect('data/backup.db'))" && docker compose cp bot:/app/data/backup.db ./counter-backup.db
```

## Local development

```bash
uv venv && uv pip install -r requirements.txt
.venv/bin/python -m unittest discover
DISCORD_TOKEN=... .venv/bin/python bot.py   # or put DISCORD_TOKEN in .env
```

Don't run a local copy with the same token while the T14 copy is running: both would count
messages, each into its own database.

## License

Released under the [MIT License](LICENSE).
