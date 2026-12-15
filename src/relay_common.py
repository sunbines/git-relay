"""Shared constants, configuration, local git helpers and progress output."""

from __future__ import annotations

import json
import math
import os
import platform
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from dataclasses import dataclass
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from toml_parse import parse_toml

VERSION = "1.6"
REPO_URL = "https://github.com/sunbines/git-relay"
MIB = 1 << 20
DEFAULT_DOWNLOAD_DIR = "/root"
DEFAULT_REMOTE_USER = "root"
BRANCH_PROMPT_SECONDS = 10
BRANCH_PROMPT = "branch to clone (Enter = default branch)"
PASSWORD_ENV = "GIT_RELAY_PASSWORD"

DEFAULT_CONFIG = Path("/etc/git-relay/git-relay.toml")
BUILD_METADATA_FILE = "git-relay-build.json"


def checkout_revision(root: Path) -> dict[str, str]:
    """Read the current commit from the project's own checkout, if available."""
    if not (root / ".git").exists():
        return {}

    def git_output(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(root), *args], stderr=subprocess.DEVNULL,
            encoding="utf-8", errors="replace", timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    try:
        commit, committed_at, subject = git_output(
            "-c", "i18n.logOutputEncoding=UTF-8",
            "log", "-1", "--format=%H%x00%cI%x00%s",
        ).rstrip("\r\n").split("\0", 2)
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}
    revision = {"commit": commit, "committed_at": committed_at, "subject": subject}
    try:
        if git_output("status", "--porcelain", "--untracked-files=no").strip():
            revision["modified"] = "yes"
    except (OSError, subprocess.SubprocessError):
        pass
    return revision


