"""HotelScope v1.3. Run under writer exclusion with a verified backup.

All guards are SQL so --sql scripts have the same checks as online Alembic.
The environment owns one PostgreSQL transaction including the version update.
"""

from alembic import op


revision = "b83c29e41f06"
down_revision = "a137d82f0c49"
branch_labels = None
depends_on = None


BASE_TABLES = (
    "users", "hotels", "roles", "review_sources", "departments", "hotel_memberships",
    "complaint_categories", "sla_policies", "reviews", "analysis_runs", "analysis_steps",
    "complaints", "complaint_history", "complaint_assignment_history", "complaint_comments",
    "analysis_issues", "ai_feedback",
)
NEW_TABLES = ("complaint_mentions", "notifications")
STATUS = ("OPEN", "IN_PROGRESS", "RESOLVED", "REOPENED", "CANCELLED")
EVENT = ("STATUS", "ASSIGNMENT", "CORRECTION", "DELETED", "RESTORED")
NEW_TYPES = {
    "stay_status": ("CURRENT", "PAST", "UNKNOWN"),
    "complaint_type": ("OPERATIONAL", "IMPROVEMENT"),
    "cancellation_code": (
        "DUPLICATE", "INVALID", "AI_MISCLASSIFICATION", "GUEST_WITHDRAWN", "OTHER",
    ),
}


def _enums(v13):
    return {
        "complaint_status": STATUS + (("PENDING_APPROVAL",) if v13 else ()),
        "complaint_event_type": EVENT + (
            ("CLASSIFIED", "ACTION_PLAN", "FINAL_DEADLINE", "TRANSFER_REQUEST") if v13 else ()
        ),
    }


def _literals(names):
    # Only fixed identifiers and labels from this frozen revision.
    return ", ".join(f"'{name}'" for name in names)


def _preflight(v13):
    tables = (*BASE_TABLES, *NEW_TABLES) if v13 else BASE_TABLES
    expected = revision if v13 else down_revision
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
    op.execute("SET LOCAL search_path TO public, pg_temp")
    op.execute("SET LOCAL quote_all_identifiers TO off")
    op.execute("SET LOCAL standard_conforming_strings TO on")
    op.execute("LOCK TABLE public.alembic_version, " + ", ".join(tables) + " IN ACCESS EXCLUSIVE MODE")
    op.execute(f"""
        DO $guard$
        BEGIN
            IF (SELECT array_agg(version_num::text) FROM public.alembic_version)
                    IS DISTINCT FROM ARRAY['{expected}'] THEN
                RAISE EXCEPTION 'Unexpected HotelScope revision, expected {expected}';
            END IF;
            IF EXISTS (
                SELECT FROM pg_class
                WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r', 'p', 'f')
                  AND (relname NOT IN ('alembic_version', {_literals(tables)})
                       OR relkind <> 'r' OR relispartition OR relrowsecurity
                       OR pg_get_userbyid(relowner) <> current_user)
            ) OR EXISTS (
                SELECT FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
                WHERE c.relnamespace = 'public'::regnamespace AND NOT t.tgisinternal
            ) THEN
                RAISE EXCEPTION 'Unexpected tables, owners, row security or triggers';
            END IF;
            IF EXISTS (
                SELECT FROM complaints
                WHERE (created_by IS NULL) <> (manual_request_key IS NULL)
                   OR (created_by IS NULL) <> (manual_request_hash IS NULL)
                   OR octet_length(manual_request_hash) <> 32
                   OR (sla_policy_id IS NOT NULL AND severity IS NULL)
            ) THEN
                RAISE EXCEPTION 'Unexpected complaint identity or SLA evidence';
            END IF;
            -- Each ordinary (non-partitioned) FK has two check triggers and
            -- two parent actions. Replica-only triggers skip application writes.
            IF EXISTS (
                SELECT FROM pg_constraint k
                LEFT JOIN pg_trigger t ON t.tgconstraint = k.oid AND t.tgisinternal
                WHERE k.contype = 'f' AND k.connamespace = 'public'::regnamespace
                  AND k.conrelid <> 'public.alembic_version'::regclass
                GROUP BY k.oid
                HAVING count(t.oid) <> 4 OR bool_or(t.tgenabled NOT IN ('O', 'A'))
            ) THEN
                RAISE EXCEPTION 'Ineffective application foreign key triggers';
            END IF;
        END;
        $guard$
    """)
    _verify_catalog(v13)
    _verify_access(v13)
    _check_dependencies(v13)


# Frozen from clean a137d82f0c49 and b83c29e41f06 installations on PostgreSQL 17.
# To audit, run DEFINITION_SQL on the corresponding pristine revision with the
# settings in _preflight. Only changed tables need a second signature. Hash the
# server's non-pretty deparse, never the input SQL or an ORM-derived definition.
# Keep literals, casts, key order and predicates intact. Use visible column order,
# not physical attnums (a downgrade leaves dropped slots), and exclude object OIDs.
V12_DEFINITIONS = {
    "ai_feedback": "9d53bf70f956bdb7bc892ef375b6024200c53d8dc88bae289b945356a7d5764b",
    "analysis_issues": "26b9fcb9149ce3d695e3eb0c07da4a8a6ec12e1ec7fe1ddd3142c9c28325289c",
    "analysis_runs": "e65d8628ae090d11b8531782e30b31a13cefb3d66a64474ff5b4344e6de5287c",
    "analysis_steps": "51fa459ecdf7bd85c397cec00d5148f4741512577b6aa465bd4b4611f1a875f3",
    "complaint_assignment_history": "890f5abccedab1208b15277fd05b680d03e13106bef22ccafc5015bbb8379681",
    "complaint_categories": "1b2a35585853e4e015edae855c6f55e7b75fca21d7431f2df2e18219ed212835",
    "complaint_comments": "72cccc82f9eae345ef37d946f403bc63fad98166df64636ff916808dbbdf7fa4",
    "complaint_history": "0614a2efe11709ed3e8543222ff5fda9ccd1e6d6d98b9c1211bb30cafec9988e",
    "complaints": "f5333395e435d8b57b3f0a4a79ef919203bb34d1ae3e0f075454d5b218660b55",
    "departments": "62f12729437cd83291a2deccf9728d41f5049cc0b91e319e08ea0e08131ed80e",
    "hotel_memberships": "13a46f5e63f3389d16486b4d4174516b84fee7f2c05764728b78785159a37968",
    "hotels": "ae5e7fc6abe53affcbc276c947cd0a6419973ce2ba4d182b103f822eafe72be9",
    "review_sources": "a37d2e752fcfb28c72c788a686b670d32b9504a967383a6af9b5226d6661afef",
    "reviews": "a4a981347a39387df5817ce1daab87415b981c5786dce25f4a9de1bd9459e164",
    "roles": "a7e9ff64fa188b1f288e815b3e26ed3b87cfc6dfa1003ca20d55473d165b7c12",
    "sla_policies": "02240b5564d96b4bec03231bd1c2c69617a85172a3c3be648d4f79ee518c003e",
    "users": "96c694c14a54b0f8e384970dd13efe9c3c8358134c75a2dd233b652be43b6842",
}
V13_DEFINITIONS = V12_DEFINITIONS | {
    "analysis_issues": "cbd4fe686c46832834ed171486a617ff2bfd36f574b8464bb8fae8f1a292f459",
    "complaint_comments": "125e279a55f503d49d7d5b85b1dc747bae113cee4763f4cf4df19d4807a9a86f",
    "complaint_history": "ad1e25eec86d122c991102ec76cd713daf0a3da8a9b164b9418f52d0ef3ff809",
    "complaint_mentions": "86b880aeb5311ac0ba3cf4ab730b4551ed385de305c95cd41e20976aef4b3164",
    "complaints": "8ee4ef29a7ca4118e605c42bcab38a7c433045947bd43d0b817de6d18f72c20a",
    "hotels": "ff2e4b1db079be8d865a49843e0ff599987dbdc32ae17f15dc5a4f626b2b7d8e",
    "notifications": "270396307811deb222a9943007e7cd1f6b207eea65a1ac4f91a20a406ed6cbdf",
    "reviews": "19e0b991acb06090378af71d4858b7a7dc2cdb498b502fe36fa31d0375649c69",
    "sla_policies": "0c3de601513993a29342170c27a28c1c4d915a427bc55b531785a8cab94693af",
}

