"""Command history for the git-relay CLI.

Each run appends one line to a small file and `git-relay history` reads back
the most recent records. Recording failures (read-only home directory, full
disk, ...) are swallowed so that the real command is never affected.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import tempfile
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable

from relay_common import Cancelled, format_size

MAX_ENTRIES = 1000      # trimmed once exceeded, to bound file growth
KEEP_ENTRIES = 500
DEFAULT_SHOW = 20
ENV_PATH = "GIT_RELAY_HISTORY"


@dataclass
class TransferMetrics:
    upstream_bytes: int = 0
    returned_bytes: int = 0
    upstream_ns: int | None = 0
    returned_ns: int | None = 0
    uploaded_bytes: int = 0
    uploaded_ns: int | None = 0
    status: str = field(default="", compare=False)
    elapsed_ns: int = field(default=0, compare=False)
    host: str = field(default="", compare=False)
    retries: int = field(default=0, compare=False)


@dataclass
class HistoryRun:
    args: tuple[str, ...]
    metrics: TransferMetrics = field(default_factory=TransferMetrics)
    started_ns: int = field(default_factory=time.monotonic_ns)
    repository: str = ""

    def save(self) -> None:
        self.metrics.elapsed_ns = time.monotonic_ns() - self.started_ns
        record(self.args, metrics=self.metrics)


_active_run: ContextVar[HistoryRun | None] = ContextVar("relay_history_run", default=None)


@contextmanager
def resume(run: HistoryRun | None):
    """Own a history record for the lifetime of this command context.

    A branch prompt or background worker takes ownership with ``take_run``.
    That clears the current context so it does not save a premature record.
    The receiving context saves once if no further handoff occurs.
    """
    token = _active_run.set(run)
    try:
        yield
    except (Cancelled, KeyboardInterrupt):
        set_result("cancelled")
        raise
    except Exception:
        set_result("failed")
        raise
    finally:
        still_owned = _active_run.get() is run
        _active_run.reset(token)
        if run is not None and still_owned:
            if not run.metrics.status:
                run.metrics.status = "success"
            run.save()


def track(args: Iterable[str]):
    """Track one command and aggregate its transfers until completion."""
    return resume(HistoryRun(tuple(args)))


def take_run() -> HistoryRun | None:
    """Hand off the current record to a timed prompt or worker thread."""
    run = _active_run.get()
    _active_run.set(None)
    return run


def set_result(status: str) -> None:
    run = _active_run.get()
    if run is not None:
        run.metrics.status = status


def retrying() -> None:
    run = _active_run.get()
    if run is not None:
        run.metrics.retries += 1


def set_repository(repository: str) -> None:
    run = _active_run.get()
    if run is not None:
        run.repository = redact(repository)


def active_repository() -> str:
    run = _active_run.get()
    return run.repository if run else ""


def add_transfer(upstream: int, returned: int, upstream_ns: int | None,
                 returned_ns: int | None, *, uploaded: int = 0,
                 uploaded_ns: int | None = None, host: str = "") -> None:
    run = _active_run.get()
    if run is None:
        return
    metrics = run.metrics
    metrics.upstream_bytes += upstream
    metrics.returned_bytes += returned
    metrics.uploaded_bytes += uploaded
    if host:
        metrics.host = host
    if upstream and metrics.upstream_ns is not None:
        metrics.upstream_ns = metrics.upstream_ns + upstream_ns if upstream_ns else None
    if returned and metrics.returned_ns is not None:
        metrics.returned_ns = metrics.returned_ns + returned_ns if returned_ns else None
    if uploaded and metrics.uploaded_ns is not None:
        metrics.uploaded_ns = metrics.uploaded_ns + uploaded_ns if uploaded_ns else None


def state_directory() -> Path:
    """Return the per-user directory for git-relay state."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Local"
        return root / "git-relay"
    state = os.environ.get("XDG_STATE_HOME")
    root = Path(state).expanduser() if state else Path.home() / ".local" / "state"
    return root / "git-relay"


def history_path() -> Path:
    """Return the history file path, overridable via GIT_RELAY_HISTORY."""
    override = os.environ.get(ENV_PATH)
    return Path(override).expanduser() if override else state_directory() / "history"


def redact(value: str) -> str:
    """Remove web URL credentials and query strings before writing local state."""
    value = re.sub(r"(?i)(https?://)[^/\s@]+@", r"\1[redacted]@", value)
    return re.sub(r"(?i)(https?://[^\s?#]+)\?[^\s#]+", r"\1?[redacted]", value)


def format_args(args: Iterable[str]) -> str:
    """Quote display arguments and redact embedded web credentials."""
    return " ".join(shlex.quote(redact(str(arg))) for arg in args)


