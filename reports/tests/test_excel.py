from decimal import Decimal
import openpyxl

from reports.services.excel_builder import build_report_workbook


def test_build_report_workbook_three_sheets_and_formulas():
    items = [
        {
            "tovar_id": "101",
            "tovar_nomi_kirill": "Шакар оқ",
            "bosh_qoldiq_soni": Decimal("10.000"),
            "kirim_soni": Decimal("5.000"),
            "chiqim_soni": Decimal("20.000"),
            "ortacha_narx": Decimal("12000.50"),
        }
    ]
    marking_records = [
        {
            "tovar_id": "101",
            "tovar_nomi_kirill": "Шакар оқ",
            "bosh_markirovka_soni": 1,
            "bosh_markirovkalar": ["M1"],
            "kirim_tovar_soni": Decimal("5.000"),
            "kirim_markirovka_soni": 4,
            "kirim_markirovkalar": ["M2", "M3", "M4", "M5"],
            "chiqim_tovar_soni": Decimal("20.000"),
            "chiqim_markirovka_soni": 2,
            "chiqim_markirovkalar": ["M1", "GHOST"],
            "qoldiq_markirovka_soni": 4,
            "qoldiq_markirovkalar": ["M2", "M3", "M4", "M5"],
            "has_discrepancy": True,
            "kirim_farqi": Decimal("-1"),
            "chiqim_farqi": Decimal("-18"),
            "noma_lum_chiqim_markirovkalar": ["GHOST"],
            "kamchilik_sababi": "Kirim tafovuti; Ghost Marking",
        }
    ]

    stream = build_report_workbook("Baraka Savdo", "123456789", 2026, items, marking_records)
    wb = openpyxl.load_workbook(stream, data_only=False)

    assert wb.sheetnames == [
        "Moddiy_Hisobot",
        "MXIK_Jamlama",
        "Kirimsiz_Sotuv_Tahlili",
        "Markirovka_Materiallar",
        "Markirovka_Kamchiliklari",
    ]

    ws_mh = wb["Moddiy_Hisobot"]
    assert ws_mh["A1"].value == "Moddiy Hisobot - Baraka Savdo"
    assert ws_mh["A4"].value == "Mahsulot nomi"
    assert ws_mh["A6"].value == "Шакар оқ"
    assert ws_mh["D6"].value == "=C6*I6"
    assert ws_mh["J6"].value == "=C6+E6-G6"
    assert ws_mh["A7"].value == "JAMI"
    assert ws_mh["K8"].value == '=SUMIF(K6:K6, ">0")'
    assert ws_mh["K9"].value == '=ABS(SUMIF(K6:K6, "<0"))'

    ws_mx = wb["MXIK_Jamlama"]
    assert ws_mx["B4"].value == "MXIK (IKPU) Kodi"
    assert ws_mx["B6"].value == "101"
    assert ws_mx["L6"].value == "=F6+H6-J6"
    assert ws_mx["A7"].value == "JAMI:"

    ws1 = wb["Kirimsiz_Sotuv_Tahlili"]
    assert '"Baraka Savdo" (STIR: 123456789) MCHJ tomonidan 2026 yil davomida Kirimsiz sotilgan tovarlar taxlili' == ws1["A1"].value
    assert ws1["A2"].value == "MXIK"
    assert ws1["A4"].value == "101"
    assert ws1["D4"].value == "=C4*I4"
    assert ws1["J4"].value == "=MAX(C4+E4-G4, 0)"
    assert ws1["L4"].value == "=MAX(G4-(C4+E4), 0)"
    assert ws1["B5"].value == "JAMI"
    assert ws1["M5"].value == "=SUM(M4:M4)"
    assert ws1["I4"].number_format == "#,##0.00"

    ws3 = wb["Markirovka_Kamchiliklari"]
    assert ws3["A2"].value == "101"
    assert ws3["I2"].value == "GHOST"
    assert ws3["A2"].fill.start_color.rgb.endswith("FFEBEB")


def test_excel_formula_injection_is_neutralized():
    items = [
        {
            "tovar_id": "=1+1",
            "tovar_nomi_kirill": "=CMD|'/C calc'!A0",
            "bosh_qoldiq_soni": Decimal("0"),
            "kirim_soni": Decimal("1"),
            "chiqim_soni": Decimal("2"),
            "ortacha_narx": Decimal("100"),
        }
    ]
    marking = [
        {
            "tovar_id": "=1+1",
            "tovar_nomi_kirill": "+SUM(A1:A2)",
            "bosh_markirovka_soni": 0,
            "bosh_markirovkalar": [],
            "kirim_tovar_soni": Decimal("1"),
            "kirim_markirovka_soni": 0,
            "kirim_markirovkalar": [],
            "chiqim_tovar_soni": Decimal("2"),
            "chiqim_markirovka_soni": 1,
            "chiqim_markirovkalar": ["=GHOST"],
            "qoldiq_markirovka_soni": 0,
            "qoldiq_markirovkalar": [],
            "has_discrepancy": True,
            "kirim_farqi": Decimal("-1"),
            "chiqim_farqi": Decimal("-1"),
            "noma_lum_chiqim_markirovkalar": ["=GHOST"],
            "kamchilik_sababi": "@cmd",
        }
    ]
    stream = build_report_workbook("Test", "123", 2026, items, marking)
    wb = openpyxl.load_workbook(stream, data_only=False)
    assert wb["Moddiy_Hisobot"]["A6"].value == "'=CMD|'/C calc'!A0"
    assert wb["Kirimsiz_Sotuv_Tahlili"]["A4"].value == "'=1+1"
    assert wb["Kirimsiz_Sotuv_Tahlili"]["B4"].value == "'=CMD|'/C calc'!A0"
    assert wb["Markirovka_Materiallar"]["A2"].value == "'=1+1"
    assert wb["Markirovka_Materiallar"]["B2"].value == "'+SUM(A1:A2)"
    assert wb["Markirovka_Kamchiliklari"]["A2"].value == "'=1+1"
    assert wb["Markirovka_Kamchiliklari"]["B2"].value == "'+SUM(A1:A2)"
    assert wb["Markirovka_Kamchiliklari"]["J2"].value == "'@cmd"


