from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from twerk.flow_models import FlowTaskRef, TaskDefinition
from twerk.github import (
    DEFAULT_GITHUB_STATE_MAP,
    add_github_issue_comment,
    resolve_github_repo,
    update_github_issue_state,
)
from twerk.models import NextAction, TransitionRecord, WorkItemDetail, normalize_state, utc_now_iso
from twerk.storage import Storage
from twerk.youtrack import (
    DEFAULT_YOUTRACK_STATE_MAP,
    add_issue_comment,
    update_issue_state,
)

ROLE_TO_TASK_DEF: Dict[str, str] = {
    "code": "CodeTask",
    "task": "CodeTask",
    "feature": "CodeTask",
    "improvement": "CodeTask",
    "bug": "BugTask",
    "review": "ReviewTask",
    "testscenario": "TestTask",
    "test": "TestTask",
    "feedback": "FeedbackTask",
}

TYPE_TO_CANONICAL_ROLE: Dict[str, str] = {
    "code": "code",
    "task": "code",
    "feature": "code",
    "improvement": "code",
    "enhancement": "code",
    "bug": "bug",
    "review": "review",
    "testscenario": "testScenario",
    "test": "testScenario",
    "feedback": "feedback",
}


def resolve_task_definition(
    item: WorkItemDetail, storage: Storage
) -> Optional[TaskDefinition]:
    """Resolves the effective TaskDefinition (merging inherited props/rules/maps)."""
    catalog = storage.load_flow_catalog()
    if not catalog.tasks:
        return None

    candidate_names: List[str] = []
    # Check flow task ref first (most accurate)
    for flow in storage.find_flows_for_item(item.slug):
        for tref in flow.tasks:
            if tref.slug == item.slug and tref.type:
                candidate_names.append(tref.type)

    # Check project-scoped flow definitions before global ROLE_TO_TASK_DEF fallback
    if item.type:
        project = storage.find_project_for_item(item)
        if project:
            type_lower = item.type.strip().lower()
            canonical_role = TYPE_TO_CANONICAL_ROLE.get(type_lower, item.type.strip())
            for fdef in catalog.flows.values():
                if fdef.project and fdef.project.lower() == project.name.lower() and fdef.tasks:
                    for role_key, tdef_name in fdef.tasks.items():
                        if role_key.lower() in (type_lower, canonical_role.lower()):
                            candidate_names.append(tdef_name)

        candidate_names.append(item.type)
        mapped = ROLE_TO_TASK_DEF.get(item.type.strip().lower())
        if mapped:
            candidate_names.append(mapped)

    found_def: Optional[TaskDefinition] = None
    for name in candidate_names:
        if name in catalog.tasks:
            found_def = catalog.tasks[name]
            break
        # Case-insensitive fallback
        for k, v in catalog.tasks.items():
            if k.lower() == name.lower():
                found_def = v
                break
        if found_def:
            break

    if not found_def:
        return None

    # Resolve inheritance chain
    chain: List[TaskDefinition] = [found_def]
    seen = {found_def.name}
    curr = found_def
    while curr.inherits and curr.inherits not in seen and curr.inherits in catalog.tasks:
        parent = catalog.tasks[curr.inherits]
        chain.append(parent)
        seen.add(parent.name)
        curr = parent

    if len(chain) == 1:
        return found_def

    merged_props: Dict[str, str] = {}
    merged_rules: Dict[str, str] = {}
    merged_logical: Dict[str, str] = {}
    merged_state_map: Dict[str, str] = {}
    artifact_required: Optional[str] = None
    prompt_template: Optional[str] = None

    for td in reversed(chain):
        merged_props.update(td.props)
        merged_rules.update(td.rules)
        merged_logical.update(td.logical_status)
        merged_state_map.update(td.tracker_state_map)
        if td.artifact_required:
            artifact_required = td.artifact_required
        if td.prompt_template:
            prompt_template = td.prompt_template

    return TaskDefinition(
        name=found_def.name,
        inherits=found_def.inherits,
        props=merged_props,
        rules=merged_rules,
        logical_status=merged_logical,
        artifact_required=artifact_required,
        prompt_template=prompt_template,
        tracker_state_map=merged_state_map,
    )


