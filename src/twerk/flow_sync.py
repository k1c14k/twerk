from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple
from twerk.flow_models import FlowDefinition, FlowInstance, FlowTaskRef
from twerk.github import (
    extract_github_issue_info,
    fetch_github_issue,
    fetch_github_milestone,
    fetch_github_milestone_issues,
    fetch_github_sub_issues,
    parse_github_milestone_ref,
    resolve_github_repo,
)
from twerk.models import TrackerConfig, TransitionRecord, WorkItemDetail, utc_now_iso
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
    if s in ("in progress", "in_progress", "in-progress", "in review", "testing", "wip"):
        return "in_progress"
    if s in ("blocked", "can't reproduce", "to be discussed"):
        return "blocked"
    return "to_do"


def _resolve_project_github_flow_defs(
    storage: Storage, project: str
) -> Tuple[str, str, Dict[str, str]]:
    """Resolves (milestone_flow_def, issue_flow_def, role_to_task_type) for a project."""
    catalog = storage.load_flow_catalog()
    proj_flows: List[FlowDefinition] = [
        f
        for f in catalog.flows.values()
        if f.project and f.project.lower() == project.lower()
    ]

    milestone_def_name = f"{project}MilestoneFlow"
    issue_def_name = f"{project}IssueFlow"
    task_map: Dict[str, str] = {
        "code": "CodeTask",
        "bug": "BugTask",
        "review": "ReviewTask",
        "testScenario": "TestTask",
        "feedback": "FeedbackTask",
    }

    for fdef in proj_flows:
        if fdef.subflows or "milestone" in fdef.name.lower():
            milestone_def_name = fdef.name
        if fdef.tasks or "issue" in fdef.name.lower():
            issue_def_name = fdef.name
            for role, tname in fdef.tasks.items():
                task_map[role] = tname

    return milestone_def_name, issue_def_name, task_map


def _sync_github_issue_as_item(
    storage: Storage,
    project: str,
    tracker_name: str,
    issue_data: Dict[str, Any],
    task_map: Dict[str, str],
) -> Tuple[WorkItemDetail, FlowTaskRef, bool]:
    info = extract_github_issue_info(issue_data)
    num = info.get("number")
    issue_key = info.get("key") or str(num)
    summary = info.get("summary") or issue_key
    raw_type = (info.get("type") or "code").lower()
    raw_state = info.get("state")

    if raw_type == "bug":
        role = "bug"
        type_name = task_map.get("bug", "BugTask")
    elif raw_type in ("testscenario", "test"):
        role = "testScenario"
        type_name = task_map.get("testScenario", "TestTask")
    elif raw_type == "review":
        role = "review"
        type_name = task_map.get("review", "ReviewTask")
    else:
        role = "code"
        type_name = task_map.get("code", "CodeTask")

    target_state = map_tracker_state_to_kanban(raw_state)

    desc_parts: List[str] = []
    if info.get("description"):
        desc_parts.append(str(info["description"]))
    if info.get("labels"):
        desc_parts.append(f"Etykiety GitHub: {', '.join(info['labels'])}")
    if info.get("url"):
        desc_parts.append(f"URL: {info['url']}")
    full_desc = "\n\n".join(desc_parts) if desc_parts else None

    existing_item = storage.find_item_by_key(issue_key, tracker=tracker_name)
    created = False
    if existing_item:
        item = existing_item
        changed = False
        if item.state != target_state:
            item.transitions.append(
                TransitionRecord(
                    from_state=item.state,
                    to_state=target_state,
                    timestamp=utc_now_iso(),
                    notes=f"Aktualizacja stanu z GitHub: {info.get('raw_state') or raw_state or 'nieokreślony'}",
                )
            )
            item.state = target_state
            item.type = role
            changed = True
        if full_desc and not item.description:
            item.description = full_desc
            changed = True
        if changed:
            item.updated_at = utc_now_iso()
            storage.save_item(item)
    else:
        slug_base = _slugify(f"{role}-{project.lower()}-{num if num is not None else issue_key}")
        slug = slug_base
        count = 2
        while storage.item_exists(slug):
            slug = f"{slug_base}-{count}"
            count += 1

        now = utc_now_iso()
        item = WorkItemDetail(
            slug=slug,
            title=summary,
            tracker=tracker_name,
            key=issue_key,
            type=role,
            state=target_state,
            description=full_desc,
            created_at=now,
            updated_at=now,
            transitions=[
                TransitionRecord(
                    from_state=None,
                    to_state=target_state,
                    timestamp=now,
                    notes=f"Zsynchronizowano z GitHub {issue_key} (stan: {info.get('raw_state') or raw_state or 'nieokreślony'})",
                )
            ],
            artifacts=[],
        )
        storage.save_item(item)
        created = True

    ref = FlowTaskRef(
        role=role,
        type=type_name,
        slug=item.slug,
        key=issue_key,
        status=item.state,
    )
    return item, ref, created


