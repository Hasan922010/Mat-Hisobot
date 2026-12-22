from decimal import Decimal
from types import SimpleNamespace
import openpyxl
import pandas as pd
import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile

from reports.services.audit_engine import (
    aggregate_by_mxik,
    clean_decimal,
    extract_mxik_code,
    map_headers,
    process_inventory_file,
    process_separate_files,
    read_file_preview,
)
from reports.services.fuzzy_matcher import deduplicate_names
from reports.validators import MAX_FILE_SIZE_BYTES, validate_uploaded_file


def test_decimal_guard_preserves_dot_and_converts_comma():
    assert clean_decimal("12500.50") == Decimal("12500.50")
    assert clean_decimal("12500,50") == Decimal("12500.50")
    assert clean_decimal("1 250 000.75 so'm") == Decimal("1250000.75")
    assert clean_decimal("45.5") == Decimal("45.50")
    assert clean_decimal(None) == Decimal("0.00")


def test_original_product_names_preserved_without_cyrillic_conversion(tmp_path):
    """Kirim va chiqimdagi mahsulot nomlari Kirillga aylantirilmasdan asl holicha saqlanishi kerak."""
    kirim_path = tmp_path / "k_orig.csv"
    chiqim_path = tmp_path / "c_orig.csv"
    pd.DataFrame([
        {"MXIK": "02710005002000000", "Tovar nomi": "BORAX 10W40 SM/CF", "Soni": "10", "Summa": "500000"},
        {"MXIK": "03820001001000000", "Tovar nomi": "WINNER Antifreeze G11", "Soni": "5", "Summa": "250000"},
    ]).to_csv(kirim_path, index=False)
    pd.DataFrame([
        {"MXIK": "02710005002000000", "Tovar nomi": "BORAX 10W40 SM/CF", "Soni": "3", "Summa": "180000"},
    ]).to_csv(chiqim_path, index=False)

    res = process_separate_files(kirim_path, chiqim_path)
    by_name = {it["tovar_nomi_kirill"]: it for it in res["items"]}
    assert "BORAX 10W40 SM/CF" in by_name
    assert "WINNER Antifreeze G11" in by_name
    assert by_name["BORAX 10W40 SM/CF"]["farq_qoldiq_soni"] == Decimal("7.000")


def test_header_aliasing_uz_and_ru():
    uz_cols = ["Kod", "Tovar nomi", "Boshlangich qoldiq", "Kirim", "Chiqim", "Narx"]
    uz_map = map_headers(uz_cols)
    assert uz_map["tovar_id"] == "Kod"
    assert uz_map["tovar_nomi"] == "Tovar nomi"
    assert uz_map["bosh_qoldiq_soni"] == "Boshlangich qoldiq"
    assert uz_map["kirim_soni"] == "Kirim"
    assert uz_map["chiqim_soni"] == "Chiqim"
    assert uz_map["ortacha_narx"] == "Narx"

    ru_cols = ["Артикул", "Наименование", "Нач остаток", "Приход", "Расход", "Цена"]
    ru_map = map_headers(ru_cols)
    assert ru_map["tovar_id"] == "Артикул"
    assert ru_map["tovar_nomi"] == "Наименование"
    assert ru_map["bosh_qoldiq_soni"] == "Нач остаток"
    assert ru_map["kirim_soni"] == "Приход"
    assert ru_map["chiqim_soni"] == "Расход"
    assert ru_map["ortacha_narx"] == "Цена"


