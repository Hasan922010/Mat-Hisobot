"""Jamoaviy kirish (RBAC), ro'yxatdan o'tish, Ledger drill-down, SKU tekshiruvi, Qayta hisoblash va PDF/Print xulosa."""

from __future__ import annotations

from decimal import Decimal
import secrets

from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from django_q.tasks import async_task

from .models import (
    APIKey,
    Company,
    CompanyMembership,
    InventoryLedgerEntry,
    MaterialLineItem,
    ProductSKU,
    ReportBatch,
)
from .services.accounting import calculate_aveco_line

User = get_user_model()


def user_company_role(user, company: Company) -> str | None:
    if user.is_superuser:
        return "OWNER"
    m = CompanyMembership.objects.filter(user=user, company=company).first()
    if m:
        return m.role
    if company.batches.filter(created_by=user).exists():
        return "OWNER"
    return None


def can_edit_batch(user, batch: ReportBatch) -> bool:
    if user.is_superuser or batch.created_by_id == user.pk:
        return True
    role = user_company_role(user, batch.company)
    return role in ("OWNER", "ACCOUNTANT")


def can_delete_batch(user, batch: ReportBatch) -> bool:
    if user.is_superuser or batch.created_by_id == user.pk:
        return True
    return user_company_role(user, batch.company) == "OWNER"


def register_view(request):
    if request.user.is_authenticated:
        return redirect("reports:dashboard")

    errors: list[str] = []
    username = ""
    email = ""
    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        email = request.POST.get("email", "").strip()
        password1 = request.POST.get("password1", "")
        password2 = request.POST.get("password2", "")

        if not username:
            errors.append("Login kiriting.")
        elif User.objects.filter(username__iexact=username).exists():
            errors.append("Bu login band. Boshqa login tanlang.")
        if email and User.objects.filter(email__iexact=email).exists():
            errors.append("Bu elektron pochta boshqa hisobga biriktirilgan.")
        if password1 != password2:
            errors.append("Parollar bir-biriga mos emas.")
        if not errors:
            try:
                validate_password(password1)
            except ValidationError as exc:
                errors.extend(exc.messages)

        if not errors:
            user = User.objects.create_user(username=username, email=email, password=password1)
            login(request, user, backend="reports.auth_backends.EmailOrUsernameBackend")
            messages.success(request, "Hisobingiz muvaffaqiyatli yaratildi.")
            return redirect("reports:dashboard")

    return render(
        request,
        "registration/register.html",
        {"errors": errors, "username": username, "email": email},
    )


@login_required
def batch_ledger_drilldown(request, pk: int, sku: str):
    from .views import _get_user_batch

    batch = _get_user_batch(request, pk)
    entries = list(
        InventoryLedgerEntry.objects.filter(
            batch=batch,
            internal_sku=sku,
            is_storno=False,
            storno_entries__isnull=True,
        ).order_by("doc_date", "id")[:200]
    )
    item = batch.items.filter(internal_sku=sku).first()
    return render(
        request,
        "reports/partials/ledger_drawer.html",
        {"batch": batch, "sku": sku, "item": item, "entries": entries},
    )


@login_required
@require_POST
def confirm_item_review(request, pk: int, item_id: int):
    from .views import _get_user_batch

    batch = _get_user_batch(request, pk)
    if not can_edit_batch(request.user, batch):
        return HttpResponse("Ruxsat yo'q.", status=403)

    item = get_object_or_404(MaterialLineItem, pk=item_id, batch=batch)
    item.needs_review = False
    item.save(update_fields=["needs_review"])
    if item.internal_sku:
        ProductSKU.objects.filter(company=batch.company, internal_sku=item.internal_sku).update(
            needs_review=False,
            review_reason="",
        )
    if request.headers.get("HX-Request"):
        return HttpResponse(
            '<span class="px-1.5 py-0.5 rounded bg-[#dcefd5] text-[#234c38] text-[10px] font-bold">Tasdiqlandi</span>'
        )
    messages.success(request, f"{item.tovar_nomi_kirill} tekshiruvdan o'tkazildi.")
    return redirect("reports:batch_detail", pk=batch.pk)


