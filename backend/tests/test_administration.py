"""Administrative operations on committed, disposable PostgreSQL 17 fixtures."""

import asyncio
import os
import re
from contextlib import contextmanager
from unittest.mock import patch
from uuid import UUID, uuid4

import psycopg
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app import models as m
from app.authentication import operator, sessions
from app.authentication.credentials import InvalidCredentials
from app.business.access import AccessService
from app.business.deactivation import DeactivationService
from app.business.discussion import DiscussionService
from app.business.errors import AccessDenied, BusinessError, Conflict, InvalidInput, NotFound
from app.business.inbox import InboxService
from app.business.intake import IntakeService
from app.business.lifecycle import LifecycleService
from app.business.memberships import MembershipService
from app.business.queues import QueueService
from app.business.sessions import business_engine
from app.business.work import WorkService
from app.database import database_url
from tests import test_account_codes as codes
from tests.isolated import user, verified_engine
from tests.test_authenticated_business import AuthenticatedFixture, statements
from tests.test_business_access import SyntheticIdentity


MANAGER = "SELECT public.auth_grant_manager(%s,%s,%s,%s,%s)"
REFER = "SELECT public.auth_refer(%s,%s,%s,%s,%s)"
SUSPEND = "SELECT public.auth_suspend(%s,%s,%s,%s)"
REINSTATE = "SELECT public.auth_reinstate(%s,%s,%s,%s,%s)"


class AdminFixture(AuthenticatedFixture):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        role = "hotelscope_operator"
        cls.tool = verified_engine(database_url.set(
            username=role, password=os.environ["INTEGRITY_OPERATOR_PASSWORD"],
        ), role)
        cls.addClassCleanup(cls.tool.dispose)

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.operator = uuid4()
        self.admin = MembershipService(self.identity)
        self.position = self.site | dict(role="STAFF", department_id=self.team.id)
        self.depart = self.site | dict(membership_id=self.manager.id, reason="Leaving")
        self.change_staff = self.site | dict(membership_id=self.staff.id, reason="Move",
                                              role="DEPARTMENT_MANAGER", department_id=self.team.id)

    def person(self, *, active=True, activated=True, deleted=False):
        account = user(f"{uuid4()}@example.invalid")
        account.id = uuid4()
        account.password_hash = self.verifier
        account.is_active = active
        if deleted:
            account.deleted_at = self.now
            account.deleted_by = self.manager.user_id
        self.save(account)
        if activated:
            account.activated_at = self.db.scalar(sa.select(sa.func.clock_timestamp()))
        self.db.commit()
        return account.id

    def call(self, query, *args, request=None):
        with self.tool.begin() as conn:
            conn.exec_driver_sql("SET LOCAL statement_timeout = '8s'")
            return conn.exec_driver_sql(query, (*args, self.operator, request or uuid4())).scalar_one()

    def refer(self, subject, site=None):
        secret, digest = sessions._generate()
        self.assertTrue(self.call(REFER, subject, site or self.local.id, digest))
        return secret.get_secret_value()

    def audit(self, subject):
        with Session(self.owner) as db:
            return db.scalars(sa.select(m.AuthEvent).where(
                m.AuthEvent.subject_user_id == subject,
            ).order_by(m.AuthEvent.occurred_at, m.AuthEvent.event_type)).all()

    def account(self, subject):
        with self.owner.connect() as conn:
            return conn.execute(sa.select(m.User.__table__).where(m.User.id == subject)).one()

    def members(self, subject):
        with self.owner.connect() as conn:
            return conn.execute(sa.select(m.HotelMembership.__table__).where(
                m.HotelMembership.user_id == subject,
            ).order_by(m.HotelMembership.id)).all()

    @contextmanager
    def fail_event(self, kind):
        with self.owner.begin() as conn:
            conn.exec_driver_sql("ALTER TABLE auth_events ADD CONSTRAINT reject_administration "
                                 f"CHECK (event_type <> '{kind}') NOT VALID")
        try:
            yield
        finally:
            with self.owner.begin() as conn:
                conn.exec_driver_sql("ALTER TABLE auth_events DROP CONSTRAINT reject_administration")

    async def pending(self, *, owner=False):
        flow = LifecycleService(self.identity)
        number = 2
        if owner:
            number = (await WorkService(self.identity).assign(self.assign)).event_number
        classified = await WorkService(self.identity).classify(self.change | dict(
            expected_event_number=number, severity="HIGH", complaint_type="OPERATIONAL", confirm=True,
        ))
        started = await flow.start(self.ticket | dict(expected_event_number=classified.event_number))
        submitted = await flow.submit(self.ticket | dict(expected_event_number=started.event_number,
                                                        solution="Synthetic repair"))
        detail = await QueueService(self.identity).detail(self.ticket)
        return self.ticket | dict(expected_event_number=submitted.event_number,
                                  submission_event_id=detail.submission_event_id)


