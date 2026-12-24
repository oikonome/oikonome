#!/bin/sh
# host-side watcher for the admin console's Reboot button.
# Run ONCE as root:  sudo sh scripts/install-host-reboot-watcher.sh <install-root>
# The console writes <install>/ops-cmd/reboot-requested; the path-unit runs
# a checker that validates the flag, removes it, and reboots.
#
# The ops-cmd drop-box is chowned to the
# CONTAINER's uid at 0700 (never world-writable 1777) so ONLY the app/worker
# container can drop a flag — arbitrary local users and neighbour
# containers can't. The checker additionally (a) rejects a flag not owned
# by that uid and (b) refuses to reboot if the box rebooted in the last 10
# minutes (a compromised container could otherwise loop-reboot the host).
# OIKONOME_REBOOT_UID overrides the container uid (default 10001, the
# Dockerfile's app user; correct for rootful docker, where container uid ==
# host uid). The checker runs as root and asks the app's worker, through
# root's container engine, whether it is busy: on a rootless install that
# engine cannot see the stack, and every reboot is refused (said in the
# journal) — the watcher is for rootful engines.
set -eu
ROOT=${1:?usage: install-host-reboot-watcher.sh <install-root>}
ROOT=$(cd "$ROOT" && pwd)
UID_C=${OIKONOME_REBOOT_UID:-10001}
mkdir -p "$ROOT/ops-cmd"
chown "$UID_C":"$UID_C" "$ROOT/ops-cmd"
chmod 0700 "$ROOT/ops-cmd"

# the check logic lives in a real script, not inline ExecStart shell:
# systemd would expand the % in `stat -c %Y`. $UID_C is baked in at install.
cat > /usr/local/bin/oikonome-reboot-check <<SCRIPT
#!/bin/sh
set -u
ROOT="\$1"
UID_C=$UID_C
f="\$ROOT/ops-cmd/reboot-requested"
[ -f "\$f" ] || exit 0
owner=\$(stat -c %u "\$f")
mtime=\$(stat -c %Y "\$f")
rm -f "\$f"
# the flag must have been written BY THE CONTAINER (its uid), not some
# other local user who managed to reach the dir
if [ "\$owner" != "\$UID_C" ]; then
    echo "reboot flag owned by uid \$owner (not \$UID_C) — ignored"
    exit 0
fi
now=\$(date +%s)
age=\$((now - mtime))
if [ "\$age" -gt 300 ]; then
    echo "stale reboot flag ignored (age \${age}s)"
    exit 0
fi
# loop-DoS guard: at most one console reboot per 10 min. The stamp lives
# in ops-state (persists across the reboot), so a flag written right after
# the box comes back is suppressed.
stamp="\$ROOT/ops-state/.last-console-reboot"
if [ -f "\$stamp" ]; then
    since=\$((now - \$(stat -c %Y "\$stamp")))
    if [ "\$since" -lt 600 ]; then
        echo "reboot suppressed: last console reboot \${since}s ago"
        exit 0
    fi
