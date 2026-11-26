from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from twerk.guide import SKILL_GUIDE_TEXT
from twerk.models import TrackerConfig, WorkItemDetail, utc_now_iso
from twerk.storage import Storage
from twerk.youtrack import extract_issue_info, fetch_issue_data, find_instance_url

app = typer.Typer(
    name="twerk",
    help="Work item & task tracking CLI for developer and AI agent workflows.",
    no_args_is_help=True,
)
item_app = typer.Typer(
    name="item",
    help="Manage work items (add, transition, list, show, find).",
    no_args_is_help=True,
)
tracker_app = typer.Typer(
    name="tracker",
    help="Configure and manage issue trackers (add, list, show, remove).",
    no_args_is_help=True,
)
skill_app = typer.Typer(
    name="skill",
    help="Print or install AI agent skill documentation.",
    no_args_is_help=False,
)

app.add_typer(item_app, name="item")
app.add_typer(tracker_app, name="tracker")
app.add_typer(skill_app, name="skill")

console = Console()
err_console = Console(stderr=True)


def _get_storage(twerk_dir: Optional[Path]) -> Storage:
    return Storage(root_dir=twerk_dir)


def _render_item_detail(item: WorkItemDetail, storage: Storage, as_json: bool) -> None:
    if as_json:
        console.print_json(data=item.model_dump(mode="json"))
        return

    info = f"""[bold]Slug:[/bold] {item.slug}
[bold]Title:[/bold] {item.title}
[bold]State:[/bold] [yellow]{item.state}[/yellow]
[bold]Type:[/bold] {item.type or '-'}
[bold]Key:[/bold] {item.key or '-'} (Tracker: {item.tracker or '-'})
[bold]Created:[/bold] {item.created_at}
[bold]Updated:[/bold] {item.updated_at}
"""
    console.print(Panel(info, title=f"Work Item: {item.slug}", expand=False))

    if item.artifacts:
        console.print("\n[bold]Artifacts / Logs:[/bold]")
        for art in item.artifacts:
            art_file = storage.item_dir_path(item.slug) / art
            console.print(f"  • {art} ([dim]{art_file}[/dim])")

    if item.transitions:
        console.print("\n[bold]Transition History:[/bold]")
        trans_table = Table(show_header=True, header_style="bold")
        trans_table.add_column("From State", style="dim")
        trans_table.add_column("To State", style="yellow")
        trans_table.add_column("Timestamp", style="dim")
        trans_table.add_column("Artifact", style="cyan")
        trans_table.add_column("Notes")

        for tr in item.transitions:
            trans_table.add_row(
                tr.from_state or "(start)",
                tr.to_state,
                tr.timestamp[:19] if tr.timestamp else "-",
                tr.artifact or "-",
                tr.notes or "-",
            )
        console.print(trans_table)


# ==========================================
# ITEM COMMANDS
# ==========================================

@item_app.command("add")
def item_add(
    slug: str = typer.Argument(..., help="Unique slug for the work item"),
    description: Optional[List[str]] = typer.Argument(
        None, help="Description/title of the work item"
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
        "created", "--state", "-s", help="Initial state of the work item"
    ),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
) -> None:
    """Register a new work item."""
    storage = _get_storage(twerk_dir)

    if storage.item_exists(slug):
        err_console.print(f"[red]Error:[/red] Work item with slug '[bold]{slug}[/bold]' already exists.")
        raise typer.Exit(code=1)

    title_text = " ".join(description).strip() if description else ""

    # Check tracker config if registered
    tracker_config = storage.get_tracker(tracker) if tracker else None

    # If title or details missing, attempt enrichment from tracker (e.g. YouTrack)
    if key and (not title_text or not type_):
        issue_data = fetch_issue_data(key=key, tracker=tracker)
        if issue_data:
            info = extract_issue_info(issue_data)
            if not title_text and info.get("summary"):
                title_text = info["summary"]
            if not type_ and info.get("type"):
                type_ = info["type"]

    if not title_text:
        title_text = slug

    item = WorkItemDetail(
        slug=slug,
        title=title_text,
        tracker=tracker,
        key=key,
        type=type_,
        state=state,
        created_at=utc_now_iso(),
        updated_at=utc_now_iso(),
        transitions=[],
        artifacts=[],
    )

    storage.save_item(item)
    console.print(f"[green]✓[/green] Added work item [bold cyan]{slug}[/bold cyan] (state: [yellow]{state}[/yellow])")
    console.print(f"  Title: {title_text}")
    if key:
        console.print(f"  Key: {key} ({tracker or 'default'})")
    console.print(f"  Saved to: [dim]{storage.item_yaml_path(slug)}[/dim]")


