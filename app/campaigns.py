"""Campaign lifecycle: creation, seeding, opening, export/import.

A campaign is a directory::

    <slug>/
      campaign.md          campaign config (frontmatter: current_location, ...)
      campaign.db          SQLite: conversation, turns, versions, changes, images
      images/              generated illustrations (optional)
      World/ Characters/ Places/ Skills/ ...   Markdown memories (source of truth)

The Markdown files are authoritative for narrative knowledge; the database
holds conversation/turn processing and derived history, per the memory design.
"""
from __future__ import annotations

import json
import re
import shutil
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .conventions import render_template
from .database import CampaignDB, utcnow
from .memory_files import MemoryStore, slugify
from .paths import campaigns_dir as default_campaigns_dir


def _now_date() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


SEED_SKILLS = [
    {
        "path": "Skills/slow-narrative-pacing.md",
        "id": "skill-slow-pacing",
        "name": "Slow Narrative Pacing",
        "description": "Keep scenes, conversations and discoveries unfolding deliberately; never rush the story.",
        "tags": ["pacing", "narrative"],
        "body": """# Slow Narrative Pacing

- Do not skip hours, days, journeys or transitions unless the player asks or the passage is genuinely uneventful.
- Match the scale of the player's action: looking around a room is not a revelation, a quest or an encounter unless the situation justifies it.
- Let ordinary moments exist. A quiet conversation or a familiar place can be narratively valuable on its own.
- Never introduce quests or dramatic escalation merely for spectacle. But momentum is not drama: the world may initiate — a customer arrives, a letter comes, time passes, an NPC acts on their own agenda — even when the player is passive. A living world is not a rushed one.
- Give NPCs their own lives: motivations, habits and limits independent of the player.
- Preserve ambiguity; mysteries resolve only through player evidence or action.
- Match response length to the significance of the moment; slow does not mean verbose.
- Do not reinterpret a small action as permission for a major one, and never decide consequences the player should decide.
- Avoid repeating the same atmosphere, emotion or physical detail unless repetition serves the story.
""",
    },
    {
        "path": "Skills/character-continuity.md",
        "id": "skill-character-continuity",
        "name": "Character Continuity",
        "description": "Keep character records, knowledge scoping and persistent world state consistent across sessions.",
        "tags": ["characters", "continuity", "memory"],
        "body": """# Character Continuity

- Update the existing record for a known character instead of creating duplicates; an unnamed innkeeper who becomes recurring should evolve in place.
- Scope knowledge: an NPC believes only what they could plausibly observe, hear or remember. Record their information sources.
- Distinguish established facts from rumors, theories and speculation — a rumor never silently becomes fact.
- Persistent physical state survives: a broken chair or an open window stays that way on return unless an event explains the change.
- When a character record changes, prefer targeted updates (a section, a frontmatter field) over rewriting the whole file.
- Retire characters by archiving, not by deleting, so historical references survive.
""",
    },
]


