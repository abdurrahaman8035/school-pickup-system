"""Pydantic schemas for student, class grouping, and guardian authorization management."""

from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, Field

from app.models.student import GuardianRelationshipType


# ==========================================
# Student Schemas
# ==========================================

class StudentCreateRequest(BaseModel):
    """Payload for registering a new student."""
    admission_number: str = Field(..., min_length=1, max_length=50)
    first_name: str = Field(..., min_length=1, max_length=100)
    last_name: str = Field(..., min_length=1, max_length=100)
    gender: Optional[str] = Field(None, max_length=20)
    class_group_id: Optional[int] = None


class StudentUpdateRequest(BaseModel):
    """Payload for modifying an existing student."""
    first_name: str = Field(..., min_length=1, max_length=100)
    last_name: str = Field(..., min_length=1, max_length=100)
    gender: Optional[str] = Field(None, max_length=20)
    class_group_id: Optional[int] = None
    is_active: bool = True


class StudentResponse(BaseModel):
    """Serialized student representation."""
    id: int
    school_id: int
    admission_number: str
    first_name: str
    last_name: str
    full_name: str
    gender: Optional[str] = None
    class_group_id: Optional[int] = None
    class_group_name: Optional[str] = None
    is_active: bool


# ==========================================
# Class Group Schemas
# ==========================================

class ClassGroupCreateRequest(BaseModel):
    """Payload for creating a class or year group."""
    name: str = Field(..., min_length=1, max_length=100)
    grade_level: Optional[str] = Field(None, max_length=50)


class ClassGroupResponse(BaseModel):
    """Serialized class group representation."""
    id: int
    school_id: int
    name: str
    grade_level: Optional[str] = None
    student_count: int = 0


# ==========================================
# Guardian Authorization Link Schemas
# ==========================================

class GuardianLinkRequest(BaseModel):
    """Payload for linking a guardian to a student with explicit permissions."""
    parent_id: int
    relationship_type: GuardianRelationshipType = GuardianRelationshipType.MOTHER
    can_dropoff: bool = True
    can_pickup: bool = True
    valid_from: Optional[datetime] = None
    valid_until: Optional[datetime] = None
    restrictions_note: Optional[str] = None


class GuardianLinkUpdateRequest(BaseModel):
    """Payload for updating guardian authorization rights."""
    relationship_type: Optional[GuardianRelationshipType] = None
    can_dropoff: bool = True
    can_pickup: bool = True
    valid_from: Optional[datetime] = None
    valid_until: Optional[datetime] = None
    restrictions_note: Optional[str] = None
    is_active: bool = True


class GuardianLinkResponse(BaseModel):
    """Serialized guardian relationship and permission details."""
    id: int
    student_id: int
    parent_id: int
    parent_name: str
    parent_email: str
    parent_phone: Optional[str] = None
    relationship_type: str
    can_dropoff: bool
    can_pickup: bool
    valid_from: Optional[datetime] = None
    valid_until: Optional[datetime] = None
    restrictions_note: Optional[str] = None
    is_active: bool
    is_currently_authorized: bool