def test_process_inventory_file_shortage_and_no_synthetic_rows(tmp_path):
    csv_path = tmp_path / "sample.csv"
    df = pd.DataFrame([
        {
            "tovar_id": "101",
            "tovar_nomi": "Shakar oq",
            "bosh_qoldiq": "10",
            "kirim": "5",
            "chiqim": "20",  # Kirimsiz sotilgan = 5
            "narx": "12000.50",
        },
        {
            "tovar_id": "102",
            "tovar_nomi": "Yog' kungaboqar",
            "bosh_qoldiq": "10",
            "kirim": "10",
            "chiqim": "8",   # Qoldiq = 12
            "narx": "18500,25",
        },
    ])
    df.to_csv(csv_path, index=False)

    result = process_inventory_file(csv_path)
    items = {it["tovar_id"]: it for it in result["items"]}

    assert len(items) == 2
    assert all("KATEGORIYA SVODNIY" not in it["tovar_nomi_kirill"] for it in items.values())

    shakar = items["101"]
    assert shakar["tovar_nomi_kirill"] == "Shakar oq"
    assert shakar["ortacha_narx"] == Decimal("12000.50")
    assert shakar["farq_qoldiq_soni"] == Decimal("0.000")
    assert shakar["farq_ortiqcha_soni"] == Decimal("5.000")
    assert shakar["farq_ortiqcha_summa"] == Decimal("60002.50")

    yog = items["102"]
    assert yog["tovar_nomi_kirill"] == "Yog' kungaboqar"
    assert yog["ortacha_narx"] == Decimal("18500.25")
    assert yog["farq_qoldiq_soni"] == Decimal("12.000")
    assert yog["farq_ortiqcha_soni"] == Decimal("0.000")
    assert result["total_shortage_amount"] == Decimal("60002.50")


def test_duplicate_xlsx_headers_do_not_crash_dataframe_str(tmp_path):
    xlsx_path = tmp_path / "dup_headers.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Tovar nomi", "Tovar nomi", "Kirim", "Chiqim", "Summa"])
    ws.append(["Un oliy", "Izoh", 10, 12, 100000])
    wb.save(xlsx_path)

    preview = read_file_preview(xlsx_path)
    assert preview["headers"] == ["Tovar nomi", "Tovar nomi (2)", "Kirim", "Chiqim", "Summa"]

    result = process_inventory_file(xlsx_path)
    assert len(result["items"]) == 1
    assert result["items"][0]["tovar_nomi_kirill"] == "Un oliy"
    assert result["items"][0]["ortacha_narx"] == Decimal("10000.00")


def test_weighted_average_price_across_multiple_rows(tmp_path):
    csv_path = tmp_path / "weighted.csv"
    df = pd.DataFrame([
        {"tovar_id": "W1", "tovar_nomi": "Mahsulot", "kirim": "100", "chiqim": "0", "narx": "10000"},
        {"tovar_id": "W1", "tovar_nomi": "Mahsulot", "kirim": "1", "chiqim": "0", "narx": "20000"},
    ])
    df.to_csv(csv_path, index=False)

    result = process_inventory_file(csv_path)
    assert len(result["items"]) == 1
    # (100 * 10000 + 1 * 20000) / 101 = 10099.0099 -> 10099.01
    assert result["items"][0]["ortacha_narx"] == Decimal("10099.01")


def test_kirim_cost_priority_over_chiqim_sales_price(tmp_path):
    kirim_path = tmp_path / "kirim.csv"
    chiqim_path = tmp_path / "chiqim.csv"

    pd.DataFrame([
        {"MXIK": "P1", "Tovar": "Shakar", "Soni": "100", "Summa": "1000000"},
    ]).to_csv(kirim_path, index=False)

    pd.DataFrame([
        {"MXIK": "P1", "Tovar": "Shakar", "Soni": "100", "Summa": "1500000"},
        {"MXIK": "P2", "Tovar": "Choy", "Soni": "10", "Summa": "150000"},
    ]).to_csv(chiqim_path, index=False)

    result = process_separate_files(kirim_path, chiqim_path)
    items = {it["tovar_id"]: it for it in result["items"]}

    # P1: Kirim tannarxi (10,000) sotuv narxidan (15,000) ustun bo'lishi kerak
    assert items["P1"]["ortacha_narx"] == Decimal("10000.00")
    # P2: Kirim yo'q (sof kirimsiz sotuv), shuning uchun Chiqim narxi (15,000) zaxira sifatida olinadi
    assert items["P2"]["ortacha_narx"] == Decimal("15000.00")
    assert items["P2"]["farq_ortiqcha_summa"] == Decimal("150000.00")


