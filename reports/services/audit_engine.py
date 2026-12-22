"""Oqimli Svod, Ledger, Reconciliation va Markirovka audit orkestratori (100% Decimal)."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Callable

from .accounting import (  # noqa: F401 - qayta eksport (mavjud chaqiruvchilar uchun)
    RECONCILIATION_TOLERANCE,
    _Q2,
    _ZERO2,
    _ZERO3,
    aggregate_by_mxik,
    build_reconciliation_report,
    calculate_aveco_line,
    clean_decimal,
    make_internal_sku,
    new_recon_state,
    normalize_unit_key,
    parse_decimal_checked,
    parse_doc_date,
    record_recon_issue,
)
from .file_reader import (  # noqa: F401 - qayta eksport (mavjud chaqiruvchilar uchun)
    CHUNK_SIZE,
    HEADER_ALIASES,
    check_files_compatibility,
    extract_mxik_code,
    get_series,
    iter_file_chunks,
    map_headers,
    read_file_headers,
    read_file_preview,
)
from .fuzzy_matcher import canonical_name_key, deduplicate_names
from .marking_engine import audit_marking_record, parse_marking_codes

MAX_LEDGER_ROWS = 50_000


def _compute_row_sums(
    mode: str,
    use_summa_col: bool,
    b_q: Decimal,
    k_q: Decimal,
    c_q: Decimal,
    s_val: Decimal,
    p_val: Decimal,
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """Bitta qator uchun hujjat bo'yicha aniq Decimal (bosh_s, kirim_s, chiqim_s, unit_price) qaytaradi."""
    b_sum = k_sum = c_sum = _ZERO2
    unit_price = p_val

    if mode == "bosh":
        if use_summa_col:
            b_sum = s_val
            unit_price = (b_sum / b_q).quantize(_Q2, rounding=ROUND_HALF_UP) if b_q > 0 else _ZERO2
        elif p_val > 0:
            b_sum = (b_q * p_val).quantize(_Q2, rounding=ROUND_HALF_UP)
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
            unit_price = (s_val / total_in_q).quantize(_Q2, rounding=ROUND_HALF_UP) if total_in_q > 0 else _ZERO2
        elif p_val > 0:
            b_sum = (b_q * p_val).quantize(_Q2, rounding=ROUND_HALF_UP)
            k_sum = (k_q * p_val).quantize(_Q2, rounding=ROUND_HALF_UP)
    elif mode == "chiqim":
        if use_summa_col:
            c_sum = s_val
            unit_price = (c_sum / c_q).quantize(_Q2, rounding=ROUND_HALF_UP) if c_q > 0 else _ZERO2
        elif p_val > 0:
            c_sum = (c_q * p_val).quantize(_Q2, rounding=ROUND_HALF_UP)
    else:  # combined
        if use_summa_col:
            if k_q > 0:
                k_sum = s_val
                unit_price = (s_val / k_q).quantize(_Q2, rounding=ROUND_HALF_UP)
                b_sum = (b_q * unit_price).quantize(_Q2, rounding=ROUND_HALF_UP) if b_q > 0 else _ZERO2
            elif b_q > 0:
                b_sum = s_val
                unit_price = (s_val / b_q).quantize(_Q2, rounding=ROUND_HALF_UP)
            elif c_q > 0:
                c_sum = s_val
                unit_price = (s_val / c_q).quantize(_Q2, rounding=ROUND_HALF_UP)
        elif p_val > 0:
            b_sum = (b_q * p_val).quantize(_Q2, rounding=ROUND_HALF_UP)
            k_sum = (k_q * p_val).quantize(_Q2, rounding=ROUND_HALF_UP)
            c_sum = (c_q * p_val).quantize(_Q2, rounding=ROUND_HALF_UP)

    return b_sum, k_sum, c_sum, unit_price


