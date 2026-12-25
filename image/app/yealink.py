"""Validate config.json and render Yealink configuration files (no I/O besides templates)."""

import datetime
import re
import zoneinfo
from pathlib import Path
from xml.sax.saxutils import escape

TEMPLATE_DIR = Path(__file__).parent / "templates"
CFG_HEADER = "#!version:1.0.0.1"

# Adding a model means: one entry here plus templates/<MODEL>/common.cfg.
MODELS = {
    "W70B": {"common_file": "y000000000146.cfg", "max_handsets": 10, "max_accounts": 10},
}
MAX_PHONEBOOKS = 5

# (web/base UI language, handset language code)
LANGUAGES = {"en": ("English", 0), "fr": ("French", 1), "de": ("German", 2), "it": ("Italian", 3)}
TONE_COUNTRIES = {"de": "Germany"}

# IANA name -> Yealink time zone name. Unknown zones only get the UTC offset.
TIMEZONE_NAMES = {"Europe/Berlin": "Germany(Berlin)"}

# Only the formats Yealink offers; dotted formats such as DD.MM.YYYY do not exist.
DATE_FORMATS = {
    "WWW MMM DD": 0,
    "DD-MMM-YY": 1,
    "YYYY-MM-DD": 2,
    "DD/MM/YYYY": 3,
    "MM/DD/YY": 4,
    "DD MMM YYYY": 5,
    "WWW DD MMM": 6,
}
TIME_FORMATS = {"12h": 0, "24h": 1}
TRANSPORTS = {"udp": 0, "tcp": 1, "tls": 2, "dns-naptr": 3}

HANDSET_SWITCHES = {
    "auto_answer_on_pickup": "custom.handset.auto_answer.enable",
    "keypad_tone": "custom.handset.keypad_tone.enable",
    "low_battery_tone": "custom.handset.low_battery_tone.enable",
    "eco_mode": "custom.handset.eco_mode.enable",
}

ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


class ConfigError(ValueError):
    """Raised for invalid configuration. Messages must never contain secret values."""


def _require(mapping, key, where):
    value = mapping.get(key)
    if value in (None, "", []):
        raise ConfigError(f"{where}: missing '{key}'")
    return value


def _lookup(table, value, where):
    if value not in table:
        raise ConfigError(f"{where}: unsupported value, allowed: {', '.join(table)}")
    return table[value]


def _by_id(items, where):
    result = {}
    for item in items:
        item_id = _require(item, "id", where)
        if not isinstance(item_id, str) or not ID_PATTERN.match(item_id):
            raise ConfigError(f"{where}: 'id' must match {ID_PATTERN.pattern}")
        if item_id in result:
            raise ConfigError(f"{where}: duplicate id '{item_id}'")
        result[item_id] = item
    return result


def parse_cfg(text):
    """Read 'key = value' lines of a template into an ordered dict."""
    values = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    return values


def render_cfg(values):
    """Serialize a dict to cfg text and refuse values that would break the line format."""
    lines = [CFG_HEADER]
    for key, value in values.items():
        text = str(value)
        if any(char in f"{key}{text}" for char in "\r\n\0"):
            raise ConfigError(f"parameter '{key!s:.60}': line breaks are not allowed")
        lines.append(f"{key} = {text}")
    return "\n".join(lines) + "\n"


def render_boot(includes):
    """Boot file listing the cfg files a base downloads; later files win."""
    lines = [CFG_HEADER]
    lines += [f'include:config "{name}"' for name in includes]
    # Keep values that are absent from the cfg files, e.g. changes made on the handset.
    # Yealink enables the overwrite mode by default as soon as a boot file is used.
    lines.append("overwrite_mode = 0")
    return "\n".join(lines) + "\n"


