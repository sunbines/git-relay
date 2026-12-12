#!/bin/sh
set -eu

usage() {
    cat <<'EOF'
Usage: ./setup-git-relay.sh [--prefix DIR] [--force] [--uninstall [--build]]

Install git-relay and its manual independently of the source checkout.
Root uses /usr/local by default; other users use ~/.local. The program is
stored under PREFIX/lib/git-relay. The configuration template is copied to
/etc/git-relay/git-relay.toml only if no configuration exists there.

Options:
  --prefix DIR   install under DIR
  --force        overwrite conflicting command or manual entries; allow
                 removal of an unrelated command on uninstall
  --uninstall    remove the command, manual, and installed program files
  --build        with --uninstall, also remove .build-venv, build, dist,
                 and Python caches
  -h, --help     show this help
EOF
}

prefix=
force=0
uninstall=0
build=0
while [ $# -gt 0 ]; do
    case "$1" in
        --prefix)
            [ $# -ge 2 ] || { echo "[setup] --prefix requires an argument" >&2; exit 2; }
            prefix=$2
            shift 2
            ;;
        --prefix=*)
            prefix=${1#*=}
            shift
            ;;
        --force)
            force=1
            shift
            ;;
        --uninstall)
            uninstall=1
            shift
            ;;
        --build)
            build=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "[setup] unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

if [ "$build" -eq 1 ] && [ "$uninstall" -ne 1 ]; then
    echo "[setup] --build requires --uninstall" >&2
    exit 2
fi

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
root=$here
source=$root/script/git-relay
man_source=$root/man/git-relay.1
marker=.source-install

if [ -f "$here/$marker" ]; then
    if [ "$uninstall" -ne 1 ] || [ "$build" -eq 1 ]; then
        echo "[setup] use this installed copy with --uninstall; use a checkout to install or clean build files" >&2
        exit 2
    fi
    prefix=$(CDPATH= cd -- "$here/../.." && pwd -P)
fi

if [ -z "$prefix" ]; then
    if [ "$(id -u)" -eq 0 ]; then
        prefix=/usr/local
    else
        prefix=$HOME/.local
    fi
fi

[ "$uninstall" -eq 1 ] || mkdir -p "$prefix"
if [ -d "$prefix" ]; then
    prefix=$(CDPATH= cd -- "$prefix" && pwd -P)
fi
bin_dir=$prefix/bin
target=$bin_dir/git-relay
man_dir=$prefix/share/man/man1
man_target=$man_dir/git-relay.1
lib_parent=$prefix/lib
lib_dir=$lib_parent/git-relay
installed_source=$lib_dir/script/git-relay
installed_manual=$lib_dir/man/git-relay.1

exists() {
    [ -e "$1" ] || [ -L "$1" ]
}

is_installed_tree() {
    [ ! -L "$lib_dir" ] && [ -d "$lib_dir" ] && [ -f "$lib_dir/$marker" ]
}

is_our_link() {
    [ -L "$1" ] || return 1
    link_path=$(readlink "$1")
    [ "$link_path" = "$2" ] || [ "$link_path" = "$3" ]
}

if [ "$uninstall" -eq 1 ]; then
    if ! exists "$target"; then
        echo "[setup] no installed command at $target"
    else
        if ! is_our_link "$target" "$source" "$installed_source" && [ "$force" -ne 1 ]; then
            echo "[setup] $target was not installed by this repository; use --force to remove it anyway" >&2
            exit 1
        fi
        rm -f "$target"
        echo "[setup] removed $target"
    fi
    if is_our_link "$man_target" "$man_source" "$installed_manual"; then
        rm -f "$man_target"
        echo "[setup] removed $man_target"
    fi
    if is_installed_tree; then
        rm -rf -- "$lib_dir"
        echo "[setup] removed $lib_dir"
    fi
    if [ "$build" -eq 1 ]; then
        rm -rf "$root/.build-venv" "$root/build" "$root/dist"
        find "$root/src" -type d -name __pycache__ -prune -exec rm -rf {} +
        echo "[setup] removed build artifacts and Python caches"
    fi
    exit 0
fi

