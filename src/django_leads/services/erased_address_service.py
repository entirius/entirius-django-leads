# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Memory of erased and anonymised addresses — e-mails and phones — by token: they are never imported or re-created
from a form. A phone's token (`utils/phones.phone_token`) lives in the same table under its own prefix."""

from collections.abc import Iterable

from django_leads.models import ErasedAddress
from django_leads.utils.emails import anonymised_address, normalize_email
from django_leads.utils.phones import normalize_phone, phone_token

SKIP_REASON = "erased_address"
PHONE_WARNING = "erased_phone"  # an import row kept without its contact


def remember(email: str) -> None:
    """Idempotent; a blank address has no token to remember."""
    if not normalize_email(email):
        return
    ErasedAddress.objects.bulk_create([ErasedAddress(token=anonymised_address(email))], ignore_conflicts=True)


def erased_emails(emails: Iterable[str]) -> set[str]:
    """The normalised addresses among `emails` whose token is listed — one select, none without an address."""
    by_token = {anonymised_address(email): normalize_email(email) for email in emails if normalize_email(email)}
    if not by_token:
        return set()
    found = ErasedAddress.objects.filter(token__in=list(by_token)).values_list("token", flat=True)
    return {by_token[token] for token in found}


def remember_phone(phone: str) -> None:
    """Only on a GDPR erasure (never on retention). Idempotent; a number without digits has no token."""
    if not normalize_phone(phone):
        return
    ErasedAddress.objects.bulk_create([ErasedAddress(token=phone_token(phone))], ignore_conflicts=True)


def erased_phones(phones: Iterable[str]) -> set[str]:
    """The normalised numbers among `phones` whose token is listed — one select, none without a number."""
    return erased_contacts([], phones)[1]


def erased_contacts(emails: Iterable[str], phones: Iterable[str]) -> tuple[set[str], set[str]]:
    """(normalised emails, normalised phones) whose token is listed — one select for both, none without any."""
    emails_by_token = {anonymised_address(email): normalize_email(email) for email in emails if normalize_email(email)}
    phones_by_token = {phone_token(phone): normalize_phone(phone) for phone in phones if normalize_phone(phone)}
    if not (emails_by_token or phones_by_token):
        return set(), set()
    tokens = [*emails_by_token, *phones_by_token]
    found = set(ErasedAddress.objects.filter(token__in=tokens).values_list("token", flat=True))
    return (
        {email for token, email in emails_by_token.items() if token in found},
        {phone for token, phone in phones_by_token.items() if token in found},
    )


def is_erased(email: str) -> bool:
    return bool(erased_emails([email]))


class AddressErased(ValueError):
    """The address is in the erased-address memory: no contact may be created with it or changed to it."""


def ensure_not_erased(email: str, phone: str = "") -> None:
    """The one guard of every contact write that sets an address (and of a new contact's phone); blanks pass."""
    if is_erased(email):
        raise AddressErased("this address was erased and cannot be used again")
    if phone and erased_phones([phone]):
        raise AddressErased("this phone number was erased and cannot be used again")