def test_short_alias_no_false_match_and_birligi_length_guard(tmp_path):
    # "Предприятие" ichida "ед" bor — birligi sifatida noto'g'ri tanlanmasligi kerak
    hdr = map_headers(["ID", "икпу", "Предприятие", "Сведения", "Наименование", "Приход", "Цена"])
    assert "birligi" not in hdr
    # Didox/Soliq fayllarida "икпу"/"MXIK" har doim hujjat "ID" ustunidan ustun bo'lishi kerak
    assert hdr["tovar_id"] == "икпу"
    assert map_headers(["ID", "MXIK", "Tovar"])["tovar_id"] == "MXIK"

    # Agar haqiqiy birligi ustuni 30 belgidan uzun bo'lsa ham DB VARCHAR(30) dan oshmasligi kerak
    csv_path = tmp_path / "long_unit.csv"
    pd.DataFrame([
        {
            "tovar_id": "X" * 120,
            "tovar_nomi": "Mahsulot",
            "birligi": "упаковка (12 штук по 0.5 литра в коробке)",
            "kirim": "5",
            "narx": "1000",
        }
    ]).to_csv(csv_path, index=False)

    res = process_inventory_file(csv_path)
    item = res["items"][0]
    assert len(item["birligi"]) <= 30
    assert len(item["tovar_id"]) <= 100


def test_multisheet_xlsx_auto_selects_kirim_sheet_even_if_chiqim_is_active(tmp_path):
    kirim_xlsx = tmp_path / "kirim_multi.xlsx"
    chiqim_xlsx = tmp_path / "chiqim_only.xlsx"

    wb_k = openpyxl.Workbook()
    ws_k = wb_k.active
    ws_k.title = "кирим"
    ws_k.append(["MXIK", "Tovar", "Soni", "Summa"])
    ws_k.append(["10701", "Shakar", 100, 1000000])
    ws_c = wb_k.create_sheet("чиким")
    ws_c.append(["MXIK", "Tovar", "Soni", "Summa"])
    ws_c.append(["10701", "Shakar", 30, 450000])
    wb_k.active = 1  # Oxirgi faol varaq "чиким" qilib saqlangan!
    wb_k.save(kirim_xlsx)

    wb_c = openpyxl.Workbook()
    ws_c2 = wb_c.active
    ws_c2.title = "чиким"
    ws_c2.append(["MXIK", "Tovar", "Soni", "Summa"])
    ws_c2.append(["10701", "Shakar", 30, 450000])
    wb_c.save(chiqim_xlsx)

    prev = read_file_preview(kirim_xlsx, role="kirim")
    assert prev["selected_sheet"] == "кирим"
    assert prev["sheets"] == ["кирим", "чиким"]

    res = process_separate_files(kirim_xlsx, chiqim_xlsx)
    item = res["items"][0]
    assert item["kirim_soni"] == Decimal("100.000")
    assert item["chiqim_soni"] == Decimal("30.000")
    assert item["farq_qoldiq_soni"] == Decimal("70.000")
    assert item["ortacha_narx"] == Decimal("10000.00")


def test_file_validator_blocks_spoofed_xlsx_empty_and_oversized():
    with pytest.raises(ValidationError):
        validate_uploaded_file(SimpleUploadedFile("bad.txt", b"hello"))
    with pytest.raises(ValidationError):
        validate_uploaded_file(SimpleUploadedFile("empty.csv", b""))
    with pytest.raises(ValidationError):
        validate_uploaded_file(SimpleUploadedFile("fake.xlsx", b"not-a-zip-header"))

    oversized = SimpleNamespace(name="huge.csv", size=MAX_FILE_SIZE_BYTES + 1, tell=lambda: 0, read=lambda n: b"a", seek=lambda p: None)
    with pytest.raises(ValidationError):
        validate_uploaded_file(oversized)


