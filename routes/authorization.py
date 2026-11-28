import sqlite3
from functools import wraps
from typing import Any, Callable, TypeVar

from flask import abort, g, session

from db import connect_db


ViewFunction = TypeVar("ViewFunction", bound=Callable[..., Any])


def _current_user() -> sqlite3.Row | None:
    if "authenticated_user" not in g:
        user_id = session.get("user_id")
        if user_id is None:
            g.authenticated_user = None
        else:
            connection = connect_db()
            try:
                g.authenticated_user = connection.execute(
                    """
                    SELECT id, username, email, role, is_active, is_verified
                    FROM users
                    WHERE id = ?
                    """,
                    (user_id,),
                ).fetchone()
            finally:
                connection.close()

    user = g.authenticated_user
    if user is not None and not user["is_active"]:
        return None
    return user


def role_required(role: str) -> Callable[[ViewFunction], ViewFunction]:
    def decorator(view: ViewFunction) -> ViewFunction:
        @wraps(view)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            user = _current_user()
            if user is None:
                abort(401)
            if user["role"] != role:
                abort(403)
            return view(*args, **kwargs)

        return wrapped  # type: ignore[return-value]

    return decorator


def student_owner_required(view: ViewFunction) -> ViewFunction:
    @wraps(view)
    def wrapped(student_id: int, *args: Any, **kwargs: Any) -> Any:
        user = _current_user()
        if user is None:
            abort(401)
        if user["role"] != "student":
            abort(403)

        connection = connect_db()
        try:
            owns_profile = connection.execute(
                "SELECT 1 FROM student_profiles WHERE id = ? AND user_id = ?",
                (student_id, user["id"]),
            ).fetchone()
        finally:
            connection.close()

        if owns_profile is None:
            abort(403)
        return view(student_id, *args, **kwargs)

    return wrapped  # type: ignore[return-value]


def assigned_section_required(view: ViewFunction) -> ViewFunction:
    @wraps(view)
    def wrapped(section_id: int, *args: Any, **kwargs: Any) -> Any:
        user = _current_user()
        if user is None:
            abort(401)
        if user["role"] != "teacher":
            abort(403)

        connection = connect_db()
        try:
            assignment = connection.execute(
                """
                SELECT 1
                FROM teacher_profiles AS teacher
                JOIN teacher_assignments AS assignment
                    ON assignment.teacher_id = teacher.id
                WHERE teacher.user_id = ? AND assignment.section_id = ?
                """,
                (user["id"], section_id),
            ).fetchone()
        finally:
            connection.close()

        if assignment is None:
            abort(403)
        return view(section_id, *args, **kwargs)

    return wrapped  # type: ignore[return-value]
