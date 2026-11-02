# SchoolPass (School Drop-Off & Pickup Management)

A complete, functional, multi-tenant platform for modern school arrival and departure management. Featuring parent-phone dynamic QR generation, mobile camera scanning, authorized guardian verification, double-step child release, real-time campus attendance tracking, immutable audit trails, and strict school tenant isolation.

---

## 1. System Architecture & Core Workflow

The parent’s smartphone is the primary source of verification. No printed cards or physical student badges are required.

```
+-----------------------------------------------------------------------------------+
| 1. PARENT SMARTPHONE                                                              |
|    Parent logs into Parent Portal -> Selects Child -> Selects Purpose             |
|    (Drop-Off or Pick-Up) -> App displays short-lived, high-contrast dynamic QR.   |
|    (Screen Wake Lock API keeps display awake while waiting at gate).              |
+-----------------------------------------------------------------------------------+
                                      |
                                      v
+-----------------------------------------------------------------------------------+
| 2. SCHOOL GATE CAMERA SCANNER                                                     |
|    Gate staff opens web scanner (Drop-Off or Pickup mode).                         |
|    Camera captures QR pass -> Backend validates tenant, purpose, and expiry.      |
+-----------------------------------------------------------------------------------+
                                      |
                                      v
+-----------------------------------------------------------------------------------+
| 3. VERIFICATION & CHILD RELEASE                                                   |
|    - DROP-OFF: 1-tap confirmation marks student ON_CAMPUS (duplicate prevented).  |
|    - PICK-UP: Staff visually inspects collector against authorized guardian photo |
|      and relationship data. Explicit staff click confirms child release.          |
+-----------------------------------------------------------------------------------+
                                      |
                                      v
+-----------------------------------------------------------------------------------+
| 4. ATOMIC DATABASE COMMIT & AUDIT                                                 |
|    - Arrival session completed to PICKED_UP.                                      |
|    - QR pass consumed (marked USED).                                              |
|    - Immutable event written to AuditLog (with staff identity & IP address).     |
|    - Parent phone display instantly updates: "Pickup Confirmed!".                 |
+-----------------------------------------------------------------------------------+
```

---

## 2. Multi-Tenant Role Hierarchy

1. **Platform Super Administrator** (`SUPER_ADMIN`):
   - Global SchoolPass oversight, subscription management, and cross-school analytics.
   - Private student records remain tenant-isolated.
2. **School Administrator** (`SCHOOL_ADMIN`):
   - School dashboard, class groups, student registry, guardian linking.
   - Staff account management (create, activate, deactivate).
   - Date-range attendance reports, verified pickup audits, and CSV exports.
   - Emergency pickup overrides and security audit log explorer.
3. **School Staff / Gate Operator** (`STAFF`):
   - Mobile-first gate operations dashboard.
   - Live Drop-Off scanner (`/staff/scanner/dropoff`) & Pick-Up scanner (`/staff/scanner/pickup`).
   - Manual arrival and pickup fallback interfaces for flat battery / cracked screen situations.
4. **Parent or Guardian** (`PARENT`):
   - Mobile-first Parent Portal (`/parent/dashboard`).
   - View only explicitly linked children.
   - Real-time attendance indicators (`NOT_ARRIVED`, `ON_CAMPUS`, `PICKED_UP`).
   - 1-tap Drop-Off and Pick-Up QR pass generation with live countdown and Wake Lock.

---

## 3. Synthetic Demo Seed Accounts

Default password for all demo accounts: **`Password123!`**