def test_fuzzy_matcher_merges_near_duplicates_and_keeps_distinct():
    mapping, merged = deduplicate_names(
        ["Шакар оқ 1кг", "Шакар  оқ 1кг", "Шакар оқ 1к", "Ёғ кунгабоқар 5л"],
        threshold=92,
    )
    assert merged >= 1
    assert mapping["Шакар  оқ 1кг"] == "Шакар оқ 1кг"
    assert mapping["Шакар оқ 1к"] == "Шакар оқ 1кг"
    assert mapping["Ёғ кунгабоқар 5л"] == "Ёғ кунгабоқар 5л"

    # Turli o'lcham, tomon, brend, model, rang, oy, qutb yoki dvigatel tovarlari aslo birlashmasligi kerak
    strict_names = [
        "Автошина 165/70Р13",
        "Автошина 175/70Р13",
        "Кобалт сиденя губка ЛҲ",
        "Кобалт сиденя губка РҲ",
        "Головка блока цилиндров ВЕИСМО Дамас (Новый)",
        "Головка блока цилиндров ВЕИСМО Матиз (Новый)",
        "Аккумулятор АКСАЙ ДИН,50Л, ГТИН пу 00879317890433,АИК31064125817082650001",
        "Аккумулятор РОСЧ ДИН,50Л, ГТИН пу 00879317890433,АИК31064125817082650001",
        "Аккумулятор ЭРЕРА 86610Л,60Л, ГТИН пу 02026042417062,АИК31064125817082650002",
        "Аккумулятор ЭРЕРА 86610Л,60Р. ГТИН пу 02026042417062,АИК31064125817082650002",
        "Стиральная машина полуавтомат. Марка – ШИВАКИ. Модель – ТТ 80 П (Красный)",
        "Стиральная машина полуавтомат. Марка – ШИВАКИ. Модель – ТТ 80 П (Синий)",
        "Бытовая стиральная машина-автомат. Ст м/а Шиваки-ВФ70Л0505К (Белый)",
        "Бытовая стиральная машина-автомат. Ст м/а Шиваки-ВФ70Л0505К (Серый)",
        "Арендная плата терминалов ҲУМО ( 2026 йил май ой учун )",
        "Арендная плата терминалов ҲУМО ( 2026 йил июн ой учун )",
        "Арендная плата терминалов ҲУМО ( 2026 йил июл ой учун )",
        "Насос водяной ҲАНСОЛ Нексия (Новый)",
        "Насос водяной ҲАНСОЛ Нексия Донс (Новый)",
        "Насос водяной ҲАНСОЛ Нексия Сонс (Новый)",
        "355 Стиральная машина полавтомат АВАНГАРД Модель АТГ72-708",
        "355 Стиральная машина полавтомат АВАНГАРД Модель АТГ72-708Р",
    ]
    strict_map, strict_merged = deduplicate_names(strict_names)
    assert strict_merged == 0
    assert len(set(strict_map.values())) == len(strict_names)

    # POS nuqta olib tashlash, birlik/holat qo'shimchalari, 55+ yagona kesish va 1-imlo xatosi to'g'ri birlashishi kerak
    smart_map, smart_merged = deduplicate_names([
        "Сцепление в сборе ВАЛЕО НЕХИА ДОҲС 1.6 ДВК-018 22-2-26",
        "Сцепление в сборе ВАЛЕО НЕХИА ДОҲС 16 ДВК-018 22-2-26",
        "Амортизатор передний левый ГАС КЙБ Эхсел-Г ЛАСЕТТИ 339030 4-3-25",
        "Амортизатор передний левый ГАС КЙБ Эхсел-Г ЛАСЕТТИ 339030 4-3-",
        "Автошина КОРНЕТ 175/70Р12",
        "Автошина корент 175/70р12 (дона)",
        # Noaniq 60-belgili prefix (2+ nomga mos keladi) birlashmasligi kerak!
        "Прибор газоэлектрический бытовой для приготовления пищи Марка - Шиваки 6302 Белый",
        "Прибор газоэлектрический бытовой для приготовления пищи Марка - Шиваки 6302 Серый",
        "Прибор газоэлектрический бытовой для приготовления пищи Марка",
    ])
    assert smart_merged == 3
    assert smart_map["Сцепление в сборе ВАЛЕО НЕХИА ДОҲС 16 ДВК-018 22-2-26"] == "Сцепление в сборе ВАЛЕО НЕХИА ДОҲС 1.6 ДВК-018 22-2-26"
    assert smart_map["Амортизатор передний левый ГАС КЙБ Эхсел-Г ЛАСЕТТИ 339030 4-3-"] == "Амортизатор передний левый ГАС КЙБ Эхсел-Г ЛАСЕТТИ 339030 4-3-25"
    assert smart_map["Автошина корент 175/70р12 (дона)"] == "Автошина КОРНЕТ 175/70Р12"
    assert smart_map["Прибор газоэлектрический бытовой для приготовления пищи Марка"] == "Прибор газоэлектрический бытовой для приготовления пищи Марка"


