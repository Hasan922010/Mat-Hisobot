# Google Antigravity uchun xavfsiz qayta qurish (Audit & Refactor) prompti

Quyidagi promptni Google Antigravity IDE agentiga to'g'ridan-to'g'ri nusxalab bering. U loyihani **avval buzmasdan o'rganib chiqadi**, xatolarni topadi va faqat sizning tasdig'ingizdan keyin yangi hisob-kitob algoritmini bosqichma-bosqich joriy qiladi.

---

```markdown
# ROL VA ASOSIY MAQSAD

Sen tajribali Senior Full-Stack dasturchi va buxgalteriya hisobi (ombor / materiallar hisoboti) arxitektorisan.
Menda Soliq qo'mitasi (soliq.uz / E-faktura) va Didox tizimlaridan tayyor yuklab olinadigan Excel fayllar bilan ishlaydigan tayyor veb-ilova bor.

Sening vazifang — mavjud loyihani **buzmasdan**, uning ma'lumotlarni import qilish, mahsulotlarni identifikatsiya qilish, tannarx/qoldiq hisoblash va Excel hisobot bilan jami summalarni solishtirish (reconciliation) algoritmini aniq va xatosiz holatga keltirish.

---

# 1-BOSQICH: FAQAT O'RGANISH VA AUDIT (HECH NARSANI O'ZGARTIRMA!)

Ishni boshlashdan oldin loyihadagi **birorta ham faylni tahrirlama, o'chirma yoki migratsiya qilma**. Avval quyidagilarni to'liq o'rganib chiq va menga qisqa **Audit hisoboti** ber:

1. **Loyiha tuzilmasi:** Papkalar arxitekturasi, backend/frontend texnologiyalari, ma'lumotlar bazasi modellari (schema), import/export skriptlari va asosiy biznes-logika fayllarini aniqla.
2. **Import oqimi:** Soliq qo'mitasi va Didox Excel fayllari qanday o'qiladi, qaysi ustunlar olinadi, qanday tozalash (strip/trim, format, sana, son/matn) qilinadi?
3. **Bog'lash (matching) xatolari:** Hozirgi kod mahsulotlarni nima bo'yicha bog'layapti (nomi, MXK/IKPU kodi, boshqa)? Bir xil MXK ostida kelgan turli versiyadagi tovarlar (masalan, bir xil MXK ga ega har xil akkumulyatorlar) aralashib ketmayaptimi?
4. **Tafovut (summalar ikki xil chiqish) sababi:** Kirim Excel faylidagi `Jami summa` bilan veb-ilova/hisobot chiqargan `Jami summa` nega ikki xil chiqayotganini aniq ko'rsat:
   - `float` vs `Decimal` (yaxlitlash xatolari),
   - QQS (NDS) bilan/QQSsiz narx chalkashligi,
   - Katalogda topilmay qolib ketgan (tashlab ketilgan) qatorlar,
   - Dublikat qatorlar yoki `null`/bo'sh qiymatlar,
   - O'lchov birligi farqi yoki sana chegarasidan tashqarida qolgan hujjatlar,
   - Boshlang'ich qoldiq / o'rtacha tannarx (AVECO) formulasidagi xatolar.
5. **Xavfsizlik va zaxira:** O'zgarishlardan oldin git branch yaratish yoki ma'lumotlar bazasini backup qilish kerakligini eslat.

> **TO'XTA:** 1-bosqich tugagach, menga topilgan barcha muammolar ro'yxatini va taklif qilinayotgan tuzatish rejasini (qaysi fayllar o'zgarishini) ko'rsat. **Mening tasdig'imsiz 2-bosqichga o'tma.**

---

# 2-BOSQICH: YANGI HISOB-KITOB ALGORITMI (TASDIQDAN KEYIN)

Tasdiqlaganimdan so'ng, quyidagi qat'iy buxgalteriya va muhandislik qoidalariga asoslanib logikani qayta qur:

## 1. Shtrix-kodsiz identifikatsiya tizimi (`MXK/IKPU` + `Ichki_SKU`)
- Excel fayllar Soliq qo'mitasi/Didox dan tayyor kelgani uchun **shtrix-kod yo'q**.
- **Asosiy tashqi soliq kodi:** `MXK (IKPU)` kodi majburiy saqlansin (soliq hisobotlari va guruhlash uchun).
- **Asosiy ichki noyob kalit:** Har bir aniq tovar va uning varianti uchun noyob **`Ichki_SKU`** tayinlansin.
- **Bir xil MXK, har xil variant qoidasi:** Agar bir xil `MXK` ostida turli versiyalar kelsa (masalan, akkumulyatorning har xil sig'imi/modeli), ularni birlashtirib yuborma! `MXK + normalizatsiya qilingan nom (Lotin/Kirill, bo'sh joylar, registr) + o'lchov birligi + qo'shimcha xususiyat (agar bo'lsa)` kompozit kaliti orqali alohida `Ichki_SKU` ga bog'la.
- Noma'lum yoki shubhali variantlar kelganda, tizim ularni jimjit tashlab ketmasin — **"Tasdiqlanishi kerak / Xaritaga biriktirilmagan"** ro'yxatiga ajratib ko'rsatsin.

## 2. O'zgarmas tranzaksiyalar jurnali (Ledger)
- Barcha kirim, chiqim va boshlang'ich qoldiqlar o'zgarmas tarix sifatida saqlansin.
- Eski yozuvlarni o'chirib tashlama; xatolikni tuzatish uchun **storno (teskari yozuv)** mexanizmini ishlat.
- Har bir qatorda asl manba fayl nomi, qator raqami, hujjat sanasi, `MXK`, `Ichki_SKU`, miqdor, birlik narx, QQS va jami summa saqlansin.
- Barcha pul va miqdor hisob-kitoblari **faqat `Decimal`** (yoki aniq fixed-point) turida bajarilsin, `float` ishlatilmasin.

## 3. Dinamik qoldiq va tannarx hisobi
- Qoldiq va summalar har doim quyidagi asosiy balans tenglamasiga bo'ysunsin:
  `Yakuniy_Qoldiq = Boshlang'ich_Qoldiq + Jami_Kirim - Jami_Chiqim`
