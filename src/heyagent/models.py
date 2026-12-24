"""Which model an agent runs on: ids, the lists to pick from, and models on this computer.

A model id is what the agent's own CLI calls it ("opus", "gpt-6.2-sol", "anthropic/claude-sonnet-5-5").
Models served by Ollama or LM Studio get the server in front: "ollama:qwen3.5:9b". An empty id means
that the CLI decides, as if HeyAgent had never been asked.
"""

from __future__ import annotations

import json
import os
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from typing import Any

LOCAL_LABELS = {"ollama": "Ollama", "lmstudio": "LM Studio"}
_TIMEOUT_S = 1.5  # it is this computer (or one next to it): either it answers at once or it is off
_MAX_REPLY = 8 * 1024 * 1024

# Ids end up in the arguments of a program, on Windows even in those of a .cmd file, where & and %
# mean something. No known model needs more than these characters.
_ID = re.compile(r"[A-Za-z0-9][\w.:/@+\[\]-]{0,199}", re.ASCII)


@dataclass(frozen=True)
class Model:
    id: str
    label: str
    about: str = ""
    group: str = ""  # a heading in the list, e.g. "Ollama" or "anthropic"


def is_id(model: str) -> bool:
    return bool(_ID.fullmatch(model))


def clean_id(model: Any) -> str:
    """The id, or ValueError if it can't be one."""
    model = str(model or "").strip()
    if model and not _ID.fullmatch(model):
        raise ValueError(f"'{model[:60]}' is not a model name")
    return model


def split_local(model: str) -> tuple[str, str]:
    """'ollama:qwen3.5:9b' -> ('ollama', 'qwen3.5:9b'), and any other id -> ('', id)."""
    server, sep, name = model.partition(":")
    return (server, name) if sep and name and server in LOCAL_LABELS else ("", model)


def short_name(model: str) -> str:
    """What to call a model where there is little room."""
    server, name = split_local(model)
    return name.rsplit("/", 1)[-1] if server or "/" in name else name


# --------------------------------------------------------------------------- models on this computer
def server_url(server: str, cfg: dict[str, Any] | None = None) -> str:
    """Where Ollama or LM Studio listens, without a slash at the end."""
    url = str((cfg or {}).get(f"{server}_url") or "")
    if not url and server == "ollama":
        url = os.environ.get("OLLAMA_HOST", "")  # Ollama's own setting, often without the http://
    if not url:
        return "http://127.0.0.1:11434" if server == "ollama" else "http://127.0.0.1:1234"
    if "://" not in url:
        url = f"http://{url}"
    scheme, _, rest = url.partition("://")
    host, slash, path = rest.partition("/")
    if host.startswith(":"):
        host = f"127.0.0.1{host}"
    host = re.sub(r"^(0\.0\.0\.0|\[::\])(?=:|$)", "127.0.0.1", host)  # where it listens, not where it is
    if not re.search(r":\d+$", host) and scheme == "http":
        host += ":11434" if server == "ollama" else ":1234"
    return f"{scheme}://{host}{slash}{path}".rstrip("/").removesuffix("/v1")


def server_token(server: str) -> str:
    """LM Studio can ask for a token; Ollama takes anything."""
    return (os.environ.get("LM_API_TOKEN") if server == "lmstudio" else "") or server


def _get(url: str, server: str) -> Any:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {server_token(server)}"})
    # Never through a proxy: it is this computer.
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=_TIMEOUT_S) as reply:
        return json.loads(reply.read(_MAX_REPLY))


def _ollama(url: str) -> list[Model]:
    found = []
    for m in _get(f"{url}/api/tags", "ollama").get("models") or []:
        name, details = str(m.get("name") or m.get("model") or ""), m.get("details") or {}
        can = m.get("capabilities")
        if not name or (can and "completion" not in can) or "embed" in name.lower():
            continue
        cloud = name.endswith((":cloud", "-cloud"))
        about = "runs in Ollama's cloud" if cloud else str(details.get("parameter_size") or "")
        found.append(Model(f"ollama:{name}", name, about, "Ollama"))
    return found


def _lmstudio(url: str) -> list[Model]:
    try:
        rows = _get(f"{url}/api/v0/models", "lmstudio").get("data") or []  # says what is an embedding model
    except (OSError, ValueError, AttributeError):
        rows = _get(f"{url}/v1/models", "lmstudio").get("data") or []
    found = []
    for m in rows:
        name = str(m.get("id") or "")
        if not name or m.get("type") == "embeddings" or "embed" in name.lower():
            continue
        about = ", ".join(x for x in (str(m.get("quantization") or ""),
                                      "loaded" if m.get("state") == "loaded" else "") if x)
        found.append(Model(f"lmstudio:{name}", name, about, "LM Studio"))
    return found


def local_models(cfg: dict[str, Any] | None = None) -> list[Model]:
    """What Ollama and LM Studio have ready right now. A server that is off has nothing."""
    cfg = cfg or {}
    if not cfg.get("enabled", True):
        return []

    def ask(server: str) -> list[Model]:
        try:
            found = (_ollama if server == "ollama" else _lmstudio)(server_url(server, cfg))
        except (OSError, ValueError, AttributeError, TypeError):
            return []
        return [m for m in found if _ID.fullmatch(m.id)]

    with ThreadPoolExecutor(len(LOCAL_LABELS)) as pool:
        return [m for models in pool.map(ask, LOCAL_LABELS) for m in models]


def as_dicts(found: list[Model]) -> list[dict[str, Any]]:
    return [asdict(m) for m in found]
