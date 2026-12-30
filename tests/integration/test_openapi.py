import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from test_experiments import BASE, draft


def test_contract(client: TestClient, ingest: dict[str, str]) -> None:
    contract = client.get("/openapi.json").json()
    assert client.get("/docs").status_code == 200
    paths = contract["paths"]
    assert contract["components"]["securitySchemes"]["HTTPBearer"]["scheme"] == "bearer"

    def check(schema: dict[str, Any], value: object) -> None:
        document = {"components": contract["components"], **schema}
        Draft202012Validator.check_schema(document)
        Draft202012Validator(document).validate(value)

    def response_schema(op: dict[str, Any], status: str) -> dict[str, Any]:
        media = (
            "application/json" if status.startswith("2") else "application/problem+json"
        )
        schema: dict[str, Any] = op["responses"][status]["content"][media]["schema"]
        return schema

    for operations in paths.values():
        for op in operations.values():
            assert op["security"] == [{"HTTPBearer": []}]
            codes = {"401", "403", "422", "500", "503"}
            if "requestBody" in op:
                codes |= {"400", "413"}
            assert codes <= op["responses"].keys()
            for status in op["responses"]:
                assert response_schema(op, status)

    # Read the published examples, not a second set of hand-copied fixtures.
    docs = Path("docs/API.md").read_text()
    examples = re.findall(r"```http\n(.*?)\n```", docs.split("## 4.")[0], re.S)
    method, url, op = "", "", {}
    response_count = 0
    # The assignment example uses the running version, before pause and stop.
    for block in [*examples[:-3], examples[-1], *examples[-3:-1]]:
        request, _, reply = block.partition("HTTP/1.1 ")
        if request:
            method, url = request.splitlines()[0].split()
            path = urlsplit(url).path.replace("ranking-v1", "{key}")
            path = re.sub(r"/(start|pause|stop)$", "/{command}", path)
            op = paths[path][method.lower()]
            body = None
            if method != "GET":
                body = json.loads(request.split("\n\n", 1)[1])
                check(op["requestBody"]["content"]["application/json"]["schema"], body)
            if url == "/v1/assignments":
                checkout = draft("checkout-v1")
                checkout["bucket_range"] = {"start": 6000, "end_exclusive": 10000}
                assert client.post(BASE, json=checkout).status_code == 201
                path = BASE + "/checkout-v1"
                assert (
                    client.post(path + "/start", json={"version": 1}).status_code == 200
                )
                assert (
                    client.patch(
                        path, json={"version": 2, "traffic_bps": 3000}
                    ).status_code
                    == 200
                )
                assert (
                    client.post(path + "/pause", json={"version": 3}).status_code == 200
                )
            result = client.request(
                method,
                url,
                json=body,
                headers=ingest if url == "/v1/assignments" else None,
            )
        if reply:
            status = reply.split()[0]
            expected = json.loads(reply.split("\n\n", 1)[1])
            schema = response_schema(op, status)
            check(schema, expected)
            assert result.status_code == int(status)
            check(schema, result.json())
            assert result.json() == expected
            response_count += 1
    assert response_count == 9
    conflict = json.loads(
        docs.split("HTTP/1.1 409 Conflict", 1)[1].split("```")[0].split("\n\n")[1]
    )
    conflict_schema = response_schema(paths["/v1/experiments/{key}"]["patch"], "409")
    check(conflict_schema, conflict)
    failed = client.patch(
        BASE + "/ranking-v1", json={"version": 1, "traffic_bps": 7000}
    )
    assert failed.status_code == 409
    check(conflict_schema, failed.json())
    print(f"validated {response_count} success examples and one problem example")
