"""Offline validation and byte-for-byte replay fixtures."""

import hashlib
import unittest
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from app.business.errors import Conflict, InvalidInput
from app.business.intake_requests import AddComplaint, ManualComplaint, SubmitReview, fingerprint
from app.business.policies import Actor, RoleCode
from app.models.enums import AnalysisStatus, ComplaintStatus


class IntakeRequestTests(unittest.TestCase):
    def setUp(self):
        self.item = dict(manual_request_key=uuid4(), title="Çarşaf", description="Kirli\n")
        self.data = dict(hotel_id=uuid4(), idempotency_key=uuid4(), source_id=uuid4(),
                         original_text="  Gölgeler\n", complaints=[self.item])

    def test_verbatim_input_normalized_location_utc_and_defaults(self):
        data = SubmitReview.parse(self.data | dict(
            complaints=[self.item | dict(location="  Floor 1 \n")],
            reviewed_at="2026-02-01T00:10:45+03:00", rating="4.50", rating_scale=5,
            language_code="zh-Hant-TW",
        ))
        self.assertEqual(data.original_text, self.data["original_text"])
        self.assertEqual(data.complaints[0].description, "Kirli\n")
        self.assertEqual(data.complaints[0].location, "Floor 1")
        self.assertEqual(data.reviewed_at, datetime(2026, 1, 31, 21, 10, 45, tzinfo=UTC))
        self.assertEqual((data.rating, data.stay_status), (Decimal("4.50"), "UNKNOWN"))
        self.assertNotIn("Gölgeler", repr(data))
        self.assertNotIn("Kirli", repr(data))

    def test_invalid_review_and_authority_fields(self):
        for values in (
            dict(rating=4), dict(rating_scale=5), dict(rating=6, rating_scale=5),
            dict(rating="4.000", rating_scale=5), dict(rating=-1, rating_scale=1),
            dict(rating="NaN", rating_scale=5), dict(rating=1, rating_scale=True),
            dict(rating=1, rating_scale=1000), dict(reviewed_at="2026-02-01T01:02:03"),
            dict(reviewed_at="2026-02-01T01:02:03.1234567Z"), dict(reviewed_at=12345),
            dict(original_text="\n \t"), dict(original_text="a\x00b"),
            dict(external_review_id=" "), dict(external_review_id="a" * 256),
            dict(language_code="english"), dict(language_code="tr_TR"), dict(stay_status="NEW"),
            dict(idempotency_key=UUID(int=0)), dict(source_id=None), dict(created_by=uuid4()),
            dict(analysis_status="COMPLETED"), dict(complaints=[self.item, self.item]),
        ):
            with self.subTest(values=values), self.assertRaises(InvalidInput) as error:
                SubmitReview.parse(self.data | values)
            self.assertFalse(error.exception.args)

    def test_invalid_items_and_untrusted_workflow_fields(self):
        for values in (
            dict(title=" "), dict(title="x" * 201), dict(description="\t"),
            dict(location="  "), dict(location="x" * 121), dict(category_id=uuid4()),
            dict(manual_request_key=UUID(int=0)), dict(severity="FAKE"), dict(complaint_type="ABC"),
            dict(assigned_to=None), dict(status="OPEN"), dict(manual_request_hash="secret"),
            dict(manual_request_version=1), dict(originating_prediction_id=uuid4()),
            dict(is_intake=True), dict(sla_policy_id=uuid4()), dict(review_id=uuid4()),
        ):
            with self.subTest(values=values), self.assertRaises(InvalidInput):
                SubmitReview.parse(self.data | dict(complaints=[self.item | values]))
        with self.assertRaises(InvalidInput):
            AddComplaint.parse(dict(hotel_id=uuid4(), review_id=uuid4(), complaint=self.item))

    def test_model_instances_follow_the_same_schema_as_dictionaries(self):
        class WorkflowTicket(ManualComplaint):
            status: ComplaintStatus = ComplaintStatus.PENDING_APPROVAL

        class CompletedReview(SubmitReview):
            analysis_status: AnalysisStatus = AnalysisStatus.COMPLETED

        accepted = ManualComplaint(**self.item)
        later = dict(hotel_id=self.data["hotel_id"], review_id=uuid4(), expected_complaint_ids=[])
        self.assertEqual(SubmitReview.parse(self.data | dict(complaints=[accepted])),
                         SubmitReview.parse(self.data))
        self.assertEqual(AddComplaint.parse(later | dict(complaint=accepted)).complaint, accepted)
        for item in (WorkflowTicket(**self.item),
                     accepted.model_copy(update=dict(status="RESOLVED")),
                     accepted.model_copy(update=dict(description="   ")),
                     ManualComplaint.model_construct(**self.item, department_id="invalid")):
            with self.subTest(operation="submit", model=type(item)), self.assertRaises(InvalidInput):
                SubmitReview.parse(self.data | dict(complaints=[item]))
            with self.subTest(operation="add", model=type(item)), self.assertRaises(InvalidInput):
                AddComplaint.parse(later | dict(complaint=item))
        with self.assertRaises(InvalidInput):
            SubmitReview.parse(CompletedReview(**self.data))

    def test_malformed_unicode_is_rejected_before_fingerprinting(self):
        for field in ("original_text", "external_review_id", "title", "description", "location"):
            bad = {field: "private\ud800"}
            if field in ("title", "description", "location"):
                bad = dict(complaints=[self.item | bad])
            with self.subTest(field=field):
                with self.assertRaises(InvalidInput) as error:
                    SubmitReview.parse(self.data | bad)
                self.assertFalse(error.exception.args)

    def test_versioned_fingerprints(self):
        actor = Actor(uuid4(), uuid4(), self.data["hotel_id"], None, RoleCode.HOTEL_MANAGER)
        review, dept, category = uuid4(), uuid4(), uuid4()
        item = SubmitReview.parse(self.data).complaints[0]
        prefix = f'"{actor.hotel_id}","{review}","{actor.membership_id}"'
        content = '"Çarşaf","Kirli\\n"'
        legacy = f'[1,{prefix},true,{content},null,null,null,null]'
        self.assertEqual(fingerprint(item, actor, review, is_intake=True, version=1),
                         hashlib.sha256(legacy.encode()).digest())
        classified = SubmitReview.parse(self.data | dict(complaints=[self.item | dict(
            location="  Giriş ", department_id=dept, category_id=category,
            severity="LOW", complaint_type="IMPROVEMENT",
        )])).complaints[0]
        modern = (f'[2,{prefix},false,{content},"{dept}","{category}",'
                  '"LOW",null,"Giriş","IMPROVEMENT"]')
        self.assertEqual(fingerprint(classified, actor, review, is_intake=False, version=2),
                         hashlib.sha256(modern.encode()).digest())
        for version in (0, 1, 3, None):
            with self.assertRaises(Conflict):
                fingerprint(classified, actor, review, is_intake=False, version=version)