def capture_build_metadata(root: Path, folder: Path) -> Path:
    """Write version provenance to the PyInstaller work directory."""
    metadata = checkout_revision(root)
    metadata["built_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / BUILD_METADATA_FILE
    path.write_text(json.dumps(metadata), encoding="utf-8")
    return path


def version_report() -> str:
    """Report the release, Git revision and runtime for CLI and GUI users."""
    path = Path(__file__).with_name(BUILD_METADATA_FILE)
    if path.is_file() or getattr(sys, "frozen", False):
        try:
            metadata = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            metadata = {}
    else:
        metadata = checkout_revision(Path(__file__).resolve().parents[1])

    lines = [f"git-relay v{VERSION}", f"Repository: {REPO_URL}"]
    if metadata.get("commit"):
        modified = " (tracked files modified)" if metadata.get("modified") else ""
        lines.append(f"Commit: {metadata['commit']}{modified}")
        lines.append(f"Commit date: {metadata['committed_at']}")
    else:
        lines.append("Commit: unavailable")
    if metadata.get("built_at"):
        lines.append(f"Built: {metadata['built_at']}")
    lines.append(f"Python: {platform.python_version()}")
    lines.append(f"Platform: {platform.system()} {platform.release()} ({platform.machine()})")
    return "\n".join(lines)


class RelayError(RuntimeError):
    """Fatal, user-facing error reported without a traceback."""
    pass


class Cancelled(RelayError):
    """The user requested that the current operation stop."""


CANCEL_EVENT: ContextVar[threading.Event | None] = ContextVar("cancel_event", default=None)


def check_cancelled() -> None:
    event = CANCEL_EVENT.get()
    if event is not None and event.is_set():
        raise Cancelled("operation cancelled")


@contextmanager
def cancel_resource(close):
    """Unblock an active process or SSH connection when the GUI cancels it."""
    done = threading.Event()
    event = CANCEL_EVENT.get()
    if event is not None and event.is_set():
        try:
            close()
        except OSError:
            pass
        check_cancelled()
    if event is not None:
        def watch():
            while not done.wait(0.1):
                if event.is_set():
                    try:
                        close()
                    except OSError:
                        pass
                    return
        threading.Thread(target=watch, daemon=True).start()
    try:
        yield
    finally:
        done.set()
        check_cancelled()


_active_reporter: "ProgressReporter | None" = None


def finish_progress_line() -> None:
    """Close any in-place status line before other output is written."""
    # Status lines are written with a bare "\r" and no newline, so any other
    # output must close the line first or it would be appended to it.
    reporter = _active_reporter
    if reporter is not None:
        reporter.end()


def log(msg: str) -> None:
    """Print an informational message tagged with the tool name."""
    finish_progress_line()
    print(f"[git-relay] {msg}", flush=True)


def configure_stdio() -> None:
    """Force UTF-8 stdio so non-ASCII output survives legacy consoles."""
    # Legacy Windows consoles and redirected streams may default to a
    # non-UTF-8 encoding, which can break non-ASCII output.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def warn(msg: str) -> None:
    """Print a warning to stderr without aborting the command."""
    finish_progress_line()
    print(f"[git-relay] warning: {msg}", file=sys.stderr, flush=True)


def _wait_for_branch_input(question, wait_for_key) -> bool:
    """Show the countdown and stop on the first available key."""
    deadline = time.monotonic() + BRANCH_PROMPT_SECONDS
    width = 0
    while True:
        remaining = max(0, deadline - time.monotonic())
        seconds = math.ceil(remaining)
        line = f"{question} [{seconds}s]: "
        width = max(width, len(line))
        print(f"\r{line.ljust(width)}", end="", file=sys.stderr, flush=True)
        if not seconds:
            print(file=sys.stderr, flush=True)
            return False
        if wait_for_key(remaining - seconds + 1):
            prompt = f"{question}: "
            print(f"\r{prompt.ljust(width)}\r{prompt}", end="", file=sys.stderr, flush=True)
            return True


def _read_terminal_branch(question: str) -> str:
    """Read a line in cbreak mode with backspace and Ctrl+U editing."""
    answer: list[str] = []
    escape = ""
    while True:
        key = sys.stdin.read(1)
        if key in ("", "\n", "\r", "\x04"):
            print(file=sys.stderr, flush=True)
            return "".join(answer)
        if key == "\x1b":
            escape = key
            continue
        if escape == "\x1b":
            escape = key if key in ("[", "O") else ""
            if escape:
                continue
        elif escape:
            if "@" <= key <= "~":
                escape = ""
            continue
        if key in ("\x08", "\x7f"):
            if answer:
                answer.pop()
        elif key == "\x15":
            answer.clear()
        elif key.isprintable():
            answer.append(key)
            print(key, end="", file=sys.stderr, flush=True)
            continue
        print(f"\r{question}: {''.join(answer)}\x1b[K", end="", file=sys.stderr, flush=True)


def prompt_branch(default: str = "") -> str:
    """Return the chosen branch or the caller's default after idle timeout.

    The deadline applies to the first key, not to Enter. Piped commands never
    prompt. Windows leaves the first key in the console buffer for ``input``.
    POSIX uses cbreak mode to notice a single key before the terminal has a
    complete line. Always restore the terminal state, including on Ctrl+C.
    """
    try:
        interactive = sys.stdin is not None and sys.stdin.isatty()
    except (AttributeError, ValueError):
        interactive = False
    if not interactive:
        return default
    finish_progress_line()
    question = f"{BRANCH_PROMPT} [{default}]" if default else BRANCH_PROMPT
    try:
        if os.name == "nt":
            import msvcrt

            def wait_for_key(timeout: float) -> bool:
                deadline = time.monotonic() + timeout
                while not msvcrt.kbhit():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return False
                    time.sleep(min(0.05, remaining))
                return True

            if not _wait_for_branch_input(question, wait_for_key):
                return default
            answer = input()
        else:
            import select
            import termios
            import tty

            fd = sys.stdin.fileno()
            original = termios.tcgetattr(fd)
            try:
                tty.setcbreak(fd, termios.TCSANOW)
                if not _wait_for_branch_input(
                        question, lambda timeout: bool(select.select([fd], [], [], timeout)[0])):
                    return default
                answer = _read_terminal_branch(question)
            finally:
                termios.tcsetattr(fd, termios.TCSANOW, original)
    except EOFError:
        return default
    return answer.strip() or default


@dataclass
class RemoteStats:
    """Remote repository size and clone time, when the host reported them."""

    repo_bytes: int = 0
    clone_seconds: float = 0.0
    upstream_bytes: int = 0
    returned_bytes: int = 0
    upstream_ns: int | None = 0
    returned_ns: int | None = 0
    archive_bytes: int = 0
    archive_sha256: str = ""
    uploaded_bytes: int = 0
    uploaded_ns: int | None = None


class TokenBucket:
    """Token bucket used to throttle status updates to a steady rate."""
    def __init__(self, rate: float, capacity: float) -> None:
        """Start with a full bucket and the refill clock at now."""
        self.rate = rate
        self.capacity = capacity
        self._tokens = capacity
        self._updated = time.monotonic()

    def take(self) -> bool:
        """Consume one token if available, refilling lazily by elapsed time."""
        now = time.monotonic()
        # Refill from the elapsed interval instead of a background timer, so
        # an idle caller accumulates at most `capacity` tokens.
        self._tokens = min(
            self.capacity, self._tokens + (now - self._updated) * self.rate)
        self._updated = now
        if self._tokens < 1.0:
            return False
        self._tokens -= 1.0
        return True


class ProgressReporter:
    """Throttled, single-line progress output on stderr."""
    def __init__(self, rate: float = 4.0, capacity: float = 2.0) -> None:
        """Set up throttling, cache TTY state and register as active."""
        self._bucket = TokenBucket(rate, capacity)
        self._tty = sys.stderr.isatty()
        self._active = False
        self._lock = threading.Lock()
        self._last_width = 0
        columns = shutil.get_terminal_size(fallback=(80, 24)).columns or 80
        self._width = max(20, columns - 1)
        global _active_reporter
        _active_reporter = self

    def update(self, message: str, force: bool = False) -> None:
        """Emit a status message, rate limited unless force is set."""
        # The lock is held across the write: in-place status lines share one
        # terminal line, so interleaved writes would garble it.
        with self._lock:
            if not force and not self._bucket.take():
                return
            if self._tty:
                self._write_status(f"[git-relay] {message}")
            else:
                print(f"[git-relay] {message}", file=sys.stderr, flush=True)

    def write_line(self, text: str) -> None:
        """Write a complete line, closing any active status line first."""
        with self._lock:
            self._finish_locked()
            sys.stderr.write(f"{text}\n")
            sys.stderr.flush()

    def end(self) -> None:
        """Finish the current status line so later output starts fresh."""
        with self._lock:
            self._finish_locked()

    def _write_status(self, line: str) -> None:
        """Redraw the status line in place, truncating and padding it."""
        if len(line) > self._width:
            line = line[:self._width]
        # Pad over the previous text; otherwise remnants of a longer message
        # would stay visible after the carriage return.
        padding = " " * max(0, self._last_width - len(line))
        sys.stderr.write(f"\r{line}{padding}")
        sys.stderr.flush()
        self._last_width = len(line)
        self._active = True

    def _finish_locked(self) -> None:
        """Terminate an active status line; caller must hold the lock."""
        if self._active:
            sys.stderr.write("\n")
            sys.stderr.flush()
            self._active = False
            self._last_width = 0


def dir_size(path: Path) -> int:
    """Sum regular file sizes under path, skipping unreadable entries."""
    total = 0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            total += entry.stat(
                                follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def format_size(size: int | float) -> str:
    """Format a byte count or rate magnitude using binary units."""
    for unit, scale in (("TiB", 1 << 40), ("GiB", 1 << 30),
                        ("MiB", 1 << 20), ("KiB", 1 << 10)):
        if size >= scale:
            return f"{size / scale:.1f} {unit}"
    return f"{size:g} B"


def log_remote_stats(stats: RemoteStats) -> None:
    """Log remote repository size and effective transfer speed."""
    if stats.repo_bytes <= 0:
        return
    size = format_size(stats.repo_bytes)
    if stats.clone_seconds > 0:
        speed = stats.repo_bytes / stats.clone_seconds / MIB
        log(f"remote repository size: {size} "
            f"(cloned in {stats.clone_seconds:.0f}s, "
            f"{speed:.2f} MiB/s)")
    else:
        log(f"remote repository size: {size}")


@dataclass
class Remote:
    """SSH connection settings for the relay host."""

    host: str = ""
    user: str = DEFAULT_REMOTE_USER
    port: int = 22
    password: str = ""
    key: str = ""
    backend: str = "auto"
    traffic_budget_bytes: int = 0


@dataclass
class CloneOptions:
    """Clone behaviour shared by remote and local operations."""

    depth: int = 0
    branch: str = ""
    recurse_submodules: bool = False
    jobs: int = 4
    remote_git: str = "git"
    download_dir: str = ""
    cache: bool = False
    resume: bool = False
    resume_max_bytes: int = 5 * 1024 ** 3
    lfs: bool = False
    sparse: tuple[str, ...] = ()


@dataclass
class GitOptions:
    """How local Git commands reach the remote repository."""

    mode: str = "relay"      # relay: via the remote host; direct: local git
    remote: str = "origin"   # local git remote name
    cache_dir: str = ""      # mirror cache on the remote host
    repo_dir: str = ""       # default local work tree for fetch/pull/push
    repositories: tuple[str, ...] = ()


def configured_sync_repo(git: GitOptions, config_path: Path) -> Path | None:
    """Resolve the configured repository relative to the config file."""
    if not git.repo_dir:
        return None
    return config_relative_path(git.repo_dir, config_path)


def config_relative_path(value: str, config_path: Path) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else config_path.absolute().parent / path


def profiles_directory(config_path: Path) -> Path:
    parent = config_path.absolute().parent
    return parent if parent.name == "profiles" else parent / "profiles"


def profile_path(config_path: Path, name: str, *, must_exist: bool = True) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name):
        raise RelayError("profile names use letters, numbers, hyphens and underscores")
    path = profiles_directory(config_path) / (name + ".toml")
    if must_exist and not path.is_file():
        raise RelayError(f"relay profile does not exist: {path}")
    return path


def _as_int(value: object, what: str) -> int:
    """Coerce a config value to int, naming the option on failure."""
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise RelayError(f"config option {what} must be an integer: {value!r}")


def load_config(path: Path) -> tuple[Remote, CloneOptions, GitOptions]:
    """Read one selected TOML profile and apply the supported environment overrides.

    A missing file yields defaults so that environment-only operation remains
    possible. This function validates settings independent of the command but
    leaves connection checks and work-tree validation to operations. Local
    repository paths remain as entered so the caller can resolve relative paths
    against this configuration file rather than the process working directory.
    """
    data: dict = {}
    # A missing file is not an error: defaults and environment variables still
    # produce a usable configuration.
    if path.exists():
        try:
            data = parse_toml(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise RelayError(
                f"failed to parse config file {path}: {exc}") from exc

    r = data.get("remote", {})
    c = data.get("clone", {})
    g = data.get("git", {})
    # Environment variables are read first so a single run can override the
    # file (or supply values when no file exists at all).
    remote = Remote(
        host=os.environ.get("GIT_RELAY_HOST", str(r.get("host", ""))),
        user=os.environ.get("GIT_RELAY_USER", str(r.get("user", DEFAULT_REMOTE_USER))),
        port=_as_int(os.environ.get("GIT_RELAY_PORT", r.get("port", 22)),
                     "remote.port"),
        password=os.environ.get(PASSWORD_ENV, str(r.get("password", ""))),
        key=os.environ.get("GIT_RELAY_KEY", str(r.get("key", ""))),
        backend=os.environ.get("GIT_RELAY_SSH_BACKEND",
                               str(r.get("ssh_backend", "auto"))),
        traffic_budget_bytes=_as_int(r.get("traffic_budget_bytes", 0), "remote.traffic_budget_bytes"),
    )
    # clone.branch is no longer a configuration option. As a global default it
    # silently added --branch to every clone, which fails outright on any
    # repository whose default branch differs ("Remote branch X not found").
    # The branch is now chosen per run (--branch, or an interactive prompt), so
    # a leftover key is reported and ignored instead of quietly taking effect.
    legacy_branch = str(c.get("branch", "")).strip()
    if legacy_branch:
        warn(f"config option clone.branch is deprecated and ignored "
             f"(was {legacy_branch!r}); pass --branch or answer the prompt "
             f"during clone instead")
    options = CloneOptions(
        depth=_as_int(os.environ.get("GIT_RELAY_DEPTH", c.get("depth", 0)),
                      "clone.depth"),
        branch=os.environ.get("GIT_RELAY_BRANCH", "").strip(),
        recurse_submodules=bool(c.get("recurse_submodules", False)),
        jobs=_as_int(os.environ.get("GIT_RELAY_JOBS", c.get("jobs", 4)),
                     "clone.jobs"),
        remote_git=os.environ.get("GIT_RELAY_REMOTE_GIT",
                                  str(c.get("remote_git", "git"))),
        download_dir=os.environ.get(
            "GIT_RELAY_DOWNLOAD_DIR",
            str(c.get("download_dir", "") or DEFAULT_DOWNLOAD_DIR)).strip(),
        cache=c.get("cache") is True,
        resume=c.get("resume") is True,
        resume_max_bytes=_as_int(c.get("resume_max_bytes", CloneOptions.resume_max_bytes),
                                 "clone.resume_max_bytes"),
        lfs=c.get("lfs") is True,
    )
    if remote.backend not in {"auto", "openssh", "paramiko"}:
        raise RelayError(
            f"ssh_backend must be auto/openssh/paramiko: {remote.backend}")
    if options.depth < 0:
        raise RelayError("depth cannot be negative")
    if options.jobs < 1:
        raise RelayError("jobs must be greater than 0")
    if remote.traffic_budget_bytes < 0 or options.resume_max_bytes < 1:
        raise RelayError("traffic budget must be non-negative and resume cache limit must be positive")
    repositories = g.get("repositories", [])
    if not isinstance(repositories, list) or any(
            not isinstance(item, str) or not item.strip() for item in repositories):
        raise RelayError("git.repositories must be an array of non-empty paths")
    git = GitOptions(
        mode=os.environ.get("GIT_RELAY_GIT_MODE",
                            str(g.get("mode", "relay"))).strip().lower(),
        remote=os.environ.get("GIT_RELAY_GIT_REMOTE",
                              str(g.get("remote", "origin"))).strip(),
        cache_dir=os.environ.get("GIT_RELAY_GIT_CACHE_DIR",
                                 str(g.get("cache_dir", ""))).strip(),
        repo_dir=os.environ.get("GIT_RELAY_GIT_REPO_DIR",
                                str(g.get("repo_dir", ""))).strip(),
        repositories=tuple(repositories),
    )
    if git.mode not in {"relay", "direct"}:
        raise RelayError(f"git.mode must be relay/direct: {git.mode}")
    if not git.remote:
        raise RelayError("git.remote must not be empty")
    return remote, options, git


def _toml_string(value: str) -> str:
    """Quote a value as a TOML basic string, escaping what TOML rejects."""
    # Backslashes go first; otherwise the escapes added below get doubled.
    escaped = (value.replace("\\", "\\\\")
                    .replace('"', '\\"')
                    .replace("\n", "\\n")
                    .replace("\r", "\\r")
                    .replace("\t", "\\t"))
    return f'"{escaped}"'


def render_config(remote: Remote, options: CloneOptions,
                  git: GitOptions) -> str:
    """Render the effective settings as a TOML document."""
    host = remote.host or "your-server.example.com"
    user = remote.user or DEFAULT_REMOTE_USER
    recurse = "true" if options.recurse_submodules else "false"
    lines = [
        "# git-relay configuration",
        "# The password is never written here; set GIT_RELAY_PASSWORD instead.",
        "",
        "[remote]",
        f"host = {_toml_string(host)}",
        f"user = {_toml_string(user)}",
        f"port = {remote.port}",
        f"traffic_budget_bytes = {remote.traffic_budget_bytes}",
    ]
    if remote.key:
        lines.append(f"key = {_toml_string(remote.key)}")
    else:
        lines.append('# key = "~/.ssh/id_ed25519"')
    lines += [
        f"ssh_backend = {_toml_string(remote.backend)}",
        "",
        "[clone]",
        f"depth = {options.depth}",
        f"recurse_submodules = {recurse}",
        f"jobs = {options.jobs}",
        f"remote_git = {_toml_string(options.remote_git)}",
        f"download_dir = {_toml_string(options.download_dir)}",
        f"cache = {str(options.cache).lower()}",
        f"resume = {str(options.resume).lower()}",
        f"resume_max_bytes = {options.resume_max_bytes}",
        f"lfs = {str(options.lfs).lower()}",
        "",
        "[git]",
        f"mode = {_toml_string(git.mode)}",
        f"remote = {_toml_string(git.remote)}",
        f"cache_dir = {_toml_string(git.cache_dir)}",
        f"repo_dir = {_toml_string(git.repo_dir)}",
        "repositories = [" + ", ".join(_toml_string(repo) for repo in git.repositories) + "]",
        "",
    ]
    return "\n".join(lines)


def no_window_kwargs() -> dict:
    """Return subprocess kwargs that keep child consoles hidden on Windows.

    The GUI build has no console of its own, so every git/ssh child would
    otherwise get a fresh console window (a Windows Terminal tab on Windows 11)
    flashing on screen for each command.
    """
    if os.name == "nt":
        return {"creationflags": getattr(
            subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def run_local(cmd: list[str], cwd: Path | None = None,
              check: bool = True, *, skip_lfs: bool = False) -> subprocess.CompletedProcess:
    """Run a local command with captured output and no interactive prompts."""
    env = os.environ.copy()
    # Without this, git would block waiting for credentials on a TTY-less run.
    env["GIT_TERMINAL_PROMPT"] = "0"
    if skip_lfs:
        env["GIT_LFS_SKIP_SMUDGE"] = "1"
    check_cancelled()
    with subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          stdin=subprocess.DEVNULL, env=env,
                          **no_window_kwargs()) as child, cancel_resource(child.terminate):
        out, err = child.communicate()
        proc = subprocess.CompletedProcess(cmd, child.returncode, out, err)
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise RelayError(f"local command failed (exit {proc.returncode}): "
                         f"{' '.join(cmd)}\n{detail[-3000:]}")
    return proc


def run_local_stream(cmd: list[str], cwd: Path | None = None) -> int:
    """Run a local command with inherited stdio so its output streams live."""
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    check_cancelled()
    with subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, env=env,
                          **no_window_kwargs()) as proc, cancel_resource(proc.terminate):
        return proc.wait()


def resolve_local_repo(dest: Path, options: CloneOptions) -> Path:
    """Resolve dest to a work-tree root, falling back to download_dir."""
    dest = dest.expanduser()
    if not dest.is_absolute() and not dest.exists() and options.download_dir:
        dest = Path(options.download_dir).expanduser() / dest
    if not dest.exists():
        raise RelayError(f"local repository path does not exist: {dest}")
    top = run_local(["git", "-C", str(dest), "rev-parse", "--show-toplevel"],
                    check=False)
    if top.returncode != 0:
        detail = (top.stderr or top.stdout).strip()
        hint = f": {detail[-1000:]}" if detail else ""
        raise RelayError(f"not a Git work tree: {dest}{hint}")
    return Path(top.stdout.strip())


def validate_member(member: tarfile.TarInfo) -> None:
    """Check an archive path before it reaches the local filesystem.

    Validate both POSIX and Windows path spellings. A symbolic link target is
    interpreted relative to the directory containing the link, while a tar hard
    link target is interpreted relative to the archive root.
    """
    # Windows-built archives may use backslashes; normalize before splitting.
    name = member.name.replace("\\", "/")
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts:
        raise RelayError(f"archive contains an unsafe path: {member.name}")
    if path.parts and ":" in path.parts[0]:
        raise RelayError(f"archive contains an unsafe path: {member.name}")
    if member.isdev() or member.isfifo():
        raise RelayError(f"archive contains a special file: {member.name}")
    if member.issym() or member.islnk():
        target = PurePosixPath(member.linkname.replace("\\", "/"))
        # Symlink targets are relative to the link's own directory, so resolve
        # them there to catch escapes like ../../etc.
        base = PurePosixPath(name).parent if member.issym() else PurePosixPath()
        resolved = PurePosixPath(posixpath.normpath(str(base / target)))
        if (target.is_absolute()
                or (target.parts and ":" in target.parts[0])
                or resolved.is_absolute()
                or (resolved.parts and resolved.parts[0] == "..")):
            raise RelayError(f"archive contains an unsafe link: {member.name}")


def extract_archive(archive: Path, dest: Path) -> None:
    """Extract a gzipped tarball after validating every member."""
    try:
        with tarfile.open(archive, "r:gz") as tf:
            # Validate the whole archive up front so a hostile member aborts
            # the run before anything is written to disk.
            for member in tf:
                check_cancelled()
                validate_member(member)
            def checked_members():
                for member in tf.getmembers():
                    check_cancelled()
                    yield member
            tf.extractall(dest, members=checked_members())
    except RelayError:
        raise
    except (OSError, tarfile.TarError) as exc:
        hint = ""
        if os.name == "nt":
            hint = ("; on Windows, if this fails on symlinks, enable "
                    "Developer Mode or use an administrator terminal")
        raise RelayError(f"failed to extract repository: {exc}{hint}") from exc


def local_checkout(repo: Path, options: CloneOptions) -> None:
    """Check out the work tree and optionally initialize local submodules."""
    git = ["git", "-C", str(repo)]
    if options.lfs:
        run_local(git + ["lfs", "install", "--local", "--skip-repo"])
    if options.sparse:
        run_local(git + ["sparse-checkout", "set", "--cone", "--", *options.sparse],
                  skip_lfs=options.lfs)
    run_local(git + ["checkout"], skip_lfs=options.lfs)
    if options.lfs:
        checkout_lfs(repo, git, sparse=bool(options.sparse))
    if not (repo / ".gitmodules").exists():
        return
    status = run_local(["git", "-C", str(repo), "submodule", "status"],
                       check=False)
    if status.returncode != 0:
        return
    # A leading "-" in `submodule status` marks a submodule that is not yet
    # initialized; we only pay the update cost when that is the case.
    missing = any(line.startswith("-") for line in status.stdout.splitlines())
    if missing:
        if not options.recurse_submodules:
            log("repository contains submodules; add --recurse-submodules "
                "next time to fetch them")
            return
        log("initializing local submodules (using transferred objects)")
        result = run_local(
            ["git", "-C", str(repo), "submodule", "update",
             "--init", "--recursive"], check=False)
        if result.returncode != 0:
            warn("submodule initialization failed: " +
                 (result.stderr or result.stdout).strip()[-1000:])


def checkout_lfs(repo: Path, git: list[str], *, sparse: bool) -> None:
    """Populate LFS content offline without materializing files outside a sparse checkout."""
    checkout = git + ["lfs", "checkout"]
    if not sparse:
        run_local(checkout)
        return
    inventory = json.loads(run_local(git + ["lfs", "ls-files", "--json"]).stdout)
    patterns = []
    length = 0
    for item in inventory["files"]:
        name = item["name"]
        if not (repo / name).is_file():
            continue
        # These arguments follow gitignore syntax. Anchor each path and quote
        # metacharacters so checkout cannot match an excluded LFS file.
        pattern = "/" + re.sub(r"([\\*?\[\]#! ])", r"\\\1", name)
        if length + len(pattern) > 6000 and patterns:
            run_local(checkout + patterns)
            patterns = []
            length = 0
        patterns.append(pattern)
        length += len(pattern) + 1
    if patterns:
        run_local(checkout + patterns)


def _replaceable_destination(dest: Path, working_dir: Path | None) -> Path | None:
    """Validate a destination before an explicitly requested replacement."""
    try:
        info = dest.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise RelayError(f"cannot inspect clone destination {dest}: {exc}") from exc

    if (not stat.S_ISDIR(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise RelayError(f"clone replacement requires a directory, not a file or link: {dest}")

    target = dest.resolve(strict=True)
    protected = (Path.cwd(), Path.home(), working_dir or Path.cwd())
    if target == target.parent or any(path.resolve().is_relative_to(target) for path in protected):
        raise RelayError(f"cannot remove the current directory, home directory or their parents: {dest}")
    return target


def _remove_clone_destination(dest: Path, working_dir: Path | None) -> None:
    """Remove an explicitly selected directory before a force clone."""
    target = _replaceable_destination(dest, working_dir)
    if target is None:
        return

    def retry_readonly(operation, path, error) -> None:
        if (os.name != "nt" or operation not in (os.unlink, os.rmdir)
                or not isinstance(error[1], PermissionError)):
            raise error[1]
        file_info = os.lstat(path)
        if file_info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise error[1]
        os.chmod(path, file_info.st_mode | stat.S_IWRITE)
        operation(path)

    try:
        log(f"removing existing clone destination: {target}")
        shutil.rmtree(target, onerror=retry_readonly)
    except OSError as exc:
        raise RelayError(f"cannot remove clone destination {dest}: {exc}") from exc


def prepare_stage(dest: Path, *, force: bool = False, safe_replace: bool = False,
                  working_dir: Path | None = None) -> Path:
    """Reserve a staging directory next to the final destination.

    Staging beside the destination keeps the final rename on the same file
    system. Existing nonempty directories require an explicit force request.
    A caller that receives a stage owns its cleanup if transfer or checkout
    fails before the final rename.
    """
    if force:
        _remove_clone_destination(dest, working_dir)
    elif safe_replace:
        _replaceable_destination(dest, working_dir)
    elif dest.exists():
        if dest.is_dir() and (dest / ".git").exists():
            raise RelayError(
                f"destination already contains a Git repository: {dest}; "
                f"update it with 'git-relay fetch {dest}' or fast-forward it "
                f"with 'git-relay pull {dest}', or choose another destination")
        if not dest.is_dir() or any(dest.iterdir()):
            raise RelayError(f"destination exists and is not empty: {dest}")
        dest.rmdir()
    dest.parent.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f".{dest.name}.relay-",
                                 dir=dest.parent))


def publish_clone(stage: Path, dest: Path, *, safe_replace: bool = False,
                  working_dir: Path | None = None) -> None:
    """Publish a finished work tree, restoring the original if renaming fails."""
    check_cancelled()
    if not safe_replace or _replaceable_destination(dest, working_dir) is None:
        os.replace(stage, dest)
        return
    container = Path(tempfile.mkdtemp(prefix=f".{dest.name}.backup-", dir=dest.parent))
    backup = container / dest.name
    try:
        os.replace(dest, backup)
        try:
            os.replace(stage, dest)
        except BaseException:
            try:
                if dest.exists() or dest.is_symlink():
                    raise FileExistsError(dest)
                os.replace(backup, dest)
            except OSError as exc:
                raise RelayError(f"could not restore original destination; backup remains at {backup}") from exc
            raise
        try:
            _remove_clone_destination(backup, working_dir)
        except RelayError as exc:
            warn(f"new clone is ready; old copy remains at {backup}: {exc}")
    finally:
        if not backup.exists():
            container.rmdir()


def default_dest(url: str) -> Path:
    """Derive a directory name from the last component of the URL."""
    name = url.rstrip("/").split("/")[-1]
    if ":" in name and "/" not in name:
        name = name.rsplit(":", 1)[-1]
    if name.endswith(".git"):
        name = name[:-4]
    return Path(name or "repo")


def resolve_dest(url: str, explicit: str | Path | None,
                 options: CloneOptions, default_base: Path | None = None) -> Path:
    """Choose the destination from an explicit path, download_dir or base."""
    if explicit:
        return Path(explicit).expanduser()
    name = default_dest(url)
    # download_dir wins over the caller's base so a configured download
    # location applies to every clone unless a path is given explicitly.
    base = (Path(options.download_dir).expanduser()
            if options.download_dir else default_base)
    return base / name if base else name
