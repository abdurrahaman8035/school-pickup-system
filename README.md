# School Drop-Off and Pickup Management SaaS

A secure, multi-tenant School Drop-Off and Pickup Management SaaS platform with parent-phone QR codes, camera-based scanning, attendance tracking, role-based access control, and comprehensive audit logging.

---

## Key Security Architecture

1. **Parent-Phone QR Codes**: The parent or authorized guardian signs in on their smartphone and generates a purpose-specific, short-lived QR code.
2. **Double Verification on Release**: A QR scan alone does **never** release a child. Staff verify the student and collector's physical identity before committing the pickup transaction.
3. **Tenant Isolation**: School data is strictly isolated on every query using server-side session identity.
4. **Opaque Tokens**: QR payloads contain only high-entropy random cryptographic tokens (hashed in the database). No private student or guardian data is encoded in the QR.

---

## Local Development Setup (Windows PowerShell)

### 1. Prerequisites
- Windows 10/11
- Python 3.12+
- Git

### 2. Environment Setup

```powershell
# Navigate to project directory
Set-Location "C:\Users\owner\Desktop\SCHOOL PICKUP"

# Create virtual environment (if not already created)
python -m venv .venv

# Activate virtual environment
.venv\Scripts\Activate.ps1

# Upgrade pip and install dependencies
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### 3. Environment Variables
Copy `.env.example` to `.env` (already done for local development):
```powershell
Copy-Item .env.example .env
```

### 4. Running Automated Tests
```powershell
.\.venv\Scripts\pytest tests/ -v
```

### 5. Starting the Development Server
```powershell
.\.venv\Scripts\uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```
- Interactive API Docs: [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)
- Health Check: [http://127.0.0.1:8000/api/health](http://127.0.0.1:8000/api/health)
