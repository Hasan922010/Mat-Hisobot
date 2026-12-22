from decimal import Decimal
import time

import pandas as pd
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from reports.models import Company, MaterialLineItem, ReportBatch
from reports.tasks import process_report_batch


@pytest.fixture
def auth_client(client, django_user_model):
    user = django_user_model.objects.create_user(username="auditor", password="secret")
    client.force_login(user)
    return client


@pytest.mark.django_db
def test_unauthenticated_access_redirects_to_login(client):
    resp = client.get(reverse("reports:dashboard"))
    assert resp.status_code == 302
    assert "/accounts/login/" in resp["Location"]


@pytest.mark.django_db
def test_end_to_end_upload_task_detail_and_excel_export(auth_client, settings, tmp_path):
    client = auth_client
    settings.MEDIA_ROOT = tmp_path
    csv_bytes = (
        "tovar_id,tovar_nomi,bosh_qoldiq,kirim,chiqim,narx,bosh_markirovka,kirim_markirovka,chiqim_markirovka\n"
        "T1,Shakar oq,5,5,12,10000.50,M1,M2;M3,M1;M2;GHOST1\n"
        "T2,Choy ko'k,10,0,4,25000.00,,,\n"
    ).encode("utf-8")

    upload = SimpleUploadedFile("test_data.csv", csv_bytes, content_type="text/csv")
    resp = client.post(
        reverse("reports:dashboard"),
        {
            "company_name": "Test Savdo MCHJ",
            "stir": "300111222",
            "year": "2026",
            "period_label": "Yillik",
            "file": upload,
        },
    )
    assert resp.status_code == 302
    batch = ReportBatch.objects.get()
    assert batch.status == "PENDING"

    # Fon vazifasini to'g'ridan-to'g'ri ishga tushiramiz
    process_report_batch(batch.id)
    batch.refresh_from_db()

    assert batch.status == "COMPLETED"
    assert batch.progress_percent == 100
    assert batch.total_items_count == 2
    assert batch.total_shortage_amount == Decimal("20001.00")
    assert batch.marking_discrepancy_count == 1  # Faqat markirovkali T1 (T2 oddiy tovar — 0 kod)
    assert "Iqtisodiy Audit Xulosasi" in batch.ai_summary_markdown
    assert "DIO" in batch.ai_summary_markdown
    assert "QQS (12%)" in batch.ai_summary_markdown

    detail_resp = client.get(reverse("reports:batch_detail", args=[batch.pk]))
    assert detail_resp.status_code == 200
    detail_html = detail_resp.content.decode("utf-8")
    assert "Shakar oq" in detail_html
    assert 'data-marking-code' in detail_html
    assert ">M1<" in detail_html and ">M2<" in detail_html and ">M3<" in detail_html and ">GHOST1<" in detail_html

    # Qidiruvda barcha tab sonlari filtrlangan natijaga mos kelishi kerak
    filtered_resp = client.get(reverse("reports:batch_detail", args=[batch.pk]) + "?q=T2")
    filtered_html = filtered_resp.content.decode("utf-8")
    assert "Svod Jadval (1)" in filtered_html
    assert "Markirovka Kamchiliklari (0)" in filtered_html

    progress_resp = client.get(reverse("reports:batch_progress", args=[batch.pk]))
    assert progress_resp.status_code == 200
    assert progress_resp["HX-Refresh"] == "true"

    export_resp = client.get(reverse("reports:export_excel", args=[batch.pk]))
    assert export_resp.status_code == 200
    assert export_resp["Content-Disposition"].endswith('.xlsx"')


