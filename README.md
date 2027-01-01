# docker-yealink-provisioning

Provisioning server for Yealink devices: generates cfg files from one
`config.json`, builds phonebooks from Google Contacts and serves both via nginx.

Supported models: **W70B** (DECT base with W73H handsets).

## Services

| Service | Image | Task |
|---|---|---|
| `web` | official `nginx:trixie` | serves cfg files, phonebooks, `/status.json`, `/health` |
| `sync` | `yealink-provisioning`, see [Images](#images) | generates the files from `config.json` into the shared volume |
| `cdr` | same image, command `python3 /app/cdr.py` | turns the call events of the base into call records, see [Call records](#call-records) |

A complete stack is in [`examples/compose.yml`](examples/compose.yml), the matching
server block in [`examples/nginx.conf`](examples/nginx.conf):

```bash
cd examples
docker compose up -d
```

## Images

The `sync` image is published to two registries with identical content
(`linux/amd64` and `linux/arm64`):

| Registry | Image |
|---|---|
| GitHub Container Registry | `ghcr.io/clbsoldev/yealink-provisioning:latest` |
| Docker Hub | `clbsoldev/yealink-provisioning:latest` |

`examples/compose.yml` uses GHCR by default. To pull from Docker Hub instead:

```bash
SYNC_IMAGE=clbsoldev/yealink-provisioning:latest docker compose up -d
```

## Monitoring (Zabbix 7.0)

[`zabbix/template_yealink_provisioning.yaml`](zabbix/template_yealink_provisioning.yaml)
monitors the stack through `/health` and `/status.json`.

1. Import the file under *Data collection → Templates → Import*.
2. Link `Yealink Provisioning by HTTP` to a host; no interface is needed.
3. Set `{$PROV.URL}` on the host, e.g. `http://provisioning.example.com`.
4. Allow the Zabbix server or proxy for both paths in the nginx access rules.

| Trigger | Severity |
|---|---|
| Web server is not healthy (5 minutes without a valid answer) | High |
| No sync status received for 15 minutes | Average |
| No successful sync for `{$PROV.SYNC.MAX_AGE}` (default `2h`) | Average |
| Last sync run failed | Warning |

## Code layout (image)

| File | Purpose |
|---|---|
| `image/app/sync.py` | Entry point and loop: reads `config.json`, writes the generated files atomically, removes stale ones, writes `status.json`, waits for `SYNC_INTERVAL` |
| `image/app/provisioning.py` | Yealink provisioning: validates the configuration and renders cfg and boot files |
| `image/app/phonebook.py` | Merges the contacts of all accounts of a book and renders the Yealink XML |
| `image/app/google_contacts.py` | Contact source: Google People API |
| `image/app/contacts.py` | Contact format shared by all sources, number normalization |
| `image/app/cdr.py` | `cdr` service: receives call events, builds the records, serves the export, sends webhooks |
| `image/app/cdr_storage.py` | Storage interface of the call records and its SQLite backend |
| `image/app/healthcheck.py` | Container healthcheck of `sync` and `cdr` |
| `image/app/templates/<MODEL>/common.cfg` | Static parameters of a model, the base of its common cfg file |

## Access protection

Allow lists and basic auth are plain nginx configuration, see the commented lines in
`examples/nginx.conf`. Without them, the SIP passwords are readable by everyone who
can reach the server. There is no TLS, run it in a trusted network only.

With basic auth, set `BASIC_AUTH_USER` / `BASIC_AUTH_PASSWORD` on `sync` as well, so
the credentials are written into the cfg files, and mount a matching `htpasswd` file
into `web`.

## Environment (`sync`)

| Variable | Default | Description |
|---|---|---|
| `BASIC_AUTH_USER` / `BASIC_AUTH_PASSWORD` | empty | credentials written into the cfg files |
| `SYNC_INTERVAL` | `3600` | seconds between runs (minimum 60) |
| `CONFIG_FILE` | `/config/config.json` | configuration file |
| `WEB_GID` | `101` | group allowed to read the generated files (nginx in the official image) |

## Configuration

See [`examples/config.example.json`](examples/config.example.json).

- `settings`: `language` (`en`, `fr`, `de`, `it`), `timezone` (IANA), `ntp_servers`,
  `extra` (raw Yealink parameters for the common file). Devices can override
  `language`, `timezone` and `ntp_servers` in their own `settings`.
- `handset_settings`: applies to all handsets. `time_format` (`12h`, `24h`),
  `date_format` (e.g. `DD/MM/YYYY`; dotted formats do not exist on Yealink),
  `auto_answer_on_pickup`, `keypad_tone`, `low_battery_tone`, `eco_mode`,
  `protect_user_changes`.
- `sip_accounts`: `server`, `port`, `transport` (`udp`, `tcp`, `tls`, `dns-naptr`),
  `user`, `auth_user`, `password`, `outbound_proxy`, `outbound_port`.
- `devices`: `mac`, `model`, `admin_password`, `accounts`, `handsets`, `extra`.
  The `extra` keys override generated parameters.

The configuration is read again on every run. Restart the `sync` service to apply
changes immediately. If it is invalid, the last good files stay in place and
`status.json` reports `"ok": false` with the reason.

## Phonebooks from Google Contacts

A book without `accounts` is served empty. To fill one:

```json
"google": { "client_id": "...", "client_secret": "..." },
"accounts": {
  "alice": { "source": "google", "refresh_token": "...", "labels": { "family": "Landline" } }
},
"phonebooks": [
  { "id": "family", "name": "Family", "accounts": ["alice"], "primary": "alice" }
]
```

- `labels` maps a book id to a Google Contacts label of this account. **Without an
  entry, all contacts with a phone number are used.** A label that does not exist
  contributes nothing and is logged.
- `name_format` of a book: `last_first` (default, "Doe, Jane", sorted by last
  name) or `first_last` ("Jane Doe"). Entries without a person name use the
  company.
- `settings.number_format`: `national` (default, `0171…`) or `e164` (`+49171…`).
  Use what your provider signals for incoming calls, otherwise the handset shows
  no caller name. Numbers outside `settings.country_code` (default `+49`) always
  keep the `+` form. `national` assumes the trunk prefix `0`.
- Yealink labels numbers by position, so every entry has the fixed order office,
  mobile, other (home and custom types). Missing numbers stay empty, additional
  ones of the same kind get a further entry ("Name (2)").
- Contacts of different accounts are merged by mobile number, e-mail address or a
  shared landline (unless the mobile numbers differ). The `primary` account wins
  the name.
- If an account cannot be read or a filled book would become empty, the last file
  stays in place and `status.json` reports `"ok": false`.

### Google setup

1. In the [Google Cloud Console](https://console.cloud.google.com/) create a project
   and enable the **People API**.
2. Configure the OAuth consent screen (audience "External") with the scope
   `contacts.readonly` and publish it (**In production**). In "Testing" the refresh
   token expires after 7 days. The "unverified app" warning at login is expected.
3. Create an OAuth client of type **Desktop app** and download the JSON file.
4. Once per Google account, on your own computer:

   ```bash
   python3 tools/google_auth.py client_secret.json
   ```

`config.json` then contains secrets, protect it accordingly. Delete the downloaded
`client_secret.json` after storing its values.

## Call records

The base reports calls with its action URLs. nginx passes `/event/` on to the
`cdr` service, which writes one record per call. Set these parameters in the
`extra` section of the device (replace `<server>`):

```json
"action_url.incoming_call": "http://<server>/event/incoming_call?local=$local&remote=$remote&caller=$callerID&call_id=$call_id",
"action_url.outgoing_call": "http://<server>/event/outgoing_call?local=$local&remote=$remote&caller=$callerID&call_id=$call_id",
"action_url.call_established": "http://<server>/event/call_established?local=$local&remote=$remote&call_id=$call_id",
"action_url.call_terminated": "http://<server>/event/call_terminated?local=$local&remote=$remote&call_id=$call_id",
"action_url.missed_call": "http://<server>/event/missed_call?local=$local&remote=$remote&caller=$callerID&call_id=$call_id"
```

- A record has the fields `event` (`missed`, `answered`, `outgoing`), `direction`,
  `account` (id of the SIP account), `local_number`, `number`, `name`, `start`,
  `duration` (seconds talked) and `call_id`.
- Names come from the generated phonebooks.
- Export: `/cdr.json` and `/cdr.csv` (`;` separated), newest first. Protect both
  paths in nginx with an allow list and basic auth. Without TLS the password is
  sent unencrypted.
- `notify` of a SIP account: `url`, optional `headers` and `events` (default
  `["missed"]`). The record is sent as JSON with `POST`. A failed request is
  repeated with a growing delay for one day. Redirects count as failure.
- `cdr.retention_days` (default `90`): older records are deleted.
- `cdr.database.type`: only `sqlite` so far (`path`, default `/cdr/cdr.db`). Use a
  volume that nginx cannot read.

Restart the `cdr` service after changing `cdr.database`.

## Provisioning the base

Point DHCP option 66 to `http://<server>/`, or enter that URL in the web UI of the
base under *Settings > Auto Provision*. With basic auth enabled, a factory new base
needs `http://user:password@<server>/`.

## Development

```bash
python3 -m unittest discover -s tests -v
```
