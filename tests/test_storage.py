import tempfile
import unittest
from pathlib import Path

from storage import Store

G = 10  # guild id
ALICE, BOB, CAROL = 1, 2, 3


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def test_add_and_remove_words(self):
        self.assertTrue(self.store.add_word(G, "cat", whole_word=True, since_id=100))
        self.assertFalse(self.store.add_word(G, "cat", whole_word=False, since_id=200))
        self.store.add_word(G, "dog", whole_word=False, since_id=300)
        self.store.add_word(99, "cat", whole_word=True, since_id=400)
        self.assertEqual([w.word for w in self.store.words(G)], ["cat", "dog"])
        self.assertEqual(len(self.store.words()), 3)
        cat = self.store.words(G)[0]
        self.assertTrue(cat.whole_word)
        self.assertEqual(cat.since_id, 100)
        self.assertFalse(cat.backfilled)

        self.store.add_counts(G, ALICE, {"cat": 5})
        self.assertTrue(self.store.remove_word(G, "cat"))
        self.assertFalse(self.store.remove_word(G, "cat"))
        self.assertEqual(self.store.count(G, "cat", ALICE), 0, "removing a word deletes its counts")
        self.assertEqual([w.word for w in self.store.words(99)], ["cat"], "other servers are untouched")

    def test_counts_accumulate(self):
        self.store.add_word(G, "cat", whole_word=True, since_id=1)
        self.store.add_word(G, "dog", whole_word=True, since_id=1)
        self.store.add_counts(G, ALICE, {"cat": 2})
        self.store.add_counts(G, ALICE, {"cat": 3, "dog": 1})
        self.assertEqual(self.store.count(G, "cat", ALICE), 5)
        self.assertEqual(self.store.user_counts(G, ALICE), {"cat": 5, "dog": 1})
        self.assertEqual(self.store.user_counts(G, BOB), {"cat": 0, "dog": 0})

    def test_leaderboard_rank_and_totals(self):
        self.store.add_word(G, "cat", whole_word=True, since_id=1)
        self.store.add_counts(G, ALICE, {"cat": 5})
        self.store.add_counts(G, BOB, {"cat": 9})
        self.store.add_counts(G, CAROL, {"cat": 5})
        self.assertEqual(self.store.leaderboard(G, "cat"), [(BOB, 9), (ALICE, 5), (CAROL, 5)])
        self.assertEqual(self.store.leaderboard(G, "cat", limit=1), [(BOB, 9)])
        self.assertEqual(self.store.rank(G, "cat", BOB), 1)
        self.assertEqual(self.store.rank(G, "cat", ALICE), 2)
        self.assertEqual(self.store.rank(G, "cat", CAROL), 2, "ties share a rank")
        self.assertIsNone(self.store.rank(G, "cat", 42))
        self.assertEqual(self.store.totals(G, "cat"), (19, 3))
        self.assertEqual(self.store.totals(G, "dog"), (0, 0))

    def test_reset_one_member(self):
        self.store.add_word(G, "cat", whole_word=True, since_id=1)
        self.store.add_counts(G, ALICE, {"cat": 5})
        self.store.add_counts(G, BOB, {"cat": 2})
        self.assertTrue(self.store.reset(G, "cat", ALICE))
        self.assertFalse(self.store.reset(G, "cat", ALICE))
        self.assertEqual(self.store.count(G, "cat", ALICE), 0)
        self.assertEqual(self.store.count(G, "cat", BOB), 2)

    def test_finish_backfill_applies_once(self):
        self.store.add_word(G, "cat", whole_word=True, since_id=100)
        self.store.add_counts(G, ALICE, {"cat": 1})  # counted live
        found = {("cat", ALICE): 4, ("cat", BOB): 2}
        self.assertEqual(self.store.finish_backfill(G, {"cat": 100}, found), ["cat"])
        self.assertEqual(self.store.count(G, "cat", ALICE), 5)
        self.assertEqual(self.store.count(G, "cat", BOB), 2)
        self.assertTrue(self.store.words(G)[0].backfilled)
        self.assertEqual(self.store.finish_backfill(G, {"cat": 100}, found), [], "never applied twice")
        self.assertEqual(self.store.count(G, "cat", ALICE), 5)

    def test_finish_backfill_skips_words_changed_during_scan(self):
        self.store.add_word(G, "cat", whole_word=True, since_id=100)
        self.store.add_word(G, "dog", whole_word=True, since_id=100)
        self.store.remove_word(G, "cat")
        self.store.add_word(G, "cat", whole_word=True, since_id=500)  # re-added mid-scan
        self.store.remove_word(G, "dog")  # removed mid-scan
        found = {("cat", ALICE): 4, ("dog", ALICE): 3}
        self.assertEqual(self.store.finish_backfill(G, {"cat": 100, "dog": 100}, found), [])
        self.assertEqual(self.store.count(G, "cat", ALICE), 0)
        self.assertEqual(self.store.count(G, "dog", ALICE), 0)

    def test_meta(self):
        self.assertIsNone(self.store.get_meta("k"))
        self.store.set_meta("k", "a")
        self.store.set_meta("k", "b")
        self.assertEqual(self.store.get_meta("k"), "b")

    def test_data_survives_reopening(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "counter.db"
            store = Store(path)
            store.add_word(G, "cat", whole_word=True, since_id=1)
            store.add_counts(G, ALICE, {"cat": 3})
            store.close()
            reopened = Store(path)
            self.assertEqual(reopened.count(G, "cat", ALICE), 3)
            reopened.close()


if __name__ == "__main__":
    unittest.main()