class HotelAdministration(AdminFixture):
    async def test_bootstrap_then_emergency_and_verified_recovery(self):
        subject = self.person()
        before = self.account(subject)
        site = self.foreign.id
        first = self.call(MANAGER, subject, site, 0)
        self.assertIsInstance(first, UUID)
        self.assertIsNone(self.call(MANAGER, self.person(), site, 1))
        self.assertIsNone(self.call(MANAGER, self.person(), site, 0))
        row, = self.members(subject)
        self.assertEqual((row.role_id, row.department_id), (self.roles["HOTEL_MANAGER"], None))
        identity, _ = await self.login(row)
        await DeactivationService(identity).deactivate_membership(dict(
            hotel_id=site, membership_id=first, emergency=True, reason="Incident",
        ))
        self.assertIsNone(self.call(MANAGER, subject, site, 0))
        self.assertIsNone(self.call(MANAGER, subject, site, 2))
        fresh = self.call(MANAGER, subject, site, 1)
        self.assertNotEqual(fresh, first)
        self.assertEqual({m.id: m.is_active for m in self.members(subject)}, {first: False, fresh: True})
        self.assertTrue(self.account(subject).password_hash == before.password_hash)
        self.assertEqual(before.activated_at, self.account(subject).activated_at)
        self.assertEqual([(e.event_type, e.membership_id, e.operator_ref) for e in self.audit(subject)
                          if e.hotel_id], [("HOTEL_BOOTSTRAP", first, self.operator),
                                          ("MEMBERSHIP_EMERGENCY", first, None),
                                          ("HOTEL_RECOVERY", fresh, self.operator)])

    async def test_recovery_cannot_promote_an_existing_employee(self):
        staff, _ = await self.login(self.staff)
        await self.login(self.lead)
        replacement = self.lead.user_id
        await self.admin.close(self.depart | dict(membership_id=self.lead.id))
        former, = self.members(replacement)
        self.assertFalse(former.is_active)
        await DeactivationService(self.identity).deactivate_membership(self.depart | dict(emergency=True))
        target, site = self.staff.user_id, self.local.id
        before = self.evidence(m.HotelMembership)
        # Even a verified employee with no assignments cannot be promoted
        # by the operator. There is no automatic fallback to another person.
        self.assertIsNone(self.db.get(m.Complaint, self.ticket["complaint_id"]).assigned_to)
        self.assertIsNone(self.call(MANAGER, target, site, 1))
        rejected = codes.Operator.cli(self, "recover-hotel", self.operator, target, site, 1,
                                      f"recover-hotel {target} {site} no-eligible-manager 1", success=False)
        self.assertIn("stop and escalate", rejected)
        self.assertNotIn("Manager membership:", rejected)
        self.assertEqual(before, self.evidence(m.HotelMembership))
        self.assertFalse(any(e.hotel_id for e in self.audit(target)))
        self.assertEqual(self.members(target)[0].role_id, self.roles["STAFF"])

        codes.Operator.cli(self, "recover-hotel", self.operator, replacement, site, 1,
                           f"recover-hotel {replacement} {site} no-eligible-manager 1")
        rows = self.members(replacement)
        self.assertIn(former, rows)
        manager, = [row for row in rows if row.is_active]
        self.assertNotEqual(manager.id, former.id)
        self.assertEqual((manager.role_id, manager.department_id), (self.roles["HOTEL_MANAGER"], None))
        grant, = [e for e in self.audit(replacement) if e.event_type == "HOTEL_RECOVERY"]
        self.assertEqual((grant.membership_id, grant.operator_ref), (manager.id, self.operator))

        # Only the recovered manager can now act through the ordinary workflow.
        self.identity, _ = await self.login(manager)
        admin = MembershipService(self.identity)
        decision = await self.pending(owner=True)
        promotion = self.change_staff | dict(role="HOTEL_MANAGER", department_id=None)
        frozen = self.evidence(m.HotelMembership)
        with self.assertRaises(Conflict):
            await admin.replace(promotion)
        self.assertEqual(frozen, self.evidence(m.HotelMembership))
        await LifecycleService(self.identity).withdraw(decision | dict(reason="Settlement"))
        fresh = await admin.replace(promotion)
        self.db.expire_all()
        promoted = self.db.get(m.HotelMembership, fresh)
        self.assertEqual((promoted.user_id, promoted.role_id), (target, self.roles["HOTEL_MANAGER"]))
        ticket = self.db.get(m.Complaint, self.ticket["complaint_id"])
        self.assertIsNone(ticket.assigned_to)
        self.assertEqual(ticket.history[-1].assignment.previous_assignee_id, self.staff.id)
        self.assertEqual(ticket.history[-1].changed_by, manager.id)
        change, = [e for e in self.audit(target) if e.event_type == "MEMBERSHIP_REPLACE"]
        self.assertEqual((change.membership_id, change.actor_user_id, change.operator_ref),
                         (fresh, replacement, None))
        await QueueService(staff).queue(self.site)

    async def test_ineligible_targets_and_unresolved_contacts(self):
        site = self.foreign.id
        for subject in (self.person(active=False, activated=False), self.person(active=False),
                        self.person(activated=False), self.person(active=False, deleted=True), uuid4()):
            self.assertIsNone(self.call(MANAGER, subject, site, 0))
            self.assertFalse(self.call(REFER, subject, self.local.id, sessions._generate()[1]))
            self.assertFalse(self.members(subject))
        for address in ("unknown@example.invalid", *(self.account(key).email for key in (
                self.person(active=False, activated=False), self.person(active=False), self.person(),
                self.manager.user_id))):
            with statements() as trace:
                self.assertIsNone(await self.admin.enroll(self.position | dict(email=address)))
            self.assertFalse(any("email" in sql or "auth_enroll" in sql for _, _, sql in trace))
        with self.assertRaises(InvalidInput):
            await self.admin.enroll(self.position | dict(user_id=self.person()))

    async def test_scoped_referral_and_fresh_reemployment(self):
        subject = self.person()
        self.member("HOTEL_MANAGER", site=self.foreign, user_id=subject)
        self.db.commit()
        elsewhere, = self.members(subject)
        before = self.account(subject)
        stale = self.refer(subject)
        invitation = self.position | dict(referral=self.refer(subject))
        self.assertIsNone(await self.admin.enroll(self.position | dict(referral=stale)))
        first = await self.admin.enroll(invitation)
        self.assertIsInstance(first, UUID)
        self.assertIsNone(await self.admin.enroll(invitation))
        self.assertFalse(self.call(REFER, subject, self.local.id, sessions._generate()[1]))
        superseded, issued, created = self.audit(subject)
        self.assertNotEqual(superseded.request_id, created.request_id)
        self.assertEqual((issued.operator_ref, created.actor_user_id, created.membership_id, created.hotel_id),
                         (self.operator, self.manager.user_id, first, self.local.id))
        self.assertEqual(issued.request_id, created.request_id)
        await self.admin.close(self.depart | dict(membership_id=first))
        self.assertIsNone(await self.admin.enroll(invitation))
        fresh = await self.admin.enroll(self.site | dict(role="HOTEL_MANAGER", referral=self.refer(subject)))
        rows = self.members(subject)
        self.assertIn(elsewhere, rows)
        self.assertEqual({m.id: m.is_active for m in rows if m.hotel_id == self.local.id},
                         {first: False, fresh: True})
        self.assertTrue(self.account(subject) == before)

    async def test_foreign_scope_shapes_and_stale_authorization(self):
        subject = self.person()
        # Seed an expired, otherwise valid referral without changing the
        # server clock or editing append-only security history.
        old, digest = sessions._generate()
        with self.owner.begin() as conn:
            conn.exec_driver_sql("""
                INSERT INTO auth_events(id,occurred_at,request_id,event_type,outcome,
                                        subject_user_id,operator_ref,hotel_id)
                VALUES (auth_referral_key(%s,%s),clock_timestamp() - interval '24 hours',
                        gen_random_uuid(),'ENROLLMENT','SUCCESS',%s,%s,%s)
            """, (self.local.id, digest, subject, self.operator, self.local.id))
        self.assertIsNone(await self.admin.enroll(self.position | dict(referral=old.get_secret_value())))
        key = self.refer(subject)
        other = self.member("HOTEL_MANAGER", site=self.foreign)
        self.db.commit()
        foreign, _ = await self.login(other)
        self.assertIsNone(await MembershipService(foreign).enroll(dict(
            hotel_id=self.foreign.id, role="HOTEL_MANAGER", referral=key,
        )))
        self.assertIsNone(self.call(MANAGER, subject, self.foreign.id, 1))
        with self.assertRaises(AccessDenied):
            await self.admin.enroll(dict(hotel_id=self.foreign.id, role="HOTEL_MANAGER", referral=key))
        outside = self.save(m.Department(hotel_id=self.foreign.id, code="OUT", name="Foreign"))
        self.db.commit()
        with self.assertRaises(InvalidInput):
            await self.admin.enroll(self.position | dict(department_id=outside.id, referral=key))
        self.other.is_active = False
        self.db.commit()
        for role, team in (("HOTEL_MANAGER", self.team.id), ("STAFF", None), ("RECEPTIONIST", uuid4()),
                           ("DEPARTMENT_MANAGER", self.other.id), ("ADMIN", None)):
            with self.assertRaises(InvalidInput):
                await self.admin.enroll(self.site | dict(role=role, department_id=team, referral=key))
        request = uuid4()
        self.assertTrue(self.call(SUSPEND, subject, True, request=request))
        self.assertIsNone(await self.admin.enroll(self.position | dict(referral=key)))
        self.assertTrue(self.call(REINSTATE, subject, request, []))
        self.assertIsNone(await self.admin.enroll(self.position | dict(referral=key)))
        self.assertFalse(self.members(subject))
        # The expired row is outside the issuance window. Four more succeed.
        for _ in range(4):
            key = self.refer(subject)
        self.assertFalse(self.call(REFER, subject, self.local.id, sessions._generate()[1]))
        self.assertIsInstance(await self.admin.enroll(self.position | dict(referral=key)), UUID)

    async def test_authority_and_foreign_membership_isolation(self):
        staff, _ = await self.login(self.staff)
        foreign = self.member("HOTEL_MANAGER", site=self.foreign)
        self.db.commit()
        for method, data in (("replace", self.change_staff), ("close", self.depart),
                             ("enroll", self.position | dict(referral=self.refer(self.person())))):
            for identity, error in ((SyntheticIdentity(self.manager.user_id), InvalidCredentials),
                                    (staff, AccessDenied)):
                with self.assertRaises(error):
                    await getattr(MembershipService(identity), method)(data)
            with self.assertRaises(InvalidInput):
                await getattr(self.admin, method)(data | dict(actor_user_id=self.manager.user_id))
        with self.assertRaises(NotFound):
            await self.admin.replace(self.change_staff | dict(membership_id=foreign.id))
        with self.assertRaises(NotFound):
            await self.admin.close(self.depart | dict(membership_id=foreign.id))

    async def test_replacement_repairs_assignment_without_transferring_notes_or_inbox(self):
        staff, _ = await self.login(self.staff)
        await WorkService(self.identity).assign(self.assign)
        note = await DiscussionService(staff).add(self.ticket | dict(content="Original"))
        notice, = (await InboxService(staff).inbox(self.site)).items
        role = await self.admin.replace(self.change_staff)
        self.assertNotEqual(role, self.staff.id)
        self.db.expire_all()
        old = self.db.get(m.HotelMembership, self.staff.id)
        self.assertEqual((old.role_id, old.department_id, old.is_active),
                         (self.roles["STAFF"], self.team.id, False))
        ticket = self.db.get(m.Complaint, self.ticket["complaint_id"])
        self.assertIsNone(ticket.assigned_to)
        self.assertEqual(ticket.history[-1].assignment.previous_assignee_id, old.id)
        self.assertEqual(ticket.history[-1].changed_by, self.manager.id)
        self.assertFalse((await InboxService(staff).inbox(self.site)).items)
        with self.assertRaises(NotFound):
            await InboxService(staff).detail(self.site | dict(notification_id=notice.notification_id))
        with self.assertRaises(AccessDenied):
            await DiscussionService(staff).edit(self.ticket | dict(
                comment_id=note.comment_id, expected_content=note.content, expected_updated_at=note.updated_at,
                content="Changed", mentions=[],
            ))
        with self.assertRaises(Conflict):
            await self.admin.replace(self.change_staff)
        closed, replaced = [e for e in self.audit(old.user_id) if e.hotel_id]
        self.assertEqual((closed.membership_id, replaced.membership_id), (old.id, role))
        self.assertEqual(closed.request_id, replaced.request_id)

    async def test_department_change_drops_old_receipt_rights(self):
        identity, _ = await self.login(self.reception)
        receipt = await IntakeService(identity).submit_review(self.data | dict(idempotency_key=uuid4(),
                                                                              complaints=[]))
        lookup = self.site | dict(review_id=receipt.review_id)
        self.assertEqual((await AccessService(identity).receipt(lookup)).review_id, receipt.review_id)
        fresh = await self.admin.replace(self.change_staff | dict(
            membership_id=self.reception.id, role="RECEPTIONIST", department_id=self.other.id,
        ))
        self.assertEqual(self.db.get(m.HotelMembership, fresh).department_id, self.other.id)
        with self.assertRaises(NotFound):
            await AccessService(identity).receipt(lookup)

    async def test_independent_review_survives_real_manager_demotion(self):
        second = self.member("HOTEL_MANAGER")
        self.db.commit()
        independent, _ = await self.login(second)
        decision = await self.pending()
        await self.admin.replace(self.change_staff | dict(membership_id=self.manager.id))
        service = LifecycleService(self.identity)
        with self.assertRaises(AccessDenied):
            await service.approve(decision)
        with self.assertRaises(AccessDenied):
            await service.reject(decision | dict(reason="Same person"))
        await LifecycleService(independent).approve(decision)

    async def test_frozen_owner_blocks_planned_changes_until_settled(self):
        await self.login(self.staff)
        decision = await self.pending(owner=True)
        before = self.evidence(m.HotelMembership)
        with self.assertRaises(Conflict):
            await self.admin.close(self.depart | dict(membership_id=self.staff.id))
        with self.assertRaises(Conflict):
            await self.admin.replace(self.change_staff)
        self.assertFalse(self.call(SUSPEND, self.staff.user_id, False))
        self.assertEqual(before, self.evidence(m.HotelMembership))
        await LifecycleService(self.identity).withdraw(decision | dict(reason="Settlement"))
        await self.admin.close(self.depart | dict(membership_id=self.staff.id))
        self.assertTrue(self.call(SUSPEND, self.staff.user_id, False))

    async def test_last_manager_excludes_unusable_authorities(self):
        for key in (self.person(activated=False), self.person(active=False), self.person(active=False, deleted=True),
                    self.person(active=False, activated=False)):
            self.member("HOTEL_MANAGER", user_id=key)
        self.close_membership(self.member("HOTEL_MANAGER", user_id=self.person()))
        self.member("HOTEL_MANAGER", self.team, user_id=self.person())
        self.db.commit()
        with self.assertRaises(Conflict):
            await self.admin.close(self.depart)
        with self.assertRaises(Conflict):
            await self.admin.replace(self.change_staff | dict(membership_id=self.manager.id))
        self.assertFalse(self.call(SUSPEND, self.manager.user_id, False))
        self.assertTrue(self.account(self.manager.user_id).is_active)
        self.assertFalse(any(e.hotel_id for e in self.audit(self.manager.user_id)))

    async def test_failed_replacement_and_enrollment_evidence_roll_back(self):
        await self.login(self.staff)
        await WorkService(self.identity).assign(self.assign)
        subject = self.person()
        invitation = self.position | dict(referral=self.refer(subject))
        before = self.evidence(m.HotelMembership)
        with self.fail_event("MEMBERSHIP_REPLACE"), self.assertRaises(BusinessError) as exc:
            await self.admin.replace(self.change_staff)
        self.assert_clean_business_error(exc.exception, "Update failed")
        with self.fail_event("MEMBERSHIP_CREATE"), self.assertRaises(BusinessError):
            await self.admin.enroll(invitation)
        self.assertEqual(before, self.evidence(m.HotelMembership))
        self.assertFalse(any(e.hotel_id for e in self.audit(self.staff.user_id)))
        self.assertIsInstance(await self.admin.enroll(invitation), UUID)