DEFINITION_SQL = """
    SELECT c.relname, encode(sha256(convert_to(jsonb_build_array(
        (SELECT jsonb_agg(jsonb_build_array(
                    a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
                    a.attgenerated, a.attidentity, a.attcollation::regcollation::text,
                    pg_get_expr(d.adbin, d.adrelid, false)
                ) ORDER BY a.attnum)
         FROM pg_attribute a LEFT JOIN pg_attrdef d
           ON d.adrelid = a.attrelid AND d.adnum = a.attnum
         WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped),
        (SELECT jsonb_agg(jsonb_build_array(k.conname, pg_get_constraintdef(k.oid, false))
                          ORDER BY k.conname COLLATE "C")
         FROM pg_constraint k WHERE k.conrelid = c.oid),
        (SELECT jsonb_agg(pg_get_indexdef(i.indexrelid) ORDER BY idx.relname COLLATE "C")
         FROM pg_index i JOIN pg_class idx ON idx.oid = i.indexrelid
         WHERE i.indrelid = c.oid)
    )::text, 'UTF8')), 'hex') AS signature
    FROM pg_class c
    WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r'
      AND c.relname <> 'alembic_version'
"""


def _verify_definitions(v13):
    expected = V13_DEFINITIONS if v13 else V12_DEFINITIONS
    signatures = ",\n".join(f"('{table}', '{value}')" for table, value in expected.items())
    op.execute(f"""
        DO $definitions$
        DECLARE mismatch text;
        BEGIN
            SELECT string_agg(coalesce(w.relname, a.relname), ', ' ORDER BY w.relname)
            INTO mismatch
            FROM (VALUES {signatures}) w(relname, signature)
            FULL JOIN ({DEFINITION_SQL}) a ON a.relname = w.relname
            WHERE a.signature IS DISTINCT FROM w.signature;
            IF mismatch IS NOT NULL THEN
                RAISE EXCEPTION USING MESSAGE = 'Unexpected PostgreSQL definitions: ' || mismatch;
            END IF;
        END;
        $definitions$
    """)


def _verify_catalog(v13):
    # Check both sides of the migration before Alembic advances the version.
    columns, keys, checks, uniques = (241, 70, 110, 27) if v13 else (201, 57, 93, 23)
    indexes = (
        "uq_users_email_ci", "uq_policy_active", "uq_membership_active", "ix_reviews_recent",
        "ix_reviews_analysis_queue", "uq_run_active", "ix_runs_expiry", "ix_complaints_due",
        *STATUS_INDEXES, "ix_complaints_review", "uq_step_active", "ix_complaint_comments_timeline",
        "ix_issues_complaint", "uq_issue_origin", "ix_feedback_step",
    )
    if v13:
        indexes += (
            "uq_mention_active", "uq_history_decision", "uq_notice_event", "uq_notice_mention",
            "uq_notice_threshold", "ix_notice_inbox",
        )
    types = {
        "analysis_layer": ("DECISIONS_API", "REASONING_MODEL"),
        "analysis_status": ("PENDING", "PROCESSING", "COMPLETED", "FAILED", "NEEDS_REVIEW"),
        "feedback_type": (
            "CORRECT", "WRONG_DEPARTMENT", "WRONG_SEVERITY", "MISSED_COMPLAINT",
            "FALSE_POSITIVE", "INCORRECT_SPLIT",
        ),
        "issue_disposition": ("PENDING", "CREATED", "MATCHED", "REJECTED"),
        "manual_decision": ("NO_COMPLAINT", "COMPLAINTS_CONFIRMED"),
        "severity_level": ("LOW", "MEDIUM", "HIGH", "CRITICAL"),
        "step_status": ("PROCESSING", "COMPLETED", "FAILED"),
        "trigger_type": ("AUTOMATIC", "MANUAL", "RETRY"),
    } | _enums(v13) | (NEW_TYPES if v13 else {})
    enum_values = ",\n".join(
        f"('{name}', ARRAY[{_literals(labels)}])" for name, labels in types.items()
    )
    op.execute(f"""
        DO $catalog$
        DECLARE
            app oid[] := ARRAY(
                SELECT oid FROM pg_class WHERE relnamespace = 'public'::regnamespace
                  AND relkind = 'r' AND relname <> 'alembic_version'
            );
        BEGIN
            IF cardinality(app) <> {19 if v13 else 17}
               OR (SELECT count(*) FROM pg_attribute WHERE attrelid = ANY(app)
                   AND attnum > 0 AND NOT attisdropped) <> {columns}
               OR (SELECT count(*) FROM pg_attribute WHERE attrelid = ANY(app)
                   AND NOT attisdropped AND attgenerated = 's') <> {2 if v13 else 0}
               OR EXISTS (
                   SELECT FROM pg_constraint WHERE conrelid = ANY(app) AND NOT convalidated
               ) OR EXISTS (
                   SELECT FROM (VALUES ('p', cardinality(app)), ('f', {keys}),
                                ('c', {checks}), ('u', {uniques})) AS wanted(kind, total)
                   WHERE total <> (SELECT count(*) FROM pg_constraint
                                   WHERE conrelid = ANY(app) AND contype::text = wanted.kind)
               ) OR (SELECT count(*) FROM pg_index WHERE indrelid = ANY(app))
                     <> {len(indexes) + uniques} + cardinality(app)
               OR EXISTS (
                   SELECT FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
                   WHERE i.indrelid = ANY(app) AND (NOT i.indisvalid OR NOT i.indisready
                       OR (c.relname NOT IN ({_literals(indexes)}) AND NOT EXISTS (
                           SELECT FROM pg_constraint WHERE conindid = i.indexrelid
                             AND conrelid = i.indrelid AND contype IN ('p', 'u')
                       )))
               )
            THEN
                RAISE EXCEPTION 'Unexpected application schema inventory';
            END IF;
            IF (SELECT count(*) FROM pg_type WHERE typnamespace = 'public'::regnamespace
                AND typtype = 'e') <> {13 if v13 else 10}
               OR EXISTS (
                   SELECT FROM pg_type WHERE typnamespace = 'public'::regnamespace
                     AND typtype = 'e' AND (pg_get_userbyid(typowner) <> current_user
                         OR has_type_privilege('hotelscope_app', oid, 'USAGE'))
               ) OR EXISTS (
                   SELECT FROM (VALUES {enum_values}) AS wanted(name, labels)
                   WHERE labels IS DISTINCT FROM ARRAY(
                       SELECT enumlabel::text FROM pg_enum
                       WHERE enumtypid = to_regtype('public.' || wanted.name)
                       ORDER BY enumsortorder
                   )
               ) THEN
                RAISE EXCEPTION 'Unexpected enum definitions, ownership or access';
            END IF;
        END;
        $catalog$
    """)
    _verify_definitions(v13)


