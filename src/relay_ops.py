"""High-level operations: clone, submodules, fetch/pull/push and checks."""

from __future__ import annotations

import errno
import importlib.util
import os
import shlex
import shutil
import sys
import tempfile
from pathlib import Path

import relay_history
from toml_parse import toml_backend

from relay_common import (
    CloneOptions,
    Cancelled,
    GitOptions,
    RelayError,
    Remote,
    check_cancelled,
    dir_size,
    extract_archive,
    format_size,
    local_checkout,
    log,
    log_remote_stats,
    prepare_stage,
    publish_clone,
    resolve_local_repo,
    run_local,
    run_local_stream,
    warn,
)
from relay_ssh import Runner, make_runner, resolve_backend, validate_remote
from relay_resume import resumable_archive

SSH_DISCONNECT_EXIT = 255
TRANSFER_ATTEMPTS = 2
CONNECTION_ERRNOS = {
    errno.ECONNABORTED, errno.ECONNRESET, errno.EPIPE, errno.ETIMEDOUT,
    errno.ENETDOWN, errno.ENETRESET, errno.ENETUNREACH, errno.EHOSTUNREACH,
}

# Git writes the incoming pack verbatim to the trace FIFO. Count it without
# retaining a second copy of the repository. Keep the FIFO open until Git exits
# so the reader also finishes when a fetch downloads no objects.
UPSTREAM_METER = r'''relay_download() (
    if ! meter=$(mktemp -d /tmp/git-relay-meter.XXXXXX); then
        "$@"
        exit $?
    fi
    trap 'rm -rf "$meter"' EXIT
    if ! mkfifo "$meter/pack"; then
        "$@"
        exit $?
    fi
    exec 9<>"$meter/pack"
    exec 8<"$meter/pack"
    wc -c <&8 8<&- 9>&- > "$meter/bytes" &
    counter=$!
    exec 8<&-
    status=0
    started=$(date +%s%N 2>/dev/null || :)
    GIT_TRACE_PACKFILE="$meter/pack" "$@" 9>&- || status=$?
    ended=$(date +%s%N 2>/dev/null || :)
    case "$started:$ended" in
        *[!0-9:]*|:*|*:) elapsed=0 ;;
        *) elapsed=$((ended - started)) ;;
    esac
    exec 9>&-
    if wait "$counter"; then
        read -r bytes < "$meter/bytes"
        printf '\n@@git-relay@@ upstream_bytes=%s upstream_ns=%s\n' "$bytes" "$elapsed" >&2
    fi
    exit "$status"
)'''


def ssh_connection_lost(rc: int) -> bool:
    """Return True when the exit status signals a dropped SSH transport."""
    # OpenSSH exits 255; Paramiko reports a negative status when the channel
    # closes without an exit code.
    return rc == SSH_DISCONNECT_EXIT or rc < 0


def transfer_with_retry(runner: Runner, command: str, path: Path,
                        label: str) -> int:
    """Retry a stream from the beginning after an SSH transport failure.

    Each attempt truncates the destination file. Only connection failures
    re-enter the remote command. Ordinary remote exit codes must reach the
    caller because a clone failure and an empty fetch bundle have different
    meanings. Resumable clones use a separate archive protocol and offset.
    """
    for attempt in range(1, TRANSFER_ATTEMPTS + 1):
        if attempt > 1:
            relay_history.retrying()
        last = attempt == TRANSFER_ATTEMPTS
        try:
            rc = runner.download(command, path)
        except (OSError, EOFError) as exc:
            if isinstance(exc, OSError) and exc.errno not in CONNECTION_ERRNOS:
                raise
            reason = str(exc) or type(exc).__name__
            if last:
                raise RelayError(
                    f"SSH connection lost while {label}: {reason}") from exc
            warn(f"SSH connection lost while {label} ({reason}); "
                 f"retrying ({attempt + 1}/{TRANSFER_ATTEMPTS})")
            continue
        if not ssh_connection_lost(rc) or last:
            return rc
        warn(f"SSH connection lost while {label} (exit {rc}); "
             f"retrying ({attempt + 1}/{TRANSFER_ATTEMPTS})")
    raise AssertionError("unreachable")


