"""Django-Q2 asinxron fon vazifalari."""

from __future__ import annotations

import logging

from django.db import transaction

from reports.models import (
    InventoryLedgerEntry,
    MarkingAuditRecord,
    MaterialLineItem,
    ProductSKU,
    ReportBatch,
)
from reports.services.ai_advisor import generate_ai_summary
from reports.services.audit_engine import process_inventory_file, process_separate_files
from reports.services.notifier import notify_batch_result

logger = logging.getLogger(__name__)


def process_report_batch(batch_id: int) -> None:
    """Yuklangan Excel/CSV faylni fonda qayta ishlaydi va PostgreSQL ga atomik saqlaydi."""
    batch = ReportBatch.objects.select_related("company").get(pk=batch_id)
    batch.status = "PROCESSING"
    batch.progress_percent = 10
    batch.error_message = ""
    batch.save(update_fields=["status", "progress_percent", "error_message"])

    def _update_progress(pct: int) -> None:
        ReportBatch.objects.filter(pk=batch_id).update(progress_percent=pct)

    try:
        col_cfg = batch.column_config or {}
        vat_payer = bool(col_cfg.get("vat_payer", False))
        carryover_items = None
        carryover_markings = None
        if not batch.bosh_file and batch.previous_batch_id:
            carryover_items = list(
                MaterialLineItem.objects.filter(
                    batch_id=batch.previous_batch_id,
                    farq_qoldiq_soni__gt=0,
                ).values(
                    "tovar_id",
                    "tovar_nomi_kirill",
                    "birligi",
                    "ortacha_narx",
                    "farq_qoldiq_soni",
                    "farq_qoldiq_summa",
                )
            )
            carryover_markings = list(
                MarkingAuditRecord.objects.filter(
                    batch_id=batch.previous_batch_id,
                    qoldiq_markirovka_soni__gt=0,
                ).values("tovar_id", "tovar_nomi_kirill", "qoldiq_markirovkalar")
            )

        if batch.kirim_file and batch.chiqim_file:
            result = process_separate_files(
                batch.kirim_file.path,
                batch.chiqim_file.path,
                progress_callback=_update_progress,
                kirim_col_map=col_cfg.get("kirim"),
                chiqim_col_map=col_cfg.get("chiqim"),
                kirim_sheet=col_cfg.get("kirim_sheet"),
                chiqim_sheet=col_cfg.get("chiqim_sheet"),
                bosh_path=batch.bosh_file.path if batch.bosh_file else None,
                bosh_col_map=col_cfg.get("bosh"),
                bosh_sheet=col_cfg.get("bosh_sheet"),
                report_year=batch.year,
                vat_payer=vat_payer,
                carryover_items=carryover_items,
                carryover_markings=carryover_markings,
            )
        else:
            result = process_inventory_file(
                batch.uploaded_file.path,
                progress_callback=_update_progress,
                report_year=batch.year,
                vat_payer=vat_payer,
            )
        items = result["items"]
        skus = result.get("skus", [])
        ledger_rows = result.get("ledger_entries", [])
        marking_records = result["marking_records"]
        reconciliation = result.get("reconciliation", {})

        with transaction.atomic():
            # 1. ProductSKU katalogini yangilash (barqaror Ichki_SKU)
            sku_codes = [s["internal_sku"] for s in skus]
            existing_skus = {
                s.internal_sku: s
                for s in ProductSKU.objects.filter(company=batch.company, internal_sku__in=sku_codes)
            }
            new_sku_objs = [
                ProductSKU(company=batch.company, **s)
                for s in skus
                if s["internal_sku"] not in existing_skus
            ]
            if new_sku_objs:
                ProductSKU.objects.bulk_create(new_sku_objs, batch_size=5000, ignore_conflicts=True)
                existing_skus = {
                    s.internal_sku: s
                    for s in ProductSKU.objects.filter(company=batch.company, internal_sku__in=sku_codes)
                }

            # 2. O'zgarmas jurnal (Ledger): eski yozuvlarni o'chirmasdan storno qilish
            prev_active = list(
                InventoryLedgerEntry.objects.filter(
                    batch=batch,
                    is_storno=False,
                    storno_entries__isnull=True,
                )
            )
            if prev_active:
                storno_objs = [
                    InventoryLedgerEntry(
                        batch=batch,
                        sku=e.sku,
                        internal_sku=e.internal_sku,
                        mxik=e.mxik,
                        entry_type="STORNO",
                        source_file=e.source_file,
                        row_number=e.row_number,
                        doc_date=e.doc_date,
                        tovar_nomi_kirill=e.tovar_nomi_kirill,
                        birligi=e.birligi,
                        qty=-e.qty,
                        unit_price=e.unit_price,
                        vat_amount=-e.vat_amount,
                        total_summa=-e.total_summa,
                        is_storno=True,
                        storno_of=e,
                    )
                    for e in prev_active
                ]
                InventoryLedgerEntry.objects.bulk_create(storno_objs, batch_size=5000)

            if ledger_rows:
                ledger_objs = [
                    InventoryLedgerEntry(
                        batch=batch,
                        sku=existing_skus.get(le["internal_sku"]),
                        **le,
                    )
                    for le in ledger_rows
                ]
                InventoryLedgerEntry.objects.bulk_create(ledger_objs, batch_size=5000)

            # 3. Agregatlangan Svod va Markirovka ko'rinishlarini saqlash
            MaterialLineItem.objects.filter(batch=batch).delete()
            MarkingAuditRecord.objects.filter(batch=batch).delete()

            line_objs = [
                MaterialLineItem(batch=batch, **it)
                for it in items
            ]
            if line_objs:
                MaterialLineItem.objects.bulk_create(line_objs, batch_size=5000)

            marking_objs = [
                MarkingAuditRecord(batch=batch, **rec)
                for rec in marking_records
            ]
            if marking_objs:
                MarkingAuditRecord.objects.bulk_create(marking_objs, batch_size=5000)

            batch.total_items_count = len(items)
            batch.total_shortage_amount = result["total_shortage_amount"]
            batch.marking_discrepancy_count = result["marking_discrepancy_count"]
            batch.fuzzy_merged_count = result["fuzzy_merged_count"]
            batch.reconciliation_report = reconciliation
            batch.progress_percent = 92
            batch.save(
                update_fields=[
                    "total_items_count",
                    "total_shortage_amount",
                    "marking_discrepancy_count",
                    "fuzzy_merged_count",
                    "reconciliation_report",
                    "progress_percent",
                ]
            )

        batch.ai_summary_markdown = generate_ai_summary(batch, items, marking_records)
        batch.status = "COMPLETED"
        batch.progress_percent = 100
        batch.save(update_fields=["ai_summary_markdown", "status", "progress_percent"])
        notify_batch_result(batch)

    except Exception as exc:
        logger.exception("ReportBatch #%s qayta ishlashda xatolik", batch_id)
        safe_msg = str(exc) if isinstance(exc, ValueError) else "Hisobotni qayta ishlashda kutilmagan xatolik yuz berdi."
        ReportBatch.objects.filter(pk=batch_id).update(
            status="FAILED",
            error_message=safe_msg,
        )
        batch.status = "FAILED"
        batch.error_message = safe_msg
        notify_batch_result(batch)
        raise
