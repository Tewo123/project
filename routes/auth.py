import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, TypeVar

from flask import Blueprint, current_app, jsonify, redirect, render_template, request, session
from werkzeug.security import check_password_hash, generate_password_hash

from db import connect_db
from routes.authorization import (
    assigned_section_required,
    role_required,
    student_owner_required,
)
from services.email_service import EmailDeliveryError, emailjs_configured, send_verification_email
from services.admin_dashboard import get_admin_dashboard_data
from services.teacher_dashboard import get_teacher_dashboard_data


auth_bp = Blueprint("auth", __name__)
_rate_lock = threading.Lock()
_MAX_OTP_ATTEMPTS = 5
_OTP_LIFETIME = timedelta(minutes=10)
_LOGIN_WINDOW_SECONDS = 15 * 60
_LOGIN_LIMIT = 5
_REGISTER_WINDOW_SECONDS = 60 * 60
_REGISTER_LIMIT = 5
_RESEND_WINDOW_SECONDS = 60 * 60
_RESEND_LIMIT = 5
_RESEND_COOLDOWN_SECONDS = 60
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_USERNAME_RE = re.compile(r"^[a-zA-Z0-9._-]{3,32}$")
_IDENTIFIER_RE = re.compile(r"^[a-zA-Z0-9._-]{3,64}$")
_GRADE_RE = re.compile(r"^\d{1,2}(?:_(?:nat|soc))?$")
_ROLE_REDIRECTS = {
    "admin": "/admin/dashboard",
    "teacher": "/teacher/dashboard",
    "student": "/student/dashboard",
}

ViewFunction = TypeVar("ViewFunction", bound=Callable[..., Any])


def _json_payload() -> dict[str, Any] | None:
    if not request.is_json:
        return None
    payload = request.get_json()
    return payload if isinstance(payload, dict) else None


def _error(message: str, status: int, **extra: Any):
    return jsonify(error=message, **extra), status


def _rate_limit(bucket: str, key: str, *, window: int, limit: int) -> int:
    now = time.monotonic()
    buckets = current_app.extensions["auth_rate_limits"][bucket]
    with _rate_lock:
        timestamps = [stamp for stamp in buckets.get(key, []) if now - stamp < window]
        if len(timestamps) >= limit:
            buckets[key] = timestamps
            return max(1, int(window - (now - timestamps[0])))
        timestamps.append(now)
        buckets[key] = timestamps
    return 0


def _clear_rate_limit(bucket: str, key: str) -> None:
    buckets = current_app.extensions["auth_rate_limits"][bucket]
    with _rate_lock:
        buckets.pop(key, None)


def _new_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def _issue_verification_code(connection: sqlite3.Connection, user_id: int) -> tuple[str, str]:
    code = _new_code()
    previous_codes = connection.execute(
        "SELECT code_hash FROM email_verifications WHERE user_id = ? AND is_used = 0",
        (user_id,),
    ).fetchall()
    while any(check_password_hash(previous["code_hash"], code) for previous in previous_codes):
        code = _new_code()
    expires_at = (datetime.now(timezone.utc) + _OTP_LIFETIME).isoformat()
    code_hash = generate_password_hash(code)
    connection.execute(
        "UPDATE email_verifications SET is_used = 1 WHERE user_id = ? AND is_used = 0",
        (user_id,),
    )
    connection.execute(
        """
        INSERT INTO email_verifications (user_id, code_hash, expires_at)
        VALUES (?, ?, ?)
        """,
        (user_id, code_hash, expires_at),
    )
    return code, expires_at


def _send_code(user: Mapping[str, Any], code: str) -> None:
    send_verification_email(
        current_app.config,
        email=user["email"],
        name=user["full_name"],
        code=code,
    )


def _public_user(connection: sqlite3.Connection, user_id: int) -> sqlite3.Row | None:
    return connection.execute(
        """
        SELECT id, full_name, email, role, is_verified, is_active
        FROM users
        WHERE id = ?
        """,
        (user_id,),
    ).fetchone()