def remote_clone_command(url: str, options: CloneOptions, cache_dir: str = "") -> str:
    """Build a shell script with archive bytes on stdout and diagnostics on stderr.

    The mirror lock covers refreshing refs and copying the repository into an
    independent staging tree. The staged origin is restored to the upstream
    URL before packaging. Shallow or recursive clones go directly upstream to
    preserve their depth and submodule URL semantics.
    """
    args = [options.remote_git, "clone"]
    if options.recurse_submodules and (options.lfs or options.sparse):
        raise RelayError("--lfs and --sparse cannot be combined with --recurse-submodules")
    if options.jobs > 0:
        args += ["-c", f"submodule.fetchJobs={options.jobs}"]
    args += ["--progress"]
    if not options.recurse_submodules:
        # With --recurse-submodules git skips submodule initialization when
        # --no-checkout is set, so the archive would lack submodule objects.
        args += ["--no-checkout"]
    if options.depth > 0:
        args += ["--depth", str(options.depth)]
    if options.branch:
        args += ["--branch", options.branch]
    if options.recurse_submodules:
        args += ["--recurse-submodules"]
        if options.depth > 0:
            args += ["--shallow-submodules"]
    cached = options.cache and not options.depth and not options.recurse_submodules
    if cached:
        args.append("--no-hardlinks")
    source = '"$source"' if cached else shlex.quote(url)
    clone = f'{shlex.join(args)} -- {source} "$tmp/repo"'
    lines = [
        "set -eu",
        UPSTREAM_METER,
        'tmp=$(mktemp -d /tmp/git-relay.XXXXXX)',
        "trap 'rm -rf \"$tmp\"' EXIT",
        "export GIT_TERMINAL_PROMPT=0",
        "export LC_ALL=C",
        'start=$(date +%s)',
    ]
    if cached:
        git = shlex.quote(options.remote_git)
        root = shlex.quote(cache_dir) if cache_dir else '"${GIT_RELAY_CACHE_DIR:-$HOME/.cache/git-relay}"'
        lines += [
            "umask 077",
            f"cache={root}/clone-mirrors",
            'mkdir -p "$cache"',
            f"url={shlex.quote(url)}",
            f"key=$(printf '%s\\n' \"$url\" {git} | {git} hash-object --stdin)",
            'source="$cache/$key.git"',
            'exec 7>"$cache/$key.lock"',
            'flock 7',
            'if [ -d "$source" ]; then',
            f'  relay_download {git} -C "$source" remote update --prune >&2',
            f'  info=$({git} ls-remote --symref -- "$url" HEAD)',
            '  head=$(printf \'%s\\n\' "$info" | awk \'$1 == "ref:" && $3 == "HEAD" {print $2}\')',
            '  if [ -n "$head" ]; then',
            f'    {git} -C "$source" symbolic-ref HEAD "$head"',
            '  elif [ -n "$info" ]; then',
            f'    relay_download {git} -C "$source" fetch --no-tags origin HEAD >&2',
            f'    {git} -C "$source" update-ref --no-deref HEAD FETCH_HEAD',
            '  fi',
            'else',
            '  seed=$(mktemp -d "$cache/.mirror.XXXXXX")',
            "  trap 'rm -rf \"$seed\" \"$tmp\"' EXIT",
            f'  relay_download {git} clone --mirror -- "$url" "$seed" >&2',
            '  mv "$seed" "$source"',
            "  trap 'rm -rf \"$tmp\"' EXIT",
            'fi',
            f'{clone} >&2',
            f'{git} -C "$tmp/repo" remote set-url origin "$url"',
            'touch "$source"',
            'exec 7>&-',
        ]
    else:
        lines.append(f"relay_download {clone} >&2")
    if options.lfs:
        git = shlex.quote(options.remote_git)
        lines += [
            'export GIT_LFS_SKIP_SMUDGE=1',
            f'{git} lfs version >&2',
            'lfs_start=$(date +%s%N)',
            f'{git} -C "$tmp/repo" -c core.hooksPath=/dev/null lfs fetch --include="" --exclude="" origin HEAD >&2',
            'lfs_end=$(date +%s%N)',
            'lfs_bytes=0',
            'if [ -d "$tmp/repo/.git/lfs/objects" ]; then',
            '  lfs_bytes=$(find "$tmp/repo/.git/lfs/objects" -type f -printf \'%s\\n\' | awk \'{ total += $1 } END { printf "%.0f", total }\')',
            'fi',
            "printf '\\n@@git-relay@@ upstream_bytes=%s upstream_ns=%s\\n' \"$lfs_bytes\" \"$((lfs_end - lfs_start))\" >&2",
        ]
    lines += [
        'end=$(date +%s)',
        'repo_bytes=$(du -sb "$tmp/repo" 2>/dev/null | cut -f1 || true)',
        '[ -n "$repo_bytes" ] || '
        'repo_bytes=$(( $(du -sk "$tmp/repo" | cut -f1) * 1024 ))',
        "printf '\\n@@git-relay@@ repo_bytes=%s elapsed_s=%s\\n' "
        '"$repo_bytes" "$((end - start))" >&2',
    ]
    if options.recurse_submodules:
        lines.append('cd "$tmp" && tar -czf - repo')
    else:
        lines.append('cd "$tmp/repo" && tar -czf - .git')
    return "\n".join(lines)


