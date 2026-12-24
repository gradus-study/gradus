#!/bin/sh
# Verify a Casdoor SQLite backup in an isolated staging restore directory.
# This script never replaces a live database and never creates work under /tmp.
set -eu
umask 077

usage() {
    echo "usage: casdoor-restore-verify.sh --backup FILE --restore-dir DIR" >&2
    echo "       --expected-users N --expected-permissions N --expected-groups N" >&2
    exit 2
}

backup=
restore_dir=
expected_users=
expected_permissions=
expected_groups=
while [ "$#" -gt 0 ]; do
    case "$1" in
        --backup) [ "$#" -ge 2 ] || usage; backup=$2; shift 2 ;;
        --restore-dir) [ "$#" -ge 2 ] || usage; restore_dir=$2; shift 2 ;;
        --expected-users) [ "$#" -ge 2 ] || usage; expected_users=$2; shift 2 ;;
        --expected-permissions) [ "$#" -ge 2 ] || usage; expected_permissions=$2; shift 2 ;;
        --expected-groups) [ "$#" -ge 2 ] || usage; expected_groups=$2; shift 2 ;;
        *) usage ;;
    esac
done

[ -n "$backup" ] && [ -n "$restore_dir" ] &&
    [ -n "$expected_users" ] && [ -n "$expected_permissions" ] && [ -n "$expected_groups" ] || usage

case "$restore_dir" in
    /tmp|/tmp/*) echo "restore directory must not be under /tmp" >&2; exit 2 ;;
esac
case "$backup:$restore_dir" in
    *"'"*) echo "paths must not contain single quotes" >&2; exit 2 ;;
esac

sqlite_bin=${CASDOOR_SQLITE3_BIN:-sqlite3}
command -v "$sqlite_bin" >/dev/null 2>&1 || {
    echo "sqlite3 is required for restore verification" >&2
    exit 1
}
[ -f "$backup" ] || { echo "backup does not exist: $backup" >&2; exit 1; }
[ -f "$backup.sha256" ] || { echo "checksum is missing: $backup.sha256" >&2; exit 1; }
sha256sum -c "$backup.sha256"

mkdir -p "$restore_dir"
if find "$restore_dir" -mindepth 1 -print -quit | grep -q .; then
    echo "restore directory must be empty: $restore_dir" >&2
    exit 2
fi

restored=$restore_dir/casdoor.db
case "$backup" in
    *.enc)
        [ -n "${CASDOOR_BACKUP_DECRYPT_COMMAND:-}" ] || {
            echo "CASDOOR_BACKUP_DECRYPT_COMMAND is required for encrypted input" >&2
            exit 2
        }
        sh -c "$CASDOOR_BACKUP_DECRYPT_COMMAND" casdoor-restore "$backup" "$restored"
        ;;
    *)
        cp "$backup" "$restored"
        ;;
esac
[ -s "$restored" ] || { echo "restore produced no database" >&2; exit 1; }

integrity=$("$sqlite_bin" "$restored" "PRAGMA integrity_check;")
[ "$integrity" = ok ] || {
    echo "integrity_check failed: $integrity" >&2
    exit 1
}

users=$("$sqlite_bin" "$restored" 'SELECT COUNT(*) FROM "user";')
permissions=$("$sqlite_bin" "$restored" 'SELECT COUNT(*) FROM "permission";')
groups=$("$sqlite_bin" "$restored" 'SELECT COUNT(*) FROM "group";')

case "$expected_users:$expected_permissions:$expected_groups:$users:$permissions:$groups" in
    *[!0-9:]*)
        echo "expected and actual counts must be numeric" >&2
        exit 2
        ;;
esac
[ "$users" = "$expected_users" ] || { echo "user count mismatch: $users" >&2; exit 1; }
[ "$permissions" = "$expected_permissions" ] ||
    { echo "permission count mismatch: $permissions" >&2; exit 1; }
[ "$groups" = "$expected_groups" ] || { echo "group count mismatch: $groups" >&2; exit 1; }

printf 'Restore verification passed: users=%s permissions=%s groups=%s database=%s\n' \
    "$users" "$permissions" "$groups" "$restored"
