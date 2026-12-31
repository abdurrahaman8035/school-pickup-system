"""Pydantic schemas for QR pass generation, validation, and verification."""

from datetime import datetime
from typing import Optional, List, Dict, Any
from pydantic import BaseModel, Field

from app.models.qr_pass import QRPassPurpose, QRPassStatus


class QRPassGenerateRequest(BaseModel):
    """Request payload to generate a short-lived QR pass."""
    student_id: int
    purpose: QRPassPurpose


class QRPassValidateRequest(BaseModel):
    """Staff scanner request to validate a scanned QR payload."""
    payload: str
    expected_purpose: QRPassPurpose


class QRPassResponse(BaseModel):
    """Details of a generated QR pass returned to the parent's phone."""
    id: int
    school_id: int
    student_id: int
    student_name: str
    student_admission: str
    class_name: str
    purpose: str
    status: str
    expires_at: datetime
    seconds_remaining: int
    qr_data_uri: str
    raw_token: str
    students: Optional[List[Dict[str, Any]]] = None


class QRPassValidationResult(BaseModel):
    """Validation outcome returned to authenticated staff scanner."""
    is_valid: bool
    qr_pass_id: int
    purpose: str
    school_id: int
    student_id: int
    student_name: str
    student_admission: str
    class_name: str
    parent_id: int
    parent_name: str
    parent_phone: Optional[str] = None
    relationship: str
    can_pickup: bool
    can_dropoff: bool
    restrictions_note: Optional[str] = None
    on_campus_status: str
    arrival_record_id: Optional[int] = None
    parent_photo_url: Optional[str] = None
    student_photo_url: Optional[str] = None
    alert_dispatched: bool = False
    alert_message: Optional[str] = None
    students: Optional[List[Dict[str, Any]]] = None
