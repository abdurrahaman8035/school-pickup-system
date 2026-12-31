"""Pure-Python ASGI 3.0 to PEP 3333 WSGI bridge for hosting FastAPI on WSGI servers."""

import asyncio
import atexit
from http import HTTPStatus
import os
import queue
import sys
import threading
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote, unquote
import weakref


# RFC 7230 Section 6.1 / PEP 3333 hop-by-hop headers forbidden from WSGI start_response
_HOP_BY_HOP_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
})

_BODY_DONE = object()


class _EndOfStream(Exception):
    """Sentinel indicating response completion or client disconnect."""


def _format_http_status(status_code: int) -> str:
    """Return a PEP 3333 HTTP status string such as '200 OK'."""
    try:
        phrase = HTTPStatus(status_code).phrase
    except ValueError:
        phrase = "Unknown"
    return f"{status_code} {phrase}"


def _filter_and_decode_headers(
    raw_headers: Iterable[Tuple[bytes, bytes]],
) -> List[Tuple[str, str]]:
    """Decode ASGI byte headers to latin-1 strings while stripping hop-by-hop headers."""
    result: List[Tuple[str, str]] = []
    for name_bytes, value_bytes in raw_headers:
        name = name_bytes.decode("latin-1")
        if name.lower() in _HOP_BY_HOP_HEADERS:
            continue
        result.append((name, value_bytes.decode("latin-1")))
    return result


def _parse_server_tuple(environ: Dict[str, Any], scheme: str) -> Optional[Tuple[str, Optional[int]]]:
    """Extract (server_name, server_port) from WSGI environ."""
    server_name = environ.get("SERVER_NAME")
    if not server_name:
        return None
    raw_port = environ.get("SERVER_PORT")
    try:
        port: Optional[int] = int(raw_port) if raw_port else (443 if scheme == "https" else 80)
    except (TypeError, ValueError):
        port = None
    return (str(server_name), port)


def _parse_client_tuple(environ: Dict[str, Any]) -> Optional[Tuple[str, int]]:
    """Extract (remote_addr, remote_port) from WSGI environ."""
    remote_addr = environ.get("REMOTE_ADDR")
    if not remote_addr:
        return None
    raw_port = environ.get("REMOTE_PORT")
    try:
        port = int(raw_port) if raw_port else 0
    except (TypeError, ValueError):
        port = 0
    return (str(remote_addr), port)


def _extract_request_headers(environ: Dict[str, Any]) -> List[Tuple[bytes, bytes]]:
    """Convert WSGI HTTP_* / CONTENT_* environ entries to ASGI header byte pairs."""
    headers: List[Tuple[bytes, bytes]] = []
    content_type = environ.get("CONTENT_TYPE")
    if content_type:
        headers.append((b"content-type", str(content_type).encode("latin-1")))

    content_length = environ.get("CONTENT_LENGTH")
    if content_length not in (None, ""):
        headers.append((b"content-length", str(content_length).encode("latin-1")))

    for key, value in environ.items():
        if key.startswith("HTTP_") and value is not None:
            header_name = key[5:].replace("_", "-").lower().encode("latin-1")
            headers.append((header_name, str(value).encode("latin-1")))
    return headers


