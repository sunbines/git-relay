"""SSH backends and streaming transfer."""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import BinaryIO, Callable

import relay_history
import relay_traffic

from relay_common import (
    Cancelled,
    MIB,
    PASSWORD_ENV,
    ProgressReporter,
    RelayError,
    Remote,
    RemoteStats,
    cancel_resource,
    check_cancelled,
    format_size,
    log,
    no_window_kwargs,
    warn,
)


def read_chunk(stream: BinaryIO, size: int) -> bytes:
    """Read up to size bytes, using read1 when the stream supports it."""
    reader = getattr(stream, "read1", None)
    return reader(size) if reader is not None else stream.read(size)


def stream_download(stream: BinaryIO, path: Path,
                    progress: ProgressReporter, stats: RemoteStats, *, append: bool = False) -> None:
    """Copy a remote stream into path in 1 MiB chunks while reporting throughput."""
    total = 0
    started = None
    # The source is a pipe of unknown length, so read until EOF instead of seeking.
    try:
        with open(path, "ab" if append else "wb") as fh:
            while True:
                chunk = read_chunk(stream, MIB)
                if not chunk:
                    break
                if started is None:
                    started = time.monotonic_ns()
                total += len(chunk)
                stats.returned_bytes += len(chunk)
                fh.write(chunk)
                elapsed = max(1, time.monotonic_ns() - started) / 1_000_000_000
                speed = total / elapsed
                progress.update(f"transfer {total / MIB:.1f} MiB "
                                f"({speed / MIB:.2f} MiB/s)")
    finally:
        if started is not None:
            stats.returned_ns = max(1, time.monotonic_ns() - started)
        progress.end()
    if total:
        elapsed = stats.returned_ns / 1_000_000_000
        speed = total / elapsed
        log(f"transfer complete: {total / MIB:.1f} MiB in {elapsed:.1f}s "
            f"({speed / MIB:.2f} MiB/s)")


def stream_upload(stream: BinaryIO, path: Path, progress: ProgressReporter,
                  stats: RemoteStats | None = None) -> None:
    """Upload the bundle and retain bytes sent even when an attempt fails."""
    if stats is None:
        stats = RemoteStats()
    started = time.monotonic_ns()
    try:
        with path.open("rb") as source:
            while chunk := source.read(MIB):
                check_cancelled()
                sent = stream.write(chunk)
                stats.uploaded_bytes += len(chunk) if sent is None else sent
                if sent is not None and sent != len(chunk):
                    raise OSError("incomplete write to SSH upload stream")
                stream.flush()
                elapsed = max(1, time.monotonic_ns() - started)
                progress.update(f"upload {format_size(stats.uploaded_bytes)} "
                                f"({format_size(stats.uploaded_bytes * 1e9 / elapsed)}/s)")
    finally:
        stats.uploaded_ns = max(1, time.monotonic_ns() - started)
        progress.end()
    elapsed = stats.uploaded_ns / 1e9
    log(f"upload complete: {format_size(stats.uploaded_bytes)} in {elapsed:.1f}s "
        f"({format_size(stats.uploaded_bytes / elapsed)}/s)")


def validate_remote(remote: Remote) -> None:
    """Validate and normalize the configured host, user, and port."""
    # Values come from a hand-edited config, so tolerate accidental whitespace.
    remote.host = remote.host.strip()
    remote.user = remote.user.strip()
    if not remote.host:
        raise RelayError(
            "SSH host is not configured: set it in the config file, the GUI, "
            "or the GIT_RELAY_HOST environment variable")
    if not remote.user:
        raise RelayError(
            "SSH user is not configured: set it in the config file, the GUI, "
            "or the GIT_RELAY_USER environment variable")
    if not 0 < remote.port < 65536:
        raise RelayError(f"invalid SSH port: {remote.port}")


def resolve_backend(remote: Remote) -> str:
    """Resolve the "auto" backend to paramiko or openssh from the credentials."""
    if remote.backend != "auto":
        return remote.backend
    # Prefer paramiko for password auth to avoid SSH_ASKPASS compatibility
    # issues on Windows.
    if remote.password and importlib.util.find_spec("paramiko") is not None:
        return "paramiko"
    # Otherwise use the system ssh client, which needs no extra dependency.
    return "openssh"


