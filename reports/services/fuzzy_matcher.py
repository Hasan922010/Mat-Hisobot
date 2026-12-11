"""RapidFuzz yordamida o'xshash tovar nomlarini birlashtirish moduli."""

import re

from rapidfuzz import fuzz, process

_NUM_RE = re.compile(r"\d+")
_WORD_RE = re.compile(r"[a-zа-яёўқғҳ]+")
_SIDE_TOKENS = frozenset({
    "lh", "rh", "лҳ", "рҳ", "лх", "рх",
    "л", "п", "лев", "прав", "левая", "правая", "левый", "правый", "левое", "правое",
    "перед", "передняя", "передний", "зад", "задняя", "задний",
    "верх", "верхняя", "верхний", "низ", "нижняя", "нижний",
})


def _structural_signature(clean_low: str) -> tuple[tuple[str, ...], frozenset[str]]:
    """Raqamlar (o'lcham/artikul) yoki tomon (LH/RH, chap/o'ng) farq qilsa, tovarlarni birlashtirmaydi."""
    nums = tuple(_NUM_RE.findall(clean_low))
    sides = frozenset(w for w in _WORD_RE.findall(clean_low) if w in _SIDE_TOKENS)
    return nums, sides


def deduplicate_names(names: list[str], threshold: int = 92) -> tuple[dict[str, str], int]:
    """
    O'xshash tovar nomlarini (katta-kichik harf/probel farqisiz, bir xil raqam/tomon bilan, >= threshold%)
    bitta kanonik nomga birlashtiradi.
    Qaytaradi: ({asl_nom: kanonik_nom}, birlashtirilgan_nomlar_soni).
    """
    buckets: dict[tuple[tuple[str, ...], frozenset[str]], list[str]] = {}
    display_by_lower: dict[str, str] = {}
    mapping: dict[str, str] = {}
    merged_count = 0

    for raw in names:
        clean = " ".join(str(raw or "").split())
        if not clean:
            mapping[raw] = ""
            continue
        clean_low = clean.lower()
        if clean_low in display_by_lower:
            canonical = display_by_lower[clean_low]
            mapping[raw] = canonical
            if canonical != clean:
                merged_count += 1
            continue

        sig = _structural_signature(clean_low)
        canonicals_lower = buckets.setdefault(sig, [])
        if not canonicals_lower:
            canonicals_lower.append(clean_low)
            display_by_lower[clean_low] = clean
            mapping[raw] = clean
            continue

        match = process.extractOne(
            clean_low,
            canonicals_lower,
            scorer=fuzz.token_sort_ratio,
            score_cutoff=threshold,
        )
        if match:
            canonical = display_by_lower[match[0]]
            mapping[raw] = canonical
            if canonical != clean:
                merged_count += 1
        else:
            canonicals_lower.append(clean_low)
            display_by_lower[clean_low] = clean
            mapping[raw] = clean

    return mapping, merged_count
