"""Web, HTMX jonli progress va Excel eksport ko'rinishlari."""

from __future__ import annotations

from decimal import Decimal
import logging
import tempfile

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q, Sum
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from django_q.tasks import async_task

from .models import Company, CompanyMembership, ReportBatch
from .services.audit_engine import aggregate_by_mxik, check_files_compatibility, map_headers, read_file_preview
from .services.excel_builder import LARGE_EXPORT_THRESHOLD, build_report_workbook
from .team_views import can_delete_batch, can_edit_batch
from .validators import validate_uploaded_file

logger = logging.getLogger(__name__)


def _get_user_batch(request, pk: int) -> ReportBatch:
    qs = ReportBatch.objects.select_related("company")
    if request.user.is_superuser:
        return get_object_or_404(qs, pk=pk)
    return get_object_or_404(
        qs.filter(Q(created_by=request.user) | Q(company__memberships__user=request.user)).distinct(),
        pk=pk,
    )


def _extract_col_map(post_data, prefix: str) -> dict[str, str]:
    marking_canonical = {
        "bosh": "bosh_markirovka",
        "kirim": "kirim_markirovka",
        "chiqim": "chiqim_markirovka",
    }[prefix]
    qty_canonical = {
        "bosh": "bosh_qoldiq_soni",
        "kirim": "kirim_soni",
        "chiqim": "chiqim_soni",
    }[prefix]
    field_pairs = (
        ("tovar_id", f"{prefix}_col_mxik"),
        (marking_canonical, f"{prefix}_col_markirovka"),
        ("tovar_nomi", f"{prefix}_col_tovar"),
        (qty_canonical, f"{prefix}_col_soni"),
        ("summa", f"{prefix}_col_summa"),
    )
    return {
        canonical: " ".join(post_data.get(form_key, "").split())
        for canonical, form_key in field_pairs
        if post_data.get(form_key, "").strip()
    }


@login_required
def preview_file(request):
    if request.method != "POST":
        return HttpResponse(status=405)

    role = request.POST.get("role", "kirim")
    if role not in ("bosh", "kirim", "chiqim"):
        role = "kirim"

    uploaded_file = request.FILES.get(f"{role}_file")
    requested_sheet = request.POST.get(f"{role}_sheet", "").strip() or None
    try:
        validate_uploaded_file(uploaded_file)
        preview = read_file_preview(uploaded_file, max_rows=10, role=role, sheet_name=requested_sheet)
    except ValidationError as exc:
        return render(
            request,
            "reports/partials/file_preview.html",
            {"role": role, "error": exc.message},
        )
    except Exception:
        logger.exception("Fayl preview o'qishda kutilmagan xatolik")
        return render(
            request,
            "reports/partials/file_preview.html",
            {"role": role, "error": "Faylni o'qishda xatolik yuz berdi. Fayl buzilmaganini va formatini tekshiring."},
        )

    headers = preview["headers"]
    vat_payer = request.POST.get("vat_payer", "").lower() in ("1", "true", "on", "yes")
    detected = map_headers(headers, vat_payer=vat_payer)

    # Korxona uchun saqlangan ustun shablonini (preset) qo'llash
    stir = request.POST.get("stir", "").strip()
    if stir:
        comp = Company.objects.filter(stir=stir).only("saved_column_config").first()
        saved_role_map = (comp.saved_column_config or {}).get(role, {}) if comp else {}
        headers_set = set(headers)
        for canonical, col_name in saved_role_map.items():
            if col_name in headers_set:
                detected[canonical] = col_name

    if role == "bosh":
        soni_default = detected.get("bosh_qoldiq_soni") or detected.get("quantity") or detected.get("kirim_soni", "")
        markirovka_default = detected.get("bosh_markirovka") or detected.get("markirovka", "")
        role_label = "Boshlang'ich qoldiq (ixtiyoriy)"
    elif role == "kirim":
        soni_default = detected.get("kirim_soni") or detected.get("quantity", "")
        markirovka_default = detected.get("kirim_markirovka") or detected.get("markirovka", "")
        role_label = "Kirim hujjati"
    else:
        soni_default = detected.get("chiqim_soni") or detected.get("quantity", "")
        markirovka_default = detected.get("chiqim_markirovka") or detected.get("markirovka", "")
        role_label = "Chiqim hujjati"
    auto_map = {
        "mxik": detected.get("tovar_id", ""),
        "markirovka": markirovka_default,
        "tovar": detected.get("tovar_nomi", ""),
        "soni": soni_default,
        "summa": detected.get("summa", ""),
    }

    return render(
        request,
        "reports/partials/file_preview.html",
        {
            "role": role,
            "role_label": role_label,
            "filename": uploaded_file.name,
            "headers": headers,
            "rows": preview["rows"],
            "sheets": preview.get("sheets", []),
            "selected_sheet": preview.get("selected_sheet", ""),
            "preview_script_id": f"preview-payload-{role}",
            "preview_payload": {
                "headers": headers,
                "rows": preview["rows"],
                "auto": auto_map,
            },
        },
    )


