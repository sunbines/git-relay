#!/bin/sh
set -eu
if [ "${1:-}" = --help ] || [ "${1:-}" = -h ]; then
    echo "Usage: sh script/build-rpm.sh [OUTPUT_DIRECTORY]"
    exit 0
fi
[ "$#" -le 1 ] || { echo "Specify at most one output directory" >&2; exit 2; }
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
output=${1:-$root/dist}
command -v rpmbuild >/dev/null || { echo "Install rpm-build on the build host" >&2; exit 1; }
version=$(PYTHONPATH="$root/src" python3 -c 'from relay_common import VERSION; print(VERSION)')
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# Snapshot only inputs needed to build and check the package.
snapshot=$work/git-relay-$version
mkdir -p "$snapshot/src" "$snapshot/packaging" "$snapshot/conf" "$snapshot/man" \
    "$snapshot/test" "$snapshot/script" "$work/rpm/SOURCES" "$work/rpm/SPECS" "$output"
cp "$root"/src/*.py "$snapshot/src/"
cp "$root/packaging/"stage-linux.sh "$root/packaging/git-relay-linux.sh" "$snapshot/packaging/"
cp "$root/README.md" "$snapshot/"
cp "$root/setup-git-relay.sh" "$snapshot/"
cp "$root/script/git-relay" "$snapshot/script/"
cp "$root/conf/git-relay.toml.example" "$snapshot/conf/"
cp "$root/man/git-relay.1" "$snapshot/man/"
cp "$root"/test/*.py "$snapshot/test/"
PYTHONPATH="$root/src" python3 -c 'from pathlib import Path; import sys; from relay_common import capture_build_metadata; capture_build_metadata(Path(sys.argv[1]), Path(sys.argv[2]))' \
    "$root" "$snapshot/src"
tar -C "$work" -czf "$work/rpm/SOURCES/git-relay-$version.tar.gz" "git-relay-$version"

sed "s/@VERSION@/$version/g" "$root/packaging/git-relay-rpm.spec" > "$work/rpm/SPECS/git-relay.spec"
rpmbuild -ba --define "_topdir $work/rpm" "$work/rpm/SPECS/git-relay.spec"
for package in "$work/rpm/RPMS/noarch/"*.rpm "$work/rpm/SRPMS/"*.rpm; do
    cp "$package" "$output/"
    printf 'Built %s/%s\n' "$output" "$(basename -- "$package")"
done
