"""Enterprise SaaS imkoniyatlari testlari: carry-over, EHF JSON, RBAC, drill-down, SKU merge, health, API v1, write_only."""

from decimal import Decimal
import json

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
import openpyxl
import pytest

from reports.models import APIKey, Company, CompanyMembership, InventoryLedgerEntry, MaterialLineItem, ReportBatch
from reports.services.audit_engine import process_separate_files
from reports.services.excel_builder import build_report_workbook
from reports.services.notifier import notify_batch_result
from reports.tasks import process_report_batch

User = get_user_model()


def _make_csv_bytes(headers: list[str], rows: list[list]) -> bytes:
    lines = [",".join(headers)]
    for r in rows:
        lines.append(",".join(str(x) for x in r))
    return ("\n".join(lines) + "\n").encode("utf-8")


@pytest.mark.django_db
def test_health_endpoint_returns_ok(client):
    resp = client.get("/health/")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["db"] == "ok"


@pytest.mark.django_db
def test_ehf_json_import_and_carryover_flow(tmp_path):
    kirim_json = {
        "FacturaDate": "2026-02-10",
        "ProductList": {
            "Products": [
                {
                    "CatalogCode": "02710005002000000",
                    "Name": "Motor moyi 10W40",
                    "MeasureName": "dona",
                    "Count": 10,
                    "Summa": 50000,
                    "DeliverySum": 500000,
                    "VatSum": 60000,
                    "DeliverySumWithVat": 560000,
                    "Marks": {"Kiz": ["KM001", "KM002"]},
                }
            ]
        },
    }
    chiqim_json = {
        "FacturaDate": "2026-02-20",
        "ProductList": {
            "Products": [
                {
                    "CatalogCode": "02710005002000000",
                    "Name": "Motor moyi 10W40",
                    "MeasureName": "dona",
                    "Count": 4,
                    "Summa": 70000,
                    "DeliverySum": 280000,
                    "VatSum": 33600,
                    "DeliverySumWithVat": 313600,
                    "Marks": {"Kiz": ["KM001"]},
                }
            ]
        },
    }
    k_path = tmp_path / "kirim.json"
    c_path = tmp_path / "chiqim.json"
    k_path.write_text(json.dumps(kirim_json), encoding="utf-8")
    c_path.write_text(json.dumps(chiqim_json), encoding="utf-8")

    # 1-davr (QQS to'lovchi: QQSsiz 500 000 so'm)
    res1 = process_separate_files(k_path, c_path, report_year=2026, vat_payer=True)
    assert len(res1["items"]) == 1
    it1 = res1["items"][0]
    assert it1["kirim_soni"] == Decimal("10")
    assert it1["kirim_summa"] == Decimal("500000.00")
    assert it1["farq_qoldiq_soni"] == Decimal("6")
    assert res1["marking_records"][0]["qoldiq_markirovkalar"] == ["KM002"]

    # 2-davr: 1-davr yakuniy qoldig'i (6 dona, KM002) avtomatik boshlang'ich qoldiqqa ko'chadi
    k2_path = tmp_path / "kirim2.csv"
    c2_path = tmp_path / "chiqim2.csv"
    k2_path.write_bytes(_make_csv_bytes(["MXIK", "Tovar nomi", "Soni", "Narx", "Markirovka"], []))
    c2_path.write_bytes(_make_csv_bytes(["MXIK", "Tovar nomi", "Soni", "Narx", "Markirovka"], [["02710005002000000", "Motor moyi 10W40", 5, 70000, "KM002"]]))
    res2 = process_separate_files(
        k2_path,
        c2_path,
        report_year=2026,
        carryover_items=res1["items"],
        carryover_markings=res1["marking_records"],
    )
    it2 = res2["items"][0]
    assert it2["bosh_qoldiq_soni"] == Decimal("6")
    assert it2["chiqim_soni"] == Decimal("5")
    assert it2["farq_qoldiq_soni"] == Decimal("1")
    assert it2["farq_ortiqcha_soni"] == Decimal("0")
    assert res2["marking_records"][0]["qoldiq_markirovkalar"] == []