@login_required
def check_compatibility(request):
    if request.method != "POST":
        return HttpResponse(status=405)

    bosh_file = request.FILES.get("bosh_file")
    kirim_file = request.FILES.get("kirim_file")
    chiqim_file = request.FILES.get("chiqim_file")
    errors: list[str] = []

    file_checks = [("Kirim hujjati", kirim_file), ("Chiqim hujjati", chiqim_file)]
    if bosh_file:
        file_checks.insert(0, ("Boshlang'ich qoldiq", bosh_file))

    for label, f in file_checks:
        try:
            validate_uploaded_file(f)
        except ValidationError as exc:
            errors.append(f"{label}: {exc.message}")

    if errors:
        return render(
            request,
            "reports/partials/compatibility_result.html",
            {"result": {"compatible": False, "errors": errors, "warnings": []}},
        )

    vat_payer = request.POST.get("vat_payer", "").lower() in ("1", "true", "on", "yes")
    bosh_col_map = _extract_col_map(request.POST, "bosh") if bosh_file else {}
    kirim_col_map = _extract_col_map(request.POST, "kirim")
    chiqim_col_map = _extract_col_map(request.POST, "chiqim")
    bosh_sheet = request.POST.get("bosh_sheet", "").strip() or None
    kirim_sheet = request.POST.get("kirim_sheet", "").strip() or None
    chiqim_sheet = request.POST.get("chiqim_sheet", "").strip() or None
    result = check_files_compatibility(
        kirim_file,
        chiqim_file,
        kirim_col_map=kirim_col_map,
        chiqim_col_map=chiqim_col_map,
        kirim_sheet=kirim_sheet,
        chiqim_sheet=chiqim_sheet,
        bosh_file=bosh_file,
        bosh_col_map=bosh_col_map,
        bosh_sheet=bosh_sheet,
        vat_payer=vat_payer,
    )
    return render(request, "reports/partials/compatibility_result.html", {"result": result})