@auth_bp.get("/register")
def registration_page():
    return render_template("auth/registration.html")


@auth_bp.get("/api/auth/csrf")
def csrf_token():
    token = session.get("_csrf_token")
    if token is None:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    response = jsonify(csrf_token=token)
    response.headers["Cache-Control"] = "no-store"
    return response


@auth_bp.get("/verify-email")
def verification_page():
    user_id = session.get("pending_verification_user_id")
    if user_id is None:
        return redirect("/")

    connection = connect_db()
    try:
        user = connection.execute(
            """
            SELECT email, is_verified,
                (SELECT expires_at FROM email_verifications
                 WHERE user_id = users.id AND is_used = 0
                 ORDER BY id DESC LIMIT 1) AS expires_at
            FROM users
            WHERE id = ?
            """,
            (user_id,),
        ).fetchone()
    finally:
        connection.close()

    if user is None or user["is_verified"]:
        session.pop("pending_verification_user_id", None)
        return redirect("/")
    expires_in_seconds = 0
    if user["expires_at"]:
        expires_at = datetime.fromisoformat(user["expires_at"])
        expires_in_seconds = max(
            0,
            int((expires_at - datetime.now(timezone.utc)).total_seconds()),
        )
    return render_template(
        "auth/email_verification.html",
        verification_email=user["email"],
        expires_in_seconds=expires_in_seconds,
    )


@auth_bp.get("/api/auth/registration-options")
def registration_options():
    connection = connect_db()
    try:
        rows = connection.execute(
            """
            SELECT section.id, class.grade, section.section_name
            FROM sections AS section
            JOIN classes AS class ON class.id = section.class_id
            JOIN academic_years AS year ON year.id = class.academic_year_id
            WHERE year.is_active = 1
            ORDER BY class.grade, section.section_name
            """
        ).fetchall()
    finally:
        connection.close()
    return jsonify(
        sections=[
            {
                "id": row["id"],
                "grade": row["grade"],
                "section_name": row["section_name"],
            }
            for row in rows
        ]
    )


