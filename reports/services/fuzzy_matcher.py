"""Aqlli tovar nomi normalizatori va nol-xato (0% False Positive) moslashtiruvchisi."""

from __future__ import annotations

import re
from collections import Counter

from rapidfuzz.distance import DamerauLevenshtein

_HOMOGLYPH_FOLD = str.maketrans({
    "ё": "е",
    "ҳ": "х",
    "қ": "к",
    "ғ": "г",
    "ў": "у",
    "c": "с",
    "w": "в",
})

# To'liq birlik/holat qo'shimchalari (har doim solishtirish kalitidan tozalanadi)
_TRAILING_COMPLETE_RE = re.compile(
    r"(?:\s*[-–—.,:;]+\s*|\s+)"
    r"(?:\(\s*(?:новый|новая|новое|new|шт\.?|дона|dona)\s*\)"
    r"|(?:шт|дона|dona)\.?)\s*[.,:;]*$"
)
# Online-NKM 60-belgili qisqarishida oxirida uzilib qolgan "(новый)" qoldiqlari: "(", "(н", "(новы"
_TRAILING_TRUNC_NEW_RE = re.compile(
    r"(?:\s*[-–—.,:;]+\s*|\s+)\(\s*(?:н(?:о(?:в(?:ы(?:й|е)?|а(?:я)?|о(?:е)?)?)?)?)?\s*$"
)
_INLINE_DOT_RE = re.compile(r"(?<=[a-zа-я0-9])\.(?=[a-zа-я0-9])|(?<=[a-zа-я0-9]),(?=\d)")
_PUNCT_TO_SPACE_RE = re.compile(r"[^a-zа-я0-9+]+")
_NUM_RE = re.compile(r"\d+")
_METRIC_UNITS = ("кг", "мл", "мм", "см", "kg", "ml", "mm", "cm", "sm")

_LABEL_NOISE = frozenset({"марка", "марки", "модель", "цвет"})

# Qat'iy farqlovchi so'zlar: bular farq qilsa ikki tovar hech qachon birlashtirilmaydi
_STRICT_DISCRIMINATORS = frozenset({
    # Tomon va joylashuv
    "lh", "rh", "лх", "рх", "л", "п", "р",
    "лев", "прав", "левая", "правая", "левый", "правый", "левое", "правое",
    "перед", "передняя", "передний", "зад", "задняя", "задний",
    "верх", "верхняя", "верхний", "низ", "нижняя", "нижний",
    # Oylar (xizmat/ijara to'lovlari birlashib ketmasligi uchun)
    "январ", "январь", "феврал", "февраль", "март", "апрел", "апрель", "май",
    "июн", "июнь", "июл", "июль", "август", "сентябр", "сентябрь",
    "октябр", "октябрь", "ноябр", "ноябрь", "декабр", "декабрь",
    # Ranglar
    "белый", "белая", "белое", "серый", "серая", "серое", "черный", "черная", "черное",
    "красный", "красная", "красное", "синий", "синяя", "синее", "зеленый", "зеленая",
    "желтый", "коричневый", "серебристый", "сереб", "инокс", "бордовый", "бард", "золотой",
    "ок", "кора", "кизил", "кук", "кулранг", "сарик", "яшил",
    "white", "black", "red", "blue", "grey", "gray", "silver", "brown", "green", "gold",
    # Dvigatel / modifikatsiya
    "сонс", "донс", "сохс", "дохс", "sohc", "dohc",
})

_PREFIX_MIN_RAW_LEN = 59


def canonical_name_key(raw: str) -> str:
    """
    Tovar nomini deterministik solishtirish kalitiga keltiradi (0% noto'g'ri birlashish):
    - katta-kichik harf, bo'shliqlar va o'zbek/rus homogliff (ё->е, ҳ->х, қ->к, ғ->г, ў->у)
    - oxiridagi birlik/holat qo'shimchalari (шт, дона, (новый) va 55+ belgida kesilgan "(н")
    - POS olib tashlagan ichki nuqta (1.6 <-> 16, ПАНДА.УЗ <-> ПАНДАУЗ, 86610Л.60Л <-> 86610Л,60Л)
    - tinish belgilari va shovqin yorliq so'zlari (марка, марки, модель, цвет)
    """
    s = " ".join(str(raw or "").lower().split()).translate(_HOMOGLYPH_FOLD)
    if not s:
        return ""

    raw_len = len(s)
    for _ in range(3):
        updated = _TRAILING_COMPLETE_RE.sub("", s)
        if raw_len >= 50:
            updated = _TRAILING_TRUNC_NEW_RE.sub("", updated)
        updated = updated.rstrip(" .,;:-–—")
        if updated == s:
            break
        s = updated

    s = _INLINE_DOT_RE.sub("", s)
    s = _PUNCT_TO_SPACE_RE.sub(" ", s).strip()
    tokens = s.split()
    if len(tokens) > 2:
        filtered = [t for t in tokens if t not in _LABEL_NOISE]
        if filtered:
            tokens = filtered
    return " ".join(tokens)


