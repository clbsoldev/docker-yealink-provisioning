#!/bin/sh
# One image, two roles: "web" (nginx) and "sync" (file generator).
set -eu

case "${1:-web}" in
    web)
        echo web > /tmp/role
        exec python3 /app/web.py
        ;;
    sync)
        echo sync > /tmp/role
        exec python3 /app/sync.py
        ;;
    *)
        exec "$@"
        ;;
esac