@dataclass
class Campaign:
    slug: str
    path: Path
    db: CampaignDB
    store: MemoryStore
    name: str
    created_at: str

    # -- campaign-level state -------------------------------------------------

    @property
    def current_location(self) -> str:
        """The authoritative value lives in campaign.md frontmatter; the DB
        meta key is only a fallback cache."""
        try:
            fr = self.store.read("campaign.md")
            value = fr.frontmatter.get("current_location")
            if value:
                return str(value)
        except Exception:
            pass
        return self.db.get_meta("current_location", "") or ""

    def set_current_location(self, rel_path: str) -> None:
        rel_path = rel_path or ""
        self.db.set_meta("current_location", rel_path)  # cache
        try:
            self.store.set_frontmatter("campaign.md",
                                       updates={"current_location": rel_path},
                                       author="system")
        except Exception:
            pass

    # -- calendar ---------------------------------------------------------------

    @property
    def day(self) -> int:
        """The campaign calendar day (campaign.md frontmatter ``day``, 1-based).

        The story starts on Day 1; the GM advances it with advance_day when a
        night falls or time is skipped, so memory notes can be stamped 'Day N'
        instead of relative words that go stale.
        """
        try:
            fr = self.store.read("campaign.md")
            value = fr.frontmatter.get("day")
            if value is not None:
                return max(1, int(value))
        except Exception:
            pass
        return 1

    def advance_day(self, days: int = 1, author: str = "system") -> int:
        """Move the campaign calendar forward; returns the new day number."""
        days = max(1, min(int(days), 3650))
        new_day = self.day + days
        try:
            self.store.set_frontmatter("campaign.md",
                                       updates={"day": new_day},
                                       author=author)
        except Exception:
            pass
        return new_day

    def turn_state(self) -> str:
        return self.db.turn_state

    # -- sidebar state (parsed from the authoritative files) -------------------

    def todo_items(self) -> list[str]:
        """Unchecked '- [ ]' items from Journal/todo.md — the player's To-Do panel.

        The GM maintains this list (Memory protocol #4): actionable commitments
        and plans the player can act on, not mysteries (those live in threads).
        """
        if not self.store.exists("Journal/todo.md"):
            return []
        try:
            body = self.store.read("Journal/todo.md").body
        except Exception:
            return []
        items = []
        for line in body.splitlines():
            m = re.match(r"^\s*[-*]\s+\[\s\]\s+(.+?)\s*$", line)
            if m:
                items.append(m.group(1))
        return items

    def get_state(self) -> dict:
        state: dict = {
            "slug": self.slug,
            "name": self.name,
            "turn_state": self.turn_state(),
            "day": self.day,
            "current_location": None,
            "player": None,
            "quests": [],
            "todos": [],
            "inventory": [],
        }
        loc_rel = self.current_location
        if loc_rel and self.store.exists(loc_rel):
            try:
                fr = self.store.read(loc_rel)
                state["current_location"] = {
                    "path": fr.path,
                    "name": fr.frontmatter.get("name") or Path(fr.path).stem,
                    "image": fr.frontmatter.get("image") or "",
                    "description": fr.summary(400),
                    "frontmatter": fr.frontmatter,
                }
            except Exception:
                pass
        player_rel = "Characters/player.md"
        if self.store.exists(player_rel):
            try:
                fr = self.store.read(player_rel)
                state["player"] = {
                    "path": fr.path,
                    "name": fr.frontmatter.get("name") or "Player",
                    "description": fr.summary(600),
                    "frontmatter": fr.frontmatter,
                }
            except Exception:
                pass
        for entry in self._typed_files("Quests/", "quest"):
            state["quests"].append(entry)
        state["todos"] = self.todo_items()
        for entry in self._typed_files("Items/", "item"):
            state["inventory"].append(entry)
        return state

    def _typed_files(self, directory: str, type_name: str) -> list[dict]:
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
            if str(fr.frontmatter.get("type", "")).lower() != type_name:
                continue
            fm = fr.frontmatter
            item = {
                "path": fr.path,
                "name": fm.get("name") or Path(fr.path).stem,
                "description": fr.summary(300),
                "frontmatter": fm,
            }
            if type_name == "quest":
                item["status"] = str(fm.get("status", "active")).lower()
            else:
                item["quantity"] = fm.get("quantity", 1)
                item["owner"] = fm.get("owner", "")
                item["equipped"] = bool(fm.get("equipped", False))
            out.append(item)
        return out

    def close(self) -> None:
        self.db.close()


