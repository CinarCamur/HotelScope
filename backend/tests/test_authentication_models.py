"""v1.4 mappings and database enforcement. Synthetic owner writes always roll back."""

import os
import unittest
from datetime import timedelta
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import BYTEA, TIMESTAMP
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import joinedload, undefer

from app.database import Base, database_url
from app.models import AuthEvent, AuthSession, AuthToken, HotelMembership, Role, User
from tests.isolated import RUN_ID, check_server, check_url, hotel, user
from tests.schema_contract import USER_READ


AUTH_MODELS = {AuthSession, AuthToken, AuthEvent}
OWNER = "hotelscope_migrator"


class MappingTests(unittest.TestCase):
    def test_explicit_authentication_navigation_only(self):
        for mapper in Base.registry.mappers:
            for rel in mapper.relationships:
                if mapper.class_ in AUTH_MODELS:
                    self.assertTrue(rel.viewonly, rel)
                    self.assertEqual(rel.lazy, "raise", rel)
                    self.assertFalse(rel.cascade.delete or rel.cascade.save_update, rel)
                else:
                    self.assertNotIn(rel.mapper.class_, AUTH_MODELS, rel)

    def test_activation_and_digest_columns(self):
        activation = User.__table__.c.activated_at
        self.assertIsInstance(activation.type, TIMESTAMP)
        self.assertTrue(activation.nullable and activation.type.timezone)
        self.assertEqual(User.__table__.c.keys()[-1], "activated_at")
        self.assertEqual((activation.default, activation.server_default), (None, None))
        for model in AUTH_MODELS:
            for column in model.__table__.c:
                self.assertIsNone(column.server_default)
                if column.name != "id":
                    self.assertIsNone(column.default)
        for model in (AuthSession, AuthToken):
            digest = sa.inspect(model).column_attrs.token_digest
            self.assertTrue(digest.deferred and digest.raiseload)
            self.assertIsInstance(digest.columns[0].type, BYTEA)
            self.assertNotIn("token_digest", str(sa.select(model)))
            self.assertIn("token_digest", model.immutable_fields)
        self.assertTrue(AuthEvent.append_only)


