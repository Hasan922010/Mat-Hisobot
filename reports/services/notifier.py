"""Hisobot tayyor bo'lganda yoki xatolik yuz berganda Telegram / Email bildirishnomalari."""

from __future__ import annotations

import json
import logging
import os
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.mail import send_mail

logger = logging.getLogger(__name__)


def _format_notification_text(batch) -> str:
    if batch.status == "COMPLETED":
        return (
            f"Mat-Hisobot tayyor: {batch.company.name} ({batch.year}, {batch.period_label})\n"
            f"Jami tovarlar: {batch.total_items_count}\n"
            f"Kirimsiz sotuv: {batch.total_shortage_amount:,.0f} so'm\n"
            f"Markirovka kamchiliklari: {batch.marking_discrepancy_count} ta"
        )
    return (
        f"Mat-Hisobot xatoligi: {batch.company.name} ({batch.year})\n"
        f"Sabab: {batch.error_message or 'Noma’lum xatolik'}"
    )


def notify_batch_result(batch) -> None:
    """Sozlangan kanallar (Telegram bot va/yoki Email) orqali xabarnoma yuboradi; hech qachon xato ko'tarmaydi."""
    text = _format_notification_text(batch)

    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if tg_token and tg_chat:
        try:
            payload = json.dumps({"chat_id": tg_chat, "text": text}).encode("utf-8")
            req = Request(
                f"https://api.telegram.org/bot{tg_token}/sendMessage",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(req, timeout=5):
                pass
        except Exception:
            logger.warning("Telegram bildirishnoma yuborishda xatolik (Batch #%s)", batch.pk, exc_info=True)

    user_email = getattr(getattr(batch, "created_by", None), "email", "") or ""
    if user_email and getattr(settings, "EMAIL_HOST", ""):
        try:
            subject = (
                f"Mat-Hisobot tayyor: {batch.company.name} ({batch.year})"
                if batch.status == "COMPLETED"
                else f"Mat-Hisobot xatoligi: {batch.company.name} ({batch.year})"
            )
            send_mail(
                subject,
                text,
                getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@mat-hisobot.local"),
                [user_email],
                fail_silently=True,
            )
        except Exception:
            logger.warning("Email bildirishnoma yuborishda xatolik (Batch #%s)", batch.pk, exc_info=True)
