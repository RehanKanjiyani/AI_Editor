from __future__ import annotations
'''Tiny text matching helpers (no external NLP): tokenising with crude stemming and stop-word removal.'''
import re

_STOP = frozenset("a an the and or of in on at to for with from by is are was were be as it its this that these those into over under up down "
                  "shot clip video footage scene showing shows view".split())


def stem(w: str) -> str:
    for suf in ("ing", "ed", "es", "s"):
        if len(w) > len(suf) + 2 and w.endswith(suf):
            return w[: -len(suf)]
    return w


def tokens(text: str) -> list[str]:
    return [stem(w) for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in _STOP and len(w) > 1]


def coverage(query_terms: list[str], text: str) -> tuple[float, list[str]]:
    '''Share of distinct query terms found in `text`, and which ones.'''
    q = sorted(set(query_terms))
    if not q:
        return 0.0, []
    have = set(tokens(text))
    hit = [t for t in q if t in have]
    return len(hit) / len(q), hit
