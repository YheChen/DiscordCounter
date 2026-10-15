"""Discord bot that counts how many times each member says the words a server tracks.

Admins pick words with /track; everyone can use /count, /leaderboard and /words.
Needs DISCORD_TOKEN (see set-token.sh) and the Message Content intent.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import signal
import sys
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import discord
from discord import app_commands

from counter import MAX_WORD_LENGTH, Matcher, clean_word, count_words, normalize, validate_word
from storage import Store, TrackedWord

log = logging.getLogger("counter")

HERE = Path(__file__).resolve().parent
MAX_WORDS_PER_SERVER = 25  # also the most choices autocomplete can show
LEADERBOARD_SIZE = 10
PROGRESS_INTERVAL = 10.0  # seconds between backfill progress updates
COUNTED_TYPES = frozenset({discord.MessageType.default, discord.MessageType.reply})
MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}
INVITE_PERMISSIONS = discord.Permissions(
    view_channel=True,
    send_messages=True,
    send_messages_in_threads=True,
    embed_links=True,
    read_message_history=True,  # for /track backfill
)
NO_WORDS = "No words are being counted yet. Someone with Manage Server can add one with `/track add`."


class UserFacingError(app_commands.AppCommandError):
    """An error whose message is shown to the person who ran the command."""


def bold(word: str) -> str:
    return f"**{discord.utils.escape_markdown(word)}**"


def times(n: int) -> str:
    return f"{n:,} time" + ("" if n == 1 else "s")


def people(n: int) -> str:
    return f"{n:,} " + ("person" if n == 1 else "people")


def is_countable(message: discord.Message) -> bool:
    """True for ordinary messages written by a person (not bots, webhooks or system events)."""
    return (
        not message.author.bot
        and message.webhook_id is None
        and message.type in COUNTED_TYPES
        and bool(message.content)
    )


class CounterBot(discord.Client):
    def __init__(self, store: Store) -> None:
        # Only what counting needs. Message Content is privileged: it must also
        # be switched on for the app in the Discord Developer Portal.
        intents = discord.Intents(guilds=True, guild_messages=True, message_content=True)
        discord.VoiceClient.warn_nacl = discord.VoiceClient.warn_dave = False  # no voice here
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        self.store = store
        self.tree = CounterTree(self)
        for command in (track, count_command, leaderboard_command, words_command):
            self.tree.add_command(command)
        self.matchers: dict[int, list[Matcher]] = {}
        self.backfilling: set[int] = set()
        self._tasks: set[asyncio.Task[Any]] = set()

    def spawn(self, coro: Coroutine[Any, Any, Any]) -> None:
        """Run a coroutine in the background, holding a reference until it finishes."""
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def refresh_matchers(self, guild_id: int | None = None) -> None:
        """Rebuild the in-memory matchers from the database, for one server or all."""
        if guild_id is None:
            self.matchers.clear()
        else:
            self.matchers.pop(guild_id, None)
        for tracked in self.store.words(guild_id):
            matcher = Matcher.create(tracked.word, tracked.whole_word)
            self.matchers.setdefault(tracked.guild_id, []).append(matcher)

    def tracked_words(self, guild_id: int | None) -> list[str]:
        return [m.word for m in self.matchers.get(guild_id or 0, [])]

    async def setup_hook(self) -> None:
        self.refresh_matchers()
        log.info(
            "Counting %d word(s) across %d server(s)",
            sum(map(len, self.matchers.values())),
            len(self.matchers),
        )
        await self.sync_commands()

    async def sync_commands(self) -> None:
        """Push slash commands to Discord, but only when their definitions changed."""
        payload = [command.to_dict(self.tree) for command in self.tree.get_commands()]
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        key = f"commands_digest:{self.application_id}"
        if self.store.get_meta(key) == digest:
            log.info("Slash commands are up to date")
            return
        try:
            synced = await self.tree.sync()
        except discord.HTTPException:
            log.exception("Couldn't sync slash commands; will try again on next start")
            return
        self.store.set_meta(key, digest)
        log.info("Synced %d slash commands (Discord may need a minute, or Ctrl+R, to show them)", len(synced))

    async def on_ready(self) -> None:
        assert self.user is not None
        log.info("Logged in as %s (id %s)", self.user, self.user.id)
        log.info("Servers (%d): %s", len(self.guilds), ", ".join(g.name for g in self.guilds) or "none yet")
        invite = discord.utils.oauth_url(
            self.application_id or self.user.id,
            permissions=INVITE_PERMISSIONS,
            scopes=("bot", "applications.commands"),
        )
        log.info("Invite link: %s", invite)

    async def on_guild_join(self, guild: discord.Guild) -> None:
        log.info("Joined server %s (id %s)", guild.name, guild.id)

    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or not is_countable(message):
            return
        matchers = self.matchers.get(message.guild.id)
        if matchers and (hits := count_words(matchers, message.content)):
            self.store.add_counts(message.guild.id, message.author.id, hits)

    async def run_backfill(self, interaction: discord.Interaction, pending: list[TrackedWord], intro: str) -> None:
        """Scan channel history for words added before their since_id, then report."""
        guild = interaction.guild
        assert guild is not None

        async def show_progress(stats: ScanStats) -> None:
            if not interaction.is_expired():
                with contextlib.suppress(discord.HTTPException):
                    await interaction.edit_original_response(content=f"{intro}\n{stats.describe()}")

        try:
            channels = await readable_channels(guild)
            found, stats = await scan_history(channels, pending, show_progress)
            if stats.done == 0:
                summary = (
                    "I couldn't read any channel history, so nothing changed. Give me View Channel "
                    "and Read Message History, then run `/track backfill` again."
                )
            else:
                since_ids = {w.word: w.since_id for w in pending}
                applied = self.store.finish_backfill(guild.id, since_ids, found)
                summary = describe_backfill(pending, applied, found, stats)
        except Exception:
            log.exception("Backfill failed in server %s", guild.id)
            summary = "The backfill failed and nothing was saved; the logs have details. You can run it again."
        finally:
            self.backfilling.discard(guild.id)
        log.info("Backfill in %s: %s", guild.name, summary.replace("\n", " | "))
        await self.announce(interaction, summary)

    async def announce(self, interaction: discord.Interaction, text: str) -> None:
        """Reply to an interaction, falling back to a channel message once it has expired."""
        if not interaction.is_expired():
            with contextlib.suppress(discord.HTTPException):
                await interaction.followup.send(text)
                return
        channel = interaction.channel
        if isinstance(channel, discord.abc.Messageable):
            with contextlib.suppress(discord.HTTPException):
                await channel.send(text)
                return
        log.warning("Couldn't post to the channel: %s", text)


@dataclass
class ScanStats:
    channels: int
    done: int = 0
    skipped: int = 0
    messages: int = 0

    def describe(self) -> str:
        return f"{self.messages:,} messages checked, {self.done + self.skipped}/{self.channels} channels done."


async def readable_channels(guild: discord.Guild) -> list[Any]:
    """Every channel and thread in the server whose history the bot can read."""
    me = guild.me

    def can_read(channel: Any) -> bool:
        perms = channel.permissions_for(me)
        return perms.view_channel and perms.read_message_history

    found: dict[int, Any] = {}
    for channel in (*guild.text_channels, *guild.voice_channels, *guild.stage_channels):
        if can_read(channel):
            found[channel.id] = channel
    try:
        for thread in await guild.active_threads():
            if thread.parent is not None and can_read(thread.parent):
                found[thread.id] = thread
    except discord.HTTPException as exc:
        log.warning("Couldn't list active threads: %s", exc)
    for parent in (*guild.text_channels, *guild.forums):
        if not can_read(parent):
            continue
        archives = [parent.archived_threads(limit=None)]
        if isinstance(parent, discord.TextChannel) and parent.permissions_for(me).manage_threads:
            archives.append(parent.archived_threads(private=True, limit=None))
        for archive in archives:
            try:
                async for thread in archive:
                    found.setdefault(thread.id, thread)
            except discord.HTTPException as exc:
                log.warning("Couldn't list archived threads in #%s: %s", parent.name, exc)
    return list(found.values())


async def scan_history(
    channels: Sequence[Any],
    words: Sequence[TrackedWord],
    on_progress: Callable[[ScanStats], Awaitable[None]] | None = None,
) -> tuple[Counter[tuple[str, int]], ScanStats]:
    """Count each word in messages sent before its since_id.

    Returns ({(word, user_id): occurrences}, stats). A channel that fails part
    way through contributes nothing, so its partial results are never saved.
    """
    matchers = [(w.since_id, Matcher.create(w.word, w.whole_word)) for w in words]
    before = discord.Object(id=max(w.since_id for w in words))
    found: Counter[tuple[str, int]] = Counter()
    stats = ScanStats(channels=len(channels))
    last_report = time.monotonic()
    for channel in channels:
        local: Counter[tuple[str, int]] = Counter()
        try:
            async for message in channel.history(limit=None, before=before):
                stats.messages += 1
                if is_countable(message):
                    folded = normalize(message.content)
                    for since_id, matcher in matchers:
                        if message.id < since_id and (n := matcher.count(folded)):
                            local[(matcher.word, message.author.id)] += n
                if on_progress and time.monotonic() - last_report >= PROGRESS_INTERVAL:
                    last_report = time.monotonic()
                    await on_progress(stats)
        except discord.HTTPException as exc:
            stats.skipped += 1
            log.warning("Skipped #%s during backfill: %s", getattr(channel, "name", channel), exc)
            continue
        found.update(local)
        stats.done += 1
    return found, stats


def describe_backfill(
    pending: Sequence[TrackedWord],
    applied: Sequence[str],
    found: Counter[tuple[str, int]],
    stats: ScanStats,
) -> str:
    added: Counter[str] = Counter()
    for (word, _), n in found.items():
        added[word] += n
    lines = [f"Done counting past messages: checked {stats.messages:,} messages in {stats.done:,} channels."]
    lines += [f"{bold(word)}: +{added[word]:,} from history" for word in applied]
    if missed := [w.word for w in pending if w.word not in applied]:
        lines.append(f"Skipped {', '.join(map(bold, missed))}: removed or re-added during the scan.")
    if stats.skipped:
        lines.append(f"I couldn't read {stats.skipped:,} channel(s), so their messages aren't included.")
    return "\n".join(lines)


class CounterTree(app_commands.CommandTree):
    async def on_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        if isinstance(error, UserFacingError):
            text = str(error)
        elif isinstance(error, app_commands.NoPrivateMessage):
            text = "That command only works in a server."
        else:
            name = interaction.command.qualified_name if interaction.command else "?"
            log.error("/%s failed", name, exc_info=error)
            text = "Something went wrong. The details are in the bot's logs."
        if interaction.response.is_done():
            send = interaction.followup.send
        else:
            send = interaction.response.send_message
        with contextlib.suppress(discord.HTTPException):
            await send(text, ephemeral=True)


def bot_of(interaction: discord.Interaction) -> CounterBot:
    return interaction.client  # type: ignore[return-value]


def resolve_word(interaction: discord.Interaction, word: str | None) -> str:
    """The tracked word a command means; defaults to the only one if there's just one."""
    tracked = bot_of(interaction).tracked_words(interaction.guild_id)
    if not tracked:
        raise UserFacingError(NO_WORDS)
    listing = ", ".join(map(bold, tracked))
    if word is None:
        if len(tracked) == 1:
            return tracked[0]
        raise UserFacingError(f"Which word? This server counts {listing}.")
    cleaned = clean_word(word)
    if cleaned not in tracked:
        raise UserFacingError(f"{bold(cleaned)} isn't being counted. This server counts {listing}.")
    return cleaned


