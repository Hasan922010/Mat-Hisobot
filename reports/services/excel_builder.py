"""Rasmiy Moddiy Hisobot, MXIK Jamlama va Markirovka Excel (.xlsx) eksport generatori."""

from __future__ import annotations

from io import BytesIO
from typing import Iterable

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .accounting import aggregate_by_mxik

_THIN_SIDE = Side(border_style="thin", color="CBD5E1")
_BORDER_THIN = Border(left=_THIN_SIDE, right=_THIN_SIDE, top=_THIN_SIDE, bottom=_THIN_SIDE)

_FONT_MAIN_TITLE = Font(name="Calibri", size=14, bold=True, color="1F2937")
_FONT_SUBTITLE = Font(name="Calibri", size=10, italic=True, color="4B5563")
_FONT_HEADER = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
_FONT_BOLD = Font(name="Calibri", size=10, bold=True, color="0F172A")
_FONT_REGULAR = Font(name="Calibri", size=10, color="1E293B")

_FILL_EMERALD = PatternFill(start_color="065F46", end_color="065F46", fill_type="solid")
_FILL_EMERALD_SUB = PatternFill(start_color="047857", end_color="047857", fill_type="solid")
_FILL_HEADER_BLUE = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
_FILL_SUBHEADER = PatternFill(start_color="334155", end_color="334155", fill_type="solid")
_FILL_TOTAL = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
_FILL_WARNING = PatternFill(start_color="FFEBEB", end_color="FFEBEB", fill_type="solid")

_ALIGN_CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
_ALIGN_LEFT = Alignment(horizontal="left", vertical="center", wrap_text=True)
_ALIGN_RIGHT = Alignment(horizontal="right", vertical="center")

_FMT_MONEY = "#,##0.00"
_FMT_QTY = "#,##0.###"


def _get(obj, key: str, default=0):
    return getattr(obj, key, default) if hasattr(obj, key) else obj.get(key, default)


def _safe_cell_text(val) -> str:
    """Excel Formula Injection (CWE-1236) himoyasi: =,+,-,@ bilan boshlanuvchi matnni zararsizlantiradi."""
    text = "" if val is None else str(val)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def _join_codes(codes: list[str] | None) -> str:
    if not codes:
        return ""
    joined = ", ".join(str(c) for c in codes)
    joined = joined[:32700] + "..." if len(joined) > 32700 else joined
    return _safe_cell_text(joined)


def _style_header_rows(ws, rows: tuple[int, ...], max_col: int, fill_top, fill_sub) -> None:
    for r in rows:
        ws.row_dimensions[r].height = 22
        for c in range(1, max_col + 1):
            cell = ws.cell(row=r, column=c)
            cell.font = _FONT_HEADER
            cell.fill = fill_top if r == rows[0] else fill_sub
            cell.alignment = _ALIGN_CENTER
            cell.border = _BORDER_THIN