def _handle_batch_upload(request):
    """Dashboard POST so'rovini tekshiradi va yangi hisobot partiyasini navbatga qo'yadi."""
    company_name = request.POST.get("company_name", "").strip()
    stir = request.POST.get("stir", "").strip()
    year_raw = request.POST.get("year", "").strip()
    period_label = request.POST.get("period_label", "Yillik").strip() or "Yillik"

    bosh_file = request.FILES.get("bosh_file")
    kirim_file = request.FILES.get("kirim_file")
    chiqim_file = request.FILES.get("chiqim_file")
    legacy_file = request.FILES.get("file")
    vat_payer = request.POST.get("vat_payer", "").lower() in ("1", "true", "on", "yes")

    if not company_name or not stir or not year_raw.isdigit():
        messages.error(request, "Korxona nomi, STIR va yilni to'g'ri kiriting.")
        return redirect("reports:dashboard")

    if legacy_file and not (bosh_file or kirim_file or chiqim_file):
        try:
            validate_uploaded_file(legacy_file)
        except ValidationError as exc:
            messages.error(request, exc.message)
            return redirect("reports:dashboard")
        bosh_col_map = {}
        kirim_col_map = {}
        chiqim_col_map = {}
        bosh_sheet = None
        kirim_sheet = None
        chiqim_sheet = None
    else:
        if not kirim_file or not chiqim_file:
            messages.error(request, "Alohida Kirim va Chiqim hujjatlarining ikkalasini ham tanlang.")
            return redirect("reports:dashboard")
        try:
            if bosh_file:
                validate_uploaded_file(bosh_file)
            validate_uploaded_file(kirim_file)
            validate_uploaded_file(chiqim_file)
        except ValidationError as exc:
            messages.error(request, exc.message)
            return redirect("reports:dashboard")

        bosh_col_map = _extract_col_map(request.POST, "bosh") if bosh_file else {}
        kirim_col_map = _extract_col_map(request.POST, "kirim")
        chiqim_col_map = _extract_col_map(request.POST, "chiqim")
        bosh_sheet = request.POST.get("bosh_sheet", "").strip() or None
        kirim_sheet = request.POST.get("kirim_sheet", "").strip() or None
        chiqim_sheet = request.POST.get("chiqim_sheet", "").strip() or None
        compat = check_files_compatibility(
            kirim_file,
            chiqim_file,
            kirim_col_map=kirim_col_map,
            chiqim_col_map=chiqim_col_map,
            kirim_sheet=kirim_sheet,
            chiqim_sheet=chiqim_sheet,
            bosh_file=bosh_file,
            bosh_col_map=bosh_col_map,
            bosh_sheet=bosh_sheet,
            vat_payer=vat_payer,
        )
        if not compat["compatible"]:
            for err in compat["errors"]:
                messages.error(request, err)
            return redirect("reports:dashboard")

    company, created = Company.objects.get_or_create(
        stir=stir,
        defaults={"name": company_name},
    )
    if not created and company.name != company_name:
        if request.user.is_superuser or not company.batches.exclude(created_by=request.user).exists():
            company.name = company_name
            company.save(update_fields=["name"])

    CompanyMembership.objects.get_or_create(
        user=request.user,
        company=company,
        defaults={"role": "OWNER"},
    )

    col_config = {
        "bosh": bosh_col_map,
        "kirim": kirim_col_map,
        "chiqim": chiqim_col_map,
        "bosh_sheet": bosh_sheet,
        "kirim_sheet": kirim_sheet,
        "chiqim_sheet": chiqim_sheet,
        "vat_payer": vat_payer,
    }
    if kirim_col_map or chiqim_col_map or bosh_col_map:
        company.saved_column_config = col_config
        company.save(update_fields=["saved_column_config"])

    previous_batch = None
    prev_id = request.POST.get("previous_batch_id", "").strip()
    if not bosh_file and prev_id.isdigit():
        prev_qs = ReportBatch.objects.filter(pk=int(prev_id), status="COMPLETED")
        if not request.user.is_superuser:
            prev_qs = prev_qs.filter(Q(created_by=request.user) | Q(company__memberships__user=request.user))
        previous_batch = prev_qs.first()

    batch = ReportBatch.objects.create(
        company=company,
        previous_batch=previous_batch,
        created_by=request.user,
        year=int(year_raw),
        period_label=period_label,
        uploaded_file=legacy_file,
        bosh_file=bosh_file,
        kirim_file=kirim_file,
        chiqim_file=chiqim_file,
        column_config=col_config,
        status="PENDING",
        progress_percent=0,
    )
    async_task("reports.tasks.process_report_batch", batch.id)
    return redirect("reports:batch_detail", pk=batch.pk)