def _build_asgi_scope(environ: Dict[str, Any], root_path_override: str = "") -> Dict[str, Any]:
    """Translate a PEP 3333 WSGI environ dictionary into an ASGI 3.0 HTTP connection scope."""
    scheme = str(environ.get("wsgi.url_scheme") or "http")
    method = str(environ.get("REQUEST_METHOD") or "GET").upper()

    protocol = str(environ.get("SERVER_PROTOCOL") or "HTTP/1.1")
    http_version = protocol.split("/", 1)[1] if "/" in protocol else "1.1"

    script_name_raw = environ.get("SCRIPT_NAME") or ""
    script_name = script_name_raw.encode("latin-1").decode("utf-8", "replace")
    root_path = root_path_override or script_name

    path_info_raw = environ.get("PATH_INFO") or ""
    decoded_path_info = path_info_raw.encode("latin-1").decode("utf-8", "replace")
    full_path = f"{script_name}{decoded_path_info}" or "/"

    raw_uri = environ.get("RAW_URI") or environ.get("REQUEST_URI")
    if raw_uri:
        raw_path_str = str(raw_uri).split("?", 1)[0]
        raw_path_bytes = raw_path_str.encode("latin-1")
        decoded_from_raw = unquote(raw_path_bytes.decode("latin-1"), encoding="utf-8", errors="replace")
        if decoded_from_raw:
            full_path = decoded_from_raw
    else:
        raw_path_bytes = quote(full_path, safe="/~:@!$&'()*+,;=").encode("ascii")

    query_string_bytes = str(environ.get("QUERY_STRING") or "").encode("latin-1")

    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": http_version,
        "method": method,
        "scheme": scheme,
        "path": full_path,
        "raw_path": raw_path_bytes,
        "root_path": root_path,
        "query_string": query_string_bytes,
        "headers": _extract_request_headers(environ),
        "client": _parse_client_tuple(environ),
        "server": _parse_server_tuple(environ, scheme),
        "extensions": {},
    }


def _read_wsgi_body_chunks(
    environ: Dict[str, Any],
    chunk_size: int = 65536,
):
    """Yield request body chunks safely within WSGI CONTENT_LENGTH bounds."""
    wsgi_input = environ.get("wsgi.input")
    if wsgi_input is None:
        return

    raw_length = environ.get("CONTENT_LENGTH")
    if raw_length not in (None, ""):
        try:
            remaining = max(0, int(raw_length))
        except (TypeError, ValueError):
            remaining = 0
        while remaining > 0:
            data = wsgi_input.read(min(chunk_size, remaining))
            if not data:
                break
            remaining -= len(data)
            yield data
        return

    transfer_encoding = str(environ.get("HTTP_TRANSFER_ENCODING") or "").lower()
    if "chunked" in transfer_encoding:
        while True:
            data = wsgi_input.read(chunk_size)
            if not data:
                break
            yield data


class _WSGIResponseStream:
    """PEP 3333 iterable yielding streamed response chunks and signaling disconnect on close."""

    def __init__(
        self,
        body_queue: "queue.Queue[Any]",
        on_close: Callable[[], None],
    ) -> None:
        self._body_queue = body_queue
        self._on_close = on_close
        self._closed = False

    def __iter__(self):
        return self

    def __next__(self) -> bytes:
        if self._closed:
            raise StopIteration
        while True:
            item = self._body_queue.get()
            if item is _BODY_DONE:
                self.close()
                raise StopIteration
            if isinstance(item, BaseException):
                self.close()
                raise item
            if item:
                return item

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._on_close()


