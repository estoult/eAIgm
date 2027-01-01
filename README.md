# An Evolving AI Game Master

A persistent, slow-paced text RPG where an LLM acts as Game Master. The GM
narrates the world, plays every NPC, and maintains the campaign's knowledge as
**real Markdown files** — the authoritative source of truth, readable and
editable by you through the built-in file explorer. No game engine, no forced
stats: just natural language, persistent state, and a GM that remembers.

- **Stack:** Python 3.11+ · FastAPI · SQLite (per campaign) · vanilla-JS frontend
- **Provider:** any OpenAI-compatible chat endpoint (chat + tools + streaming);
  image generation is a separate, optional provider
- **Data:** everything lives under `data/` — delete it and you lose everything,
  back it up and you can move campaigns anywhere

## Preview

**Main view** — game state, narration, and campaign memory in one IDE-like
workspace (here: a GM that just created `Places/market-square.md` and
`Characters/maren.md` on its own, visible in the file tree):

![Main view](docs/screenshots/01-main-view.png)

| Settings — keys stay local, never returned in full | Begin a new campaign |
|:---:|:---:|
| ![Settings modal](docs/screenshots/02-settings.png) | ![New campaign overlay](docs/screenshots/03-new-campaign.png) |

---

## Quick start

```bash
# from the project root (Windows shown)
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python run.py            # http://127.0.0.1:8765
```

Open <http://127.0.0.1:8765>. On first run you get an onboarding flow:

1. **Campaign** — name, your character, premise & themes. The app seeds
   `World/premise.md`, `Characters/player.md` and two core skills
   (slow-narrative-pacing, character-continuity). The GM grows the rest of the
   world during play.
2. **Provider** — API base URL, model, key (only if the endpoint needs one),
   then **Test connection**. Any OpenAI-compatible `/v1` endpoint works
   (llama.cpp server, vLLM, Strata, OpenRouter, …).

Then write your first action in the composer. Enter sends, Shift+Enter adds a
newline.

Other launch options: `python run.py --host 0.0.0.0` (LAN — see trust
boundary below), `--port 9000`, `--reload` (dev).

## The three columns

| Column | What it shows |
|---|---|
| **Left — Game State** | Calendar (the campaign Day counter), current location (name + illustration only), and the To-Do list (pinned `- [ ]` items from `Journal/todo.md` + active quests). Parsed live from the authoritative Markdown files — it can never contradict them. |
| **Center — Narrative** | The transcript. The GM may send several messages per turn (separated by `---` in its output). Streaming while it thinks; tool activity shown as small monoline entries. Cancel button while a turn runs. |
| **Right — Campaign Memory** | An IDE-style explorer over the campaign's Markdown files: browse, search, open, edit, preview, size warnings (⚠ at 90 %+ of the file's char limit), rename/move, archive, delete, version history + restore. Every change is attributed (player / GM) and recorded. |

**Editing lock:** while a GM turn is active (state `generating` /
`applying_changes`), all memory *writes* are refused by the backend (HTTP 409)
and the UI goes read-only. Reading and browsing stay available. The lock is
enforced server-side, not just in the frontend.

## Markdown memory system (source of truth)

Each campaign is a directory: `data/campaigns/<slug>/`

```text
campaign.md                  ← config: day, current_location, name (frontmatter)
World/premise.md             ← the campaign premise (seeded)
Characters/player.md         ← your character (seeded)
Skills/*.md                  ← narrative skill modules (2 seeded)
Places/ Characters/ …        ← created and grown by the GM during play
Quests/ Items/ …             ← quests & items as structured Markdown
Journal/                     ← threads.md (current state) + todo.md (pinned to-dos)
Memories/sessions/*.md       ← session summaries
Archive/                     ← soft-deleted files (searchable, restorable)
images/                      ← generated illustrations
campaign.db                  ← SQLite: conversation, turns, tool log,
                               file versions, change log, image registry
```

- Entity files use optional YAML frontmatter (`id`, `type`, `name`, `status`,
  `owner`, `image`, …) + free-form Markdown body. No rigid schema — the GM and
  you both write natural Markdown.
- `[[wiki-links]]` connect files; links by frontmatter `id` survive renames and
  moves (moves also rewrite path-style links).