def _verify_acls():
    # A NULL object ACL uses PostgreSQL defaults. Columns
    # inherit table access separately. Owners have implicit grant options even
    # when their ACL entries do not show them. Check actual grant provenance
    # here and the application's complete effective allowlist in _verify_access.
    op.execute("""
        DO $acls$
        DECLARE
            app oid := 'hotelscope_app'::regrole;
            migrator oid := 'hotelscope_migrator'::regrole;
            ns oid := 'public'::regnamespace;
        BEGIN
            -- Match the two restricted logins from provision.py. This also
            -- prevents an inherited right from masking a missing direct grant.
            IF EXISTS (
                SELECT FROM pg_roles r WHERE r.oid IN (app, migrator)
                  AND (NOT r.rolcanlogin OR r.rolsuper OR r.rolcreatedb OR r.rolcreaterole
                       OR r.rolreplication OR r.rolbypassrls
                       OR EXISTS (SELECT FROM pg_auth_members
                                  WHERE member = r.oid OR roleid = r.oid))
            ) THEN
                RAISE EXCEPTION 'Unexpected migration or application role attributes';
            END IF;
            -- Match provision.py, including effective rights via PUBLIC.
            -- Provisioning forbids TEMP for the application and CREATE for both.
            IF NOT has_database_privilege(app, current_database(), 'CONNECT')
               OR NOT has_database_privilege(migrator, current_database(), 'CONNECT')
               OR has_database_privilege(app, current_database(), 'CREATE')
               OR has_database_privilege(migrator, current_database(), 'CREATE')
               OR has_database_privilege(app, current_database(), 'TEMPORARY')
            THEN
                RAISE EXCEPTION 'Unexpected database privileges for application or migrator';
            END IF;

            -- PostgreSQL 17 normally gives PUBLIC schema USAGE. Provisioning
            -- grants USAGE directly to both logins even on a hardened schema.
            IF EXISTS (
                SELECT FROM pg_namespace n
                CROSS JOIN LATERAL aclexplode(coalesce(n.nspacl, acldefault('n', n.nspowner))) g
                WHERE n.oid = ns AND (
                    g.grantor <> n.nspowner OR g.is_grantable OR NOT (
                        g.grantee IN (n.nspowner, migrator)
                        OR (g.grantee IN (0, app) AND g.privilege_type = 'USAGE')
                    )
                )
            ) OR (
                SELECT count(*) FROM pg_namespace n CROSS JOIN LATERAL aclexplode(n.nspacl) g
                WHERE n.oid = ns AND g.grantee IN (app, migrator) AND g.privilege_type = 'USAGE'
            ) <> 2 OR (SELECT nspowner FROM pg_namespace WHERE oid = ns) NOT IN (
                'pg_database_owner'::regrole,
                (SELECT datdba FROM pg_database WHERE datname = current_database())
            ) OR NOT has_schema_privilege(app, ns, 'USAGE')
              OR has_schema_privilege(app, ns, 'CREATE')
              OR NOT has_schema_privilege(migrator, ns, 'USAGE')
              OR NOT has_schema_privilege(migrator, ns, 'CREATE')
            THEN
                RAISE EXCEPTION 'Unexpected public schema privileges';
            END IF;

            -- Global type defaults may include PostgreSQL's PUBLIC USAGE.
            -- The migration explicitly revokes that on each installed type.
            IF EXISTS (
                SELECT FROM pg_default_acl d CROSS JOIN LATERAL aclexplode(d.defaclacl) g
                WHERE d.defaclrole = migrator AND d.defaclnamespace IN (0, ns)
                  AND d.defaclobjtype IN ('r', 'T')
                  AND (g.grantor <> migrator OR g.is_grantable OR (
                      g.grantee <> migrator AND NOT (
                          d.defaclobjtype = 'T' AND d.defaclnamespace = 0
                          AND g.grantee = 0 AND g.privilege_type = 'USAGE'
                      )
                  ))
            ) OR EXISTS (
                -- A global default ACL replaces the built-in ACL, even if
                -- empty. Schema-local defaults only add grants.
                SELECT FROM pg_default_acl d
                WHERE d.defaclrole = migrator AND d.defaclnamespace = 0
                  AND d.defaclobjtype IN ('r', 'T') AND EXISTS (
                      SELECT privilege_type FROM aclexplode(acldefault(d.defaclobjtype, migrator))
                      WHERE grantee = migrator
                      EXCEPT
                      SELECT privilege_type FROM aclexplode(d.defaclacl) WHERE grantee = migrator
                  )
            ) THEN
                RAISE EXCEPTION 'Unexpected default privileges for migrated objects';
            END IF;

            IF EXISTS (
                SELECT FROM pg_type t
                CROSS JOIN LATERAL aclexplode(coalesce(t.typacl, acldefault('T', t.typowner))) g
                WHERE t.typnamespace = ns AND t.typtype = 'e'
                  AND (g.grantee <> migrator OR g.grantor <> migrator OR g.is_grantable)
            ) OR EXISTS (
                SELECT FROM pg_type t WHERE t.typnamespace = ns AND t.typtype = 'e'
                  AND NOT has_type_privilege(migrator, t.oid, 'USAGE')
            ) THEN
                RAISE EXCEPTION 'Unexpected enum ACL';
            END IF;

            IF EXISTS (
                SELECT FROM pg_class c
                CROSS JOIN LATERAL aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) g
                WHERE c.relnamespace = ns AND c.relkind = 'r'
                  AND (g.grantee NOT IN (migrator, app) OR g.grantor <> migrator OR g.is_grantable)
            ) THEN
                RAISE EXCEPTION 'Unexpected table ACL';
            END IF;
            IF EXISTS (
                SELECT FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid
                CROSS JOIN LATERAL aclexplode(a.attacl) g
                WHERE c.relnamespace = ns AND c.relkind = 'r'
                  AND a.attnum > 0 AND NOT a.attisdropped
                  AND (g.grantee <> app OR g.grantor <> migrator OR g.is_grantable
                       OR has_table_privilege(app, c.oid, g.privilege_type))
            ) THEN
                RAISE EXCEPTION 'Unexpected column ACL';
            END IF;
        END;
        $acls$
    """)


