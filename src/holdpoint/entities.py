"""Every vendor, model number and standard named in an output has to appear somewhere in the input
documents. Anything that doesn't is removed and put on hold."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from rapidfuzz import fuzz

from .models import Document
from .textnorm import clean, compact, key

STANDARD_RE = re.compile(
    r"\b(?:UL|IEEE|ANSI|NEMA|NFPA|IEC|ASTM|CSA|ISO|NETA|ASHRAE|IBC|NEC|ICC|EN|BS|IS)\s*(?:/\s*[A-Z]+\s*)?(?:[A-Z]{1,3}\s?)?\d[\w.\-/]*(?:\s*-\s*\d{2,4})?",
)
# letter+digit part numbers: HX-4000, CPS480SG, BME-LV5/A
MODEL_RE = re.compile(r"\b(?=[A-Za-z0-9\-/.]*\d)(?=[A-Za-z0-9\-/.]*[A-Z])[A-Z0-9][A-Za-z0-9]*(?:[-/.][A-Za-z0-9]+)+\b|\b[A-Z]{2,}\d{2,}[A-Z0-9]*\b")
ORG_RE = re.compile(
    r"\b((?:[A-Z][A-Za-z&'\-]+\s+){0,4}[A-Z][A-Za-z&'\-]+)\s+(Inc|LLC|Ltd|Limited|Corp|Corporation|Co|Company|GmbH|PLC|LLP|Pvt|Group|Electric|Electrical|Power|Systems|Industries|Switchgear|Supply|Works)\b\.?"
)
_UNITISH = re.compile(r"^\d+(?:\.\d+)?(?:[kKmM]?(?:V|A|VA|W|Hz|HZ|AIC|AF|AT)|kA|KA|MVA|kVA|KVA|mm|in|ft|lbs?|%)$")
_DATEISH = re.compile(r"^\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}$")
_OWN_IDS = re.compile(r"^(?:F|HP|S|R|B|PO|REQ|RUN)-?[0-9A-F]{1,6}$|^[A-Za-z_]+!R\d+$", re.I)


@dataclass
class GuardResult:
    text: str
    unknown: list[str] = field(default_factory=list)


class EntityGuard:
    def __init__(self, docs: dict[str, Document] | list[Document], extra_known: list[str] | None = None):
        ds = docs.values() if isinstance(docs, dict) else docs
        corpus = "\n".join(d.text for d in ds) + "\n" + "\n".join(extra_known or [])
        self.corpus_key = key(corpus)
        self.corpus_compact = compact(corpus)

    def known(self, entity: str) -> bool:
        c = compact(entity)
        if not c:
            return True
        if c in self.corpus_compact:
            return True
        k = key(entity)
        if len(k) >= 8 and fuzz.partial_ratio(k, self.corpus_key) >= 95:
            return True
        return False

    def entities(self, text: str) -> list[str]:
        text = clean(text)
        found: list[str] = []
        for m in STANDARD_RE.finditer(text):
            found.append(m.group(0).strip(" .,;"))
        for m in MODEL_RE.finditer(text):
            tok = m.group(0).strip(" .,;")
            if len(tok) < 4 or _UNITISH.match(tok) or _DATEISH.match(tok) or _OWN_IDS.match(tok):
                continue
            if any(tok in s for s in found):
                continue
            found.append(tok)
        for m in ORG_RE.finditer(text):
            found.append(m.group(0).strip(" .,;"))
        seen, out = set(), []
        for f in found:
            if f not in seen:
                seen.add(f)
                out.append(f)
        return out

    def guard(self, text: str) -> GuardResult:
        unknown = [e for e in self.entities(text) if not self.known(e)]
        out = text
        for e in unknown:
            out = out.replace(e, "[unverified entity]")
        return GuardResult(out, unknown)

    def vendor_in_doc(self, name: str, doc: Document) -> bool:
        k = key(name)
        if not k:
            return False
        dk = key(doc.text)
        if k in dk:
            return True
        return fuzz.partial_ratio(k, dk) >= 90 if len(k) >= 6 else False