def _write_moddiy_sheet(
    ws_mh,
    company_name: str,
    company_stir: str,
    year: int,
    period_label: str,
    items: Iterable,
) -> list[dict]:
    """1-varaq: Moddiy_Hisobot (11 ustun, emerald sarlavha). Yig'ilgan qatorlarni qaytaradi."""
    ws_mh.title = "Moddiy_Hisobot"
    ws_mh["A1"] = f"Moddiy Hisobot - {company_name}"
    ws_mh["A1"].font = _FONT_MAIN_TITLE
    ws_mh["A2"] = f"Davr: {year} ({period_label}) | STIR: {company_stir}"
    ws_mh["A2"].font = _FONT_SUBTITLE

    ws_mh.merge_cells("A4:A5")
    ws_mh["A4"] = "Mahsulot nomi"
    ws_mh.merge_cells("B4:B5")
    ws_mh["B4"] = "Birlik"
    ws_mh.merge_cells("C4:D4")
    ws_mh["C4"] = "Boshlang'ich qoldiq"
    ws_mh["C5"], ws_mh["D5"] = "Miqdor", "Summa"
    ws_mh.merge_cells("E4:F4")
    ws_mh["E4"] = "Kirim"
    ws_mh["E5"], ws_mh["F5"] = "Miqdor", "Summa"
    ws_mh.merge_cells("G4:H4")
    ws_mh["G4"] = "Chiqim"
    ws_mh["G5"], ws_mh["H5"] = "Miqdor", "Summa"
    ws_mh.merge_cells("I4:I5")
    ws_mh["I4"] = "O'rtacha narx"
    ws_mh.merge_cells("J4:K4")
    ws_mh["J4"] = "Oxirgi qoldiq"
    ws_mh["J5"], ws_mh["K5"] = "Miqdor", "Summa"

    _style_header_rows(ws_mh, (4, 5), 11, _FILL_EMERALD, _FILL_EMERALD_SUB)

    collected_items: list[dict] = []
    r_mh = 6
    for item in items:
        mxik_raw = str(_get(item, "tovar_id", "") or "").strip()
        name = str(_get(item, "tovar_nomi_kirill", ""))
        birlik = str(_get(item, "birligi", "dona") or "dona")
        bosh_q = float(_get(item, "bosh_qoldiq_soni", 0))
        kirim_q = float(_get(item, "kirim_soni", 0))
        chiqim_q = float(_get(item, "chiqim_soni", 0))
        narx = float(_get(item, "ortacha_narx", 0))

        row_dict = {
            "tovar_id": mxik_raw,
            "tovar_nomi_kirill": name,
            "birligi": birlik,
            "bosh_qoldiq_soni": _get(item, "bosh_qoldiq_soni", 0),
            "kirim_soni": _get(item, "kirim_soni", 0),
            "chiqim_soni": _get(item, "chiqim_soni", 0),
            "ortacha_narx": _get(item, "ortacha_narx", 0),
        }
        for sum_k in ("bosh_qoldiq_summa", "kirim_summa", "chiqim_summa"):
            val_s = _get(item, sum_k, None)
            if val_s is not None:
                row_dict[sum_k] = val_s
        collected_items.append(row_dict)

        bosh_sum_exact = row_dict.get("bosh_qoldiq_summa")
        kirim_sum_exact = row_dict.get("kirim_summa")
        is_sold_out = (bosh_q + kirim_q) > 0 and chiqim_q == (bosh_q + kirim_q)
        row_vals = [
            _safe_cell_text(name),
            _safe_cell_text(birlik),
            bosh_q,
            float(bosh_sum_exact) if bosh_sum_exact is not None else f"=C{r_mh}*I{r_mh}",
            kirim_q,
            float(kirim_sum_exact) if kirim_sum_exact is not None else f"=E{r_mh}*I{r_mh}",
            chiqim_q,
            f"=D{r_mh}+F{r_mh}" if is_sold_out else f"=G{r_mh}*I{r_mh}",
            narx,
            f"=C{r_mh}+E{r_mh}-G{r_mh}",
            f"=D{r_mh}+F{r_mh}-H{r_mh}",
        ]
        for c_idx, val in enumerate(row_vals, start=1):
            c = ws_mh.cell(row=r_mh, column=c_idx, value=val)
            c.font = _FONT_REGULAR
            c.border = _BORDER_THIN
            if c_idx <= 2:
                c.alignment = _ALIGN_LEFT if c_idx == 1 else _ALIGN_CENTER
            else:
                c.alignment = _ALIGN_RIGHT
                c.number_format = _FMT_MONEY if c_idx in (4, 6, 8, 9, 11) else _FMT_QTY

        r_mh += 1

    last_mh = r_mh - 1
    ws_mh.cell(row=r_mh, column=1, value="JAMI").alignment = _ALIGN_LEFT
    for c_idx in (4, 6, 8, 11):
        col_l = get_column_letter(c_idx)
        c = ws_mh.cell(
            row=r_mh,
            column=c_idx,
            value=f"=SUM({col_l}6:{col_l}{last_mh})" if last_mh >= 6 else 0,
        )
        c.alignment = _ALIGN_RIGHT
        c.number_format = _FMT_MONEY
    for c_idx in range(1, 12):
        c = ws_mh.cell(row=r_mh, column=c_idx)
        c.font = _FONT_BOLD
        c.fill = _FILL_TOTAL
        c.border = _BORDER_THIN

    # Netting Risk himoyasi: Musbat ombor aktivi va manfiy (kirimsiz sotuv) tafovutini alohida ajratish
    if last_mh >= 6:
        for offset, (label, formula, fill) in enumerate(
            (
                ("Jami haqiqiy ombor qoldig'i (Aktiv):", f'=SUMIF(K6:K{last_mh}, ">0")', _FILL_TOTAL),
                ("Jami kirimsiz sotuv (Manfiy tafovut):", f'=ABS(SUMIF(K6:K{last_mh}, "<0"))', _FILL_WARNING),
            ),
            start=1,
        ):
            rec_row = r_mh + offset
            ws_mh.merge_cells(f"A{rec_row}:J{rec_row}")
            ws_mh[f"A{rec_row}"] = label
            ws_mh[f"A{rec_row}"].alignment = _ALIGN_RIGHT
            val_cell = ws_mh.cell(row=rec_row, column=11, value=formula)
            val_cell.alignment = _ALIGN_RIGHT
            val_cell.number_format = _FMT_MONEY
            for c_idx in range(1, 12):
                cell = ws_mh.cell(row=rec_row, column=c_idx)
                cell.font = _FONT_BOLD
                cell.fill = fill
                cell.border = _BORDER_THIN

    for idx, w in enumerate([52, 12, 14, 18, 14, 18, 14, 18, 16, 14, 18], start=1):
        ws_mh.column_dimensions[get_column_letter(idx)].width = w

    return collected_items