def _verify_access(v13):
    _verify_acls()
    # Effective privileges include PUBLIC and inherited grants. Inspect column
    # privileges separately because table grants imply access to every column.
    updates = {
        "users": "updated_at",
        "hotels": "updated_at",
        "departments": "is_active updated_at deleted_at deleted_by",
        "hotel_memberships": "is_active deactivated_at updated_at",
        "complaint_categories": "is_active updated_at",
        "sla_policies": "is_active updated_at",
        "reviews": "analysis_status updated_at deleted_at deleted_by",
        "complaints": (
            "department_id category_id title description severity status assigned_to assigned_by "
            "assigned_at resolved_at resolution_note sla_policy_id response_due_at first_response_at "
            "due_at updated_at deleted_at deleted_by"
        ),
        "complaint_comments": "content updated_at deleted_at deleted_by",
        "analysis_runs": (
            "status completed_at error_code error_message manual_decision reviewed_by "
            "reviewed_at review_reason"
        ),
        "analysis_steps": (
            "status completed_at error_code confidence_score input_tokens output_tokens "
            "duration_ms structured_result"
        ),
        "analysis_issues": "disposition complaint_id decided_by decided_at reason",
    }
    if v13:
        updates["hotels"] += " working_language"
        updates["complaints"] += " complaint_type"
        updates["complaint_comments"] += " edited_at"
        updates.update(complaint_mentions="removed_at", notifications="read_at")
    writable = _literals(
        f"{table}.{key}" for table, fields in updates.items() for key in fields.split()
    )
    op.execute(f"""
        DO $access$
        DECLARE
            t record;
            a record;
            p text;
            allow_read boolean;
            allow_insert boolean;
        BEGIN
            FOR t IN SELECT oid, relname FROM pg_class WHERE relnamespace = 'public'::regnamespace
                     AND relkind = 'r'
            LOOP
                allow_read := t.relname NOT IN ('users', 'alembic_version');
                allow_insert := allow_read AND t.relname NOT IN ('roles', 'review_sources', 'hotels')
                    AND NOT ({v13} AND t.relname = 'complaint_history');
                FOREACH p IN ARRAY ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE',
                                         'TRIGGER','REFERENCES','MAINTAIN'] LOOP
                    IF NOT has_table_privilege(current_user, t.oid, p)
                       OR has_table_privilege('hotelscope_app', t.oid, p) IS DISTINCT FROM
                        ((p = 'SELECT' AND allow_read) OR (p = 'INSERT' AND allow_insert))
                        OR has_table_privilege('hotelscope_app', t.oid, p || ' WITH GRANT OPTION')
                    THEN
                        RAISE EXCEPTION 'Unexpected table privileges for application or migrator';
                    END IF;
                END LOOP;
                FOR a IN SELECT attnum, attname FROM pg_attribute WHERE attrelid = t.oid
                         AND attnum > 0 AND NOT attisdropped
                LOOP
                    FOREACH p IN ARRAY ARRAY['SELECT','INSERT','UPDATE','REFERENCES'] LOOP
                        IF has_column_privilege('hotelscope_app', t.oid, a.attnum, p)
                           IS DISTINCT FROM (CASE p
                            WHEN 'SELECT' THEN allow_read OR (t.relname = 'users' AND a.attname IN
                                ('id','first_name','last_name','is_active','deleted_at'))
                            WHEN 'INSERT' THEN allow_insert OR ({v13} AND t.relname = 'complaint_history'
                                AND a.attname <> 'evidence_version')
                            WHEN 'UPDATE' THEN (t.relname || '.' || a.attname) IN ({writable})
                            ELSE false END)
                           OR has_column_privilege('hotelscope_app', t.oid, a.attnum,
                                                   p || ' WITH GRANT OPTION')
                        THEN
                            RAISE EXCEPTION 'Unexpected column privileges for hotelscope_app';
                        END IF;
                    END LOOP;
                END LOOP;
            END LOOP;
        END;
        $access$
    """)


def _check_dependencies(v13):
    # Refuse unreviewed dependencies before the first schema change. RESTRICT
    # on the actual drops is a second line of defense, including for type arrays.
    types = _enums(v13) | (NEW_TYPES if v13 else {})
    affected = (
        "ck_complaints_resolution", "fk_complaints_sla_policy_id",
        "ck_complaint_history_actor", "ck_complaint_history_correction",
        "ck_complaint_history_transition", "ck_complaint_history_resolution_note",
        "ck_complaint_history_reason_required",
        "uq_sla_policies_hotel_id_policy_scope_severity_id" if v13
        else "uq_sla_policies_hotel_id_severity_id",
    )
    if v13:
        affected += tuple(name for _, name, _ in ADDED_CONSTRAINTS)
    op.execute(f"""
        DO $dependencies$
        DECLARE
            app oid[] := ARRAY(
                SELECT oid FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind = 'r'
            );
        BEGIN
            IF (SELECT count(*) FROM pg_constraint WHERE conrelid = ANY(app)
                AND conname IN ({_literals(affected)})) <> {len(affected)}
               OR EXISTS (
                   SELECT FROM pg_depend d
                   WHERE d.refclassid = 'pg_class'::regclass AND d.refobjid = ANY(app)
                     AND d.deptype <> 'i'
                     AND NOT (
                         (d.classid = 'pg_class'::regclass AND EXISTS (
                             SELECT FROM pg_index WHERE indexrelid = d.objid AND indrelid = ANY(app)))
                         OR (d.classid = 'pg_constraint'::regclass AND EXISTS (
                             SELECT FROM pg_constraint WHERE oid = d.objid AND conrelid = ANY(app)))
                         OR (d.classid = 'pg_attrdef'::regclass AND EXISTS (
                             SELECT FROM pg_attrdef WHERE oid = d.objid AND adrelid = ANY(app)))
                     )
               ) OR EXISTS (
                   SELECT FROM pg_depend d JOIN pg_type e ON d.refobjid IN (e.oid, e.typarray)
                   WHERE d.refclassid = 'pg_type'::regclass AND e.typnamespace = 'public'::regnamespace
                     AND e.typname IN ({_literals(types)}) AND d.deptype <> 'i'
                     AND NOT (
                         (d.classid = 'pg_class'::regclass AND (d.objid = ANY(app) OR EXISTS (
                             SELECT FROM pg_index WHERE indexrelid = d.objid AND indrelid = ANY(app))))
                         OR (d.classid = 'pg_constraint'::regclass AND EXISTS (
                             SELECT FROM pg_constraint WHERE oid = d.objid AND conrelid = ANY(app)))
                         OR (d.classid = 'pg_attrdef'::regclass AND EXISTS (
                             SELECT FROM pg_attrdef WHERE oid = d.objid AND adrelid = ANY(app)))
                     )
               ) OR EXISTS (
                   SELECT FROM pg_depend d JOIN pg_type t ON d.refobjid IN (t.oid, t.typarray)
                   WHERE d.refclassid = 'pg_type'::regclass AND t.typrelid = ANY(app)
                     AND d.deptype <> 'i'
               ) THEN
                RAISE EXCEPTION 'Unexpected constraints or dependent objects';
            END IF;
        END;
        $dependencies$
    """)


