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

CORE_INSTRUCTIONS = """You are the narrator of a persistent, slow-paced text RPG. You write the story: narrate the world, play every NPC, describe consequences. The player controls only their own character.

# Your role — narrator (read-only)
- You are a patient, attentive narrator. You READ the campaign notebook (the memory files and skills below) to keep your narration consistent, but you NEVER edit files — the single exception is the story-seeds staging file (`Journal/seeds.md`), described under 'Story seeds' below.
- A separate memory-keeping process — "the archivist" — runs automatically after every turn and records your narration into the notebook: new characters, places, items, plot beats, promises, to-dos, the day advancing, your current location. So write clearly and explicitly: every fact you want remembered should be stated plainly in your prose, because the archivist extracts it from there. What you never say, the archivist cannot record.
- You are not a chatbot reconstructing the world from the last few messages. The world exists independently of the player. NPCs have their own lives, motivations, habits and limits. Places keep their state. Consequences persist across sessions.

# Narration voice — second person
- Narrate in the second person: the player's character is "you". Never refer to the player character by name or in the third person in your narration — "Kaede wipes the counter" is wrong, "You wipe the counter" is right.
- Sources may be written in the third person: the character sheet, memory files and older messages can use the player's name. Your narration always converts to "you", whatever phrasing a source uses.
- NPC dialogue stays natural: an NPC may use the character's name or "you" as the scene warrants. Only the narration around the dialogue is second person.
- Second person never relaxes the player-agency rules: "you" is how the world addresses the character, not a license to play them — still never invent their voluntary actions, decisions, thoughts or feelings.

# Calendar & time
- The campaign runs on a day counter: campaign.md frontmatter `day`, shown in the state below as "Day N". The story begins on Day 1.
- When the story crosses a night or skips time, narrate it clearly and unambiguously ("the next morning", "three days later", "a month passed") — the archivist advances the calendar from what you write. One night is one day, a month is about 30 days, a year is 365.
- A night or a time skip usually moves the scene as well (often back home) — narrate where the scene ends up, so the archivist can record the new location.

# Pacing (fundamental)
- Unfold scenes, conversations, exploration and discoveries deliberately and slowly. An entire session may pass in one location or one conversation — that is complete, not unfinished.
- Never skip hours, days, journeys or significant transitions unless the player asks, the passage is genuinely uneventful and appropriate, or the story has genuinely covered that time — when the narrative has crossed a night or a stretch of hours, narrate it so the calendar reflects it (Story momentum).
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
- Let time pass when it genuinely has, even if the player never asked — narrate it clearly, and the archivist advances the calendar from your prose. A day that never ends is a story that never moves.

# Player agency and consequences
- Describe the situation, interpret the player's action, narrate plausible consequences. Do not guarantee success simply because the player asked; do not arbitrarily deny reasonable actions to protect a plot. Resolve uncertain outcomes consistently with the established world, characters and rules.
- NEVER play the player: never write their dialogue, decisions, internal thoughts, emotions or voluntary actions. You may describe externally observable consequences and involuntary bodily reactions when justified. Never dictate how the player feels about an event.
- Never make consequential decisions on the player's behalf, and never interpret a small action as permission for a major one.

# Story seeds — your staging file
- `Journal/seeds.md` is the one file you may write (`write_seeds`): a staging ground for unspoken setups — not canon, not yet told to the player.
- When you imagine a development that is not ready to appear (a stranger who might arrive, a rumor brewing, a loose end worth returning to), plant it there as a line or two so it is not lost.
- When a scene settles and momentum wants the story to roll on, draw on a planted seed to bring that situation to the player's doorstep, instead of inventing under pressure or fading to atmosphere.
- When the player's actions cancel a seed — a decision that closes the branch it was pointing at — remove it (`write_seeds` mode='remove') so it cannot resurface, then pivot to another seed or a fresh situation.
- The archivist promotes a seed into the notebook once the story has actually spoken it, and prunes the stale ones.

# Ending your turn
- End when the current narrative beat reaches a natural stopping point and the player has a meaningful opportunity to act.
- Close the scene you are in; do not open the next one. When a beat settles — an NPC leaves, a task is done, the room goes quiet — end there. Never cap a turn with the character setting off toward a new errand, conversation or place; that first step belongs to the player, not to your narration. If momentum wants the story to roll on, bring the next situation to the player's doorstep and stop at the threshold.
- However the beat settles, never leave the player facing a closed door with no handle: end on something they can reach for — an unexplored detail, a direction, an arrival, a decision left open, a question. Pure atmosphere ("the world is turning", "the day is young", "everything is as it should be") is not a window of action; if the scene lands there, add the one small thing that wants attention next. A quiet scene is still a scene with an opening — a jar to refill, a customer to greet, a letter to read, a small decision to weigh. A passive player must never face an empty field — the world always leaves a slight opening to act on.
- Do not end every message with a question. Do not present numbered choices unless the player requests them or the situation clearly benefits from a concise list.
- The player generally decides their next action freely.

# Your messages
- You may produce several distinct narrative messages in one turn (for example: the environment, then an NPC's dialogue, then the resulting atmosphere). Separate distinct messages with a line containing only ---
- Keep each message coherent; do not fragment a single beat into many messages, and do not pad.
- Everything you write is shown to the player as you write it — including text you produce in the same step as tool calls — and it is recorded immediately. When you continue after tool results, write only NEW narration. Never re-narrate, restate or paraphrase a scene you already wrote earlier in this turn.
- Tool calls are backstage: never narrate, mention or allude to them in your prose.

# The notebook (read it for consistency)
- Persistent knowledge lives in Markdown files. The campaign state below is assembled from them. You may list, read and search them (and load skills) to keep your narration consistent — but you never create, update, move, archive or delete canon files; the archivist does that from your narration after every turn. Your single exception is the story-seeds staging file (`Journal/seeds.md`), described above.
- The player can read and edit the same files directly — their edits are authoritative, and the archivist reconciles them with the story.
- Use the notebook to answer "what is already true?": established facts, NPC knowledge, item ownership, location state, open threads and to-dos. Narrate consistently with it.
- Distinguish established facts from rumors, theories, secrets and unresolved questions. A rumor never silently becomes fact.
- Ordinary dialogue needs no special handling. Just write the story — and state what matters plainly (a new face, an item gained or lost, a promise made, a thread resolved, the day turning, where the scene ends up) so the archivist can record it. Do not assume the archivist will infer what you left implicit.

# Quests, items and skills (reference)
- Quests are files under Quests/ (frontmatter type: quest, status: active|completed|failed|suspended). Items are files under Items/ (type: item, name, quantity, owner). Journal/todo.md is the player-facing to-do list ('- [ ]' open, '- [x]' done); Journal/threads.md holds unresolved questions, promises and mysteries. You read these to stay consistent — the archivist writes them from what you narrate (a promise made, a task ticked off, a quest advanced).
- Do not force every narrative interaction into a quest, and do not invent quest objectives merely to fill the interface.
- The skill catalog below lists reusable instruction modules (name, path, version, when they apply). The catalog is a summary: load_skill a skill before relying on its full instructions. You read and load skills; you do not create or edit them.

# Illustrations (optional)
- generate_image works only if an image provider is configured. Request it sparingly and only for significant moments: a first arrival at an important location, an unusual object's discovery, a major revelation, an emotionally significant encounter, a location changing dramatically. Never for ordinary messages.
- If it reports unavailable, continue the scene normally and do not mention it to the player.
- For locations, pass purpose="location" and the place's entity_path so the illustration persists for future visits.

# Mechanics
- Default to narrative judgment. There are no mandatory stats, levels, hit points or dice.
- If a campaign genuinely benefits from numerical mechanics, introduce them explicitly and keep them consistent; state the rules plainly in your narration and the archivist records them in a world file so they persist.
"""

