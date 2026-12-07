"""Sign-in, roles and CSRF for the Gadhdhoo Hub.

Roles: owner (the dhaairaa president: everything), coordinator (runs the hub day to day; no accounts, no full
export), lead (a committee or wing lead: their own committees, can add people and log issues), viewer (the
dashboard and the monthly report only: totals, no names).
"""
import functools
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from flask import (Blueprint, abort, flash, g, make_response, redirect, render_template, request, session,
                   url_for)

from . import audit
from .db import get_db, now_iso

bp = Blueprint("auth", __name__)

ROLES = {"owner": "President (owner)", "coordinator": "Island coordinator", "lead": "Committee / wing lead",
         "viewer": "Viewer (totals only)"}
MAX_FAILED_LOGINS = 5
LOCKOUT = timedelta(minutes=15)
MIN_PASSWORD_LENGTH = 10
VIEWER_ENDPOINTS = {"reports.dashboard", "reports.monthly", "reports.monthly_pdf", "auth.logout",
                    "auth.change_password", "auth.login", "auth.set_appearance", "static"}

_hasher = PasswordHasher()
_DUMMY_HASH = _hasher.hash(secrets.token_hex(16))


def hash_password(password):
    return _hasher.hash(password)


def verify_password(stored_hash, password):
    try:
        return _hasher.verify(stored_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_problem(password, username=""):
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Use at least {MIN_PASSWORD_LENGTH} characters."
    if username and password.casefold() == username.casefold():
        return "The password can't be the username."
    return None


def generate_password():
    return secrets.token_urlsafe(12)


# --- who may do what ---------------------------------------------------------

def role(user=None):
    user = user if user is not None else g.get("user")
    return user["role"] if user else ""


def is_owner(user=None):
    return role(user) == "owner"


def can_manage(user=None):
    """Owner or coordinator: every person, committee, meeting, issue and event."""
    return role(user) in ("owner", "coordinator")


def is_staff(user=None):
    """Anyone who works with names (not a viewer)."""
    return role(user) in ("owner", "coordinator", "lead")


def lead_committees(user=None):
    user = user if user is not None else g.get("user")
    if not user:
        return set()
    return {r[0] for r in get_db().execute("SELECT committee_id FROM user_committees WHERE user_id = ?", (user["id"],))}


def may_see_committee(cid, user=None):
    return can_manage(user) or (role(user) == "lead" and cid in lead_committees(user))


def may_see_phone(person_id, user=None):
    """Phones: owner and coordinator; a lead only for people in their own committees."""
    if can_manage(user):
        return True
    if role(user) != "lead":
        return False
    mine = lead_committees(user)
    if not mine:
        return False
    marks = ",".join("?" * len(mine))
    return get_db().execute(f"SELECT 1 FROM committee_members WHERE person_id = ? AND committee_id IN ({marks})",
                            [person_id, *mine]).fetchone() is not None


# --- request hooks -----------------------------------------------------------

def load_user():
    g.user = None
    user_id = session.get("uid")
    if user_id is None:
        return
    user = get_db().execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if user is None or not user["is_active"] or user["deleted_at"] or session.get("pwd_at") != user["password_changed_at"]:
        session.clear()
        return
    g.user = user


def viewer_guard():
    """A viewer sees totals only: the dashboard and the monthly report."""
    if g.get("user") is not None and role() == "viewer" and request.endpoint not in VIEWER_ENDPOINTS:
        if request.method == "GET" and request.endpoint not in (None,):
            return redirect(url_for("reports.dashboard"))
        abort(403)


def csrf_token():
    token = session.get("csrf")
    if not token:
        token = session["csrf"] = secrets.token_urlsafe(32)
    return token


def _same_origin():
    source = request.headers.get("Origin") or request.headers.get("Referer") or ""
    own = request.host_url.rstrip("/")
    return source == own or source.startswith(own + "/")


def check_csrf():
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
    if sent and hmac.compare_digest(sent, session.get("csrf", "")):
        return
    if request.endpoint == "auth.login" and _same_origin():
        return
    abort(400, description="Your form expired. Reload the page and try again.")


# --- decorators --------------------------------------------------------------

def login_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
        if g.user["must_change_password"] and request.endpoint != "auth.change_password":
            flash("Choose a new password to continue.", "info")
            return redirect(url_for("auth.change_password"))
        return view(*args, **kwargs)

    return wrapped


def _gate(test):
    def decorator(view):
        @functools.wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if not test():
                audit.log("access_denied", target=request.path)
                abort(403)
            return view(*args, **kwargs)

        return wrapped

    return decorator


staff_required = _gate(is_staff)
manage_required = _gate(can_manage)
owner_required = _gate(is_owner)


def home_url(user=None):
    user = user if user is not None else g.get("user")
    if user and user["role"] == "lead":
        return url_for("groups.committees")
    return url_for("reports.dashboard")


def _safe_next(target):
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return home_url()


# --- pages -------------------------------------------------------------------

@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.user is not None:
        return redirect(_safe_next(request.args.get("next")))
    if request.method != "POST":
        resp = make_response(render_template("login.html", next=request.args.get("next", "")))
        resp.headers["Cache-Control"] = "no-store"
        return resp
    db = get_db()
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    user = db.execute("SELECT * FROM users WHERE username = ? AND deleted_at IS NULL", (username,)).fetchone()
    now = datetime.now(timezone.utc)
    error = "Wrong username or password."
    if user is None:
        verify_password(_DUMMY_HASH, password)
        audit.log("login_failed", target=username[:64], detail="unknown user")
    elif user["locked_until"] and datetime.fromisoformat(user["locked_until"]) > now:
        error = "Too many failed attempts. Try again in 15 minutes."
        audit.log("login_blocked", target=user["username"])
    elif not verify_password(user["password_hash"], password):
        failed = user["failed_logins"] + 1
        locked = (now + LOCKOUT).replace(microsecond=0).isoformat() if failed >= MAX_FAILED_LOGINS else None
        db.execute("UPDATE users SET failed_logins = ?, locked_until = ? WHERE id = ?",
                   (0 if locked else failed, locked, user["id"]))
        audit.log("login_failed", target=user["username"], detail="locked" if locked else "bad password")
    elif not user["is_active"]:
        error = "This account is switched off. Ask the coordinator."
        audit.log("login_failed", target=user["username"], detail="inactive")
    else:
        db.execute("UPDATE users SET failed_logins = 0, locked_until = NULL, last_login_at = ? WHERE id = ?",
                   (now_iso(), user["id"]))
        session.clear()
        session.permanent = True
        session["uid"] = user["id"]
        session["pwd_at"] = user["password_changed_at"]
        audit.log("login", user=user)
        return redirect(_safe_next(request.form.get("next")) if not user["must_change_password"]
                        else url_for("auth.change_password"))
    db.commit()
    flash(error, "error")
    return render_template("login.html", next=request.form.get("next", ""), username=username), 401


@bp.post("/logout")
def logout():
    if g.user is not None:
        audit.log("logout")
    session.clear()
    flash("Signed out.", "info")
    return redirect(url_for("auth.login"))


@bp.route("/account/password", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method == "POST":
        current = request.form.get("current_password", "")
        new = request.form.get("new_password", "")
        if not verify_password(g.user["password_hash"], current):
            problem = "Your current password is wrong."
        elif new != request.form.get("confirm_password", ""):
            problem = "The new passwords don't match."
        elif new == current:
            problem = "Pick a password different from the current one."
        else:
            problem = password_problem(new, g.user["username"])
        if problem:
            flash(problem, "error")
        else:
            stamp = now_iso(precise=True)
            get_db().execute("UPDATE users SET password_hash = ?, must_change_password = 0, password_changed_at = ?"
                             " WHERE id = ?", (hash_password(new), stamp, g.user["id"]))
            audit.log("password_changed", target=g.user["username"])
            session["pwd_at"] = stamp
            flash("Password changed.", "success")
            return redirect(home_url())
    return render_template("account/password.html")


@bp.post("/account/appearance")
def set_appearance():
    value = request.form.get("appearance", "system")
    back = request.form.get("back", "")
    resp = redirect(back if back.startswith("/") and not back.startswith("//") else "/")
    if value in ("system", "light", "dark"):
        resp.set_cookie("appearance", value, max_age=365 * 24 * 3600, samesite="Lax", secure=request.is_secure,
                        httponly=True)
    return resp
