"""Masks the secrets of the .env in any text meant for the console, the logs, the database or Telegram."""
from __future__ import annotations

import logging
import os
import re
from urllib.parse import quote, quote_plus

from .config import clean_env_value

# By suffix, so that the key of a future connector is covered without touching this file.
SECRET_NAME = re.compile(r"_(KEY|TOKEN|SECRET|PASSWORD|APP_ID|CLIENT_ID)$")
MIN_LENGTH = 6      # a shorter value is not a real secret and would mask ordinary words


def redact(text: str) -> str:
    """Call it before truncating: a secret cut in half is no longer recognised."""
    values = {clean_env_value(v) for k, v in os.environ.items() if SECRET_NAME.search(k)}
    # raw, URL-encoded and repr forms; surrogateescape: os.environ may hold non-UTF-8 bytes
    forms = {f for v in values if len(v) >= MIN_LENGTH
             for f in (v, quote(v, safe="", errors="surrogateescape"), quote_plus(v, errors="surrogateescape"),
                       repr(v)[1:-1])}
    for form in sorted(forms, key=len, reverse=True):      # longest first: one secret may contain another
        text = text.replace(form, "***")
    return text


class RedactingFormatter(logging.Formatter):
    """Works on the final line, so tracebacks and third-party loggers are covered too."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))