def remote_submodule_command(url: str, commit: str,
                             options: CloneOptions) -> str:
    """Build the remote script that streams a commit plus its submodules."""
    clone = " ".join(
        shlex.quote(a) if a != '"$tmp/repo"' else a
        for a in [options.remote_git, "clone", "--no-checkout", "--progress",
                  "--", url, '"$tmp/repo"'])
    commit_arg = shlex.quote(commit)
    git = shlex.quote(options.remote_git)
    # Both values are shell-quoted since they are interpolated into the remote
    # script; exit code 4 signals that the commit is missing on the remote.
    lines = [
        "set -eu",
        UPSTREAM_METER,
        'tmp=$(mktemp -d /tmp/git-relay.XXXXXX)',
        "trap 'rm -rf \"$tmp\"' EXIT",
        "export GIT_TERMINAL_PROMPT=0",
        "export LC_ALL=C",
        f"relay_download {clone} >&2",
        f'if ! {git} -C "$tmp/repo" cat-file -e '
        f'{shlex.quote(commit + "^{commit}")} 2>/dev/null; then',
        f'  echo "git-relay: local commit {commit} is not on the remote" >&2',
        "  exit 4",
        "fi",
        f'{git} -C "$tmp/repo" checkout -q --detach {commit_arg} >&2',
        f'relay_download {git} -C "$tmp/repo" -c submodule.fetchJobs={options.jobs} '
        'submodule update --init --recursive >&2',
        f'{git} -C "$tmp/repo" submodule foreach --quiet '
        '\'echo "$displaypath"\' > "$tmp/paths"',
        'if [ -d "$tmp/repo/.git/modules" ]; then '
        'printf \'.git/modules\\n\' > "$tmp/list"; '
        'else : > "$tmp/list"; fi',
        'if [ -s "$tmp/paths" ]; then cat "$tmp/paths" >> "$tmp/list"; fi',
        'cd "$tmp/repo" && tar -czf - -T "$tmp/list"',
    ]
    return "\n".join(lines)


def mirror_prelude(url: str, git: GitOptions, branch: str = "") -> list[str]:
    """Emit shell lines that prepare a shared bare mirror cache for the URL."""
    lines = [
        "set -eu",
        UPSTREAM_METER,
        "export GIT_TERMINAL_PROMPT=0",
        "export LC_ALL=C",
    ]
    if git.cache_dir:
        lines.append(f"cache={shlex.quote(git.cache_dir)}")
    else:
        lines.append('cache="${GIT_RELAY_CACHE_DIR:-$HOME/.cache/git-relay}"')
    clone_flags = f" --single-branch --branch {shlex.quote(branch)}" if branch else ""
    lines += [
        'umask 077',
        'mkdir -p "$cache"',
        f"url={shlex.quote(url)}",
        # Hash the URL into a filesystem-safe, collision-resistant mirror name.
        "key=$(printf '%s' \"$url\" | git hash-object --stdin)",
        'dir="$cache/$key.git"',
        'exec 7>"$cache/$key.lock"',
        'flock 7',
        'if [ ! -d "$dir" ]; then',
        '  seed=$(mktemp -d "$cache/.sync.XXXXXX")',
        "  trap 'rm -rf \"$seed\"' EXIT",
        f'  relay_download git clone --bare{clone_flags} -- "$url" "$seed" >&2',
        '  mv "$seed" "$dir"',
        '  trap - EXIT',
        "fi",
        'touch "$dir"',
    ]
    return lines


def remote_fetch_command(url: str, git: GitOptions, prereqs: list[str], branch: str = "") -> str:
    """Build the remote script that returns an incremental bundle."""
    lines = mirror_prelude(url, git, branch)
    if branch:
        ref = f"refs/heads/{branch}"
        lines.append('relay_download git -C "$dir" fetch --no-tags origin '
                     f'{shlex.quote(f"+{ref}:{ref}")} >&2')
        bundle_refs = shlex.quote(ref)
    else:
        lines.append('relay_download git -C "$dir" fetch --prune origin '
                     "'+refs/heads/*:refs/heads/*' '+refs/tags/*:refs/tags/*' >&2")
        bundle_refs = "--branches --tags"
    lines.append('args=""')
    if prereqs:
        # Negative prerequisites exclude objects the client already has, which
        # keeps the transferred bundle small.
        shas = " ".join(shlex.quote(s) for s in prereqs)
        eligible = f' && git -C "$dir" merge-base --is-ancestor "$s" {bundle_refs}' if branch else ""
        lines += [
            f"for s in {shas}; do",
            f'  if git -C "$dir" cat-file -e "$s^{{commit}}" 2>/dev/null{eligible}; then',
            '    args="$args ^$s"',
            "  fi",
            "done",
        ]
    lines += [
        'bundle=$(mktemp /tmp/git-relay-fetch.XXXXXX)',
        'err=$(mktemp /tmp/git-relay-fetch.XXXXXX)',
        "trap 'rm -f \"$bundle\" \"$err\"' EXIT",
        'if ! git -C "$dir" bundle create "$bundle" '
        f'{bundle_refs} $args 2>"$err"; then',
        # Exit code 3 is the agreed "nothing new" signal, mapped to up-to-date.
        "  if grep -qi 'empty bundle' \"$err\"; then exit 3; fi",
        '  cat "$err" >&2',
        "  exit 1",
        "fi",
        'cat "$bundle"',
    ]
    return "\n".join(lines)


def remote_push_command(url: str, git: GitOptions, branch: str) -> str:
    """Build the remote script that ingests an uploaded bundle and pushes."""
    lines = mirror_prelude(url, git)
    # Bundle refs land in a private namespace so the mirror's own heads are not
    # rewritten before the real push succeeds.
    refspec = shlex.quote(f"refs/git-relay/push/{branch}:refs/heads/{branch}")
    temp_ref = shlex.quote(f"refs/git-relay/push/{branch}")
    lines += [
        'bundle=$(mktemp /tmp/git-relay-push.XXXXXX)',
        "trap 'rm -f \"$bundle\"; "
        f"git -C \"$dir\" update-ref -d {temp_ref} >/dev/null 2>&1 || true' "
        "EXIT",
        'cat > "$bundle"',
        'git -C "$dir" fetch "$bundle" '
        "'+refs/heads/*:refs/git-relay/push/*' >&2",
        f'git -C "$dir" push -- "$url" {refspec} >&2',
    ]
    return "\n".join(lines)