class AccountAdministration(AdminFixture):
    def grant(self, subject, purpose="PASSWORD_RESET"):
        secret, digest = sessions._generate()
        self.assertTrue(self.call(codes.ISSUE, subject, purpose, digest))
        return secret.get_secret_value()

    def security(self, subject):
        with self.owner.connect() as conn:
            return [conn.execute(sa.select(table.__table__).where(
                column == subject,
            ).order_by(table.id)).all() for table, column in (
                (m.User, m.User.id), (m.AuthSession, m.AuthSession.user_id),
                (m.AuthToken, m.AuthToken.user_id), (m.AuthEvent, m.AuthEvent.subject_user_id),
            )]

    async def test_multi_hotel_suspension_and_individual_reconciliation(self):
        subject = self.manager.user_id
        foreign = self.member("HOTEL_MANAGER", site=self.foreign, user_id=subject)
        self.member("HOTEL_MANAGER", user_id=self.person())
        self.db.commit()
        _, second = await self.login(self.manager)
        code = self.grant(subject)
        before = self.security(subject)
        self.assertFalse(self.call(SUSPEND, subject, False))
        self.assertTrue(self.security(subject) == before)
        reference = uuid4()
        self.assertTrue(self.call(SUSPEND, subject, True, request=reference))
        for site in (self.local.id, self.foreign.id):
            with self.assertRaises(InvalidCredentials):
                await QueueService(self.identity).queue(dict(hotel_id=site))
        account, devices, tokens, _ = self.security(subject)
        self.assertFalse(account[0].is_active)
        self.assertEqual(len(devices), 2)
        self.assertTrue(all(s.revoked_at and s.revocation_reason == "EMERGENCY" for s in devices))
        self.assertTrue(tokens[0].revoked_at)
        suspension = self.audit(subject)[-1]
        self.assertEqual((suspension.event_type, suspension.reason_code, suspension.operator_ref),
                         ("SUSPENSION", "EMERGENCY", self.operator))
        retained = [foreign.id, self.manager.id]
        for rejected in ([], retained[:1], retained + [foreign.id], retained + [uuid4()]):
            self.assertFalse(self.call(REINSTATE, subject, reference, rejected))
        self.assertFalse(self.call(REINSTATE, subject, uuid4(), retained))
        self.assertFalse(self.account(subject).is_active)
        self.assertTrue(self.call(REINSTATE, subject, reference, retained))
        self.assertFalse(self.call(REINSTATE, subject, reference, retained))
        self.assertEqual(self.account(subject).activated_at, before[0][0].activated_at)
        self.assertEqual({m.id for m in self.members(subject) if m.is_active}, set(retained))
        restore, = [e for e in self.audit(subject) if e.event_type == "RESTORATION"]
        decisions = [e for e in self.audit(subject) if e.event_type == "ENROLLMENT"]
        self.assertEqual({e.membership_id for e in decisions}, set(retained))
        self.assertTrue(all(e.operator_ref == self.operator and e.request_id == restore.request_id
                            and e.reason_code == "RESTORE" for e in decisions))
        for previous in (self.secret, second):
            self.assertIsNone(await self.auth.lookup(previous))
        with self.assertRaises(InvalidCredentials):
            await self.auth.redeem(purpose="PASSWORD_RESET", code=code, new_password=codes.NEW)
        fresh, _ = await self.login(self.manager)
        for site in (self.local.id, self.foreign.id):
            await QueueService(fresh).queue(dict(hotel_id=site))

    async def test_planned_multi_hotel_disable_requires_local_settlement_and_other_managers(self):
        await self.login(self.staff)
        subject = self.staff.user_id
        self.member("HOTEL_MANAGER", site=self.foreign, user_id=subject)
        self.db.commit()
        await WorkService(self.identity).assign(self.assign)
        self.assertFalse(self.call(SUSPEND, subject, False))
        self.member("HOTEL_MANAGER", site=self.foreign, user_id=self.person())
        self.db.commit()
        self.assertFalse(self.call(SUSPEND, subject, False))
        await self.admin.close(self.depart | dict(membership_id=self.staff.id))
        self.assertTrue(self.call(SUSPEND, subject, False))
        self.assertFalse(self.account(subject).is_active)
        devices = self.security(subject)[1]
        self.assertEqual([row.revocation_reason for row in devices], ["SUSPENSION"])

    async def test_rejected_membership_requires_local_closure_and_fresh_grant(self):
        await self.login(self.staff)
        subject = self.staff.user_id
        reference = uuid4()
        self.assertTrue(self.call(SUSPEND, subject, True, request=reference))
        self.assertFalse(self.call(REINSTATE, subject, reference, []))
        await self.admin.close(self.depart | dict(membership_id=self.staff.id))
        self.assertFalse(self.call(REINSTATE, subject, reference, [self.staff.id]))
        self.assertTrue(self.call(REINSTATE, subject, reference, []))
        identity, _ = await self.login(self.staff)
        with self.assertRaises(AccessDenied):
            await QueueService(identity).queue(self.site)
        new = await self.admin.enroll(self.position | dict(referral=self.refer(subject)))
        self.assertIsInstance(new, UUID)
        self.assertNotEqual(new, self.staff.id)
        await QueueService(identity).queue(self.site)

    async def test_ineligible_retained_access_and_stale_suspension(self):
        await self.login(self.staff)
        subject = self.staff.user_id
        first, latest = uuid4(), uuid4()
        self.assertTrue(self.call(SUSPEND, subject, False, request=first))
        self.assertTrue(self.call(SUSPEND, subject, True, request=latest))
        self.assertFalse(self.call(REINSTATE, subject, first, [self.staff.id]))
        for row in (self.team, self.local):
            row.is_active = False
            self.db.commit()
            self.assertFalse(self.call(REINSTATE, subject, latest, [self.staff.id]))
            row.is_active = True
            self.db.commit()
        self.assertTrue(self.call(REINSTATE, subject, latest, [self.staff.id]))
        self.assertEqual([e.reason_code for e in self.audit(subject) if e.event_type == "SUSPENSION"],
                         ["PLANNED", "EMERGENCY"])

    async def test_pending_inactive_and_deleted_accounts_never_implicitly_activate(self):
        subject = uuid4()
        with self.tool.begin() as conn:
            conn.exec_driver_sql("""
                SELECT auth_create_pending(%s,'New','Person',%s,%s,%s,%s)
            """, (subject, f"{subject}@example.invalid", self.verifier, self.operator, uuid4()))
        code = self.grant(subject, "ACTIVATION")
        request = uuid4()
        self.assertTrue(self.call(SUSPEND, subject, True, request=request))
        self.assertTrue(self.security(subject)[2][0].revoked_at)
        self.assertFalse(self.call(REINSTATE, subject, request, []))
        self.assertFalse(self.call(codes.ISSUE, subject, "ACTIVATION", sessions._generate()[1]))
        with self.assertRaises(InvalidCredentials):
            await self.auth.redeem(purpose="ACTIVATION", code=code, new_password=codes.NEW)
        self.assertIsNone(self.account(subject).activated_at)
        legacy = self.person(activated=False)
        self.assertTrue(self.call(SUSPEND, legacy, False, request=request))
        self.assertFalse(self.call(REINSTATE, legacy, request, []))
        deleted = self.person(active=False, deleted=True)
        self.assertFalse(self.call(SUSPEND, deleted, True))
        self.assertFalse(self.call(REINSTATE, deleted, request, []))
        unsupported = self.person()
        self.assertTrue(self.call(SUSPEND, unsupported, True, request=request))
        with self.owner.begin() as conn:
            conn.exec_driver_sql("UPDATE users SET password_hash='unusable' WHERE id=%s", (unsupported,))
        before = self.security(unsupported)
        self.assertFalse(self.call(REINSTATE, unsupported, request, []))
        self.assertTrue(before == self.security(unsupported))

    async def test_emergency_ignores_corrupt_ledger_and_preserves_frozen_work(self):
        staff, secret = await self.login(self.staff)
        subject = self.staff.user_id
        await self.pending(owner=True)
        with self.owner.begin() as conn:
            conn.exec_driver_sql("DELETE FROM complaint_assignment_history WHERE new_assignee_id=%s",
                                 (self.staff.id,))
        reference = uuid4()
        before = self.evidence(m.HotelMembership)
        self.assertFalse(self.call(SUSPEND, subject, False))
        self.assertTrue(self.call(SUSPEND, subject, True, request=reference))
        self.assertIsNone(await self.auth.lookup(secret))
        with self.assertRaises(InvalidCredentials):
            await QueueService(staff).detail(self.ticket)
        self.assertFalse(self.call(REINSTATE, subject, reference, [self.staff.id]))
        self.assertEqual(before, self.evidence(m.HotelMembership))
        self.assertTrue((await QueueService(self.identity).detail(self.ticket)).cleanup_required)

    async def test_mandatory_revocation_and_reconciliation_failure_is_atomic(self):
        subject = self.manager.user_id
        self.grant(subject)
        before = self.security(subject)
        with self.fail_event("SUSPENSION"), self.assertRaises(sa.exc.IntegrityError):
            self.call(SUSPEND, subject, True)
        self.assertTrue(before == self.security(subject))
        self.assertEqual(await self.auth.lookup(self.secret), self.identity)
        request = uuid4()
        self.assertTrue(self.call(SUSPEND, subject, True, request=request))
        suspended = self.security(subject)
        for event in ("ENROLLMENT", "RESTORATION"):
            with self.fail_event(event), self.assertRaises(sa.exc.IntegrityError):
                self.call(REINSTATE, subject, request, [self.manager.id])
            self.assertTrue(suspended == self.security(subject))

    async def test_prepared_login_and_redemption_fail_after_suspend_restore_cycle(self):
        subject = self.manager.user_id
        address = self.account(subject).email
        secret = self.grant(subject)
        digest = sessions._digest(secret)
        async with self.auth._sessions.begin() as session:
            proof = await session.scalar(sa.text("SELECT auth_code_proof(:digest,'PASSWORD_RESET')"),
                                         dict(digest=digest))
        self.assertIsNotNone(proof)
        credentials = self.auth._credentials
        old = await credentials._prove(address, self.password)
        request = uuid4()
        self.assertTrue(self.call(SUSPEND, subject, True, request=request))
        self.assertTrue(self.call(REINSTATE, subject, request, [self.manager.id]))
        before = self.security(subject)
        with patch.object(credentials, "_prove", return_value=old), self.assertRaises(InvalidCredentials):
            await self.auth.login(email=address, password=self.password)
        async with self.auth._sessions.begin() as session:
            self.assertFalse(await session.scalar(sa.text("""
                SELECT auth_code_redeem(:digest,'PASSWORD_RESET',:proof,:replacement,:request)
            """), dict(digest=digest, proof=proof, replacement=self.verifier, request=uuid4())))
        self.assertTrue(before == self.security(subject))
        await self.login(self.manager)

    async def test_private_terminal_operator_workflow_and_receipts(self):
        subject = self.person()
        site = self.foreign.id
        run = codes.Operator.cli
        run(self, "bootstrap", self.operator, subject, site, "no", success=False)
        self.assertFalse(self.members(subject))
        run(self, "bootstrap", self.operator, subject, site, f"bootstrap {subject} {site} no-eligible-manager 0")
        member, = self.members(subject)
        run(self, "emergency-suspend", self.operator, subject, f"emergency-suspend {subject}")
        reference = self.audit(subject)[-1].request_id
        self.assertIn("Recorded: SUSPENSION", run(self, "receipt", self.operator, subject, reference))
        run(self, "reinstate", self.operator, subject, reference, "none",
            f"reinstate {subject} {reference} reviewed none", success=False)
        run(self, "reinstate", self.operator, subject, reference, member.id,
            f"reinstate {subject} {reference} reviewed {member.id}")
        self.assertTrue(self.account(subject).is_active)
        ref = self.audit(subject)[-1].request_id
        self.assertIn("Recorded: RESTORATION", run(self, "receipt", self.operator, subject, ref))
        reply = run(self, "refer", self.operator, subject, self.local.id, f"refer {subject} {self.local.id}")
        referral, = re.findall(r"Private referral: ([\w-]{43})", reply)
        self.assertIsInstance(await self.admin.enroll(self.position | dict(referral=referral)), UUID)
        run(self, "suspend", self.operator, subject, f"suspend {subject}", success=False)

    async def test_operator_commit_failure_and_lost_acknowledgment_never_print_success(self):
        original = operator.connect
        for committed in (False, True):
            subject = self.person()

            @contextmanager
            def interrupted(*args):
                with original(*args) as conn:
                    yield conn
                    if not committed:
                        raise RuntimeError("sensitive rollback")
                raise RuntimeError("uncertain commit")

            with (patch.dict(os.environ, OPERATOR_PASSWORD=os.environ["INTEGRITY_OPERATOR_PASSWORD"]),
                  patch.object(operator, "connect", interrupted),
                  patch.object(operator, "_prompt", side_effect=[
                      str(self.operator), str(subject), f"suspend {subject}",
                  ]), patch("builtins.print") as output, self.assertRaises(RuntimeError)):
                await operator._execute("suspend")
            self.assertNotIn("Account suspended.", str(output.call_args_list))
            self.assertIs(self.account(subject).is_active, not committed)
            self.assertEqual(len(self.audit(subject)), int(committed))


