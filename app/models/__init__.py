"""Aggregate export of all SQLAlchemy ORM models."""

from app.models.base import Base, TimestampMixin
from app.models.school import School, SchoolSetting
from app.models.subscription import (
    SubscriptionPlan,
    SchoolSubscription,
    SubscriptionStatus,
    SubscriptionPayment,
)
from app.models.user import (
    User,
    UserRole,
    StaffProfile,
    ParentProfile,
)
from app.models.student import (
    ClassGroup,
    Student,
    StudentGuardian,
    GuardianRelationshipType,
)
from app.models.qr_pass import (
    QRPass,
    QRPassPurpose,
    QRPassStatus,
)
from app.models.attendance import (
    ArrivalRecord,
    ArrivalStatus,
    PickupRecord,
    PickupVerificationOutcome,
)
from app.models.audit import AuditLog

__all__ = [
    "Base",
    "TimestampMixin",
    "School",
    "SchoolSetting",
    "SubscriptionPlan",
    "SchoolSubscription",
    "SubscriptionStatus",
    "SubscriptionPayment",
    "User",
    "UserRole",
    "StaffProfile",
    "ParentProfile",
    "ClassGroup",
    "Student",
    "StudentGuardian",
    "GuardianRelationshipType",
    "QRPass",
    "QRPassPurpose",
    "QRPassStatus",
    "ArrivalRecord",
    "ArrivalStatus",
    "PickupRecord",
    "PickupVerificationOutcome",
    "AuditLog",
]
