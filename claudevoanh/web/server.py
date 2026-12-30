from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "web"
STATIC_DIR = WEB_DIR / "static"
CONFIG_DIR = ROOT / "config"
HUB_CONFIG_PATH = CONFIG_DIR / "hub.json"
HUB_LOCAL_PATH = CONFIG_DIR / "hub.local.json"
HARNESS_CONFIG_PATH = CONFIG_DIR / "harness.json"
HARNESS_LOCAL_PATH = CONFIG_DIR / "harness.local.json"
RUNTIME_PATH = CONFIG_DIR / "runtime.json"
KEYS_PATH = CONFIG_DIR / "keys.txt"
HUB_DIR = ROOT / "vendor" / "agnes-hub-go"
HARNESS_DIR = ROOT / "vendor" / "agnes-harness"
WORKSPACE_DIR = ROOT / "workspace"
SUBAGENTS_DIR = WORKSPACE_DIR / "subagents"
AGENTS_WORK_DIR = WORKSPACE_DIR / "agents"
LOGS_DIR = ROOT / "logs"

for directory in (CONFIG_DIR, LOGS_DIR, WORKSPACE_DIR, SUBAGENTS_DIR, AGENTS_WORK_DIR):
    directory.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="ClaudeVoanh", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

JOBS: dict[str, dict[str, Any]] = {}
JOB_TASKS: set[asyncio.Task] = set()


class KeyInput(BaseModel):
    text: str = Field(default="", max_length=100_000)


class WorkflowInput(BaseModel):
    task: str = Field(min_length=1, max_length=8_000)
    agents: int = Field(default=3, ge=1, le=10)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else default
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return default


def write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def load_hub_config() -> dict[str, Any]:
    config = read_json(HUB_CONFIG_PATH, {})
    config.update(read_json(HUB_LOCAL_PATH, {}))
    return config


def load_harness_config() -> dict[str, Any]:
    config = read_json(HARNESS_CONFIG_PATH, {})
    config.update(read_json(HARNESS_LOCAL_PATH, {}))
    return config


def load_runtime() -> dict[str, Any]:
    return read_json(RUNTIME_PATH, {})


def mask_key(key: str) -> str:
    value = key.strip()
    return value[:6] + "…" if len(value) > 6 else "******"


def read_keys() -> list[str]:
    try:
        return [line.strip() for line in KEYS_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]
    except FileNotFoundError:
        return []


def write_keys(keys: list[str]) -> None:
    text = "\n".join(keys) + ("\n" if keys else "")
    KEYS_PATH.write_text(text, encoding="utf-8")
    try:
        KEYS_PATH.chmod(0o600)
    except OSError:
        pass


def known_secrets() -> list[str]:
    secrets = read_keys()
    runtime_key = load_runtime().get("proxy_key")
    harness_key = load_harness_config().get("api_key")
    for value in (runtime_key, harness_key):
        if isinstance(value, str) and value.strip() and value.strip() != "sk-agnes-xxxx":
            secrets.append(value.strip())
    return [value for value in secrets if len(value) >= 8]


def sanitize(text: Any) -> str:
    value = str(text)
    for secret in known_secrets():
        value = value.replace(secret, mask_key(secret))
    return re.sub(
        r"(?i)\b((?:cpk|sk)-[a-z0-9_-]{8,})\b",
        lambda match: mask_key(match.group(1)),
        value,
    )


def log_line(message: str) -> None:
    print(f"[{now_iso()}] {sanitize(message)}", flush=True)