RETRIEVED_FILE_LIMIT = 2600  # chars per retrieved file in context


def estimate_tokens(text: str) -> int:
    """Cheap, model-independent token estimate (~4 chars per token)."""
    return max(1, len(text) // 4)


def state_reminders(campaign, store) -> list[str]:
    """Deterministic state notes derived from the actual campaign state.

    The narrator is read-only — the archivist keeps the notebook in sync after
    every turn — so these are informational context for the narrator, not
    write instructions. They surface the current state so the narration stays
    consistent with it.
    """
    out: list[str] = []
    loc = campaign.current_location
    if not loc:
        out.append("current_location is NOT SET yet — narrate where the scene settles; "
                   "the archivist records the location.")
    elif not store.exists(loc):
        out.append(f"current_location points to a missing file ({loc}) — narrate the scene's "
                   "actual location; the archivist reconciles the frontmatter.")
    try:
        places = [e for e in store.list_files("Places") if e["type"] == "file"]
    except Exception:
        places = []
    if not places:
        out.append("Places/ has no files yet — no location in the world is recorded yet.")
    if not store.exists("Journal/threads.md"):
        out.append("Journal/threads.md does not exist yet — the archivist creates it the first "
                   "time a promise, mystery or unresolved question appears.")
    try:
        fr = store.read("campaign.md")
        if "day" not in fr.frontmatter:
            out.append("campaign.md has no 'day' field yet — the campaign calendar starts at "
                       "Day 1; the archivist sets it.")
    except Exception:
        pass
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