async def word_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    needle = clean_word(current)
    words = bot_of(interaction).tracked_words(interaction.guild_id)
    return [app_commands.Choice(name=w, value=w) for w in words if needle in w][:25]


track = app_commands.Group(
    name="track",
    description="Choose which words this server counts",
    guild_only=True,
    default_permissions=discord.Permissions(manage_guild=True),
)


@track.command(name="add", description="Start counting a word or phrase (any capitalization counts)")
@app_commands.describe(
    word="The word or short phrase to count",
    inside_words="Also count it inside longer words, like 'cat' in 'concatenate' (default: whole words only)",
)
async def track_add(
    interaction: discord.Interaction,
    word: app_commands.Range[str, 1, MAX_WORD_LENGTH],
    inside_words: bool = False,
) -> None:
    bot = bot_of(interaction)
    guild_id = interaction.guild_id or 0
    try:
        cleaned = validate_word(word)
    except ValueError as exc:
        raise UserFacingError(str(exc)) from None
    if len(bot.tracked_words(guild_id)) >= MAX_WORDS_PER_SERVER:
        raise UserFacingError(f"This server already counts {MAX_WORDS_PER_SERVER} words. Remove one first.")
    # The interaction's own snowflake marks where live counting begins.
    if not bot.store.add_word(guild_id, cleaned, whole_word=not inside_words, since_id=interaction.id):
        raise UserFacingError(f"{bold(cleaned)} is already being counted.")
    bot.refresh_matchers(guild_id)
    how = "anywhere, even inside other words" if inside_words else "as a whole word"
    await interaction.response.send_message(
        f"Now counting {bold(cleaned)} {how}, in any capitalization.\n"
        "Run `/track backfill` to also count messages sent before now."
    )