[ -f "$root/src/git_relay.py" ] || {
    echo "[setup] missing $root/src/git_relay.py" >&2
    exit 1
}
[ -f "$source" ] || {
    echo "[setup] missing $source" >&2
    exit 1
}
[ -f "$man_source" ] || {
    echo "[setup] missing $man_source" >&2
    exit 1
}
command -v python3 >/dev/null 2>&1 || {
    echo "[setup] python3 not found" >&2
    exit 1
}
check_entry() {
    if [ -d "$1" ] && [ ! -L "$1" ]; then
        echo "[setup] $1 is a directory" >&2
        exit 1
    fi
    if exists "$1" && ! is_our_link "$1" "$2" "$3" && [ "$force" -ne 1 ]; then
        echo "[setup] $1 already exists; use --force to overwrite" >&2
        exit 1
    fi
}

check_entry "$target" "$source" "$installed_source"
check_entry "$man_target" "$man_source" "$installed_manual"
if exists "$lib_dir" && ! is_installed_tree; then
    echo "[setup] $lib_dir is not a source installation; choose another --prefix" >&2
    exit 1
fi

mkdir -p "$bin_dir" "$man_dir" "$lib_parent"
stage=$(mktemp -d "$lib_parent/.git-relay.XXXXXX")
backup=
cleanup() {
    [ -z "$stage" ] || rm -rf -- "$stage"
    if [ -n "$backup" ]; then
        if [ -d "$backup/previous" ] && ! exists "$lib_dir"; then
            mv -T -- "$backup/previous" "$lib_dir"
        fi
        rmdir -- "$backup"
    fi
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

chmod 0755 "$stage"
install -d "$stage/src" "$stage/script" "$stage/man"
install -m 0644 "$root"/src/*.py "$stage/src/"
install -m 0755 "$source" "$stage/script/git-relay"
install -m 0644 "$man_source" "$stage/man/git-relay.1"
install -m 0755 "$root/setup-git-relay.sh" "$stage/setup-git-relay.sh"
if [ -f "$root/src/git-relay-build.json" ]; then
    install -m 0644 "$root/src/git-relay-build.json" "$stage/src/"
else
    PYTHONPATH="$root/src" python3 -c 'from pathlib import Path; import sys; from relay_common import capture_build_metadata; capture_build_metadata(Path(sys.argv[1]), Path(sys.argv[2]))' \
        "$root" "$stage/src"
    chmod 0644 "$stage/src/git-relay-build.json"
fi
touch "$stage/$marker"

if is_installed_tree; then
    backup=$(mktemp -d "$lib_parent/.git-relay-backup.XXXXXX")
    mv -T -- "$lib_dir" "$backup/previous"
fi
mv -T -- "$stage" "$lib_dir"
stage=
if [ -n "$backup" ]; then
    rm -rf -- "$backup/previous"
fi

ln -sfnT -- "$installed_source" "$target"
ln -sfnT -- "$installed_manual" "$man_target"
echo "[setup] installed: $target (program files in $lib_dir)"

config_dir=/etc/git-relay
config_file=$config_dir/git-relay.toml
template=$root/conf/git-relay.toml.example

if [ ! -f "$template" ]; then
    echo "[setup] missing $template; configuration template not installed" >&2
elif exists "$config_file"; then
    echo "[setup] config exists, left unchanged: $config_file"
elif mkdir -p "$config_dir" 2>/dev/null &&
     cp "$template" "$config_file" 2>/dev/null; then
    chmod 0644 "$config_file" 2>/dev/null || true
    echo "[setup] config template installed: $config_file"
elif command -v sudo >/dev/null 2>&1; then
    if sudo mkdir -p "$config_dir" &&
       sudo cp "$template" "$config_file" &&
       sudo chmod 0644 "$config_file"; then
        echo "[setup] config template installed with sudo: $config_file"
    else
        echo "[setup] could not install $config_file; edit it later with sudo" >&2
    fi
else
    echo "[setup] cannot write $config_dir; create the config manually:" >&2
    echo "  sudo mkdir -p $config_dir && sudo cp $template $config_file" >&2
fi

case ":$PATH:" in
    *":$bin_dir:"*) ;;
    *)
        echo "[setup] note: $bin_dir is not in PATH; add it to your shell profile, for example:"
        echo "  export PATH=\"$bin_dir:\$PATH\""
        ;;
esac

echo "[setup] verify with: git-relay --version"
echo "[setup] uninstall with: sh \"$lib_dir/setup-git-relay.sh\" --uninstall"