class Runner:
    """Base class for the SSH backends that run commands and stream files."""

    def __init__(self, remote: Remote, verbose: bool = False) -> None:
        """Store the target and create fresh stats and progress reporting."""
        self.remote = remote
        self.verbose = verbose
        self.stats = RemoteStats()
        self.progress = ProgressReporter()

    def close(self) -> None:
        """Release backend resources; the base runner holds none."""

    def run_capture(self, command: str) -> tuple[int, str, str]:
        """Run a remote command and return (exit code, stdout, stderr)."""
        raise NotImplementedError

    def download(self, command: str, path: Path, *, append: bool = False) -> int:
        """Stream the command's stdout into path and return its exit code."""
        return self._run_transfer(lambda cmd, dest: self._download(cmd, dest, append=append),
                                  command, path)

    def upload(self, command: str, path: Path) -> int:
        """Stream path into the command's stdin and return its exit code."""
        return self._run_transfer(self._upload, command, path)

    def _run_transfer(self, transfer: Callable[[str, Path], int], command: str, path: Path) -> int:
        """Count one SSH attempt, including already streamed data on failure.

        Both backends drain telemetry from stderr before this wrapper records
        the attempt. An independent counter reset keeps retries from counting
        previous bytes twice. Local accounting errors do not change the SSH
        operation's result.
        """
        self.stats = RemoteStats()
        try:
            check_cancelled()
            return transfer(command, path)
        finally:
            relay_history.add_transfer(self.stats.upstream_bytes, self.stats.returned_bytes,
                                       self.stats.upstream_ns, self.stats.returned_ns,
                                       uploaded=self.stats.uploaded_bytes,
                                       uploaded_ns=self.stats.uploaded_ns, host=self.remote.host)
            try:
                budget = self.remote.traffic_budget_bytes
                crossed = relay_traffic.record(self.remote.host, self.stats.upstream_bytes,
                                               self.stats.returned_bytes, budget,
                                               uploaded=self.stats.uploaded_bytes,
                                               repository=relay_history.active_repository())
                if crossed is not None:
                    warn(f"{self.remote.host} used {crossed:,} B of its {budget:,} B monthly relay budget")
            except (OSError, OverflowError, sqlite3.Error) as exc:
                warn(f"could not save relay traffic totals: {exc}")

    def _download(self, command: str, path: Path, *, append: bool = False) -> int:
        raise NotImplementedError

    def _upload(self, command: str, path: Path) -> int:
        raise NotImplementedError


