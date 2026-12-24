#!/bin/sh
# Casdoor readiness probe. This is a database-backed read, not /api/health.
# busybox wget has no --user/--password, so the runtime client credential is sent as a
# Basic Authorization header. Missing env, read failure or a wrong id -> unhealthy.
set -eu

: "${CASDOOR_CLIENT_ID:?}"
: "${CASDOOR_CLIENT_SECRET:?}"
: "${CASDOOR_READINESS_USER_ID:?}"

basic=$(printf '%s:%s' "$CASDOOR_CLIENT_ID" "$CASDOOR_CLIENT_SECRET" | base64 | tr -d '\n')
body=$(
    wget -q -T 3 -O - \
        --header "Authorization: Basic ${basic}" \
        "http://127.0.0.1:8000/api/get-user?owner=gradus&userId=${CASDOOR_READINESS_USER_ID}"
)

case "$body" in
    *'"status":"ok"'*'"data":{'*'"id":"'${CASDOOR_READINESS_USER_ID}'"'*) exit 0 ;;
esac
echo "casdoor readiness: probe account not returned" >&2
exit 1