@login_required
def dashboard(request):
    if request.method == "POST":
        return _handle_batch_upload(request)

    selected_stir = request.GET.get("stir", "").strip()
    batches_qs = ReportBatch.objects.select_related("company").all()
    if request.user.is_superuser:
        companies_qs = Company.objects.all()
    else:
        batches_qs = batches_qs.filter(
            Q(created_by=request.user) | Q(company__memberships__user=request.user)
        ).distinct()
        companies_qs = Company.objects.filter(
            Q(batches__created_by=request.user) | Q(memberships__user=request.user)
        ).distinct()

    if selected_stir:
        batches_qs = batches_qs.filter(company__stir=selected_stir)

    companies = companies_qs[:50]
    batches = batches_qs[:50]
    completed_batches = list(batches_qs.filter(status="COMPLETED")[:30])

    # Davrlararo solishtirish: faqat foydalanuvchiga ruxsat berilgan yakunlangan hisobotlar
    comparison_batches = []
    if selected_stir:
        comparison_batches = list(
            batches_qs.filter(status="COMPLETED").order_by("year", "created_at")
        )

    return render(
        request,
        "reports/dashboard.html",
        {
            "companies": companies,
            "batches": batches,
            "completed_batches": completed_batches,
            "selected_stir": selected_stir,
            "comparison_batches": comparison_batches,
        },
    )


@login_required
def batch_detail(request, pk: int):
    batch = _get_user_batch(request, pk)
    search_q = request.GET.get("q", "").strip()
    tab = request.GET.get("tab", "svod")
    svod_filter = request.GET.get("filter", "all")
    if svod_filter not in ("all", "shortage", "merged", "review"):
        svod_filter = "all"

    all_items_qs = batch.items.all().order_by("id")
    items_qs = all_items_qs
    if search_q:
        items_qs = items_qs.filter(
            Q(tovar_nomi_kirill__icontains=search_q)
            | Q(tovar_id__icontains=search_q)
            | Q(internal_sku__icontains=search_q)
        )
    svod_all_count = items_qs.count()
    svod_shortage_count = items_qs.filter(farq_ortiqcha_soni__gt=0).count()
    svod_merged_count = items_qs.filter(is_fuzzy_merged=True).count()
    svod_review_count = items_qs.filter(needs_review=True).count()
    if svod_filter == "shortage":
        items_qs = items_qs.filter(farq_ortiqcha_soni__gt=0)
    elif svod_filter == "merged":
        items_qs = items_qs.filter(is_fuzzy_merged=True)
    elif svod_filter == "review":
        items_qs = items_qs.filter(needs_review=True)

    # Kirimsiz sotuvlar MXIK kesimida (Excel Kirimsiz_Sotuv_Tahlili va KPI bilan 100% mos, zero-OOM values iterator)
    mxik_rows_iter = all_items_qs.values(
        "tovar_id",
        "tovar_nomi_kirill",
        "birligi",
        "bosh_qoldiq_soni",
        "bosh_qoldiq_summa",
        "kirim_soni",
        "kirim_summa",
        "chiqim_soni",
        "chiqim_summa",
        "ortacha_narx",
    ).iterator(chunk_size=5000)
    shortage_list = [g for g in aggregate_by_mxik(mxik_rows_iter) if g["farq_ortiqcha_soni"] > 0]
    if search_q:
        sq = search_q.lower()
        shortage_list = [
            g for g in shortage_list
            if sq in g["tovar_nomi_kirill"].lower() or sq in g["tovar_id"].lower()
        ]

    marking_qs = batch.marking_records.all().order_by("id")
    discrepancy_qs = marking_qs.filter(has_discrepancy=True)

    if search_q:
        marking_qs = marking_qs.filter(
            Q(tovar_nomi_kirill__icontains=search_q) | Q(tovar_id__icontains=search_q)
        )
        discrepancy_qs = discrepancy_qs.filter(
            Q(tovar_nomi_kirill__icontains=search_q) | Q(tovar_id__icontains=search_q)
        )

    items_page = Paginator(items_qs, 50).get_page(request.GET.get("page"))
    shortage_page = Paginator(shortage_list, 50).get_page(request.GET.get("s_page"))
    marking_page = Paginator(marking_qs, 50).get_page(request.GET.get("m_page"))
    discrepancy_page = Paginator(discrepancy_qs, 50).get_page(request.GET.get("d_page"))
    agg = batch.items.aggregate(
        ending_asset=Sum("farq_qoldiq_summa"),
        total_kirim=Sum("kirim_summa"),
        total_chiqim=Sum("chiqim_summa"),
    )
    total_ending_asset = agg["ending_asset"] or Decimal("0.00")
    total_kirim_summa = agg["total_kirim"] or Decimal("0.00")
    total_chiqim_summa = agg["total_chiqim"] or Decimal("0.00")
    chart_max = max(total_kirim_summa, total_chiqim_summa, total_ending_asset, batch.total_shortage_amount, Decimal("1"))
    chart_bars = [
        {"label": "Kirim", "value": total_kirim_summa, "pct": int((total_kirim_summa / chart_max) * 100), "color": "#234c38"},
        {"label": "Chiqim (Tannarx)", "value": total_chiqim_summa, "pct": int((total_chiqim_summa / chart_max) * 100), "color": "#3b6e52"},
        {"label": "Ombor Qoldig'i", "value": total_ending_asset, "pct": int((total_ending_asset / chart_max) * 100), "color": "#649772"},
        {"label": "Kirimsiz Sotuv", "value": batch.total_shortage_amount, "pct": int((batch.total_shortage_amount / chart_max) * 100), "color": "#9c2d25"},
    ]

    return render(
        request,
        "reports/detail.html",
        {
            "batch": batch,
            "tab": tab,
            "search_q": search_q,
            "svod_filter": svod_filter,
            "svod_all_count": svod_all_count,
            "svod_shortage_count": svod_shortage_count,
            "svod_merged_count": svod_merged_count,
            "svod_review_count": svod_review_count,
            "reconciliation": batch.reconciliation_report or {},
            "items_page": items_page,
            "shortage_page": shortage_page,
            "marking_page": marking_page,
            "discrepancy_page": discrepancy_page,
            "items_count": svod_all_count,
            "shortage_count": len(shortage_list),
            "marking_count": marking_qs.count(),
            "discrepancy_count": discrepancy_qs.count(),
            "total_ending_asset": total_ending_asset,
            "chart_bars": chart_bars,
            "can_edit": can_edit_batch(request.user, batch),
            "can_delete": can_delete_batch(request.user, batch),
        },
    )


