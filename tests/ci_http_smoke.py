"""Authenticated public BFF client used against the disposable Compose profile."""
import argparse
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener
from uuid import uuid4


def check_stack(origin, username, password_file, *, witness_file=None, phase="create"):
    url = urlsplit(origin)
    if (url.scheme != "http" or url.hostname != "127.0.0.1" or url.path or url.query or url.fragment
            or url.username is not None or url.password is not None):
        raise ValueError("This CI client requires a loopback origin")
    if phase not in {"create", "verify"} or phase == "verify" and witness_file is None:
        raise ValueError("Persistence verification requires the original witness file")
    witness_file = Path(witness_file) if witness_file is not None else None
    if phase == "create" and witness_file is not None and witness_file.exists():
        raise ValueError("Refusing to overwrite an existing CI witness")
    saved = json.loads(witness_file.read_text()) if phase == "verify" else None
    if saved is not None and (saved.get("format") != 1 or saved.get("receipt", {}).get("farm_id") != saved.get("farm_id")):
        raise ValueError("Invalid original CI witness")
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
    try:
        if saved is not None:
            if saved["farm_id"] != farm:
                raise RuntimeError("The original CI farm was not preserved")
            animal, operation = saved["request"], saved["operation_id"]
            created = saved["receipt"]
            # Read before replay: missing storage must fail without creating a
            # replacement record that could conceal a lost volume.
            if request("GET", endpoint + "/" + created["id"], 200) != created:
                raise RuntimeError("The original committed receipt was not preserved")
        else:
            animal = {"tag": "CI-" + uuid4().hex, "species": "goat", "sex": "female", "breed": None,
                      "dam_id": None, "sire_id": None, "birth": {"mode": "unknown"}}
            operation = str(uuid4())
            created = request("POST", endpoint, 201, animal,
                              {"X-CSRF-Token": session["csrf_token"], "Idempotency-Key": operation})
        mutation_headers = {"X-CSRF-Token": session["csrf_token"], "Idempotency-Key": operation}
        replayed = request("POST", endpoint, 200, animal, mutation_headers)
        rows = request("GET", endpoint, 200)["items"]
        if created["farm_id"] != farm or created != replayed or sum(row["id"] == created["id"] for row in rows) != 1:
            raise RuntimeError("The committed animal and idempotent replay disagree")
    finally:
        request("POST", "/api/logout", 204, {}, {"X-CSRF-Token": session["csrf_token"]})
    if phase == "create" and witness_file is not None:
        with os.fdopen(os.open(witness_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
            json.dump({"format": 1, "farm_id": farm, "operation_id": operation, "request": animal, "receipt": created}, stream)
            stream.write("\n")
    result = {"phase": phase, "web_ready": 200, "login": 200, "replayed": 200, "matching_rows": 1, "logout": 204,
              "animal_id": created["id"], "farm_id": farm, "operation_id": operation}
    result["created" if phase == "create" else "existing_record"] = 201 if phase == "create" else 200
    print(json.dumps(result))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin")
    parser.add_argument("username")
    parser.add_argument("password_file", type=Path)
    parser.add_argument("--witness", type=Path)
    parser.add_argument("--phase", choices=("create", "verify"), default="create")
    args = parser.parse_args()
    check_stack(args.origin, args.username, args.password_file, witness_file=args.witness, phase=args.phase)
