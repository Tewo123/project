CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    full_name TEXT NOT NULL CHECK (length(trim(full_name)) > 0),
    full_name_amharic TEXT,
    username TEXT NOT NULL COLLATE NOCASE UNIQUE CHECK (length(trim(username)) > 0),
    email TEXT NOT NULL COLLATE NOCASE UNIQUE CHECK (length(trim(email)) > 0),
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin', 'teacher', 'student')),
    is_verified INTEGER NOT NULL DEFAULT 0 CHECK (is_verified IN (0, 1)),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS academic_years (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 0 CHECK (is_active IN (0, 1)),
    CHECK (date(start_date) IS NOT NULL),
    CHECK (date(end_date) IS NOT NULL),
    CHECK (date(end_date) > date(start_date))
);

CREATE TABLE IF NOT EXISTS classes (
    id INTEGER PRIMARY KEY,
    grade TEXT NOT NULL CHECK (length(trim(grade)) > 0),
    academic_year_id INTEGER NOT NULL REFERENCES academic_years(id) ON DELETE RESTRICT,
    capacity INTEGER NOT NULL DEFAULT 40 CHECK (capacity > 0),
    UNIQUE (grade, academic_year_id)
);

CREATE TABLE IF NOT EXISTS sections (
    id INTEGER PRIMARY KEY,
    class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE RESTRICT,
    section_name TEXT NOT NULL CHECK (length(trim(section_name)) > 0),
    room_number TEXT,
    UNIQUE (class_id, section_name)
);

CREATE TABLE IF NOT EXISTS student_profiles (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    fayda_id TEXT UNIQUE,
    grade TEXT NOT NULL CHECK (length(trim(grade)) > 0),
    section_id INTEGER REFERENCES sections(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS teacher_profiles (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    employee_id TEXT NOT NULL UNIQUE CHECK (length(trim(employee_id)) > 0)
);

CREATE TABLE IF NOT EXISTS subjects (
    id INTEGER PRIMARY KEY,
    subject_name TEXT NOT NULL UNIQUE CHECK (length(trim(subject_name)) > 0)
);

CREATE TABLE IF NOT EXISTS teacher_assignments (
    id INTEGER PRIMARY KEY,
    teacher_id INTEGER NOT NULL REFERENCES teacher_profiles(id) ON DELETE CASCADE,
    section_id INTEGER NOT NULL REFERENCES sections(id) ON DELETE RESTRICT,
    subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE RESTRICT,
    UNIQUE (teacher_id, section_id, subject_id)
);

CREATE TABLE IF NOT EXISTS student_enrollments (
    id INTEGER PRIMARY KEY,
    student_id INTEGER NOT NULL REFERENCES student_profiles(id) ON DELETE CASCADE,
    section_id INTEGER NOT NULL REFERENCES sections(id) ON DELETE RESTRICT,
    academic_year_id INTEGER NOT NULL REFERENCES academic_years(id) ON DELETE RESTRICT,
    UNIQUE (student_id, academic_year_id)
);

CREATE TABLE IF NOT EXISTS attendance (
    id INTEGER PRIMARY KEY,
    student_id INTEGER NOT NULL REFERENCES student_profiles(id) ON DELETE CASCADE,
    section_id INTEGER NOT NULL REFERENCES sections(id) ON DELETE RESTRICT,
    attendance_date TEXT NOT NULL CHECK (
        date(attendance_date) IS NOT NULL
        AND date(attendance_date) = attendance_date
    ),
    status TEXT NOT NULL CHECK (status IN ('present', 'absent', 'late', 'excused')),
    recorded_by INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    remarks TEXT,
    UNIQUE (student_id, section_id, attendance_date)
);

CREATE TABLE IF NOT EXISTS absence_requests (
    id INTEGER PRIMARY KEY,
    student_id INTEGER NOT NULL REFERENCES student_profiles(id) ON DELETE CASCADE,
    reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
    start_date TEXT NOT NULL CHECK (date(start_date) IS NOT NULL),
    end_date TEXT NOT NULL CHECK (date(end_date) IS NOT NULL),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected')),
    reviewed_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    CHECK (date(end_date) >= date(start_date))
);

CREATE TABLE IF NOT EXISTS email_verifications (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    code_hash TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    is_used INTEGER NOT NULL DEFAULT 0 CHECK (is_used IN (0, 1))
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY,
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    action TEXT NOT NULL CHECK (length(trim(action)) > 0),
    details TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_student_profiles_section
    ON student_profiles(section_id);
CREATE INDEX IF NOT EXISTS idx_teacher_assignments_section
    ON teacher_assignments(section_id);
CREATE INDEX IF NOT EXISTS idx_teacher_assignments_subject
    ON teacher_assignments(subject_id);
CREATE INDEX IF NOT EXISTS idx_student_enrollments_section_year
    ON student_enrollments(section_id, academic_year_id);
CREATE INDEX IF NOT EXISTS idx_attendance_section_date
    ON attendance(section_id, attendance_date);
CREATE INDEX IF NOT EXISTS idx_attendance_student_date
    ON attendance(student_id, attendance_date);
CREATE INDEX IF NOT EXISTS idx_absence_requests_student_status
    ON absence_requests(student_id, status);
CREATE INDEX IF NOT EXISTS idx_email_verifications_user_used
    ON email_verifications(user_id, is_used);
CREATE INDEX IF NOT EXISTS idx_audit_logs_user_created
    ON audit_logs(user_id, created_at);
