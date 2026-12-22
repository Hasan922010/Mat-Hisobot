from django.conf import settings
from django.db import models


class Company(models.Model):
    name = models.CharField(max_length=255, verbose_name="Korxona nomi")
    stir = models.CharField(max_length=20, unique=True, db_index=True, verbose_name="STIR")
    saved_column_config = models.JSONField(default=dict, blank=True, verbose_name="Saqlangan ustun shabloni")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Korxona"
        verbose_name_plural = "Korxonalar"

    def __str__(self):
        return f"{self.name} (STIR: {self.stir})"


class CompanyMembership(models.Model):
    ROLE_CHOICES = [
        ("OWNER", "Egasi (To'liq huquq)"),
        ("ACCOUNTANT", "Buxgalter (Yuklash va tahlil)"),
        ("VIEWER", "Rahbar / Auditor (Faqat ko'rish)"),
    ]
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="company_memberships",
    )
    company = models.ForeignKey(
        Company,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default="ACCOUNTANT")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "company"], name="uniq_user_company_membership"),
        ]
        verbose_name = "Korxona a'zosi"
        verbose_name_plural = "Korxona a'zolari"

    def __str__(self):
        return f"{self.user} @ {self.company.stir} ({self.role})"


class APIKey(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="api_keys",
    )
    name = models.CharField(max_length=100, default="1C / ERP")
    key = models.CharField(max_length=64, unique=True, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "API kalit"
        verbose_name_plural = "API kalitlar"

    def __str__(self):
        return f"{self.name} ({self.user})"


class ReportBatch(models.Model):
    STATUS_CHOICES = [
        ("PENDING", "Navbatda"),
        ("PROCESSING", "Qayta ishlanmoqda"),
        ("COMPLETED", "Tayyor"),
        ("FAILED", "Xatolik"),
    ]
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="batches")
    previous_batch = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="next_batches",
        verbose_name="Oldingi davr hisoboti",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="report_batches",
    )
    year = models.IntegerField(db_index=True)
    period_label = models.CharField(max_length=50, default="Yillik")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="PENDING", db_index=True)
    progress_percent = models.IntegerField(default=0)
    error_message = models.TextField(blank=True)
    uploaded_file = models.FileField(upload_to="uploads/%Y/%m/", null=True, blank=True)
    bosh_file = models.FileField(upload_to="uploads/%Y/%m/", null=True, blank=True)
    kirim_file = models.FileField(upload_to="uploads/%Y/%m/", null=True, blank=True)
    chiqim_file = models.FileField(upload_to="uploads/%Y/%m/", null=True, blank=True)
    column_config = models.JSONField(default=dict, blank=True)

    # Agregatlangan tezkor metrikalar
    total_items_count = models.IntegerField(default=0)
    total_shortage_amount = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    marking_discrepancy_count = models.IntegerField(default=0)
    fuzzy_merged_count = models.IntegerField(default=0)
    reconciliation_report = models.JSONField(default=dict, blank=True)
    ai_summary_markdown = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Hisobot paketi"
        verbose_name_plural = "Hisobot paketlari"

    def __str__(self):
        return f"{self.company.name} — {self.year} ({self.period_label}) [{self.status}]"


class ProductSKU(models.Model):
    """Shtrix-kodsiz identifikatsiya: MXIK + normalizatsiya qilingan nom + birlik -> noyob Ichki_SKU."""

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="skus")
    internal_sku = models.CharField(max_length=40, db_index=True)
    mxik = models.CharField(max_length=100, blank=True, db_index=True)
    canonical_name = models.CharField(max_length=500)
    display_name = models.CharField(max_length=500)
    birligi = models.CharField(max_length=30, default="dona")
    needs_review = models.BooleanField(default=False, db_index=True)
    review_reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["company", "internal_sku"], name="uniq_company_internal_sku"),
        ]
        indexes = [
            models.Index(fields=["company", "mxik"]),
            models.Index(fields=["company", "needs_review"]),
        ]
        verbose_name = "Ichki SKU"
        verbose_name_plural = "Ichki SKU katalogi"

    def __str__(self):
        return f"{self.internal_sku} — {self.display_name} ({self.mxik or 'MXIK yoq'})"


