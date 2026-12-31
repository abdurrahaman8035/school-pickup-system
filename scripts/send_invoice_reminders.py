"""
CLI script to sweep and send automated term invoice due date reminders to school emails.
Dispatches reminders 7 and 3 days before invoice due dates.

Usage:
    python scripts/send_invoice_reminders.py
    python scripts/send_invoice_reminders.py --date 2026-11-10
    python scripts/send_invoice_reminders.py --dry-run
"""

import argparse
from datetime import date, datetime
import os
import sys

# Ensure project root is in sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from app.database import SessionLocal
from app.models.invoice import Invoice, InvoiceStatus
from app.services.invoice_service import InvoiceService


def main():
    parser = argparse.ArgumentParser(description="Send unpaid invoice due date reminders (7d & 3d before due date).")
    parser.add_argument("--date", type=str, help="Target reference date (YYYY-MM-DD), defaults to today.")
    parser.add_argument("--dry-run", action="store_true", help="Preview which invoices would receive reminders without sending.")
    parser.add_argument("--base-url", type=str, default="http://127.0.0.1:8000", help="Base web URL for links in email.")
    args = parser.parse_args()

    ref_date = date.today()
    if args.date:
        try:
            ref_date = datetime.strptime(args.date, "%Y-%m-%d").date()
        except ValueError:
            print(f"Error: Invalid date format '{args.date}'. Expected YYYY-MM-DD.")
            sys.exit(1)

    print("=" * 70)
    print("SafePik Academic Term Invoice Due Date Reminder Dispatcher")
    print(f"Reference Date: {ref_date.isoformat()} | Dry Run: {args.dry_run}")
    print("=" * 70)

    db = SessionLocal()
    try:
        if args.dry_run:
            pending = db.query(Invoice).filter(Invoice.status == InvoiceStatus.PENDING.value).all()
            print(f"Found {len(pending)} pending unpaid invoice(s). Checking due dates relative to {ref_date}...")
            to_send_7d = []
            to_send_3d = []

            for inv in pending:
                if not inv.due_date:
                    continue
                diff = (inv.due_date - ref_date).days
                school = inv.school
                recipients = InvoiceService.get_school_invoice_recipients(db, school) if school else []

                if diff == 7 and not inv.reminder_7d_sent_at:
                    to_send_7d.append((inv, school, recipients))
                elif diff == 3 and not inv.reminder_3d_sent_at:
                    to_send_3d.append((inv, school, recipients))

            print(f"\n[DRY RUN PREVIEW] 7-Day Reminders Eligible: {len(to_send_7d)}")
            for inv, s, recs in to_send_7d:
                print(f"  - {inv.invoice_number} | School: {s.name if s else 'N/A'} | Due: {inv.due_date} | Amount: {inv.amount_naira_formatted} | Recipients: {', '.join(recs)}")

            print(f"\n[DRY RUN PREVIEW] 3-Day Urgent Reminders Eligible: {len(to_send_3d)}")
            for inv, s, recs in to_send_3d:
                print(f"  - {inv.invoice_number} | School: {s.name if s else 'N/A'} | Due: {inv.due_date} | Amount: {inv.amount_naira_formatted} | Recipients: {', '.join(recs)}")

            print("\nDry run completed. No emails dispatched.")
        else:
            result = InvoiceService.send_due_date_reminders(
                db=db,
                target_date=ref_date,
                base_url=args.base_url
            )
            print(f"\nChecked {result['total_pending_checked']} pending invoice(s).")
            print(f"Total Reminders Sent: {result['total_sent']} (7-Day: {result['reminders_7d_sent']}, 3-Day: {result['reminders_3d_sent']})")

            for detail in result.get("details", []):
                print(f"  [SENT] {detail['reminder_type']} -> {detail['invoice_number']} ({detail['school_name']}) to {', '.join(detail['recipients'])}")

            print("\nReminder dispatch completed successfully.")
    finally:
        db.close()


if __name__ == "__main__":
    main()
