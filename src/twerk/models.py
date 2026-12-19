from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Optional, Set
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


def infer_artifact_kind(filename: str) -> str:
    lower = filename.lower()
    if "confirm" in lower or "repro" in lower:
        return "confirmation_log"
    if "test" in lower or "verify" in lower:
        return "testing_log"
    if "review" in lower:
        return "review_log"
    if "fix" in lower:
        return "fix_log"
    if lower.endswith((".md", ".log", ".txt")):
        return "log"
    return "other"


class ArtifactInfo(BaseModel):
    name: str
    path: str
    exists: bool = True
    kind: str = "other"


class NextAction(BaseModel):
    id: str
    label: str
    command: str
    target_state: Optional[str] = None
    artifact_required: Optional[str] = None
    pr_required: bool = False
    requires_reason: bool = False
    creates_item: Optional[str] = None


class TransitionRecord(BaseModel):
    from_state: Optional[str] = None
    to_state: str
    timestamp: str = Field(default_factory=utc_now_iso)
    artifact: Optional[str] = None
    pr_url: Optional[str] = None
    notes: Optional[str] = None
    reason: Optional[str] = None
    blocked_by: List[str] = Field(default_factory=list)


class WorkItemSummary(BaseModel):
    slug: str
    title: str
    project: Optional[str] = None
    tracker: Optional[str] = None
    key: Optional[str] = None
    type: Optional[str] = None
    state: str = "to_do"
    iteration: int = 1
    parent_slug: Optional[str] = None
    pr_url: Optional[str] = None
    blocked_by: List[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class WorkItemDetail(BaseModel):
    slug: str
    title: str
    project: Optional[str] = None
    tracker: Optional[str] = None
    key: Optional[str] = None
    type: Optional[str] = None
    state: str = "to_do"
    iteration: int = 1
    parent_slug: Optional[str] = None
    pr_url: Optional[str] = None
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
            project=self.project,
            tracker=self.tracker,
            key=self.key,
            type=self.type,
            state=self.state,
            iteration=self.iteration,
            parent_slug=self.parent_slug,
            pr_url=self.pr_url,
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
    state_map: Dict[str, str] = Field(default_factory=dict)
    auto_sync: bool = False
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class TrackersData(BaseModel):
    trackers: List[TrackerConfig] = Field(default_factory=list)


class ProjectConfig(BaseModel):
    name: str
    repo_path: Optional[str] = None
    tracker: Optional[str] = None
    flowdef: Optional[str] = None
    base_branch: str = "main"
    branch_template: str = "twerk/{type}/{slug}"
    default_worktree_dir: str = "/tmp/twerk-worktrees"
    env_instructions: Optional[str] = None
    sync_roots: List[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class ProjectsData(BaseModel):
    projects: List[ProjectConfig] = Field(default_factory=list)


class WorktreeSession(BaseModel):
    slug: str
    project: Optional[str] = None
    repo_path: str
    worktree_path: str
    branch: str
    base_branch: str = "main"
    created_at: str = Field(default_factory=utc_now_iso)


class WorkspacesData(BaseModel):
    workspaces: List[WorktreeSession] = Field(default_factory=list)
