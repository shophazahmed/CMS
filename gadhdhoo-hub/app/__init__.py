"""Gadhdhoo Hub: the MDP dhaairaa's members, committees, meetings, issues and events portal."""
import os
import secrets
from datetime import datetime, timedelta, timezone

import click
from flask import Flask, g, render_template, request
from werkzeug.middleware.proxy_fix import ProxyFix

from . import admin, auth, events, groups, issues, people, reports
from .db import close_db, connect, init_schema, now_iso

CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; form-action 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
LOCAL = timedelta(hours=5)  # Maldives time


def env_flag(name, default="0"):
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)
    base = os.environ.get("HUB_DATA_DIR", app.instance_path)
    secret = os.environ.get("HUB_SECRET_KEY")
    dev = env_flag("HUB_DEV")
    app.config.update(
        SECRET_KEY=secret or secrets.token_hex(32),
        DATABASE=os.path.join(base, "hub.db"),
        UPLOADS_DIR=os.path.join(base, "uploads"),
        SESSION_COOKIE_NAME="hub_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=not dev,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        MAX_CONTENT_LENGTH=60 * 1024 * 1024,
    )
    if test_config:
        app.config.update(test_config)
    if not secret and not (dev or app.config.get("TESTING")):
        raise RuntimeError("Set HUB_SECRET_KEY (or HUB_DEV=1 for local testing).")
    os.makedirs(os.path.dirname(os.path.abspath(app.config["DATABASE"])), exist_ok=True)
    os.makedirs(app.config["UPLOADS_DIR"], mode=0o700, exist_ok=True)

    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    app.teardown_appcontext(close_db)
    app.before_request(auth.load_user)
    app.before_request(auth.check_csrf)
    app.before_request(auth.viewer_guard)
    for mod in (auth, people, groups, issues, events, reports, admin):
        app.register_blueprint(mod.bp)

    @app.template_filter("local")
    def local_time(value):
        """Stored UTC timestamp -> Maldives time, e.g. '11 Oct 17:20'."""
        if not value:
            return ""
        try:
            return (datetime.fromisoformat(value) + LOCAL).strftime("%-d %b %H:%M")
        except ValueError:
            return value

    @app.template_filter("when")
    def when(value):
        """A local 'YYYY-MM-DDTHH:MM' or 'YYYY-MM-DD' -> 'Sun 12 Jan 16:00'."""
        if not value:
            return ""
        try:
            d = datetime.fromisoformat(value)
        except ValueError:
            return value
        return d.strftime("%a %-d %b %Y") + (d.strftime(" %H:%M") if "T" in value else "")

    @app.context_processor
    def inject():
        return {"current_user": g.get("user"), "csrf_token": auth.csrf_token, "is_owner": auth.is_owner(),
                "can_manage": auth.can_manage(), "is_staff": auth.is_staff(), "roles": auth.ROLES,
                "appearance": request.cookies.get("appearance", "system")}

    @app.after_request
    def headers(resp):
        resp.headers["Content-Security-Policy"] = CSP
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    for code in (400, 403, 404, 413):
        app.register_error_handler(code, lambda e, c=code: (render_template("error.html", code=c, error=e), c))

    @app.cli.command("create-owner")
    @click.argument("username")
    def create_owner(username):
        """Create the president's (owner) account and print a temporary password."""
        conn = connect(app.config["DATABASE"])
        init_schema(conn)
        pw = auth.generate_password()
        conn.execute("INSERT INTO users (username, password_hash, role, must_change_password, password_changed_at,"
                     " created_at) VALUES (?, ?, 'owner', 1, ?, ?)", (username, auth.hash_password(pw),
                                                                      now_iso(True), now_iso()))
        conn.commit()
        click.echo(f"Owner {username} created. Temporary password: {pw}")

    with app.app_context():
        conn = connect(app.config["DATABASE"])
        init_schema(conn)
        groups.seed(conn)
        bootstrap_owner(conn)
        conn.close()
    return app


def bootstrap_owner(conn):
    """First start only: create 'admin' (owner) from HUB_ADMIN_PASSWORD when there are no users."""
    password = os.environ.get("HUB_ADMIN_PASSWORD", "")
    if not password or conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        return
    conn.execute("INSERT INTO users (username, password_hash, role, must_change_password, password_changed_at,"
                 " created_at) VALUES ('admin', ?, 'owner', 0, ?, ?)",
                 (auth.hash_password(password), now_iso(True), now_iso()))
    conn.commit()
