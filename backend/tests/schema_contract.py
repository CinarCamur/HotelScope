"""PostgreSQL assertions for the isolated database suite. No connections on import."""

import sqlalchemy as sa


# Independent of both ORM immutability flags and the migration's grant statements.
USER_READ = {"id", "first_name", "last_name", "is_active", "deleted_at"}
TABLE_INSERT = {
    "departments", "hotel_memberships", "complaint_categories", "sla_policies",
    "reviews", "complaints", "complaint_assignment_history", "complaint_mentions", "notifications",
    "complaint_comments", "analysis_runs", "analysis_steps", "analysis_issues", "ai_feedback",
}
TABLE_SELECT = TABLE_INSERT | {"roles", "review_sources", "hotels", "complaint_history"}
UPDATE_COLUMNS = {
    "users": {"updated_at"},
    "hotels": {"updated_at", "working_language"},
    "departments": {"is_active", "updated_at", "deleted_at", "deleted_by"},
    "hotel_memberships": {"is_active", "deactivated_at", "updated_at"},
    "complaint_categories": {"is_active", "updated_at"},
    "sla_policies": {"is_active", "updated_at"},
    "reviews": {"analysis_status", "updated_at", "deleted_at", "deleted_by"},
    "complaints": {
        "department_id", "category_id", "title", "description", "severity", "status",
        "assigned_to", "assigned_by", "assigned_at", "resolved_at", "resolution_note",
        "sla_policy_id", "response_due_at", "first_response_at", "due_at",
        "updated_at", "deleted_at", "deleted_by", "complaint_type",
    },
    "complaint_comments": {"content", "updated_at", "deleted_at", "deleted_by", "edited_at"},
    "complaint_mentions": {"removed_at"},
    "notifications": {"read_at"},
    "analysis_runs": {
        "status", "completed_at", "error_code", "error_message",
        "manual_decision", "reviewed_by", "reviewed_at", "review_reason",
    },
    "analysis_steps": {
        "status", "completed_at", "error_code", "confidence_score",
        "input_tokens", "output_tokens", "duration_ms", "structured_result",
    },
    "analysis_issues": {"disposition", "complaint_id", "decided_by", "decided_at", "reason"},
}


def assert_privileges(case, conn, *, revision, role="hotelscope_app"):
    case.assertEqual(conn.exec_driver_sql("SELECT current_user").scalar_one(), role)
    business = role == "hotelscope_app"
    extra_tables, column_count = {
        "b83c29e41f06": (set(), 241),
        "c47f1a9e62bd": ({"auth_sessions", "auth_tokens", "auth_events"}, 270),
        "d8b74f213ea6": ({"auth_sessions", "auth_tokens", "auth_events"}, 270),
        "e2a19d3b745c": ({"auth_sessions", "auth_tokens", "auth_events"}, 270),
        "f46a7c31b902": ({"auth_sessions", "auth_tokens", "auth_events"}, 270),
        "ab62d509fc81": ({"auth_sessions", "auth_tokens", "auth_events"}, 270),
        "b71c49e60ad2": ({"auth_sessions", "auth_tokens", "auth_events"}, 271),
    }[revision]
    # Effective privileges include grants inherited from PUBLIC. A table grant
    # also applies to every column, but column grants do not imply a table grant.
    tables = conn.exec_driver_sql("""
        SELECT c.relname, p, has_table_privilege(c.oid, p),
               has_table_privilege(c.oid, p || ' WITH GRANT OPTION')
        FROM pg_class c
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE',
                                'REFERENCES','TRIGGER','MAINTAIN']) p
        WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r'
    """).all()
    case.assertEqual({row[0] for row in tables}, TABLE_SELECT | {"users", "alembic_version"} | extra_tables)
    for name, privilege, allowed, grantable in tables:
        expected = (privilege == "SELECT" and name in TABLE_SELECT
                    or privilege == "INSERT" and name in TABLE_INSERT)
        case.assertEqual((allowed, grantable), (business and expected, False), (name, privilege))

    columns = conn.exec_driver_sql("""
        SELECT c.relname, a.attname, p, has_column_privilege(c.oid, a.attnum, p),
               has_column_privilege(c.oid, a.attnum, p || ' WITH GRANT OPTION')
        FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) p
        WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r'
          AND a.attnum > 0 AND NOT a.attisdropped
    """).all()
    case.assertEqual(len(columns), (column_count + 1) * 4)  # Include alembic_version.version_num.
    for name, column, privilege, allowed, grantable in columns:
        expected = {
            "SELECT": name in TABLE_SELECT or (name == "users" and column in USER_READ),
            "INSERT": name in TABLE_INSERT or (
                name == "complaint_history" and column != "evidence_version"
            ),
            "UPDATE": column in UPDATE_COLUMNS.get(name, ()),
            "REFERENCES": False,
        }
        case.assertEqual((allowed, grantable), (business and expected[privilege], False),
                         (name, column, privilege))

    enums = conn.exec_driver_sql("""
        SELECT typname, pg_get_userbyid(typowner), has_type_privilege(oid, 'USAGE')
        FROM pg_type WHERE typnamespace = 'public'::regnamespace AND typtype = 'e'
    """).all()
    case.assertEqual(len(enums), 13)
    for name, owner, allowed in enums:
        case.assertEqual((owner, allowed), ("hotelscope_migrator", False), name)