class HubClient:
    def __init__(self) -> None:
        self.config = load_hub_config()
        self.port = int(self.config.get("port", 4142))
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.timeout = httpx.Timeout(float(self.config.get("timeout_seconds", 30)), connect=5)

    async def health(self) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(3, connect=2)) as client:
                response = await client.get(f"{self.base_url}/healthz")
                response.raise_for_status()
                data = response.json()
                return {
                    "online": True,
                    "accounts": int(data.get("accounts", data.get("available_accounts", 0))),
                    "version": str(data.get("version", "")),
                    "queue_depth": int(data.get("queue_depth", 0)),
                }
        except Exception as exc:
            return {"online": False, "accounts": 0, "error": sanitize(str(exc))}

    async def prepare(self, keys: list[str]) -> dict[str, Any]:
        config = self.config
        async with httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout) as client:
            login = await client.post("/api/login", json={"password": config.get("admin_password", "admin123")})
            if login.status_code != 200:
                raise RuntimeError(f"authentification du hub refusée (HTTP {login.status_code})")
            exported = await client.get("/api/export")
            exported.raise_for_status()
            accounts = exported.json().get("accounts", [])
            existing = {account.get("api_key") for account in accounts if account.get("api_key")}
            synced = 0
            for index, key in enumerate(keys, start=1):
                if key in existing:
                    continue
                response = await client.post(
                    "/api/accounts",
                    json={
                        "name": f"ClaudeVoanh-{index}",
                        "api_key": key,
                        "access_type": config.get("access_type", "free"),
                        "base_url": config.get("upstream_base_url", "https://apihub.agnes-ai.com/v1"),
                    },
                )
                if response.status_code >= 400:
                    raise RuntimeError(f"ajout du compte {index} refusé par le hub (HTTP {response.status_code})")
                synced += 1
            downstream_response = await client.get("/api/keys")
            downstream_response.raise_for_status()
            downstream = downstream_response.json().get("keys", [])
            runtime = load_runtime()
            candidate = runtime.get("proxy_key") or load_harness_config().get("api_key") or ""
            if candidate == "sk-agnes-xxxx":
                candidate = ""
            proxy_key = next(
                (
                    item.get("key")
                    for item in downstream
                    if item.get("key") == candidate and item.get("enabled", True)
                ),
                None,
            )
            if not proxy_key:
                created = await client.post(
                    "/api/keys",
                    json={
                        "name": config.get("proxy_key_name", "claudevoanh"),
                        "classes": ["*"],
                        "daily_quota": 0,
                        "total_quota": 0,
                        "pinned_account": "",
                    },
                )
                if created.status_code >= 400:
                    raise RuntimeError(f"création de la clé proxy refusée (HTTP {created.status_code})")
                proxy_key = created.json().get("key", {}).get("key")
            if not proxy_key:
                raise RuntimeError("le hub n'a pas retourné de clé proxy")
            runtime["proxy_key"] = proxy_key
            write_json(RUNTIME_PATH, runtime)
            harness = load_harness_config()
            harness["api_key"] = proxy_key
            harness["base_url"] = f"{self.base_url}/v1"
            harness["model"] = config.get("model", "agnes-auto")
            write_json(HARNESS_LOCAL_PATH, harness)
            return {"synced": synced, "proxy_key": proxy_key}


async def hub_health() -> dict[str, Any]:
    return await HubClient().health()


def agh_node_command() -> list[str]:
    configured = load_harness_config().get("node_executable")
    if configured:
        return [str(configured)]
    if shutil.which("mise") and HARNESS_DIR.exists():
        return ["mise", "exec", "--", "node"]
    return ["node"]


async def node_version() -> str | None:
    try:
        process = await asyncio.create_subprocess_exec(
            *agh_node_command(),
            "--version",
            cwd=str(HARNESS_DIR) if HARNESS_DIR.exists() else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await process.communicate()
        if process.returncode == 0:
            return stdout.decode("utf-8", errors="replace").strip()
    except (FileNotFoundError, OSError):
        pass
    return None


def node_supported(version: str | None) -> bool:
    if not version:
        return False
    match = re.search(r"(\d+)\.(\d+)", version)
    if not match:
        return False
    major, minor = (int(part) for part in match.groups())
    return major > 24 or (major == 24 and minor >= 10)


async def harness_status() -> dict[str, Any]:
    version = await node_version()
    serve_online = False
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(2, connect=1)) as client:
            response = await client.get("http://127.0.0.1:4180/")
            serve_online = response.status_code < 500
    except Exception:
        serve_online = False
    return {
        "installed": HARNESS_DIR.exists(),
        "cli_ready": (HARNESS_DIR / "packages" / "cli" / "dist" / "local" / "agnes.mjs").exists(),
        "node_version": version,
        "node_supported": node_supported(version),
        "serve_online": serve_online,
        "url": "http://127.0.0.1:4180/",
    }