class OpenSSHRunner(Runner):
    """Run remote commands through the local OpenSSH client binary."""

    def __init__(self, remote: Remote, verbose: bool = False) -> None:
        """Build the ssh environment, adding an askpass helper for passwords."""
        super().__init__(remote, verbose)
        self._askpass: tempfile.TemporaryDirectory[str] | None = None
        self.env = os.environ.copy()
        if remote.password:
            # The password travels in the environment, never in argv, so it cannot
            # be read from process listings.
            self._askpass = tempfile.TemporaryDirectory(
                prefix="git-relay-askpass-")
            helper = Path(self._askpass.name) / (
                "askpass.cmd" if os.name == "nt" else "askpass.sh")
            if os.name == "nt":
                helper.write_text(
                    "@echo off\r\n@echo %GIT_RELAY_PASSWORD%\r\n",
                    encoding="utf-8")
            else:
                helper.write_text(
                    "#!/bin/sh\nprintf '%s\\n' \"$GIT_RELAY_PASSWORD\"\n",
                    encoding="utf-8")
                helper.chmod(0o700)
            self.env.update({
                PASSWORD_ENV: remote.password,
                "SSH_ASKPASS": str(helper),
                "SSH_ASKPASS_REQUIRE": "force",
            })
            if os.name != "nt":
                # OpenSSH on Unix only invokes askpass when DISPLAY is set.
                self.env.setdefault("DISPLAY", ":0")

    def close(self) -> None:
        """Remove the temporary askpass helper, if one was created."""
        if self._askpass is not None:
            self._askpass.cleanup()
            self._askpass = None

    def _command(self, remote_command: str) -> list[str]:
        """Build the ssh argv for a single remote command string."""
        ssh = shutil.which("ssh")
        if ssh is None:
            raise RelayError(
                "ssh command not found; please install an OpenSSH client")
        cmd = [
            ssh,
            # accept-new trusts an unseen host key once, matching AutoAddPolicy.
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", "ConnectTimeout=15",
            "-o", "ServerAliveInterval=30",
            "-o", "NumberOfPasswordPrompts=1",
        ]
        if self.remote.key:
            cmd += ["-i", str(Path(self.remote.key).expanduser())]
        if not self.remote.password:
            # BatchMode fails instead of waiting on a prompt nobody can answer.
            cmd += ["-o", "BatchMode=yes"]
        cmd += [
            "-p", str(self.remote.port),
            f"{self.remote.user}@{self.remote.host}",
            # A single argv element, so ssh hands it to the remote shell verbatim.
            remote_command,
        ]
        return cmd

    def run_capture(self, command: str) -> tuple[int, str, str]:
        """Run the command once with captured output and return its exit status."""
        check_cancelled()
        with subprocess.Popen(self._command(command), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, errors="replace",
                              stdin=subprocess.DEVNULL, env=self.env,
                              **no_window_kwargs()) as proc, cancel_resource(proc.terminate):
            out, err = proc.communicate()
            return proc.returncode, out, err

    def _download(self, command: str, path: Path, *, append: bool = False) -> int:
        """Stream ssh stdout into path while a thread forwards stderr."""
        proc = subprocess.Popen(
            self._command(command), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, env=self.env,
            **no_window_kwargs())
        assert proc.stdout is not None and proc.stderr is not None
        forwarder = StderrForwarder(self.stats, self.progress)
        reader = getattr(proc.stderr, "read1", proc.stderr.read)
        # ssh reports progress on stderr; if that pipe is never read it fills and
        # both the local reader and the remote process stall.
        thread = threading.Thread(
            target=pump_stderr, args=(reader, forwarder), daemon=True)
        thread.start()
        try:
            with cancel_resource(proc.terminate):
                stream_download(proc.stdout, path, self.progress, self.stats, append=append)
                return proc.wait()
        finally:
            proc.stdout.close()
            if proc.poll() is None:
                proc.terminate()
                proc.wait()
            thread.join(timeout=5)
            forwarder.flush()
            # Close stderr only after the pump finished, or the reader may fault.
            if not thread.is_alive():
                proc.stderr.close()

    def _upload(self, command: str, path: Path) -> int:
        """Stream path into ssh stdin while threads forward stderr and drain stdout."""
        proc = subprocess.Popen(
            self._command(command), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env,
            **no_window_kwargs())
        assert (proc.stdin is not None and proc.stdout is not None
                and proc.stderr is not None)
        forwarder = StderrForwarder(self.stats, self.progress)
        reader = getattr(proc.stderr, "read1", proc.stderr.read)
        thread = threading.Thread(
            target=pump_stderr, args=(reader, forwarder), daemon=True)
        thread.start()
        # Drain stdout too: ssh may write there while we are still feeding stdin.
        drain = threading.Thread(
            target=drain_stream, args=(proc.stdout,), daemon=True)
        drain.start()
        try:
            with cancel_resource(proc.terminate):
                try:
                    stream_upload(proc.stdin, path, self.progress, self.stats)
                finally:
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass
                return proc.wait()
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait()
            thread.join(timeout=5)
            drain.join(timeout=5)
            forwarder.flush()
            if not thread.is_alive():
                proc.stderr.close()
            if not drain.is_alive():
                proc.stdout.close()