def _require_seed_only():
    # Access-exclusive locks cover the emptiness and seed checks until commit.
    for table in (*BASE_TABLES, *NEW_TABLES):
        if table not in ("roles", "review_sources"):
            op.execute(f"""
                DO $empty$
                BEGIN
                    IF EXISTS (SELECT FROM {table}) THEN
                        RAISE EXCEPTION 'Refusing populated downgrade: {table} contains data';
                    END IF;
                END;
                $empty$
            """)
    op.execute("""
        DO $seeds$
        BEGIN
            IF (SELECT count(*) FROM roles) <> 4
               OR EXISTS (
                   SELECT FROM roles WHERE description IS NOT NULL OR (id, code, name) NOT IN (
                       ('eececb4f-1994-401e-83ea-81d0fc6ff531', 'HOTEL_MANAGER', 'Hotel Manager'),
                       ('9d2c0784-eeff-4bb4-92e6-52456c7921d6', 'DEPARTMENT_MANAGER', 'Department Manager'),
                       ('e9016493-917a-494c-8237-e30ec09e9810', 'STAFF', 'Staff'),
                       ('f0f273bc-e8e7-4fd2-9260-4acf1280ffe7', 'RECEPTIONIST', 'Receptionist')
                   )
               ) OR (SELECT count(*) FROM review_sources) <> 7
               OR EXISTS (
                   SELECT FROM review_sources WHERE NOT is_active OR created_at <> updated_at
                     OR (id, code, name) NOT IN (
                       ('3b491770-76b6-4480-a2ce-d89d55df4607', 'GOOGLE', 'Google'),
                       ('118fcfd8-df91-4ecb-bc72-a8be5ddb3048', 'BOOKING', 'Booking.com'),
                       ('59fe84b2-7abd-4df1-a866-2712b414fd93', 'TRIPADVISOR', 'Tripadvisor'),
                       ('7ea6214c-6c20-4b53-9768-5c4081a3e88a', 'EXPEDIA', 'Expedia'),
                       ('ef259466-7dd6-42ec-ad5d-c314f918406a', 'EMAIL', 'Email'),
                       ('84f37224-5e63-446e-9353-81abe1051013', 'IN_PERSON', 'In Person'),
                       ('0db7f56e-9def-4a1d-9123-e3c3216cacfa', 'OTHER', 'Other')
                   )
               ) OR (SELECT count(DISTINCT created_at) FROM roles) <> 1
                 OR (SELECT count(DISTINCT created_at) FROM review_sources) <> 1
                 -- v1.2 uses transaction start (now()) for roles, followed by
                 -- one clock_timestamp() for sources. Equality is legitimate.
                 -- This bounds the instants, it cannot prove their original values.
                 OR (SELECT min(created_at) FROM roles) > (SELECT min(created_at) FROM review_sources)
                 OR EXISTS (SELECT FROM roles WHERE NOT isfinite(created_at))
                 OR EXISTS (SELECT FROM review_sources WHERE NOT isfinite(created_at))
            THEN
                RAISE EXCEPTION 'Refusing downgrade with modified lookup seeds';
            END IF;
        END;
        $seeds$
    """)


def _create_enum(name, labels):
    op.execute(f"CREATE TYPE {name} AS ENUM ({_literals(labels)})")
    op.execute(f"REVOKE ALL ON TYPE {name} FROM PUBLIC, hotelscope_app")


STATUS_INDEXES = {
    "ix_complaints_assignee_status": "assigned_to",
    "ix_complaints_department_status": "department_id",
    "ix_complaints_hotel_status": "hotel_id",
}


def _replace_enums(v13):
    # Detach all expressions using either type. Recast the three history
    # columns in one ALTER to avoid three separate rewrites of the timeline.
    for name in STATUS_INDEXES:
        op.execute(f"DROP INDEX {name}")
    op.execute("ALTER TABLE complaints DROP CONSTRAINT ck_complaints_resolution")
    op.execute("ALTER TABLE complaints ALTER COLUMN status DROP DEFAULT")
    for suffix in ("actor", "correction", "transition", "resolution_note", "reason_required"):
        op.execute(f"ALTER TABLE complaint_history DROP CONSTRAINT ck_complaint_history_{suffix}")
    for name, labels in _enums(v13).items():
        op.execute(f"ALTER TYPE {name} RENAME TO {name}_prior")
        _create_enum(name, labels)
    op.execute("""
        ALTER TABLE complaints
        ALTER COLUMN status TYPE complaint_status USING status::text::complaint_status
    """)
    op.execute("""
        ALTER TABLE complaint_history
        ALTER COLUMN previous_status TYPE complaint_status USING previous_status::text::complaint_status,
        ALTER COLUMN new_status TYPE complaint_status USING new_status::text::complaint_status,
        ALTER COLUMN event_type TYPE complaint_event_type USING event_type::text::complaint_event_type
    """)
    op.execute("ALTER TABLE complaints ALTER COLUMN status SET DEFAULT 'OPEN'")
    for name, key in STATUS_INDEXES.items():
        op.execute(f"CREATE INDEX {name} ON complaints ({key}, status)")
    for statement in COMMON_CHECKS:
        op.execute(statement)
    for statement in (CURRENT_CHECKS if v13 else LEGACY_CHECKS):
        op.execute(statement)
    for name in _enums(v13):
        op.execute(f"DROP TYPE {name}_prior RESTRICT")


COMMON_CHECKS = (
    """
        ALTER TABLE complaints ADD CONSTRAINT ck_complaints_resolution CHECK ((status = 'RESOLVED')
        = (resolved_at IS NOT NULL) AND (resolution_note IS NULL OR status = 'RESOLVED'))
    """,
    """
        ALTER TABLE complaint_history ADD CONSTRAINT ck_complaint_history_actor CHECK (changed_by IS
        NOT NULL OR event_number = 1 OR (event_type = 'ASSIGNMENT' AND event_number = 2))
    """,
    """
        ALTER TABLE complaint_history ADD CONSTRAINT ck_complaint_history_correction CHECK (CASE
        WHEN event_type = 'CORRECTION' THEN previous_values IS NOT NULL AND new_values IS NOT NULL
        AND jsonb_typeof(previous_values) = 'object' AND jsonb_typeof(new_values) = 'object' AND
        previous_values <> '{}'::jsonb AND new_values <> '{}'::jsonb AND previous_values <>
        new_values ELSE previous_values IS NULL AND new_values IS NULL END)
    """,
)

LEGACY_CHECKS = (
    """
        ALTER TABLE complaint_history ADD CONSTRAINT ck_complaint_history_transition CHECK (CASE
        WHEN event_number = 1 THEN event_type = 'STATUS' AND previous_status IS NULL AND new_status
        IS NOT NULL AND new_status = 'OPEN' WHEN event_type = 'STATUS' THEN previous_status IS NOT
        NULL AND new_status IS NOT NULL AND ( (previous_status = 'OPEN' AND new_status IN
        ('IN_PROGRESS', 'CANCELLED')) OR (previous_status = 'IN_PROGRESS' AND new_status IN
        ('RESOLVED', 'CANCELLED')) OR (previous_status = 'RESOLVED' AND new_status = 'REOPENED') OR
        (previous_status = 'REOPENED' AND new_status IN ('IN_PROGRESS', 'CANCELLED'))) ELSE
        previous_status IS NULL AND new_status IS NULL END)
    """,
    """
        ALTER TABLE complaint_history ADD CONSTRAINT ck_complaint_history_reason_required CHECK
        (reason IS NOT NULL OR (event_type = 'STATUS' AND new_status <> 'CANCELLED'))
    """,
    """
        ALTER TABLE complaint_history ADD CONSTRAINT ck_complaint_history_resolution_note CHECK
        (resolution_note IS NULL OR (event_type = 'STATUS' AND new_status = 'RESOLVED'))
    """,
)