def key_error(key: str) -> str | None:
    if not key.startswith(("cpk-", "sk-")):
        return "Le préfixe cpk- ou sk- est requis."
    if len(key) <= 20:
        return "Clé trop courte : plus de 20 caractères sont requis."
    if re.search(r"\s", key):
        return "Les espaces sont interdits dans une clé."
    if not re.fullmatch(r"(?:cpk|sk)-[A-Za-z0-9_-]+", key):
        return "La clé contient des caractères invalides."
    return None


def parse_key_lines(text: str) -> tuple[list[str], list[str], list[dict[str, Any]]]:
    provided: list[str] = []
    accepted: list[str] = []
    rejected: list[dict[str, Any]] = []
    seen = set(read_keys())
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        key = raw_line.strip()
        if not key:
            continue
        provided.append(key)
        reason = key_error(key)
        if reason:
            rejected.append({"line": line_number, "masked": mask_key(key), "reason": reason})
            continue
        if key in seen:
            rejected.append({"line": line_number, "masked": mask_key(key), "reason": "Clé déjà enregistrée."})
            continue
        seen.add(key)
        accepted.append(key)
    return provided, accepted, rejected


def build_workflow(task: str, agent_count: int) -> list[dict[str, Any]]:
    stages: list[dict[str, Any]] = [
        {
            "name": "Plan",
            "members": [
                {
                    "name": "Architect",
                    "task": f"Persona : workspace/subagents/architect.md\nTâche : {task}\nProduis un plan d'implémentation ordonné, avec risques et tests.",
                }
            ],
        }
    ]
    coders = [
        {
            "name": f"Coder-{index}",
            "task": f"Persona : workspace/subagents/coder.md\nTâche : {task}\nModule {index}/{agent_count}. Travaille uniquement dans workspace/agents/coder-{index}/.",
        }
        for index in range(1, agent_count + 1)
    ]
    for start in range(0, len(coders), 4):
        stages.append(
            {
                "name": f"Implement {start // 4 + 1}",
                "members": coders[start : start + 4],
            }
        )
    stages.append(
        {
            "name": "Review",
            "members": [
                {
                    "name": "Reviewer",
                    "task": "Persona : workspace/subagents/code-reviewer.md\nExamine les résultats Plan et Implement ainsi que les fichiers de workspace/agents/. Rapporte les problèmes sans modifier le code.",
                }
            ],
        }
    )
    return stages


def previous_results(job: dict[str, Any]) -> str:
    return "\n\n".join(f"{name}:\n{result}" for name, result in job["results"].items())[-12_000:]


def member_cwd(member_name: str) -> Path:
    if member_name.startswith("Coder-"):
        index = member_name.split("-", 1)[1]
        path = AGENTS_WORK_DIR / f"coder-{index}"
        path.mkdir(parents=True, exist_ok=True)
        return path
    if member_name == "Reviewer":
        return AGENTS_WORK_DIR
    return WORKSPACE_DIR


def append_job_log(job: dict[str, Any], stage: str, member: str, message: str) -> None:
    entry = {
        "timestamp": now_iso(),
        "stage": stage,
        "member": member,
        "message": sanitize(message),
    }
    job["logs"].append(entry)
    job["logs"] = job["logs"][-500:]
    log_line(f"{job['id']} {stage}/{member}: {entry['message']}")


