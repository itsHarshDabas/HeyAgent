"""HeyAgent in the browser: http://127.0.0.1:4392, served by the daemon to this computer only."""

from __future__ import annotations

import json
import urllib.request
from typing import Any

from heyagent.events import EventBus


def serve(cfg: dict[str, Any], bus: EventBus, engine: Any) -> Any:
    """Start the page next to the engine. None if it is turned off or can't run: the voice goes on without it."""
    from heyagent.web.server import DEFAULT_PORT, WebServer

    settings = cfg.get("web", {})
    if not settings.get("enabled", True):
        return None
    try:
        port = int(settings.get("port", DEFAULT_PORT))
        server = WebServer(bus, engine.command, engine.snapshot, port)
    except (OSError, OverflowError, TypeError, ValueError) as e:
        bus.emit("error", message=f"The web page could not start: {e}")
        return None
    server.start()
    moved = f" (port {port} is taken by another program)" if port and server.port != port else ""
    bus.emit("log", message=f"Web page: {server.url}{moved}. Open it with `heyagent web`.")
    return server


def address() -> str | None:
    """Where the page of the running daemon is. None if it has none."""
    from heyagent.daemon import control_info
    from heyagent.web.server import info

    page = info()
    if not page.get("port") or page.get("pid") != (control_info() or {}).get("pid"):
        return None
    return f"http://127.0.0.1:{page['port']}/"


def sign_in_link(show: str = "") -> str:
    """A link that lets one browser in. It works once, within two minutes. `show` opens a part of the page."""
    from heyagent.web.server import info

    where = address()
    if where is None:
        raise RuntimeError("The running HeyAgent has no web page. Run `heyagent stop`, then `heyagent web`.")
    request = urllib.request.Request(f"{where}api/link", data=b"{}", method="POST",
                                     headers={"X-HeyAgent-Key": str(info().get("key") or "")})
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # a proxy can't reach this address
    try:
        with direct.open(request, timeout=5) as r:
            url = str(json.loads(r.read())["url"])
            return url.replace("#", f"?show={show}#", 1) if show else url
    except (OSError, ValueError, KeyError) as e:
        raise RuntimeError(f"The web page at {where} doesn't answer: {e}") from e
