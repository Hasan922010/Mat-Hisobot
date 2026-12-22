"""Excel (.xlsx/.xls) va CSV fayllarni oqimli (streaming) o'qish, ustun tanish va moslik tekshiruvi."""

from __future__ import annotations

import json
import re
from pathlib import Path

import openpyxl
import pandas as pd

CHUNK_SIZE = 50_000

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

_HEADER_EXCLUSIONS: dict[str, tuple[str, ...]] = {
    "tovar_id": ("филиал", "ўлчов", "улчов", "единица"),
    "tovar_nomi": ("продавец", "покупатель", "контрагент", "филиал"),
    "summa": ("акциз", "ндс_сумма", "сумма_ндс", "чегирма", "дисконт", "ққс", "ккс", "нақд", "накд", "карта"),
    "vat_amount": ("ставка", "процент", "с_учётом", "с_учетом", "без_ндс"),
}

_SHEET_ROLE_KEYWORDS = {
    "bosh": ("bosh", "бош", "qoldiq", "қолдиқ", "остаток", "нач", "opening"),
    "kirim": ("kirim", "кирим", "приход", "поступление", "inflow"),
    "chiqim": ("chiqim", "чиким", "чиқим", "расход", "продажа", "реализация", "sotuv", "outflow"),
}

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


def _normalize_header(col: object) -> str:
    text = str(col or "").strip().lower()
    text = re.sub(r"[\s\-\/]+", "_", text)
    text = re.sub(r"['‘’`\"()]+", "", text)
    return text.strip("_")


def map_headers(columns: list[object], vat_payer: bool = False) -> dict[str, str]:
    """Fayl ustunlarini kanonik maydon nomlariga moslashtiradi (vat_payer=True bo'lsa QQSsiz summa ustuvor)."""
    normalized = {_normalize_header(c): str(c) for c in columns if c is not None and str(c).strip()}
    mapping: dict[str, str] = {}
    used_cols: set[str] = set()

    for canonical, aliases in HEADER_ALIASES.items():
        eff_aliases = _VAT_FREE_SUMMA_ALIASES if (vat_payer and canonical == "summa") else aliases
        for alias in eff_aliases:
            norm_alias = _normalize_header(alias)
            if norm_alias in normalized and normalized[norm_alias] not in used_cols:
                mapping[canonical] = normalized[norm_alias]
                used_cols.add(normalized[norm_alias])
                break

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


def deduplicate_headers(raw_row) -> list[str]:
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


def get_series(df: pd.DataFrame, col_name: str, index=None) -> pd.Series:
    """Har doim Series qaytaradi (takroriy ustun bo'lsa ham DataFrame qaytarmaydi)."""
    obj = df.loc[index, col_name] if index is not None else df[col_name]
    if isinstance(obj, pd.DataFrame):
        return obj.iloc[:, 0]
    return obj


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
    if sheet_name and sheet_name in wb.sheetnames:
        return wb[sheet_name]
    if role in _SHEET_ROLE_KEYWORDS:
        chosen = _select_sheet_name(list(wb.sheetnames), role=role)
        if chosen and chosen in wb.sheetnames:
            return wb[chosen]
    return wb.active