@unittest.skipUnless(RUN_ID, "Requires compose.integrity.yaml")
class PersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        url = database_url.set(username=OWNER, password=os.environ["MIGRATION_PASSWORD"])
        check_url(url, OWNER)
        engine = create_async_engine(url, hide_parameters=True)
        self.addAsyncCleanup(engine.dispose)
        self.db = await self.enterAsyncContext(AsyncSession(engine))
        conn = await self.db.connection()
        await conn.run_sync(check_server, OWNER)
        account = user(f"auth-{uuid4()}@example.invalid")
        self.db.add(account)
        await self.db.flush()
        self.user_id = account.id
        self.now = await self.db.scalar(sa.select(sa.func.clock_timestamp()))

    async def insert_pair(self):
        session = AuthSession(
            user_id=self.user_id, token_digest=bytes(range(32)), created_at=self.now,
            last_seen_at=self.now, idle_expires_at=self.now + timedelta(minutes=30),
            absolute_expires_at=self.now + timedelta(hours=8),
        )
        token = AuthToken(
            user_id=self.user_id, purpose="ACTIVATION", token_digest=bytes(range(224, 256)),
            created_at=self.now, expires_at=self.now + timedelta(hours=24),
        )
        self.db.add_all([session, token])
        await self.db.flush()
        self.db.expunge_all()
        return session, token

    async def rejected(self, statement, code="23514", constraint=None):
        with self.assertRaises(sa.exc.IntegrityError) as error:
            async with self.db.begin_nested():
                await self.db.execute(statement)
        self.assertEqual(error.exception.orig.sqlstate, code)
        if constraint:
            self.assertEqual(error.exception.orig.diag.constraint_name, constraint)

    async def test_nullable_legacy_activation_and_first_assignment(self):
        self.db.expunge_all()
        account = await self.db.get(User, self.user_id, options=[undefer(User.activated_at)])
        self.assertTrue(account.is_active)
        self.assertIsNone(account.activated_at)
        account.activated_at = self.now
        await self.db.flush()
        self.db.expunge_all()
        account = await self.db.get(User, self.user_id)
        self.assertEqual(set(sa.inspect(account).dict) - {"_sa_instance_state"}, USER_READ)
        for field in ("password_hash", "email", "activated_at"):
            with self.assertRaisesRegex(sa.exc.InvalidRequestError, "raiseload"):
                getattr(account, field)
        self.assertNotIn("synthetic-non-login", repr(account))
        await self.db.refresh(account, ["activated_at"])
        self.assertEqual(account.activated_at, self.now)
        await self.rejected(sa.update(User).where(User.id == self.user_id).values(activated_at=None))

    async def test_binary_round_trip_and_explicit_loads(self):
        for original in await self.insert_pair():
            model = type(original)
            with self.subTest(model=model.__name__):
                row = await self.db.get(model, original.id)
                self.assertEqual(row.created_at, self.now)
                self.assertIsNotNone(row.created_at.utcoffset())
                self.assertNotIn("token_digest", vars(row))
                with self.assertRaisesRegex(sa.exc.InvalidRequestError, "raiseload"):
                    _ = row.token_digest
                with self.assertRaises(sa.exc.InvalidRequestError):
                    _ = row.user
                self.db.expunge_all()
                loaded = await self.db.get(model, original.id, options=[
                    undefer(model.token_digest), joinedload(model.user),
                ])
                self.assertIsInstance(loaded.token_digest, bytes)
                self.assertEqual(loaded.token_digest, original.token_digest)
                self.assertNotIn(repr(original.token_digest), repr(loaded))
                self.assertEqual(loaded.user.id, self.user_id)
                self.assertTrue({"activated_at", "password_hash"} <= sa.inspect(loaded.user).unloaded)

    async def test_session_and_token_terminal_states(self):
        session, token = await self.insert_pair()
        session.revoked_at = token.used_at = self.now
        session.revocation_reason = "LOGOUT"
        self.db.add_all([session, token])
        await self.db.flush()
        self.db.expunge_all()
        self.assertEqual((await self.db.get(AuthSession, session.id)).revoked_at, self.now)
        self.assertEqual((await self.db.get(AuthToken, token.id)).used_at, self.now)
        await self.rejected(sa.update(AuthSession).where(AuthSession.id == session.id).values(
            revoked_at=None, revocation_reason=None,
        ))
        await self.rejected(sa.update(AuthToken).where(AuthToken.id == token.id).values(used_at=None))

    async def test_scoped_event_and_distinct_users(self):
        actor, site, other = user(f"actor-{uuid4()}@example.invalid"), hotel(), hotel()
        self.db.add_all([actor, site, other])
        await self.db.flush()
        membership = HotelMembership(
            hotel_id=site.id, user_id=self.user_id, joined_at=self.now,
            role_id=await self.db.scalar(sa.select(Role.id).where(Role.code == "HOTEL_MANAGER")),
        )
        self.db.add(membership)
        await self.db.flush()
        fields = dict(
            occurred_at=self.now, request_id=uuid4(), event_type="MEMBERSHIP_CREATE",
            outcome="SUCCESS", subject_user_id=self.user_id, actor_user_id=actor.id,
            membership_id=membership.id,
        )
        await self.rejected(sa.insert(AuthEvent).values(hotel_id=other.id, **fields),
                            "23503", "fk_auth_events_membership_id")
        event = AuthEvent(hotel_id=site.id, **fields)
        self.db.add(event)
        await self.db.flush()
        self.db.expunge_all()
        loaded = await self.db.get(AuthEvent, event.id, options=[
            joinedload(AuthEvent.actor_user), joinedload(AuthEvent.subject_user),
            joinedload(AuthEvent.hotel), joinedload(AuthEvent.membership),
        ])
        self.assertEqual(loaded.actor_user.id, actor.id)
        self.assertEqual(loaded.subject_user.id, self.user_id)
        self.assertEqual(loaded.hotel.id, site.id)
        self.assertEqual((loaded.membership.hotel_id, loaded.membership.id), (site.id, membership.id))

    async def test_append_only_evidence(self):
        event = AuthEvent(occurred_at=self.now, request_id=uuid4(), event_type="LOGIN", outcome="DENIAL")
        self.db.add(event)
        await self.db.flush()
        key = event.id
        with self.assertRaisesRegex(ValueError, "auth_events.outcome is immutable"):
            async with self.db.begin_nested():
                event.outcome = "FAILURE"
                await self.db.flush()
        await self.rejected(sa.update(AuthEvent).where(AuthEvent.id == key).values(outcome="FAILURE"))
        await self.rejected(sa.delete(AuthEvent).where(AuthEvent.id == key))
        self.assertEqual((await self.db.get(AuthEvent, key)).outcome, "DENIAL")