def clone(url: str, dest: Path, remote: Remote, options: CloneOptions,
          verbose: bool, dry_run: bool, *, force: bool = False, safe_replace: bool = False,
          working_dir: Path | None = None, cache_dir: str = "") -> None:
    """Transfer, validate and check out a repository before publishing it locally.

    Dry runs stop before creating a runner or mutating the destination. The
    archive layout depends on whether submodules were included. Both layouts
    extract into a sibling staging directory, and a successful checkout is
    the last step before the final rename.
    """
    if shutil.which("git") is None:
        raise RelayError("local git not found; please install Git")
    if force and safe_replace:
        raise RelayError("choose either --force or --safe-replace")
    command = remote_clone_command(url, options, cache_dir)
    if dry_run:
        # Dry run only renders the remote script; nothing is contacted.
        print("Remote command:")
        print(command)
        print(f"Local destination: {dest.resolve()}")
        if force:
            print("An existing destination directory would be removed before cloning.")
        if safe_replace:
            print("An existing destination directory would be replaced after checkout succeeds.")
        if options.resume:
            print("The remote archive would be retained for resumable transfer.")
        return
    if options.lfs:
        run_local(["git", "lfs", "version"])
    relay_history.set_repository(url)
    validate_remote(remote)
    runner = make_runner(remote, verbose)
    try:
        stage = prepare_stage(dest, force=force, safe_replace=safe_replace, working_dir=working_dir)
        try:
            if options.cache and (options.depth or options.recurse_submodules):
                log("using a fresh upstream clone for shallow clones and submodules")
            log(f"cloning {url} via {remote.user}@{remote.host}:{remote.port}")
            with tempfile.TemporaryDirectory(prefix="git-relay-") as tmp:
                archive = Path(tmp) / "repo.tar.gz"
                if options.resume:
                    with resumable_archive(runner, command, dest, cache_dir,
                                           options.resume_max_bytes) as retained:
                        log("extracting repository")
                        extract_archive(retained, stage)
                    rc = 0
                else:
                    rc = transfer_with_retry(runner, command, archive, "cloning")
                if rc != 0:
                    if ssh_connection_lost(rc):
                        raise RelayError(
                            f"remote clone failed: SSH connection lost "
                            f"(exit {rc}) after {TRANSFER_ATTEMPTS} attempts; "
                            f"retry later or reduce the transfer with "
                            f"--depth 1")
                    raise RelayError(
                        f"remote clone failed (exit {rc}); check the URL, "
                        f"network, and remote git")
                log_remote_stats(runner.stats)
                if not options.resume:
                    log("extracting repository")
                    extract_archive(archive, stage)
            if options.recurse_submodules:
                repo = stage / "repo"
                if not repo.is_dir():
                    raise RelayError(
                        "unexpected archive layout: missing repo directory")
                local_checkout(repo, options)
                # Rename the finished tree into place so a failure never leaves
                # a half-populated destination behind.
                publish_clone(repo, dest, safe_replace=safe_replace, working_dir=working_dir)
                shutil.rmtree(stage, ignore_errors=True)
            else:
                local_checkout(stage, options)
                publish_clone(stage, dest, safe_replace=safe_replace, working_dir=working_dir)
            log(f"local repository size: {format_size(dir_size(dest))}")
        except BaseException:
            shutil.rmtree(stage, ignore_errors=True)
            raise
    finally:
        runner.close()
    log(f"repository ready: {dest.resolve()}")


