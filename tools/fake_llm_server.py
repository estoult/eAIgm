"""A minimal OpenAI-compatible fake LLM server for end-to-end smoke tests.

No API credits, no network: it deterministically exercises the full turn loop.

Scenario (stateless, driven by the request itself):
  * First chat request of a turn (no tool message in history) and tools are
    offered  -> responds with a tool call creating Characters/smoke-npc.md.
  * Any request that already contains a tool result -> responds with final
    narrative content.
  * stream=true -> proper SSE deltas (content and tool-call variants).

Run:  .venv/Scripts/python tools/fake_llm_server.py   (port 8799)
"""
from __future__ import annotations

import json
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI(title="Fake OpenAI-compatible LLM")

MODEL = "fake-gm"

TOOL_CALL = {
    "id": "call_smoke_1",
    "type": "function",
    "function": {
        "name": "create_memory_file",
        "arguments": json.dumps({
            "path": "Characters/smoke-npc.md",
            "content": "# The Smoke Test Keeper\n\nA figure of pure verification. Appears once, proves the loop works, retires.\n",
            "frontmatter": {"type": "character", "name": "The Smoke Test Keeper"},
        }),
    },
}

FINAL_CONTENT = ("The lantern gutters as the door closes behind you. Somewhere in the "
                 "backs of the room, a chair scrapes — someone was waiting.\n\n---\n\n"
                 "\"You found the letter,\" the keeper says. It is not a question.")


def _has_tool_result(messages) -> bool:
    return any(m.get("role") == "tool" for m in messages or [])


def _completion(payload: dict, *, stream: bool):
    messages = payload.get("messages") or []
    finish = "tool_calls" if (not _has_tool_result(messages) and payload.get("tools")) else "stop"
    message = {"role": "assistant", "content": None if finish == "tool_calls" else FINAL_CONTENT}
    if finish == "tool_calls":
        message["tool_calls"] = [TOOL_CALL]
    completion_id = "chatcmpl-" + uuid.uuid4().hex[:12]

    if not stream:
        return JSONResponse({
            "id": completion_id,
            "object": "chat.completion",
            "model": payload.get("model", MODEL),
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
        })

    def sse():
        def frame(delta: dict, finish_reason=None):
            chunk = {"id": completion_id, "object": "chat.completion.chunk",
                     "model": payload.get("model", MODEL),
                     "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]}
            return f"data: {json.dumps(chunk)}\n\n"

        if finish == "tool_calls":
            # stream the tool call in two argument fragments, like real providers
            yield frame({"tool_calls": [{"index": 0, "id": TOOL_CALL["id"],
                                         "type": "function",
                                         "function": {"name": TOOL_CALL["function"]["name"],
                                                      "arguments": ""}}]})
            args = TOOL_CALL["function"]["arguments"]
            half = len(args) // 2
            yield frame({"tool_calls": [{"index": 0, "function": {"arguments": args[:half]}}]})
            yield frame({"tool_calls": [{"index": 0, "function": {"arguments": args[half:]}}]})
            yield frame({}, finish_reason="tool_calls")
        else:
            for piece in _word_chunks(FINAL_CONTENT):
                yield frame({"content": piece})
            yield frame({}, finish_reason="stop")
        yield "data: [DONE]\n\n"

    return StreamingResponse(sse(), media_type="text/event-stream")


def _word_chunks(text_: str, size: int = 24):
    for i in range(0, len(text_), size):
        yield text_[i:i + size]


@app.get("/v1/models")
def models():
    return {"object": "list", "data": [{"id": MODEL, "object": "model", "owned_by": "fake"}]}


@app.post("/v1/chat/completions")
async def chat(request: Request):
    payload = await request.json()
    return _completion(payload, stream=bool(payload.get("stream")))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8799, log_level="warning")