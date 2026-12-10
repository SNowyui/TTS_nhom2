#!/bin/sh
set -eu

# Compose starts this wrapper as root to prepare its existing data mount.
# Preserve a host-owned bind mount's UID and GID when dropping privileges.
if [ "$(id -u)" -eq 0 ]; then
    data=/app/data
    cache=/models/huggingface
    uid=$(stat -c '%u' "$data")
    gid=$(stat -c '%g' "$data")
    if [ "$uid" -eq 0 ]; then
        uid=10001
        gid=10001
    fi
    find "$data" -xdev -uid 0 -exec chown -h "$uid:$gid" {} +
    find "$cache" -xdev ! -uid "$uid" -exec chown -h "$uid:$gid" {} +
    export HOME=/tmp
    exec gosu "$uid:$gid" "$@"
fi

exec "$@"
