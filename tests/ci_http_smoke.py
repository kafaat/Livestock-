"""Authenticated public BFF client used against the disposable Compose profile."""
from http.cookiejar import CookieJar
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener
from uuid import uuid4


def check_stack(origin, username, password_file):
    url = urlsplit(origin)
    if url.scheme != "http" or url.hostname != "127.0.0.1" or url.path or url.query or url.fragment:
        raise ValueError("This CI client requires a loopback origin")
    client = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
    headers = {"Origin": origin, "Content-Type": "application/json"}

    def request(method, path, status, body=None, extra=None):
        data = json.dumps(body).encode() if body is not None else None
        req = Request(origin + path, data=data, method=method, headers={**headers, **(extra or {})})
        with client.open(req, timeout=10) as response:
            if response.status != status:
                raise RuntimeError(f"{method} {path} returned {response.status}, expected {status}")
            return json.load(response) if response.status != 204 else None

    request("GET", "/health/ready", 200)
    request("POST", "/api/login", 200, {"username": username, "password": Path(password_file).read_text().strip()})
    session = request("GET", "/api/session", 200)
    farm = session["farms"][0]["id"]
    endpoint = f"/api/farms/{farm}/animals"
    mutation_headers = {"X-CSRF-Token": session["csrf_token"], "Idempotency-Key": str(uuid4())}
    animal = {"tag": "CI-" + uuid4().hex, "species": "goat", "sex": "female", "breed": None,
              "dam_id": None, "sire_id": None, "birth": {"mode": "unknown"}}
    created = request("POST", endpoint, 201, animal, mutation_headers)
    replayed = request("POST", endpoint, 200, animal, mutation_headers)
    rows = request("GET", endpoint, 200)["items"]
    if created["farm_id"] != farm or created != replayed or sum(row["id"] == created["id"] for row in rows) != 1:
        raise RuntimeError("The committed animal and idempotent replay disagree")
    request("POST", "/api/logout", 204, {}, {"X-CSRF-Token": session["csrf_token"]})
    print(json.dumps({"web_ready": 200, "login": 200, "created": 201, "replayed": 200, "matching_rows": 1, "logout": 204}))


if __name__ == "__main__":
    check_stack(*sys.argv[1:])
