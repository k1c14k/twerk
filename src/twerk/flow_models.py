from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class FlowDefinition(BaseModel):
    name: str
    project: Optional[str] = None
    props: Dict[str, str] = Field(default_factory=dict)
    tasks: Dict[str, str] = Field(default_factory=dict)
    subflows: Dict[str, str] = Field(default_factory=dict)
    logical_status: Dict[str, str] = Field(default_factory=dict)
    rules: Dict[str, str] = Field(default_factory=dict)


class TaskDefinition(BaseModel):
    name: str
    inherits: Optional[str] = None
    props: Dict[str, str] = Field(default_factory=dict)
    rules: Dict[str, str] = Field(default_factory=dict)
    logical_status: Dict[str, str] = Field(default_factory=dict)
    artifact_required: Optional[str] = None
    prompt_template: Optional[str] = None
    tracker_state_map: Dict[str, str] = Field(default_factory=dict)


class FlowCatalog(BaseModel):
    flows: Dict[str, FlowDefinition] = Field(default_factory=dict)
    tasks: Dict[str, TaskDefinition] = Field(default_factory=dict)


class FlowTaskRef(BaseModel):
    role: str
    type: str
    slug: str
    key: Optional[str] = None
    status: str = "to_do"


class FlowInstance(BaseModel):
    id: str
    flow_def: str
    project: Optional[str] = None
    title: str
    logical_status: str = "to_do"
    props: Dict[str, Any] = Field(default_factory=dict)
    parent_flow_id: Optional[str] = None
    subflows: List[str] = Field(default_factory=list)
    tasks: List[FlowTaskRef] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)

    def to_summary(self) -> FlowSummary:
        return FlowSummary(
            id=self.id,
            flow_def=self.flow_def,
            project=self.project,
            title=self.title,
            logical_status=self.logical_status,
            parent_flow_id=self.parent_flow_id,
            tasks_count=len(self.tasks),
            subflows_count=len(self.subflows),
            updated_at=self.updated_at,
        )


class FlowSummary(BaseModel):
    id: str
    flow_def: str
    project: Optional[str] = None
    title: str
    logical_status: str = "to_do"
    parent_flow_id: Optional[str] = None
    tasks_count: int = 0
    subflows_count: int = 0
    updated_at: str = Field(default_factory=utc_now_iso)


class FlowIndexData(BaseModel):
    flows: List[FlowSummary] = Field(default_factory=list)
