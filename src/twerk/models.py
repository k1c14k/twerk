from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Optional, Set
from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


VALID_ITEM_STATES: Set[str] = {"to_do", "in_progress", "done", "blocked"}

ALLOWED_TRANSITIONS: dict[str, Set[str]] = {
    "to_do": {"in_progress", "blocked"},
    "in_progress": {"done", "to_do", "blocked"},
    "blocked": {"to_do", "in_progress"},
    "done": set(),  # terminal state!
}


def normalize_state(state: str) -> str:
    s = state.strip().lower().replace("-", "_").replace(" ", "_")
    if s in ("todo", "to_do"):
        return "to_do"
    if s in ("inprogress", "in_progress"):
        return "in_progress"
    return s


class TransitionRecord(BaseModel):
    from_state: Optional[str] = None
    to_state: str
    timestamp: str = Field(default_factory=utc_now_iso)
    artifact: Optional[str] = None
    notes: Optional[str] = None
    reason: Optional[str] = None
    blocked_by: List[str] = Field(default_factory=list)


class WorkItemSummary(BaseModel):
    slug: str
    title: str
    tracker: Optional[str] = None
    key: Optional[str] = None
    type: Optional[str] = None
    state: str = "to_do"
    iteration: int = 1
    parent_slug: Optional[str] = None
    blocked_by: List[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class WorkItemDetail(BaseModel):
    slug: str
    title: str
    tracker: Optional[str] = None
    key: Optional[str] = None
    type: Optional[str] = None
    state: str = "to_do"
    iteration: int = 1
    parent_slug: Optional[str] = None
    blocked_reason: Optional[str] = None
    blocked_by: List[str] = Field(default_factory=list)
    description: Optional[str] = None
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    transitions: List[TransitionRecord] = Field(default_factory=list)
    artifacts: List[str] = Field(default_factory=list)

    def to_summary(self) -> WorkItemSummary:
        return WorkItemSummary(
            slug=self.slug,
            title=self.title,
            tracker=self.tracker,
            key=self.key,
            type=self.type,
            state=self.state,
            iteration=self.iteration,
            parent_slug=self.parent_slug,
            blocked_by=self.blocked_by,
            created_at=self.created_at,
            updated_at=self.updated_at,
        )


class IndexData(BaseModel):
    items: List[WorkItemSummary] = Field(default_factory=list)


class TrackerConfig(BaseModel):
    name: str
    type: str = "youtrack"
    url: Optional[str] = None
    project: Optional[str] = None
    token: Optional[str] = None
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class TrackersData(BaseModel):
    trackers: List[TrackerConfig] = Field(default_factory=list)
