"""Shared plumbing: paths, configuration, secrets, state, logging, SQLite, lock."""
import fcntl
import hashlib
import json
import logging
import logging.handlers
import os
import sqlite3
import time
import tomllib
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = Path(os.environ.get("RADAR_HOME") or Path(__file__).resolve().parent.parent)
DATA = BASE / "data"
SHOTS = DATA / "shots"
BROWSER_PROFILE = BASE / "browser-profile"
CONFIG_FILE = BASE / "config.toml"
LOCAL_CONFIG_FILE = BASE / "config.local.toml"
SECRETS_FILE = BASE / "secrets.env"
STATE_FILE = DATA / "state.json"
DB_FILE = DATA / "radar.db"
LOG_FILE = DATA / "radar.log"
LOCK_FILE = DATA / "lock"
DISPLAY = ":99"
SECRET_KEYS = ("PROXY_USER", "PROXY_PASS", "GEMINI_API_KEY", "SMTP_USERNAME", "SMTP_PASSWORD")

log = logging.getLogger("radar")


def ensure_dirs():
    for d in (DATA, SHOTS, BROWSER_PROFILE):
        d.mkdir(mode=0o700, parents=True, exist_ok=True)


# ---------------------------------------------------------------- configuration
def merge(base: dict, over: dict) -> dict:
    """Deep merge: tables are merged key by key, every other value (lists included) is replaced."""
    out = dict(base)
    for k, v in over.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def config() -> dict:
    """config.toml (engine defaults) overlaid with config.local.toml (your profile). Re-read on every run."""
    with open(CONFIG_FILE, "rb") as f:
        cfg = tomllib.load(f)
    if LOCAL_CONFIG_FILE.exists():
        with open(LOCAL_CONFIG_FILE, "rb") as f:
            cfg = merge(cfg, tomllib.load(f))
    return cfg


def tz(cfg: dict | None = None) -> ZoneInfo:
    return ZoneInfo((cfg or config())["browser"]["timezone"])


def now_local(cfg: dict | None = None) -> datetime:
    return datetime.now(tz(cfg))


def config_rev() -> str:
    """Fingerprint of the effective configuration; a copy of each version is kept in data/configs/."""
    raw = json.dumps(config(), sort_keys=True, ensure_ascii=False).encode()
    h = hashlib.sha1(raw).hexdigest()[:10]
    d = DATA / "configs"
    d.mkdir(exist_ok=True)
    f = d / f"{h}.json"
    if not f.exists():
        f.write_bytes(raw)
    return h


# ---------------------------------------------------------------- secrets
def read_env(path: Path) -> dict:
    out = {}
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[k.strip()] = v
    return out


_SECRETS = None


def secrets() -> dict:
    """secrets.env, plus an optional shared SMTP file named by [email] smtp_env (its SMTP_* keys win)."""
    global _SECRETS
    if _SECRETS is None:
        s = read_env(SECRETS_FILE)
        try:
            extra = config().get("email", {}).get("smtp_env")
        except FileNotFoundError:
            extra = None
        if extra:
            s.update({k: v for k, v in read_env(Path(extra).expanduser()).items() if k.startswith("SMTP_")})
        _SECRETS = s
    return _SECRETS


def need(key: str) -> str:
    v = secrets().get(key, "")
    if not v:
        raise SystemExit(f"{key} is missing from {SECRETS_FILE}")
    return v


# ---------------------------------------------------------------- logging
class SecretMask(logging.Filter):
    """Replaces any secret value with *** in log records."""

    def __init__(self):
        super().__init__()
        s = secrets()
        self.values = [s[k] for k in SECRET_KEYS if len(s.get(k, "")) >= 4]

    def filter(self, record):
        msg = record.getMessage()
        for v in self.values:
            msg = msg.replace(v, "***")
        record.msg, record.args = msg, ()
        return True