class AdministrativeRaces(AdminFixture):
    async def test_competing_bootstraps_wait_for_committed_hotel_state(self):
        first, second = self.person(), self.person()
        site = self.foreign.id
        with self.tool.begin() as gate:
            blocker = gate.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
            member = gate.exec_driver_sql(MANAGER, (first, site, 0, self.operator, uuid4())).scalar_one()
            self.assertIsNotNone(member)
            async with self.wait_for_blocker(asyncio.to_thread(self.call, MANAGER, second, site, 0), blocker) as pair:
                gate.commit()
        self.assertIsNone(await pair[0])
        self.assertFalse(self.members(second) or self.audit(second))
        self.assertEqual(self.members(first)[0].id, member)

    async def test_competing_final_manager_closures(self):
        other = self.member("HOTEL_MANAGER")
        self.db.commit()
        identity, _ = await self.login(other)
        remove_second = self.depart | dict(membership_id=other.id)
        async with self.blocked(self.admin.close(self.depart), row=(m.Hotel, self.local.id)) as (first, pid):
            async with self.wait_for_blocker(MembershipService(identity).close(remove_second), pid) as (second, _):
                self.assertFalse(first.done() or second.done())
        await first
        with self.assertRaises(Conflict):
            await second
        self.assertFalse(self.members(self.manager.user_id)[0].is_active)
        self.assertTrue(self.members(other.user_id)[0].is_active)
        self.assertFalse(any(e.hotel_id for e in self.audit(other.user_id)))

    async def test_local_closure_serializes_with_global_disable(self):
        other = self.member("HOTEL_MANAGER", user_id=self.person())
        self.db.commit()
        async with self.blocked(self.admin.close(self.depart), row=(m.Hotel, self.local.id)) as (first, pid):
            async with self.wait_for_blocker(asyncio.to_thread(
                self.call, SUSPEND, other.user_id, False,
            ), pid) as (second, _):
                self.assertFalse(first.done() or second.done())
        await first
        self.assertFalse(await second)
        self.assertTrue(self.account(other.user_id).is_active)
        self.assertFalse(self.audit(other.user_id))

    async def test_review_waiting_on_local_closure_cannot_reinstate_stale_list(self):
        await self.login(self.staff)
        reference, subject = uuid4(), self.staff.user_id
        self.assertTrue(self.call(SUSPEND, subject, True, request=reference))
        leave = self.depart | dict(membership_id=self.staff.id)
        async with self.blocked(self.admin.close(leave), row=(m.Hotel, self.local.id)) as (first, pid):
            async with self.wait_for_blocker(asyncio.to_thread(
                self.call, REINSTATE, subject, reference, [self.staff.id],
            ), pid) as (second, _):
                self.assertFalse(first.done() or second.done())
        await first
        self.assertFalse(await second)
        self.assertFalse(self.account(subject).is_active)
        self.assertTrue(self.call(REINSTATE, subject, reference, []))
        self.assertFalse(self.members(subject)[0].is_active)

    async def test_enrollment_and_verified_login_waiting_on_suspension(self):
        subject = self.person()
        address = self.account(subject).email
        offer = self.position | dict(referral=self.refer(subject))
        with self.tool.begin() as gate:
            blocker = gate.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
            self.assertTrue(gate.exec_driver_sql(SUSPEND, (subject, True, self.operator, uuid4())).scalar_one())
            async with self.wait_for_blocker(self.admin.enroll(offer), blocker) as (enroll, business_pid):
                # Look for the authentication connection separately from the business waiter.
                login = asyncio.create_task(self.auth.login(email=address, password=self.password))
                try:
                    async with asyncio.timeout(5):
                        while self.db.scalar(sa.text("""
                            SELECT count(DISTINCT pid) FROM pg_locks
                            WHERE NOT granted AND (:gate = ANY(pg_blocking_pids(pid))
                                OR :business = ANY(pg_blocking_pids(pid)))
                        """), dict(gate=blocker, business=business_pid)) < 2:
                            if login.done():
                                await login
                                self.fail("Expected blocked login")
                            await asyncio.sleep(0.01)
                        gate.commit()
                finally:
                    await asyncio.wait_for(asyncio.gather(login, return_exceptions=True), 5)
        with self.assertRaises(InvalidCredentials):
            await login
        self.assertIsNone(await enroll)
        self.assertFalse(self.members(subject))

    async def test_revocation_and_actor_change_while_waiting(self):
        await self.login(self.staff)
        before = self.members(self.staff.user_id)
        async with self.blocked(self.admin.replace(self.change_staff), row=(m.Hotel, self.local.id)) as (task, _):
            self.close_membership(self.manager)
        with self.assertRaises(AccessDenied):
            await task
        self.assertEqual(before, self.members(self.staff.user_id))
        # Wait before either administrative user lock can be acquired.
        other = self.member("HOTEL_MANAGER")
        self.db.commit()
        identity, secret = await self.login(other)
        key = min(other.user_id, self.staff.user_id)
        async with self.blocked(MembershipService(identity).replace(self.change_staff),
                                row=(m.User, key)) as (task, _):
            # Simulate committed revocation independent of user-lock ownership.
            with self.owner.begin() as conn:
                conn.exec_driver_sql("""
                    UPDATE auth_sessions SET revoked_at=clock_timestamp(), revocation_reason='LOGOUT'
                    WHERE id=%s
                """, (identity._session_id,))
        with self.assertRaises(InvalidCredentials):
            await task
        self.assertIsNone(await self.auth.lookup(secret))
        self.assertEqual(before, self.members(self.staff.user_id))

    async def test_cancel_at_evidence_wait_releases_all_locks(self):
        await self.login(self.staff)
        await WorkService(self.identity).assign(self.assign)
        before = self.evidence(m.HotelMembership)
        blocker = self.db.scalar(sa.select(sa.func.pg_backend_pid()))
        self.db.execute(sa.text("LOCK TABLE auth_events IN SHARE MODE"))
        async with self.wait_for_blocker(self.admin.replace(self.change_staff), blocker) as (task, _):
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 5)
        self.assertEqual(before, self.evidence(m.HotelMembership))
        self.assertEqual(business_engine.pool.checkedout(), 0)
        self.assertIsInstance(await self.admin.replace(self.change_staff), UUID)

    async def test_retry_reauthorizes_and_exhaustion_rolls_back(self):
        await self.login(self.staff)
        before = self.evidence(m.HotelMembership)
        engine = business_engine.sync_engine
        aborts = []

        def fail(conn, cursor, sql, *args):
            if "auth_membership_event" in sql:
                aborts.append(conn.get_transaction())
                raise psycopg.errors.SerializationFailure("private driver details")

        sa.event.listen(engine, "after_cursor_execute", fail)
        try:
            with statements() as trace, self.assertRaises(BusinessError) as exc:
                await self.admin.replace(self.change_staff)
        finally:
            sa.event.remove(engine, "after_cursor_execute", fail)
        self.assert_clean_business_error(exc.exception, "Update failed")
        self.assertEqual(len(set(aborts)), 3)
        for transaction in aborts:
            sequence = [sql for _, tx, sql in trace if tx is transaction]
            self.assertIn("auth_session_valid", sequence[0])
            self.assertTrue(any("FOR UPDATE" in sql and "FROM hotels" in sql for sql in sequence))
        self.assertEqual(before, self.evidence(m.HotelMembership))
        self.assertFalse(any(e.hotel_id for e in self.audit(self.staff.user_id)))

    async def test_uncertain_commit_is_not_replayed(self):
        await self.login(self.staff)
        dialect = business_engine.sync_engine.dialect
        commit = dialect.do_commit

        def lost(connection):
            commit(connection)
            raise psycopg.OperationalError("lost acknowledgment")

        with patch.object(dialect, "do_commit", side_effect=lost) as calls, self.assertRaises(BusinessError) as exc:
            await self.admin.replace(self.change_staff)
        self.assert_clean_business_error(exc.exception, "Update failed")
        self.assertEqual(calls.call_count, 1)
        self.assertEqual(len(self.members(self.staff.user_id)), 2)
        self.assertEqual([e.event_type for e in self.audit(self.staff.user_id) if e.hotel_id],
                         ["MEMBERSHIP_CLOSE", "MEMBERSHIP_REPLACE"])
