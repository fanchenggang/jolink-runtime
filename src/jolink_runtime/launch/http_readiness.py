"""One-shot background HTTP readiness, sharing the loopback trigger boundary."""

import threading
from urllib.parse import urlsplit

import httpx
import anyio

from ..server.http_trigger import parse_http_trigger


def parse_ready_http(value, ready_port=0):
    if value is None:
        return None, ready_port
    spec = parse_http_trigger({"method": "GET", "url": value["url"]})
    port = urlsplit(spec.url).port or 80
    if ready_port and ready_port != port:
        raise ValueError("ready_port must match the ready_http URL port")
    status = value.get("expected_status", 200)
    if isinstance(status, bool) or not isinstance(status, int) or not 100 <= status <= 599:
        raise ValueError("ready_http.expected_status must be between 100 and 599")
    return {"url": spec.url, "expected_status": status}, port


def start_http_readiness(process):
    """Polling belongs to the process; status only reads its observations."""
    async def poll():
        async with httpx.AsyncClient(timeout=2, follow_redirects=False, trust_env=False) as client:
            while process.is_alive() and process.readiness_snapshot()["startup_state"] == "starting":
                try:
                    with anyio.fail_after(2):
                        async with client.stream("GET", process.ready_http["url"]) as response:
                            status = response.status_code
                    process.record_readiness_probe(
                        status == process.ready_http["expected_status"], f"http_{status}")
                except (httpx.HTTPError, TimeoutError) as error:
                    process.record_readiness_probe(False, type(error).__name__)
                if process.readiness_snapshot()["startup_state"] != "starting":
                    break
                # A new request starts at most once a second. No ongoing health monitor.
                await anyio.sleep(1)
            if not process.is_alive():
                process.mark_startup_failed("process_exited_before_ready")
    threading.Thread(target=lambda: anyio.run(poll), name=f"jolink-ready-http-{process.pid}", daemon=True).start()