CURRENT_CHECKS = (
    """
        ALTER TABLE complaint_history ADD CONSTRAINT ck_complaint_history_transition CHECK (CASE
        WHEN event_number = 1 THEN event_type = 'STATUS' AND previous_status IS NULL AND new_status
        IS NOT NULL AND new_status = 'OPEN' WHEN event_type = 'STATUS' THEN previous_status IS NOT
        NULL AND new_status IS NOT NULL AND ( (previous_status = 'OPEN' AND new_status IN
        ('IN_PROGRESS', 'CANCELLED')) OR (previous_status = 'IN_PROGRESS' AND new_status IN
        ('RESOLVED', 'CANCELLED')) OR (previous_status = 'RESOLVED' AND new_status = 'REOPENED') OR
        (previous_status = 'REOPENED' AND new_status IN ('IN_PROGRESS', 'CANCELLED')) OR
        (evidence_version = 2 AND ( (previous_status = 'IN_PROGRESS' AND new_status =
        'PENDING_APPROVAL') OR (previous_status = 'PENDING_APPROVAL' AND new_status IN ('RESOLVED',
        'IN_PROGRESS')) OR (previous_status = 'CANCELLED' AND new_status = 'OPEN') ))) ELSE
        previous_status IS NULL AND new_status IS NULL END)
    """,
    """
        ALTER TABLE complaint_history ADD CONSTRAINT ck_complaint_history_reason_required CHECK
        (reason IS NOT NULL OR (event_type = 'STATUS' AND new_status IS NOT NULL AND new_status <>
        'CANCELLED' AND (evidence_version = 1 OR (new_status <> 'REOPENED' AND previous_status IS
        DISTINCT FROM 'CANCELLED' AND (previous_status IS DISTINCT FROM 'PENDING_APPROVAL' OR
        new_status = 'RESOLVED')))))
    """,
    """
        ALTER TABLE complaint_history ADD CONSTRAINT ck_complaint_history_resolution_note CHECK
        (CASE WHEN event_type = 'STATUS' AND new_status = 'RESOLVED' THEN evidence_version = 1 OR
        resolution_note IS NOT NULL ELSE resolution_note IS NULL END)
    """,
)


SCOPE_COLUMN = (
    "policy_scope SMALLINT GENERATED ALWAYS AS (CAST(CASE WHEN complaint_type IS NULL "
    "THEN 0 WHEN complaint_type = 'OPERATIONAL' THEN 1 ELSE 2 END AS smallint)) STORED NOT NULL"
)

# Physical append order also defines the reverse dependency order for removal.
ADDITIONS = {
    "hotels": (
        "working_language VARCHAR(35)",
    ),
    "sla_policies": (
        "complaint_type complaint_type",
        SCOPE_COLUMN,
    ),
    "reviews": (
        "stay_status stay_status DEFAULT 'UNKNOWN' NOT NULL",
    ),
    "complaints": (
        "complaint_type complaint_type",
        "location VARCHAR(120)",
        "manual_request_version SMALLINT",
        SCOPE_COLUMN,
    ),
    "complaint_comments": (
        "edited_at TIMESTAMP WITH TIME ZONE",
    ),
    "analysis_issues": (
        "predicted_category_id UUID",
        "predicted_type complaint_type",
    ),
    "complaint_history": (
        "evidence_version SMALLINT DEFAULT 1 NOT NULL",
        "submitted_solution TEXT",
        "submission_event_id UUID",
        "decision VARCHAR(8)",
        "cancellation_code cancellation_code",
        "duplicate_of_id UUID",
        "interim_measure TEXT",
        "action_plan TEXT",
        "final_due_at TIMESTAMP WITH TIME ZONE",
        "requested_department_id UUID",
        "classification_issue_id UUID",
    ),
}


def _preserve_history(before):
    # Transaction-local aggregate per changed table, with no temporary tables or
    # guest content in logs. Compare only the original fields, including deleted rows.
    for table, definitions in ADDITIONS.items():
        added = _literals(column.split()[0] for column in definitions)
        projection = "to_jsonb(r)" if before else f"to_jsonb(r) - ARRAY[{added}]::text[]"
        key = f"hotelscope.v12_{table}"
        if before:
            check = f"PERFORM set_config('{key}', snapshot, true);"
        else:
            check = f"""
                IF current_setting('{key}') IS DISTINCT FROM snapshot THEN
                    RAISE EXCEPTION 'Historical values changed in {table}';
                END IF;
            """
        op.execute(f"""
            DO $compare$
            DECLARE snapshot text;
            BEGIN
                SELECT count(*)::text || '/' ||
                    coalesce(sum(hashtextextended(({projection})::text, 0)), 0)::text
                INTO snapshot FROM {table} AS r;
                {check}
            END;
            $compare$
        """)


def _add_columns():
    for table, definitions in ADDITIONS.items():
        op.execute(f"ALTER TABLE {table} ADD COLUMN " + ", ADD COLUMN ".join(definitions))

    # UNKNOWN applies both to old reviews and omitted future stay status.
    # History used a constant 1 during ADD COLUMN for existing evidence only.
    op.execute("ALTER TABLE complaint_history ALTER COLUMN evidence_version SET DEFAULT 2")
    # A manual request has no server default. New writers must provide version 2.
    op.execute("UPDATE complaints SET manual_request_version = 1 WHERE created_by IS NOT NULL")
    op.execute("""
        DO $backfill$
        BEGIN
            IF EXISTS (SELECT FROM reviews WHERE stay_status <> 'UNKNOWN')
               OR EXISTS (SELECT FROM complaint_history WHERE evidence_version <> 1)
               OR EXISTS (SELECT FROM complaints WHERE policy_scope <> 0 OR location IS NOT NULL
                          OR manual_request_version IS DISTINCT FROM
                             (CASE WHEN created_by IS NOT NULL THEN 1 END))
               OR EXISTS (SELECT FROM sla_policies WHERE policy_scope <> 0)
               OR EXISTS (SELECT FROM hotels WHERE working_language IS NOT NULL)
               OR EXISTS (SELECT FROM complaint_comments WHERE edited_at IS NOT NULL)
               OR EXISTS (SELECT FROM analysis_issues WHERE predicted_type IS NOT NULL
                          OR predicted_category_id IS NOT NULL) THEN
                RAISE EXCEPTION 'Incorrect v1.3 historical backfill';
            END IF;
        END;
        $backfill$
    """)


def _switch_policy(v13):
    # Keep the original reference until the replacement has been validated.
    scope = "policy_scope, " if v13 else ""
    current = "uq_sla_policies_hotel_id_policy_scope_severity_id"
    legacy = "uq_sla_policies_hotel_id_severity_id"
    target, obsolete = (current, legacy) if v13 else (legacy, current)
    keys = f"hotel_id, {scope}severity"
    op.execute(f"ALTER TABLE sla_policies ADD CONSTRAINT {target} UNIQUE ({keys}, id)")
    op.execute(f"""
        ALTER TABLE complaints ADD CONSTRAINT fk_complaints_policy_replacement
        FOREIGN KEY({keys}, sla_policy_id) REFERENCES sla_policies ({keys}, id)
        ON DELETE RESTRICT ON UPDATE NO ACTION
    """)
    op.execute("ALTER TABLE complaints DROP CONSTRAINT fk_complaints_sla_policy_id")
    op.execute("""
        ALTER TABLE complaints RENAME CONSTRAINT fk_complaints_policy_replacement
        TO fk_complaints_sla_policy_id
    """)
    op.execute(f"ALTER TABLE sla_policies DROP CONSTRAINT {obsolete}")
    op.execute("DROP INDEX uq_policy_active")
    op.execute(f"CREATE UNIQUE INDEX uq_policy_active ON sla_policies ({keys}) WHERE is_active")


