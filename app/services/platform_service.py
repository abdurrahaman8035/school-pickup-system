"""Platform Super Administrator service for SchoolPass management, school lifecycle, and global analytics."""

import csv
from datetime import date, datetime, timedelta, timezone
import io
import json
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple, Union
import uuid
from sqlalchemy import case, func
from sqlalchemy.orm import Session, joinedload

from app.models.school import School, SchoolSetting
from app.models.subscription import SchoolSubscription, SubscriptionPayment, SubscriptionPlan, SubscriptionStatus
from app.models.user import User, UserRole, ParentProfile, StaffProfile
from app.models.student import Student, ClassGroup, StudentGuardian
from app.models.attendance import ArrivalRecord, PickupRecord
from app.models.qr_pass import QRPass
from app.models.audit import AuditLog
from app.models.invoice import Invoice, InvoiceStatus
from app.security.hashing import hash_password
from app.services.exchange_rate_service import ExchangeRateService
from app.services.student_service import sanitize_csv_field
from app.timezone import format_lagos, lagos_day_start_utc, now_lagos, to_lagos, today_lagos


class PlatformService:
    """Business logic for platform super administrators."""

    ALLOWED_LOGO_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif"}
    MAX_LOGO_SIZE_BYTES = 5 * 1024 * 1024  # 5 MB

    _SETTINGS_CACHE: Optional[Dict[str, Any]] = None
    _SETTINGS_MTIME: Optional[float] = None
    _SETTINGS_PATH: Optional[str] = None
    _SETTINGS_CHECKED_AT: float = 0.0
    _SETTINGS_TTL_SECONDS: float = 2.0
    _SETTINGS_LOCK = threading.Lock()

    @classmethod
    def get_settings_file_path(cls) -> str:
        base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        if os.environ.get("ENVIRONMENT", "").lower() == "testing":
            return os.path.join(base_dir, "test_platform_settings.json")
        return os.path.join(base_dir, "platform_settings.json")

    @classmethod
    def get_platform_settings(cls) -> Dict[str, Any]:
        """Retrieve global platform configuration parameters with thread-safe TTL + mtime memory caching."""
        settings_path = cls.get_settings_file_path()
        now_mono = time.monotonic()

        # Fast-path without filesystem stat syscalls if recently validated
        if (
            cls._SETTINGS_CACHE is not None
            and cls._SETTINGS_PATH == settings_path
            and (now_mono - cls._SETTINGS_CHECKED_AT) < cls._SETTINGS_TTL_SECONDS
        ):
            return dict(cls._SETTINGS_CACHE)

        with cls._SETTINGS_LOCK:
            now_mono = time.monotonic()
            if (
                cls._SETTINGS_CACHE is not None
                and cls._SETTINGS_PATH == settings_path
                and (now_mono - cls._SETTINGS_CHECKED_AT) < cls._SETTINGS_TTL_SECONDS
            ):
                return dict(cls._SETTINGS_CACHE)

            try:
                current_mtime = os.stat(settings_path).st_mtime
            except OSError:
                current_mtime = None

            if (
                cls._SETTINGS_CACHE is not None
                and cls._SETTINGS_PATH == settings_path
                and cls._SETTINGS_MTIME == current_mtime
            ):
                cls._SETTINGS_CHECKED_AT = now_mono
                return dict(cls._SETTINGS_CACHE)

            default_settings = {
                "support_email": "support@safepik.ng",
                "trial_days": 30,
                "currency": "NGN",
                "timezone": "Africa/Lagos",
                "qr_expiry_minutes": 10,
                "system_announcement": "",
                "default_term_rate_naira": 500.0,
                "bank_name": "Zenith Bank Plc",
                "account_number": "1012345678",
                "account_name": "5-Star Technologies Limited",
                "default_bank_account_id": "acct_1",
                "bank_accounts": [
                    {
                        "id": "acct_1",
                        "label": "Primary Account",
                        "bank_name": "Zenith Bank Plc",
                        "account_number": "1012345678",
                        "account_name": "5-Star Technologies Limited",
                        "is_default": True,
                    }
                ],
                # Invoice Template Customization Settings
                "invoice_company_name": "5-Star Technologies Limited",
                "invoice_company_tagline": "",
                "invoice_company_address": "Plot 12, Commercial District, Victoria Island, Lagos, Nigeria",
                "invoice_support_phone": "+234 814 023 7801",
                "invoice_support_email": "billing@safepik.ng",
                "invoice_tax_rc_number": "RC: 1894204 | TIN: 24891024-0001",
                "invoice_header_title": "OFFICIAL TERM INVOICE",
                "invoice_payment_instructions": "Please transfer the exact invoice total amount above to our corporate bank account below. Ensure your School Code and Invoice Number are quoted in the bank transfer narration for automated reconciliation.",
                "invoice_terms_and_conditions": "Payment is due within 14 calendar days of invoice issuance. SafePik institutional pickup passes, guardian authorization, and gate security services are activated upon bank transfer confirmation.",
                "invoice_footer_note": "Thank you for choosing SafePik to ensure child pickup accountability and safety across Nigeria.",
                "invoice_authorized_signatory": "Director of Finance & Corporate Accounts",
                "invoice_due_days": 14,
                "invoice_vat_percent": 0.0,
                # Outgoing Email & SMTP Server Configuration
                "smtp_host": "",
                "smtp_port": 587,
                "smtp_user": "",
                "smtp_password": "",
                "smtp_use_tls": True,
                "smtp_use_ssl": False,
                "email_sender_name": "SafePik Notifications",
                "email_sender_address": "notifications@safepik.ng",
            }
            current = dict(default_settings)
            if current_mtime is not None:
                try:
                    with open(settings_path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                        if isinstance(data, dict):
                            current.update(data)
                except Exception:
                    pass

            if str(current.get("invoice_company_tagline", "")).strip() == "Every Child. Safely Accounted For.":
                current["invoice_company_tagline"] = ""

            # Ensure default_term_rate_naira is float and properly formatted
            try:
                clean_str = re.sub(r"[^\d.]", "", str(current.get("default_term_rate_naira", 500.0)).strip())
                current["default_term_rate_naira"] = float(clean_str) if clean_str else 500.0
            except (ValueError, TypeError):
                current["default_term_rate_naira"] = 500.0

            # Ensure invoice_vat_percent is a bounded float between 0.0 and 100.0
            try:
                clean_vat = re.sub(r"[^\d.]", "", str(current.get("invoice_vat_percent", 0.0)).strip())
                vat_val = round(float(clean_vat), 2) if clean_vat else 0.0
                current["invoice_vat_percent"] = max(0.0, min(100.0, vat_val))
            except (ValueError, TypeError):
                current["invoice_vat_percent"] = 0.0

            cls.normalize_bank_accounts(current)

            cls._SETTINGS_CACHE = dict(current)
            cls._SETTINGS_PATH = settings_path
            cls._SETTINGS_MTIME = current_mtime
            cls._SETTINGS_CHECKED_AT = now_mono
            return dict(current)

    @classmethod
    def normalize_bank_accounts(cls, settings_dict: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """
        Normalize multi-bank-account settings and keep legacy top-level bank fields
        (`bank_name`, `account_number`, `account_name`, `default_bank_account_id`) synced to the default account.
        """
        raw_accounts = settings_dict.get("bank_accounts")
        fallback_bank = str(settings_dict.get("bank_name") or "Zenith Bank Plc").strip() or "Zenith Bank Plc"
        fallback_num = str(settings_dict.get("account_number") or "1012345678").strip() or "1012345678"
        fallback_name = str(settings_dict.get("account_name") or "5-Star Technologies Limited").strip() or "5-Star Technologies Limited"

        cleaned: List[Dict[str, Any]] = []
        seen_ids = set()
        if isinstance(raw_accounts, list):
            for idx, entry in enumerate(raw_accounts):
                if not isinstance(entry, dict):
                    continue
                b_name = str(entry.get("bank_name") or "").strip()
                a_num = str(entry.get("account_number") or "").strip()
                a_name = str(entry.get("account_name") or "").strip() or fallback_name
                if not b_name or not a_num:
                    continue
                raw_id = str(entry.get("id") or f"acct_{idx + 1}").strip()
                acct_id = re.sub(r"[^a-zA-Z0-9_-]", "", raw_id) or f"acct_{idx + 1}"
                while acct_id in seen_ids:
                    acct_id = f"{acct_id}_{idx + 1}"
                seen_ids.add(acct_id)
                label = str(entry.get("label") or "").strip()
                cleaned.append({
                    "id": acct_id,
                    "label": label,
                    "bank_name": b_name,
                    "account_number": a_num,
                    "account_name": a_name,
                    "is_default": bool(entry.get("is_default", False)),
                })

        if not cleaned:
            cleaned = [{
                "id": "acct_1",
                "label": "Primary Account",
                "bank_name": fallback_bank,
                "account_number": fallback_num,
                "account_name": fallback_name,
                "is_default": True,
            }]

        requested_default_id = str(settings_dict.get("default_bank_account_id") or "").strip()
        default_id = ""
        if requested_default_id and any(a["id"] == requested_default_id for a in cleaned):
            default_id = requested_default_id
        else:
            flagged = next((a["id"] for a in cleaned if a.get("is_default")), None)
            default_id = flagged or cleaned[0]["id"]

        default_acct = cleaned[0]
        for acct in cleaned:
            is_def = acct["id"] == default_id
            acct["is_default"] = is_def
            if is_def:
                default_acct = acct

        settings_dict["bank_accounts"] = cleaned
        settings_dict["default_bank_account_id"] = default_acct["id"]
        settings_dict["bank_name"] = default_acct["bank_name"]
        settings_dict["account_number"] = default_acct["account_number"]
        settings_dict["account_name"] = default_acct["account_name"]
        return cleaned, default_acct

    @classmethod
    def resolve_bank_account(cls, account_id: Optional[str] = None) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """Resolve a configured receiving bank account by ID, or return the default bank account."""
        settings = cls.get_platform_settings()
        accounts, default_acct = cls.normalize_bank_accounts(settings)
        clean_id = (account_id or "").strip()
        if not clean_id or clean_id.lower() == "default":
            return dict(default_acct), None
        for acct in accounts:
            if acct["id"] == clean_id:
                return dict(acct), None
        return None, "Selected receiving bank account was not found."

    @classmethod
    def get_default_term_rate_naira(cls) -> float:
        """Return the current global default standard term rate in Naira."""
        settings = cls.get_platform_settings()
        return float(settings.get("default_term_rate_naira", 500.0))

    @classmethod
    def update_platform_settings(
        cls,
        updates: Dict[str, Any],
        sync_db: bool = True,
        db: Optional[Session] = None
    ) -> Dict[str, Any]:
        """Update and persist global platform configuration parameters."""
        current = cls.get_platform_settings()
        previous_rate_naira = float(current.get("default_term_rate_naira", 500.0))
        previous_rate_kobo = int(round(previous_rate_naira * 100))
        previous_vat_percent = float(current.get("invoice_vat_percent", 0.0) or 0.0)
        prev_accounts = [dict(a) for a in current.get("bank_accounts", [])]
        prev_default_acct_num = str(current.get("account_number") or "")

        for k, v in updates.items():
            if v is not None:
                if k == "default_term_rate_naira":
                    try:
                        clean_str = re.sub(r"[^\d.]", "", str(v).strip())
                        if clean_str:
                            rate_val = float(clean_str)
                            if rate_val > 0:
                                current[k] = round(rate_val, 2)
                    except (ValueError, TypeError):
                        pass
                elif k == "invoice_vat_percent":
                    try:
                        clean_vat = re.sub(r"[^\d.]", "", str(v).strip())
                        if clean_vat != "":
                            vat_val = round(float(clean_vat), 2)
                            current[k] = max(0.0, min(100.0, vat_val))
                    except (ValueError, TypeError):
                        pass
                elif k in ("trial_days", "invoice_due_days", "smtp_port", "qr_expiry_minutes"):
                    try:
                        clean_str = re.sub(r"[^\d]", "", str(v).strip())
                        if clean_str:
                            current[k] = int(clean_str)
                    except (ValueError, TypeError):
                        pass
                elif k in ("smtp_use_tls", "smtp_use_ssl"):
                    if isinstance(v, bool):
                        current[k] = v
                    else:
                        current[k] = str(v).strip().lower() in ("true", "1", "yes", "on")
                elif k == "smtp_password":
                    cleaned_pass = str(v).strip() if isinstance(v, str) else v
                    if cleaned_pass:
                        current[k] = cleaned_pass
                elif k == "bank_accounts":
                    if isinstance(v, list) and v:
                        current["bank_accounts"] = v
                else:
                    current[k] = str(v).strip() if isinstance(v, str) else v

        # If legacy single-account fields were updated directly without a full bank_accounts list,
        # keep the currently default account in bank_accounts synchronized with them.
        if "bank_accounts" not in updates and any(k in updates for k in ("bank_name", "account_number", "account_name")):
            accounts = list(current.get("bank_accounts") or [])
            default_id = str(current.get("default_bank_account_id") or "")
            updated_default = False
            for acct in accounts:
                if acct.get("id") == default_id or acct.get("is_default"):
                    if updates.get("bank_name"):
                        acct["bank_name"] = str(updates["bank_name"]).strip()
                    if updates.get("account_number"):
                        acct["account_number"] = str(updates["account_number"]).strip()
                    if updates.get("account_name"):
                        acct["account_name"] = str(updates["account_name"]).strip()
                    updated_default = True
                    break
            if not updated_default and accounts:
                if updates.get("bank_name"):
                    accounts[0]["bank_name"] = str(updates["bank_name"]).strip()
                if updates.get("account_number"):
                    accounts[0]["account_number"] = str(updates["account_number"]).strip()
                if updates.get("account_name"):
                    accounts[0]["account_name"] = str(updates["account_name"]).strip()
            current["bank_accounts"] = accounts

        cls.normalize_bank_accounts(current)

        settings_path = cls.get_settings_file_path()
        with cls._SETTINGS_LOCK:
            cls._SETTINGS_CACHE = dict(current)
            cls._SETTINGS_PATH = settings_path
            cls._SETTINGS_CHECKED_AT = time.monotonic()
            try:
                with open(settings_path, "w", encoding="utf-8") as f:
                    json.dump(current, f, indent=2)
                    f.flush()
                    try:
                        os.fsync(f.fileno())
                    except Exception:
                        pass
                cls._SETTINGS_MTIME = os.stat(settings_path).st_mtime
            except Exception:
                pass

        # Bidirectional database synchronization for live settings application
        if sync_db:
            def _apply_db_sync(session_db: Session) -> None:
                changed = False
                # 1. Sync default_term_rate_naira to PER_STUDENT_TERM plan, default-rate schools, and pending invoices
                if "default_term_rate_naira" in updates:
                    target_kobo = int(round(float(current.get("default_term_rate_naira", 500.0)) * 100))
                    paid_plan = session_db.query(SubscriptionPlan).filter(
                        (SubscriptionPlan.code == "PER_STUDENT_TERM") |
                        (SubscriptionPlan.name.ilike("%per child%"))
                    ).first()
                    if paid_plan:
                        paid_plan.price_kobo = target_kobo
                        paid_plan.currency = "NGN"
                        changed = True

                    # Update schools that were using the previous global default rate
                    matching_schools = session_db.query(School).filter(
                        School.fee_per_student_kobo.in_([previous_rate_kobo, 50000])
                    ).all()
                    for sch in matching_schools:
                        sch.fee_per_student_kobo = target_kobo
                        changed = True

                    # Recalculate PENDING invoices that were using the previous global default rate
                    from app.services.invoice_service import InvoiceService
                    pending_rate_invoices = session_db.query(Invoice).filter(
                        Invoice.status == InvoiceStatus.PENDING.value,
                        Invoice.fee_per_student_kobo.in_([previous_rate_kobo, 50000])
                    ).all()
                    for inv in pending_rate_invoices:
                        billable_students = max(inv.student_count or 0, 1)
                        inv.fee_per_student_kobo = target_kobo
                        active_vat = float(current.get("invoice_vat_percent", 0.0) if "invoice_vat_percent" in updates else (inv.effective_vat_percent or 0.0))
                        sub_k, norm_vat, vat_k, tot_k, tot_n = InvoiceService.calculate_vat_breakdown(
                            billable_students * target_kobo, active_vat
                        )
                        inv.subtotal_kobo = sub_k
                        inv.vat_percent = norm_vat
                        inv.vat_amount_kobo = vat_k
                        inv.amount_kobo = tot_k
                        inv.amount_naira = tot_n
                        changed = True

                # 2. Sync edited bank account details to matching PENDING invoices
                # without overwriting invoices explicitly assigned to a different bank account.
                legacy_bank_edit = "bank_accounts" not in updates and any(
                    k in updates for k in ("bank_name", "account_number", "account_name")
                )
                edited_by_old_num: Dict[str, Dict[str, Any]] = {}
                if "bank_accounts" in updates:
                    prev_by_id = {a.get("id"): a for a in prev_accounts if a.get("id")}
                    for new_acct in current.get("bank_accounts", []):
                        old_acct = prev_by_id.get(new_acct.get("id"))
                        if old_acct and (
                            old_acct.get("bank_name") != new_acct.get("bank_name")
                            or old_acct.get("account_number") != new_acct.get("account_number")
                            or old_acct.get("account_name") != new_acct.get("account_name")
                        ):
                            edited_by_old_num[str(old_acct.get("account_number") or "")] = new_acct

                if legacy_bank_edit or edited_by_old_num:
                    pending_invoices = session_db.query(Invoice).filter(
                        Invoice.status == InvoiceStatus.PENDING.value
                    ).all()
                    for inv in pending_invoices:
                        inv_acct_num = str(inv.account_number or "")
                        if legacy_bank_edit and (not inv_acct_num or inv_acct_num == prev_default_acct_num):
                            if current.get("bank_name"):
                                inv.bank_name = current["bank_name"]
                            if current.get("account_number"):
                                inv.account_number = current["account_number"]
                            if current.get("account_name"):
                                inv.account_name = current["account_name"]
                            changed = True
                        elif inv_acct_num in edited_by_old_num:
                            new_acct = edited_by_old_num[inv_acct_num]
                            inv.bank_name = new_acct["bank_name"]
                            inv.account_number = new_acct["account_number"]
                            inv.account_name = new_acct["account_name"]
                            changed = True

                # 3. Sync invoice_due_days to PENDING invoices
                if "invoice_due_days" in updates:
                    due_days_val = int(current.get("invoice_due_days", 14))
                    pending_invoices = session_db.query(Invoice).filter(
                        Invoice.status == InvoiceStatus.PENDING.value
                    ).all()
                    for inv in pending_invoices:
                        if inv.issue_date:
                            inv.due_date = inv.issue_date + timedelta(days=due_days_val)
                            changed = True

                # 4. Sync invoice_vat_percent to PENDING invoices (preserving intentionally VAT-exempt invoices)
                if "invoice_vat_percent" in updates:
                    from app.services.invoice_service import InvoiceService
                    vat_pct_val = float(current.get("invoice_vat_percent", 0.0) or 0.0)
                    pending_invoices = session_db.query(Invoice).filter(
                        Invoice.status == InvoiceStatus.PENDING.value
                    ).all()
                    for inv in pending_invoices:
                        if previous_vat_percent > 0 and inv.effective_vat_percent == 0.0:
                            continue
                        sub_k, norm_vat, vat_k, tot_k, tot_n = InvoiceService.calculate_vat_breakdown(
                            inv.subtotal_kobo_resolved, vat_pct_val
                        )
                        inv.subtotal_kobo = sub_k
                        inv.vat_percent = norm_vat
                        inv.vat_amount_kobo = vat_k
                        inv.amount_kobo = tot_k
                        inv.amount_naira = tot_n
                        changed = True

                if changed:
                    session_db.commit()

            try:
                if db is not None:
                    _apply_db_sync(db)
                else:
                    from app.database import SessionLocal
                    with SessionLocal() as db_sync:
                        _apply_db_sync(db_sync)
            except Exception:
                pass

        return dict(current)

    @staticmethod
    async def save_uploaded_logo(
        file: Any,
        school_code: str
    ) -> Tuple[Optional[str], Optional[str]]:
        """
        Validate and save uploaded school logo file into app/static/uploads/logos/.
        Returns (web_path, error_message).
        """
        if not file or not getattr(file, "filename", None):
            return None, None

        filename = file.filename.strip()
        if not filename:
            return None, None

        ext = os.path.splitext(filename)[1].lower()
        if ext not in PlatformService.ALLOWED_LOGO_EXTENSIONS:
            allowed_str = ", ".join(sorted(PlatformService.ALLOWED_LOGO_EXTENSIONS))
            return None, f"Unsupported logo format '{ext}'. Allowed formats: {allowed_str}"

        # Read contents
        if hasattr(file, "read"):
            import inspect
            if inspect.iscoroutinefunction(file.read):
                content = await file.read()
            else:
                content = file.read()
        else:
            return None, "Invalid file upload object."

        if len(content) > PlatformService.MAX_LOGO_SIZE_BYTES:
            return None, "School logo image exceeds maximum allowed size of 5MB."

        from app.security.validators import validate_uploaded_file_bytes, verify_safe_target_path
        validation_err = validate_uploaded_file_bytes(
            filename=filename,
            content=content,
            allowed_extensions=PlatformService.ALLOWED_LOGO_EXTENSIONS,
            max_size_bytes=PlatformService.MAX_LOGO_SIZE_BYTES,
            max_size_label="5MB",
            item_label="School logo image"
        )
        if validation_err:
            return None, validation_err

        # Ensure upload directory exists
        static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "uploads", "logos")
        os.makedirs(static_dir, exist_ok=True)

        # Sanitize school code for file prefix
        safe_code = re.sub(r"[^A-Za-z0-9]", "_", school_code.strip()).strip("_").lower() or "school"
        unique_name = f"logo_{safe_code}_{uuid.uuid4().hex[:8]}{ext}"
        target_path = os.path.join(static_dir, unique_name)

        if not verify_safe_target_path(static_dir, target_path):
            return None, "Invalid file path."

        with open(target_path, "wb") as f_out:
            f_out.write(content)

        return f"/static/uploads/logos/{unique_name}", None

    @staticmethod
    def auto_suspend_used_up_schools(
        db: Session,
        actor_user_id: Optional[int] = None,
        ip_address: str = "127.0.0.1"
    ) -> List[School]:
        """Sweep all schools and auto-suspend any school whose subscription plan is used up."""
        from app.services.subscription_service import SubscriptionService
        return SubscriptionService.auto_suspend_used_up_schools(db, actor_user_id=actor_user_id, ip_address=ip_address)

    @staticmethod
    def get_platform_metrics(db: Session) -> Dict[str, Any]:
        """Aggregate global SchoolPass KPIs across all school tenants using consolidated SQL aggregates."""
        today = today_lagos()

        school_row = db.query(
            func.count(School.id),
            func.coalesce(func.sum(case((School.is_active == True, 1), else_=0)), 0),
        ).first()
        total_schools = int(school_row[0] or 0) if school_row else 0
        active_schools = int(school_row[1] or 0) if school_row else 0
        suspended_schools = total_schools - active_schools

        total_students = db.query(func.count(Student.id)).scalar() or 0
        user_counts = dict(
            db.query(User.role, func.count(User.id))
            .filter(User.role.in_([UserRole.STAFF.value, UserRole.PARENT.value]))
            .group_by(User.role)
            .all()
        )
        total_staff = int(user_counts.get(UserRole.STAFF.value, 0) or 0)
        total_parents = int(user_counts.get(UserRole.PARENT.value, 0) or 0)

        total_arrivals_today = db.query(func.count(ArrivalRecord.id)).filter(
            ArrivalRecord.arrival_date == today
        ).scalar() or 0

        start_of_today = lagos_day_start_utc(today)
        total_pickups_today = db.query(func.count(PickupRecord.id)).filter(
            PickupRecord.pickup_time >= start_of_today
        ).scalar() or 0

        # Invoices and Term Revenue Calculation in a single SQL aggregate query
        inv_row = db.query(
            func.count(Invoice.id),
            func.coalesce(func.sum(case((Invoice.status == InvoiceStatus.PAID.value, Invoice.amount_naira), else_=0.0)), 0.0),
            func.coalesce(func.sum(case((Invoice.status == InvoiceStatus.PENDING.value, Invoice.amount_naira), else_=0.0)), 0.0),
            func.coalesce(func.sum(case((Invoice.status == InvoiceStatus.PAID.value, 1), else_=0)), 0),
            func.coalesce(func.sum(case((Invoice.status == InvoiceStatus.PENDING.value, 1), else_=0)), 0),
        ).first()
        total_invoices_count = int(inv_row[0] or 0) if inv_row else 0
        total_paid_invoices_naira = float(inv_row[1] or 0.0) if inv_row else 0.0
        total_pending_invoices_naira = float(inv_row[2] or 0.0) if inv_row else 0.0
        paid_invoices_count = int(inv_row[3] or 0) if inv_row else 0
        pending_invoices_count = int(inv_row[4] or 0) if inv_row else 0
        total_invoiced_naira = round(total_paid_invoices_naira + total_pending_invoices_naira, 2)

        # Subscriptions breakdown in a single grouped query
        sub_status_counts = dict(
            db.query(SchoolSubscription.status, func.count(SchoolSubscription.id))
            .filter(SchoolSubscription.status.in_([SubscriptionStatus.TRIAL, SubscriptionStatus.ACTIVE]))
            .group_by(SchoolSubscription.status)
            .all()
        )
        total_trial_schools = int(sub_status_counts.get(SubscriptionStatus.TRIAL, 0) or sub_status_counts.get("TRIAL", 0) or 0)
        total_paid_schools = int(sub_status_counts.get(SubscriptionStatus.ACTIVE, 0) or sub_status_counts.get("ACTIVE", 0) or 0)

        # Active schools projected revenue based on current student roster and per-student rate
        active_schools_rows = (
            db.query(School.id, School.fee_per_student_kobo)
            .join(SchoolSubscription)
            .filter(
                School.is_active == True,
                SchoolSubscription.status == SubscriptionStatus.ACTIVE
            )
            .all()
        )
        active_student_counts_map = {}
        if active_schools_rows:
            active_ids = [r[0] for r in active_schools_rows]
            cnt_rows = (
                db.query(Student.school_id, func.count(Student.id))
                .filter(Student.school_id.in_(active_ids), Student.is_active == True)
                .group_by(Student.school_id)
                .all()
            )
            active_student_counts_map = {sid: cnt for sid, cnt in cnt_rows}

        projected_term_naira = 0.0
        for sch_id, fee_kobo in active_schools_rows:
            students_count = active_student_counts_map.get(sch_id, 0) or 1
            fee_naira = (fee_kobo or 50000) / 100.0
            projected_term_naira += students_count * fee_naira

        # Legacy plan revenue fallback computed directly in SQL without hydrating ORM rows
        legacy_plan_cents = (
            db.query(func.coalesce(func.sum(SubscriptionPlan.price_kobo), 0))
            .join(SchoolSubscription, SchoolSubscription.plan_id == SubscriptionPlan.id)
            .filter(SchoolSubscription.status == SubscriptionStatus.ACTIVE)
            .scalar() or 0
        )

        fx_rate = ExchangeRateService.get_usd_to_ngn_rate()

        # Effective platform revenue in Naira
        if total_paid_invoices_naira > 0:
            total_mrr_naira = round(total_paid_invoices_naira, 2)
        elif projected_term_naira > 0:
            total_mrr_naira = round(projected_term_naira, 2)
        elif legacy_plan_cents > 0:
            total_mrr_naira = round((legacy_plan_cents / 100.0) * fx_rate, 2)
        else:
            total_mrr_naira = 0.0

        total_mrr_dollars = round(total_mrr_naira / fx_rate, 2) if fx_rate else 0.0
        total_mrr_cents = int(round(total_mrr_dollars * 100))
        total_mrr_kobo = int(round(total_mrr_naira * 100))

        plans = db.query(SubscriptionPlan).all()
        plan_sub_counts = dict(
            db.query(SchoolSubscription.plan_id, func.count(SchoolSubscription.id))
            .group_by(SchoolSubscription.plan_id)
            .all()
        )
        plan_breakdown = {}
        for p in plans:
            count = plan_sub_counts.get(p.id, 0)
            plan_breakdown[p.name] = {
                "code": p.code,
                "count": count,
                "price_dollars": p.price_kobo // 100,
                "price_naira": p.price_kobo // 100,
                "currency": p.currency or "USD",
            }

        # Recent 5 schools
        recent_schools = (
            db.query(School)
            .options(joinedload(School.subscription).joinedload(SchoolSubscription.plan))
            .order_by(School.created_at.desc())
            .limit(5)
            .all()
        )

        # Recent platform audit logs (safe fallback if table is deprecated or dropped)
        recent_audits = []
        try:
            recent_audits = (
                db.query(AuditLog)
                .order_by(AuditLog.created_at.desc())
                .limit(10)
                .all()
            )
        except Exception:
            recent_audits = []

        return {
            "total_schools": total_schools,
            "active_schools": active_schools,
            "suspended_schools": suspended_schools,
            "total_trial_schools": total_trial_schools,
            "total_paid_schools": total_paid_schools,
            "total_students": total_students,
            "total_staff": total_staff,
            "total_parents": total_parents,
            "total_arrivals_today": total_arrivals_today,
            "total_pickups_today": total_pickups_today,
            "total_mrr_cents": total_mrr_cents,
            "total_mrr_dollars": int(total_mrr_dollars) if total_mrr_dollars.is_integer() else round(total_mrr_dollars, 2),
            "total_mrr_kobo": total_mrr_kobo,
            "total_mrr_naira": total_mrr_naira,
            "total_paid_invoices_naira": total_paid_invoices_naira,
            "total_pending_invoices_naira": total_pending_invoices_naira,
            "total_invoiced_naira": total_invoiced_naira,
            "total_invoices_count": total_invoices_count,
            "paid_invoices_count": paid_invoices_count,
            "pending_invoices_count": pending_invoices_count,
            "fx_rate": fx_rate,
            "fx_rate_formatted": f"₦{fx_rate:,.2f}",
            "plan_breakdown": plan_breakdown,
            "recent_schools": recent_schools,
            "recent_audits": recent_audits,
        }

    @staticmethod
    def list_schools(
        db: Session,
        status_filter: Optional[str] = None,
        search_query: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """List all schools with student and staff counts and subscription status."""
        query = db.query(School).options(
            joinedload(School.subscription).joinedload(SchoolSubscription.plan)
        )

        if status_filter == "active":
            query = query.filter(School.is_active == True)
        elif status_filter == "suspended" or status_filter == "inactive":
            query = query.filter(School.is_active == False)

        if search_query:
            term = f"%{search_query.strip().lower()}%"
            query = query.filter(
                (func.lower(School.name).like(term)) | (func.lower(School.code).like(term))
            )

        schools = query.order_by(School.name.asc()).all()
        if not schools:
            return []

        school_ids = [s.id for s in schools]
        student_counts_map: Dict[int, int] = {}
        active_student_counts_map: Dict[int, int] = {}
        for sid, is_act, cnt in (
            db.query(Student.school_id, Student.is_active, func.count(Student.id))
            .filter(Student.school_id.in_(school_ids))
            .group_by(Student.school_id, Student.is_active)
            .all()
        ):
            student_counts_map[sid] = student_counts_map.get(sid, 0) + cnt
            if is_act:
                active_student_counts_map[sid] = active_student_counts_map.get(sid, 0) + cnt

        staff_counts_map = dict(
            db.query(User.school_id, func.count(User.id))
            .filter(User.school_id.in_(school_ids), User.role == UserRole.STAFF.value)
            .group_by(User.school_id)
            .all()
        )

        results = []

        for s in schools:
            student_count = student_counts_map.get(s.id, 0)
            active_students = active_student_counts_map.get(s.id, 0)
            staff_count = staff_counts_map.get(s.id, 0)

            cap = s.student_capacity or 0
            if cap > 0:
                capacity_display = f"{active_students} / {cap} students"
                capacity_indicator = f"{active_students}/{cap}"
                capacity_percent = min(100, int((active_students / cap) * 100))
            else:
                capacity_display = f"{active_students} students (Flexible)"
                capacity_indicator = f"{active_students}"
                capacity_percent = 0

            fee_kobo = s.fee_per_student_kobo or 50000
            term_bill_naira = round((active_students * fee_kobo) / 100.0, 2)

            plan_name = "None"
            plan_code = "NONE"
            sub_status = "NONE"
            sub_type = "NONE"
            sub_type_display = "None"
            starts_at_formatted = s.term_start_date_formatted or "N/A"
            expires_at_formatted = s.term_end_date_formatted or "N/A"
            period_display = "N/A"

            if s.subscription:
                sub_status = (
                    s.subscription.status.value
                    if hasattr(s.subscription.status, "value")
                    else str(s.subscription.status)
                )
                sub_type = s.subscription.subscription_type
                sub_type_display = s.subscription.subscription_type_display
                starts_at_formatted = s.subscription.starts_at_formatted
                expires_at_formatted = s.subscription.expires_at_formatted
                period_display = s.subscription.period_display
                if s.subscription.plan:
                    plan_name = s.subscription.plan.name
                    plan_code = s.subscription.plan.code

            results.append({
                "id": s.id,
                "name": s.name,
                "code": s.code,
                "contact_email": s.contact_email,
                "contact_phone": s.contact_phone,
                "timezone": s.timezone,
                "is_active": s.is_active,
                "logo_url": s.logo_url,
                "greeting": s.display_greeting,
                "student_count": student_count,
                "staff_count": staff_count,
                "student_capacity": s.student_capacity,
                "capacity_display": capacity_display,
                "capacity_indicator": capacity_indicator,
                "capacity_percent": capacity_percent,
                "fee_per_student_naira": s.fee_per_student_naira,
                "term_bill_naira": term_bill_naira,
                "plan_name": plan_name,
                "plan_code": plan_code,
                "subscription_status": sub_status,
                "subscription_type": sub_type,
                "subscription_type_display": sub_type_display,
                "subscription_starts_at_formatted": starts_at_formatted,
                "subscription_expires_at_formatted": expires_at_formatted,
                "subscription_period_display": period_display,
                "created_at": s.created_at,
            })

        return results

    @staticmethod
    def get_school_details(db: Session, school_id: int) -> Optional[Dict[str, Any]]:
        """Fetch comprehensive institution profile, administrators, subscription quotas, and metrics."""
        school = (
            db.query(School)
            .options(joinedload(School.subscription).joinedload(SchoolSubscription.plan))
            .filter(School.id == school_id)
            .first()
        )
        if not school:
            return None

        # Admins for this school
        admins = db.query(User).filter(
            User.school_id == school_id,
            User.role == UserRole.SCHOOL_ADMIN.value
        ).all()

        student_count = db.query(func.count(Student.id)).filter(Student.school_id == school_id).scalar() or 0
        user_role_counts = dict(
            db.query(User.role, func.count(User.id))
            .filter(
                User.school_id == school_id,
                User.role.in_([UserRole.STAFF.value, UserRole.PARENT.value])
            )
            .group_by(User.role)
            .all()
        )
        staff_count = int(user_role_counts.get(UserRole.STAFF.value, 0) or 0)
        parent_count = int(user_role_counts.get(UserRole.PARENT.value, 0) or 0)

        # Subscription and limits
        sub = school.subscription
        plan = sub.plan if sub else None

        max_students = school.student_capacity if (school.student_capacity and school.student_capacity > 0) else (plan.max_students if plan else 0)
        max_staff = plan.max_staff if plan else 0
        student_usage_pct = int((student_count / max_students) * 100) if max_students and max_students > 0 else 0
        staff_usage_pct = int((staff_count / max_staff) * 100) if max_staff > 0 else 0

        # Term / Trial duration tracking
        days_remaining = None
        starts_at_date = None
        expires_at_date = None
        if sub:
            now_utc = datetime.now(timezone.utc)
            if sub.expires_at:
                delta = (sub.expires_at.date() - now_utc.date()).days
                days_remaining = max(0, delta)
                expires_at_date = sub.expires_at.strftime("%Y-%m-%d")
            elif school.term_end_date:
                expires_at_date = school.term_end_date.strftime("%Y-%m-%d")

            if sub.starts_at:
                starts_at_date = sub.starts_at.strftime("%Y-%m-%d")
            elif school.term_start_date:
                starts_at_date = school.term_start_date.strftime("%Y-%m-%d")
        else:
            if school.term_start_date:
                starts_at_date = school.term_start_date.strftime("%Y-%m-%d")
            if school.term_end_date:
                expires_at_date = school.term_end_date.strftime("%Y-%m-%d")

        # Recent 10 audit logs for this school
        audits = (
            db.query(AuditLog)
            .filter(AuditLog.school_id == school_id)
            .order_by(AuditLog.created_at.desc())
            .limit(10)
            .all()
        )

        # All available plans for upgrade/downgrade selector
        all_plans = db.query(SubscriptionPlan).filter(SubscriptionPlan.is_active == True).all()

        # School's invoices & subscription payment history
        invoices = (
            db.query(Invoice)
            .filter(Invoice.school_id == school_id)
            .order_by(Invoice.created_at.desc())
            .all()
        )
        payments = (
            db.query(SubscriptionPayment)
            .filter(SubscriptionPayment.school_id == school_id)
            .order_by(SubscriptionPayment.created_at.desc())
            .all()
        )

        return {
            "school": school,
            "admins": admins,
            "student_count": student_count,
            "staff_count": staff_count,
            "parent_count": parent_count,
            "subscription": sub,
            "plan": plan,
            "days_remaining": days_remaining,
            "starts_at_date": starts_at_date,
            "expires_at_date": expires_at_date,
            "available_statuses": [s.value for s in SubscriptionStatus],
            "student_usage_pct": min(student_usage_pct, 100),
            "staff_usage_pct": min(staff_usage_pct, 100),
            "audits": audits,
            "available_plans": all_plans,
            "invoices": invoices,
            "payments": payments,
        }

    @staticmethod
    def create_school(
        db: Session,
        super_admin: User,
        name: str,
        code: str,
        contact_email: str,
        contact_phone: Optional[str],
        address: Optional[str],
        timezone_str: str,
        plan_id: Optional[int] = None,
        admin_first_name: str = "Admin",
        admin_last_name: str = "User",
        admin_email: str = "",
        admin_password: str = "",
        admin_phone: Optional[str] = None,
        is_trial: bool = True,
        trial_start_date: Optional[str] = None,
        trial_end_date: Optional[str] = None,
        logo_url: Optional[str] = None,
        payment_reference: Optional[str] = None,
        fee_per_student_naira: Optional[float] = None,
        student_capacity: Optional[int] = None,
        greeting: Optional[str] = "Hello",
        ip_address: str = "127.0.0.1",
    ) -> Tuple[Optional[School], Optional[str]]:
        """
        Atomically provision a new school institution, its variable per-student fee,
        free trial or paid term parameters, and its primary School Administrator account.
        """
        clean_code = code.strip().upper()
        clean_school_email = contact_email.strip().lower()
        clean_admin_email = admin_email.strip().lower()

        # Validation: code uniqueness
        existing_code = db.query(School).filter(School.code == clean_code).first()
        if existing_code:
            return None, f"School code '{clean_code}' is already registered."

        # Validation: admin email uniqueness
        existing_user = db.query(User).filter(User.email == clean_admin_email).first()
        if existing_user:
            return None, f"An account with email '{clean_admin_email}' already exists."

        # Verify plan if provided, or fallback to appropriate tier
        plan = None
        if plan_id:
            plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.id == plan_id).first()
        if not plan:
            target_code = "FREE_TRIAL" if is_trial else "PER_STUDENT_TERM"
            plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.code == target_code).first()
            if not plan:
                plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.is_active == True).first()

        # Term / Trial date processing
        now_utc = datetime.now(timezone.utc)
        if trial_start_date:
            try:
                d_start = datetime.strptime(trial_start_date.strip(), "%Y-%m-%d").date()
                starts_at = datetime.combine(d_start, datetime.min.time(), tzinfo=timezone.utc)
            except Exception:
                starts_at = now_utc
        else:
            starts_at = now_utc

        default_trial_days = int(PlatformService.get_platform_settings().get("trial_days", 30) or 30) if is_trial else 90
        if trial_end_date:
            try:
                d_end = datetime.strptime(trial_end_date.strip(), "%Y-%m-%d").date()
                expires_at = datetime.combine(d_end, datetime.max.time().replace(microsecond=0), tzinfo=timezone.utc)
            except Exception:
                expires_at = starts_at + timedelta(days=default_trial_days)
        else:
            # Use configured default trial days for trials, or 90 days (~1 Academic Term) for paid
            expires_at = starts_at + timedelta(days=default_trial_days)

        if expires_at <= starts_at:
            return None, "Subscription end date must be after start date."

        initial_sub_status = SubscriptionStatus.TRIAL if is_trial else SubscriptionStatus.ACTIVE
        effective_rate = fee_per_student_naira if (fee_per_student_naira is not None and fee_per_student_naira > 0) else PlatformService.get_default_term_rate_naira()
        fee_kobo = int(round(effective_rate * 100))

        clean_greeting = (greeting or "Hello").strip().rstrip(",!")[:120] or "Hello"

        # 1. Create School
        new_school = School(
            name=name.strip(),
            code=clean_code,
            contact_email=clean_school_email,
            contact_phone=contact_phone.strip() if contact_phone else None,
            address=address.strip() if address else None,
            timezone=timezone_str or "Africa/Lagos",
            is_active=True,
            logo_url=logo_url.strip() if logo_url else None,
            current_term="First Term",
            academic_session="2026/2027",
            term_start_date=starts_at.date(),
            term_end_date=expires_at.date(),
            fee_per_student_kobo=fee_kobo,
            student_capacity=student_capacity,
            greeting=clean_greeting,
        )
        db.add(new_school)
        db.flush()

        # 2. Create School Subscription (1-Term Trial or Paid Term)
        sub = SchoolSubscription(
            school_id=new_school.id,
            plan_id=plan.id if plan else None,
            status=initial_sub_status,
            starts_at=starts_at,
            expires_at=expires_at,
            billing_cycle="term",
        )
        db.add(sub)
        db.flush()

        # 3. Create Primary School Administrator User
        admin_user = User(
            school_id=new_school.id,
            email=clean_admin_email,
            hashed_password=hash_password(admin_password),
            first_name=admin_first_name.strip(),
            last_name=admin_last_name.strip(),
            phone_number=admin_phone.strip() if admin_phone else contact_phone,
            role=UserRole.SCHOOL_ADMIN,
            is_active=True,
            is_verified=True,
        )
        db.add(admin_user)
        db.flush()

        # 4. Audit Log
        audit = AuditLog(
            school_id=new_school.id,
            actor_user_id=super_admin.id,
            event_type="PLATFORM_SCHOOL_CREATED",
            target_type="School",
            target_id=str(new_school.id),
            ip_address=ip_address,
            details_json=json.dumps({
                "school_name": new_school.name,
                "school_code": new_school.code,
                "plan": plan.name if plan else "Per-Student Term License",
                "subscription_type": "TRIAL" if is_trial else "PAID",
                "subscription_status": sub.status.value if hasattr(sub.status, "value") else str(sub.status),
                "has_logo": bool(new_school.logo_url),
                "logo_url": new_school.logo_url,
                "payment_reference": payment_reference,
                "starts_at": sub.starts_at.isoformat(),
                "expires_at": sub.expires_at.isoformat() if sub.expires_at else None,
                "initial_admin": admin_user.email,
            }),
        )
        db.add(audit)
        db.commit()
        db.refresh(new_school)

        return new_school, None

    @staticmethod
    def update_school(
        db: Session,
        super_admin: User,
        school_id: int,
        name: str,
        code: str,
        contact_email: str,
        contact_phone: Optional[str],
        address: Optional[str],
        timezone_str: str,
        is_active: bool,
        logo_url: Optional[str] = None,
        fee_per_student_naira: Optional[float] = None,
        student_capacity: Optional[int] = None,
        greeting: Optional[str] = None,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[Optional[School], Optional[str]]:
        """Update institution profile, contact info, logo, greeting, student capacity, and active state."""
        school = db.query(School).filter(School.id == school_id).first()
        if not school:
            return None, "School institution not found."

        clean_code = code.strip().upper()
        if clean_code != school.code:
            existing = db.query(School).filter(School.code == clean_code).first()
            if existing:
                return None, f"School code '{clean_code}' is already registered to another institution."

        old_data = {
            "name": school.name,
            "code": school.code,
            "contact_email": school.contact_email,
            "is_active": school.is_active,
            "logo_url": school.logo_url,
            "greeting": school.display_greeting,
        }

        school.name = name.strip()
        school.code = clean_code
        school.contact_email = contact_email.strip().lower()
        school.contact_phone = contact_phone.strip() if contact_phone else None
        school.address = address.strip() if address else None
        school.timezone = timezone_str or "Africa/Lagos"
        school.is_active = is_active
        if logo_url is not None:
            school.logo_url = logo_url.strip() if logo_url else None
        if fee_per_student_naira is not None and fee_per_student_naira > 0:
            school.fee_per_student_kobo = int(round(fee_per_student_naira * 100))
        if student_capacity is not None:
            school.student_capacity = student_capacity if student_capacity > 0 else None
        if greeting is not None:
            cleaned_g = greeting.strip().rstrip(",!")[:120]
            school.greeting = cleaned_g if cleaned_g else "Hello"

        audit = AuditLog(
            school_id=school.id,
            actor_user_id=super_admin.id,
            event_type="PLATFORM_SCHOOL_UPDATED",
            target_type="School",
            target_id=str(school.id),
            ip_address=ip_address,
            details_json=json.dumps({
                "old": old_data,
                "new": {
                    "name": school.name,
                    "code": school.code,
                    "contact_email": school.contact_email,
                    "is_active": school.is_active,
                    "greeting": school.display_greeting,
                }
            }),
        )
        db.add(audit)
        db.commit()
        db.refresh(school)

        return school, None

    @staticmethod
    def update_school_greeting(
        db: Session,
        super_admin: User,
        school_id: int,
        greeting: str,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[Optional[School], Optional[str]]:
        """Update the per-school dashboard greeting used across parent, staff, and admin portals."""
        school = db.query(School).filter(School.id == school_id).first()
        if not school:
            return None, "School institution not found."

        old_greeting = school.display_greeting
        cleaned_g = (greeting or "").strip().rstrip(",!")[:120]
        if not cleaned_g:
            return None, "Greeting cannot be empty."

        school.greeting = cleaned_g
        audit = AuditLog(
            school_id=school.id,
            actor_user_id=super_admin.id,
            event_type="PLATFORM_SCHOOL_GREETING_UPDATED",
            target_type="School",
            target_id=str(school.id),
            ip_address=ip_address,
            details_json=json.dumps({
                "old_greeting": old_greeting,
                "new_greeting": cleaned_g,
            }),
        )
        db.add(audit)
        db.commit()
        db.refresh(school)
        return school, None

    @staticmethod
    def delete_school(
        db: Session,
        super_admin: User,
        school_id: int,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[bool, str]:
        """
        Permanently delete a school tenant and all its associated institutional data.
        Deletes in strict dependency order to satisfy foreign key constraints.
        """
        school = db.query(School).filter(School.id == school_id).first()
        if not school:
            return False, "School institution not found."

        school_name = school.name
        school_code = school.code

        # 1. Pickup records
        db.query(PickupRecord).filter(PickupRecord.school_id == school_id).delete(synchronize_session=False)

        # 2. Arrival records
        db.query(ArrivalRecord).filter(ArrivalRecord.school_id == school_id).delete(synchronize_session=False)

        # 3. QR passes
        db.query(QRPass).filter(QRPass.school_id == school_id).delete(synchronize_session=False)

        # 4. Student Guardian links
        student_ids = [s[0] for s in db.query(Student.id).filter(Student.school_id == school_id).all()]
        if student_ids:
            db.query(StudentGuardian).filter(StudentGuardian.student_id.in_(student_ids)).delete(synchronize_session=False)

        # 5. Students
        db.query(Student).filter(Student.school_id == school_id).delete(synchronize_session=False)

        # 6. Class groups
        db.query(ClassGroup).filter(ClassGroup.school_id == school_id).delete(synchronize_session=False)

        # 7. Parent & Staff profiles of users in this school
        user_ids = [u[0] for u in db.query(User.id).filter(User.school_id == school_id).all()]
        if user_ids:
            db.query(ParentProfile).filter(ParentProfile.user_id.in_(user_ids)).delete(synchronize_session=False)
            db.query(StaffProfile).filter(StaffProfile.user_id.in_(user_ids)).delete(synchronize_session=False)

        # 8. Users in this school
        db.query(User).filter(User.school_id == school_id).delete(synchronize_session=False)

        # 9. School subscriptions & settings
        db.query(SchoolSubscription).filter(SchoolSubscription.school_id == school_id).delete(synchronize_session=False)
        db.query(SchoolSetting).filter(SchoolSetting.school_id == school_id).delete(synchronize_session=False)

        # 10. School audit logs
        db.query(AuditLog).filter(AuditLog.school_id == school_id).delete(synchronize_session=False)

        # 11. Finally, delete the School record
        db.delete(school)

        # 12. Record global audit entry
        global_audit = AuditLog(
            school_id=None,
            actor_user_id=super_admin.id,
            event_type="PLATFORM_SCHOOL_DELETED",
            target_type="School",
            target_id=str(school_id),
            ip_address=ip_address,
            details_json=json.dumps({"name": school_name, "code": school_code}),
        )
        db.add(global_audit)
        db.commit()

        return True, f"Institution '{school_name}' ({school_code}) has been permanently deleted."

    @staticmethod
    def update_school_status(
        db: Session,
        school_id: int,
        super_admin: User,
        action: str,
        reason: Optional[str] = None,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[bool, str]:
        """
        Transition school state between ACTIVE, SUSPENDED, and DEACTIVATED.
        When inactive/suspended, all tenant accounts are immediately locked out.
        """
        school = db.query(School).filter(School.id == school_id).first()
        if not school:
            return False, "School not found."

        act = action.strip().lower()
        prev_status = "ACTIVE" if school.is_active else "INACTIVE"

        if act == "activate":
            school.is_active = True
            if school.subscription:
                school.subscription.status = SubscriptionStatus.ACTIVE
                now_utc = datetime.now(timezone.utc)
                if school.subscription.expires_at:
                    exp = school.subscription.expires_at if school.subscription.expires_at.tzinfo else school.subscription.expires_at.replace(tzinfo=timezone.utc)
                    if exp <= now_utc:
                        # Reset expiration to a standard 90-day term so re-activated school is active
                        school.subscription.expires_at = now_utc + timedelta(days=90)
            new_status = "ACTIVE"
            msg = f"School '{school.name}' has been successfully activated."
        elif act == "suspend":
            school.is_active = False
            if school.subscription:
                school.subscription.status = SubscriptionStatus.SUSPENDED
            new_status = "SUSPENDED"
            msg = f"School '{school.name}' has been SUSPENDED."
        elif act == "deactivate":
            school.is_active = False
            if school.subscription:
                school.subscription.status = SubscriptionStatus.CANCELLED
            new_status = "DEACTIVATED"
            msg = f"School '{school.name}' has been deactivated."
        else:
            return False, f"Unknown status action: {action}"

        audit = AuditLog(
            school_id=school.id,
            actor_user_id=super_admin.id,
            event_type="PLATFORM_SCHOOL_STATUS_CHANGED",
            target_type="School",
            target_id=str(school.id),
            ip_address=ip_address,
            details_json=json.dumps({
                "action": act,
                "previous_state": prev_status,
                "new_state": new_status,
                "reason": reason or "Super admin administrative action",
            }),
        )
        db.add(audit)
        db.commit()

        return True, msg

    @staticmethod
    def update_school_plan(
        db: Session,
        school_id: int,
        super_admin: User,
        new_plan_id: Optional[int] = None,
        status_str: Optional[str] = None,
        billing_cycle: Optional[str] = None,
        current_term: Optional[str] = None,
        academic_session: Optional[str] = None,
        starts_at_str: Optional[str] = None,
        expires_at_str: Optional[str] = None,
        fee_per_student_naira: Optional[float] = None,
        student_capacity: Optional[int] = None,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[bool, str]:
        """Upgrade, downgrade, or update trial/term dates, academic term schedule, fee per student, student capacity, and status of a school's subscription."""
        school = db.query(School).filter(School.id == school_id).first()
        if not school:
            return False, "School not found."

        new_plan = None
        if new_plan_id:
            new_plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.id == new_plan_id).first()

        if fee_per_student_naira is not None and fee_per_student_naira > 0:
            school.fee_per_student_kobo = int(round(fee_per_student_naira * 100))

        if student_capacity is not None:
            school.student_capacity = student_capacity if student_capacity > 0 else None

        now_utc = datetime.now(timezone.utc)

        # Parse dates if supplied
        d_start = None
        d_end = None
        if starts_at_str and starts_at_str.strip():
            try:
                d_start = datetime.strptime(starts_at_str.strip(), "%Y-%m-%d").date()
            except Exception:
                return False, "Invalid start date format (must be YYYY-MM-DD)."

        if expires_at_str and expires_at_str.strip():
            try:
                d_end = datetime.strptime(expires_at_str.strip(), "%Y-%m-%d").date()
            except Exception:
                return False, "Invalid end date format (must be YYYY-MM-DD)."

        # Determine effective billing cycle
        effective_cycle = (billing_cycle or (school.subscription.billing_cycle if school.subscription else "term") or "term").lower()

        # Validate date relationship and 4-month rule for single term
        if d_start and d_end:
            if d_end <= d_start:
                return False, "Term end date must be after start date."
            if effective_cycle == "term":
                from app.services.subscription_service import SubscriptionService
                valid_term, term_err = SubscriptionService.validate_term_dates(d_start, d_end)
                if not valid_term:
                    return False, term_err

        # Create or update subscription
        if not school.subscription:
            sub = SchoolSubscription(
                school_id=school.id,
                plan_id=new_plan.id if new_plan else None,
                status=SubscriptionStatus.TRIAL if status_str == "TRIAL" else SubscriptionStatus.ACTIVE,
                starts_at=datetime.combine(d_start, datetime.min.time(), tzinfo=timezone.utc) if d_start else now_utc,
                expires_at=datetime.combine(d_end, datetime.max.time().replace(microsecond=0), tzinfo=timezone.utc) if d_end else (now_utc + timedelta(days=90)),
                billing_cycle=effective_cycle,
            )
            db.add(sub)
        else:
            sub = school.subscription
            if new_plan:
                sub.plan_id = new_plan.id
            sub.billing_cycle = effective_cycle
            if d_start:
                sub.starts_at = datetime.combine(d_start, datetime.min.time(), tzinfo=timezone.utc)
            if d_end:
                sub.expires_at = datetime.combine(d_end, datetime.max.time().replace(microsecond=0), tzinfo=timezone.utc)

        # Sync School Academic Term & Session schedule
        if current_term and current_term.strip():
            school.current_term = current_term.strip()
        if academic_session and academic_session.strip():
            school.academic_session = academic_session.strip()
        if d_start:
            school.term_start_date = d_start
        if d_end:
            school.term_end_date = d_end

        # Update status if supplied and sync school.is_active
        if status_str:
            clean_status = status_str.strip().upper()
            try:
                sub.status = SubscriptionStatus(clean_status)
                if clean_status in ["ACTIVE", "TRIAL"]:
                    school.is_active = True
                elif clean_status in ["SUSPENDED", "CANCELLED", "PAST_DUE"]:
                    school.is_active = False
            except ValueError:
                pass

        audit = AuditLog(
            school_id=school.id,
            actor_user_id=super_admin.id,
            event_type="PLATFORM_SCHOOL_PLAN_CHANGED",
            target_type="SchoolSubscription",
            target_id=str(school.id),
            ip_address=ip_address,
            details_json=json.dumps({
                "new_plan": new_plan.name if new_plan else sub.plan_type_display,
                "new_plan_code": new_plan.code if new_plan else None,
                "status": sub.status.value if hasattr(sub.status, "value") else str(sub.status),
                "billing_cycle": sub.billing_cycle,
                "current_term": school.current_term,
                "academic_session": school.academic_session,
                "term_start_date": school.term_start_date.isoformat() if school.term_start_date else None,
                "term_end_date": school.term_end_date.isoformat() if school.term_end_date else None,
                "starts_at": sub.starts_at.isoformat() if sub.starts_at else None,
                "expires_at": sub.expires_at.isoformat() if sub.expires_at else None,
                "school_is_active": school.is_active,
            }),
        )
        db.add(audit)
        db.commit()

        status_text = "1-Term Free Trial" if sub.status == SubscriptionStatus.TRIAL else "Active Subscription"
        cycle_text = "Full Session (10% OFF)" if sub.is_session_subscription else "Single Term"
        return True, f"Subscription & schedule for '{school.name}' updated to {new_plan.name} ({status_text} - {cycle_text})."

    @staticmethod
    def list_plans(db: Session) -> List[Dict[str, Any]]:
        """List all subscription tiers with enrollment numbers."""
        plans = db.query(SubscriptionPlan).order_by(SubscriptionPlan.price_kobo.asc()).all()
        results = []
        for p in plans:
            enrolled = db.query(func.count(SchoolSubscription.id)).filter(
                SchoolSubscription.plan_id == p.id
            ).scalar() or 0
            results.append({
                "id": p.id,
                "name": p.name,
                "code": p.code,
                "min_students": getattr(p, "min_students", 0) or 0,
                "max_students": p.max_students,
                "capacity_display": p.capacity_display,
                "max_staff": p.max_staff,
                "price_cents": p.price_kobo,
                "price_dollars": round(p.price_kobo / 100.0, 2) if (p.price_kobo % 100 != 0) else (p.price_kobo // 100),
                "price_kobo": p.price_kobo,
                "price_naira": round(p.price_kobo / 100.0, 2) if (p.price_kobo % 100 != 0) else (p.price_kobo // 100),
                "currency": p.currency or "USD",
                "billing_interval": getattr(p, "billing_interval", "term") or "term",
                "description": getattr(p, "description", None) or p.capacity_display,
                "features_json": p.features_json,
                "features_dict": p.features_dict,
                "is_active": p.is_active,
                "enrolled_count": enrolled,
            })
        return results

    @staticmethod
    def get_plan(db: Session, plan_id: int) -> Optional[SubscriptionPlan]:
        """Fetch subscription plan by primary key."""
        return db.query(SubscriptionPlan).filter(SubscriptionPlan.id == plan_id).first()

    @staticmethod
    def get_plan_details(db: Session, plan_id: int) -> Optional[Dict[str, Any]]:
        """Fetch subscription plan with enrolled school count."""
        plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.id == plan_id).first()
        if not plan:
            return None
        enrolled = db.query(func.count(SchoolSubscription.id)).filter(
            SchoolSubscription.plan_id == plan.id
        ).scalar() or 0
        return {
            "plan": plan,
            "enrolled_count": enrolled,
            "min_students": getattr(plan, "min_students", 0) or 0,
            "max_students": plan.max_students,
            "capacity_display": plan.capacity_display,
            "max_staff": plan.max_staff,
            "billing_interval": getattr(plan, "billing_interval", "term") or "term",
            "description": getattr(plan, "description", None),
            "features_json": plan.features_json,
            "features_dict": plan.features_dict,
            "price_dollars": round(plan.price_kobo / 100.0, 2) if (plan.price_kobo % 100 != 0) else (plan.price_kobo // 100),
            "price_cents": plan.price_kobo,
            "price_naira": round(plan.price_kobo / 100.0, 2) if (plan.price_kobo % 100 != 0) else (plan.price_kobo // 100),
        }

    @staticmethod
    def create_plan(
        db: Session,
        super_admin: User,
        name: str,
        code: str,
        max_students: int,
        max_staff: int,
        price_dollars: Union[float, int],
        min_students: int = 0,
        billing_interval: str = "term",
        description: Optional[str] = None,
        features_json: Optional[str] = None,
        currency: str = "USD",
        price_naira: Optional[Union[float, int]] = None,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[Optional[SubscriptionPlan], Optional[str]]:
        """Define a new platform subscription tier priced in Dollars."""
        clean_code = code.strip().upper()
        existing = db.query(SubscriptionPlan).filter(SubscriptionPlan.code == clean_code).first()
        if existing:
            return None, f"Subscription plan code '{clean_code}' already exists."

        # If price_naira was passed by legacy tests or callers, honor it as dollar value
        final_price_dollars = float(price_dollars if price_dollars is not None else (price_naira or 0))

        plan = SubscriptionPlan(
            name=name.strip(),
            code=clean_code,
            min_students=int(min_students) if min_students is not None else 0,
            max_students=max_students,
            max_staff=max_staff,
            price_kobo=int(round(final_price_dollars * 100)),  # stored in cents
            currency=currency.strip().upper() if currency else "USD",
            billing_interval=billing_interval or "term",
            description=description.strip() if description else None,
            features_json=features_json,
            is_active=True,
        )
        db.add(plan)
        db.flush()

        audit = AuditLog(
            school_id=None,
            actor_user_id=super_admin.id,
            event_type="PLATFORM_PLAN_CREATED",
            target_type="SubscriptionPlan",
            target_id=str(plan.id),
            ip_address=ip_address,
            details_json=json.dumps({
                "plan_name": plan.name,
                "code": plan.code,
                "min_students": plan.min_students,
                "max_students": plan.max_students,
                "capacity": plan.capacity_display,
                "price_dollars": final_price_dollars,
                "currency": plan.currency,
            }),
        )
        db.add(audit)
        db.commit()
        db.refresh(plan)

        return plan, None

    @staticmethod
    def update_plan(
        db: Session,
        super_admin: User,
        plan_id: int,
        name: str,
        code: str,
        max_students: int,
        max_staff: int,
        price_dollars: Union[float, int],
        min_students: Optional[int] = None,
        billing_interval: Optional[str] = "term",
        description: Optional[str] = None,
        features_json: Optional[str] = None,
        is_active: bool = True,
        currency: str = "USD",
        ip_address: str = "127.0.0.1",
    ) -> Tuple[Optional[SubscriptionPlan], Optional[str]]:
        """Update an existing subscription plan tier's quotas, price, and status."""
        plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.id == plan_id).first()
        if not plan:
            return None, "Subscription plan not found."

        clean_code = code.strip().upper()
        if clean_code != plan.code:
            existing = db.query(SubscriptionPlan).filter(SubscriptionPlan.code == clean_code).first()
            if existing:
                return None, f"Plan code '{clean_code}' is already used by another plan."

        old_details = {
            "name": plan.name,
            "code": plan.code,
            "min_students": getattr(plan, "min_students", 0),
            "max_students": plan.max_students,
            "capacity": plan.capacity_display,
            "max_staff": plan.max_staff,
            "price_dollars": round(plan.price_kobo / 100.0, 2) if (plan.price_kobo % 100 != 0) else (plan.price_kobo // 100),
            "is_active": plan.is_active,
        }

        final_price = float(price_dollars)
        plan.name = name.strip()
        plan.code = clean_code
        if min_students is not None:
            plan.min_students = int(min_students)
        plan.max_students = max_students
        plan.max_staff = max_staff
        plan.price_kobo = int(round(final_price * 100))  # cents / kobo
        plan.currency = currency.strip().upper() if currency else "USD"
        if billing_interval is not None:
            plan.billing_interval = billing_interval
        if description is not None:
            plan.description = description.strip() if description else None
        if features_json is not None:
            plan.features_json = features_json
        plan.is_active = is_active

        # If updating the Paid per-student term plan, sync currency to NGN and update platform settings default rate
        if clean_code == "PER_STUDENT_TERM" or "per child" in plan.name.lower():
            plan.currency = "NGN"
            PlatformService.update_platform_settings(
                {"default_term_rate_naira": round(final_price, 2)},
                sync_db=False
            )

        actor_id = getattr(super_admin, "id", None) if super_admin else None
        audit = AuditLog(
            school_id=None,
            actor_user_id=actor_id,
            event_type="PLATFORM_PLAN_UPDATED",
            target_type="SubscriptionPlan",
            target_id=str(plan.id),
            ip_address=ip_address,
            details_json=json.dumps({
                "plan_id": plan.id,
                "old": old_details,
                "new": {
                    "name": plan.name,
                    "code": plan.code,
                    "min_students": plan.min_students,
                    "max_students": plan.max_students,
                    "capacity": plan.capacity_display,
                    "max_staff": plan.max_staff,
                    "price_dollars": final_price,
                    "is_active": plan.is_active,
                }
            }),
        )
        db.add(audit)
        db.commit()
        db.refresh(plan)

        return plan, None

    @staticmethod
    def delete_plan(
        db: Session,
        super_admin: User,
        plan_id: int,
        ip_address: str = "127.0.0.1",
    ) -> Tuple[bool, str]:
        """
        Safely delete a subscription plan.
        Enforces foreign key safeguard: Cannot delete if any schools are actively enrolled.
        """
        plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.id == plan_id).first()
        if not plan:
            return False, "Subscription plan not found."

        enrolled_count = db.query(func.count(SchoolSubscription.id)).filter(
            SchoolSubscription.plan_id == plan_id
        ).scalar() or 0

        if enrolled_count > 0:
            return False, (
                f"Cannot delete plan '{plan.name}' because {enrolled_count} school(s) "
                f"are currently enrolled. Please reassign those schools or deactivate the plan instead."
            )

        plan_name = plan.name
        plan_code = plan.code

        db.delete(plan)

        audit = AuditLog(
            school_id=None,
            actor_user_id=super_admin.id,
            event_type="PLATFORM_PLAN_DELETED",
            target_type="SubscriptionPlan",
            target_id=str(plan_id),
            ip_address=ip_address,
            details_json=json.dumps({"plan_name": plan_name, "code": plan_code}),
        )
        db.add(audit)
        db.commit()

        return True, f"Subscription plan '{plan_name}' has been permanently deleted."

    @staticmethod
    def get_platform_audit_logs(
        db: Session,
        event_filter: Optional[str] = None,
        school_id_filter: Optional[int] = None,
        limit: int = 150,
    ) -> List[AuditLog]:
        """Query platform-wide audit events with eager-loaded school & actor to avoid N+1."""
        query = db.query(AuditLog).options(
            joinedload(AuditLog.school),
            joinedload(AuditLog.actor),
        )

        if event_filter:
            query = query.filter(AuditLog.event_type == event_filter.strip())

        if school_id_filter:
            query = query.filter(AuditLog.school_id == school_id_filter)

        return query.order_by(AuditLog.created_at.desc()).limit(limit).all()

    @staticmethod
    def export_audit_logs_csv(
        db: Session,
        event_filter: Optional[str] = None,
        school_id_filter: Optional[int] = None,
    ) -> str:
        """Export platform audit records to CSV with formula injection sanitization."""
        logs = PlatformService.get_platform_audit_logs(
            db, event_filter=event_filter, school_id_filter=school_id_filter, limit=1000
        )

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "Audit ID",
            "Timestamp (Africa/Lagos)",
            "School ID",
            "School Name",
            "Actor Email",
            "Event Type",
            "Target Type",
            "Target ID",
            "IP Address",
            "Details",
        ])

        for log in logs:
            school_name = log.school.name if log.school else "Platform Global"
            actor_email = log.actor.email if log.actor else "System"

            writer.writerow([
                log.id,
                format_lagos(log.created_at, "%Y-%m-%d %H:%M:%S") if log.created_at else "",
                log.school_id or "",
                sanitize_csv_field(school_name),
                sanitize_csv_field(actor_email),
                sanitize_csv_field(log.event_type),
                sanitize_csv_field(log.target_type),
                sanitize_csv_field(log.target_id),
                sanitize_csv_field(log.ip_address),
                sanitize_csv_field(log.details_json or ""),
            ])

        return output.getvalue()

    @staticmethod
    def get_school_statement(
        db: Session,
        school_id: int,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        record_type: str = "ALL",
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """
        Build a school billing statement covering invoices and payment history
        for a specified Africa/Lagos date range.
        """
        school = db.query(School).filter(School.id == school_id).first()
        if not school:
            return None, "Institution not found."

        if start_date and end_date and start_date > end_date:
            return None, "Start date cannot be after end date."

        norm_type = (record_type or "ALL").strip().upper()
        if norm_type not in {"ALL", "INVOICES", "PAYMENTS"}:
            norm_type = "ALL"

        invoices: List[Invoice] = []
        if norm_type in {"ALL", "INVOICES"}:
            inv_query = db.query(Invoice).filter(Invoice.school_id == school_id)
            if start_date:
                inv_query = inv_query.filter(Invoice.issue_date >= start_date)
            if end_date:
                inv_query = inv_query.filter(Invoice.issue_date <= end_date)
            invoices = inv_query.order_by(Invoice.issue_date.desc(), Invoice.id.desc()).all()

        payments: List[SubscriptionPayment] = []
        if norm_type in {"ALL", "PAYMENTS"}:
            raw_payments = (
                db.query(SubscriptionPayment)
                .filter(SubscriptionPayment.school_id == school_id)
                .order_by(SubscriptionPayment.created_at.desc(), SubscriptionPayment.id.desc())
                .all()
            )
            for pay in raw_payments:
                eff_dt = pay.paid_at or pay.created_at
                if eff_dt is None:
                    continue
                lagos_dt = to_lagos(eff_dt)
                pay_date = lagos_dt.date() if lagos_dt else None
                if pay_date is None:
                    continue
                if start_date and pay_date < start_date:
                    continue
                if end_date and pay_date > end_date:
                    continue
                payments.append(pay)

        non_cancelled_invoices = [i for i in invoices if i.status != InvoiceStatus.CANCELLED.value]
        paid_invoices = [i for i in invoices if i.status == InvoiceStatus.PAID.value]
        pending_invoices = [i for i in invoices if i.status == InvoiceStatus.PENDING.value]

        verified_payments = [p for p in payments if p.status == "SUCCESS"]
        pending_payments = [p for p in payments if p.status == "PENDING"]
        reversed_payments = [p for p in payments if p.status == "REVERSED"]

        total_invoiced_naira = round(sum(float(i.amount_naira or 0.0) for i in non_cancelled_invoices), 2)
        paid_invoices_naira = round(sum(float(i.amount_naira or 0.0) for i in paid_invoices), 2)
        pending_invoices_naira = round(sum(float(i.amount_naira or 0.0) for i in pending_invoices), 2)
        total_verified_payments_naira = round(sum(float(p.amount_naira or 0.0) for p in verified_payments), 2)
        pending_payments_naira = round(sum(float(p.amount_naira or 0.0) for p in pending_payments), 2)
        reversed_payments_naira = round(sum(float(p.amount_naira or 0.0) for p in reversed_payments), 2)

        student_count = (
            db.query(func.count(Student.id))
            .filter(Student.school_id == school_id, Student.is_active == True)
            .scalar()
            or 0
        )

        if start_date and end_date:
            period_label = f"{start_date.strftime('%d %b %Y')} - {end_date.strftime('%d %b %Y')}"
        elif start_date:
            period_label = f"From {start_date.strftime('%d %b %Y')}"
        elif end_date:
            period_label = f"Up to {end_date.strftime('%d %b %Y')}"
        else:
            period_label = "All Recorded History"

        lagos_now = now_lagos()
        statement_reference = f"STMT-{school.code}-{lagos_now.strftime('%Y%m%d%H%M')}"

        return {
            "school": school,
            "student_count": student_count,
            "start_date": start_date.isoformat() if start_date else "",
            "end_date": end_date.isoformat() if end_date else "",
            "period_label": period_label,
            "record_type": norm_type,
            "statement_reference": statement_reference,
            "generated_at": lagos_now.strftime("%d %B %Y, %I:%M %p WAT"),
            "invoices": invoices,
            "payments": payments,
            "summary": {
                "invoice_count": len(invoices),
                "paid_invoice_count": len(paid_invoices),
                "pending_invoice_count": len(pending_invoices),
                "total_invoiced_naira": total_invoiced_naira,
                "paid_invoices_naira": paid_invoices_naira,
                "pending_invoices_naira": pending_invoices_naira,
                "payment_count": len(payments),
                "verified_payment_count": len(verified_payments),
                "pending_payment_count": len(pending_payments),
                "reversed_payment_count": len(reversed_payments),
                "total_verified_payments_naira": total_verified_payments_naira,
                "pending_payments_naira": pending_payments_naira,
                "reversed_payments_naira": reversed_payments_naira,
            },
        }, None

    @staticmethod
    def build_school_statement_csv(statement: Dict[str, Any]) -> str:
        """Export a school statement's filtered invoices and payments to sanitized CSV."""
        school = statement["school"]
        output = io.StringIO()
        writer = csv.writer(output)

        writer.writerow(["SafePik School Billing Statement"])
        writer.writerow(["School", sanitize_csv_field(f"{school.name} ({school.code})")])
        writer.writerow(["Statement Reference", sanitize_csv_field(statement["statement_reference"])])
        writer.writerow(["Period", sanitize_csv_field(statement["period_label"])])
        writer.writerow(["Generated At", sanitize_csv_field(statement["generated_at"])])
        writer.writerow([])
        writer.writerow([
            "Record Type",
            "Date (WAT)",
            "Reference / Invoice #",
            "Term / Billing Cycle",
            "Students",
            "Status",
            "Amount (NGN)",
            "Channel / Gateway",
            "Narration / Notes",
        ])

        for inv in statement["invoices"]:
            writer.writerow([
                "INVOICE",
                inv.issue_date.strftime("%Y-%m-%d") if inv.issue_date else "",
                sanitize_csv_field(inv.invoice_number),
                sanitize_csv_field(f"{inv.academic_term} ({inv.academic_session})"),
                inv.student_count,
                sanitize_csv_field(inv.status),
                f"{float(inv.amount_naira or 0.0):.2f}",
                "TERM_INVOICE",
                sanitize_csv_field(inv.bank_reference or inv.notes or ""),
            ])

        for pay in statement["payments"]:
            eff_dt = pay.paid_at or pay.created_at
            writer.writerow([
                "PAYMENT",
                format_lagos(eff_dt, "%Y-%m-%d %H:%M:%S") if eff_dt else "",
                sanitize_csv_field(pay.reference),
                sanitize_csv_field((pay.billing_cycle or "term").upper()),
                pay.student_count if pay.student_count is not None else "",
                sanitize_csv_field(pay.status),
                f"{float(pay.amount_naira or 0.0):.2f}",
                sanitize_csv_field(f"{pay.gateway}" + (f" ({pay.paystack_channel})" if pay.paystack_channel else "")),
                sanitize_csv_field(pay.metadata_json or ""),
            ])

        return output.getvalue()

