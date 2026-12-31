"""Email service for dispatching automated term invoice reminders, alerts, and notifications."""

from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import logging
import smtplib
from typing import Any, Dict, List, Optional, Tuple, Union

from app.config import get_settings
from app.models.invoice import Invoice
from app.services.platform_service import PlatformService
from app.timezone import now_lagos

logger = logging.getLogger("school_pickup.email")
settings = get_settings()


class EmailService:
    """Enterprise email notification service supporting SMTP and mock in-memory tracking."""

    # In-memory record of sent emails (critical for automated testing and inspection)
    SENT_EMAILS: List[Dict[str, Any]] = []

    @classmethod
    def clear_sent_emails(cls) -> None:
        """Clear sent emails registry (useful in test setups)."""
        cls.SENT_EMAILS.clear()

    @classmethod
    def send_email(
        cls,
        to_emails: Union[str, List[str]],
        subject: str,
        html_content: str,
        text_content: Optional[str] = None,
        from_email: Optional[str] = None,
        from_name: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, Optional[str]]:
        """
        Send an email message via SMTP or record to SENT_EMAILS outbox in development/testing.
        Returns (success: bool, error_message: Optional[str]).
        """
        recipients = [to_emails] if isinstance(to_emails, str) else list(to_emails)
        recipients = [r.strip() for r in recipients if r and r.strip()]

        if not recipients:
            return False, "No valid recipient email address provided."

        platform_settings = PlatformService.get_platform_settings()
        default_sender = platform_settings.get("email_sender_address") or platform_settings.get("invoice_support_email", "billing@safepik.ng")
        sender_name = from_name or platform_settings.get("email_sender_name") or platform_settings.get("invoice_company_name", "SafePik Technologies")
        sender_email = from_email or default_sender

        formatted_sender = f"{sender_name} <{sender_email}>"

        # Record into in-memory outbox
        email_record = {
            "to_emails": recipients,
            "from_email": formatted_sender,
            "subject": subject,
            "html_content": html_content,
            "text_content": text_content or "",
            "sent_at": datetime.now(timezone.utc),
            "metadata": metadata or {},
        }
        cls.SENT_EMAILS.append(email_record)

        # Retrieve SMTP configuration (from settings/environment or platform_settings)
        smtp_host = platform_settings.get("smtp_host") or getattr(settings, "SMTP_HOST", None)
        smtp_port = int(platform_settings.get("smtp_port") or getattr(settings, "SMTP_PORT", 587))
        smtp_user = platform_settings.get("smtp_user") or getattr(settings, "SMTP_USER", None)
        smtp_pass = platform_settings.get("smtp_password") or getattr(settings, "SMTP_PASSWORD", None)
        smtp_use_tls = platform_settings.get("smtp_use_tls", True)
        if isinstance(smtp_use_tls, str):
            smtp_use_tls = smtp_use_tls.lower() in ("true", "1", "yes", "on")
        smtp_use_ssl = platform_settings.get("smtp_use_ssl", False)
        if isinstance(smtp_use_ssl, str):
            smtp_use_ssl = smtp_use_ssl.lower() in ("true", "1", "yes", "on")

        # If SMTP is not configured or in testing environment, succeed with mock dispatch
        if not smtp_host or settings.ENVIRONMENT.lower() == "testing":
            logger.info(
                "[MOCK EMAIL DISPATCH] To: %s | Subject: %s | Sender: %s",
                ", ".join(recipients), subject, formatted_sender
            )
            return True, None

        # Live SMTP delivery
        try:
            msg = MIMEMultipart("alternative")
            msg["Subject"] = subject
            msg["From"] = formatted_sender
            msg["To"] = ", ".join(recipients)

            if text_content:
                msg.attach(MIMEText(text_content, "plain", "utf-8"))
            if html_content:
                msg.attach(MIMEText(html_content, "html", "utf-8"))

            if smtp_port == 465 or smtp_use_ssl:
                server = smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=15)
            else:
                server = smtplib.SMTP(smtp_host, smtp_port, timeout=15)
                if smtp_use_tls:
                    server.starttls()

            if smtp_user and smtp_pass:
                server.login(smtp_user, smtp_pass)

            server.sendmail(sender_email, recipients, msg.as_string())
            server.quit()

            logger.info("Successfully delivered live email to %s (Subject: %s)", ", ".join(recipients), subject)
            return True, None
        except Exception as e:
            err_msg = f"SMTP dispatch failed: {str(e)}"
            logger.error(err_msg)
            return False, err_msg

    @classmethod
    def send_test_email(
        cls,
        target_email: str,
        tested_by_user: Optional[str] = None,
    ) -> Tuple[bool, Optional[str]]:
        """
        Send a test verification email to confirm that platform SMTP configurations are functioning correctly.
        """
        clean_email = target_email.strip()
        if not clean_email or "@" not in clean_email:
            return False, "Please provide a valid recipient email address."

        platform_settings = PlatformService.get_platform_settings()
        company_name = platform_settings.get("invoice_company_name", "5-Star Technologies Limited")
        smtp_host = platform_settings.get("smtp_host") or "Default / In-Memory Mock Mailer"
        smtp_port = platform_settings.get("smtp_port", 587)
        sender_address = platform_settings.get("email_sender_address") or platform_settings.get("invoice_support_email", "notifications@safepik.ng")
        sender_name = platform_settings.get("email_sender_name") or company_name
        timestamp_str = now_lagos().strftime("%Y-%m-%d %H:%M:%S WAT (Africa/Lagos)")

        subject = "SafePik SMTP System Test - Verification Successful"

        html_content = f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>SafePik SMTP Test Verification</title>
