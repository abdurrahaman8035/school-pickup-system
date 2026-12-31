"""Comprehensive tests for the ASGI-to-WSGI bridge and full FastAPI WSGI compatibility."""

from concurrent.futures import ThreadPoolExecutor
from http import HTTPStatus
import io
from socketserver import ThreadingMixIn
import threading
from typing import Any, Dict, List, Tuple
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server
from wsgiref.validate import validator

import httpx
import pytest

import wsgi
from app.main import app as fastapi_app, wsgi_app as main_wsgi_app
from app.wsgi import ASGIToWSGI, create_wsgi_app, get_wsgi_application


class _QuietHandler(WSGIRequestHandler):
    """Suppress verbose wsgiref request stderr logging during tests."""

    def log_message(self, format: str, *args: Any) -> None:
        return


class _ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


def _run_raw_wsgi(
    wsgi_callable: Any,
    *,
    method: str = "GET",
    path: str = "/",
    query_string: str = "",
    body: bytes = b"",
    headers: Dict[str, str] | None = None,
    extra_environ: Dict[str, Any] | None = None,
) -> Tuple[str, List[Tuple[str, str]], bytes]:
    """Invoke a WSGI callable directly using a compliant PEP 3333 environ."""
    environ: Dict[str, Any] = {
        "REQUEST_METHOD": method,
        "SCRIPT_NAME": "",
        "PATH_INFO": path,
        "QUERY_STRING": query_string,
        "SERVER_NAME": "testserver",
        "SERVER_PORT": "80",
        "SERVER_PROTOCOL": "HTTP/1.1",
        "wsgi.version": (1, 0),
        "wsgi.url_scheme": "http",
        "wsgi.input": io.BytesIO(body),
        "wsgi.errors": io.StringIO(),
        "wsgi.multithread": True,
        "wsgi.multiprocess": False,
        "wsgi.run_once": False,
    }
    if body or method in ("POST", "PUT", "PATCH"):
        environ["CONTENT_LENGTH"] = str(len(body))
    if headers:
        for k, v in headers.items():
            upper = k.upper().replace("-", "_")
            if upper == "CONTENT_TYPE":
                environ["CONTENT_TYPE"] = v
            elif upper == "CONTENT_LENGTH":
                environ["CONTENT_LENGTH"] = v
            else:
                environ[f"HTTP_{upper}"] = v
    if extra_environ:
        environ.update(extra_environ)

    captured: Dict[str, Any] = {}

    def start_response(status: str, response_headers: List[Tuple[str, str]], exc_info=None):
        if exc_info is not None:
            raise exc_info[1]
        captured["status"] = status
        captured["headers"] = response_headers

    result_iter = wsgi_callable(environ, start_response)
    try:
        chunks = list(result_iter)
    finally:
        if hasattr(result_iter, "close"):
            result_iter.close()
    return captured["status"], captured["headers"], b"".join(chunks)


