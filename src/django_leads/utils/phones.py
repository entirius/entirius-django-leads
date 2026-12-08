# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Phone numbers as match keys: the stored text is kept as typed, matching and the erased memory use `normalize`."""

import re

from django.utils.crypto import salted_hmac

NOT_DIGITS = re.compile(r"\D")


def normalize_phone(raw: str) -> str:
    """Digits only; a leading `+` or `00` (international prefix) becomes `+`. No country code is guessed:
    `600 000 001` and `+48 600 000 001` stay different keys."""
    text = (raw or "").strip()
    digits = NOT_DIGITS.sub("", text)
    if not digits:
        return ""
    if text.startswith("+"):
        return f"+{digits}"
    return f"+{digits[2:]}" if digits.startswith("00") else digits


TOKEN_SALT = "django_leads.erased_phone"  # noqa: S105 — an HMAC salt (a namespace), not a secret


def phone_token(phone: str) -> str:
    """The token the erased-address memory keeps for a phone: an HMAC-SHA256 keyed by `SECRET_KEY` — a phone number
    space is small enough to brute-force an unkeyed hash. Rotating `SECRET_KEY` forgets the erased phones."""
    digest = salted_hmac(TOKEN_SALT, normalize_phone(phone), algorithm="sha256").hexdigest()
    return f"phone-{digest[:32]}"