def _expressions(conn, table, expressions):
    # Let the same PostgreSQL parser render both sides, including implicit casts,
    # BETWEEN/IN rewrites and parentheses. EXPLAIN without ANALYZE reads no rows.
    projection = ", ".join(f"({expr})" for expr in expressions)
    plan = conn.exec_driver_sql(
        f'EXPLAIN (VERBOSE, FORMAT JSON) SELECT {projection} FROM "{table}"'
    ).scalar_one()
    return plan[0]["Plan"]["Output"]


def assert_catalog(case, conn, metadata):
    inspector = sa.inspect(conn)
    ddl = conn.dialect.ddl_compiler(conn.dialect, None)
    for table in metadata.tables.values():
        name = table.name
        expected, installed = {}, {}
        for col in inspector.get_columns(name):
            key = col["name"]
            model = table.c[key]
            datatype = model.type.compile(dialect=conn.dialect)
            case.assertEqual(col["type"].compile(dialect=conn.dialect), datatype, (name, key))
            case.assertEqual("computed" in col, model.computed is not None, (name, key))
            if model.computed is not None:
                case.assertIs(col["computed"]["persisted"], True, (name, key))
                expected[key] = str(model.computed.sqltext)
                installed[key] = col["computed"]["sqltext"]
                continue
            default = ddl.get_column_default_string(model)
            case.assertEqual(col["default"] is None, default is None, (name, key))
            if default is not None:
                # A literal enum default acquires its target type during CREATE TABLE.
                expected[key] = f"CAST(({default}) AS {datatype})"
                installed[key] = f"CAST(({col['default']}) AS {datatype})"

        pk = inspector.get_pk_constraint(name)
        case.assertEqual((pk["name"], pk["constrained_columns"]),
                         (table.primary_key.name, table.primary_key.columns.keys()), name)
        case.assertEqual(
            {u["name"]: u["column_names"] for u in inspector.get_unique_constraints(name)},
            {u.name: u.columns.keys() for u in table.constraints if isinstance(u, sa.UniqueConstraint)},
            name,
        )
        foreign_keys = {fk.name: fk for fk in table.foreign_key_constraints}
        reflected = inspector.get_foreign_keys(name)
        case.assertEqual({fk["name"] for fk in reflected}, set(foreign_keys))
        for fk in reflected:
            model = foreign_keys[fk["name"]]
            case.assertEqual(fk["constrained_columns"], model.column_keys, fk["name"])
            case.assertEqual(fk["referred_table"], model.referred_table.name, fk["name"])
            case.assertEqual(fk["referred_columns"], [e.column.name for e in model.elements], fk["name"])
            options = fk["options"]
            case.assertEqual(options.get("ondelete"), "RESTRICT", fk["name"])
            case.assertEqual(options.get("onupdate", "NO ACTION"), "NO ACTION", fk["name"])

        for check in table.constraints:
            if isinstance(check, sa.CheckConstraint):
                expected[check.name] = str(check.sqltext)
        for check in inspector.get_check_constraints(name):
            installed[check["name"]] = check["sqltext"]

        indexes = {idx.name: idx for idx in table.indexes}
        for idx in inspector.get_indexes(name):
            if idx.get("duplicates_constraint"):
                continue
            key = idx["name"]
            model = indexes[key]
            case.assertEqual(idx["unique"], model.unique, key)
            case.assertEqual(idx.get("include_columns", []), [], key)
            descending = {
                "ix_reviews_recent": ["created_at"],
                "ix_notice_inbox": ["created_at", "id"],
                "ix_auth_events_subject": ["occurred_at"],
            }.get(key, [])
            case.assertEqual(idx.get("column_sorting", {}), {k: ("desc",) for k in descending}, key)
            if key == "uq_users_email_ci":
                case.assertEqual(len(idx["expressions"]), 1)
                expected["email_expression"] = "lower(email)"
                installed["email_expression"] = idx["expressions"][0]
            elif key == "ix_reviews_recent":
                # desc("created_at") is an expression, omitted from Index.columns.
                case.assertEqual(idx["column_names"], ["hotel_id", "created_at"], key)
            elif key == "ix_notice_inbox":
                case.assertEqual(idx["column_names"],
                                 ["hotel_id", "recipient_membership_id", "created_at", "id"], key)
            else:
                case.assertEqual(idx["column_names"], model.columns.keys(), key)
            predicate = model.dialect_options["postgresql"]["where"]
            if predicate is not None:
                expected[key] = str(predicate)
            actual = idx["dialect_options"].get("postgresql_where")
            if actual is not None:
                installed[key] = actual

        case.assertEqual(expected.keys(), installed.keys(), name)
        if expected:
            keys = sorted(expected)
            wanted = _expressions(conn, name, [expected[k] for k in keys])
            found = _expressions(conn, name, [installed[k] for k in keys])
            for key, actual, target in zip(keys, found, wanted, strict=True):
                case.assertEqual(actual, target, (name, key))