def _write_mxik_sheet(
    wb,
    company_name: str,
    company_stir: str,
    year: int,
    period_label: str,
    mxik_summary: list[dict],
) -> None:
    """2-varaq: MXIK_Jamlama (13 ustun, MXIK bo'yicha jamlama)."""
    ws_mx = wb.create_sheet("MXIK_Jamlama")
    ws_mx["A1"] = f"MXIK (IKPU) bo'yicha Tovar va Moddiy Qoldiqlar Jamlamasi - {company_name}"
    ws_mx["A1"].font = _FONT_MAIN_TITLE
    ws_mx["A2"] = f"Davr: {year} ({period_label}) | STIR: {company_stir}"
    ws_mx["A2"].font = _FONT_SUBTITLE

    for col_ref, title in (
        ("A4:A5", "№"),
        ("B4:B5", "MXIK (IKPU) Kodi"),
        ("C4:C5", "Mahsulotlar toifasi / Namunasi"),
        ("D4:D5", "Birligi"),
        ("E4:E5", "Tovarlar turlari soni"),
    ):
        ws_mx.merge_cells(col_ref)
        ws_mx[col_ref.split(":")[0]] = title

    for col_ref, title, c1, c2 in (
        ("F4:G4", "Boshlang'ich qoldiq", "F5", "G5"),
        ("H4:I4", "Davr kirimi", "H5", "I5"),
        ("J4:K4", "Davr chiqimi", "J5", "K5"),
        ("L4:M4", "Yakuniy qoldiq", "L5", "M5"),
    ):
        ws_mx.merge_cells(col_ref)
        ws_mx[col_ref.split(":")[0]] = title
        ws_mx[c1] = "Tovarlar soni"
        ws_mx[c2] = "Summasi (so'm)"

    _style_header_rows(ws_mx, (4, 5), 13, _FILL_EMERALD, _FILL_EMERALD_SUB)

    r_mx = 6
    for idx_num, grp in enumerate(mxik_summary, start=1):
        vals = [
            idx_num,
            _safe_cell_text(grp["tovar_id"] or "-"),
            _safe_cell_text(grp["tovar_nomi_kirill"]),
            _safe_cell_text(grp["birligi"]),
            grp["types_count"],
            float(grp["bosh_qoldiq_soni"]),
            float(grp["bosh_qoldiq_summa"]),
            float(grp["kirim_soni"]),
            float(grp["kirim_summa"]),
            float(grp["chiqim_soni"]),
            float(grp["chiqim_summa"]),
            f"=F{r_mx}+H{r_mx}-J{r_mx}",
            f"=G{r_mx}+I{r_mx}-K{r_mx}",
        ]
        for c_idx, val in enumerate(vals, start=1):
            c = ws_mx.cell(row=r_mx, column=c_idx, value=val)
            c.font = _FONT_REGULAR
            c.border = _BORDER_THIN
            if c_idx in (1, 4):
                c.alignment = _ALIGN_CENTER
            elif c_idx in (2, 3):
                c.alignment = _ALIGN_LEFT
            else:
                c.alignment = _ALIGN_RIGHT
                c.number_format = _FMT_MONEY if c_idx in (7, 9, 11, 13) else _FMT_QTY
        r_mx += 1

    last_mx = r_mx - 1
    ws_mx.merge_cells(f"A{r_mx}:D{r_mx}")
    ws_mx[f"A{r_mx}"] = "JAMI:"
    ws_mx[f"A{r_mx}"].alignment = _ALIGN_LEFT
    for c_idx in range(5, 14):
        col_l = get_column_letter(c_idx)
        c = ws_mx.cell(
            row=r_mx,
            column=c_idx,
            value=f"=SUM({col_l}6:{col_l}{last_mx})" if last_mx >= 6 else 0,
        )
        c.alignment = _ALIGN_RIGHT
        c.number_format = _FMT_MONEY if c_idx in (7, 9, 11, 13) else _FMT_QTY
    for c_idx in range(1, 14):
        c = ws_mx.cell(row=r_mx, column=c_idx)
        c.font = _FONT_BOLD
        c.fill = _FILL_TOTAL
        c.border = _BORDER_THIN

    for idx, w in enumerate([6, 22, 38, 10, 18, 16, 20, 16, 20, 16, 20, 16, 22], start=1):
        ws_mx.column_dimensions[get_column_letter(idx)].width = w


