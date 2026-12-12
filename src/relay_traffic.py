"""Per-host traffic totals for operations performed through git-relay."""

from __future__ import annotations

from contextlib import closing
from datetime import date, timedelta
from ipaddress import ip_address
import os
from pathlib import Path
import sqlite3

from relay_common import format_size
from relay_history import state_directory


def traffic_path() -> Path:
    override = os.environ.get("GIT_RELAY_TRAFFIC")
    return Path(override).expanduser() if override else state_directory() / "traffic.sqlite3"


def record(host: str, upstream: int, returned: int, budget: int = 0) -> int | None:
    """Add a transfer to lifetime and daily totals in one transaction.

    Return the current month's byte count only when this update crosses a
    configured warning threshold. SQLite serializes the updates so concurrent
    clients sharing one database cannot both report the same crossing.
    """
    if not (upstream or returned):
        return None
    address = host.strip().lower()
    try:
        address = str(ip_address(address.removeprefix("[").removesuffix("]")))
    except ValueError:
        pass
    path = traffic_path()
    today = date.today()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(path)) as db, db:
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
        if budget:
            total, = db.execute("""SELECT SUM(upstream + returned) FROM traffic_daily
                WHERE host = ? AND day BETWEEN ? AND ?""",
                (address, today.replace(day=1).isoformat(), today.isoformat())).fetchone()
            before = total - upstream - returned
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


def totals(bounds: tuple[str, str] | None = None) -> list[tuple[str, int, int]]:
    """Return the saved totals in relay address order."""
    path = traffic_path()
    if not path.exists():
        return []
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
            if bounds is not None:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'traffic_daily'").fetchone():
                    return []
                return db.execute("""SELECT host, SUM(upstream), SUM(returned) FROM traffic_daily
                    WHERE day BETWEEN ? AND ? GROUP BY host ORDER BY host""", bounds).fetchall()
            return db.execute("SELECT host, upstream, returned FROM traffic ORDER BY host").fetchall()
    except sqlite3.Error as exc:
        raise OSError(f"cannot read traffic totals: {exc}") from exc


def report(bounds: tuple[str, str] | None = None) -> str:
    """Align traffic columns independently of terminal tab stops."""
    rows = totals(bounds)
    if not rows:
        return "No relay traffic recorded yet."
    table = [("Relay host", "Downloaded", "Returned")]
    table.extend((host, format_size(upstream), format_size(returned))
                 for host, upstream, returned in rows)
    host_width, download_width, return_width = (max(map(len, column)) for column in zip(*table))
    return "\n".join(
        f"{host:<{host_width}}  {upstream:>{download_width}}  {returned:>{return_width}}"
        for host, upstream, returned in table)