class ASGIToWSGI:
    """
    Wrap an ASGI 3.0 application (such as FastAPI) as a synchronous PEP 3333 WSGI callable.

    Runs a dedicated background asyncio event-loop thread (automatically re-created per forked PID)
    so ASGI lifespan hooks, database pools, async endpoints, and StreamingResponse / SSE work cleanly
    behind WSGI servers and transports.
    """

    def __init__(
        self,
        asgi_app: Callable[..., Any],
        *,
        run_lifespan: bool = True,
        root_path: str = "",
        chunk_size: int = 65536,
    ) -> None:
        self.asgi_app = asgi_app
        self.run_lifespan = run_lifespan
        self.root_path = root_path
        self.chunk_size = chunk_size

        self._lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._loop_pid: Optional[int] = None
        self._lifespan_in: Optional[asyncio.Queue] = None
        self._lifespan_task: Optional[asyncio.Future] = None
        self._started = False

        self_ref = weakref.ref(self)

        def _cleanup_on_exit() -> None:
            instance = self_ref()
            if instance is not None:
                instance.shutdown()

        atexit.register(_cleanup_on_exit)

    def ensure_started(self) -> asyncio.AbstractEventLoop:
        """Start the background event loop (and ASGI lifespan if enabled) for the current process."""
        current_pid = os.getpid()
        if self._started and self._loop is not None and not self._loop.is_closed() and self._loop_pid == current_pid:
            return self._loop

        with self._lock:
            current_pid = os.getpid()
            if (
                self._started
                and self._loop is not None
                and not self._loop.is_closed()
                and self._loop_pid == current_pid
            ):
                return self._loop

            # Reset stale parent state if invoked inside a newly forked child worker
            if self._loop_pid is not None and self._loop_pid != current_pid:
                self._loop = None
                self._thread = None
                self._lifespan_in = None
                self._lifespan_task = None
                self._started = False

            loop = asyncio.new_event_loop()
            ready_event = threading.Event()

            def _run_loop() -> None:
                asyncio.set_event_loop(loop)
                ready_event.set()
                loop.run_forever()
                try:
                    pending = asyncio.all_tasks(loop)
                    for task in pending:
                        task.cancel()
                    if pending:
                        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                finally:
                    loop.close()

            thread = threading.Thread(
                target=_run_loop,
                name=f"asgi-to-wsgi-loop-{current_pid}",
                daemon=True,
            )
            thread.start()
            ready_event.wait(timeout=5.0)

            self._loop = loop
            self._thread = thread
            self._loop_pid = current_pid
            self._started = True

            if self.run_lifespan:
                try:
                    self._start_lifespan_locked(loop)
                except Exception:
                    self._shutdown_unlocked()
                    raise

            return loop

    def startup(self) -> None:
        """Eagerly initialize the ASGI event loop and run ASGI lifespan startup."""
        self.ensure_started()

    def _start_lifespan_locked(self, loop: asyncio.AbstractEventLoop) -> None:
        startup_result: "queue.Queue[Optional[BaseException]]" = queue.Queue(maxsize=1)

        async def _drive_lifespan() -> None:
            in_queue: asyncio.Queue = asyncio.Queue()
            self._lifespan_in = in_queue
            await in_queue.put({"type": "lifespan.startup"})
            startup_done = False

            async def receive() -> Dict[str, Any]:
                return await in_queue.get()

            async def send(message: Dict[str, Any]) -> None:
                nonlocal startup_done
                msg_type = message.get("type")
                if msg_type == "lifespan.startup.complete":
                    startup_done = True
                    startup_result.put(None)
                elif msg_type == "lifespan.startup.failed":
                    startup_done = True
                    err_msg = message.get("message") or "ASGI lifespan startup failed."
                    startup_result.put(RuntimeError(err_msg))

            try:
                await self.asgi_app({"type": "lifespan", "asgi": {"version": "3.0"}}, receive, send)
            except BaseException as exc:
                if not startup_done:
                    # Apps without lifespan support may exit/raise before startup.complete
                    startup_result.put(None if isinstance(exc, (AssertionError, NotImplementedError)) else exc)
                return
            if not startup_done:
                startup_result.put(None)

        future = asyncio.run_coroutine_threadsafe(_drive_lifespan(), loop)
        self._lifespan_task = future
        err = startup_result.get(timeout=30.0)
        if err is not None:
            raise err

    def shutdown(self) -> None:
        """Gracefully run ASGI lifespan shutdown and stop the background event loop."""
        with self._lock:
            self._shutdown_unlocked()

    def _shutdown_unlocked(self) -> None:
        loop = self._loop
        thread = self._thread
        lifespan_task = self._lifespan_task
        lifespan_in = self._lifespan_in

        self._loop = None
        self._thread = None
        self._lifespan_task = None
        self._lifespan_in = None
        self._started = False

        if loop is None or loop.is_closed():
            return

        if lifespan_task is not None and not lifespan_task.done() and lifespan_in is not None:
            try:
                loop.call_soon_threadsafe(lifespan_in.put_nowait, {"type": "lifespan.shutdown"})
                lifespan_task.result(timeout=10.0)
            except Exception:
                lifespan_task.cancel()

        try:
            loop.call_soon_threadsafe(loop.stop)
        except Exception:
            pass

        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=5.0)

    def __call__(
        self,
        environ: Dict[str, Any],
        start_response: Callable[..., Any],
    ) -> Iterable[bytes]:
        """Execute a PEP 3333 WSGI request against the wrapped ASGI application."""
        loop = self.ensure_started()
        scope = _build_asgi_scope(environ, root_path_override=self.root_path)

        body_chunks = list(_read_wsgi_body_chunks(environ, chunk_size=self.chunk_size))
        start_queue: "queue.Queue[Any]" = queue.Queue(maxsize=1)
        body_queue: "queue.Queue[Any]" = queue.Queue()
        client_disconnected = threading.Event()
        asgi_state: Dict[str, Any] = {}

        async def _run_http() -> None:
            chunk_index = 0
            response_started = False
            disconnect_event = asyncio.Event()
            asgi_state["disconnect_event"] = disconnect_event
            if client_disconnected.is_set():
                disconnect_event.set()

            async def receive() -> Dict[str, Any]:
                nonlocal chunk_index
                if client_disconnected.is_set() or disconnect_event.is_set():
                    return {"type": "http.disconnect"}
                if chunk_index < len(body_chunks):
                    chunk = body_chunks[chunk_index]
                    chunk_index += 1
                    more_body = chunk_index < len(body_chunks)
                    return {"type": "http.request", "body": chunk, "more_body": more_body}
                if chunk_index == len(body_chunks) and len(body_chunks) == 0:
                    chunk_index += 1
                    return {"type": "http.request", "body": b"", "more_body": False}

                await disconnect_event.wait()
                return {"type": "http.disconnect"}

            async def send(message: Dict[str, Any]) -> None:
                nonlocal response_started
                msg_type = message.get("type")
                if msg_type == "http.response.start":
                    response_started = True
                    status_code = int(message["status"])
                    raw_headers = message.get("headers") or []
                    start_queue.put((_format_http_status(status_code), _filter_and_decode_headers(raw_headers)))
                elif msg_type == "http.response.body":
                    if client_disconnected.is_set():
                        raise _EndOfStream()
                    data = bytes(message.get("body") or b"")
                    if data:
                        body_queue.put(data)
                    if not message.get("more_body", False):
                        disconnect_event.set()
                        body_queue.put(_BODY_DONE)

            try:
                await self.asgi_app(scope, receive, send)
            except _EndOfStream:
                pass
            except BaseException as exc:
                disconnect_event.set()
                if not response_started:
                    start_queue.put(exc)
                else:
                    body_queue.put(exc)
            else:
                disconnect_event.set()
                if not response_started:
                    start_queue.put(RuntimeError("ASGI application finished without sending http.response.start."))
                else:
                    body_queue.put(_BODY_DONE)

        future = asyncio.run_coroutine_threadsafe(_run_http(), loop)
        asgi_state["future"] = future

        def _on_close() -> None:
            client_disconnected.set()

            def _notify_disconnect() -> None:
                ev = asgi_state.get("disconnect_event")
                if ev is not None:
                    ev.set()
                fut = asgi_state.get("future")
                if fut is not None and not fut.done():
                    loop.call_later(2.0, lambda: fut.cancel() if not fut.done() else None)

            if not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(_notify_disconnect)
                except Exception:
                    pass

        first_item = start_queue.get()
        if isinstance(first_item, BaseException):
            _on_close()
            try:
                raise first_item
            except BaseException:
                start_response("500 Internal Server Error", [("Content-Type", "text/plain; charset=utf-8")], sys.exc_info())
                return [b"Internal Server Error"]

        status_line, headers = first_item
        start_response(status_line, headers)
        return _WSGIResponseStream(body_queue=body_queue, on_close=_on_close)


def create_wsgi_app(
    asgi_app: Callable[..., Any],
    *,
    run_lifespan: bool = True,
    root_path: str = "",
) -> ASGIToWSGI:
    """Create a PEP 3333 WSGI application wrapping the provided ASGI 3.0 application."""
    return ASGIToWSGI(asgi_app, run_lifespan=run_lifespan, root_path=root_path)


def get_wsgi_application() -> ASGIToWSGI:
    """Instantiate and return the WSGI-wrapped FastAPI application."""
    from app.main import app as fastapi_app

    return create_wsgi_app(fastapi_app)