def _write_shortage_sheet(
    wb,
    company_name: str,
    company_stir: str,
    year: int,
    mxik_summary: list[dict],
) -> None:
    """3-varaq: Kirimsiz_Sotuv_Tahlili (MXIK bo'yicha jamlangan; MXIK bo'sh bo'lsa Tovar nomi bo'yicha)."""
    ws1 = wb.create_sheet("Kirimsiz_Sotuv_Tahlili")
    ws1.merge_cells("A1:M1")
    ws1["A1"] = (
        f'"{company_name}" (STIR: {company_stir}) MCHJ tomonidan '
        f"{year} yil davomida Kirimsiz sotilgan tovarlar taxlili"
    )
    ws1["A1"].font = _FONT_MAIN_TITLE
    ws1["A1"].alignment = _ALIGN_CENTER
    ws1.row_dimensions[1].height = 28

    ws1.merge_cells("A2:A3")
    ws1["A2"] = "MXIK"
    ws1.merge_cells("B2:B3")
    ws1["B2"] = "Tovar Nomi"
    ws1.merge_cells("C2:D2")
    ws1["C2"] = f"{year} yil 1-yanvar"
    ws1["C3"], ws1["D3"] = "Soni", "Qoldiq"
    ws1.merge_cells("E2:H2")
    ws1["E2"] = f"{year}"
    ws1["E3"], ws1["F3"], ws1["G3"], ws1["H3"] = "Soni", "Kirim", "Soni", "Chiqim"
    ws1.merge_cells("I2:I3")
    ws1["I2"] = "O'rtacha bir donasini narxi"
    ws1.merge_cells("J2:M2")
    ws1["J2"] = "Farqi"
    ws1["J3"], ws1["K3"], ws1["L3"], ws1["M3"] = "Soni", "Qoldiq", "Soni", "Ortiqcha"

    _style_header_rows(ws1, (2, 3), 13, _FILL_HEADER_BLUE, _FILL_SUBHEADER)

    shortage_items = [
        {
            "tovar_id": g["tovar_id"],
            "tovar_nomi_kirill": g["tovar_nomi_kirill"],
            "bosh_qoldiq_soni": float(g["bosh_qoldiq_soni"]),
            "kirim_soni": float(g["kirim_soni"]),
            "chiqim_soni": float(g["chiqim_soni"]),
            "ortacha_narx": float(g["ortacha_narx"]),
        }
        for g in mxik_summary
        if g["farq_ortiqcha_soni"] > 0
    ]

    row_num = 4
    for item in shortage_items:
        row_values = [
            _safe_cell_text(item["tovar_id"]),
            _safe_cell_text(item["tovar_nomi_kirill"]),
            item["bosh_qoldiq_soni"],
            f"=C{row_num}*I{row_num}",
            item["kirim_soni"],
            f"=E{row_num}*I{row_num}",
            item["chiqim_soni"],
            f"=G{row_num}*I{row_num}",
            item["ortacha_narx"],
            f"=MAX(C{row_num}+E{row_num}-G{row_num}, 0)",
            f"=J{row_num}*I{row_num}",
            f"=MAX(G{row_num}-(C{row_num}+E{row_num}), 0)",
            f"=L{row_num}*I{row_num}",
        ]
        for col_idx, val in enumerate(row_values, start=1):
            c = ws1.cell(row=row_num, column=col_idx, value=val)
            c.font = _FONT_REGULAR
            c.border = _BORDER_THIN
            if col_idx in (1, 2):
                c.alignment = _ALIGN_LEFT
            else:
                c.alignment = _ALIGN_RIGHT
                c.number_format = _FMT_MONEY if col_idx in (4, 6, 8, 9, 11, 13) else _FMT_QTY
        row_num += 1

    last_data_row = row_num - 1
    jami_row = row_num
    ws1.cell(row=jami_row, column=1, value="").alignment = _ALIGN_LEFT
    ws1.cell(row=jami_row, column=2, value="JAMI").alignment = _ALIGN_LEFT
    for col_idx in range(3, 14):
        col_letter = get_column_letter(col_idx)
        formula = f"=SUM({col_letter}4:{col_letter}{last_data_row})" if last_data_row >= 4 else 0
        c = ws1.cell(row=jami_row, column=col_idx, value=formula)
        c.alignment = _ALIGN_RIGHT
        c.number_format = _FMT_MONEY if col_idx in (4, 6, 8, 9, 11, 13) else _FMT_QTY

    for col_idx in range(1, 14):
        c = ws1.cell(row=jami_row, column=col_idx)
        c.font = _FONT_BOLD
        c.fill = _FILL_TOTAL
        c.border = _BORDER_THIN

    for idx, w in enumerate([20, 42, 12, 16, 12, 16, 12, 16, 18, 12, 16, 12, 16], start=1):
        ws1.column_dimensions[get_column_letter(idx)].width = w


