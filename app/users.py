"""Dashboard user accounts.

The account in .env (WEB_USERNAME / WEB_PASSWORD_HASH) is the built-in administrator: it always exists,
cannot be removed or demoted from the UI and keeps working while the database is down. Further accounts
live in users.json next to .env (file mode 600), so sign-in never depends on PostgreSQL either:

    [{"username": "maria", "name": "Maria Tan", "role": "operator", "hash": "scrypt:...",
      "enabled": true, "created": "...", "pw_changed": "...", "last_login": "..."}]

Roles:  admin     everything, incl. Settings, users, software update, parameter restore
        engineer  as operator, plus create / edit / delete / restore profiles
        operator  run the ovens (setpoint, mode, start/stop), label runs
        viewer    look only
"""
import json
import os
import re
import tempfile
import threading
from datetime import datetime, timezone

ROLES = ("admin", "engineer", "operator", "viewer")
ROLE_LABEL = {"admin": "Administrator", "engineer": "Engineer", "operator": "Operator", "viewer": "Viewer"}
ROLE_RANK = {"viewer": 0, "operator": 1, "engineer": 2, "admin": 3}
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.@-]{1,64}$")
NAME_MAX = 64
MAX_USERS = 100


class UserError(ValueError):
    pass


def role_at_least(role, minimum):
    return ROLE_RANK.get(role, -1) >= ROLE_RANK[minimum]


def check_new_password(new, username):
    from .settings_api import MIN_PASSWORD
    problems = []
    if len(new) < MIN_PASSWORD:
        problems.append(f"use at least {MIN_PASSWORD} characters")
    if len(new) > 256:
        problems.append("use at most 256 characters")
    if new.strip().lower() == (username or "").lower():
        problems.append("the password must not be the user name")
    if new and len(set(new)) <= 2:
        problems.append("too simple (repeated characters)")
    return problems


class UserStore:
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self._cache, self._mtime = [], None

    # ---- file ----
    def _load(self):
        try:
            m = os.stat(self.path).st_mtime_ns
        except FileNotFoundError:
            self._cache, self._mtime = [], None
            return self._cache
        if m != self._mtime:
            with open(self.path) as f:
                data = json.load(f)
            self._cache = data if isinstance(data, list) else []
            self._mtime = m
        return self._cache

    def _save(self, users):
        d = os.path.dirname(os.path.abspath(self.path))
        fd, tmp = tempfile.mkstemp(prefix=".users.", dir=d)
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(users, f, indent=1)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        self._cache, self._mtime = users, os.stat(self.path).st_mtime_ns

    # ---- queries ----
    def all(self):
        with self.lock:
            return [dict(u) for u in self._load()]

    def get(self, username):
        if not username:
            return None
        low = username.lower()
        with self.lock:
            for u in self._load():
                if u["username"].lower() == low:
                    return dict(u)
        return None

    # ---- changes ----
    def create(self, username, name, role, password_hash, builtin_name):
        username = (username or "").strip()
        if not USERNAME_RE.match(username):
            raise UserError("user name: 1-64 letters, digits or _ . @ -")
        if username.lower() == (builtin_name or "").lower() or self.get(username):
            raise UserError(f"user {username} already exists")
        if role not in ROLES:
            raise UserError("role must be admin, engineer, operator or viewer")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.lock:
            users = self._load()
            if len(users) >= MAX_USERS:
                raise UserError(f"at most {MAX_USERS} users")
            users = users + [{"username": username, "name": _clean_name(name), "role": role, "hash": password_hash,
                              "enabled": True, "created": now, "pw_changed": now, "last_login": None}]
            self._save(users)
        return self.get(username)

    def update(self, username, **changes):
        with self.lock:
            users = [dict(u) for u in self._load()]
            for u in users:
                if u["username"].lower() == (username or "").lower():
                    if "role" in changes and changes["role"] not in ROLES:
                        raise UserError("role must be admin, engineer, operator or viewer")
                    if "name" in changes:
                        changes["name"] = _clean_name(changes["name"])
                    if "hash" in changes:
                        changes["pw_changed"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    u.update(changes)
                    self._save(users)
                    return dict(u)
        raise UserError(f"no user {username}")

    def delete(self, username):
        with self.lock:
            users = self._load()
            keep = [u for u in users if u["username"].lower() != (username or "").lower()]
            if len(keep) == len(users):
                raise UserError(f"no user {username}")
            self._save(keep)

    def replace_all(self, users):
        """Restore from a settings backup (already validated)."""
        with self.lock:
            self._save(users)

    def touch_login(self, username):
        try:
            self.update(username, last_login=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        except (UserError, OSError):
            pass


def _clean_name(name):
    name = re.sub(r"[\x00-\x1f<>\"'\\]", "", str(name or "")).strip()
    return name[:NAME_MAX]


def public(u, builtin=False):
    """A user without the password hash, for the UI."""
    return {"username": u["username"], "name": u.get("name") or "", "role": u["role"],
            "role_label": ROLE_LABEL.get(u["role"], u["role"]), "enabled": u.get("enabled", True),
            "created": u.get("created"), "pw_changed": u.get("pw_changed"), "last_login": u.get("last_login"),
            "builtin": builtin}


def validate_backup_users(items, builtin_name):
    """Users list from a settings backup file -> clean list, or UserError."""
    if not isinstance(items, list) or len(items) > MAX_USERS:
        raise UserError("users: a list of at most 100 accounts")
    out, seen = [], {(builtin_name or "").lower()}
    for it in items:
        if not isinstance(it, dict):
            raise UserError("users: each account must be an object")
        un = str(it.get("username", ""))
        if not USERNAME_RE.match(un) or un.lower() in seen:
            raise UserError(f"users: bad or duplicate user name {un!r}")
        h = str(it.get("hash", ""))
        if not re.fullmatch(r"(scrypt|pbkdf2):[^\s'\"]{20,400}", h):
            raise UserError(f"users: {un} has no valid password hash")
        if it.get("role") not in ROLES:
            raise UserError(f"users: {un} has an unknown role")
        seen.add(un.lower())
        out.append({"username": un, "name": _clean_name(it.get("name")), "role": it["role"], "hash": h,
                    "enabled": bool(it.get("enabled", True)), "created": it.get("created"),
                    "pw_changed": it.get("pw_changed"), "last_login": it.get("last_login")})
    return out