class ParamikoRunner(Runner):
    """Run remote commands over a Paramiko SSH connection."""

    def __init__(self, remote: Remote, verbose: bool = False) -> None:
        """Import paramiko on demand, muting its optional-crypto warnings."""
        super().__init__(remote, verbose)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import paramiko  # type: ignore[import-not-found]
        self.paramiko = paramiko

    def _connect(self):
        """Open and authenticate an SSH client for the configured remote."""
        check_cancelled()
        client = self.paramiko.SSHClient()
        # Accept the host key on first connect; switch back to RejectPolicy
        # for strict verification.
        client.set_missing_host_key_policy(self.paramiko.AutoAddPolicy())
        kwargs = {
            "hostname": self.remote.host,
            "port": self.remote.port,
            "username": self.remote.user,
            "password": self.remote.password or None,
            "timeout": 15,
            "banner_timeout": 15,
            "auth_timeout": 15,
            # With an explicit password, skip agent/key discovery so credentials
            # the user did not configure are never offered.
            "allow_agent": not self.remote.password,
            "look_for_keys": not self.remote.password,
        }
        if self.remote.key:
            kwargs["key_filename"] = str(Path(self.remote.key).expanduser())
        try:
            with cancel_resource(client.close):
                client.connect(**kwargs)
        except Cancelled:
            client.close()
            raise
        except Exception as exc:
            client.close()
            raise RelayError(
                f"failed to connect to "
                f"{self.remote.user}@{self.remote.host}: {exc}") from exc
        return client

    def run_capture(self, command: str) -> tuple[int, str, str]:
        """Run a command and return (exit code, decoded stdout, decoded stderr)."""
        client = self._connect()
        try:
            with cancel_resource(client.close):
                stdin, stdout, stderr = client.exec_command(command)
                stdin.close()
                # Drain both streams before querying the status, since they
                # share the same channel window.
                with ThreadPoolExecutor(max_workers=1) as pool:
                    errors = pool.submit(stderr.read)
                    try:
                        out = stdout.read().decode("utf-8", "replace")
                        err = errors.result().decode("utf-8", "replace")
                    except BaseException:
                        client.close()
                        raise
                rc = stdout.channel.recv_exit_status()
                return rc, out, err
        finally:
            client.close()

    def _download(self, command: str, path: Path, *, append: bool = False) -> int:
        """Stream channel stdout into path while a thread forwards stderr."""
        client = self._connect()
        try:
            with cancel_resource(client.close):
                stdin, stdout, stderr = client.exec_command(command, timeout=None)
                stdin.close()
                forwarder = StderrForwarder(self.stats, self.progress)
                # Drain stderr concurrently so the channel window never fills up.
                thread = threading.Thread(
                    target=pump_stderr,
                    args=(stderr.channel.recv_stderr, forwarder), daemon=True)
                thread.start()
                try:
                    stream_download(ChannelReader(stdout.channel), path,
                                    self.progress, self.stats, append=append)
                    # The exit status is only meaningful once all output is consumed.
                    rc = stdout.channel.recv_exit_status()
                finally:
                    thread.join(timeout=5)
                    forwarder.flush()
                if rc != 0 and self.verbose:
                    warn("remote command failed; see the output above")
                return rc
        finally:
            client.close()

    def _upload(self, command: str, path: Path) -> int:
        """Stream path into channel stdin while stderr and stdout are drained."""
        client = self._connect()
        try:
            with cancel_resource(client.close):
                stdin, stdout, stderr = client.exec_command(command, timeout=None)
                forwarder = StderrForwarder(self.stats, self.progress)
                # stdin stays open here: it carries the upload until stream_upload ends.
                thread = threading.Thread(
                    target=pump_stderr,
                    args=(stderr.channel.recv_stderr, forwarder), daemon=True)
                thread.start()
                # Discard stdout as well, in case the remote writes while we upload.
                drain = threading.Thread(
                    target=drain_channel, args=(stdout.channel,), daemon=True)
                drain.start()
                try:
                    stream_upload(stdin, path, self.progress, self.stats)
                finally:
                    try:
                        stdin.close()
                    except OSError:
                        pass
                    thread.join(timeout=5)
                    drain.join(timeout=5)
                    forwarder.flush()
                rc = stdout.channel.recv_exit_status()
                if rc != 0 and self.verbose:
                    warn("remote command failed; see the output above")
                return rc
        finally:
            client.close()


class ChannelReader:
    """Adapt a Paramiko channel to the read interface used by stream_download."""

    def __init__(self, channel) -> None:
        """Wrap the channel to read from."""
        self.channel = channel

    def read(self, size: int) -> bytes:
        """Receive up to size bytes, returning b"" at end of stream."""
        return self.channel.recv(size)