def _write_marking_sheets(wb, marking_records: Iterable) -> None:
    """4-varaq (Markirovka_Materiallar) va 5-varaq (Markirovka_Kamchiliklari)."""
    ws2 = wb.create_sheet("Markirovka_Materiallar")
    headers_2 = [
        "MXIK / Tovar ID",
        "Tovar Nomi",
        "Yil boshi markirovka soni",
        "Yil boshi markirovka kodlari",
        "Kirim tovar soni",
        "Kirim markirovka soni",
        "Kirim markirovka kodlari",
        "Chiqim tovar soni",
        "Chiqim markirovka soni",
        "Chiqim markirovka kodlari",
        "Qoldiq markirovka soni",
        "Omborda qolgan markirovka kodlari",
    ]
    ws2.append(headers_2)
    _style_header_rows(ws2, (1,), len(headers_2), _FILL_HEADER_BLUE, _FILL_HEADER_BLUE)

    discrepancy_rows = []
    for r_idx, rec in enumerate(marking_records, start=2):
        if _get(rec, "has_discrepancy", False):
            discrepancy_rows.append(rec)

        vals = [
            _safe_cell_text(_get(rec, "tovar_id", "")),
            _safe_cell_text(_get(rec, "tovar_nomi_kirill", "")),
            int(_get(rec, "bosh_markirovka_soni", 0)),
            _join_codes(_get(rec, "bosh_markirovkalar", [])),
            float(_get(rec, "kirim_tovar_soni", 0)),
            int(_get(rec, "kirim_markirovka_soni", 0)),
            _join_codes(_get(rec, "kirim_markirovkalar", [])),
            float(_get(rec, "chiqim_tovar_soni", 0)),
            int(_get(rec, "chiqim_markirovka_soni", 0)),
            _join_codes(_get(rec, "chiqim_markirovkalar", [])),
            int(_get(rec, "qoldiq_markirovka_soni", 0)),
            _join_codes(_get(rec, "qoldiq_markirovkalar", [])),
        ]
        for col_idx, val in enumerate(vals, start=1):
            c = ws2.cell(row=r_idx, column=col_idx, value=val)
            c.font = _FONT_REGULAR
            c.border = _BORDER_THIN
            c.alignment = _ALIGN_RIGHT if col_idx in (3, 5, 6, 8, 9, 11) else _ALIGN_LEFT

    for idx in range(1, len(headers_2) + 1):
        ws2.column_dimensions[get_column_letter(idx)].width = 24 if idx in (2, 4, 7, 10, 12) else 16

    ws3 = wb.create_sheet("Markirovka_Kamchiliklari")
    headers_3 = [
        "MXIK / Tovar ID",
        "Tovar Nomi",
        "Kirim tovar soni",
        "Kirim markirovka soni",
        "Kirim farqi",
        "Chiqim tovar soni",
        "Chiqim markirovka soni",
        "Chiqim farqi",
        "Noma'lum sotilgan markirovkalar",
        "Kamchilik sababi",
    ]
    ws3.append(headers_3)
    _style_header_rows(ws3, (1,), len(headers_3), _FILL_HEADER_BLUE, _FILL_HEADER_BLUE)

    for r_idx, rec in enumerate(discrepancy_rows, start=2):
        vals = [
            _safe_cell_text(_get(rec, "tovar_id", "")),
            _safe_cell_text(_get(rec, "tovar_nomi_kirill", "")),
            float(_get(rec, "kirim_tovar_soni", 0)),
            int(_get(rec, "kirim_markirovka_soni", 0)),
            float(_get(rec, "kirim_farqi", 0)),
            float(_get(rec, "chiqim_tovar_soni", 0)),
            int(_get(rec, "chiqim_markirovka_soni", 0)),
            float(_get(rec, "chiqim_farqi", 0)),
            _join_codes(_get(rec, "noma_lum_chiqim_markirovkalar", [])),
            _safe_cell_text(_get(rec, "kamchilik_sababi", "")),
        ]
        for col_idx, val in enumerate(vals, start=1):
            c = ws3.cell(row=r_idx, column=col_idx, value=val)
            c.font = _FONT_REGULAR
            c.fill = _FILL_WARNING
            c.border = _BORDER_THIN
            c.alignment = _ALIGN_RIGHT if col_idx in (3, 4, 5, 6, 7, 8) else _ALIGN_LEFT

    for idx in range(1, len(headers_3) + 1):
        ws3.column_dimensions[get_column_letter(idx)].width = 36 if idx in (2, 9, 10) else 16