def fetch_submodules(dest: Path, remote: Remote, options: CloneOptions,
                     verbose: bool, dry_run: bool) -> None:
    """Fetch submodule objects from the relay and initialize them locally."""
    if shutil.which("git") is None:
        raise RelayError("local git not found; please install Git")
    repo = resolve_local_repo(dest, options)
    if not (repo / ".gitmodules").exists():
        log(f"no submodules in {repo}")
        return
    status = run_local(["git", "-C", str(repo), "submodule", "status"],
                       check=False)
    if status.returncode != 0:
        detail = (status.stderr or status.stdout).strip()
        raise RelayError(f"failed to inspect submodules: {detail[-3000:]}")
    entries = [line for line in status.stdout.splitlines() if line.strip()]
    # "git submodule status" prefixes uninitialized entries with "-".
    uninitialized = [line for line in entries if line.startswith("-")]
    if not entries:
        log(f"no submodules in {repo}")
        return
    if not uninitialized:
        log(f"submodules already initialized in {repo}")
        return
    if len(uninitialized) != len(entries):
        # Mixed state cannot be repaired by a full re-extract, so refuse early.
        raise RelayError(
            "only some submodules are initialized; run "
            "'git submodule update --init --recursive --no-fetch' locally "
            "or remove .git/modules before retrying")
    url = run_local(["git", "-C", str(repo), "config", "--get",
                     "remote.origin.url"], check=False).stdout.strip()
    if not url:
        raise RelayError(
            "cannot read remote.origin.url; the repository was not cloned "
            "from a remote")
    commit = run_local(
        ["git", "-C", str(repo), "rev-parse", "HEAD"]).stdout.strip()
    command = remote_submodule_command(url, commit, options)
    relay_history.set_repository(url)
    if dry_run:
        print("Remote command:")
        print(command)
        print(f"Local repository: {repo}")
        return
    validate_remote(remote)
    runner = make_runner(remote, verbose)
    try:
        with tempfile.TemporaryDirectory(prefix="git-relay-") as tmp:
            archive = Path(tmp) / "submodules.tar.gz"
            log(f"fetching submodules for {repo} via "
                f"{remote.user}@{remote.host}:{remote.port}")
            rc = transfer_with_retry(runner, command, archive,
                                     "fetching submodules")
            if rc == 4:
                raise RelayError(
                    "the local HEAD commit is not present on the remote; "
                    "push your commits first")
            if rc != 0:
                if ssh_connection_lost(rc):
                    raise RelayError(
                        f"remote submodule fetch failed: SSH connection lost "
                        f"(exit {rc}) after {TRANSFER_ATTEMPTS} attempts; "
                        f"retry later")
                raise RelayError(
                    f"remote submodule fetch failed (exit {rc}); check the "
                    f"repository URL and remote network")
            log("extracting submodules")
            extract_archive(archive, repo)
        log("initializing submodules locally")
        # --no-fetch: objects arrived in the archive, so no network is needed.
        result = run_local(
            ["git", "-C", str(repo), "-c",
             f"submodule.fetchJobs={options.jobs}",
             "submodule", "update", "--init", "--recursive", "--no-fetch"],
            check=False)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise RelayError(
                f"local submodule initialization failed "
                f"(exit {result.returncode}): {detail[-3000:]}")
    finally:
        runner.close()
    log(f"submodules ready: {repo}")


def sync_mode(git: GitOptions, override: str = "") -> str:
    """Return the effective sync mode after validating it is a known one."""
    mode = (override or git.mode).strip().lower()
    if mode not in {"relay", "direct"}:
        raise RelayError(f"sync mode must be relay/direct: {mode}")
    return mode


def remote_name(git: GitOptions, override: str = "") -> str:
    """Return the effective remote name, defaulting to origin."""
    name = (override or git.remote).strip() or "origin"
    return name


def remote_url(repo: Path, name: str) -> str:
    """Return the configured URL of a remote, failing when it is missing."""
    result = run_local(["git", "-C", str(repo), "remote", "get-url", name],
                       check=False)
    url = result.stdout.strip()
    if result.returncode != 0 or not url:
        raise RelayError(f"git remote '{name}' not found in {repo}")
    return url


def current_branch(repo: Path) -> str:
    """Return the checked-out branch name, failing on a detached HEAD."""
    result = run_local(["git", "-C", str(repo), "symbolic-ref", "--quiet",
                        "--short", "HEAD"], check=False)
    branch = result.stdout.strip()
    if result.returncode != 0 or not branch:
        raise RelayError("HEAD is detached; pass --branch to pick a branch")
    return branch


def validate_branch(branch: str) -> None:
    """Reject empty or git-invalid branch names before they reach a command."""
    if not branch:
        raise RelayError("branch name must not be empty")
    # check-ref-format also blocks names that could smuggle refspec syntax into
    # the remote push command.
    run_local(["git", "check-ref-format", "--branch", branch])


def tracking_prereqs(repo: Path, name: str, branch: str = "") -> list[str]:
    """Collect local SHAs that the remote can use as bundle prerequisites."""
    # SHAs already known locally keep the relayed bundle small. Refs that no
    # longer exist on the remote mirror are filtered out by the remote script.
    if branch:
        tip = run_local(["git", "-C", str(repo), "show-ref", "--verify", "--hash",
                         f"refs/remotes/{name}/{branch}"], check=False)
        return [tip.stdout.strip()] if tip.returncode == 0 else []
    result = run_local(["git", "-C", str(repo), "for-each-ref",
                        "--format=%(objectname)",
                        f"refs/remotes/{name}", "refs/tags"], check=False)
    if result.returncode != 0:
        return []
    shas = []
    for line in result.stdout.splitlines():
        sha = line.strip()
        if sha and sha not in shas:
            shas.append(sha)
    return shas