class StderrForwarder:
    """Split piped remote stderr into progress updates and plain output lines."""

    # The remote helper prefixes metadata with this marker so it can be told
    # apart from git's own progress text.
    MARKER = "@@git-relay@@"
    # Matches git-style "Phase: 12% (done/total), detail" lines, with an
    # optional "remote:" prefix added by ssh.
    PROGRESS_RE = re.compile(
        r"^(?:remote:\s*)?"
        r"(?P<phase>[A-Za-z][A-Za-z ]*?):\s+"
        r"(?P<percent>\d+)%"
        r"(?:\s+\((?P<done>\d+)/(?P<total>\d+)\))?"
        r"(?:,\s*(?P<detail>.+))?$")

    def __init__(self, stats: RemoteStats,
                 progress: ProgressReporter) -> None:
        """Initialize buffering state for a single stderr stream."""
        self.stats = stats
        self.progress = progress
        self._raw = ""
        self._in_marker = False
        self._visible = ""

    def feed(self, text: str) -> None:
        """Consume raw text, holding back incomplete markers and lines until whole."""
        self._raw += text
        while True:
            if self._in_marker:
                newline = self._raw.find("\n")
                if newline < 0:
                    return
                self._parse(self._raw[:newline])
                self._raw = self._raw[newline + 1:]
                self._in_marker = False
                continue
            index = self._raw.find(self.MARKER)
            if index < 0:
                keep = 0
                limit = min(len(self._raw), len(self.MARKER) - 1)
                # Keep a trailing partial marker so a chunk split does not leak it
                # into the visible output.
                for size in range(limit, 0, -1):
                    if self.MARKER.startswith(self._raw[-size:]):
                        keep = size
                        break
                self._feed_visible(self._raw[:-keep] if keep else self._raw)
                self._raw = self._raw[-keep:] if keep else ""
                return
            if index:
                self._feed_visible(self._raw[:index])
            self._raw = self._raw[index + len(self.MARKER):]
            if self._visible:
                self._feed_visible(self.MARKER)
                continue
            self._in_marker = True

    def flush(self) -> None:
        """Emit any buffered remainder and finish the progress line."""
        if self._in_marker:
            self._parse(self._raw)
            self._raw = ""
            self._in_marker = False
        if self._raw:
            self._feed_visible(self._raw)
            self._raw = ""
        if self._visible:
            self._handle_segment(self._visible)
            self._visible = ""
        self.progress.end()

    def _feed_visible(self, text: str) -> None:
        """Forward complete lines, keeping any trailing partial line buffered."""
        self._visible += text
        while True:
            match = re.search(r"[\r\n]", self._visible)
            if match is None:
                return
            segment = self._visible[:match.start()]
            self._visible = self._visible[match.end():]
            self._handle_segment(segment)

    def _handle_segment(self, segment: str) -> None:
        """Emit one line as a progress update or as plain output."""
        text = segment.strip()
        if not text:
            return
        match = self.PROGRESS_RE.match(text)
        if match is not None:
            phase = match.group("phase").strip()
            percent = int(match.group("percent"))
            message = f"{phase} {percent}%"
            done, total = match.group("done"), match.group("total")
            if done and total:
                message += f" ({done}/{total})"
            detail = (match.group("detail") or "").strip()
            if detail:
                message += f" {detail}"
            self.progress.update(
                f"clone: {message}",
                force=percent >= 100 or "done" in detail)
            return
        self.progress.write_line(text)

    def _parse(self, line: str) -> None:
        """Record key=value metadata tokens from a marker line into stats."""
        upstream = upstream_ns = 0
        for token in line.split():
            key, sep, value = token.partition("=")
            if not sep:
                continue
            # Metadata is advisory, so malformed values are skipped, not fatal.
            try:
                if key == "repo_bytes":
                    self.stats.repo_bytes = int(value)
                elif key == "elapsed_s":
                    self.stats.clone_seconds = float(value)
                elif key == "upstream_bytes":
                    upstream = max(0, int(value))
                elif key == "upstream_ns":
                    upstream_ns = max(0, int(value))
                elif key == "archive_bytes":
                    self.stats.archive_bytes = int(value)
                elif key == "archive_sha256" and re.fullmatch(r"[a-f0-9]{64}", value):
                    self.stats.archive_sha256 = value
            except ValueError:
                continue
        if upstream:
            self.stats.upstream_bytes += upstream
            if self.stats.upstream_ns is not None:
                self.stats.upstream_ns = (self.stats.upstream_ns + upstream_ns
                                          if upstream_ns else None)


def pump_stderr(read: Callable[[int], bytes],
                forwarder: StderrForwarder) -> None:
    """Read stderr until EOF and feed decoded text to the forwarder."""
    while True:
        chunk = read(4096)
        if not chunk:
            break
        if isinstance(chunk, bytes):
            chunk = chunk.decode("utf-8", "replace")
        forwarder.feed(chunk)


def drain_stream(stream: BinaryIO) -> None:
    """Discard remaining stdout so the child never blocks on a full pipe."""
    try:
        while stream.read(65536):
            pass
    except (OSError, ValueError):
        # The pipe is already gone; nothing left to drain.
        pass


def drain_channel(channel) -> None:
    """Discard remaining channel output so the remote side never stalls."""
    try:
        while channel.recv(65536):
            pass
    except (OSError, EOFError):
        # The channel closed; that is the normal end of draining.
        pass


def make_runner(remote: Remote, verbose: bool) -> Runner:
    """Create the runner for the resolved backend."""
    backend = resolve_backend(remote)
    if backend == "paramiko":
        # Fail early with an actionable message instead of an ImportError later.
        if importlib.util.find_spec("paramiko") is None:
            raise RelayError(
                "ssh_backend=paramiko but paramiko is not installed; install "
                "python3-paramiko (openEuler) or run: "
                "python3 -m pip install paramiko")
        return ParamikoRunner(remote, verbose)
    if os.name == "nt" and remote.password:
        # OpenSSH on Windows often cannot show the askpass prompt; warn but try.
        warn("OpenSSH password login may fail to show the askpass prompt "
             "on Windows; install paramiko "
             "(python -m pip install paramiko) or use an SSH key")
    return OpenSSHRunner(remote, verbose)
