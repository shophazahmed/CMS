"""SQLite storage for the Gadhdhoo Hub (one file, WAL mode)."""
import sqlite3
from datetime import datetime, timezone

from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    username             TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash        TEXT NOT NULL,
    role                 TEXT NOT NULL CHECK (role IN ('owner', 'coordinator', 'lead', 'viewer')),
    is_active            INTEGER NOT NULL DEFAULT 1,
    must_change_password INTEGER NOT NULL DEFAULT 1,
    password_changed_at  TEXT,
    failed_logins        INTEGER NOT NULL DEFAULT 0,
    locked_until         TEXT,
    last_login_at        TEXT,
    created_at           TEXT NOT NULL,
    deleted_at           TEXT
);
-- Committees a lead account runs (a lead sees only these).
CREATE TABLE IF NOT EXISTS user_committees (
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    committee_id INTEGER NOT NULL REFERENCES committees(id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, committee_id)
);
CREATE TABLE IF NOT EXISTS audit_log (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    at       TEXT NOT NULL,
    user_id  INTEGER,
    username TEXT,
    action   TEXT NOT NULL,
    target   TEXT,
    detail   TEXT,
    ip       TEXT
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Everyone the dhaairaa knows: the island's people from the voter list, plus anyone added by hand.
CREATE TABLE IF NOT EXISTS people (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    national_id TEXT UNIQUE,
    name        TEXT NOT NULL,
    name_dv     TEXT NOT NULL DEFAULT '',
    sex         TEXT NOT NULL DEFAULT '' CHECK (sex IN ('M', 'F', '')),
    age         INTEGER,
    house       TEXT NOT NULL DEFAULT '',
    house_dv    TEXT NOT NULL DEFAULT '',
    phone       TEXT NOT NULL DEFAULT '',
    area        TEXT NOT NULL DEFAULT 'island' CHECK (area IN ('island', 'male', 'other')),
    party       TEXT NOT NULL DEFAULT '',
    box         TEXT NOT NULL DEFAULT '',
    notes       TEXT NOT NULL DEFAULT '',
    source      TEXT NOT NULL DEFAULT 'manual',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_people_name ON people (name COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS ix_people_house ON people (house COLLATE NOCASE);

-- Party membership as the dhaairaa tracks it. The Elections Commission (eFaas) holds the official record.
CREATE TABLE IF NOT EXISTS members (
    person_id    INTEGER PRIMARY KEY REFERENCES people(id) ON DELETE CASCADE,
    status       TEXT NOT NULL DEFAULT 'prospect'
                 CHECK (status IN ('prospect', 'started', 'submitted', 'confirmed', 'left')),
    women_wing   INTEGER NOT NULL DEFAULT 0,
    youth_wing   INTEGER NOT NULL DEFAULT 0,
    volunteer    INTEGER NOT NULL DEFAULT 0,
    skills       TEXT NOT NULL DEFAULT '',
    availability TEXT NOT NULL DEFAULT '',
    recruiter_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    consent_at   TEXT,
    consent_how  TEXT NOT NULL DEFAULT '',
    status_at    TEXT NOT NULL,
    joined_at    TEXT,
    updated_by   INTEGER REFERENCES users(id) ON DELETE SET NULL,
    note         TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_members_status ON members (status);

CREATE TABLE IF NOT EXISTS committees (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'committee' CHECK (kind IN ('committee', 'wing', 'group')),
    about      TEXT NOT NULL DEFAULT '',
    active     INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS committee_members (
    committee_id INTEGER NOT NULL REFERENCES committees(id) ON DELETE CASCADE,
    person_id    INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    role         TEXT NOT NULL DEFAULT 'member',
    PRIMARY KEY (committee_id, person_id)
);

CREATE TABLE IF NOT EXISTS meetings (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    committee_id INTEGER REFERENCES committees(id) ON DELETE SET NULL,
    title        TEXT NOT NULL,
    at           TEXT NOT NULL,          -- local date and time, 'YYYY-MM-DDTHH:MM'
    place        TEXT NOT NULL DEFAULT '',
    agenda       TEXT NOT NULL DEFAULT '',
    minutes      TEXT NOT NULL DEFAULT '',
    created_by   INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS attendance (
    meeting_id INTEGER NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    person_id  INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    PRIMARY KEY (meeting_id, person_id)
);

CREATE TABLE IF NOT EXISTS actions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    title        TEXT NOT NULL,
    owner_id     INTEGER REFERENCES people(id) ON DELETE SET NULL,
    due          TEXT,                   -- 'YYYY-MM-DD'
    status       TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'dropped')),
    committee_id INTEGER REFERENCES committees(id) ON DELETE SET NULL,
    meeting_id   INTEGER REFERENCES meetings(id) ON DELETE SET NULL,
    issue_id     INTEGER REFERENCES issues(id) ON DELETE SET NULL,
    created_by   INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at   TEXT NOT NULL,
    done_at      TEXT
);
CREATE INDEX IF NOT EXISTS ix_actions_status ON actions (status, due);

CREATE TABLE IF NOT EXISTS issues (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    category    TEXT NOT NULL DEFAULT 'other',
    details     TEXT NOT NULL DEFAULT '',
    place       TEXT NOT NULL DEFAULT '',
    reporter_id INTEGER REFERENCES people(id) ON DELETE SET NULL,
    private     INTEGER NOT NULL DEFAULT 1,
    status      TEXT NOT NULL DEFAULT 'logged'
                CHECK (status IN ('logged', 'checked', 'passed', 'answered', 'closed')),
    passed_to   TEXT NOT NULL DEFAULT '',
    response    TEXT NOT NULL DEFAULT '',
    photo       TEXT,
    created_by  INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    closed_at   TEXT
);
CREATE TABLE IF NOT EXISTS issue_log (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    issue_id INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    at       TEXT NOT NULL,
    by_user  INTEGER REFERENCES users(id) ON DELETE SET NULL,
    status   TEXT NOT NULL,
    note     TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    title      TEXT NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'meeting',
    at         TEXT NOT NULL,            -- local date and time
    place      TEXT NOT NULL DEFAULT '',
    area       TEXT NOT NULL DEFAULT 'island' CHECK (area IN ('island', 'male', 'other')),
    target     INTEGER,
    about      TEXT NOT NULL DEFAULT '',
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS event_people (
    event_id  INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    ride      INTEGER NOT NULL DEFAULT 0,
    attended  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (event_id, person_id)
);
"""


def now_iso(precise=False):
    stamp = datetime.now(timezone.utc)
    return stamp.isoformat() if precise else stamp.replace(microsecond=0).isoformat()


def connect(path):
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


def init_schema(conn):
    conn.executescript(SCHEMA)
    conn.commit()


def get_db():
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()
