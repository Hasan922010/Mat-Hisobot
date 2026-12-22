"""Pandas/NumPy vektorlashgan Svod va hisob-kitob dvigateli (1M+ qator himoyasi)."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Callable

import openpyxl
import pandas as pd

from .fuzzy_matcher import canonical_name_key, deduplicate_names
from .marking_engine import audit_marking_record, parse_marking_codes

CHUNK_SIZE = 50_000
MAX_LEDGER_ROWS = 50_000
MAX_ISSUE_SAMPLES = 100
RECONCILIATION_TOLERANCE = Decimal("0.01")
_Q2 = Decimal("0.01")
_Q3 = Decimal("0.001")
_ZERO = Decimal("0")
_ZERO2 = Decimal("0.00")
_ZERO3 = Decimal("0.000")

HEADER_ALIASES: dict[str, list[str]] = {
    "tovar_id": [
        "mxik",
        "мхик",
        "ikpu",
        "икпу",
        "идентификационный_код_и_название_по_единому_электронному_национальному_каталогу_товаров_услуг",
        "идентификационный_код",
        "идентификацион_код",
        "индефикац_код",
        "маҳсулот_коди",
        "махсулот_коди",
        "tovar_id",
        "kod",
        "код",
        "barkod",
        "sku",
        "артикул",
        "id",
    ],
    "tovar_nomi": [
        "примечание_к_товару_работе_услуге",
        "примечание_к_товару",
        "наименование_товара",
        "маҳсулот_номи",
        "махсулот_номи",
        "tovar_nomi",
        "tovar",
        "nomi",
        "mahsulot",
        "наименование",
        "товар",
        "номенклатура",
    ],
    "birligi": ["birligi", "olchov_birligi", "olchov", "единица_измерения", "ед_изм", "единица", "ед"],
    "bosh_qoldiq_soni": ["boshlangich_qoldiq", "bosh_qoldiq", "bosh_qoldiq_soni", "нач_остаток", "начальный_остаток"],
    "kirim_soni": ["kirim", "kirim_miqdori", "kirim_soni", "prikhod", "приход", "поступление"],
    "chiqim_soni": ["chiqim", "chiqim_miqdori", "chiqim_soni", "rasxod", "sotuv", "расход", "продажа", "реализация"],
    "quantity": ["miqdor", "soni", "миқдори", "микдори", "сони", "kolichestvo", "количество", "кол_во", "qty"],
    "summa": [
        "стоимость_поставки_с_учётом_ндс",
        "стоимость_поставки_с_учетом_ндс",
        "стоимость_поставки",
        "сумма_без_ндс",
        "summa",
        "jami_summa",
        "kirim_summa",
        "chiqim_summa",
        "сумма",
        "стоимость",
        "всего",
        "нархи",
    ],
    "ortacha_narx": ["narx", "tannarx", "ortacha_narx", "цена", "себестоимость", "нарх"],
    "vat_amount": ["сумма_ндс", "ндс_сумма", "ққс_суммаси", "ккс_суммаси", "qqs_summasi", "ндс", "ққс", "vat"],
    "doc_date": ["дата_документа", "дата_счет_фактуры", "дата_эсф", "hujjat_sanasi", "sana", "сана", "дата", "date"],
    "bosh_markirovka": ["bosh_markirovka", "boshlangich_markirovka", "нач_киз", "нач_маркировка"],
    "kirim_markirovka": ["kirim_markirovka", "prikhod_markirovka", "приход_киз", "приход_маркировка"],
    "chiqim_markirovka": ["chiqim_markirovka", "sotuv_markirovka", "расход_киз", "расход_маркировка"],
    "markirovka": ["маркировка", "markirovka", "киз", "datamatrix", "sgtin"],
}

_HEADER_EXCLUSIONS: dict[str, tuple[str, ...]] = {
    "tovar_id": ("филиал", "ўлчов", "улчов", "единица"),
    "tovar_nomi": ("продавец", "покупатель", "контрагент", "филиал"),
    "summa": ("акциз", "ндс_сумма", "сумма_ндс", "чегирма", "дисконт", "ққс", "ккс", "нақд", "накд", "карта"),
    "vat_amount": ("ставка", "процент", "с_учётом", "с_учетом", "без_ндс"),
}

_UNIT_ALIASES: dict[str, str] = {
    "": "dona",
    "dona": "dona",
    "дона": "dona",
    "шт": "dona",
    "шт.": "dona",
    "штука": "dona",
    "pcs": "dona",
    "ед": "dona",
    "ед.": "dona",
    "kg": "kg",
    "кг": "kg",
    "кг.": "kg",
    "l": "l",
    "л": "l",
    "л.": "l",
    "литр": "l",
    "m": "m",
    "м": "m",
    "м.": "m",
    "метр": "m",
    "компл": "kompl",
    "компл.": "kompl",
    "комплект": "kompl",
    "к-т": "kompl",
    "kompl": "kompl",
}


def normalize_unit_key(birligi: str) -> str:
    low = " ".join(str(birligi or "").strip().lower().split())
    return _UNIT_ALIASES.get(low, low or "dona")


def make_internal_sku(mxik: str, canonical_name: str, unit_key: str) -> str:
    """MXIK + normalizatsiya qilingan nom + o'lchov birligi asosida barqaror noyob Ichki_SKU yaratadi."""
    raw_key = f"{mxik.strip()}|{canonical_name.strip().lower()}|{normalize_unit_key(unit_key)}"
    digest = hashlib.sha1(raw_key.encode("utf-8")).hexdigest()[:12].upper()
    return f"SKU-{digest}"


def _parse_doc_date(val) -> dt.date | None:
    if val is None or val == "":
        return None
    if isinstance(val, dt.datetime):
        return val.date()
    if isinstance(val, dt.date):
        return val
    text = str(val).strip()
    if not text or text.lower() in ("nan", "none", "nat"):
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%Y.%m.%d", "%d-%m-%Y"):
        try:
            return dt.datetime.strptime(text[:10], fmt).date()
        except ValueError:
            continue
    return None


def _parse_decimal_checked(value, places: int = 2) -> tuple[Decimal, bool]:
    """Decimal qiymatga o'giradi va format xatosi bo'lgan-bo'lmaganini qaytaradi (value, had_error)."""
    quant = _Q2 if places == 2 else _Q3
    if value is None:
        return _ZERO.quantize(quant), False
    if isinstance(value, Decimal):
        return value.quantize(quant, rounding=ROUND_HALF_UP), False
    if isinstance(value, (int, float)):
        if pd.isna(value):
            return _ZERO.quantize(quant), False
        return Decimal(str(value)).quantize(quant, rounding=ROUND_HALF_UP), False

    raw_text = str(value).strip()
    if not raw_text or raw_text.lower() in ("nan", "none", "-"):
        return _ZERO.quantize(quant), False
    text = raw_text.replace("\xa0", "").replace(" ", "").replace(",", ".")
    cleaned = _NON_NUM_RE.sub("", text)
    if not cleaned or cleaned in ("-", "."):
        return _ZERO.quantize(quant), True
    if cleaned.count(".") > 1:
        parts = cleaned.split(".")
        cleaned = "".join(parts[:-1]) + "." + parts[-1]
    try:
        return Decimal(cleaned).quantize(quant, rounding=ROUND_HALF_UP), False
    except InvalidOperation:
        return _ZERO.quantize(quant), True