def _sync_single_github_issue_flow(
    storage: Storage,
    project: str,
    tracker_name: str,
    repo: str,
    issue_data: Dict[str, Any],
    issue_flow_def_name: str,
    task_map: Dict[str, str],
    parent_flow_id: Optional[str] = None,
    check_sub_issues: bool = True,
) -> Tuple[FlowInstance, List[WorkItemDetail], List[FlowTaskRef]]:
    info = extract_github_issue_info(issue_data)
    num = info.get("number")
    issue_key = info.get("key") or str(num)
    issue_flow_id = _slugify(f"{project.lower()}-{num if num is not None else issue_key}")

    sub_issues: List[Dict[str, Any]] = []
    if check_sub_issues and num is not None and repo:
        sub_issues = fetch_github_sub_issues(int(num), repo)

    sources = sub_issues if sub_issues else [issue_data]
    created_items: List[WorkItemDetail] = []
    task_refs: List[FlowTaskRef] = []

    for src in sources:
        item, ref, created = _sync_github_issue_as_item(
            storage=storage,
            project=project,
            tracker_name=tracker_name,
            issue_data=src,
            task_map=task_map,
        )
        if created:
            created_items.append(item)
        task_refs.append(ref)

    # Preserve locally created tasks (e.g. ReviewTask or follow-up iterations) when re-syncing
    existing_flow = storage.load_flow_instance(issue_flow_id)
    if existing_flow:
        synced_slugs = {t.slug for t in task_refs}
        for old_ref in existing_flow.tasks:
            if old_ref.slug not in synced_slugs:
                task_refs.append(old_ref)

    ms_obj = info.get("milestone")
    ms_title = ms_obj.get("title") if isinstance(ms_obj, dict) else ""

    now = utc_now_iso()
    flow_inst = FlowInstance(
        id=issue_flow_id,
        flow_def=issue_flow_def_name,
        project=project,
        title=info.get("summary") or issue_key,
        logical_status="to_do",
        props={
            "issue": issue_key,
            "issueStatus": info.get("raw_state") or "OPEN",
            "url": info.get("url") or "",
            "labels": ", ".join(info.get("labels") or []),
            "milestone": ms_title or "",
            "description": info.get("description") or info.get("summary") or issue_key,
        },
        parent_flow_id=parent_flow_id or (existing_flow.parent_flow_id if existing_flow else None),
        subflows=existing_flow.subflows if existing_flow else [],
        tasks=task_refs,
        created_at=existing_flow.created_at if existing_flow else now,
        updated_at=now,
    )
    storage.save_flow_instance(flow_inst)
    updated_flow = storage.evaluate_and_update_flow_status(issue_flow_id)
    return updated_flow, created_items, task_refs