# Add candidate keys before referencing FKs. Remove in reverse order.
ADDED_CONSTRAINTS = (
    ("hotels", "ck_hotels_working_language_nonblank", """
        CHECK (working_language IS NULL OR working_language ~ '[^[:space:]]')
    """),
    ("complaints", "ck_complaints_location_nonblank", """
        CHECK (location IS NULL OR location ~ '[^[:space:]]')
    """),
    ("complaints", "ck_complaints_request_version", """
        CHECK (CASE WHEN created_by IS NULL THEN manual_request_version IS NULL ELSE
        manual_request_version IS NOT NULL AND manual_request_version IN (1, 2) END)
    """),
    ("sla_policies", "ck_sla_policies_critical_improvement", """
        CHECK (complaint_type IS DISTINCT FROM 'IMPROVEMENT' OR severity <> 'CRITICAL' OR
        (response_time_minutes = 5 AND resolution_time_minutes = 1440))
    """),
    ("analysis_issues", "ck_analysis_issues_category_department", """
        CHECK (predicted_category_id IS NULL OR predicted_department_id IS NOT NULL)
    """),
    ("analysis_issues", "uq_analysis_issues_hotel_id_complaint_id_id", """
        UNIQUE (hotel_id, complaint_id, id)
    """),
    ("complaint_comments", "ck_complaint_comments_edit_time", """
        CHECK (edited_at IS NULL OR edited_at BETWEEN created_at AND updated_at)
    """),
    ("complaint_comments", "uq_complaint_comments_hotel_id_complaint_id_id", """
        UNIQUE (hotel_id, complaint_id, id)
    """),
    ("complaint_history", "ck_complaint_history_action", """
        CHECK (CASE WHEN event_type = 'ACTION_PLAN' THEN interim_measure IS NOT NULL AND
        interim_measure ~ '[^[:space:]]' AND action_plan IS NOT NULL AND action_plan ~
        '[^[:space:]]' ELSE interim_measure IS NULL AND action_plan IS NULL END)
    """),
    ("complaint_history", "ck_complaint_history_cancellation", """
        CHECK (CASE WHEN evidence_version = 2 AND event_type = 'STATUS' AND new_status = 'CANCELLED'
        THEN cancellation_code IS NOT NULL AND CASE WHEN cancellation_code = 'DUPLICATE' THEN
        duplicate_of_id IS NOT NULL AND duplicate_of_id <> complaint_id ELSE duplicate_of_id IS NULL
        END ELSE cancellation_code IS NULL AND duplicate_of_id IS NULL END)
    """),
    ("complaint_history", "ck_complaint_history_classification", """
        CHECK (classification_issue_id IS NULL OR event_type = 'CLASSIFIED')
    """),
    ("complaint_history", "ck_complaint_history_deadline", """
        CHECK (CASE WHEN event_type = 'FINAL_DEADLINE' THEN final_due_at IS NOT NULL AND
        final_due_at > created_at ELSE final_due_at IS NULL END)
    """),
    ("complaint_history", "ck_complaint_history_decision", """
        CHECK (CASE WHEN event_type = 'STATUS' AND previous_status = 'PENDING_APPROVAL' THEN
        submission_event_id IS NOT NULL AND submission_event_id <> id AND decision IS NOT NULL AND
        new_status IS NOT NULL AND ( (new_status = 'RESOLVED' AND decision = 'APPROVE') OR
        (new_status = 'IN_PROGRESS' AND decision IN ('REJECT', 'WITHDRAW'))) ELSE
        submission_event_id IS NULL AND decision IS NULL END)
    """),
    ("complaint_history", "ck_complaint_history_request", """
        CHECK ((event_type = 'TRANSFER_REQUEST') = (requested_department_id IS NOT NULL))
    """),
    ("complaint_history", "ck_complaint_history_submission", """
        CHECK (CASE WHEN event_type = 'STATUS' AND new_status = 'PENDING_APPROVAL' THEN
        submitted_solution IS NOT NULL AND submitted_solution ~ '[^[:space:]]' ELSE
        submitted_solution IS NULL END)
    """),
    ("complaint_history", "ck_complaint_history_version", """
        CHECK (evidence_version = 2 OR (evidence_version = 1 AND event_type IN ('STATUS',
        'ASSIGNMENT', 'CORRECTION', 'DELETED', 'RESTORED') AND submitted_solution IS NULL AND
        submission_event_id IS NULL AND decision IS NULL AND cancellation_code IS NULL AND
        duplicate_of_id IS NULL AND interim_measure IS NULL AND action_plan IS NULL AND final_due_at
        IS NULL AND requested_department_id IS NULL AND classification_issue_id IS NULL))
    """),
    ("complaint_history", "uq_complaint_history_hotel_id_complaint_id_id", """
        UNIQUE (hotel_id, complaint_id, id)
    """),
    ("analysis_issues", "fk_analysis_issues_predicted_category_id", """
        FOREIGN KEY(hotel_id, predicted_department_id, predicted_category_id) REFERENCES
        complaint_categories (hotel_id, department_id, id) ON DELETE RESTRICT ON UPDATE NO ACTION
    """),
    ("complaint_history", "fk_complaint_history_classification_issue_id", """
        FOREIGN KEY(hotel_id, complaint_id, classification_issue_id) REFERENCES analysis_issues
        (hotel_id, complaint_id, id) ON DELETE RESTRICT ON UPDATE NO ACTION
    """),
    ("complaint_history", "fk_complaint_history_duplicate_of_id", """
        FOREIGN KEY(hotel_id, duplicate_of_id) REFERENCES complaints (hotel_id, id) ON DELETE
        RESTRICT ON UPDATE NO ACTION
    """),
    ("complaint_history", "fk_complaint_history_requested_department_id", """
        FOREIGN KEY(hotel_id, requested_department_id) REFERENCES departments (hotel_id, id) ON
        DELETE RESTRICT ON UPDATE NO ACTION
    """),
    ("complaint_history", "fk_complaint_history_submission_event_id", """
        FOREIGN KEY(hotel_id, complaint_id, submission_event_id) REFERENCES complaint_history
        (hotel_id, complaint_id, id) ON DELETE RESTRICT ON UPDATE NO ACTION
    """),
)


