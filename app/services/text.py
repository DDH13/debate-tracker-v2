"""Text and name normalization helpers, ported from the Java app's `StringUtil` and
`InstitutionService`. Pure functions only: nothing here touches the database."""

import html
import re
import unicodedata
from typing import Literal

_TAG_RE = re.compile(r"<[^>]*>")
_WHITESPACE_RE = re.compile(r"\s+")
_SPACE_CHARS = {
    " ": " ",  # NBSP
    " ": " ",  # figure space
    " ": " ",  # narrow NBSP
}
_PUNCTUATION_MAP = str.maketrans(
    {
        "‘": "'",
        "’": "'",
        "“": '"',
        "”": '"',
        "–": "-",
        "—": "-",
    }
)
_NAME_PREFIXES = {"de", "la", "van", "von"}
_LOWERCASE_PARTICLES = {"la", "van", "von"}
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]")


def normalize_text(raw: str | None) -> str:
    """Strip HTML tags, unescape entities, NFKC-normalize, map exotic spaces/quotes/dashes to
    ASCII, collapse whitespace and trim."""
    if not raw:
        return ""
    text = _TAG_RE.sub(" ", raw)
    text = html.unescape(text)
    text = unicodedata.normalize("NFKC", text)
    for char, replacement in _SPACE_CHARS.items():
        text = text.replace(char, replacement)
    text = text.translate(_PUNCTUATION_MAP)
    return _WHITESPACE_RE.sub(" ", text).strip()


def name_key(name: str | None) -> str:
    """Case-insensitive identity key for a person's name."""
    return normalize_text(name).casefold()


def split_name(name: str | None) -> tuple[str | None, str | None]:
    """Heuristic first/last split, used only when the source supplies no `last_name`.

    First token is the first name; the last name is the last token, or a prefix
    (`de|la|van|von`) plus the token after it. A single token has no last name."""
    tokens = [t for t in re.split(r"[\s.]+", normalize_text(name)) if t]
    if not tokens:
        return None, None
    first = tokens[0]
    if len(tokens) == 1:
        return first, None
    last = tokens[-1]
    if len(tokens) > 2 and tokens[-2].lower() in _NAME_PREFIXES:
        last = f"{tokens[-2]} {tokens[-1]}"
    return first, last


def tidy_case(name: str) -> str:
    """Title-case a name only when it is entirely lower- or upper-case, keeping `la/van/von`
    lowercase. Mixed-case input (e.g. "McDonald") is left untouched."""
    if not name or not (name.islower() or name.isupper()):
        return name
    words = []
    for index, word in enumerate(name.split(" ")):
        lowered = word.lower()
        if index > 0 and lowered in _LOWERCASE_PARTICLES:
            words.append(lowered)
        else:
            words.append("-".join(part.capitalize() for part in lowered.split("-")))
    return " ".join(words)


def institution_key(name: str | None) -> str:
    """Lowercase and drop everything except `[a-z0-9]`, so "St. Peter's College" and
    "St Peters College" share a key."""
    return _NON_ALNUM_RE.sub("", normalize_text(name).lower())


_SCHOOL_GENERIC = {"the", "of", "in", "at", "and", "school", "college"}
_SCHOOL_ALIASES = {"s": "st", "saint": "st", "mt": "mount"}
_SCHOOL_SPLIT_RE = re.compile(r"[^a-z0-9]+")


def school_tokens(name: str | None) -> list[str]:
    """The words that tell schools apart: lowercased, apostrophes dropped, `s`/`saint` -> `st`,
    `mt` -> `mount`, and generic words (`the`, `of`, `school`, `college`, ...) removed. So
    "The British School in Colombo" and "British School of Colombo" are both
    `["british", "colombo"]`, and "S. Thomas' College" is `["st", "thomas"]`. Typos of "school"
    and "college" are dropped too."""
    text = normalize_text(name).lower().replace("'", "")
    tokens = (_SCHOOL_ALIASES.get(w, w) for w in _join_initials([w for w in _SCHOOL_SPLIT_RE.split(text) if w]))
    return [t for t in tokens if t not in _SCHOOL_GENERIC and not _misspelt_generic(t)]


def _join_initials(words: list[str]) -> list[str]:
    """Join runs of two or more single letters ("d", "s" -> "ds") so "D.S." equals "DS"."""
    out: list[str] = []
    run = ""
    for word in words + [""]:
        if len(word) == 1:
            run += word
            continue
        if run:
            out.append(run)
            run = ""
        if word:
            out.append(word)
    return out


def _misspelt_generic(word: str) -> bool:
    """"colege", "scool": a typo of a generic word is just as generic."""
    return len(word) >= 5 and any(
        word[0] == g[0] and abs(len(word) - len(g)) <= 1 and jaro_winkler(word, g) >= 0.92
        for g in ("school", "college")
    )