@track.command(name="remove", description="Stop counting a word and delete its counts")
@app_commands.describe(word="The tracked word to remove")
@app_commands.autocomplete(word=word_autocomplete)
async def track_remove(interaction: discord.Interaction, word: str) -> None:
    bot = bot_of(interaction)
    guild_id = interaction.guild_id or 0
    cleaned = clean_word(word)
    if not bot.store.remove_word(guild_id, cleaned):
        raise UserFacingError(f"{bold(cleaned)} isn't being counted.")
    bot.refresh_matchers(guild_id)
    await interaction.response.send_message(f"Stopped counting {bold(cleaned)} and deleted its counts.")


@track.command(name="reset", description="Set one member's count for a word back to zero")
@app_commands.describe(word="The tracked word", member="Whose count to reset")
@app_commands.autocomplete(word=word_autocomplete)
async def track_reset(interaction: discord.Interaction, word: str, member: discord.User) -> None:
    bot = bot_of(interaction)
    chosen = resolve_word(interaction, word)
    if not bot.store.reset(interaction.guild_id or 0, chosen, member.id):
        raise UserFacingError(f"{member.mention} hasn't said {bold(chosen)} yet.")
    await interaction.response.send_message(f"Reset {member.mention}'s {bold(chosen)} count to 0.")


