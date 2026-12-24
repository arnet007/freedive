"""Hindi / Hinglish command normalizer and Devanagari-to-Latin transliterator (Jiwa-inspired)."""

from __future__ import annotations

import re
import unicodedata

_CONSONANTS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "ळ": "l", "व": "v",
    "श": "sh", "ष": "sh", "स": "s", "ह": "h",
}
_NUKTA = {"क": "q", "ख": "kh", "ग": "gh", "ज": "z", "ड": "r", "ढ": "rh", "फ": "f", "य": "y"}
_VOWELS = {
    "अ": "a", "आ": "a", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऑ": "o", "ऍ": "e",
}
_SIGNS = {
    "ा": "a", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo",
    "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ॉ": "o", "ॅ": "e",
}
_VIRAMA = "्"
_DOT = "़"
_NASALS = {"ं", "ँ"}
_VISARGA = "ः"

_COMMON_WORDS: dict[str, str] = {
    "है": "hai", "हैं": "hain", "मैं": "main", "में": "mein", "नहीं": "nahi", "नही": "nahi",
    "क्या": "kya", "यह": "yeh", "वह": "woh", "ये": "ye", "वो": "wo", "और": "aur",
    "भी": "bhi", "ही": "hi", "तो": "to", "को": "ko", "से": "se", "पर": "par",
    "अब": "ab", "अभी": "abhi", "सब": "sab", "कुछ": "kuch", "ठीक": "theek", "आप": "aap",
    "मुझे": "mujhe", "मेरा": "mera", "मेरी": "meri", "मेरे": "mere", "कर": "kar", "करो": "karo",
    "दो": "do", "दे": "de", "बंद": "band", "खोलो": "kholo", "खोल": "khol", "चलाओ": "chalao",
    "रोको": "roko", "बढ़ाओ": "badhao", "कम": "kam", "नीचे": "neeche", "ऊपर": "upar",
    "लेफ्ट": "left", "राइट": "right", "बाएं": "left", "बायें": "left", "बाईं": "left",
    "दाएं": "right", "दायें": "right", "दाईं": "right", "साइड": "side", "तरफ": "side", "तरफ़": "side",
    "पहला": "first", "दूसरा": "second", "तीसरा": "third", "आखिरी": "last",
    "सारे": "all", "सभी": "all", "बाकी": "other", "दोनों": "both",
    "क्रोम": "chrome", "गूगल": "google", "यूट्यूब": "youtube", "नोटपैड": "notepad",
    "कैलकुलेटर": "calculator", "सेटिंग्स": "settings", "टर्मिनल": "terminal",
    "पेंट": "paint", "टैब्स": "tabs", "टैब": "tab", "विंडो": "window", "विंडोज़": "windows",
    "स्क्रीनशॉट": "screenshot", "स्क्रीन": "screen", "वॉल्यूम": "volume", "आवाज़": "volume",
    "आवाज": "volume", "ब्राइटनेस": "brightness", "म्यूट": "mute", "अनम्यूट": "unmute",
    "गाना": "song", "म्यूजिक": "music", "म्यूज़िक": "music", "अगला": "next", "पिछला": "previous",
    "लॉक": "lock", "लैपटॉप": "laptop", "कंप्यूटर": "pc", "लेआउट": "layout", "जगह": "positions",
    "बदल": "swap", "वापस": "back", "लाओ": "restore", "भाई": "", "ज़रा": "", "जरा": "",
    "वीएस": "vs", "कोड": "code", "फाइल": "file", "फ़ाइल": "file", "एक्सप्लोरर": "explorer",
    "कमांड": "command", "प्रॉम्प्ट": "prompt", "सीएमडी": "cmd", "ओपन": "open", "क्लोज": "close",
    "क्लोज़": "close", "स्क्रॉल": "scroll", "बटन": "button", "क्लिक": "click",
    "साथ": "saath", "अगल": "agal", "बगल": "bagal", "लगा": "laga", "रख": "rakh",
}

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")


def has_devanagari(text: str) -> bool:
    return bool(_DEVANAGARI_RE.search(text or ""))


