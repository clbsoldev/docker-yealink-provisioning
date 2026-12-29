"""Build the phonebooks: validate the accounts, merge contacts and render the XML."""

import logging
from xml.sax.saxutils import escape

import google_contacts
from contacts import NUMBER_FORMATS, Contact, SourceError, format_number
from provisioning import ConfigError

LOG = logging.getLogger("phonebook")
SOURCES = ("google",)
# Yealink labels the numbers of an entry by their position: office, mobile, other.
# Each position lists the number kinds it takes.
SLOTS = (("work",), ("mobile",), ("home", "other"))
# Control characters are not allowed in XML 1.0.
XML_CLEANUP = {code: " " for code in range(32)}


def validate(config):
    """Check accounts and their use in the phonebooks. Raises ConfigError."""
    accounts = config.get("accounts", {})
    for account_id, account in accounts.items():
        where = f"accounts.{account_id}"
        if account.get("source") not in SOURCES:
            raise ConfigError(f"{where}: 'source' must be one of: {', '.join(SOURCES)}")
        if not account.get("refresh_token"):
            raise ConfigError(f"{where}: missing 'refresh_token'")
        for key in ("client_id", "client_secret"):
            if not config.get("google", {}).get(key):
                raise ConfigError(f"google: missing '{key}'")
    number_format = config.get("settings", {}).get("number_format", "national")
    if number_format not in NUMBER_FORMATS:
        allowed = ", ".join(NUMBER_FORMATS)
        raise ConfigError(f"settings: 'number_format' must be one of: {allowed}")
    for book in config.get("phonebooks", []):
        where = f"phonebooks.{book.get('id')}"
        used = book.get("accounts", [])
        if book.get("name_format", "last_first") not in google_contacts.NAME_FIELDS:
            allowed = ", ".join(google_contacts.NAME_FIELDS)
            raise ConfigError(f"{where}: 'name_format' must be one of: {allowed}")
        if unknown := [account for account in used if account not in accounts]:
            raise ConfigError(f"{where}: unknown account '{unknown[0]}'")
        if "primary" in book and book["primary"] not in used:
            raise ConfigError(f"{where}: 'primary' must be one of 'accounts'")


def _same_person(first, second):
    mobiles = set(first.numbers.get("mobile", [])), set(second.numbers.get("mobile", []))
    if mobiles[0] & mobiles[1] or first.emails & second.emails:
        return True
    # A shared landline only counts if the mobile numbers do not contradict each other.
    landlines = [
        {n for kind in ("home", "work", "other") for n in contact.numbers.get(kind, [])}
        for contact in (first, second)
    ]
    return bool(landlines[0] & landlines[1]) and not (mobiles[0] and mobiles[1])


def merge(contact_lists):
    """Merge one list per account, the first list wins the display name.

    Only contacts of different accounts are merged: within one account two entries
    with a shared number (e.g. family members) are kept as they were maintained.
    """
    merged = []
    for contacts in contact_lists:
        existing = list(merged)
        for contact in contacts:
            match = next((entry for entry in existing if _same_person(entry, contact)), None)
            if match is None:
                merged.append(
                    Contact(
                        contact.name,
                        {kind: list(values) for kind, values in contact.numbers.items()},
                        set(contact.emails),
                    )
                )
                continue
            if match.name != contact.name:
                LOG.info("Merged contact '%s' into '%s'", contact.name, match.name)
            for kind, values in contact.numbers.items():
                for number in values:
                    match.add_number(kind, number)
            match.emails |= contact.emails
    return sorted(merged, key=lambda entry: entry.name.casefold())


def number_slots(contact):
    """Split the numbers into rows of (office, mobile, other), "" for a gap.

    Numbers never move to a position with another label. A contact with several
    numbers for one position gets further rows.
    """
    seen = set()
    columns = []
    for kinds in SLOTS:
        numbers = [n for kind in kinds for n in contact.numbers.get(kind, []) if n not in seen]
        numbers = list(dict.fromkeys(numbers))
        seen.update(numbers)
        columns.append(numbers)
    return [
        [column[row] if row < len(column) else "" for column in columns]
        for row in range(max(map(len, columns)))
    ]


def render_xml(title, contacts, number_format="national", country_code="+49"):
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        "<YealinkIPPhoneDirectory>",
        f"  <Title>{escape(title)}</Title>",
    ]
    for contact in contacts:
        name = contact.name.translate(XML_CLEANUP)
        for row, numbers in enumerate(number_slots(contact), start=1):
            lines.append("  <DirectoryEntry>")
            lines.append(f"    <Name>{escape(name if row == 1 else f'{name} ({row})')}</Name>")
            lines += [
                f"    <Telephone>{escape(format_number(n, number_format, country_code))}</Telephone>"
                for n in numbers
            ]
            lines.append("  </DirectoryEntry>")
    lines.append("</YealinkIPPhoneDirectory>")
    return "\n".join(lines) + "\n"


def build(config):
    """Return ({book id: contacts}, {book id: error}). Every account is read only once."""
    validate(config)
    country_code = config.get("settings", {}).get("country_code", "+49")
    cache = {}

    def read(account_id):
        if account_id not in cache:
            account = config["accounts"][account_id]
            try:
                cache[account_id] = google_contacts.fetch(
                    config["google"]["client_id"],
                    config["google"]["client_secret"],
                    account["refresh_token"],
                )
            except SourceError as error:
                cache[account_id] = error
        if isinstance(cache[account_id], SourceError):
            raise SourceError(f"account '{account_id}': {cache[account_id]}")
        return cache[account_id]

    books, errors = {}, {}
    for book in config.get("phonebooks", []):
        book_id = book["id"]
        # The primary account first, it wins the display name.
        used = sorted(book.get("accounts", []), key=lambda a: a != book.get("primary"))
        try:
            lists = []
            for account_id in used:
                people, groups = read(account_id)
                label = config["accounts"][account_id].get("labels", {}).get(book_id)
                group = groups.get(label.casefold()) if label else None
                if label and group is None:
                    LOG.warning("Account '%s': label '%s' not found", account_id, label)
                    continue
                name_format = book.get("name_format", "last_first")
                lists.append(
                    google_contacts.to_contacts(people, group, country_code, name_format)
                )
            books[book_id] = merge(lists)
        except SourceError as error:
            errors[book_id] = str(error)
    return books, errors
