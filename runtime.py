"""One lazy ASGI factory and Uvicorn entrypoint for all four independent services."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit


SERVICES = ("access", "herd", "operations", "web")
DEFAULT_PORTS = {"access": 8001, "herd": 8002, "operations": 8003, "web": 8000}


def _boolean(value: str, name: str) -> bool:
    normalized = value.strip().lower()
    if normalized not in {"true", "false", "1", "0"}:
        raise ValueError(f"{name} must be true, false, 1 or 0.")
    return normalized in {"true", "1"}


def _origin(value: str, name: str) -> str:
    try:
        parsed = urlsplit(value)
        port = parsed.port
        valid = (
            parsed.scheme in {"http", "https"} and bool(parsed.hostname)
            and parsed.username is None and parsed.password is None
            and parsed.path in {"", "/"} and not parsed.query and not parsed.fragment
            and not any(character.isspace() for character in value)
            and (port is None or 1 <= port <= 65535)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(f"{name} must be an explicit HTTP(S) origin without credentials or a path.")
    return value.rstrip("/")


@dataclass(frozen=True)
class RuntimeSettings:
    service: str
    port: int
    data_db: Path | None
    access_url: str | None
    herd_url: str | None
    operations_url: str | None
    public_origin: str | None
    allow_insecure_local: bool

    @classmethod
    def from_env(cls, environment: Mapping[str, str] | None = None) -> "RuntimeSettings":
        env = os.environ if environment is None else environment
        service = env.get("SERVICE", "")
        if service not in SERVICES:
            raise ValueError("SERVICE must be access, herd, operations or web.")
        raw_port = env.get("PORT", env.get("UVICORN_PORT", str(DEFAULT_PORTS[service])))
        if not raw_port.isdecimal() or not 1 <= int(raw_port) <= 65535:
            raise ValueError("PORT must be an integer from 1 to 65535.")

        data_db = None
        if service != "web":
            raw_db = env.get("DATA_DB", "")
            if not raw_db or raw_db == ":memory:":
                raise ValueError("DATA_DB must name this service's persistent SQLite file.")
            data_db = Path(raw_db).expanduser().resolve()

        def needed(name: str, services: set[str]) -> str | None:
            if service not in services:
                return None
            value = env.get(name, "")
            if not value:
                raise ValueError(f"{name} is required for SERVICE={service}.")
            return _origin(value, name)

        access_url = needed("ACCESS_URL", {"herd", "operations", "web"})
        herd_url = needed("HERD_URL", {"operations", "web"})
        operations_url = needed("OPERATIONS_URL", {"web"})
        public_origin = needed("PUBLIC_ORIGIN", {"web"})
        allow_local = _boolean(env.get("ALLOW_INSECURE_LOCAL", "false"), "ALLOW_INSECURE_LOCAL")
        if service == "web" and urlsplit(public_origin).scheme == "http":
            if not allow_local or urlsplit(public_origin).hostname not in {"127.0.0.1", "localhost", "::1"}:
                raise ValueError("HTTP PUBLIC_ORIGIN requires explicit ALLOW_INSECURE_LOCAL=true and a loopback host.")
        return cls(service, int(raw_port), data_db, access_url, herd_url, operations_url, public_origin, allow_local)


def create_application(settings: RuntimeSettings | None = None):
    """The factory is called at server startup, never at module import time."""
    selected = settings or RuntimeSettings.from_env()
    if selected.service == "access":
        from services.access.app import create_app
        return create_app(selected.data_db)

    if selected.service == "herd":
        from common.auth import AccessClient
        from services.herd.app import create_app
        return create_app(selected.data_db, AccessClient(selected.access_url))

    if selected.service == "operations":
        from common.auth import AccessClient
        from common.clients import HerdClient
        from services.operations.app import create_app
        return create_app(selected.data_db, AccessClient(selected.access_url), HerdClient(selected.herd_url))

    if selected.service == "web":
        from services.web.app import create_app
        return create_app(
            access_url=selected.access_url, herd_url=selected.herd_url,
            operations_url=selected.operations_url, public_origin=selected.public_origin,
            allow_insecure_local=selected.allow_insecure_local,
        )
    raise ValueError("Unsupported service.")


def main() -> None:
    settings = RuntimeSettings.from_env()
    # Delegate remaining options to Uvicorn's own CLI so its UVICORN_* settings
    # retain their standard meanings. PORT overrides UVICORN_PORT when supplied.
    from uvicorn.main import main as uvicorn_main
    uvicorn_main(
        args=[
            "runtime:create_application", "--factory",
            "--host", os.environ.get("UVICORN_HOST", "127.0.0.1"),
            "--port", str(settings.port),
        ],
        prog_name="python -m runtime",
        standalone_mode=False,
    )


if __name__ == "__main__":
    try:
        main()
    except ValueError as error:
        raise SystemExit(f"Runtime configuration error: {error}") from None
