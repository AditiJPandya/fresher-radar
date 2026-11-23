"""What the dashboard remembers, in the data folder: job statuses (web.db), preferences and the profile.

Single-user: one data folder is one person. (Several users would mean one folder, or one table key, per user.)
"""
import sqlite3
from pathlib import Path

import pandas as pd
import yaml

from jsearch.profile import HEADER, Profile
from web.service import Preferences

SCHEMA = """
CREATE TABLE IF NOT EXISTS statuses (
    key        TEXT PRIMARY KEY,   -- store.job_key: normalised "title|company"
    status     TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    return con


def statuses(con: sqlite3.Connection) -> dict[str, str]:
    return dict(con.execute("SELECT key, status FROM statuses").fetchall())


def set_status(con: sqlite3.Connection, key: str, status: str) -> None:
    """'new' means no status: the row is removed so the job is back to untouched."""
    if status == "new":
        con.execute("DELETE FROM statuses WHERE key = ?", (key,))
    else:
        con.execute("INSERT INTO statuses (key, status, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET status = excluded.status, updated_at = excluded.updated_at",
                    (key, status, str(pd.Timestamp.now())))
    con.commit()


def load_prefs(path: Path) -> Preferences:
    return Preferences.model_validate_json(path.read_text(encoding="utf-8")) if path.exists() else Preferences()


def save_prefs(prefs: Preferences, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(prefs.model_dump_json(indent=2), encoding="utf-8")


def save_profile(profile: Profile, path: Path) -> None:
    """Overwrites path (the form is an explicit save; the CLI's write_profile never overwrites)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(HEADER + yaml.safe_dump(profile.model_dump(), sort_keys=False, allow_unicode=True, width=110),
                    encoding="utf-8")