| School | Role | Full Name | Email | Default Password |
|---|---|---|---|---|
| **Platform** | Super Admin | Chukwudi Okafor | `superadmin@schoolpass.ng` | `Password123!` |
| **Greenwood Academy (Lagos)** | School Admin | Folashade Alabi | `admin@greenwood.edu.ng` | `Password123!` |
| **Greenwood Academy (Lagos)** | Staff | Adebayo Ogundipe | `teacher.ade@greenwood.edu.ng` | `Password123!` |
| **Greenwood Academy (Lagos)** | Parent | Funke Adeyemi (Mother of Chioma & Femi) | `funke.adeyemi@example.ng` | `Password123!` |
| **Greenwood Academy (Lagos)** | Parent | Babatunde Bakare (Father of Tunde) | `babatunde.bakare@example.ng` | `Password123!` |
| **Greenwood Academy (Lagos)** | Driver | Musa Danjuma (Designated Driver) | `musa.driver@example.ng` | `Password123!` |
| **Starlight Prep (Abuja)** | School Admin | Zainab Mohammed | `admin@starlight.edu.ng` | `Password123!` |
| **Starlight Prep (Abuja)** | Staff | Chinedu Eze | `staff.chinedu@starlight.edu.ng` | `Password123!` |
| **Starlight Prep (Abuja)** | Parent | Aisha Bello (Mother of Amina) | `aisha.bello@example.ng` | `Password123!` |

---

## 4. Local Development Setup (Windows PowerShell)

### Step 1: Clone & Open the Workspace
```powershell
Set-Location "C:\Users\owner\Desktop\SCHOOL PICKUP"
```

### Step 2: Virtual Environment Setup
```powershell
# Create virtual environment
python -m venv .venv

# Activate virtual environment
.\.venv\Scripts\Activate.ps1

# Upgrade pip and install all dependencies
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### Step 3: Configure Environment Variables
Copy `.env.example` to `.env` (pre-configured for local SQLite development):
```powershell
Copy-Item .env.example .env
```

### Step 4: Seed Database with Synthetic Nigerian School Data
```powershell
.\.venv\Scripts\python scripts/seed_data.py
```

### Step 5: Execute Full Automated Test Suite
Run the comprehensive 60+ test suite:
```powershell
.\.venv\Scripts\python -m pytest tests/ -v
```

### Step 6: Start the Development Server
```powershell
.\.venv\Scripts\uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

- **Application Home**: [http://127.0.0.1:8000](http://127.0.0.1:8000)
- **Sign In**: [http://127.0.0.1:8000/auth/login](http://127.0.0.1:8000/auth/login)
- **Interactive API Docs (Swagger)**: [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)
- **Health Check Endpoint**: [http://127.0.0.1:8000/api/health](http://127.0.0.1:8000/api/health)

---

## 5. Security & Cryptographic Safeguards

- **Argon2id Hashing**: All passwords hashed using the Argon2id algorithm (RFC 9106) with memory-hard parameters.
- **Opaque Token Hashing**: QR codes contain 256-bit cryptographically secure random tokens. Raw tokens are **never** stored in plain text; only SHA-256 hashes are persisted.
- **Double Verification**: A QR code scan alone **never** releases a child. The physical guardian must be visually verified against authorized records before staff can confirm release.
- **Single Active Pass Rule**: Generating a new pass for a child automatically revokes any previous active pass for that child.
- **Strict School Tenant Isolation**: All queries enforce tenant boundaries via server-side session identity. Cross-school access attempts trigger HTTP 403 Forbidden.
- **Spreadsheet Formula Injection Escaping**: All CSV export functions sanitize user text beginning with `=`, `+`, `-`, `@`, `\t`, or `\r` (CWE-1236).
- **Permissions-Policy**: Explicit `camera=(self)` header ensures browser camera access operates smoothly while blocking unauthorized external iframes.
- **Immutable Audit Logging**: Every login, arrival, pickup, override, and permission revocation is permanently written to `audit_logs`.

---

## 6. Production Deployment (Docker & PostgreSQL)

The application includes a production-ready, multi-stage `Dockerfile` and `docker-compose.yml`:

```bash
# Build and start web application and PostgreSQL 16 database
docker compose up -d --build

# Run database migrations in container
docker compose exec web alembic upgrade head

# Seed initial platform data (optional)
docker compose exec web python scripts/seed_data.py
```
