"""Telling other systems what happened to jobs."""

from typing import Final, cast

from gpuqueue.config import NotifierConfig
from gpuqueue.extensions import NOTIFIER_GROUP, Factory, create_from_plugin
from gpuqueue.notifications.base import Notification, Notifier, UndeliverableError
from gpuqueue.notifications.sender import NotificationSender
from gpuqueue.notifications.webhook import WebhookNotifier

BUILTIN_NOTIFIERS: Final[dict[str, Factory]] = {"webhook": WebhookNotifier}


def create_notifier(name: str, config: NotifierConfig) -> Notifier:
    return cast(
        Notifier,
        create_from_plugin(
            NOTIFIER_GROUP,
            config.type,
            config.options,
            builtin=BUILTIN_NOTIFIERS,
            where=f"notifications.{name}.type",
        ),
    )


__all__ = [
    "BUILTIN_NOTIFIERS",
    "Notification",
    "NotificationSender",
    "Notifier",
    "UndeliverableError",
    "create_notifier",
]
