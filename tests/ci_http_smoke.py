"""Authenticated public BFF client used against the disposable Compose profile."""
import argparse
import base64
import hashlib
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
    if saved is not None and (saved.get("format") != 2 or saved.get("receipt", {}).get("farm_id") != saved.get("farm_id")
                              or not isinstance(saved.get("attachment"), dict)):
        raise ValueError("Invalid original CI witness")
    client = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
    headers = {"Origin": origin, "Content-Type": "application/json"}

    def request(method, path, status, body=None, extra=None, *, binary=False):
        data = json.dumps(body).encode() if body is not None else None
        req = Request(origin + path, data=data, method=method, headers={**headers, **(extra or {})})
        with client.open(req, timeout=10) as response:
            if response.status != status:
                raise RuntimeError(f"{method} {path} returned {response.status}, expected {status}")
            if binary:
                return response.read(), response.headers
            return json.load(response) if response.status != 204 else None

    request("GET", "/health/ready", 200)
    request("POST", "/api/login", 200, {"username": username, "password": Path(password_file).read_text().strip()})
    session = request("GET", "/api/session", 200)
    farm = session["farms"][0]["id"]
    endpoint = f"/api/farms/{farm}/animals"
    attachment_endpoint = f"/api/farms/{farm}/attachments"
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
            attachment = saved["attachment"]
        else:
            animal = {"tag": "CI-" + uuid4().hex, "species": "goat", "sex": "female", "breed": None,
                      "dam_id": None, "sire_id": None, "birth": {"mode": "unknown"}}
            operation = str(uuid4())
            created = request("POST", endpoint, 201, animal,
                              {"X-CSRF-Token": session["csrf_token"], "Idempotency-Key": operation})
            content = ("Synthetic Compose persistence witness " + uuid4().hex + "\n").encode()
            attachment_request = {"resource_type": "animal", "resource_id": created["id"],
                                  "media_type": "text/plain", "content_base64": base64.b64encode(content).decode()}
            attachment_operation = str(uuid4())
            attachment_receipt = request("POST", attachment_endpoint, 201, attachment_request,
                {"X-CSRF-Token": session["csrf_token"], "Idempotency-Key": attachment_operation})
            attachment = {"operation_id": attachment_operation, "request": attachment_request,
                          "receipt": attachment_receipt}
        # Both durable metadata and file bytes must be read before either replay.
        # A fresh POST could otherwise conceal lost attachment state or storage.
        attachment_receipt = attachment["receipt"]
        content = base64.b64decode(attachment["request"]["content_base64"], validate=True)
        digest = hashlib.sha256(content).hexdigest()
        metadata = request("GET", attachment_endpoint, 200)["items"]
        matching = [row for row in metadata if row["id"] == attachment_receipt["id"]]
        if (matching != [attachment_receipt] or attachment_receipt["farm_id"] != farm
                or attachment_receipt["resource_type"] != "animal"
                or attachment_receipt["resource_id"] != created["id"]
                or attachment_receipt["media_type"] != "text/plain"
                or attachment_receipt["size_bytes"] != len(content) or attachment_receipt["sha256"] != digest):
            raise RuntimeError("The original attachment metadata was not preserved")
        downloaded, download_headers = request("GET", attachment_endpoint + "/" + attachment_receipt["id"],
                                               200, binary=True)
        if (downloaded != content or hashlib.sha256(downloaded).hexdigest() != digest
                or download_headers.get("X-Content-SHA256") != digest
                or download_headers.get("Content-Type", "").split(";", 1)[0].strip() != "text/plain"):
            raise RuntimeError("The original attachment content was not preserved")
        mutation_headers = {"X-CSRF-Token": session["csrf_token"], "Idempotency-Key": operation}
        replayed = request("POST", endpoint, 200, animal, mutation_headers)
        rows = request("GET", endpoint, 200)["items"]
        if created["farm_id"] != farm or created != replayed or sum(row["id"] == created["id"] for row in rows) != 1:
            raise RuntimeError("The committed animal and idempotent replay disagree")
        replayed_attachment = request("POST", attachment_endpoint, 200, attachment["request"],
            {"X-CSRF-Token": session["csrf_token"], "Idempotency-Key": attachment["operation_id"]})
        attachment_rows = request("GET", attachment_endpoint, 200)["items"]
        if (replayed_attachment != attachment_receipt
                or sum(row["id"] == attachment_receipt["id"] for row in attachment_rows) != 1):
            raise RuntimeError("The committed attachment and idempotent replay disagree")
    finally:
        request("POST", "/api/logout", 204, {}, {"X-CSRF-Token": session["csrf_token"]})
    if phase == "create" and witness_file is not None:
        with os.fdopen(os.open(witness_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
            json.dump({"format": 2, "farm_id": farm, "operation_id": operation, "request": animal,
                       "receipt": created, "attachment": attachment}, stream)
            stream.write("\n")
    result = {"phase": phase, "web_ready": 200, "login": 200, "replayed": 200, "matching_rows": 1, "logout": 204,
              "animal_id": created["id"], "farm_id": farm, "operation_id": operation,
              "attachment_id": attachment_receipt["id"], "attachment_operation_id": attachment["operation_id"],
              "attachment_sha256": digest, "attachment_size_bytes": len(content),
              "attachment_metadata_verified": True, "attachment_content_verified": True,
              "attachment_replayed": 200, "matching_attachments": 1}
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
