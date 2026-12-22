"""Tizim salomatligi (/health/) va tashqi integratsiya uchun REST API v1 (API Key bilan)."""

from __future__ import annotations

import tempfile

from django.core.exceptions import ValidationError
from django.db import connection
from django.db.models import Q
from django.http import FileResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django_q.tasks import async_task

from .models import APIKey, Company, CompanyMembership, ReportBatch
from .services.excel_builder import LARGE_EXPORT_THRESHOLD, build_report_workbook
from .validators import validate_uploaded_file


def health_check(request):
    """Docker va monitoring uchun DB + Django-Q navbat holatini tekshiradi."""
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT 1")
        queued = ReportBatch.objects.filter(status__in=("PENDING", "PROCESSING")).count()
        return JsonResponse({"status": "ok", "db": "ok", "active_batches": queued})
    except Exception:
        return JsonResponse({"status": "error", "db": "unavailable"}, status=503)


def _authenticate_api_key(request):
    raw = ""
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        raw = auth[7:].strip()
    if not raw:
        raw = request.headers.get("X-API-Key", "").strip()
    if not raw:
        return None
    key_obj = APIKey.objects.select_related("user").filter(key=raw, is_active=True).first()
    return key_obj.user if key_obj and key_obj.user.is_active else None


def _user_batches_qs(user):
    qs = ReportBatch.objects.select_related("company")
    if user.is_superuser:
        return qs
    return qs.filter(Q(created_by=user) | Q(company__memberships__user=user)).distinct()


def _serialize_batch(batch: ReportBatch) -> dict:
    return {
        "id": batch.pk,
        "company_name": batch.company.name,
        "stir": batch.company.stir,
        "year": batch.year,
        "period_label": batch.period_label,
        "status": batch.status,
        "progress_percent": batch.progress_percent,
        "error_message": batch.error_message,
        "total_items_count": batch.total_items_count,
        "total_shortage_amount": str(batch.total_shortage_amount),
        "marking_discrepancy_count": batch.marking_discrepancy_count,
        "fuzzy_merged_count": batch.fuzzy_merged_count,
        "reconciliation": batch.reconciliation_report or {},
        "created_at": batch.created_at.isoformat(),
    }


@csrf_exempt
def api_batches(request):
    user = _authenticate_api_key(request)
    if not user:
        return JsonResponse({"error": "API kalit noto'g'ri yoki ko'rsatilmagan."}, status=401)

    if request.method == "GET":
        batches = _user_batches_qs(user)[:50]
        return JsonResponse({"results": [_serialize_batch(b) for b in batches]})

    if request.method == "POST":
        company_name = request.POST.get("company_name", "").strip()
        stir = request.POST.get("stir", "").strip()
        year_raw = request.POST.get("year", "").strip()
        period_label = request.POST.get("period_label", "Yillik").strip() or "Yillik"
        vat_payer = request.POST.get("vat_payer", "").lower() in ("1", "true", "on", "yes")

        if not company_name or not stir or not year_raw.isdigit():
            return JsonResponse({"error": "company_name, stir va year maydonlari majburiy."}, status=400)

        legacy_file = request.FILES.get("file")
        bosh_file = request.FILES.get("bosh_file")
        kirim_file = request.FILES.get("kirim_file")
        chiqim_file = request.FILES.get("chiqim_file")
        files_to_check = [f for f in (legacy_file, bosh_file, kirim_file, chiqim_file) if f]
        if not files_to_check or (not legacy_file and not (kirim_file and chiqim_file)):
            return JsonResponse({"error": "Umumiy 'file' yoki 'kirim_file' + 'chiqim_file' yuklang."}, status=400)

        try:
            for f in files_to_check:
                validate_uploaded_file(f)
        except ValidationError as exc:
            return JsonResponse({"error": exc.message}, status=400)

        company, _ = Company.objects.get_or_create(stir=stir, defaults={"name": company_name})
        CompanyMembership.objects.get_or_create(user=user, company=company, defaults={"role": "OWNER"})
        batch = ReportBatch.objects.create(
            company=company,
            created_by=user,
            year=int(year_raw),
            period_label=period_label,
            uploaded_file=legacy_file,
            bosh_file=bosh_file,
            kirim_file=kirim_file,
            chiqim_file=chiqim_file,
            column_config={"vat_payer": vat_payer},
            status="PENDING",
            progress_percent=0,
        )
        async_task("reports.tasks.process_report_batch", batch.id)
        return JsonResponse(_serialize_batch(batch), status=201)

    return JsonResponse({"error": "Method not allowed"}, status=405)


@csrf_exempt
def api_batch_detail(request, pk: int):
    user = _authenticate_api_key(request)
    if not user:
        return JsonResponse({"error": "API kalit noto'g'ri yoki ko'rsatilmagan."}, status=401)
    if request.method != "GET":
        return JsonResponse({"error": "Method not allowed"}, status=405)

    batch = _user_batches_qs(user).filter(pk=pk).first()
    if not batch:
        return JsonResponse({"error": "Hisobot topilmadi."}, status=404)
    return JsonResponse(_serialize_batch(batch))


@csrf_exempt
def api_batch_export(request, pk: int):
    user = _authenticate_api_key(request)
    if not user:
        return JsonResponse({"error": "API kalit noto'g'ri yoki ko'rsatilmagan."}, status=401)
    if request.method != "GET":
        return JsonResponse({"error": "Method not allowed"}, status=405)

    batch = _user_batches_qs(user).filter(pk=pk).first()
    if not batch:
        return JsonResponse({"error": "Hisobot topilmadi."}, status=404)
    if batch.status != "COMPLETED":
        return JsonResponse({"error": f"Hisobot hali tayyor emas (status: {batch.status})."}, status=409)

    items = batch.items.all().order_by("id").iterator(chunk_size=5000)
    markings = batch.marking_records.all().order_by("id").iterator(chunk_size=5000)
    spooled = tempfile.SpooledTemporaryFile(max_size=10 * 1024 * 1024)
    try:
        build_report_workbook(
            company_name=batch.company.name,
            company_stir=batch.company.stir,
            year=batch.year,
            items=items,
            marking_records=markings,
            period_label=batch.period_label,
            output_file=spooled,
            reconciliation=batch.reconciliation_report or None,
            use_write_only=batch.total_items_count > LARGE_EXPORT_THRESHOLD,
        )
    except Exception:
        spooled.close()
        raise
    return FileResponse(
        spooled,
        as_attachment=True,
        filename=f"MatHisobot_{batch.company.stir}_{batch.year}_{batch.pk}.xlsx",
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