def compute_next_actions(item: WorkItemDetail, storage: Storage) -> List[NextAction]:
    """Computes declarative next actions strictly from Kanban state + flowdef TaskDefinition."""
    state = normalize_state(item.state)
    slug = item.slug
    task_def = resolve_task_definition(item, storage)
    dir_flag = f" --dir {storage.root.resolve()}"

    rules = task_def.rules if task_def else {}
    artifact_req = task_def.artifact_required if task_def else None
    actions: List[NextAction] = []

    if state == "to_do":
        actions.append(
            NextAction(
                id="start",
                label="Rozpocznij",
                command=f"twerk item transition {slug} in_progress{dir_flag}",
                target_state="in_progress",
            )
        )
        actions.append(
            NextAction(
                id="block",
                label="Zablokuj",
                command=f"twerk item transition {slug} blocked --reason '<powód>'{dir_flag}",
                target_state="blocked",
                requires_reason=True,
            )
        )
        return actions

    if state == "in_progress":
        has_accept = "accept" in rules
        has_reject = "reject" in rules
        has_notabug = "notabug" in rules

        if has_accept:
            actions.append(
                NextAction(
                    id="accept",
                    label="Zaakceptuj",
                    command=f"twerk item act {slug} accept{dir_flag}",
                    target_state="done",
                    artifact_required=artifact_req,
                )
            )
        else:
            done_rule = rules.get("done", "")
            rev_match = re.search(r"(\w*ReviewTask)", done_rule, re.IGNORECASE)
            creates = rev_match.group(1) if rev_match else None
            actions.append(
                NextAction(
                    id="complete",
                    label="Zakończ",
                    command=f"twerk item transition {slug} done{dir_flag}",
                    target_state="done",
                    artifact_required=artifact_req,
                    creates_item=creates,
                )
            )

        if has_reject:
            reject_rule = rules.get("reject", "").lower()
            if "bugs" in reject_rule:
                actions.append(
                    NextAction(
                        id="reject",
                        label="Odrzuć (zgłoś błąd)",
                        command=f"twerk item act {slug} reject --reason '<opis błędu>'{dir_flag}",
                        target_state="blocked",
                        requires_reason=True,
                        creates_item="BugTask",
                    )
                )
            else:
                actions.append(
                    NextAction(
                        id="reject",
                        label="Odrzuć (nowa iteracja)",
                        command=f"twerk item act {slug} reject --reason '<powód odrzucenia>'{dir_flag}",
                        target_state="done",
                        requires_reason=True,
                        creates_item="iteration",
                    )
                )

        if has_notabug:
            actions.append(
                NextAction(
                    id="notabug",
                    label="Nie jest błędem (Not a Bug)",
                    command=f"twerk item act {slug} notabug --reason '<uzasadnienie>'{dir_flag}",
                    target_state="done",
                    requires_reason=True,
                )
            )

        actions.append(
            NextAction(
                id="pause",
                label="Wstrzymaj (Do zrobienia)",
                command=f"twerk item transition {slug} to_do{dir_flag}",
                target_state="to_do",
            )
        )
        actions.append(
            NextAction(
                id="block",
                label="Zablokuj",
                command=f"twerk item transition {slug} blocked --reason '<powód>'{dir_flag}",
                target_state="blocked",
                requires_reason=True,
            )
        )
        return actions

    if state == "blocked":
        actions.append(
            NextAction(
                id="unblock",
                label="Odblokuj (W trakcie)",
                command=f"twerk item transition {slug} in_progress{dir_flag}",
                target_state="in_progress",
            )
        )
        actions.append(
            NextAction(
                id="unblock_to_do",
                label="Odblokuj (Do zrobienia)",
                command=f"twerk item transition {slug} to_do{dir_flag}",
                target_state="to_do",
            )
        )
        return actions

    if state == "done":
        # Terminal state: no reverse transition, only new iteration
        actions.append(
            NextAction(
                id="iterate",
                label="Nowa iteracja",
                command=f"twerk item iterate {slug}{dir_flag}",
                target_state="to_do",
                creates_item="iteration",
            )
        )
        return actions

    return actions