def test_wsgi_bridge_unit_lifespan_streaming_cookies_and_headers():
    """Verify ASGIToWSGI runs lifespan, strips hop-by-hop headers, preserves cookies, and streams."""
    events: List[str] = []

    async def sample_asgi(scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                msg = await receive()
                if msg["type"] == "lifespan.startup":
                    events.append("startup")
                    await send({"type": "lifespan.startup.complete"})
                elif msg["type"] == "lifespan.shutdown":
                    events.append("shutdown")
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        elif scope["type"] == "http":
            received_body = bytearray()
            while True:
                msg = await receive()
                if msg["type"] == "http.request":
                    received_body.extend(msg.get("body", b""))
                    if not msg.get("more_body", False):
                        break
            await send({
                "type": "http.response.start",
                "status": 201,
                "headers": [
                    (b"content-type", b"text/plain; charset=utf-8"),
                    (b"connection", b"keep-alive"),
                    (b"transfer-encoding", b"chunked"),
                    (b"set-cookie", b"a=1; Path=/"),
                    (b"set-cookie", b"b=2; HttpOnly"),
                    (b"x-echo-root", scope["root_path"].encode("utf-8")),
                    (b"x-echo-query", scope["query_string"]),
                ],
            })
            await send({"type": "http.response.body", "body": b"part1:", "more_body": True})
            await send({"type": "http.response.body", "body": bytes(received_body), "more_body": False})

    bridge = create_wsgi_app(sample_asgi, run_lifespan=True, root_path="/school")
    validated = validator(bridge)
    try:
        status, headers, body = _run_raw_wsgi(
            validated,
            method="POST",
            path="/echo",
            query_string="foo=bar%20baz",
            body=b"hello-wsgi",
            headers={"Content-Type": "text/plain"},
            extra_environ={"SCRIPT_NAME": "/school"},
        )
        assert status == "201 Created"
        assert body == b"part1:hello-wsgi"

        lower_headers = [(k.lower(), v) for k, v in headers]
        assert ("connection", "keep-alive") not in lower_headers
        assert ("transfer-encoding", "chunked") not in lower_headers
        cookies = [v for k, v in lower_headers if k == "set-cookie"]
        assert cookies == ["a=1; Path=/", "b=2; HttpOnly"]
        assert dict(lower_headers)["x-echo-root"] == "/school"
        assert dict(lower_headers)["x-echo-query"] == "foo=bar%20baz"
        assert events == ["startup"]
    finally:
        bridge.shutdown()

    assert events == ["startup", "shutdown"]


def test_wsgi_bridge_early_close_signals_disconnect():
    """Verify closing the WSGI stream early signals http.disconnect to the ASGI handler."""
    disconnected = threading.Event()

    async def streaming_asgi(scope, receive, send):
        if scope["type"] == "lifespan":
            msg = await receive()
            if msg["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            msg = await receive()
            if msg["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
            return

        await send({
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"text/event-stream")],
        })
        await send({"type": "http.response.body", "body": b"data: chunk1\n\n", "more_body": True})
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                disconnected.set()
                break

    bridge = ASGIToWSGI(streaming_asgi, run_lifespan=True)
    try:
        captured: Dict[str, Any] = {}
        environ = {
            "REQUEST_METHOD": "GET",
            "SCRIPT_NAME": "",
            "PATH_INFO": "/stream",
            "QUERY_STRING": "",
            "SERVER_NAME": "testserver",
            "SERVER_PORT": "80",
            "SERVER_PROTOCOL": "HTTP/1.1",
            "wsgi.version": (1, 0),
            "wsgi.url_scheme": "http",
            "wsgi.input": io.BytesIO(b""),
            "wsgi.errors": io.StringIO(),
            "wsgi.multithread": True,
            "wsgi.multiprocess": False,
            "wsgi.run_once": False,
        }
        stream = bridge(environ, lambda s, h: captured.update({"status": s, "headers": h}))
        first_chunk = next(iter(stream))
        assert first_chunk == b"data: chunk1\n\n"
        stream.close()
        assert disconnected.wait(timeout=2.0)
    finally:
        bridge.shutdown()


def test_wsgi_entrypoints_and_fork_pid_recovery():
    """Verify root wsgi.py, app.main.wsgi_app, and app.wsgi helpers + PID reinit after fork simulation."""
    assert callable(wsgi.application)
    assert wsgi.app is wsgi.application
    assert callable(main_wsgi_app)
    factory_app = get_wsgi_application()
    assert isinstance(factory_app, ASGIToWSGI)

    bridge = create_wsgi_app(fastapi_app, run_lifespan=False)
    try:
        loop1 = bridge.ensure_started()
        # Simulate forked child worker having a new PID
        bridge._loop_pid = -99999
        loop2 = bridge.ensure_started()
        assert loop2 is not loop1
        assert not loop2.is_closed()
        if not loop1.is_closed():
            loop1.call_soon_threadsafe(loop1.stop)
    finally:
        bridge.shutdown()


def test_fastapi_pep3333_strict_validation_across_portals():
    """Run wsgiref.validate.validator across health, static assets, auth, SSE, and all portals."""
    assert wsgi.application is not None
    try:
        validated_app = validator(wsgi.application)
        with httpx.Client(transport=httpx.WSGITransport(app=validated_app), base_url="http://wsgi.local") as wclient:
            # 1. Health & static assets & PWA routes
            h = wclient.get("/api/health")
            assert h.status_code == 200
            assert h.json()["status"] == "healthy"

            static_resp = wclient.get("/static/manifest.json")
            assert static_resp.status_code == 200

            sw_resp = wclient.get("/sw.js")
            assert sw_resp.status_code == 200

            # 2. Query-parameter i18n language persistence + login page
            login_page = wclient.get("/auth/login?lang=fr")
            assert login_page.status_code == 200

            # 3. Super Admin endpoints under strict PEP 3333 validation
            sa_login = wclient.post(
                "/auth/login",
                json={"email": "superadmin@schoolpickup.local", "password": "Password123!"},
            )
            assert sa_login.status_code == 200
            assert wclient.get("/platform/dashboard").status_code == 200
            assert wclient.get("/platform/settings").status_code == 200
            assert wclient.get("/platform/invoices").status_code == 200

            # 4. School Admin endpoints
            adm_login = wclient.post(
                "/auth/login",
                json={"email": "admin@greenwood.edu.ng", "password": "Password123!"},
            )
            assert adm_login.status_code == 200
            assert wclient.get("/admin/dashboard").status_code == 200
            assert wclient.get("/admin/classes").status_code == 200
            assert wclient.get("/admin/invoices").status_code == 200

            # 5. Teacher / Staff + SSE Stream (verifies hop-by-hop Connection: keep-alive stripping!)
            staff_login = wclient.post(
                "/auth/login",
                json={"email": "teacher.ade@greenwood.edu.ng", "password": "Password123!"},
            )
            assert staff_login.status_code == 200
            assert wclient.get("/staff/api/live-alerts").status_code == 200
            sse_resp = wclient.get("/staff/api/live-alerts/stream?max_events=1")
            assert sse_resp.status_code == 200
            assert "text/event-stream" in sse_resp.headers.get("content-type", "")
            assert "event: alerts" in sse_resp.text

            # 6. Parent portal
            par_login = wclient.post(
                "/auth/login",
                json={"email": "funke.adeyemi@example.ng", "password": "Password123!"},
            )
            assert par_login.status_code == 200
            assert wclient.get("/parent/dashboard").status_code == 200
    finally:
        wsgi.application.shutdown()


def test_real_wsgiref_http_server_concurrent_and_sse():
    """Serve wsgi.application over a real TCP socket via ThreadingWSGIServer and verify full HTTP flows."""
    server = make_server(
        "127.0.0.1",
        0,
        wsgi.application,
        server_class=_ThreadingWSGIServer,
        handler_class=_QuietHandler,
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    try:
        # 1. Verify end-to-end authenticated workflow + SSE stream over real TCP HTTP socket
        with httpx.Client(base_url=base_url, timeout=15.0) as client:
            health = client.get("/api/health")
            assert health.status_code == 200
            assert health.json()["status"] == "healthy"

            # Login as School Admin over real WSGI TCP server
            login_resp = client.post(
                "/auth/login",
                json={"email": "admin@greenwood.edu.ng", "password": "Password123!"},
            )
            assert login_resp.status_code == 200

            dash = client.get("/admin/dashboard")
            assert dash.status_code == 200
            assert "Greenwood" in dash.text

            # Real SSE stream over live WSGI server
            with client.stream("GET", "/staff/api/live-alerts/stream?max_events=1") as stream_resp:
                assert stream_resp.status_code == 200
                body = "".join(stream_resp.iter_text())
                assert "event: alerts" in body

        # 2. Verify concurrent requests across WSGI worker threads succeed cleanly
        def _hit_health(_i: int) -> int:
            with httpx.Client(base_url=base_url, timeout=10.0) as c:
                r = c.get("/api/health")
                return r.status_code

        with ThreadPoolExecutor(max_workers=8) as pool:
            statuses = list(pool.map(_hit_health, range(16)))
        assert statuses == [HTTPStatus.OK] * 16
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)
        wsgi.application.shutdown()