def record(args: Iterable[str], path: Path | None = None, *,
           metrics: TransferMetrics | None = None) -> None:
    """Append one command to the history file, ignoring any IO error."""
    command = format_args(args)
    if not command.strip():
        return
    target = path or history_path()
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"{stamp}\t{command}\n"
    if metrics:
        line = json.dumps({"timestamp": stamp, "command": command,
                           "metrics": vars(metrics)}) + "\n"
    try:
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Recorded URLs may embed access tokens, so create the file 0600.
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(line)
        _trim(target)
    except OSError:
        # History is best effort; a failed write must not fail the command.
        pass


def _trim(target: Path) -> None:
    """Keep the history file bounded by retaining only the newest entries."""
    try:
        lines = target.read_text(
            encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    if len(lines) <= MAX_ENTRIES:
        return
    kept = lines[-KEEP_ENTRIES:]
    temp = None
    try:
        # Replace atomically so a concurrent reader never sees a partial trim.
        with tempfile.NamedTemporaryFile(dir=target.parent, mode="w", encoding="utf-8", delete=False) as handle:
            temp = Path(handle.name)
            handle.write("\n".join(kept) + "\n")
        temp.replace(target)
    except OSError:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


def entries(path: Path | None = None) -> list[tuple[str, str, TransferMetrics | None]]:
    """Read legacy lines and measured commands, oldest first."""
    target = path or history_path()
    try:
        raw = target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for line in raw.splitlines():
        if line.startswith("{"):
            try:
                item = json.loads(line)
                stamp, command = item["timestamp"], item["command"]
                metrics = TransferMetrics(**item["metrics"])
            except (ValueError, KeyError, TypeError):
                continue
            if not isinstance(stamp, str) or not isinstance(command, str):
                continue
            if any(type(value) is not int or value < 0 for value in (
                metrics.upstream_bytes, metrics.returned_bytes, metrics.uploaded_bytes,
                metrics.elapsed_ns, metrics.retries,
            )):
                continue
            if any(value is not None and (type(value) is not int or value < 0)
                   for value in (metrics.upstream_ns, metrics.returned_ns, metrics.uploaded_ns)):
                continue
            out.append((stamp, command, metrics))
            continue
        stamp, sep, command = line.partition("\t")
        if not sep or not command.strip():
            continue
        out.append((stamp, command, None))
    return out


def recent(limit: int = DEFAULT_SHOW, path: Path | None = None,
           newest_first: bool = False) -> list[tuple[str, str, TransferMetrics | None]]:
    """Return the newest limit entries; limit <= 0 means all of them.

    Entries are oldest-first by default, which is the order they were typed
    in; ``newest_first`` reverses them so the most recent command comes first.
    """
    items = entries(path)
    if limit and limit > 0:
        items = items[-limit:]
    return items[::-1] if newest_first else items


def _one_line(value: str) -> str:
    return value.replace("\r", r"\r").replace("\n", r"\n").replace("\t", r"\t")


def _transfer_cell(count: int, duration: int | None) -> str:
    """Scale the payload size and average speed independently."""
    if not count and not duration:
        return "-"
    speed = f"{format_size(count * 1_000_000_000 / duration)}/s" if duration else "n/a"
    return f"{format_size(count)} @ {speed}"


def format_report(items: list[tuple[str, str, TransferMetrics | None]], *, detail: bool = False) -> str:
    """Render commands alone or a table with a single shared header."""
    commands = [f"git-relay {_one_line(redact(command))}" for _, command, _ in items]
    if not detail or not items:
        return "\n".join(commands)

    rows = []
    for (stamp, _, metrics), command in zip(items, commands):
        stats = metrics or TransferMetrics()
        rows.append((
            _one_line(stamp),
            _transfer_cell(stats.upstream_bytes, stats.upstream_ns),
            _transfer_cell(stats.returned_bytes, stats.returned_ns),
            _transfer_cell(stats.uploaded_bytes, stats.uploaded_ns),
            _one_line(f"{stats.status} ({stats.elapsed_ns / 1e9:.2f}s)") if stats.status else "-",
            _one_line(str(stats.host)) if stats.host else "-",
            str(stats.retries) if stats.retries else "-",
            command,
        ))
    headings = ("Time", "Downloaded", "Returned", "Uploaded", "Result", "Relay", "Retries", "Command")
    # Older entries may lack these extra fields. Omit an optional column when
    # none of the displayed entries has a value for it.
    columns = [index for index, label in enumerate(headings[:-1])
               if label in ("Time", "Downloaded", "Returned") or any(row[index] != "-" for row in rows)]
    table = [headings, *rows]
    widths = {index: max(len(row[index]) for row in table) for index in columns}
    return "\n".join("  ".join(row[index].ljust(widths[index]) for index in columns) + "  " + row[-1]
                     for row in table)


def clear(path: Path | None = None) -> int:
    """Delete the history file and return how many entries it held."""
    target = path or history_path()
    count = len(entries(target))
    try:
        target.unlink()
    except FileNotFoundError:
        return 0
    except OSError:
        return 0
    return count