@login_required
@require_POST
def merge_item_sku(request, pk: int):
    """Ikki tovar qatorini (source_item_id -> target_item_id) qo'lda bitta qatorga birlashtiradi."""
    from .views import _get_user_batch

    batch = _get_user_batch(request, pk)
    if not can_edit_batch(request.user, batch):
        messages.error(request, "Birlashtirish uchun huquqingiz yetarli emas.")
        return redirect("reports:batch_detail", pk=batch.pk)

    src_id = request.POST.get("source_item_id", "").strip()
    dst_id = request.POST.get("target_item_id", "").strip()
    if not (src_id.isdigit() and dst_id.isdigit()) or src_id == dst_id:
        messages.error(request, "Birlashtirish uchun ikkita har xil tovarni tanlang.")
        return redirect("reports:batch_detail", pk=batch.pk)

    src = get_object_or_404(MaterialLineItem, pk=int(src_id), batch=batch)
    dst = get_object_or_404(MaterialLineItem, pk=int(dst_id), batch=batch)

    with transaction.atomic():
        bosh_q = dst.bosh_qoldiq_soni + src.bosh_qoldiq_soni
        bosh_s = dst.bosh_qoldiq_summa + src.bosh_qoldiq_summa
        kirim_q = dst.kirim_soni + src.kirim_soni
        kirim_s = dst.kirim_summa + src.kirim_summa
        chiqim_q = dst.chiqim_soni + src.chiqim_soni
        chiqim_s_raw = dst.chiqim_summa + src.chiqim_summa
        calc = calculate_aveco_line(
            bosh_q=bosh_q,
            bosh_s=bosh_s,
            kirim_q=kirim_q,
            kirim_s=kirim_s,
            chiqim_q=chiqim_q,
            chiqim_s_raw=chiqim_s_raw,
        )
        dst.bosh_qoldiq_soni = bosh_q
        dst.bosh_qoldiq_summa = calc["bosh_qoldiq_summa"]
        dst.kirim_soni = kirim_q
        dst.kirim_summa = calc["kirim_summa"]
        dst.chiqim_soni = chiqim_q
        dst.chiqim_summa = calc["chiqim_summa"]
        dst.ortacha_narx = calc["ortacha_narx"]
        dst.farq_qoldiq_soni = calc["farq_qoldiq_soni"]
        dst.farq_qoldiq_summa = calc["farq_qoldiq_summa"]
        dst.farq_ortiqcha_soni = calc["farq_ortiqcha_soni"]
        dst.farq_ortiqcha_summa = calc["farq_ortiqcha_summa"]
        dst.is_fuzzy_merged = True
        dst.needs_review = False
        if not dst.tovar_id and src.tovar_id:
            dst.tovar_id = src.tovar_id
        dst.save()

        if src.internal_sku and dst.internal_sku:
            InventoryLedgerEntry.objects.filter(batch=batch, internal_sku=src.internal_sku).update(
                internal_sku=dst.internal_sku
            )
        src.delete()

        batch.total_items_count = batch.items.count()
        batch.total_shortage_amount = batch.items.aggregate(s=Sum("farq_ortiqcha_summa"))["s"] or Decimal("0.00")
        batch.fuzzy_merged_count = batch.items.filter(is_fuzzy_merged=True).count()
        batch.save(update_fields=["total_items_count", "total_shortage_amount", "fuzzy_merged_count"])

    messages.success(request, f"«{src.tovar_nomi_kirill}» -> «{dst.tovar_nomi_kirill}» bilan birlashtirildi.")
    return redirect("reports:batch_detail", pk=batch.pk)


@login_required
@require_POST
def reprocess_batch(request, pk: int):
    """Mavjud yuklangan fayllar asosida hisobotni STORNO bilan qayta hisoblaydi."""
    from .views import _get_user_batch

    batch = _get_user_batch(request, pk)
    if not can_edit_batch(request.user, batch):
        messages.error(request, "Qayta hisoblash uchun huquqingiz yetarli emas.")
        return redirect("reports:batch_detail", pk=batch.pk)

    if not ((batch.kirim_file and batch.chiqim_file) or batch.uploaded_file):
        messages.error(request, "Qayta hisoblash uchun xom fayllar topilmadi.")
        return redirect("reports:batch_detail", pk=batch.pk)

    col_cfg = dict(batch.column_config or {})
    if "vat_payer" in request.POST:
        col_cfg["vat_payer"] = request.POST.get("vat_payer", "").lower() in ("1", "true", "on", "yes")
        batch.column_config = col_cfg

    batch.status = "PENDING"
    batch.progress_percent = 0
    batch.error_message = ""
    batch.save(update_fields=["column_config", "status", "progress_percent", "error_message"])
    async_task("reports.tasks.process_report_batch", batch.id)
    messages.info(request, "Hisobot qayta hisoblash navbatiga qo'yildi.")
    return redirect("reports:batch_detail", pk=batch.pk)