def calculate_aveco_line(
    bosh_q: Decimal,
    bosh_s: Decimal,
    kirim_q: Decimal,
    kirim_s: Decimal,
    chiqim_q: Decimal,
    chiqim_s_raw: Decimal,
) -> dict[str, Decimal]:
    """
    Yagona AVECO (o'rtacha tortilgan tannarx) hisob-kitob funksiyasi (100% Decimal, BHMS 4 / IAS 2).
    Hujjatdagi haqiqiy bosh_qoldiq_summa va kirim_summa saqlanadi; balans tenglamasi 0.00 aniqlikda saqlanadi:
      bosh_qoldiq_summa + kirim_summa - chiqim_summa == farq_qoldiq_summa - farq_ortiqcha_summa
    """
    b_q = bosh_q.quantize(_Q3, rounding=ROUND_HALF_UP)
    k_q = kirim_q.quantize(_Q3, rounding=ROUND_HALF_UP)
    c_q = chiqim_q.quantize(_Q3, rounding=ROUND_HALF_UP)
    b_s = bosh_s.quantize(_Q2, rounding=ROUND_HALF_UP)
    k_s = kirim_s.quantize(_Q2, rounding=ROUND_HALF_UP)
    c_s_raw = chiqim_s_raw.quantize(_Q2, rounding=ROUND_HALF_UP)

    mavjud_q = (b_q + k_q).quantize(_Q3, rounding=ROUND_HALF_UP)
    mavjud_s = (b_s + k_s).quantize(_Q2, rounding=ROUND_HALF_UP)

    if mavjud_q > 0 and mavjud_s > 0:
        avg_price = (mavjud_s / mavjud_q).quantize(_Q2, rounding=ROUND_HALF_UP)
    elif c_q > 0 and c_s_raw > 0:
        avg_price = (c_s_raw / c_q).quantize(_Q2, rounding=ROUND_HALF_UP)
    else:
        avg_price = _ZERO2

    qoldiq_q = max(mavjud_q - c_q, _ZERO3).quantize(_Q3, rounding=ROUND_HALF_UP)
    ortiqcha_q = max(c_q - mavjud_q, _ZERO3).quantize(_Q3, rounding=ROUND_HALF_UP)

    if ortiqcha_q == 0:
        if c_q == mavjud_q:
            c_s = mavjud_s
            qoldiq_s = _ZERO2
        elif c_q == 0:
            c_s = _ZERO2
            qoldiq_s = mavjud_s
        else:
            c_s = (c_q * avg_price).quantize(_Q2, rounding=ROUND_HALF_UP)
            qoldiq_s = (mavjud_s - c_s).quantize(_Q2, rounding=ROUND_HALF_UP)
        ortiqcha_s = _ZERO2
    else:
        qoldiq_s = _ZERO2
        if mavjud_q == 0 and c_s_raw > 0 and (c_q * avg_price).quantize(_Q2, rounding=ROUND_HALF_UP) == c_s_raw:
            ortiqcha_s = c_s_raw
        else:
            ortiqcha_s = (ortiqcha_q * avg_price).quantize(_Q2, rounding=ROUND_HALF_UP)
        c_s = (mavjud_s + ortiqcha_s).quantize(_Q2, rounding=ROUND_HALF_UP)

    return {
        "ortacha_narx": avg_price,
        "bosh_qoldiq_soni": b_q,
        "bosh_qoldiq_summa": b_s,
        "kirim_soni": k_q,
        "kirim_summa": k_s,
        "chiqim_soni": c_q,
        "chiqim_summa": c_s,
        "mavjud_soni": mavjud_q,
        "farq_qoldiq_soni": qoldiq_q,
        "farq_qoldiq_summa": qoldiq_s,
        "farq_ortiqcha_soni": ortiqcha_q,
        "farq_ortiqcha_summa": ortiqcha_s,
    }

_NON_NUM_RE = re.compile(r"[^\d.\-]")
_MXIK_FLOAT_RE = re.compile(r"^(\d+)\.0+$")
_MXIK_START17_RE = re.compile(r"^[$#№]?(\d{17})(?!\d)")
_MXIK_BOUNDARY_RE = re.compile(r"(?:^|[^A-Za-z\u0400-\u04FF\d])(\d{6,})(?![A-Za-z\u0400-\u04FF\d])")
_MXIK_LEAD_TEXT_RE = re.compile(r"^[$#№]?(\d+)(?:\s+[-–—:/|]\s+\S|\s*[-–—:/|,(\s]+\s*[^\d\s])")


def extract_mxik_code(raw) -> str:
    """MXIK ustunida kod va tovar nomi aralash kelganda faqat MXIK raqamlarini ajratib oladi."""
    if raw is None:
        return ""
    text = str(raw).strip()
    if not text or text.lower() in ("nan", "none"):
        return ""
    m_float = _MXIK_FLOAT_RE.match(text)
    if m_float:
        return m_float.group(1)
    if text.isdigit():
        return text
    m_start17 = _MXIK_START17_RE.match(text)
    if m_start17:
        return m_start17.group(1)
    nums = _MXIK_BOUNDARY_RE.findall(text)
    if nums:
        for n in nums:
            if len(n) == 17:
                return n
        return max(nums, key=len)
    m_lead = _MXIK_LEAD_TEXT_RE.match(text)
    if m_lead:
        return m_lead.group(1)
    return text


