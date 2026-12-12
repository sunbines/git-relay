#!/bin/sh
set -eu
if [ "${1:-}" = --help ] || [ "${1:-}" = -h ]; then
    echo "Usage: sh script/build-deb.sh [OUTPUT_DIRECTORY]"
    exit 0
fi
[ "$#" -le 1 ] || { echo "Specify at most one output directory" >&2; exit 2; }
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
output=${1:-$root/dist}
command -v dpkg-deb >/dev/null || { echo "Install dpkg on the build host" >&2; exit 1; }
version=$(PYTHONPATH="$root/src" python3 -c 'from relay_common import VERSION; print(VERSION)')
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
stage=$work/git-relay
install -d -m 0755 "$stage/DEBIAN" "$output"
sh "$root/packaging/stage-linux.sh" "$root" "$stage"
maintainer=${DEB_MAINTAINER:-git-relay maintainers <maintainers@example.invalid>}

cat > "$stage/DEBIAN/control" <<EOF
Package: git-relay
Version: $version-1
Architecture: all
Maintainer: $maintainer
Section: vcs
Priority: optional
Depends: python3 (>= 3.9), git, openssh-client
Recommends: python3-paramiko, python3-tk
Homepage: https://github.com/sunbines/git-relay
Description: Clone and synchronize Git repositories through SSH
 Transfer repository archives and Git bundles through a Linux relay.
 Includes the git-relay command and its Unix manual.
EOF
printf '%s\n' /etc/git-relay/git-relay.toml > "$stage/DEBIAN/conffiles"
package=$output/git-relay_${version}-1_all.deb
if dpkg-deb --help | grep -q -- '--root-owner-group'; then
    dpkg-deb --root-owner-group --build "$stage" "$package"
elif [ "$(id -u)" -eq 0 ]; then
    dpkg-deb --build "$stage" "$package"
else
    echo 'This dpkg-deb requires root or fakeroot to create a root-owned package' >&2
    exit 1
fi
printf 'Built %s\n' "$package"
