import unittest

from counter import MAX_WORD_LENGTH, Matcher, clean_word, count_words, validate_word


def hits(word: str, text: str, whole_word: bool = True) -> int:
    return count_words([Matcher.create(clean_word(word), whole_word)], text).get(clean_word(word), 0)


class CaseInsensitivity(unittest.TestCase):
    def test_every_capitalization_counts_the_same(self):
        for spelling in ("CAT", "cat", "CaT", "cAt", "Cat"):
            with self.subTest(spelling=spelling):
                self.assertEqual(hits("cat", spelling), 1)

    def test_tracked_word_capitalization_does_not_matter(self):
        self.assertEqual(hits("CaT", "i love my cat"), 1)

    def test_counts_every_occurrence(self):
        self.assertEqual(hits("cat", "CAT cat CaT cAt"), 4)

    def test_unicode_folding(self):
        self.assertEqual(hits("cat", "ＣＡＴ"), 1)  # fullwidth
        self.assertEqual(hits("straße", "STRASSE"), 1)


class WholeWords(unittest.TestCase):
    def test_punctuation_and_markdown_around_the_word(self):
        for text in ("cat!", "cat's toy", "(cat)", "**cat**", "_cat_", "||cat||", "cat.", "#cat", "cat\nnext line"):
            with self.subTest(text=text):
                self.assertEqual(hits("cat", text), 1)

    def test_longer_words_do_not_count(self):
        for text in ("cats", "concatenate", "category", "bobcat", "cat2"):
            with self.subTest(text=text):
                self.assertEqual(hits("cat", text), 0)

    def test_inside_words_mode(self):
        self.assertEqual(hits("cat", "concatenate", whole_word=False), 1)
        self.assertEqual(hits("cat", "CATCAT", whole_word=False), 2)

    def test_phrases_allow_any_whitespace(self):
        self.assertEqual(hits("good morning", "GOOD   Morning all, good\nmorning"), 2)
        self.assertEqual(hits("good morning", "goodmorning"), 0)

    def test_punctuation_edges_have_no_boundary_rule(self):
        self.assertEqual(hits(":)", "hi:) :)"), 2)
        self.assertEqual(hits("c++", "I love C++!"), 1)
        self.assertEqual(hits("c++", "abc++"), 0)

    def test_regex_characters_are_literal(self):
        self.assertEqual(hits("a.b", "axb"), 0)
        self.assertEqual(hits("a.b", "a.b"), 1)


class Words(unittest.TestCase):
    def test_clean_word_normalizes(self):
        self.assertEqual(clean_word("  Good   MORNING "), "good morning")

    def test_validate_word_rejects_empty_and_long(self):
        with self.assertRaises(ValueError):
            validate_word("   ")
        with self.assertRaises(ValueError):
            validate_word("x" * (MAX_WORD_LENGTH + 1))
        self.assertEqual(validate_word("CAT"), "cat")

    def test_count_words_reports_only_hits(self):
        matchers = [Matcher.create("cat"), Matcher.create("dog")]
        self.assertEqual(count_words(matchers, "Cat cat"), {"cat": 2})
        self.assertEqual(count_words(matchers, "nothing here"), {})


if __name__ == "__main__":
    unittest.main()
