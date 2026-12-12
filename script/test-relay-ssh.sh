#!/bin/sh
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
work=$(mktemp -d)
cleanup() {
    if [ -s "$work/sshd.pid" ]; then
        kill "$(cat "$work/sshd.pid")" 2>/dev/null || sudo kill "$(cat "$work/sshd.pid")" 2>/dev/null || true
    fi
    rm -rf "$work"
}
trap cleanup EXIT
sshd=$(command -v sshd || printf '%s' /usr/sbin/sshd)
if [ "$(id -u)" -eq 0 ]; then
    run_admin() { "$@"; }
else
    run_admin() { sudo "$@"; }
fi

port=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
ssh-keygen -q -t ed25519 -N '' -f "$work/host"
ssh-keygen -q -t ed25519 -N '' -f "$work/client"
cat > "$work/sshd_config" <<EOF
Port $port
ListenAddress 127.0.0.1
HostKey $work/host
PidFile $work/sshd.pid
AuthorizedKeysFile $work/client.pub
StrictModes no
PermitRootLogin prohibit-password
PasswordAuthentication no
KbdInteractiveAuthentication no
UsePAM yes
AllowUsers $(id -un)
EOF
run_admin mkdir -p /run/sshd
run_admin "$sshd" -f "$work/sshd_config" -E "$work/sshd.log"
export RELAY_TEST_SSH_PORT="$port" RELAY_TEST_SSH_KEY="$work/client" RELAY_TEST_SSH_USER="$(id -un)"
cd "$root"
if ! python3 -m unittest discover -s test -p 'test_end_to_end.py' -v; then
    cat "$work/sshd.log" >&2
    exit 1
fi
