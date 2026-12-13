from db import connect_db


_DASHBOARD_STATS_QUERY = """
    SELECT
        (SELECT COUNT(*) FROM users WHERE role = 'student') AS students,
        (SELECT COUNT(*) FROM users WHERE role = 'teacher') AS teachers,
        (SELECT COUNT(*) FROM users WHERE role = 'admin') AS administrators,
        (
            SELECT COUNT(*)
            FROM classes AS class
            JOIN academic_years AS year ON year.id = class.academic_year_id
            WHERE year.is_active = 1
        ) AS active_classes,
        (SELECT COUNT(*) FROM sections) AS sections,
        (SELECT COUNT(*) FROM subjects) AS subjects,
        (SELECT COUNT(*) FROM attendance) AS attendance_records
"""

_RECENT_ACTIVITY_QUERY = """
    WITH recent_registrations AS (
        SELECT
            'Registration' AS activity_type,
            CASE role
                WHEN 'admin' THEN 'New administrator registration'
                WHEN 'student' THEN 'New student registration'
                WHEN 'teacher' THEN 'New teacher registration'
            END AS description,
            created_at AS occurred_at
        FROM users
        WHERE role IN ('admin', 'student', 'teacher')
        ORDER BY created_at DESC
        LIMIT 10
    ),
    recent_attendance AS (
        SELECT
            'Attendance' AS activity_type,
            'Attendance recorded for Grade ' || class.grade || '-' || section.section_name
                || ' (' || attendance.status || ')' AS description,
            attendance.attendance_date || ' 00:00:00' AS occurred_at
        FROM attendance
        JOIN sections AS section ON section.id = attendance.section_id
        JOIN classes AS class ON class.id = section.class_id
        ORDER BY attendance.attendance_date DESC
        LIMIT 10
    ),
    recent_admin_actions AS (
        SELECT
            'Administrator action' AS activity_type,
            action AS description,
            created_at AS occurred_at
        FROM audit_logs
        ORDER BY created_at DESC
        LIMIT 10
    )
    SELECT activity_type, description, occurred_at FROM recent_registrations
    UNION ALL
    SELECT activity_type, description, occurred_at FROM recent_attendance
    UNION ALL
    SELECT activity_type, description, occurred_at FROM recent_admin_actions
    ORDER BY occurred_at DESC
    LIMIT 10
"""

_ATTENDANCE_STATUSES = (
    ("present", "Present"),
    ("absent", "Absent"),
    ("late", "Late"),
    ("excused", "Excused"),
)

_DASHBOARD_METRICS = (
    ("students", "Total Students", "school"),
    ("teachers", "Total Teachers", "badge"),
    ("administrators", "Total Administrators", "admin_panel_settings"),
    ("active_classes", "Active Classes", "meeting_room"),
    ("sections", "Total Sections", "view_module"),
    ("subjects", "Total Subjects", "menu_book"),
    ("attendance_records", "Attendance Records", "fact_check"),
)


def get_admin_dashboard_data() -> dict[str, object]:
    connection = connect_db()
    try:
        stats = dict(connection.execute(_DASHBOARD_STATS_QUERY).fetchone())
        status_counts = {
            row["status"]: row["count"]
            for row in connection.execute(
                "SELECT status, COUNT(*) AS count FROM attendance GROUP BY status"
            )
        }
        total_attendance = stats["attendance_records"]
        attendance_breakdown = [
            {
                "label": label,
                "count": status_counts.get(status, 0),
                "percent": (
                    round(status_counts.get(status, 0) * 100 / total_attendance, 1)
                    if total_attendance
                    else 0
                ),
            }
            for status, label in _ATTENDANCE_STATUSES
        ]
        activities = [
            dict(row)
            for row in connection.execute(_RECENT_ACTIVITY_QUERY)
        ]
    finally:
        connection.close()

    return {
        "stats": stats,
        "metrics": [
            {"key": key, "label": label, "value": stats[key], "icon": icon}
            for key, label, icon in _DASHBOARD_METRICS
        ],
        "attendance_breakdown": attendance_breakdown,
        "activities": activities,
    }
