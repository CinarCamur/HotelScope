"""Create the HotelScope v1.2 application schema and lookup data."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "a137d82f0c49"
down_revision = None
branch_labels = None
depends_on = None


# Shared types have an explicit lifecycle independent of individual tables.
ANALYSIS_LAYER = pg.ENUM(
    "DECISIONS_API", "REASONING_MODEL",
    name="analysis_layer", create_type=False,
)
ANALYSIS_STATUS = pg.ENUM(
    "PENDING", "PROCESSING", "COMPLETED", "FAILED", "NEEDS_REVIEW",
    name="analysis_status", create_type=False,
)
COMPLAINT_EVENT_TYPE = pg.ENUM(
    "STATUS", "ASSIGNMENT", "CORRECTION", "DELETED", "RESTORED",
    name="complaint_event_type", create_type=False,
)
COMPLAINT_STATUS = pg.ENUM(
    "OPEN", "IN_PROGRESS", "RESOLVED", "REOPENED", "CANCELLED",
    name="complaint_status", create_type=False,
)
FEEDBACK_TYPE = pg.ENUM(
    "CORRECT", "WRONG_DEPARTMENT", "WRONG_SEVERITY", "MISSED_COMPLAINT", "FALSE_POSITIVE",
    "INCORRECT_SPLIT",
    name="feedback_type", create_type=False,
)
ISSUE_DISPOSITION = pg.ENUM(
    "PENDING", "CREATED", "MATCHED", "REJECTED",
    name="issue_disposition", create_type=False,
)
MANUAL_DECISION = pg.ENUM(
    "NO_COMPLAINT", "COMPLAINTS_CONFIRMED",
    name="manual_decision", create_type=False,
)
SEVERITY_LEVEL = pg.ENUM(
    "LOW", "MEDIUM", "HIGH", "CRITICAL",
    name="severity_level", create_type=False,
)
STEP_STATUS = pg.ENUM(
    "PROCESSING", "COMPLETED", "FAILED",
    name="step_status", create_type=False,
)
TRIGGER_TYPE = pg.ENUM(
    "AUTOMATIC", "MANUAL", "RETRY",
    name="trigger_type", create_type=False,
)

ENUMS = (
    ANALYSIS_LAYER,
    ANALYSIS_STATUS,
    COMPLAINT_EVENT_TYPE,
    COMPLAINT_STATUS,
    FEEDBACK_TYPE,
    ISSUE_DISPOSITION,
    MANUAL_DECISION,
    SEVERITY_LEVEL,
    STEP_STATUS,
    TRIGGER_TYPE,
)


def _require_migrator() -> None:
    # Unqualified DDL must target the provisioned schema under its DDL login.
    op.execute("""
        DO $guard$
        BEGIN
            IF current_user <> 'hotelscope_migrator'
               OR current_schema() IS DISTINCT FROM 'public' THEN
                RAISE EXCEPTION 'Expected hotelscope_migrator in the public schema';
            END IF;
        END;
        $guard$
    """)


def upgrade() -> None:
    _require_migrator()
    for enum in ENUMS:
        enum.create(op.get_bind(), checkfirst=False)

    op.create_table(
        "users",
        sa.Column("id", pg.UUID(), nullable=False),
        sa.Column("first_name", sa.String(100), nullable=False),
        sa.Column("last_name", sa.String(100), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("last_login_at", pg.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("created_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("deleted_at", pg.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("deleted_by", pg.UUID(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.ForeignKeyConstraint(
            ["deleted_by"],
            ["users.id"],
            name=op.f("fk_users_deleted_by"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.CheckConstraint(
            "deleted_at IS NULL OR NOT is_active",
            name=op.f("ck_users_deleted_inactive"),
        ),
        sa.CheckConstraint(
            "(deleted_at IS NULL) = (deleted_by IS NULL)",
            name=op.f("ck_users_deletion"),
        ),
        sa.CheckConstraint(
            "email <> '' AND email !~ '[[:space:]]'",
            name=op.f("ck_users_email_format"),
        ),
        sa.CheckConstraint(
            "first_name ~ '[^[:space:]]'",
            name=op.f("ck_users_first_name_nonblank"),
        ),
        sa.CheckConstraint(
            "last_name ~ '[^[:space:]]'",
            name=op.f("ck_users_last_name_nonblank"),
        ),
        sa.CheckConstraint(
            "password_hash ~ '[^[:space:]]'",
            name=op.f("ck_users_password_hash_nonblank"),
        ),
        sa.CheckConstraint(
            "updated_at >= created_at",
            name=op.f("ck_users_timestamps"),
        ),
    )
    op.create_index("uq_users_email_ci", "users", [sa.text("lower(email)")], unique=True)

    op.create_table(
        "hotels",
        sa.Column("id", pg.UUID(), nullable=False),
        sa.Column("name", sa.String(150), nullable=False),
        sa.Column("country_code", sa.CHAR(2), nullable=False),
        sa.Column("city", sa.String(100), nullable=False),
        sa.Column("address", sa.Text(), nullable=True),
        sa.Column("timezone", sa.String(64), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("deleted_at", pg.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("deleted_by", pg.UUID(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_hotels")),
        sa.ForeignKeyConstraint(
            ["deleted_by"],
            ["users.id"],
            name=op.f("fk_hotels_deleted_by"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.CheckConstraint(
            "city ~ '[^[:space:]]'",
            name=op.f("ck_hotels_city_nonblank"),
        ),
        sa.CheckConstraint(
            "country_code ~ '^[A-Z]{2}$'",
            name=op.f("ck_hotels_country_code"),
        ),
        sa.CheckConstraint(
            "deleted_at IS NULL OR NOT is_active",
            name=op.f("ck_hotels_deleted_inactive"),
        ),
        sa.CheckConstraint(
            "(deleted_at IS NULL) = (deleted_by IS NULL)",
            name=op.f("ck_hotels_deletion"),
        ),
        sa.CheckConstraint(
            "name ~ '[^[:space:]]'",
            name=op.f("ck_hotels_name_nonblank"),
        ),
        sa.CheckConstraint(
            "updated_at >= created_at",
            name=op.f("ck_hotels_timestamps"),
        ),
        sa.CheckConstraint(
            "timezone ~ '[^[:space:]]'",
            name=op.f("ck_hotels_timezone_nonblank"),
        ),
    )

    op.create_table(
        "roles",
        sa.Column("id", pg.UUID(), nullable=False),
        sa.Column("code", sa.String(50), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "created_at", pg.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_roles")),
        sa.UniqueConstraint(
            "code",
            name=op.f("uq_roles_code"),
        ),
        sa.CheckConstraint(
            "code = upper(code) AND code !~ '^[[:space:]]|[[:space:]]$' AND code <> ''",
            name=op.f("ck_roles_code_format"),
        ),
        sa.CheckConstraint(
            "name ~ '[^[:space:]]'",
            name=op.f("ck_roles_name_nonblank"),
        ),
    )

    op.create_table(
        "review_sources",
        sa.Column("id", pg.UUID(), nullable=False),
        sa.Column("code", sa.String(50), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_review_sources")),
        sa.UniqueConstraint(
            "code",
            name=op.f("uq_review_sources_code"),
        ),
        sa.CheckConstraint(
            "code = upper(code) AND code !~ '^[[:space:]]|[[:space:]]$' AND code <> ''",
            name=op.f("ck_review_sources_code_format"),
        ),
        sa.CheckConstraint(
            "name ~ '[^[:space:]]'",
            name=op.f("ck_review_sources_name_nonblank"),
        ),
        sa.CheckConstraint(
            "updated_at >= created_at",
            name=op.f("ck_review_sources_timestamps"),
        ),
    )

    op.create_table(
        "departments",
        sa.Column("id", pg.UUID(), nullable=False),
        sa.Column("hotel_id", pg.UUID(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("code", sa.String(50), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("deleted_at", pg.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("deleted_by", pg.UUID(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_departments")),
        sa.UniqueConstraint(
            "hotel_id", "code",
            name=op.f("uq_departments_hotel_id_code"),
        ),
        sa.UniqueConstraint(
            "hotel_id", "id",
            name=op.f("uq_departments_hotel_id_id"),
        ),
        sa.ForeignKeyConstraint(
            ["deleted_by"],
            ["users.id"],
            name=op.f("fk_departments_deleted_by"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotels.id"],
            name=op.f("fk_departments_hotel_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.CheckConstraint(
            "code = upper(code) AND code !~ '^[[:space:]]|[[:space:]]$' AND code <> ''",
            name=op.f("ck_departments_code_format"),
        ),
        sa.CheckConstraint(
            "deleted_at IS NULL OR NOT is_active",
            name=op.f("ck_departments_deleted_inactive"),
        ),
        sa.CheckConstraint(
            "(deleted_at IS NULL) = (deleted_by IS NULL)",
            name=op.f("ck_departments_deletion"),
        ),
        sa.CheckConstraint(
            "name ~ '[^[:space:]]'",
            name=op.f("ck_departments_name_nonblank"),
        ),
        sa.CheckConstraint(
            "updated_at >= created_at",
            name=op.f("ck_departments_timestamps"),
        ),
    )

    op.create_table(
        "hotel_memberships",
        sa.Column("id", pg.UUID(), nullable=False),
        sa.Column("hotel_id", pg.UUID(), nullable=False),
        sa.Column("user_id", pg.UUID(), nullable=False),
        sa.Column("role_id", pg.UUID(), nullable=False),
        sa.Column("department_id", pg.UUID(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("joined_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("deactivated_at", pg.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("created_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_hotel_memberships")),
        sa.UniqueConstraint(
            "hotel_id", "department_id", "id",
            name=op.f("uq_hotel_memberships_hotel_id_department_id_id"),
        ),
        sa.UniqueConstraint(
            "hotel_id", "id",
            name=op.f("uq_hotel_memberships_hotel_id_id"),
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "department_id"],
            ["departments.hotel_id", "departments.id"],
            name=op.f("fk_hotel_memberships_department_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotels.id"],
            name=op.f("fk_hotel_memberships_hotel_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["role_id"],
            ["roles.id"],
            name=op.f("fk_hotel_memberships_role_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_hotel_memberships_user_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.CheckConstraint(
            "is_active = (deactivated_at IS NULL)",
            name=op.f("ck_hotel_memberships_active_state"),
        ),
        sa.CheckConstraint(
            "deactivated_at IS NULL OR deactivated_at >= joined_at",
            name=op.f("ck_hotel_memberships_dates"),
        ),
        sa.CheckConstraint(
            "updated_at >= created_at",
            name=op.f("ck_hotel_memberships_timestamps"),
        ),
    )
    op.create_index(
        "uq_membership_active", "hotel_memberships", ["user_id", "hotel_id"], unique=True,
        postgresql_where=sa.text("is_active"),
    )

    op.create_table(
        "complaint_categories",
        sa.Column("id", pg.UUID(), nullable=False),
        sa.Column("hotel_id", pg.UUID(), nullable=False),
        sa.Column("department_id", pg.UUID(), nullable=False),
        sa.Column("code", sa.String(50), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_complaint_categories")),
        sa.UniqueConstraint(
            "hotel_id", "department_id", "code",
            name=op.f("uq_complaint_categories_hotel_id_department_id_code"),
        ),
        sa.UniqueConstraint(
            "hotel_id", "department_id", "id",
            name=op.f("uq_complaint_categories_hotel_id_department_id_id"),
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "department_id"],
            ["departments.hotel_id", "departments.id"],
            name=op.f("fk_complaint_categories_department_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotels.id"],
            name=op.f("fk_complaint_categories_hotel_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.CheckConstraint(
            "code = upper(code) AND code !~ '^[[:space:]]|[[:space:]]$' AND code <> ''",
            name=op.f("ck_complaint_categories_code_format"),
        ),
        sa.CheckConstraint(
            "name ~ '[^[:space:]]'",
            name=op.f("ck_complaint_categories_name_nonblank"),
        ),
        sa.CheckConstraint(
            "updated_at >= created_at",
            name=op.f("ck_complaint_categories_timestamps"),
        ),
    )

    op.create_table(
        "sla_policies",
        sa.Column("id", pg.UUID(), nullable=False),
        sa.Column("hotel_id", pg.UUID(), nullable=False),
        sa.Column("severity", SEVERITY_LEVEL, nullable=False),
        sa.Column("response_time_minutes", sa.Integer(), nullable=False),
        sa.Column("resolution_time_minutes", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sla_policies")),
        sa.UniqueConstraint(
            "hotel_id", "severity", "id",
            name=op.f("uq_sla_policies_hotel_id_severity_id"),
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotels.id"],
            name=op.f("fk_sla_policies_hotel_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.CheckConstraint(
            "response_time_minutes > 0 AND resolution_time_minutes >= response_time_minutes",
            name=op.f("ck_sla_policies_limits"),
        ),
        sa.CheckConstraint(
            "updated_at >= created_at",
            name=op.f("ck_sla_policies_timestamps"),
        ),
    )
    op.create_index(
        "uq_policy_active", "sla_policies", ["hotel_id", "severity"], unique=True,
        postgresql_where=sa.text("is_active"),
    )

    op.create_table(
        "reviews",
        sa.Column("id", pg.UUID(), nullable=False),
        sa.Column("hotel_id", pg.UUID(), nullable=False),
        sa.Column("source_id", pg.UUID(), nullable=False),
        sa.Column("external_review_id", sa.String(255), nullable=True),
        sa.Column("idempotency_key", pg.UUID(), nullable=False),
        sa.Column("original_text", sa.Text(), nullable=False),
        sa.Column("rating", sa.Numeric(5, 2), nullable=True),
        sa.Column("rating_scale", sa.SmallInteger(), nullable=True),
        sa.Column("language_code", sa.String(35), nullable=True),
        sa.Column("analysis_status", ANALYSIS_STATUS, nullable=False, server_default="PENDING"),
        sa.Column("reviewed_at", pg.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("created_by", pg.UUID(), nullable=False),
        sa.Column("created_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("deleted_at", pg.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("deleted_by", pg.UUID(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reviews")),
        sa.UniqueConstraint(
            "hotel_id", "id",
            name=op.f("uq_reviews_hotel_id_id"),
        ),
        sa.UniqueConstraint(
            "hotel_id", "idempotency_key",
            name=op.f("uq_reviews_hotel_id_idempotency_key"),
        ),
        sa.UniqueConstraint(
            "hotel_id", "source_id", "external_review_id",
            name=op.f("uq_reviews_hotel_id_source_id_external_review_id"),
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "created_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
            name=op.f("fk_reviews_created_by"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "deleted_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
            name=op.f("fk_reviews_deleted_by"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotels.id"],
            name=op.f("fk_reviews_hotel_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["review_sources.id"],
            name=op.f("fk_reviews_source_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.CheckConstraint(
            "(deleted_at IS NULL) = (deleted_by IS NULL)",
            name=op.f("ck_reviews_deletion"),
        ),
        sa.CheckConstraint(
            "external_review_id IS NULL OR external_review_id ~ '[^[:space:]]'",
            name=op.f("ck_reviews_external_review_id_nonblank"),
        ),
        sa.CheckConstraint(
            "language_code IS NULL OR language_code ~ '[^[:space:]]'",
            name=op.f("ck_reviews_language_code_nonblank"),
        ),
        sa.CheckConstraint(
            "original_text ~ '[^[:space:]]'",
            name=op.f("ck_reviews_original_text_nonblank"),
        ),
        sa.CheckConstraint(
            "num_nonnulls(rating, rating_scale) IN (0, 2) AND (rating IS NULL OR (rating_scale "
            "BETWEEN 1 AND 999 AND rating BETWEEN 0 AND rating_scale))",
            name=op.f("ck_reviews_rating_range"),
        ),
        sa.CheckConstraint(
            "updated_at >= created_at",
            name=op.f("ck_reviews_timestamps"),
        ),
    )
    op.create_index("ix_reviews_analysis_queue", "reviews", ["hotel_id", "analysis_status"])
    op.create_index("ix_reviews_recent", "reviews", ["hotel_id", sa.text("created_at DESC")])

    op.create_table(
        "analysis_runs",
        sa.Column("id", pg.UUID(), nullable=False),
        sa.Column("hotel_id", pg.UUID(), nullable=False),
        sa.Column("review_id", pg.UUID(), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("status", ANALYSIS_STATUS, nullable=False, server_default="PROCESSING"),
        sa.Column("trigger_type", TRIGGER_TYPE, nullable=False),
        sa.Column("triggered_by", pg.UUID(), nullable=True),
        sa.Column("started_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("expires_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("completed_at", pg.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(100), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("manual_decision", MANUAL_DECISION, nullable=True),
        sa.Column("reviewed_by", pg.UUID(), nullable=True),
        sa.Column("reviewed_at", pg.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("review_reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at", pg.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_analysis_runs")),
        sa.UniqueConstraint(
            "hotel_id", "review_id", "id",
            name=op.f("uq_analysis_runs_hotel_id_review_id_id"),
        ),
        sa.UniqueConstraint(
            "review_id", "attempt_number",
            name=op.f("uq_analysis_runs_review_id_attempt_number"),
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotels.id"],
            name=op.f("fk_analysis_runs_hotel_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "review_id"],
            ["reviews.hotel_id", "reviews.id"],
            name=op.f("fk_analysis_runs_review_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "reviewed_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
            name=op.f("fk_analysis_runs_reviewed_by"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "triggered_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
            name=op.f("fk_analysis_runs_triggered_by"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.CheckConstraint(
            "attempt_number > 0",
            name=op.f("ck_analysis_runs_attempt"),
        ),
        sa.CheckConstraint(
            "(status = 'PROCESSING') = (completed_at IS NULL) AND (completed_at IS NULL OR "
            "completed_at >= started_at)",
            name=op.f("ck_analysis_runs_completion"),
        ),
        sa.CheckConstraint(
            "error_code IS NULL OR error_code ~ '[^[:space:]]'",
            name=op.f("ck_analysis_runs_error_code_nonblank"),
        ),
        sa.CheckConstraint(
            "error_message IS NULL OR error_message ~ '[^[:space:]]'",
            name=op.f("ck_analysis_runs_error_message_nonblank"),
        ),
        sa.CheckConstraint(
            "expires_at > started_at",
            name=op.f("ck_analysis_runs_expiry"),
        ),
        sa.CheckConstraint(
            "(status = 'FAILED') = (error_code IS NOT NULL)",
            name=op.f("ck_analysis_runs_failure"),
        ),
        sa.CheckConstraint(
            "error_message IS NULL OR status = 'FAILED'",
            name=op.f("ck_analysis_runs_failure_message"),
        ),
        sa.CheckConstraint(
            "trigger_type <> 'MANUAL' OR triggered_by IS NOT NULL",
            name=op.f("ck_analysis_runs_initiator"),
        ),
        sa.CheckConstraint(
            "num_nonnulls(manual_decision, reviewed_by, reviewed_at, review_reason) IN (0, 4) "
            "AND (reviewed_at IS NULL OR (completed_at IS NOT NULL AND reviewed_at >= "
            "completed_at))",
            name=op.f("ck_analysis_runs_manual_decision"),
        ),
        sa.CheckConstraint(
            "review_reason IS NULL OR review_reason ~ '[^[:space:]]'",
            name=op.f("ck_analysis_runs_review_reason_nonblank"),
        ),
        sa.CheckConstraint(
            "status <> 'PENDING'",
            name=op.f("ck_analysis_runs_status"),
        ),
    )
    op.create_index(
        "ix_runs_expiry", "analysis_runs", ["expires_at"],
        postgresql_where=sa.text("status = 'PROCESSING'"),
    )
    op.create_index(
        "uq_run_active", "analysis_runs", ["review_id"], unique=True,
        postgresql_where=sa.text("status = 'PROCESSING'"),
    )

    op.create_table(
        "analysis_steps",
        sa.Column("id", pg.UUID(), nullable=False),
        sa.Column("hotel_id", pg.UUID(), nullable=False),
        sa.Column("review_id", pg.UUID(), nullable=False),
        sa.Column("analysis_run_id", pg.UUID(), nullable=False),
        sa.Column("step_number", sa.Integer(), nullable=False),
        sa.Column("layer", ANALYSIS_LAYER, nullable=False),
        sa.Column("model_name", sa.String(100), nullable=False),
        sa.Column("prompt_version", sa.String(50), nullable=False),
        sa.Column("status", STEP_STATUS, nullable=False, server_default="PROCESSING"),
        sa.Column("confidence_score", sa.Numeric(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("structured_result", pg.JSONB(none_as_null=True), nullable=True),
        sa.Column("error_code", sa.String(100), nullable=True),
        sa.Column("completed_at", pg.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "created_at", pg.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_analysis_steps")),
        sa.UniqueConstraint(
            "analysis_run_id", "step_number",
            name=op.f("uq_analysis_steps_analysis_run_id_step_number"),
        ),
        sa.UniqueConstraint(
            "hotel_id", "review_id", "id",
            name=op.f("uq_analysis_steps_hotel_id_review_id_id"),
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "review_id", "analysis_run_id"],
            ["analysis_runs.hotel_id", "analysis_runs.review_id", "analysis_runs.id"],
            name=op.f("fk_analysis_steps_analysis_run_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotels.id"],
            name=op.f("fk_analysis_steps_hotel_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "review_id"],
            ["reviews.hotel_id", "reviews.id"],
            name=op.f("fk_analysis_steps_review_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.CheckConstraint(
            "(status = 'PROCESSING') = (completed_at IS NULL) AND (completed_at IS NULL OR "
            "completed_at >= created_at)",
            name=op.f("ck_analysis_steps_completion"),
        ),
        sa.CheckConstraint(
            "confidence_score IS NULL OR (step_number = 1 AND confidence_score BETWEEN 0 AND 1)",
            name=op.f("ck_analysis_steps_confidence"),
        ),
        sa.CheckConstraint(
            "error_code IS NULL OR error_code ~ '[^[:space:]]'",
            name=op.f("ck_analysis_steps_error_code_nonblank"),
        ),
        sa.CheckConstraint(
            "(status = 'FAILED') = (error_code IS NOT NULL)",
            name=op.f("ck_analysis_steps_failure"),
        ),
        sa.CheckConstraint(
            "(step_number = 1 AND layer = 'DECISIONS_API') OR (step_number = 2 AND layer = "
            "'REASONING_MODEL')",
            name=op.f("ck_analysis_steps_layer_order"),
        ),
        sa.CheckConstraint(
            "(input_tokens IS NULL OR input_tokens >= 0) AND (output_tokens IS NULL OR "
            "output_tokens >= 0) AND (duration_ms IS NULL OR duration_ms >= 0)",
            name=op.f("ck_analysis_steps_measurements"),
        ),
        sa.CheckConstraint(
            "model_name ~ '[^[:space:]]'",
            name=op.f("ck_analysis_steps_model_name_nonblank"),
        ),
        sa.CheckConstraint(
            "prompt_version ~ '[^[:space:]]'",
            name=op.f("ck_analysis_steps_prompt_version_nonblank"),
        ),
        sa.CheckConstraint(
            "CASE WHEN status = 'COMPLETED' THEN structured_result IS NOT NULL AND "
            "jsonb_typeof(structured_result) = 'object' ELSE structured_result IS NULL END",
            name=op.f("ck_analysis_steps_result"),
        ),
    )
    op.create_index(
        "uq_step_active", "analysis_steps", ["analysis_run_id"], unique=True,
        postgresql_where=sa.text("status = 'PROCESSING'"),
    )

    op.create_table(
        "complaints",
        sa.Column("id", pg.UUID(), nullable=False),
        sa.Column("hotel_id", pg.UUID(), nullable=False),
        sa.Column("review_id", pg.UUID(), nullable=False),
        sa.Column("created_by", pg.UUID(), nullable=True),
        sa.Column("manual_request_key", pg.UUID(), nullable=True),
        sa.Column("manual_request_hash", pg.BYTEA(), nullable=True),
        sa.Column("is_intake", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("department_id", pg.UUID(), nullable=True),
        sa.Column("category_id", pg.UUID(), nullable=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("severity", SEVERITY_LEVEL, nullable=True),
        sa.Column("status", COMPLAINT_STATUS, nullable=False, server_default="OPEN"),
        sa.Column("assigned_to", pg.UUID(), nullable=True),
        sa.Column("assigned_by", pg.UUID(), nullable=True),
        sa.Column("assigned_at", pg.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("resolved_at", pg.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("resolution_note", sa.Text(), nullable=True),
        sa.Column("sla_policy_id", pg.UUID(), nullable=True),
        sa.Column("response_due_at", pg.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("first_response_at", pg.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("due_at", pg.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("created_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("deleted_at", pg.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("deleted_by", pg.UUID(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_complaints")),
        sa.UniqueConstraint(
            "hotel_id", "id",
            name=op.f("uq_complaints_hotel_id_id"),
        ),
        sa.UniqueConstraint(
            "hotel_id", "manual_request_key",
            name=op.f("uq_complaints_hotel_id_manual_request_key"),
        ),
        sa.UniqueConstraint(
            "hotel_id", "review_id", "id",
            name=op.f("uq_complaints_hotel_id_review_id_id"),
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "assigned_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
            name=op.f("fk_complaints_assigned_by"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "department_id", "assigned_to"],
            [
                "hotel_memberships.hotel_id",
                "hotel_memberships.department_id",
                "hotel_memberships.id",
            ],
            name=op.f("fk_complaints_assigned_to"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "department_id", "category_id"],
            [
                "complaint_categories.hotel_id",
                "complaint_categories.department_id",
                "complaint_categories.id",
            ],
            name=op.f("fk_complaints_category_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "created_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
            name=op.f("fk_complaints_created_by"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "deleted_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
            name=op.f("fk_complaints_deleted_by"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "department_id"],
            ["departments.hotel_id", "departments.id"],
            name=op.f("fk_complaints_department_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotels.id"],
            name=op.f("fk_complaints_hotel_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "review_id"],
            ["reviews.hotel_id", "reviews.id"],
            name=op.f("fk_complaints_review_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "severity", "sla_policy_id"],
            ["sla_policies.hotel_id", "sla_policies.severity", "sla_policies.id"],
            name=op.f("fk_complaints_sla_policy_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.CheckConstraint(
            "num_nonnulls(assigned_to, assigned_by, assigned_at) IN (0, 3)",
            name=op.f("ck_complaints_assignment"),
        ),
        sa.CheckConstraint(
            "(deleted_at IS NULL) = (deleted_by IS NULL)",
            name=op.f("ck_complaints_deletion"),
        ),
        sa.CheckConstraint(
            "department_id IS NOT NULL OR (assigned_to IS NULL AND category_id IS NULL)",
            name=op.f("ck_complaints_department_required"),
        ),
        sa.CheckConstraint(
            "description ~ '[^[:space:]]'",
            name=op.f("ck_complaints_description_nonblank"),
        ),
        sa.CheckConstraint(
            "(assigned_at IS NULL OR assigned_at >= created_at) AND (first_response_at IS NULL "
            "OR first_response_at >= created_at) AND (resolved_at IS NULL OR resolved_at >= "
            "created_at)",
            name=op.f("ck_complaints_event_times"),
        ),
        sa.CheckConstraint(
            "num_nonnulls(created_by, manual_request_key, manual_request_hash) IN (0, 3) AND "
            "(manual_request_hash IS NULL OR octet_length(manual_request_hash) = 32) AND (NOT "
            "is_intake OR created_by IS NOT NULL)",
            name=op.f("ck_complaints_manual_request"),
        ),
        sa.CheckConstraint(
            "(status = 'RESOLVED') = (resolved_at IS NOT NULL) AND (resolution_note IS NULL OR "
            "status = 'RESOLVED')",
            name=op.f("ck_complaints_resolution"),
        ),
        sa.CheckConstraint(
            "resolution_note IS NULL OR resolution_note ~ '[^[:space:]]'",
            name=op.f("ck_complaints_resolution_note_nonblank"),
        ),
        sa.CheckConstraint(
            "num_nonnulls(sla_policy_id, response_due_at, due_at) IN (0, 3) AND (sla_policy_id "
            "IS NULL OR (severity IS NOT NULL AND created_at < response_due_at AND "
            "response_due_at <= due_at))",
            name=op.f("ck_complaints_sla"),
        ),
        sa.CheckConstraint(
            "updated_at >= created_at",
            name=op.f("ck_complaints_timestamps"),
        ),
        sa.CheckConstraint(
            "title ~ '[^[:space:]]'",
            name=op.f("ck_complaints_title_nonblank"),
        ),
    )
    op.create_index("ix_complaints_assignee_status", "complaints", ["assigned_to", "status"])
    op.create_index("ix_complaints_department_status", "complaints", ["department_id", "status"])
    op.create_index("ix_complaints_due", "complaints", ["hotel_id", "due_at"])
    op.create_index("ix_complaints_hotel_status", "complaints", ["hotel_id", "status"])
    op.create_index("ix_complaints_review", "complaints", ["review_id"])

    op.create_table(
        "complaint_history",
        sa.Column("id", pg.UUID(), nullable=False),
        sa.Column("hotel_id", pg.UUID(), nullable=False),
        sa.Column("complaint_id", pg.UUID(), nullable=False),
        sa.Column("event_number", sa.Integer(), nullable=False),
        sa.Column("event_type", COMPLAINT_EVENT_TYPE, nullable=False),
        sa.Column("previous_status", COMPLAINT_STATUS, nullable=True),
        sa.Column("new_status", COMPLAINT_STATUS, nullable=True),
        sa.Column("resolution_note", sa.Text(), nullable=True),
        sa.Column("previous_values", pg.JSONB(none_as_null=True), nullable=True),
        sa.Column("new_values", pg.JSONB(none_as_null=True), nullable=True),
        sa.Column("changed_by", pg.UUID(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at", pg.TIMESTAMP(timezone=True), nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_complaint_history")),
        sa.UniqueConstraint(
            "complaint_id", "event_number",
            name=op.f("uq_complaint_history_complaint_id_event_number"),
        ),
        sa.UniqueConstraint(
            "hotel_id", "id",
            name=op.f("uq_complaint_history_hotel_id_id"),
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "changed_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
            name=op.f("fk_complaint_history_changed_by"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "complaint_id"],
            ["complaints.hotel_id", "complaints.id"],
            name=op.f("fk_complaint_history_complaint_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotels.id"],
            name=op.f("fk_complaint_history_hotel_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.CheckConstraint(
            "changed_by IS NOT NULL OR event_number = 1 OR (event_type = 'ASSIGNMENT' AND "
            "event_number = 2)",
            name=op.f("ck_complaint_history_actor"),
        ),
        sa.CheckConstraint(
            "CASE WHEN event_type = 'CORRECTION' THEN previous_values IS NOT NULL AND new_values "
            "IS NOT NULL AND jsonb_typeof(previous_values) = 'object' AND "
            "jsonb_typeof(new_values) = 'object' AND previous_values <> '{}'::jsonb AND "
            "new_values <> '{}'::jsonb AND previous_values <> new_values ELSE previous_values IS "
            "NULL AND new_values IS NULL END",
            name=op.f("ck_complaint_history_correction"),
        ),
        sa.CheckConstraint(
            "reason IS NULL OR reason ~ '[^[:space:]]'",
            name=op.f("ck_complaint_history_reason_nonblank"),
        ),
        sa.CheckConstraint(
            "reason IS NOT NULL OR (event_type = 'STATUS' AND new_status <> 'CANCELLED')",
            name=op.f("ck_complaint_history_reason_required"),
        ),
        sa.CheckConstraint(
            "resolution_note IS NULL OR (event_type = 'STATUS' AND new_status = 'RESOLVED')",
            name=op.f("ck_complaint_history_resolution_note"),
        ),
        sa.CheckConstraint(
            "resolution_note IS NULL OR resolution_note ~ '[^[:space:]]'",
            name=op.f("ck_complaint_history_resolution_note_nonblank"),
        ),
        sa.CheckConstraint(
            "event_number > 0",
            name=op.f("ck_complaint_history_sequence"),
        ),
        sa.CheckConstraint(
            "CASE WHEN event_number = 1 THEN "
            "event_type = 'STATUS' AND previous_status IS NULL "
            "AND new_status IS NOT NULL AND new_status = 'OPEN' "
            "WHEN event_type = 'STATUS' THEN "
            "previous_status IS NOT NULL AND new_status IS NOT NULL AND ("
            "  (previous_status = 'OPEN' AND new_status IN ('IN_PROGRESS', 'CANCELLED')) "
            "  OR (previous_status = 'IN_PROGRESS' AND new_status IN ('RESOLVED', 'CANCELLED')) "
            "  OR (previous_status = 'RESOLVED' AND new_status = 'REOPENED') "
            "  OR (previous_status = 'REOPENED' AND new_status IN ('IN_PROGRESS', 'CANCELLED'))"
            ") ELSE previous_status IS NULL AND new_status IS NULL END",
            name=op.f("ck_complaint_history_transition"),
        ),
    )

    op.create_table(
        "complaint_assignment_history",
        sa.Column("id", pg.UUID(), nullable=False),
        sa.Column("hotel_id", pg.UUID(), nullable=False),
        sa.Column("previous_department_id", pg.UUID(), nullable=True),
        sa.Column("new_department_id", pg.UUID(), nullable=True),
        sa.Column("previous_assignee_id", pg.UUID(), nullable=True),
        sa.Column("new_assignee_id", pg.UUID(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_complaint_assignment_history")),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotels.id"],
            name=op.f("fk_complaint_assignment_history_hotel_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "id"],
            ["complaint_history.hotel_id", "complaint_history.id"],
            name=op.f("fk_complaint_assignment_history_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "new_department_id", "new_assignee_id"],
            [
                "hotel_memberships.hotel_id",
                "hotel_memberships.department_id",
                "hotel_memberships.id",
            ],
            name=op.f("fk_complaint_assignment_history_new_assignee_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "new_department_id"],
            ["departments.hotel_id", "departments.id"],
            name=op.f("fk_complaint_assignment_history_new_department_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "previous_department_id", "previous_assignee_id"],
            [
                "hotel_memberships.hotel_id",
                "hotel_memberships.department_id",
                "hotel_memberships.id",
            ],
            name=op.f("fk_complaint_assignment_history_previous_assignee_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "previous_department_id"],
            ["departments.hotel_id", "departments.id"],
            name=op.f("fk_complaint_assignment_history_previous_department_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.CheckConstraint(
            "new_assignee_id IS NULL OR new_department_id IS NOT NULL",
            name=op.f("ck_complaint_assignment_history_new_department"),
        ),
        sa.CheckConstraint(
            "ROW(previous_department_id, previous_assignee_id) IS DISTINCT FROM "
            "ROW(new_department_id, new_assignee_id)",
            name=op.f("ck_complaint_assignment_history_pair_changed"),
        ),
        sa.CheckConstraint(
            "previous_assignee_id IS NULL OR previous_department_id IS NOT NULL",
            name=op.f("ck_complaint_assignment_history_previous_department"),
        ),
    )

    op.create_table(
        "complaint_comments",
        sa.Column("id", pg.UUID(), nullable=False),
        sa.Column("hotel_id", pg.UUID(), nullable=False),
        sa.Column("complaint_id", pg.UUID(), nullable=False),
        sa.Column("author_id", pg.UUID(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", pg.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("deleted_at", pg.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("deleted_by", pg.UUID(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_complaint_comments")),
        sa.ForeignKeyConstraint(
            ["hotel_id", "author_id"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
            name=op.f("fk_complaint_comments_author_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "complaint_id"],
            ["complaints.hotel_id", "complaints.id"],
            name=op.f("fk_complaint_comments_complaint_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "deleted_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
            name=op.f("fk_complaint_comments_deleted_by"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotels.id"],
            name=op.f("fk_complaint_comments_hotel_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.CheckConstraint(
            "content ~ '[^[:space:]]'",
            name=op.f("ck_complaint_comments_content_nonblank"),
        ),
        sa.CheckConstraint(
            "(deleted_at IS NULL) = (deleted_by IS NULL)",
            name=op.f("ck_complaint_comments_deletion"),
        ),
        sa.CheckConstraint(
            "updated_at >= created_at",
            name=op.f("ck_complaint_comments_timestamps"),
        ),
    )
    op.create_index(
        "ix_complaint_comments_timeline", "complaint_comments", ["complaint_id", "created_at", "id"],
    )

    op.create_table(
        "analysis_issues",
        sa.Column("id", pg.UUID(), nullable=False),
        sa.Column("hotel_id", pg.UUID(), nullable=False),
        sa.Column("review_id", pg.UUID(), nullable=False),
        sa.Column("analysis_step_id", pg.UUID(), nullable=False),
        sa.Column("issue_key", sa.String(100), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("predicted_department_id", pg.UUID(), nullable=True),
        sa.Column("predicted_severity", SEVERITY_LEVEL, nullable=True),
        sa.Column("disposition", ISSUE_DISPOSITION, nullable=False, server_default="PENDING"),
        sa.Column("complaint_id", pg.UUID(), nullable=True),
        sa.Column("decided_by", pg.UUID(), nullable=True),
        sa.Column("decided_at", pg.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at", pg.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_analysis_issues")),
        sa.UniqueConstraint(
            "analysis_step_id", "issue_key",
            name=op.f("uq_analysis_issues_analysis_step_id_issue_key"),
        ),
        sa.UniqueConstraint(
            "hotel_id", "review_id", "analysis_step_id", "id",
            name=op.f("uq_analysis_issues_hotel_id_review_id_analysis_step_id_id"),
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "review_id", "analysis_step_id"],
            ["analysis_steps.hotel_id", "analysis_steps.review_id", "analysis_steps.id"],
            name=op.f("fk_analysis_issues_analysis_step_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "review_id", "complaint_id"],
            ["complaints.hotel_id", "complaints.review_id", "complaints.id"],
            name=op.f("fk_analysis_issues_complaint_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "decided_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
            name=op.f("fk_analysis_issues_decided_by"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotels.id"],
            name=op.f("fk_analysis_issues_hotel_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "predicted_department_id"],
            ["departments.hotel_id", "departments.id"],
            name=op.f("fk_analysis_issues_predicted_department_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "review_id"],
            ["reviews.hotel_id", "reviews.id"],
            name=op.f("fk_analysis_issues_review_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.CheckConstraint(
            "(decided_by IS NULL) = (reason IS NULL) AND (  (disposition = 'PENDING' AND "
            "decided_by IS NULL)   OR (disposition IN ('MATCHED', 'REJECTED') AND decided_by IS "
            "NOT NULL)   OR (disposition = 'CREATED' AND (decided_by IS NOT NULL       OR "
            "(predicted_department_id IS NOT NULL AND predicted_severity IS NOT NULL))))",
            name=op.f("ck_analysis_issues_decision"),
        ),
        sa.CheckConstraint(
            "(disposition = 'PENDING') = (decided_at IS NULL) AND (decided_at IS NULL OR "
            "decided_at >= created_at)",
            name=op.f("ck_analysis_issues_decision_time"),
        ),
        sa.CheckConstraint(
            "description ~ '[^[:space:]]'",
            name=op.f("ck_analysis_issues_description_nonblank"),
        ),
        sa.CheckConstraint(
            "issue_key ~ '[^[:space:]]'",
            name=op.f("ck_analysis_issues_issue_key_nonblank"),
        ),
        sa.CheckConstraint(
            "reason IS NULL OR reason ~ '[^[:space:]]'",
            name=op.f("ck_analysis_issues_reason_nonblank"),
        ),
        sa.CheckConstraint(
            "(disposition IN ('CREATED', 'MATCHED')) = (complaint_id IS NOT NULL)",
            name=op.f("ck_analysis_issues_ticket"),
        ),
        sa.CheckConstraint(
            "title ~ '[^[:space:]]'",
            name=op.f("ck_analysis_issues_title_nonblank"),
        ),
    )
    op.create_index(
        "ix_issues_complaint", "analysis_issues", ["complaint_id"],
        postgresql_where=sa.text("complaint_id IS NOT NULL"),
    )
    op.create_index(
        "uq_issue_origin", "analysis_issues", ["complaint_id"], unique=True,
        postgresql_where=sa.text("disposition = 'CREATED'"),
    )

    op.create_table(
        "ai_feedback",
        sa.Column("id", pg.UUID(), nullable=False),
        sa.Column("hotel_id", pg.UUID(), nullable=False),
        sa.Column("review_id", pg.UUID(), nullable=False),
        sa.Column("analysis_step_id", pg.UUID(), nullable=False),
        sa.Column("analysis_issue_id", pg.UUID(), nullable=True),
        sa.Column("complaint_id", pg.UUID(), nullable=True),
        sa.Column("reviewed_by", pg.UUID(), nullable=False),
        sa.Column("feedback_type", FEEDBACK_TYPE, nullable=False),
        sa.Column("corrected_department_id", pg.UUID(), nullable=True),
        sa.Column("corrected_severity", SEVERITY_LEVEL, nullable=True),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column(
            "created_at", pg.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_feedback")),
        sa.ForeignKeyConstraint(
            ["hotel_id", "review_id", "analysis_step_id", "analysis_issue_id"],
            [
                "analysis_issues.hotel_id",
                "analysis_issues.review_id",
                "analysis_issues.analysis_step_id",
                "analysis_issues.id",
            ],
            name=op.f("fk_ai_feedback_analysis_issue_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "review_id", "analysis_step_id"],
            ["analysis_steps.hotel_id", "analysis_steps.review_id", "analysis_steps.id"],
            name=op.f("fk_ai_feedback_analysis_step_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "review_id", "complaint_id"],
            ["complaints.hotel_id", "complaints.review_id", "complaints.id"],
            name=op.f("fk_ai_feedback_complaint_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "corrected_department_id"],
            ["departments.hotel_id", "departments.id"],
            name=op.f("fk_ai_feedback_corrected_department_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id"],
            ["hotels.id"],
            name=op.f("fk_ai_feedback_hotel_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "review_id"],
            ["reviews.hotel_id", "reviews.id"],
            name=op.f("fk_ai_feedback_review_id"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["hotel_id", "reviewed_by"],
            ["hotel_memberships.hotel_id", "hotel_memberships.id"],
            name=op.f("fk_ai_feedback_reviewed_by"),
            ondelete="RESTRICT", onupdate="NO ACTION",
        ),
        sa.CheckConstraint(
            "comment IS NULL OR comment ~ '[^[:space:]]'",
            name=op.f("ck_ai_feedback_comment_nonblank"),
        ),
        sa.CheckConstraint(
            "feedback_type = 'MISSED_COMPLAINT' OR (  (feedback_type = 'WRONG_DEPARTMENT') = "
            "(corrected_department_id IS NOT NULL)   AND (feedback_type = 'WRONG_SEVERITY') = "
            "(corrected_severity IS NOT NULL))",
            name=op.f("ck_ai_feedback_corrections"),
        ),
        sa.CheckConstraint(
            "CASE WHEN feedback_type = 'MISSED_COMPLAINT' THEN analysis_issue_id IS NULL WHEN "
            "feedback_type IN ('WRONG_DEPARTMENT', 'WRONG_SEVERITY', 'FALSE_POSITIVE') THEN "
            "analysis_issue_id IS NOT NULL ELSE true END",
            name=op.f("ck_ai_feedback_target"),
        ),
    )
    op.create_index("ix_feedback_step", "ai_feedback", ["analysis_step_id"])

    _seed_lookups()
    _grant_access()


def _seed_lookups() -> None:
    # Fixed UUIDv4 values keep offline scripts and fresh installs consistent.
    op.execute("""
        INSERT INTO roles (id, code, name) VALUES
            ('eececb4f-1994-401e-83ea-81d0fc6ff531', 'HOTEL_MANAGER', 'Hotel Manager'),
            ('9d2c0784-eeff-4bb4-92e6-52456c7921d6', 'DEPARTMENT_MANAGER', 'Department Manager'),
            ('e9016493-917a-494c-8237-e30ec09e9810', 'STAFF', 'Staff'),
            ('f0f273bc-e8e7-4fd2-9260-4acf1280ffe7', 'RECEPTIONIST', 'Receptionist')
    """)
    op.execute("""
        WITH stamp AS MATERIALIZED (SELECT clock_timestamp() AS instant)
        INSERT INTO review_sources (id, code, name, created_at, updated_at)
        SELECT source.id, source.code, source.name, stamp.instant, stamp.instant
        FROM (VALUES
            ('3b491770-76b6-4480-a2ce-d89d55df4607'::uuid, 'GOOGLE', 'Google'),
            ('118fcfd8-df91-4ecb-bc72-a8be5ddb3048'::uuid, 'BOOKING', 'Booking.com'),
            ('59fe84b2-7abd-4df1-a866-2712b414fd93'::uuid, 'TRIPADVISOR', 'Tripadvisor'),
            ('7ea6214c-6c20-4b53-9768-5c4081a3e88a'::uuid, 'EXPEDIA', 'Expedia'),
            ('ef259466-7dd6-42ec-ad5d-c314f918406a'::uuid, 'EMAIL', 'Email'),
            ('84f37224-5e63-446e-9353-81abe1051013'::uuid, 'IN_PERSON', 'In Person'),
            ('0db7f56e-9def-4a1d-9123-e3c3216cacfa'::uuid, 'OTHER', 'Other')
        ) AS source(id, code, name)
        CROSS JOIN stamp
    """)


def _grant_access() -> None:
    # Clear any default grants on these objects only. Provisioning owns schema
    # privileges and Alembic manages its own version table.
    op.execute("""
        REVOKE ALL ON TYPE
            analysis_layer, analysis_status, complaint_event_type, complaint_status,
            feedback_type, issue_disposition, manual_decision, severity_level,
            step_status, trigger_type
        FROM PUBLIC, hotelscope_app
    """)
    op.execute("""
        REVOKE ALL ON TABLE
            users, hotels, roles, review_sources, departments, hotel_memberships,
            complaint_categories, sla_policies, reviews, analysis_runs, analysis_steps,
            complaints, complaint_history, complaint_assignment_history,
            complaint_comments, analysis_issues, ai_feedback
        FROM PUBLIC, hotelscope_app
    """)

    # No global account or hotel administration. Row locks require UPDATE
    # on at least one column, even for a shared hotel lock.
    op.execute("""
        GRANT SELECT (id, first_name, last_name, is_active, deleted_at),
              UPDATE (updated_at)
        ON users TO hotelscope_app
    """)
    op.execute("GRANT SELECT, UPDATE (updated_at) ON hotels TO hotelscope_app")
    op.execute("GRANT SELECT ON roles, review_sources TO hotelscope_app")
    op.execute("""
        GRANT SELECT, INSERT ON
            complaint_history, complaint_assignment_history, ai_feedback
        TO hotelscope_app
    """)

    # Only the listed fields can change after insertion. Keep codes, scope,
    # authorship, request identity, predictions and historical terms fixed.
    op.execute("""
        GRANT SELECT, INSERT, UPDATE (is_active, updated_at, deleted_at, deleted_by)
        ON departments TO hotelscope_app
    """)
    op.execute("""
        GRANT SELECT, INSERT, UPDATE (is_active, deactivated_at, updated_at)
        ON hotel_memberships TO hotelscope_app
    """)
    op.execute("""
        GRANT SELECT, INSERT, UPDATE (is_active, updated_at)
        ON complaint_categories, sla_policies TO hotelscope_app
    """)
    op.execute("""
        GRANT SELECT, INSERT, UPDATE (analysis_status, updated_at, deleted_at, deleted_by)
        ON reviews TO hotelscope_app
    """)
    op.execute("""
        GRANT SELECT, INSERT, UPDATE (
            status, completed_at, error_code, error_message,
            manual_decision, reviewed_by, reviewed_at, review_reason
        ) ON analysis_runs TO hotelscope_app
    """)
    op.execute("""
        GRANT SELECT, INSERT, UPDATE (
            status, completed_at, error_code, confidence_score, input_tokens,
            output_tokens, duration_ms, structured_result
        ) ON analysis_steps TO hotelscope_app
    """)
    op.execute("""
        GRANT SELECT, INSERT, UPDATE (
            disposition, complaint_id, decided_by, decided_at, reason
        ) ON analysis_issues TO hotelscope_app
    """)
    op.execute("""
        GRANT SELECT, INSERT, UPDATE (
            department_id, category_id, title, description, severity, status,
            assigned_to, assigned_by, assigned_at, resolved_at, resolution_note,
            sla_policy_id, response_due_at, first_response_at, due_at,
            updated_at, deleted_at, deleted_by
        ) ON complaints TO hotelscope_app
    """)
    op.execute("""
        GRANT SELECT, INSERT, UPDATE (content, updated_at, deleted_at, deleted_by)
        ON complaint_comments TO hotelscope_app
    """)


def downgrade() -> None:
    _require_migrator()
    # PostgreSQL drops each table's own indexes, constraints and grants with it.
    op.drop_table("ai_feedback")
    op.drop_table("analysis_issues")
    op.drop_table("complaint_comments")
    op.drop_table("complaint_assignment_history")
    op.drop_table("complaint_history")
    op.drop_table("complaints")
    op.drop_table("analysis_steps")
    op.drop_table("analysis_runs")
    op.drop_table("reviews")
    op.drop_table("sla_policies")
    op.drop_table("complaint_categories")
    op.drop_table("hotel_memberships")
    op.drop_table("departments")
    op.drop_table("review_sources")
    op.drop_table("roles")
    op.drop_table("hotels")
    op.drop_table("users")

    for enum in reversed(ENUMS):
        enum.drop(op.get_bind(), checkfirst=False)