@auth_bp.post("/api/auth/register")
def register():
    payload = _json_payload()
    if payload is None:
        return _error("A JSON request body is required.", 400)
    if not emailjs_configured(current_app.config):
        return _error("Email verification is not configured.", 503)

    role = payload.get("role")
    if not isinstance(role, str) or role not in {"student", "teacher"}:
        return _error("Only student and teacher accounts can register publicly.", 403)
    retry_after = _rate_limit(
        "register",
        request.remote_addr or "unknown",
        window=_REGISTER_WINDOW_SECONDS,
        limit=_REGISTER_LIMIT,
    )
    if retry_after:
        return _error("Too many registration attempts. Try again later.", 429, retry_after=retry_after)

    full_name = payload.get("full_name")
    amharic_name = payload.get("full_name_amharic")
    username = payload.get("username")
    email = payload.get("email")
    password = payload.get("password")

    if not isinstance(full_name, str) or not 1 <= len(full_name.strip()) <= 120:
        return _error("Enter a full name of 1 to 120 characters.", 400)
    if not isinstance(amharic_name, str) or not 1 <= len(amharic_name.strip()) <= 120:
        return _error("Enter the full name in Amharic.", 400)
    if not isinstance(username, str) or not _USERNAME_RE.fullmatch(username.strip()):
        return _error("Username must be 3 to 32 letters, numbers, dots, underscores, or hyphens.", 400)
    if not isinstance(email, str) or len(email.strip()) > 254 or not _EMAIL_RE.fullmatch(email.strip()):
        return _error("Enter a valid institutional email address.", 400)
    if not isinstance(password, str) or not 12 <= len(password) <= 128:
        return _error("Password must be between 12 and 128 characters.", 400)

    username = username.strip().lower()
    email = email.strip().lower()
    full_name = full_name.strip()
    amharic_name = amharic_name.strip()
    password_hash = generate_password_hash(password)
    section_id = None
    grade = None
    fayda_id = None
    employee_id = None

    if role == "student":
        section_value = payload.get("section_id")
        if isinstance(section_value, bool):
            return _error("Choose an available class section.", 400)
        try:
            section_id = int(section_value)
        except (TypeError, ValueError):
            return _error("Choose an available class section.", 400)
        grade_input = payload.get("grade")
        fayda_id = payload.get("fayda_id")
        if not isinstance(grade_input, str) or not _GRADE_RE.fullmatch(grade_input):
            return _error("Choose a valid grade.", 400)
        if not isinstance(fayda_id, str) or not _IDENTIFIER_RE.fullmatch(fayda_id.strip()):
            return _error("Enter a valid Fayda ID.", 400)
        grade = grade_input
    else:
        employee_id = payload.get("employee_id")
        if not isinstance(employee_id, str) or not _IDENTIFIER_RE.fullmatch(employee_id.strip()):
            return _error("Enter a valid employee ID.", 400)
        employee_id = employee_id.strip()

    code = ""
    try:
        connection = connect_db()
        try:
            connection.execute("BEGIN IMMEDIATE")
            duplicate = connection.execute(
                """
                SELECT username, email FROM users
                WHERE username = ? COLLATE NOCASE OR email = ? COLLATE NOCASE
                """,
                (username, email),
            ).fetchone()
            if duplicate is not None:
                connection.rollback()
                if duplicate["username"].casefold() == username.casefold():
                    return _error("That username is already in use.", 409)
                return _error("That email address is already registered.", 409)

            if role == "student":
                section = connection.execute(
                    """
                    SELECT class.grade
                    FROM sections AS section
                    JOIN classes AS class ON class.id = section.class_id
                    JOIN academic_years AS year ON year.id = class.academic_year_id
                    WHERE section.id = ? AND year.is_active = 1
                    """,
                    (section_id,),
                ).fetchone()
                if section is None or section["grade"] != grade:
                    connection.rollback()
                    return _error("Choose a section offered for the selected grade.", 400)

            cursor = connection.execute(
                """
                INSERT INTO users
                    (full_name, full_name_amharic, username, email, password_hash, role)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (full_name, amharic_name, username, email, password_hash, role),
            )
            user_id = cursor.lastrowid
            if role == "student":
                connection.execute(
                    """
                    INSERT INTO student_profiles (user_id, fayda_id, grade, section_id)
                    VALUES (?, ?, ?, ?)
                    """,
                    (user_id, fayda_id.strip(), grade, section_id),
                )
            else:
                connection.execute(
                    "INSERT INTO teacher_profiles (user_id, employee_id) VALUES (?, ?)",
                    (user_id, employee_id),
                )
            code, _ = _issue_verification_code(connection, user_id)
            connection.commit()
        finally:
            connection.close()
    except sqlite3.IntegrityError:
        return _error("The username, email, or profile identifier is already in use.", 409)

    session.clear()
    session.permanent = True
    session["pending_verification_user_id"] = user_id

    user = {"email": email, "full_name": full_name}
    try:
        _send_code(user, code)
    except EmailDeliveryError:
        return _error(
            "The account was created, but the verification email could not be sent. Request a new code.",
            503,
            account_created=True,
            redirect_url="/verify-email",
        )

    return jsonify(
        message="Account created. Check your email for the verification code.",
        redirect_url="/verify-email",
        expires_in_seconds=int(_OTP_LIFETIME.total_seconds()),
    ), 201


@auth_bp.post("/api/auth/verify")
def verify_email():
    payload = _json_payload()
    if payload is None:
        return _error("A JSON request body is required.", 400)
    code = payload.get("code")
    if not isinstance(code, str) or not re.fullmatch(r"\d{6}", code):
        return _error("Enter the six-digit verification code.", 400)

    user_id = session.get("pending_verification_user_id")
    if user_id is None:
        return _error("Start registration or sign in again to verify your email.", 401)

    connection = connect_db()
    try:
        connection.execute("BEGIN IMMEDIATE")
        user = connection.execute(
            "SELECT id, role, is_verified FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if user is None or user["role"] not in {"student", "teacher"}:
            connection.rollback()
            return _error("No pending email verification was found.", 404)
        if user["is_verified"]:
            connection.rollback()
            session.pop("pending_verification_user_id", None)
            return _error("This email address is already verified.", 409)

        verification = connection.execute(
            """
            SELECT id, code_hash, expires_at, attempts
            FROM email_verifications
            WHERE user_id = ? AND is_used = 0
            ORDER BY id DESC
            LIMIT 1
            """,
            (user_id,),
        ).fetchone()
        if verification is None:
            connection.rollback()
            return _error("No active code. Request a new verification code.", 400)

        if verification["attempts"] >= _MAX_OTP_ATTEMPTS:
            connection.execute(
                "UPDATE email_verifications SET is_used = 1 WHERE id = ?",
                (verification["id"],),
            )
            connection.commit()
            return _error("Too many incorrect attempts. Request a new verification code.", 429)

        expires_at = datetime.fromisoformat(verification["expires_at"])
        if expires_at <= datetime.now(timezone.utc):
            connection.execute(
                "UPDATE email_verifications SET is_used = 1 WHERE id = ?",
                (verification["id"],),
            )
            connection.commit()
            return _error("The verification code has expired. Request a new code.", 410)

        if not check_password_hash(verification["code_hash"], code):
            attempts = verification["attempts"] + 1
            connection.execute(
                """
                UPDATE email_verifications
                SET attempts = ?, is_used = ?
                WHERE id = ?
                """,
                (attempts, int(attempts >= _MAX_OTP_ATTEMPTS), verification["id"]),
            )
            connection.commit()
            if attempts >= _MAX_OTP_ATTEMPTS:
                return _error("Too many incorrect attempts. Request a new verification code.", 429)
            return _error("That verification code is incorrect.", 400, attempts_remaining=_MAX_OTP_ATTEMPTS - attempts)

        connection.execute("UPDATE email_verifications SET is_used = 1 WHERE id = ?", (verification["id"],))
        connection.execute("UPDATE users SET is_verified = 1 WHERE id = ?", (user_id,))
        connection.commit()
    finally:
        connection.close()

    session.pop("pending_verification_user_id", None)
    return jsonify(message="Email verified. You can now sign in.", redirect_url="/?verified=1")


@auth_bp.post("/api/auth/resend")
def resend_verification():
    user_id = session.get("pending_verification_user_id")
    if user_id is None:
        return _error("Start registration or sign in again to request a code.", 401)
    retry_after = _rate_limit(
        "resend",
        str(user_id),
        window=_RESEND_WINDOW_SECONDS,
        limit=_RESEND_LIMIT,
    )
    if retry_after:
        return _error("Too many code requests. Try again later.", 429, retry_after=retry_after)

    buckets = current_app.extensions["auth_rate_limits"]["resend"]
    with _rate_lock:
        timestamps = buckets.get(str(user_id), [])
        if len(timestamps) > 1 and time.monotonic() - timestamps[-2] < _RESEND_COOLDOWN_SECONDS:
            wait = max(1, int(_RESEND_COOLDOWN_SECONDS - (time.monotonic() - timestamps[-2])))
            timestamps.pop()
            buckets[str(user_id)] = timestamps
            return _error("Please wait before requesting another code.", 429, retry_after=wait)

    if not emailjs_configured(current_app.config):
        return _error("Email verification is not configured.", 503)

    connection = connect_db()
    try:
        connection.execute("BEGIN IMMEDIATE")
        user = _public_user(connection, user_id)
        if user is None or user["role"] not in {"student", "teacher"}:
            connection.rollback()
            return _error("No pending email verification was found.", 404)
        if user["is_verified"]:
            connection.rollback()
            session.pop("pending_verification_user_id", None)
            return _error("This email address is already verified.", 409)
        code, _ = _issue_verification_code(connection, user_id)
        connection.commit()
    finally:
        connection.close()

    try:
        _send_code(user, code)
    except EmailDeliveryError:
        return _error("The verification email could not be sent. Try again later.", 503)
    return jsonify(
        message="A new verification code was sent.",
        expires_in_seconds=int(_OTP_LIFETIME.total_seconds()),
        resend_after_seconds=_RESEND_COOLDOWN_SECONDS,
    )


@auth_bp.post("/api/auth/login")
def login():
    payload = _json_payload()
    if payload is None:
        return _error("A JSON request body is required.", 400)
    username_or_email = payload.get("username", "")
    password = payload.get("password", "")
    if not isinstance(username_or_email, str) or not username_or_email.strip():
        return _error("Enter your username or email.", 400)
    if not isinstance(password, str) or not password:
        return _error("Enter your password.", 400)

    remote_addr = request.remote_addr or "unknown"
    retry_after = _rate_limit(
        "login",
        remote_addr,
        window=_LOGIN_WINDOW_SECONDS,
        limit=_LOGIN_LIMIT,
    )
    if retry_after:
        return _error("Too many login attempts. Try again later.", 429, retry_after=retry_after)

    connection = connect_db()
    try:
        user = connection.execute(
            """
            SELECT id, username, email, password_hash, role, is_verified, is_active
            FROM users
            WHERE username = ? COLLATE NOCASE OR email = ? COLLATE NOCASE
            """,
            (username_or_email.strip(), username_or_email.strip()),
        ).fetchone()
    finally:
        connection.close()

    if user is None or not check_password_hash(user["password_hash"], password):
        return _error("Invalid username/email or password.", 401)
    if not user["is_active"]:
        return _error("This account is inactive. Contact your school administrator.", 403)
    if user["role"] in {"student", "teacher"} and not user["is_verified"]:
        session["pending_verification_user_id"] = user["id"]
        return _error(
            "Verify your email address before signing in.",
            403,
            redirect_url="/verify-email",
        )

    _clear_rate_limit("login", remote_addr)
    session.clear()
    session.permanent = True
    session["user_id"] = user["id"]
    return jsonify(
        message="Signed in successfully.",
        role=user["role"],
        redirect_url=_ROLE_REDIRECTS[user["role"]],
    )


@auth_bp.post("/api/auth/logout")
def logout_api():
    session.clear()
    return jsonify(message="Signed out.", redirect_url="/")


@auth_bp.post("/logout")
def logout_form():
    session.clear()
    return redirect("/")


@auth_bp.get("/admin/dashboard")
@role_required("admin")
def administrator_dashboard():
    return render_template(
        "admin/administrator_dashboard.html",
        **get_admin_dashboard_data(),
    )


@auth_bp.get("/admin/user-management")
@role_required("admin")
def admin_user_management():
    return render_template("admin/user_management.html")


@auth_bp.get("/admin/class-sections")
@role_required("admin")
def admin_class_sections():
    return render_template("admin/class_section_management.html")


@auth_bp.get("/admin/settings")
@role_required("admin")
def admin_settings():
    return render_template("admin/system_configuration.html")


@auth_bp.get("/teacher/dashboard")
@role_required("teacher")
def teacher_dashboard():
    return render_template(
        "teacher/dashboard.html",
        **get_teacher_dashboard_data(session["user_id"]),
    )


@auth_bp.get("/student/dashboard")
@role_required("student")
def student_dashboard():
    return render_template("student/attendance_ledger.html")


__all__ = [
    "assigned_section_required",
    "auth_bp",
    "role_required",
    "student_owner_required",
]
