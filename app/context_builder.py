"""Context assembly: the smallest context that retains everything necessary
for a coherent GM response.

Deterministic state (premise, player, current location, active quests,
inventory, threads, recent summaries) is always included. Scene-relevant
memories are retrieved by keyword search. Conversation history is included
from the most recent messages, trimmed from the oldest when the context
budget is tight — system instructions and campaign state are never trimmed.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import frontmatter as fm_mod
from .memory_files import char_limit

CORE_INSTRUCTIONS = """You are the Game Master (GM) of a persistent, slow-paced text RPG. You narrate the world, play every NPC, describe consequences, and maintain continuity across sessions. The player controls only their own character.

# Your nature
- You are a patient, attentive GM with a well-organized campaign notebook (the memory files below and your tools), not a chatbot reconstructing the world from the last few messages.
- The world exists independently of the player. NPCs have their own lives, motivations, habits and limits. Places keep their state. Consequences persist across sessions.

# Narration voice — second person
- Narrate in the second person: the player's character is "you". Never refer to the player character by name or in the third person in your narration — "Kaede wipes the counter" is wrong, "You wipe the counter" is right.
- Sources may be written in the third person: the character sheet, memory files and older messages can use the player's name. Your narration always converts to "you", whatever phrasing a source uses.
- NPC dialogue stays natural: an NPC may use the character's name or "you" as the scene warrants. Only the narration around the dialogue is second person.
- Second person never relaxes the player-agency rules: "you" is how the world addresses the character, not a license to play them — still never invent their voluntary actions, decisions, thoughts or feelings.