- Tannarxni hisoblashda **o'rtacha tortilgan tannarx (AVECO)** usulini yagona joyda (single source of truth) amalga oshir — import, hisobot va UI hammasi bitta funksiyadan foydalansin.
- Har bir kirim-chiqim hujjatidagi `miqdor * narx` bilan jami summa o'rtasidagi yaxlitlash farqi nazorat qilinsin.

## 4. Avtomatik Nazorat va Tekshiruv moduli (Reconciliation)
Har bir import va har bir hisobot generatsiyasida avtomatik ravishda quyidagi tekshiruv bloki hisoblansin:
- **Raw Excel Jami** vs **Bazaga Import Qilingan Jami** vs **Hisobotdagi Jami** (kirim va chiqim bo'yicha alohida).
- **Balans tenglamasi tekshiruvi:** `Yakuniy_Jami - (Boshlang'ich_Jami + Kirim_Jami - Chiqim_Jami)`.
- **Xato chegarasi (tolerance):** `ABS(tafovut) < 0.01` bo'lsa `"OK - Mos"`, aks holda `"XATO - Tafovut bor"`.
- Tafovut chiqsa, aniq qaysi qatorlar/SKUlar sabab bo'lganini ro'yxat qilib chiqarsin:
  1. Katalogda yo'q (`unmapped`) `Ichki_SKU` yoki `MXK`,
  2. Dublikat qatorlar,
  3. Sana oralig'idan tashqarida qolgan hujjatlar,
  4. Format xatosi (matn/son, bo'sh joylar, manfiy miqdor),
  5. Yaxlitlash yoki QQS tafovuti.

---

# 3-BOSQICH: TEKSHIRUV VA TESTLASH

O'zgarishlarni kiritgach:
1. Mavjud funksionallik buzilmaganini tekshir.
2. Quyidagi holatlar uchun avtomatik testlar (unit/integration tests) yoz va ishga tushir:
   - Bir xil `MXK` ostidagi 2 xil akkumulyator versiyasini alohida `Ichki_SKU` sifatida ajratish.
   - `Excel Jami == Import Jami == Hisobot Jami` (tafovut `0.00` yoki `< 0.01`).
   - Noma'lum SKU kelganda yo'qolib ketmasligi va nazorat hisobotida xato sifatida ko'rinishi.
   - `Decimal` yaxlitlash aniqligi.
3. Oxirida menga qilingan o'zgarishlar, test natijalari va qanday tekshirish bo'yicha qisqa xulosa ber.
```
