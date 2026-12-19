from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from twerk.flow_models import FlowCatalog, FlowInstance, FlowTaskRef, TaskDefinition
from twerk.github import (
    DEFAULT_GITHUB_STATE_MAP,
    add_github_issue_comment,
    create_github_pr,
    find_github_pr_for_branch,
    is_valid_pr_url,
    resolve_github_repo,
    resolve_github_repo_from_git_dir,
    update_github_issue_state,
)
from twerk.models import (
    NextAction,
    ProjectConfig,
    TransitionRecord,
    WorkItemDetail,
    normalize_state,
    utc_now_iso,
)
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
    item: WorkItemDetail,
    storage: Storage,
    *,
    catalog: Optional[FlowCatalog] = None,
    item_flows: Optional[List[FlowInstance]] = None,
    project: Optional[ProjectConfig] = None,
    projects: Optional[List[ProjectConfig]] = None,
    flows_by_item: Optional[Dict[str, List[FlowInstance]]] = None,
) -> Optional[TaskDefinition]:
    """Resolves the effective TaskDefinition (merging inherited props/rules/maps)."""
    if catalog is None:
        catalog = storage.load_flow_catalog()
    if not catalog.tasks:
        return None

    candidate_names: List[str] = []
    # Check flow task ref first (most accurate)
    owning_flows = (
        item_flows
        if item_flows is not None
        else (
            flows_by_item.get(item.slug, [])
            if flows_by_item is not None
            else storage.find_flows_for_item(item.slug)
        )
    )
    for flow in owning_flows:
        for tref in flow.tasks:
            if tref.slug == item.slug and tref.type:
                candidate_names.append(tref.type)

    # Check project-scoped flow definitions before global ROLE_TO_TASK_DEF fallback
    if item.type:
        resolved_project = (
            project
            if project is not None
            else storage.find_project_for_item(
                item, projects=projects, flows_by_item=flows_by_item
            )
        )
        if resolved_project:
            type_lower = item.type.strip().lower()
            canonical_role = TYPE_TO_CANONICAL_ROLE.get(type_lower, item.type.strip())
            for fdef in catalog.flows.values():
                if fdef.project and fdef.project.lower() == resolved_project.name.lower() and fdef.tasks:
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


def task_requires_pr(task_def: Optional[TaskDefinition]) -> bool:
    """Returns True if the TaskDefinition requires a Pull Request before transitioning to done."""
    if not task_def:
        return False
    done_rule = task_def.rules.get("done", "")
    if re.search(r"\bpr\b", done_rule, re.IGNORECASE):
        return True
    for prop_name, prop_type in task_def.props.items():
        if prop_name.lower() == "pr" or "pullrequest" in str(prop_type).lower():
            return True
    return False


def _resolve_repo_for_pr(item: WorkItemDetail, storage: Storage) -> Optional[str]:
    tracker_cfg = storage.get_tracker(item.tracker) if item.tracker else None
    if tracker_cfg and tracker_cfg.type == "github":
        repo = resolve_github_repo(
            project=tracker_cfg.project,
            url=tracker_cfg.url,
            key=item.key,
        )
        if repo:
            return repo

    ws = storage.get_workspace(item.slug)
    if ws and ws.repo_path:
        repo = resolve_github_repo_from_git_dir(ws.repo_path)
        if repo:
            return repo

    project = storage.find_project_for_item(item)
    if project and project.repo_path:
        repo = resolve_github_repo_from_git_dir(project.repo_path)
        if repo:
            return repo

    return None


