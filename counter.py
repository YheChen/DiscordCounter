"""Word matching: how many times does a tracked word appear in a message?

Matching ignores case, so CAT, cat, CaT and cAt all count as "cat". Text is
also Unicode-normalized (NFKC + casefold), so fullwidth ＣＡＴ counts as "cat"
and STRASSE matches "straße".
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

MAX_WORD_LENGTH = 64

# A letter or digit. Underscore is deliberately left out so that Discord's
# _italics_ still count as a whole word.
_ALNUM = r"[^\W_]"


def normalize(text: str) -> str:
    """Fold away case and Unicode presentation differences."""
    return unicodedata.normalize("NFKC", text).casefold()


def clean_word(raw: str) -> str:
    """Canonical form of a word or phrase: normalized and single-spaced."""
    return " ".join(normalize(raw).split())


def validate_word(raw: str) -> str:
    """clean_word(), rejecting values that can't be tracked."""
    word = clean_word(raw)
    if not word:
        raise ValueError("The word can't be empty.")
    if len(word) > MAX_WORD_LENGTH:
        raise ValueError(f"Keep it to {MAX_WORD_LENGTH} characters or fewer.")
    return word


def build_pattern(word: str, whole_word: bool = True) -> re.Pattern[str]:
    """Regex that finds a cleaned word in normalized text.

    Spaces inside a phrase match any run of whitespace. In whole-word mode an
    edge that is a letter or digit can't touch another letter or digit: "cat"
    matches "cat!", "cat's" and "_cat_", but not "cats" or "concatenate".
    Punctuation edges (like the ")" in ":)") have no such rule.
    """
    body = r"\s+".join(re.escape(part) for part in word.split())
    if whole_word:
        if word[0].isalnum():
            body = rf"(?<!{_ALNUM}){body}"
        if word[-1].isalnum():
            body = rf"{body}(?!{_ALNUM})"
    return re.compile(body)


@dataclass(frozen=True)
class Matcher:
    word: str
    whole_word: bool
    pattern: re.Pattern[str]

    @classmethod
    def create(cls, word: str, whole_word: bool = True) -> Matcher:
        return cls(word, whole_word, build_pattern(word, whole_word))

    def count(self, normalized_text: str) -> int:
        return sum(1 for _ in self.pattern.finditer(normalized_text))


def count_words(matchers: Iterable[Matcher], text: str) -> dict[str, int]:
    """{word: occurrences} for each matcher found in the text; misses are left out."""
    folded = normalize(text)
    hits = {}
    for matcher in matchers:
        if n := matcher.count(folded):
            hits[matcher.word] = n
    return hits
