# docker-yealink-provisioning

Provisioning server for Yealink devices: generates cfg files from one
`config.json` and serves them via nginx. Phonebooks from Google Contacts follow
in a later release (currently the phonebooks are served empty).

Supported models: **W70B** (DECT base with W73H handsets).

## Services

| Service | Image | Task |
|---|---|---|
| `web` | official `nginx:trixie` | serves cfg files, phonebooks, `/status.json`, `/health` |
| `sync` | `yealink-provisioning`, see [Images](#images) | generates the files from `config.json` into the shared volume |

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

## Code layout (`sync` image)

| File | Purpose |
|---|---|
| `image/app/sync.py` | Entry point and loop: reads `config.json`, writes the generated files atomically, removes stale ones, writes `status.json`, waits for `SYNC_INTERVAL` |
| `image/app/provisioning.py` | Everything Yealink specific: validates the configuration and renders cfg files, boot files and empty phonebooks |
| `image/app/healthcheck.py` | Container healthcheck: the last successful run must be recent enough |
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

## Provisioning the base

Point DHCP option 66 to `http://<server>/`, or enter that URL in the web UI of the
base under *Settings > Auto Provision*. With basic auth enabled, a factory new base
needs `http://user:password@<server>/`.

## Development

```bash
python3 -m unittest discover -s tests -v
```