def test_empty_mxik_chiqim_with_unit_suffix_inherits_kirim_mxik(tmp_path):
    """Chiqimda MXIK bo'sh va oxirida 'шт' bo'lsa ham aniq kirim tovari bilan birlashib MXIK ni meros olishi kerak."""
    kirim_path = tmp_path / "k_unit.csv"
    chiqim_path = tmp_path / "c_unit.csv"
    pd.DataFrame([
        {"MXIK": "08415001007010012", "Tovar": "322 Кондиционеры ПРЕМИЕР модель PRMCN-12SDNA2C", "Soni": "19", "Summa": "38000000"},
    ]).to_csv(kirim_path, index=False)
    pd.DataFrame([
        {"MXIK": "", "Tovar": "322 Кондиционеры ПРЕМИЕР модель PRMCN-12SDNA2C шт", "Soni": "19", "Summa": "41009464"},
    ]).to_csv(chiqim_path, index=False)

    res = process_separate_files(kirim_path, chiqim_path)
    assert len(res["items"]) == 1
    it = res["items"][0]
    assert it["tovar_id"] == "08415001007010012"
    assert it["kirim_soni"] == Decimal("19.000")
    assert it["chiqim_soni"] == Decimal("19.000")
    assert it["farq_qoldiq_soni"] == Decimal("0.000")
    assert it["farq_ortiqcha_soni"] == Decimal("0.000")
    assert it["is_fuzzy_merged"] is True
    assert res["total_shortage_amount"] == Decimal("0.00")


def test_fuzzy_merged_items_preserve_and_merge_marking_codes(tmp_path):
    kirim_path = tmp_path / "k.csv"
    chiqim_path = tmp_path / "c.csv"

    pd.DataFrame([
        {"Tovar": "Shakar oq 1kg", "Soni": "2", "Summa": "20000", "Markirovka": "DM1;DM2"},
    ]).to_csv(kirim_path, index=False)
    pd.DataFrame([
        {"Tovar": "Shakar oq 1k", "Soni": "1", "Summa": "15000", "Markirovka": "DM1"},
    ]).to_csv(chiqim_path, index=False)

    res = process_separate_files(kirim_path, chiqim_path)
    assert len(res["items"]) == 1
    assert len(res["marking_records"]) == 1
    m = res["marking_records"][0]
    assert m["has_discrepancy"] is False
    assert m["qoldiq_markirovkalar"] == ["DM2"]
    assert m["noma_lum_chiqim_markirovkalar"] == []


def test_multidot_numbers_round_half_up_and_xlrd_available(tmp_path):
    import xlrd  # .xls fayllarni o'qish uchun o'rnatilgan bo'lishi shart

    assert xlrd.__version__
    csv_path = tmp_path / "multidot.csv"
    csv_path.write_text(
        "Tovar,Tovar,Kirim,Chiqim,Narx\nMahsulot A,Izoh,1,3,1.200.50\nMahsulot B,Izoh,0.5,1,10.01\n",
        encoding="utf-8",
    )
    prev = read_file_preview(csv_path)
    assert len(set(prev["headers"])) == len(prev["headers"])
    assert prev["headers"][0] == "Tovar"

    res = process_inventory_file(csv_path)
    by_name = {it["tovar_nomi_kirill"]: it for it in res["items"]}
    # "1.200.50" -> 1200.50 (0.0 ga tushib ketmasligi kerak)
    assert by_name["Mahsulot A"]["ortacha_narx"] == Decimal("1200.50")
    assert by_name["Mahsulot A"]["farq_ortiqcha_summa"] == Decimal("2401.00")
    # 0.5 * 10.01 = 5.005 -> ROUND_HALF_UP bilan 5.01 (bank yaxlitlashida 5.00 bo'lib qolardi)
    assert by_name["Mahsulot B"]["farq_ortiqcha_summa"] == Decimal("5.01")


