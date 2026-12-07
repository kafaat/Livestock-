"""One lazy ASGI factory and Uvicorn entrypoint for the independent livestock services."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
import stat
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit


ALIASES = {"livestock-core": "herd", "supply-service": "operations",
           "economics-service": "economics", "tracking-service": "tracking",
           "sahool-adapter": "adapter"}
DEFAULT_PORTS = {"access": 8001, "herd": 8002, "operations": 8003, "economics": 8004,
                 "tracking": 8005, "web": 8000}
SERVICES = (*DEFAULT_PORTS, "adapter")
EVENT_KEYS = {"herd": "LIVESTOCK_CORE_EVENT_KEY_FILE",
              "operations": "LIVESTOCK_SUPPLY_EVENT_KEY_FILE",
              "tracking": "LIVESTOCK_TRACKING_EVENT_KEY_FILE"}



def read_private_dsn(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        mode = os.fstat(stream.fileno()).st_mode
        if not stat.S_ISREG(mode) or mode & 0o077:
            raise ValueError("The database connection file must be regular and private.")
        data = stream.read(16385)
        if len(data) > 16384:
            raise ValueError("Database connection file exceeds its limit.")
    try:
        value = data.decode("utf-8").strip()
    except UnicodeError:
        raise ValueError("Invalid database connection encoding.") from None
    if not value.startswith(("postgresql://","postgres://")) or any(c.isspace() for c in value):
        raise ValueError("Expected a PostgreSQL connection URI in the private file.")
    return value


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
    data_db: Path | str | None = field(repr=False)
    access_url: str | None
    herd_url: str | None
    operations_url: str | None
    public_origin: str | None
    allow_insecure_local: bool

    tracking_url: str | None = None
    economics_url: str | None = None
    adapter_url: str | None = None
    attachment_dir: str | None = None
    sahool_url: str | None = None
    mappings_file: str | None = None
    token_file: str | None = None

    @classmethod
    def from_env(cls, environment: Mapping[str, str] | None = None) -> "RuntimeSettings":
        env = os.environ if environment is None else environment
        service = env.get("SERVICE", "")
        service = ALIASES.get(service, service)
        if service not in SERVICES:
            raise ValueError("Unknown SERVICE.")
        raw_port = env.get("PORT", env.get("UVICORN_PORT", str(DEFAULT_PORTS.get(service, 8006))))
        if not raw_port.isdecimal() or not 1 <= int(raw_port) <= 65535:
            raise ValueError("PORT must be an integer from 1 to 65535.")

        data_db = None
        if service != "web":
            raw_db = env.get("DATA_DB", "")
            dsn_file = env.get("DATA_DSN_FILE")
            if dsn_file:
                if raw_db:
                    raise ValueError("DATA_DSN_FILE needs one supported PostgreSQL business service and no DATA_DB.")
                data_db = read_private_dsn(dsn_file)
            elif not raw_db or raw_db == ":memory:" or "://" in raw_db:
                raise ValueError("DATA_DB must name this service's persistent SQLite file.")
            else:
                data_db = Path(raw_db).expanduser().resolve()

        def needed(name: str, services: set[str]) -> str | None:
            if service not in services:
                return None
            value = env.get(name, "")
            if not value:
                raise ValueError(f"{name} is required for SERVICE={service}.")
            return _origin(value, name)

        access_url = needed("ACCESS_URL", {"herd", "operations", "web", "economics", "tracking", "adapter"})
        herd_url = needed("HERD_URL", {"operations", "web", "tracking"})
        operations_url = needed("OPERATIONS_URL", {"web"})
        public_origin = needed("PUBLIC_ORIGIN", {"web"})
        allow_local = _boolean(env.get("ALLOW_INSECURE_LOCAL", "false"), "ALLOW_INSECURE_LOCAL")
        if service == "web" and urlsplit(public_origin).scheme == "http":
            if not allow_local or urlsplit(public_origin).hostname not in {"127.0.0.1", "localhost", "::1"}:
                raise ValueError("HTTP PUBLIC_ORIGIN requires explicit ALLOW_INSECURE_LOCAL=true and a loopback host.")
        def optional_origin(name):
            return _origin(env[name], name) if env.get(name) else None

        if service == "economics":
            herd_url = optional_origin("HERD_URL")
            operations_url = optional_origin("OPERATIONS_URL")

        return cls(service, int(raw_port), data_db, access_url, herd_url, operations_url,
                   public_origin, allow_local, optional_origin("TRACKING_URL"),
                   optional_origin("LIVESTOCK_ECONOMICS_URL"), optional_origin("ADAPTER_URL"),
                   env.get("ATTACHMENT_DIR"), optional_origin("SAHOOL_URL"),
                   env.get("SAHOOL_MAP_FILE"), env.get("SAHOOL_TOKEN_FILE"))


def create_application(settings: RuntimeSettings | None = None):
    """The factory is called at server startup, never at module import time."""
    selected = settings or RuntimeSettings.from_env()
    if selected.service == "access":
        from services.access.app import create_app
        from services.access.oidc import OIDCSettings
        return create_app(selected.data_db, oidc_settings=OIDCSettings.from_env())

    if selected.service == "herd":
        from common.auth import AccessClient
        from services.herd.app import create_app
        from services.herd.owner_clients import TrackingClient
        options = {"attachment_dir": selected.attachment_dir} if selected.attachment_dir else {}
        if selected.tracking_url:
            options["tracking_client"] = TrackingClient(selected.tracking_url)
        return create_app(selected.data_db, AccessClient(selected.access_url), **options)

    if selected.service == "operations":
        from common.auth import AccessClient
        from common.clients import HerdClient
        from services.operations.app import create_app
        return create_app(selected.data_db, AccessClient(selected.access_url), HerdClient(selected.herd_url))

    if selected.service == "economics":
        from common.auth import AccessClient
        from services.economics.app import create_app
        from services.economics.evidence import CoreEvidenceClient, SupplyEvidenceClient
        return create_app(selected.data_db, AccessClient(selected.access_url),
            core_client=CoreEvidenceClient(selected.herd_url) if selected.herd_url else None,
            supply_client=SupplyEvidenceClient(selected.operations_url) if selected.operations_url else None)

    if selected.service == "tracking":
        from common.auth import AccessClient
        from common.clients import HerdClient
        from services.tracking.app import create_app
        return create_app(selected.data_db, AccessClient(selected.access_url), HerdClient(selected.herd_url))

    if selected.service == "adapter":
        from common.auth import AccessClient
        from services.sahool_adapter.app import create_app
        return create_app(selected.data_db, AccessClient(selected.access_url),
                          sahool_url=selected.sahool_url, mappings_file=selected.mappings_file,
                          token_file=selected.token_file)
    if selected.service == "web":
        from services.web.app import create_app
        return create_app(
            access_url=selected.access_url, herd_url=selected.herd_url,
            operations_url=selected.operations_url, public_origin=selected.public_origin,
            allow_insecure_local=selected.allow_insecure_local,
            **{name: value for name, value in (("economics_url", selected.economics_url),
                                               ("tracking_url", selected.tracking_url),
                                               ("adapter_url", selected.adapter_url)) if value},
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
            *(["--no-access-log"] if settings.service == "web" else []),
        ],
        prog_name="python -m runtime",
        standalone_mode=False,
    )


if __name__ == "__main__":
    try:
        main()
    except ValueError as error:
        raise SystemExit(f"Runtime configuration error: {error}") from None