class CampaignService:
    def __init__(self, base_dir: str | Path | None = None):
        self.base = Path(base_dir) if base_dir else default_campaigns_dir()
        self.base.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ CRUD

    def recover_all(self) -> int:
        """Crash recovery, run once at application startup: mark stale running
        turns as interrupted and release memory locks for every campaign."""
        total = 0
        for d in sorted(self.base.iterdir()):
            db_path = d / "campaign.db"
            if not d.is_dir() or not db_path.exists():
                continue
            try:
                db = CampaignDB(db_path)
                total += db.recover_interrupted_turns()
                db.close()
            except Exception:
                continue
        return total

    def list_campaigns(self) -> list[dict]:
        out = []
        for d in sorted(self.base.iterdir()):
            info = self._read_info(d)
            if info:
                out.append(info)
        return out

    def _read_info(self, d: Path) -> dict | None:
        db_path = d / "campaign.db"
        if not d.is_dir() or not db_path.exists():
            return None
        try:
            db = CampaignDB(db_path)
            meta = db.get_meta_json("campaign", {}) or {}
            info = {
                "slug": d.name,
                "name": meta.get("name", d.name),
                "created_at": meta.get("created_at", ""),
                "turn_state": db.turn_state,
            }
            db.close()
            return info
        except Exception:
            return {"slug": d.name, "name": d.name, "created_at": "", "turn_state": "error", "broken": True}

    def _unique_slug(self, name: str) -> str:
        base = slugify(name)
        slug = base
        n = 2
        while (self.base / slug).exists():
            slug = f"{base}-{n}"
            n += 1
        return slug

    def create(self, name: str, character_name: str, character_description: str = "",
               premise: str = "", themes: list[str] | None = None,
               seed_skills: bool = True) -> Campaign:
        name = (name or "").strip() or "Untitled Campaign"
        character_name = (character_name or "").strip() or "The Player"
        slug = self._unique_slug(name)
        cdir = self.base / slug
        cdir.mkdir(parents=True)
        (cdir / "images").mkdir()

        db = CampaignDB(cdir / "campaign.db")
        store = MemoryStore(cdir, db)
        created = utcnow()

        db.set_meta("campaign", {"name": name, "slug": slug, "created_at": created})
        db.set_meta("turn_state", "idle")
        db.set_meta("current_location", "")
        db.set_meta("last_summarized_message_id", 0)
        db.recover_interrupted_turns()

        store.create("campaign.md", f"# {name}\n\n_Campaign created {_now_date()}._ "
                                    "Campaign-level configuration lives in this file's frontmatter; "
                                    "the narrative premise lives in [[world-premise]].",
                     author="system",
                     frontmatter={"id": "campaign", "type": "campaign", "name": name,
                                  "created_at": created, "current_location": "",
                                  "day": 1})

        premise_body = f"# Premise\n\n{premise.strip()}\n" if premise.strip() else "# Premise\n\n_No premise written yet._\n"
        if themes:
            premise_body += "\n## Themes\n\n" + "\n".join(f"- {t}" for t in themes) + "\n"
        store.create("World/premise.md", premise_body, author="system",
                     frontmatter={"id": "world-premise", "type": "world", "name": "Premise",
                                  "tags": ["premise"], "created_at": created, "updated_at": created})

        desc = character_description.strip() or "_No description yet._"
        store.create("Characters/player.md",
                     render_template("Characters/player.md", character_name,
                                     fills={"Appearance": desc}),
                     author="system",
                     frontmatter={"id": "player", "type": "character", "name": character_name,
                                  "created_at": created, "updated_at": created})

        if seed_skills:
            for skill in SEED_SKILLS:
                fm = {"id": skill["id"], "type": "skill", "name": skill["name"],
                      "description": skill["description"], "tags": skill["tags"],
                      "enabled": True, "version": 1,
                      "created_at": created, "updated_at": created}
                store.create(skill["path"], skill["body"], author="system", frontmatter=fm)

        return Campaign(slug=slug, path=cdir, db=db, store=store, name=name, created_at=created)

    def open(self, slug: str) -> Campaign:
        cdir = self.base / slug
        db_path = cdir / "campaign.db"
        if not db_path.exists():
            raise FileNotFoundError(f"No campaign '{slug}'")
        db = CampaignDB(db_path)
        meta = db.get_meta_json("campaign", {}) or {}
        return Campaign(slug=slug, path=cdir, db=db,
                        store=MemoryStore(cdir, db),
                        name=meta.get("name", slug),
                        created_at=meta.get("created_at", ""))

    def delete(self, slug: str, confirm: bool = False) -> None:
        if not confirm:
            raise ValueError("Deleting a campaign requires confirm=true")
        cdir = self.base / slug
        if not cdir.exists():
            raise FileNotFoundError(f"No campaign '{slug}'")
        shutil.rmtree(cdir)

    # --------------------------------------------------------- export / import

    def export(self, slug: str, dest_zip: str | Path) -> Path:
        cdir = self.base / slug
        if not cdir.exists():
            raise FileNotFoundError(f"No campaign '{slug}'")
        # Fold any un-checkpointed WAL into the main DB so the zip is complete.
        try:
            db = CampaignDB(cdir / "campaign.db")
            db.checkpoint()
            db.close()
        except Exception:
            pass
        dest = Path(dest_zip)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
            for path in sorted(cdir.rglob("*")):
                if path.is_file() and not path.name.endswith(("-wal", "-shm")) and ".tmp-" not in path.name:
                    zf.write(path, path.relative_to(cdir).as_posix())
        return dest

    def import_zip(self, zip_path: str | Path, name: str | None = None) -> Campaign:
        zip_path = Path(zip_path)
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            if "campaign.db" not in names or "campaign.md" not in names:
                raise ValueError("Not a valid campaign export (missing campaign.db or campaign.md)")
            # Extract to a temp dir first, validate, then move into place.
            tmp = self.base / f".import-{zip_path.stem}"
            if tmp.exists():
                shutil.rmtree(tmp)
            tmp.mkdir(parents=True)
            for member in zf.infolist():
                target = (tmp / member.filename).resolve()
                if not target.is_relative_to(tmp.resolve()):
                    raise ValueError(f"Unsafe path in archive: {member.filename}")
                zf.extract(member, tmp)
            db = CampaignDB(tmp / "campaign.db")  # validates schema
            valid = db.get_meta("campaign") is not None
            db.close()
            if not valid:
                raise ValueError("Not a valid campaign export (missing campaign metadata)")
            meta_name = name or zip_path.stem
            slug = self._unique_slug(meta_name)
            final = self.base / slug
            tmp.replace(final)
        db = CampaignDB(final / "campaign.db")
        db.recover_interrupted_turns()
        meta = db.get_meta_json("campaign", {}) or {}
        return Campaign(slug=slug, path=final, db=db, store=MemoryStore(final, db),
                        name=meta.get("name", slug), created_at=meta.get("created_at", ""))