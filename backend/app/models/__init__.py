"""Import the complete HotelScope schema into Base.metadata.

Scoped navigation is view-only. Write foreign keys explicitly and flush parents
before dependents. Only assignment details inherit an ID through a relationship.
"""

from .analysis import AIFeedback, AnalysisIssue, AnalysisRun, AnalysisStep
from .complaints import Complaint, ComplaintCategory, ComplaintComment, SLAPolicy
from .history import ComplaintAssignmentHistory, ComplaintHistory
from .notifications import ComplaintMention, Notification
from .organization import Department, Hotel, HotelMembership, Role, User
from .reviews import Review, ReviewSource

__all__ = [
    "AIFeedback",
    "AnalysisIssue",
    "AnalysisRun",
    "AnalysisStep",
    "Complaint",
    "ComplaintAssignmentHistory",
    "ComplaintCategory",
    "ComplaintComment",
    "ComplaintHistory",
    "ComplaintMention",
    "Department",
    "Hotel",
    "HotelMembership",
    "Notification",
    "Review",
    "ReviewSource",
    "Role",
    "SLAPolicy",
    "User",
]
