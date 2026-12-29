"""Optional validation against a REAL OpenAI-compatible endpoint.

Default target: the local Strata server (qwen4-35b-a3b-ud-iq3_xxs), using the
API key from the Hermes .env — the key is read but never printed.

Runs one real GM turn inside an isolated data dir and reports:
  * connection test result
  * what the model actually did (narration, tool calls, memory writes)

Usage:  .venv/Scripts/python tools/real_model_test.py
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
PY = ROOT / ".venv" / "Scripts" / "python.exe"
APP_PORT = 8766
BASE = f"http://127.0.0.1:{APP_PORT}"
DATA = Path(os.environ.get("TMPDIR", Path.home() / "AppData" / "Local" / "Temp")) / "real-gm-data"

STRATA_URL = "http://127.0.0.1:8080/v1"
STRATA_MODEL = "qwen4-35b-a3b-ud-iq3_xxs"
ENV_PATH = Path(r"C:\Users\admin\AppData\Local\hermes\.env")
ENV_VAR = "HERMES_PROVIDER_STRATA_LOCAL_DBCFCBDE_API_KEY"


def read_key() -> str:
    for line in open(ENV_PATH, encoding="utf-8-sig"):
        name, _, value = line.strip().partition("=")
        if name == ENV_VAR:
            return value.strip().strip('"').strip("'")
    raise SystemExit(f"{ENV_VAR} not found in {ENV_PATH}")


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex(("127.0.0.1", port)) == 0


def read_sse(response) -> list[tuple[str, dict]]:
    events, buf = [], ""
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
    key = read_key()
    if DATA.exists():
        shutil.rmtree(DATA, ignore_errors=True)
    DATA.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ, GM_DATA_DIR=str(DATA))
    app = subprocess.Popen([str(PY), str(ROOT / "run.py"), "--port", str(APP_PORT)],
                           cwd=str(ROOT), env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.time() + 30
        while not port_open(APP_PORT) and time.time() < deadline:
            time.sleep(0.3)
        if not port_open(APP_PORT):
            print("FATAL: app did not start")
            return 1

        client = httpx.Client(base_url=BASE, timeout=300.0)
        print("== configuring real endpoint ==")
        r = client.put("/api/settings", json={"section": "llm", "values": {
            "base_url": STRATA_URL, "model": STRATA_MODEL,
            "api_key": key, "max_tokens": 1500, "context_budget": 16000}})
        assert r.status_code == 200, r.text

        r = client.post("/api/settings/test")
        report = r.json()
        print(f"connection test: reachable={report.get('reachable')} "
              f"model_present={report.get('model_present')}")

        r = client.post("/api/campaigns", json={
            "name": "Real Model Test",
            "character_name": "Vesper",
            "character_description": "A traveling lamplighter, curious and cautious.",
            "premise": "A melancholic coastal town where the fog keeps secrets and the "
                       "lamps never quite go out. Slow, atmospheric exploration.",
            "themes": ["melancholy", "slow burn", "fog"],
        })
        slug = r.json()["slug"]
        print(f"campaign: {slug}")

        print("== one real GM turn (this can take a while on first token) ==")
        t0 = time.time()
        with client.stream("POST", f"/api/campaigns/{slug}/turns", json={
            "text": "I sit at the corner table of the tavern and listen to the "
                    "conversations around me."}) as r:
            status = r.status_code
            events = read_sse(r)
        elapsed = time.time() - t0
        print(f"HTTP {status} in {elapsed:.1f}s")

        tools = [d for n, d in events if n == "tool"]
        done = [d for n, d in events if n == "done"]
        errs = [d for n, d in events if n == "error"]
        print(f"events: {len(events)} | deltas={sum(1 for n,_ in events if n=='delta')} "
              f"tools={len(tools)} errors={len(errs)}")
        for t in tools:
            print(f"  tool: {t.get('name')} ok={t.get('ok')} :: {str(t.get('detail'))[:140]}")
        if errs:
            for e in errs:
                print("  ERROR EVENT:", str(e.get("message"))[:300])
        if done:
            d = done[0]
            print(f"done: status={d.get('status')} iterations={d.get('iterations')} "
                  f"messages={d.get('messages_written')} tools={d.get('tool_calls')}")
            if d.get("error"):
                print("  done.error:", str(d["error"])[:300])

        msgs = client.get(f"/api/campaigns/{slug}/messages").json()["messages"]
        gm = [m for m in msgs if m["role"] == "gm"]
        print(f"\n== GM narration ({len(gm)} message(s)) ==")
        for m in gm:
            print("-" * 60)
            print(m["content"][:900])
        changes = client.get(f"/api/campaigns/{slug}/changes").json()["changes"]
        gm_changes = [c for c in changes if c["author"] == "gm"]
        print(f"\nGM memory changes this turn: {len(gm_changes)}")
        for c in gm_changes:
            print(f"  [{c['op']}] {c['path']} :: {str(c.get('detail'))[:100]}")
        client.close()
        return 0 if (done and done[0].get("status") == "complete") else 1
    finally:
        try:
            app.terminate()
            app.wait(timeout=10)
        except Exception:
            app.kill()


if __name__ == "__main__":
    raise SystemExit(main())