from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from twerk.actions import (
    apply_done_rules,
    compute_next_actions,
    enforce_pr_requirement,
    execute_item_action,
    should_auto_sync_tracker,
    sync_transition_to_tracker,
)
from twerk.flow_models import FlowInstance
from twerk.flow_sync import sync_all_flows, sync_flow_from_tracker
from twerk.github import (
    extract_github_issue_info,
    extract_repo_from_url,
    fetch_github_issue,
    resolve_github_repo,
)
from twerk.guide import SKILL_GUIDE_TEXT
from twerk.models import (
    ProjectConfig,
    TrackerConfig,
    TransitionRecord,
    WorkItemDetail,
    normalize_state,
    utc_now_iso,
)
from twerk.snapshot import build_flows_by_item, build_item_payload, build_snapshot
from twerk.storage import Storage
from twerk.work import (
    build_work_prompt,
    cleanup_worktree,
    create_pr_for_work_item,
    prepare_worktree,
)
from twerk.youtrack import extract_issue_info, fetch_issue_data, find_instance_url

app = typer.Typer(
    name="twerk",
    help="Work item, Kanban & Flow tracking CLI for developer and AI agent workflows.",
    no_args_is_help=True,
)
item_app = typer.Typer(
    name="item",
    help="Manage work items (add, ensure, transition, act, list, show, find, iterate).",
    no_args_is_help=True,
)
tracker_app = typer.Typer(
    name="tracker",
    help="Configure and manage issue trackers (add, list, show, remove).",
    no_args_is_help=True,
)
project_app = typer.Typer(
    name="project",
    help="Configure multi-project settings (add, list, show, remove).",
    no_args_is_help=True,
)
flow_app = typer.Typer(
    name="flow",
    help="Manage workflow hierarchies and sync from issue trackers (sync, list, show, check, register).",
    no_args_is_help=True,
)
work_app = typer.Typer(
    name="work",
    help="Generate agent prompts, manage git worktrees, and create PRs (prompt, prepare, pr, cleanup, list).",
    no_args_is_help=True,
)
skill_app = typer.Typer(
    name="skill",
    help="Print or install AI agent skill documentation.",
    no_args_is_help=False,
)

app.add_typer(item_app, name="item")
app.add_typer(tracker_app, name="tracker")
app.add_typer(project_app, name="project")
app.add_typer(flow_app, name="flow")
app.add_typer(work_app, name="work")
app.add_typer(skill_app, name="skill")

console = Console()
err_console = Console(stderr=True)


def _get_storage(twerk_dir: Optional[Path]) -> Storage:
    return Storage(root_dir=twerk_dir)