def clean_decimal(value, places: int = 2) -> Decimal:
    """
    Decimal Guard: nuqtani (.) hech qachon o'chirmaydi!
    Vergulni (,) nuqtaga almashtiradi va berilgan aniqlikda Decimal qaytaradi.
    """
    quant = Decimal(10) ** -places
    if value is None:
        return Decimal("0").quantize(quant)
    if isinstance(value, Decimal):
        return value.quantize(quant, rounding=ROUND_HALF_UP)
    if isinstance(value, (int, float)):
        if pd.isna(value):
            return Decimal("0").quantize(quant)
        return Decimal(str(value)).quantize(quant, rounding=ROUND_HALF_UP)

    text = str(value).strip().replace("\xa0", "").replace(" ", "").replace(",", ".")
    text = _NON_NUM_RE.sub("", text)
    if not text or text in ("-", "."):
        return Decimal("0").quantize(quant)
    # Agar bir nechta nuqta bo'lsa, faqat oxirgisini kasr ajratuvchi sifatida qoldiramiz
    if text.count(".") > 1:
        parts = text.split(".")
        text = "".join(parts[:-1]) + "." + parts[-1]
    try:
        return Decimal(text).quantize(quant, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return Decimal("0").quantize(quant)


def _normalize_header(col: object) -> str:
    text = str(col or "").strip().lower()
    text = re.sub(r"[\s\-\/]+", "_", text)
    text = re.sub(r"['‘’`\"()]+", "", text)
    return text.strip("_")


_VAT_FREE_SUMMA_ALIASES = [
    "стоимость_поставки",
    "сумма_без_ндс",
    "стоимость_без_ндс",
    "без_ндс",
    "summa",
    "jami_summa",
    "kirim_summa",
    "chiqim_summa",
    "сумма",
    "стоимость",
    "всего",
    "нархи",
    "стоимость_поставки_с_учётом_ндс",
    "стоимость_поставки_с_учетом_ндс",
]


def map_headers(columns: list[object], vat_payer: bool = False) -> dict[str, str]:
    """Fayl ustunlarini kanonik maydon nomlariga moslashtiradi (vat_payer=True bo'lsa QQSsiz summa ustuvor)."""
    normalized = {_normalize_header(c): str(c) for c in columns if c is not None and str(c).strip()}
    mapping: dict[str, str] = {}
    used_cols: set[str] = set()

    # 1-bosqich: Barcha maydonlar uchun to'g'ridan-to'g'ri aniq moslik
    for canonical, aliases in HEADER_ALIASES.items():
        eff_aliases = _VAT_FREE_SUMMA_ALIASES if (vat_payer and canonical == "summa") else aliases
        for alias in eff_aliases:
            norm_alias = _normalize_header(alias)
            if norm_alias in normalized and normalized[norm_alias] not in used_cols:
                mapping[canonical] = normalized[norm_alias]
                used_cols.add(normalized[norm_alias])
                break

    # 2-bosqich: Qolgan maydonlar uchun qisman moslik (qisqa <=3 harfli aliaslar faqat alohida so'z sifatida)
    for canonical, aliases in HEADER_ALIASES.items():
        if canonical in mapping:
            continue
        eff_aliases = _VAT_FREE_SUMMA_ALIASES if (vat_payer and canonical == "summa") else aliases
        excluded_words = _HEADER_EXCLUSIONS.get(canonical, ())
        for norm_col, orig_col in normalized.items():
            if orig_col in used_cols:
                continue
            if excluded_words and any(ex in norm_col for ex in excluded_words):
                continue
            tokens = set(norm_col.split("_"))
            matched = False
            for a in eff_aliases:
                na = _normalize_header(a)
                if len(na) >= 4:
                    if na in norm_col:
                        matched = True
                        break
                elif na in tokens:
                    matched = True
                    break
            if matched:
                mapping[canonical] = orig_col
                used_cols.add(orig_col)
                break

    return mapping


def _deduplicate_headers(raw_row) -> list[str]:
    """Takroriy, bo'sh yoki ko'p qatorli (\\n) ustun nomlarini bir qatorli unikal ko'rinishga keltiradi."""
    seen: dict[str, int] = {}
    result: list[str] = []
    for idx, c in enumerate(raw_row):
        clean = " ".join(str(c).split()) if c is not None else ""
        base = clean if clean else f"col_{idx}"
        count = seen.get(base, 0) + 1
        seen[base] = count
        result.append(base if count == 1 else f"{base} ({count})")
    return result


def _get_series(df: pd.DataFrame, col_name: str, index=None) -> pd.Series:
    """Har doim Series qaytaradi (takroriy ustun bo'lsa ham DataFrame qaytarmaydi)."""
    obj = df.loc[index, col_name] if index is not None else df[col_name]
    if isinstance(obj, pd.DataFrame):
        return obj.iloc[:, 0]
    return obj


def _clean_numeric_series(series: pd.Series) -> pd.Series:
    """Vektorlashgan Decimal-xavfsiz raqamli tozalash (nuqta saqlanadi, vergul -> nuqta)."""
    if isinstance(series, pd.DataFrame):
        series = series.iloc[:, 0]
    s = series.fillna("0").astype(str).str.strip()
    s = s.str.replace("\xa0", "", regex=False).str.replace(" ", "", regex=False)
    s = s.str.replace(",", ".", regex=False)
    s = s.str.replace(r"[^\d.\-]", "", regex=True)
    # Bir nechta nuqta bo'lsa (masalan "1.200.50"), faqat oxirgi kasr nuqtasini qoldiramiz
    s = s.str.replace(r"\.(?=.*\.)", "", regex=True)
    return pd.to_numeric(s, errors="coerce").fillna(0.0)


_SHEET_ROLE_KEYWORDS = {
    "bosh": ("bosh", "бош", "qoldiq", "қолдиқ", "остаток", "нач", "opening"),
    "kirim": ("kirim", "кирим", "приход", "поступление", "inflow"),
    "chiqim": ("chiqim", "чиким", "чиқим", "расход", "продажа", "реализация", "sotuv", "outflow"),
}


def _select_sheet_name(sheet_names: list[str], role: str | None = None, sheet_name: str | None = None) -> str | None:
    if sheet_name and sheet_name in sheet_names:
        return sheet_name
    if role in _SHEET_ROLE_KEYWORDS:
        keywords = _SHEET_ROLE_KEYWORDS[role]
        for name in sheet_names:
            low = name.strip().lower()
            if any(kw in low for kw in keywords):
                return name
    return sheet_names[0] if sheet_names else None


def _select_worksheet(wb, role: str | None = None, sheet_name: str | None = None):
    """Ko'p varaqli Excel faylidan rolga (kirim/chiqim) yoki tanlangan nomga mos varaqni tanlaydi."""
    if sheet_name and sheet_name in wb.sheetnames:
        return wb[sheet_name]
    if role in _SHEET_ROLE_KEYWORDS:
        chosen = _select_sheet_name(list(wb.sheetnames), role=role)
        if chosen and chosen in wb.sheetnames:
            return wb[chosen]
    return wb.active


def _iter_file_chunks(
    file_path: Path,
    chunk_size: int = CHUNK_SIZE,
    role: str | None = None,
    sheet_name: str | None = None,
):
    """Katta Excel/CSV fayllarni xotirani to'ldirmasdan bo'laklab (streaming) o'qiydi."""
    suffix = file_path.suffix.lower()
    if suffix == ".csv":
        for chunk in pd.read_csv(file_path, chunksize=chunk_size, dtype=str, keep_default_na=False):
            chunk.columns = _deduplicate_headers(chunk.columns)
            yield chunk
        return

    if suffix == ".xls":
        with pd.ExcelFile(file_path, engine="xlrd") as xls:
            chosen = _select_sheet_name(list(xls.sheet_names), role=role, sheet_name=sheet_name) or 0
            df = xls.parse(sheet_name=chosen, dtype=str, keep_default_na=False)
        df.columns = _deduplicate_headers(df.columns)
        for start in range(0, max(len(df), 1), chunk_size):
            yield df.iloc[start : start + chunk_size]
        return

    # .xlsx streaming via openpyxl read_only=True
    wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    try:
        ws = _select_worksheet(wb, role=role, sheet_name=sheet_name)
        rows_iter = ws.iter_rows(values_only=True)
        headers = None
        for row in rows_iter:
            if row and any(cell is not None and str(cell).strip() for cell in row):
                headers = _deduplicate_headers(row)
                break
        if not headers:
            return

        n_cols = len(headers)
        batch: list[tuple] = []
        for row in rows_iter:
            if not row or not any(cell is not None and str(cell).strip() for cell in row):
                continue
            batch.append(row[:n_cols] if len(row) >= n_cols else row + (None,) * (n_cols - len(row)))
            if len(batch) >= chunk_size:
                yield pd.DataFrame(batch, columns=headers)
                batch.clear()
        if batch:
            yield pd.DataFrame(batch, columns=headers)
    finally:
        wb.close()


def read_file_headers(file_obj_or_path, role: str | None = None, sheet_name: str | None = None) -> list[str]:
    """Fayldan faqat birinchi bo'sh bo'lmagan sarlavha qatorini o'qiydi (zero-OOM)."""
    return read_file_preview(file_obj_or_path, max_rows=0, role=role, sheet_name=sheet_name)["headers"]


def read_file_preview(
    file_obj_or_path,
    max_rows: int = 10,
    role: str | None = None,
    sheet_name: str | None = None,
) -> dict:
    """Fayldan sarlavha, varaqlar ro'yxati va dastlabki max_rows qatorni tezkor (zero-OOM) o'qiydi."""
    name = getattr(file_obj_or_path, "name", str(file_obj_or_path))
    suffix = Path(name).suffix.lower()
    is_file_like = not isinstance(file_obj_or_path, (str, Path))
    pos = file_obj_or_path.tell() if is_file_like else 0

    try:
        if suffix == ".csv":
            df = pd.read_csv(file_obj_or_path, nrows=max_rows, dtype=str, keep_default_na=False)
            headers = _deduplicate_headers(df.columns)
            return {
                "headers": headers,
                "rows": df.values.tolist() if max_rows > 0 else [],
                "sheets": [],
                "selected_sheet": "",
            }
        if suffix == ".xls":
            with pd.ExcelFile(file_obj_or_path, engine="xlrd") as xls:
                sheets = list(xls.sheet_names)
                chosen = _select_sheet_name(sheets, role=role, sheet_name=sheet_name) or (sheets[0] if sheets else 0)
                df = xls.parse(sheet_name=chosen, nrows=max_rows, dtype=str, keep_default_na=False)
            headers = _deduplicate_headers(df.columns)
            return {
                "headers": headers,
                "rows": df.values.tolist() if max_rows > 0 else [],
                "sheets": sheets,
                "selected_sheet": chosen if isinstance(chosen, str) else "",
            }
        wb = openpyxl.load_workbook(file_obj_or_path, read_only=True, data_only=True)
        try:
            ws = _select_worksheet(wb, role=role, sheet_name=sheet_name)
            headers: list[str] = []
            rows: list[list[str]] = []
            for row in ws.iter_rows(values_only=True):
                if not row or not any(cell is not None and str(cell).strip() for cell in row):
                    continue
                if not headers:
                    headers = _deduplicate_headers(row)
                    if max_rows <= 0:
                        break
                    continue
                padded = row[: len(headers)] if len(row) >= len(headers) else row + (None,) * (len(headers) - len(row))
                rows.append(["" if c is None else str(c).strip() for c in padded])
                if len(rows) >= max_rows:
                    break
            return {
                "headers": headers,
                "rows": rows,
                "sheets": list(wb.sheetnames),
                "selected_sheet": ws.title,
            }
        finally:
            wb.close()
    finally:
        if is_file_like:
            file_obj_or_path.seek(pos)


def check_files_compatibility(
    kirim_file,
    chiqim_file,
    kirim_col_map: dict[str, str] | None = None,
    chiqim_col_map: dict[str, str] | None = None,
    kirim_sheet: str | None = None,
    chiqim_sheet: str | None = None,
    bosh_file=None,
    bosh_col_map: dict[str, str] | None = None,
    bosh_sheet: str | None = None,
    vat_payer: bool = False,
) -> dict:
    """Alohida (ixtiyoriy Boshlang'ich qoldiq), Kirim va Chiqim hujjatlarining ustunlari mosligini tekshiradi."""
    errors: list[str] = []
    warnings: list[str] = []
    bosh_map: dict[str, str] = {}

    if bosh_file is not None:
        try:
            bosh_cols = read_file_headers(bosh_file, role="bosh", sheet_name=bosh_sheet)
        except Exception as exc:
            return {"compatible": False, "errors": [f"Boshlang'ich qoldiq faylini o'qishda xatolik: {exc}"], "warnings": [], "bosh_map": {}, "kirim_map": {}, "chiqim_map": {}}
        bosh_map = map_headers(bosh_cols, vat_payer=vat_payer)
        if bosh_col_map:
            bosh_map.update({k: v for k, v in bosh_col_map.items() if v})
        if "tovar_nomi" not in bosh_map:
            errors.append("Boshlang'ich qoldiq hujjatida tovar nomi ustuni topilmadi (masalan: 'Tovar nomi', 'Наименование').")
        if "bosh_qoldiq_soni" not in bosh_map and "quantity" not in bosh_map and "kirim_soni" not in bosh_map:
            errors.append("Boshlang'ich qoldiq hujjatida miqdor ustuni topilmadi (masalan: 'Bosh qoldiq', 'Soni', 'Miqdor', 'Количество').")

    try:
        kirim_cols = read_file_headers(kirim_file, role="kirim", sheet_name=kirim_sheet)
    except Exception as exc:
        return {"compatible": False, "errors": [f"Kirim faylini o'qishda xatolik: {exc}"], "warnings": [], "bosh_map": bosh_map, "kirim_map": {}, "chiqim_map": {}}

    try:
        chiqim_cols = read_file_headers(chiqim_file, role="chiqim", sheet_name=chiqim_sheet)
    except Exception as exc:
        return {"compatible": False, "errors": [f"Chiqim faylini o'qishda xatolik: {exc}"], "warnings": [], "bosh_map": bosh_map, "kirim_map": {}, "chiqim_map": {}}

    kirim_map = map_headers(kirim_cols, vat_payer=vat_payer)
    if kirim_col_map:
        kirim_map.update({k: v for k, v in kirim_col_map.items() if v})

    chiqim_map = map_headers(chiqim_cols, vat_payer=vat_payer)
    if chiqim_col_map:
        chiqim_map.update({k: v for k, v in chiqim_col_map.items() if v})

    if "tovar_nomi" not in kirim_map:
        errors.append("Kirim hujjatida tovar nomi ustuni topilmadi (masalan: 'Tovar nomi', 'Наименование').")
    if "kirim_soni" not in kirim_map and "quantity" not in kirim_map and "bosh_qoldiq_soni" not in kirim_map:
        errors.append("Kirim hujjatida miqdor ustuni topilmadi (masalan: 'Kirim', 'Soni', 'Miqdor', 'Приход', 'Количество').")

    if "tovar_nomi" not in chiqim_map:
        errors.append("Chiqim hujjatida tovar nomi ustuni topilmadi (masalan: 'Tovar nomi', 'Наименование').")
    if "chiqim_soni" not in chiqim_map and "quantity" not in chiqim_map:
        errors.append("Chiqim hujjatida miqdor ustuni topilmadi (masalan: 'Chiqim', 'Soni', 'Miqdor', 'Расход', 'Количество').")

    if ("tovar_id" in kirim_map) != ("tovar_id" in chiqim_map):
        warnings.append("Bir hujjatda Tovar ID/MXIK ustuni bor, ikkinchisida yo'q — tovarlar nomi bo'yicha moslashtiriladi.")
    if not any("ortacha_narx" in m or "summa" in m for m in (bosh_map, kirim_map, chiqim_map)):
        warnings.append("Hujjatlarda narx yoki summa ustuni topilmadi — summalar 0.00 ko'rinishida hisoblanadi.")

    return {
        "compatible": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "bosh_map": bosh_map,
        "kirim_map": kirim_map,
        "chiqim_map": chiqim_map,
    }


def _new_recon_state() -> dict:
    return {
        "raw_rows": 0,
        "imported_rows": 0,
        "skipped_empty_name_rows": 0,
        "raw_bosh_qty": _ZERO3,
        "raw_bosh_summa": _ZERO2,
        "raw_kirim_qty": _ZERO3,
        "raw_kirim_summa": _ZERO2,
        "raw_chiqim_qty": _ZERO3,
        "raw_chiqim_summa": _ZERO2,
        "imported_bosh_qty": _ZERO3,
        "imported_bosh_summa": _ZERO2,
        "imported_kirim_qty": _ZERO3,
        "imported_kirim_summa": _ZERO2,
        "imported_chiqim_qty": _ZERO3,
        "imported_chiqim_summa": _ZERO2,
        "unmapped_count": 0,
        "unmapped": [],
        "duplicate_count": 0,
        "duplicates": [],
        "out_of_period_count": 0,
        "out_of_period": [],
        "format_error_count": 0,
        "format_errors": [],
        "rounding_vat_count": 0,
        "rounding_vat_diffs": [],
        "_seen_sigs": set(),
    }


def _record_issue(recon: dict, count_key: str, list_key: str, entry: dict) -> None:
    recon[count_key] += 1
    if len(recon[list_key]) < MAX_ISSUE_SAMPLES:
        recon[list_key].append(entry)


def _read_chunks_into_acc(
    path: Path,
    mode: str,
    raw_groups: dict[tuple[str, str, str], dict],
    marking_acc: dict[str, dict],
    ledger_entries: list[dict],
    recon: dict,
    progress_callback: Callable[[int], None] | None = None,
    progress_base: int = 15,
    explicit_map: dict[str, str] | None = None,
    sheet_name: str | None = None,
    report_year: int | None = None,
    vat_payer: bool = False,
) -> bool:
    """
    Faylni oqimli (streaming) o'qib, 100% Decimal aniqlikda raw_groups, ledger_entries,
    marking_acc va reconciliation statistikalarini yig'adi.
    mode: 'combined' | 'bosh' | 'kirim' | 'chiqim'
    """
    has_marking_cols = False
    header_map: dict[str, str] | None = None
    role = mode if mode in ("bosh", "kirim", "chiqim") else None
    source_name = path.name[:255]
    row_offset = 2  # Excel 1-qator sarlavha, ma'lumotlar 2-qatordan boshlanadi

    for chunk_idx, raw_df in enumerate(_iter_file_chunks(path, role=role, sheet_name=sheet_name)):
        if raw_df.empty:
            continue
        if header_map is None:
            header_map = map_headers(list(raw_df.columns), vat_payer=vat_payer)
            if explicit_map:
                for k, v in explicit_map.items():
                    norm_v = " ".join(str(v).split()) if v else ""
                    if norm_v and norm_v in raw_df.columns:
                        header_map[k] = norm_v
            if "tovar_nomi" not in header_map:
                raise ValueError(
                    f"{path.name}: tovar nomi ustuni topilmadi (masalan: 'Tovar nomi', 'Наименование')."
                )
            has_marking_cols = any(
                k in header_map for k in ("bosh_markirovka", "kirim_markirovka", "chiqim_markirovka", "markirovka")
            )

        n_rows = len(raw_df)
        raw_names = _get_series(raw_df, header_map["tovar_nomi"]).fillna("").astype(str).str.strip().tolist()

        if "tovar_id" in header_map:
            raw_ids_s = _get_series(raw_df, header_map["tovar_id"]).fillna("").astype(str).str.strip()
            id_map = {val: extract_mxik_code(val) for val in raw_ids_s.unique()}
            tids = raw_ids_s.map(id_map).tolist()
        else:
            tids = [""] * n_rows

        if "birligi" in header_map:
            birlik_list = _get_series(raw_df, header_map["birligi"]).fillna("dona").astype(str).str.strip().tolist()
        else:
            birlik_list = ["dona"] * n_rows

        # Miqdor ustunlarini aniqlash
        if mode == "bosh":
            b_col = header_map.get("bosh_qoldiq_soni") or header_map.get("quantity") or header_map.get("kirim_soni")
            raw_bosh = _get_series(raw_df, b_col).tolist() if b_col else None
            raw_kirim = None
            raw_chiqim = None
        elif mode == "kirim":
            raw_bosh = _get_series(raw_df, header_map["bosh_qoldiq_soni"]).tolist() if "bosh_qoldiq_soni" in header_map else None
            k_col = header_map.get("kirim_soni") or header_map.get("quantity")
            raw_kirim = _get_series(raw_df, k_col).tolist() if k_col else None
            raw_chiqim = None
        elif mode == "chiqim":
            raw_bosh = None
            raw_kirim = None
            c_col = header_map.get("chiqim_soni") or header_map.get("quantity")
            raw_chiqim = _get_series(raw_df, c_col).tolist() if c_col else None
        else:
            raw_bosh = _get_series(raw_df, header_map["bosh_qoldiq_soni"]).tolist() if "bosh_qoldiq_soni" in header_map else None
            raw_kirim = _get_series(raw_df, header_map["kirim_soni"]).tolist() if "kirim_soni" in header_map else None
            raw_chiqim = _get_series(raw_df, header_map["chiqim_soni"]).tolist() if "chiqim_soni" in header_map else None

        use_summa_col = "summa" in header_map and (
            (explicit_map and "summa" in explicit_map) or "ortacha_narx" not in header_map
        )
        raw_summa = _get_series(raw_df, header_map["summa"]).tolist() if "summa" in header_map else None
        raw_price = _get_series(raw_df, header_map["ortacha_narx"]).tolist() if "ortacha_narx" in header_map else None
        raw_vat = _get_series(raw_df, header_map["vat_amount"]).tolist() if "vat_amount" in header_map else None
        raw_date = _get_series(raw_df, header_map["doc_date"]).tolist() if "doc_date" in header_map else None

        # Markirovka ustunlari
        bosh_m_vals = kirim_m_vals = chiqim_m_vals = None
        if has_marking_cols:
            if mode == "bosh":
                b_m_col = header_map.get("bosh_markirovka") or header_map.get("markirovka")
                k_m_col = c_m_col = None
            else:
                b_m_col = header_map.get("bosh_markirovka") if mode != "chiqim" else None
                k_m_col = (header_map.get("kirim_markirovka") or header_map.get("markirovka")) if mode in ("combined", "kirim") else None
                c_m_col = (
                    header_map.get("chiqim_markirovka") or (header_map.get("markirovka") if mode == "chiqim" else None)
                ) if mode in ("combined", "chiqim") else None
            bosh_m_vals = _get_series(raw_df, b_m_col).tolist() if b_m_col else None
            kirim_m_vals = _get_series(raw_df, k_m_col).tolist() if k_m_col else None
            chiqim_m_vals = _get_series(raw_df, c_m_col).tolist() if c_m_col else None

        # Asl mahsulot nomini saqlash (faqat ortiqcha bo'shliqlar tozalanadi, Kirillga o'girilmaydi)
        name_cache: dict[str, str] = {}
        dec2_cache: dict[object, tuple[Decimal, bool]] = {}
        dec3_cache: dict[object, tuple[Decimal, bool]] = {}

        def _d2(v) -> tuple[Decimal, bool]:
            res = dec2_cache.get(v)
            if res is None:
                res = _parse_decimal_checked(v, places=2)
                if len(dec2_cache) < 50_000:
                    dec2_cache[v] = res
            return res

        def _d3(v) -> tuple[Decimal, bool]:
            res = dec3_cache.get(v)
            if res is None:
                res = _parse_decimal_checked(v, places=3)
                if len(dec3_cache) < 50_000:
                    dec3_cache[v] = res
            return res

        for i in range(n_rows):
            row_num = row_offset + i
            recon["raw_rows"] += 1

            b_q, b_err = _d3(raw_bosh[i]) if raw_bosh is not None else (_ZERO3, False)
            k_q, k_err = _d3(raw_kirim[i]) if raw_kirim is not None else (_ZERO3, False)
            c_q, c_err = _d3(raw_chiqim[i]) if raw_chiqim is not None else (_ZERO3, False)
            s_val, s_err = _d2(raw_summa[i]) if raw_summa is not None else (_ZERO2, False)
            p_val, p_err = _d2(raw_price[i]) if raw_price is not None else (_ZERO2, False)
            vat_val, _ = _d2(raw_vat[i]) if raw_vat is not None else (_ZERO2, False)
            doc_dt = _parse_doc_date(raw_date[i]) if raw_date is not None else None

            # Hujjat bo'yicha aniq Decimal summa (float ishlatilmaydi)
            b_sum = _ZERO2
            k_sum = _ZERO2
            c_sum = _ZERO2
            row_unit_price = p_val

            if mode == "bosh":
                if use_summa_col:
                    b_sum = s_val
                    row_unit_price = (b_sum / b_q).quantize(_Q2, rounding=ROUND_HALF_UP) if b_q > 0 else _ZERO2
                else:
                    b_sum = (b_q * p_val).quantize(_Q2, rounding=ROUND_HALF_UP) if p_val > 0 else _ZERO2
            elif mode == "kirim":
                total_in_q = b_q + k_q
                if use_summa_col:
                    if b_q > 0 and k_q > 0:
                        b_sum = (s_val * b_q / total_in_q).quantize(_Q2, rounding=ROUND_HALF_UP)
                        k_sum = (s_val - b_sum).quantize(_Q2, rounding=ROUND_HALF_UP)
                    elif b_q > 0:
                        b_sum = s_val
                    else:
                        k_sum = s_val
                    row_unit_price = (s_val / total_in_q).quantize(_Q2, rounding=ROUND_HALF_UP) if total_in_q > 0 else _ZERO2
                else:
                    b_sum = (b_q * p_val).quantize(_Q2, rounding=ROUND_HALF_UP) if p_val > 0 else _ZERO2
                    k_sum = (k_q * p_val).quantize(_Q2, rounding=ROUND_HALF_UP) if p_val > 0 else _ZERO2
            elif mode == "chiqim":
                if use_summa_col:
                    c_sum = s_val
                    row_unit_price = (c_sum / c_q).quantize(_Q2, rounding=ROUND_HALF_UP) if c_q > 0 else _ZERO2
                else:
                    c_sum = (c_q * p_val).quantize(_Q2, rounding=ROUND_HALF_UP) if p_val > 0 else _ZERO2
            else:  # combined
                if use_summa_col:
                    if k_q > 0:
                        k_sum = s_val
                        row_unit_price = (s_val / k_q).quantize(_Q2, rounding=ROUND_HALF_UP)
                        b_sum = (b_q * row_unit_price).quantize(_Q2, rounding=ROUND_HALF_UP) if b_q > 0 else _ZERO2
                    elif b_q > 0:
                        b_sum = s_val
                        row_unit_price = (s_val / b_q).quantize(_Q2, rounding=ROUND_HALF_UP)
                    elif c_q > 0:
                        c_sum = s_val
                        row_unit_price = (s_val / c_q).quantize(_Q2, rounding=ROUND_HALF_UP)
                else:
                    b_sum = (b_q * p_val).quantize(_Q2, rounding=ROUND_HALF_UP) if p_val > 0 else _ZERO2
                    k_sum = (k_q * p_val).quantize(_Q2, rounding=ROUND_HALF_UP) if p_val > 0 else _ZERO2
                    c_sum = (c_q * p_val).quantize(_Q2, rounding=ROUND_HALF_UP) if p_val > 0 else _ZERO2

            recon["raw_bosh_qty"] += b_q
            recon["raw_bosh_summa"] += b_sum
            recon["raw_kirim_qty"] += k_q
            recon["raw_kirim_summa"] += k_sum
            recon["raw_chiqim_qty"] += c_q
            recon["raw_chiqim_summa"] += c_sum

            raw_name = raw_names[i]
            tid = tids[i]
            if not raw_name:
                recon["skipped_empty_name_rows"] += 1
                if b_q != 0 or k_q != 0 or c_q != 0 or b_sum != 0 or k_sum != 0 or c_sum != 0:
                    _record_issue(
                        recon,
                        "unmapped_count",
                        "unmapped",
                        {
                            "source_file": source_name,
                            "row": row_num,
                            "mxik": tid,
                            "reason": "Tovar nomi bo'sh, lekin miqdor/summa mavjud — importga kiritilmadi",
                            "summa": str(b_sum + k_sum + c_sum),
                        },
                    )
                continue

            if b_err or k_err or c_err or s_err or p_err or b_q < 0 or k_q < 0 or c_q < 0 or b_sum < 0 or k_sum < 0 or c_sum < 0:
                _record_issue(
                    recon,
                    "format_error_count",
                    "format_errors",
                    {
                        "source_file": source_name,
                        "row": row_num,
                        "name": raw_name[:120],
                        "reason": "Noto'g'ri raqam formati yoki manfiy miqdor/summa",
                    },
                )

            if report_year and doc_dt and doc_dt.year != report_year:
                _record_issue(
                    recon,
                    "out_of_period_count",
                    "out_of_period",
                    {
                        "source_file": source_name,
                        "row": row_num,
                        "name": raw_name[:120],
                        "doc_date": doc_dt.isoformat(),
                        "expected_year": report_year,
                    },
                )

            # Birlik narx va jami summa ikkalasi ham berilgan bo'lsa yaxlitlash/QQS tafovutini tekshirish
            if raw_summa is not None and raw_price is not None and p_val > 0 and s_val > 0:
                qty_chk = b_q if mode == "bosh" else (k_q if mode == "kirim" else (c_q if mode == "chiqim" else (k_q or b_q or c_q)))
                if qty_chk > 0:
                    calc_sum = (qty_chk * p_val).quantize(_Q2, rounding=ROUND_HALF_UP)
                    diff_no_vat = abs(calc_sum - s_val)
                    diff_with_vat = abs(calc_sum + vat_val - s_val)
                    if min(diff_no_vat, diff_with_vat) >= RECONCILIATION_TOLERANCE:
                        _record_issue(
                            recon,
                            "rounding_vat_count",
                            "rounding_vat_diffs",
                            {
                                "source_file": source_name,
                                "row": row_num,
                                "name": raw_name[:120],
                                "qty_x_price": str(calc_sum),
                                "summa": str(s_val),
                                "vat": str(vat_val),
                                "diff": str(min(diff_no_vat, diff_with_vat)),
                            },
                        )

            cyr_name = name_cache.get(raw_name)
            if cyr_name is None:
                cyr_name = " ".join(raw_name.split())
                name_cache[raw_name] = cyr_name

            birlik = birlik_list[i] or "dona"
            unit_key = normalize_unit_key(birlik)

            # Dublikat qator nazorati (faol fayl hajmi <= 50k da)
            if len(recon["_seen_sigs"]) < MAX_LEDGER_ROWS:
                dup_sig = (source_name, tid, cyr_name.lower(), b_q, k_q, c_q, b_sum + k_sum + c_sum, doc_dt)
                if dup_sig in recon["_seen_sigs"]:
                    _record_issue(
                        recon,
                        "duplicate_count",
                        "duplicates",
                        {
                            "source_file": source_name,
                            "row": row_num,
                            "mxik": tid,
                            "name": cyr_name[:120],
                            "summa": str(b_sum + k_sum + c_sum),
                        },
                    )
                else:
                    recon["_seen_sigs"].add(dup_sig)

            recon["imported_rows"] += 1
            recon["imported_bosh_qty"] += b_q
            recon["imported_bosh_summa"] += b_sum
            recon["imported_kirim_qty"] += k_q
            recon["imported_kirim_summa"] += k_sum
            recon["imported_chiqim_qty"] += c_q
            recon["imported_chiqim_summa"] += c_sum

            # Markirovka kodlarini yig'ish
            if has_marking_cols:
                m_key = tid if tid else cyr_name.lower()
                m_rec = marking_acc.setdefault(
                    m_key,
                    {
                        "tovar_id": tid,
                        "tovar_nomi_kirill": cyr_name,
                        "bosh": [],
                        "kirim": [],
                        "chiqim": [],
                    },
                )
                if bosh_m_vals is not None and bosh_m_vals[i]:
                    m_rec["bosh"].extend(parse_marking_codes(bosh_m_vals[i]))
                if kirim_m_vals is not None and kirim_m_vals[i]:
                    m_rec["kirim"].extend(parse_marking_codes(kirim_m_vals[i]))
                if chiqim_m_vals is not None and chiqim_m_vals[i]:
                    m_rec["chiqim"].extend(parse_marking_codes(chiqim_m_vals[i]))

            # O'zgarmas jurnal (Ledger) yozuvini yig'ish
            # shortcut: >50k qatorli yuklamada RAM/DB oshmasligi uchun ledger qatorlari MAX_LEDGER_ROWS bilan cheklanadi; 100k+ ledger uchun streaming COPY ga o'tilsin
            if len(ledger_entries) < MAX_LEDGER_ROWS:
                if mode == "combined":
                    for etype, eqty, esum in (("BOSH", b_q, b_sum), ("KIRIM", k_q, k_sum), ("CHIQIM", c_q, c_sum)):
                        if eqty != 0 or esum != 0:
                            ledger_entries.append(
                                {
                                    "_raw_key": (tid, cyr_name.lower(), unit_key),
                                    "mxik": tid[:100],
                                    "entry_type": etype,
                                    "source_file": source_name,
                                    "row_number": row_num,
                                    "doc_date": doc_dt,
                                    "tovar_nomi_kirill": cyr_name[:500],
                                    "birligi": birlik[:30],
                                    "qty": eqty,
                                    "unit_price": row_unit_price,
                                    "vat_amount": vat_val,
                                    "total_summa": esum,
                                }
                            )
                else:
                    etype = {"bosh": "BOSH", "kirim": "KIRIM", "chiqim": "CHIQIM"}[mode]
                    eqty = b_q if mode == "bosh" else (k_q if mode == "kirim" else c_q)
                    esum = b_sum if mode == "bosh" else (k_sum if mode == "kirim" else c_sum)
                    ledger_entries.append(
                        {
                            "_raw_key": (tid, cyr_name.lower(), unit_key),
                            "mxik": tid[:100],
                            "entry_type": etype,
                            "source_file": source_name,
                            "row_number": row_num,
                            "doc_date": doc_dt,
                            "tovar_nomi_kirill": cyr_name[:500],
                            "birligi": birlik[:30],
                            "qty": eqty,
                            "unit_price": row_unit_price,
                            "vat_amount": vat_val,
                            "total_summa": esum,
                        }
                    )

            # Birlamchi aniq guruhlash: (MXIK, Tovar nomi lower, Birlik oilasi) — hech qachon MXIK yoki birlik yo'qolmaydi!
            g_key = (tid, cyr_name.lower(), unit_key)
            grp = raw_groups.get(g_key)
            if grp is None:
                raw_groups[g_key] = {
                    "tovar_id": tid,
                    "tovar_nomi_kirill": cyr_name,
                    "birligi": birlik,
                    "unit_key": unit_key,
                    "bosh_q": b_q,
                    "bosh_s": b_sum,
                    "kirim_q": k_q,
                    "kirim_s": k_sum,
                    "chiqim_q": c_q,
                    "chiqim_s": c_sum,
                }
            else:
                grp["bosh_q"] += b_q
                grp["bosh_s"] += b_sum
                grp["kirim_q"] += k_q
                grp["kirim_s"] += k_sum
                grp["chiqim_q"] += c_q
                grp["chiqim_s"] += c_sum

        row_offset += n_rows
        if progress_callback and chunk_idx % 2 == 0:
            progress_callback(min(55, progress_base + chunk_idx * 5))

    return has_marking_cols


def _item_val(obj, key: str, default=0):
    return getattr(obj, key, default) if hasattr(obj, key) else obj.get(key, default)


def aggregate_by_mxik(items) -> list[dict]:
    """
    Tovar/SKU kesimidagi MaterialLineItem qatorlarini MXIK bo'yicha jamlaydi
    (MXIK bo'sh bo'lgan tovarlar o'z nomi bo'yicha qoladi).
    Yagona calculate_aveco_line funksiyasidan foydalanadi (100% Decimal).
    """
    groups: dict[str, dict] = {}

    for item in items:
        tid = str(_item_val(item, "tovar_id", "") or "").strip()
        name = str(_item_val(item, "tovar_nomi_kirill", "") or "")
        birlik = str(_item_val(item, "birligi", "dona") or "dona")
        key = tid if tid else name.lower()

        bosh_q = Decimal(str(_item_val(item, "bosh_qoldiq_soni", 0)))
        kirim_q = Decimal(str(_item_val(item, "kirim_soni", 0)))
        chiqim_q = Decimal(str(_item_val(item, "chiqim_soni", 0)))
        narx = Decimal(str(_item_val(item, "ortacha_narx", 0)))
        bosh_s = Decimal(str(_item_val(item, "bosh_qoldiq_summa", bosh_q * narx)))
        kirim_s = Decimal(str(_item_val(item, "kirim_summa", kirim_q * narx)))
        chiqim_s = Decimal(str(_item_val(item, "chiqim_summa", chiqim_q * narx)))

        grp = groups.get(key)
        if grp is None:
            grp = {
                "tovar_id": tid,
                "tovar_nomi_kirill": name,
                "birligi": birlik,
                "types_count": 0,
                "bosh_q": _ZERO3,
                "bosh_s": _ZERO2,
                "kirim_q": _ZERO3,
                "kirim_s": _ZERO2,
                "chiqim_q": _ZERO3,
                "chiqim_s": _ZERO2,
            }
            groups[key] = grp

        grp["types_count"] += 1
        grp["bosh_q"] += bosh_q
        grp["bosh_s"] += bosh_s
        grp["kirim_q"] += kirim_q
        grp["kirim_s"] += kirim_s
        grp["chiqim_q"] += chiqim_q
        grp["chiqim_s"] += chiqim_s

    results: list[dict] = []
    for grp in groups.values():
        aveco = calculate_aveco_line(
            grp["bosh_q"], grp["bosh_s"], grp["kirim_q"], grp["kirim_s"], grp["chiqim_q"], grp["chiqim_s"]
        )
        results.append(
            {
                "tovar_id": grp["tovar_id"],
                "tovar_nomi_kirill": grp["tovar_nomi_kirill"],
                "birligi": grp["birligi"],
                "types_count": grp["types_count"],
                **aveco,
            }
        )

    return results


def _build_reconciliation_report(recon: dict, items: list[dict]) -> dict:
    """Raw Excel vs Imported Ledger vs Report summalarini va balans tenglamasini tekshiradi."""
    rep_bosh_q = sum((it["bosh_qoldiq_soni"] for it in items), _ZERO3)
    rep_bosh_s = sum((it["bosh_qoldiq_summa"] for it in items), _ZERO2)
    rep_kirim_q = sum((it["kirim_soni"] for it in items), _ZERO3)
    rep_kirim_s = sum((it["kirim_summa"] for it in items), _ZERO2)
    rep_chiqim_q = sum((it["chiqim_soni"] for it in items), _ZERO3)
    rep_chiqim_s = sum((it["chiqim_summa"] for it in items), _ZERO2)
    rep_qoldiq_s = sum((it["farq_qoldiq_summa"] for it in items), _ZERO2)
    rep_ortiqcha_s = sum((it["farq_ortiqcha_summa"] for it in items), _ZERO2)

    bosh_diff = abs(recon["raw_bosh_summa"] - rep_bosh_s)
    kirim_diff = abs(recon["raw_kirim_summa"] - rep_kirim_s)
    chiqim_qty_diff = abs(recon["raw_chiqim_qty"] - rep_chiqim_q)
    balance_diff = abs((rep_bosh_s + rep_kirim_s - rep_chiqim_s) - (rep_qoldiq_s - rep_ortiqcha_s))
    max_diff = max(bosh_diff, kirim_diff, balance_diff)

    is_ok = (
        max_diff < RECONCILIATION_TOLERANCE
        and chiqim_qty_diff < RECONCILIATION_TOLERANCE
        and recon["unmapped_count"] == 0
    )
    return {
        "status": "OK - Mos" if is_ok else "XATO - Tafovut bor",
        "is_ok": is_ok,
        "tolerance": str(RECONCILIATION_TOLERANCE),
        "raw_rows": recon["raw_rows"],
        "imported_rows": recon["imported_rows"],
        "skipped_empty_name_rows": recon["skipped_empty_name_rows"],
        "totals": {
            "raw_bosh_summa": str(recon["raw_bosh_summa"].quantize(_Q2)),
            "imported_bosh_summa": str(recon["imported_bosh_summa"].quantize(_Q2)),
            "report_bosh_summa": str(rep_bosh_s.quantize(_Q2)),
            "bosh_diff": str(bosh_diff.quantize(_Q2)),
            "raw_kirim_summa": str(recon["raw_kirim_summa"].quantize(_Q2)),
            "imported_kirim_summa": str(recon["imported_kirim_summa"].quantize(_Q2)),
            "report_kirim_summa": str(rep_kirim_s.quantize(_Q2)),
            "kirim_diff": str(kirim_diff.quantize(_Q2)),
            "raw_chiqim_qty": str(recon["raw_chiqim_qty"].quantize(_Q3)),
            "imported_chiqim_qty": str(recon["imported_chiqim_qty"].quantize(_Q3)),
            "report_chiqim_qty": str(rep_chiqim_q.quantize(_Q3)),
            "chiqim_qty_diff": str(chiqim_qty_diff.quantize(_Q3)),
            "raw_chiqim_summa": str(recon["raw_chiqim_summa"].quantize(_Q2)),
            "report_chiqim_summa": str(rep_chiqim_s.quantize(_Q2)),
            "gross_margin": str((recon["raw_chiqim_summa"] - rep_chiqim_s).quantize(_Q2)),
            "report_qoldiq_summa": str(rep_qoldiq_s.quantize(_Q2)),
            "report_ortiqcha_summa": str(rep_ortiqcha_s.quantize(_Q2)),
            "balance_diff": str(balance_diff.quantize(_Q2)),
            "report_bosh_qty": str(rep_bosh_q.quantize(_Q3)),
            "report_kirim_qty": str(rep_kirim_q.quantize(_Q3)),
        },
        "issues": {
            "unmapped_count": recon["unmapped_count"],
            "unmapped": recon["unmapped"],
            "duplicate_count": recon["duplicate_count"],
            "duplicates": recon["duplicates"],
            "out_of_period_count": recon["out_of_period_count"],
            "out_of_period": recon["out_of_period"],
            "format_error_count": recon["format_error_count"],
            "format_errors": recon["format_errors"],
            "rounding_vat_count": recon["rounding_vat_count"],
            "rounding_vat_diffs": recon["rounding_vat_diffs"],
        },
    }


def _finalize_svod_and_marking(
    raw_groups: dict[tuple[str, str, str], dict],
    marking_acc: dict[str, dict],
    has_marking_cols: bool,
    ledger_entries: list[dict],
    recon: dict,
    progress_callback: Callable[[int], None] | None = None,
) -> dict:
    if not raw_groups:
        empty_recon = _build_reconciliation_report(recon, [])
        return {
            "items": [],
            "skus": [],
            "ledger_entries": [],
            "marking_records": [],
            "fuzzy_merged_count": 0,
            "total_shortage_amount": _ZERO2,
            "marking_discrepancy_count": 0,
            "reconciliation": empty_recon,
        }

    # 1-bosqich: Bo'sh MXIK'li qatorlarga faqat YAGONA aniq kanonik nomli kirim MXIK'sini meros berish
    canon_to_tids: dict[tuple[str, str], set[str]] = {}
    for (tid, _, unit_key), grp in raw_groups.items():
        if tid:
            ck = canonical_name_key(grp["tovar_nomi_kirill"]) or grp["tovar_nomi_kirill"].lower()
            canon_to_tids.setdefault((ck, unit_key), set()).add(tid)

    inherited_id_map: dict[str, tuple[str, str]] = {}
    key_remap_stage1: dict[tuple[str, str, str], tuple[str, str, str]] = {}
    stage1_groups: dict[tuple[str, str, str], dict] = {}

    for old_key, grp in raw_groups.items():
        tid, name_low, unit_key = old_key
        new_tid = tid
        if not tid:
            ck = canonical_name_key(grp["tovar_nomi_kirill"]) or name_low
            candidates = canon_to_tids.get((ck, unit_key), set())
            if len(candidates) == 1:
                new_tid = next(iter(candidates))
                inherited_id_map[name_low] = (new_tid, grp["tovar_nomi_kirill"])

        new_key = (new_tid, name_low, unit_key)
        key_remap_stage1[old_key] = new_key
        dst = stage1_groups.get(new_key)
        if dst is None:
            stage1_groups[new_key] = {**grp, "tovar_id": new_tid}
        else:
            dst["bosh_q"] += grp["bosh_q"]
            dst["bosh_s"] += grp["bosh_s"]
            dst["kirim_q"] += grp["kirim_q"]
            dst["kirim_s"] += grp["kirim_s"]
            dst["chiqim_q"] += grp["chiqim_q"]
            dst["chiqim_s"] += grp["chiqim_s"]

    # 2-bosqich: Har bir (MXIK, birlik) guruhi ichida aqlli filtr (kanonik + 59+ yagona prefix + qat'iy 1-imlo)
    buckets: dict[tuple[str, str], list[tuple[str, str, str]]] = {}
    for g_key in stage1_groups:
        buckets.setdefault((g_key[0], g_key[2]), []).append(g_key)

    fuzzy_merged_count = 0
    no_id_name_map: dict[str, str] = {}
    key_remap_stage2: dict[tuple[str, str, str], tuple[str, str, str]] = {}
    final_groups: dict[tuple[str, str, str], dict] = {}

    for (tid_val, unit_key), g_keys in buckets.items():
        unique_names = list(dict.fromkeys(stage1_groups[k]["tovar_nomi_kirill"] for k in g_keys))
        if 2 <= len(unique_names) <= 10_000:
            name_map, merged_in_bucket = deduplicate_names(unique_names, allow_prefix=(tid_val != ""))
            fuzzy_merged_count += merged_in_bucket
            if tid_val == "":
                no_id_name_map.update({k.lower(): v for k, v in name_map.items()})
        else:
            name_map = {n: n for n in unique_names}

        for g_key in g_keys:
            grp = stage1_groups[g_key]
            orig_name = grp["tovar_nomi_kirill"]
            canon_name = name_map.get(orig_name, orig_name)
            was_merged = canon_name.lower() != orig_name.lower()
            f_key = (tid_val, canon_name.lower(), unit_key)
            key_remap_stage2[g_key] = f_key

            dst = final_groups.get(f_key)
            if dst is None:
                final_groups[f_key] = {
                    **grp,
                    "tovar_nomi_kirill": canon_name,
                    "is_fuzzy_merged": was_merged,
                }
            else:
                dst["bosh_q"] += grp["bosh_q"]
                dst["bosh_s"] += grp["bosh_s"]
                dst["kirim_q"] += grp["kirim_q"]
                dst["kirim_s"] += grp["kirim_s"]
                dst["chiqim_q"] += grp["chiqim_q"]
                dst["chiqim_s"] += grp["chiqim_s"]
                dst["is_fuzzy_merged"] = dst["is_fuzzy_merged"] or was_merged

    # Markirovka kalitlarini ham birlashtirish
    if has_marking_cols and marking_acc and (no_id_name_map or inherited_id_map):
        merged_marking: dict[str, dict] = {}
        for old_key, m_data in marking_acc.items():
            target_tid = m_data["tovar_id"]
            if not target_tid and old_key in inherited_id_map:
                target_tid, canon_display = inherited_id_map[old_key]
                new_key = target_tid
            elif not target_tid:
                canon_display = no_id_name_map.get(old_key, m_data["tovar_nomi_kirill"])
                new_key = canon_display.lower()
            else:
                canon_display = m_data["tovar_nomi_kirill"]
                new_key = old_key
            target = merged_marking.setdefault(
                new_key,
                {
                    "tovar_id": target_tid,
                    "tovar_nomi_kirill": canon_display,
                    "bosh": [],
                    "kirim": [],
                    "chiqim": [],
                },
            )
            target["bosh"].extend(m_data["bosh"])
            target["kirim"].extend(m_data["kirim"])
            target["chiqim"].extend(m_data["chiqim"])
        marking_acc = merged_marking

    if progress_callback:
        progress_callback(65)

    # 3-bosqich: Yagona Decimal AVECO hisob-kitob va Ichki_SKU yaratish
    items: list[dict] = []
    skus: list[dict] = []
    fkey_to_sku: dict[tuple[str, str, str], tuple[str, str]] = {}

    for f_key, grp in final_groups.items():
        tid, _, unit_key = f_key
        display_name = str(grp["tovar_nomi_kirill"])[:500]
        canon_key = canonical_name_key(display_name) or display_name.lower()
        internal_sku = make_internal_sku(tid, canon_key, unit_key)
        fkey_to_sku[f_key] = (internal_sku, tid)

        aveco = calculate_aveco_line(
            grp["bosh_q"], grp["bosh_s"], grp["kirim_q"], grp["kirim_s"], grp["chiqim_q"], grp["chiqim_s"]
        )
        needs_review = not bool(tid)
        review_reason = "MXIK kodi ko'rsatilmagan" if needs_review else ""
        if needs_review:
            _record_issue(
                recon,
                "unmapped_count",
                "unmapped",
                {
                    "internal_sku": internal_sku,
                    "mxik": "",
                    "name": display_name[:120],
                    "reason": review_reason,
                    "summa": str(aveco["bosh_qoldiq_summa"] + aveco["kirim_summa"] + aveco["chiqim_summa"]),
                },
            )

        skus.append(
            {
                "internal_sku": internal_sku,
                "mxik": tid[:100],
                "canonical_name": canon_key[:500],
                "display_name": display_name,
                "birligi": (str(grp["birligi"])[:30] or "dona"),
                "needs_review": needs_review,
                "review_reason": review_reason,
            }
        )
        items.append(
            {
                "internal_sku": internal_sku,
                "tovar_id": tid[:100],
                "tovar_nomi_kirill": display_name,
                "birligi": (str(grp["birligi"])[:30] or "dona"),
                "ortacha_narx": aveco["ortacha_narx"],
                "bosh_qoldiq_soni": aveco["bosh_qoldiq_soni"],
                "bosh_qoldiq_summa": aveco["bosh_qoldiq_summa"],
                "kirim_soni": aveco["kirim_soni"],
                "kirim_summa": aveco["kirim_summa"],
                "chiqim_soni": aveco["chiqim_soni"],
                "chiqim_summa": aveco["chiqim_summa"],
                "farq_qoldiq_soni": aveco["farq_qoldiq_soni"],
                "farq_qoldiq_summa": aveco["farq_qoldiq_summa"],
                "farq_ortiqcha_soni": aveco["farq_ortiqcha_soni"],
                "farq_ortiqcha_summa": aveco["farq_ortiqcha_summa"],
                "is_fuzzy_merged": bool(grp["is_fuzzy_merged"]),
                "needs_review": needs_review,
            }
        )

    # Ledger yozuvlariga yakuniy internal_sku va meros olingan mxik ni biriktirish
    for le in ledger_entries:
        rk = le.pop("_raw_key")
        s1 = key_remap_stage1.get(rk, rk)
        fk = key_remap_stage2.get(s1, s1)
        sku_code, final_tid = fkey_to_sku.get(fk, (make_internal_sku(le["mxik"], le["tovar_nomi_kirill"], le["birligi"]), le["mxik"]))
        le["internal_sku"] = sku_code
        le["mxik"] = final_tid[:100]

    # Kirimsiz sotuvlar jami summasi MXIK kesimida (Kirimsiz_Sotuv_Tahlili va Web bilan 100% mos)
    mxik_summary = aggregate_by_mxik(items)
    total_shortage_amount = sum((g["farq_ortiqcha_summa"] for g in mxik_summary), _ZERO2)
    reconciliation = _build_reconciliation_report(recon, items)

    marking_records: list[dict] = []
    marking_discrepancy_count = 0
    if has_marking_cols:
        qty_by_marking_key: dict[str, list[Decimal]] = {}
        for it in items:
            mk = it["tovar_id"] if it["tovar_id"] else it["tovar_nomi_kirill"].lower()
            acc = qty_by_marking_key.setdefault(mk, [_ZERO3, _ZERO3])
            acc[0] += it["kirim_soni"]
            acc[1] += it["chiqim_soni"]

        for key, m_data in marking_acc.items():
            bosh_codes = parse_marking_codes(m_data["bosh"])
            kirim_codes = parse_marking_codes(m_data["kirim"])
            chiqim_codes = parse_marking_codes(m_data["chiqim"])
            if not bosh_codes and not kirim_codes and not chiqim_codes:
                continue
            kirim_qty, chiqim_qty = qty_by_marking_key.get(key, [_ZERO3, _ZERO3])
            record = audit_marking_record(
                tovar_id=str(m_data["tovar_id"])[:100],
                tovar_nomi_kirill=str(m_data["tovar_nomi_kirill"])[:500],
                bosh_codes=bosh_codes,
                kirim_tovar_soni=kirim_qty,
                kirim_codes=kirim_codes,
                chiqim_tovar_soni=chiqim_qty,
                chiqim_codes=chiqim_codes,
            )
            if record["has_discrepancy"]:
                marking_discrepancy_count += 1
            marking_records.append(record)

    if progress_callback:
        progress_callback(80)

    return {
        "items": items,
        "skus": skus,
        "ledger_entries": ledger_entries,
        "marking_records": marking_records,
        "fuzzy_merged_count": fuzzy_merged_count,
        "total_shortage_amount": total_shortage_amount,
        "marking_discrepancy_count": marking_discrepancy_count,
        "reconciliation": reconciliation,
    }


def process_inventory_file(
    file_path: str | Path,
    progress_callback: Callable[[int], None] | None = None,
    report_year: int | None = None,
    vat_payer: bool = False,
) -> dict:
    """Bitta umumiy faylni oqimli o'qib, Svod, Ledger, Reconciliation va Markirovka auditini bajaradi."""
    raw_groups: dict[tuple[str, str, str], dict] = {}
    marking_acc: dict[str, dict] = {}
    ledger_entries: list[dict] = []
    recon = _new_recon_state()
    has_marking_cols = _read_chunks_into_acc(
        Path(file_path),
        "combined",
        raw_groups,
        marking_acc,
        ledger_entries,
        recon,
        progress_callback,
        progress_base=15,
        report_year=report_year,
        vat_payer=vat_payer,
    )
    return _finalize_svod_and_marking(raw_groups, marking_acc, has_marking_cols, ledger_entries, recon, progress_callback)


def process_separate_files(
    kirim_path: str | Path,
    chiqim_path: str | Path,
    progress_callback: Callable[[int], None] | None = None,
    kirim_col_map: dict[str, str] | None = None,
    chiqim_col_map: dict[str, str] | None = None,
    kirim_sheet: str | None = None,
    chiqim_sheet: str | None = None,
    bosh_path: str | Path | None = None,
    bosh_col_map: dict[str, str] | None = None,
    bosh_sheet: str | None = None,
    report_year: int | None = None,
    vat_payer: bool = False,
) -> dict:
    """Alohida (ixtiyoriy Boshlang'ich qoldiq), Kirim va Chiqim hujjatlarini oqimli o'qib, birlashtiradi va audit qiladi."""
    raw_groups: dict[tuple[str, str, str], dict] = {}
    marking_acc: dict[str, dict] = {}
    ledger_entries: list[dict] = []
    recon = _new_recon_state()
    has_bosh_marking = False
    if bosh_path:
        has_bosh_marking = _read_chunks_into_acc(
            Path(bosh_path),
            "bosh",
            raw_groups,
            marking_acc,
            ledger_entries,
            recon,
            progress_callback,
            progress_base=12,
            explicit_map=bosh_col_map,
            sheet_name=bosh_sheet,
            report_year=report_year,
            vat_payer=vat_payer,
        )
        if progress_callback:
            progress_callback(25)
    has_kirim_marking = _read_chunks_into_acc(
        Path(kirim_path),
        "kirim",
        raw_groups,
        marking_acc,
        ledger_entries,
        recon,
        progress_callback,
        progress_base=25 if bosh_path else 15,
        explicit_map=kirim_col_map,
        sheet_name=kirim_sheet,
        report_year=report_year,
        vat_payer=vat_payer,
    )
    if progress_callback:
        progress_callback(45)
    has_chiqim_marking = _read_chunks_into_acc(
        Path(chiqim_path),
        "chiqim",
        raw_groups,
        marking_acc,
        ledger_entries,
        recon,
        progress_callback,
        progress_base=45,
        explicit_map=chiqim_col_map,
        sheet_name=chiqim_sheet,
        report_year=report_year,
        vat_payer=vat_payer,
    )
    return _finalize_svod_and_marking(
        raw_groups,
        marking_acc,
        has_bosh_marking or has_kirim_marking or has_chiqim_marking,
        ledger_entries,
        recon,
        progress_callback,
    )
