"""Cross-check the published inventory and authentication interface in the integrity project."""

import json
import os
import re
import subprocess
import sys
import unittest
from collections import Counter
from pathlib import Path

from app.database import database_url
from tests.isolated import RUN_ID, verified_engine


def cases(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from cases(item)
        else:
            yield item


def inventory():
    """Load IDs without running fixtures. Skip decorators must see ordinary discovery."""
    loader = unittest.TestLoader()
    ordinary = list(cases(loader.discover("tests")))
    migrations = list(cases(loader.discover("tests", pattern="migration_*.py")))
    if loader.errors:
        raise RuntimeError(loader.errors)
    counts = Counter()
    for case in ordinary:
        if getattr(case, "__unittest_skip__", False) or getattr(
            getattr(case, case._testMethodName), "__unittest_skip__", False
        ):
            counts["Isolated"] += 1
        elif case.__class__.__module__ == "test_health":
            counts["Health"] += 1
        else:
            counts["Offline"] += 1

    def ids(group):
        return [case.id().removeprefix("tests.") for case in group]

    return counts, ids(ordinary), ids(migrations)


@unittest.skipUnless(RUN_ID, "Requires compose.integrity.yaml")
class ReviewContracts(unittest.TestCase):
    def test_inventory(self):
        """HS44C-R02. Count distinct methods across discovery and the documented suite selectors."""
        env = os.environ.copy()
        env.pop("INTEGRITY_ID")
        counts, ordinary, migrations = json.loads(subprocess.check_output(
            [sys.executable, "-m", "tests.test_review_contracts"], env=env, timeout=30,
        ))
        guide = Path("docs/INTEGRITY_TESTS.md").read_text(encoding="utf-8")
        selectors, table = guide.split("### Automated inventory", 1)
        suites = re.findall(r"^\| `([\w.]+)` \|", selectors, re.MULTILINE)
        suites.remove("backend")
        selected = []
        for suite in suites:
            matches = [name for name in migrations if name.startswith(f"migration_{suite}.")]
            self.assertTrue(matches, suite)
            selected.extend(matches)
        self.assertCountEqual(selected, migrations)
        python_ids = ordinary + selected
        self.assertEqual(len(python_ids), len(set(python_ids)))
        self.assertEqual(sum(counts.values()), len(ordinary))

        # The Node suite declares one literal, top-level test per name. Execute it separately.
        source = Path("frontend/tests/health.test.mjs").read_text(encoding="utf-8")
        names = re.findall(r'^test\("([^"]+)",', source, re.MULTILINE)
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(len(names), len(re.findall(r"^test\b", source, re.MULTILINE)))
        counts.update({
            "Discovery": len(ordinary), "Opt-in": len(selected), "Python": len(python_ids),
            "Frontend": len(names), "Total": len(python_ids) + len(names),
        })
        published = re.findall(r"^\| ([\w-]+) \| (\d+) \|", table.split("\n### ")[0], re.MULTILINE)
        self.assertCountEqual(published, [(label, str(n)) for label, n in counts.items()])

        # HS45B-R02. Compare structured group rows, without counting summary prose.
        business = table.split("### Authenticated business checks", 1)[1].split("\n### ", 1)[0]
        groups = Counter(
            name.split(".")[1] for name in ordinary
            if name.startswith(("test_authenticated_business.", "test_authorization_regressions."))
        )
        rows = re.findall(r"^\| (\w+) \((\d+)\) \|", business, re.MULTILINE)
        self.assertCountEqual(rows, [(group, str(n)) for group, n in groups.items()])

    def test_authentication_interface(self):
        """HS44C-R03. Check ordered argument types and effective grants on the released head."""
        guide = Path("docs/AUTHENTICATION.md").read_text(encoding="utf-8")
        documented = set(re.findall(r"`(auth_\w+\([a-z,\[\]]*\))`", guide))
        owner = "hotelscope_migrator"
        engine = verified_engine(database_url.set(
            username=owner, password=os.environ["MIGRATION_PASSWORD"],
        ), owner)
        self.addCleanup(engine.dispose)
        with engine.connect() as conn:
            routines = conn.exec_driver_sql("""
                SELECT proname, oidvectortypes(proargtypes), proowner::regrole::text,
                       prosecdef, proconfig, ARRAY(
                           SELECT role FROM unnest(ARRAY['hotelscope_app', 'hotelscope_auth',
                                                        'hotelscope_operator']) role
                           WHERE has_function_privilege(role, p.oid, 'EXECUTE')
                       )
                FROM pg_proc p WHERE pronamespace = 'public'::regnamespace
            """).all()
        installed = []
        grants = {
            "auth_session_valid": "hotelscope_app",
            "auth_enroll": "hotelscope_app",
            "auth_membership_event": "hotelscope_app",
            **dict.fromkeys(("auth_suspend", "auth_reinstate", "auth_refer", "auth_grant_manager"),
                            "hotelscope_operator"),
            **dict.fromkeys(("auth_manager_count", "auth_usable", "auth_unsettled", "auth_referral_key")),
            "auth_lookup_versioned": "hotelscope_auth",
            "auth_session_issue_checked": "hotelscope_auth",
            "auth_create_pending": "hotelscope_operator",
            "auth_operator_receipt": "hotelscope_operator",
            "auth_code_issue": "hotelscope_operator",
            "auth_replacement_issue": "hotelscope_operator",
            "auth_compromise": "hotelscope_operator",
            "auth_replacement_credential": "hotelscope_auth",
            **dict.fromkeys(("auth_apply_suspension", "auth_current_suspension", "auth_replacement_required",
                             "auth_issue_grant", "auth_order_event")),
            "auth_code_eligible": None,
            **dict.fromkeys((
                "auth_lookup", "auth_rehash", "auth_session_issue", "auth_session_lookup",
                "auth_session_credential", "auth_session_touch", "auth_session_logout", "auth_session_logout_all",
                "auth_password_change", "auth_code_proof", "auth_code_redeem",
            ), "hotelscope_auth"),
            **dict.fromkeys(("auth_guard_transition", "auth_window_open", "auth_lock_session", "auth_end_sessions")),
        }
        self.assertCountEqual([row[0] for row in routines], grants.keys())
        for name, args, actual_owner, definer, config, callers in routines:
            args = args.replace("timestamp with time zone", "timestamptz").replace(", ", ",")
            installed.append(f"{name}({args})")
            self.assertEqual(actual_owner, owner)
            self.assertEqual(config, ["search_path=pg_catalog, pg_temp"])
            self.assertEqual(definer, grants[name] is not None, name)
            self.assertEqual(callers, [grants[name]] if grants[name] else [], name)
        self.assertIn("auth_window_open(timestamptz,timestamptz,timestamptz,timestamptz)", installed)
        self.assertCountEqual(documented, installed)


if __name__ == "__main__":
    print(json.dumps(inventory()))
