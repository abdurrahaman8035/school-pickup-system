"""Authentication request and response schemas."""

from typing import Optional
from pydantic import BaseModel


class LoginRequest(BaseModel):
    """Schema for JSON credentials login."""
    email: str
    password: str


class LoginResponse(BaseModel):
    """Schema returned upon successful authentication."""
    status: str
    user_id: int
    email: str
    role: str
    school_id: Optional[int] = None
    redirect_url: str
    token: str


class UserMeResponse(BaseModel):
    """Schema for authenticated user profile inspection."""
    id: int
    email: str
    first_name: str
    last_name: str
    role: str
    school_id: Optional[int] = None
    school_name: Optional[str] = None
    phone_number: Optional[str] = None
