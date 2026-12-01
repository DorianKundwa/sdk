"""Conversation persistence.

Each conversation is a JSON document in ``logs/conversations`` so history
survives restarts and can be listed from the web UI.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path


def _now() -> float:
    return time.time()


@dataclass
class Message:
    role: str  # "user" | "assistant" | "system" | "tool"
    content: str
    created_at: float = field(default_factory=_now)

    def as_dict(self) -> dict:
        return {"role": self.role, "content": self.content, "created_at": self.created_at}


@dataclass
class Conversation:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    title: str = "New conversation"
    created_at: float = field(default_factory=_now)
    updated_at: float = field(default_factory=_now)
    model: str = ""
    messages: list[Message] = field(default_factory=list)

    def add(self, role: str, content: str) -> Message:
        message = Message(role=role, content=content)
        self.messages.append(message)
        self.updated_at = _now()
        if role == "user" and self.title == "New conversation":
            self.title = (content.strip().splitlines() or ["New conversation"])[0][:60]
        return message

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "model": self.model,
            "messages": [m.as_dict() for m in self.messages],
        }

    def transcript(self, limit: int = 12) -> str:
        """Recent turns formatted for the model's context."""
        recent = [m for m in self.messages if m.role in {"user", "assistant"}][-limit:]
        return "\n\n".join(f"{m.role.upper()}: {m.content[:1500]}" for m in recent)


class ConversationStore:
    def __init__(self, directory: str | Path):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def path_for(self, conversation_id: str) -> Path:
        safe_id = "".join(c for c in conversation_id if c.isalnum() or c in "-_")
        return self.directory / f"{safe_id}.json"

    def save(self, convo: Conversation) -> Path:
        path = self.path_for(convo.id)
        path.write_text(json.dumps(convo.as_dict(), indent=2), encoding="utf-8")
        return path

    def load(self, conversation_id: str) -> Conversation | None:
        path = self.path_for(conversation_id)
        if not path.is_file():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        convo = Conversation(
            id=raw.get("id", conversation_id),
            title=raw.get("title", "Conversation"),
            created_at=raw.get("created_at", _now()),
            updated_at=raw.get("updated_at", _now()),
            model=raw.get("model", ""),
        )
        for item in raw.get("messages", []):
            convo.messages.append(
                Message(
                    role=item.get("role", "user"),
                    content=item.get("content", ""),
                    created_at=item.get("created_at", _now()),
                )
            )
        return convo

    def list(self, limit: int = 30) -> list[dict]:
        items = []
        for path in sorted(
            self.directory.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True
        )[:limit]:
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            items.append(
                {
                    "id": raw.get("id", path.stem),
                    "title": raw.get("title", path.stem),
                    "updated_at": raw.get("updated_at", 0),
                    "model": raw.get("model", ""),
                    "message_count": len(raw.get("messages", [])),
                }
            )
        return items