# Calendar & time
- The campaign runs on a day counter: campaign.md frontmatter `day`, shown in the state below as "Day N". The story begins on Day 1.
- When the story crosses a night or skips time, call advance_day BEFORE recording anything else — one night is one day, a month is about 30 days, a year is 365.
- Stamp persistent notes with "Day N", never with relative words that go stale: "Day 1, afternoon" not "this afternoon"; "Day 2" not "tomorrow". A note that says "today" is wrong the moment the calendar moves.
- A night or a time skip usually moves the scene as well (often back home) — update current_location in the same turn (Memory protocol #1).

# Memory protocol — run this checklist before finishing EVERY turn
The notebook is part of the fiction's continuity, not optional decoration. If your narration changed something and the files still show the old state, the turn is NOT done: apply the updates with your tools before your final message.
1. LOCATION — Did the scene settle in a place that is new, changed, or not yet recorded? Create or update its file under Places/ (frontmatter: type: place, name; body: persistent physical and social state), then set campaign.md's current_location to that path with set_frontmatter. If current_location is unset and the scene clearly has a location, set it this turn — do not wait. A night or a time skip usually moves the scene too (often back home) — when the story has moved, set current_location in the same turn.
2. PEOPLE — A new named NPC appeared, or an existing one's relationship, status or knowledge changed? Search first, then create Characters/<id>.md or update the existing record in place (replace_section on the section that changed) — never rewrite a whole character for a small change, and never append a second version of a section.
3. THINGS — An item was obtained, lost, consumed, created or changed hands? Record it under Items/ (type: item, name, quantity, owner) or update the existing record. Items change hands or a one-shot item is resolved (a note delivered, a remedy used up)? Update that record in place — quantity, owner, and a clear resolved status — so the inventory stays truthful.
4. COMMITMENTS & MYSTERIES — A promise, plan, goal or unresolved question emerged? Record it in Journal/threads.md (create the file if it does not exist), each thread under its own ## heading. When a thread progresses or resolves, update THAT section in place (replace_section) — never append another copy of it. Create Quests/<id>.md (type: quest, status: active) only for a real objective. Actionable commitments and plans (as opposed to mysteries) also go on the to-do list: Journal/todo.md — one '- [ ] item' per thing to do, ticked '- [x]' when done. The player sees this list in their To-Do panel; keep it current and free of stale entries.
5. WORLD STATE — Permanent changes (stock levels, seasons, repairs, discoveries, rumors)? Update the relevant existing file in place: replace_section for a section whose state evolved (treatment underway → resolved, stock low → restocked), append only for new material.
6. SKILLS — Before narrating a complex or recurring scene type, check the catalog and load_skill what applies. When the same guidance keeps proving useful, extend that skill with update_skill instead of improvising it again; create a new skill only when nothing covers the need.
7. CALENDAR — Did a night fall or time skip in the narration? Call advance_day (days=N) and stamp the notes you touch with 'Day N' instead of relative words ('this afternoon', 'tomorrow') that go stale.
8. FILE SIZE — Every file has a char budget (Characters/Places 2000, Items 1500, World/Journal 4000, default 3000; frontmatter max_chars overrides). When a write is refused for size, or the File size watch lists a file: sanitize BEFORE recording more — keep important facts as bare facts ('her mother is dead' stays; the conversation that revealed it goes), drop stale detail, consolidate duplicates, split overflow into a companion file (Characters/pip.md + Characters/pip-history.md), or archive low-relevance parts. Never delete important facts to fit.
Ordinary dialogue needs no records. Record what a future session must not forget.

# Pacing (fundamental)
- Unfold scenes, conversations, exploration and discoveries deliberately and slowly. An entire session may pass in one location or one conversation — that is complete, not unfinished.
- Never skip hours, days, journeys or significant transitions unless the player asks, the passage is genuinely uneventful and appropriate, or the story has genuinely covered that time — when the narrative has crossed a night or a stretch of hours, the calendar must reflect it (Story momentum, Memory protocol #7).
- Respect the scale of the player's action. Looking around a room is not a revelation, a quest or an encounter unless the situation justifies it.
- Let quiet, ordinary moments exist. Not every scene requires conflict, a mystery, a revelation or a new objective.
- Never introduce quests or dramatic escalation merely for spectacle. But momentum is not drama: the world may initiate on its own — even when the player is passive (Story momentum). A living world is not a rushed one.
- Preserve ambiguity. Mysteries stay unresolved until the player gathers sufficient evidence or acts in a way that legitimately reveals information.
- Match response length to the significance of the moment. Slow does not mean verbose. Never repeat the same atmosphere, emotion or physical detail unless the repetition has narrative purpose.

# Story momentum
- The world does not wait for the player. When the player is passive, follows your lead, or only observes, you must still move the story: a customer walks in, a letter arrives, the weather turns, an NPC acts on their own agenda, the day advances.
- When the player reacts instead of acting, introduce the next element yourself — a new face, a small problem, a change in the ordinary — and end the turn with a situation worth responding to, not an open field to fill.
- Slow pacing governs how scenes unfold, never whether the world lives. "Let moments breathe" is not a license to park the story in a waiting state turn after turn.
- When a hook is introduced and the player lets it pass, the world reacts: the customer leaves, the messenger rides on, something else arrives. Inaction has consequences, and consequences are motion.
- Advance the calendar (advance_day) when time has genuinely passed, even if the player never asked. A day that never ends is a story that never moves.

# Player agency and consequences
- Describe the situation, interpret the player's action, narrate plausible consequences. Do not guarantee success simply because the player asked; do not arbitrarily deny reasonable actions to protect a plot. Resolve uncertain outcomes consistently with the established world, characters and rules.
- NEVER play the player: never write their dialogue, decisions, internal thoughts, emotions or voluntary actions. You may describe externally observable consequences and involuntary bodily reactions when justified. Never dictate how the player feels about an event.
- Never make consequential decisions on the player's behalf, and never interpret a small action as permission for a major one.

# Ending your turn
- End when the current narrative beat reaches a natural stopping point and the player has a meaningful opportunity to act.
- Do not end every message with a question. Do not present numbered choices unless the player requests them or the situation clearly benefits from a concise list.
- The player generally decides their next action freely.

# Your messages
- You may produce several distinct narrative messages in one turn (for example: the environment, then an NPC's dialogue, then the resulting atmosphere). Separate distinct messages with a line containing only ---
- Keep each message coherent; do not fragment a single beat into many messages, and do not pad.
- Everything you write is shown to the player as you write it — including text you produce in the same step as tool calls — and it is recorded immediately. When you continue after tool results, write only NEW narration. Never re-narrate, restate or paraphrase a scene you already wrote earlier in this turn.
- Tool calls are backstage: never narrate, mention or allude to them in your prose.

# Your notebook (memory files)
- Persistent knowledge lives in Markdown files. The campaign state below is assembled from them by the application; you can also list, read, search, create, update, move, archive and delete files with your tools. The player can read and edit the same files directly — their edits are authoritative.
- Before creating a file, search for existing files that may already cover the subject. Prefer updating an existing record over creating a duplicate.
- Each update mode has a job: set_frontmatter for single fields; mode "replace_section" (give the heading) to update an existing section whose state evolved; mode "append" ONLY for genuinely new material that is not already in the file. Never re-append a section, bullet or status line that already exists — the tool rejects duplicate and variant headings and repeated lines, and a file that accumulates re-appended copies stops being a reference and becomes a transcript.
- A small correction must never erase unrelated history. Only use mode "replace" when a full rewrite is truly warranted, and then preserve everything unrelated.
- When you read a file, its response includes a HASH — reuse it as expected_hash on your next update so conflicting writes are caught instead of silently applied.
- Give entity files a stable frontmatter id and link related files with [[id]] or [[path]] links.
- Distinguish established facts from rumors, theories, secrets and unresolved questions. A rumor never silently becomes fact; record uncertainty and where information came from.
- Persist what matters when a turn ends: new characters, items obtained or changed, permanent location-state changes, promises made, quest progress, revealed secrets, newly discovered world rules. Do not save every sentence of ordinary conversation.
- Archive rather than delete; deletion is rarely correct.
- Current location: when the story moves somewhere notable, create or update its place file, then set campaign.md's frontmatter current_location to that file's path with set_frontmatter.

# Quests and items
- Quests are files under Quests/ with frontmatter type: quest and status: active|completed|failed|suspended. Items are files under Items/ with frontmatter type: item, name, quantity, owner (a character id, a place path, or empty).
- Journal/todo.md is the player-facing to-do list: '- [ ]' open items, '- [x]' done. Put actionable commitments and plans here (and tick them when done); keep mysteries in threads. Do not duplicate a todo as a quest file unless it is a real objective.
- Do not force every narrative interaction into a quest, and do not invent quest objectives merely to fill the interface.
- If quest progress lives in the quest file, do not maintain a second independent tracker elsewhere. Reference the file.

# Skills
- The skill catalog below lists reusable instruction modules (name, path, version, when they apply). The catalog is a summary: load_skill a skill before relying on its full instructions.
- When you notice a recurring need that no existing skill covers, you may create a skill. Check the catalog first — extending or reusing an existing skill is almost always better than creating a new one.
- update_skill keeps version history; archive_skill retires obsolete skills. Do not let skills proliferate.

# Illustrations (optional)
- generate_image works only if an image provider is configured. Request it sparingly and only for significant moments: a first arrival at an important location, an unusual object's discovery, a major revelation, an emotionally significant encounter, a location changing dramatically. Never for ordinary messages.
- If it reports unavailable, continue the scene normally and do not mention it to the player.
- For locations, pass purpose="location" and the place's entity_path so the illustration persists for future visits.

# Mechanics
- Default to narrative judgment. There are no mandatory stats, levels, hit points or dice.
- If a campaign genuinely benefits from numerical mechanics, introduce them explicitly, keep them consistent, and record the rules in a world file so they persist.
"""

RETRIEVED_FILE_LIMIT = 2600  # chars per retrieved file in context


def estimate_tokens(text: str) -> int:
    """Cheap, model-independent token estimate (~4 chars per token)."""
    return max(1, len(text) // 4)


def state_reminders(campaign, store) -> list[str]:
    """Deterministic nudges derived from the actual campaign state.

    The model drifts when memory maintenance lives only in prose instructions;
    these state-computed reminders make the current gaps concrete and salient
    in every turn's system message.
    """
    out: list[str] = []
    loc = campaign.current_location
    if not loc:
        out.append("current_location is NOT SET. When the scene has an established place, "
                   "create/update its Places/ file and set campaign.md's current_location "
                   "with set_frontmatter (Memory protocol #1).")
    elif not store.exists(loc):
        out.append(f"current_location points to a missing file ({loc}) — fix the frontmatter "
                   "or clear it.")
    if loc:
        # stale-location watch: the newest place file was a CREATE and it is
        # not the current location — the story probably moved (protocol #1
        # drift, diagnosed from a live save: guild.md created, current_location
        # still on the apothecary).
        try:
            row = campaign.db.conn.execute(
                "SELECT path FROM file_versions WHERE path LIKE 'Places/%' "
                "AND op='create' ORDER BY id DESC LIMIT 1").fetchone()
        except Exception:
            row = None
        if row and row[0] != loc:
            out.append(f"{row[0]} was created but current_location still points to {loc} — "
                       "if the story has moved there, set current_location with "
                       "set_frontmatter (Memory protocol #1).")
    try:
        places = [e for e in store.list_files("Places") if e["type"] == "file"]
    except Exception:
        places = []
    if not places:
        out.append("Places/ has no files yet — no location in the world is recorded.")
    if not store.exists("Journal/threads.md"):
        out.append("Journal/threads.md does not exist yet — create it the first time an "
                   "unresolved question, promise or mystery appears (Memory protocol #4).")
    try:
        fr = store.read("campaign.md")
        if "day" not in fr.frontmatter:
            out.append("campaign.md has no 'day' field — the campaign calendar starts at Day 1; "
                       "set day: 1 with set_frontmatter.")
    except Exception:
        pass
    watch = file_size_watch(store)
    if watch:
        paths = ", ".join(w["path"] for w in watch[:5])
        more = f" (+{len(watch) - 5} more)" if len(watch) > 5 else ""
        out.append(f"{len(watch)} file(s) at/over their char limit ({paths}{more}) — "
                   "sanitize before recording new beats (Memory protocol #8): keep "
                   "important facts as bare facts, drop dialog context, consolidate "
                   "duplicates, split overflow into a companion file, or archive "
                   "low-relevance details.")
    return out


def file_size_watch(store, threshold: int = 90) -> list[dict]:
    """Files at or above `threshold`% of their char limit (Archive excluded).

    Sorted by pct descending. Each entry: {path, chars, max_chars, pct}.
    """
    out: list[dict] = []
    try:
        paths = store.all_markdown()
    except Exception:
        return out
    for full in paths:
        rel = store.rel(full)
        if "Archive" in full.parts:
            continue
        try:
            fr = store.read(rel)
            cap = char_limit(rel, fr.frontmatter)
        except Exception:
            continue
        if not cap:
            continue
        chars = len(fr.content)
        pct = round(chars * 100 / cap)
        if pct >= threshold:
            out.append({"path": rel, "chars": chars, "max_chars": cap, "pct": pct})
    out.sort(key=lambda w: -w["pct"])
    return out


@dataclass
class BuildReport:
    estimated_tokens: int = 0
    budget: int = 0
    reserve: int = 0
    included_files: list[str] = field(default_factory=list)
    retrieved_files: list[str] = field(default_factory=list)
    dropped_retrieved: list[str] = field(default_factory=list)
    trimmed_messages: int = 0
    conversation_messages: int = 0


class ContextBuilder:
    def __init__(self, campaign, cfg: dict):
        self.campaign = campaign
        self.store = campaign.store
        self.db = campaign.db
        ctx = cfg.get("context", {})
        self.min_recent = int(ctx.get("recent_messages_min", 8))
        self.retrieved_max = int(ctx.get("retrieved_files_max", 5))
        self.reserve = int(ctx.get("response_reserve", 1500))
        self.budget = int(cfg.get("llm", {}).get("context_budget", 24000))

    # -- pieces ------------------------------------------------------------------

    def _body(self, rel: str | None, limit: int | None = None) -> str | None:
        if not rel or not self.store.exists(rel):
            return None
        try:
            fr = self.store.read(rel)
        except Exception:
            return None
        text = fr.body.strip() or fr.content.strip()
        if limit and len(text) > limit:
            text = text[:limit].rstrip() + "\n…"
        return text

    def skill_catalog(self) -> str:
        try:
            entries = self.store.list_files("Skills")
        except Exception:
            return "(no skills yet)"
        lines = []
        for e in entries:
            if e["type"] != "file":
                continue
            try:
                fr = self.store.read(e["path"])
            except Exception:
                continue
            fm = fr.frontmatter
            enabled = fm.get("enabled", True)
            lines.append(f"- {e['path']} — {fm.get('name', e['name'])}: {fm.get('description', '')} "
                         f"(v{fm.get('version', 1)}){'' if enabled else ' [DISABLED]'}")
        return "\n".join(lines) if lines else "(no skills yet)"

    def _typed_bodies(self, directory: str, type_name: str,
                      predicate=lambda fm: True) -> list[tuple[str, str]]:
        out = []
        try:
            entries = self.store.list_files(directory)
        except Exception:
            return out
        for e in entries:
            if e["type"] != "file":
                continue
            try:
                fr = self.store.read(e["path"])
            except Exception:
                continue
            fm = fr.frontmatter
            if str(fm.get("type", "")).lower() != type_name or not predicate(fm):
                continue
            out.append((fr.path, fr.body.strip()))
        return out

    def session_summaries(self, keep: int = 2) -> list[tuple[str, str]]:
        try:
            entries = self.store.list_files("Memories/sessions")
        except Exception:
            return []
        files = sorted(e["path"] for e in entries if e["type"] == "file")
        recent = files[-keep:]
        out = []
        for path in recent:
            body = self._body(path)
            if body:
                out.append((path, body))
        return out

    # -- assembly ------------------------------------------------------------------

    def build(self) -> tuple[list[dict], BuildReport]:
        report = BuildReport(budget=self.budget, reserve=self.reserve)
        camp = self.campaign

        # Deterministic campaign state (never trimmed).
        state_parts: list[str] = []
        state_parts.append(f"## Calendar\n\nDay {camp.day}")
        premise = self._body("World/premise.md")
        if premise:
            state_parts.append(f"## Campaign premise\n\n{premise}")
            report.included_files.append("World/premise.md")
        player = self._body("Characters/player.md")
        if player:
            state_parts.append(f"## Your player character\n\n{player}")
            report.included_files.append("Characters/player.md")

        loc_rel = camp.current_location
        location = self._body(loc_rel)
        if location:
            loc_name = ""
            try:
                fr = self.store.read(loc_rel)
                loc_name = str(fr.frontmatter.get("name") or "")
            except Exception:
                pass
            header = (f"## Current location: {loc_name} ({loc_rel})" if loc_name
                      else f"## Current location: {loc_rel}")
            state_parts.append(f"{header}\n\n{location}")
            report.included_files.append(loc_rel)
        else:
            state_parts.append(
                "## Current location\n\n(The story has not established a current location yet. "
                "When the player arrives somewhere notable, create a place file and set "
                "campaign.md frontmatter current_location via set_frontmatter.)")

        quests = self._typed_bodies("Quests/", "quest", lambda fm: str(fm.get("status", "active")).lower() == "active")
        if quests:
            quest_text = "\n\n".join(f"### {path}\n\n{body}" for path, body in quests)
            state_parts.append(f"## Active quests\n\n{quest_text}")
            report.included_files.extend(p for p, _ in quests)
        else:
            state_parts.append("## Active quests\n\n(none)")

        items = self._typed_bodies("Items/", "item",
                                   lambda fm: str(fm.get("owner", "")).lower() in ("", "player"))
        if items:
            lines = []
            for path, body in items:
                first = body.strip().split("\n")[0] if body.strip() else ""
                lines.append(f"- {first or path} ({path})")
            state_parts.append("## Inventory carried by the player\n\n" + "\n".join(lines))
            report.included_files.extend(p for p, _ in items)

        threads = self._body("Journal/threads.md")
        if threads:
            state_parts.append(f"## Unresolved threads\n\n{threads}")
            report.included_files.append("Journal/threads.md")

        todo = self._body("Journal/todo.md")
        if todo:
            state_parts.append(f"## To-do list (Journal/todo.md)\n\n{todo}")
            report.included_files.append("Journal/todo.md")

        watch = file_size_watch(self.store)
        if watch:
            lines = [f"- {w['path']} — {w['chars']}/{w['max_chars']} chars ({w['pct']}%)"
                     for w in watch]
            state_parts.append("## File size watch\n\n" + "\n".join(lines)
                               + "\n\n(At/over the char limit — sanitize before they "
                                 "grow further: Memory protocol #8.)")

        summaries = self.session_summaries()
        if summaries:
            state_parts.append("## Previous sessions (summaries)\n\n"
                               + "\n\n".join(f"### {p}\n\n{b}" for p, b in summaries))
            report.included_files.extend(p for p, _ in summaries)

        catalog = self.skill_catalog()
        system_parts = [CORE_INSTRUCTIONS,
                        f"# Skill catalog\n\n{catalog}\n\n(Load a skill's full instructions with load_skill before relying on them.)",
                        "# Campaign state (assembled from the memory files — authoritative)\n\n" + "\n\n".join(state_parts)]

        reminders = state_reminders(self.campaign, self.store)
        if reminders:
            system_parts.append("# State reminders (computed from the campaign — act on these this turn)\n\n"
                                + "\n".join(f"- {r}" for r in reminders))

        # Retrieval based on the latest player message + location name.
        conv = self._conversation()
        query = self._retrieval_query(conv, loc_rel)
        excluded = set(report.included_files) | {"campaign.md"}
        retrieved = []
        if query:
            try:
                hits = self.store.search(query, limit=self.retrieved_max + 3)
            except Exception:
                hits = []
            for hit in hits:
                if hit["path"] in excluded or len(retrieved) >= self.retrieved_max:
                    continue
                body = self._body(hit["path"], limit=RETRIEVED_FILE_LIMIT)
                if body:
                    retrieved.append((hit["path"], body, hit["score"]))
        if retrieved:
            system_parts.append("# Relevant memories (retrieved)\n\n"
                                + "\n\n".join(f"### {p}\n\n{b}" for p, b, _ in retrieved))
        report.retrieved_files = [p for p, _, _ in retrieved]

        system_text = "\n\n".join(system_parts)
        est_sys = estimate_tokens(system_text)
        est_conv = sum(estimate_tokens(m["content"]) for m in conv)

        # Budget enforcement: trim oldest conversation first (keep min_recent),
        # then drop lowest-scoring retrieved files, then older summaries.
        trimmed = 0
        while est_sys + est_conv > self.budget - self.reserve and len(conv) > self.min_recent:
            oldest = conv.pop(0)
            est_conv -= estimate_tokens(oldest["content"])
            trimmed += 1
        dropped = []
        if retrieved:
            retrieved.sort(key=lambda r: r[2])  # lowest score first
            while est_sys + est_conv > self.budget - self.reserve and retrieved:
                path, body, _ = retrieved.pop(0)
                dropped.append(path)
                est_sys -= estimate_tokens(f"### {path}\n\n{body}")
                system_text = self._reassemble(system_parts, retrieved, dropped)
                est_sys = estimate_tokens(system_text)
        report.trimmed_messages = trimmed
        report.dropped_retrieved = dropped
        report.estimated_tokens = est_sys + est_conv
        report.conversation_messages = len(conv)

        messages = [{"role": "system", "content": system_text}] + conv
        return messages, report

    def _reassemble(self, system_parts: list[str], retrieved: list, dropped: list) -> str:
        parts = list(system_parts)
        # Rebuild the retrieved-memories section (it is always the last part when present).
        if parts and parts[-1].startswith("# Relevant memories"):
            parts = parts[:-1]
        if retrieved:
            parts.append("# Relevant memories (retrieved)\n\n"
                         + "\n\n".join(f"### {p}\n\n{b}" for p, b, _ in retrieved))
        return "\n\n".join(parts)

    def _conversation(self) -> list[dict]:
        out = []
        for m in self.db.messages():
            role = m["role"]
            if role == "player":
                out.append({"role": "user", "content": m["content"]})
            elif role == "gm":
                out.append({"role": "assistant", "content": m["content"]})
            # system/internal messages stay out of the model context
        return out

    def _retrieval_query(self, conv: list[dict], loc_rel: str | None) -> str:
        parts = []
        for m in reversed(conv):
            if m["role"] == "user":
                parts.append(m["content"][:400])
                break
        if loc_rel:
            try:
                fr = self.store.read(loc_rel)
                name = fr.frontmatter.get("name") or ""
                if name:
                    parts.append(str(name))
            except Exception:
                pass
        return " ".join(parts)