def jaro_winkler(a: str, b: str) -> float:
    """Jaro-Winkler similarity in [0, 1] with the standard 0.1 prefix scale and 4-char
    prefix cap, matching Apache Commons Text."""
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0

    match_window = max(max(len(a), len(b)) // 2 - 1, 0)
    a_matched = [False] * len(a)
    b_matched = [False] * len(b)
    matches = 0
    for i, char in enumerate(a):
        low = max(0, i - match_window)
        high = min(len(b), i + match_window + 1)
        for j in range(low, high):
            if not b_matched[j] and b[j] == char:
                a_matched[i] = b_matched[j] = True
                matches += 1
                break
    if matches == 0:
        return 0.0

    transpositions = 0
    j = 0
    for i, char in enumerate(a):
        if a_matched[i]:
            while not b_matched[j]:
                j += 1
            if char != b[j]:
                transpositions += 1
            j += 1
    transpositions //= 2

    jaro = (matches / len(a) + matches / len(b) + (matches - transpositions) / matches) / 3
    prefix = 0
    for x, y in zip(a[:4], b[:4]):
        if x != y:
            break
        prefix += 1
    return jaro + prefix * 0.1 * (1 - jaro)


# Two words are a spelling variant of each other at this Jaro-Winkler score, provided they start
# with the same letter (so "nalanda" is never "ananda") and are at least 4 letters long.
_WORD_VARIANT_SCORE = 0.92


def same_word(a: str, b: str) -> bool:
    """Equal, or a spelling variant ("visakha" / "vishaka", "senaratne" / "senarathne")."""
    if a == b:
        return True
    return min(len(a), len(b)) >= 4 and a[0] == b[0] and jaro_winkler(a, b) >= _WORD_VARIANT_SCORE


def _symbol_to_space(char: str) -> str:
    """Emoji and other symbols (Unicode category S*, plus emoji variation selectors) become a
    separator; letters, digits and combining marks (Sinhala / Tamil vowel signs) stay."""
    if unicodedata.category(char).startswith("S") or "\ufe00" <= char <= "\ufe0f":
        return " "
    return char


def person_key(name: str | None) -> str:
    """`name_key` with whitespace and dots both treated as separators, so "S.M.Yuthmi Vinethya"
    and "S. M. Yuthmi Vinethya" share a key. Emoji and other symbols are dropped, since tabs
    decorate names ("Vidath Marasinghe 🥈"), and so is a token left with no letter or digit
    (a lone "-", an emoji joiner). Hyphens and apostrophes inside a word are untouched."""
    cleaned = "".join(_symbol_to_space(c) for c in name_key(name))
    return " ".join(
        t for t in re.split(r"[\s.]+", cleaned) if any(c.isalnum() for c in t)
    )


NameRelation = Literal["spelling", "middle", "reordered", "initials"]


def name_relation(a: str | None, b: str | None) -> NameRelation | None:
    """How two different person names may refer to one person, or None (equal keys or unrelated):

    - `spelling`: same words, exactly one of them spelt differently ("Rachel Schokman" /
      "Rachel Shockman"). Two differing words ("Sethula Senhas" / "Sethuja Sehas") is not enough.
    - `reordered`: the same words in another order ("Jathuran Selvendra" / "Selvendra Jathuran").
    - `middle`: same first and last word (up to one spelling variant), one side has extra middle
      words ("Vihanga Lokuliyana" / "Vihanga Senith Lokuliyana").
    - `initials`: same surname, and given names equal or an initial of the other's
      ("B.S.Jayawardhana" / "Binadee S. Jayawardhana").

    A one-word name relates to nothing ("Sanithma" / "Sithma"): too little to go on.
    """
    left, right = person_key(a).split(), person_key(b).split()
    if len(left) < 2 or len(right) < 2 or left == right:
        return None
    if sorted(left) == sorted(right):
        return "reordered"
    if len(left) == len(right):
        differing = [(x, y) for x, y in zip(left, right) if x != y]
        if len(differing) == 1 and same_word(*differing[0]):
            return "spelling"
        if left[-1] == right[-1]:
            expanded = 0
            for x, y in differing:
                short, long_ = sorted((x, y), key=len)
                if len(short) == 1 and long_.startswith(short):
                    expanded += 1
                else:
                    return None
            if expanded:
                return "initials"
        return None
    short, long_ = sorted((left, right), key=len)
    if len(short) >= 2:
        ends = [(short[0], long_[0]), (short[-1], long_[-1])]
        if all(same_word(x, y) for x, y in ends) and sum(x != y for x, y in ends) <= 1:
            return "middle"
    return None
