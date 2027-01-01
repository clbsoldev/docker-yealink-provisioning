# Changelog

## Unreleased
- Call detail records: new `cdr` service with JSON/CSV export, webhook per SIP account and SQLite storage
- Fix: no caller name on incoming calls, numbers are now written in national format by default (`settings.number_format`, `country_code`)
- Fix: the handset showed wrong labels, numbers now have a fixed position per type
- Contacts are shown and sorted as `Last, First`, configurable with the phonebook setting `name_format`
- Phonebooks from Google Contacts (label filter, merge across accounts) and `tools/google_auth.py` to obtain the refresh token
- Zabbix 7.0 template for monitoring the stack
- Rename `yealink.py` to `provisioning.py`
- Fix: log to stdout, syslog showed every message of the sync service as an error
- Generate a `<mac>.boot` file per base, which includes the common and the device cfg
- Base re-fetches its configuration every 60 minutes
- Fix: use `account.X.outbound_proxy.Y.*`, the base ignored the previous outbound proxy parameters
- Provisioning for Yealink W70B generated from `config.json`
- Served by the official nginx image, with an example compose file and server block
- Empty remote phonebooks as placeholders for the Google Contacts sync