def relay_fetch(repo: Path, remote: Remote, git: GitOptions, name: str,
                verbose: bool, dry_run: bool, branch: str = "") -> bool:
    """Fetch through the relay and report whether any refs were updated."""
    url = remote_url(repo, name)
    relay_history.set_repository(url)
    refs = [f"+refs/heads/*:refs/remotes/{name}/*", "+refs/tags/*:refs/tags/*"]
    if branch:
        validate_branch(branch)
        refs = [f"+refs/heads/{branch}:refs/remotes/{name}/{branch}"]
    # For a selected branch only exclude its prior tracking tip. Other local
    # refs could already contain the objects without representing this branch.
    prereqs = tracking_prereqs(repo, name, branch) if branch else tracking_prereqs(repo, name)
    command = remote_fetch_command(url, git, prereqs, branch)
    if dry_run:
        print("Remote command:")
        print(command)
        print(f"Local repository: {repo}")
        return False
    validate_remote(remote)
    runner = make_runner(remote, verbose)
    try:
        log(f"fetching {name} via {remote.user}@{remote.host}:{remote.port}")
        with tempfile.TemporaryDirectory(prefix="git-relay-") as tmp:
            bundle = Path(tmp) / "fetch.bundle"
            rc = transfer_with_retry(runner, command, bundle, "fetching")
            # Exit code 3 means the remote bundle had no new objects.
            if rc == 3:
                log(f"already up to date: {repo}")
                return False
            if rc != 0:
                if ssh_connection_lost(rc):
                    raise RelayError(
                        f"remote fetch failed: SSH connection lost "
                        f"(exit {rc}) after {TRANSFER_ATTEMPTS} attempts; "
                        f"retry later")
                raise RelayError(
                    f"remote fetch failed (exit {rc}); check the remote URL, "
                    f"network, and remote git")
            if bundle.stat().st_size == 0:
                log(f"already up to date: {repo}")
                return False
            log("applying fetched objects")
            # "+" forces the update so rewritten upstream history is mirrored
            # instead of failing with a non-fast-forward error.
            run_local(["git", "-C", str(repo), "fetch", "--no-tags", str(bundle), *refs])
    finally:
        runner.close()
    return True


def fetch_remote(dest: Path, remote: Remote, options: CloneOptions,
                 git: GitOptions, *, branch: str = "", name: str = "",
                 mode: str = "", verbose: bool = False,
                 dry_run: bool = False) -> None:
    """Fetch from a remote, either directly from this host or via the relay."""
    if shutil.which("git") is None:
        raise RelayError("local git not found; please install Git")
    repo = resolve_local_repo(dest, options)
    name = remote_name(git, name)
    mode = sync_mode(git, mode)
    # "direct" runs git against the remote from here; "relay" tunnels a bundle
    # over SSH and keeps the credential on the relay host.
    if mode == "direct":
        cmd = ["git", "-C", str(repo), "fetch", name]
        if branch:
            validate_branch(branch)
            cmd = ["git", "-C", str(repo), "fetch", "--no-tags", name,
                   f"+refs/heads/{branch}:refs/remotes/{name}/{branch}"]
        if dry_run:
            print("Local command:")
            print(" ".join(shlex.quote(c) for c in cmd))
            return
        rc = run_local_stream(cmd)
        if rc != 0:
            raise RelayError(f"git fetch failed (exit {rc})")
        log(f"fetched {name} in {repo}")
        return
    relay_fetch(repo, remote, git, name, verbose, dry_run, branch)
    log(f"fetched {name} in {repo}")


def fetch_all(paths: list[Path], remote: Remote, options: CloneOptions,
              git: GitOptions, *, verbose: bool, dry_run: bool) -> None:
    """Fetch each work tree once and continue when one repository fails."""
    if not paths:
        raise RelayError("no batch repositories configured in git.repositories")
    seen: set[Path] = set()
    failures = 0
    for path in paths:
        check_cancelled()
        try:
            repo = resolve_local_repo(path, options)
            if repo in seen:
                continue
            seen.add(repo)
            log(f"fetching repository: {repo}")
            fetch_remote(repo, remote, options, git, verbose=verbose, dry_run=dry_run)
        except Cancelled:
            raise
        except (RelayError, OSError) as exc:
            failures += 1
            warn(f"{path}: {exc}")
    if failures:
        raise RelayError(f"batch fetch failed for {failures} repository path(s)")


def upstream_ref(repo: Path, name: str, branch: str) -> str:
    """Resolve the ref that tracks the given branch on the selected remote."""
    result = run_local(["git", "-C", str(repo), "rev-parse", "--abbrev-ref",
                        "--symbolic-full-name", "@{upstream}"], check=False)
    ref = result.stdout.strip()
    # The configured upstream may point at another remote, so trust it only
    # for the requested remote; fall back to the tracking ref otherwise.
    if result.returncode == 0 and ref.startswith(f"{name}/"):
        return ref
    candidate = f"refs/remotes/{name}/{branch}"
    if run_local(["git", "-C", str(repo), "rev-parse", "--verify", "--quiet",
                  candidate], check=False).returncode == 0:
        return candidate
    raise RelayError(f"no upstream found for branch {branch} on {name}; "
                     f"fetch it first or check git.remote")


def pull_remote(dest: Path, remote: Remote, options: CloneOptions,
                git: GitOptions, *, branch: str = "", name: str = "",
                mode: str = "", verbose: bool = False,
                dry_run: bool = False) -> None:
    """Fast-forward the local branch from the remote, directly or via relay."""
    if shutil.which("git") is None:
        raise RelayError("local git not found; please install Git")
    repo = resolve_local_repo(dest, options)
    name = remote_name(git, name)
    mode = sync_mode(git, mode)
    # --ff-only keeps pull from creating merge commits on behalf of the user.
    if mode == "direct":
        cmd = ["git", "-C", str(repo), "pull", "--ff-only"]
        if branch:
            cmd += [name, branch]
        if dry_run:
            print("Local command:")
            print(" ".join(shlex.quote(c) for c in cmd))
            return
        rc = run_local_stream(cmd)
        if rc != 0:
            raise RelayError(f"git pull failed (exit {rc})")
        log(f"pulled {repo}")
        return
    relay_fetch(repo, remote, git, name, verbose, dry_run)
    if dry_run:
        return
    branch = branch or current_branch(repo)
    target = upstream_ref(repo, name, branch)
    # The relay only downloads objects, so the merge itself stays local.
    log(f"merging {target} into {branch}")
    result = run_local(["git", "-C", str(repo), "merge", "--ff-only", target],
                       check=False)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RelayError(
            "fast-forward merge failed; the branch has diverged, merge or "
            f"rebase manually:\n{detail[-3000:]}")
    log(f"pulled {branch} from {name} in {repo}")


