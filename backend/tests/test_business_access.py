"""Committed synthetic fixtures on the standalone PostgreSQL 17 runner only."""

import asyncio
import os
import unittest
from dataclasses import dataclass
from unittest.mock import patch
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError, InvalidRequestError
from sqlalchemy.orm import Session

from app import models as m
from app.business import actors
from app.business.access import AccessService
from app.business.actors import resolve_actor
from app.business.errors import AccessDenied, Conflict, InvalidInput, NotFound
from app.business.sessions import business_engine, sessions
from app.database import database_url
from tests.isolated import RUN_ID, check_server, check_url, hotel, user, verified_engine


@dataclass(frozen=True)
class SyntheticIdentity:
    user_id: UUID

    def current_user_id(self):
        return self.user_id


def service(member):
    return AccessService(SyntheticIdentity(member.user_id))


@unittest.skipUnless(RUN_ID, "Requires compose.integrity.yaml")
class HotelFixture(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        check_url(business_engine.url, "hotelscope_app")
        cls.owner = verified_engine(database_url.set(
            username="hotelscope_migrator", password=os.environ["MIGRATION_PASSWORD"],
        ), "hotelscope_migrator")
        cls.addClassCleanup(cls.owner.dispose)

    async def asyncSetUp(self):
        await self.prepare_hotels()
        self.team = self.department("LINEN")
        self.other = self.department("REPAIRS")
        self.manager = self.member("HOTEL_MANAGER")
        self.lead = self.member("DEPARTMENT_MANAGER", self.team)
        self.staff = self.member("STAFF", self.team)
        self.reception = self.member("RECEPTIONIST", self.team)
        self.visitor = self.member("HOTEL_MANAGER", site=self.foreign)
        self.review = self.new_review(self.reception)
        self.ticket = self.complaint(self.team)
        self.db.commit()
        self.review_lookup = dict(hotel_id=self.local.id, review_id=self.review.id)
        self.ticket_lookup = dict(hotel_id=self.local.id, complaint_id=self.ticket.id)

    async def prepare_hotels(self):
        """Guard and register clean hotels before adding any scenario-specific data."""
        # Check the actual service connection before any fixture writes. Dispose
        # its pool before unittest switches event loops.
        self.addAsyncCleanup(business_engine.dispose)
        async with business_engine.connect() as conn:
            await conn.run_sync(check_server, "hotelscope_app")

        self.users = []
        self.local, self.foreign = hotel(), hotel()
        self.db = self.enterContext(Session(self.owner, expire_on_commit=False))
        self.db.add_all([self.local, self.foreign])
        self.db.flush()
        self.addCleanup(self.remove_fixtures, (self.local.id, self.foreign.id))
        self.now = self.db.scalar(sa.select(sa.func.clock_timestamp()))
        self.roles = dict(self.db.execute(sa.select(m.Role.code, m.Role.id)).all())
        self.source = self.db.scalar(sa.select(m.ReviewSource.id).where(
            m.ReviewSource.code == "IN_PERSON",
        ))

    def remove_fixtures(self, ids):
        self.db.rollback()
        self.delete_committed_fixtures(ids)

    def delete_committed_fixtures(self, ids):
        with self.owner.begin() as conn:
            for model in (
                m.Notification, m.ComplaintMention, m.ComplaintComment,
                m.ComplaintAssignmentHistory, m.ComplaintHistory,
                m.AIFeedback, m.AnalysisIssue, m.AnalysisStep, m.AnalysisRun, m.Complaint,
                m.Review, m.SLAPolicy, m.ComplaintCategory,
            ):
                conn.execute(sa.delete(model).where(model.hotel_id.in_(ids)))
            # Never disable append-only evidence guards. Keep referenced
            # employment contexts and their parents until tmpfs teardown.
            for model, reference in (
                (m.HotelMembership, m.AuthEvent.membership_id),
                (m.Department, m.HotelMembership.department_id),
            ):
                conn.execute(sa.delete(model).where(
                    model.hotel_id.in_(ids), ~sa.exists().where(reference == model.id),
                ))
            conn.execute(sa.delete(m.Hotel).where(
                m.Hotel.id.in_(ids), ~sa.exists().where(m.AuthEvent.hotel_id == m.Hotel.id),
            ))
            conn.execute(sa.delete(m.User).where(
                m.User.id.in_(self.users),
                ~sa.exists().where(sa.or_(m.AuthEvent.subject_user_id == m.User.id,
                                          m.AuthEvent.actor_user_id == m.User.id)),
            ))

    def save(self, row):
        self.db.add(row)
        self.db.flush()
        return row

    def department(self, code):
        return self.save(m.Department(hotel_id=self.local.id, code=code, name=code))

    def member(self, role, department=None, *, site=None, user_id=None):
        if user_id is None:
            user_id = self.save(user(f"{uuid4()}@example.invalid")).id
            self.users.append(user_id)
        return self.save(m.HotelMembership(
            hotel_id=(site or self.local).id, user_id=user_id, role_id=self.roles[role],
            department_id=department.id if department else None, joined_at=self.now,
        ))

    def new_review(self, creator):
        return self.save(m.Review(
            hotel_id=creator.hotel_id, created_by=creator.id, source_id=self.source,
            original_text="Synthetic mixed statement", idempotency_key=uuid4(),
        ))

    def complaint(self, department, *, creator=None, intake=True, review=None):
        return self.save(m.Complaint(
            hotel_id=self.local.id, review_id=(review or self.review).id,
            department_id=department.id if department else None,
            title="Internal", description="Private issue text",
            created_by=(creator or self.reception).id, is_intake=intake,
            manual_request_key=uuid4(), manual_request_hash=bytes(32), manual_request_version=2,
        ))

    def close_membership(self, member):
        member.is_active = False
        member.deactivated_at = self.now
        self.db.flush()


class BusinessFixture(HotelFixture):
    """Only historical service tests substitute the global identity check."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        authenticate = actors.authenticated_user_id

        async def synthetic(session, identity):
            if type(identity) is SyntheticIdentity:
                return actors.principal_id(identity)
            return await authenticate(session, identity)

        cls.enterClassContext(patch.object(actors, "authenticated_user_id", synthetic))


class BusinessAccessTests(BusinessFixture):
    async def test_identity_is_required_and_payload_cannot_override_it(self):
        for invalid in (None, str(self.manager.user_id), UUID(int=0), uuid4(), self.manager.id):
            with self.subTest(identity=invalid), self.assertRaises(AccessDenied):
                await AccessService(SyntheticIdentity(invalid)).original_review(self.review_lookup)
        for extra in (dict(user_id=self.manager.user_id), dict(role="HOTEL_MANAGER"),
                      dict(membership_id=self.manager.id)):
            with self.subTest(extra=extra), self.assertRaises(InvalidInput):
                await service(self.staff).original_review(self.review_lookup | extra)

    async def test_active_actor_and_restricted_user_loading(self):
        async with sessions.begin() as session:
            actor = await resolve_actor(session, SyntheticIdentity(self.staff.user_id), self.local.id)
            self.assertEqual((actor.user_id, actor.membership_id, actor.hotel_id,
                              actor.department_id, actor.role),
                             (self.staff.user_id, self.staff.id, self.local.id, self.team.id, "STAFF"))
            self.assertFalse(session.identity_map)
            account = await session.get(m.User, actor.user_id)
            for key in ("email", "password_hash", "deleted_by", "last_login_at"):
                with self.subTest(field=key), self.assertRaisesRegex(InvalidRequestError, "raiseload"):
                    getattr(account, key)

    async def test_invalid_membership_department_shapes_fail_closed(self):
        invalid = [self.member(role) for role in ("STAFF", "RECEPTIONIST", "DEPARTMENT_MANAGER")]
        invalid.append(self.member("HOTEL_MANAGER", self.team))
        self.db.commit()
        for member in invalid:
            async with sessions.begin() as session:
                with self.subTest(member=member.id), self.assertRaises(AccessDenied):
                    await resolve_actor(session, SyntheticIdentity(member.user_id), self.local.id)

    async def test_disabled_user_membership_department_and_hotel_are_rechecked(self):
        for member in (self.staff, self.lead, self.manager):
            await service(member).complaint_access(self.ticket_lookup)
        self.close_membership(self.lead)
        account = self.db.get(m.User, self.staff.user_id)
        account.is_active = False
        self.db.commit()
        for member in (self.staff, self.lead):
            with self.assertRaises(AccessDenied):
                await service(member).complaint_access(self.ticket_lookup)
        self.team.is_active = False
        self.db.commit()
        with self.assertRaises(AccessDenied):
            await service(self.reception).receipt(self.review_lookup)
        self.local.is_active = False
        self.db.commit()
        with self.assertRaises(AccessDenied):
            await service(self.manager).original_review(self.review_lookup)

    async def test_foreign_ids_and_missing_ids_are_indistinguishable(self):
        manager = service(self.visitor)
        for operation, lookup in ((manager.original_review, self.review_lookup),
                                  (manager.receipt, self.review_lookup),
                                  (manager.complaint_access, self.ticket_lookup)):
            with self.assertRaises(AccessDenied):
                await operation(lookup)
            with self.assertRaises(NotFound) as foreign:
                await operation(lookup | dict(hotel_id=self.foreign.id))
            with self.assertRaises(NotFound) as missing:
                await operation({key: self.foreign.id if key == "hotel_id" else uuid4()
                                 for key in lookup})
            self.assertEqual(foreign.exception.args, missing.exception.args)

    async def test_concurrent_reads_resolve_each_hotel_membership_separately(self):
        manager = self.member("HOTEL_MANAGER", site=self.foreign, user_id=self.staff.user_id)
        review = self.new_review(manager)
        self.db.commit()
        reader = service(self.staff)
        local, foreign = await asyncio.gather(
            reader.original_review(self.review_lookup),
            reader.original_review(dict(hotel_id=self.foreign.id, review_id=review.id)),
            return_exceptions=True,
        )
        self.assertIsInstance(local, AccessDenied)
        self.assertEqual(foreign.review_id, review.id)

    async def test_only_hotel_manager_can_read_original(self):
        result = await service(self.manager).original_review(self.review_lookup)
        self.assertEqual(result.original_text, self.review.original_text)
        self.assertNotIn(result.original_text, repr(result))
        for member in (self.reception, self.staff, self.lead):
            with self.subTest(member=member.id), self.assertRaises(AccessDenied):
                await service(member).original_review(self.review_lookup)

    async def test_team_visibility_claim_and_supervision(self):
        sibling = self.complaint(self.other)
        unrouted = self.complaint(None)
        self.db.commit()
        for member in (self.staff, self.lead, self.manager):
            reader = service(member)
            access = await reader.complaint_access(self.ticket_lookup)
            self.assertEqual(access.can_claim, member != self.manager)
            self.assertEqual(access.can_supervise, member != self.staff)
            self.assertFalse(access.is_owner)
            self.assertEqual(set(access.model_dump()),
                             {"complaint_id", "status", "is_owner", "can_claim", "can_supervise"})
            for ticket in (sibling, unrouted):
                request = self.ticket_lookup | dict(complaint_id=ticket.id)
                if member == self.manager:
                    self.assertFalse((await reader.complaint_access(request)).can_claim)
                else:
                    with self.assertRaises(NotFound):
                        await reader.complaint_access(request)
        with self.assertRaises(AccessDenied):
            await service(self.reception).complaint_access(self.ticket_lookup)

    async def test_ownership_follows_current_assignment_and_team(self):
        for member in (self.lead, self.staff):
            self.ticket.assigned_to = member.id
            self.ticket.assigned_by = self.manager.id
            self.ticket.assigned_at = self.db.scalar(sa.select(sa.func.clock_timestamp()))
            self.db.commit()
            for viewer in (self.lead, self.staff, self.manager):
                access = await service(viewer).complaint_access(self.ticket_lookup)
                self.assertEqual(access.is_owner, viewer == member)
                self.assertFalse(access.can_claim)
        self.ticket.assigned_to = self.ticket.assigned_by = self.ticket.assigned_at = None
        self.ticket.department_id = self.other.id
        receiving = self.member("STAFF", self.other)
        self.db.commit()
        with self.assertRaises(NotFound):
            await service(self.staff).complaint_access(self.ticket_lookup)
        self.assertTrue((await service(receiving).complaint_access(self.ticket_lookup)).can_claim)

    async def test_receipt_filters_children_and_forbids_other_creators(self):
        self.complaint(self.team, intake=False)
        self.complaint(self.team, creator=self.manager)
        hidden = self.complaint(self.other)
        hidden.deleted_at, hidden.deleted_by = self.now, self.manager.id
        stranger = self.member("RECEPTIONIST", self.team)
        self.ticket.status = "IN_PROGRESS"
        self.review.analysis_status = "FAILED"
        self.db.commit()
        for member in (self.reception, self.manager):
            receipt = await service(member).receipt(self.review_lookup)
            self.assertEqual(receipt.model_dump(), {
                "review_id": self.review.id, "analysis_status": "FAILED",
                "complaints": ({"complaint_id": self.ticket.id, "status": "IN_PROGRESS"},),
            })
        for member in (stranger, self.lead):
            with self.assertRaises(NotFound):
                await service(member).receipt(self.review_lookup)
        with self.assertRaises(AccessDenied):
            await service(self.staff).receipt(self.review_lookup)

    async def test_department_manager_only_receives_own_review_only_status(self):
        review = self.new_review(self.lead)
        self.complaint(self.team, intake=False, creator=self.manager, review=review)
        self.db.commit()
        lookup = self.review_lookup | dict(review_id=review.id)
        result = await service(self.lead).receipt(lookup)
        self.assertEqual(result.model_dump(), {"review_id": review.id, "analysis_status": "PENDING"})
        self.complaint(self.team, creator=self.lead, review=review)
        self.db.commit()
        with self.assertRaises(NotFound):
            await service(self.lead).receipt(lookup)

    async def test_replacement_membership_does_not_inherit_receipts(self):
        for member in (self.lead, self.reception):
            review = self.new_review(member)
            lookup = self.review_lookup | dict(review_id=review.id)
            self.db.commit()
            reader = service(member)
            await reader.receipt(lookup)
            self.close_membership(member)
            self.member(member.role.code, self.team, user_id=member.user_id)
            self.db.commit()
            with self.assertRaises(NotFound):
                await reader.receipt(lookup)

    async def test_soft_deleted_child_then_parent(self):
        manager = service(self.manager)
        self.ticket.deleted_at, self.ticket.deleted_by = self.now, self.manager.id
        live = self.complaint(self.team, intake=False)
        self.db.commit()
        with self.assertRaises(NotFound):
            await manager.complaint_access(self.ticket_lookup)
        self.assertEqual((await service(self.reception).receipt(self.review_lookup)).complaints, ())
        self.review.deleted_at, self.review.deleted_by = self.now, self.manager.id
        self.db.commit()
        with self.assertRaises(NotFound):
            await manager.complaint_access(self.ticket_lookup | dict(complaint_id=live.id))
        for operation in (manager.original_review, manager.receipt, service(self.reception).receipt):
            with self.assertRaises(NotFound):
                await operation(self.review_lookup)

    async def test_transaction_commits_and_releases_session(self):
        async with sessions.begin() as session:
            connection = await session.connection()
            self.assertFalse(connection.closed)
            self.assertEqual(await session.scalar(sa.text("SHOW transaction_isolation")),
                             "read committed")
            await session.execute(sa.update(m.Review).where(
                m.Review.id == self.review.id,
            ).values(analysis_status="FAILED"))
        self.assertTrue(connection.closed)
        self.assertFalse(session.in_transaction())
        with self.assertRaises(InvalidRequestError):
            await session.scalar(sa.select(1))
        result = await service(self.reception).receipt(self.review_lookup)
        self.assertEqual(result.analysis_status, "FAILED")

    async def test_helper_failure_rolls_back_flushed_changes(self):
        async def failing_helper(session, actor, request):
            await session.execute(sa.update(m.Review).where(
                m.Review.id == request.review_id,
            ).values(analysis_status="FAILED"))
            raise Conflict()

        with patch("app.business.access._receipt", failing_helper), self.assertRaises(Conflict):
            await service(self.reception).receipt(self.review_lookup)
        result = await service(self.reception).receipt(self.review_lookup)
        self.assertEqual(result.analysis_status, "PENDING")

    async def test_commit_failure_does_not_release_result(self):
        async def invalid_insert(session, actor, request):
            session.add(m.Department(hotel_id=actor.hotel_id, code=self.team.code, name="Duplicate"))
            return "must not escape"

        with patch("app.business.access._receipt", invalid_insert), self.assertRaises(IntegrityError):
            await service(self.manager).receipt(self.review_lookup)
        self.assertEqual((await service(self.manager).receipt(self.review_lookup)).review_id,
                         self.review.id)
