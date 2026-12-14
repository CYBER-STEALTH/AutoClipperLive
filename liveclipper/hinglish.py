"""Devanagari -> Hinglish (Hindi in everyday Latin spelling), for captions.

Whisper writes Hindi speech in Devanagari. Indian shorts are captioned in
Hinglish ("kya kar raha hai bhai"), so we romanize: letter mapping, the Hindi
schwa-deletion rule (करना -> "karna", not "karana") and a small dictionary of
common words spelled the way people actually type them. Latin text (English
words Whisper already wrote in Latin) passes through untouched.
"""
from __future__ import annotations

import re

CONSONANTS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh", "ष": "sh",
    "स": "s", "ह": "h", "ळ": "l",
}
NUKTA_FORMS = {"क": "q", "ख": "kh", "ग": "g", "ज": "z", "ड": "d", "ढ": "dh", "फ": "f", "य": "y"}
PRECOMPOSED = {"क़": "क़", "ख़": "ख़", "ग़": "ग़", "ज़": "ज़", "ड़": "ड़", "ढ़": "ढ़", "फ़": "फ़", "य़": "य़"}
VOWELS = {  # independent vowels
    "अ": "a", "आ": "aa", "इ": "i", "ई": "i", "उ": "u", "ऊ": "u", "ऋ": "ri",
    "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऑ": "o", "ऍ": "e",
}
MATRAS = {
    "ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "u", "ृ": "ri",
    "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ॉ": "o", "ॅ": "e",
}
VIRAMA, NUKTA = "्", "़"
NASAL = {"ं": "n", "ँ": "n"}
OTHER = {"ः": "h", "।": "", "॥": "", "ॐ": "om"}
DIGITS = {chr(0x0966 + i): str(i) for i in range(10)}

# common words, the way they are usually typed
COMMON = {
    "है": "hai", "हैं": "hain", "में": "mein", "मैं": "main", "नहीं": "nahi", "नही": "nahi",
    "यह": "yeh", "वह": "woh", "ये": "ye", "वो": "wo", "क्या": "kya", "कि": "ki", "की": "ki",
    "और": "aur", "भी": "bhi", "तो": "toh", "हम": "hum", "तुम": "tum", "कुछ": "kuch",
    "बहुत": "bahut", "अब": "ab", "सब": "sab", "भाई": "bhai", "यार": "yaar", "आप": "aap",
    "आज": "aaj", "हाँ": "haan", "हां": "haan", "मत": "mat", "पर": "par", "से": "se",
    "का": "ka", "के": "ke", "को": "ko", "ने": "ne", "हो": "ho", "था": "tha", "थी": "thi",
    "थे": "the", "गया": "gaya", "गई": "gayi", "रहा": "raha", "रही": "rahi", "रहे": "rahe",
    "कर": "kar", "करो": "karo", "चल": "chal", "चलो": "chalo", "देख": "dekh", "देखो": "dekho",
    "मेरा": "mera", "मेरी": "meri", "तेरा": "tera", "तेरी": "teri", "उसको": "usko",
    "इसको": "isko", "क्यों": "kyun", "कैसे": "kaise", "कहाँ": "kahan", "कहां": "kahan",
    "अरे": "arre", "बस": "bas", "एक": "ek", "दो": "do", "गाड़ी": "gaadi", "पैसे": "paise",
}

DEVANAGARI = re.compile(r"[ऀ-ॿ]")


def _units(word: str):
    """Split a word into units: [kind, latin_consonant_or_None, vowel_or_None, vowel_is_inherent, suffix]."""
    for a, b in PRECOMPOSED.items():
        word = word.replace(a, b)
    units = []
    i = 0
    while i < len(word):
        ch = word[i]
        if ch in CONSONANTS:
            cons = CONSONANTS[ch]
            if i + 1 < len(word) and word[i + 1] == NUKTA:
                cons = NUKTA_FORMS.get(ch, cons)
                i += 1
            nxt = word[i + 1] if i + 1 < len(word) else ""
            if nxt in MATRAS:
                units.append(["C", cons, MATRAS[nxt], False, ""])
                i += 2
            elif nxt == VIRAMA:
                units.append(["C", cons, None, False, ""])
                i += 2
            else:
                units.append(["C", cons, "a", True, ""])
                i += 1
        elif ch in VOWELS:
            v = VOWELS[ch]
            if v == "aa" and units:  # "aa" only starts a word (aaj, aap); inside: हुआ -> "hua"
                v = "a"
            units.append(["V", None, v, False, ""])
            i += 1
        elif ch in NASAL or ch in OTHER or ch in DIGITS:
            out = NASAL.get(ch) or OTHER.get(ch) or DIGITS.get(ch, "")
            if units:
                units[-1][4] += out
            else:
                units.append(["X", None, None, False, out])
            i += 1
        else:  # anything else (Latin, punctuation) passes through
            units.append(["X", None, None, False, ch])
            i += 1
    return units


def _has_vowel(u) -> bool:
    return u[0] in "CV" and u[2] is not None


def word_to_hinglish(word: str) -> str:
    if not DEVANAGARI.search(word):
        return word
    stripped = word.strip("।॥.,!?\"'")
    if stripped in COMMON:
        return word.replace(stripped, COMMON[stripped]).replace("।", "").replace("॥", "")
    units = _units(word)
    syl = [i for i, u in enumerate(units) if u[0] in "CV"]
    if syl:
        last = units[syl[-1]]
        if last[0] == "C" and last[3] and len(syl) > 1:  # word-final schwa is silent
            last[2] = None
        # medial schwa deletion, right to left: V C [a] C V  ->  V C C V
        for k in range(len(syl) - 2, 0, -1):
            u = units[syl[k]]
            prev, nxt = units[syl[k - 1]], units[syl[k + 1]]
            if u[0] == "C" and u[3] and u[2] is not None and _has_vowel(prev) \
                    and nxt[0] == "C" and _has_vowel(nxt):
                u[2] = None
    out = []
    for idx, (kind, cons, vowel, _, suffix) in enumerate(units):
        nxt = units[idx + 1][1] if idx + 1 < len(units) else None
        if suffix == "n" and nxt and nxt[0] in "pbm":  # नंबर -> "nambar"
            suffix = "m"
        out.append((cons or "") + (vowel or "") + suffix)
    return "".join(out)


def to_hinglish(text: str) -> str:
    return " ".join(word_to_hinglish(w) for w in text.split())