def setup_logging(verbose: bool = False, stderr: bool = True):
    ensure_dirs()
    root = logging.getLogger("radar")
    root.handlers.clear()
    root.setLevel(logging.DEBUG)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    mask = SecretMask()
    handlers = [logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=10_000_000, backupCount=10)]
    if stderr:
        handlers.append(logging.StreamHandler())
    for h in handlers:
        h.setLevel(logging.DEBUG if verbose else logging.INFO)
        h.setFormatter(fmt)
        h.addFilter(mask)
        root.addHandler(h)
    os.chmod(LOG_FILE, 0o600)


# ---------------------------------------------------------------- state
def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def update_state(**kw) -> dict:
    ensure_dirs()
    st = load_state()
    st.update(kw)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2, ensure_ascii=False))
    tmp.replace(STATE_FILE)
    return st


# ---------------------------------------------------------------- lock
class Lock:
    """One browser session at a time: the browser profile cannot be shared."""

    def __enter__(self):
        ensure_dirs()
        self.f = open(LOCK_FILE, "w")
        try:
            fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.f.close()
            raise SystemExit("Another run, probe or login is already in progress.")
        return self

    def __exit__(self, *a):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


# ---------------------------------------------------------------- database
SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
  id TEXT PRIMARY KEY,          -- LinkedIn activity id
  first_seen REAL NOT NULL,
  posted_at REAL,               -- decoded from the id (see docs/how-it-works.md)
  query TEXT,                   -- search that found it first ("(feed)" for the home feed)
  status TEXT NOT NULL,         -- filtered | pending | scored | error | duplicate
  score INTEGER,
  raw TEXT,                     -- what was extracted from the page (JSON)
  data TEXT,                    -- LLM output + enrichment (JSON)
  attempts INTEGER DEFAULT 0,
  notified_at REAL
);
CREATE INDEX IF NOT EXISTS posts_status ON posts(status);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started REAL, ended REAL, status TEXT, queries TEXT, config_rev TEXT,
  found INTEGER DEFAULT 0, new INTEGER DEFAULT 0, candidates INTEGER DEFAULT 0,
  scored INTEGER DEFAULT 0, retained INTEGER DEFAULT 0, notified INTEGER DEFAULT 0,
  note TEXT
);
CREATE TABLE IF NOT EXISTS searches (   -- one row per LinkedIn search (weekly report)
  id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, query TEXT, sort TEXT,
  n INTEGER DEFAULT 0, n_new INTEGER DEFAULT 0, n_person INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS search_hits (search_id INTEGER, post_id TEXT, PRIMARY KEY(search_id, post_id));
CREATE INDEX IF NOT EXISTS search_hits_post ON search_hits(post_id);
CREATE TABLE IF NOT EXISTS feedback (post_id TEXT, at REAL, verdict TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS llm_usage (day TEXT PRIMARY KEY, calls INTEGER DEFAULT 0);
"""


def db(path: Path | None = None) -> sqlite3.Connection:
    ensure_dirs()
    path = path or DB_FILE
    con = sqlite3.connect(path, timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    if str(path) != ":memory:":
        os.chmod(path, 0o600)
    return con


def llm_calls_today(con, cfg) -> int:
    r = con.execute("SELECT calls FROM llm_usage WHERE day=?", (now_local(cfg).strftime("%Y-%m-%d"),)).fetchone()
    return r["calls"] if r else 0


def llm_count(con, cfg):
    day = now_local(cfg).strftime("%Y-%m-%d")
    con.execute("INSERT INTO llm_usage(day, calls) VALUES(?, 1) ON CONFLICT(day) DO UPDATE SET calls=calls+1", (day,))
    con.commit()


def ago(ts: float | None) -> str:
    if not ts:
        return "unknown date"
    m = int((time.time() - ts) / 60)
    if m < 60:
        return f"{max(m, 1)} min ago"
    if m < 48 * 60:
        return f"{m // 60} h ago"
    return f"{m // 1440} days ago"
