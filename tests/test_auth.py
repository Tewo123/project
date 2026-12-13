import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

_bootstrap_dir = tempfile.TemporaryDirectory()
os.environ["DATABASE_PATH"] = str(Path(_bootstrap_dir.name) / "bootstrap.db")

from app import create_app
from db import connect_db
from routes.authorization import assigned_section_required, student_owner_required
from flask import jsonify
from werkzeug.security import check_password_hash, generate_password_hash


class AuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-session-secret",
                "DATABASE_PATH": Path(self.temp_dir.name) / "eschool-test.db",
                "EMAILJS_SERVICE_ID": "test-service",
                "EMAILJS_TEMPLATE_ID": "test-template",
                "EMAILJS_PUBLIC_KEY": "test-public-key",
                "EMAILJS_PRIVATE_KEY": "",
            }
        )
        self.app.add_url_rule(
            "/_test/sections/<int:section_id>",
            endpoint="test_assigned_section",
            view_func=assigned_section_required(
                lambda section_id: jsonify(section_id=section_id)
            ),
        )
        self.app.add_url_rule(
            "/_test/students/<int:student_id>",
            endpoint="test_student_owner",
            view_func=student_owner_required(
                lambda student_id: jsonify(student_id=student_id)
            ),
        )
        self.client = self.app.test_client()
        self.email_post = patch("services.email_service.requests.post")
        self.mock_email_post = self.email_post.start()
        response = Mock()
        response.raise_for_status.return_value = None
        self.mock_email_post.return_value = response
        self.section_id = self._create_section("10", "B")

    def tearDown(self):
        self.email_post.stop()
        self.temp_dir.cleanup()

    def _create_section(self, grade, section_name):
        connection = connect_db(self.app.config["DATABASE_PATH"])
        try:
            year = connection.execute(
                "SELECT id FROM academic_years WHERE name = ?",
                ("test-year",),
            ).fetchone()
            if year is None:
                cursor = connection.execute(
                    """
                    INSERT INTO academic_years
                        (name, start_date, end_date, is_active)
                    VALUES (?, ?, ?, 1)
                    """,
                    ("test-year", "2026-01-01", "2026-12-31"),
                )
                year_id = cursor.lastrowid
            else:
                year_id = year["id"]

            class_row = connection.execute(
                "SELECT id FROM classes WHERE grade = ? AND academic_year_id = ?",
                (grade, year_id),
            ).fetchone()
            if class_row is None:
                class_cursor = connection.execute(
                    "INSERT INTO classes (grade, academic_year_id) VALUES (?, ?)",
                    (grade, year_id),
                )
                class_id = class_cursor.lastrowid
            else:
                class_id = class_row["id"]

            section = connection.execute(
                "SELECT id FROM sections WHERE class_id = ? AND section_name = ?",
                (class_id, section_name),
            ).fetchone()
            if section is None:
                section_cursor = connection.execute(
                    "INSERT INTO sections (class_id, section_name) VALUES (?, ?)",
                    (class_id, section_name),
                )
                section_id = section_cursor.lastrowid
            else:
                section_id = section["id"]
            connection.commit()
            return section_id
        finally:
            connection.close()

    def _csrf(self, client):
        response = client.get("/api/auth/csrf")
        self.assertEqual(response.status_code, 200)
        return response.get_json()["csrf_token"]

    def _post(self, client, path, payload):
        return client.post(
            path,
            json=payload,
            headers={"X-CSRF-Token": self._csrf(client)},
        )

    def _student_payload(self, **overrides):
        payload = {
            "full_name": "Selam Example",
            "full_name_amharic": "ሰላም ምሳሌ",
            "username": "student.selam",
            "email": "selam@example.edu.et",
            "password": "Secure Student Pass 42!",
            "role": "student",
            "fayda_id": "FYD-10001",
            "grade": "10",
            "section_id": self.section_id,
        }
        payload.update(overrides)
        return payload

    def _teacher_payload(self, **overrides):
        payload = {
            "full_name": "Abebe Example",
            "full_name_amharic": "አበበ ምሳሌ",
            "username": "teacher.abebe",
            "email": "abebe@example.edu.et",
            "password": "Secure Teacher Pass 42!",
            "role": "teacher",
            "employee_id": "EMP-20001",
        }
        payload.update(overrides)
        return payload

    def _latest_code(self):
        return self.mock_email_post.call_args.kwargs["json"]["template_params"]["verification_code"]

    def _verify(self, client, code):
        return self._post(client, "/api/auth/verify", {"code": code})

    def _register_and_verify(self, client, payload):
        response = self._post(client, "/api/auth/register", payload)
        self.assertEqual(response.status_code, 201, response.get_json())
        self.assertNotIn("verification_code", response.get_json())
        code = self._latest_code()
        verification = self._verify(client, code)
        self.assertEqual(verification.status_code, 200, verification.get_json())
        self.assertNotIn("verification_code", verification.get_json())
        return code

    def test_student_registration_and_emailjs_delivery_payload(self):
        response = self._post(self.client, "/api/auth/register", self._student_payload())

        self.assertEqual(response.status_code, 201, response.get_json())
        self.assertNotIn("verification_code", response.get_json())
        self.mock_email_post.assert_called_once()
        args, kwargs = self.mock_email_post.call_args
        self.assertEqual(args[0], "https://api.emailjs.com/api/v1.0/email/send")
        self.assertEqual(kwargs["json"]["service_id"], "test-service")
        self.assertEqual(kwargs["json"]["template_id"], "test-template")
        self.assertEqual(kwargs["json"]["user_id"], "test-public-key")
        self.assertNotIn("accessToken", kwargs["json"])
        template_params = kwargs["json"]["template_params"]
        self.assertEqual(
            set(template_params),
            {"to_email", "to_name", "verification_code", "expiry_minutes"},
        )
        self.assertEqual(template_params["to_email"], "selam@example.edu.et")
        self.assertEqual(template_params["to_name"], "Selam Example")
        self.assertEqual(template_params["expiry_minutes"], 10)
        self.assertEqual(len(template_params["verification_code"]), 6)
        self.assertTrue(template_params["verification_code"].isdigit())

        connection = connect_db(self.app.config["DATABASE_PATH"])
        try:
            user = connection.execute("SELECT * FROM users").fetchone()
            profile = connection.execute("SELECT * FROM student_profiles").fetchone()
            verification = connection.execute("SELECT * FROM email_verifications").fetchone()
            self.assertEqual(user["role"], "student")
            self.assertEqual(user["is_verified"], 0)
            self.assertTrue(check_password_hash(user["password_hash"], "Secure Student Pass 42!"))
            self.assertNotEqual(user["password_hash"], "Secure Student Pass 42!")
            self.assertEqual(profile["section_id"], self.section_id)
            self.assertNotEqual(verification["code_hash"], self._latest_code())
        finally:
            connection.close()

    def test_emailjs_private_key_is_sent_as_access_token_when_configured(self):
        self.app.config["EMAILJS_PRIVATE_KEY"] = "test-private-key"

        response = self._post(self.client, "/api/auth/register", self._teacher_payload())

        self.assertEqual(response.status_code, 201, response.get_json())
        payload = self.mock_email_post.call_args.kwargs["json"]
        self.assertEqual(payload["accessToken"], "test-private-key")

    def test_teacher_registration_and_duplicate_email_or_username(self):
        response = self._post(self.client, "/api/auth/register", self._teacher_payload())
        self.assertEqual(response.status_code, 201, response.get_json())

        duplicate_email = self._post(
            self.client,
            "/api/auth/register",
            self._teacher_payload(username="teacher.other"),
        )
        self.assertEqual(duplicate_email.status_code, 409)
        self.assertIn("email", duplicate_email.get_json()["error"].lower())

        duplicate_username = self._post(
            self.client,
            "/api/auth/register",
            self._teacher_payload(email="other@example.edu.et", employee_id="EMP-20002"),
        )
        self.assertEqual(duplicate_username.status_code, 409)
        self.assertIn("username", duplicate_username.get_json()["error"].lower())

        connection = connect_db(self.app.config["DATABASE_PATH"])
        try:
            profile = connection.execute("SELECT employee_id FROM teacher_profiles").fetchone()
            self.assertEqual(profile["employee_id"], "EMP-20001")
        finally:
            connection.close()

    def test_admin_registration_is_forbidden(self):
        response = self._post(
            self.client,
            "/api/auth/register",
            self._teacher_payload(role="admin"),
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.get_json()["error"], "Only student and teacher accounts can register publicly.")

    def test_existing_admin_login_redirects_to_administrator_dashboard(self):
        connection = connect_db(self.app.config["DATABASE_PATH"])
        try:
            connection.execute(
                """
                INSERT INTO users
                    (full_name, username, email, password_hash, role, is_verified)
                VALUES (?, ?, ?, ?, 'admin', 1)
                """,
                (
                    "Test Administrator",
                    "admin.test",
                    "admin@example.edu.et",
                    generate_password_hash("Secure Admin Pass 42!"),
                ),
            )
            connection.commit()
        finally:
            connection.close()

        login = self._post(
            self.client,
            "/api/auth/login",
            {"username": "admin.test", "password": "Secure Admin Pass 42!"},
        )
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.get_json()["redirect_url"], "/admin/dashboard")
        self.assertEqual(self.client.get("/admin/dashboard").status_code, 200)

    def test_wrong_code_expiry_verification_reuse_and_login_flow(self):
        registration = self._post(self.client, "/api/auth/register", self._student_payload())
        self.assertEqual(registration.status_code, 201)
        code = self._latest_code()
        wrong_code = "000001" if code != "000001" else "000002"

        before_verification = self._post(
            self.client,
            "/api/auth/login",
            {"username": "student.selam", "password": "Secure Student Pass 42!"},
        )
        self.assertEqual(before_verification.status_code, 403)
        self.assertEqual(before_verification.get_json()["redirect_url"], "/verify-email")

        wrong = self._verify(self.client, wrong_code)
        self.assertEqual(wrong.status_code, 400)
        verified = self._verify(self.client, code)
        self.assertEqual(verified.status_code, 200)
        reused = self._verify(self.client, code)
        self.assertEqual(reused.status_code, 401)

        bad_password = self._post(
            self.client,
            "/api/auth/login",
            {"username": "student.selam", "password": "wrong password"},
        )
        self.assertEqual(bad_password.status_code, 401)
        login = self._post(
            self.client,
            "/api/auth/login",
            {"username": "selam@example.edu.et", "password": "Secure Student Pass 42!"},
        )
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.get_json()["redirect_url"], "/student/dashboard")
        self.assertEqual(self.client.get("/student/dashboard").status_code, 200)
        self.assertEqual(self.client.get("/admin/dashboard").status_code, 403)

    def test_expired_code_is_rejected(self):
        registration = self._post(self.client, "/api/auth/register", self._student_payload())
        self.assertEqual(registration.status_code, 201)
        connection = connect_db(self.app.config["DATABASE_PATH"])
        try:
            connection.execute(
                "UPDATE email_verifications SET expires_at = ?",
                ("2000-01-01T00:00:00+00:00",),
            )
            connection.commit()
        finally:
            connection.close()

        response = self._verify(self.client, self._latest_code())
        self.assertEqual(response.status_code, 410)

    def test_verification_attempt_limit(self):
        registration = self._post(self.client, "/api/auth/register", self._student_payload())
        self.assertEqual(registration.status_code, 201)
        code = self._latest_code()
        wrong_code = "000001" if code != "000001" else "000002"

        for attempt in range(5):
            response = self._verify(self.client, wrong_code)
            self.assertEqual(response.status_code, 429 if attempt == 4 else 400)
        correct_after_limit = self._verify(self.client, code)
        self.assertEqual(correct_after_limit.status_code, 400)

    def test_resend_invalidates_old_code(self):
        registration = self._post(self.client, "/api/auth/register", self._student_payload())
        self.assertEqual(registration.status_code, 201)
        old_code = self._latest_code()
        resent = self._post(self.client, "/api/auth/resend", {})
        self.assertEqual(resent.status_code, 200, resent.get_json())
        self.assertNotIn("verification_code", resent.get_json())
        new_code = self._latest_code()
        self.assertNotEqual(new_code, old_code)

        old_code_response = self._verify(self.client, old_code)
        self.assertEqual(old_code_response.status_code, 400)
        new_code_response = self._verify(self.client, new_code)
        self.assertEqual(new_code_response.status_code, 200)

    def test_role_guards_assignment_ownership_and_logout(self):
        self._register_and_verify(self.client, self._teacher_payload())
        login = self._post(
            self.client,
            "/api/auth/login",
            {"username": "teacher.abebe", "password": "Secure Teacher Pass 42!"},
        )
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.get_json()["redirect_url"], "/teacher/dashboard")
        self.assertEqual(self.client.get("/teacher/dashboard").status_code, 200)
        self.assertEqual(self.client.get("/student/dashboard").status_code, 403)
        self.assertEqual(self.client.get("/admin/dashboard").status_code, 403)

        other_section = self._create_section("10", "C")
        connection = connect_db(self.app.config["DATABASE_PATH"])
        try:
            teacher = connection.execute("SELECT id FROM teacher_profiles").fetchone()
            subject_cursor = connection.execute(
                "INSERT INTO subjects (subject_name) VALUES (?)",
                ("Test Subject",),
            )
            connection.execute(
                """
                INSERT INTO teacher_assignments (teacher_id, section_id, subject_id)
                VALUES (?, ?, ?)
                """,
                (teacher["id"], self.section_id, subject_cursor.lastrowid),
            )
            connection.commit()
        finally:
            connection.close()

        self.assertEqual(self.client.get(f"/_test/sections/{self.section_id}").status_code, 200)
        self.assertEqual(self.client.get(f"/_test/sections/{other_section}").status_code, 403)

        csrf = self._csrf(self.client)
        logout = self.client.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(logout.status_code, 200)
        self.assertEqual(self.client.get("/teacher/dashboard").status_code, 401)

    def test_student_can_only_access_own_profile(self):
        self._register_and_verify(self.client, self._student_payload())
        first_connection = connect_db(self.app.config["DATABASE_PATH"])
        try:
            first_profile = first_connection.execute(
                "SELECT id FROM student_profiles"
            ).fetchone()["id"]
        finally:
            first_connection.close()
        self._post(
            self.client,
            "/api/auth/login",
            {"username": "student.selam", "password": "Secure Student Pass 42!"},
        )

        second_client = self.app.test_client()
        second_payload = self._student_payload(
            full_name="Mekdes Example",
            username="student.mekdes",
            email="mekdes@example.edu.et",
            fayda_id="FYD-10002",
        )
        self._register_and_verify(second_client, second_payload)
        connection = connect_db(self.app.config["DATABASE_PATH"])
        try:
            second_profile = connection.execute(
                "SELECT id FROM student_profiles WHERE fayda_id = ?",
                ("FYD-10002",),
            ).fetchone()["id"]
        finally:
            connection.close()

        self.assertEqual(self.client.get(f"/_test/students/{first_profile}").status_code, 200)
        self.assertEqual(self.client.get(f"/_test/students/{second_profile}").status_code, 403)

    def test_inactive_account_cannot_login(self):
        self._register_and_verify(self.client, self._teacher_payload())
        connection = connect_db(self.app.config["DATABASE_PATH"])
        try:
            connection.execute(
                "UPDATE users SET is_active = 0 WHERE username = ?",
                ("teacher.abebe",),
            )
            connection.commit()
        finally:
            connection.close()

        login = self._post(
            self.client,
            "/api/auth/login",
            {"username": "teacher.abebe", "password": "Secure Teacher Pass 42!"},
        )
        self.assertEqual(login.status_code, 403)
        self.assertIn("inactive", login.get_json()["error"].lower())

    def test_login_rate_limit_and_csrf(self):
        no_csrf = self.client.post("/api/auth/login", json={"username": "nobody", "password": "bad"})
        self.assertEqual(no_csrf.status_code, 400)

        for attempt in range(5):
            response = self._post(
                self.client,
                "/api/auth/login",
                {"username": f"missing{attempt}", "password": "incorrect"},
            )
            self.assertEqual(response.status_code, 401)
        limited = self._post(
            self.client,
            "/api/auth/login",
            {"username": "another-missing", "password": "incorrect"},
        )
        self.assertEqual(limited.status_code, 429)


if __name__ == "__main__":
    unittest.main()