async def run_agh_member(job: dict[str, Any], stage_name: str, member: dict[str, Any]) -> str:
    member_name = member["name"]
    cwd = member_cwd(member_name)
    prompt = (
        "Tu participes à un workflow de développement multi-agents AGH.\n"
        f"Stage : {stage_name}\nMembre : {member_name}\n"
        f"{member['task']}\n"
        f"Résultats des étapes précédentes :\n{previous_results(job) or 'Aucun'}\n"
        "Lis le fichier persona indiqué s'il existe. Travaille uniquement dans ton dossier assigné. "
        "Ne modifie pas les fichiers de l'application ClaudeVoanh, ne commit rien et ne fasse aucune action externe. "
        "Termine par un rapport concis avec les fichiers produits et les vérifications exécutées."
    )
    append_job_log(job, stage_name, member_name, "Démarrage de la session AGH.")
    env = os.environ.copy()
    env["AGH_HOME"] = str(ROOT / ".agh-home")
    env["AGNES_PROFILE"] = "local-dev"
    env["AGNES_LOCALE"] = "zh-CN"
    env["AGH_TELEMETRY_DISABLED"] = "1"
    command = [
        *agh_node_command(),
        str(HARNESS_DIR / "agnes.mjs"),
        "--cwd",
        str(cwd),
        "--permission",
        "full-access",
        "-p",
        "--mode",
        "text",
        "--timeout",
        "1800",
        prompt,
    ]
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=str(HARNESS_DIR),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except Exception as exc:
        append_job_log(job, stage_name, member_name, f"Lancement AGH impossible : {exc}")
        raise
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=1_900)
    except asyncio.TimeoutError:
        process.kill()
        await process.communicate()
        append_job_log(job, stage_name, member_name, "Délai AGH de 1800 secondes dépassé.")
        raise RuntimeError(f"AGH a expiré pour {member_name}")
    output = sanitize((stdout + stderr).decode("utf-8", errors="replace"))
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "-", f"{stage_name}-{member_name}")
    (LOGS_DIR / f"{job['id']}-{safe_name}.log").write_text(output, encoding="utf-8")
    if process.returncode != 0:
        append_job_log(job, stage_name, member_name, f"Échec AGH (code {process.returncode}) : {output[-1200:]}")
        raise RuntimeError(f"AGH a échoué pour {member_name} avec le code {process.returncode}")
    append_job_log(job, stage_name, member_name, "Session AGH terminée.")
    return output[-4_000:] or "Terminé sans sortie."


async def run_stage(job: dict[str, Any], stage: dict[str, Any]) -> None:
    stage_state = next(item for item in job["stages"] if item["name"] == stage["name"])
    stage_state["status"] = "running"
    append_job_log(job, stage["name"], "orchestrator", "Étape démarrée.")
    results = await asyncio.gather(
        *(run_agh_member(job, stage["name"], member) for member in stage["members"]),
        return_exceptions=True,
    )
    failures = [result for result in results if isinstance(result, Exception)]
    if failures:
        stage_state["status"] = "failed"
        raise RuntimeError(str(failures[0]))
    for member, result in zip(stage["members"], results):
        job["results"][member["name"]] = str(result)
        stage_state["members"][member["name"]] = "completed"
    stage_state["status"] = "completed"
    append_job_log(job, stage["name"], "orchestrator", "Étape terminée.")


async def run_job(job_id: str) -> None:
    job = JOBS[job_id]
    try:
        health = await hub_health()
        if not health.get("online"):
            raise RuntimeError("le hub Agnes est hors ligne")
        for stage in job["workflow"]["stages"]:
            await run_stage(job, stage)
        job["status"] = "completed"
        append_job_log(job, "workflow", "orchestrator", "Workflow terminé avec succès.")
    except Exception as exc:
        job["status"] = "failed"
        job["error"] = sanitize(str(exc))
        append_job_log(job, "workflow", "orchestrator", f"Workflow en échec : {exc}")
    finally:
        job["updated_at"] = now_iso()


