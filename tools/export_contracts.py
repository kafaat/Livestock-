"""Export generated service schemas without starting servers or retaining databases.

These are framework-generated contracts, not a declaration of full OpenAPI
coverage: proxy request bodies and dynamically checked security headers remain
documented in the implementation contract and the owning service schema.
"""
import argparse
import csv
import json
from pathlib import Path
import sys
import tempfile
import warnings

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def build_contracts():
    from common.auth import AccessClient
    from common.clients import HerdClient
    from services.access.app import create_app as access_app
    from services.herd.app import create_app as herd_app
    from services.operations.app import create_app as operations_app
    from services.web.app import create_app as web_app
    with tempfile.TemporaryDirectory(prefix="livestock-contracts-") as temporary:
        state = Path(temporary)
        access = AccessClient("http://127.0.0.1:8001")
        herd = HerdClient("http://127.0.0.1:8002")
        apps = {
            "access": access_app(state / "access.sqlite3"),
            "herd": herd_app(state / "herd.sqlite3", access),
            "operations": operations_app(state / "operations.sqlite3", access, herd),
            "web": web_app(access_url="http://127.0.0.1:8001",
                           herd_url="http://127.0.0.1:8002",
                           operations_url="http://127.0.0.1:8003",
                           public_origin="http://127.0.0.1:8000",
                           allow_insecure_local=True),
        }
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            return {name: app.openapi() for name, app in apps.items()}


def check_contract(spec):
    identifiers = []
    for path, methods in spec["paths"].items():
        for method, operation in methods.items():
            if method in {"get", "post", "put", "patch", "delete", "head", "options"}:
                identifiers.append(operation["operationId"])
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("Duplicate operationId")

    def walk(value):
        if isinstance(value, dict):
            if "$ref" in value:
                reference = value["$ref"]
                if not reference.startswith("#/"):
                    raise ValueError("Unexpected external reference")
                target = spec
                for part in reference[2:].split("/"):
                    target = target[part.replace("~1", "/").replace("~0", "~")]
            for nested in value.values():
                walk(nested)
        elif isinstance(value, list):
            for nested in value:
                walk(nested)
    walk(spec)
    return len(identifiers)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    contracts = build_contracts()
    counts = {name: check_contract(spec) for name, spec in contracts.items()}
    args.output.mkdir(parents=True, exist_ok=True)
    for name, spec in contracts.items():
        (args.output / f"{name}.openapi.json").write_text(
            json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    with (args.output / "routes.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["service", "method", "path", "operation_id", "typed_request_body"])
        for name, spec in contracts.items():
            for path, methods in spec["paths"].items():
                for method, operation in methods.items():
                    writer.writerow([name, method.upper(), path, operation["operationId"],
                                     "yes" if "requestBody" in operation else "no"])
    print(json.dumps({"generated_operations": counts, "unique_operation_ids": True,
                      "local_references_resolve": True, "full_security_schema_claimed": False}))


if __name__ == "__main__":
    main()
