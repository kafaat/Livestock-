"""Container readiness via the service's real HTTP endpoint, using stdlib only."""

import json
import os
import sys
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener


def main() -> int:
    service = os.environ.get("SERVICE", "")
    service = {"livestock-core":"herd","supply-service":"operations","tracking-service":"tracking",
               "economics-service":"economics","sahool-adapter":"adapter"}.get(service,service)
    try:
        if service not in {"access", "herd", "operations", "web", "tracking", "economics", "adapter"}:
            raise ValueError("Invalid SERVICE")
        port = int(os.environ["PORT"])
        if not 1 <= port <= 65535:
            raise ValueError("Invalid PORT")
        headers = {}
        if service == "web":
            origin = urlsplit(os.environ["PUBLIC_ORIGIN"])
            if origin.scheme not in {"http", "https"} or not origin.hostname:
                raise ValueError("Invalid PUBLIC_ORIGIN")
            headers["Host"] = origin.netloc
        request = Request(f"http://127.0.0.1:{port}/health/ready", headers=headers)
        # A readiness probe must not leave the container via an inherited proxy.
        with build_opener(ProxyHandler({})).open(request, timeout=4) as response:
            payload = json.loads(response.read(65536))
            if response.status != 200 or payload.get("status") != "ready" or payload.get("service") != {"tracking":"tracking-service", "adapter":"sahool-adapter"}.get(service,service):
                raise ValueError("Service was not ready")
    except (KeyError, ValueError, TypeError, AttributeError, OSError, URLError):
        print("readiness check failed", file=sys.stderr)
        return 1
    print(f"ready: {service}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