def _append_ledger_row(
    ledger_entries: list[dict],
    mode: str,
    raw_key: tuple[str, str, str],
    tid: str,
    source_name: str,
    row_num: int,
    doc_dt,
    clean_name: str,
    birlik: str,
    b_q: Decimal,
    b_sum: Decimal,
    k_q: Decimal,
    k_sum: Decimal,
    c_q: Decimal,
    c_sum: Decimal,
    unit_price: Decimal,
    vat_val: Decimal,
) -> None:
    # shortcut: >50k qatorli yuklamada RAM/DB oshmasligi uchun ledger qatorlari MAX_LEDGER_ROWS bilan cheklanadi; 100k+ ledger uchun streaming COPY ga o'tilsin
    if len(ledger_entries) >= MAX_LEDGER_ROWS:
        return
    base = {
        "_raw_key": raw_key,
        "mxik": tid[:100],
        "source_file": source_name,
        "row_number": row_num,
        "doc_date": doc_dt,
        "tovar_nomi_kirill": clean_name[:500],
        "birligi": birlik[:30],
        "unit_price": unit_price,
        "vat_amount": vat_val,
    }
    if mode == "combined":
        for etype, eqty, esum in (("BOSH", b_q, b_sum), ("KIRIM", k_q, k_sum), ("CHIQIM", c_q, c_sum)):
            if eqty != 0 or esum != 0:
                ledger_entries.append({**base, "entry_type": etype, "qty": eqty, "total_summa": esum})
    else:
        etype = {"bosh": "BOSH", "kirim": "KIRIM", "chiqim": "CHIQIM"}[mode]
        eqty = b_q if mode == "bosh" else (k_q if mode == "kirim" else c_q)
        esum = b_sum if mode == "bosh" else (k_sum if mode == "kirim" else c_sum)
        ledger_entries.append({**base, "entry_type": etype, "qty": eqty, "total_summa": esum})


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
    """Faylni oqimli o'qib, 100% Decimal aniqlikda raw_groups, ledger_entries va reconciliation yig'adi."""
    has_marking_cols = False
    header_map: dict[str, str] | None = None
    role = mode if mode in ("bosh", "kirim", "chiqim") else None
    source_name = path.name[:255]
    row_offset = 2

    for chunk_idx, raw_df in enumerate(iter_file_chunks(path, role=role, sheet_name=sheet_name)):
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
        raw_names = get_series(raw_df, header_map["tovar_nomi"]).fillna("").astype(str).str.strip().tolist()

        if "tovar_id" in header_map:
            raw_ids_s = get_series(raw_df, header_map["tovar_id"]).fillna("").astype(str).str.strip()
            id_map = {val: extract_mxik_code(val) for val in raw_ids_s.unique()}
            tids = raw_ids_s.map(id_map).tolist()
        else:
            tids = [""] * n_rows

        birlik_list = (
            get_series(raw_df, header_map["birligi"]).fillna("dona").astype(str).str.strip().tolist()
            if "birligi" in header_map
            else ["dona"] * n_rows
        )

        if mode == "bosh":
            b_col = header_map.get("bosh_qoldiq_soni") or header_map.get("quantity") or header_map.get("kirim_soni")
            raw_bosh, raw_kirim, raw_chiqim = (get_series(raw_df, b_col).tolist() if b_col else None), None, None
        elif mode == "kirim":
            k_col = header_map.get("kirim_soni") or header_map.get("quantity")
            raw_bosh = get_series(raw_df, header_map["bosh_qoldiq_soni"]).tolist() if "bosh_qoldiq_soni" in header_map else None
            raw_kirim, raw_chiqim = (get_series(raw_df, k_col).tolist() if k_col else None), None
        elif mode == "chiqim":
            c_col = header_map.get("chiqim_soni") or header_map.get("quantity")
            raw_bosh, raw_kirim, raw_chiqim = None, None, (get_series(raw_df, c_col).tolist() if c_col else None)
        else:
            raw_bosh = get_series(raw_df, header_map["bosh_qoldiq_soni"]).tolist() if "bosh_qoldiq_soni" in header_map else None
            raw_kirim = get_series(raw_df, header_map["kirim_soni"]).tolist() if "kirim_soni" in header_map else None
            raw_chiqim = get_series(raw_df, header_map["chiqim_soni"]).tolist() if "chiqim_soni" in header_map else None

        use_summa_col = "summa" in header_map and (
            (explicit_map and "summa" in explicit_map) or "ortacha_narx" not in header_map
        )
        raw_summa = get_series(raw_df, header_map["summa"]).tolist() if "summa" in header_map else None
        raw_price = get_series(raw_df, header_map["ortacha_narx"]).tolist() if "ortacha_narx" in header_map else None
        raw_vat = get_series(raw_df, header_map["vat_amount"]).tolist() if "vat_amount" in header_map else None
        raw_date = get_series(raw_df, header_map["doc_date"]).tolist() if "doc_date" in header_map else None

        bosh_m_vals = kirim_m_vals = chiqim_m_vals = None
        if has_marking_cols:
            if mode == "bosh":
                b_m_col, k_m_col, c_m_col = header_map.get("bosh_markirovka") or header_map.get("markirovka"), None, None
            else:
                b_m_col = header_map.get("bosh_markirovka") if mode != "chiqim" else None
                k_m_col = (header_map.get("kirim_markirovka") or header_map.get("markirovka")) if mode in ("combined", "kirim") else None
                c_m_col = (
                    header_map.get("chiqim_markirovka") or (header_map.get("markirovka") if mode == "chiqim" else None)
                ) if mode in ("combined", "chiqim") else None
            bosh_m_vals = get_series(raw_df, b_m_col).tolist() if b_m_col else None
            kirim_m_vals = get_series(raw_df, k_m_col).tolist() if k_m_col else None
            chiqim_m_vals = get_series(raw_df, c_m_col).tolist() if c_m_col else None

        name_cache: dict[str, str] = {}
        dec2_cache: dict[object, tuple[Decimal, bool]] = {}
        dec3_cache: dict[object, tuple[Decimal, bool]] = {}

        def _d2(v) -> tuple[Decimal, bool]:
            res = dec2_cache.get(v)
            if res is None:
                res = parse_decimal_checked(v, places=2)
                if len(dec2_cache) < 50_000:
                    dec2_cache[v] = res
            return res

        def _d3(v) -> tuple[Decimal, bool]:
            res = dec3_cache.get(v)
            if res is None:
                res = parse_decimal_checked(v, places=3)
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
            doc_dt = parse_doc_date(raw_date[i]) if raw_date is not None else None

            b_sum, k_sum, c_sum, row_unit_price = _compute_row_sums(
                mode, use_summa_col, b_q, k_q, c_q, s_val, p_val
            )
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
                    record_recon_issue(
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
                record_recon_issue(
                    recon,
                    "format_error_count",
                    "format_errors",
                    {"source_file": source_name, "row": row_num, "name": raw_name[:120], "reason": "Noto'g'ri raqam formati yoki manfiy miqdor/summa"},
                )

            if report_year and doc_dt and doc_dt.year != report_year:
                record_recon_issue(
                    recon,
                    "out_of_period_count",
                    "out_of_period",
                    {"source_file": source_name, "row": row_num, "name": raw_name[:120], "doc_date": doc_dt.isoformat(), "expected_year": report_year},
                )

            if raw_summa is not None and raw_price is not None and p_val > 0 and s_val > 0:
                qty_chk = b_q if mode == "bosh" else (k_q if mode == "kirim" else (c_q if mode == "chiqim" else (k_q or b_q or c_q)))
                if qty_chk > 0:
                    calc_sum = (qty_chk * p_val).quantize(_Q2, rounding=ROUND_HALF_UP)
                    min_diff = min(abs(calc_sum - s_val), abs(calc_sum + vat_val - s_val))
                    if min_diff >= RECONCILIATION_TOLERANCE:
                        record_recon_issue(
                            recon,
                            "rounding_vat_count",
                            "rounding_vat_diffs",
                            {"source_file": source_name, "row": row_num, "name": raw_name[:120], "qty_x_price": str(calc_sum), "summa": str(s_val), "vat": str(vat_val), "diff": str(min_diff)},
                        )

            clean_name = name_cache.get(raw_name)
            if clean_name is None:
                clean_name = " ".join(raw_name.split())
                name_cache[raw_name] = clean_name

            birlik = birlik_list[i] or "dona"
            unit_key = normalize_unit_key(birlik)

            if len(recon["_seen_sigs"]) < MAX_LEDGER_ROWS:
                dup_sig = (source_name, tid, clean_name.lower(), b_q, k_q, c_q, b_sum + k_sum + c_sum, doc_dt)
                if dup_sig in recon["_seen_sigs"]:
                    record_recon_issue(
                        recon,
                        "duplicate_count",
                        "duplicates",
                        {"source_file": source_name, "row": row_num, "mxik": tid, "name": clean_name[:120], "summa": str(b_sum + k_sum + c_sum)},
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

            if has_marking_cols:
                m_key = tid if tid else clean_name.lower()
                m_rec = marking_acc.setdefault(
                    m_key,
                    {"tovar_id": tid, "tovar_nomi_kirill": clean_name, "bosh": [], "kirim": [], "chiqim": []},
                )
                if bosh_m_vals is not None and bosh_m_vals[i]:
                    m_rec["bosh"].extend(parse_marking_codes(bosh_m_vals[i]))
                if kirim_m_vals is not None and kirim_m_vals[i]:
                    m_rec["kirim"].extend(parse_marking_codes(kirim_m_vals[i]))
                if chiqim_m_vals is not None and chiqim_m_vals[i]:
                    m_rec["chiqim"].extend(parse_marking_codes(chiqim_m_vals[i]))

            g_key = (tid, clean_name.lower(), unit_key)
            _append_ledger_row(
                ledger_entries, mode, g_key, tid, source_name, row_num, doc_dt,
                clean_name, birlik, b_q, b_sum, k_q, k_sum, c_q, c_sum, row_unit_price, vat_val,
            )

            grp = raw_groups.get(g_key)
            if grp is None:
                raw_groups[g_key] = {
                    "tovar_id": tid,
                    "tovar_nomi_kirill": clean_name,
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


def _audit_markings(
    marking_acc: dict[str, dict],
    items: list[dict],
    no_id_name_map: dict[str, str],
    inherited_id_map: dict[str, tuple[str, str]],
) -> tuple[list[dict], int]:
    """Markirovka kalitlarini birlashtiradi va har bir tovar uchun tafovutlarni hisoblaydi."""
    if marking_acc and (no_id_name_map or inherited_id_map):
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
                {"tovar_id": target_tid, "tovar_nomi_kirill": canon_display, "bosh": [], "kirim": [], "chiqim": []},
            )
            target["bosh"].extend(m_data["bosh"])
            target["kirim"].extend(m_data["kirim"])
            target["chiqim"].extend(m_data["chiqim"])
        marking_acc = merged_marking

    qty_by_marking_key: dict[str, list[Decimal]] = {}
    for it in items:
        mk = it["tovar_id"] if it["tovar_id"] else it["tovar_nomi_kirill"].lower()
        acc = qty_by_marking_key.setdefault(mk, [_ZERO3, _ZERO3])
        acc[0] += it["kirim_soni"]
        acc[1] += it["chiqim_soni"]

    marking_records: list[dict] = []
    discrepancy_count = 0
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
            discrepancy_count += 1
        marking_records.append(record)

    return marking_records, discrepancy_count


def _finalize_svod_and_marking(
    raw_groups: dict[tuple[str, str, str], dict],
    marking_acc: dict[str, dict],
    has_marking_cols: bool,
    ledger_entries: list[dict],
    recon: dict,
    progress_callback: Callable[[int], None] | None = None,
) -> dict:
    if not raw_groups:
        return {
            "items": [],
            "skus": [],
            "ledger_entries": [],
            "marking_records": [],
            "fuzzy_merged_count": 0,
            "total_shortage_amount": _ZERO2,
            "marking_discrepancy_count": 0,
            "reconciliation": build_reconciliation_report(recon, []),
        }

    # 1-bosqich: Bo'sh MXIK'li qatorlarga yagona aniq kanonik nomli kirim MXIK'sini meros berish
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
            for fld in ("bosh_q", "bosh_s", "kirim_q", "kirim_s", "chiqim_q", "chiqim_s"):
                dst[fld] += grp[fld]

    # 2-bosqich: Har bir (MXIK, birlik) guruhi ichida aqlli filtr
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
                final_groups[f_key] = {**grp, "tovar_nomi_kirill": canon_name, "is_fuzzy_merged": was_merged}
            else:
                for fld in ("bosh_q", "bosh_s", "kirim_q", "kirim_s", "chiqim_q", "chiqim_s"):
                    dst[fld] += grp[fld]
                dst["is_fuzzy_merged"] = dst["is_fuzzy_merged"] or was_merged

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
            record_recon_issue(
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

        birlik_str = str(grp["birligi"])[:30] or "dona"
        skus.append(
            {
                "internal_sku": internal_sku,
                "mxik": tid[:100],
                "canonical_name": canon_key[:500],
                "display_name": display_name,
                "birligi": birlik_str,
                "needs_review": needs_review,
                "review_reason": review_reason,
            }
        )
        items.append(
            {
                "internal_sku": internal_sku,
                "tovar_id": tid[:100],
                "tovar_nomi_kirill": display_name,
                "birligi": birlik_str,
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

    for le in ledger_entries:
        rk = le.pop("_raw_key")
        s1 = key_remap_stage1.get(rk, rk)
        fk = key_remap_stage2.get(s1, s1)
        sku_code, final_tid = fkey_to_sku.get(
            fk, (make_internal_sku(le["mxik"], le["tovar_nomi_kirill"], le["birligi"]), le["mxik"])
        )
        le["internal_sku"] = sku_code
        le["mxik"] = final_tid[:100]

    mxik_summary = aggregate_by_mxik(items)
    total_shortage_amount = sum((g["farq_ortiqcha_summa"] for g in mxik_summary), _ZERO2)
    reconciliation = build_reconciliation_report(recon, items)

    marking_records, marking_discrepancy_count = (
        _audit_markings(marking_acc, items, no_id_name_map, inherited_id_map)
        if has_marking_cols
        else ([], 0)
    )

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
    recon = new_recon_state()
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


def _seed_carryover_into_acc(
    carryover_items: list[dict] | None,
    carryover_markings: list[dict] | None,
    raw_groups: dict[tuple[str, str, str], dict],
    marking_acc: dict[str, dict],
    ledger_entries: list[dict],
    recon: dict,
) -> bool:
    """Oldingi davr yakuniy qoldig'ini va qolgan markirovkalarni joriy davr Boshlang'ich qoldig'iga yuklaydi."""
    has_marking = False
    for idx, it in enumerate(carryover_items or [], start=1):
        qty = Decimal(str(it.get("farq_qoldiq_soni") or 0))
        if qty <= 0:
            continue
        summa = Decimal(str(it.get("farq_qoldiq_summa") or 0))
        price = Decimal(str(it.get("ortacha_narx") or 0))
        if summa == 0 and price > 0:
            summa = (qty * price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        mxik = str(it.get("tovar_id") or "").strip()
        name = str(it.get("tovar_nomi_kirill") or "").strip() or mxik
        birlik = str(it.get("birligi") or "dona").strip() or "dona"
        name_key = canonical_name_key(name) or mxik.lower()
        key = (mxik, name_key, normalize_unit_key(birlik))

        recon["raw_rows"] += 1
        recon["imported_rows"] += 1
        recon["raw_bosh_summa"] += summa
        recon["imported_bosh_summa"] += summa

        _append_ledger_row(
            ledger_entries,
            mode="bosh",
            raw_key=key,
            tid=mxik,
            source_name="carryover",
            row_num=idx,
            doc_dt=None,
            clean_name=name,
            birlik=birlik,
            b_q=qty,
            b_sum=summa,
            k_q=Decimal("0"),
            k_sum=Decimal("0"),
            c_q=Decimal("0"),
            c_sum=Decimal("0"),
            unit_price=price,
            vat_val=Decimal("0"),
        )

        if key not in raw_groups:
            raw_groups[key] = {
                "tovar_id": mxik,
                "tovar_nomi_kirill": name,
                "birligi": birlik,
                "bosh_q": qty,
                "bosh_s": summa,
                "kirim_q": Decimal("0"),
                "kirim_s": Decimal("0"),
                "chiqim_q": Decimal("0"),
                "chiqim_s": Decimal("0"),
            }
        else:
            g = raw_groups[key]
            g["bosh_q"] += qty
            g["bosh_s"] += summa

    for rec in carryover_markings or []:
        codes = rec.get("qoldiq_markirovkalar") or []
        if not codes:
            continue
        has_marking = True
        mxik = str(rec.get("tovar_id") or "").strip()
        name = str(rec.get("tovar_nomi_kirill") or "").strip() or mxik
        m_key = mxik if mxik else name.lower()
        m_entry = marking_acc.setdefault(
            m_key,
            {"tovar_id": mxik, "tovar_nomi_kirill": name, "bosh": [], "kirim": [], "chiqim": []},
        )
        m_entry["bosh"].extend(str(c) for c in codes if c)
    return has_marking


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
    carryover_items: list[dict] | None = None,
    carryover_markings: list[dict] | None = None,
) -> dict:
    """Alohida (ixtiyoriy Boshlang'ich qoldiq yoki oldingi davr qoldig'i), Kirim va Chiqim hujjatlarini audit qiladi."""
    raw_groups: dict[tuple[str, str, str], dict] = {}
    marking_acc: dict[str, dict] = {}
    ledger_entries: list[dict] = []
    recon = new_recon_state()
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
    elif carryover_items or carryover_markings:
        has_bosh_marking = _seed_carryover_into_acc(
            carryover_items,
            carryover_markings,
            raw_groups,
            marking_acc,
            ledger_entries,
            recon,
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
