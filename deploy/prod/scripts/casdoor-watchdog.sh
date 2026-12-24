#!/bin/sh
# Restart Casdoor on readiness failure, with one budget for both Docker
# restart-policy loops and watchdog restarts. Run this from a host timer.
set -eu

container_name=${CASDOOR_CONTAINER_NAME:-gradus-casdoor}
state_dir=${CASDOOR_WATCHDOG_STATE_DIR:-/var/lib/gradus-casdoor-watchdog}
max_restarts=${CASDOOR_WATCHDOG_MAX_RESTARTS_PER_HOUR:-3}
cooldown=${CASDOOR_WATCHDOG_COOLDOWN_SECONDS:-300}

case "$state_dir" in
    /tmp|/tmp/*) echo "watchdog state must not be under /tmp" >&2; exit 2 ;;
esac
case "$max_restarts" in
    ''|*[!0-9]*) echo "CASDOOR_WATCHDOG_MAX_RESTARTS_PER_HOUR must be numeric" >&2; exit 2 ;;
esac
case "$cooldown" in
    ''|*[!0-9]*) echo "CASDOOR_WATCHDOG_COOLDOWN_SECONDS must be numeric" >&2; exit 2 ;;
esac

mkdir -p "$state_dir"
lock_file=$state_dir/.lock
exec 9>"$lock_file"
if ! flock -n 9; then
    # A concurrent minute tick is harmless; the owner is doing the work.
    exit 0
fi

now=$(date +%s)
events_file=$state_dir/restart-events
last_count_file=$state_dir/last-restart-count
last_watchdog_file=$state_dir/last-watchdog-restart
tripped_file=$state_dir/tripped

log() {
    message=$1
    printf '%s\n' "casdoor-watchdog: $message" >&2
    if command -v logger >/dev/null 2>&1; then
        logger -t gradus-casdoor-watchdog "$message" 2>/dev/null || :
    fi
}

alert() {
    message=$1
    log "ALERT: $message"
    if [ -n "${CASDOOR_WATCHDOG_ALERT_COMMAND:-}" ]; then
        if ! sh -c "$CASDOOR_WATCHDOG_ALERT_COMMAND" gradus-casdoor-watchdog "$message"; then
            log "alert hook failed"
        fi
    fi
}

write_value() {
    value=$1
    destination=$2
    temporary=$state_dir/.$(basename "$destination").$$
    printf '%s\n' "$value" > "$temporary"
    mv "$temporary" "$destination"
}

trip() {
    reason=$1
    if [ ! -f "$tripped_file" ]; then
        write_value "$now $reason" "$tripped_file"
        docker stop "$container_name" >/dev/null 2>&1 || log "docker stop failed"
        alert "$reason; container stopped and automatic restarts are disabled until $tripped_file is cleared"
    else
        log "restart budget is tripped; leaving container stopped"
    fi
    exit 2
}

inspect=$(docker inspect --format '{{.RestartCount}}|{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$container_name") || {
    alert "cannot inspect $container_name"
    exit 1
}
old_ifs=$IFS
IFS='|'
read -r restart_count container_status health_status <<EOF
$inspect
EOF
IFS=$old_ifs

case "$restart_count" in
    ''|*[!0-9]*) alert "invalid Docker restart count"; exit 1 ;;
esac

if [ -f "$tripped_file" ]; then
    log "restart budget is tripped; leaving container stopped"
    exit 2
fi

# Retain only the one-hour rolling budget. The file is in the configured
# persistent state directory, not /tmp.
if [ -f "$events_file" ]; then
    pruned=$state_dir/.restart-events.$$
    awk -F '|' -v cutoff=$((now - 3600)) 'NF && $1 >= cutoff' "$events_file" > "$pruned"
    mv "$pruned" "$events_file"
else
    : > "$events_file"
fi

event_count=$(awk 'NF { count += 1 } END { print count + 0 }' "$events_file")
if [ ! -f "$last_count_file" ]; then
    # Installation/recreation baseline: do not charge historical restarts.
    write_value "$restart_count" "$last_count_file"
else
    previous_count=$(cat "$last_count_file")
    case "$previous_count" in
        ''|*[!0-9]*) previous_count=$restart_count ;;
    esac
    if [ "$restart_count" -lt "$previous_count" ]; then
        # Container recreation resets Docker's cumulative RestartCount.
        log "Docker restart count reset from $previous_count to $restart_count"
    elif [ "$restart_count" -gt "$previous_count" ]; then
        difference=$((restart_count - previous_count))
        i=0
        # A rapid crash loop can make RestartCount jump by thousands between
        # timer ticks. Record only enough events to exhaust the budget.
        while [ "$i" -lt "$difference" ] && [ "$event_count" -lt "$max_restarts" ]; do
            printf '%s|runtime\n' "$now" >> "$events_file"
            i=$((i + 1))
            event_count=$((event_count + 1))
        done
        log "observed $difference runtime restart(s)"
    fi
    write_value "$restart_count" "$last_count_file"
fi

event_count=$(awk 'NF { count += 1 } END { print count + 0 }' "$events_file")
if [ "$event_count" -ge "$max_restarts" ]; then
    trip "restart budget exhausted ($event_count restart(s) in the last hour)"
fi

if [ "$health_status" = unhealthy ]; then
    if [ -f "$last_watchdog_file" ]; then
        last_watchdog=$(cat "$last_watchdog_file")
        case "$last_watchdog" in
            ''|*[!0-9]*) last_watchdog=0 ;;
        esac
    else
        last_watchdog=0
    fi
    if [ "$last_watchdog" -gt 0 ] && [ $((now - last_watchdog)) -lt "$cooldown" ]; then
        log "health is unhealthy; restart cooldown is active"
        exit 0
    fi
    log "health is unhealthy; restarting $container_name"
    if ! docker restart "$container_name" >/dev/null; then
        alert "docker restart failed for $container_name"
        exit 1
    fi
    printf '%s|watchdog\n' "$now" >> "$events_file"
    write_value "$now" "$last_watchdog_file"
    event_count=$((event_count + 1))
    log "restart completed ($event_count restart(s) in the last hour)"
fi

exit 0