def resolve_tracker_state(
    item: WorkItemDetail, kanban_state: str, storage: Storage
) -> Optional[str]:
    norm = normalize_state(kanban_state)
    task_def = resolve_task_definition(item, storage)
    if task_def and norm in task_def.tracker_state_map:
        return task_def.tracker_state_map[norm]

    tracker_cfg = storage.get_tracker(item.tracker) if item.tracker else None
    if tracker_cfg and norm in tracker_cfg.state_map:
        return tracker_cfg.state_map[norm]

    if tracker_cfg and tracker_cfg.type == "github":
        return DEFAULT_GITHUB_STATE_MAP.get(norm)

    # Sensible default for test tasks
    if norm == "done" and task_def and task_def.name.endswith("TestTask"):
        return "Verified"

    return DEFAULT_YOUTRACK_STATE_MAP.get(norm)


def should_auto_sync_tracker(item: WorkItemDetail, storage: Storage) -> bool:
    if not item.tracker:
        return False
    cfg = storage.get_tracker(item.tracker)
    return bool(cfg and cfg.auto_sync)


def sync_transition_to_tracker(
    item: WorkItemDetail,
    kanban_state: str,
    storage: Storage,
    artifact_name: Optional[str] = None,
    reason: Optional[str] = None,
    notes: Optional[str] = None,
    comment: Optional[str] = None,
    target_state_override: Optional[str] = None,
) -> Dict[str, Any]:
    """Synchronizes a twerk Kanban state transition (and optional comment) to the configured tracker via CLI."""
    if not item.key:
        return {"synced": False, "message": "Zadanie nie posiada przypisanego klucza (--key)."}

    tracker_state = target_state_override or resolve_tracker_state(item, kanban_state, storage)
    if not tracker_state:
        return {"synced": False, "message": f"Brak mapowania stanu '{kanban_state}' dla trackera."}

    tracker_cfg = storage.get_tracker(item.tracker) if item.tracker else None
    is_github = bool(tracker_cfg and tracker_cfg.type == "github")

    comment_result = None
    comment_parts: List[str] = []
    if comment:
        comment_parts.append(comment)
    else:
        if reason:
            comment_parts.append(f"Powód: {reason}")
        if notes:
            comment_parts.append(f"Notatka: {notes}")
        if artifact_name:
            comment_parts.append(f"Artefakt twerk: `{artifact_name}` (slug: `{item.slug}`)")

    if is_github:
        repo = resolve_github_repo(
            project=tracker_cfg.project if tracker_cfg else None,
            url=tracker_cfg.url if tracker_cfg else None,
            key=item.key,
        )
        ok, msg = update_github_issue_state(
            key=item.key,
            target_state=tracker_state,
            repo=repo,
        )
        if ok and comment_parts:
            c_ok, c_msg = add_github_issue_comment(
                key=item.key,
                text="\n".join(comment_parts),
                repo=repo,
            )
            comment_result = {"ok": c_ok, "message": c_msg}
    else:
        ok, msg = update_issue_state(
            key=item.key,
            target_state=tracker_state,
            tracker=item.tracker,
        )
        if ok and comment_parts:
            c_ok, c_msg = add_issue_comment(
                key=item.key,
                text="\n".join(comment_parts),
                tracker=item.tracker,
            )
            comment_result = {"ok": c_ok, "message": c_msg}

    return {
        "synced": ok,
        "tracker": item.tracker,
        "key": item.key,
        "tracker_state": tracker_state,
        "message": msg,
        "comment": comment_result,
    }


