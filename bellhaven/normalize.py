"""Normalization so that '199 Barks Road West' == '199 Barks Rd W' and
'Bellhaven Health Care Center of Ashland' ~= 'Bellhaven Healthcare Centre of Ashland'."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

STREET_ABBR = {
    "STREET": "ST", "AVENUE": "AVE", "AV": "AVE", "ROAD": "RD", "DRIVE": "DR", "LANE": "LN",
    "BOULEVARD": "BLVD", "COURT": "CT", "PLACE": "PL", "PARKWAY": "PKWY", "HIGHWAY": "HWY",
    "PIKE": "PIKE", "PK": "PIKE", "TERRACE": "TER", "CIRCLE": "CIR", "SQUARE": "SQ",
    "NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W",
    "NORTHWEST": "NW", "NORTHEAST": "NE", "SOUTHWEST": "SW", "SOUTHEAST": "SE",
}

NAME_SYNONYMS = {  # token -> replacement token(s)
    "centre": "center", "ctr": "center", "healthcare": "health care", "rehabilitation": "rehab",
}
NAME_STOPWORDS = {"the", "of", "at", "and", "a"}


def street_key(street: str | None) -> str:
    tokens = re.sub(r"[^A-Z0-9 ]", " ", (street or "").upper()).split()
    return " ".join(STREET_ABBR.get(t, t) for t in tokens)


def zip5(z: str | None) -> str:
    m = re.match(r"\d{5}", (z or "").strip())
    return m.group(0) if m else ""


def is_po_box(street: str | None) -> bool:
    return bool(re.match(r"^\s*P\.?\s*O\.?\s*BOX\b", (street or ""), re.I))


def name_tokens(name: str | None) -> frozenset[str]:
    words = re.sub(r"[^a-z0-9 ]", " ", (name or "").lower()).split()
    words = " ".join(NAME_SYNONYMS.get(w, w) for w in words).split()
    return frozenset(w for w in words if w not in NAME_STOPWORDS)


def names_equivalent(a: str | None, b: str | None) -> bool:
    """True when two names differ only cosmetically (case, punctuation, Centre/Center, of/at ...)."""
    return name_tokens(a) == name_tokens(b)


def name_similarity(a: str | None, b: str | None) -> float:
    return SequenceMatcher(None, " ".join(sorted(name_tokens(a))), " ".join(sorted(name_tokens(b)))).ratio()
