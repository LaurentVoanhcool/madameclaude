from __future__ import annotations

import json
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "web"))
import server

VALID_KEYS = [
    "cpk-test-1234567890123456789012345",
    "sk-test-2234567890123456789012345",
    "cpk-test-3345678901234567890123456",
]


@contextmanager
def isolated_app():
    with tempfile.TemporaryDirectory() as temporary_directory:
        temporary = Path(temporary_directory)
        names = [
            "KEYS_PATH",
            "RUNTIME_PATH",
            "HUB_LOCAL_PATH",
            "HARNESS_LOCAL_PATH",
            "LOGS_DIR",
            "AGENTS_WORK_DIR",
            "JOBS",
        ]
        previous = {name: getattr(server, name) for name in names}
        server.KEYS_PATH = temporary / "keys.txt"
        server.RUNTIME_PATH = temporary / "runtime.json"
        server.HUB_LOCAL_PATH = temporary / "hub.local.json"
        server.HARNESS_LOCAL_PATH = temporary / "harness.local.json"
        server.LOGS_DIR = temporary / "logs"
        server.LOGS_DIR.mkdir()
        server.AGENTS_WORK_DIR = temporary / "workspace" / "agents"
        server.AGENTS_WORK_DIR.mkdir(parents=True)
        server.JOBS = {}
        try:
            with (
                patch.object(
                    server.HubClient,
                    "prepare",
                    new=AsyncMock(return_value={"synced": 0, "proxy_key": "sk-agnes-test"}),
                ),
                patch.object(
                    server,
                    "hub_health",
                    new=AsyncMock(return_value={"online": True, "accounts": 3}),
                ),
                patch.object(
                    server,
                    "harness_status",
                    new=AsyncMock(
                        return_value={
                            "cli_ready": True,
                            "node_supported": True,
                            "serve_online": True,
                        }
                    ),
                ),
                TestClient(server.app) as client,
            ):
                yield client
        finally:
            for name, value in previous.items():
                setattr(server, name, value)


def check_index() -> None:
    with isolated_app() as client:
        response = client.get("/")
        assert response.status_code == 200
        assert "<textarea" in response.text
        assert 'id="keys-input"' in response.text
        assert "Collez ici vos 10 clés Agnes" in response.text


def check_keys_roundtrip() -> None:
    with isolated_app() as client:
        response = client.post("/api/keys", json={"text": "\n".join(VALID_KEYS)})
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["accepted"] == 3, data
        assert data["provided"] == 3, data
        assert data["rejected"] == [], data
        listed = client.get("/api/keys").json()
        assert listed["count"] == 3, listed
        serialized = json.dumps(listed, ensure_ascii=False)
        assert all(key not in serialized for key in VALID_KEYS)
        assert all(item["masked"].endswith("…") for item in listed["keys"])


def check_short_keys_rejected() -> None:
    with isolated_app() as client:
        response = client.post(
            "/api/keys",
            json={"text": "cpk-test-1\ncpk-test-2\ncpk-test-3"},
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["accepted"] == 0, data
        assert data["provided"] == 3, data
        assert len(data["rejected"]) == 3, data
        assert client.get("/api/keys").json()["count"] == 0


def check_workflow_chunks() -> None:
    stages = server.build_workflow("Crée une API REST", 10)
    assert stages[0]["name"] == "Plan"
    implement = [stage for stage in stages if stage["name"].startswith("Implement")]
    assert [len(stage["members"]) for stage in implement] == [4, 4, 2]
    assert stages[-1]["name"] == "Review"
    assert all(len(stage["members"]) <= 4 for stage in stages)


def check_workflow_requires_keys() -> None:
    with isolated_app() as client:
        response = client.post("/api/workflow", json={"task": "Test", "agents": 3})
        assert response.status_code == 409, response.text


def check_sanitize() -> None:
    with tempfile.TemporaryDirectory() as temporary_directory:
        previous = server.KEYS_PATH
        server.KEYS_PATH = Path(temporary_directory) / "keys.txt"
        try:
            server.write_keys([VALID_KEYS[0]])
            masked = server.sanitize(f"clé {VALID_KEYS[0]} et sk-agnes-abcdef123456")
            assert VALID_KEYS[0] not in masked
            assert "sk-agnes-abcdef123456" not in masked
        finally:
            server.KEYS_PATH = previous


def live_check(name: str, function) -> tuple[str, bool, str]:
    try:
        function()
        return name, True, ""
    except Exception as exc:
        return name, False, str(exc)


def run_live_checks() -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []
    hub_config = server.load_hub_config()
    harness_config = server.load_harness_config()
    hub_url = f"http://127.0.0.1:{int(hub_config.get('port', 4142))}"
    proxy_key = server.load_runtime().get("proxy_key") or harness_config.get("api_key")

    def hub_health() -> None:
        response = httpx.get(f"{hub_url}/healthz", timeout=5)
        assert response.status_code == 200, response.status_code

    def hub_completion() -> None:
        assert proxy_key and proxy_key != "sk-agnes-xxxx", "clé proxy absente"
        response = httpx.post(
            f"{hub_url}/v1/chat/completions",
            headers={"Authorization": f"Bearer {proxy_key}"},
            json={
                "model": "agnes-auto",
                "messages": [{"role": "user", "content": "Réponds uniquement par OK."}],
            },
            timeout=120,
        )
        assert response.status_code == 200, f"HTTP {response.status_code}"

    def harness_health() -> None:
        response = httpx.get("http://127.0.0.1:4180/", timeout=5)
        assert response.status_code < 500, response.status_code

    def web_index() -> None:
        response = httpx.get("http://127.0.0.1:5000/", timeout=5)
        assert response.status_code == 200, response.status_code
        assert "<textarea" in response.text
        assert 'id="keys-input"' in response.text

    def web_keys_masked() -> None:
        response = httpx.get("http://127.0.0.1:5000/api/keys", timeout=5)
        assert response.status_code == 200, response.status_code
        serialized = response.text
        assert all(key not in serialized for key in server.read_keys())

    results.append(live_check("live hub /healthz", hub_health))
    results.append(live_check("live hub chat completion", hub_completion))
    results.append(live_check("live AGH interface", harness_health))
    results.append(live_check("live interface web", web_index))
    results.append(live_check("live clés masquées", web_keys_masked))
    return results


def main() -> int:
    checks = [
        ("interface web et textarea des clés", check_index),
        ("enregistrement et masquage de 3 clés", check_keys_roundtrip),
        ("rejet des clés trop courtes", check_short_keys_rejected),
        ("découpage du workflow en groupes de 4", check_workflow_chunks),
        ("workflow refusé sans clé", check_workflow_requires_keys),
        ("masquage dans les journaux", check_sanitize),
    ]
    results: list[tuple[str, bool, str]] = []
    for name, function in checks:
        try:
            function()
            results.append((name, True, ""))
        except Exception as exc:
            results.append((name, False, str(exc)))
    if os.environ.get("CLAUDEVOANH_LIVE") == "1":
        results.extend(run_live_checks())
    for name, passed, error in results:
        print(f"{'OK' if passed else 'FAIL'} {name}" + (f" — {error}" if error else ""))
    return 0 if results and all(passed for _, passed, _ in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
