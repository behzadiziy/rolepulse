"""Outbound notification adapters."""

from .telegram import NotificationReport, TelegramNotifier

__all__ = ["TelegramNotifier", "NotificationReport"]