@track.command(name="backfill", description="Also count messages sent before tracking started")
async def track_backfill(interaction: discord.Interaction) -> None:
    bot = bot_of(interaction)
    guild = interaction.guild
    assert guild is not None
    if guild.id in bot.backfilling:
        raise UserFacingError("A backfill is already running in this server.")
    tracked = bot.store.words(guild.id)
    if not tracked:
        raise UserFacingError(NO_WORDS)
    pending = [w for w in tracked if not w.backfilled]
    if not pending:
        raise UserFacingError("Past messages are already counted for every tracked word.")
    intro = (
        f"Counting past messages for {', '.join(bold(w.word) for w in pending)}… "
        "I'll post here when it's done. Big servers can take a while."
    )
    bot.backfilling.add(guild.id)
    try:
        await interaction.response.send_message(intro)
    except BaseException:
        bot.backfilling.discard(guild.id)
        raise
    bot.spawn(bot.run_backfill(interaction, pending, intro))


@app_commands.command(name="count", description="How many times someone has said the tracked words")
@app_commands.guild_only()
@app_commands.describe(member="Whose count to show (default: you)", word="Just this word (default: every tracked word)")
@app_commands.autocomplete(word=word_autocomplete)
async def count_command(
    interaction: discord.Interaction,
    member: discord.User | None = None,
    word: str | None = None,
) -> None:
    bot = bot_of(interaction)
    guild_id = interaction.guild_id or 0
    target = member or interaction.user
    who = "You've" if target.id == interaction.user.id else f"{target.mention} has"
    if word is not None or len(bot.tracked_words(guild_id)) == 1:
        chosen = resolve_word(interaction, word)
        n = bot.store.count(guild_id, chosen, target.id)
        await interaction.response.send_message(f"{who} said {bold(chosen)} {times(n)}.")
        return
    counts = bot.store.user_counts(guild_id, target.id)
    if not counts:
        raise UserFacingError(NO_WORDS)
    lines = "\n".join(f"{bold(w)}: {n:,}" for w, n in counts.items())
    await interaction.response.send_message(f"{who} said:\n{lines}")


