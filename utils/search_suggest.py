"""Search suggestion matching/scoring — pure logic, no Qt or widget imports.

Case-insensitive three-tier score for the main-window search box suggest popup
(C3 `11-24-uiux-search-bar`): prefix > contiguous substring > ordered
subsequence, per the frozen decision Q2. No third-party dependency.
"""

from dataclasses import dataclass

from utils.zh_conv import normalize_zh

_TIER_PREFIX = 3
_TIER_SUBSTRING = 2
_TIER_SUBSEQUENCE = 1


@dataclass(frozen=True, slots=True)
class SearchTokenContext:
    prefix: str
    negated: bool
    token: str
    raw_query: str


def parse_suggest_query(raw_text: str) -> SearchTokenContext:
    text = str(raw_text or "")
    if not text or text[-1].isspace():
        return SearchTokenContext(prefix=text, negated=False, token="", raw_query=text)
    split_at = max(text.rfind(" "), text.rfind("\t"))
    if split_at >= 0:
        prefix = text[: split_at + 1]
        tail = text[split_at + 1 :]
    else:
        prefix = ""
        tail = text
    if tail.startswith("-"):
        return SearchTokenContext(prefix=prefix, negated=True, token=tail[1:], raw_query=text)
    return SearchTokenContext(prefix=prefix, negated=False, token=tail, raw_query=text)


def apply_suggest_completion(raw_text: str, candidate: str, *, force_token: bool = False) -> str:
    ctx = parse_suggest_query(raw_text)
    cand = str(candidate or "").strip()
    if ctx.negated:
        clean = cand.lstrip("-")
        return f"{ctx.prefix}-{clean}" if clean else ctx.raw_query
    if ctx.prefix and (force_token or match_score(ctx.raw_query.strip(), cand) is None):
        return f"{ctx.prefix}{cand}"
    return cand


def match_score(query: str, text: str) -> int | None:
    """Return the match tier of ``query`` against ``text``, or None if no match.

    3 = prefix, 2 = contiguous substring, 1 = ordered (not necessarily
    contiguous) subsequence. Case-insensitive + Traditional<->Simplified Chinese.
    """
    q = " ".join(normalize_zh(query).split())
    t = " ".join(normalize_zh(text).split())
    if not q or not t:
        return None
    if t.startswith(q):
        return _TIER_PREFIX
    if q in t:
        return _TIER_SUBSTRING
    it = iter(t)
    if all(ch in it for ch in q):
        return _TIER_SUBSEQUENCE
    return None


def rank_matches(query: str, candidates: list[str]) -> list[str]:
    """Return candidates matching ``query``, best tier first.

    The sort is stable: within one tier the candidate order (history MRU,
    preset order) is preserved. Non-matching candidates are dropped.
    """
    scored = [(match_score(query, text), text) for text in candidates]
    scored = [pair for pair in scored if pair[0] is not None]
    scored.sort(key=lambda pair: -pair[0])
    return [text for _, text in scored]
