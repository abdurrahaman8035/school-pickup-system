"""Guardian linking and explicit pickup authorization domain service."""

import os
import re
import uuid
from datetime import datetime, timezone
import json
from typing import List, Optional, Tuple, Dict, Any
from fastapi import HTTPException, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload, selectinload

from app.models.student import Student, StudentGuardian, GuardianRelationshipType
from app.models.school import School
from app.models.user import User, UserRole, ParentProfile
from app.models.qr_pass import QRPass, QRPassPurpose, QRPassStatus
from app.models.guardian_request import GuardianRequest
from app.models.gate_alert import GateAlert
from app.schemas.student import GuardianLinkRequest, GuardianLinkUpdateRequest
from app.security.hashing import hash_password
from app.timezone import lagos_day_start_utc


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
        # or whose User account belongs to this school (eager-loaded to eliminate N+1 lazy loads)
        query = (
            db.query(ParentProfile)
            .options(
                joinedload(ParentProfile.user),
                selectinload(ParentProfile.student_links)
                .joinedload(StudentGuardian.student)
                .joinedload(Student.class_group),
            )
            .join(User)
            .filter(
                (ParentProfile.id.in_(linked_parent_ids)) | (User.school_id == school_id)
            )
            .distinct()
        )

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
                "photo_url": pp.photo_url,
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
            "photo_url": pp.photo_url,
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
        photo_url: Optional[str] = None,
        can_pickup: bool = True,
        can_dropoff: bool = True,
        client_ip: Optional[str] = "127.0.0.1",
        student_ids: Optional[List[int]] = None
    ) -> Tuple[Optional[ParentProfile], Optional[str]]:
        """Create a new parent user and profile, optionally linking one or multiple students."""
        from app.models.school import School
        school = db.query(School).filter(School.id == school_id).first()
        if school and not school.is_operational:
            return None, "Registering new guardians is disabled because the school account is inactive or suspended."

        norm_email = email.strip().lower()
        clean_username = (username.strip().lower() if username and username.strip() else None) or norm_email

        # Collect target student IDs from student_ids list and/or single student_id
        target_sids: List[int] = []
        if student_ids:
            for s in student_ids:
                try:
                    s_int = int(s)
                    if s_int > 0 and s_int not in target_sids:
                        target_sids.append(s_int)
                except (ValueError, TypeError):
                    pass
        if student_id:
            try:
                s_int = int(student_id)
                if s_int > 0 and s_int not in target_sids:
                    target_sids.append(s_int)
            except (ValueError, TypeError):
                pass

        existing_user = db.query(User).filter(
            (User.email == norm_email) | (User.username == clean_username)
        ).first()
        if existing_user:
            # If user already exists and is a PARENT, reuse their ParentProfile
            if existing_user.role == UserRole.PARENT:
                pp = existing_user.parent_profile
                if not pp:
                    pp = ParentProfile(user_id=existing_user.id, display_password=password, photo_url=photo_url)
                    db.add(pp)
                    db.flush()
                if not pp.display_password:
                    pp.display_password = password
                if photo_url and not pp.photo_url:
                    pp.photo_url = photo_url
                # If target students provided, link them
                for sid in target_sids:
                    existing_link = db.query(StudentGuardian).filter(
                        StudentGuardian.student_id == sid,
                        StudentGuardian.parent_id == pp.id
                    ).first()
                    if existing_link:
                        if not existing_link.is_active:
                            existing_link.is_active = True
                            existing_link.relationship_type = relationship_type
                            existing_link.can_pickup = can_pickup
                            existing_link.can_dropoff = can_dropoff
                    else:
                        link = StudentGuardian(
                            school_id=school_id,
                            student_id=sid,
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
            display_password=password,
            photo_url=photo_url
        )
        db.add(parent_prof)
        db.flush()

        for sid in target_sids:
            student = db.query(Student).filter(
                Student.id == sid,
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
        photo_url: Optional[str] = None,
        is_active: bool = True,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> Tuple[Optional[ParentProfile], Optional[str]]:
        """Update guardian demographic and contact information, username, and password."""
        pp = db.query(ParentProfile).filter(ParentProfile.id == parent_id).first()
        if not pp or not pp.user:
            return None, "Guardian profile not found."

        has_school_link = any(link.school_id == school_id for link in pp.student_links)
        if not has_school_link and pp.user.school_id != school_id:
            return None, "Guardian profile not found in your school."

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
        if photo_url:
            pp.photo_url = photo_url.strip() if isinstance(photo_url, str) else photo_url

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

        has_school_link = any(link.school_id == school_id for link in pp.student_links)
        if not has_school_link and pp.user.school_id != school_id:
            return False, "Guardian profile not found in your school."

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

        db.commit()
        return True, f"Guardian '{guardian_name}' has been successfully deleted."

    @staticmethod
    def link_children_to_guardian(
        db: Session,
        school_id: int,
        parent_id: int,
        student_ids: List[int],
        relationship_type: GuardianRelationshipType,
        can_pickup: bool = True,
        can_dropoff: bool = True,
        restrictions_note: Optional[str] = None,
        actor_user_id: int = 1,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> Tuple[bool, str, List[int]]:
        """Link multiple enrolled students to a guardian simultaneously with explicit authorization."""
        school = db.query(School).filter(School.id == school_id).first()
        if school and not school.is_operational:
            return False, "Your school account or subscription is currently inactive or suspended. Linking students to guardians is disabled.", []

        pp = db.query(ParentProfile).filter(ParentProfile.id == parent_id).first()
        if not pp or not pp.user:
            return False, "Guardian profile not found.", []

        has_school_link = any(link.school_id == school_id for link in pp.student_links)
        if not has_school_link and pp.user.school_id != school_id:
            return False, "Guardian profile not found in your school.", []

        # Deduplicate and validate student IDs
        clean_sids: List[int] = []
        for sid in student_ids:
            try:
                sid_int = int(sid)
                if sid_int > 0 and sid_int not in clean_sids:
                    clean_sids.append(sid_int)
            except (ValueError, TypeError):
                continue

        if not clean_sids:
            return False, "Please select at least one student to link.", []

        students = db.query(Student).filter(
            Student.id.in_(clean_sids),
            Student.school_id == school_id
        ).all()
        if not students:
            return False, "None of the selected students were found in your school.", []

        students_map = {s.id: s for s in students}
        linked_names: List[str] = []
        already_linked_names: List[str] = []
        newly_linked_ids: List[int] = []

        for sid in clean_sids:
            st = students_map.get(sid)
            if not st:
                continue

            existing = db.query(StudentGuardian).filter(
                StudentGuardian.student_id == sid,
                StudentGuardian.parent_id == parent_id
            ).first()

            if existing:
                if existing.is_active:
                    already_linked_names.append(st.full_name)
                    continue
                else:
                    existing.is_active = True
                    existing.relationship_type = relationship_type
                    existing.can_pickup = can_pickup
                    existing.can_dropoff = can_dropoff
                    existing.restrictions_note = restrictions_note.strip() if restrictions_note else None
                    linked_names.append(st.full_name)
                    newly_linked_ids.append(sid)
            else:
                new_link = StudentGuardian(
                    school_id=school_id,
                    student_id=sid,
                    parent_id=parent_id,
                    relationship_type=relationship_type,
                    can_pickup=can_pickup,
                    can_dropoff=can_dropoff,
                    restrictions_note=restrictions_note.strip() if restrictions_note else None,
                    is_active=True
                )
                db.add(new_link)
                linked_names.append(st.full_name)
                newly_linked_ids.append(sid)

        guardian_name = pp.user.full_name if pp.user else "guardian"

        if not newly_linked_ids and already_linked_names:
            names_str = ", ".join(already_linked_names)
            verb = "is" if len(already_linked_names) == 1 else "are"
            return False, f"{names_str} {verb} already linked to {guardian_name}.", []

        db.commit()

        if len(newly_linked_ids) == 1:
            msg = f"{linked_names[0]} successfully linked to {guardian_name}."
        else:
            msg = f"{len(newly_linked_ids)} students ({', '.join(linked_names)}) successfully linked to {guardian_name}."

        if already_linked_names:
            verb_already = "was" if len(already_linked_names) == 1 else "were"
            msg += f" ({', '.join(already_linked_names)} {verb_already} already linked)."

        return True, msg, newly_linked_ids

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
        ok, msg, _ = GuardianService.link_children_to_guardian(
            db=db,
            school_id=school_id,
            parent_id=parent_id,
            student_ids=[student_id],
            relationship_type=relationship_type,
            can_pickup=can_pickup,
            can_dropoff=can_dropoff,
            restrictions_note=restrictions_note,
            actor_user_id=actor_user_id,
            client_ip=client_ip
        )
        return ok, msg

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

        if student.school and not student.school.is_operational:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Your school account or subscription is currently inactive or suspended. Linking guardians is disabled."
            )

        # Verify parent profile exists and belongs to this school
        parent_profile = db.query(ParentProfile).filter(
            ParentProfile.id == data.parent_id
        ).first()
        if not parent_profile or not parent_profile.user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Parent / Guardian profile not found."
            )

        # Ensure parent belongs to this school (tenant isolation)
        has_school_link = any(link.school_id == school_id for link in parent_profile.student_links)
        if not has_school_link and parent_profile.user.school_id != school_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Parent / Guardian profile not found in your school."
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

    # ==========================================
    # Guardian Photo & Parent Request Workflows
    # ==========================================

    ALLOWED_PHOTO_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
    MAX_PHOTO_SIZE_BYTES = 5 * 1024 * 1024  # 5 MB

    @staticmethod
    async def save_uploaded_guardian_photo(
        file: Any,
        prefix: str = "guardian"
    ) -> Tuple[Optional[str], Optional[str]]:
        """Validate and persist uploaded guardian image to app/static/uploads/guardians/."""
        if not file or not getattr(file, "filename", None):
            return None, None

        filename = file.filename.strip()
        if not filename:
            return None, None

        ext = os.path.splitext(filename)[1].lower()
        if ext not in GuardianService.ALLOWED_PHOTO_EXTENSIONS:
            allowed_str = ", ".join(sorted(GuardianService.ALLOWED_PHOTO_EXTENSIONS))
            return None, f"Unsupported image format '{ext}'. Allowed: {allowed_str}"

        # Read contents (handles async or sync)
        if hasattr(file, "read"):
            import inspect
            if inspect.iscoroutinefunction(file.read):
                content = await file.read()
            else:
                content = file.read()
        else:
            return None, "Invalid file upload object."

        if len(content) > GuardianService.MAX_PHOTO_SIZE_BYTES:
            return None, "Guardian photo exceeds maximum allowed size of 5MB."

        from app.security.validators import validate_uploaded_file_bytes, verify_safe_target_path
        validation_err = validate_uploaded_file_bytes(
            filename=filename,
            content=content,
            allowed_extensions=GuardianService.ALLOWED_PHOTO_EXTENSIONS,
            max_size_bytes=GuardianService.MAX_PHOTO_SIZE_BYTES,
            max_size_label="5MB",
            item_label="Guardian photo"
        )
        if validation_err:
            return None, validation_err

        static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "uploads", "guardians")
        os.makedirs(static_dir, exist_ok=True)

        safe_prefix = re.sub(r"[^A-Za-z0-9]", "_", prefix.strip()).strip("_").lower() or "guardian"
        unique_name = f"photo_{safe_prefix}_{uuid.uuid4().hex[:8]}{ext}"
        target_path = os.path.join(static_dir, unique_name)

        if not verify_safe_target_path(static_dir, target_path):
            return None, "Invalid file path."

        with open(target_path, "wb") as f_out:
            f_out.write(content)

        return f"/static/uploads/guardians/{unique_name}", None

    @staticmethod
    def request_new_guardian(
        db: Session,
        school_id: int,
        parent_user_id: int,
        student_id: int,
        first_name: str,
        last_name: str,
        email: str,
        password: str,
        username: Optional[str] = None,
        phone_number: Optional[str] = None,
        relationship_type: str = "OTHER",
        photo_url: Optional[str] = None,
        can_pickup: bool = True,
        can_dropoff: bool = True,
        notes: Optional[str] = None,
    ) -> Tuple[Optional[GuardianRequest], Optional[str]]:
        """Submit a new guardian addition request from a parent, awaiting School Admin approval."""
        if not first_name or not first_name.strip():
            return None, "First name is required."
        if not last_name or not last_name.strip():
            return None, "Last name is required."
        if not email or "@" not in email:
            return None, "A valid email address is required."
        if not password or len(password) < 6:
            return None, "Password must be at least 6 characters long."

        # Verify child belongs to this parent and school
        parent_user = db.query(User).filter(User.id == parent_user_id).first()
        if not parent_user or not parent_user.parent_profile:
            return None, "Requesting user does not have a parent profile."

        link = db.query(StudentGuardian).filter(
            StudentGuardian.school_id == school_id,
            StudentGuardian.student_id == student_id,
            StudentGuardian.parent_id == parent_user.parent_profile.id,
            StudentGuardian.is_active == True
        ).first()

        if not link and parent_user.role != UserRole.SCHOOL_ADMIN:
            return None, "You are not authorized to manage guardians for this student."

        norm_email = email.strip().lower()
        clean_username = username.strip() if username and username.strip() else norm_email

        req = GuardianRequest(
            school_id=school_id,
            parent_user_id=parent_user_id,
            student_id=student_id,
            first_name=first_name.strip(),
            last_name=last_name.strip(),
            email=norm_email,
            username=clean_username,
            phone_number=phone_number.strip() if phone_number else None,
            relationship_type=relationship_type.strip().upper(),
            display_password=password,
            hashed_password=hash_password(password),
            photo_url=photo_url,
            can_pickup=can_pickup,
            can_dropoff=can_dropoff,
            notes=notes.strip() if notes else None,
            status="PENDING"
        )
        db.add(req)
        db.commit()
        db.refresh(req)
        return req, None

    @staticmethod
    def list_guardian_requests_for_school(
        db: Session,
        school_id: int,
        status_filter: Optional[str] = None
    ) -> List[GuardianRequest]:
        """Fetch guardian addition requests submitted to this school."""
        query = (
            db.query(GuardianRequest)
            .options(
                joinedload(GuardianRequest.student),
                joinedload(GuardianRequest.requesting_parent),
            )
            .filter(GuardianRequest.school_id == school_id)
        )
        if status_filter:
            query = query.filter(GuardianRequest.status == status_filter.upper())
        return query.order_by(GuardianRequest.created_at.desc()).all()

    @staticmethod
    def list_guardian_requests_for_parent(
        db: Session,
        parent_user_id: int
    ) -> List[GuardianRequest]:
        """Fetch all requests submitted by a specific parent."""
        return (
            db.query(GuardianRequest)
            .options(joinedload(GuardianRequest.student))
            .filter(GuardianRequest.parent_user_id == parent_user_id)
            .order_by(GuardianRequest.created_at.desc())
            .all()
        )

    @staticmethod
    def approve_guardian_request(
        db: Session,
        school_id: int,
        request_id: int,
        reviewer_user_id: int,
        client_ip: Optional[str] = "127.0.0.1"
    ) -> Tuple[Optional[GuardianRequest], Optional[str]]:
        """Approve a guardian addition request and provision / activate their portal access."""
        req = db.query(GuardianRequest).filter(
            GuardianRequest.id == request_id,
            GuardianRequest.school_id == school_id
        ).first()

        if not req:
            return None, "Guardian request not found."

        school = db.query(School).filter(School.id == school_id).first()
        if school and not school.is_operational:
            return None, "Your school account or subscription is currently inactive or suspended. Approving guardian requests is disabled."

        if req.status != "PENDING":
            return None, f"Request cannot be approved because it is already '{req.status}'."

        norm_email = req.email.strip().lower()

        # Check if user with this email already exists
        existing_user = db.query(User).filter(User.email == norm_email).first()
        if existing_user:
            if existing_user.role != UserRole.PARENT:
                return None, f"User with email '{norm_email}' already exists with role '{existing_user.role}'."

            # Ensure parent profile exists
            if not existing_user.parent_profile:
                prof = ParentProfile(
                    user_id=existing_user.id,
                    display_password=req.display_password or "Password123!",
                    photo_url=req.photo_url
                )
                db.add(prof)
                db.flush()
                parent_prof = prof
            else:
                parent_prof = existing_user.parent_profile
                if req.photo_url and not parent_prof.photo_url:
                    parent_prof.photo_url = req.photo_url
                if req.display_password:
                    parent_prof.display_password = req.display_password

            # Ensure user account is active
            existing_user.is_active = True
        else:
            # Create new user
            new_user = User(
                school_id=school_id,
                email=norm_email,
                username=req.username or norm_email,
                hashed_password=req.hashed_password or hash_password(req.display_password or "Password123!"),
                first_name=req.first_name,
                last_name=req.last_name,
                phone_number=req.phone_number,
                role=UserRole.PARENT,
                is_active=True,
                is_verified=True
            )
            db.add(new_user)
            db.flush()

            parent_prof = ParentProfile(
                user_id=new_user.id,
                display_password=req.display_password or "Password123!",
                photo_url=req.photo_url
            )
            db.add(parent_prof)
            db.flush()

        # Determine relationship enum
        try:
            rel_enum = GuardianRelationshipType(req.relationship_type)
        except Exception:
            rel_enum = GuardianRelationshipType.OTHER

        # Link to student
        existing_link = db.query(StudentGuardian).filter(
            StudentGuardian.school_id == school_id,
            StudentGuardian.student_id == req.student_id,
            StudentGuardian.parent_id == parent_prof.id
        ).first()

        if existing_link:
            existing_link.is_active = True
            existing_link.can_pickup = req.can_pickup
            existing_link.can_dropoff = req.can_dropoff
            existing_link.relationship_type = rel_enum
            if req.notes:
                existing_link.restrictions_note = req.notes
        else:
            new_link = StudentGuardian(
                school_id=school_id,
                student_id=req.student_id,
                parent_id=parent_prof.id,
                relationship_type=rel_enum,
                can_pickup=req.can_pickup,
                can_dropoff=req.can_dropoff,
                restrictions_note=req.notes,
                is_active=True
            )
            db.add(new_link)

        # Mark request approved
        req.status = "APPROVED"
        req.reviewed_by_id = reviewer_user_id
        req.reviewed_at = datetime.now(timezone.utc)
        req.created_parent_profile_id = parent_prof.id

        db.commit()
        db.refresh(req)
        return req, None

    @staticmethod
    def reject_guardian_request(
        db: Session,
        school_id: int,
        request_id: int,
        reviewer_user_id: int,
        reason: Optional[str] = None
    ) -> Tuple[Optional[GuardianRequest], Optional[str]]:
        """Reject a guardian addition request."""
        req = db.query(GuardianRequest).filter(
            GuardianRequest.id == request_id,
            GuardianRequest.school_id == school_id
        ).first()

        if not req:
            return None, "Guardian request not found."

        if req.status != "PENDING":
            return None, f"Request cannot be rejected because it is already '{req.status}'."

        req.status = "REJECTED"
        req.rejection_reason = reason.strip() if reason and reason.strip() else "Declined by school administration."
        req.reviewed_by_id = reviewer_user_id
        req.reviewed_at = datetime.now(timezone.utc)

        db.commit()
        db.refresh(req)
        return req, None

    # ==========================================
    # Classroom Release & Gate Arrival Alerts
    # ==========================================

    @staticmethod
    def create_or_get_gate_alert(
        db: Session,
        school_id: int,
        student_id: int,
        collector_name: str,
        collector_relationship: str = "GUARDIAN",
        collector_parent_id: Optional[int] = None,
        collector_photo_url: Optional[str] = None,
        qr_pass_id: Optional[int] = None
    ) -> GateAlert:
        """Create or fetch an active gate arrival alert to notify classroom teachers."""
        student = db.query(Student).filter(
            Student.id == student_id,
            Student.school_id == school_id
        ).first()
        class_group_id = student.class_group_id if student else None

        # Check if an alert was already generated for this student today in PENDING/DISPATCHED state
        recent_alert = db.query(GateAlert).filter(
            GateAlert.school_id == school_id,
            GateAlert.student_id == student_id,
            GateAlert.status.in_(["PENDING", "DISPATCHED"])
        ).order_by(GateAlert.id.desc()).first()

        if recent_alert:
            recent_alert.class_group_id = class_group_id
            recent_alert.collector_name = collector_name
            recent_alert.collector_relationship = collector_relationship
            recent_alert.collector_parent_id = collector_parent_id
            if qr_pass_id is not None:
                recent_alert.qr_pass_id = qr_pass_id
            if collector_photo_url and not recent_alert.collector_photo_url:
                recent_alert.collector_photo_url = collector_photo_url
            db.commit()
            from app.services.alert_stream import alert_stream_broker
            alert_stream_broker.publish(school_id)
            return recent_alert

        alert = GateAlert(
            school_id=school_id,
            student_id=student_id,
            class_group_id=class_group_id,
            collector_parent_id=collector_parent_id,
            collector_name=collector_name,
            collector_relationship=collector_relationship,
            collector_photo_url=collector_photo_url,
            qr_pass_id=qr_pass_id,
            status="PENDING"
        )
        db.add(alert)
        db.commit()
        db.refresh(alert)
        from app.services.alert_stream import alert_stream_broker
        alert_stream_broker.publish(school_id)
        return alert

    @staticmethod
    def list_gate_alerts(
        db: Session,
        school_id: int,
        class_group_id: Optional[int] = None,
        class_group_ids: Optional[List[int]] = None,
        status_filter: Optional[str] = None,
        limit: int = 50,
        today_only: bool = True,
    ) -> List[GateAlert]:
        """List active or today's gate arrival alerts for classroom dispatch."""
        query = (
            db.query(GateAlert)
            .outerjoin(Student, GateAlert.student_id == Student.id)
            .options(
                joinedload(GateAlert.student).joinedload(Student.class_group),
                joinedload(GateAlert.class_group),
            )
            .filter(GateAlert.school_id == school_id)
        )
        live_class_col = func.coalesce(Student.class_group_id, GateAlert.class_group_id)
        if class_group_id is not None:
            query = query.filter(live_class_col == class_group_id)
        elif class_group_ids is not None:
            if class_group_ids:
                query = query.filter(live_class_col.in_(class_group_ids))
            else:
                query = query.filter(live_class_col == -1)
        if status_filter:
            query = query.filter(GateAlert.status == status_filter.upper())
        elif today_only:
            day_start_utc = lagos_day_start_utc()
            query = query.filter(
                or_(
                    GateAlert.status.in_(["PENDING", "DISPATCHED"]),
                    GateAlert.created_at >= day_start_utc,
                    GateAlert.released_at >= day_start_utc,
                )
            )
        return query.order_by(GateAlert.created_at.desc()).limit(limit).all()

    @staticmethod
    def mark_alert_dispatched(
        db: Session,
        school_id: int,
        alert_id: int,
        staff_user_id: int
    ) -> Tuple[Optional[GateAlert], Optional[str]]:
        """Teacher marks student as dispatched from classroom to the school gate."""
        alert = db.query(GateAlert).filter(
            GateAlert.id == alert_id,
            GateAlert.school_id == school_id
        ).first()
        if not alert:
            return None, "Alert not found."

        alert.status = "DISPATCHED"
        alert.dispatched_at = datetime.now(timezone.utc)
        alert.dispatched_by_user_id = staff_user_id
        db.commit()
        db.refresh(alert)
        from app.services.alert_stream import alert_stream_broker
        alert_stream_broker.publish(school_id)
        return alert, None

    @staticmethod
    def mark_alert_released(
        db: Session,
        school_id: int,
        student_id: int
    ) -> None:
        """Mark any active gate alert as fully RELEASED upon gate verification completion."""
        alerts = db.query(GateAlert).filter(
            GateAlert.school_id == school_id,
            GateAlert.student_id == student_id,
            GateAlert.status.in_(["PENDING", "DISPATCHED"])
        ).all()
        now_utc = datetime.now(timezone.utc)
        for a in alerts:
            a.status = "RELEASED"
            a.released_at = now_utc
        db.commit()
        from app.services.alert_stream import alert_stream_broker
        alert_stream_broker.publish(school_id)