def settings_values(settings):
    """Translate generic settings into Yealink parameters. Only set keys are emitted."""
    values = {}

    if language := settings.get("language"):
        ui_name, handset_code = _lookup(LANGUAGES, language, "settings.language")
        values["lang.wui"] = ui_name
        values["lang.gui"] = ui_name
        values["custom.handset.language"] = handset_code
        if language in TONE_COUNTRIES:
            values["voice.tone.country"] = TONE_COUNTRIES[language]

    if timezone := settings.get("timezone"):
        try:
            zone = zoneinfo.ZoneInfo(timezone)
        except (zoneinfo.ZoneInfoNotFoundError, ValueError) as error:
            raise ConfigError("settings.timezone: unknown IANA time zone") from error
        # Standard (winter) offset; the base handles daylight saving itself.
        january = datetime.datetime(datetime.date.today().year, 1, 15, tzinfo=zone)
        hours = january.utcoffset().total_seconds() / 3600
        values["local_time.time_zone"] = f"+{hours:g}" if hours > 0 else f"{hours:g}"
        if timezone in TIMEZONE_NAMES:
            values["local_time.time_zone_name"] = TIMEZONE_NAMES[timezone]

    for index, server in enumerate(settings.get("ntp_servers", [])[:2], start=1):
        values[f"local_time.ntp_server{index}"] = server

    return values


def handset_values(handset_settings):
    """Settings that Yealink applies to all registered handsets alike."""
    values = {}
    if time_format := handset_settings.get("time_format"):
        code = _lookup(TIME_FORMATS, time_format, "handset_settings.time_format")
        values["custom.handset.time_format"] = code
        values["local_time.time_format"] = code
    if date_format := handset_settings.get("date_format"):
        code = _lookup(DATE_FORMATS, date_format, "handset_settings.date_format")
        values["custom.handset.date_format"] = code
        values["local_time.date_format"] = code
    for key, parameter in HANDSET_SWITCHES.items():
        if key in handset_settings:
            values[parameter] = int(bool(handset_settings[key]))
    if "protect_user_changes" in handset_settings:
        values["static.auto_provision.custom.handset.protect"] = int(
            bool(handset_settings["protect_user_changes"])
        )
    return values


def account_values(index, account):
    where = f"sip_accounts.{account['id']}"
    prefix = f"account.{index}"
    user = _require(account, "user", where)
    values = {
        f"{prefix}.enable": 1,
        f"{prefix}.label": account.get("label", account["id"]),
        f"{prefix}.display_name": account.get("display_name", account.get("label", user)),
        f"{prefix}.user_name": user,
        f"{prefix}.auth_name": account.get("auth_user", user),
        f"{prefix}.password": _require(account, "password", where),
        f"{prefix}.sip_server.1.address": _require(account, "server", where),
        f"{prefix}.sip_server.1.transport_type": _lookup(
            TRANSPORTS, account.get("transport", "udp"), f"{where}.transport"
        ),
    }
    if "port" in account:
        values[f"{prefix}.sip_server.1.port"] = int(account["port"])
    if account.get("outbound_proxy"):
        values[f"{prefix}.outbound_proxy_enable"] = 1
        values[f"{prefix}.outbound_proxy.1.address"] = account["outbound_proxy"]
        if "outbound_port" in account:
            values[f"{prefix}.outbound_proxy.1.port"] = int(account["outbound_port"])
    return values


