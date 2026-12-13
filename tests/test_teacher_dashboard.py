import os
import re
import tempfile
import unittest
from datetime import date
from pathlib import Path

_bootstrap_dir = tempfile.TemporaryDirectory()
os.environ["DATABASE_PATH"] = str(Path(_bootstrap_dir.name) / "bootstrap.db")

from app import create_app
from db import connect_db


class TeacherDashboardTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "teacher-dashboard-test-secret",
                "DATABASE_PATH": Path(self.temp_dir.name) / "teacher-dashboard-test.db",
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def _create_user(self, role, username):
        connection = connect_db(self.app.config["DATABASE_PATH"])
        try:
            cursor = connection.execute(
                """
                INSERT INTO users
                    (full_name, username, email, password_hash, role, is_verified)
                VALUES (?, ?, ?, ?, ?, 1)
                """,
                (
                    f"{username.title()} Example",
                    username,
                    f"{username}@example.edu.et",
                    "not-used-by-dashboard-tests",
                    role,
                ),
            )
            user_id = cursor.lastrowid
            if role == "teacher":
                connection.execute(
                    "INSERT INTO teacher_profiles (user_id, employee_id) VALUES (?, ?)",
                    (user_id, f"EMP-{user_id:04}"),
                )
            connection.commit()
            return user_id
        finally:
            connection.close()

    def _create_section(self, grade="10", section_name="A", year_name="test-year"):
        connection = connect_db(self.app.config["DATABASE_PATH"])
        try:
            year_cursor = connection.execute(
                """
                INSERT INTO academic_years
                    (name, start_date, end_date, is_active)
                VALUES (?, ?, ?, 1)
                """,
                (year_name, "2026-01-01", "2026-12-31"),
            )
            class_cursor = connection.execute(
                "INSERT INTO classes (grade, academic_year_id) VALUES (?, ?)",
                (grade, year_cursor.lastrowid),
            )
            section_cursor = connection.execute(
                """
                INSERT INTO sections (class_id, section_name, room_number)
                VALUES (?, ?, ?)
                """,
                (class_cursor.lastrowid, section_name, f"Room {section_name}"),
            )
            connection.commit()
            return section_cursor.lastrowid, year_cursor.lastrowid
        finally:
            connection.close()

    def _assign(self, teacher_user_id, section_id, subject_name):
        connection = connect_db(self.app.config["DATABASE_PATH"])
        try:
            teacher_id = connection.execute(
                "SELECT id FROM teacher_profiles WHERE user_id = ?",
                (teacher_user_id,),
            ).fetchone()["id"]
            subject_cursor = connection.execute(
                "INSERT INTO subjects (subject_name) VALUES (?)",
                (subject_name,),
            )
            connection.execute(
                """
                INSERT INTO teacher_assignments (teacher_id, section_id, subject_id)
                VALUES (?, ?, ?)
                """,
                (teacher_id, section_id, subject_cursor.lastrowid),
            )
            connection.commit()
        finally:
            connection.close()

    def _create_student(self, username, section_id=None, grade="10"):
        user_id = self._create_user("student", username)
        connection = connect_db(self.app.config["DATABASE_PATH"])
        try:
            cursor = connection.execute(
                """
                INSERT INTO student_profiles (user_id, grade, section_id)
                VALUES (?, ?, ?)
                """,
                (user_id, grade, section_id),
            )
            connection.commit()
            return cursor.lastrowid
        finally:
            connection.close()

    def _enroll(self, student_id, section_id, academic_year_id):
        connection = connect_db(self.app.config["DATABASE_PATH"])
        try:
            connection.execute(
                """
                INSERT INTO student_enrollments
                    (student_id, section_id, academic_year_id)
                VALUES (?, ?, ?)
                """,
                (student_id, section_id, academic_year_id),
            )
            connection.commit()
        finally:
            connection.close()

    def _add_attendance(self, student_id, section_id, status, *, day=None, remarks=None):
        connection = connect_db(self.app.config["DATABASE_PATH"])
        try:
            recorder = connection.execute(
                "SELECT id FROM users WHERE role = 'teacher' ORDER BY id LIMIT 1"
            ).fetchone()
            connection.execute(
                """
                INSERT INTO attendance
                    (student_id, section_id, attendance_date, status, recorded_by, remarks)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    student_id,
                    section_id,
                    (day or date.today()).isoformat(),
                    status,
                    recorder["id"],
                    remarks,
                ),
            )
            connection.commit()
        finally:
            connection.close()

    def _authenticate(self, client, user_id):
        with client.session_transaction() as session:
            session["user_id"] = user_id

    def test_role_access_and_teacher_profile_rendering(self):
        self.assertEqual(self.client.get("/teacher/dashboard").status_code, 401)

        for role in ("student", "admin"):
            client = self.app.test_client()
            self._authenticate(client, self._create_user(role, f"{role}.user"))
            self.assertEqual(client.get("/teacher/dashboard").status_code, 403)

        teacher_id = self._create_user("teacher", "teacher.profile")
        self._authenticate(self.client, teacher_id)
        response = self.client.get("/teacher/dashboard")

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("Teacher.Profile Example", page)
        self.assertIn("EMP-", page)
        self.assertNotRegex(page, re.compile(r"FDRE|certif|government seal", re.IGNORECASE))
        self.assertNotIn('href="#"', page)
        for target in ("assigned-classes", "pending-features", "recent-attendance"):
            self.assertIn(f'id="{target}"', page)
        self.assertIn('href="/teacher/dashboard"', page)
        self.assertIn("window.esLogout();", page)

    def test_dashboard_uses_only_assigned_rosters_attendance_and_requests(self):
        teacher_a = self._create_user("teacher", "teacher.a")
        teacher_b = self._create_user("teacher", "teacher.b")
        section_a, year_a = self._create_section("10", "A", "year-a")
        section_b, _ = self._create_section("11", "B", "year-b")
        self._assign(teacher_a, section_a, "Mathematics")
        self._assign(teacher_a, section_a, "Physics")
        self._assign(teacher_b, section_b, "Chemistry")

        student_a_one = self._create_student("student.a.one", section_a)
        student_a_two = self._create_student("student.a.two")
        student_b = self._create_student("student.b", section_b, grade="11")
        unrelated_student = self._create_student("student.unrelated")
        self._enroll(student_a_two, section_a, year_a)
        self._add_attendance(student_a_one, section_a, "present", remarks="On time")
        self._add_attendance(student_a_two, section_a, "absent")
        self._add_attendance(student_b, section_b, "present")
        self._add_attendance(unrelated_student, section_a, "late")

        connection = connect_db(self.app.config["DATABASE_PATH"])
        try:
            connection.execute(
                """
                INSERT INTO absence_requests
                    (student_id, reason, start_date, end_date, status)
                VALUES (?, ?, ?, ?, 'pending')
                """,
                (student_a_one, "Medical appointment", "2026-11-28", "2026-11-29"),
            )
            connection.execute(
                """
                INSERT INTO absence_requests
                    (student_id, reason, start_date, end_date, status)
                VALUES (?, ?, ?, ?, 'pending')
                """,
                (student_b, "Family matter", "2026-11-28", "2026-11-28"),
            )
            connection.commit()
        finally:
            connection.close()

        self._authenticate(self.client, teacher_a)
        response = self.client.get("/teacher/dashboard")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)

        self.assertIn("Mathematics", page)
        self.assertIn("Physics", page)
        self.assertNotIn("Chemistry", page)
        self.assertIn("Student.A.One Example", page)
        self.assertIn("Student.A.Two Example", page)
        self.assertNotIn("Student.B Example", page)
        self.assertNotIn("Student.Unrelated Example", page)
        self.assertIn("Medical appointment", page)
        self.assertNotIn("Family matter", page)
        for key, value in (
            ("assigned_students", 2),
            ("assigned_classes", 1),
            ("present_today", 1),
            ("absent_today", 1),
            ("late_today", 0),
        ):
            self.assertRegex(
                page,
                re.compile(
                    rf'data-stat="{key}"[^>]*>.*?font-display-lg text-display-lg">?{value}</div>',
                    re.DOTALL,
                ),
            )
        self.assertIn('data-stat="attendance_records_today" class="font-label-sm text-on-surface-variant">2 records today', page)
        self.assertIn("50.0%", page)
        self.assertIn("Pending Absence Requests", page)
        self.assertIn("Medical appointment", page)

    def test_empty_assignments_and_attendance_render_empty_states(self):
        teacher_id = self._create_user("teacher", "teacher.empty")
        self._authenticate(self.client, teacher_id)

        response = self.client.get("/teacher/dashboard")

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("No assigned classes", page)
        self.assertIn("No classes or sections have been assigned yet.", page)
        self.assertIn("No attendance records for your assigned sections yet.", page)
        self.assertIn("No pending absence requests.", page)
        self.assertRegex(
            page,
            re.compile(r'data-stat="assigned_students"[^>]*>.*?font-display-lg text-display-lg">0</div>', re.DOTALL),
        )
        self.assertRegex(
            page,
            re.compile(r'data-stat="present_today"[^>]*>.*?font-display-lg text-display-lg">0</span>', re.DOTALL),
        )

    def test_logout_clears_teacher_session_and_requires_csrf(self):
        teacher_id = self._create_user("teacher", "teacher.logout")
        self._authenticate(self.client, teacher_id)
        self.assertEqual(self.client.get("/teacher/dashboard").status_code, 200)

        missing_csrf = self.client.post("/api/auth/logout")
        self.assertEqual(missing_csrf.status_code, 400)

        csrf_token = self.client.get("/api/auth/csrf").get_json()["csrf_token"]
        response = self.client.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": csrf_token},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/teacher/dashboard").status_code, 401)


if __name__ == "__main__":
    unittest.main()
