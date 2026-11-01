"""Pydantic schemas for student arrival check-ins and pickup departure confirmations."""

from datetime import datetime, date
from typing import Optional, Union
from pydantic import BaseModel, Field


class ArrivalCreateRequest(BaseModel):
    """Payload to confirm an arrival at the school gate."""
    student_id: Optional[Union[int, str]] = None
    admission_number: Optional[str] = None
    qr_pass_id: Optional[int] = None
    notes: Optional[str] = None


class ArrivalResponse(BaseModel):
    """Confirmation payload returned after student arrival is recorded."""
    id: int
    school_id: int
    student_id: int
    student_name: str
    admission_number: str
    arrival_date: date
    arrival_time: datetime
    staff_name: str
    status: str
    notes: Optional[str] = None


class PickupConfirmRequest(BaseModel):
    """Payload to execute verified child release."""
    student_id: Optional[Union[int, str]] = None
    admission_number: Optional[str] = None
    parent_profile_id: int
    qr_pass_id: Optional[int] = None
    notes: Optional[str] = None


class PickupEmergencyOverrideRequest(BaseModel):
    """Payload for administrative emergency pickup override."""
    student_id: Optional[Union[int, str]] = None
    admission_number: Optional[str] = None
    collector_name: str = Field(..., min_length=2, description="Full name of emergency collector")
    collector_phone: str = Field(..., min_length=7, description="Phone number of emergency collector")
    reason: str = Field(..., min_length=10, description="Detailed justification for emergency release")
    approver_admin_user_id: int


class PickupResponse(BaseModel):
    """Confirmation payload returned after student pickup is completed."""
    id: int
    school_id: int
    student_id: int
    student_name: str
    admission_number: str
    pickup_time: datetime
    staff_name: str
    collector_name: Optional[str] = None
    verification_outcome: str
    notes: Optional[str] = None
