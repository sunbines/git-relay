"""Per-host traffic totals for operations performed through git-relay."""

from __future__ import annotations

from contextlib import closing
import csv
from datetime import date, timedelta
import io
from ipaddress import ip_address
import os
from pathlib import Path
import sqlite3

from relay_common import format_size
from relay_history import state_directory


def traffic_path() -> Path:
    override = os.environ.get("GIT_RELAY_TRAFFIC")
    return Path(override).expanduser() if override else state_directory() / "traffic.sqlite3"


def normalize_host(host: str) -> str:
    address = host.strip().lower()
    try:
        return str(ip_address(address.removeprefix("[").removesuffix("]")))
    except ValueError:
        return address


def record(host: str, upstream: int, returned: int, budget: int = 0, *,
           uploaded: int = 0, repository: str = "") -> int | None:
    """Add a transfer to lifetime and daily totals in one transaction.

    Return the current month's byte count only when this update crosses a
    configured warning threshold. SQLite serializes the updates so concurrent
    clients sharing one database cannot both report the same crossing.
    """
    if not (upstream or returned or uploaded):
        return None
    address = normalize_host(host)
    path = traffic_path()
    today = date.today()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS traffic_repositories (
            host TEXT NOT NULL, day TEXT NOT NULL, repository TEXT NOT NULL,
            upstream INTEGER NOT NULL, returned INTEGER NOT NULL, uploaded INTEGER NOT NULL,
            PRIMARY KEY (host, day, repository)
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS traffic (
            host TEXT PRIMARY KEY, upstream INTEGER NOT NULL, returned INTEGER NOT NULL
        )""")
        db.execute("""INSERT INTO traffic VALUES (?, ?, ?)
            ON CONFLICT(host) DO UPDATE SET
                upstream = traffic.upstream + excluded.upstream,
                returned = traffic.returned + excluded.returned
        """, (address, upstream, returned))
        db.execute("""CREATE TABLE IF NOT EXISTS traffic_daily (
            host TEXT, day TEXT, upstream INTEGER NOT NULL, returned INTEGER NOT NULL,
            PRIMARY KEY (host, day)
        )""")
        db.execute("""INSERT INTO traffic_daily VALUES (?, ?, ?, ?)
            ON CONFLICT(host, day) DO UPDATE SET
                upstream = traffic_daily.upstream + excluded.upstream,
                returned = traffic_daily.returned + excluded.returned
        """, (address, today.isoformat(), upstream, returned))
        db.execute("""
            INSERT INTO traffic_repositories (host, day, repository, upstream, returned, uploaded)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(host, day, repository) DO UPDATE SET
                upstream = upstream + excluded.upstream, returned = returned + excluded.returned,
                uploaded = uploaded + excluded.uploaded
        """, (address, today.isoformat(), repository, upstream, returned, uploaded))
        if budget:
            bounds = period(month="current")
            total, = db.execute("""SELECT SUM(upstream + returned) FROM traffic_daily
                WHERE host = ? AND day BETWEEN ? AND ?""",
                (address, *bounds)).fetchone()
            sent, = db.execute("""SELECT SUM(uploaded) FROM traffic_repositories
                WHERE host = ? AND day BETWEEN ? AND ?""", (address, *bounds)).fetchone()
            total = (total or 0) + (sent or 0)
            before = total - upstream - returned - uploaded
            if before < budget <= total or before * 5 < budget * 4 <= total * 5:
                return total
    return None


def period(month: str = "", start: str = "", end: str = "") -> tuple[str, str] | None:
    """Validate date filters and return inclusive local-calendar bounds."""
    if month:
        if start or end:
            raise ValueError("use either --month or a date range")
        today = date.today()
        if month == "current":
            first = today.replace(day=1)
        elif month == "previous":
            first = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
        else:
            first = date.fromisoformat(f"{month}-01")
        last = (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        return first.isoformat(), last.isoformat()
    if start or end:
        first = date.fromisoformat(start) if start else date.min
        last = date.fromisoformat(end) if end else date.max
        if first > last:
            raise ValueError("traffic start date must precede the end date")
        return first.isoformat(), last.isoformat()
    return None


def _totals(db: sqlite3.Connection, bounds: tuple[str, str] | None) -> list[tuple[str, int, int]]:
    if bounds is not None:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'traffic_daily'").fetchone():
            return []
        return db.execute("""SELECT host, SUM(upstream), SUM(returned) FROM traffic_daily
            WHERE day BETWEEN ? AND ? GROUP BY host ORDER BY host""", bounds).fetchall()
    return db.execute("SELECT host, upstream, returned FROM traffic ORDER BY host").fetchall()


def totals(bounds: tuple[str, str] | None = None) -> list[tuple[str, int, int]]:
    """Return the original two-direction totals in relay address order."""
    path = traffic_path()
    if not path.exists():
        return []
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
            return _totals(db, bounds)
    except sqlite3.Error as exc:
        raise OSError(f"cannot read traffic totals: {exc}") from exc


def details(bounds: tuple[str, str] | None = None, *,
            by_repo: bool = False) -> list[tuple[str, str, int, int, int]]:
    """Return host, repository and all three transfer directions in raw bytes."""
    path = traffic_path()
    if not path.exists():
        return []
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            recorded = []
            if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'traffic_repositories'").fetchone():
                where = "WHERE day BETWEEN ? AND ?" if bounds else ""
                recorded = db.execute(f"""
                    SELECT host, repository, SUM(upstream), SUM(returned), SUM(uploaded)
                    FROM traffic_repositories {where} GROUP BY host, repository ORDER BY host, repository
                """, bounds or ()).fetchall()
            if by_repo:
                return recorded
            uploads: dict[str, int] = {}
            for host, _, _, _, uploaded in recorded:
                uploads[host] = uploads.get(host, 0) + uploaded
            return [(host, "", upstream, returned, uploads.get(host, 0))
                    for host, upstream, returned in _totals(db, bounds)]
    except sqlite3.Error as exc:
        raise OSError(f"cannot read relay traffic totals: {exc}") from exc


def export_csv(bounds: tuple[str, str] | None = None, *, by_repo: bool = False) -> str:
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(("relay_host", "repository", "downloaded_bytes", "returned_bytes", "uploaded_bytes"))
    writer.writerows(details(bounds, by_repo=by_repo))
    return output.getvalue()


def report(bounds: tuple[str, str] | None = None, *, by_repo: bool = False) -> str:
    """Align traffic columns independently of terminal tab stops."""
    rows = details(bounds, by_repo=by_repo)
    if not rows:
        return "No relay traffic recorded yet."
    labels = ("Relay host", "Repository") if by_repo else ("Relay host",)
    table = [labels + ("Downloaded", "Returned", "Uploaded")]
    for host, repo, upstream, returned, uploaded in rows:
        names = (host, repo or "(unknown)") if by_repo else (host,)
        table.append(names + (format_size(upstream), format_size(returned), format_size(uploaded)))
    widths = [max(map(len, column)) for column in zip(*table)]
    return "\n".join("  ".join(value.ljust(width) if index < len(labels) else value.rjust(width)
                                for index, (value, width) in enumerate(zip(row, widths)))
                     for row in table)
