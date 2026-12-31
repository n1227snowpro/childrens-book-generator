"""Login for the web UI and an API key for other programs.

The app spends real money (story, pictures) and holds the provider keys, so everything except the
login page, its static files and the health check needs one of the two. On a server (Docker) with
neither configured it refuses every request instead of running open; on a developer's own machine,
with neither configured, it stays open.
"""

import hmac
import os
import threading
import time

from flask import jsonify, redirect, render_template, request, session, url_for

APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
API_KEY = os.environ.get("API_KEY", "")
ON_SERVER = os.path.exists("/.dockerenv")

OPEN_ENDPOINTS = {"login", "static", "health"}
MAX_FAILURES = 8
FAILURE_WINDOW_SECONDS = 900

_failures = {}
_lock = threading.Lock()


def _same(a, b):
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def _client_ip():
    # Traefik is the only way in and appends the address it saw as the last hop.
    return (request.headers.get("X-Forwarded-For") or request.remote_addr or "").split(",")[-1].strip()


def _too_many_failures(ip):
    cutoff = time.time() - FAILURE_WINDOW_SECONDS
    with _lock:
        recent = [t for t in _failures.get(ip, []) if t > cutoff]
        if recent:
            _failures[ip] = recent
        else:
            _failures.pop(ip, None)
        return len(recent) >= MAX_FAILURES


def _authorised():
    if session.get("authed"):
        return True
    supplied = request.headers.get("X-API-Key") or ""
    if API_KEY and supplied and _same(supplied, API_KEY):
        return True
    return not (APP_PASSWORD or API_KEY or ON_SERVER)


def init_app(app):
    app.secret_key = os.environ.get("SECRET_KEY") or os.urandom(32)
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=ON_SERVER,
    )

    @app.before_request
    def require_login():
        # Browsers send CORS preflights without credentials; they carry no data and do nothing.
        if request.method == "OPTIONS" or request.endpoint in OPEN_ENDPOINTS or _authorised():
            return None
        if request.path.startswith("/api/"):
            return jsonify({"error": "Please log in"}), 401
        return redirect(url_for("login"))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        error, status = None, 200
        if request.method == "POST":
            ip = _client_ip()
            if _too_many_failures(ip):
                error, status = "Too many attempts. Try again in 15 minutes.", 429
            elif APP_PASSWORD and _same(request.form.get("password", ""), APP_PASSWORD):
                session.clear()
                session["authed"] = True
                session.permanent = True
                return redirect(url_for("index"))
            else:
                with _lock:
                    _failures.setdefault(ip, []).append(time.time())
                error, status = "Incorrect password.", 401
        elif _authorised():
            return redirect(url_for("index"))
        return render_template("login.html", error=error), status

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        return redirect(url_for("login"))