def resolve_or_create_pr(
    item: WorkItemDetail,
    storage: Storage,
    *,
    pr_url: Optional[str] = None,
    create_pr: bool = False,
    draft: bool = False,
    title: Optional[str] = None,
    body: Optional[str] = None,
) -> Optional[str]:
    """Resolves an existing PR URL (explicit, stored, or auto-detected via gh) or optionally creates one."""
    if pr_url:
        cleaned = pr_url.strip()
        if not is_valid_pr_url(cleaned):
            raise ValueError(
                f"Nieprawidłowy adres URL Pull Requesta: '{cleaned}'. "
                "Oczekiwano pełnego adresu URL (np. https://github.com/owner/repo/pull/123)."
            )
        return cleaned

    if item.pr_url and is_valid_pr_url(item.pr_url):
        return item.pr_url

    ws = storage.get_workspace(item.slug)
    gh_repo = _resolve_repo_for_pr(item, storage)

    if ws and ws.branch:
        wt_cwd = Path(ws.worktree_path) if ws.worktree_path and Path(ws.worktree_path).exists() else None
        found = find_github_pr_for_branch(ws.branch, repo=gh_repo, cwd=wt_cwd)
        if found and found.get("url"):
            return str(found["url"])

    if not create_pr:
        return None

    if not ws or not ws.worktree_path or not Path(ws.worktree_path).exists():
        raise ValueError(
            f"Nie można automatycznie utworzyć PR dla '{item.slug}': brak aktywnego worktree. "
            f"Utwórz worktree przez 'twerk work prepare {item.slug}' albo utwórz PR ręcznie i podaj '--pr <URL>'."
        )

    wt_path = Path(ws.worktree_path)
    # Ensure branch has at least one commit ahead of base_branch
    rev_check = subprocess.run(
        ["git", "-C", str(wt_path), "rev-list", "--count", f"{ws.base_branch}..HEAD"],
        capture_output=True,
        text=True,
    )
    if rev_check.returncode == 0:
        try:
            commits_ahead = int(rev_check.stdout.strip() or "0")
        except ValueError:
            commits_ahead = 0
        if commits_ahead == 0:
            raise ValueError(
                f"Gałąź '{ws.branch}' nie ma żadnych nowych commitów względem '{ws.base_branch}'. "
                "Zacommituj zmiany przed utworzeniem Pull Requesta."
            )

    push_res = subprocess.run(
        ["git", "-C", str(wt_path), "push", "-u", "origin", ws.branch],
        capture_output=True,
        text=True,
    )
    if push_res.returncode != 0:
        err = (push_res.stderr or push_res.stdout or "").strip()
        raise RuntimeError(
            f"Nie udało się wypchnąć gałęzi '{ws.branch}' na origin: {err}"
        )

    pr_title = (title or "").strip() or (
        f"{item.key}: {item.title}" if item.key and not item.title.startswith(item.key) else item.title
    )
    if body:
        pr_body = body
    else:
        tracker_cfg = storage.get_tracker(item.tracker) if item.tracker else None
        is_gh = bool(tracker_cfg and tracker_cfg.type == "github")
        body_lines = [f"## Zadanie `twerk`: `{item.slug}`", ""]
        if item.key:
            if is_gh and item.key.lstrip("#").isdigit():
                body_lines.append(f"Closes #{item.key.lstrip('#')}")
            else:
                body_lines.append(f"Ref: {item.key}")
            body_lines.append("")
        if item.artifacts:
            body_lines.append("### Artefakty")
            for art in item.artifacts:
                body_lines.append(f"- `{art}`")
        pr_body = "\n".join(body_lines).strip()

    ok, created_url, msg = create_github_pr(
        branch=ws.branch,
        base_branch=ws.base_branch,
        title=pr_title,
        body=pr_body,
        repo=gh_repo,
        cwd=wt_path,
        draft=draft,
    )
    if not ok or not created_url:
        raise RuntimeError(msg)
    return created_url


