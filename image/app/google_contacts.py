"""Read contacts of one Google account via the People API (scope contacts.readonly)."""

import json
import urllib.error
import urllib.parse
import urllib.request

from contacts import Contact, SourceError, normalize_number

TOKEN_URL = "https://oauth2.googleapis.com/token"
API_URL = "https://people.googleapis.com/v1"
TIMEOUT = 30

# Google number types (lower case) -> common kind. Unlisted and custom types are "other".
NUMBER_KINDS = {
    "mobile": "mobile",
    "iphone": "mobile",
    "workmobile": "mobile",
    "home": "home",
    "work": "work",
}
SKIPPED_TYPES = {"homefax", "workfax", "otherfax", "pager", "workpager"}
# Phonebook setting "name_format" -> name field of the People API.
NAME_FIELDS = {"first_last": "displayName", "last_first": "displayNameLastFirst"}


def _request(url, data=None, headers=None):
    request = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        # Only the error code, e.g. "invalid_grant". The full body is not logged.
        try:
            detail = json.load(error).get("error", "")
            if isinstance(detail, dict):
                detail = detail.get("status", "")
        except (ValueError, AttributeError):
            detail = ""
        raise SourceError(f"Google answered HTTP {error.code} {detail}".strip()) from error
    except (OSError, ValueError) as error:
        raise SourceError(f"Google request failed: {type(error).__name__}") from error


def access_token(client_id, client_secret, refresh_token):
    body = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
    ).encode()
    return _request(TOKEN_URL, data=body)["access_token"]


def _pages(path, params, key, token):
    """Yield all items of a paginated People API list."""
    params = dict(params)
    while True:
        page = _request(
            f"{API_URL}/{path}?{urllib.parse.urlencode(params)}",
            headers={"Authorization": f"Bearer {token}"},
        )
        yield from page.get(key, [])
        if not page.get("nextPageToken"):
            return
        params["pageToken"] = page["nextPageToken"]


def fetch(client_id, client_secret, refresh_token):
    """Return (people, {label name in lower case: group resource name})."""
    token = access_token(client_id, client_secret, refresh_token)
    groups = {}
    for group in _pages("contactGroups", {"pageSize": 1000}, "contactGroups", token):
        for key in ("name", "formattedName"):
            if group.get(key):
                groups[group[key].casefold()] = group["resourceName"]
    params = {
        "pageSize": 1000,
        "personFields": "names,organizations,phoneNumbers,emailAddresses,memberships",
    }
    people = list(_pages("people/me/connections", params, "connections", token))
    return people, groups


def to_contacts(people, group=None, country_code="+49", name_format="last_first"):
    """Convert People API entries with a number, optionally only members of a group."""
    result = []
    for person in people:
        if group and not any(
            membership.get("contactGroupMembership", {}).get("contactGroupResourceName") == group
            for membership in person.get("memberships", [])
        ):
            continue
        names = person.get("names") or [{}]
        organizations = person.get("organizations") or [{}]
        name = (
            names[0].get(NAME_FIELDS[name_format])
            or names[0].get("displayName")
            or organizations[0].get("name")
        )
        if not name:
            continue
        contact = Contact(name=name)
        for entry in person.get("phoneNumbers", []):
            number_type = entry.get("type", "").casefold()
            if number_type in SKIPPED_TYPES:
                continue
            raw = entry.get("canonicalForm") or entry.get("value", "")
            contact.add_number(
                NUMBER_KINDS.get(number_type, "other"), normalize_number(raw, country_code)
            )
        contact.emails = {
            entry["value"].casefold()
            for entry in person.get("emailAddresses", [])
            if entry.get("value")
        }
        if contact.all_numbers():
            result.append(contact)
    return result