@login_required
def print_summary(request, pk: int):
    """Rahbariyat uchun chop etish / PDF (A4) rasmiy xulosa va ABC/Dead-Stock tahlili."""
    from .views import _get_user_batch

    batch = _get_user_batch(request, pk)
    all_items = list(batch.items.all().order_by("-farq_qoldiq_summa"))
    total_asset = sum((i.farq_qoldiq_summa for i in all_items), Decimal("0.00"))
    total_kirim = sum((i.kirim_summa for i in all_items), Decimal("0.00"))
    total_chiqim = sum((i.chiqim_summa for i in all_items), Decimal("0.00"))

    # ABC tahlili (qoldiq aktiv summasi bo'yicha)
    cum = Decimal("0.00")
    abc = {"A": 0, "B": 0, "C": 0}
    for it in all_items:
        if it.farq_qoldiq_summa <= 0 or total_asset <= 0:
            abc["C"] += 1
            continue
        cum += it.farq_qoldiq_summa
        share = (cum / total_asset) * Decimal("100")
        if share <= Decimal("80"):
            abc["A"] += 1
        elif share <= Decimal("95"):
            abc["B"] += 1
        else:
            abc["C"] += 1

    dead_stock = [i for i in all_items if i.farq_qoldiq_soni > 0 and i.chiqim_soni == 0][:15]
    top_shortages = sorted(
        [i for i in all_items if i.farq_ortiqcha_soni > 0],
        key=lambda x: x.farq_ortiqcha_summa,
        reverse=True,
    )[:15]

    return render(
        request,
        "reports/print_summary.html",
        {
            "batch": batch,
            "total_asset": total_asset,
            "total_kirim": total_kirim,
            "total_chiqim": total_chiqim,
            "abc": abc,
            "dead_stock": dead_stock,
            "top_shortages": top_shortages,
            "reconciliation": batch.reconciliation_report or {},
        },
    )


@login_required
def manage_team(request, company_id: int):
    """Korxona a'zolarini (OWNER / ACCOUNTANT / VIEWER) boshqarish."""
    company = get_object_or_404(Company, pk=company_id)
    if user_company_role(request.user, company) != "OWNER":
        messages.error(request, "Faqat korxona egasi jamoani boshqara oladi.")
        return redirect("reports:dashboard")

    if request.method == "POST":
        action = request.POST.get("action", "add")
        if action == "remove":
            mem_id = request.POST.get("membership_id", "")
            if mem_id.isdigit():
                CompanyMembership.objects.filter(pk=int(mem_id), company=company).exclude(user=request.user).delete()
                messages.info(request, "A'zo olib tashlandi.")
        else:
            ident = request.POST.get("identifier", "").strip()
            role = request.POST.get("role", "VIEWER")
            if role not in ("OWNER", "ACCOUNTANT", "VIEWER"):
                role = "VIEWER"
            target = User.objects.filter(username__iexact=ident).first() or User.objects.filter(email__iexact=ident).first()
            if not target:
                messages.error(request, f"«{ident}» login yoki elektron pochta topilmadi.")
            else:
                CompanyMembership.objects.update_or_create(
                    user=target,
                    company=company,
                    defaults={"role": role},
                )
                messages.success(request, f"{target.username} ({role}) korxonaga qo'shildi.")
        return redirect("reports:manage_team", company_id=company.pk)

    members = CompanyMembership.objects.select_related("user").filter(company=company).order_by("created_at")
    return render(request, "reports/team.html", {"company": company, "members": members})


@login_required
def manage_api_keys(request):
    """1C / ERP integratsiyasi uchun shaxsiy API kalitlarni boshqarish."""
    new_raw_key = None
    if request.method == "POST":
        action = request.POST.get("action", "create")
        if action == "revoke":
            key_id = request.POST.get("key_id", "")
            if key_id.isdigit():
                APIKey.objects.filter(pk=int(key_id), user=request.user).update(is_active=False)
                messages.info(request, "API kalit bekor qilindi.")
                return redirect("reports:manage_api_keys")
        else:
            name = request.POST.get("name", "1C / ERP").strip() or "1C / ERP"
            new_raw_key = "mh_" + secrets.token_hex(24)
            APIKey.objects.create(user=request.user, name=name, key=new_raw_key)
            messages.success(request, "Yangi API kalit yaratildi. Uni xavfsiz joyga saqlab oling.")

    keys = APIKey.objects.filter(user=request.user, is_active=True)
    return render(request, "reports/api_keys.html", {"keys": keys, "new_raw_key": new_raw_key})