@item_app.command("transition")
def item_transition(
    slug: str = typer.Argument(..., help="Slug of the work item to transition"),
    state: str = typer.Argument(..., help="New target state (e.g. confirmed, fixed, verified)"),
    artifact: Optional[Path] = typer.Argument(
        None, help="Path to artifact or log file to attach (e.g. confirmation_log.md)"
    ),
    notes: Optional[str] = typer.Option(
        None, "--notes", "-n", help="Optional transition notes"
    ),
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
) -> None:
    """Transition a work item to a new state, optionally archiving an artifact/log."""
    storage = _get_storage(twerk_dir)

    if not storage.item_exists(slug):
        err_console.print(f"[red]Error:[/red] Work item '[bold]{slug}[/bold]' not found in {storage.root}.")
        raise typer.Exit(code=1)

    try:
        updated_item = storage.transition_item(
            slug=slug,
            to_state=state,
            artifact_path=artifact,
            notes=notes,
        )
    except FileNotFoundError as e:
        err_console.print(f"[red]Error:[/red] {e}")
        raise typer.Exit(code=1)

    console.print(f"[green]✓[/green] Transitioned [bold cyan]{slug}[/bold cyan] to [bold yellow]{state}[/bold yellow]")
    if artifact:
        saved_artifact = storage.item_dir_path(slug) / Path(artifact).name
        console.print(f"  Archived artifact: [dim]{saved_artifact}[/dim]")


@item_app.command("list")
def item_list(
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
    as_json: bool = typer.Option(
        False, "--json", help="Output as JSON"
    ),
) -> None:
    """List all registered work items."""
    storage = _get_storage(twerk_dir)
    index = storage.load_index()

    if as_json:
        console.print_json(data=index.model_dump(mode="json"))
        return

    if not index.items:
        console.print(f"[yellow]No work items found in {storage.root}.[/yellow]")
        return

    table = Table(title=f"Work Items ({storage.root})", show_header=True, header_style="bold magenta")
    table.add_column("Slug", style="cyan", no_wrap=True)
    table.add_column("State", style="yellow")
    table.add_column("Type", style="green")
    table.add_column("Key", style="blue")
    table.add_column("Title")
    table.add_column("Updated", style="dim")

    for it in index.items:
        table.add_row(
            it.slug,
            it.state,
            it.type or "-",
            f"{it.key} ({it.tracker})" if it.key and it.tracker else (it.key or "-"),
            it.title,
            it.updated_at[:19] if it.updated_at else "-",
        )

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
    twerk_dir: Optional[Path] = typer.Option(
        None, "--dir", "-d", help="Custom twerked directory path"
    ),
) -> None:
    """Configure a new issue tracker."""
    storage = _get_storage(twerk_dir)
    resolved_url = url
    if not resolved_url and type_.lower() == "youtrack":
        resolved_url = find_instance_url(name)

    tracker = TrackerConfig(
        name=name,
        type=type_.lower(),
        url=resolved_url,
        project=project,
        token=token,
        created_at=utc_now_iso(),
        updated_at=utc_now_iso(),
    )
    storage.save_tracker(tracker)

    console.print(
        f"[green]✓[/green] Skonfigurowano tracker [bold cyan]{name}[/bold cyan] (typ: [yellow]{type_}[/yellow])"
    )
    if resolved_url:
        console.print(f"  URL: {resolved_url}")
    if project:
        console.print(f"  Domyślny projekt: {project}")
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
