"""Staff management service for school administrators."""

import json
from typing import List, Optional
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.user import User, UserRole, StaffProfile
from app.models.school import School
from app.models.audit import AuditLog
from app.security.hashing import hash_password


class StaffService:
    """Business logic for school staff account administration and role management."""

    @staticmethod
    def list_school_staff(db: Session, school_id: int) -> List[User]:
        """List all staff and admin accounts belonging strictly to this school."""
        return (
            db.query(User)
            .filter(
                User.school_id == school_id,
                User.role.in_([UserRole.STAFF, UserRole.SCHOOL_ADMIN])
            )
            .order_by(User.role, User.last_name, User.first_name)
            .all()
        )

    @staticmethod
    def create_staff_user(
        db: Session,
        school_id: int,
        creator_admin_id: int,
        email: str,
        password: str,
        first_name: str,
        last_name: str,
        phone_number: Optional[str] = None,
        role: UserRole = UserRole.STAFF,
        client_ip: Optional[str] = None
    ) -> User:
        """Create a new staff member or school administrator for this school."""
        school = db.query(School).filter(School.id == school_id).first()
        if school and not school.is_operational:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Your subscription plan has expired. You need to subscribe again to add staff."
            )

        norm_email = email.strip().lower()

        # Check plan staff capacity limit
        sub = school.subscription if school else None
        max_staff = sub.plan.max_staff if sub and sub.plan else None
        if max_staff is not None and max_staff > 0:
            current_staff = db.query(User).filter(
                User.school_id == school_id,
                User.role.in_([UserRole.STAFF, UserRole.SCHOOL_ADMIN])
            ).count()
            if current_staff >= max_staff:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"You have reached your plan staff capacity limit of {max_staff} staff members. Please upgrade your subscription plan to add more staff."
                )

        # Check unique email across system
        existing = db.query(User).filter(User.email == norm_email).first()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"An account with email {norm_email} already exists."
            )

        if len(password) < 8:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Password must be at least 8 characters long."
            )

        new_user = User(
            school_id=school_id,
            email=norm_email,
            hashed_password=hash_password(password),
            first_name=first_name.strip(),
            last_name=last_name.strip(),
            phone_number=phone_number.strip() if phone_number else None,
            role=role,
            is_active=True,
            is_verified=True
        )
        db.add(new_user)
        db.flush()

        # Create staff profile
        staff_prof = StaffProfile(
            user_id=new_user.id,
            employee_id=f"STF-{school_id}-{new_user.id:03d}",
            department="Operations",
            can_scan_qr=True,
            can_manual_release=True
        )
        db.add(staff_prof)

        # Audit Log
        audit = AuditLog(
            school_id=school_id,
            actor_user_id=creator_admin_id,
            event_type="STAFF_USER_CREATED",
            target_type="User",
            target_id=str(new_user.id),
            ip_address=client_ip or "127.0.0.1",
            details_json=json.dumps({
                "email": new_user.email,
                "full_name": new_user.full_name,
                "role": new_user.role.value if hasattr(new_user.role, "value") else str(new_user.role)
            })
        )
        db.add(audit)
        db.commit()
        db.refresh(new_user)
        return new_user

    @staticmethod
    def toggle_staff_status(
        db: Session,
        school_id: int,
        target_user_id: int,
        admin_user_id: int,
        client_ip: Optional[str] = None
    ) -> User:
        """Activate or deactivate a staff member."""
        if target_user_id == admin_user_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Administrators cannot deactivate their own account."
            )

        target = db.query(User).filter(
            User.id == target_user_id,
            User.school_id == school_id
        ).first()

        if not target:
            raise HTTPException(status_code=404, detail="Staff account not found in your school.")

        target.is_active = not target.is_active
        new_state = target.is_active

        event = "STAFF_USER_ACTIVATED" if new_state else "STAFF_USER_DEACTIVATED"
        audit = AuditLog(
            school_id=school_id,
            actor_user_id=admin_user_id,
            event_type=event,
            target_type="User",
            target_id=str(target.id),
            ip_address=client_ip or "127.0.0.1",
            details_json=json.dumps({
                "email": target.email,
                "is_active": new_state
            })
        )
        db.add(audit)
        db.commit()
        db.refresh(target)
        return target
