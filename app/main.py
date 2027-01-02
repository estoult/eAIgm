"""FastAPI application: REST API, SSE turn streaming, and the static frontend.

Single-user, local-first design. The API key lives in data/settings.json and
is never returned in full (only a masked hint), never logged, and never
included in error messages. Memory-file mutations by the player are rejected
with 409 while a GM turn is active (the lock is enforced here, not just in
the UI). Every request closes its database connection (campaign_scope) so
campaign directories stay deletable on Windows.
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import zipfile
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .campaigns import CampaignService
from .archivist import ArchivistPass
from .memory_files import (FileConflictError, FileExistsError, MemoryError,
                           PathSafetyError)
from .paths import ensure_data_dir
from .providers.images import make_chat_provider, make_image_provider
from .settings import SettingsStore
from .turn_engine import TurnEngine, TurnBusy

STATIC_DIR = Path(__file__).resolve().parent / "static"
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
MAX_TURN_TEXT = 20000


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_data_dir()
    # Crash recovery: stale 'running' turns from a previous process are marked
    # interrupted and memory locks released — once, at startup.
    service = CampaignService()
    service.recover_all()
    app.state.settings = SettingsStore()
    app.state.service = service
    app.state.engines = {}
    app.state.archivists = {}
    yield
    for engine in list(app.state.engines.values()):
        engine.cancel()
    for archivist in list(app.state.archivists.values()):
        archivist.cancel()


app = FastAPI(title="An Evolving AI Game Master", version=__version__, lifespan=lifespan)


# --------------------------------------------------------------------- helpers

def _service(request: Request) -> CampaignService:
    return request.app.state.service


def _settings(request: Request) -> SettingsStore:
    return request.app.state.settings


def open_campaign(request: Request, slug: str):
    try:
        return _service(request).open(slug)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"No campaign '{slug}'")


@contextmanager
def campaign_scope(request: Request, slug: str):
    """Open a campaign for the duration of a request, always closing it after."""
    campaign = open_campaign(request, slug)
    try:
        yield campaign
    finally:
        campaign.close()


def require_idle(campaign) -> None:
    state = campaign.db.turn_state
    if state != "idle":
        raise HTTPException(status_code=409, detail={
            "error": "turn_active",
            "state": state,
            "detail": "Memory editing is locked while the GM is active. "
                      "You can still read and inspect everything.",
        })


def _memory_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, FileConflictError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, FileExistsError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, (PathSafetyError, MemoryError, ValueError)):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, FileNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    return HTTPException(status_code=500, detail=f"Unexpected error: {type(exc).__name__}")


# Dialogs created at or after this release carry fully turn-associated file
# versions (the archivist records against the turn that triggered it), so they
# can be safely cascade-deleted. Older dialogs may contain notes that were never
# versioned; deleting those is refused unless their range is version-clean.
VERSIONED_ERAS_SINCE = "2027-01-02T00:00:00+00:00"


def _campaign_info(campaign) -> dict:
    return {"slug": campaign.slug, "name": campaign.name,
            "created_at": campaign.created_at, "turn_state": campaign.db.turn_state}


def _sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# ---------------------------------------------------------------------- meta

@app.get("/api/health")
def health():
    return {"ok": True, "version": __version__}


# ------------------------------------------------------------------ settings

@app.get("/api/settings")
def get_settings(request: Request):
    return _settings(request).masked_view()


@app.put("/api/settings")
def put_settings(request: Request, body: dict):
    section = body.get("section")
    values = body.get("values")
    if section not in ("llm", "image", "turn", "context"):
        raise HTTPException(status_code=400, detail="section must be one of: llm, image, turn, context")
    if not isinstance(values, dict):
        raise HTTPException(status_code=400, detail="values must be an object")
    store = _settings(request)
    try:
        store.update(section, values)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return store.masked_view()


@app.post("/api/settings/test")
async def test_settings(request: Request):
    cfg = _settings(request).load()
    provider = make_chat_provider(cfg)
    if provider is None:
        raise HTTPException(status_code=400,
                            detail="Configure base_url and model in Settings first.")
    try:
        report = await provider.test_connection()
    finally:
        client = getattr(provider, "_client", None)
        if client is not None:
            await client.aclose()
    return report  # already sanitized by the provider; never contains the key


# ----------------------------------------------------------------- campaigns

@app.get("/api/campaigns")
def list_campaigns(request: Request):
    return _service(request).list_campaigns()


@app.post("/api/campaigns")
def create_campaign(request: Request, body: dict):
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Campaign name is required")
    character_name = (body.get("character_name") or "").strip() or "The Player"
    campaign = _service(request).create(
        name=name,
        character_name=character_name,
        character_description=body.get("character_description") or "",
        premise=body.get("premise") or "",
        themes=body.get("themes") if isinstance(body.get("themes"), list) else None,
    )
    try:
        return _campaign_info(campaign)
    finally:
        campaign.close()


@app.delete("/api/campaigns/{slug}")
def delete_campaign(request: Request, slug: str, confirm: bool = False):
    try:
        _service(request).delete(slug, confirm=confirm)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"No campaign '{slug}'")
    except (ValueError, PermissionError, OSError) as exc:
        raise HTTPException(status_code=400, detail=f"Delete failed: {exc}")
    return {"ok": True}


@app.get("/api/campaigns/{slug}/export")
def export_campaign(request: Request, slug: str):
    service = _service(request)
    tmp = tempfile.NamedTemporaryFile(prefix=f"{slug}-", suffix=".zip", delete=False)
    tmp.close()
    try:
        service.export(slug, tmp.name)
    except FileNotFoundError:
        os.unlink(tmp.name)
        raise HTTPException(status_code=404, detail=f"No campaign '{slug}'")
    except Exception as exc:
        os.unlink(tmp.name)
        raise HTTPException(status_code=500, detail=f"Export failed: {type(exc).__name__}")
    from starlette.background import BackgroundTask
    return FileResponse(tmp.name, media_type="application/zip",
                        filename=f"{slug}.zip",
                        background=BackgroundTask(os.unlink, tmp.name))


@app.post("/api/campaigns/import")
async def import_campaign(request: Request, file: UploadFile):
    data = await file.read()
    tmp = tempfile.NamedTemporaryFile(prefix="import-", suffix=".zip", delete=False)
    campaign = None
    try:
        tmp.write(data)
        tmp.close()
        if not zipfile.is_zipfile(tmp.name):
            raise HTTPException(status_code=400, detail="Not a valid zip archive")
        campaign = _service(request).import_zip(tmp.name)
        return _campaign_info(campaign)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        if campaign is not None:
            campaign.close()
        if os.path.exists(tmp.name):
            os.unlink(tmp.name)


@app.get("/api/campaigns/{slug}")
def get_campaign(request: Request, slug: str):
    with campaign_scope(request, slug) as campaign:
        return _campaign_info(campaign)


@app.get("/api/campaigns/{slug}/state")
def get_state(request: Request, slug: str):
    with campaign_scope(request, slug) as campaign:
        return campaign.get_state()


@app.get("/api/campaigns/{slug}/messages")
def get_messages(request: Request, slug: str, after: int = 0, limit: int | None = None):
    with campaign_scope(request, slug) as campaign:
        rows = campaign.db.messages(after_id=after, limit=limit)
        max_ver = campaign.db.max_version_created_at()
        for row in rows:
            # A player dialog is deletable when its era is fully turn-associated
            # (VERSIONED_ERAS_SINCE) or when nothing at all was written after it
            # (version-clean: a rollback would have no notes to revert).
            row["deletable"] = (
                row["role"] == "player"
                and (row["created_at"] >= VERSIONED_ERAS_SINCE
                     or max_ver is None or max_ver < row["created_at"])
            )
        return {"messages": rows, "last_id": campaign.db.last_message_id()}


@app.delete("/api/campaigns/{slug}/messages/{message_id}")
def delete_message(request: Request, slug: str, message_id: int, confirm: bool = False):
    """Cascade-delete a player dialog and everything below it.

    The campaign notebook is reverted to its state at that point: files written
    after the dialog go back to their previous version, files created after it
    are removed, and version/change/tool-call rows after it are pruned.
    """
    if not confirm:
        raise HTTPException(status_code=400, detail="confirm=true is required")
    with campaign_scope(request, slug) as campaign:
        require_idle(campaign)
        db = campaign.db
        msg = db.get_message(message_id)
        if msg is None:
            raise HTTPException(status_code=404, detail="No such message")
        if msg["role"] != "player":
            raise HTTPException(status_code=409,
                                detail="Only player dialogs can be deleted")
        cutoff = msg["created_at"]
        max_ver = db.max_version_created_at()
        version_clean = max_ver is None or max_ver < cutoff
        if cutoff < VERSIONED_ERAS_SINCE and not version_clean:
            raise HTTPException(status_code=409, detail=(
                "This dialog predates per-turn version tracking, so the story "
                "notes written after it cannot be safely reverted. Only newer "
                "dialogs — or dialogs with no notes written after them — can "
                "be deleted."))

        # Plan the notebook revert BEFORE touching anything.
        turn = db.turn_for_player_message(message_id)
        affected = db.paths_modified_since(cutoff)
        restore: dict[str, str] = {}
        for p in affected:
            content = db.latest_version_before(p, cutoff)
            if content is not None:
                restore[p] = content
        remove_files = [p for p in affected if p not in restore]

        # Delete the conversation and the versioned records. tool_calls carry a
        # foreign key to turns, so they are pruned before the turns go.
        n_msgs = db.delete_messages_from(message_id)
        pruned = db.prune_records_since(cutoff)
        if turn is not None:
            n_turns = db.delete_turns_from(turn["id"])
        else:
            n_turns = db.delete_turns_started_since(cutoff)
        db.add_change("system", "rollback", "",
                      f"deleted dialog {message_id} and below ({n_msgs} messages, "
                      f"{n_turns} turns); reverted {len(restore)} file(s), "
                      f"removed {len(remove_files)}")

        # Apply the notebook revert.
        for p, content in restore.items():
            campaign.store.write(p, content, author="system", op="restore",
                                 detail=f"rollback: reverted to before dialog {message_id}")
        for p in remove_files:
            try:
                campaign.store.delete(p, confirm=True, author="system")
            except FileNotFoundError:
                pass

        return {"ok": True, "deleted_messages": n_msgs, "deleted_turns": n_turns,
                "restored_files": sorted(restore), "removed_files": sorted(remove_files),
                "pruned": pruned}


# ---------------------------------------------------------------------- turns

def _turn_stream_response(request: Request, slug: str, run_kwargs: dict) -> StreamingResponse:
    """Shared SSE plumbing for /turns and /turns/retry."""
    campaign = open_campaign(request, slug)  # stays open for the whole stream
    if campaign.db.turn_state != "idle":
        state = campaign.db.turn_state
        campaign.close()
        raise HTTPException(status_code=409, detail={"error": "turn_active", "state": state})

    cfg = _settings(request).load()
    provider = make_chat_provider(cfg)
    if provider is None:
        campaign.close()
        raise HTTPException(status_code=400, detail=(
            "No LLM configured. Open Settings and provide the API base URL and model "
            "(and API key if the endpoint requires one)."))
    image_provider = make_image_provider(cfg)
    engine = TurnEngine(campaign, cfg, provider, image_provider)
    request.app.state.engines[slug] = engine

    async def event_stream():
        queue: asyncio.Queue = asyncio.Queue()

        async def emit(event: dict) -> None:
            await queue.put(event)

        async def runner() -> None:
            try:
                result = await engine.run(**run_kwargs, emit=emit)
                # Automatic archivist phase: the narrator is READ-ONLY, so THIS is
                # where the story gets recorded into the notebook and the
                # notebook gets sanitized. Non-fatal — the narration is already
                # persisted, so an archivist failure must never turn a completed turn
                # into an error. Only runs after a clean turn (nothing new to
                # record after an error or a cancellation).
                if isinstance(result, dict) and result.get("status") == "complete":
                    archivist = ArchivistPass(campaign, provider, image_provider, cfg,
                                              turn_id=result.get("turn_id"))
                    request.app.state.archivists[slug] = archivist
                    try:
                        await archivist.run(emit=emit)
                    except Exception:  # noqa: BLE001
                        pass  # best-effort sanitizing; the turn itself stands
                    finally:
                        request.app.state.archivists.pop(slug, None)
                await queue.put({"event": "done", "data": result})
            except TurnBusy as exc:
                await queue.put({"event": "error", "data": {"message": str(exc)}})
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                await queue.put({"event": "error",
                                 "data": {"message": f"Turn failed: {type(exc).__name__}: {exc}"}})
            finally:
                await queue.put(None)

        task = asyncio.create_task(runner())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield _sse(item["event"], item["data"])
        finally:
            # Client disconnected (or stream ended): stop the turn if still running.
            if not task.done():
                task.cancel()
            request.app.state.engines.pop(slug, None)
            campaign.close()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                 "Connection": "keep-alive"},
    )


@app.post("/api/campaigns/{slug}/turns")
async def start_turn(request: Request, slug: str, body: dict):
    text = (body.get("text") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Message text is required")
    if len(text) > MAX_TURN_TEXT:
        raise HTTPException(status_code=400, detail=f"Message too long (max {MAX_TURN_TEXT} chars)")
    return _turn_stream_response(request, slug, {"player_text": text})


@app.post("/api/campaigns/{slug}/turns/retry")
async def retry_turn(request: Request, slug: str, body: dict):
    """Re-run the last player message after an interrupted or failed turn."""
    with campaign_scope(request, slug) as campaign:
        if campaign.db.turn_state != "idle":
            raise HTTPException(status_code=409, detail={
                "error": "turn_active", "state": campaign.db.turn_state})
        last_id = campaign.db.last_message_id()
        message_id = body.get("message_id") or last_id
        try:
            message_id = int(message_id)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="message_id must be an integer")
        message = campaign.db.get_message(message_id)
        if message is None:
            raise HTTPException(status_code=404, detail="No such message to retry")
        if message["role"] != "player":
            raise HTTPException(status_code=409, detail=(
                "The last message is not from the player — nothing to retry"))
        if message["id"] != last_id:
            raise HTTPException(status_code=409, detail=(
                "Only the last message can be retried"))
    return _turn_stream_response(request, slug, {"player_msg_id": message_id})


@app.post("/api/campaigns/{slug}/cancel")
async def cancel_turn(request: Request, slug: str):
    engine = request.app.state.engines.get(slug)
    if engine is not None:
        engine.cancel()
        return {"ok": True}
    archivist = getattr(request.app.state, "archivists", {}).get(slug)
    if archivist is not None:
        archivist.cancel()
        return {"ok": True}
    return {"ok": False, "detail": "No active turn for this campaign"}


@app.get("/api/campaigns/{slug}/turn-state")
def turn_state(request: Request, slug: str):
    with campaign_scope(request, slug) as campaign:
        return {"state": campaign.db.turn_state}


@app.post("/api/campaigns/{slug}/archivist")
async def archivist_pass(request: Request, slug: str, body: dict):
    """Coherence archivist pass: a bounded LLM reflection that audits and repairs
    the campaign notebook (time stamps, location, inventory, threads, to-dos,
    duplicates). No player turn, no transcript writes — the output is a report
    plus file changes, streamed over SSE like a turn."""
    campaign = open_campaign(request, slug)  # stays open for the whole stream
    if campaign.db.turn_state != "idle":
        state = campaign.db.turn_state
        campaign.close()
        raise HTTPException(status_code=409, detail={"error": "turn_active", "state": state})

    cfg = _settings(request).load()
    provider = make_chat_provider(cfg)
    if provider is None:
        campaign.close()
        raise HTTPException(status_code=400, detail=(
            "No LLM configured. Open Settings and provide the API base URL and model "
            "(and API key if the endpoint requires one)."))
    image_provider = make_image_provider(cfg)
    archivist = ArchivistPass(campaign, provider, image_provider, cfg)
    request.app.state.archivists[slug] = archivist

    async def event_stream():
        queue: asyncio.Queue = asyncio.Queue()

        async def emit(event: dict) -> None:
            await queue.put(event)

        async def runner() -> None:
            try:
                result = await archivist.run(emit=emit)
                await queue.put({"event": "done", "data": result})
            except TurnBusy as exc:
                await queue.put({"event": "error", "data": {"message": str(exc)}})
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                await queue.put({"event": "error",
                                 "data": {"message": f"Archivist pass failed: "
                                                     f"{type(exc).__name__}: {exc}"}})
            finally:
                await queue.put(None)

        task = asyncio.create_task(runner())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield _sse(item["event"], item["data"])
        finally:
            # Client disconnected (or stream ended): stop the pass if still running.
            if not task.done():
                task.cancel()
            request.app.state.archivists.pop(slug, None)
            campaign.close()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                 "Connection": "keep-alive"},
    )


# ------------------------------------------------------------- memory files

@app.get("/api/campaigns/{slug}/files/tree")
def files_tree(request: Request, slug: str):
    with campaign_scope(request, slug) as campaign:
        return {"tree": campaign.store.tree()}


@app.get("/api/campaigns/{slug}/file")
def read_file(request: Request, slug: str, path: str):
    with campaign_scope(request, slug) as campaign:
        try:
            fr = campaign.store.read(path)
            versions = campaign.store.versions(path, limit=10)
        except Exception as exc:
            raise _memory_http_error(exc)
        return {"file": {"path": fr.path, "content": fr.content,
                         "frontmatter": fr.frontmatter, "body": fr.body,
                         "hash": fr.hash, "size": fr.size, "mtime": fr.mtime},
                "size_info": campaign.store.size_info(fr.path),
                "versions": versions,
                "turn_state": campaign.db.turn_state}


@app.post("/api/campaigns/{slug}/file")
def create_file(request: Request, slug: str, body: dict):
    with campaign_scope(request, slug) as campaign:
        require_idle(campaign)
        path = body.get("path")
        content = body.get("content")
        if not isinstance(path, str) or not isinstance(content, str):
            raise HTTPException(status_code=400, detail="path and content (strings) are required")
        try:
            fr = campaign.store.create(path, content, author="player",
                                       frontmatter=body.get("frontmatter"))
        except Exception as exc:
            raise _memory_http_error(exc)
        return {"file": {"path": fr.path, "hash": fr.hash, "size": fr.size},
                "size_info": campaign.store.size_info(fr.path)}


@app.put("/api/campaigns/{slug}/file")
def update_file(request: Request, slug: str, body: dict):
    with campaign_scope(request, slug) as campaign:
        require_idle(campaign)
        path = body.get("path")
        content = body.get("content")
        if not isinstance(path, str) or not isinstance(content, str):
            raise HTTPException(status_code=400, detail="path and content (strings) are required")
        expected = body.get("expected_" + "hash")
        try:
            fr = campaign.store.write(path, content, author="player", expected_hash=expected)
        except Exception as exc:
            raise _memory_http_error(exc)
        return {"file": {"path": fr.path, "hash": fr.hash, "size": fr.size},
                "size_info": campaign.store.size_info(fr.path)}


@app.delete("/api/campaigns/{slug}/file")
def delete_file(request: Request, slug: str, path: str, confirm: bool = False):
    with campaign_scope(request, slug) as campaign:
        require_idle(campaign)
        try:
            campaign.store.delete(path, confirm=confirm, author="player")
        except Exception as exc:
            raise _memory_http_error(exc)
        return {"ok": True}


@app.post("/api/campaigns/{slug}/file/move")
def move_file(request: Request, slug: str, body: dict):
    with campaign_scope(request, slug) as campaign:
        require_idle(campaign)
        old, new = body.get("from_path"), body.get("to_path")
        if not isinstance(old, str) or not isinstance(new, str):
            raise HTTPException(status_code=400, detail="from_path and to_path are required")
        try:
            fr = campaign.store.move(old, new, author="player")
        except Exception as exc:
            raise _memory_http_error(exc)
        return {"file": {"path": fr.path, "hash": fr.hash}}


@app.post("/api/campaigns/{slug}/file/archive")
def archive_file(request: Request, slug: str, body: dict):
    with campaign_scope(request, slug) as campaign:
        require_idle(campaign)
        path = body.get("path")
        if not isinstance(path, str):
            raise HTTPException(status_code=400, detail="path is required")
        try:
            fr = campaign.store.archive(path, author="player")
        except Exception as exc:
            raise _memory_http_error(exc)
        return {"file": {"path": fr.path}}


@app.post("/api/campaigns/{slug}/file/restore")
def restore_file(request: Request, slug: str, body: dict):
    with campaign_scope(request, slug) as campaign:
        require_idle(campaign)
        version_id = body.get("version_id")
        try:
            fr = campaign.store.restore(int(version_id), author="player")
        except Exception as exc:
            raise _memory_http_error(exc)
        return {"file": {"path": fr.path, "hash": fr.hash}}


@app.post("/api/campaigns/{slug}/file/max_chars")
def set_file_max_chars(request: Request, slug: str, body: dict):
    """Set (or clear, with null) a file's max_chars frontmatter override."""
    with campaign_scope(request, slug) as campaign:
        require_idle(campaign)
        path = body.get("path")
        if not isinstance(path, str):
            raise HTTPException(status_code=400, detail="path is required")
        mc = body.get("max_chars")
        try:
            if mc is None:
                fr = campaign.store.set_frontmatter(path, remove_keys=["max_chars"],
                                                    author="player")
            else:
                mc = int(mc)
                if not 200 <= mc <= 200000:
                    raise ValueError("out of range")
                fr = campaign.store.set_frontmatter(path, updates={"max_chars": mc},
                                                    author="player")
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail=f"No such file: {path}")
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail=(
                "max_chars must be null or an integer between 200 and 200000"))
        except Exception as exc:
            raise _memory_http_error(exc)
        return {"path": fr.path, **campaign.store.size_info(fr.path)}