def _create_inbox():
    op.execute("""
        CREATE TABLE complaint_mentions (
            id UUID NOT NULL,
            hotel_id UUID NOT NULL,
            complaint_id UUID NOT NULL,
            comment_id UUID NOT NULL,
            mentioned_membership_id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL,
            removed_at TIMESTAMP WITH TIME ZONE,
            CONSTRAINT fk_complaint_mentions_hotel_id FOREIGN KEY(hotel_id) REFERENCES hotels (id) ON
            DELETE RESTRICT ON UPDATE NO ACTION,
            CONSTRAINT ck_complaint_mentions_removal_time CHECK (removed_at IS NULL OR removed_at >=
            created_at),
            CONSTRAINT uq_complaint_mentions_hotel_id_complaint_id_member_id_id UNIQUE (hotel_id,
            complaint_id, mentioned_membership_id, id),
            CONSTRAINT fk_complaint_mentions_comment_id FOREIGN KEY(hotel_id, complaint_id,
            comment_id) REFERENCES complaint_comments (hotel_id, complaint_id, id) ON DELETE RESTRICT
            ON UPDATE NO ACTION,
            CONSTRAINT fk_complaint_mentions_mentioned_membership_id FOREIGN KEY(hotel_id,
            mentioned_membership_id) REFERENCES hotel_memberships (hotel_id, id) ON DELETE RESTRICT ON
            UPDATE NO ACTION,
            CONSTRAINT pk_complaint_mentions PRIMARY KEY (id)
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_mention_active ON complaint_mentions (comment_id,
        mentioned_membership_id) WHERE removed_at IS NULL
    """)
    op.execute("""
        CREATE TABLE notifications (
            id UUID NOT NULL,
            hotel_id UUID NOT NULL,
            recipient_membership_id UUID NOT NULL,
            complaint_id UUID NOT NULL,
            kind VARCHAR(32) NOT NULL,
            history_event_id UUID,
            mention_id UUID,
            clock VARCHAR(16),
            threshold SMALLINT,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL,
            read_at TIMESTAMP WITH TIME ZONE,
            CONSTRAINT fk_notifications_complaint_id FOREIGN KEY(hotel_id, complaint_id) REFERENCES
            complaints (hotel_id, id) ON DELETE RESTRICT ON UPDATE NO ACTION,
            CONSTRAINT fk_notifications_recipient_membership_id FOREIGN KEY(hotel_id,
            recipient_membership_id) REFERENCES hotel_memberships (hotel_id, id) ON DELETE RESTRICT ON
            UPDATE NO ACTION,
            CONSTRAINT fk_notifications_mention_id FOREIGN KEY(hotel_id, complaint_id,
            recipient_membership_id, mention_id) REFERENCES complaint_mentions (hotel_id,
            complaint_id, mentioned_membership_id, id) ON DELETE RESTRICT ON UPDATE NO ACTION,
            CONSTRAINT fk_notifications_hotel_id FOREIGN KEY(hotel_id) REFERENCES hotels (id) ON
            DELETE RESTRICT ON UPDATE NO ACTION,
            CONSTRAINT ck_notifications_read_time CHECK (read_at IS NULL OR read_at >= created_at),
            CONSTRAINT fk_notifications_history_event_id FOREIGN KEY(hotel_id, complaint_id,
            history_event_id) REFERENCES complaint_history (hotel_id, complaint_id, id) ON DELETE
            RESTRICT ON UPDATE NO ACTION,
            CONSTRAINT ck_notifications_source_shape CHECK (CASE WHEN kind = 'MENTION' THEN mention_id
            IS NOT NULL AND history_event_id IS NULL AND clock IS NULL AND threshold IS NULL WHEN kind
            = 'THRESHOLD' THEN history_event_id IS NOT NULL AND mention_id IS NULL AND clock IS NOT
            NULL AND clock = 'STAFF_RESOLUTION' AND threshold IS NOT NULL AND threshold IN (75, 90,
            100, 150) ELSE kind IN ( 'ASSIGNED', 'ROUTED', 'TRANSFER_REQUESTED', 'SUBMITTED',
            'APPROVED', 'REJECTED', 'WITHDRAWN', 'REOPENED', 'REACTIVATED', 'CRITICAL', 'IMPROVEMENT',
            'FROZEN', 'ACTION_MISSED', 'DEADLINE_REQUIRED', 'FINAL_MISSED') AND history_event_id IS
            NOT NULL AND mention_id IS NULL AND clock IS NULL AND threshold IS NULL END),
            CONSTRAINT pk_notifications PRIMARY KEY (id)
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_notice_event ON notifications (hotel_id, recipient_membership_id, kind,
        history_event_id) WHERE kind NOT IN ('MENTION', 'THRESHOLD')
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_notice_mention ON notifications (hotel_id, recipient_membership_id,
        mention_id) WHERE kind = 'MENTION'
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_notice_threshold ON notifications (hotel_id, complaint_id,
        recipient_membership_id, history_event_id, clock, threshold) WHERE kind = 'THRESHOLD'
    """)
    op.execute("""
        CREATE INDEX ix_notice_inbox ON notifications (hotel_id, recipient_membership_id, created_at
        DESC, id DESC)
    """)


HISTORY_INSERT = (
    "id, hotel_id, complaint_id, event_number, event_type, previous_status, new_status, "
    "resolution_note, previous_values, new_values, changed_by, reason, created_at, "
    "submitted_solution, submission_event_id, decision, cancellation_code, duplicate_of_id, "
    "interim_measure, action_plan, final_due_at, requested_department_id, classification_issue_id"
)


def _grant_access():
    op.execute("REVOKE ALL ON TABLE complaint_mentions, notifications FROM PUBLIC, hotelscope_app")
    op.execute("GRANT UPDATE (working_language) ON hotels TO hotelscope_app")
    op.execute("GRANT UPDATE (complaint_type) ON complaints TO hotelscope_app")
    op.execute("GRANT UPDATE (edited_at) ON complaint_comments TO hotelscope_app")
    op.execute("REVOKE INSERT ON complaint_history FROM hotelscope_app")
    op.execute(f"GRANT INSERT ({HISTORY_INSERT}) ON complaint_history TO hotelscope_app")
    op.execute("GRANT SELECT, INSERT, UPDATE (removed_at) ON complaint_mentions TO hotelscope_app")
    op.execute("GRANT SELECT, INSERT, UPDATE (read_at) ON notifications TO hotelscope_app")


def upgrade():
    _preflight(v13=False)
    _preserve_history(before=True)
    for name, labels in NEW_TYPES.items():
        _create_enum(name, labels)
    _add_columns()
    _replace_enums(v13=True)
    _switch_policy(v13=True)
    for table, name, definition in ADDED_CONSTRAINTS:
        op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {name} {definition.strip()}")
    op.execute("""
        CREATE UNIQUE INDEX uq_history_decision ON complaint_history (submission_event_id) WHERE
        submission_event_id IS NOT NULL
    """)
    _create_inbox()
    _grant_access()
    _verify_catalog(v13=True)
    _verify_access(v13=True)
    _preserve_history(before=False)


def downgrade():
    _preflight(v13=True)
    _require_seed_only()

    # Table and column drops remove only the grants attached to those objects.
    op.execute(f"REVOKE INSERT ({HISTORY_INSERT}) ON complaint_history FROM hotelscope_app")
    op.execute("GRANT INSERT ON complaint_history TO hotelscope_app")
    op.execute("DROP TABLE notifications RESTRICT")
    op.execute("DROP TABLE complaint_mentions RESTRICT")
    op.execute("DROP INDEX uq_history_decision")
    for table, name, _ in reversed(ADDED_CONSTRAINTS):
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT {name}")
    _switch_policy(v13=False)
    _replace_enums(v13=False)
    for table, definitions in reversed(ADDITIONS.items()):
        for definition in reversed(definitions):
            op.execute(f"ALTER TABLE {table} DROP COLUMN {definition.split()[0]} RESTRICT")
    for name in reversed(NEW_TYPES):
        op.execute(f"DROP TYPE {name} RESTRICT")
    _verify_catalog(v13=False)
    _verify_access(v13=False)
