"""Integration tests drive the REAL demo stack (docker compose + demo production server). No mocks.

    ./infrastructure/scripts/init-storage.sh && ./infrastructure/demo/setup-demo.sh
    docker compose -f docker-compose.yml -f docker-compose.demo.yml up -d --build
    DEMO_STACK=1 pytest tests/integration
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ["docker", "compose", "-f", str(ROOT / "docker-compose.yml"), "-f", str(ROOT / "docker-compose.demo.yml")]
TERMINAL = {"COMPLETED", "COMPLETED_WITH_WARNINGS", "FAILED", "CANCELLED", "QUARANTINED"}


def dc(*args: str, input_: str | None = None, check: bool = True, timeout: int = 600) -> subprocess.CompletedProcess:
    return subprocess.run([*COMPOSE, *args], cwd=ROOT, input=input_, capture_output=True, text=True, check=check, timeout=timeout)


def bc(*args: str, check: bool = False, timeout: int = 900) -> subprocess.CompletedProcess:
    return dc("exec", "-T", "worker", "backup-center", *args, check=check, timeout=timeout)


def env_value(key: str) -> str:
    for line in (ROOT / ".env").read_text().splitlines():
        if line.startswith(key + "="):
            return line.split("=", 1)[1]
    raise KeyError(key)


def backup_root() -> Path:
    return Path(env_value("BACKUP_ROOT"))


def job_info(job_id: str) -> dict:
    out = bc("jobs", "show", job_id, check=True).stdout
    return json.loads(out[out.index("{") :])


def job_state(job_id: str) -> str:
    out = bc("jobs", "show", job_id, check=True).stdout
    return json.loads(out[out.index("{") :])["state"]


def start_backup() -> str:
    out = bc("run", "--source", "production-01", "--no-wait", check=True).stdout
    return out.split("job ")[1].split(" ")[0]


def wait_for(job_id: str, states: set[str], timeout: float = 300, interval: float = 0.4) -> str:
    t0 = time.time()
    state = ""
    while time.time() - t0 < timeout:
        state = job_state(job_id)
        if state in states:
            return state
        time.sleep(interval)
    raise AssertionError(f"job {job_id} stuck in {state}, wanted {states}")


def run_backup(timeout: float = 400) -> tuple[str, str]:
    jid = start_backup()
    return jid, wait_for(jid, TERMINAL, timeout)


def snapshots() -> list[str]:
    out = bc("snapshots", "list", "--limit", "500", check=True).stdout
    return [ln.split()[0] for ln in out.splitlines() if ln.strip()]


def set_fault(name: str) -> None:
    (backup_root() / "data" / "demo_fault").write_text(name)


def prod(*cmd: str, check: bool = True) -> subprocess.CompletedProcess:
    return dc("exec", "-T", "demo-prod", *cmd, check=check)


def api(method: str, path: str, body: dict | None = None, user: str = "itest") -> tuple[int, object]:
    """Call the API from inside the api container (it is not published) using a real login session."""
    script = (
        "import httpx,json,sys\n"
        "a=json.load(sys.stdin)\n"
        "c=httpx.Client(base_url='http://127.0.0.1:8000/api/v1')\n"
        "r=c.post('/auth/login',json={'username':a['user'],'password':'integration-test-pass-1'})\n"
        "c.headers['X-CSRF-Token']=r.json()['csrf_token'] if r.status_code==200 else ''\n"
        "q=c.request(a['m'],a['p'],json=a['b'])\n"
        "print(json.dumps([q.status_code, q.json() if q.headers.get('content-type','').startswith('application/json') else q.text[:2000]]))\n"
    )
    for attempt in range(4):
        res = dc("exec", "-T", "api", "python", "-c", script, input_=json.dumps({"user": user, "m": method, "p": path, "b": body}), check=False)
        if res.returncode == 0:
            break
        time.sleep(3)  # the api container may be restarting
    else:
        raise AssertionError(f"api helper failed: {res.stderr[-800:]}")
    code, data = json.loads(res.stdout.strip().splitlines()[-1])
    return code, data


@pytest.fixture(scope="session", autouse=True)
def stack():
    if os.environ.get("DEMO_STACK") != "1":
        pytest.skip("set DEMO_STACK=1 with the demo stack running", allow_module_level=True)
    ps = dc("ps", "--format", "{{.Service}} {{.Status}}", check=True).stdout
    for svc in ("worker", "scheduler", "api", "restore-db", "demo-prod"):
        assert any(line.startswith(svc + " ") and "Up" in line for line in ps.splitlines()), f"{svc} is not running:\n{ps}"
    bc("admin", "create-user", "itest", "--role", "admin", "--password", "integration-test-pass-1")  # idempotent: fails harmlessly if present
    yield


@pytest.fixture(autouse=True)
def clean_state():
    """Each test starts from: no active job, no pending fault, healthy production server."""
    (backup_root() / "data" / "demo_fault").unlink(missing_ok=True)
    prod("sh", "-c", "chmod 755 /var/backups/application /var/www/application/media; rm -f /var/www/application/media/big.bin", check=False)
    for _ in range(60):
        out = bc("jobs", "list", "--limit", "5").stdout
        if not any(s in out for s in ("QUEUED", "RETRYING", "PREFLIGHT", "FILE_TRANSFER", "DATABASE_BACKUP", "SOURCE_PREPARATION", "CHECKSUM", "ARCHIVE", "RESTORE_TEST", "REPOSITORY_COMMIT")):
            break
        time.sleep(1)
    yield
    (backup_root() / "data" / "demo_fault").unlink(missing_ok=True)
