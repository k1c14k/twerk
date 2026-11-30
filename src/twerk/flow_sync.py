from __future__ import annotations

import re
from typing import Any, Dict, List, Optional
from twerk.flow_models import FlowInstance, FlowTaskRef
from twerk.models import TransitionRecord, WorkItemDetail, utc_now_iso
from twerk.storage import Storage
from twerk.youtrack import (
    extract_issue_info,
    fetch_issue_data,
    fetch_issue_links,
    is_youtrack_available,
)


def _slugify(text: str) -> str:
    cleaned = re.sub(r"[^\w\s-]", "", text).strip().lower()
    return re.sub(r"[-\s]+", "-", cleaned)


def map_tracker_state_to_kanban(state: Optional[str]) -> str:
    if not state:
        return "to_do"
    s = state.lower().strip()
    if s in ("fixed", "verified", "done", "resolved", "closed", "complete", "completed"):
        return "done"
    if s in ("in progress", "in_progress", "in review", "testing"):
        return "in_progress"
    if s in ("blocked", "can't reproduce", "to be discussed"):
        return "blocked"
    return "to_do"



def sync_flow_from_tracker(
    storage: Storage,
    project: str,
    root_key: str,
    tracker_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Synchronizes a flow hierarchy from issue tracker (e.g. YouTrack)
    and creates/updates corresponding flows and items.
    """
    # 1. Resolve tracker
    if not tracker_name:
        for t in storage.load_trackers().trackers:
            if (t.project and t.project.lower() == project.lower()) or t.name.lower() == project.lower():
                tracker_name = t.name
                break
        if not tracker_name:
            tracker_name = "atlfin" if project.upper() == "KGD" else project.lower()

    # 2. Fetch root issue
    root_data = fetch_issue_data(key=root_key, tracker=tracker_name)
    if not root_data:
        raise RuntimeError(
            f"Nie udało się pobrać danych dla zgłoszenia {root_key} z trackera '{tracker_name}'."
        )

    root_info = extract_issue_info(root_data)
    root_summary = root_info.get("summary") or root_key
    root_desc = root_info.get("description") or ""
    root_type = (root_info.get("type") or "").lower()
    root_state = root_info.get("state") or "Submitted"

    # Extract Gherkin from description if available
    gherkin_match = re.search(r"```gherkin(.*?)```", root_desc, re.DOTALL)
    gherkin_text = gherkin_match.group(1).strip() if gherkin_match else ""

    # 3. Fetch issue links
    links = fetch_issue_links(key=root_key, tracker=tracker_name)
    subtasks: List[Dict[str, Any]] = []
    parent_epic: Optional[Dict[str, Any]] = None

    for link in links:
        link_type = link.get("linkType", {}).get("name", "")
        direction = link.get("direction", "")
        issues = link.get("issues", [])

        if link_type == "Subtask":
            if direction == "OUTWARD":
                subtasks.extend(issues)
            elif direction == "INWARD" and issues:
                parent_epic = issues[0]

    # Ensure catalog has flow definitions
    catalog = storage.load_flow_catalog()
    if not catalog.flows:
        # try to register default flowdef if available
        storage.load_flow_catalog()

    created_items: List[WorkItemDetail] = []
    task_refs: List[FlowTaskRef] = []

    # 4. Process subtasks and map to Kanban items
    for sub in subtasks:
        sub_key = sub.get("idReadable")
        if not sub_key:
            continue

        sub_info = extract_issue_info(sub)
        sub_type_raw = (sub_info.get("type") or "").lower()
        sub_state_raw = sub_info.get("state")
        sub_summary = sub_info.get("summary") or sub_key
        summary_upper = sub_summary.upper()

        # Role & type mapping
        if "scenariusz" in sub_type_raw or "test" in sub_type_raw or summary_upper.startswith("TC-"):
            role = "testScenario"
            type_name = "TestTask"
        elif "bug" in sub_type_raw or "błąd" in sub_type_raw or summary_upper.startswith("BUG-") or "problem" in sub_type_raw:
            role = "bug"
            type_name = "BugTask"
        elif "feedback" in sub_type_raw or summary_upper.startswith("FB-"):
            role = "feedback"
            type_name = "FeedbackTask"
        elif "review" in sub_type_raw:
            role = "review"
            type_name = "ReviewTask"
        else:
            role = "code"
            type_name = "CodeTask"

        target_state = map_tracker_state_to_kanban(sub_state_raw)

        # Check existing item by key
        existing_item = storage.find_item_by_key(sub_key, tracker=tracker_name)
        if existing_item:
            item = existing_item
            if item.state != target_state:
                item.transitions.append(
                    TransitionRecord(
                        from_state=item.state,
                        to_state=target_state,
                        timestamp=utc_now_iso(),
                        notes=f"Aktualizacja stanu z trackera: {sub_state_raw or 'nieokreślony'}",
                    )
                )
                item.state = target_state
                item.type = role
                item.updated_at = utc_now_iso()
                storage.save_item(item)
        else:
            # Generate slug
            prefix = sub_summary.split(":")[0].strip() if ":" in sub_summary else sub_key
            slug_base = _slugify(f"{prefix}-{sub_key}")
            slug = slug_base
            count = 2
            while storage.item_exists(slug):
                slug = f"{slug_base}-{count}"
                count += 1

            item = WorkItemDetail(
                slug=slug,
                title=sub_summary,
                tracker=tracker_name,
                key=sub_key,
                type=role,
                state=target_state,
                created_at=utc_now_iso(),
                updated_at=utc_now_iso(),
                transitions=[
                    TransitionRecord(
                        from_state=None,
                        to_state=target_state,
                        timestamp=utc_now_iso(),
                        notes=f"Zsynchronizowano z {sub_key} (stan trackera: {sub_state_raw or 'nieokreślony'})",
                    )
                ],
                artifacts=[],
            )
            storage.save_item(item)
            created_items.append(item)

        task_refs.append(
            FlowTaskRef(
                role=role,
                type=type_name,
                slug=item.slug,
                key=sub_key,
                status=item.state,
            )
        )

    # 5. Create or update parent Epic flow if exists
    parent_flow_id = None
    created_parent_flow = None
    if parent_epic:
        p_key = parent_epic.get("idReadable")
        if p_key:
            p_info = extract_issue_info(parent_epic)
            p_summary = p_info.get("summary") or p_key
            p_state = p_info.get("state") or "Submitted"
            parent_flow_id = p_key.lower()

            parent_flow = storage.load_flow_instance(parent_flow_id)
            if not parent_flow:
                parent_flow = FlowInstance(
                    id=parent_flow_id,
                    flow_def="KGDFlow",
                    project=project,
                    title=p_summary,
                    logical_status="to_do",
                    props={
                        "epic": p_key,
                        "epicStatus": p_state,
                        "description": p_summary,
                    },
                    subflows=[root_key.lower()],
                    tasks=[],
                    created_at=utc_now_iso(),
                    updated_at=utc_now_iso(),
                )
            else:
                if root_key.lower() not in parent_flow.subflows:
                    parent_flow.subflows.append(root_key.lower())
            storage.save_flow_instance(parent_flow)
            created_parent_flow = parent_flow

    # 6. Create Story Flow instance
    story_flow_id = root_key.lower()
    story_flow = FlowInstance(
        id=story_flow_id,
        flow_def="KGDStoryFlow",
        project=project,
        title=root_summary,
        logical_status="to_do",
        props={
            "userStory": root_key,
            "userStoryStatus": root_state,
            "gherkin": gherkin_text,
            "description": root_summary,
        },
        parent_flow_id=parent_flow_id,
        subflows=[],
        tasks=task_refs,
        created_at=utc_now_iso(),
        updated_at=utc_now_iso(),
    )
    storage.save_flow_instance(story_flow)

    # 7. Evaluate logical statuses
    updated_story = storage.evaluate_and_update_flow_status(story_flow_id)
    updated_parent = (
        storage.evaluate_and_update_flow_status(parent_flow_id)
        if parent_flow_id
        else None
    )

    return {
        "story_flow": updated_story,
        "parent_flow": updated_parent,
        "items": created_items,
        "task_refs": task_refs,
    }
