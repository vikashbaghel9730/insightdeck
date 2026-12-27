#!/bin/sh
# Mounted disks can belong to root. Hand the storage folder to the "app" user, then run as that user.
set -e
if [ "$(id -u)" = 0 ]; then
    chown -R app:app /app/storage
    exec setpriv --reuid=app --regid=app --init-groups "$@"
fi
exec "$@"