def push_remote(dest: Path, remote: Remote, options: CloneOptions,
                git: GitOptions, *, branch: str = "", name: str = "",
                mode: str = "", verbose: bool = False,
                dry_run: bool = False) -> None:
    """Push a branch directly or as a bundle relayed through the SSH host."""
    if shutil.which("git") is None:
        raise RelayError("local git not found; please install Git")
    repo = resolve_local_repo(dest, options)
    name = remote_name(git, name)
    mode = sync_mode(git, mode)
    branch = branch or current_branch(repo)
    validate_branch(branch)
    if mode == "direct":
        cmd = ["git", "-C", str(repo), "push", name, branch]
        if dry_run:
            print("Local command:")
            print(" ".join(shlex.quote(c) for c in cmd))
            return
        rc = run_local_stream(cmd)
        if rc != 0:
            raise RelayError(f"git push failed (exit {rc})")
        log(f"pushed {branch} to {name} in {repo}")
        return
    url = remote_url(repo, name)
    relay_history.set_repository(url)
    base = f"refs/remotes/{name}/{branch}"
    # Excluding the last known remote-tracking tip keeps the bundle small;
    # git then refuses to create an empty bundle when nothing changed.
    has_base = run_local(["git", "-C", str(repo), "rev-parse", "--verify",
                          "--quiet", base],
                         check=False).returncode == 0
    with tempfile.TemporaryDirectory(prefix="git-relay-") as tmp:
        bundle = Path(tmp) / "push.bundle"
        create = ["git", "-C", str(repo), "bundle", "create", str(bundle),
                  branch]
        if has_base:
            create.append(f"^{base}")
        result = run_local(create, check=False)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            if "empty bundle" in detail.lower():
                log(f"nothing to push: {branch} is up to date")
                return
            raise RelayError(f"failed to create push bundle:\n"
                             f"{detail[-3000:]}")
        command = remote_push_command(url, git, branch)
        if dry_run:
            print("Remote command:")
            print(command)
            print(f"Local repository: {repo}")
            print(f"Bundle size: {format_size(bundle.stat().st_size)}")
            return
        validate_remote(remote)
        runner = make_runner(remote, verbose)
        try:
            log(f"pushing {branch} via {remote.user}@{remote.host}:"
                f"{remote.port}")
            rc = runner.upload(command, bundle)
            if rc != 0:
                raise RelayError(
                    f"remote push failed (exit {rc}); check push credentials "
                    f"and whether the branch is fast-forward")
        finally:
            runner.close()
    sha = run_local(["git", "-C", str(repo), "rev-parse", branch]).stdout.strip()
    if sha:
        # The relayed push bypassed the local transport, so record the new tip
        # as the remote-tracking ref to keep later bundles incremental.
        run_local(["git", "-C", str(repo), "update-ref", base, sha],
                  check=False)
    log(f"pushed {branch} to {name} in {repo}")


def list_branches(remote: Remote, url: str, verbose: bool, remote_git: str = "git") -> list[str]:
    """Query the upstream branch names using the relay's own credentials."""
    validate_remote(remote)
    runner = make_runner(remote, verbose)
    try:
        rc, out, err = runner.run_capture(
            f"GIT_TERMINAL_PROMPT=0 {shlex.quote(remote_git)} ls-remote --heads -- {shlex.quote(url)}")
        if rc:
            raise RelayError(f"could not list branches (exit {rc}): {relay_history.redact(err.strip())[-2000:]}")
        prefix = "refs/heads/"
        return sorted(line.split("\t", 1)[1][len(prefix):] for line in out.splitlines()
                      if "\t" + prefix in line)
    finally:
        runner.close()