def test_extract_mxik_digits_from_mixed_name_and_group_files(tmp_path):
    assert extract_mxik_code("02710005002000000 - Полусинтетическое моторное масло 10W40") == "02710005002000000"
    assert extract_mxik_code("02208001001924001 - ABSIENT GOLD, Крепость 37,5%, 0,5 л") == "02208001001924001"
    assert extract_mxik_code("Шиша идишлар 500г (07013002003000000)") == "07013002003000000"
    assert extract_mxik_code("$04016001005000000") == "04016001005000000"
    assert extract_mxik_code("10701001.0") == "10701001"
    assert extract_mxik_code("10701 - Shakar 1kg") == "10701"
    # Oddiy harfli-raqamli SKU lar buzilmasligi kerak
    assert extract_mxik_code("SKU-123") == "SKU-123"
    assert extract_mxik_code("T1") == "T1"

    # Didox sarlavhasi bilan Kirim (MXIK + nom) va Chiqim (sof MXIK) bitta tovarga birlashishi kerak
    kirim_path = tmp_path / "didox_kirim.csv"
    chiqim_path = tmp_path / "didox_chiqim.csv"
    pd.DataFrame([
        {
            "ID": "698b1ac2d54997bffcd8f724",
            "Идентификационный код и название по Единому электронному национальному каталогу товаров (услуг)": "02710005002000000 - Полусинтетическое моторное масло",
            "Примечание к товару (работе, услуге)": "Borax 10W40",
            "Количество": "10",
            "Стоимость поставки с учётом НДС": "1000000",
        }
    ]).to_csv(kirim_path, index=False)
    pd.DataFrame([
        {
            "Маҳсулот коди": "02710005002000000",
            "Маҳсулот номи": "Borax moy",
            "Количество": "4",
            "Стоимость поставки с учётом НДС": "500000",
        }
    ]).to_csv(chiqim_path, index=False)

    res = process_separate_files(kirim_path, chiqim_path)
    # Moddiy_Hisobot / items: Tovar nomi bo'yicha 2 ta alohida qator (ikkalasida ham MXIK tozalangan)
    assert len(res["items"]) == 2
    assert {it["tovar_id"] for it in res["items"]} == {"02710005002000000"}
    # MXIK_Jamlama va Kirimsiz_Sotuv_Tahlili: MXIK bo'yicha 1 ta qator (kirim 10 >= chiqim 4 -> kirimsiz 0)
    mxik_rows = aggregate_by_mxik(res["items"])
    assert len(mxik_rows) == 1
    assert mxik_rows[0]["tovar_id"] == "02710005002000000"
    assert mxik_rows[0]["types_count"] == 2
    assert mxik_rows[0]["kirim_soni"] == Decimal("10.000")
    assert mxik_rows[0]["chiqim_soni"] == Decimal("4.000")
    assert mxik_rows[0]["farq_qoldiq_soni"] == Decimal("6.000")
    assert res["total_shortage_amount"] == Decimal("0.00")


def test_moddiy_hisobot_groups_by_product_name_not_mxik(tmp_path):
    """Bir xil MXIK ostidagi turli tovarlar Moddiy_Hisobot'da alohida, MXIK_Jamlama'da esa birga hisoblanishi kerak."""
    kirim_path = tmp_path / "same_mxik_k.csv"
    chiqim_path = tmp_path / "same_mxik_c.csv"
    pd.DataFrame([
        {"MXIK": "03926001204000000", "Tovar": "Бачок расширительный Дамас", "Soni": "20", "Summa": "500000"},
        {"MXIK": "03926001204000000", "Tovar": "Ручка двери наружная Дамас", "Soni": "100", "Summa": "900000"},
    ]).to_csv(kirim_path, index=False)
    pd.DataFrame([
        {"MXIK": "03926001204000000", "Tovar": "бачок расширительный дамас", "Soni": "6", "Summa": "210000"},
        {"MXIK": "03926001204000000", "Tovar": "Ручка двери наружная Дама", "Soni": "10", "Summa": "150000"},
    ]).to_csv(chiqim_path, index=False)

    res = process_separate_files(kirim_path, chiqim_path)
    assert len(res["items"]) == 2
    by_name = {it["tovar_nomi_kirill"]: it for it in res["items"]}

    bachok = by_name["Бачок расширительный Дамас"]
    assert bachok["kirim_soni"] == Decimal("20.000")
    assert bachok["chiqim_soni"] == Decimal("6.000")
    assert bachok["farq_qoldiq_soni"] == Decimal("14.000")
    assert bachok["ortacha_narx"] == Decimal("25000.00")

    ruchka = by_name["Ручка двери наружная Дамас"]
    assert ruchka["kirim_soni"] == Decimal("100.000")
    assert ruchka["chiqim_soni"] == Decimal("10.000")
    assert ruchka["farq_qoldiq_soni"] == Decimal("90.000")
    assert ruchka["ortacha_narx"] == Decimal("9000.00")
    assert ruchka["is_fuzzy_merged"] is True

    mxik_rows = aggregate_by_mxik(res["items"])
    assert len(mxik_rows) == 1
    assert mxik_rows[0]["types_count"] == 2
    assert mxik_rows[0]["kirim_soni"] == Decimal("120.000")
    assert mxik_rows[0]["chiqim_soni"] == Decimal("16.000")
    assert mxik_rows[0]["farq_qoldiq_soni"] == Decimal("104.000")