def _write_reconciliation_sheet(wb, company_name: str, reconciliation: dict) -> None:
    """6-varaq (ixtiyoriy): Nazorat_Tekshiruvi (Reconciliation)."""
    ws_rec = wb.create_sheet("Nazorat_Tekshiruvi")
    ws_rec["A1"] = f"Avtomatik Nazorat va Solishtirish (Reconciliation) - {company_name}"
    ws_rec["A1"].font = _FONT_MAIN_TITLE
    ws_rec["A2"] = f"Holat: {reconciliation.get('status', '')} | Chegara: < {reconciliation.get('tolerance', '0.01')} so'm"
    ws_rec["A2"].font = _FONT_BOLD

    rec_headers = ["Ko'rsatkich", "Raw Excel", "Import (Ledger)", "Hisobot", "Tafovut"]
    ws_rec.append([])
    ws_rec.append(rec_headers)
    _style_header_rows(ws_rec, (4,), len(rec_headers), _FILL_EMERALD, _FILL_EMERALD_SUB)

    t = reconciliation["totals"]
    rec_rows = [
        ("Boshlang'ich qoldiq summasi", t.get("raw_bosh_summa", "0.00"), t.get("imported_bosh_summa", "0.00"), t.get("report_bosh_summa", "0.00"), t.get("bosh_diff", "0.00")),
        ("Kirim summasi", t.get("raw_kirim_summa", "0.00"), t.get("imported_kirim_summa", "0.00"), t.get("report_kirim_summa", "0.00"), t.get("kirim_diff", "0.00")),
        ("Chiqim miqdori", t.get("raw_chiqim_qty", "0.000"), t.get("imported_chiqim_qty", "0.000"), t.get("report_chiqim_qty", "0.000"), t.get("chiqim_qty_diff", "0.000")),
        ("Chiqim (Sotuv tushumi vs Tannarx = Yalpi foyda)", t.get("raw_chiqim_summa", "0.00"), t.get("raw_chiqim_summa", "0.00"), t.get("report_chiqim_summa", "0.00"), t.get("gross_margin", "0.00")),
        ("Balans tenglamasi farqi", "-", "-", "-", t.get("balance_diff", "0.00")),
    ]
    for r_i, row_data in enumerate(rec_rows, start=5):
        for c_i, val in enumerate(row_data, start=1):
            c = ws_rec.cell(row=r_i, column=c_i, value=_safe_cell_text(val))
            c.font = _FONT_REGULAR
            c.border = _BORDER_THIN
            c.alignment = _ALIGN_LEFT if c_i == 1 else _ALIGN_RIGHT

    iss = reconciliation.get("issues", {})
    ws_rec.cell(row=11, column=1, value="Muammolar xulosasi").font = _FONT_BOLD
    for offset, (lbl, cnt) in enumerate(
        (
            ("Xaritaga biriktirilmagan / MXIK yo'q (Unmapped)", iss.get("unmapped_count", 0)),
            ("Dublikat qatorlar", iss.get("duplicate_count", 0)),
            ("Sana oralig'idan tashqari", iss.get("out_of_period_count", 0)),
            ("Format / manfiy qiymat xatolari", iss.get("format_error_count", 0)),
            ("Yaxlitlash / QQS tafovutlari", iss.get("rounding_vat_count", 0)),
        ),
        start=12,
    ):
        ws_rec.cell(row=offset, column=1, value=lbl).border = _BORDER_THIN
        ws_rec.cell(row=offset, column=2, value=int(cnt)).border = _BORDER_THIN

    for idx, w in enumerate([44, 20, 20, 20, 18], start=1):
        ws_rec.column_dimensions[get_column_letter(idx)].width = w


