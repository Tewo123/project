from datetime import date

from db import connect_db


_PROFILE_QUERY = """
    SELECT
        users.full_name,
        users.full_name_amharic,
        users.username,
        users.email,
        teacher_profiles.id AS teacher_id,
        teacher_profiles.employee_id
    FROM users
    JOIN teacher_profiles ON teacher_profiles.user_id = users.id
    WHERE users.id = ? AND users.role = 'teacher'
"""

_TEACHER_SECTIONS_CTE = """
    WITH teacher_sections AS (
        SELECT DISTINCT
            section.id AS section_id,
            class.id AS class_id,
            class.grade,
            class.academic_year_id,
            section.section_name,
            section.room_number
        FROM teacher_assignments AS assignment
        JOIN sections AS section ON section.id = assignment.section_id
        JOIN classes AS class ON class.id = section.class_id
        WHERE assignment.teacher_id = ?
    ),
    roster AS (
        SELECT teacher_sections.section_id, student_profiles.id AS student_id
        FROM teacher_sections
        JOIN student_profiles
            ON student_profiles.section_id = teacher_sections.section_id
        UNION
        SELECT teacher_sections.section_id, enrollments.student_id
        FROM teacher_sections
        JOIN student_enrollments AS enrollments
            ON enrollments.section_id = teacher_sections.section_id
            AND enrollments.academic_year_id = teacher_sections.academic_year_id
    )
"""


def get_teacher_dashboard_data(user_id: int) -> dict[str, object]:
    connection = connect_db()
    try:
        profile_row = connection.execute(_PROFILE_QUERY, (user_id,)).fetchone()
        if profile_row is None:
            return {
                "profile": None,
                "classes": [],
                "stats": {
                    "assigned_classes": 0,
                    "assigned_students": 0,
                    "present_today": 0,
                    "absent_today": 0,
                    "excused_today": 0,
                    "late_today": 0,
                    "attendance_records_today": 0,
                    "attendance_percent_today": 0,
                    "pending_absence_requests": 0,
                },
                "recent_attendance": [],
                "absence_requests": [],
                "today": date.today(),
            }

        profile = dict(profile_row)
        teacher_id = profile["teacher_id"]
        classes = [
            dict(row)
            for row in connection.execute(
                """
                SELECT
                    section.id AS section_id,
                    class.grade,
                    section.section_name,
                    class.grade || '-' || section.section_name AS class_label,
                    section.room_number,
                    academic_year.name AS academic_year,
                    GROUP_CONCAT(DISTINCT subject.subject_name) AS subjects
                FROM teacher_assignments AS assignment
                JOIN sections AS section ON section.id = assignment.section_id
                JOIN classes AS class ON class.id = section.class_id
                JOIN academic_years AS academic_year
                    ON academic_year.id = class.academic_year_id
                JOIN subjects AS subject ON subject.id = assignment.subject_id
                WHERE assignment.teacher_id = ?
                GROUP BY section.id
                ORDER BY class.grade, section.section_name
                """,
                (teacher_id,),
            )
        ]

        roster_rows = connection.execute(
            _TEACHER_SECTIONS_CTE
            + """
            SELECT roster.section_id, COUNT(DISTINCT roster.student_id) AS student_count
            FROM roster
            GROUP BY roster.section_id
            """,
            (teacher_id,),
        ).fetchall()
        students_by_section = {
            row["section_id"]: row["student_count"] for row in roster_rows
        }
        for class_data in classes:
            class_data["student_count"] = students_by_section.get(
                class_data["section_id"], 0
            )

        total_students = connection.execute(
            _TEACHER_SECTIONS_CTE
            + "SELECT COUNT(DISTINCT student_id) AS student_count FROM roster",
            (teacher_id,),
        ).fetchone()["student_count"]

        today = date.today()
        status_rows = connection.execute(
            _TEACHER_SECTIONS_CTE
            + """
            SELECT attendance.status, COUNT(*) AS status_count
            FROM attendance
            JOIN roster
                ON roster.section_id = attendance.section_id
                AND roster.student_id = attendance.student_id
            WHERE attendance.attendance_date = ?
            GROUP BY attendance.status
            """,
            (teacher_id, today.isoformat()),
        ).fetchall()
        status_counts = {row["status"]: row["status_count"] for row in status_rows}
        attendance_records_today = sum(status_counts.values())

        recent_attendance = [
            dict(row)
            for row in connection.execute(
                _TEACHER_SECTIONS_CTE
                + """
                SELECT
                    attendance.attendance_date,
                    attendance.status,
                    attendance.remarks,
                    users.full_name AS student_name,
                    classes.grade,
                    sections.section_name
                FROM attendance
                JOIN roster
                    ON roster.section_id = attendance.section_id
                    AND roster.student_id = attendance.student_id
                JOIN student_profiles
                    ON student_profiles.id = attendance.student_id
                JOIN users ON users.id = student_profiles.user_id
                JOIN sections ON sections.id = attendance.section_id
                JOIN classes ON classes.id = sections.class_id
                ORDER BY attendance.attendance_date DESC, attendance.id DESC
                LIMIT 5
                """,
                (teacher_id,),
            )
        ]

        pending_absence_requests = connection.execute(
            _TEACHER_SECTIONS_CTE
            + """
            SELECT COUNT(*) AS request_count
            FROM absence_requests AS request
            JOIN student_profiles ON student_profiles.id = request.student_id
            WHERE request.status = 'pending'
                AND EXISTS (
                    SELECT 1
                    FROM roster
                    WHERE roster.student_id = student_profiles.id
                )
            """,
            (teacher_id,),
        ).fetchone()["request_count"]
        absence_requests = [
            dict(row)
            for row in connection.execute(
                _TEACHER_SECTIONS_CTE
                + """
                SELECT
                    request.reason,
                    request.start_date,
                    request.end_date,
                    users.full_name AS student_name
                FROM absence_requests AS request
                JOIN student_profiles ON student_profiles.id = request.student_id
                JOIN users ON users.id = student_profiles.user_id
                WHERE request.status = 'pending'
                    AND EXISTS (
                        SELECT 1
                        FROM roster
                        WHERE roster.student_id = student_profiles.id
                    )
                ORDER BY request.start_date, request.end_date, request.id
                LIMIT 5
                """,
                (teacher_id,),
            )
        ]
    finally:
        connection.close()

    return {
        "profile": profile,
        "classes": classes,
        "stats": {
            "assigned_classes": len(classes),
            "assigned_students": total_students,
            "present_today": status_counts.get("present", 0),
            "absent_today": status_counts.get("absent", 0),
            "excused_today": status_counts.get("excused", 0),
            "late_today": status_counts.get("late", 0),
            "attendance_records_today": attendance_records_today,
            "attendance_percent_today": (
                round(status_counts.get("present", 0) * 100 / attendance_records_today, 1)
                if attendance_records_today
                else 0
            ),
            "pending_absence_requests": pending_absence_requests,
        },
        "recent_attendance": recent_attendance,
        "absence_requests": absence_requests,
        "today": today,
    }