- **Atomic writes** (temp file + replace), **hash-conflict detection** (a write
  carrying a stale hash is rejected — the UI offers reload vs. overwrite),
  **version history** for every file change, **archive preferred over delete**.
- The database never overrides the files. If a file changes on disk, the next
  turn's context reads the new version — your manual edits always win.

## Memory size limits (anti-bloat)

Memory files grow — unbounded growth bloats the GM's context and buries fresh
facts under old ones. Every file therefore has a **character budget**:

| Files | Limit |
|---|---|
| `Characters/`, `Places/`, `Quests/` | 2 000 chars |
| `Items/` | 1 500 chars |
| `World/`, `Journal/` | 4 000 chars |
| `Skills/` | 3 000 chars |
| `Memories/sessions/` | 6 000 chars |
| everything else (root files, `Notes/`…) | 3 000 chars |

- A file's frontmatter `max_chars` **overrides** its directory rule (the
  explorer shows a limit input under every file name; `Archive/` is exempt).
- GM writes that would push a file over its limit are **refused** with
  corrective instructions: sanitize first — keep important facts as bare facts
  (drop the dialog context around them), consolidate duplicates, split the
  overflow into a companion file, archive low-relevance details. Writes that
  keep the file at or under its limit always pass, and your own edits in the
  explorer are never capped (you can always raise the limit yourself).
- Files at **90 %+** of their limit get flagged: a ⚠ in the file tree (amber;
  red when over). A **File size watch** section lists them in context, and the
  archivist sanitizes over-limit files after every turn.
- The explorer opens files in **preview** by default and shows a char-count
  row (`1 234 / 2 000 chars (62 %)`) with the limit input under the file name.

## GM tools (validated, auditable)

The model never touches the filesystem or database directly. It calls tools;
the application validates paths (confined to the campaign, no traversal or
symlink escapes), arguments and duplicates, applies changes atomically, and
logs everything (`tool_calls` + `changes` tables, per-turn):

`list_memory_files` · `read_memory_file` · `search_memory_files` ·
`create_memory_file` · `update_memory_file` · `append_to_file` ·
`replace_section` · `set_frontmatter` · `advance_day` (calendar) ·
`move_memory_file` ·
`archive_memory_file` · `delete_memory_file` (confirm required) ·
`list_skills` · `load_skill` · `create_skill` · `update_skill` ·
`archive_skill` · `generate_image` (optional provider)

Guards per turn: max model iterations (8), max tool calls (24), duplicate
tool-call-id protection, repeated-identical-call strikes (STOP after 2),
bounded transient retries, cancellation, and crash recovery (stale `running`
turns are marked `interrupted` at startup; committed files/messages survive).

## Context & continuity

Every turn the app assembles a **bounded context** (default 24k tokens):
core GM instructions → calendar (Day N) & to-dos → file size watch → premise →
player character
→ current location → quests & inventory → relevant memories (local keyword
retrieval over the same files you see) → session summaries → recent
conversation → skill catalog.
Deterministic state is never trimmed; conversation history is trimmed from the
oldest first, and after N messages (default 24) a session summary is generated
into `Memories/sessions/`. Skills load on demand: the GM sees a compact
catalog and reads full skill files only when relevant.

## The archivist (📜 automatic memory pass)

Every clean turn ends with an **archivist** pass — a second, bounded LLM call
that owns the campaign notebook. The narrator is **read-only** over canon (it
reads skills and writes the story); its one writable file is the **story seeds**
staging ground (`Journal/seeds.md`) — unspoken setups it plants to draw on when a
scene settles, so a passive player always gets a slight window of action instead
of a dead-end. The archivist is the **only writer** of canon. It replays the
memory files + the recent conversation, **records** what the story just
established (characters, places, items, plot beats, threads, to-dos, the day,
the location), then **sanitizes**: time stamps ("Day N" vs. stale relative
time), location, inventory, threads, to-dos, duplicates, contradictions and
over-limit files — repairing with the validated campaign tools. Strict rules:
**record only what the story established — never invent**; archive instead of
delete; `Skills/` untouched; recency wins. It runs automatically and is
**non-fatal** (a failed pass never breaks a completed turn), writes no
narration, never touches the transcript, and runs under the memory lock (409
while a turn is active). A manual `/archivist` endpoint remains for debugging.

## Image generation (optional)