LARGE_EXPORT_THRESHOLD = 10_000


def _build_large_workbook(
    company_name: str,
    company_stir: str,
    year: int,
    items: Iterable,
    marking_records: Iterable,
    period_label: str = "Yillik",
    output_file=None,
    reconciliation: dict | None = None,
):
    """10 000+ qatorli yirik hisobotlar uchun xotira-tejamkor (write_only=True) streaming eksport."""
    wb = openpyxl.Workbook(write_only=True)

    ws_mh = wb.create_sheet("Moddiy_Hisobot")
    ws_mh.append([f"Moddiy Hisobot - {company_name}"])
    ws_mh.append([f"Davr: {year} ({period_label}) | STIR: {company_stir}"])
    ws_mh.append([
        "Mahsulot nomi", "Birlik", "Bosh. miqdor", "Bosh. summa",
        "Kirim miqdor", "Kirim summa", "Chiqim miqdor", "Chiqim summa",
        "O'rtacha narx", "Oxirgi miqdor", "Oxirgi summa",
    ])
    collected: list[dict] = []
    for item in items:
        mxik_raw = str(_get(item, "tovar_id", "") or "").strip()
        name = str(_get(item, "tovar_nomi_kirill", ""))
        birlik = str(_get(item, "birligi", "dona") or "dona")
        bosh_q = float(_get(item, "bosh_qoldiq_soni", 0))
        bosh_s = float(_get(item, "bosh_qoldiq_summa", 0))
        kirim_q = float(_get(item, "kirim_soni", 0))
        kirim_s = float(_get(item, "kirim_summa", 0))
        chiqim_q = float(_get(item, "chiqim_soni", 0))
        chiqim_s = float(_get(item, "chiqim_summa", 0))
        narx = float(_get(item, "ortacha_narx", 0))
        ws_mh.append([
            _safe_cell_text(name), _safe_cell_text(birlik),
            bosh_q, bosh_s, kirim_q, kirim_s, chiqim_q, chiqim_s,
            narx, bosh_q + kirim_q - chiqim_q, bosh_s + kirim_s - chiqim_s,
        ])
        collected.append({
            "tovar_id": mxik_raw,
            "tovar_nomi_kirill": name,
            "birligi": birlik,
            "bosh_qoldiq_soni": _get(item, "bosh_qoldiq_soni", 0),
            "bosh_qoldiq_summa": _get(item, "bosh_qoldiq_summa", 0),
            "kirim_soni": _get(item, "kirim_soni", 0),
            "kirim_summa": _get(item, "kirim_summa", 0),
            "chiqim_soni": _get(item, "chiqim_soni", 0),
            "chiqim_summa": _get(item, "chiqim_summa", 0),
            "ortacha_narx": _get(item, "ortacha_narx", 0),
        })

    mxik_summary = aggregate_by_mxik(collected)
    ws_mx = wb.create_sheet("MXIK_Jamlama")
    ws_mx.append([
        "№", "MXIK", "Mahsulotlar toifasi", "Birligi", "Turlar soni",
        "Bosh. soni", "Bosh. summa", "Kirim soni", "Kirim summa",
        "Chiqim soni", "Chiqim summa", "Oxirgi soni", "Oxirgi summa",
    ])
    for idx_num, g in enumerate(mxik_summary, start=1):
        ws_mx.append([
            idx_num, _safe_cell_text(g["tovar_id"] or "-"), _safe_cell_text(g["tovar_nomi_kirill"]),
            _safe_cell_text(g["birligi"]), g["types_count"],
            float(g["bosh_qoldiq_soni"]), float(g["bosh_qoldiq_summa"]),
            float(g["kirim_soni"]), float(g["kirim_summa"]),
            float(g["chiqim_soni"]), float(g["chiqim_summa"]),
            float(g["bosh_qoldiq_soni"] + g["kirim_soni"] - g["chiqim_soni"]),
            float(g["bosh_qoldiq_summa"] + g["kirim_summa"] - g["chiqim_summa"]),
        ])

    ws_sh = wb.create_sheet("Kirimsiz_Sotuv_Tahlili")
    ws_sh.append(["MXIK", "Tovar Nomi", "Bosh. soni", "Kirim soni", "Chiqim soni", "O'rtacha narx", "Ortiqcha soni", "Ortiqcha summa"])
    for g in mxik_summary:
        if g["farq_ortiqcha_soni"] > 0:
            ws_sh.append([
                _safe_cell_text(g["tovar_id"]), _safe_cell_text(g["tovar_nomi_kirill"]),
                float(g["bosh_qoldiq_soni"]), float(g["kirim_soni"]), float(g["chiqim_soni"]),
                float(g["ortacha_narx"]), float(g["farq_ortiqcha_soni"]), float(g["farq_ortiqcha_summa"]),
            ])

    ws_m = wb.create_sheet("Markirovka_Materiallar")
    ws_m.append(["MXIK", "Tovar Nomi", "Bosh soni", "Kirim soni", "Chiqim soni", "Qoldiq soni", "Ombordagi kodlar"])
    ws_md = wb.create_sheet("Markirovka_Kamchiliklari")
    ws_md.append(["MXIK", "Tovar Nomi", "Kirim farqi", "Chiqim farqi", "Noma'lum kodlar", "Kamchilik sababi"])
    for rec in marking_records:
        ws_m.append([
            _safe_cell_text(_get(rec, "tovar_id", "")), _safe_cell_text(_get(rec, "tovar_nomi_kirill", "")),
            int(_get(rec, "bosh_markirovka_soni", 0)), int(_get(rec, "kirim_markirovka_soni", 0)),
            int(_get(rec, "chiqim_markirovka_soni", 0)), int(_get(rec, "qoldiq_markirovka_soni", 0)),
            _join_codes(_get(rec, "qoldiq_markirovkalar", [])),
        ])
        if _get(rec, "has_discrepancy", False):
            ws_md.append([
                _safe_cell_text(_get(rec, "tovar_id", "")), _safe_cell_text(_get(rec, "tovar_nomi_kirill", "")),
                float(_get(rec, "kirim_farqi", 0)), float(_get(rec, "chiqim_farqi", 0)),
                _join_codes(_get(rec, "noma_lum_chiqim_markirovkalar", [])),
                _safe_cell_text(_get(rec, "kamchilik_sababi", "")),
            ])

    if reconciliation and reconciliation.get("totals"):
        ws_r = wb.create_sheet("Nazorat_Tekshiruvi")
        ws_r.append(["Holat", reconciliation.get("status", "")])
        for k, v in reconciliation["totals"].items():
            ws_r.append([k, _safe_cell_text(v)])

    output = output_file if output_file is not None else BytesIO()
    wb.save(output)
    output.seek(0)
    return output