@login_required
def batch_progress(request, pk: int):
    batch = _get_user_batch(request, pk)
    response = render(request, "reports/partials/progress.html", {"batch": batch})
    if batch.status in ("COMPLETED", "FAILED"):
        response["HX-Refresh"] = "true"
    return response


@login_required
def export_excel(request, pk: int):
    batch = _get_user_batch(request, pk)
    items = batch.items.all().order_by("id").iterator(chunk_size=5000)
    marking_records = batch.marking_records.all().order_by("id").iterator(chunk_size=5000)

    spooled = tempfile.SpooledTemporaryFile(max_size=10 * 1024 * 1024)
    try:
        build_report_workbook(
            company_name=batch.company.name,
            company_stir=batch.company.stir,
            year=batch.year,
            items=items,
            marking_records=marking_records,
            period_label=batch.period_label,
            output_file=spooled,
            reconciliation=batch.reconciliation_report or None,
            use_write_only=batch.total_items_count > LARGE_EXPORT_THRESHOLD,
        )
    except Exception:
        spooled.close()
        raise
    filename = f"MatHisobot_{batch.company.stir}_{batch.year}_{batch.pk}.xlsx"
    return FileResponse(
        spooled,
        as_attachment=True,
        filename=filename,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@login_required
@require_POST
def delete_batch(request, pk: int):
    batch = _get_user_batch(request, pk)
    if not can_delete_batch(request.user, batch):
        messages.error(request, "Faqat korxona egasi hisobotni o'chira oladi.")
        return redirect("reports:batch_detail", pk=batch.pk)
    label = f"{batch.company.name} ({batch.year})"
    for f in (batch.uploaded_file, batch.bosh_file, batch.kirim_file, batch.chiqim_file):
        if f and f.name:
            f.delete(save=False)
    batch.delete()
    messages.info(request, f"{label} hisoboti o'chirildi.")
    return redirect("reports:dashboard")