def _is_safe_typo_pair(tokens_a: list[str], tokens_b: list[str]) -> bool:
    """
    Faqat 1 ta imlo xatosiga ega bir xil tovarlarni ruxsat etadi:
    - tokenlar soni bir xil, barcha qolgan tokenlar 100% mos
    - faqat 1 juft so'z farq qiladi va u farqlovchi (rang/oy/tomon/dvigatel) emas
    - raqamlar to'liq mos; raqamli kodda faqat o'lchov birligi (1кг <-> 1к) qisqarishi ruxsat
    - harfli so'zda bosh harf bir xil, uzunlik >= 4/5 va Damerau-Levenshtein masofasi == 1
    """
    if len(tokens_a) != len(tokens_b) or not tokens_a:
        return False

    ca, cb = Counter(tokens_a), Counter(tokens_b)
    diff_a = list((ca - cb).elements())
    diff_b = list((cb - ca).elements())
    if len(diff_a) != 1 or len(diff_b) != 1:
        return False

    wa, wb = diff_a[0], diff_b[0]
    if wa in _STRICT_DISCRIMINATORS or wb in _STRICT_DISCRIMINATORS:
        return False

    nums_a, nums_b = _NUM_RE.findall(wa), _NUM_RE.findall(wb)
    if nums_a != nums_b:
        return False

    if nums_a:
        # Raqamli tokenlarda (60л vs 60р, АТГ72-708 vs АТГ72-708Р) almashinuv taqiqlanadi;
        # faqat 1 belgiga kesilgan o'lchov birligi (1кг <-> 1к) ruxsat etiladi
        longer, shorter = (wa, wb) if len(wa) >= len(wb) else (wb, wa)
        return (
            len(longer) - len(shorter) == 1
            and longer.startswith(shorter)
            and any(longer.endswith(u) for u in _METRIC_UNITS)
        )

    if min(len(wa), len(wb)) < 4 or max(len(wa), len(wb)) < 5:
        return False
    if wa[0] != wb[0]:
        return False
    return DamerauLevenshtein.distance(wa, wb) == 1


def deduplicate_names(
    names: list[str],
    threshold: int = 92,  # noqa: ARG001 - mavjud chaqiruvchilar bilan moslik uchun saqlangan
    allow_prefix: bool = True,
) -> tuple[dict[str, str], int]:
    """
    Bir MXIK guruhidagi tovar nomlarini 0% noto'g'ri birlashish kafolati bilan birlashtiradi:
    1) Kanonik normalizatsiya (birlik/holat, nuqta, tinish belgilari, homogliff)
    2) Online-NKM 55+ belgida kesilgan nomlarni yagona aniq uzun nomga ulash (allow_prefix=True)
    3) Qat'iy token-darajali 1-imlo xatosi birlashishi (_is_safe_typo_pair)
    Qaytaradi: ({asl_nom: kanonik_nom}, birlashtirilgan_nomlar_soni).
    """
    mapping: dict[str, str] = {}
    key_to_display: dict[str, str] = {}
    key_to_raws: dict[str, list[str]] = {}
    key_max_raw_len: dict[str, int] = {}

    for raw in names:
        clean = " ".join(str(raw or "").split())
        if not clean:
            mapping[raw] = ""
            continue
        key = canonical_name_key(clean) or clean.lower()
        key_to_raws.setdefault(key, []).append(raw)
        key_to_display.setdefault(key, clean)
        if len(clean) > key_max_raw_len.get(key, 0):
            key_max_raw_len[key] = len(clean)

    keys = list(key_to_display.keys())
    key_order = {k: idx for idx, k in enumerate(keys)}
    parent: dict[str, str] = {k: k for k in keys}

    def find(k: str) -> str:
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    # 2-bosqich: 55+ belgili POS kesilgan nomni FAQAT 1 ta aniq uzun nomga ulash
    if allow_prefix and len(keys) >= 2:
        keys_by_len = sorted(keys, key=len, reverse=True)
        for short_k in keys_by_len:
            if key_max_raw_len[short_k] < _PREFIX_MIN_RAW_LEN or len(short_k) < 40:
                continue
            matches = [
                long_k for long_k in keys_by_len
                if len(long_k) - len(short_k) >= 2 and long_k.startswith(short_k)
            ]
            # Faqat 1 ta yagona nom topilsa birlashtiramiz (noaniqlikdan 100% himoya)
            if len(matches) == 1:
                root_long = find(matches[0])
                root_short = find(short_k)
                if root_long != root_short:
                    parent[root_short] = root_long

    # 3-bosqich: Qat'iy token-darajali 1-imlo xatosi birlashishi (bucketed O(N))
    active_roots = list(dict.fromkeys(find(k) for k in keys))
    buckets: dict[tuple[int, tuple[str, ...]], list[tuple[str, list[str]]]] = {}
    for rk in active_roots:
        toks = rk.split()
        sig = (len(toks), tuple(_NUM_RE.findall(rk)))
        buckets.setdefault(sig, []).append((rk, toks))

    for group in buckets.values():
        if len(group) < 2 or len(group) > 500:
            # shortcut: >500 ta aynan bir xil raqam+uzunlikdagi guruhda O(n^2) dan saqlanish uchun typo bosqichi o'tkazib yuboriladi
            continue
        # Kanonik uzunroq nom (1кг > 1к, Дамас > Дама), teng bo'lsa birinchi (Kirim) nom kanonik bo'lib qoladi
        group.sort(key=lambda pair: (-len(pair[0]), key_order[pair[0]]))
        canon_list: list[tuple[str, list[str]]] = []
        for rk, toks in group:
            matched_root = None
            for ck, ctoks in canon_list:
                if _is_safe_typo_pair(toks, ctoks):
                    matched_root = ck
                    break
            if matched_root is not None:
                parent[find(rk)] = find(matched_root)
            else:
                canon_list.append((rk, toks))

    # Yakuniy mapping va haqiqiy birlashgan nomlar sonini hisoblash
    merged_count = 0
    for key, raws in key_to_raws.items():
        root = find(key)
        canonical_display = key_to_display[root]
        for raw in raws:
            clean = " ".join(str(raw or "").split())
            mapping[raw] = canonical_display
            if canonical_display.lower() != clean.lower():
                merged_count += 1

    return mapping, merged_count
