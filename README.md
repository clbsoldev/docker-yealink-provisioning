# docker-yealink-provisioning

Provisioning server for Yealink devices: generates cfg files from one
`config.json` and serves them via nginx. Phonebooks from Google Contacts follow
in a later release (currently the phonebooks are served empty).

Supported models: **W70B** (DECT base with W73H handsets).

## Services

One image, two roles:

| Command | Task |
|---|---|
| `web` (default) | nginx, serves cfg files, phonebooks, `/status.json`, `/health` |
| `sync` | generates the files from `config.json` into the shared volume |

```yaml
services:
  web:
    image: ghcr.io/clbsoldev/yealink-provisioning:latest
    command: web
    restart: unless-stopped
    ports: ["80:80"]
    environment:
      ALLOW_VOIP: "192.0.2.0/24"
      ALLOW_MONITORING: "198.51.100.10"
    volumes: ["data:/data:ro"]
  sync:
    image: ghcr.io/clbsoldev/yealink-provisioning:latest
    command: sync
    restart: unless-stopped
    volumes:
      - "data:/data"
      - "./config/config.json:/config/config.json:ro"
volumes:
  data: {}
```

## Environment

| Variable | Role | Default | Description |
|---|---|---|---|
| `ALLOW_VOIP` | web | empty | IPs/CIDRs allowed to fetch cfg and phonebooks (comma separated) |
| `ALLOW_MONITORING` | web | empty | IPs/CIDRs allowed to fetch `/status.json` and `/health` |
| `BASIC_AUTH_USER` / `BASIC_AUTH_PASSWORD` | both | empty | optional basic auth, also written into the cfg files |
| `SYNC_INTERVAL` | sync | `3600` | seconds between runs (minimum 60) |
| `CONFIG_FILE` | sync | `/config/config.json` | configuration file |

Without `ALLOW_VOIP` and without basic auth, the SIP passwords are readable by
everyone who can reach the server. There is no TLS, run it in a trusted network only.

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