def apply_done_rules(item: WorkItemDetail, storage: Storage) -> List[WorkItemDetail]:
    """Applies declarative flowdef 'done' rules when an item reaches 'done' state.

    For example, CodeTask (and inherited BugTask) with `rules.done: ReviewTask(this, pr)`
    idempotently creates a follow-up `review-<slug>` item in `to_do` state.
    """
    if normalize_state(item.state) != "done":
        return []

    task_def = resolve_task_definition(item, storage)
    if not task_def:
        return []

    done_rule = task_def.rules.get("done", "")
    if not done_rule:
        return []

    created: List[WorkItemDetail] = []
    rev_match = re.search(r"(\w*ReviewTask)", done_rule, re.IGNORECASE)
    if rev_match:
        review_task_type = rev_match.group(1)
        review_slug = f"review-{item.slug}"
        if not storage.item_exists(review_slug):
            now = utc_now_iso()
            desc_lines = [
                f"Code Review dla zakończonego zadania `{item.slug}` ({item.title}).",
            ]
            ws = storage.get_workspace(item.slug)
            if ws:
                desc_lines.append(f"- Gałąź: `{ws.branch}` (baza: `{ws.base_branch}`)")
                desc_lines.append(f"- Worktree: `{ws.worktree_path}`")
            if item.artifacts:
                desc_lines.append(f"- Artefakty źródłowe: {', '.join(item.artifacts)}")

            review_item = WorkItemDetail(
                slug=review_slug,
                title=f"Code Review: {item.title}",
                tracker=item.tracker,
                key=item.key,
                type="review",
                state="to_do",
                iteration=item.iteration,
                parent_slug=item.slug,
                description="\n".join(desc_lines),
                created_at=now,
                updated_at=now,
                transitions=[
                    TransitionRecord(
                        from_state=None,
                        to_state="to_do",
                        timestamp=now,
                        notes=f"Utworzono automatycznie po zakończeniu {item.slug} (reguła: {done_rule})",
                    )
                ],
                artifacts=[],
            )
            storage.save_item(review_item)
            created.append(review_item)

            # Attach ReviewTask to any flow owning the source item and recompute logicalStatus
            for flow in storage.find_flows_for_item(item.slug):
                if not any(t.slug == review_item.slug for t in flow.tasks):
                    flow.tasks.append(
                        FlowTaskRef(
                            role="review",
                            type=review_task_type,
                            slug=review_item.slug,
                            key=review_item.key,
                            status=review_item.state,
                        )
                    )
                    storage.save_flow_instance(flow)
                    storage.evaluate_and_update_flow_status(flow.id, visited=set())

    return created