def _sync_flow_from_github(
    storage: Storage,
    project: str,
    root_key: str,
    tracker_cfg: TrackerConfig,
) -> Dict[str, Any]:
    tracker_name = tracker_cfg.name
    repo = resolve_github_repo(
        project=tracker_cfg.project,
        url=tracker_cfg.url,
        key=root_key,
    )
    if not repo:
        raise RuntimeError(
            f"Tracker GitHub '{tracker_name}' nie ma skonfigurowanego repozytorium (owner/repo w --project lub --url)."
        )

    milestone_flow_def, issue_flow_def, task_map = _resolve_project_github_flow_defs(
        storage, project
    )

    ms_ref = parse_github_milestone_ref(root_key)
    if ms_ref is not None:
        ms = fetch_github_milestone(ms_ref, repo=repo)
        if not ms:
            raise RuntimeError(
                f"Nie znaleziono milestone '{root_key}' w repozytorium GitHub '{repo}'."
            )

        ms_num = ms.get("number")
        ms_title = ms.get("title") or f"Milestone {ms_num}"
        ms_flow_id = _slugify(f"{project.lower()}-m{ms_num}")
        ms_issues = fetch_github_milestone_issues(ms_title, repo=repo)
        ms_issues.sort(key=lambda it: it.get("number") or 0)

        existing_ms = storage.load_flow_instance(ms_flow_id)
        now = utc_now_iso()
        ms_flow = FlowInstance(
            id=ms_flow_id,
            flow_def=milestone_flow_def,
            project=project,
            title=ms_title,
            logical_status="to_do",
            props={
                "milestone": ms_title,
                "milestoneStatus": str(ms.get("state") or "open").upper(),
                "url": ms.get("html_url") or "",
                "description": (ms.get("description") or "").strip(),
            },
            subflows=list(existing_ms.subflows) if existing_ms else [],
            tasks=[],
            created_at=existing_ms.created_at if existing_ms else now,
            updated_at=now,
        )
        storage.save_flow_instance(ms_flow)

        all_created_items: List[WorkItemDetail] = []
        all_task_refs: List[FlowTaskRef] = []
        synced_subflows: List[FlowInstance] = []

        for issue_data in ms_issues:
            child_flow, created, refs = _sync_single_github_issue_flow(
                storage=storage,
                project=project,
                tracker_name=tracker_name,
                repo=repo,
                issue_data=issue_data,
                issue_flow_def_name=issue_flow_def,
                task_map=task_map,
                parent_flow_id=ms_flow_id,
                check_sub_issues=False,
            )
            all_created_items.extend(created)
            all_task_refs.extend(refs)
            synced_subflows.append(child_flow)
            if child_flow.id not in ms_flow.subflows:
                ms_flow.subflows.append(child_flow.id)

        storage.save_flow_instance(ms_flow)
        updated_ms = storage.evaluate_and_update_flow_status(ms_flow_id)
        return {
            "story_flow": updated_ms,
            "parent_flow": None,
            "items": all_created_items,
            "task_refs": all_task_refs,
            "subflows": synced_subflows,
        }

    # Single GitHub issue sync
    issue_data = fetch_github_issue(key=root_key, repo=repo)
    if not issue_data:
        raise RuntimeError(
            f"Nie udało się pobrać zgłoszenia GitHub '{root_key}' z repozytorium '{repo}'."
        )

    info = extract_github_issue_info(issue_data)
    issue_num = info.get("number")
    issue_flow_id = _slugify(f"{project.lower()}-{issue_num if issue_num is not None else root_key}")

    parent_flow_id: Optional[str] = None
    ms_obj = info.get("milestone")
    if isinstance(ms_obj, dict) and ms_obj.get("number") is not None:
        ms_num = ms_obj["number"]
        ms_title = ms_obj.get("title") or f"Milestone {ms_num}"
        parent_flow_id = _slugify(f"{project.lower()}-m{ms_num}")

        parent_flow = storage.load_flow_instance(parent_flow_id)
        if not parent_flow:
            now = utc_now_iso()
            parent_flow = FlowInstance(
                id=parent_flow_id,
                flow_def=milestone_flow_def,
                project=project,
                title=ms_title,
                logical_status="to_do",
                props={
                    "milestone": ms_title,
                    "milestoneStatus": str(ms_obj.get("state") or "open").upper(),
                    "url": ms_obj.get("html_url") or "",
                    "description": (ms_obj.get("description") or "").strip(),
                },
                subflows=[issue_flow_id],
                tasks=[],
                created_at=now,
                updated_at=now,
            )
        else:
            if issue_flow_id not in parent_flow.subflows:
                parent_flow.subflows.append(issue_flow_id)
        storage.save_flow_instance(parent_flow)

    updated_issue_flow, created_items, task_refs = _sync_single_github_issue_flow(
        storage=storage,
        project=project,
        tracker_name=tracker_name,
        repo=repo,
        issue_data=issue_data,
        issue_flow_def_name=issue_flow_def,
        task_map=task_map,
        parent_flow_id=parent_flow_id,
        check_sub_issues=True,
    )

    updated_parent = (
        storage.evaluate_and_update_flow_status(parent_flow_id)
        if parent_flow_id
        else None
    )

    return {
        "story_flow": updated_issue_flow,
        "parent_flow": updated_parent,
        "items": created_items,
        "task_refs": task_refs,
        "subflows": [],
    }


def sync_flow_from_tracker(
    storage: Storage,
    project: str,
    root_key: str,
    tracker_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Synchronizes a flow hierarchy from an issue tracker (YouTrack or GitHub)
    and creates/updates corresponding flows and items.
    """
    # 1. Resolve tracker
    if not tracker_name:
        proj_cfg = storage.get_project(project)
        if proj_cfg and proj_cfg.tracker:
            tracker_name = proj_cfg.tracker

    if not tracker_name:
        for t in storage.load_trackers().trackers:
            if (t.project and t.project.lower() == project.lower()) or t.name.lower() == project.lower():
                tracker_name = t.name
                break
        if not tracker_name:
            tracker_name = "atlfin" if project.upper() == "KGD" else project.lower()

    tracker_cfg = storage.get_tracker(tracker_name)
    if tracker_cfg and tracker_cfg.type == "github":
        return _sync_flow_from_github(
            storage=storage,
            project=project,
            root_key=root_key,
            tracker_cfg=tracker_cfg,
        )

    # 2. Fetch root issue (YouTrack)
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
        "subflows": [],
    }