</head>
<body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #f8fafc; margin: 0; padding: 24px; color: #1e293b;">
    <div style="max-width: 600px; margin: 0 auto; background: #ffffff; border-radius: 8px; border: 1px solid #e2e8f0; overflow: hidden; box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.1);">
        <div style="background-color: #0f172a; padding: 24px; text-align: center;">
            <h1 style="color: #ffffff; margin: 0; font-size: 20px; font-weight: 700;">{company_name}</h1>
            <p style="color: #94a3b8; margin: 4px 0 0 0; font-size: 13px;">Platform Outgoing Mail Diagnostic Test</p>
        </div>
        <div style="padding: 32px 24px;">
            <div style="background-color: #f0fdf4; border-left: 4px solid #16a34a; padding: 16px; border-radius: 4px; margin-bottom: 24px;">
                <h2 style="color: #166534; margin: 0 0 6px 0; font-size: 16px;">✓ Outgoing SMTP Verification Successful</h2>
                <p style="color: #15803d; margin: 0; font-size: 14px;">
                    This test email confirms that your outgoing mail server configuration is fully operational and ready to send institutional invoices, payment receipts, and automated payment reminders.
                </p>
            </div>
            <table style="width: 100%; border-collapse: collapse; font-size: 13px; margin-bottom: 24px;">
                <tr>
                    <td style="padding: 10px 8px; border-bottom: 1px solid #e2e8f0; color: #64748b; font-weight: 600; width: 35%;">SMTP Server:</td>
                    <td style="padding: 10px 8px; border-bottom: 1px solid #e2e8f0; font-family: monospace;">{smtp_host}:{smtp_port}</td>
                </tr>
                <tr>
                    <td style="padding: 10px 8px; border-bottom: 1px solid #e2e8f0; color: #64748b; font-weight: 600;">Sender Display:</td>
                    <td style="padding: 10px 8px; border-bottom: 1px solid #e2e8f0;">{sender_name} &lt;{sender_address}&gt;</td>
                </tr>
                <tr>
                    <td style="padding: 10px 8px; border-bottom: 1px solid #e2e8f0; color: #64748b; font-weight: 600;">Recipient:</td>
                    <td style="padding: 10px 8px; border-bottom: 1px solid #e2e8f0; font-family: monospace;">{clean_email}</td>
                </tr>
                <tr>
                    <td style="padding: 10px 8px; border-bottom: 1px solid #e2e8f0; color: #64748b; font-weight: 600;">Timestamp:</td>
                    <td style="padding: 10px 8px; border-bottom: 1px solid #e2e8f0;">{timestamp_str}</td>
                </tr>
                {f'<tr><td style="padding: 10px 8px; border-bottom: 1px solid #e2e8f0; color: #64748b; font-weight: 600;">Initiated By:</td><td style="padding: 10px 8px; border-bottom: 1px solid #e2e8f0;">{tested_by_user}</td></tr>' if tested_by_user else ''}
            </table>
            <p style="color: #64748b; font-size: 13px; line-height: 1.5; margin: 0;">
                If you did not initiate this test, please review your platform administrator security and audit logs.
            </p>
        </div>
        <div style="background-color: #f8fafc; padding: 16px 24px; text-align: center; border-top: 1px solid #e2e8f0; font-size: 12px; color: #94a3b8;">
            &copy; {company_name}. All rights reserved.
        </div>
    </div>