def _extract_ehf_json_df(file_obj_or_path) -> pd.DataFrame:
    """Didox / SoliqServis / Faktura.uz EHF JSON yoki oddiy JSON ro'yxatni DataFrame ga aylantiradi."""
    if isinstance(file_obj_or_path, (str, Path)):
        raw = json.loads(Path(file_obj_or_path).read_text(encoding="utf-8-sig"))
    else:
        content = file_obj_or_path.read()
        if isinstance(content, bytes):
            content = content.decode("utf-8-sig")
        raw = json.loads(content)

    # Standart O'zbekiston EHF JSON strukturasi: {"ProductList": {"Products": [...]}} yoki ro'yxat
    docs = raw if isinstance(raw, list) else [raw]
    rows: list[dict[str, str]] = []
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        doc_date = str(
            doc.get("FacturaDate")
            or doc.get("ContractDate")
            or doc.get("DocDate")
            or doc.get("date")
            or ""
        )
        prod_list = doc.get("ProductList") or {}
        products = (
            prod_list.get("Products")
            if isinstance(prod_list, dict)
            else None
        ) or doc.get("Products") or doc.get("products")
        if isinstance(products, list):
            for p in products:
                if not isinstance(p, dict):
                    continue
                marks_raw = p.get("Marks") or p.get("marks") or ""
                if isinstance(marks_raw, dict):
                    marks_list = marks_raw.get("Kiz") or marks_raw.get("NomUpak") or []
                    marks_str = "; ".join(str(m) for m in marks_list if m)
                elif isinstance(marks_raw, list):
                    marks_str = "; ".join(str(m) for m in marks_raw if m)
                else:
                    marks_str = str(marks_raw or "")
                rows.append(
                    {
                        "MXIK": str(p.get("CatalogCode") or p.get("mxik") or p.get("ikpu") or ""),
                        "Tovar nomi": str(p.get("Name") or p.get("CatalogName") or p.get("name") or ""),
                        "Birlik": str(p.get("MeasureName") or p.get("PackageName") or p.get("birligi") or "dona"),
                        "Soni": str(p.get("Count") or p.get("qty") or "0"),
                        "Narx": str(p.get("Summa") or p.get("Price") or p.get("narx") or "0"),
                        "Yetkazib berish qiymati (QQSsiz)": str(p.get("DeliverySum") or "0"),
                        "QQS summasi": str(p.get("VatSum") or "0"),
                        "Yetkazib berish qiymati (QQS bilan)": str(
                            p.get("DeliverySumWithVat") or p.get("DeliverySum") or "0"
                        ),
                        "Sana": doc_date,
                        "Markirovka": marks_str,
                    }
                )
        else:
            rows.append({str(k): "" if v is None else str(v) for k, v in doc.items()})

    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows, dtype=str).fillna("")
    df.columns = deduplicate_headers(df.columns)
    return df


def iter_file_chunks(
    file_path: Path,
    chunk_size: int = CHUNK_SIZE,
    role: str | None = None,
    sheet_name: str | None = None,
):
    """Katta Excel/CSV/EHF JSON fayllarni xotirani to'ldirmasdan bo'laklab (streaming) o'qiydi."""
    suffix = file_path.suffix.lower()
    if suffix == ".json":
        df = _extract_ehf_json_df(file_path)
        for start in range(0, max(len(df), 1), chunk_size):
            if len(df) == 0:
                return
            yield df.iloc[start : start + chunk_size]
        return
    if suffix == ".csv":
        for chunk in pd.read_csv(file_path, chunksize=chunk_size, dtype=str, keep_default_na=False):
            chunk.columns = deduplicate_headers(chunk.columns)
            yield chunk
        return

    if suffix == ".xls":
        with pd.ExcelFile(file_path, engine="xlrd") as xls:
            chosen = _select_sheet_name(list(xls.sheet_names), role=role, sheet_name=sheet_name) or 0
            df = xls.parse(sheet_name=chosen, dtype=str, keep_default_na=False)
        df.columns = deduplicate_headers(df.columns)
        for start in range(0, max(len(df), 1), chunk_size):
            yield df.iloc[start : start + chunk_size]
        return

    wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    try:
        ws = _select_worksheet(wb, role=role, sheet_name=sheet_name)
        rows_iter = ws.iter_rows(values_only=True)
        headers = None
        for row in rows_iter:
            if row and any(cell is not None and str(cell).strip() for cell in row):
                headers = deduplicate_headers(row)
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
        if suffix == ".json":
            df = _extract_ehf_json_df(file_obj_or_path)
            headers = list(df.columns)
            preview_df = df.head(max_rows) if max_rows > 0 else df.iloc[0:0]
            return {
                "headers": headers,
                "rows": preview_df.values.tolist() if max_rows > 0 else [],
                "sheets": [],
                "selected_sheet": "",
            }
        if suffix == ".csv":
            df = pd.read_csv(file_obj_or_path, nrows=max_rows, dtype=str, keep_default_na=False)
            headers = deduplicate_headers(df.columns)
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
            headers = deduplicate_headers(df.columns)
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
                    headers = deduplicate_headers(row)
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