def _item_json_payload(item: WorkItemDetail, storage: Storage, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return build_item_payload(item, storage, extra=extra)


def _render_item_detail(item: WorkItemDetail, storage: Storage, as_json: bool) -> None:
    if as_json:
        console.print_json(data=_item_json_payload(item, storage))
        return

    resolved_project = item.project or storage.resolve_project_name(
        tracker=item.tracker, key=item.key, slug=item.slug
    )
    info = f"""[bold]Slug:[/bold] {item.slug}
[bold]Title:[/bold] {item.title}
[bold]Project:[/bold] {resolved_project or '-'}
[bold]State:[/bold] [yellow]{item.state}[/yellow]
[bold]Iteration:[/bold] {item.iteration}
[bold]Type:[/bold] {item.type or '-'}
[bold]Key:[/bold] {item.key or '-'} (Tracker: {item.tracker or '-'})
"""
    if item.parent_slug:
        info += f"[bold]Parent Slug:[/bold] {item.parent_slug}\n"
    if item.pr_url:
        info += f"[bold]Pull Request:[/bold] {item.pr_url}\n"
    if item.blocked_reason:
        info += f"[bold red]Blocked Reason:[/bold red] {item.blocked_reason}\n"
    if item.blocked_by:
        info += f"[bold red]Blocked By:[/bold red] {', '.join(item.blocked_by)}\n"
    info += f"""[bold]Created:[/bold] {item.created_at}
[bold]Updated:[/bold] {item.updated_at}
"""
    console.print(Panel(info, title=f"Work Item: {item.slug}", expand=False))

    artifacts_info = storage.get_item_artifacts_info(item.slug)
    if artifacts_info:
        console.print("\n[bold]Artifacts / Logs:[/bold]")
        for art in artifacts_info:
            console.print(f"  • {art.name} ({art.kind}) ([dim]{art.path}[/dim])")

    if item.transitions:
        console.print("\n[bold]Transition History:[/bold]")
        trans_table = Table(show_header=True, header_style="bold")
        trans_table.add_column("From State", style="dim")
        trans_table.add_column("To State", style="yellow")
        trans_table.add_column("Timestamp", style="dim")
        trans_table.add_column("Artifact", style="cyan")
        trans_table.add_column("Details")

        for tr in item.transitions:
            details_parts = []
            if tr.reason:
                details_parts.append(f"Reason: {tr.reason}")
            if tr.blocked_by:
                details_parts.append(f"Blocked by: {', '.join(tr.blocked_by)}")
            if tr.notes:
                details_parts.append(tr.notes)
            details = "; ".join(details_parts) if details_parts else "-"

            trans_table.add_row(
                tr.from_state or "(start)",
                tr.to_state,
                tr.timestamp[:19] if tr.timestamp else "-",
                tr.artifact or "-",
                details,
            )
        console.print(trans_table)

    next_actions = compute_next_actions(item, storage)
    if next_actions:
        console.print("\n[bold]Available Actions (next_actions):[/bold]")
        for act in next_actions:
            req = f" [dim](wymagany artefakt: {act.artifact_required})[/dim]" if act.artifact_required else ""
            console.print(f"  • [cyan]{act.id}[/cyan] — {act.label}: [dim]{act.command}[/dim]{req}")


def _parse_key_value_pairs(pairs: Optional[List[str]]) -> Dict[str, str]:
    result: Dict[str, str] = {}
    if not pairs:
        return result
    for entry in pairs:
        if "=" not in entry:
            raise ValueError(f"Nieprawidłowy format mapowania '{entry}'. Użyj formatu klucz=wartość.")
        k, v = entry.split("=", 1)
        result[normalize_state(k)] = v.strip()
    return result


def _fetch_tracker_issue_info(
    storage: Storage, key: str, tracker: Optional[str]
) -> Optional[Dict[str, Any]]:
    tracker_cfg = storage.get_tracker(tracker) if tracker else None
    if tracker_cfg and tracker_cfg.type == "github":
        repo = resolve_github_repo(
            project=tracker_cfg.project, url=tracker_cfg.url, key=key
        )
        data = fetch_github_issue(key=key, repo=repo)
        if data:
            return extract_github_issue_info(data)
        return None

    issue_data = fetch_issue_data(key=key, tracker=tracker)
    if issue_data:
        return extract_issue_info(issue_data)
    return None


# ==========================================
# SNAPSHOT COMMAND (single-pass full state)
# ==========================================

@app.command("snapshot")
def workspace_snapshot(
    project: Optional[str] = typer.Option(
        None, "--project", "-p", help="Filter snapshot by project (e.g. KGD, GOMUD)"
    ),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(False, "--json", help="Output full workspace snapshot as JSON"),
) -> None:
    """Return a single-pass snapshot of projects, full flows, full items (with artifacts, next_actions, flow_ids), and workspaces."""
    storage = _get_storage(twerk_dir)
    snap = build_snapshot(storage, project=project)

    if as_json:
        console.print_json(data=snap)
        return

    state_counts: Dict[str, int] = {}
    for it in snap["items"]:
        st = it.get("state") or "unknown"
        state_counts[st] = state_counts.get(st, 0) + 1
    states_summary = ", ".join(f"{k}: {v}" for k, v in sorted(state_counts.items())) or "brak"

    info = f"""[bold]Katalog:[/bold] {snap['twerk_dir']}
[bold]Filtr projektu:[/bold] {snap['project'] or '(wszystkie)'}
[bold]Projekty:[/bold] {len(snap['projects'])}
[bold]Trackery:[/bold] {len(snap['trackers'])}
[bold]Flows:[/bold] {len(snap['flows'])}
[bold]Zadania (items):[/bold] {len(snap['items'])} ({states_summary})
[bold]Worktrees:[/bold] {len(snap['workspaces'])}
"""
    console.print(Panel(info, title="Twerk Workspace Snapshot", expand=False))


# ==========================================
# ITEM COMMANDS
# ==========================================

@item_app.command("add")
def item_add(
    slug: str = typer.Argument(..., help="Unique slug for the work item"),
    description: Optional[List[str]] = typer.Argument(
        None, help="Description/title of the work item"
    ),
    project: Optional[str] = typer.Option(
        None, "--project", "-p", help="Project identifier (e.g. KGD, GOMUD); auto-resolved if omitted"
    ),
    tracker: Optional[str] = typer.Option(
        None, "--tracker", "-t", help="Tracker name/profile (e.g. atlfin)"
    ),
    key: Optional[str] = typer.Option(
        None, "--key", "-k", help="Issue key in tracker (e.g. KGD-12)"
    ),
    type_: Optional[str] = typer.Option(
        None, "--type", help="Work item type (e.g. bug, feature, task)"
    ),
    state: str = typer.Option(
        "to_do", "--state", "-s", help="Initial state of the work item (default: to_do)"
    ),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Register a new work item."""
    storage = _get_storage(twerk_dir)

    if storage.item_exists(slug):
        err_console.print(f"[red]Error:[/red] Work item with slug '[bold]{slug}[/bold]' already exists.")
        raise typer.Exit(code=1)

    resolved_tracker = tracker
    if not resolved_tracker and project:
        proj_cfg = storage.get_project(project)
        if proj_cfg and proj_cfg.tracker:
            resolved_tracker = proj_cfg.tracker

    title_text = " ".join(description).strip() if description else ""
    item_desc: Optional[str] = None
    resolved_key = key

    # If title or details missing, attempt enrichment from tracker (YouTrack / GitHub)
    if key and (not title_text or not type_):
        info = _fetch_tracker_issue_info(storage, key=key, tracker=resolved_tracker)
        if info:
            if not title_text and info.get("summary"):
                title_text = info["summary"]
            if not type_ and info.get("type"):
                type_ = info["type"]
            if info.get("description"):
                item_desc = info["description"]
            if info.get("key"):
                resolved_key = info["key"]

    if not title_text:
        title_text = slug

    resolved_project = storage.resolve_project_name(
        project=project,
        tracker=resolved_tracker,
        key=resolved_key,
    )
    norm_state = normalize_state(state)
    item = WorkItemDetail(
        slug=slug,
        title=title_text,
        project=resolved_project,
        tracker=resolved_tracker,
        key=resolved_key,
        type=type_,
        state=norm_state,
        description=item_desc,
        created_at=utc_now_iso(),
        updated_at=utc_now_iso(),
        transitions=[
            TransitionRecord(
                from_state=None,
                to_state=norm_state,
                timestamp=utc_now_iso(),
                notes="Zarejestrowano zadanie",
            )
        ],
        artifacts=[],
    )

    storage.save_item(item)
    if as_json:
        console.print_json(data=_item_json_payload(item, storage))
        return

    console.print(f"[green]✓[/green] Added work item [bold cyan]{slug}[/bold cyan] (state: [yellow]{norm_state}[/yellow])")
    console.print(f"  Title: {title_text}")
    if resolved_project:
        console.print(f"  Project: {resolved_project}")
    if resolved_key:
        console.print(f"  Key: {resolved_key} ({resolved_tracker or 'default'})")
    console.print(f"  Saved to: [dim]{storage.item_yaml_path(slug)}[/dim]")


@item_app.command("ensure")
def item_ensure(
    description: Optional[List[str]] = typer.Argument(
        None, help="Optional description/title if creating a new item"
    ),
    slug: Optional[str] = typer.Option(
        None, "--slug", help="Optional explicit slug"
    ),
    project: Optional[str] = typer.Option(
        None, "--project", "-p", help="Project identifier (e.g. KGD, GOMUD); auto-resolved if omitted"
    ),
    tracker: Optional[str] = typer.Option(
        None, "--tracker", "-t", help="Tracker name/profile (e.g. atlfin)"
    ),
    key: Optional[str] = typer.Option(
        None, "--key", "-k", help="Issue key in tracker (e.g. KGD-180)"
    ),
    type_: Optional[str] = typer.Option(
        None, "--type", help="Work item type (e.g. bug, code, testScenario)"
    ),
    state: str = typer.Option(
        "to_do", "--state", "-s", help="Initial state when creating a new item (default: to_do)"
    ),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Idempotently find an existing work item (latest iteration) or create a new one."""
    if not slug and not key:
        err_console.print("[red]Błąd:[/red] Podaj --key lub --slug dla komendy ensure.")
        raise typer.Exit(code=1)

    storage = _get_storage(twerk_dir)

    resolved_tracker = tracker
    if not resolved_tracker and project:
        proj_cfg = storage.get_project(project)
        if proj_cfg and proj_cfg.tracker:
            resolved_tracker = proj_cfg.tracker

    # Check if already exists before hitting tracker API
    existing: Optional[WorkItemDetail] = None
    if slug and storage.item_exists(slug):
        existing = storage.load_item(slug)
    elif key:
        existing = storage.find_item_by_key(key=key, tracker=resolved_tracker, type_=type_)

    if existing:
        if not existing.project:
            resolved_proj = storage.resolve_project_name(
                project=project,
                tracker=existing.tracker or resolved_tracker,
                key=existing.key or key,
                slug=existing.slug,
            )
            if resolved_proj:
                existing.project = resolved_proj
                existing.updated_at = utc_now_iso()
                storage.save_item(existing)
        if as_json:
            console.print_json(data=_item_json_payload(existing, storage, extra={"created": False}))
            return
        console.print(
            f"[green]✓[/green] Znaleziono istniejący work item [bold cyan]{existing.slug}[/bold cyan] "
            f"(iteracja: {existing.iteration}, stan: [yellow]{existing.state}[/yellow])"
        )
        return

    title_text = " ".join(description).strip() if description else ""
    item_desc: Optional[str] = None
    resolved_type = type_
    resolved_key = key

    if key and (not title_text or not resolved_type):
        info = _fetch_tracker_issue_info(storage, key=key, tracker=resolved_tracker)
        if info:
            if not title_text and info.get("summary"):
                title_text = info["summary"]
            if not resolved_type and info.get("type"):
                resolved_type = info["type"]
            if info.get("description"):
                item_desc = info["description"]
            if info.get("key"):
                resolved_key = info["key"]

    try:
        item, created = storage.ensure_item(
            slug=slug,
            key=resolved_key,
            project=project,
            tracker=resolved_tracker,
            type_=resolved_type,
            title=title_text or None,
            description=item_desc,
            state=state,
        )
    except ValueError as e:
        err_console.print(f"[red]Błąd:[/red] {e}")
        raise typer.Exit(code=1)

    if as_json:
        console.print_json(data=_item_json_payload(item, storage, extra={"created": created}))
        return

    verb = "Utworzono" if created else "Znaleziono"
    console.print(
        f"[green]✓[/green] {verb} work item [bold cyan]{item.slug}[/bold cyan] "
        f"(stan: [yellow]{item.state}[/yellow])"
    )
    console.print(f"  Tytuł: {item.title}")
    if item.project:
        console.print(f"  Projekt: {item.project}")
    if item.key:
        console.print(f"  Klucz: {item.key} ({item.tracker or 'default'})")


@item_app.command("transition")
def item_transition(
    slug: str = typer.Argument(..., help="Slug of the work item to transition"),
    state: str = typer.Argument(..., help="New target state (to_do, in_progress, done, blocked)"),
    artifact: Optional[Path] = typer.Argument(
        None, help="Path to artifact or log file to attach (e.g. confirmation_log.md)"
    ),
    reason: Optional[str] = typer.Option(
        None, "--reason", "-r", help="Reason for blocking the work item (if state is blocked)"
    ),
    blocked_by: Optional[List[str]] = typer.Option(
        None, "--blocked-by", "-b", help="Slug of work item(s) blocking this item"
    ),
    notes: Optional[str] = typer.Option(
        None, "--notes", "-n", help="Optional transition notes"
    ),
    pr: Optional[str] = typer.Option(
        None, "--pr", help="Pull Request URL required by done rules (auto-detected from worktree branch if omitted)"
    ),
    create_pr: bool = typer.Option(
        False, "--create-pr", help="Push worktree branch and create GitHub PR automatically before transitioning to done"
    ),
    skip_pr_check: bool = typer.Option(
        False, "--skip-pr-check", help="Bypass flowdef Pull Request requirement guard on transition to done"
    ),
    sync_tracker: bool = typer.Option(
        False, "--sync-tracker", help="Synchronize mapped state (and optional comment) to the tracker CLI"
    ),
    comment: Optional[str] = typer.Option(
        None, "--comment", help="Optional custom comment posted to tracker when syncing"
    ),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Transition a work item to a new state in Kanban workflow."""
    storage = _get_storage(twerk_dir)

    existing_item = storage.load_item(slug)
    if not existing_item:
        err_console.print(f"[red]Błąd:[/red] Work item '[bold]{slug}[/bold]' nie istnieje w {storage.root}.")
        raise typer.Exit(code=1)

    try:
        storage.validate_transition(existing_item.state, state)
        resolved_pr = enforce_pr_requirement(
            item=existing_item,
            target_state=state,
            storage=storage,
            pr_url=pr,
            create_pr=create_pr,
            skip_pr_check=skip_pr_check,
        )
        updated_item = storage.transition_item(
            slug=slug,
            to_state=state,
            artifact_path=artifact,
            notes=notes,
            reason=reason,
            blocked_by=blocked_by,
            pr_url=resolved_pr,
        )
    except (FileNotFoundError, ValueError, KeyError, RuntimeError) as e:
        err_console.print(f"[red]Błąd:[/red] {e}")
        raise typer.Exit(code=1)

    created_items: List[WorkItemDetail] = []
    if updated_item.state == "done":
        created_items = apply_done_rules(updated_item, storage)

    tracker_sync_info = None
    if sync_tracker or should_auto_sync_tracker(updated_item, storage):
        art_name = Path(artifact).name if artifact else None
        tracker_sync_info = sync_transition_to_tracker(
            item=updated_item,
            kanban_state=updated_item.state,
            storage=storage,
            artifact_name=art_name,
            reason=reason,
            notes=notes,
            comment=comment,
        )

    if as_json:
        console.print_json(
            data=_item_json_payload(
                updated_item,
                storage,
                extra={
                    "tracker_sync": tracker_sync_info,
                    "created_items": [_item_json_payload(c, storage) for c in created_items],
                },
            )
        )
        return

    console.print(f"[green]✓[/green] Transitioned [bold cyan]{slug}[/bold cyan] to [bold yellow]{updated_item.state}[/bold yellow]")
    if updated_item.state == "blocked":
        if reason:
            console.print(f"  Przyczyna blokady: {reason}")
        if blocked_by:
            console.print(f"  Zablokowany przez: {', '.join(blocked_by)}")
    if artifact:
        saved_artifact = storage.item_dir_path(slug) / Path(artifact).name
        console.print(f"  Archived artifact: [dim]{saved_artifact}[/dim]")
    if updated_item.pr_url:
        console.print(f"  Pull Request: [blue]{updated_item.pr_url}[/blue]")
    for created in created_items:
        console.print(
            f"  Utworzono powiązane zadanie: [bold cyan]{created.slug}[/bold cyan] "
            f"(typ: {created.type or '-'}, stan: [yellow]{created.state}[/yellow])"
        )
    if tracker_sync_info:
        status_icon = "[green]✓[/green]" if tracker_sync_info.get("synced") else "[yellow]![/yellow]"
        console.print(f"  Tracker sync: {status_icon} {tracker_sync_info.get('message')}")


@item_app.command("reconcile")
def item_reconcile(
    slug: Optional[str] = typer.Argument(
        None, help="Optional slug to reconcile (all done items if omitted)"
    ),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Apply missing flowdef follow-up rules (e.g. create ReviewTask) for already completed items."""
    storage = _get_storage(twerk_dir)
    targets: List[WorkItemDetail] = []

    if slug:
        item = storage.load_item(slug)
        if not item:
            err_console.print(f"[red]Błąd:[/red] Work item '[bold]{slug}[/bold]' nie istnieje w {storage.root}.")
            raise typer.Exit(code=1)
        targets.append(item)
    else:
        for summary in storage.load_index().items:
            if summary.state == "done":
                loaded = storage.load_item(summary.slug)
                if loaded:
                    targets.append(loaded)

    created_all: List[WorkItemDetail] = []
    for item in targets:
        created_all.extend(apply_done_rules(item, storage))

    if as_json:
        console.print_json(
            data={"created_items": [_item_json_payload(c, storage) for c in created_all]}
        )
        return

    if not created_all:
        console.print("[yellow]Brak brakujących zadań następczych do utworzenia.[/yellow]")
        return

    for created in created_all:
        console.print(
            f"[green]✓[/green] Utworzono brakujące zadanie: [bold cyan]{created.slug}[/bold cyan] "
            f"(typ: {created.type or '-'}, rodzic: {created.parent_slug or '-'}, stan: [yellow]{created.state}[/yellow])"
        )


@item_app.command("act")
def item_act(
    slug: str = typer.Argument(..., help="Slug of the work item"),
    action_id: str = typer.Argument(..., help="Action ID from next_actions (e.g. start, complete, accept, reject, notabug, iterate)"),
    artifact: Optional[Path] = typer.Argument(
        None, help="Optional path to artifact/log file to attach"
    ),
    reason: Optional[str] = typer.Option(
        None, "--reason", "-r", help="Reason (for block, reject, or notabug)"
    ),
    blocked_by: Optional[List[str]] = typer.Option(
        None, "--blocked-by", "-b", help="Blocking work item slug(s)"
    ),
    notes: Optional[str] = typer.Option(
        None, "--notes", "-n", help="Optional notes"
    ),
    pr: Optional[str] = typer.Option(
        None, "--pr", help="Pull Request URL (required for 'complete' on tasks with PR rule)"
    ),
    create_pr: bool = typer.Option(
        False, "--create-pr", help="Push worktree branch and create GitHub PR automatically before completing"
    ),
    skip_pr_check: bool = typer.Option(
        False, "--skip-pr-check", help="Bypass flowdef Pull Request requirement guard"
    ),
    sync_tracker: bool = typer.Option(
        False, "--sync-tracker", help="Synchronize mapped state to tracker CLI"
    ),
    comment: Optional[str] = typer.Option(
        None, "--comment", help="Optional custom comment posted to tracker when syncing"
    ),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Execute a declarative action from next_actions for a work item."""
    storage = _get_storage(twerk_dir)
    try:
        res = execute_item_action(
            slug=slug,
            action_id=action_id,
            storage=storage,
            artifact_path=artifact,
            reason=reason,
            blocked_by=blocked_by,
            notes=notes,
            sync_tracker=sync_tracker,
            comment=comment,
            pr_url=pr,
            create_pr=create_pr,
            skip_pr_check=skip_pr_check,
        )
    except (KeyError, ValueError, FileNotFoundError, RuntimeError) as e:
        err_console.print(f"[red]Błąd:[/red] {e}")
        raise typer.Exit(code=1)

    item = res["item"]
    created_items = res["created_items"]
    tracker_sync_info = res["tracker_sync"]

    if as_json:
        payload = {
            "action": res["action"],
            "item": _item_json_payload(item, storage),
            "created_items": [_item_json_payload(c, storage) for c in created_items],
            "tracker_sync": tracker_sync_info,
        }
        console.print_json(data=payload)
        return

    console.print(
        f"[green]✓[/green] Wykonano akcję [bold magenta]{action_id}[/bold magenta] na "
        f"[bold cyan]{item.slug}[/bold cyan] (stan: [yellow]{item.state}[/yellow])"
    )
    for created in created_items:
        console.print(
            f"  Utworzono powiązane zadanie: [bold cyan]{created.slug}[/bold cyan] "
            f"(typ: {created.type or '-'}, iteracja: {created.iteration}, stan: [yellow]{created.state}[/yellow])"
        )
    if tracker_sync_info:
        status_icon = "[green]✓[/green]" if tracker_sync_info.get("synced") else "[yellow]![/yellow]"
        console.print(f"  Tracker sync: {status_icon} {tracker_sync_info.get('message')}")


@item_app.command("iterate")
def item_iterate(
    slug: str = typer.Argument(..., help="Slug of the work item to iterate"),
    title: Optional[str] = typer.Option(
        None, "--title", "-t", help="Optional title for the new iteration"
    ),
    notes: Optional[str] = typer.Option(
        None, "--notes", "-n", help="Notes describing reason for iteration (e.g. rejection or follow-up)"
    ),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Create a new iteration for a work item (e.g. after review rejection or bug follow-up)."""
    storage = _get_storage(twerk_dir)
    if not storage.item_exists(slug):
        err_console.print(f"[red]Błąd:[/red] Work item '[bold]{slug}[/bold]' nie istnieje w {storage.root}.")
        raise typer.Exit(code=1)

    new_item = storage.create_iteration(slug=slug, title=title, notes=notes)
    if as_json:
        console.print_json(data=_item_json_payload(new_item, storage))
        return

    console.print(
        f"[green]✓[/green] Utworzono kolejną iterację zadania: [bold cyan]{new_item.slug}[/bold cyan] "
        f"(iteracja: [yellow]{new_item.iteration}[/yellow], stan: [yellow]{new_item.state}[/yellow])"
    )
    console.print(f"  Poprzednik: {slug}")
    console.print(f"  Tytuł: {new_item.title}")
    console.print(f"  Zapisano do: [dim]{storage.item_yaml_path(new_item.slug)}[/dim]")


@item_app.command("list")
def item_list(
    project: Optional[str] = typer.Option(
        None, "--project", "-p", help="Filter work items by project (e.g. KGD, GOMUD)"
    ),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    full: bool = typer.Option(
        False, "--full", help="Include full item details (description, transitions, artifacts_detail, next_actions, flow_ids) in JSON output"
    ),
    with_artifacts: bool = typer.Option(
        False, "--with-artifacts", help="Include full artifacts metadata with absolute paths"
    ),
    with_actions: bool = typer.Option(
        False, "--with-actions", help="Include declarative next_actions for each item"
    ),
    as_json: bool = typer.Option(
        False, "--json", help="Output as JSON"
    ),
) -> None:
    """List all registered work items."""
    storage = _get_storage(twerk_dir)
    index = storage.load_index()

    need_context = bool(project or full or with_actions or any(not s.project for s in index.items))
    projects = storage.load_projects().projects if need_context else None
    trackers = storage.load_trackers().trackers if need_context else None
    all_flows = storage.load_all_flow_instances() if need_context else None
    flows_by_item = build_flows_by_item(all_flows) if all_flows is not None else None
    catalog = storage.load_flow_catalog() if (full or with_actions) else None

    project_filter_lower = project.strip().lower() if project and project.strip() else None

    filtered_summaries = []
    effective_projects: Dict[str, Optional[str]] = {}
    for summary in index.items:
        eff_proj = summary.project or (
            storage.resolve_project_name(
                tracker=summary.tracker,
                key=summary.key,
                slug=summary.slug,
                projects=projects,
                trackers=trackers,
                flows_by_item=flows_by_item,
            )
            if need_context
            else None
        )
        effective_projects[summary.slug] = eff_proj
        if project_filter_lower:
            if not eff_proj or eff_proj.strip().lower() != project_filter_lower:
                continue
        filtered_summaries.append(summary)

    if as_json:
        if full:
            full_items: List[Dict[str, Any]] = []
            for summary in filtered_summaries:
                detail = storage.load_item(summary.slug)
                if detail:
                    full_items.append(
                        build_item_payload(
                            detail,
                            storage,
                            catalog=catalog,
                            projects=projects,
                            trackers=trackers,
                            flows_by_item=flows_by_item,
                        )
                    )
            console.print_json(data={"items": full_items})
            return

        if not with_artifacts and not with_actions:
            entries = []
            for summary in filtered_summaries:
                entry = summary.model_dump(mode="json")
                entry["project"] = effective_projects.get(summary.slug)
                entries.append(entry)
            console.print_json(data={"items": entries})
            return

        enriched_items: List[Dict[str, Any]] = []
        for summary in filtered_summaries:
            entry = summary.model_dump(mode="json")
            entry["project"] = effective_projects.get(summary.slug)
            detail = storage.load_item(summary.slug)
            if with_artifacts:
                arts = storage.get_item_artifacts_info(summary.slug, item=detail)
                entry["artifacts"] = [a.model_dump(mode="json") for a in arts]
            if with_actions:
                item_flows = flows_by_item.get(summary.slug, []) if flows_by_item is not None else None
                acts = (
                    compute_next_actions(
                        detail,
                        storage,
                        catalog=catalog,
                        item_flows=item_flows,
                        projects=projects,
                        flows_by_item=flows_by_item,
                    )
                    if detail
                    else []
                )
                entry["next_actions"] = [a.model_dump(mode="json") for a in acts]
            enriched_items.append(entry)
        console.print_json(data={"items": enriched_items})
        return

    if not filtered_summaries:
        proj_msg = f" for project '{project}'" if project else ""
        console.print(f"[yellow]No work items found{proj_msg} in {storage.root}.[/yellow]")
        return

    table = Table(title=f"Work Items ({storage.root})", show_header=True, header_style="bold magenta")
    table.add_column("Slug", style="cyan", no_wrap=True)
    table.add_column("Project", style="green")
    table.add_column("State", style="yellow")
    table.add_column("Type", style="green")
    table.add_column("Key", style="blue")
    table.add_column("Title")
    if with_artifacts:
        table.add_column("Artifacts", style="dim")
    table.add_column("Updated", style="dim")

    for it in filtered_summaries:
        row = [
            it.slug,
            effective_projects.get(it.slug) or "-",
            it.state,
            it.type or "-",
            f"{it.key} ({it.tracker})" if it.key and it.tracker else (it.key or "-"),
            it.title,
        ]
        if with_artifacts:
            arts = storage.get_item_artifacts_info(it.slug)
            row.append(", ".join(a.name for a in arts) if arts else "-")
        row.append(it.updated_at[:19] if it.updated_at else "-")
        table.add_row(*row)

    console.print(table)


@item_app.command("show")
def item_show(
    slug: str = typer.Argument(..., help="Slug of the work item to view"),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(
        False, "--json", help="Output as JSON"
    ),
) -> None:
    """Show details of a specific work item."""
    storage = _get_storage(twerk_dir)
    item = storage.load_item(slug)

    if not item:
        err_console.print(f"[red]Error:[/red] Work item '[bold]{slug}[/bold]' not found in {storage.root}.")
        raise typer.Exit(code=1)

    _render_item_detail(item, storage, as_json)


@item_app.command("find")
def item_find(
    key: Optional[str] = typer.Option(
        None, "--key", "-k", help="Issue key in tracker (e.g. KGD-12)"
    ),
    tracker: Optional[str] = typer.Option(
        None, "--tracker", "-t", help="Tracker name/profile (e.g. atlfin)"
    ),
    key_arg: Optional[str] = typer.Argument(
        None, help="Issue key (if not provided via --key)"
    ),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(
        False, "--json", help="Output as JSON"
    ),
) -> None:
    """Find a work item by key (and optionally tracker) and show its details."""
    search_key = key or key_arg
    if not search_key:
        err_console.print("[red]Błąd:[/red] Wymagany klucz zadania (podaj --key / -k).")
        raise typer.Exit(code=1)

    storage = _get_storage(twerk_dir)
    item = storage.find_item_by_key(key=search_key, tracker=tracker)

    if not item:
        tracker_info = f" i trackerze '[bold]{tracker}[/bold]'" if tracker else ""
        err_console.print(
            f"[red]Błąd:[/red] Nie znaleziono work itemu o kluczu '[bold]{search_key}[/bold]'{tracker_info} w {storage.root}."
        )
        raise typer.Exit(code=1)

    _render_item_detail(item, storage, as_json)


# ==========================================
# TRACKER COMMANDS
# ==========================================

@tracker_app.command("add")
def tracker_add(
    name: str = typer.Argument(..., help="Tracker profile identifier (e.g. atlfin)"),
    type_: str = typer.Option(
        "youtrack", "--type", help="Tracker type (youtrack, jira, github, generic)"
    ),
    url: Optional[str] = typer.Option(
        None, "--url", "-u", help="Base URL of the tracker instance"
    ),
    project: Optional[str] = typer.Option(
        None, "--project", "-p", help="Default project key (e.g. KGD)"
    ),
    token: Optional[str] = typer.Option(
        None, "--token", help="API token / access token"
    ),
    state_map: Optional[List[str]] = typer.Option(
        None, "--state-map", help="Kanban-to-tracker state mapping (repeatable, e.g. done=Fixed)"
    ),
    auto_sync: bool = typer.Option(
        False, "--auto-sync/--no-auto-sync", help="Automatically sync transitions to tracker (default: off)"
    ),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
) -> None:
    """Configure a new issue tracker."""
    storage = _get_storage(twerk_dir)
    resolved_url = url
    resolved_project = project
    if type_.lower() == "youtrack" and not resolved_url:
        resolved_url = find_instance_url(name)
    elif type_.lower() == "github":
        if resolved_project and "/" in resolved_project and not resolved_url:
            resolved_url = f"https://github.com/{resolved_project.strip()}"
        elif resolved_url and not resolved_project:
            resolved_project = extract_repo_from_url(resolved_url)

    try:
        parsed_map = _parse_key_value_pairs(state_map)
    except ValueError as e:
        err_console.print(f"[red]Błąd:[/red] {e}")
        raise typer.Exit(code=1)

    tracker = TrackerConfig(
        name=name,
        type=type_.lower(),
        url=resolved_url,
        project=resolved_project,
        token=token,
        state_map=parsed_map,
        auto_sync=auto_sync,
        created_at=utc_now_iso(),
        updated_at=utc_now_iso(),
    )
    storage.save_tracker(tracker)

    console.print(
        f"[green]✓[/green] Skonfigurowano tracker [bold cyan]{name}[/bold cyan] (typ: [yellow]{type_}[/yellow])"
    )
    if resolved_url:
        console.print(f"  URL: {resolved_url}")
    if resolved_project:
        console.print(f"  Domyślny projekt: {resolved_project}")
    if parsed_map:
        console.print(f"  Mapowanie stanów: {parsed_map}")
    console.print(f"  Auto-sync: {'Tak' if auto_sync else 'Nie'}")
    console.print(f"  Zapisano do: [dim]{storage.trackers_path}[/dim]")


@tracker_app.command("list")
def tracker_list(
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """List all configured trackers."""
    storage = _get_storage(twerk_dir)
    trackers_data = storage.load_trackers()

    if as_json:
        console.print_json(data=trackers_data.model_dump(mode="json"))
        return

    if not trackers_data.trackers:
        console.print(f"[yellow]Brak skonfigurowanych trackerów w {storage.root}.[/yellow]")
        return

    table = Table(
        title=f"Skonfigurowane trackery ({storage.root})",
        show_header=True,
        header_style="bold magenta",
    )
    table.add_column("Nazwa", style="cyan", no_wrap=True)
    table.add_column("Typ", style="yellow")
    table.add_column("URL", style="blue")
    table.add_column("Domyślny projekt", style="green")
    table.add_column("Aktualizacja", style="dim")

    for t in trackers_data.trackers:
        table.add_row(
            t.name,
            t.type,
            t.url or "-",
            t.project or "-",
            t.updated_at[:19] if t.updated_at else "-",
        )

    console.print(table)


@tracker_app.command("show")
def tracker_show(
    name: str = typer.Argument(..., help="Tracker profile identifier"),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Show details of a configured tracker."""
    storage = _get_storage(twerk_dir)
    tracker = storage.get_tracker(name)

    if not tracker:
        err_console.print(
            f"[red]Błąd:[/red] Tracker '[bold]{name}[/bold]' nie został znaleziony w {storage.root}."
        )
        raise typer.Exit(code=1)

    if as_json:
        console.print_json(data=tracker.model_dump(mode="json"))
        return

    info = f"""[bold]Nazwa:[/bold] {tracker.name}
[bold]Typ:[/bold] {tracker.type}
[bold]URL:[/bold] {tracker.url or '-'}
[bold]Domyślny projekt:[/bold] {tracker.project or '-'}
[bold]Auto-sync:[/bold] {'Tak' if tracker.auto_sync else 'Nie'}
[bold]Mapowanie stanów:[/bold] {tracker.state_map or '(domyślne)'}
[bold]Token skonfigurowany:[/bold] {'Tak' if tracker.token else 'Nie'}
[bold]Utworzono:[/bold] {tracker.created_at}
[bold]Zaktualizowano:[/bold] {tracker.updated_at}
"""
    console.print(Panel(info, title=f"Tracker: {tracker.name}", expand=False))


@tracker_app.command("remove")
def tracker_remove(
    name: str = typer.Argument(..., help="Tracker profile identifier to remove"),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
) -> None:
    """Remove a configured tracker."""
    storage = _get_storage(twerk_dir)
    if storage.remove_tracker(name):
        console.print(
            f"[green]✓[/green] Usunięto tracker [bold cyan]{name}[/bold cyan] z {storage.root}."
        )
    else:
        err_console.print(
            f"[red]Błąd:[/red] Tracker '[bold]{name}[/bold]' nie istnieje w {storage.root}."
        )
        raise typer.Exit(code=1)


# ==========================================
# PROJECT COMMANDS (multi-project config)
# ==========================================

@project_app.command("add")
def project_add(
    name: str = typer.Argument(..., help="Project identifier (e.g. KGD)"),
    repo: Optional[Path] = typer.Option(
        None, "--repo", "-r", help="Path to git repository for this project"
    ),
    tracker: Optional[str] = typer.Option(
        None, "--tracker", "-t", help="Default tracker profile name (e.g. atlfin)"
    ),
    flowdef: Optional[Path] = typer.Option(
        None, "--flowdef", "-f", help="Path to flowdef.yaml (also registers it automatically)"
    ),
    base_branch: str = typer.Option(
        "main", "--base-branch", help="Default base branch for worktrees"
    ),
    branch_template: str = typer.Option(
        "twerk/{type}/{slug}", "--branch-template", help="Branch template for worktrees"
    ),
    worktree_dir: str = typer.Option(
        "/tmp/twerk-worktrees", "--worktree-dir", help="Default directory for git worktrees"
    ),
    env_instructions: Optional[str] = typer.Option(
        None, "--env-instructions", help="Environment/test instructions injected into agent prompts"
    ),
    sync_root: Optional[List[str]] = typer.Option(
        None, "--sync-root", help="Optional root key(s) for 'flow sync --all' (repeatable, e.g. KGD-15, milestone:3)"
    ),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Register or update a project configuration in the twerk workspace."""
    storage = _get_storage(twerk_dir)
    resolved_repo = str(repo.resolve()) if repo else None
    resolved_flowdef = str(flowdef.resolve()) if flowdef else None

    if flowdef:
        try:
            storage.register_flow_file(flowdef)
        except Exception as e:
            err_console.print(f"[red]Błąd rejestracji flowdef:[/red] {e}")
            raise typer.Exit(code=1)

    existing_proj = storage.get_project(name)
    resolved_sync_roots = (
        [r.strip() for r in sync_root if r.strip()]
        if sync_root is not None
        else (existing_proj.sync_roots if existing_proj else [])
    )

    proj = ProjectConfig(
        name=name,
        repo_path=resolved_repo,
        tracker=tracker,
        flowdef=resolved_flowdef,
        base_branch=base_branch,
        branch_template=branch_template,
        default_worktree_dir=worktree_dir,
        env_instructions=env_instructions,
        sync_roots=resolved_sync_roots,
        created_at=existing_proj.created_at if existing_proj else utc_now_iso(),
        updated_at=utc_now_iso(),
    )
    storage.save_project(proj)

    if as_json:
        console.print_json(data=proj.model_dump(mode="json"))
        return

    console.print(f"[green]✓[/green] Zarejestrowano projekt [bold cyan]{name}[/bold cyan]")
    if resolved_repo:
        console.print(f"  Repozytorium: {resolved_repo}")
    if tracker:
        console.print(f"  Tracker: {tracker}")
    if resolved_flowdef:
        console.print(f"  Flowdef: {resolved_flowdef}")
    console.print(f"  Zapisano do: [dim]{storage.projects_path}[/dim]")


@project_app.command("list")
def project_list(
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """List configured projects."""
    storage = _get_storage(twerk_dir)
    data = storage.load_projects()

    if as_json:
        console.print_json(data=data.model_dump(mode="json"))
        return

    if not data.projects:
        console.print(f"[yellow]Brak skonfigurowanych projektów w {storage.root}.[/yellow]")
        return

    table = Table(title=f"Projekty ({storage.root})", show_header=True, header_style="bold magenta")
    table.add_column("Nazwa", style="cyan")
    table.add_column("Tracker", style="yellow")
    table.add_column("Repozytorium", style="blue")
    table.add_column("Gałąź bazowa", style="green")

    for p in data.projects:
        table.add_row(p.name, p.tracker or "-", p.repo_path or "-", p.base_branch)

    console.print(table)


@project_app.command("show")
def project_show(
    name: str = typer.Argument(..., help="Project identifier"),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Show details of a configured project."""
    storage = _get_storage(twerk_dir)
    proj = storage.get_project(name)
    if not proj:
        err_console.print(f"[red]Błąd:[/red] Projekt '[bold]{name}[/bold]' nie istnieje w {storage.root}.")
        raise typer.Exit(code=1)

    if as_json:
        console.print_json(data=proj.model_dump(mode="json"))
        return

    info = f"""[bold]Nazwa:[/bold] {proj.name}
[bold]Repozytorium:[/bold] {proj.repo_path or '-'}
[bold]Tracker:[/bold] {proj.tracker or '-'}
[bold]Flowdef:[/bold] {proj.flowdef or '-'}
[bold]Gałąź bazowa:[/bold] {proj.base_branch}
[bold]Szablon gałęzi:[/bold] {proj.branch_template}
[bold]Katalog worktree:[/bold] {proj.default_worktree_dir}
"""
    if proj.sync_roots:
        info += f"[bold]Sync roots:[/bold] {', '.join(proj.sync_roots)}\n"
    console.print(Panel(info, title=f"Projekt: {proj.name}", expand=False))


@project_app.command("remove")
def project_remove(
    name: str = typer.Argument(..., help="Project identifier to remove"),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
) -> None:
    """Remove a configured project."""
    storage = _get_storage(twerk_dir)
    if storage.remove_project(name):
        console.print(f"[green]✓[/green] Usunięto projekt [bold cyan]{name}[/bold cyan].")
    else:
        err_console.print(f"[red]Błąd:[/red] Projekt '[bold]{name}[/bold]' nie istnieje w {storage.root}.")
        raise typer.Exit(code=1)


# ==========================================
# FLOW COMMANDS
# ==========================================

@flow_app.command("sync")
def flow_sync(
    project: Optional[str] = typer.Argument(
        None, help="Project key or identifier (e.g. KGD, GOMUD); omit when using --all"
    ),
    key: Optional[str] = typer.Argument(
        None, help="Issue or milestone key to sync flow from (e.g. KGD-15, #6, milestone:3); omit when using --all"
    ),
    sync_all: bool = typer.Option(
        False, "--all", help="Re-synchronize all registered root flows from their trackers"
    ),
    project_filter: Optional[str] = typer.Option(
        None, "--project", "-p", help="Filter project when using --all (e.g. KGD, GOMUD)"
    ),
    tracker: Optional[str] = typer.Option(
        None, "--tracker", "-t", help="Tracker profile identifier (e.g. atlfin, gomud)"
    ),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Synchronize workflow and child tasks from issue tracker (YouTrack or GitHub)."""
    storage = _get_storage(twerk_dir)

    if sync_all:
        effective_project = project_filter or project
        summary = sync_all_flows(
            storage=storage,
            project=effective_project,
            tracker_name=tracker,
        )
        counts = summary["counts"]
        if as_json:
            console.print_json(data=summary)
            if counts["roots_synced"] == 0 and counts["roots_failed"] > 0:
                raise typer.Exit(code=1)
            return

        if not summary["synced_roots"] and not summary["errors"]:
            proj_msg = f" dla projektu '{effective_project}'" if effective_project else ""
            console.print(
                f"[yellow]Brak zarejestrowanych root flow do synchronizacji{proj_msg} w {storage.root}.[/yellow]"
            )
            return

        console.print(
            f"[green]✓[/green] Zsynchronizowano root flow: [bold]{counts['roots_synced']}[/bold]"
            + (f" ([red]błędy: {counts['roots_failed']}[/red])" if counts["roots_failed"] else "")
        )
        for r in summary["synced_roots"]:
            console.print(
                f"  • [{r['project']}] [cyan]{r['flow_id']}[/cyan] ({r['key']}) -> "
                f"[yellow]{r['logical_status']}[/yellow] "
                f"(subflows: {r['subflows_count']}, tasks: {r['tasks_count']})"
            )
        console.print(
            f"  Zmiany: dodano {counts['flows_added']} flow / {counts['items_added']} zadań, "
            f"zaktualizowano {counts['flows_updated']} flow / {counts['items_updated']} zadań, "
            f"zmiana statusu {counts['flows_status_changed']} flow / {counts['items_status_changed']} zadań."
        )
        for sc in summary["status_changed"]["items"]:
            console.print(
                f"    ⇄ Zadanie [cyan]{sc['slug']}[/cyan] ({sc.get('key') or '-'}): "
                f"[dim]{sc['from']}[/dim] -> [bold yellow]{sc['to']}[/bold yellow]"
            )
        for err in summary["errors"]:
            err_console.print(
                f"[red]✗ Błąd [{err['project']}] {err['key']}:[/red] {err['error']}"
            )
        if counts["roots_synced"] == 0 and counts["roots_failed"] > 0:
            raise typer.Exit(code=1)
        return

    resolved_project = project or project_filter
    if not resolved_project or not key:
        err_console.print(
            "[red]Błąd:[/red] Podaj <project> i <key> (np. `twerk flow sync KGD KGD-15`) albo użyj flagi `--all`."
        )
        raise typer.Exit(code=1)

    try:
        result = sync_flow_from_tracker(
            storage=storage,
            project=resolved_project,
            root_key=key,
            tracker_name=tracker,
        )
    except Exception as e:
        err_console.print(f"[red]Błąd synchronizacji flow:[/red] {e}")
        raise typer.Exit(code=1)

    story_flow = result["story_flow"]
    parent_flow = result["parent_flow"]
    task_refs = result["task_refs"]
    subflows = result.get("subflows") or []

    if as_json:
        console.print_json(
            data={
                "flow": story_flow.model_dump(mode="json"),
                "parent_flow": parent_flow.model_dump(mode="json") if parent_flow else None,
                "subflows": [sf.model_dump(mode="json") for sf in subflows],
                "task_refs": [tr.model_dump(mode="json") for tr in task_refs],
            }
        )
        return

    console.print(
        f"[green]✓[/green] Zsynchronizowano flow dla [bold cyan]{key}[/bold cyan] "
        f"({story_flow.flow_def}, logicalStatus: [bold yellow]{story_flow.logical_status}[/bold yellow])"
    )
    if parent_flow:
        console.print(
            f"  Parent Flow: [bold]{parent_flow.id}[/bold] ({parent_flow.flow_def}: {parent_flow.title})"
        )
    if subflows:
        console.print(f"  Podprzepływy ({len(subflows)}):")
        for sf in subflows:
            console.print(
                f"    • [cyan]{sf.id}[/cyan] ({sf.flow_def}) [yellow]{sf.logical_status}[/yellow] — {sf.title}"
            )

    console.print(f"  Powiązane zadania ({len(task_refs)}):")
    for tr in task_refs:
        console.print(
            f"    • \\[{tr.role}] [cyan]{tr.slug}[/cyan] ({tr.key}) [yellow]{tr.status}[/yellow]"
        )


@flow_app.command("list")
def flow_list(
    project: Optional[str] = typer.Option(
        None, "--project", "-p", help="Filter flows by project (e.g. KGD)"
    ),
    full: bool = typer.Option(
        False, "--full", help="Include full flow details (props, gherkin, subflows, tasks) in JSON output"
    ),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """List all tracked flow instances."""
    storage = _get_storage(twerk_dir)

    if full and as_json:
        full_flows = storage.load_all_flow_instances()
        if project:
            full_flows = [
                f for f in full_flows if f.project and f.project.lower() == project.lower()
            ]
        console.print_json(data=[f.model_dump(mode="json") for f in full_flows])
        return

    flows_index = storage.load_flows_index()
    flows = flows_index.flows
    if project:
        flows = [f for f in flows if f.project and f.project.lower() == project.lower()]

    if as_json:
        console.print_json(data=[f.model_dump(mode="json") for f in flows])
        return

    if not flows:
        console.print(f"[yellow]Brak zarejestrowanych przepływów (flow) w {storage.root}.[/yellow]")
        return

    table = Table(
        title=f"Przepływy robocze / Flows ({storage.root})",
        show_header=True,
        header_style="bold magenta",
    )
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Definicja", style="blue")
    table.add_column("Projekt", style="green")
    table.add_column("Status Logiczny", style="bold yellow")
    table.add_column("Zadania", justify="right")
    table.add_column("Subflows", justify="right")
    table.add_column("Tytuł")

    for f in flows:
        table.add_row(
            f.id,
            f.flow_def,
            f.project or "-",
            f.logical_status,
            str(f.tasks_count),
            str(f.subflows_count),
            f.title,
        )

    console.print(table)


@flow_app.command("show")
def flow_show(
    flow_id: str = typer.Argument(..., help="Flow identifier (e.g. kgd-15)"),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Show detailed view of a flow instance and its constituent tasks."""
    storage = _get_storage(twerk_dir)
    inst = storage.load_flow_instance(flow_id.lower())
    if not inst:
        err_console.print(f"[red]Błąd:[/red] Flow '[bold]{flow_id}[/bold]' nie istnieje w {storage.root}.")
        raise typer.Exit(code=1)

    if as_json:
        console.print_json(data=inst.model_dump(mode="json"))
        return

    info = f"""[bold]ID:[/bold] {inst.id}
[bold]Definicja:[/bold] {inst.flow_def}
[bold]Projekt:[/bold] {inst.project or '-'}
[bold]Status Logiczny:[/bold] [bold yellow]{inst.logical_status}[/bold yellow]
[bold]Tytuł:[/bold] {inst.title}
"""
    if inst.parent_flow_id:
        info += f"[bold]Parent Flow:[/bold] {inst.parent_flow_id}\n"
    if inst.props.get("url"):
        info += f"[bold]URL:[/bold] {inst.props['url']}\n"
    if inst.props.get("milestone"):
        info += f"[bold]Milestone:[/bold] {inst.props['milestone']}\n"
    if inst.props.get("labels"):
        info += f"[bold]Etykiety:[/bold] {inst.props['labels']}\n"

    console.print(Panel(info, title=f"Flow: {inst.id}", expand=False))

    gherkin = inst.props.get("gherkin")
    if gherkin:
        console.print(Panel(gherkin, title="Kryteria Akceptacji (Gherkin)", border_style="dim"))

    if inst.subflows:
        console.print("\n[bold]Podprzepływy (Subflows):[/bold]")
        sub_table = Table(show_header=True, header_style="bold")
        sub_table.add_column("ID", style="cyan")
        sub_table.add_column("Definicja", style="blue")
        sub_table.add_column("Status Logiczny", style="yellow")
        sub_table.add_column("Tytuł")
        for sub_id in inst.subflows:
            sub = storage.load_flow_instance(sub_id)
            if sub:
                sub_table.add_row(sub.id, sub.flow_def, sub.logical_status, sub.title)
            else:
                sub_table.add_row(sub_id, "-", "-", "-")
        console.print(sub_table)

    if inst.tasks:
        console.print("\n[bold]Zadania w przepływie (Tasks):[/bold]")
        t_table = Table(show_header=True, header_style="bold")
        t_table.add_column("Rola", style="magenta")
        t_table.add_column("Typ", style="dim")
        t_table.add_column("Slug", style="cyan")
        t_table.add_column("Klucz", style="blue")
        t_table.add_column("Stan Kanban", style="yellow")

        for tr in inst.tasks:
            t_table.add_row(tr.role, tr.type, tr.slug, tr.key or "-", tr.status)
        console.print(t_table)


@flow_app.command("check")
def flow_check(
    flow_id: Optional[str] = typer.Argument(None, help="Flow identifier (optional, checks all if omitted)"),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
) -> None:
    """Evaluate and update logical status for a flow or all flows."""
    storage = _get_storage(twerk_dir)
    if flow_id:
        inst = storage.evaluate_and_update_flow_status(flow_id.lower())
        console.print(
            f"[green]✓[/green] Przeliczono status dla flow [bold cyan]{inst.id}[/bold cyan]: "
            f"[bold yellow]{inst.logical_status}[/bold yellow]"
        )
    else:
        index = storage.load_flows_index()
        for f in index.flows:
            inst = storage.evaluate_and_update_flow_status(f.id)
            console.print(f"  • {inst.id}: [yellow]{inst.logical_status}[/yellow]")
        console.print("[green]✓[/green] Przeliczono statusy wszystkich przepływów.")


@flow_app.command("register")
def flow_register(
    path: Path = typer.Argument(..., help="Path to flow definition file (e.g. kgd/flowdef.yaml)"),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
) -> None:
    """Register flow and task definitions into the twerk workspace."""
    storage = _get_storage(twerk_dir)
    try:
        catalog = storage.register_flow_file(path)
    except Exception as e:
        err_console.print(f"[red]Błąd rejestracji flow:[/red] {e}")
        raise typer.Exit(code=1)

    console.print(f"[green]✓[/green] Zarejestrowano definicje z [bold]{path}[/bold]:")
    console.print(f"  Zdefiniowane flowy: {', '.join(catalog.flows.keys())}")
    console.print(f"  Zdefiniowane typy zadań: {', '.join(catalog.tasks.keys())}")


# ==========================================
# WORK COMMANDS (prompts & optional git worktrees)
# ==========================================

@work_app.command("prompt")
def work_prompt(
    slug: str = typer.Argument(..., help="Slug of the work item"),
    fetch_tracker: bool = typer.Option(
        False, "--fetch-tracker", help="Refresh description from tracker CLI if available"
    ),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Build a ready-to-use AI agent prompt based on flowdef TaskDefinition, Flow context, and artifacts."""
    storage = _get_storage(twerk_dir)
    try:
        payload = build_work_prompt(slug=slug, storage=storage, fetch_tracker=fetch_tracker)
    except KeyError as e:
        err_console.print(f"[red]Błąd:[/red] {e}")
        raise typer.Exit(code=1)

    if as_json:
        console.print_json(data=payload)
        return

    console.print(payload["prompt"])


@work_app.command("prepare")
def work_prepare(
    slug: str = typer.Argument(..., help="Slug of the work item"),
    repo: Optional[Path] = typer.Option(
        None, "--repo", "-r", help="Git repository path (overrides project config)"
    ),
    worktree_dir: Optional[Path] = typer.Option(
        None, "--worktree-dir", help="Base directory for worktrees (default: /tmp/twerk-worktrees)"
    ),
    base_branch: Optional[str] = typer.Option(
        None, "--base-branch", help="Base git branch (overrides project config)"
    ),
    branch: Optional[str] = typer.Option(
        None, "--branch", help="Explicit branch name for the worktree"
    ),
    fetch_tracker: bool = typer.Option(
        False, "--fetch-tracker", help="Refresh description from tracker CLI"
    ),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Optionally prepare an isolated git worktree and build the agent prompt for a work item."""
    storage = _get_storage(twerk_dir)
    try:
        payload = prepare_worktree(
            slug=slug,
            storage=storage,
            repo_path=repo,
            worktree_dir=worktree_dir,
            base_branch=base_branch,
            branch=branch,
            fetch_tracker=fetch_tracker,
        )
    except (KeyError, ValueError, FileNotFoundError, RuntimeError) as e:
        err_console.print(f"[red]Błąd:[/red] {e}")
        raise typer.Exit(code=1)

    if as_json:
        console.print_json(data=payload)
        return

    verb = "Użyto istniejącego" if payload.get("reused") else "Przygotowano"
    console.print(f"[green]✓[/green] {verb} worktree dla [bold cyan]{slug}[/bold cyan]")
    console.print(f"  Ścieżka: {payload['worktree_path']}")
    console.print(f"  Gałąź: {payload['branch']}")
    console.print(f"  Typ zadania: {payload['task_type']}")


@work_app.command("pr")
def work_pr(
    slug: str = typer.Argument(..., help="Slug of the work item to create/link a GitHub PR for"),
    title: Optional[str] = typer.Option(
        None, "--title", help="Optional custom Pull Request title"
    ),
    body: Optional[str] = typer.Option(
        None, "--body", help="Optional custom Pull Request body"
    ),
    draft: bool = typer.Option(
        False, "--draft", help="Create the Pull Request as a draft"
    ),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Push the item's worktree branch, create or reuse a GitHub Pull Request, and link pr_url on the item."""
    storage = _get_storage(twerk_dir)
    try:
        payload = create_pr_for_work_item(
            slug=slug,
            storage=storage,
            title=title,
            body=body,
            draft=draft,
        )
    except (KeyError, ValueError, RuntimeError) as e:
        err_console.print(f"[red]Błąd:[/red] {e}")
        raise typer.Exit(code=1)

    if as_json:
        console.print_json(data=payload)
        return

    verb = "Powiązano istniejący" if payload.get("reused") else "Utworzono"
    console.print(f"[green]✓[/green] {verb} Pull Request dla [bold cyan]{slug}[/bold cyan]")
    console.print(f"  PR URL: [blue]{payload['pr_url']}[/blue]")
    if payload.get("branch"):
        console.print(f"  Gałąź: {payload['branch']} -> {payload.get('base_branch') or 'main'}")


@work_app.command("cleanup")
def work_cleanup(
    slug: str = typer.Argument(..., help="Slug of the work item whose worktree should be removed"),
    force: bool = typer.Option(False, "--force", "-f", help="Force removal even with uncommitted changes"),
    delete_branch: bool = typer.Option(False, "--delete-branch", help="Also delete the worktree branch"),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Remove an isolated git worktree session."""
    storage = _get_storage(twerk_dir)
    try:
        payload = cleanup_worktree(
            slug=slug,
            storage=storage,
            force=force,
            delete_branch=delete_branch,
        )
    except (KeyError, RuntimeError) as e:
        err_console.print(f"[red]Błąd:[/red] {e}")
        raise typer.Exit(code=1)

    if as_json:
        console.print_json(data=payload)
        return

    console.print(f"[green]✓[/green] Wyczyszczono worktree dla [bold cyan]{slug}[/bold cyan]")
    console.print(f"  Usunięta ścieżka: [dim]{payload['worktree_path']}[/dim]")


@work_app.command("list")
def work_list(
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """List active tracked git worktree sessions."""
    storage = _get_storage(twerk_dir)
    data = storage.load_workspaces()

    if as_json:
        console.print_json(data=data.model_dump(mode="json"))
        return

    if not data.workspaces:
        console.print(f"[yellow]Brak aktywnych sesji worktree w {storage.root}.[/yellow]")
        return

    table = Table(title=f"Aktywne Worktrees ({storage.root})", show_header=True, header_style="bold magenta")
    table.add_column("Slug", style="cyan")
    table.add_column("Projekt", style="green")
    table.add_column("Gałąź", style="yellow")
    table.add_column("Ścieżka", style="blue")

    for ws in data.workspaces:
        table.add_row(ws.slug, ws.project or "-", ws.branch, ws.worktree_path)

    console.print(table)


# ==========================================
# SKILL COMMANDS
# ==========================================

@skill_app.callback(invoke_without_command=True)
def skill_main(ctx: typer.Context) -> None:
    """Print the skill guide for AI coding agents."""
    if ctx.invoked_subcommand is None:
        console.print(SKILL_GUIDE_TEXT)


@skill_app.command("guide")
def skill_guide() -> None:
    """Print the skill guide markdown for AI agents."""
    console.print(SKILL_GUIDE_TEXT)


@skill_app.command("install")
def skill_install(
    destination: Optional[Path] = typer.Option(
        None,
        "--destination",
        "-d",
        help="Custom destination directory for SKILL.md",
    ),
) -> None:
    """Install the twerk skill documentation locally into .gemini or .agent skills folder."""
    if destination is None:
        destination = Path(".gemini/skills/twerk")
    dest_path = destination.resolve()
    dest_path.mkdir(parents=True, exist_ok=True)
    skill_file = dest_path / "SKILL.md"
    skill_content = f"""---
name: twerk
description: Manage local task items, state transitions and verification logs with twerk CLI
---

{SKILL_GUIDE_TEXT}
"""
    skill_file.write_text(skill_content, encoding="utf-8")
    console.print(f"[green]✓[/green] Installed twerk skill to [dim]{skill_file}[/dim]")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