</body>
</html>"""

        text_content = f"""{company_name} - SMTP Test Verification
========================================
Verification Successful!

Your outgoing email server configuration is fully operational.

SMTP Host: {smtp_host}:{smtp_port}
Sender: {sender_name} <{sender_address}>
Recipient: {clean_email}
Timestamp: {timestamp_str}
"""
        return cls.send_email(
            to_emails=[clean_email],
            subject=subject,
            html_content=html_content,
            text_content=text_content,
            from_name=sender_name,
            from_email=sender_address,
            metadata={"type": "SMTP_TEST", "recipient": clean_email}
        )

    @classmethod
    def send_invoice_reminder_email(
        cls,
        invoice: Invoice,
        days_remaining: int,
        recipient_emails: List[str],
        base_url: str = "http://127.0.0.1:8000",
        custom_note: Optional[str] = None,
    ) -> Tuple[bool, Optional[str]]:
        """
        Generate and dispatch a high-visibility, professional payment reminder email for an unpaid invoice.
        Triggered at 7 days and 3 days before the invoice due date (or on-demand).
        """
        if not recipient_emails:
            return False, "Recipient email list is empty."

        platform_settings = PlatformService.get_platform_settings()
        company_name = platform_settings.get("invoice_company_name", "5-Star Technologies Limited")
        company_tagline = platform_settings.get("invoice_company_tagline", "")
        support_phone = platform_settings.get("invoice_support_phone", "+234 814 023 7801")
        support_email = platform_settings.get("invoice_support_email", "billing@safepik.ng")
        whatsapp_link = platform_settings.get("support_whatsapp_link", "https://wa.me/2348140237801")
        effective_bank_name = invoice.bank_name or platform_settings.get("bank_name")
        effective_account_number = invoice.account_number or platform_settings.get("account_number")
        effective_account_name = invoice.account_name or platform_settings.get("account_name")

        school = invoice.school
        school_name = school.name if school else "Valued Institution"
        school_code = school.code if school else "N/A"
        due_date_str = invoice.due_date.strftime("%A, %d %B %Y")
        portal_invoice_url = f"{base_url.rstrip('/')}/admin/invoices/{invoice.id}"

        # Urgency branding based on days remaining
        if days_remaining == 3:
            urgency_badge = "URGENT PAYMENT NOTICE: 3 DAYS REMAINING"
            urgency_bg = "#fef2f2"
            urgency_border = "#fca5a5"
            urgency_color = "#991b1b"
            headline_text = f"Urgent: Payment for {school_name} Term Invoice is Due in 3 Days"
            subject = f"URGENT Notice: Term Invoice {invoice.invoice_number} Due in 3 Days - {company_name}"
        elif days_remaining == 7:
            urgency_badge = "PAYMENT REMINDER: 7 DAYS REMAINING"
            urgency_bg = "#eff6ff"
            urgency_border = "#bfdbfe"
            urgency_color = "#1e40af"
            headline_text = f"Upcoming Due Date Notice for {school_name}"
            subject = f"Payment Reminder: Term Invoice {invoice.invoice_number} Due in 7 Days - {company_name}"
        elif days_remaining < 0:
            urgency_badge = f"OVERDUE PAYMENT NOTICE: {abs(days_remaining)} DAYS PAST DUE"
            urgency_bg = "#fef2f2"
            urgency_border = "#ef4444"
            urgency_color = "#7f1d1d"
            headline_text = f"Overdue Payment Notice for {school_name}"
            subject = f"OVERDUE NOTICE: Term Invoice {invoice.invoice_number} - {company_name}"
        else:
            urgency_badge = f"TERM INVOICE PAYMENT NOTICE: {days_remaining} DAYS REMAINING"
            urgency_bg = "#f8fafc"
            urgency_border = "#cbd5e1"
            urgency_color = "#334155"
            headline_text = f"Term Invoice Notification for {school_name}"
            subject = f"Term Invoice {invoice.invoice_number} - {company_name}"

        # HTML Email Template
        html_content = f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{subject}</title>
    <style>
        body {{
            margin: 0;
            padding: 0;
            background-color: #f1f5f9;
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;
            color: #1e293b;
            line-height: 1.5;
        }}
        .email-container {{
            max-width: 620px;
            margin: 24px auto;
            background: #ffffff;
            border-radius: 12px;
            overflow: hidden;
            box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.05), 0 2px 4px -2px rgba(0, 0, 0, 0.05);
            border: 1px solid #e2e8f0;
        }}
        .header {{
            background: #0f172a;
            padding: 24px 32px;
            color: #ffffff;
        }}
        .header h1 {{
            margin: 0 0 4px 0;
            font-size: 20px;
            font-weight: 700;
            letter-spacing: -0.02em;
        }}
        .header p {{
            margin: 0;
            font-size: 13px;
            color: #94a3b8;
        }}
        .body-content {{
            padding: 32px;
        }}
        .urgency-banner {{
            background-color: {urgency_bg};
            border: 1px solid {urgency_border};
            color: {urgency_color};
            font-size: 12px;
            font-weight: 700;
            letter-spacing: 0.05em;
            padding: 10px 16px;
            border-radius: 8px;
            text-transform: uppercase;
            margin-bottom: 24px;
            display: inline-block;
        }}
        .greeting {{
            font-size: 16px;
            font-weight: 600;
            margin-bottom: 12px;
            color: #0f172a;
        }}
        .details-box {{
            background: #f8fafc;
            border: 1px solid #e2e8f0;
            border-radius: 8px;
            padding: 20px;
            margin: 24px 0;
        }}
        .details-table {{
            width: 100%;
            border-collapse: collapse;
        }}
        .details-table td {{
            padding: 8px 0;
            font-size: 14px;
            border-bottom: 1px dashed #e2e8f0;
        }}
        .details-table tr:last-child td {{
            border-bottom: none;
        }}
        .details-table td.label {{
            color: #64748b;
            width: 45%;
        }}
        .details-table td.value {{
            font-weight: 600;
            color: #0f172a;
            text-align: right;
        }}
        .total-amount {{
            font-size: 18px !important;
            color: #059669 !important;
            font-weight: 800 !important;
        }}
        .bank-card {{
            background: #ecfdf5;
            border: 1px solid #a7f3d0;
            border-radius: 8px;
            padding: 20px;
            margin: 24px 0;
        }}
        .bank-card h3 {{
            margin: 0 0 12px 0;
            font-size: 14px;
            font-weight: 700;
            color: #065f46;
            text-transform: uppercase;
            letter-spacing: 0.05em;
        }}
        .bank-info-line {{
            font-size: 13px;
            color: #064e3b;
            margin-bottom: 6px;
        }}
        .bank-info-line strong {{
            color: #065f46;
        }}
        .btn-cta {{
            display: block;
            text-align: center;
            background: #0284c7;
            color: #ffffff !important;
            text-decoration: none;
            padding: 14px 24px;
            border-radius: 8px;
            font-weight: 700;
            font-size: 15px;
            margin: 28px 0 16px 0;
        }}
        .footer {{
            background: #f8fafc;
            border-top: 1px solid #e2e8f0;
            padding: 20px 32px;
            font-size: 12px;
            color: #64748b;
            text-align: center;
        }}
        .footer a {{
            color: #0284c7;
            text-decoration: none;
        }}
    </style>
</head>
<body>
    <div class="email-container">
        <div class="header">
            <h1>{company_name}</h1>
            {f'<p>{company_tagline}</p>' if company_tagline else ''}
        </div>
        <div class="body-content">
            <div class="urgency-banner">{urgency_badge}</div>
            
            <div class="greeting">Dear School Administrator &amp; Finance Office,</div>
            <p style="margin: 0 0 16px 0; font-size: 14px; color: #334155;">
                This is an automated reminder regarding the official academic term invoice issued to <strong>{school_name} ({school_code})</strong>. 
                Full pickup pass generation, gate verification, and guardian emergency authorization for your campus remain secured upon settlement of this invoice.
            </p>

            {f'<div style="background:#fffbeb; border:1px solid #fef08a; padding:12px; border-radius:6px; font-size:13px; color:#854d0e; margin-bottom:16px;"><strong>Note:</strong> {custom_note}</div>' if custom_note else ''}

            <div class="details-box">
                <table class="details-table">
                    <tr>
                        <td class="label">Invoice Number</td>
                        <td class="value font-monospace">{invoice.invoice_number}</td>
                    </tr>
                    <tr>
                        <td class="label">Academic Session &amp; Term</td>
                        <td class="value">{invoice.academic_session} &bull; {invoice.academic_term}</td>
                    </tr>
                    <tr>
                        <td class="label">Registered Active Students</td>
                        <td class="value">{invoice.student_count:,} children</td>
                    </tr>
                    <tr>
                        <td class="label">Term Rate Per Student</td>
                        <td class="value">₦{invoice.fee_per_student_naira:,.2f}</td>
                    </tr>
                    <tr>
                        <td class="label">Subtotal Amount</td>
                        <td class="value">{invoice.subtotal_naira_formatted}</td>
                    </tr>
                    <tr>
                        <td class="label">{invoice.vat_label}</td>
                        <td class="value">{invoice.vat_amount_naira_formatted}</td>
                    </tr>
                    <tr>
                        <td class="label">Total Amount Due</td>
                        <td class="value total-amount">{invoice.amount_naira_formatted}</td>
                    </tr>
                    <tr>
                        <td class="label">Payment Due Date</td>
                        <td class="value" style="color: {urgency_color};">{due_date_str}</td>
                    </tr>
                </table>
            </div>

            <div class="bank-card">
                <h3>Manual Bank Transfer Instructions</h3>
                <div class="bank-info-line"><strong>Bank Name:</strong> {effective_bank_name}</div>
                <div class="bank-info-line"><strong>Account Number:</strong> <span style="font-family: monospace; font-size: 15px; font-weight: 700;">{effective_account_number}</span></div>
                <div class="bank-info-line"><strong>Account Name:</strong> {effective_account_name}</div>
                <div class="bank-info-line" style="margin-top: 8px; font-size: 12px; color: #047857;">
                    <em>* Please quote your School Code (<strong>{school_code}</strong>) and Invoice Number (<strong>{invoice.invoice_number}</strong>) in the bank transfer narration for automated verification.</em>
                </div>
            </div>

            <a href="{portal_invoice_url}" class="btn-cta">View Official Invoice &amp; Submit Transfer Proof &rarr;</a>

            <p style="font-size: 13px; color: #64748b; margin: 16px 0 0 0; text-align: center;">
                After making the bank transfer, please log in to your portal and upload your payment receipt or transfer narration for instant reconciliation and school activation.
            </p>
        </div>

        <div class="footer">
            <p style="margin: 0 0 8px 0;">
                Need help or have billing inquiries? Reach out via WhatsApp: <a href="{whatsapp_link}">{support_phone}</a> &bull; Email: <a href="mailto:{support_email}">{support_email}</a>
            </p>
            <p style="margin: 0; color: #94a3b8;">
                &copy; {company_name}. Official institutional notification.
            </p>
        </div>
    </div>
</body>
</html>
"""

        # Plain Text Fallback
        header_line = f"{company_name} - {company_tagline}" if company_tagline else company_name
        text_content = f"""
{header_line}
------------------------------------------------------------
{urgency_badge}

Dear School Administrator & Finance Office ({school_name} - {school_code}),

This is an automated reminder regarding your term invoice {invoice.invoice_number}.
Payment is due on {due_date_str} ({days_remaining} day(s) remaining).

INVOICE DETAILS:
- Invoice Number: {invoice.invoice_number}
- Academic Session: {invoice.academic_session}
- Academic Term: {invoice.academic_term}
- Active Students: {invoice.student_count:,}
- Rate Per Student: ₦{invoice.fee_per_student_naira:,.2f}
- Subtotal Amount: {invoice.subtotal_naira_formatted}
- {invoice.vat_label}: {invoice.vat_amount_naira_formatted}
- Total Amount Due: {invoice.amount_naira_formatted}
- Due Date: {due_date_str}

BANK TRANSFER PAYMENT INSTRUCTIONS:
- Bank Name: {effective_bank_name}
- Account Number: {effective_account_number}
- Account Name: {effective_account_name}
- Narration / Reference: {school_code} - {invoice.invoice_number}

Submit your payment receipt or transfer reference online at:
{portal_invoice_url}

Customer Support:
WhatsApp: {support_phone} ({whatsapp_link})
Email: {support_email}
------------------------------------------------------------
"""

        return cls.send_email(
            to_emails=recipient_emails,
            subject=subject,
            html_content=html_content,
            text_content=text_content,
            from_email=support_email,
            from_name=company_name,
            metadata={
                "invoice_id": invoice.id,
                "invoice_number": invoice.invoice_number,
                "school_id": invoice.school_id,
                "days_remaining": days_remaining,
                "type": "due_date_reminder",
            }
        )