def execute_item_action(
    slug: str,
    action_id: str,
    storage: Storage,
    *,
    artifact_path: Optional[Path | str] = None,
    reason: Optional[str] = None,
    blocked_by: Optional[List[str]] = None,
    notes: Optional[str] = None,
    sync_tracker: bool = False,
    comment: Optional[str] = None,
) -> Dict[str, Any]:
    """Executes a declarative action from compute_next_actions in accordance with Kanban + Flow rules."""
    item = storage.load_item(slug)
    if not item:
        raise KeyError(f"Work item '{slug}' nie istnieje w {storage.root}.")

    available = compute_next_actions(item, storage)
    action = next((a for a in available if a.id == action_id), None)
    if not action:
        valid_ids = ", ".join(a.id for a in available) if available else "brak"
        raise ValueError(
            f"Akcja '{action_id}' nie jest dostępna dla '{slug}' w stanie '{item.state}'. "
            f"Dostępne akcje: {valid_ids}"
        )

    created_items: List[WorkItemDetail] = []
    updated_item = item

    if action.id == "iterate":
        new_iter = storage.create_iteration(slug=slug, notes=notes or reason)
        created_items.append(new_iter)
        return {
            "action": action.id,
            "item": updated_item,
            "created_items": created_items,
            "tracker_sync": None,
        }

    if action.id == "reject" and action.creates_item == "BugTask":
        # TestTask rejection -> create BugTask & block TestTask by it
        bug_title = reason or f"Błąd wykryty podczas testu {item.slug}"
        bug_item, _ = storage.ensure_item(
            type_="bug",
            title=bug_title,
            tracker=item.tracker,
            state="to_do",
        )
        created_items.append(bug_item)

        # Attach new bug to any flow owning this TestTask
        for flow in storage.find_flows_for_item(item.slug):
            if not any(t.slug == bug_item.slug for t in flow.tasks):
                flow.tasks.append(
                    FlowTaskRef(
                        role="bug",
                        type="BugTask",
                        slug=bug_item.slug,
                        key=bug_item.key,
                        status=bug_item.state,
                    )
                )
                storage.save_flow_instance(flow)

        blockers = list(blocked_by or [])
        if bug_item.slug not in blockers:
            blockers.append(bug_item.slug)

        updated_item = storage.transition_item(
            slug=slug,
            to_state="blocked",
            artifact_path=artifact_path,
            reason=reason or f"Odrzucono w teście, utworzono błąd {bug_item.slug}",
            blocked_by=blockers,
            notes=notes,
        )
    elif action.id == "reject" and action.creates_item == "iteration":
        # ReviewTask rejection -> mark review done & iterate linked code/bug task
        updated_item = storage.transition_item(
            slug=slug,
            to_state="done",
            artifact_path=artifact_path,
            notes=f"Rejected: {reason}" if reason else (notes or "Rejected"),
        )
        # Prefer explicit parent_slug (e.g. review-bug-kgd-180 -> bug-kgd-180),
        # fallback to latest code/bug task in the same flow.
        target_code_slug: Optional[str] = None
        if item.parent_slug and storage.item_exists(item.parent_slug):
            target_code_slug = item.parent_slug
        else:
            for flow in storage.find_flows_for_item(item.slug):
                code_refs = [
                    t for t in flow.tasks
                    if t.role in ("code", "bug") or t.type.endswith(("CodeTask", "BugTask"))
                ]
                if code_refs:
                    target_code_slug = code_refs[-1].slug
                    break
        if target_code_slug:
            new_iter = storage.create_iteration(
                slug=target_code_slug,
                notes=reason or notes or f"Odrzucono w review ({slug})",
            )
            created_items.append(new_iter)
    elif action.id == "notabug":
        updated_item = storage.transition_item(
            slug=slug,
            to_state="done",
            artifact_path=artifact_path,
            notes=f"Not a bug: {reason}" if reason else (notes or "Not a bug"),
        )
    else:
        target = action.target_state
        if not target:
            raise ValueError(f"Akcja '{action_id}' nie definiuje stanu docelowego.")
        updated_item = storage.transition_item(
            slug=slug,
            to_state=target,
            artifact_path=artifact_path,
            reason=reason,
            blocked_by=blocked_by,
            notes=notes or (f"Action: {action.id}" if action.id == "accept" else None),
        )
        if updated_item.state == "done":
            created_items.extend(apply_done_rules(updated_item, storage))

    tracker_sync_info = None
    if sync_tracker or should_auto_sync_tracker(updated_item, storage):
        art_name = Path(artifact_path).name if artifact_path else None
        state_override: Optional[str] = None
        if action.id == "notabug":
            tracker_cfg = storage.get_tracker(updated_item.tracker) if updated_item.tracker else None
            if tracker_cfg and tracker_cfg.type == "github":
                state_override = "closed:not_planned"
        tracker_sync_info = sync_transition_to_tracker(
            item=updated_item,
            kanban_state=updated_item.state,
            storage=storage,
            artifact_name=art_name,
            reason=reason,
            notes=notes,
            comment=comment,
            target_state_override=state_override,
        )

    return {
        "action": action.id,
        "item": updated_item,
        "created_items": created_items,
        "tracker_sync": tracker_sync_info,
    }
