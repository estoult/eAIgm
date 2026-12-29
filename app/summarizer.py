"""Session summarization for long-term continuity.

When enough conversation has accumulated since the last summary, the GM model
compresses it into a session summary Markdown file under
``Memories/sessions/``. Summaries are derived representations: they never
override the authoritative memory files, and manual player edits are never
undone by consolidation.
"""
from __future__ import annotations

from datetime import datetime, timezone

SUMMARIZER_SYSTEM = (
    "You are summarizing passages of a persistent text RPG for continuity. "
    "Write a compact but complete summary of the events below, in order: "
    "what happened, which characters were met and how relations changed, "
    "which locations were visited and their state, items obtained or lost, "
    "promises made, questions left unresolved, and any facts established versus "
    "merely rumored. Preserve causality, chronology and uncertainty. "
    "Use short prose and bullet lists. No preamble, no commentary."
)

MAX_SUMMARY_INPUT_CHARS = 40000


class Summarizer:
    def __init__(self, campaign, provider, cfg: dict):
        self.campaign = campaign
        self.provider = provider
        ctx = cfg.get("context", {})
        self.threshold = int(ctx.get("summarize_after_messages", 24))

    async def maybe_summarize(self) -> str | None:
        """Summarize if enough new messages accumulated. Returns the summary or None."""
        db = self.campaign.db
        store = self.campaign.store
        last_id = int(db.get_meta("last_summarized_message_id", 0) or 0)
        count = db.message_count_since(last_id)
        if count < self.threshold:
            return None
        messages = db.messages(after_id=last_id)
        if not messages:
            return None

        transcript = "\n".join(
            f"{'PLAYER' if m['role'] == 'player' else 'GM'}: {m['content']}"
            for m in messages if m["role"] in ("player", "gm")
        )
        if len(transcript) > MAX_SUMMARY_INPUT_CHARS:
            transcript = "…\n" + transcript[-MAX_SUMMARY_INPUT_CHARS:]

        result = await self.provider.chat(
            [{"role": "system", "content": SUMMARIZER_SYSTEM},
             {"role": "user", "content": transcript}],
            max_tokens=700, temperature=0.3,
        )
        summary = (result.content or "").strip()
        if not summary:
            return None

        # Write the session summary as a real Markdown file (authoritative record
        # of the summary; the DB only keeps the pointer).
        try:
            entries = store.list_files("Memories/sessions")
            existing = sorted(e["path"] for e in entries if e["type"] == "file")
        except Exception:
            existing = []
        n = len(existing) + 1
        path = f"Memories/sessions/session-{n:03d}.md"
        while store.exists(path):
            n += 1
            path = f"Memories/sessions/session-{n:03d}.md"
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        store.create(
            path,
            f"## Session {n} — {now[:10]}\n\n{summary}\n",
            author="system",
            frontmatter={"id": f"session-{n:03d}", "type": "session-summary",
                         "created_at": now,
                         "covers_messages": f"{messages[0]['id']}-{messages[-1]['id']}"},
        )
        db.set_meta("last_summarized_message_id", messages[-1]["id"])
        return summary