def transliterate_devanagari(text: str) -> str:
    """Convert Devanagari words into readable Latin Hinglish (preserving English tokens)."""
    if not text or not has_devanagari(text):
        return text or ""
    norm = unicodedata.normalize("NFC", text)
    out: list[str] = []
    for tok in re.split(r"(\s+|[.,!?;।\"'()]+)", norm):
        if not tok:
            continue
        if not has_devanagari(tok):
            out.append(tok)
            continue
        stripped = tok.strip("।")
        if stripped in _COMMON_WORDS:
            out.append(_COMMON_WORDS[stripped])
            continue
        buf: list[str] = []
        i = 0
        n = len(stripped)
        while i < n:
            ch = stripped[i]
            nxt = stripped[i + 1] if i + 1 < n else ""
            if ch in _CONSONANTS:
                base = _NUKTA[ch] if (nxt == _DOT and ch in _NUKTA) else _CONSONANTS[ch]
                if nxt == _DOT:
                    i += 1
                    nxt = stripped[i + 1] if i + 1 < n else ""
                if nxt == _VIRAMA:
                    buf.append(base)
                    i += 2
                    continue
                if nxt in _SIGNS:
                    buf.append(base + _SIGNS[nxt])
                    i += 2
                    continue
                # Suppress trailing inherent schwa on word-final consonant
                buf.append(base if i + 1 == n else base + "a")
                i += 1
                continue
            if ch in _VOWELS:
                buf.append(_VOWELS[ch])
            elif ch in _SIGNS:
                buf.append(_SIGNS[ch])
            elif ch in _NASALS:
                buf.append("n")
            elif ch == _VISARGA:
                buf.append("h")
            else:
                buf.append(ch)
            i += 1
        out.append("".join(buf))
    return re.sub(r"\s{2,}", " ", "".join(out).replace("।", ".")).strip()


# --- Hinglish / Hindi -> canonical English command normalizer ---

_FILLER_PREFIX = re.compile(r"^(?:(?:ab|phir|bhai|zara|jara|please|yaar|arre|are|ok|okay)[, ]+)+", re.I)

_WORD_SUBS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:google chrome)\b", re.I), "chrome"),
    (re.compile(r"\b(?:vs code|visual studio code)\b", re.I), "vscode"),
    (re.compile(r"\b(?:command prompt)\b", re.I), "cmd"),
    (re.compile(r"\b(?:file explorer)\b", re.I), "explorer"),
    (re.compile(r"\b(?:awaaz|awaz|aawaaz|sound)\b", re.I), "volume"),
    (re.compile(r"\b(?:roshni|light)\b", re.I), "brightness"),
    (re.compile(r"\b(?:baaye|baye|baayi|bayi|bayen)\b", re.I), "left"),
    (re.compile(r"\b(?:daaye|daye|daayi|dayi|dayen)\b", re.I), "right"),
    (re.compile(r"\b(?:taraf)\b", re.I), "side"),
    (re.compile(r"\b(?:saath saath|sath sath|agal bagal|ek saath|ek sath)\b", re.I), "side by side"),
    (re.compile(r"\b(?:sare|saare|sabhi|sab|saari|sari)\b", re.I), "all"),
    (re.compile(r"\b(?:baaki|baki)(?:\s+ke|\s+all)?\b", re.I), "other"),
    (re.compile(r"\b(?:pehla|pahla|pehle)\b", re.I), "first"),
    (re.compile(r"\b(?:dusra|doosra)\b", re.I), "second"),
    (re.compile(r"\b(?:teesra|tisra)\b", re.I), "third"),
    (re.compile(r"\b(?:aakhri|akhri|aakhiri)\b", re.I), "last"),
    (re.compile(r"\b(?:aur)\b", re.I), "and"),
    (re.compile(r"\b(?:gaana|gana|geet)\b", re.I), "song"),
    (re.compile(r"\b(?:agla)\b", re.I), "next"),
    (re.compile(r"\b(?:pichhla|pichla|purana)\b", re.I), "previous"),
    (re.compile(r"\b(?:dono)\b", re.I), "both"),
]


