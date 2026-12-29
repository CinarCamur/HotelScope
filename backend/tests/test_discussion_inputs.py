"""Offline validation including unchecked model instances."""

import unittest
from datetime import UTC, datetime
from uuid import uuid4

from app.business.discussion_schemas import (
    AddNote, BatchRead, DiscussionLookup, EditNote, InboxCursor, InboxLookup,
)
from app.business.errors import InvalidInput


class DiscussionInputTests(unittest.TestCase):
    def setUp(self):
        self.site = dict(hotel_id=uuid4())
        self.ticket = self.site | dict(complaint_id=uuid4())
        self.content = "  Çarşaf 🛏️\n待確認  "
        self.add = self.ticket | dict(content=self.content)
        self.edit = self.add | dict(comment_id=uuid4(), expected_content=self.content,
                                    expected_updated_at=datetime.now(UTC), mentions=[])

    def test_exact_text_and_private_repr(self):
        for schema, data in ((AddNote, self.add), (EditNote, self.edit)):
            request = schema.parse(data)
            self.assertEqual(request.content, self.content)
            self.assertNotIn("Çarşaf", repr(request))

    def test_reject_bad_text_and_unchecked_copies(self):
        for value in ("", " \t\n\u2003", "a\x00b", "\ud800", "x\udfff", None, 3, b"text"):
            for schema, data, key in ((AddNote, self.add, "content"),
                                      (EditNote, self.edit, "content"),
                                      (EditNote, self.edit, "expected_content")):
                invalid = {key: value}
                for payload in (data | invalid, schema.parse(data).model_copy(update=invalid)):
                    with self.assertRaises(InvalidInput):
                        schema.parse(payload)

    def test_structure_and_batch_bounds(self):
        member = uuid4()
        for ids in ([member, str(member)], ["@name"], [uuid4() for _ in range(101)], None):
            with self.assertRaises(InvalidInput):
                AddNote.parse(self.add | dict(mentions=ids))
            with self.assertRaises(InvalidInput):
                BatchRead.parse(self.site | dict(notification_ids=ids))
        with self.assertRaises(InvalidInput):
            BatchRead.parse(self.site | dict(notification_ids=[]))
        with self.assertRaises(InvalidInput):
            AddNote.parse(self.add | dict(author_id=member))
        for required in ("mentions", "expected_content", "expected_updated_at"):
            with self.assertRaises(InvalidInput):
                EditNote.parse({k: v for k, v in self.edit.items() if k != required})

    def test_invalid_filters_and_preconstructed_cursor(self):
        for value in (True, 0, 101, "10"):
            with self.assertRaises(InvalidInput):
                DiscussionLookup.parse(self.ticket | dict(limit=value))
            with self.assertRaises(InvalidInput):
                InboxLookup.parse(self.site | dict(limit=value))
        cursor = InboxCursor.model_construct(created_at=datetime.now(), notification_id=uuid4())
        for invalid in (dict(after=cursor), dict(state="hidden"), dict(recipient_membership_id=uuid4())):
            with self.assertRaises(InvalidInput):
                InboxLookup.parse(InboxLookup(**self.site).model_copy(update=invalid))