def test_online_nkm_uzbek_cyrillic_headers_and_multiline_header_normalization(tmp_path):
    xlsx_path = tmp_path / "nkm_chiqim.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append([
        "Маҳсулот коди",
        "Маҳсулот номи",
        "Миқдори",
        "Нархи",
        "Чегирма суммаси",
        "Дисконт суммаси",
        "Жами ҚҚС",
        "Маркировка \nкоди",
    ])
    ws.append(["02710005002000000", "Матор мойи Боракс", 2, 46000, 0, 0, 5000000, "DM1;DM2"])
    wb.save(xlsx_path)

    prev = read_file_preview(xlsx_path, role="chiqim")
    assert "Маркировка коди" in prev["headers"]
    mapped = map_headers(prev["headers"])
    assert mapped["tovar_id"] == "Маҳсулот коди"
    assert mapped["tovar_nomi"] == "Маҳсулот номи"
    assert mapped["quantity"] == "Миқдори"
    assert mapped["summa"] == "Нархи"
    assert mapped["markirovka"] == "Маркировка коди"

    # Brauzer \r\n yuborganda ham explicit_map to'g'ri ulanishi kerak
    kirim_path = tmp_path / "nkm_kirim.csv"
    pd.DataFrame([
        {
            "Идентификационный код и название по Единому электронному национальному каталогу товаров (услуг)": "02710005002000000 - Полусинтетическое моторное масло",
            "Примечание к товару (работе, услуге)": "Матор мойи Боракс",
            "Количество": "10",
            "Стоимость поставки с учётом НДС": "230000",
            "Маркировка": "DM1;DM2",
        }
    ]).to_csv(kirim_path, index=False)

    res = process_separate_files(
        kirim_path,
        xlsx_path,
        chiqim_col_map={"chiqim_markirovka": "Маркировка \r\nкоди"},
    )
    assert len(res["items"]) == 1
    it = res["items"][0]
    assert it["tovar_id"] == "02710005002000000"
    assert it["kirim_soni"] == Decimal("10.000")
    assert it["chiqim_soni"] == Decimal("2.000")
    assert it["farq_qoldiq_soni"] == Decimal("8.000")
    assert it["ortacha_narx"] == Decimal("23000.00")
    assert len(res["marking_records"]) == 1
    assert res["marking_records"][0]["chiqim_markirovka_soni"] == 2