class MaterialLineItem(models.Model):
    batch = models.ForeignKey(ReportBatch, on_delete=models.CASCADE, related_name="items")
    internal_sku = models.CharField(max_length=40, blank=True, default="", db_index=True)
    tovar_id = models.CharField(max_length=100, db_index=True)
    tovar_nomi_kirill = models.CharField(max_length=500)
    birligi = models.CharField(max_length=30, default="dona")

    ortacha_narx = models.DecimalField(max_digits=18, decimal_places=2)       # H ustun
    bosh_qoldiq_soni = models.DecimalField(max_digits=18, decimal_places=3)   # B ustun
    bosh_qoldiq_summa = models.DecimalField(max_digits=20, decimal_places=2)  # C ustun
    kirim_soni = models.DecimalField(max_digits=18, decimal_places=3)         # D ustun
    kirim_summa = models.DecimalField(max_digits=20, decimal_places=2)        # E ustun
    chiqim_soni = models.DecimalField(max_digits=18, decimal_places=3)        # F ustun
    chiqim_summa = models.DecimalField(max_digits=20, decimal_places=2)       # G ustun

    farq_qoldiq_soni = models.DecimalField(max_digits=18, decimal_places=3)   # I ustun
    farq_qoldiq_summa = models.DecimalField(max_digits=20, decimal_places=2)  # J ustun
    farq_ortiqcha_soni = models.DecimalField(max_digits=18, decimal_places=3) # K ustun (Kirimsiz sotilgan)
    farq_ortiqcha_summa = models.DecimalField(max_digits=20, decimal_places=2)# L ustun
    is_fuzzy_merged = models.BooleanField(default=False)
    needs_review = models.BooleanField(default=False, db_index=True)

    class Meta:
        indexes = [
            models.Index(fields=["batch", "farq_ortiqcha_soni"]),
        ]
        verbose_name = "Material qatori"
        verbose_name_plural = "Material qatorlari"

    def __str__(self):
        return f"{self.tovar_nomi_kirill} ({self.tovar_id})"

    @property
    def mavjud_soni(self):
        return self.bosh_qoldiq_soni + self.kirim_soni


class MarkingAuditRecord(models.Model):
    batch = models.ForeignKey(ReportBatch, on_delete=models.CASCADE, related_name="marking_records")
    tovar_id = models.CharField(max_length=100, db_index=True)
    tovar_nomi_kirill = models.CharField(max_length=500)

    bosh_markirovka_soni = models.IntegerField(default=0)
    bosh_markirovkalar = models.JSONField(default=list)

    kirim_tovar_soni = models.DecimalField(max_digits=18, decimal_places=3, default=0)
    kirim_markirovka_soni = models.IntegerField(default=0)
    kirim_markirovkalar = models.JSONField(default=list)

    chiqim_tovar_soni = models.DecimalField(max_digits=18, decimal_places=3, default=0)
    chiqim_markirovka_soni = models.IntegerField(default=0)
    chiqim_markirovkalar = models.JSONField(default=list)

    qoldiq_markirovka_soni = models.IntegerField(default=0)
    qoldiq_markirovkalar = models.JSONField(default=list)

    has_discrepancy = models.BooleanField(default=False, db_index=True)
    kirim_farqi = models.DecimalField(max_digits=18, decimal_places=3, default=0)
    chiqim_farqi = models.DecimalField(max_digits=18, decimal_places=3, default=0)
    noma_lum_chiqim_markirovkalar = models.JSONField(default=list)
    kamchilik_sababi = models.TextField(blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["batch", "has_discrepancy"]),
        ]
        verbose_name = "Markirovka auditi"
        verbose_name_plural = "Markirovka auditlari"

    def __str__(self):
        return f"{self.tovar_nomi_kirill} (Discrepancy: {self.has_discrepancy})"


class InventoryLedgerEntry(models.Model):
    """O'zgarmas kirim/chiqim/bosh qoldiq tranzaksiyalar jurnali (storno qo'llab-quvvatlovi bilan)."""

    ENTRY_TYPES = [
        ("BOSH", "Boshlang'ich qoldiq"),
        ("KIRIM", "Kirim"),
        ("CHIQIM", "Chiqim"),
        ("STORNO", "Storno"),
    ]

    batch = models.ForeignKey(ReportBatch, on_delete=models.CASCADE, related_name="ledger_entries")
    sku = models.ForeignKey(ProductSKU, on_delete=models.SET_NULL, null=True, blank=True, related_name="ledger_entries")
    internal_sku = models.CharField(max_length=40, db_index=True)
    mxik = models.CharField(max_length=100, blank=True, db_index=True)
    entry_type = models.CharField(max_length=10, choices=ENTRY_TYPES, db_index=True)
    source_file = models.CharField(max_length=255)
    row_number = models.IntegerField(default=0)
    doc_date = models.DateField(null=True, blank=True)
    tovar_nomi_kirill = models.CharField(max_length=500)
    birligi = models.CharField(max_length=30, default="dona")
    qty = models.DecimalField(max_digits=18, decimal_places=3)
    unit_price = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    vat_amount = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    total_summa = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    is_storno = models.BooleanField(default=False, db_index=True)
    storno_of = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="storno_entries")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["batch", "entry_type"]),
            models.Index(fields=["batch", "internal_sku"]),
        ]
        verbose_name = "Ombor jurnali yozuvi"
        verbose_name_plural = "Ombor jurnali (Ledger)"

    def __str__(self):
        return f"[{self.entry_type}] {self.internal_sku} qty={self.qty} sum={self.total_summa}"
