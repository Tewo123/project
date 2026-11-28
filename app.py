import sqlite3
import secrets
from pathlib import Path

from flask import Flask, jsonify, render_template, request, session

from config import BASE_DIR, Config
from db import connect_db, initialize_database
from routes.auth import auth_bp


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(
        __name__,
        template_folder=str(BASE_DIR / "templates"),
        static_folder=str(BASE_DIR / "static"),
    )
    app.config.from_object(Config)
    if test_config:
        app.config.update(test_config)

    initialize_database(
        app.config["DATABASE_PATH"],
        BASE_DIR / "schema.sql",
    )
    app.extensions["auth_rate_limits"] = {"login": {}, "register": {}, "resend": {}}

    @app.context_processor
    def inject_csrf_token():
        def csrf_token() -> str:
            token = session.get("_csrf_token")
            if token is None:
                token = secrets.token_urlsafe(32)
                session["_csrf_token"] = token
            return token

        return {"csrf_token": csrf_token}

    @app.before_request
    def protect_state_changes():
        if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
            return None

        expected = session.get("_csrf_token")
        supplied = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
        if not expected or not supplied or not secrets.compare_digest(expected, supplied):
            return jsonify(error="Invalid or missing CSRF token."), 400
        return None

    app.register_blueprint(auth_bp)

    @app.get("/")
    def index():
        return render_template("auth/login.html")

    @app.get("/health")
    def health():
        return jsonify(status="ok", message="Flask is running")

    @app.get("/system/status")
    def system_status():
        database_path = Path(app.config["DATABASE_PATH"])
        database_exists = database_path.exists()
        database_connected = False

        if database_exists:
            connection = None
            try:
                connection = connect_db(database_path)
                connection.execute("SELECT 1").fetchone()
                database_connected = True
            except sqlite3.Error:
                database_connected = False
            finally:
                if connection is not None:
                    connection.close()

        response = jsonify(
            database_exists=database_exists,
            database_connected=database_connected,
        )
        return response, (200 if database_connected else 503)

    return app


app = create_app()


if __name__ == "__main__":
    app.run()
