"""Verify application startup and live HTTP response over TCP/IP."""

import json
import subprocess
import sys
import time
import urllib.request
import urllib.error


def verify_live_server():
    server_process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True
    )
    url = "http://127.0.0.1:8000/api/health"
    max_retries = 15
    response_data = None

    try:
        for attempt in range(max_retries):
            time.sleep(0.5)
            try:
                with urllib.request.urlopen(url, timeout=2) as response:
                    if response.status == 200:
                        raw_body = response.read().decode("utf-8")
                        response_data = {
                            "status_code": response.status,
                            "headers": dict(response.headers),
                            "body": json.loads(raw_body)
                        }
                        break
            except (urllib.error.URLError, ConnectionRefusedError, TimeoutError, OSError):
                continue

        if not response_data:
            print("ERROR: Server failed to respond within timeout.")
            return False

        print("=== LIVE SERVER VERIFICATION SUCCESS ===")
        print(f"Status Code: {response_data['status_code']}")
        print(f"Body: {json.dumps(response_data['body'], indent=2)}")
        print(f"X-Frame-Options: {response_data['headers'].get('x-frame-options')}")
        print(f"X-Content-Type-Options: {response_data['headers'].get('x-content-type-options')}")
        print(f"Permissions-Policy: {response_data['headers'].get('permissions-policy')}")
        return True

    finally:
        server_process.terminate()
        try:
            server_process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            server_process.kill()


if __name__ == "__main__":
    success = verify_live_server()
    sys.exit(0 if success else 1)