def start_job(job: dict[str, Any]) -> None:
    task = asyncio.create_task(run_job(job["id"]))
    JOB_TASKS.add(task)
    task.add_done_callback(JOB_TASKS.discard)


def public_job(job: dict[str, Any]) -> dict[str, Any]:
    return json.loads(sanitize(json.dumps(job, ensure_ascii=False)))


@app.get("/", response_class=FileResponse)
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.post("/api/keys")
async def save_keys(payload: KeyInput) -> dict[str, Any]:
    provided, accepted, rejected = parse_key_lines(payload.text)
    if not provided:
        raise HTTPException(status_code=400, detail="Aucune clé non vide fournie.")
    if accepted:
        write_keys(read_keys() + accepted)
    synced = 0
    warning = None
    try:
        preparation = await HubClient().prepare(read_keys())
        synced = int(preparation["synced"])
    except Exception as exc:
        warning = sanitize(str(exc))
    return {
        "accepted": len(accepted),
        "provided": len(provided),
        "rejected": rejected,
        "total_stored": len(read_keys()),
        "hub_synced": synced,
        "warning": warning,
    }


@app.get("/api/keys")
async def list_keys() -> dict[str, Any]:
    keys = read_keys()
    return {
        "count": len(keys),
        "keys": [{"line": index, "masked": mask_key(key)} for index, key in enumerate(keys, start=1)],
    }


@app.post("/api/workflow", status_code=202)
async def create_workflow(payload: WorkflowInput) -> dict[str, Any]:
    task = payload.task.strip()
    if not task:
        raise HTTPException(status_code=422, detail="La tâche ne peut pas être vide.")
    keys = read_keys()
    if not keys:
        raise HTTPException(status_code=409, detail="Enregistre au moins une clé Agnes avant de lancer un workflow.")
    health = await hub_health()
    if not health.get("online"):
        raise HTTPException(status_code=409, detail="Le hub Agnes est hors ligne sur 127.0.0.1:4142.")
    harness = await harness_status()
    if not harness["cli_ready"] or not harness["node_supported"]:
        raise HTTPException(
            status_code=409,
            detail="AGH n'est pas prêt : vérifie Node.js 24.10+ et le build dans vendor/agnes-harness/.",
        )
    try:
        await HubClient().prepare(keys)
    except Exception as exc:
        raise HTTPException(status_code=409, detail=f"Préparation du hub impossible : {sanitize(str(exc))}")
    job_id = uuid.uuid4().hex
    stages = build_workflow(task, payload.agents)
    job = {
        "id": job_id,
        "status": "queued",
        "task": task,
        "agents": payload.agents,
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "workflow": {"stages": stages},
        "stages": [
            {
                "name": stage["name"],
                "status": "pending",
                "members": {member["name"]: "pending" for member in stage["members"]},
            }
            for stage in stages
        ],
        "results": {},
        "logs": [],
        "error": None,
    }
    JOBS[job_id] = job
    start_job(job)
    return {"id": job_id, "status": job["status"], "workflow": job["workflow"]}


@app.get("/api/workflow/{job_id}")
async def get_workflow(job_id: str) -> dict[str, Any]:
    job = JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Workflow introuvable.")
    return public_job(job)


@app.get("/api/status")
async def system_status() -> dict[str, Any]:
    hub = await hub_health()
    harness = await harness_status()
    config = load_hub_config()
    return {
        "hub": hub,
        "harness": harness,
        "keys": {"stored": len(read_keys()), "active": int(hub.get("accounts", 0))},
        "ports": {
            "hub": int(config.get("port", 4142)),
            "web": int(config.get("web_port", 5000)),
            "harness": int(config.get("harness_port", 4180)),
        },
    }


@app.on_event("shutdown")
async def shutdown() -> None:
    for task in list(JOB_TASKS):
        task.cancel()


if __name__ == "__main__":
    config = load_hub_config()
    uvicorn.run(app, host="127.0.0.1", port=int(config.get("web_port", 5000)), log_level="info")