fi
# Never under a running operation: a reboot in the middle of a console
# command (an upgrade mid-build or mid-migrate) or of a backup, restore or
# reset holding the maintenance lock leaves the schema half upgraded or the
# dump cut short. The request is refused, not queued — the nightly check
# asks again on its next run — and the 10-minute stamp is not taken, so
# that next ask is not suppressed.
busy() {
    lock="\$ROOT/ops-state/.cmd-lock"
    if [ -f "\$lock" ]; then
        holder=\$(cat "\$lock" 2>/dev/null || true)
        if [ -n "\$holder" ] && kill -0 "\$holder" 2>/dev/null \\
           && tr '\\0' ' ' < "/proc/\$holder/cmdline" 2>/dev/null \\
              | grep -q oikonome-command-run; then
            echo "reboot refused: a console command is running (pid \$holder)"
            return 0
        fi
    fi
    if [ -f "\$ROOT/.maintenance.lock" ] && command -v flock >/dev/null 2>&1 \\
       && ! flock -n "\$ROOT/.maintenance.lock" true 2>/dev/null; then
        echo "reboot refused: a backup, restore or reset holds the maintenance lock"
        return 0
    fi
    return 1
}
# What the app itself is doing: a restore, a folder import, a bank link
# being finished, a household's email half sent, the nightly run or a host
# command. Its worker says so in Redis under ops:busy, refreshed while the
# work lasts, and is the only one that knows. Asked from inside the worker
# container through the app's own Redis address, so no password is read or
# handled here. Anything but a clear "nothing" — no compose, a worker or
# Redis that does not answer, an error — counts as busy.
app_busy() {
    if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
        set -- docker compose
    elif command -v podman >/dev/null 2>&1 && podman compose version >/dev/null 2>&1; then
        set -- podman compose
    elif command -v podman-compose >/dev/null 2>&1; then
        set -- podman-compose
    else
        echo "reboot refused: no compose to ask the app whether it is busy"
        return 0
    fi
    # an image from before the app's Redis helper keeps the password in
    # REDIS_URL itself
    ask='import os, redis
try:
    from oikonome.envurls import redis_url
    url = redis_url()
except ImportError:
    url = os.environ["REDIS_URL"]
v = redis.from_url(url, socket_timeout=10).get("ops:busy")
print(v.decode() if v else "")'
    # bounded: the unit is a oneshot with no start limit, so a wedged
    # engine must not hold it (and every later reboot request) for ever
    if ! val=\$(cd "\$ROOT/docker" && timeout 60 "\$@" exec -T worker python -c "\$ask" \\
            2>/dev/null); then
        echo "reboot refused: the app cannot say whether it is busy"
        return 0
    fi
    val=\$(printf '%s' "\$val" | tr -d '\\r' | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*\$//')
    [ -z "\$val" ] && return 1
    echo "reboot refused: the app is busy (\$(printf '%s' "\$val" | head -n 1 | tr -c 'A-Za-z0-9 _.-' '?' | cut -c1-40))"
    return 0
}
busy && exit 0
mkdir -p "\$ROOT/ops-state"; : > "\$stamp"
wall "Oikonome operator requested a reboot (60s grace)"
# grace period: signed-in users are watching a countdown the console set
sleep 60
# an operation that started during the grace is asked about once more —
# the app's own work included: the worker checked it when it asked for
# this reboot, and a restore, import or bank link may have started since
if busy || app_busy; then
    rm -f "\$stamp"
    wall "Oikonome reboot cancelled: an operation started on this instance"
    exit 0
fi
systemctl reboot
SCRIPT
chmod 755 /usr/local/bin/oikonome-reboot-check

# Namespace the units per install dir — a host with several instances (one
# on 8042, a second on 8043) would otherwise have the second install
# clobber the first's shared-name unit, so only one instance's reboot button
# works.
TAG=$(basename "$ROOT" | tr -cd 'a-zA-Z0-9-')
SVC="oikonome-reboot-watcher-$TAG"
cat > "/etc/systemd/system/$SVC.service" <<UNIT
[Unit]
Description=Oikonome console-requested host reboot ($TAG)
[Service]
Type=oneshot
ExecStart=/usr/local/bin/oikonome-reboot-check $ROOT
UNIT
cat > "/etc/systemd/system/$SVC.path" <<UNIT
[Unit]
Description=Watch for Oikonome console reboot requests ($TAG)
[Path]
PathExists=$ROOT/ops-cmd/reboot-requested
Unit=$SVC.service
[Install]
WantedBy=multi-user.target
UNIT
# remove the unnamespaced unit an older install may have left
systemctl disable --now oikonome-reboot-watcher.path 2>/dev/null || true
rm -f /etc/systemd/system/oikonome-reboot-watcher.path \
      /etc/systemd/system/oikonome-reboot-watcher.service
systemctl daemon-reload
systemctl reset-failed "$SVC.service" "$SVC.path" 2>/dev/null || true
systemctl enable --now "$SVC.path"
# the container cannot see host units, so tell it THIS watcher is installed
# (scripts/watcher-marker.sh has the whole rule)
. "$(dirname "$0")/watcher-marker.sh"
watcher_mark "$ROOT" reboot "$TAG"
echo "reboot watcher installed for $ROOT (unit $SVC, drop-box uid $UID_C, 0700)"
echo "note: it needs a rootful engine. Under rootless Podman it never reboots this host."