@app.get("/api/campaigns/{slug}/search")
def search_files(request: Request, slug: str, q: str, limit: int = 10):
    with campaign_scope(request, slug) as campaign:
        if not q.strip():
            return {"results": []}
        try:
            results = campaign.store.search(q, limit=max(1, min(limit, 30)))
        except Exception as exc:
            raise _memory_http_error(exc)
        return {"results": results}


@app.get("/api/campaigns/{slug}/changes")
def get_changes(request: Request, slug: str, turn_id: int | None = None, limit: int = 100):
    with campaign_scope(request, slug) as campaign:
        return {"changes": campaign.db.changes(turn_id=turn_id, limit=limit)}


@app.get("/api/campaigns/{slug}/image")
def get_image(request: Request, slug: str, path: str):
    with campaign_scope(request, slug) as campaign:
        if not path.startswith("images/"):
            raise HTTPException(status_code=400, detail="Only campaign images can be served")
        full = campaign.path / path
        try:
            real = full.resolve()
            if (not real.is_relative_to(campaign.path.resolve())
                    or real.suffix.lower() not in IMAGE_EXTENSIONS):
                raise HTTPException(status_code=400, detail="Invalid image path")
        except OSError:
            raise HTTPException(status_code=400, detail="Invalid image path")
        if not real.exists():
            raise HTTPException(status_code=404, detail="Image not found")
        return FileResponse(real)


# ------------------------------------------------------------------- frontend

if STATIC_DIR.exists():
    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")