def manage_cache(remote: Remote, verbose: bool, cache_dir: str, action: str,
                 older_than: int = 30, dry_run: bool = False) -> str:
    """Inspect or prune aged relay-owned cache entries under the writer locks."""
    if older_than < 1:
        raise RelayError("cache age must be at least one day")
    root = shlex.quote(cache_dir) if cache_dir else '"${GIT_RELAY_CACHE_DIR:-$HOME/.cache/git-relay}"'
    command = f'''set -eu
root={root}
action={shlex.quote(action)}
age={older_than * 1440}
archive_age={max(older_than, 2) * 1440}
dry_run={int(dry_run)}
inspect() {{
    item=$1 kind=$2 minutes=$3
    if [ "$action" = list ]; then
        size=$(du -sb -- "$item" | cut -f1)
        changed=$(date -r "$item" '+%Y-%m-%d %H:%M')
        printf '%s\t%s B\t%s\t%s\n' "$kind" "$size" "$changed" "$(basename -- "$item")"
    elif [ -n "$(find "$item" -maxdepth 0 -mmin +"$minutes" -print)" ]; then
        size=$(du -sb -- "$item" | cut -f1)
        if [ "$dry_run" = 1 ]; then
            printf 'Would remove\t%s\t%s\t%s\n' "$kind" "$size" "$(basename -- "$item")"
        else
            if [ "$kind" = archive ]; then
                rm -f -- "$item" "$item.sha256"
            else
                rm -rf -- "$item"
            fi
            printf 'Removed\t%s\t%s\t%s\n' "$kind" "$size" "$(basename -- "$item")"
        fi
    fi
}}
for base in "$root" "$root/clone-mirrors"; do
    for item in "$base"/*.git; do
        [ -d "$item" ] && [ ! -L "$item" ] || continue
        key=$(basename -- "$item" .git)
        printf '%s\n' "$key" | grep -Eq '^([a-f0-9]{{40}}|[a-f0-9]{{64}})$' || continue
        (
            flock -n 7 || exit 0
            [ -d "$item" ] && [ ! -L "$item" ] || exit 0
            inspect "$item" mirror "$age"
        ) 7>"$base/$key.lock"
    done
done
if [ -d "$root/transfers" ]; then
    (
        flock -n 7 || exit 0
        for item in "$root/transfers"/job-*.tar.gz; do
            [ -f "$item" ] && [ ! -L "$item" ] || continue
        basename -- "$item" | grep -Eq '^job-[a-f0-9]{{32}}[.]tar[.]gz$' || continue
            inspect "$item" archive "$archive_age"
        done
    ) 7>"$root/transfers/.lock"
fi
'''
    validate_remote(remote)
    runner = make_runner(remote, verbose)
    try:
        rc, out, err = runner.run_capture(command)
        if rc:
            raise RelayError(f"remote cache operation failed (exit {rc}): {err.strip()[-2000:]}")
        return out.rstrip() or "No matching relay cache entries."
    finally:
        runner.close()


def check(remote: Remote, verbose: bool, *, options: CloneOptions | None = None,
          cache_dir: str = "", repo_url: str = "") -> int:
    """Run local and remote dependency checks; return a process exit code."""
    validate_remote(remote)
    ok = True
    log(f"python: {sys.version.split()[0]} (TOML: {toml_backend()})")
    local_git = shutil.which("git")
    if local_git is None:
        warn("git not found on this machine")
        ok = False
    else:
        result = run_local(["git", "--version"], check=False)
        log(f"local: {result.stdout.strip() or result.stderr.strip()}")
    if importlib.util.find_spec("tkinter") is None:
        log("tkinter: not installed (GUI unavailable; CLI works)")
    else:
        log("tkinter: available")
    backend = resolve_backend(remote)
    has_paramiko = importlib.util.find_spec("paramiko") is not None
    if has_paramiko:
        log("paramiko: available")
    elif backend == "paramiko":
        warn("paramiko is not installed; install python3-paramiko "
             "or use ssh_backend=openssh")
        ok = False
    else:
        log("paramiko: not installed (optional)")
    log(f"SSH backend: {backend} "
        f"({remote.user}@{remote.host}:{remote.port})")
    if backend == "openssh" and shutil.which("ssh") is None:
        warn("ssh not found on this machine; install an OpenSSH client")
        return 1
    if backend == "paramiko" and not has_paramiko:
        return 1
    options = options or CloneOptions()
    if options.lfs and (not local_git or run_local(["git", "lfs", "version"], check=False).returncode):
        warn("local Git LFS is unavailable")
        ok = False
    runner = make_runner(remote, verbose)
    try:
        # One probe checks every remote tool the transfer scripts rely on; with
        # "set -e" the first missing command fails the whole check.
        git = shlex.quote(options.remote_git)
        tools = ["mktemp", "gzip", "du", "cut", "date", "cat", "head", "df", "flock", "awk"]
        if options.resume:
            tools.extend(("sha256sum", "tail", "stat", "find", "touch"))
        lines = ["set -e", f"{git} --version", "tar --version | head -n 1"]
        for tool in tools:
            lines.append(f'command -v {tool} >/dev/null || {{ echo "missing remote tool: {tool}" >&2; exit 1; }}')
        root = shlex.quote(cache_dir) if cache_dir else '"${GIT_RELAY_CACHE_DIR:-$HOME/.cache/git-relay}"'
        lines += [f"cache={root}", 'while [ ! -d "$cache" ]; do cache=$(dirname -- "$cache"); done',
                  'df -h -- /tmp "$cache"']
        if options.lfs:
            lines.append(f"{git} lfs version")
        if repo_url:
            lines.extend((f"GIT_TERMINAL_PROMPT=0 {git} ls-remote -- {shlex.quote(repo_url)} >/dev/null",
                          'echo "upstream repository is readable"'))
        rc, out, err = runner.run_capture("\n".join(lines))
    finally:
        runner.close()
    if rc != 0:
        warn("remote check failed:")
        sys.stderr.write(relay_history.redact(err or out)[-2000:])
        return 1
    for line in out.splitlines():
        log(f"remote: {line}")
    if ok:
        log("check passed")
        return 0
    return 1
