"""About how many syllables a voice says for some text: what a clip's own pace is measured in.

Words a minute took "MEMO_MAX_S = 600 in moods.html:9371" for five words, when the voice says about thirty
syllables: the clip read as slow and was played at 1.45 times, the one after it at 0.88 (Justin, #interfaces,
24 Dec 2026: "still very high variability in the speed of voice readbacks ... Maybe we need to do
syllables-per-minute?"). An estimate for English, by its spelling: no dictionary, and right to a few in a hundred
over a sentence, which is all a pace needs. Pauses count too, as the syllables that would fit in them.
"""

import re

_TOKEN = re.compile(r"\d[\d,]*(?:\.\d+)*|[A-Za-zÀ-ɏ]+(?:['’][A-Za-z]+)*|[^\sA-Za-zÀ-ɏ\d]")
_SMALL = (2, 1, 1, 1, 1, 1, 1, 2, 1, 1, 1, 3, 1, 2, 2, 2, 2, 3, 2, 2)   # zero to nineteen
_TENS = (0, 0, 2, 2, 2, 2, 2, 3, 2, 2)                                  # twenty to ninety
_SAID = {'=': 2, '+': 1, '%': 2, '&': 1, '@': 1, '/': 1, '_': 0, '#': 1, '$': 2, '→': 1, '×': 1, '°': 2}
_PAUSE = {'.': 2.5, '!': 2.5, '?': 2.5, '…': 2.5, ':': 1.8, ';': 1.8, ',': 1.2, '—': 1.5, '–': 1.0, '(': 0.8, ')': 0.8}
_TAG = re.compile(r'\[[^\]\n]*\]')          # [sighs]: performed, not said


def number(n):
    """The syllables of a whole number read out: 600 is "six hundred", 3."""
    if n < 20:
        return _SMALL[n]
    if n < 100:
        return _TENS[n // 10] + (_SMALL[n % 10] if n % 10 else 0)
    for size, name in ((10 ** 9, 2), (10 ** 6, 2), (1000, 2), (100, 2)):
        if n >= size:
            return number(n // size) + name + (number(n % size) if n % size else 0)
    return 0


def _digits(text):
    parts = text.replace(',', '').split('.')
    out = 0
    for i, part in enumerate(parts):
        if not part:
            continue
        if i or len(part) > 12 or (part[0] == '0' and len(part) > 1):  # after a point, or a code: digit by digit
            out += (1 if i else 0) + sum(_SMALL[int(d)] for d in part)
        elif len(part) == 4 and 1100 <= int(part) <= 2099 and ',' not in text and part[2:] != '00':  # a year's way
            out += number(int(part[:2])) + number(int(part[2:])) + (1 if part[2] == '0' else 0)
        else:
            out += number(int(part))
    return out


def word(text):
    """One word's syllables, by its vowels: at least one. Capitals with no way to say them are spelled."""
    letters = re.sub(r"['’]", '', text)
    if letters.isupper() and (1 < len(letters) <= 5) and (len(letters) <= 3 or not re.search('[AEIOUY]', letters)):
        return sum(3 if c == 'W' else 1 for c in letters)
    w = letters.lower()
    groups = re.findall(r'[aeiouyà-ɏ]+', w)
    n = len(groups)
    n += len(re.findall(r'(?<![cgstxl])i[aou]|(?<=[aeu])i(?=ng)|(?<=o)i(?=ng)|(?<![qg])ua(?=[lt])|eo(?!p)|(?<=qu)ie|dea', w))   # "radio", "going"
    if re.search(r'[^aeiouy]e$', w) and not re.search(r'[^aeiouylr]le$', w) and n > 1:
        n -= 1                                                     # the silent e
    if re.search(r'[^aeiouytd]ed$', w) and n > 1:
        n -= 1                                                     # "asked", not "wanted"
    if re.search(r'[^aeiouyscxzgh]es$', w) and not re.search(r'[^aeiouylr]les$', w) and n > 1:
        n -= 1                                                     # "times", not "boxes" or "tables"
    if re.search(r"[^aeiouyr]n['’]t$", text.lower()) and not re.search(r"(?:do|wo|ca)n['’]t$", text.lower()):
        n += 1                                                     # "didn't", not "don't"
    return max(n, 1)


A_WORD = 1.63    # one ordinary word of these readings, in syllables and its share of the pauses (53 clips, Dec 2026)


def words(text):
    """`text`'s length in ordinary words: what a listener's words a minute are counted in."""
    return round(sum(count(text)) / A_WORD, 1)


def count(text):
    """(syllables said, the pauses as syllables) for `text`, about."""
    said, paused = 0, 0.0
    text = re.sub(r'([a-z])([A-Z])', r'\1 \2', _TAG.sub(' ', text or '')).strip()
    tokens = list(_TOKEN.finditer(text))
    for i, m in enumerate(tokens):
        t, after = m.group(), text[m.end():m.end() + 1]
        if t[0].isdigit():
            said += _digits(t)
        elif t[0].isalpha():
            said += word(t)
        elif t in '.:' and after and not after.isspace():
            said += 1 if t == '.' else 0                           # "moods.html": "dot" is said
        else:
            said += _SAID.get(t, 0)
            if after == '' or not after.strip() or t in '—–(':
                paused += _PAUSE.get(t, 0)
    paused += 1.5 * len(re.findall(r'\n\s*\n', text))
    return said, paused