@pytest.mark.django_db
def test_100k_rows_synthetic_load_performance(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    n_rows = 100_000
    csv_path = tmp_path / "load_100k.csv"

    df = pd.DataFrame({
        "tovar_id": [f"SKU-{i % 2000}" for i in range(n_rows)],
        "tovar_nomi": [f"Mahsulot {i % 2000}" for i in range(n_rows)],
        "bosh_qoldiq": [1] * n_rows,
        "kirim": [2] * n_rows,
        "chiqim": [4] * n_rows,
        "narx": ["1500.25"] * n_rows,
    })
    df.to_csv(csv_path, index=False)

    company = Company.objects.create(name="Mega Load MCHJ", stir="999888777")
    batch = ReportBatch.objects.create(
        company=company,
        year=2026,
        period_label="Yillik",
        uploaded_file=str(csv_path),
    )
    # FileField path ni vaqtinchalik CSV ga yo'naltiramiz
    batch.uploaded_file.name = str(csv_path)
    batch.save(update_fields=["uploaded_file"])

    t0 = time.perf_counter()
    process_report_batch(batch.id)
    elapsed = time.perf_counter() - t0

    batch.refresh_from_db()
    assert batch.status == "COMPLETED"
    assert batch.total_items_count == 2000
    assert MaterialLineItem.objects.filter(batch=batch).count() == 2000
    assert elapsed < 30.0


@pytest.mark.django_db
def test_separate_kirim_chiqim_compatibility_and_import(auth_client, settings, tmp_path):
    client = auth_client
    settings.MEDIA_ROOT = tmp_path

    kirim_ok = SimpleUploadedFile(
        "kirim.csv",
        b"tovar_id,tovar_nomi,bosh_qoldiq,miqdor,narx,kirim_markirovka\nK1,Shakar oq,2,8,10000.50,M1;M2\n",
        content_type="text/csv",
    )
    chiqim_bad = SimpleUploadedFile(
        "chiqim_bad.csv",
        b"foo,bar\n1,2\n",
        content_type="text/csv",
    )

    # Moslik tekshiruvi xato qaytarishi kerak
    compat_bad = client.post(
        reverse("reports:check_compatibility"),
        {"kirim_file": kirim_ok, "chiqim_file": chiqim_bad},
    )
    assert compat_bad.status_code == 200
    assert "Moslikda xatoliklar aniqlandi" in compat_bad.content.decode("utf-8")

    # Mos kelmaydigan fayllar import qilinmasligi kerak
    kirim_ok.seek(0)
    chiqim_bad.seek(0)
    post_bad = client.post(
        reverse("reports:dashboard"),
        {
            "company_name": "Alohida Test MCHJ",
            "stir": "444555666",
            "year": "2026",
            "period_label": "Yillik",
            "kirim_file": kirim_ok,
            "chiqim_file": chiqim_bad,
        },
    )
    assert post_bad.status_code == 302
    assert ReportBatch.objects.count() == 0

    # Endi mos keluvchi Kirim va Chiqim fayllari bilan tekshiramiz
    kirim_ok.seek(0)
    chiqim_ok = SimpleUploadedFile(
        "chiqim.csv",
        b"tovar_id,tovar_nomi,miqdor,chiqim_markirovka\nK1,Shakar oq,12,M1;GHOST\n",
        content_type="text/csv",
    )
    compat_ok = client.post(
        reverse("reports:check_compatibility"),
        {"kirim_file": kirim_ok, "chiqim_file": chiqim_ok},
    )
    assert compat_ok.status_code == 200
    assert "Hujjatlar mos keldi" in compat_ok.content.decode("utf-8")

    kirim_ok.seek(0)
    chiqim_ok.seek(0)
    post_ok = client.post(
        reverse("reports:dashboard"),
        {
            "company_name": "Alohida Test MCHJ",
            "stir": "444555666",
            "year": "2026",
            "period_label": "Yillik",
            "kirim_file": kirim_ok,
            "chiqim_file": chiqim_ok,
        },
    )
    assert post_ok.status_code == 302
    batch = ReportBatch.objects.get()
    process_report_batch(batch.id)
    batch.refresh_from_db()

    assert batch.status == "COMPLETED"
    assert batch.total_items_count == 1
    item = batch.items.get()
    assert item.bosh_qoldiq_soni == Decimal("2.000")
    assert item.kirim_soni == Decimal("8.000")
    assert item.chiqim_soni == Decimal("12.000")
    assert item.farq_ortiqcha_soni == Decimal("2.000")
    assert item.farq_ortiqcha_summa == Decimal("20001.00")
    assert batch.marking_discrepancy_count == 1


@pytest.mark.django_db
def test_preview_file_and_explicit_column_mapping_summa_divided_by_soni(auth_client, settings, tmp_path):
    client = auth_client
    settings.MEDIA_ROOT = tmp_path

    # Real-time preview tekshiruvi: faqat MXIK, Markirovka, Tovar, Soni, Summa + Narxi ustunlari ko'rinishi kerak
    kirim_csv = SimpleUploadedFile(
        "kirim_custom.csv",
        b"col_code,col_mark,col_name,col_qty,col_total,extra_ignored_col\n10701001,DM1;DM2,Un oliy nav,10,150000.00,secret_extra\n",
        content_type="text/csv",
    )
    chiqim_csv = SimpleUploadedFile(
        "chiqim_custom.csv",
        b"col_code,col_mark,col_name,col_qty,col_total,extra_ignored_col\n10701001,DM1;GHOST9,Un oliy nav,14,210000.00,secret_extra\n",
        content_type="text/csv",
    )

    prev_resp = client.post(
        reverse("reports:preview_file"),
        {"role": "kirim", "kirim_file": kirim_csv},
    )
    assert prev_resp.status_code == 200
    prev_html = prev_resp.content.decode("utf-8")
    assert "Un oliy nav" in prev_html
    assert "Markirovka" in prev_html
    assert "Narxi (Summa/Soni)" in prev_html
    assert ">extra_ignored_col</th>" not in prev_html

    # Foydalanuvchi tanlagan ustunlar (jumladan Markirovka) bilan import
    kirim_csv.seek(0)
    post_resp = client.post(
        reverse("reports:dashboard"),
        {
            "company_name": "Narx Test MCHJ",
            "stir": "777888999",
            "year": "2026",
            "period_label": "Yillik",
            "kirim_file": kirim_csv,
            "chiqim_file": chiqim_csv,
            "kirim_col_mxik": "col_code",
            "kirim_col_markirovka": "col_mark",
            "kirim_col_tovar": "col_name",
            "kirim_col_soni": "col_qty",
            "kirim_col_summa": "col_total",
            "chiqim_col_mxik": "col_code",
            "chiqim_col_markirovka": "col_mark",
            "chiqim_col_tovar": "col_name",
            "chiqim_col_soni": "col_qty",
            "chiqim_col_summa": "col_total",
        },
    )
    assert post_resp.status_code == 302
    batch = ReportBatch.objects.get()
    process_report_batch(batch.id)
    batch.refresh_from_db()

    item = batch.items.get()
    assert item.tovar_id == "10701001"
    assert item.ortacha_narx == Decimal("15000.00")  # 150000 / 10 = 15000
    assert item.farq_ortiqcha_soni == Decimal("4.000")
    assert item.farq_ortiqcha_summa == Decimal("60000.00")
    assert batch.marking_discrepancy_count == 1


@pytest.mark.django_db
def test_mxik_grouping_and_preview_with_apostrophes(auth_client, settings, tmp_path):
    client = auth_client
    settings.MEDIA_ROOT = tmp_path

    kirim_csv = SimpleUploadedFile(
        "kirim_mxik.csv",
        b"MXIK,Tovar,Soni,Summa\n10701001.0,Shakar o'ram,10,120000\n",
        content_type="text/csv",
    )
    chiqim_csv = SimpleUploadedFile(
        "chiqim_mxik.csv",
        b"MXIK,\"Tovar (o'zbekcha)\",Soni,Summa\n10701001,Shakar (o'ram 1kg),15,180000\n",
        content_type="text/csv",
    )

    prev_resp = client.post(
        reverse("reports:preview_file"),
        {"role": "chiqim", "chiqim_file": chiqim_csv},
    )
    assert prev_resp.status_code == 200
    assert 'id="preview-payload-chiqim"' in prev_resp.content.decode("utf-8")

    chiqim_csv.seek(0)
    post_resp = client.post(
        reverse("reports:dashboard"),
        {
            "company_name": "MXIK MCHJ",
            "stir": "555666777",
            "year": "2026",
            "period_label": "Yillik",
            "kirim_file": kirim_csv,
            "chiqim_file": chiqim_csv,
            "chiqim_col_mxik": "MXIK",
            "chiqim_col_tovar": "Tovar (o'zbekcha)",
            "chiqim_col_soni": "Soni",
            "chiqim_col_summa": "Summa",
        },
    )
    assert post_resp.status_code == 302
    batch = ReportBatch.objects.get()
    process_report_batch(batch.id)
    batch.refresh_from_db()

    # Moddiy_Hisobot / Svod Jadval: Tovar nomi bo'yicha 2 ta alohida qator;
    # Kirimsiz sotuvlar va total_shortage_amount: MXIK ("10701001") bo'yicha 1 ta qator (kirim 10, chiqim 15 -> 5 ortiqcha)
    assert batch.total_items_count == 2
    assert set(batch.items.values_list("tovar_id", flat=True)) == {"10701001"}
    assert batch.total_shortage_amount == Decimal("60000.00")

    detail_html = client.get(reverse("reports:batch_detail", args=[batch.pk])).content.decode("utf-8")
    assert "Svod Jadval (2)" in detail_html
    assert "Kirimsiz Sotuvlar (1)" in detail_html


@pytest.mark.django_db
def test_security_xss_script_breakout_and_idor_blocked(auth_client, client, django_user_model, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path

    # 1. XSS </script> injeksiyasi preview_file da zararsizlantirilishi kerak
    xss_csv = SimpleUploadedFile(
        "xss.csv",
        b"MXIK,Tovar,Soni\n1,</script><script>alert(1)</script>,5\n",
        content_type="text/csv",
    )
    prev_resp = auth_client.post(reverse("reports:preview_file"), {"role": "kirim", "kirim_file": xss_csv})
    assert prev_resp.status_code == 200
    body = prev_resp.content.decode("utf-8")
    assert "</script><script>alert(1)</script>" not in body

    # 2. IDOR: boshqa foydalanuvchi birovning hisobotini ko'ra olmasligi (va dashboard filtrida ham chiqmasligi) kerak
    other_user = django_user_model.objects.create_user(username="other", password="secret")
    comp = Company.objects.create(name="Private MCHJ", stir="111222333")
    batch = ReportBatch.objects.create(company=comp, created_by=other_user, year=2026, status="COMPLETED")

    assert auth_client.get(reverse("reports:batch_detail", args=[batch.pk])).status_code == 404
    assert auth_client.get(reverse("reports:export_excel", args=[batch.pk])).status_code == 404
    assert auth_client.post(reverse("reports:delete_batch", args=[batch.pk])).status_code == 404
    dash_html = auth_client.get(reverse("reports:dashboard") + "?stir=111222333").content.decode("utf-8")
    assert "Private MCHJ" not in dash_html
    assert "Davrlararo Solishtirish" not in dash_html

    # 3. Boshqa foydalanuvchi bir xil STIR yuborganda mavjud korxona nomini o'zgartira olmasligi +
    #    qo'lda tanlangan Soni ustuni fayldagi "Kirim" ustunidan ustun bo'lishi kerak
    k_override = SimpleUploadedFile(
        "override_k.csv",
        b"MXIK,Tovar,Kirim,HaqiqiySoni,Summa\nOV1,Un,999,10,100000\n",
        content_type="text/csv",
    )
    c_override = SimpleUploadedFile(
        "override_c.csv",
        b"MXIK,Tovar,Chiqim,HaqiqiySoni,Summa\nOV1,Un,888,4,60000\n",
        content_type="text/csv",
    )
    auth_client.post(
        reverse("reports:dashboard"),
        {
            "company_name": "Hijacked Name",
            "stir": "111222333",
            "year": "2026",
            "period_label": "Yillik",
            "kirim_file": k_override,
            "chiqim_file": c_override,
            "kirim_col_mxik": "MXIK",
            "kirim_col_tovar": "Tovar",
            "kirim_col_soni": "HaqiqiySoni",
            "kirim_col_summa": "Summa",
            "chiqim_col_mxik": "MXIK",
            "chiqim_col_tovar": "Tovar",
            "chiqim_col_soni": "HaqiqiySoni",
            "chiqim_col_summa": "Summa",
        },
    )
    comp.refresh_from_db()
    assert comp.name == "Private MCHJ"
    my_batch = ReportBatch.objects.filter(created_by__username="auditor").get()
    process_report_batch(my_batch.id)
    ov_item = my_batch.items.get()
    assert ov_item.kirim_soni == Decimal("10.000")
    assert ov_item.chiqim_soni == Decimal("4.000")
    assert ov_item.farq_qoldiq_soni == Decimal("6.000")


@pytest.mark.django_db
def test_fractional_mavjud_and_delete_batch(auth_client, django_user_model, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    user = django_user_model.objects.get(username="auditor")
    comp = Company.objects.create(name="Kasr MCHJ", stir="222333444")
    saved_file = SimpleUploadedFile("to_delete.csv", b"MXIK,Tovar,Soni\n1,A,1\n", content_type="text/csv")
    batch = ReportBatch.objects.create(
        company=comp, created_by=user, year=2026, status="COMPLETED", uploaded_file=saved_file
    )
    saved_path = batch.uploaded_file.path
    assert tmp_path.joinpath(batch.uploaded_file.name).exists()
    item = MaterialLineItem.objects.create(
        batch=batch,
        tovar_id="M1",
        tovar_nomi_kirill="Шоколад",
        ortacha_narx=Decimal("100.00"),
        bosh_qoldiq_soni=Decimal("10.500"),
        bosh_qoldiq_summa=Decimal("1050.00"),
        kirim_soni=Decimal("2.250"),
        kirim_summa=Decimal("225.00"),
        chiqim_soni=Decimal("15.000"),
        chiqim_summa=Decimal("1500.00"),
        farq_qoldiq_soni=Decimal("0.000"),
        farq_qoldiq_summa=Decimal("0.00"),
        farq_ortiqcha_soni=Decimal("2.250"),
        farq_ortiqcha_summa=Decimal("225.00"),
    )
    assert item.mavjud_soni == Decimal("12.750")

    detail_resp = auth_client.get(reverse("reports:batch_detail", args=[batch.pk]))
    assert detail_resp.status_code == 200
    body = detail_resp.content.decode("utf-8")
    # UI da barcha raqamlar butun (int) ko'rinishida chiqadi: 12.750 -> 13
    assert ">13<" in body
    assert 'role="tab"' in body and 'role="tabpanel"' in body
    assert "cdn.tailwindcss.com" not in body and "unpkg.com" not in body

    # GET o'chirishga ruxsat bermasligi, POST esa o'chirishi kerak
    del_url = reverse("reports:delete_batch", args=[batch.pk])
    assert auth_client.get(del_url).status_code == 405
    assert auth_client.post(del_url).status_code == 302
    assert not ReportBatch.objects.filter(pk=batch.pk).exists()
    assert not tmp_path.joinpath(saved_path).exists()


@pytest.mark.django_db
def test_failed_batch_records_error_status_and_ai_fallback(monkeypatch, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    bad_csv = tmp_path / "broken.csv"
    bad_csv.write_text("foo,bar\n1,2\n", encoding="utf-8")

    comp = Company.objects.create(name="Xato MCHJ", stir="666777888")
    batch = ReportBatch.objects.create(company=comp, year=2026, uploaded_file=str(bad_csv))
    batch.uploaded_file.name = str(bad_csv)
    batch.save(update_fields=["uploaded_file"])

    with pytest.raises(ValueError):
        process_report_batch(batch.id)
    batch.refresh_from_db()
    assert batch.status == "FAILED"
    assert "tovar nomi" in batch.error_message

    # AI API xato berganda deterministik CFO xulosasiga tushishi kerak
    from reports.services import ai_advisor
    import google.genai as genai_mod

    settings.GEMINI_API_KEY = "fake-test-key"

    def _boom(*args, **kwargs):
        raise RuntimeError("network down")

    monkeypatch.setattr(genai_mod, "Client", _boom)
    summary = ai_advisor.generate_ai_summary(batch, [], [])
    assert "Iqtisodiy Audit Xulosasi" in summary
    assert "DIO" in summary


@pytest.mark.django_db
def test_password_reset_flow(client, django_user_model, mailoutbox):
    import re

    user = django_user_model.objects.create_user(
        username="reset_user",
        email="reset@example.com",
        password="OldPassword123!",
    )
    login_html = client.get(reverse("login")).content.decode("utf-8")
    assert reverse("password_reset") in login_html

    resp = client.post(reverse("password_reset"), {"email": "reset@example.com"})
    assert resp.status_code == 302
    assert len(mailoutbox) == 1
    assert "Sizning loginingiz: reset_user" in mailoutbox[0].body

    match = re.search(r"https?://[^/\s]+(/accounts/reset/[^\s]+)", mailoutbox[0].body)
    assert match, mailoutbox[0].body
    confirm_url = match.group(1)

    # Django confirm view token'ni sessiyaga o'tkazib set-password URL ga redirect qiladi va loginni ko'rsatadi
    get_resp = client.get(confirm_url, follow=True)
    assert get_resp.status_code == 200
    assert "reset_user" in get_resp.content.decode("utf-8")
    set_url = get_resp.redirect_chain[-1][0]

    post_resp = client.post(
        set_url,
        {"new_password1": "NewStrongPass2026!", "new_password2": "NewStrongPass2026!"},
        follow=True,
    )
    assert post_resp.status_code == 200
    assert "Parol muvaffaqiyatli yangilandi" in post_resp.content.decode("utf-8")

    user.refresh_from_db()
    assert user.check_password("NewStrongPass2026!")
    assert not user.check_password("OldPassword123!")

    # Yangi parol bilan ham login, ham ro'yxatdan o'tgan email orqali kirish ishlashi kerak
    assert client.login(username="reset_user", password="NewStrongPass2026!")
    client.logout()
    assert client.login(username="RESET@example.com", password="NewStrongPass2026!")

    # Admin formasi takroriy email biriktirishni bloklashi kerak
    from reports.admin import UniqueEmailUserChangeForm

    second = django_user_model.objects.create_user(username="second_user", password="OldPassword123!")
    bad_form = UniqueEmailUserChangeForm(
        data={"username": "second_user", "email": "RESET@example.com", "date_joined": second.date_joined},
        instance=second,
    )
    assert not bad_form.is_valid()
    assert "email" in bad_form.errors


def test_whitenoise_serves_static_in_production_without_collectstatic(settings, tmp_path):
    """DEBUG=False va staticfiles/ yo'q bo'lsa ham (masalan Replit) CSS/JS/ikonka 200 qaytarishi kerak."""
    from django.core.handlers.wsgi import WSGIHandler
    from django.test import RequestFactory
    from whitenoise.middleware import WhiteNoiseMiddleware

    settings.DEBUG = False
    settings.STATIC_ROOT = tmp_path / "missing_staticfiles"
    settings.WHITENOISE_USE_FINDERS = True

    mw = WhiteNoiseMiddleware(WSGIHandler())
    rf = RequestFactory()

    for path, expected_snippet in (
        ("/static/reports/vendor/tailwindcss.js", b"tailwind"),
        ("/static/reports/vendor/htmx.min.js", b"htmx"),
        ("/static/reports/vendor/alpine.min.js", b"Alpine"),
        ("/static/reports/img/favicon.svg", b"<svg"),
        ("/static/reports/img/favicon.ico", b"\x00\x00\x01\x00"),
        ("/static/reports/img/icon-192.png", b"\x89PNG"),
        ("/static/reports/img/icon-512.png", b"\x89PNG"),
        ("/static/reports/site.webmanifest", b"Mat-Hisobot"),
    ):
        resp = mw(rf.get(path))
        assert resp.status_code == 200
        body = b"".join(resp.streaming_content) if getattr(resp, "streaming", False) else resp.content
        assert expected_snippet.lower() in body.lower()


@pytest.mark.django_db
def test_optional_bosh_file_preview_compatibility_upload_and_delete(client, django_user_model, monkeypatch, settings, tmp_path):
    """Ixtiyoriy Boshlang'ich qoldiq hujjati preview, moslik, hisob-kitob, markirovka va o'chirishda to'g'ri ishlashi kerak."""
    from pathlib import Path
    from django.core.files.uploadedfile import SimpleUploadedFile

    settings.MEDIA_ROOT = tmp_path / "media_bosh"
    user = django_user_model.objects.create_user(username="bosh_tester", password="Password123!")
    client.force_login(user)

    monkeypatch.setattr("reports.views.async_task", lambda func, bid: process_report_batch(bid))

    bosh_csv = (
        "MXIK,Tovar nomi,Soni,Summa,Markirovka\n"
        "01010001001000001,Shakar oq,10,100000,DM1;DM2\n"
        "01010001001000002,Choy qora,5,75000,\n"
    ).encode("utf-8")
    kirim_csv = (
        "MXIK,Tovar nomi,Soni,Summa,Markirovka\n"
        "01010001001000001,Shakar oq,5,65000,DM3\n"
    ).encode("utf-8")
    chiqim_csv = (
        "MXIK,Tovar nomi,Soni,Summa,Markirovka\n"
        "01010001001000001,Shakar oq,12,240000,DM1;DM3\n"
        "01010001001000002,Choy qora,3,60000,\n"
    ).encode("utf-8")

    # 1. Preview role="bosh"
    prev_resp = client.post(
        reverse("reports:preview_file"),
        {"role": "bosh", "bosh_file": SimpleUploadedFile("bosh.csv", bosh_csv, content_type="text/csv")},
    )
    assert prev_resp.status_code == 200
    prev_html = prev_resp.content.decode("utf-8")
    assert "Boshlang&#x27;ich qoldiq (ixtiyoriy)" in prev_html
    assert 'name="bosh_col_tovar"' in prev_html

    # 2. Check compatibility with optional bosh_file
    compat_resp = client.post(
        reverse("reports:check_compatibility"),
        {
            "bosh_file": SimpleUploadedFile("bosh.csv", bosh_csv, content_type="text/csv"),
            "kirim_file": SimpleUploadedFile("kirim.csv", kirim_csv, content_type="text/csv"),
            "chiqim_file": SimpleUploadedFile("chiqim.csv", chiqim_csv, content_type="text/csv"),
            "bosh_col_mxik": "MXIK",
            "bosh_col_tovar": "Tovar nomi",
            "bosh_col_soni": "Soni",
            "bosh_col_summa": "Summa",
            "bosh_col_markirovka": "Markirovka",
        },
    )
    assert compat_resp.status_code == 200
    compat_html = compat_resp.content.decode("utf-8")
    assert "Hujjatlar mos keldi" in compat_html
    assert "Boshlang'ich qoldiq ustunlari:" in compat_html

    # 3. Dashboard POST with bosh_file + kirim_file + chiqim_file
    up_resp = client.post(
        reverse("reports:dashboard"),
        {
            "company_name": "Bosh Qoldiq Test MCHJ",
            "stir": "309887766",
            "year": "2026",
            "period_label": "Yillik",
            "bosh_file": SimpleUploadedFile("bosh.csv", bosh_csv, content_type="text/csv"),
            "kirim_file": SimpleUploadedFile("kirim.csv", kirim_csv, content_type="text/csv"),
            "chiqim_file": SimpleUploadedFile("chiqim.csv", chiqim_csv, content_type="text/csv"),
            "bosh_col_mxik": "MXIK",
            "bosh_col_tovar": "Tovar nomi",
            "bosh_col_soni": "Soni",
            "bosh_col_summa": "Summa",
            "bosh_col_markirovka": "Markirovka",
        },
    )
    assert up_resp.status_code == 302
    batch = ReportBatch.objects.get(company__stir="309887766")
    assert batch.status == "COMPLETED"
    assert batch.bosh_file
    bosh_disk_path = Path(batch.bosh_file.path)
    assert bosh_disk_path.exists()

    by_id = {it.tovar_id: it for it in batch.items.all()}
    # Shakar: bosh=10 (100k) + kirim=5 (65k) -> avg=11,000; chiqim=12 -> qoldiq=3, ortiqcha=0
    shakar = by_id["01010001001000001"]
    assert shakar.bosh_qoldiq_soni == Decimal("10.000")
    assert shakar.kirim_soni == Decimal("5.000")
    assert shakar.chiqim_soni == Decimal("12.000")
    assert shakar.farq_qoldiq_soni == Decimal("3.000")
    assert shakar.farq_ortiqcha_soni == Decimal("0.000")
    assert shakar.ortacha_narx == Decimal("11000.00")

    # Choy: faqat bosh=5 (75k -> avg=15,000), kirim=0, chiqim=3 -> qoldiq=2, ortiqcha=0
    choy = by_id["01010001001000002"]
    assert choy.bosh_qoldiq_soni == Decimal("5.000")
    assert choy.kirim_soni == Decimal("0.000")
    assert choy.chiqim_soni == Decimal("3.000")
    assert choy.farq_qoldiq_soni == Decimal("2.000")
    assert choy.farq_ortiqcha_soni == Decimal("0.000")
    assert choy.ortacha_narx == Decimal("15000.00")
    assert batch.total_shortage_amount == Decimal("0.00")

    # Markirovka: bosh=[DM1, DM2], kirim=[DM3], chiqim=[DM1, DM3] -> qoldiq=[DM2], ghost=[]
    m = batch.marking_records.get(tovar_id="01010001001000001")
    assert m.bosh_markirovka_soni == 2
    assert m.qoldiq_markirovkalar == ["DM2"]
    assert m.noma_lum_chiqim_markirovkalar == []

    # 4. O'chirishda bosh_file ham diskdan o'chirilishi kerak
    del_resp = client.post(reverse("reports:delete_batch", args=[batch.pk]))
    assert del_resp.status_code == 302
    assert not bosh_disk_path.exists()


@pytest.mark.django_db
def test_immutable_ledger_storno_on_reprocess_and_reconciliation_excel(client, django_user_model, settings, tmp_path):
    """Qayta ishlashda eski ledger o'chirilmaydi — storno qilinadi, Excel da Nazorat_Tekshiruvi varag'i chiqadi."""
    from io import BytesIO
    import openpyxl
    from django.core.files.uploadedfile import SimpleUploadedFile
    from reports.models import Company, InventoryLedgerEntry, ProductSKU

    settings.MEDIA_ROOT = tmp_path / "media_ledger"
    user = django_user_model.objects.create_user(username="ledger_user", password="Password123!")
    client.force_login(user)

    company = Company.objects.create(name="Ledger MCHJ", stir="309112233")
    csv_bytes = (
        "MXIK,Tovar nomi,Kirim,Chiqim,Summa\n"
        "08507001009000000,Akkumulyator 50L,3,1,1000000\n"
        "08507001009000000,Akkumulyator 75L,2,0,1600000\n"
    ).encode("utf-8")
    batch = ReportBatch.objects.create(
        company=company,
        created_by=user,
        year=2026,
        uploaded_file=SimpleUploadedFile("ledger.csv", csv_bytes, content_type="text/csv"),
    )

    process_report_batch(batch.id)
    batch.refresh_from_db()
    assert batch.reconciliation_report["status"] == "OK - Mos"
    assert ProductSKU.objects.filter(company=company).count() == 2
    first_count = InventoryLedgerEntry.objects.filter(batch=batch, is_storno=False).count()
    assert first_count == 3  # 2 KIRIM + 1 CHIQIM

    # Qayta ishlash: eski yozuvlar o'chirilmasdan storno qilinishi kerak
    process_report_batch(batch.id)
    assert InventoryLedgerEntry.objects.filter(batch=batch, is_storno=True).count() == first_count
    assert InventoryLedgerEntry.objects.filter(batch=batch, is_storno=False).count() == first_count * 2
    # Net ledger kirim summasi == 2,600,000.00
    net_kirim = sum(
        e.total_summa
        for e in InventoryLedgerEntry.objects.filter(batch=batch)
        if e.entry_type == "KIRIM" or (e.is_storno and e.storno_of and e.storno_of.entry_type == "KIRIM")
    )
    assert net_kirim == Decimal("2600000.00")

    # Detail UI va Excel eksportda Nazorat_Tekshiruvi mavjud bo'lishi kerak
    detail_resp = client.get(reverse("reports:batch_detail", args=[batch.pk]))
    assert detail_resp.status_code == 200
    assert "OK - Mos" in detail_resp.content.decode("utf-8")

    exp_resp = client.get(reverse("reports:export_excel", args=[batch.pk]))
    assert exp_resp.status_code == 200
    wb = openpyxl.load_workbook(BytesIO(b"".join(exp_resp.streaming_content)), data_only=False)
    assert "Nazorat_Tekshiruvi" in wb.sheetnames
    assert wb["Nazorat_Tekshiruvi"]["E6"].value == "0.00"


@pytest.mark.django_db
def test_vat_payer_dashboard_upload_uses_net_cost_without_vat(client, django_user_model, monkeypatch, settings, tmp_path):
    """QQS to'lovchi (vat_payer=1) rejimida dashboard yuklash QQSsiz tannarx (Стоимость поставки) ni olishi kerak."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    settings.MEDIA_ROOT = tmp_path / "media_vat"
    user = django_user_model.objects.create_user(username="vat_user", password="Password123!")
    client.force_login(user)
    monkeypatch.setattr("reports.views.async_task", lambda func, bid: process_report_batch(bid))

    kirim_csv = (
        "MXIK,Примечание к товару,Количество,Стоимость поставки,Сумма НДС,Стоимость поставки с учётом НДС\n"
        "08507001009000000,Akkumulyator 60Ah,2,1000000,120000,1120000\n"
    ).encode("utf-8")
    chiqim_csv = (
        "MXIK,Маҳсулот номи,Миқдори,Нархи\n"
        "08507001009000000,Akkumulyator 60Ah,1,700000\n"
    ).encode("utf-8")

    resp = client.post(
        reverse("reports:dashboard"),
        {
            "company_name": "QQS Tolovchi MCHJ",
            "stir": "309554433",
            "year": "2026",
            "period_label": "Yillik",
            "vat_payer": "1",
            "kirim_file": SimpleUploadedFile("k_vat.csv", kirim_csv, content_type="text/csv"),
            "chiqim_file": SimpleUploadedFile("c_vat.csv", chiqim_csv, content_type="text/csv"),
        },
    )
    assert resp.status_code == 302
    batch = ReportBatch.objects.get(company__stir="309554433")
    assert batch.column_config["vat_payer"] is True
    it = batch.items.get()
    # QQSsiz tannarx: 1,000,000 / 2 = 500,000 (1,120,000 / 2 = 560,000 EMAS!)
    assert it.kirim_summa == Decimal("1000000.00")
    assert it.ortacha_narx == Decimal("500000.00")
    assert it.farq_qoldiq_summa == Decimal("500000.00")