def device_values(device, config, sip_accounts, phonebooks, auth):
    """Everything that is specific to one base station (<mac>.cfg)."""
    mac = device["mac"]
    model = MODELS[device["model"]]
    where = f"devices.{mac}"
    values = {}

    if admin_password := device.get("admin_password"):
        values["static.security.user_password"] = f"admin:{admin_password}"

    values.update(settings_values(device.get("settings", {})))
    values.update(handset_values(config.get("handset_settings", {})))

    account_ids = device.get("accounts", [])
    if len(account_ids) > model["max_accounts"]:
        raise ConfigError(f"{where}: too many accounts")
    lines = {}
    for index, account_id in enumerate(account_ids, start=1):
        if account_id not in sip_accounts:
            raise ConfigError(f"{where}: unknown SIP account '{account_id}'")
        lines[account_id] = index
        values.update(account_values(index, sip_accounts[account_id]))

    base_url = config["server"]["base_url"].rstrip("/")
    book_index = {book_id: index for index, book_id in enumerate(phonebooks, start=1)}
    for book_id, index in book_index.items():
        prefix = f"remote_phonebook.data.{index}"
        values[f"{prefix}.url"] = f"{base_url}/phonebook/{book_id}.xml"
        values[f"{prefix}.name"] = phonebooks[book_id].get("name", book_id)
        if auth:
            values[f"{prefix}.username"], values[f"{prefix}.password"] = auth

    for handset in device.get("handsets", []):
        number = int(_require(handset, "id", f"{where}.handsets"))
        here = f"{where}.handsets.{number}"
        if not 1 <= number <= model["max_handsets"]:
            raise ConfigError(f"{here}: id out of range")
        prefix = f"handset.{number}"
        if name := handset.get("name"):
            values[f"{prefix}.name"] = name

        handset_lines = handset.get("lines", [])
        if handset_lines:
            if unknown := [line for line in handset_lines if line not in lines]:
                raise ConfigError(f"{here}: account '{unknown[0]}' is not assigned to the device")
            joined = ",".join(str(lines[line]) for line in handset_lines)
            values[f"{prefix}.incoming_lines"] = joined
            values[f"{prefix}.dial_out_lines"] = joined
            default_line = handset.get("default_line", handset_lines[0])
            if default_line not in handset_lines:
                raise ConfigError(f"{here}: default_line must be one of 'lines'")
            values[f"{prefix}.dial_out_default_line"] = lines[default_line]

        if books := handset.get("phonebooks", []):
            if unknown := [book for book in books if book not in book_index]:
                raise ConfigError(f"{here}: unknown phonebook '{unknown[0]}'")
            values["remote_phonebook.assignment.enable"] = 1
            values[f"{prefix}.remote_phonebook_access"] = ",".join(str(book_index[b]) for b in books)

    values.update(device.get("extra", {}))
    return values


def build_files(config, auth=None):
    """Return ({cfg or boot filename: content}, [phonebook ids]). Raises ConfigError."""
    base_url = _require(_require(config, "server", "config"), "base_url", "server").rstrip("/")
    sip_accounts = _by_id(config.get("sip_accounts", []), "sip_accounts")
    phonebooks = _by_id(config.get("phonebooks", []), "phonebooks")
    if len(phonebooks) > MAX_PHONEBOOKS:
        raise ConfigError(f"phonebooks: at most {MAX_PHONEBOOKS} are supported")
    devices = _require(config, "devices", "config")

    files = {}
    seen_macs = set()
    for entry in devices:
        mac = str(_require(entry, "mac", "devices")).lower().replace(":", "").replace("-", "")
        if not re.fullmatch(r"[0-9a-f]{12}", mac):
            raise ConfigError("devices: 'mac' must contain 12 hex digits")
        if mac in seen_macs:
            raise ConfigError(f"devices: duplicate mac {mac}")
        seen_macs.add(mac)
        device = {**entry, "mac": mac}
        model_name = _require(device, "model", f"devices.{mac}")
        model = _lookup(MODELS, model_name, f"devices.{mac}.model")

        common_name = model["common_file"]
        if common_name not in files:
            common = parse_cfg((TEMPLATE_DIR / model_name / "common.cfg").read_text("utf-8"))
            common["static.auto_provision.server.url"] = f"{base_url}/"
            if auth:
                common["static.auto_provision.server.username"] = auth[0]
                common["static.auto_provision.server.password"] = auth[1]
            common.update(settings_values(config.get("settings", {})))
            common.update(config.get("settings", {}).get("extra", {}))
            files[common_name] = render_cfg(common)

        files[f"{mac}.cfg"] = render_cfg(
            device_values(device, config, sip_accounts, phonebooks, auth)
        )
        files[f"{mac}.boot"] = render_boot([common_name, f"{mac}.cfg"])

    return files, list(phonebooks)


def empty_phonebook(title):
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<YealinkIPPhoneDirectory>\n"
        f"  <Title>{escape(title)}</Title>\n"
        "</YealinkIPPhoneDirectory>\n"
    )
