"""Launch settings for the local API (design D12, contract C16).

The launch token lives only in process memory. It is never read from or written to a file.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

LOOPBACK_HOST = "127.0.0.1"
ALLOWED_HOSTNAMES = frozenset({"127.0.0.1", "localhost"})

# Request-body caps (SB09). Uploads get their own, larger cap; G07 makes it configurable.
DEFAULT_MAX_BODY_BYTES = 1 * 1024 * 1024
DEFAULT_MAX_UPLOAD_BYTES = 50 * 1024 * 1024

MIN_TOKEN_LENGTH = 32

_WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def _default_projects_dir() -> Path:
    # Design §5: the user's projects live in ~/truelift/projects/<name>/ (D1).
    return Path.home() / "truelift" / "projects"


def _default_state_dir() -> Path:
    # Design §5: ~/.truelift/state.db holds the app's operational state (D1, D21).
    return Path.home() / ".truelift"


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip() == "1"


@dataclass(frozen=True)
class Settings:
    """Everything the app factory needs. Tests build one directly; the CLI builds one per launch."""

    port: int
    # None means "no token configured": every /api route then returns 401 (fail closed, SB01).
    launch_token: str | None = field(default=None, repr=False)
    # TRUELIFT_DEV=1 serves /docs and /openapi.json (SB07) and honours dev_origins.
    dev: bool = False
    # Extra browser origins allowed only in dev mode, e.g. the Vite dev server "http://localhost:5173".
    dev_origins: tuple[str, ...] = ()
    web_dir: Path = _WEB_DIR
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES
    # Seconds between replayed agent-stream events (fake stream only; tests use 0).
    fake_stream_delay_s: float = 0.04
    # Project folders (the authority, D1) and state.db. Nothing is created until first use.
    projects_dir: Path = field(default_factory=_default_projects_dir)
    state_dir: Path = field(default_factory=_default_state_dir)
    # How long a state.db writer waits for another writer before failing with a generic 500 (A9).
    db_busy_timeout_s: float = 5.0

    def __post_init__(self) -> None:
        if not 0 < self.port < 65536:
            raise ValueError("port out of range")
        if self.launch_token is not None and len(self.launch_token) < MIN_TOKEN_LENGTH:
            raise ValueError("launch token too short")

    @property
    def allowed_origins(self) -> frozenset[str]:
        origins = {f"http://{host}:{self.port}" for host in ALLOWED_HOSTNAMES}
        if self.dev:
            origins.update(o.rstrip("/") for o in self.dev_origins)
        return frozenset(origins)

    @classmethod
    def from_env(cls, *, port: int, launch_token: str | None) -> Settings:
        dev = _env_flag("TRUELIFT_DEV")
        raw = os.environ.get("TRUELIFT_DEV_ORIGINS", "")
        dev_origins = tuple(o.strip() for o in raw.split(",") if o.strip()) if dev else ()
        paths: dict[str, Path] = {}
        if projects := os.environ.get("TRUELIFT_PROJECTS_DIR", "").strip():
            paths["projects_dir"] = Path(projects).expanduser()
        if state := os.environ.get("TRUELIFT_STATE_DIR", "").strip():
            paths["state_dir"] = Path(state).expanduser()
        limits: dict[str, int] = {}
        if (mb := os.environ.get("TRUELIFT_MAX_UPLOAD_MB", "").strip()).isdigit() and int(mb) > 0:
            limits["max_upload_bytes"] = int(mb) * 1024 * 1024
        return cls(port=port, launch_token=launch_token, dev=dev, dev_origins=dev_origins, **paths, **limits)