def test_excel_moddiy_by_name_and_mxik_jamlama_and_kirimsiz_by_mxik():
    items = [
        {
            "tovar_id": "03926001204000000",
            "tovar_nomi_kirill": "Бачок расширительный Дамас",
            "birligi": "dona",
            "bosh_qoldiq_soni": Decimal("0"),
            "kirim_soni": Decimal("10"),
            "chiqim_soni": Decimal("0"),
            "ortacha_narx": Decimal("20000.00"),
        },
        {
            "tovar_id": "03926001204000000",
            "tovar_nomi_kirill": "Ручка двери Дамас",
            "birligi": "dona",
            "bosh_qoldiq_soni": Decimal("0"),
            "kirim_soni": Decimal("0"),
            "chiqim_soni": Decimal("15"),
            "ortacha_narx": Decimal("10000.00"),
        },
    ]
    stream = build_report_workbook("Avto MCHJ", "123456789", 2026, items, [])
    wb = openpyxl.load_workbook(stream, data_only=False)

    # 1-varaq: Moddiy_Hisobot — Tovar nomi bo'yicha 2 ta alohida qator
    ws_mh = wb["Moddiy_Hisobot"]
    assert ws_mh["A6"].value == "Бачок расширительный Дамас"
    assert ws_mh["E6"].value == 10.0
    assert ws_mh["A7"].value == "Ручка двери Дамас"
    assert ws_mh["G7"].value == 15.0
    assert ws_mh["A8"].value == "JAMI"

    # 2-varaq: MXIK_Jamlama — MXIK bo'yicha 1 ta qator (2 xil tovar turi)
    ws_mx = wb["MXIK_Jamlama"]
    assert ws_mx["B6"].value == "03926001204000000"
    assert ws_mx["E6"].value == 2
    assert ws_mx["H6"].value == 10.0
    assert ws_mx["J6"].value == 15.0

    # 3-varaq: Kirimsiz_Sotuv_Tahlili — MXIK bo'yicha 1 ta qator (kirim 10, chiqim 15, BHMS 4 narx 20000)
    ws_ks = wb["Kirimsiz_Sotuv_Tahlili"]
    assert ws_ks["A4"].value == "03926001204000000"
    assert ws_ks["E4"].value == 10.0
    assert ws_ks["G4"].value == 15.0
    assert ws_ks["I4"].value == 20000.0
    assert ws_ks["B5"].value == "JAMI"


def test_excel_moddiy_hisobot_uses_exact_document_sums_and_balance_formula():
    """Bosh va Kirim narxlari har xil bo'lganda Excel Moddiy_Hisobot haqiqiy hujjat summalarini saqlashi kerak."""
    items = [
        {
            "tovar_id": "08507001009000000",
            "tovar_nomi_kirill": "Akkumulyator 50L",
            "birligi": "dona",
            "bosh_qoldiq_soni": Decimal("10.000"),
            "bosh_qoldiq_summa": Decimal("100000.00"),
            "kirim_soni": Decimal("5.000"),
            "kirim_summa": Decimal("65000.00"),
            "chiqim_soni": Decimal("3.000"),
            "chiqim_summa": Decimal("33000.00"),
            "ortacha_narx": Decimal("11000.00"),
        },
        {
            "tovar_id": "08507001009000000",
            "tovar_nomi_kirill": "Akkumulyator 75L",
            "birligi": "dona",
            "bosh_qoldiq_soni": Decimal("0.000"),
            "bosh_qoldiq_summa": Decimal("0.00"),
            "kirim_soni": Decimal("3.000"),
            "kirim_summa": Decimal("100000.00"),
            "chiqim_soni": Decimal("3.000"),
            "chiqim_summa": Decimal("100000.00"),
            "ortacha_narx": Decimal("33333.33"),
        },
    ]
    stream = build_report_workbook("Test MCHJ", "123", 2026, items, [])
    wb = openpyxl.load_workbook(stream, data_only=False)
    ws_mh = wb["Moddiy_Hisobot"]
    assert ws_mh["D6"].value == 100000.0
    assert ws_mh["F6"].value == 65000.0
    assert ws_mh["K6"].value == "=D6+F6-H6"
    # To'liq sotilib tugagan tovarda (3 == 3) tiyin qoldig'i bo'lmasligi uchun H7 == "=D7+F7"
    assert ws_mh["H7"].value == "=D7+F7"
