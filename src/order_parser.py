from __future__ import annotations

import re
from collections import Counter
from typing import Any


FIELDS = ("route", "cargo", "weight", "volume", "places", "dimensions", "details")
_NUMBER = r"\d+(?:[.,]\d+)?"
_CITY = r"[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё .'-]{1,35}?"
_LATIN_OR_CYRILLIC_DIGIT = r"[A-Za-zА-Яа-яЁё0-9]"


def _norm(value: str) -> str:
    return " ".join(value.casefold().replace("ё", "е").split())


def _alternation(aliases: list[str]) -> str:
    variants = [
        r"\s+".join(re.escape(word) for word in alias.strip().split())
        for alias in sorted(aliases, key=len, reverse=True)
    ]
    return "|".join(variants)


def _label_pattern(mapping: dict[str, Any]) -> tuple[re.Pattern[str], dict[str, str]]:
    label_to_field: dict[str, str] = {}
    aliases: list[str] = []
    for field in FIELDS:
        for alias in mapping["labels"][field]:
            label_to_field[_norm(alias)] = field
            aliases.append(alias)
    pattern = re.compile(
        r"(?<!\w)(?P<label>" + _alternation(aliases) + r")(?!\w)\s*[:=]\s*",
        re.IGNORECASE,
    )
    return pattern, label_to_field


def _unit_pattern(aliases: list[str]) -> re.Pattern[str]:
    return re.compile(
        rf"(?<!\w){_NUMBER}\s*(?:{_alternation(aliases)})(?!{_LATIN_OR_CYRILLIC_DIGIT})",
        re.IGNORECASE,
    )


def _dimensions_pattern(mapping: dict[str, Any]) -> re.Pattern[str]:
    separators = []
    for separator in sorted(mapping["separators"]["dimensions"], key=len, reverse=True):
        escaped = re.escape(separator)
        if _norm(separator) == "на":
            separators.append(r"\s+" + escaped + r"\s+")
        else:
            separators.append(r"\s*" + escaped + r"\s*")
    dimensions_separator = "(?:" + "|".join(separators) + ")"
    units = _alternation(mapping["units"]["dimensions"])
    return re.compile(
        rf"(?<!\w){_NUMBER}{dimensions_separator}{_NUMBER}"
        rf"{dimensions_separator}{_NUMBER}\s*(?:{units})?"
        rf"(?!{_LATIN_OR_CYRILLIC_DIGIT})",
        re.IGNORECASE,
    )


def _route_patterns(mapping: dict[str, Any]) -> tuple[re.Pattern[str], re.Pattern[str]]:
    route_separators = _alternation(mapping["separators"]["route"])
    from_words = _alternation(mapping["separators"]["from"])
    to_words = _alternation(mapping["separators"]["to"])
    route = re.compile(
        rf"(?<!\w)(?P<origin>{_CITY})\s*(?:{route_separators})\s*"
        rf"(?P<destination>{_CITY})(?=\s*(?:[,;\n]|$|\d))",
        re.IGNORECASE,
    )
    from_to = re.compile(
        rf"(?<!\w)(?:{from_words})\s+(?P<origin>{_CITY})\s+"
        rf"(?:{to_words})\s+(?P<destination>{_CITY})"
        rf"(?=\s*(?:[,;\n]|$|\d))",
        re.IGNORECASE,
    )
    return from_to, route


def _literal_pattern(aliases: list[str], *, flags: int = re.IGNORECASE) -> re.Pattern[str]:
    return re.compile(r"(?<!\w)(?:" + _alternation(aliases) + r")(?!\w)", flags)


def _append(target: dict[str, str], field: str, value: str) -> None:
    value = value.strip(" \t\r\n,;:-")
    if value:
        target[field] = "; ".join(part for part in (target[field], value) if part)


