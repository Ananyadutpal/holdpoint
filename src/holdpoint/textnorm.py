"""Text normalisation used by the verifier, entity guard and pattern scans."""
from __future__ import annotations

import re
import unicodedata

_QUOTES = str.maketrans(
    {
        "‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'",
        "“": '"', "”": '"', "„": '"', "″": '"',
        "–": "-", "—": "-", "−": "-", "‐": "-", "‑": "-",
        " ": " ", " ": " ", " ": " ",
    }
)


def clean(s: str) -> str:
    """Readable normalisation: ligatures, quotes, dashes, soft hyphens, line-break hyphenation."""
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", s).translate(_QUOTES)
    s = s.replace("­", "")
    s = re.sub(r"(?<=[a-z])-\s*\n\s*(?=[a-z])", "", s)  # commis-\nsioning -> commissioning
    return s


def key(s: str) -> str:
    """Aggressive matching key: lowercase alphanumerics, numbers kept intact."""
    s = clean(s).lower()
    s = re.sub(r"(?<=\d),(?=\d)", "", s)          # 1,234 -> 1234
    s = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", s)      # keep decimal points only
    s = re.sub(r"[^a-z0-9.%$]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def compact(s: str) -> str:
    """Key with spaces removed: 'UL 891' == 'UL891' == 'ul-891'."""
    return key(s).replace(" ", "")


_NUM = re.compile(r"\d+(?:\.\d+)?")


def numbers(s: str) -> list[str]:
    return _NUM.findall(key(s))


def words(s: str) -> int:
    return len(s.split())


def poss(name: str) -> str:
    """Possessive: "Corvane Power Systems'", "Halvex's"."""
    name = str(name)
    return name + ("'" if name.endswith(("s", "S")) else "'s")


def trim_words(s: str, n: int = 40) -> str:
    parts = s.split()
    return s if len(parts) <= n else " ".join(parts[:n])


_SENT = re.compile(r"(?<=[.;!?])\s+(?=[A-Z0-9(\"'*¹²³\[])|\n{2,}|\n(?=\s*(?:[-*•]|\(?\d{1,2}[.)]|\[\d+\]|Note|NOTE))")


def sentences(text: str) -> list[str]:
    """Rough sentence/line splitter that keeps footnotes and list items separate."""
    text = clean(text)
    out: list[str] = []
    for chunk in _SENT.split(text):
        chunk = re.sub(r"\s+", " ", chunk).strip()
        if len(chunk) >= 6:
            out.append(chunk)
    return out


_MONEY = re.compile(r"(?:(?:US)?\$|USD\s?|INR\s?|EUR\s?|€|£)?\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?\s?(k|K|m|M)?\b")


def money_values(s: str) -> list[float]:
    """Every number in a string that could be an amount. Used as the second, non-LLM extraction pass."""
    vals: list[float] = []
    for m in _MONEY.finditer(clean(s)):
        whole = re.sub(r"[,\s]", "", m.group(1))
        try:
            v = float(whole + ("." + m.group(2) if m.group(2) else ""))
        except ValueError:
            continue
        suf = (m.group(3) or "").lower()
        if suf == "k":
            v *= 1_000
        elif suf == "m":
            v *= 1_000_000
        vals.append(v)
    return vals


def amount_in_text(amount: float, text: str, tol: float = 0.5) -> bool:
    return any(abs(v - amount) <= tol for v in money_values(text))