def enforce_pr_requirement(
    item: WorkItemDetail,
    target_state: str,
    storage: Storage,
    *,
    pr_url: Optional[str] = None,
    create_pr: bool = False,
    skip_pr_check: bool = False,
) -> Optional[str]:
    """Validates/resolves PR requirement before transitioning to 'done' according to flowdef TaskDefinition."""
    norm_target = normalize_state(target_state)
    if pr_url:
        cleaned = pr_url.strip()
        if not is_valid_pr_url(cleaned):
            raise ValueError(
                f"Nieprawidłowy adres URL Pull Requesta: '{cleaned}'. "
                "Oczekiwano pełnego adresu URL (np. https://github.com/owner/repo/pull/123)."
            )
        if norm_target != "done":
            return cleaned

    if norm_target != "done":
        return None

    task_def = resolve_task_definition(item, storage)
    requires_pr = task_requires_pr(task_def)
    if not requires_pr:
        return pr_url.strip() if pr_url else None

    if skip_pr_check:
        return pr_url.strip() if pr_url else item.pr_url

    resolved_pr = resolve_or_create_pr(
        item,
        storage,
        pr_url=pr_url,
        create_pr=create_pr,
    )
    if resolved_pr:
        return resolved_pr

    ws = storage.get_workspace(item.slug)
    project = storage.find_project_for_item(item)
    base_branch = (
        ws.base_branch
        if ws
        else (project.base_branch if project else "main")
    )
    branch_hint = ws.branch if ws else f"twerk/{item.type or 'task'}/{item.slug}"
    tdef_name = task_def.name if task_def else (item.type or "task")
    done_rule = task_def.rules.get("done", "") if task_def else ""
    rule_hint = f" (reguła: {done_rule})" if done_rule else ""
    dir_flag = f" --dir {storage.root.resolve()}"

    raise ValueError(
        f"Zadanie '{item.slug}' ({tdef_name}) wymaga otwartego Pull Requesta przed przejściem do 'done'{rule_hint}. "
        f"Wypchnij gałąź '{branch_hint}' i utwórz PR do '{base_branch}' poleceniem "
        f"'twerk work pr {item.slug}{dir_flag}' (lub 'gh pr create --base {base_branch} --head {branch_hint}'), "
        f"a następnie podaj '--pr <URL>' albo użyj flagi '--create-pr'. "
        f"Aby wyjątkowo pominąć weryfikację PR, użyj '--skip-pr-check'."
    )


def compute_next_actions(
    item: WorkItemDetail,
    storage: Storage,
    *,
    catalog: Optional[FlowCatalog] = None,
    item_flows: Optional[List[FlowInstance]] = None,
    project: Optional[ProjectConfig] = None,
    projects: Optional[List[ProjectConfig]] = None,
    flows_by_item: Optional[Dict[str, List[FlowInstance]]] = None,
) -> List[NextAction]:
    """Computes declarative next actions strictly from Kanban state + flowdef TaskDefinition."""
    state = normalize_state(item.state)
    slug = item.slug
    task_def = resolve_task_definition(
        item,
        storage,
        catalog=catalog,
        item_flows=item_flows,
        project=project,
        projects=projects,
        flows_by_item=flows_by_item,
    )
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
            needs_pr = task_requires_pr(task_def)
            pr_flag = " --pr '<URL_PR>'" if (needs_pr and not item.pr_url) else ""
            actions.append(
                NextAction(
                    id="complete",
                    label="Zakończ" + (" (wymaga PR)" if needs_pr and not item.pr_url else ""),
                    command=f"twerk item transition {slug} done{pr_flag}{dir_flag}",
                    target_state="done",
                    artifact_required=artifact_req,
                    pr_required=needs_pr,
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
        if item.pr_url:
            comment_parts.append(f"Pull Request: {item.pr_url}")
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
            if item.pr_url:
                desc_lines.append(f"- Pull Request: {item.pr_url}")
            if ws:
                desc_lines.append(f"- Gałąź: `{ws.branch}` (baza: `{ws.base_branch}`)")
                desc_lines.append(f"- Worktree: `{ws.worktree_path}`")
            if item.artifacts:
                desc_lines.append(f"- Artefakty źródłowe: {', '.join(item.artifacts)}")

            resolved_project = item.project or storage.resolve_project_name(
                tracker=item.tracker, key=item.key, slug=item.slug
            )
            review_item = WorkItemDetail(
                slug=review_slug,
                title=f"Code Review: {item.title}",
                project=resolved_project,
                tracker=item.tracker,
                key=item.key,
                type="review",
                state="to_do",
                iteration=item.iteration,
                parent_slug=item.slug,
                pr_url=item.pr_url,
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
    pr_url: Optional[str] = None,
    create_pr: bool = False,
    skip_pr_check: bool = False,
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
        resolved_project = item.project or storage.resolve_project_name(
            tracker=item.tracker, key=item.key, slug=item.slug
        )
        bug_item, _ = storage.ensure_item(
            type_="bug",
            title=bug_title,
            project=resolved_project,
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
        resolved_pr = enforce_pr_requirement(
            item=item,
            target_state=target,
            storage=storage,
            pr_url=pr_url,
            create_pr=create_pr,
            skip_pr_check=skip_pr_check,
        )
        updated_item = storage.transition_item(
            slug=slug,
            to_state=target,
            artifact_path=artifact_path,
            reason=reason,
            blocked_by=blocked_by,
            notes=notes or (f"Action: {action.id}" if action.id == "accept" else None),
            pr_url=resolved_pr,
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