def test_same_mxik_distinct_battery_skus_and_zero_reconciliation_diff(tmp_path):
    """Bir xil MXIK ostidagi 2 xil akkumulyator alohida Ichki_SKU bo'ladi va Excel == Import == Hisobot (0.00 farq)."""
    bosh_path = tmp_path / "bosh_bat.csv"
    kirim_path = tmp_path / "kirim_bat.csv"
    chiqim_path = tmp_path / "chiqim_bat.csv"

    pd.DataFrame([
        {"MXIK": "08507001009000000", "Tovar nomi": "Akkumulyator AKSAY 50L", "Birligi": "dona", "Soni": "2", "Summa": "1000000.00"},
    ]).to_csv(bosh_path, index=False)
    pd.DataFrame([
        {"MXIK": "08507001009000000", "Tovar nomi": "Akkumulyator AKSAY 50L", "Birligi": "dona", "Soni": "3", "Summa": "1000000.00"},
        {"MXIK": "08507001009000000", "Tovar nomi": "Akkumulyator AKSAY 75L", "Birligi": "dona", "Soni": "3", "Summa": "2500000.00"},
    ]).to_csv(kirim_path, index=False)
    pd.DataFrame([
        {"MXIK": "08507001009000000", "Tovar nomi": "Akkumulyator AKSAY 50L", "Birligi": "шт", "Soni": "1", "Summa": "600000.00"},
        {"MXIK": "08507001009000000", "Tovar nomi": "Akkumulyator AKSAY 75L", "Birligi": "шт", "Soni": "2", "Summa": "2000000.00"},
    ]).to_csv(chiqim_path, index=False)

    res = process_separate_files(kirim_path, chiqim_path, bosh_path=bosh_path, report_year=2026)
    assert len(res["items"]) == 2
    skus = {it["tovar_nomi_kirill"]: it["internal_sku"] for it in res["items"]}
    assert len(set(skus.values())) == 2
    assert all(s.startswith("SKU-") for s in skus.values())

    rec = res["reconciliation"]
    assert rec["status"] == "OK - Mos"
    assert rec["is_ok"] is True
    assert Decimal(rec["totals"]["bosh_diff"]) == Decimal("0.00")
    assert Decimal(rec["totals"]["kirim_diff"]) == Decimal("0.00")
    assert Decimal(rec["totals"]["balance_diff"]) == Decimal("0.00")
    assert rec["totals"]["raw_kirim_summa"] == "3500000.00"
    assert rec["totals"]["report_kirim_summa"] == "3500000.00"
    assert rec["totals"]["raw_chiqim_summa"] == "2600000.00"
    assert Decimal(rec["totals"]["gross_margin"]) == Decimal(rec["totals"]["raw_chiqim_summa"]) - Decimal(rec["totals"]["report_chiqim_summa"])


def test_unmapped_and_empty_name_rows_flagged_in_reconciliation(tmp_path):
    """MXIK'siz SKU va nomi bo'sh lekin summali qator jimjit yo'qolmaydi — Reconciliation xatosi chiqaradi."""
    csv_path = tmp_path / "anomalies.csv"
    pd.DataFrame([
        {"MXIK": "", "Tovar nomi": "Noma'lum akkumulyator 60Ah", "Kirim": "2", "Chiqim": "0", "Summa": "900000", "Sana": "2025-12-30"},
        {"MXIK": "08507001009000000", "Tovar nomi": "", "Kirim": "1", "Chiqim": "0", "Summa": "500000", "Sana": "2026-02-10"},
    ]).to_csv(csv_path, index=False)

    res = process_inventory_file(csv_path, report_year=2026)
    rec = res["reconciliation"]
    assert rec["status"] == "XATO - Tafovut bor"
    assert rec["is_ok"] is False
    assert rec["skipped_empty_name_rows"] == 1
    assert rec["issues"]["unmapped_count"] == 2
    assert rec["issues"]["out_of_period_count"] == 1
    assert Decimal(rec["totals"]["kirim_diff"]) == Decimal("500000.00")
    assert res["items"][0]["needs_review"] is True


def test_xlsx_short_data_rows_padded_to_header_width(tmp_path):
    """openpyxl read_only=True da oxirgi ustunlari bo'sh (qisqa) qatorlar DataFrame xatosi bermasligi kerak."""
    xlsx_path = tmp_path / "short_rows.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["MXIK", "Tovar nomi", "Kirim", "Chiqim", "Summa", "Izoh1", "Izoh2", "Izoh3"])
    ws.append(["08507001009000000", "Akkumulyator 60Ah", 5, 2, 2500000])  # 5 < 8 ustun!
    wb.save(xlsx_path)

    prev = read_file_preview(xlsx_path)
    assert len(prev["headers"]) == 8
    assert len(prev["rows"][0]) == 8

    res = process_inventory_file(xlsx_path)
    assert len(res["items"]) == 1
    assert res["items"][0]["tovar_nomi_kirill"] == "Akkumulyator 60Ah"
    assert res["items"][0]["farq_qoldiq_soni"] == Decimal("3.000")
    assert res["reconciliation"]["status"] == "OK - Mos"


def test_vat_payer_selects_net_cost_without_vat():
    cols = [
        "MXIK",
        "Примечание к товару",
        "Количество",
        "Стоимость поставки",
        "Сумма НДС",
        "Стоимость поставки с учётом НДС",
    ]
    assert map_headers(cols, vat_payer=False)["summa"] == "Стоимость поставки с учётом НДС"
    assert map_headers(cols, vat_payer=True)["summa"] == "Стоимость поставки"