Chat models are **never assumed** to generate images. Configure a separate
OpenAI-compatible images endpoint in Settings (base URL, model, key, size).
Without it, `generate_image` degrades gracefully: the GM continues narrating
(the smoke test verifies exactly this). Generated images are stored under
`images/`, registered in the DB with prompt/provider/entity, and shown in the
location panel and the per-turn GM-changes list.

## Security notes

- The API key lives in `data/settings.json` (plaintext, local, single-user).
  It is **never** returned by the API in full (masked hint only), never logged,
  never in error messages.
- The app binds to `127.0.0.1` by default. `--host 0.0.0.0` exposes it to your
  LAN **without authentication** — that is the trust boundary; use it only on
  networks you trust, or put it behind your own proxy/auth.
- Campaign data goes only to the endpoint you configure.

## Testing

```bash
.venv\Scripts\python -m pytest -q          # 246 unit/API tests, no network
.venv\Scripts\python tools\smoke_test.py   # end-to-end vs. a fake OpenAI server
.venv\Scripts\python tools\real_model_test.py  # one real turn vs. local Strata
```

- The unit suite covers: frontmatter, settings/masking, DB migrations &
  recovery, memory store (atomicity, conflicts, versions, links, confinement),
  campaigns (seed, export/import), providers (streaming, tool deltas, retries,
  sanitized errors, image degradation), tools (validation, guards), context
  assembly & budget, summarizer, the full turn engine (multi-iteration,
  limits, cancellation, crashes), and the HTTP API (locks, SSE, 409s).
- `tools/fake_llm_server.py` is a deterministic OpenAI-compatible fake used by
  the smoke test — it exercises a real 2-iteration tool-calling turn plus
  restart persistence, without spending API credits.
- `tools/real_model_test.py` validates against your real endpoint (default:
  local Strata) and prints what the model did.

## Backup, export, import

- **Export:** topbar ⇩ (or `GET /api/campaigns/<slug>/export`) → a zip with all
  Markdown files, images, and the SQLite DB.
- **Import:** topbar ⇪ picks a zip; the campaign is restored under a new slug.
- **Backup:** just copy `data/` (the app checkpoints the WAL before export; for
  a live backup, copy when no turn is running).

## Troubleshooting

| Symptom | Fix |
|---|---|
| Turn fails: "No LLM configured" | Settings → base URL + model. Key optional for local servers. |
| Model never calls tools | Some endpoints/models don't support function calling. The app degrades (narration only). Check the model supports tools; uncheck "Supports tool calls" if your provider errors on the `tools` parameter. |
| Streaming garbled/stalls | Uncheck "Supports streaming" — the app falls back to non-streaming completions. |
| "File changed on disk" on save | Expected when the GM edited the file mid-session. Choose Reload (theirs) or Overwrite (yours); nothing is lost — versions are kept. |
| Stuck "locked" banner | Reload the page; the backend recovers stale turn state automatically at startup. |
| Windows delete fails | Close other processes holding campaign files; the app checkpoints the DB on every request close. |

## Known limitations

- Single-user, single-GM; no accounts, no multiplayer.
- Retrieval is keyword-based (local, replaceable interface) — no embeddings.
- The transcript shows narration; generated illustrations appear in the
  location panel and the GM-changes list rather than inline (the GM references
  them in files).
- Session summaries are model-generated on a threshold; they are derived data
  and never override the Markdown files.

## Project layout

```text
app/
  main.py            FastAPI routes, SSE streaming, static serving
  campaigns.py       campaign create/seed/state/export/import
  memory_files.py    Markdown store: safe paths, atomic writes, versions, search, links, char limits
  frontmatter.py     YAML frontmatter parse/render
  database.py        per-campaign SQLite: schema, migrations, turns, logs
  settings.py        config store + key masking
  context_builder.py context assembly + budget
  summarizer.py      session summaries
  turn_engine.py     the bounded multi-iteration game loop
  tools.py           GM tool registry (validation, guards, audit)
  providers/         OpenAI-compatible chat + image adapters, graceful degradation
  static/            the frontend (index.html, styles.css, js/)
tools/               fake LLM server, smoke test, real-model test
tests/               246 pytest tests (no network required)
data/                runtime state (settings.json + campaigns/) — gitignore-worthy
```