@app_commands.command(name="leaderboard", description="Who has said a tracked word the most")
@app_commands.guild_only()
@app_commands.describe(word="The tracked word (optional if the server only counts one)")
@app_commands.autocomplete(word=word_autocomplete)
async def leaderboard_command(interaction: discord.Interaction, word: str | None = None) -> None:
    bot = bot_of(interaction)
    guild_id = interaction.guild_id or 0
    chosen = resolve_word(interaction, word)
    rows = bot.store.leaderboard(guild_id, chosen, LEADERBOARD_SIZE)
    if not rows:
        await interaction.response.send_message(f"Nobody has said {bold(chosen)} yet.")
        return
    lines = []
    rank, previous = 0, None
    for position, (user_id, n) in enumerate(rows, start=1):
        if n != previous:  # ties share a rank: 1, 1, 3
            rank, previous = position, n
        lines.append(f"{MEDALS.get(rank, f'`#{rank}`')} <@{user_id}>: {n:,}")
    me = interaction.user.id
    if all(user_id != me for user_id, _ in rows) and (my_rank := bot.store.rank(guild_id, chosen, me)):
        lines.append(f"\nYou: #{my_rank} with {bot.store.count(guild_id, chosen, me):,}")
    total, members = bot.store.totals(guild_id, chosen)
    embed = discord.Embed(
        title=f"Who says “{chosen}” the most",
        description="\n".join(lines),
        color=discord.Color.gold(),
    )
    embed.set_footer(text=f"Said {times(total)} by {people(members)}")
    await interaction.response.send_message(embed=embed)


@app_commands.command(name="words", description="List the words this server counts")
@app_commands.guild_only()
async def words_command(interaction: discord.Interaction) -> None:
    bot = bot_of(interaction)
    tracked = bot.store.words(interaction.guild_id or 0)
    if not tracked:
        raise UserFacingError(NO_WORDS)
    lines = []
    for w in tracked:
        total, members = bot.store.totals(w.guild_id, w.word)
        notes = ["whole word" if w.whole_word else "anywhere"]
        if w.backfilled:
            notes.append("includes past messages")
        lines.append(f"{bold(w.word)}: {times(total)} by {people(members)} ({', '.join(notes)})")
    await interaction.response.send_message("Words this server counts, in any capitalization:\n" + "\n".join(lines))


def load_env_file(path: Path) -> None:
    """Read KEY=value lines into the environment; variables that are already set win."""
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        key, sep, value = line.partition("=")
        key = key.strip()
        if sep and key and not key.startswith("#"):
            os.environ.setdefault(key, value.strip().strip("'\""))


async def run(token: str, db_path: Path) -> int:
    store = Store(db_path)
    log.info("Database: %s", db_path)
    bot = CounterBot(store)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):  # Windows has no signal handlers
            loop.add_signal_handler(sig, lambda: bot.spawn(bot.close()))
    try:
        async with bot:
            await bot.start(token)
    except discord.LoginFailure:
        log.critical("FATAL: Discord rejected the bot token. Copy a fresh one from the Bot page (Reset Token).")
        return 78
    except discord.PrivilegedIntentsRequired:
        log.critical(
            "FATAL: Message Content Intent is off. Turn it on at "
            "https://discord.com/developers/applications/%s/bot (Privileged Gateway Intents), then restart the bot.",
            bot.application_id,
        )
        return 78
    finally:
        store.close()
    return 0


def main() -> None:
    load_env_file(HERE / ".env")
    level = os.environ.get("LOG_LEVEL", "INFO").upper()
    discord.utils.setup_logging(
        level=logging.getLevelNamesMapping().get(level, logging.INFO),
        # Plain text: discord.py would otherwise add colour codes whenever it runs in Docker.
        formatter=logging.Formatter("[{asctime}] [{levelname:<8}] {name}: {message}", "%Y-%m-%d %H:%M:%S", style="{"),
    )
    token = os.environ.get("DISCORD_TOKEN", "").strip()
    if not token:
        log.critical("FATAL: DISCORD_TOKEN is not set. Run ./set-token.sh to add it.")
        sys.exit(78)
    db_path = Path(os.environ.get("DATABASE_PATH") or HERE / "data" / "counter.db")
    sys.exit(asyncio.run(run(token, db_path)))


if __name__ == "__main__":
    main()
