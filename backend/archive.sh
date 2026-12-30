#!/bin/sh
# Run inside the PostgreSQL container. Never restore over an existing database.
set -eu
umask 077
export PGHOST=127.0.0.1 PGUSER="$POSTGRES_USER" PGDATABASE="$POSTGRES_DB"
export PGPASSWORD="$POSTGRES_PASSWORD"
case "${2:-}" in ''|*[!a-z0-9_]*) exit 2 ;; esac
archive="/tmp/$2.dump"
case "$1" in
    backup)
        test ! -e "$archive"
        pg_dump -Fc -f "$archive"
        pg_restore -l "$archive" >/dev/null
        ;;
    restore)
        target=$3
        case "$target" in ''|[0-9]*|*[!a-z0-9_]*) exit 2 ;; esac
        test "${#target}" -le 63
        pg_restore -l "$archive" >/dev/null
        createdb -T template0 "$target"
        psql -X -v ON_ERROR_STOP=1 -c "REVOKE ALL ON DATABASE \"$target\" FROM PUBLIC"
        pg_restore --exit-on-error --single-transaction -d "$target" "$archive"
        ;;
    *) exit 2 ;;
esac
