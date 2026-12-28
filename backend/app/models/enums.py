"""Shared PostgreSQL types. Each enum is registered once on the application metadata."""

from enum import StrEnum

from sqlalchemy.dialects.postgresql import ENUM

from app.database import Base


class ComplaintStatus(StrEnum):
    OPEN = "OPEN"
    IN_PROGRESS = "IN_PROGRESS"
    RESOLVED = "RESOLVED"
    REOPENED = "REOPENED"
    CANCELLED = "CANCELLED"
    PENDING_APPROVAL = "PENDING_APPROVAL"


class ComplaintEventType(StrEnum):
    STATUS = "STATUS"
    ASSIGNMENT = "ASSIGNMENT"
    CORRECTION = "CORRECTION"
    DELETED = "DELETED"
    RESTORED = "RESTORED"
    CLASSIFIED = "CLASSIFIED"
    ACTION_PLAN = "ACTION_PLAN"
    FINAL_DEADLINE = "FINAL_DEADLINE"
    TRANSFER_REQUEST = "TRANSFER_REQUEST"


class StayStatus(StrEnum):
    CURRENT = "CURRENT"
    PAST = "PAST"
    UNKNOWN = "UNKNOWN"


class ComplaintType(StrEnum):
    OPERATIONAL = "OPERATIONAL"
    IMPROVEMENT = "IMPROVEMENT"


class CancellationCode(StrEnum):
    DUPLICATE = "DUPLICATE"
    INVALID = "INVALID"
    AI_MISCLASSIFICATION = "AI_MISCLASSIFICATION"
    GUEST_WITHDRAWN = "GUEST_WITHDRAWN"
    OTHER = "OTHER"


class AnalysisStatus(StrEnum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    NEEDS_REVIEW = "NEEDS_REVIEW"


class SeverityLevel(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class TriggerType(StrEnum):
    AUTOMATIC = "AUTOMATIC"
    MANUAL = "MANUAL"
    RETRY = "RETRY"


class AnalysisLayer(StrEnum):
    DECISIONS_API = "DECISIONS_API"
    REASONING_MODEL = "REASONING_MODEL"


class StepStatus(StrEnum):
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class IssueDisposition(StrEnum):
    PENDING = "PENDING"
    CREATED = "CREATED"
    MATCHED = "MATCHED"
    REJECTED = "REJECTED"


class ManualDecision(StrEnum):
    NO_COMPLAINT = "NO_COMPLAINT"
    COMPLAINTS_CONFIRMED = "COMPLAINTS_CONFIRMED"


class FeedbackType(StrEnum):
    CORRECT = "CORRECT"
    WRONG_DEPARTMENT = "WRONG_DEPARTMENT"
    WRONG_SEVERITY = "WRONG_SEVERITY"
    MISSED_COMPLAINT = "MISSED_COMPLAINT"
    FALSE_POSITIVE = "FALSE_POSITIVE"
    INCORRECT_SPLIT = "INCORRECT_SPLIT"


COMPLAINT_STATUS = ENUM(ComplaintStatus, name="complaint_status", metadata=Base.metadata)
COMPLAINT_EVENT_TYPE = ENUM(
    ComplaintEventType, name="complaint_event_type", metadata=Base.metadata
)
STAY_STATUS = ENUM(StayStatus, name="stay_status", metadata=Base.metadata)
COMPLAINT_TYPE = ENUM(ComplaintType, name="complaint_type", metadata=Base.metadata)
CANCELLATION_CODE = ENUM(CancellationCode, name="cancellation_code", metadata=Base.metadata)
ANALYSIS_STATUS = ENUM(AnalysisStatus, name="analysis_status", metadata=Base.metadata)
SEVERITY_LEVEL = ENUM(SeverityLevel, name="severity_level", metadata=Base.metadata)
TRIGGER_TYPE = ENUM(TriggerType, name="trigger_type", metadata=Base.metadata)
ANALYSIS_LAYER = ENUM(AnalysisLayer, name="analysis_layer", metadata=Base.metadata)
STEP_STATUS = ENUM(StepStatus, name="step_status", metadata=Base.metadata)
ISSUE_DISPOSITION = ENUM(IssueDisposition, name="issue_disposition", metadata=Base.metadata)
MANUAL_DECISION = ENUM(ManualDecision, name="manual_decision", metadata=Base.metadata)
FEEDBACK_TYPE = ENUM(FeedbackType, name="feedback_type", metadata=Base.metadata)
