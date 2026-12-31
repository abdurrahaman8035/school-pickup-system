# SafePik — School Drop-Off & Pickup Management Platform

> **Every Child. Safely Accounted For.**

SafePik is a multi-tenant FastAPI SaaS platform for modern school arrival tracking, dynamic QR pass generation, authorized guardian verification, classroom dispatch alerts, subscription billing, and immutable security auditing.

---

## Table of Contents

1. [Core Gate Workflow](#1-core-gate-workflow)
2. [Features by Role & Module](#2-features-by-role--module)
3. [Technical Stack & Project Structure](#3-technical-stack--project-structure)
4. [Security, Isolation & Performance](#4-security-isolation--performance)
5. [Synthetic Demo Seed Accounts](#5-synthetic-demo-seed-accounts)
6. [Local Development Setup (Windows PowerShell)](#6-local-development-setup-windows-powershell)
7. [Automated Test Suite](#7-automated-test-suite)
8. [Configuration & Environment Variables](#8-configuration--environment-variables)
9. [Production Deployment (Docker & PostgreSQL)](#9-production-deployment-docker--postgresql)

---

## 1. Core Gate Workflow

The parent or authorized guardian's smartphone is the primary verification credential—no physical student badges or printed pickup cards are required.

```text
+-----------------------------------------------------------------------------------+
| 1. PARENT / GUARDIAN PORTAL                                                       |
|    User signs in (Password or WebAuthn Biometric Passkey) -> Selects one or more  |
|    linked children (siblings supported in one pass) -> Chooses DROP-OFF or        |
|    PICKUP -> App renders a short-lived, high-contrast dynamic QR code + timer     |
|    (with Screen Wake Lock & automatic status polling).                            |
+-----------------------------------------------------------------------------------+
                                          |
                                          v
+-----------------------------------------------------------------------------------+
| 2. GATE CAMERA SCANNER OR MANUAL FALLBACK                                         |
|    Gate staff opens the Drop-Off or Pick-Up scanner -> Captures QR token ->       |
|    Backend validates tenant ownership, purpose, single-use status, and expiry.    |
+-----------------------------------------------------------------------------------+
                                          |
                                          v
+-----------------------------------------------------------------------------------+
| 3. VERIFICATION & CLASSROOM DISPATCH                                              |
|    - DROP-OFF: Staff confirms arrival -> Child status moves to ON_CAMPUS.         |
|    - PICK-UP: Generates a real-time GateAlert pushed to Classroom Alerts &        |
|      Class Teacher Dashboards; staff visually verifies collector's photo and      |
|      relationship before confirming physical child release.                       |
+-----------------------------------------------------------------------------------+
                                          |
                                          v
+-----------------------------------------------------------------------------------+
| 4. ATOMIC COMMIT, LIVE REDIRECT & AUDIT TRAIL                                     |
|    - Arrival record transitions to PICKED_UP and GateAlert marks RELEASED.        |
|    - QR pass is consumed (USED); parent screen auto-transitions to confirmation.  |
|    - Immutable AuditLog records actor, school tenant, timestamp, and client IP.   |
+-----------------------------------------------------------------------------------+
```

---

## 2. Features by Role & Module

### Platform Super Administrator (`/platform/...`)
- **Platform Analytics & Audit Oversight (`/platform/dashboard`)**: Global school, student, staff, guardian, arrival, pickup, revenue, and subscription metrics alongside cross-tenant audit logs.
- **School Registry & Lifecycle Management (`/platform/schools`)**: Create, edit, activate, or suspend schools; update school greetings and branding/logos; inspect per-school profiles (`/platform/schools/{school_id}`) with complete payment & invoice history and inline payment activation/reversal controls.
- **Financial Statement Generator (`/platform/schools/{school_id}/statement`)**: Generate itemized school invoice and payment statements for custom date ranges.
- **Academic Term Invoices Ledger (`/platform/invoices`)**: Live search-as-you-type ledger with single or batch term/session invoice generation, payment **Activate / Reverse / Toggle** controls, invoice cancellation, and automated or on-demand due-date email reminders (7 days and 3 days prior via UI or `scripts/send_invoice_reminders.py`).
- **Subscription Plans & Payments (`/platform/plans`, `/platform/payments`)**: Configure plans and verify Paystack or manual bank transfer payments.
- **Subscription Enforcement (`/platform/schools/auto-suspend-check`)**: Manual sweep and automatic check (including during login and session validation) that suspends schools whose subscription period has ended.
- **Platform Settings & SMTP (`/platform/settings`)**: Manage corporate bank transfer instructions, customizable invoice headers/terms/footer branding, broadcast announcements, live/default USD–NGN FX settings, and SMTP email configuration with test email delivery.

### School Administrator (`/admin/...`)
- **School Dashboard (`/admin/dashboard`)**: Live attendance KPIs, enrolled/active student counts, guardian/staff/class metrics, USD/NGN term vs. full-session pricing calculator, and academic term schedule configuration (`/admin/term/update`).
- **Billing, Paystack & Bank Transfers (`/admin/invoices`)**: View term invoices, pay online via Paystack (`/admin/subscription/paystack/initialize`, plus test mock mode), or upload manual bank transfer references and payment receipts.
- **Student Registry & Bulk Class Migration (`/admin/students`)**: Full student CRUD, profile photo uploads, CSV export, downloadable CSV import template, bulk CSV import, and multi-student **Class Migration** (`/admin/students/migrate-class`).
- **Classes & Sections (`/admin/classes`)**: Organize `ClassGroup` and section hierarchies, assign classes to sections, and inspect per-class rosters (`/admin/classes/{class_id}`).
- **Guardian Management & Requests (`/admin/guardians`, `/admin/guardians/requests`)**: Manage parent/guardian profiles and photos, link/unlink children, toggle `can_pickup` authorization, and approve or reject parent-submitted guardian addition requests.
- **Staff & Permissions (`/admin/staff`)**: Create and manage staff accounts and photos, toggle active status, assign staff to classes, configure granular capabilities (`can_scan_qr`, `can_manual_release`, `can_approve_emergency`), and import/export staff via CSV.
- **Attendance & Pickup Reports (`/admin/reports/attendance`, `/admin/reports/pickups`)**: Filterable daily/date-range attendance and verified pickup logs with formula-safe CSV downloads.
- **Automatic Subscription Restriction State**: When a school's subscription period ends, registering new students, adding staff, and gate drop-off/pickup operations are restricted with a compact banner linking directly to `/admin/invoices`.

### School Staff, Gate Operators & Class Teachers (`/staff/...`)
- **Dedicated Gate Scanners (`/staff/scanner/dropoff`, `/staff/scanner/pickup`)**: Mobile-friendly camera QR scanning backed by `POST /api/scanner/validate` and atomic confirmation endpoints.
- **Manual Fallback & Emergency Override (`/staff/manual-entry`)**: Authorized staff fallback for flat phone batteries or damaged screens, plus audited emergency override releases.
- **Real-Time Classroom Alerts (`/staff/classroom-alerts`)**: Live alert feed for gate arrivals showing student photo, collector photo/relationship, wait time, and 1-click **Send Child to Gate Now** dispatch (`/staff/api/alerts/{alert_id}/dispatch`).
- **Class Teacher Dashboard (`/staff/teacher-dashboard`)**: Class-scoped view of today's pupils (`Present/In-Class`, `Picked Up`, `Not Arrived`), pickup alerts, authorized guardian contacts, and class attendance CSV export (`/staff/teacher-dashboard/export`).

### Parent & Guardian Portal (`/parent/...`)
- **Live Child Status Dashboard (`/parent/dashboard`, `/parent/children/{student_id}`)**: View only linked children with real-time `NOT_ARRIVED`, `ON_CAMPUS`, and `PICKED_UP` indicators.
- **Single & Multi-Child Dynamic QR Passes (`/parent/qr/generate`)**: Generate a bundled QR pass for one or multiple siblings, monitor countdown validity, keep the screen awake (Wake Lock API), and auto-redirect upon gate scan (`/parent/qr/{pass_id}/status`, `/parent/qr/{pass_id}/success`).
- **Authorized Guardian Self-Service (`/parent/guardians`)**: Submit new authorized guardian requests with photo upload or link existing approved guardians across children.
- **History & Preferences (`/parent/history`, `/parent/settings`)**: Browse chronological gate arrival/pickup logs and update notification preferences.

### Authentication, Account, i18n & PWA
- **Standard & School-Scoped Login (`/auth/login`, `/auth/login/{school_code}`)**: Email/password sign-in with brute-force attempt locking and automatic school subscription-period validation.
- **Biometric Passkey Support (`/auth/biometric/...`)**: Register WebAuthn device credentials and sign in passwordlessly.
- **Account Self-Service (`/account`)**: Any authenticated user can update profile details, profile photo, and password (`/account/profile`, `/account/password`).
- **Multi-Lingual Internationalization (`en`, `fr`, `ar`)**: Switch between **English** (LTR), **French** (LTR), and **Arabic** (RTL with `Cairo` typography) via `/i18n/set-language` and `/api/i18n/translations`.
- **Progressive Web App (PWA)**: Installable web manifest (`/manifest.json`), service worker (`/sw.js`), and offline fallback page (`/offline`).

---

## 3. Technical Stack & Project Structure

- **Backend**: FastAPI (`0.115.8`), Uvicorn (`0.34.0`), Starlette threadpool concurrency
- **ORM & Database**: SQLAlchemy `2.0.38` (SQLite with WAL mode for local dev; PostgreSQL `psycopg2` supported in production)
- **Templating & Frontend**: Jinja2 (`3.1.5`), Bootstrap 5, HTML5 Camera QR scanning, vanilla JS
- **Security**: `argon2-cffi` (Argon2id), `itsdangerous` signed session cookies, `segno` QR generation, WebAuthn (`biometric.py`), `httpx`
- **Testing**: `pytest` (`8.3.4`), FastAPI `TestClient`

```text
SCHOOL PICKUP/
├── app/
│   ├── main.py                  # FastAPI app, lifespan, security headers, exception handlers
│   ├── config.py                # Pydantic Settings (.env / environment loading)
│   ├── database.py              # Engine pooling, SQLite PRAGMAs, 21 composite indexes
│   ├── dependencies.py          # Session auth, role guards, tenant isolation
│   ├── i18n.py                  # English / French / Arabic translation dictionaries
│   ├── templating.py            # Shared Jinja2 environment, filters & timezone helpers
│   ├── timezone.py              # Africa/Lagos timezone utilities
│   ├── models/                  # SQLAlchemy ORM models (School, User, Student, QRPass, Arrival,
│   │                            # Pickup, GateAlert, GuardianRequest, Biometric, Invoice, Subscription, AuditLog)
│   ├── routes/                  # Route modules (auth, account, admin, platform, staff, parent,
│   │                            # api_scanner, i18n_routes, pwa_routes)
│   ├── schemas/                 # Pydantic request/response schemas
│   ├── security/                # hashing.py, session.py, biometric.py, validators.py
│   ├── services/                # Business logic (auth, arrival, pickup, qr, student, guardian,
│   │                            # staff, parent, platform, invoice, paystack, exchange_rate, email, reporting, subscription)
│   ├── static/                  # CSS, cached i18n JS bundle, uploaded logos/photos/receipts, PWA assets
│   └── templates/               # Role-scoped Jinja2 HTML views (admin, platform, staff, parent, auth, errors)
├── scripts/
│   ├── seed_data.py             # Synthetic multi-school database initializer
│   ├── migrate_plans.py         # Subscription plan migration helper
│   ├── send_invoice_reminders.py# CLI / cron runner for due-date invoice reminders
│   └── verify_server.py         # Smoke check utility
├── tests/                       # 39+ automated test modules covering security, workflows, billing & concurrency
├── Dockerfile                   # Multi-stage non-root container image
├── docker-compose.yml           # Web + PostgreSQL 16 service definition
└── requirements.txt
```

---

## 4. Security, Isolation & Performance

- **Argon2id Password Hashing + Concurrency Semaphore**: Passwords use Argon2id, bounded by `_ARGON2_SEMAPHORE` (`threading.BoundedSemaphore`) in `app/security/hashing.py` to prevent memory/CPU spikes under concurrent school login bursts.
- **Opaque Hashed QR Tokens & Single Active Pass Rule**: Passes encode 256-bit random tokens; only SHA-256 hashes (`token_hash`) are stored. Issuing a new pass revokes prior active passes for the targeted students.
- **Double Verification Child Release**: Scanning a QR code alone never checks out a child—gate staff must confirm visual match against authorized guardian photo records.
- **Strict Multi-Tenant Isolation**: Server-side session `school_id` boundaries prevent cross-school reads/mutations (`HTTP 403`).
- **CSV Formula Injection Protection (CWE-1236)**: Attendance, pickup, student, and staff CSV exports sanitize cells starting with `=`, `+`, `-`, `@`, `\t`, or `\r`.
- **Browser Security Headers**: Sets `X-Content-Type-Options: nosniff`, `X-Frame-Options`, `Referrer-Policy`, and `Permissions-Policy: camera=(self)` while using a middleware fast-path (`is_api_fastpath`) for `/api/`, `/staff/api/`, `/parent/qr/*/status`, and PWA assets.
- **Multi-School Concurrency & Query Optimization**:
  - Sync FastAPI endpoints run on an expanded AnyIO worker threadpool (`100` tokens), and heavy synchronous operations (Argon2 hashing, CSV imports, SMTP email sweeps) inside `async def` handlers are offloaded via `run_in_threadpool`.
  - Per-request authentication skips unnecessary `Student`/`User` `COUNT(*)` capacity queries (`check_capacity=False`).
  - Batched SQL queries, `joinedload`/`selectinload` eager loading, 21 composite indexes (`ensure_performance_indexes`), SQLite WAL + `mmap_size` + `busy_timeout`, single-flight USD/NGN FX refresh, and 2s TTL + `mtime` platform settings caching eliminate N+1 bottlenecks and lock contention.
  - Classroom alerts, teacher dashboard, and parent QR display templates pause polling when `document.hidden` is true, skip duplicate DOM re-renders, and refresh immediately on `visibilitychange`.

---

## 5. Synthetic Demo Seed Accounts

Running `scripts/seed_data.py` populates two isolated Nigerian schools plus a Platform Super Admin.

Default password for **all** demo accounts: **`Password123!`**

| Scope / School | Role | Full Name | Email |
|---|---|---|---|
| **Platform** | Super Admin | Platform SuperAdmin | `superadmin@schoolpickup.local` |
| **Greenwood Academy, Lagos** (`GWA-LAGOS`) | School Admin | Folashade Alabi | `admin@greenwood.edu.ng` |
| **Greenwood Academy, Lagos** (`GWA-LAGOS`) | Staff (Teacher) | Adeola Ogunleye | `teacher.ade@greenwood.edu.ng` |
| **Greenwood Academy, Lagos** (`GWA-LAGOS`) | Staff (Security) | Ibrahim Yusuf | `security.ibrahim@greenwood.edu.ng` |
| **Greenwood Academy, Lagos** (`GWA-LAGOS`) | Parent (2 children) | Funke Adeyemi | `funke.adeyemi@example.ng` |
| **Greenwood Academy, Lagos** (`GWA-LAGOS`) | Parent (1 child) | Babatunde Bakare | `babatunde.bakare@example.ng` |
| **Greenwood Academy, Lagos** (`GWA-LAGOS`) | Authorized Driver | Musa Danjuma | `musa.driver@example.ng` |
| **Starlight Prep, Abuja** (`SPS-ABUJA`) | School Admin | Zainab Mohammed | `admin@starlight.edu.ng` |
| **Starlight Prep, Abuja** (`SPS-ABUJA`) | Staff | Chinedu Eze | `staff.chinedu@starlight.edu.ng` |
| **Starlight Prep, Abuja** (`SPS-ABUJA`) | Parent (1 child) | Aisha Bello | `aisha.bello@example.ng` |

---

## 6. Local Development Setup (Windows PowerShell)

### 1. Open Workspace & Create Virtual Environment
```powershell
Set-Location "C:\Users\owner\Desktop\SCHOOL PICKUP"

python -m venv .venv
.\.venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
pip install -r requirements.txt
```

### 2. Configure Environment Variables
```powershell
Copy-Item .env.example .env
```

### 3. Seed Demo Data
```powershell
# Initial seed (use --reset to drop, recreate schema + indexes, and re-seed)
.\.venv\Scripts\python.exe scripts/seed_data.py
```

### 4. Start the Development Server
```powershell
.\.venv\Scripts\uvicorn.exe app.main:app --reload --host 127.0.0.1 --port 8000
```

- **Home**: [http://127.0.0.1:8000](http://127.0.0.1:8000)
- **Sign In**: [http://127.0.0.1:8000/auth/login](http://127.0.0.1:8000/auth/login)
- **Swagger / OpenAPI Docs**: [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)
- **Health Check**: [http://127.0.0.1:8000/api/health](http://127.0.0.1:8000/api/health)

---

## 7. Automated Test Suite

Tests run against an isolated temporary `test_school_pickup.db` and `test_platform_settings.json` configured in [tests/conftest.py](tests/conftest.py), leaving live data untouched.

```powershell
# Run full suite (290+ tests across 39 test modules)
.\.venv\Scripts\python.exe -m pytest -q

# Run performance, N+1, and multi-school concurrency tests only
.\.venv\Scripts\python.exe -m pytest tests/test_performance_optimizations.py -v
```

---

## 8. Configuration & Environment Variables

See `.env.example` for the full list of variables managed by `app/config.py`:

- **Core**: `APP_NAME`, `APP_TAGLINE`, `APP_VERSION`, `ENVIRONMENT`, `DEBUG`, `SECRET_KEY`, `DEFAULT_TIMEZONE` (`Africa/Lagos`)
- **Database**: `DATABASE_URL` (`sqlite:///./school_pickup.db` for local dev; `postgresql+psycopg2://...` for production)
- **Security & Session**: `ALLOWED_HOSTS`, `CORS_ORIGINS`, `SESSION_COOKIE_NAME`, `SESSION_MAX_AGE_SECONDS`, `SESSION_SECURE_COOKIE`, `QR_EXPIRATION_SECONDS`
- **Billing & FX**: `PAYSTACK_SECRET_KEY`, `PAYSTACK_PUBLIC_KEY`, `PAYSTACK_MOCK_MODE`, `DEFAULT_USD_NGN_RATE`, `EXCHANGE_RATE_API_URL`
- **Email / SMTP**: `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_USE_TLS`, `SMTP_USE_SSL`, `EMAIL_SENDER_NAME`, `EMAIL_SENDER_ADDRESS`
- **Support**: `SUPPORT_WHATSAPP`, `SUPPORT_WHATSAPP_LINK`

---

## 9. Production Deployment (Docker & PostgreSQL)

The repository includes a multi-stage `Dockerfile` (running as non-root `appuser` with container healthcheck) and `docker-compose.yml` (FastAPI web container + PostgreSQL 16):

```bash
# Build and launch web application + PostgreSQL 16
docker compose up -d --build

# Seed initial platform data & schema indexes (optional)
docker compose exec web python scripts/seed_data.py
```

For production environments:
1. Replace `SECRET_KEY` with a strong randomly generated secret (32+ chars).
2. Restrict `CORS_ORIGINS` and `ALLOWED_HOSTS` to your production domains.
3. Set `SESSION_SECURE_COOKIE=true` behind HTTPS/TLS.
4. Schedule `scripts/send_invoice_reminders.py` via cron or worker scheduler for automated due-date reminder emails.
# school-pickup-system