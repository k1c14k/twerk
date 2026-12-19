from __future__ import annotations

from typing import Any, Dict, List, Optional

from twerk.actions import compute_next_actions
from twerk.flow_models import FlowCatalog, FlowInstance
from twerk.models import ProjectConfig, TrackerConfig, WorkItemDetail
from twerk.storage import Storage


def build_flows_by_item(flows: List[FlowInstance]) -> Dict[str, List[FlowInstance]]:
    """Indexes owning FlowInstance objects by WorkItem slug in a single pass."""
    mapping: Dict[str, List[FlowInstance]] = {}
    for fl in flows:
        for tref in fl.tasks:
            mapping.setdefault(tref.slug, []).append(fl)
    return mapping


def build_item_payload(
    item: WorkItemDetail,
    storage: Storage,
    *,
    catalog: Optional[FlowCatalog] = None,
    projects: Optional[List[ProjectConfig]] = None,
    trackers: Optional[List[TrackerConfig]] = None,
    flows_by_item: Optional[Dict[str, List[FlowInstance]]] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Builds the full JSON payload for a WorkItemDetail (including artifacts_detail, next_actions, flow_ids)."""
    item_flows = (
        flows_by_item.get(item.slug, [])
        if flows_by_item is not None
        else storage.find_flows_for_item(item.slug)
    )
    effective_project = item.project or storage.resolve_project_name(
        tracker=item.tracker,
        key=item.key,
        slug=item.slug,
        projects=projects,
        trackers=trackers,
        flows_by_item=flows_by_item,
    )
    proj_cfg = storage.find_project_for_item(
        item,
        projects=projects,
        flows_by_item=flows_by_item,
    )
    if proj_cfg is None and effective_project and projects is not None:
        proj_cfg = next(
            (p for p in projects if p.name.lower() == effective_project.lower()),
            None,
        )

    payload = item.model_dump(mode="json")
    payload["project"] = effective_project
    artifacts_info = storage.get_item_artifacts_info(item.slug, item=item)
    next_actions = compute_next_actions(
        item,
        storage,
        catalog=catalog,
        item_flows=item_flows,
        project=proj_cfg,
        projects=projects,
        flows_by_item=flows_by_item,
    )
    payload["artifacts_detail"] = [a.model_dump(mode="json") for a in artifacts_info]
    payload["next_actions"] = [a.model_dump(mode="json") for a in next_actions]
    payload["flow_ids"] = [fl.id for fl in item_flows]
    if extra:
        payload.update(extra)
    return payload


def build_snapshot(
    storage: Storage,
    *,
    project: Optional[str] = None,
) -> Dict[str, Any]:
    """Builds a single-pass, consistent workspace snapshot (projects, trackers, full flows, full items, workspaces)."""
    projects = storage.load_projects().projects
    trackers = storage.load_trackers().trackers
    catalog = storage.load_flow_catalog()
    all_flows = storage.load_all_flow_instances()
    all_items = storage.load_all_items()
    workspaces = storage.load_workspaces().workspaces

    flows_by_item = build_flows_by_item(all_flows)
    project_filter_lower = project.strip().lower() if project and project.strip() else None

    if project_filter_lower:
        filtered_projects = [
            p for p in projects if p.name.lower() == project_filter_lower
        ]
        filtered_flows = [
            fl
            for fl in all_flows
            if fl.project and fl.project.strip().lower() == project_filter_lower
        ]
    else:
        filtered_projects = projects
        filtered_flows = all_flows

    item_payloads: List[Dict[str, Any]] = []
    filtered_slugs: set[str] = set()
    used_trackers: set[str] = set()

    for item in all_items:
        effective_project = item.project or storage.resolve_project_name(
            tracker=item.tracker,
            key=item.key,
            slug=item.slug,
            projects=projects,
            trackers=trackers,
            flows_by_item=flows_by_item,
        )
        if project_filter_lower:
            if not effective_project or effective_project.strip().lower() != project_filter_lower:
                continue

        entry = build_item_payload(
            item,
            storage,
            catalog=catalog,
            projects=projects,
            trackers=trackers,
            flows_by_item=flows_by_item,
        )
        item_payloads.append(entry)
        filtered_slugs.add(item.slug)
        if item.tracker:
            used_trackers.add(item.tracker.lower())

    if project_filter_lower:
        for p in filtered_projects:
            if p.tracker:
                used_trackers.add(p.tracker.lower())
        filtered_trackers = [t for t in trackers if t.name.lower() in used_trackers]
        filtered_workspaces = [
            ws
            for ws in workspaces
            if (ws.project and ws.project.strip().lower() == project_filter_lower)
            or ws.slug in filtered_slugs
        ]
    else:
        filtered_trackers = trackers
        filtered_workspaces = workspaces

    canonical_filter: Optional[str] = None
    if project_filter_lower:
        canonical_filter = (
            filtered_projects[0].name if filtered_projects else project.strip()
        )

    return {
        "twerk_dir": str(storage.root.resolve()),
        "project": canonical_filter,
        "projects": [p.model_dump(mode="json") for p in filtered_projects],
        "trackers": [t.model_dump(mode="json") for t in filtered_trackers],
        "flows": [fl.model_dump(mode="json") for fl in filtered_flows],
        "items": item_payloads,
        "workspaces": [ws.model_dump(mode="json") for ws in filtered_workspaces],
    }
