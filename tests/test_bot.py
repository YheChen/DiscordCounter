import asyncio
import json
import unittest
from types import SimpleNamespace

import discord

from bot import CounterBot, scan_history
from storage import Store, TrackedWord

G = 10
ALICE, BOB = 1, 2


def message(content, *, msg_id=1000, author=ALICE, bot=False, webhook_id=None, guild=G, kind=discord.MessageType.default):
    return SimpleNamespace(
        id=msg_id,
        content=content,
        author=SimpleNamespace(id=author, bot=bot),
        webhook_id=webhook_id,
        type=kind,
        guild=SimpleNamespace(id=guild) if guild is not None else None,
    )


class FakeChannel:
    def __init__(self, messages, error=None, name="general"):
        self.messages, self.error, self.name = messages, error, name

    async def history(self, limit=None, before=None):
        for m in self.messages:
            if m.id < before.id:
                yield m
        if self.error is not None:
            raise self.error


def forbidden():
    return discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Access")


class CommandTreeTest(unittest.TestCase):
    def setUp(self):
        self.bot = CounterBot(Store(":memory:"))
        self.addCleanup(self.bot.store.close)

    def test_commands_are_registered(self):
        commands = {c.name: c for c in self.bot.tree.get_commands()}
        self.assertEqual(sorted(commands), ["count", "leaderboard", "track", "words"])
        self.assertEqual(sorted(c.name for c in commands["track"].commands), ["add", "backfill", "remove", "reset"])

    def test_payload_serializes_and_admin_commands_are_restricted(self):
        payload = {c["name"]: c for c in (cmd.to_dict(self.bot.tree) for cmd in self.bot.tree.get_commands())}
        json.dumps(payload)  # what sync_commands hashes
        self.assertEqual(int(payload["track"]["default_member_permissions"]), discord.Permissions(manage_guild=True).value)
        self.assertIsNone(payload["count"]["default_member_permissions"])


class LiveCountingTest(unittest.TestCase):
    def setUp(self):
        self.bot = CounterBot(Store(":memory:"))
        self.addCleanup(self.bot.store.close)
        self.bot.store.add_word(G, "cat", whole_word=True, since_id=0)
        self.bot.refresh_matchers()

    def send(self, msg):
        asyncio.run(self.bot.on_message(msg))

    def test_counts_any_capitalization(self):
        self.send(message("CAT cat CaT cAt"))
        self.send(message("my cat is a Cat", author=BOB))
        self.assertEqual(self.bot.store.count(G, "cat", ALICE), 4)
        self.assertEqual(self.bot.store.count(G, "cat", BOB), 2)

    def test_ignores_what_should_not_count(self):
        self.send(message("cat", bot=True))
        self.send(message("cat", webhook_id=123))
        self.send(message("cat", guild=None))  # DM
        self.send(message("cat", guild=99))  # server that tracks nothing
        self.send(message("cat", kind=discord.MessageType.new_member))
        self.send(message("cats concatenate"))
        self.send(message(""))
        self.assertEqual(self.bot.store.totals(G, "cat"), (0, 0))

    def test_new_words_apply_immediately(self):
        self.bot.store.add_word(G, "dog", whole_word=False, since_id=0)
        self.bot.refresh_matchers(G)
        self.send(message("DOGGO cat"))
        self.assertEqual(self.bot.store.user_counts(G, ALICE), {"cat": 1, "dog": 1})


class BackfillTest(unittest.TestCase):
    def test_counts_only_messages_before_each_words_start(self):
        words = [
            TrackedWord(G, "cat", True, since_id=500, backfilled=False),
            TrackedWord(G, "dog", True, since_id=300, backfilled=False),
        ]
        general = FakeChannel([
            message("Cat dog", msg_id=100),
            message("CAT DOG", msg_id=400, author=BOB),  # after dog started: only cat counts
            message("cat", msg_id=600),  # after both started: counted live instead
            message("cat cat", msg_id=200, bot=True),
        ])
        found, stats = asyncio.run(scan_history([general], words))
        self.assertEqual(found, {("cat", ALICE): 1, ("dog", ALICE): 1, ("cat", BOB): 1})
        self.assertEqual((stats.done, stats.skipped, stats.messages), (1, 0, 3))

    def test_unreadable_channels_contribute_nothing(self):
        words = [TrackedWord(G, "cat", True, since_id=1000, backfilled=False)]
        channels = [
            FakeChannel([message("cat", msg_id=1)]),
            FakeChannel([], error=forbidden(), name="private"),
            FakeChannel([message("cat cat", msg_id=2)], error=forbidden(), name="fails-midway"),
        ]
        with self.assertLogs("counter", "WARNING") as logs:
            found, stats = asyncio.run(scan_history(channels, words))
        self.assertEqual(len(logs.records), 2)
        self.assertEqual(found, {("cat", ALICE): 1})
        self.assertEqual((stats.done, stats.skipped), (1, 2))


if __name__ == "__main__":
    unittest.main()
