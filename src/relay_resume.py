"""Private, expiring clone archives and client-side offset retry."""

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import shlex
import time
from uuid import UUID, uuid4

from relay_common import RelayError, check_cancelled, log, warn
from relay_history import retrying, state_directory

ARCHIVE_TTL_HOURS = 48


@contextmanager
def _claim(path: Path):
    """Prevent simultaneous writers to a single client-side partial file."""
    with path.open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RelayError("a resumable clone for this destination is already running") from exc
        yield


def _archive_command(command: str, cache_dir: str, job: str, offset: int, limit: int) -> str:
    root = shlex.quote(cache_dir) if cache_dir else '"${GIT_RELAY_CACHE_DIR:-$HOME/.cache/git-relay}"'
    return f'''set -eu
umask 077
cache={root}/transfers
mkdir -p "$cache"
archive="$cache/job-{job}.tar.gz"
meta="$archive.sha256"
exec 7>"$cache/.lock"
flock 7
find "$cache" -maxdepth 1 -type f \\( -name 'job-*.tar.gz' -o -name 'job-*.tar.gz.sha256' -o -name '.staging.*' \\) -mmin +{ARCHIVE_TTL_HOURS * 60} -delete
if [ ! -f "$archive" ] || [ ! -f "$meta" ]; then
    if [ {offset} -gt 0 ]; then exit 65; fi
    stage=$(mktemp "$cache/.staging.XXXXXX")
    trap 'rm -f "$stage" "$stage.sha256"' EXIT
    sh -c {shlex.quote(command)} > "$stage"
    used=$(du -sb "$cache" | cut -f1)
    if [ "$used" -gt {limit} ]; then
        echo 'git-relay: resumable archive cache is at its size limit' >&2
        exit 66
    fi
    hash=$(sha256sum "$stage")
    printf '%s\n' "${{hash%% *}}" > "$stage.sha256"
    mv -f "$stage" "$archive"
    mv -f "$stage.sha256" "$meta"
fi
size=$(stat -c %s "$archive")
if [ {offset} -gt "$size" ]; then exit 65; fi
read -r digest < "$meta"
touch "$archive" "$meta"
exec 6<"$archive"
exec 7>&-
printf '\\n@@git-relay@@ archive_bytes=%s archive_sha256=%s\\n' "$size" "$digest" >&2
tail -c +{offset + 1} <&6'''


def _remove_remote_archive(runner, cache_dir: str, job: str) -> None:
    root = shlex.quote(cache_dir) if cache_dir else '"${GIT_RELAY_CACHE_DIR:-$HOME/.cache/git-relay}"'
    command = f'''set -eu
cache={root}/transfers
exec 7>"$cache/.lock"
flock 7
rm -f "$cache/job-{job}.tar.gz" "$cache/job-{job}.tar.gz.sha256"'''
    try:
        status, _, _ = runner.run_capture(command)
        if status != 0:
            warn("remote clone archive could not be removed and will expire automatically")
    except (OSError, EOFError, RelayError):
        warn("remote clone archive could not be removed and will expire automatically")


def _prune_partials(folder: Path) -> None:
    cutoff = time.time() - ARCHIVE_TTL_HOURS * 3600
    for token in folder.glob("*.id"):
        partial = token.with_suffix(".part")
        try:
            newest = max(token.stat().st_mtime, partial.stat().st_mtime if partial.exists() else 0)
            if newest < cutoff:
                with _claim(token.with_suffix(".lock")):
                    if (token.stat().st_mtime < cutoff
                            and (not partial.exists() or partial.stat().st_mtime < cutoff)):
                        partial.unlink(missing_ok=True)
                        token.unlink(missing_ok=True)
        except (OSError, RelayError):
            continue


@contextmanager
def resumable_archive(runner, command: str, dest: Path, cache_dir: str, limit: int):
    """Yield a verified local archive built from one immutable remote snapshot.

    The task key binds the partial file to the relay identity, command and
    destination. Only an existing artifact can satisfy a nonzero offset. The
    caller may extract the archive inside this context. Successful extraction
    releases both copies, while interrupted transfers retain the partial data.
    A checksum mismatch discards the local bytes before retrying.
    """
    identity = (runner.remote.host, runner.remote.port, runner.remote.user,
                str(dest.resolve()), cache_dir, command)
    key = hashlib.sha256(repr(identity).encode()).hexdigest()
    folder = state_directory() / "transfers"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    _prune_partials(folder)
    partial = folder / (key + ".part")
    token = folder / (key + ".id")
    with _claim(folder / (key + ".lock")):
        try:
            job = UUID(hex=token.read_text(encoding="ascii")).hex
        except (OSError, ValueError):
            job = uuid4().hex
            token.write_text(job, encoding="ascii")
            partial.unlink(missing_ok=True)
        for attempt in range(2):
            check_cancelled()
            if attempt:
                retrying()
            offset = partial.stat().st_size if partial.exists() else 0
            if offset:
                log(f"resuming clone archive from byte {offset:,}")
            try:
                code = runner.download(_archive_command(command, cache_dir, job, offset, limit),
                                       partial, append=bool(offset))
            except (ConnectionError, TimeoutError, EOFError):
                code = 255
            if code == 0:
                stats = runner.stats
                if stats.archive_bytes != partial.stat().st_size or not stats.archive_sha256:
                    warn("incomplete archive; retained the local partial file")
                    continue
                digest = hashlib.sha256()
                with partial.open("rb") as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        check_cancelled()
                        digest.update(chunk)
                if digest.hexdigest() == stats.archive_sha256:
                    yield partial
                    partial.unlink(missing_ok=True)
                    token.unlink(missing_ok=True)
                    _remove_remote_archive(runner, cache_dir, job)
                    return
                warn("archive checksum mismatch; restarting the transfer")
                partial.unlink(missing_ok=True)
            elif code == 65:
                warn("remote archive expired; starting a fresh clone")
                partial.unlink(missing_ok=True)
                job = uuid4().hex
                token.write_text(job, encoding="ascii")
            elif code == 255 or code < 0:
                warn("relay connection dropped; preserving received bytes")
            else:
                raise RelayError(f"could not prepare the resumable clone archive (exit {code})")
        raise RelayError("clone transfer incomplete; run the same command to resume")