@pytest.mark.django_db
def test_rbac_team_drilldown_sku_merge_reprocess_print_and_api(client, monkeypatch):
    monkeypatch.setattr("reports.views.async_task", lambda fn, bid: process_report_batch(bid))
    monkeypatch.setattr("reports.team_views.async_task", lambda fn, bid: process_report_batch(bid))
    monkeypatch.setattr("reports.api_views.async_task", lambda fn, bid: process_report_batch(bid))

    # 1. Ro'yxatdan o'tish
    reg = client.post(
        reverse("register"),
        {"username": "owner1", "email": "owner1@test.uz", "password1": "Str0ngPass!2026", "password2": "Str0ngPass!2026"},
    )
    assert reg.status_code == 302
    owner = User.objects.get(username="owner1")

    viewer = User.objects.create_user(username="viewer1", email="viewer1@test.uz", password="Str0ngPass!2026")

    # 2. Yuklash (2 ta tovar: bittasi MXIK siz -> needs_review=True)
    csv_data = _make_csv_bytes(
        ["MXIK", "Tovar nomi", "Boshlangich qoldiq", "Kirim", "Chiqim", "Narx"],
        [
            ["1001001", "Shakar 1kg", 0, 10, 4, 12000],
            ["", "Shakar paket", 0, 0, 2, 12000],
        ],
    )
    resp = client.post(
        reverse("reports:dashboard"),
        {
            "company_name": "Alpha Trade",
            "stir": "301234567",
            "year": "2026",
            "period_label": "I chorak",
            "file": SimpleUploadedFile("combined.csv", csv_data, content_type="text/csv"),
        },
    )
    assert resp.status_code == 302
    batch = ReportBatch.objects.get(company__stir="301234567")
    assert batch.status == "COMPLETED"
    assert batch.items.count() == 2

    # 3. Ledger drill-down
    item1 = batch.items.get(tovar_id="1001001")
    item2 = batch.items.get(tovar_id="")
    assert item2.needs_review is True
    drill = client.get(reverse("reports:ledger_drilldown", args=[batch.pk, item1.internal_sku]))
    assert drill.status_code == 200
    assert "Shakar 1kg" in drill.content.decode("utf-8")

    # 4. Tasdiqlash (confirm-review) va qo'lda SKU birlashtirish (merge-sku)
    conf = client.post(reverse("reports:confirm_item_review", args=[batch.pk, item2.pk]), HTTP_HX_REQUEST="true")
    assert conf.status_code == 200
    item2.refresh_from_db()
    assert item2.needs_review is False

    merge = client.post(
        reverse("reports:merge_item_sku", args=[batch.pk]),
        {"source_item_id": str(item2.pk), "target_item_id": str(item1.pk)},
    )
    assert merge.status_code == 302
    assert batch.items.count() == 1
    item1.refresh_from_db()
    assert item1.chiqim_soni == Decimal("6")
    assert item1.farq_qoldiq_soni == Decimal("4")

    # 5. Print / PDF summary
    pr = client.get(reverse("reports:print_summary", args=[batch.pk]))
    assert pr.status_code == 200
    assert "ABC Tahlili" in pr.content.decode("utf-8")

    # 6. Qayta hisoblash (STORNO bilan)
    rep = client.post(reverse("reports:reprocess_batch", args=[batch.pk]))
    assert rep.status_code == 302
    assert InventoryLedgerEntry.objects.filter(batch=batch, is_storno=True).exists()

    # 7. RBAC: viewer1 ni VIEWER qilib qo'shish
    CompanyMembership.objects.create(user=viewer, company=batch.company, role="VIEWER")
    client.force_login(viewer)
    assert client.get(reverse("reports:batch_detail", args=[batch.pk])).status_code == 200
    assert client.post(reverse("reports:delete_batch", args=[batch.pk])).status_code == 302
    assert ReportBatch.objects.filter(pk=batch.pk).exists()  # VIEWER o'chira olmaydi

    # 8. REST API v1
    assert client.get("/api/v1/batches/").status_code == 401
    api_key = APIKey.objects.create(user=owner, name="1C", key="mh_test_key_1234567890")
    headers = {"HTTP_AUTHORIZATION": f"Bearer {api_key.key}"}
    api_list = client.get("/api/v1/batches/", **headers)
    assert api_list.status_code == 200
    assert api_list.json()["results"][0]["id"] == batch.pk
    api_exp = client.get(f"/api/v1/batches/{batch.pk}/export/", **headers)
    assert api_exp.status_code == 200

    # 9. Notifier (sozlanmagan bo'lsa ham xato bermaydi)
    notify_batch_result(batch)


def test_write_only_large_excel_export():
    items = [
        {
            "tovar_id": "1001001",
            "tovar_nomi_kirill": "Tovar A",
            "birligi": "dona",
            "bosh_qoldiq_soni": Decimal("2"),
            "bosh_qoldiq_summa": Decimal("20000"),
            "kirim_soni": Decimal("5"),
            "kirim_summa": Decimal("50000"),
            "chiqim_soni": Decimal("8"),
            "chiqim_summa": Decimal("80000"),
            "ortacha_narx": Decimal("10000"),
        }
    ]
    out = build_report_workbook(
        company_name="Big Co",
        company_stir="123456789",
        year=2026,
        items=items,
        marking_records=[],
        reconciliation={"status": "OK", "totals": {"kirim_diff": "0.00"}},
        use_write_only=True,
    )
    wb = openpyxl.load_workbook(out)
    assert set(wb.sheetnames) >= {
        "Moddiy_Hisobot",
        "MXIK_Jamlama",
        "Kirimsiz_Sotuv_Tahlili",
        "Markirovka_Materiallar",
        "Markirovka_Kamchiliklari",
        "Nazorat_Tekshiruvi",
    }