def build_report_workbook(
    company_name: str,
    company_stir: str,
    year: int,
    items: Iterable,
    marking_records: Iterable,
    period_label: str = "Yillik",
    output_file=None,
    reconciliation: dict | None = None,
    use_write_only: bool = False,
):
    """
    Shablonga mos ko'p varaqli .xlsx hisobot yaratadi:
      1. Moddiy_Hisobot (11 ustun, emerald sarlavha)
      2. MXIK_Jamlama (13 ustun, MXIK bo'yicha jamlama)
      3. Kirimsiz_Sotuv_Tahlili (Kirimsiz sotuvlar tahlili)
      4. Markirovka_Materiallar
      5. Markirovka_Kamchiliklari
      6. Nazorat_Tekshiruvi (reconciliation mavjud bo'lsa)
    """
    if use_write_only:
        return _build_large_workbook(
            company_name=company_name,
            company_stir=company_stir,
            year=year,
            items=items,
            marking_records=marking_records,
            period_label=period_label,
            output_file=output_file,
            reconciliation=reconciliation,
        )
    wb = openpyxl.Workbook()

    collected_items = _write_moddiy_sheet(wb.active, company_name, company_stir, year, period_label, items)
    mxik_summary = aggregate_by_mxik(collected_items)
    _write_mxik_sheet(wb, company_name, company_stir, year, period_label, mxik_summary)
    _write_shortage_sheet(wb, company_name, company_stir, year, mxik_summary)
    _write_marking_sheets(wb, marking_records)
    if reconciliation and reconciliation.get("totals"):
        _write_reconciliation_sheet(wb, company_name, reconciliation)

    output = output_file if output_file is not None else BytesIO()
    wb.save(output)
    output.seek(0)
    return output