def normalize_hinglish_command(text: str) -> str:
    """Normalize Hindi/Hinglish voice commands to clean English equivalents for fast local routing.

    Preserves non-command sentences untouched so freeform Q&A still works naturally.
    """
    raw = (text or "").strip()
    if not raw:
        return ""
    s = transliterate_devanagari(raw) if has_devanagari(raw) else raw
    low = re.sub(r"[.!?।]+$", "", s).strip()
    low = _FILLER_PREFIX.sub("", low).strip()

    # Exact high-confidence Hindi/Hinglish phrases
    if re.match(r"^(?:previous|pichhla|pichla|purana)\s+layout\s+(?:back\s+restore|wapas\s+(?:lao|kar\s+do)|restore\s+karo|undo(?:\s+karo|\s+kar\s+do)?)$", low, re.I):
        return "undo layout"
    if re.match(r"^(?:layout\s+undo|undo\s+layout)(?:\s+karo|\s+kar\s+do)?$", low, re.I):
        return "undo layout"
    if re.match(r"^(?:both\s+|dono\s+)?(?:windows?\s+|sides?\s+|positions?\s+)?(?:swap|exchange)(?:\s+karo|\s+kar\s+do)?$", low, re.I):
        return "swap windows"
    if re.match(r"^(?:screenshot|screen\s+shot)\s+(?:lo|le\s+lo|lelo|nikalo|capture\s+karo)$", low, re.I):
        return "take screenshot"
    if re.match(r"^(?:pc|laptop|computer|screen)\s+lock(?:\s+karo|\s+kar\s+do)?$", low, re.I):
        return "lock pc"
    if re.match(r"^(?:volume|awaaz|awaz|aawaaz)\s+(?:badhao|badha\s+do|tez\s+karo|zyada\s+karo|upar\s+karo)$", low, re.I):
        return "volume up"
    if re.match(r"^(?:volume|awaaz|awaz|aawaaz)\s+(?:kam\s+karo|dhire\s+karo|dheere\s+karo|neeche\s+karo|ghatao)$", low, re.I):
        return "volume down"
    if re.match(r"^(?:brightness|roshni)\s+(?:badhao|badha\s+do|zyada\s+karo|upar\s+karo)$", low, re.I):
        return "brightness up"
    if re.match(r"^(?:brightness|roshni)\s+(?:kam\s+karo|dhire\s+karo|neeche\s+karo|ghatao)$", low, re.I):
        return "brightness down"
    if re.match(r"^(?:mute|silent)(?:\s+karo|\s+kar\s+do)?$", low, re.I):
        return "mute"
    if re.match(r"^(?:unmute)(?:\s+karo|\s+kar\s+do)?$", low, re.I):
        return "unmute"
    if re.match(r"^(?:next|agla)\s+(?:song|gaana|gana|track)(?:\s+chalao|\s+lagao)?$", low, re.I):
        return "next track"
    if re.match(r"^(?:previous|pichhla|pichla)\s+(?:song|gaana|gana|track)(?:\s+chalao|\s+lagao)?$", low, re.I):
        return "previous track"
    if re.match(r"^(?:music|gaana|gana|song|video)\s+(?:roko|band\s+karo|pause\s+karo)$", low, re.I):
        return "pause music"
    if re.match(r"^(?:music|gaana|gana|song|video)\s+(?:chalao|chalu\s+karo|play\s+karo|resume\s+karo)$", low, re.I):
        return "play music"
    if re.match(r"^(?:ruko|pause|band\s+karo\s+music)$", low, re.I):
        return "pause music"

    # Only rewrite structural tokens when the utterance actually carries a Hindi/Hinglish action cue
    has_hinglish_cue = bool(
        re.search(
            r"\b(?:kholo|khol\s+do|khol\s+de|band\s+karo|band\s+kar\s+do|band\s+kar\s+de|band\s+kar|bandh|"
            r"laga\s+do|laga\s+de|lagao|rakh\s+do|rakho|kar\s+do|karo|saath\s+saath|agal\s+bagal|"
            r"pehla|dusra|doosra|teesra|aakhri|saare|sare|sabhi|baaki|baki|dono|baaye|baye|daaye|daye|"
            r"awaaz|awaz|gaana|agla|pichhla|pichla|wapas|badhao|kam\s+karo|lo|le\s+lo)\b",
            low,
            re.I,
        )
        or has_devanagari(raw)
    )
    if not has_hinglish_cue:
        return raw

    out = low
    for pat, repl in _WORD_SUBS:
        out = pat.sub(repl, out)
    out = re.sub(r"\s{2,}", " ", out).strip()

    # "<app> kholo / khol do" -> "open <app>"
    if m := re.match(r"^(.+?)\s+(?:ko\s+)?(?:kholo|khol\s+do|khol\s+de|open\s+karo|open\s+kar\s+do)$", out, re.I):
        return f"open {m.group(1).strip()}"
    # "<target> band karo / close karo" -> "close <target>"
    if m := re.match(r"^(.+?)\s+(?:ko\s+)?(?:band|bandh|close)(?:\s+karo|\s+kar\s+do|\s+kar\s+de|\s+kar\s+dena|\s+kar)?$", out, re.I):
        target = re.sub(r"\b(?:ye|yeh|is|ye\s+wala|yeh\s+wala)\s+(tab|window)\b", r"this \1", m.group(1).strip(), flags=re.I)
        target = re.sub(r"\b(chrome|edge|brave|firefox)\s+(?:ka|ki|ke|mein|me)\s+", r"\1 ", target, flags=re.I)
        return f"close {target}"
    # "<app> <side> (side) laga do" -> "snap <app> <side>"
    if m := re.match(
        r"^(.+?)\s+(left|right)(?:\s+side)?(?:\s+mein|\s+me|\s+par|\s+pe)?\s+(?:laga\s+do|laga\s+de|lagao|rakh\s+do|rakho|kar\s+do|karo)$",
        out,
        re.I,
    ):
        subj = re.sub(r"\s+ko$", "", m.group(1).strip(), flags=re.I)
        return f"snap {subj} {m.group(2).lower()}"
    # "<a and b> side by side laga do" -> "tile <a and b> side by side"
    if m := re.match(
        r"^(.+?)\s+side\s+by\s+side(?:\s+mein|\s+me)?\s*(?:laga\s+do|laga\s+de|lagao|rakh\s+do|rakho|kar\s+do|karo)?$",
        out,
        re.I,
    ):
        subj = re.sub(r"\s+ko$", "", m.group(1).strip(), flags=re.I)
        return f"{subj} side by side"

    return out
