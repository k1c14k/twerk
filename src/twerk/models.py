from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Optional
from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class TransitionRecord(BaseModel):
    from_state: Optional[str] = None
    to_state: str
    timestamp: str = Field(default_factory=utc_now_iso)
    artifact: Optional[str] = None
    notes: Optional[str] = None


class WorkItemSummary(BaseModel):
    slug: str
    title: str
    tracker: Optional[str] = None
    key: Optional[str] = None
    type: Optional[str] = None
    state: str
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class WorkItemDetail(BaseModel):
    slug: str
    title: str
    tracker: Optional[str] = None
    key: Optional[str] = None
    type: Optional[str] = None
    state: str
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

