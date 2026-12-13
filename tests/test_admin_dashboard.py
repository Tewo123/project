import re
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_bootstrap_dir = tempfile.TemporaryDirectory()
os.environ["DATABASE_PATH"] = str(Path(_bootstrap_dir.name) / "bootstrap.db")

from app import create_app
from db import connect_db
from services.admin_dashboard import get_admin_dashboard_data


class AdminDashboardTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-session-secret",
                "DATABASE_PATH": Path(self.temp_dir.name) / "admin-dashboard-test.db",
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def _create_user(self, role, username=None):
        username = username or f"{role}.test"
        connection = connect_db(self.app.config["DATABASE_PATH"])
        try:
            cursor = connection.execute(
                """
                INSERT INTO users
                    (full_name, username, email, password_hash, role, is_verified)
                VALUES (?, ?, ?, ?, ?, 1)
                """,
                (
                    f"Test {role.title()}",
                    username,
                    f"{username}@example.edu.et",
                    "not-used-by-dashboard-tests",
                    role,
                ),
            )
            connection.commit()
            return cursor.lastrowid
        finally:
            connection.close()

    def _authenticate(self, client, user_id):
        with client.session_transaction() as session:
            session["user_id"] = user_id

    def _add_class(self, connection, name, active):
        year_cursor = connection.execute(
            """
            INSERT INTO academic_years (name, start_date, end_date, is_active)
            VALUES (?, ?, ?, ?)
            """,
            (name, "2025-01-01", "2025-12-31", active),
        )
        class_cursor = connection.execute(
            "INSERT INTO classes (grade, academic_year_id) VALUES (?, ?)",
            (name, year_cursor.lastrowid),
        )
        return class_cursor.lastrowid

    def test_dashboard_access_requires_an_active_administrator_role(self):
        self.assertEqual(self.client.get("/admin/dashboard").status_code, 401)

        for role in ("teacher", "student"):
            client = self.app.test_client()
            user_id = self._create_user(role)
            self._authenticate(client, user_id)
            self.assertEqual(client.get("/admin/dashboard").status_code, 403)

        admin_id = self._create_user("admin")
        self._authenticate(self.client, admin_id)
        self.assertEqual(self.client.get("/admin/dashboard").status_code, 200)

        connection = connect_db(self.app.config["DATABASE_PATH"])
        try:
            connection.execute(
                "UPDATE users SET is_active = 0 WHERE id = ?",
                (admin_id,),
            )
            connection.commit()
        finally:
            connection.close()
        self.assertEqual(self.client.get("/admin/dashboard").status_code, 401)

    def test_dashboard_statistics_use_database_counts(self):
        admin_id = self._create_user("admin")
        student_ids = [
            self._create_user("student", "student.one"),
            self._create_user("student", "student.two"),
        ]
        self._create_user("teacher")
        connection = connect_db(self.app.config["DATABASE_PATH"])
        try:
            active_class_one = self._add_class(connection, "active-one", 1)
            active_class_two = self._add_class(connection, "active-two", 1)
            inactive_class = self._add_class(connection, "inactive", 0)
            section_ids = []
            for class_id, section_name in (
                (active_class_one, "A"),
                (active_class_one, "B"),
                (active_class_two, "A"),
                (inactive_class, "A"),
            ):
                cursor = connection.execute(
                    "INSERT INTO sections (class_id, section_name) VALUES (?, ?)",
                    (class_id, section_name),
                )
                section_ids.append(cursor.lastrowid)
            connection.executemany(
                "INSERT INTO subjects (subject_name) VALUES (?)",
                [("Mathematics",), ("Science",)],
            )
            profile_ids = []
            for index, (user_id, section_id) in enumerate(
                zip(student_ids, section_ids[:2])
            ):
                cursor = connection.execute(
                    """
                    INSERT INTO student_profiles (user_id, grade, section_id)
                    VALUES (?, ?, ?)
                    """,
                    (user_id, "9", section_id),
                )
                profile_ids.append(cursor.lastrowid)
                connection.execute(
                    """
                    INSERT INTO attendance
                        (student_id, section_id, attendance_date, status, recorded_by)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        profile_ids[index],
                        section_id,
                        f"2025-01-0{index + 1}",
                        ("present", "late")[index],
                        admin_id,
                    ),
                )
            connection.commit()
        finally:
            connection.close()

        self._authenticate(self.client, admin_id)
        response = self.client.get("/admin/dashboard")

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        for expected in (
            r'data-stat="students".*?data-stat-value>2</span>',
            r'data-stat="teachers".*?data-stat-value>1</span>',
            r'data-stat="administrators".*?data-stat-value>1</span>',
            r'data-stat="active_classes".*?data-stat-value>2</span>',
            r'data-stat="sections".*?data-stat-value>4</span>',
            r'data-stat="subjects".*?data-stat-value>2</span>',
            r'data-stat="attendance_records".*?data-stat-value>2</span>',
        ):
            self.assertRegex(page, re.compile(expected, re.DOTALL))
        self.assertEqual(page.count(">1 (50.0%)</span>"), 2)

    def test_empty_database_renders_zero_counts_and_clean_empty_states(self):
        with self.app.app_context():
            empty_data = get_admin_dashboard_data()
        self.assertTrue(all(value == 0 for value in empty_data["stats"].values()))
        self.assertEqual(empty_data["activities"], [])

        admin_id = self._create_user("admin")
        self._authenticate(self.client, admin_id)

        with patch("routes.auth.get_admin_dashboard_data", return_value=empty_data):
            response = self.client.get("/admin/dashboard")

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("No attendance records yet.", page)
        self.assertIn("No recent system activity.", page)
        self.assertRegex(
            page,
            re.compile(r'data-stat="students".*?data-stat-value>0</span>', re.DOTALL),
        )

    def test_recent_activity_is_rendered_without_user_or_audit_details(self):
        admin_id = self._create_user("admin")
        student_id = self._create_user("student", "private.student")
        connection = connect_db(self.app.config["DATABASE_PATH"])
        try:
            class_id = self._add_class(connection, "9", 1)
            section_cursor = connection.execute(
                "INSERT INTO sections (class_id, section_name) VALUES (?, ?)",
                (class_id, "A"),
            )
            section_id = section_cursor.lastrowid
            profile_cursor = connection.execute(
                """
                INSERT INTO student_profiles (user_id, grade, section_id)
                VALUES (?, ?, ?)
                """,
                (student_id, "9", section_id),
            )
            connection.execute(
                """
                INSERT INTO attendance
                    (student_id, section_id, attendance_date, status, recorded_by)
                VALUES (?, ?, ?, ?, ?)
                """,
                (profile_cursor.lastrowid, section_id, "2025-02-01", "present", admin_id),
            )
            connection.execute(
                """
                INSERT INTO audit_logs (user_id, action, details)
                VALUES (?, ?, ?)
                """,
                (admin_id, "Updated attendance policy", "sensitive audit detail"),
            )
            connection.commit()
        finally:
            connection.close()

        self._authenticate(self.client, admin_id)
        response = self.client.get("/admin/dashboard")

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("New administrator registration", page)
        self.assertIn("New student registration", page)
        self.assertIn("Grade 9-A (present)", page)
        self.assertIn("Updated attendance policy", page)
        self.assertNotIn("private.student@example.edu.et", page)
        self.assertNotIn("sensitive audit detail", page)

    def test_navigation_targets_existing_routes_or_marks_pending_modules(self):
        admin_id = self._create_user("admin")
        self._authenticate(self.client, admin_id)
        response = self.client.get("/admin/dashboard")
        page = response.get_data(as_text=True)

        self.assertIn('href="/admin/dashboard"', page)
        self.assertIn('href="/admin/user-management"', page)
        self.assertIn('href="/admin/class-sections"', page)
        self.assertIn('href="/admin/settings"', page)
        self.assertIn('href="/admin/dashboard#attendance-overview"', page)
        self.assertEqual(page.count("#pending-modules"), 3)
        self.assertEqual(page.count(">Pending</span>"), 3)
        self.assertIn("window.esLogout();", page)

        for route in (
            "/admin/user-management",
            "/admin/class-sections",
            "/admin/settings",
        ):
            self.assertEqual(self.client.get(route).status_code, 200)

        csrf = self.client.get("/api/auth/csrf").get_json()["csrf_token"]
        logout = self.client.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(logout.status_code, 200)
        self.assertEqual(self.client.get("/admin/dashboard").status_code, 401)


if __name__ == "__main__":
    unittest.main()
