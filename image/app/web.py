"""Render nginx.conf from environment variables and replace this process with nginx."""

import base64
import hashlib
import ipaddress
import logging
import os
import sys
from pathlib import Path

LOG = logging.getLogger("web")
RUN_DIR = Path("/tmp/web")


def parse_networks(value, name):
    """Parse a comma separated list of IPs/CIDRs."""
    networks = []
    for item in filter(None, (part.strip() for part in value.split(","))):
        try:
            networks.append(str(ipaddress.ip_network(item, strict=False)))
        except ValueError:
            sys.exit(f"{name}: '{item}' is not a valid IP address or network")
    return networks


def access_rules(networks, loopback=False):
    if not networks:
        return ""
    allowed = networks + (["127.0.0.1"] if loopback else [])
    lines = [f"allow {network};" for network in allowed] + ["deny all;"]
    return "\n            ".join(lines)


def htpasswd_line(user, password, salt):
    """{SSHA} scheme as supported by nginx auth_basic."""
    digest = hashlib.sha1(password.encode() + salt).digest()
    return f"{user}:{{SSHA}}{base64.b64encode(digest + salt).decode()}\n"


def render_config(data_dir, run_dir, voip, monitoring, auth_file=None, port=80):
    provisioning = access_rules(voip)
    monitor = access_rules(monitoring, loopback=True)
    auth = ""
    if auth_file:
        auth = f'auth_basic "provisioning";\n            auth_basic_user_file {auth_file};'
    return f"""
user www-data;
worker_processes 1;
pid {run_dir}/nginx.pid;
events {{ worker_connections 128; }}

http {{
    include /etc/nginx/mime.types;
    default_type text/plain;
    charset utf-8;
    charset_types text/plain text/xml application/json;
    access_log /dev/stdout;
    server_tokens off;

    server {{
        listen {port};

        location = /health {{
            {monitor}
            default_type application/json;
            alias {run_dir}/health.json;
        }}

        location = /status.json {{
            {monitor}
            default_type application/json;
            alias {data_dir}/status/status.json;
        }}

        location /phonebook/ {{
            {provisioning}
            {auth}
            alias {data_dir}/phonebook/;
        }}

        location / {{
            {provisioning}
            {auth}
            root {data_dir}/provision;
        }}

        # Never serve temporary or hidden files.
        location ~ /\\. {{ return 404; }}
    }}
}}
"""


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    data_dir = Path(os.environ.get("DATA_DIR", "/data"))
    voip = parse_networks(os.environ.get("ALLOW_VOIP", ""), "ALLOW_VOIP")
    monitoring = parse_networks(os.environ.get("ALLOW_MONITORING", ""), "ALLOW_MONITORING")
    user = os.environ.get("BASIC_AUTH_USER", "")
    password = os.environ.get("BASIC_AUTH_PASSWORD", "")

    RUN_DIR.mkdir(parents=True, exist_ok=True)
    RUN_DIR.chmod(0o755)
    (RUN_DIR / "health.json").write_text('{"status": "ok"}\n', "utf-8")

    auth_file = None
    if user and password:
        auth_file = RUN_DIR / "htpasswd"
        auth_file.write_text(htpasswd_line(user, password, os.urandom(8)), "utf-8")
        auth_file.chmod(0o644)
    if not voip and not auth_file:
        LOG.warning("No ALLOW_VOIP and no basic auth: SIP passwords are readable by anyone!")

    conf = RUN_DIR / "nginx.conf"
    conf.write_text(render_config(data_dir, RUN_DIR, voip, monitoring, auth_file), "utf-8")
    os.execvp("nginx", ["nginx", "-e", "/dev/stderr", "-c", str(conf), "-g", "daemon off;"])


if __name__ == "__main__":
    main()
