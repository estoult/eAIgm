"""End-to-end smoke test against a running app + the fake LLM server.

Spawns:
  * tools/fake_llm_server.py  on 127.0.0.1:8799  (OpenAI-compatible fake)
  * run.py                    on 127.0.0.1:8765  (the actual app)
with an isolated GM_DATA_DIR under the scratch folder, then verifies:

  1. health + static frontend are served
  2. settings round-trip with a masked key
  3. connection test reports the fake model
  4. campaign creation seeds the memory files
  5. a real SSE turn runs the full loop: model -> tool call (GM creates a
     memory file) -> tool result -> final multi-message narration
  6. the GM-created file, messages and change log are persisted
  7. after killing and restarting the app, everything survives (restart test)

Exit code 0 = all checks passed.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

PROJECT_ROOT = Path(__file__).resolve().parent.parent
VENV_PY = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"
FAKE_PORT = 8799
APP_PORT = 8765
FAKE_BASE = f"http://127.0.0.1:{FAKE_PORT}/v1"
APP_BASE = f"http://127.0.0.1:{APP_PORT}"

SCRATCH = Path(os.environ.get("TMPDIR", Path.home() / "AppData" / "Local" / "Temp"))
DATA_DIR = SCRATCH / "smoke-gm-data"

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    if cond:
        PASSED.append(name)
        print(f"  ✓ {name}")
    else:
        FAILED.append(name)
        print(f"  ✗ {name}  {extra}")


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex(("127.0.0.1", port)) == 0


def wait_port(port: int, timeout: float = 30.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if port_open(port):
            return True
        time.sleep(0.3)
    return False


def spawn(script: Path, port: int, env_extra: dict | None = None) -> subprocess.Popen:
    env = dict(os.environ)
    env["GM_DATA_DIR"] = str(DATA_DIR)
    if env_extra:
        env.update(env_extra)
    return subprocess.Popen(
        [str(VENV_PY), str(script), "--port", str(port)],
        cwd=str(PROJECT_ROOT), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
    )


def read_sse(response) -> list[tuple[str, dict]]:
    events = []
    buf = ""
    for chunk in response.iter_text():
        buf += chunk
        while "\n\n" in buf:
            frame, buf = buf.split("\n\n", 1)
            name, data = "message", ""
            for line in frame.split("\n"):
                if line.startswith("event:"):
                    name = line[6:].strip()
                elif line.startswith("data:"):
                    data += line[5:].strip()
            if data:
                try:
                    events.append((name, json.loads(data)))
                except json.JSONDecodeError:
                    events.append((name, {"raw": data}))
    return events


def main() -> int:
    if DATA_DIR.exists():
        import shutil
        shutil.rmtree(DATA_DIR, ignore_errors=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    fake = subprocess.Popen(
        [str(VENV_PY), str(PROJECT_ROOT / "tools" / "fake_llm_server.py")],
        cwd=str(PROJECT_ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    app = spawn(PROJECT_ROOT / "run.py", APP_PORT)

    try:
        print(f"== waiting for servers (fake :{FAKE_PORT}, app :{APP_PORT}) ==")
        if not wait_port(FAKE_PORT) or not wait_port(APP_PORT):
            print("FATAL: servers did not come up")
            return 1

        client = httpx.Client(base_url=APP_BASE, timeout=30.0)

        print("== 1. health + frontend ==")
        r = client.get("/api/health")
        check("health ok", r.status_code == 200 and r.json().get("ok") is True, r.text)
        r = client.get("/")
        check("frontend served", r.status_code == 200 and "Evolving AI Game Master" in r.text)
        r = client.get("/js/app.js")
        check("frontend js served", r.status_code == 200 and "streamTurn" in r.text)

        print("== 2. settings ==")
        r = client.put("/api/settings", json={"section": "llm", "values": {
            "base_url": FAKE_BASE, "model": "fake-gm", "api_key": "***"}})
        view = r.json()
        check("settings saved & masked",
              r.status_code == 200 and view["llm"]["api_key"] == ""
              and view["llm"]["api_key_set"] is True
              and "smoke" not in json.dumps(view))

        print("== 3. connection test ==")
        r = client.post("/api/settings/test")
        check("connection test finds model",
              r.status_code == 200 and r.json().get("model_present") is True, r.text)

        print("== 4. campaign creation ==")
        r = client.post("/api/campaigns", json={
            "name": "Smoke Campaign",
            "character_name": "Wren",
            "character_description": "A lamplighter with a sharp eye for detail.",
            "premise": "A melancholic coastal town where the lamps never quite go out.",
            "themes": ["melancholy", "slow burn"],
        })
        check("campaign created", r.status_code == 200, r.text)
        slug = r.json()["slug"]
        r = client.get(f"/api/campaigns/{slug}/state")
        state = r.json()
        check("player seeded", state["player"] and state["player"]["name"] == "Wren")
        r = client.get(f"/api/campaigns/{slug}/file", params={"path": "World/premise.md"})
        check("premise file seeded", r.status_code == 200 and "lamps" in r.json()["file"]["content"])

        print("== 5. full turn with tool call (SSE) ==")
        with client.stream("POST", f"/api/campaigns/{slug}/turns",
                           json={"text": "I walk to the keeper's hut and knock."},
                           timeout=60.0) as r:
            turn_status = r.status_code
            events = read_sse(r)
        check("turn stream 200", turn_status == 200, str(turn_status))
        names = [n for n, _ in events]
        tool_events = [d for n, d in events if n == "tool"]
        done = [d for n, d in events if n == "done"]
        check("delta events streamed", "delta" in names)
        check("tool event: create_memory_file",
              any(t.get("name") == "create_memory_file" and t.get("ok") for t in tool_events),
              str(tool_events))
        check("turn completed", bool(done) and done[0].get("status") == "complete",
              str(done))
        check("two model iterations", bool(done) and done[0].get("iterations") == 2,
              str(done))
        check("multi-message turn", bool(done) and done[0].get("messages_written") == 2,
              str(done))

        print("== 6. persistence of GM work ==")
        r = client.get(f"/api/campaigns/{slug}/file",
                       params={"path": "Characters/smoke-npc.md"})
        check("GM-created file exists", r.status_code == 200
              and "Smoke Test Keeper" in r.json()["file"]["content"], r.text)
        r = client.get(f"/api/campaigns/{slug}/messages")
        msgs = r.json()["messages"]
        check("messages persisted",
              [m["role"] for m in msgs] == ["player", "gm", "gm"], str([m["role"] for m in msgs]))
        r = client.get(f"/api/campaigns/{slug}/changes")
        changes = r.json()["changes"]
        check("change log records GM create",
              any(c["author"] == "gm" and c["op"] == "create"
                  and c["path"] == "Characters/smoke-npc.md" for c in changes),
              str(changes))
        check("turn state idle",
              client.get(f"/api/campaigns/{slug}/turn-state").json()["state"] == "idle")

        client.close()
        print("== 7. restart persistence ==")
        app.terminate()
        app.wait(timeout=15)
        time.sleep(0.5)
        app = spawn(PROJECT_ROOT / "run.py", APP_PORT)
        if not wait_port(APP_PORT):
            check("app restarted", False)
            return 1
        check("app restarted", True)
        client = httpx.Client(base_url=APP_BASE, timeout=30.0)
        r = client.get("/api/campaigns")
        check("campaign listed after restart", any(c["slug"] == slug for c in r.json()))
        r = client.get(f"/api/campaigns/{slug}/messages")
        check("messages survive restart", len(r.json()["messages"]) == 3)
        r = client.get(f"/api/campaigns/{slug}/file",
                       params={"path": "Characters/smoke-npc.md"})
        check("GM file survives restart", r.status_code == 200)
        r = client.get(f"/api/campaigns/{slug}/state")
        check("state survives restart & is idle",
              r.json()["turn_state"] == "idle")
        client.close()

    finally:
        for proc in (app, fake):
            try:
                proc.terminate()
                proc.wait(timeout=10)
            except Exception:
                proc.kill()

    print()
    print(f"RESULT: {len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        print("Failed checks:")
        for name in FAILED:
            print(f"  - {name}")
        return 1
    print("SMOKE TEST PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())