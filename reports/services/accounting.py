"""Buxgalteriya hisobi (100% Decimal AVECO, Ichki_SKU, MXIK jamlama va Reconciliation)."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import pandas as pd

MAX_ISSUE_SAMPLES = 100
RECONCILIATION_TOLERANCE = Decimal("0.01")
_Q2 = Decimal("0.01")
_Q3 = Decimal("0.001")
_ZERO = Decimal("0")
_ZERO2 = Decimal("0.00")
_ZERO3 = Decimal("0.000")

_NON_NUM_RE = re.compile(r"[^\d.\-]")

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


def parse_doc_date(val) -> dt.date | None:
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


def parse_decimal_checked(value, places: int = 2) -> tuple[Decimal, bool]:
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


def clean_decimal(value, places: int = 2) -> Decimal:
    """Decimal Guard: nuqtani (.) saqlaydi, vergulni (,) nuqtaga o'giradi va aniq Decimal qaytaradi."""
    return parse_decimal_checked(value, places=places)[0]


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


def new_recon_state() -> dict:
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


def record_recon_issue(recon: dict, count_key: str, list_key: str, entry: dict) -> None:
    recon[count_key] += 1
    if len(recon[list_key]) < MAX_ISSUE_SAMPLES:
        recon[list_key].append(entry)


def build_reconciliation_report(recon: dict, items: list[dict]) -> dict:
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
