"""Single-process inventory viewer. Run with python app.py."""
import ipaddress
import json
import os
import re
import secrets
import ssl

from flask import (Flask, abort, g, redirect, render_template, request,
                   send_file, session, url_for)
from waitress import serve
from werkzeug.exceptions import HTTPException

import inventory
from sessions import Sessions


def create_app(env=None):
    env = os.environ if env is None else env
    if env.get("MOCK", "0") not in ("0", "1"):
        raise ValueError("Invalid MOCK")
    mock = env.get("MOCK") == "1"
    key = env.get("FLASK_SECRET_KEY", "")
    if mock:
        key = secrets.token_hex(32)
        target = None
        hosts = ["127.0.0.1", "localhost"]
    else:
        if not re.fullmatch("[a-fA-F0-9]{64}", key) or len(set(key.lower())) < 10:
            raise ValueError("Set FLASK_SECRET_KEY to 32 random bytes in hex")
        host = env.get("APP_HOST", "").lower()
        if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,63}", host):
            raise ValueError("APP_HOST must be a DNS name without port")
        hosts = [host]
        target = inventory.configure_target(env)

    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=key, DEMO=mock, DEBUG=False, TRUSTED_HOSTS=hosts, MAX_CONTENT_LENGTH=8192,
        SESSION_COOKIE_NAME="demo_sid" if mock else "__Host-inventory",
        SESSION_COOKIE_SECURE=not mock, SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict", SESSION_COOKIE_PATH="/",
        SESSION_REFRESH_EACH_REQUEST=False,
    )
    store = Sessions()
    app.extensions["inventory_sessions"] = store

    @app.before_request
    def authorize():
        if mock:
            if request.remote_addr not in ("127.0.0.1", "::1"):
                abort(403)
        elif not request.is_secure or request.host.lower() != hosts[0]:
            abort(403)
        if request.endpoint == "static" or request.routing_exception:
            return
        if request.query_string:
            abort(400)
        g.entry = store.get(session.get("sid"))
        g.logged = g.entry is not None and g.entry.data is not None
        if request.method == "POST":
            if request.mimetype != "application/x-www-form-urlencoded":
                abort(415)
            fields = {"csrf"}
            if request.endpoint == "login" and not mock:
                fields.update(("user", "password"))
            if set(request.form) != fields or any(len(request.form.getlist(k)) != 1 for k in fields):
                abort(400)
            token = request.form["csrf"]
            if not g.entry or not token.isascii() or not secrets.compare_digest(token, g.entry.csrf):
                abort(403)
        if request.endpoint != "login" and not g.logged:
            return redirect(url_for("login"), 303)

    @app.after_request
    def headers(response):
        response.headers.update({
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'; style-src 'self'; "
                                       "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
        })
        if not mock and request.is_secure:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @app.errorhandler(Exception)
    def error(exc):
        status = exc.code if isinstance(exc, HTTPException) else 500
        if status >= 500:
            app.logger.error("Request failed")
        return "Solicitud no disponible.", status

    def issue(data=None):
        sid = store.create(data)
        if not sid:
            abort(503)
        session.clear()
        session["sid"] = sid
        return store.get(sid)

    def form(message=None, status=200):
        entry = g.entry if not message and g.entry else issue()
        return render_template("login.html", csrf=entry.csrf, mock=mock, message=message), status

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if g.logged:
            return redirect(url_for("index"), 303)
        if request.method == "GET":
            return form()
        if not store.revoke(session["sid"]):
            abort(403)
        session.clear()
        if mock:
            data = inventory.demo()
        else:
            user, password = request.form["user"], request.form["password"]
            if (not 1 <= len(user) <= 254 or user.strip() != user or not user.isprintable()
                    or not 1 <= len(password) <= 1024 or any(c in password for c in "\x00\r\n")):
                return form("Comprueba los datos.", 400)
            if not store.allow_attempt():
                return form("Espera antes de volver a intentarlo.", 429)
            try:
                data = inventory.fetch(target, user, password)
            except ssl.SSLError:
                app.logger.warning("VMware TLS failure")
                return form("No se pudo verificar la conexión TLS.", 502)
            except Exception:
                app.logger.warning("VMware login or inventory unavailable")
                return form("No se pudo iniciar la sesión de inventario.", 401)
        if len(json.dumps(data, ensure_ascii=False).encode()) > 2 * 1024**2:
            return form("El inventario supera el límite local.", 413)
        issue(data)
        return redirect(url_for("index"), 303)

    @app.post("/logout")
    def logout():
        store.revoke(session["sid"])
        session.clear()
        return redirect(url_for("login"), 303)

    @app.get("/")
    def index():
        data = g.entry.data
        stats = dict(vm_total=len(data["vms"]), hosts_total=len(data["hosts"]),
                     ds_total=len(data["datastores"]))
        return render_template("index.html", stats=stats)

    def listing(kind):
        rows = g.entry.data[kind]
        if kind == "datastores":
            def gib(value):
                return None if value is None else round(value / 1024**3, 2)
            rows = [dict(row, CapacityGiB=gib(row["CapacityBytes"]),
                         FreeGiB=gib(row["FreeBytes"])) for row in rows]
        return render_template(kind + ".html", rows=rows, count=len(rows))

    def download(kind=None):
        data = g.entry.data
        selected = {kind: data[kind]} if kind else data
        output, name = inventory.export_excel(selected, kind or "inventario_vmware")
        return send_file(output, as_attachment=True, download_name=name, conditional=False,
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    app.add_url_rule("/export/excel", "export_all_excel", download)
    for kind in ("vms", "hosts", "datastores"):
        app.add_url_rule("/" + kind, kind + "_view", listing, defaults={"kind": kind})
        app.add_url_rule("/export/" + kind + ".xlsx", "export_" + kind + "_excel",
                         download, defaults={"kind": kind})
    return app


if __name__ == "__main__":
    application = create_app()
    application.extensions["inventory_sessions"].start_cleanup()
    options = {}
    bind = "127.0.0.1"
    if os.environ.get("MOCK") != "1":
        proxy = str(ipaddress.IPv4Address(os.environ.get("PROXY_IP", "127.0.0.1")))
        options.update(trusted_proxy=proxy, trusted_proxy_headers={"x-forwarded-proto"})
        if os.environ.get("BIND_ALL") == "1":
            bind = "0.0.0.0"
    serve(application, host=bind, port=int(os.environ.get("PORT", "5000")),
          max_request_body_size=8192, max_request_header_size=16384,
          outbuf_overflow=64 * 1024**2, expose_tracebacks=False, **options)
