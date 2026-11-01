"""Guardian linking and explicit pickup authorization domain service."""

from datetime import datetime, timezone
import json
from typing import List, Optional, Tuple, Dict, Any
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.student import Student, StudentGuardian, GuardianRelationshipType
from app.models.user import User, UserRole, ParentProfile
from app.models.qr_pass import QRPass, QRPassPurpose, QRPassStatus
from app.models.audit import AuditLog
from app.schemas.student import GuardianLinkRequest, GuardianLinkUpdateRequest
from app.security.hashing import hash_password


class GuardianService:
    """Manages guardian-student links and explicit pickup authorizations."""

    @staticmethod
    def list_guardians_for_school(
        db: Session,
        school_id: int
    ) -> List[Dict[str, Any]]:
        """List all guardians and their linked children for a specific school."""
        # Find all parent_profile IDs linked to students in this school
        linked_parents_query = db.query(StudentGuardian.parent_id).filter(
            StudentGuardian.school_id == school_id
        ).distinct()
        linked_parent_ids = [r[0] for r in linked_parents_query.all()]

        # Query all ParentProfiles that are either linked to a student in this school
        # or whose User account belongs to this school
        query = db.query(ParentProfile).join(User).filter(
            (ParentProfile.id.in_(linked_parent_ids)) | (User.school_id == school_id)
        ).distinct()

        parent_profiles = query.all()
        results = []

        for pp in parent_profiles:
            user = pp.user
            if not user or user.role != UserRole.PARENT:
                continue

            # Gather linked children in this school
            linked_children = []
            for link in pp.student_links:
                if link.school_id == school_id and link.student:
                    linked_children.append({
                        "link_id": link.id,
                        "student_id": link.student.id,
                        "student_name": link.student.full_name,
                        "admission_number": link.student.admission_number,
                        "class_name": link.student.class_group.name if link.student.class_group else "General",
                        "relationship": link.relationship_type.value if hasattr(link.relationship_type, "value") else str(link.relationship_type),
                        "can_pickup": link.can_pickup,
                        "can_dropoff": link.can_dropoff,
                        "is_active": link.is_active,
                        "restrictions_note": link.restrictions_note,
                        "photo_url": link.student.photo_url,
                    })

            # Primary relationship for filtering
            primary_rel = linked_children[0]["relationship"] if linked_children else "GUARDIAN"

            results.append({
                "id": pp.id,
                "user_id": user.id,
                "first_name": user.first_name,
                "last_name": user.last_name,
                "full_name": user.full_name,
                "email": user.email,
                "username": user.username or user.email,
                "display_password": pp.display_password or "Password123!",
                "phone_number": user.phone_number or "—",
                "raw_phone": user.phone_number or "",
                "address": pp.address or "",
                "emergency_contact_phone": pp.emergency_contact_phone or "",
                "identification_number": pp.identification_number or "",
                "is_active": user.is_active,
                "primary_relationship": primary_rel,
                "linked_children": linked_children,
                "children_count": len(linked_children),
            })

        results.sort(key=lambda x: x["full_name"].lower())
        return results

    @staticmethod
    def get_guardian_details(
        db: Session,
        school_id: int,
        parent_id: int
    ) -> Optional[Dict[str, Any]]:
        """Fetch single guardian details along with children in this school."""
        pp = db.query(ParentProfile).filter(ParentProfile.id == parent_id).first()
        if not pp or not pp.user:
            return None

        # Verify access: parent must belong to this school or have links in this school
        has_school_link = any(link.school_id == school_id for link in pp.student_links)
        if not has_school_link and pp.user.school_id != school_id:
            return None

        linked_children = []
        for link in pp.student_links:
            if link.school_id == school_id and link.student:
                linked_children.append({
                    "link_id": link.id,
                    "student_id": link.student.id,
                    "student_name": link.student.full_name,
                    "admission_number": link.student.admission_number,
                    "class_name": link.student.class_group.name if link.student.class_group else "General",
                    "relationship": link.relationship_type.value if hasattr(link.relationship_type, "value") else str(link.relationship_type),
                    "can_pickup": link.can_pickup,
                    "can_dropoff": link.can_dropoff,
                    "is_active": link.is_active,
                    "restrictions_note": link.restrictions_note,
                })

        return {
            "id": pp.id,
            "user_id": pp.user.id,
            "first_name": pp.user.first_name,
            "last_name": pp.user.last_name,
            "full_name": pp.user.full_name,
            "email": pp.user.email,
            "username": pp.user.username or pp.user.email,
            "display_password": pp.display_password or "Password123!",
            "phone_number": pp.user.phone_number or "",
            "address": pp.address or "",
            "emergency_contact_phone": pp.emergency_contact_phone or "",
            "identification_number": pp.identification_number or "",
            "is_active": pp.user.is_active,
            "linked_children": linked_children,
            "children_count": len(linked_children),
        }

    @staticmethod
    def create_guardian(
        db: Session,
        school_id: int,
        actor_user_id: int,
        first_name: str,
        last_name: str,
        email: str,
        password: str,
        username: Optional[str] = None,
        phone_number: Optional[str] = None,
        address: Optional[str] = None,
        emergency_contact_phone: Optional[str] = None,
        identification_number: Optional[str] = None,
        student_id: Optional[int] = None,
        relationship_type: GuardianRelationshipType = GuardianRelationshipType.MOTHER,
        can_pickup: bool = True,
        can_dropoff: bool = True,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> Tuple[Optional[ParentProfile], Optional[str]]:
        """Create a new parent user and profile, optionally linking to a student."""
        norm_email = email.strip().lower()
        clean_username = (username.strip().lower() if username and username.strip() else None) or norm_email

        existing_user = db.query(User).filter(
            (User.email == norm_email) | (User.username == clean_username)
        ).first()
        if existing_user:
            # If user already exists and is a PARENT, reuse their ParentProfile
            if existing_user.role == UserRole.PARENT:
                pp = existing_user.parent_profile
                if not pp:
                    pp = ParentProfile(user_id=existing_user.id, display_password=password)
                    db.add(pp)
                    db.flush()
                if not pp.display_password:
                    pp.display_password = password
                # If student_id provided, link them
                if student_id:
                    existing_link = db.query(StudentGuardian).filter(
                        StudentGuardian.student_id == student_id,
                        StudentGuardian.parent_id == pp.id
                    ).first()
                    if not existing_link:
                        link = StudentGuardian(
                            school_id=school_id,
                            student_id=student_id,
                            parent_id=pp.id,
                            relationship_type=relationship_type,
                            can_pickup=can_pickup,
                            can_dropoff=can_dropoff,
                            is_active=True
                        )
                        db.add(link)
                db.commit()
                return pp, None
            else:
                return None, f"An account with email/username '{norm_email}' already exists with role {existing_user.role}."

        if len(password) < 8:
            return None, "Password must be at least 8 characters long."

        new_user = User(
            school_id=school_id,
            email=norm_email,
            username=clean_username,
            hashed_password=hash_password(password),
            first_name=first_name.strip(),
            last_name=last_name.strip(),
            phone_number=phone_number.strip() if phone_number else None,
            role=UserRole.PARENT,
            is_active=True,
            is_verified=True
        )
        db.add(new_user)
        db.flush()

        parent_prof = ParentProfile(
            user_id=new_user.id,
            address=address.strip() if address else None,
            emergency_contact_phone=emergency_contact_phone.strip() if emergency_contact_phone else None,
            identification_number=identification_number.strip() if identification_number else None,
            display_password=password
        )
        db.add(parent_prof)
        db.flush()

        if student_id:
            student = db.query(Student).filter(
                Student.id == student_id,
                Student.school_id == school_id
            ).first()
            if student:
                link = StudentGuardian(
                    school_id=school_id,
                    student_id=student.id,
                    parent_id=parent_prof.id,
                    relationship_type=relationship_type,
                    can_pickup=can_pickup,
                    can_dropoff=can_dropoff,
                    is_active=True
                )
                db.add(link)

        audit = AuditLog(
            school_id=school_id,
            actor_user_id=actor_user_id,
            event_type="GUARDIAN_CREATED",
            target_type="ParentProfile",
            target_id=str(parent_prof.id),
            ip_address=client_ip,
            details_json=json.dumps({
                "name": new_user.full_name,
                "email": new_user.email,
                "student_id": student_id
            })
        )
        db.add(audit)
        db.commit()
        db.refresh(parent_prof)
        return parent_prof, None

    @staticmethod
    def update_guardian(
        db: Session,
        school_id: int,
        parent_id: int,
        actor_user_id: int,
        first_name: str,
        last_name: str,
        email: str,
        username: Optional[str] = None,
        password: Optional[str] = None,
        phone_number: Optional[str] = None,
        address: Optional[str] = None,
        emergency_contact_phone: Optional[str] = None,
        identification_number: Optional[str] = None,
        is_active: bool = True,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> Tuple[Optional[ParentProfile], Optional[str]]:
        """Update guardian demographic and contact information, username, and password."""
        pp = db.query(ParentProfile).filter(ParentProfile.id == parent_id).first()
        if not pp or not pp.user:
            return None, "Guardian profile not found."

        norm_email = email.strip().lower()
        if norm_email != pp.user.email.lower():
            existing = db.query(User).filter(User.email == norm_email, User.id != pp.user.id).first()
            if existing:
                return None, f"Email address {norm_email} is already in use by another user."

        clean_username = (username.strip().lower() if username and username.strip() else None) or norm_email
        if clean_username != (pp.user.username or ""):
            existing_u = db.query(User).filter(User.username == clean_username, User.id != pp.user.id).first()
            if existing_u:
                return None, f"Username '{clean_username}' is already in use by another user."
            pp.user.username = clean_username

        if password and password.strip():
            clean_pw = password.strip()
            if len(clean_pw) < 8:
                return None, "Password must be at least 8 characters long."
            pp.user.hashed_password = hash_password(clean_pw)
            pp.display_password = clean_pw

        was_active = pp.user.is_active
        pp.user.first_name = first_name.strip()
        pp.user.last_name = last_name.strip()
        pp.user.email = norm_email
        pp.user.phone_number = phone_number.strip() if phone_number else None
        pp.user.is_active = is_active

        pp.address = address.strip() if address else None
        pp.emergency_contact_phone = emergency_contact_phone.strip() if emergency_contact_phone else None
        pp.identification_number = identification_number.strip() if identification_number else None

        # If deactivated, revoke any active QR passes immediately
        if was_active and not is_active:
            active_passes = db.query(QRPass).filter(
                QRPass.school_id == school_id,
                QRPass.parent_id == pp.id,
                QRPass.status == QRPassStatus.ACTIVE
            ).all()
            for p in active_passes:
                p.status = QRPassStatus.REVOKED
                p.revoked_at = datetime.now(timezone.utc)
                p.revocation_reason = "Guardian account was deactivated by school administration."

        audit = AuditLog(
            school_id=school_id,
            actor_user_id=actor_user_id,
            event_type="GUARDIAN_UPDATED",
            target_type="ParentProfile",
            target_id=str(pp.id),
            ip_address=client_ip,
            details_json=json.dumps({
                "name": pp.user.full_name,
                "email": pp.user.email,
                "is_active": is_active
            })
        )
        db.add(audit)
        db.commit()
        db.refresh(pp)
        return pp, None

    @staticmethod
    def delete_guardian(
        db: Session,
        school_id: int,
        parent_id: int,
        actor_user_id: int,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> Tuple[bool, str]:
        """
        Delete or unlink a guardian from the school.
        Safely revokes active QR passes and unlinks student relationships.
        """
        pp = db.query(ParentProfile).filter(ParentProfile.id == parent_id).first()
        if not pp or not pp.user:
            return False, "Guardian profile not found."

        user = pp.user
        guardian_name = user.full_name

        # 1. Invalidate active QR passes for this parent in this school
        active_passes = db.query(QRPass).filter(
            QRPass.school_id == school_id,
            QRPass.parent_id == pp.id,
            QRPass.status == QRPassStatus.ACTIVE
        ).all()
        for p in active_passes:
            p.status = QRPassStatus.REVOKED
            p.revoked_at = datetime.now(timezone.utc)
            p.revocation_reason = "Guardian deleted/unlinked by school administration."

        # 2. Delete all student-guardian links in this school
        db.query(StudentGuardian).filter(
            StudentGuardian.school_id == school_id,
            StudentGuardian.parent_id == pp.id
        ).delete(synchronize_session=False)

        # 3. Check if parent has remaining links in other schools
        remaining_links_other_schools = db.query(StudentGuardian).filter(
            StudentGuardian.parent_id == pp.id
        ).count()

        if remaining_links_other_schools == 0:
            # Safe to delete parent profile and user completely
            db.delete(pp)
            db.delete(user)

        audit = AuditLog(
            school_id=school_id,
            actor_user_id=actor_user_id,
            event_type="GUARDIAN_DELETED",
            target_type="ParentProfile",
            target_id=str(parent_id),
            ip_address=client_ip,
            details_json=json.dumps({
                "deleted_guardian": guardian_name,
                "email": user.email,
            })
        )
        db.add(audit)
        db.commit()
        return True, f"Guardian '{guardian_name}' has been successfully deleted."

    @staticmethod
    def link_child_to_guardian(
        db: Session,
        school_id: int,
        parent_id: int,
        student_id: int,
        relationship_type: GuardianRelationshipType,
        can_pickup: bool = True,
        can_dropoff: bool = True,
        restrictions_note: Optional[str] = None,
        actor_user_id: int = 1,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> Tuple[bool, str]:
        """Link a student to a guardian with explicit authorization."""
        student = db.query(Student).filter(
            Student.id == student_id,
            Student.school_id == school_id
        ).first()
        if not student:
            return False, "Student not found in your school."

        pp = db.query(ParentProfile).filter(ParentProfile.id == parent_id).first()
        if not pp:
            return False, "Guardian profile not found."

        existing = db.query(StudentGuardian).filter(
            StudentGuardian.student_id == student_id,
            StudentGuardian.parent_id == parent_id
        ).first()
        if existing:
            return False, f"{student.full_name} is already linked to this guardian."

        link = StudentGuardian(
            school_id=school_id,
            student_id=student_id,
            parent_id=parent_id,
            relationship_type=relationship_type,
            can_pickup=can_pickup,
            can_dropoff=can_dropoff,
            restrictions_note=restrictions_note.strip() if restrictions_note else None,
            is_active=True
        )
        db.add(link)
        db.flush()

        audit = AuditLog(
            school_id=school_id,
            actor_user_id=actor_user_id,
            event_type="GUARDIAN_LINKED",
            target_type="StudentGuardian",
            target_id=str(link.id),
            ip_address=client_ip,
            details_json=json.dumps({
                "student_id": student_id,
                "parent_id": parent_id,
                "relationship": link.relationship_type.value if hasattr(link.relationship_type, "value") else str(link.relationship_type)
            })
        )
        db.add(audit)
        db.commit()
        return True, f"{student.full_name} successfully linked to guardian."

    @staticmethod
    def unlink_child_from_guardian(
        db: Session,
        school_id: int,
        link_id: int,
        actor_user_id: int,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> Tuple[bool, str]:
        """Unlink a student from a guardian and revoke any active QR passes."""
        link = db.query(StudentGuardian).filter(
            StudentGuardian.id == link_id,
            StudentGuardian.school_id == school_id
        ).first()
        if not link:
            return False, "Link record not found."

        # Revoke active passes
        active_passes = db.query(QRPass).filter(
            QRPass.school_id == school_id,
            QRPass.student_id == link.student_id,
            QRPass.parent_id == link.parent_id,
            QRPass.status == QRPassStatus.ACTIVE
        ).all()
        for p in active_passes:
            p.status = QRPassStatus.REVOKED
            p.revoked_at = datetime.now(timezone.utc)
            p.revocation_reason = "Child was unlinked from guardian by school administration."

        student_name = link.student.full_name if link.student else "Student"
        db.delete(link)

        audit = AuditLog(
            school_id=school_id,
            actor_user_id=actor_user_id,
            event_type="GUARDIAN_UNLINKED",
            target_type="StudentGuardian",
            target_id=str(link_id),
            ip_address=client_ip,
            details_json=json.dumps({
                "link_id": link_id,
                "student": student_name
            })
        )
        db.add(audit)
        db.commit()
        return True, f"{student_name} was successfully unlinked from this guardian."

    @staticmethod
    def list_guardians_for_student(
        db: Session,
        school_id: int,
        student_id: int
    ) -> List[StudentGuardian]:
        """List all linked guardians and their authorization permissions for a student."""
        return db.query(StudentGuardian).filter(
            StudentGuardian.school_id == school_id,
            StudentGuardian.student_id == student_id
        ).all()

    @staticmethod
    def link_guardian(
        db: Session,
        school_id: int,
        student_id: int,
        actor_user_id: int,
        data: GuardianLinkRequest,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> StudentGuardian:
        """
        Link an authorized guardian to a student with explicit drop-off and pickup permissions.
        """
        # Verify student exists in this school
        student = db.query(Student).filter(
            Student.id == student_id,
            Student.school_id == school_id
        ).first()
        if not student:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Student not found in your school."
            )

        # Verify parent profile exists
        parent_profile = db.query(ParentProfile).filter(
            ParentProfile.id == data.parent_id
        ).first()
        if not parent_profile:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Parent / Guardian profile not found."
            )

        # Check for existing link
        existing = db.query(StudentGuardian).filter(
            StudentGuardian.student_id == student_id,
            StudentGuardian.parent_id == data.parent_id
        ).first()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This guardian is already linked to the student."
            )

        link = StudentGuardian(
            school_id=school_id,
            student_id=student_id,
            parent_id=data.parent_id,
            relationship_type=data.relationship_type,
            can_dropoff=data.can_dropoff,
            can_pickup=data.can_pickup,
            valid_from=data.valid_from,
            valid_until=data.valid_until,
            restrictions_note=data.restrictions_note.strip() if data.restrictions_note else None,
            is_active=True
        )
        db.add(link)
        db.flush()

        audit = AuditLog(
            school_id=school_id,
            actor_user_id=actor_user_id,
            event_type="GUARDIAN_LINKED",
            target_type="StudentGuardian",
            target_id=str(link.id),
            ip_address=client_ip,
            details_json=json.dumps({
                "student_id": student_id,
                "parent_id": data.parent_id,
                "relationship": link.relationship_type.value if hasattr(link.relationship_type, "value") else str(link.relationship_type),
                "can_pickup": link.can_pickup
            })
        )
        db.add(audit)
        db.commit()
        db.refresh(link)
        return link

    @staticmethod
    def update_guardian_authorization(
        db: Session,
        school_id: int,
        link_id: int,
        actor_user_id: int,
        data: GuardianLinkUpdateRequest,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> StudentGuardian:
        """
        Update guardian pickup permissions.
        CRITICAL CHILD SAFETY RULE:
        If pickup authorization is revoked or disabled, all active PICKUP QR passes
        for this student and parent are IMMEDIATELY revoked in the same transaction.
        """
        link = db.query(StudentGuardian).filter(
            StudentGuardian.id == link_id,
            StudentGuardian.school_id == school_id
        ).first()
        if not link:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Guardian authorization link not found."
            )

        was_authorized = link.can_pickup and link.is_active
        now_utc = datetime.now(timezone.utc)

        # Apply updates
        if data.relationship_type:
            link.relationship_type = data.relationship_type
        link.can_dropoff = data.can_dropoff
        link.can_pickup = data.can_pickup
        link.valid_from = data.valid_from
        link.valid_until = data.valid_until
        link.restrictions_note = data.restrictions_note.strip() if data.restrictions_note else None
        link.is_active = data.is_active

        is_now_authorized = link.can_pickup and link.is_active

        # If authorization was revoked, invalidate outstanding active passes immediately
        revoked_passes_count = 0
        if was_authorized and not is_now_authorized:
            active_passes = db.query(QRPass).filter(
                QRPass.school_id == school_id,
                QRPass.student_id == link.student_id,
                QRPass.parent_id == link.parent_id,
                QRPass.purpose == QRPassPurpose.PICKUP,
                QRPass.status == QRPassStatus.ACTIVE
            ).all()

            for p in active_passes:
                p.status = QRPassStatus.REVOKED
                p.revoked_at = now_utc
                p.revocation_reason = "Guardian pickup authorization was revoked by school administration."
                revoked_passes_count += 1

        event_name = "PERMISSION_REVOKED" if (was_authorized and not is_now_authorized) else "PERMISSION_CHANGED"
        audit = AuditLog(
            school_id=school_id,
            actor_user_id=actor_user_id,
            event_type=event_name,
            target_type="StudentGuardian",
            target_id=str(link.id),
            ip_address=client_ip,
            details_json=json.dumps({
                "student_id": link.student_id,
                "parent_id": link.parent_id,
                "can_pickup": link.can_pickup,
                "is_active": link.is_active,
                "revoked_qr_passes_count": revoked_passes_count
            })
        )
        db.add(audit)
        db.commit()
        db.refresh(link)
        return link

    @staticmethod
    def revoke_guardian(
        db: Session,
        school_id: int,
        link_id: int,
        actor_user_id: int,
        reason: Optional[str] = "Revoked by school administrator",
        client_ip: Optional[str] = "127.0.0.1"
    ) -> bool:
        """Completely revoke a guardian's authorization for a student."""
        update_data = GuardianLinkUpdateRequest(
            can_pickup=False,
            can_dropoff=False,
            is_active=False,
            restrictions_note=reason
        )
        GuardianService.update_guardian_authorization(
            db, school_id, link_id, actor_user_id, update_data, client_ip
        )
        return True
