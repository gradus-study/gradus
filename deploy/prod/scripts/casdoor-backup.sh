#!/bin/sh
# Make a consistent Casdoor SQLite backup and hand off an encrypted copy.
#
# Hook contracts:
#   CASDOOR_BACKUP_ENCRYPT_COMMAND receives $1=input SQLite file and
#   $2=output encrypted file.
#   CASDOOR_BACKUP_OFFSITE_COMMAND receives $1=artifact, $2=checksum,
#   $3=metadata manifest.
# Hooks are shell snippets configured on the host; no credentials belong here.
set -eu
umask 077

mode=${1:-}
case "$mode" in
    daily|pre-change) ;;
    *)
        echo "usage: casdoor-backup.sh daily|pre-change" >&2
        exit 2
        ;;
esac

backup_dir=${CASDOOR_BACKUP_DIR:-/var/backups/gradus/casdoor}
data_dir=${CASDOOR_DATA_DIR:?set CASDOOR_DATA_DIR}
db_path=${CASDOOR_DB_PATH:-$data_dir/casdoor.db}
sqlite_bin=${CASDOOR_SQLITE3_BIN:-sqlite3}
require_encryption=${CASDOOR_BACKUP_REQUIRE_ENCRYPTION:-1}
require_offsite=${CASDOOR_BACKUP_REQUIRE_OFFSITE:-1}

reject_tmp() {
    case "$1" in
        /tmp|/tmp/*) echo "backup paths must not be under /tmp" >&2; exit 2 ;;
    esac
}

reject_tmp "$backup_dir"
reject_tmp "$db_path"
case "$backup_dir:$db_path" in
    *"'"*) echo "backup paths must not contain single quotes" >&2; exit 2 ;;
esac

if [ ! -f "$db_path" ]; then
    echo "Casdoor database does not exist: $db_path" >&2
    exit 1
fi
if ! command -v "$sqlite_bin" >/dev/null 2>&1; then
    echo "sqlite3 is required for an online Casdoor backup" >&2
    exit 1
fi
if [ "$require_encryption" != 0 ] && [ -z "${CASDOOR_BACKUP_ENCRYPT_COMMAND:-}" ]; then
    echo "CASDOOR_BACKUP_ENCRYPT_COMMAND is required" >&2
    exit 2
fi
if [ "$require_offsite" != 0 ] && [ -z "${CASDOOR_BACKUP_OFFSITE_COMMAND:-}" ]; then
    echo "CASDOOR_BACKUP_OFFSITE_COMMAND is required" >&2
    exit 2
fi

case "$mode" in
    daily) target_dir=$backup_dir/daily ;;
    pre-change) target_dir=$backup_dir/pre-change ;;
esac
weekly_dir=$backup_dir/weekly
mkdir -p "$target_dir" "$weekly_dir"

stamp=$(date -u +%Y%m%dT%H%M%SZ)
raw="$target_dir/casdoor-$stamp.sqlite3"

# sqlite3 .backup copies a live database consistently while WAL is active.
"$sqlite_bin" "$db_path" ".backup '$raw'"
if ! "$sqlite_bin" "$raw" "PRAGMA integrity_check;" | grep -qx 'ok'; then
    rm -f "$raw"
    echo "backup integrity_check failed; no unencrypted backup retained" >&2
    exit 1
fi

artifact=$raw
if [ -n "${CASDOOR_BACKUP_ENCRYPT_COMMAND:-}" ]; then
    encrypted=$raw.enc
    if ! sh -c "$CASDOOR_BACKUP_ENCRYPT_COMMAND" casdoor-backup "$raw" "$encrypted"; then
        rm -f "$raw" "$encrypted"
        echo "encryption hook failed; no unencrypted backup retained" >&2
        exit 1
    fi
    if [ ! -s "$encrypted" ]; then
        echo "encryption hook did not create $encrypted" >&2
        exit 1
    fi
    rm -f "$raw"
    artifact=$encrypted
elif [ "$require_encryption" != 0 ]; then
    rm -f "$raw"
    echo "refusing to retain an unencrypted backup" >&2
    exit 2
fi

checksum=$artifact.sha256
metadata=$artifact.metadata
sha256sum "$artifact" > "$checksum"
{
    printf '%s\n' "schema=gradus.casdoor.backup.v1"
    printf 'backup_type=%s\n' "$mode"
    printf 'created_at_utc=%s\n' "$stamp"
    printf 'image=casbin/casdoor:4.34.0@sha256:56c0c35faf8ad48109357a9eda930266abb6a65a01770727399797e06c3230bd\n'
    printf 'casdoor_version=%s\n' "${CASDOOR_VERSION:-4.34.0}"
    printf 'casdoor_digest=%s\n' "${CASDOOR_DIGEST:-sha256:56c0c35faf8ad48109357a9eda930266abb6a65a01770727399797e06c3230bd}"
    printf 'casdoor_model_id=%s\n' "${CASDOOR_MODEL_ID:-gradus/model-gradus}"
    printf 'casdoor_organization=%s\n' "${CASDOOR_ORGANIZATION:-gradus}"
    printf 'config_dir=%s\n' "${CASDOOR_CONFIG_DIR:-unspecified}"
    printf 'config_template=deploy/prod/casdoor/conf/app.conf\n'
} > "$metadata"

if [ -n "${CASDOOR_BACKUP_OFFSITE_COMMAND:-}" ]; then
    sh -c "$CASDOOR_BACKUP_OFFSITE_COMMAND" casdoor-backup "$artifact" "$checksum" "$metadata"
elif [ "$require_offsite" != 0 ]; then
    echo "refusing to mark a backup complete without off-host copy" >&2
    exit 2
fi

prune_artifacts() {
    directory=$1
    keep=$2
    find "$directory" -maxdepth 1 -type f \
        \( -name 'casdoor-*.sqlite3' -o -name 'casdoor-*.sqlite3.enc' \) \
        -printf '%T@ %p\n' | sort -nr | awk -v keep="$keep" 'NR > keep { sub(/^[^ ]+ /, ""); print }' |
        while IFS= read -r old; do
            [ -n "$old" ] || continue
            rm -f "$old" "$old.sha256" "$old.metadata"
        done
}

prune_artifacts "$backup_dir/daily" 7
prune_artifacts "$backup_dir/weekly" 4
prune_artifacts "$backup_dir/pre-change" "${CASDOOR_PRECHANGE_KEEP:-30}"

# The Sunday daily snapshot also seeds the four-copy weekly retention set.
if [ "$mode" = daily ] && [ "$(date -u +%u)" = 7 ]; then
    weekly_artifact=$weekly_dir/$(basename "$artifact")
    cp "$artifact" "$weekly_artifact"
    cp "$checksum" "$weekly_artifact.sha256"
    cp "$metadata" "$weekly_artifact.metadata"
    if [ -n "${CASDOOR_BACKUP_OFFSITE_COMMAND:-}" ]; then
        sh -c "$CASDOOR_BACKUP_OFFSITE_COMMAND" casdoor-backup \
            "$weekly_artifact" "$weekly_artifact.sha256" "$weekly_artifact.metadata"
    fi
    prune_artifacts "$weekly_dir" 4
fi

printf 'Casdoor backup complete: type=%s artifact=%s\n' "$mode" "$artifact"
