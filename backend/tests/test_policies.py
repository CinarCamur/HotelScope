"""Offline authorization, input and disposable-runner checks."""

import unittest
from dataclasses import replace
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

from sqlalchemy import URL

from app.business.errors import InvalidInput
from app.business.policies import Actor, ComplaintScope, RoleCode
from app.business.schemas import ComplaintLookup, ReviewLookup
from app.models.enums import ComplaintStatus
from tests import isolated


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.staff = Actor(uuid4(), uuid4(), uuid4(), uuid4(), RoleCode.STAFF)
        self.ticket = ComplaintScope(
            self.staff.hotel_id, self.staff.department_id, None, ComplaintStatus.OPEN,
        )

    def test_intake_and_original_are_distinct_permissions(self):
        for role, review, manual, original in (
            (RoleCode.HOTEL_MANAGER, True, True, True),
            (RoleCode.DEPARTMENT_MANAGER, True, False, False),
            (RoleCode.STAFF, False, False, False),
            (RoleCode.RECEPTIONIST, True, True, False),
        ):
            with self.subTest(role=role):
                actor = replace(self.staff, role=role)
                self.assertEqual(actor.can_submit_review(with_complaints=False), review)
                self.assertEqual(actor.can_submit_review(with_complaints=True), manual)
                self.assertEqual(actor.can_read_original(), original)

    def test_claim_requires_active_work_and_empty_assignment(self):
        for role in (RoleCode.STAFF, RoleCode.DEPARTMENT_MANAGER):
            actor = replace(self.staff, role=role)
            for status in ComplaintStatus:
                with self.subTest(role=role, status=status):
                    ticket = replace(self.ticket, status=status)
                    self.assertEqual(ticket.can_claim(actor), status in {
                        ComplaintStatus.OPEN, ComplaintStatus.IN_PROGRESS, ComplaintStatus.REOPENED,
                    })
                    self.assertFalse(replace(ticket, assigned_to=uuid4()).can_claim(actor))

    def test_owner_requires_current_membership_and_same_team(self):
        ticket = replace(self.ticket, assigned_to=self.staff.membership_id)
        self.assertTrue(ticket.owns(self.staff))
        self.assertFalse(ticket.owns(replace(self.staff, membership_id=uuid4())))
        for changes in (dict(hotel_id=uuid4()), dict(department_id=uuid4()),
                        dict(department_id=None)):
            with self.subTest(changes=changes):
                self.assertFalse(replace(ticket, **changes).owns(self.staff))
                self.assertFalse(replace(self.ticket, **changes).can_claim(self.staff))

    def test_supervision_and_ownership_are_independent(self):
        for role in RoleCode:
            with self.subTest(role=role):
                actor = replace(self.staff, role=role)
                self.assertEqual(self.ticket.can_supervise(actor), role in {
                    RoleCode.HOTEL_MANAGER, RoleCode.DEPARTMENT_MANAGER,
                })
                self.assertFalse(replace(self.ticket, hotel_id=uuid4()).can_supervise(actor))
                self.assertEqual(self.ticket.can_claim(actor), role in {
                    RoleCode.DEPARTMENT_MANAGER, RoleCode.STAFF,
                })
                self.assertEqual(replace(self.ticket, assigned_to=actor.membership_id).owns(actor),
                                 self.ticket.can_claim(actor))

    def test_lookup_rejects_authority_claims_and_unexpected_fields(self):
        for schema, key in ((ReviewLookup, "review_id"), (ComplaintLookup, "complaint_id")):
            request = {"hotel_id": str(uuid4()), key: str(uuid4())}
            self.assertEqual(schema.parse(request).hotel_id, UUID(request["hotel_id"]))
            for field in ("user_id", "role", "membership_id", "department_id", "assigned_to",
                          "is_owner", "created_by", "idempotency_key"):
                with self.subTest(field=field), self.assertRaises(InvalidInput) as caught:
                    schema.parse({**request, field: "private value"})
                self.assertNotIn("private value", str(caught.exception))

    def test_lookup_requires_both_uuid4_identifiers(self):
        for data in ({}, {"hotel_id": uuid4()}, {"review_id": uuid4()},
                     {"hotel_id": "invalid", "review_id": uuid4()},
                     {"hotel_id": uuid4(), "review_id": UUID(int=0)}):
            with self.subTest(data=data), self.assertRaises(InvalidInput):
                ReviewLookup.parse(data)


class IsolationTests(unittest.TestCase):
    @patch.object(isolated, "RUN_ID", "a" * 32)
    def test_refuse_development_settings_before_connecting(self):
        role = "hotelscope_app"
        url = URL.create("postgresql+psycopg", host="integrity-db", username=role,
                         database=f"hs_integrity_{isolated.RUN_ID}")
        with patch.object(isolated.sa, "create_engine") as create:
            for wrong in (url.set(host="db"), url.set(database="hotelscope"),
                          url.set(username="hotelscope_migrator")):
                with self.subTest(url=wrong), self.assertRaises(RuntimeError):
                    isolated.verified_engine(wrong, role)
            with patch.object(isolated, "RUN_ID", None), self.assertRaises(RuntimeError):
                isolated.verified_engine(url, role)
            create.assert_not_called()

    @patch.object(isolated, "RUN_ID", "a" * 32)
    def test_reject_wrong_server_even_with_a_matching_url(self):
        role = "hotelscope_app"
        expected = [f"hs_integrity_{isolated.RUN_ID}", role, 17, isolated.RUN_ID, "integrity_admin"]
        conn = Mock()
        for index, wrong in enumerate(("hotelscope", "other", 16, None, "postgres")):
            row = expected.copy()
            row[index] = wrong
            conn.exec_driver_sql.return_value.one.return_value = tuple(row)
            with self.subTest(index=index), self.assertRaises(RuntimeError):
                isolated.check_server(conn, role)