def parse_order_message(text: str, mapping: dict[str, Any]) -> dict[str, str]:
    """Map a single client message to request fields using config/order_mapping.json."""
    result = {field: "" for field in FIELDS}
    label_pattern, label_to_field = _label_pattern(mapping)
    labels = list(label_pattern.finditer(text))
    consumed: list[tuple[int, int]] = []

    for index, match in enumerate(labels):
        field = label_to_field[_norm(match.group("label"))]
        end = labels[index + 1].start() if index + 1 < len(labels) else len(text)
        _append(result, field, text[match.end():end])
        consumed.append((match.start(), end))

    remaining = list(text)
    for start, end in consumed:
        remaining[start:end] = " " * (end - start)
    marker_pattern = _literal_pattern(mapping["residual_field_markers"])
    unparsed = marker_pattern.sub(" ", "".join(remaining))

    if not result["route"]:
        from_to_pattern, route_pattern = _route_patterns(mapping)
        route_match = from_to_pattern.search(unparsed) or route_pattern.search(unparsed)
        if route_match:
            origin = route_match.group("origin").strip(" ,;:-")
            destination = route_match.group("destination").strip(" ,;:-")
            result["route"] = f"{origin} — {destination}"
            unparsed = (unparsed[:route_match.start()]
                        + " " * (route_match.end() - route_match.start())
                        + unparsed[route_match.end():])

    patterns = (
        ("dimensions", _dimensions_pattern(mapping)),
        ("weight", _unit_pattern(mapping["units"]["weight"])),
        ("volume", _unit_pattern(mapping["units"]["volume"])),
        ("places", _unit_pattern(mapping["units"]["places"])),
    )
    for field, pattern in patterns:
        matches = list(pattern.finditer(unparsed))
        if not result[field] and matches:
            value = matches[0].group()
            if field == "dimensions":
                value = re.sub(r"\s+на\s+", " × ", value, flags=re.IGNORECASE)
            _append(result, field, value)
        for match in reversed(matches):
            unparsed = (unparsed[:match.start()]
                        + " " * (match.end() - match.start())
                        + unparsed[match.end():])

    cargo_cue = _literal_pattern(mapping["cargo_cues"])
    cue = cargo_cue.search(unparsed)
    if cue and not result["cargo"]:
        cargo_start = cue.end()
        end = re.search(r"[,;\n]", unparsed[cargo_start:])
        cargo_end = cargo_start + end.start() if end else len(unparsed)
        _append(result, "cargo", unparsed[cargo_start:cargo_end])
        unparsed = unparsed[:cue.start()] + " " * (cargo_end - cue.start()) + unparsed[cargo_end:]

    detail_cues = _literal_pattern(mapping["details_cues"])
    residual_parts = [part.strip(" \t\r\n,;:-") for part in re.split(r"[,;\n]+", unparsed)]
    for part in filter(None, residual_parts):
        detail_cue = detail_cues.search(part)
        if detail_cue and detail_cue.start() > 0 and not result["cargo"]:
            _append(result, "cargo", part[:detail_cue.start()])
            _append(result, "details", part[detail_cue.start():])
        elif detail_cue or result["cargo"] or not re.search(r"[A-Za-zА-Яа-яЁё]", part):
            _append(result, "details", part)
        else:
            _append(result, "cargo", part)

    return result


def validate_order_correction(original: str, parsed: dict[str, str],
                              corrected: Any) -> dict[str, str] | None:
    """Reject malformed corrections and any content not supported by client text."""
    if not isinstance(corrected, dict) or set(corrected) != set(FIELDS):
        return None
    if any(not isinstance(corrected[field], str) for field in FIELDS):
        return None

    def words(value: str) -> list[str]:
        return re.findall(r"[a-zа-я0-9]+", value.casefold().replace("ё", "е"))

    source_words = Counter(words(original))
    parsed_words = Counter(
        word for value in parsed.values() for word in words(value)
    )
    corrected_words = Counter(
        word for value in corrected.values() for word in words(value)
    )
    if not corrected_words <= source_words or not parsed_words <= corrected_words:
        return None
    return corrected
