#!/bin/sh
# Populate a package root. Both native builders use the same install layout.
set -eu
[ "$#" -eq 2 ] || { echo "Usage: stage-linux.sh SOURCE DESTDIR" >&2; exit 2; }
source_dir=$1
stage=$2
[ -n "$stage" ] && [ "$stage" != / ] || { echo "Supply an isolated package root" >&2; exit 2; }

install -d "$stage/usr/bin" "$stage/usr/lib/git-relay" \
    "$stage/usr/share/man/man1" "$stage/usr/share/doc/git-relay" "$stage/etc/git-relay"
install -m 0755 "$source_dir/packaging/git-relay-linux.sh" "$stage/usr/bin/git-relay"
install -m 0644 "$source_dir"/src/*.py "$stage/usr/lib/git-relay/"
install -m 0644 "$source_dir/conf/git-relay.toml.example" "$stage/etc/git-relay/git-relay.toml"
install -m 0644 "$source_dir/README.md" "$source_dir/conf/git-relay.toml.example" \
    "$stage/usr/share/doc/git-relay/"
gzip -n -9c "$source_dir/man/git-relay.1" > "$stage/usr/share/man/man1/git-relay.1.gz"
chmod 0644 "$stage/usr/share/man/man1/git-relay.1.gz"

# The RPM source snapshot already contains metadata. Direct DEB builds
# collect it here, while the original checkout is still available.
if [ -f "$source_dir/src/git-relay-build.json" ]; then
    install -m 0644 "$source_dir/src/git-relay-build.json" "$stage/usr/lib/git-relay/"
else
    PYTHONPATH="$source_dir/src" python3 -c 'from pathlib import Path; import sys; from relay_common import capture_build_metadata; capture_build_metadata(Path(sys.argv[1]), Path(sys.argv[2]))' \
        "$source_dir" "$stage/usr/lib/git-relay"
    chmod 0644 "$stage/usr/lib/git-relay/git-relay-build.json"
fi
