"""Host-side multilingual recall for AUTO collection.

Bound to research run rs_01M13F6T1W3AD5JJ3YSGVY1V9Q. AUTO emits related URLs;
it does not rank answers. Language probes keep the original question text.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Mapping
from .contracts.policy import PolicyViolation, canonical_url


AUTO_COLLECTION_OVERLAY_LINES: tuple[str, ...] = (
    "AUTO is a coverage-first collector, not a ranker. Emit related URLs as sources (kind=lead).",
    "Do not spend this attempt adjudicating which answers are best; later modes judge.",
    "Search the question in each host language_probes[].language. Do not dictionary-translate keywords word-by-word.",
    "Yield is distinct URLs per probe, not nDCG and not distinct domains.",
    "A probe with zero hits is a coverage gap, not proof the language has no related documents. Do not drop it from coverage.",
    "On each source set query_language (BCP 47 of the probe), language_restrict if you used one, content_language if the page declares html lang. Do not store HTTP Content-Language as written language.",
)

_NAMED_LANGUAGES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("de", ("alemán", "aleman", "alemania", "german", "germany", "deutsch")),
    ("fr", ("francés", "frances", "french", "france", "français", "francais")),
    ("es", ("español", "espanol", "spanish", "spain", "castellano")),
    ("en", ("inglés", "ingles", "english")),
    ("pt", ("portugués", "portugues", "portuguese", "brasil", "brazil")),
    ("it", ("italiano", "italian", "italy", "italia")),
    ("ru", ("ruso", "russian", "russia", "rusia")),
    ("zh", ("chino", "chinese", "china", "mandarin")),
    ("ja", ("japonés", "japones", "japanese", "japan", "japón", "japon")),
    ("ar", ("árabe", "arabe", "arabic")),
)

_ES_FUNCTION_WORDS = frozenset(
    {"el", "la", "los", "las", "de", "que", "en", "un", "una", "qué", "sobre", "del"}
)
_EN_FUNCTION_WORDS = frozenset(
    {"the", "of", "and", "to", "in", "what", "does", "about", "for", "on"}
)


@dataclass(frozen=True, slots=True)
class LanguageProbe:
    language: str
    role: str
    query_text: str
    dictionary_translated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class FollowupAllocation:
    language: str
    yield_urls: int
    followup_slots: int
    zero_hits_means: str


def guess_query_language(text: str) -> str:
    """Cheap script/function-word guess. Not cld3; not a LID claim."""

    lowered = text.casefold()
    tokens = [token.strip("¿?¡!,.;:") for token in lowered.split() if token.strip("¿?¡!,.;:")]
    if any("\u4e00" <= char <= "\u9fff" for char in text):
        return "zh"
    if any("\u3040" <= char <= "\u30ff" for char in text):
        return "ja"
    if any("\u0400" <= char <= "\u04ff" for char in text):
        return "ru"
    if any("\u0600" <= char <= "\u06ff" for char in text):
        return "ar"
    es_hits = sum(1 for token in tokens if token in _ES_FUNCTION_WORDS)
    en_hits = sum(1 for token in tokens if token in _EN_FUNCTION_WORDS)
    if es_hits > en_hits:
        return "es"
    if en_hits > 0:
        return "en"
    return "und"


def _named_languages(text: str) -> tuple[str, ...]:
    lowered = text.casefold()
    found: list[str] = []
    for code, names in _NAMED_LANGUAGES:
        if any(name in lowered for name in names):
            found.append(code)
    return tuple(found)


def plan_language_probes(question: str) -> tuple[LanguageProbe, ...]:
    """Relevant languages: query language, English pivot, languages named in the question.

    The original question is reused for every probe. Dictionary keyword
    translation is not a probe strategy.
    """

    query_language = guess_query_language(question)
    probes: list[LanguageProbe] = [
        LanguageProbe(
            language=query_language if query_language != "und" else "en",
            role="query_language",
            query_text=question,
        )
    ]
    seen = {probes[0].language}
    if "en" not in seen:
        probes.append(
            LanguageProbe(language="en", role="pivot", query_text=question)
        )
        seen.add("en")
    for code in _named_languages(question):
        if code in seen:
            continue
        probes.append(
            LanguageProbe(language=code, role="named_in_question", query_text=question)
        )
        seen.add(code)
    return tuple(probes)


def count_distinct_urls(urls: list[str]) -> int:
    distinct: set[str] = set()
    for raw in urls:
        if not raw or not str(raw).strip():
            continue
        try:
            distinct.add(canonical_url(str(raw)))
        except PolicyViolation:
            continue
    return len(distinct)


def allocate_followup_budget(
    yields: Mapping[str, int],
    extra_slots: int,
) -> dict[str, FollowupAllocation]:
    """Give extra pulls to non-zero probes; never drop a zero-yield language.

    Zero hits means the probe failed or the collection was empty — the host
    cannot tell, so the language stays on the ledger.
    """

    if extra_slots < 0:
        raise ValueError("extra_slots must be >= 0")
    languages = tuple(yields)
    positive = [code for code in languages if int(yields[code]) > 0]
    all_zero = not positive
    remaining = extra_slots
    slots = {code: 0 for code in languages}
    targets = languages if all_zero else tuple(positive)
    if targets and remaining:
        weights = [max(int(yields[code]), 1) for code in targets]
        total = sum(weights)
        for code, weight in zip(targets, weights):
            share = (remaining * weight) // total
            slots[code] += share
        assigned = sum(slots[code] for code in targets)
        leftover = remaining - assigned
        order = sorted(targets, key=lambda code: int(yields[code]), reverse=True)
        index = 0
        while leftover > 0:
            slots[order[index % len(order)]] += 1
            leftover -= 1
            index += 1
    return {
        code: FollowupAllocation(
            language=code,
            yield_urls=int(yields[code]),
            followup_slots=slots[code],
            zero_hits_means="not_absence",
        )
        for code in languages
    }


def source_language_fields(
    *,
    query_language: str,
    language_restrict: str | None,
    content_language: str | None,
    http_content_language: str | None = None,
) -> dict[str, str | None]:
    """Written-language provenance. HTTP Content-Language is audience, not text."""

    del http_content_language
    return {
        "query_language": query_language,
        "language_restrict": language_restrict,
        "content_language": content_language,
    }


def auto_collection_payload(question: str) -> dict[str, Any]:
    return {
        "language_probes": [probe.to_dict() for probe in plan_language_probes(question)]
    }
