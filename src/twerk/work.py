from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from twerk.actions import (
    compute_next_actions,
    resolve_or_create_pr,
    resolve_task_definition,
    task_requires_pr,
)
from twerk.github import extract_github_issue_info, fetch_github_issue, resolve_github_repo
from twerk.models import ArtifactInfo, WorkItemDetail, WorktreeSession, utc_now_iso
from twerk.storage import Storage
from twerk.youtrack import extract_issue_info, fetch_issue_data

DEFAULT_PROMPT_TEMPLATE = """# Zadanie: {title}

- **Slug:** `{slug}`
- **Typ zadania:** `{task_type}` (iteracja: {iteration})
- **Klucz w trackerze:** `{key}` (tracker: `{tracker}`)
- **Aktualny stan Kanban:** `{state}`
{parent_section}
{flow_section}
## Opis zadania
{description}

{env_section}
## Istniejące artefakty
{artifacts_section}

## Instrukcje zakończenia pracy (`twerk`)
Pracuj w izolowanym środowisku. Po zakończeniu lub zablokowaniu pracy użyj odpowiedniego polecenia `twerk`:
{actions_section}
"""


def _format_artifacts_md(artifacts: List[ArtifactInfo], parent_artifacts: List[ArtifactInfo]) -> str:
    lines: List[str] = []
    if artifacts:
        for a in artifacts:
            lines.append(f"- `{a.name}` ({a.kind}): `{a.path}`")
    if parent_artifacts:
        lines.append("\n### Artefakty z poprzedniej iteracji:")
        for a in parent_artifacts:
            lines.append(f"- `{a.name}` ({a.kind}): `{a.path}`")
    if not lines:
        return "_Brak dotychczasowych artefaktów._"
    return "\n".join(lines)


def build_work_prompt(
    slug: str,
    storage: Storage,
    *,
    fetch_tracker: bool = False,
) -> Dict[str, Any]:
    """Builds a structured agent prompt from FlowDefinition/TaskDefinition templates,
    ProjectConfig, Flow context (Gherkin), existing artifacts, and declarative next_actions.
    """
    item = storage.load_item(slug)
    if not item:
        raise KeyError(f"Work item '{slug}' nie istnieje w {storage.root}.")

    task_def = resolve_task_definition(item, storage)
    task_type = task_def.name if task_def else (item.type or "generic")
    project = storage.find_project_for_item(item)
    flows = storage.find_flows_for_item(item.slug)
    primary_flow = flows[0] if flows else None

    description = item.description or ""
    if (not description or fetch_tracker) and item.key:
        tracker_cfg = storage.get_tracker(item.tracker) if item.tracker else None
        if tracker_cfg and tracker_cfg.type == "github":
            repo = resolve_github_repo(
                project=tracker_cfg.project, url=tracker_cfg.url, key=item.key
            )
            data = fetch_github_issue(key=item.key, repo=repo)
            if data:
                info = extract_github_issue_info(data)
                if info.get("description"):
                    description = info["description"] or ""
        else:
            data = fetch_issue_data(key=item.key, tracker=item.tracker)
            if data:
                info = extract_issue_info(data)
                if info.get("description"):
                    description = info["description"] or ""

    if not description:
        description = item.title

    artifacts = storage.get_item_artifacts_info(item.slug)
    parent_artifacts: List[ArtifactInfo] = []
    if item.parent_slug:
        parent_artifacts = storage.get_item_artifacts_info(item.parent_slug)

    next_actions = compute_next_actions(item, storage)

    parent_section = ""
    if item.parent_slug:
        parent_section = f"- **Poprzednia iteracja:** `{item.parent_slug}`\n"

    flow_section = ""
    gherkin = ""
    if primary_flow:
        flow_section = f"\n## Kontekst przepływu (Flow: `{primary_flow.id}` — {primary_flow.flow_def})\n"
        flow_section += f"- **Tytuł:** {primary_flow.title}\n"
        flow_section += f"- **Status logiczny:** `{primary_flow.logical_status}`\n"
        if primary_flow.props.get("url"):
            flow_section += f"- **URL:** {primary_flow.props['url']}\n"
        if primary_flow.props.get("milestone"):
            flow_section += f"- **Milestone:** {primary_flow.props['milestone']}\n"
        if primary_flow.props.get("labels"):
            flow_section += f"- **Etykiety:** {primary_flow.props['labels']}\n"
        gherkin = str(primary_flow.props.get("gherkin") or "").strip()
        if gherkin:
            flow_section += f"\n### Kryteria Akceptacji (Gherkin)\n```gherkin\n{gherkin}\n```\n"

    twerk_dir_resolved = str(storage.root.resolve())
    ws = storage.get_workspace(item.slug)
    needs_pr = task_requires_pr(task_def)
    env_parts = []
    if project and project.env_instructions:
        env_parts.append(f"## Środowisko i instrukcje projektu ({project.name})\n{project.env_instructions.strip()}")

    if needs_pr:
        base_branch = ws.base_branch if ws else (project.base_branch if project else "main")
        branch_name = ws.branch if ws else f"twerk/{item.type or 'task'}/{item.slug}"
        if item.pr_url:
            env_parts.append(
                f"## Pull Request\n"
                f"- Powiązany PR: {item.pr_url}\n"
                f"- Zakończenie zadania (`done`) użyje tego PR-a i przekaże go do Code Review."
            )
        else:
            env_parts.append(
                f"## Pull Request (WYMAGANY przed zakończeniem zadania)\n"
                f"Przejście zadania `{item.slug}` do stanu `done` jest zablokowane bez istniejącego Pull Requesta.\n"
                f"Po zakończeniu implementacji i testów:\n"
                f"1. Zacommituj wszystkie zmiany na gałęzi `{branch_name}`.\n"
                f"2. Wypchnij gałąź i utwórz Pull Request do `{base_branch}` poleceniem:\n"
                f"   `twerk work pr {item.slug} --dir {twerk_dir_resolved}`\n"
                f"   (lub ręcznie: `git push -u origin {branch_name} && gh pr create --base {base_branch} --head {branch_name}`).\n"
                f"3. Następnie zakończ zadanie podając URL PR (lub dodając `--create-pr`):\n"
                f"   `twerk item transition {item.slug} done <artefakt> --pr <URL_PR> --dir {twerk_dir_resolved}`"
            )
    elif item.pr_url:
        env_parts.append(
            f"## Pull Request do przeglądu\n"
            f"- **URL PR:** {item.pr_url}\n"
            f"- Sprawdź zmiany przez `gh pr view {item.pr_url}` oraz `gh pr diff {item.pr_url}`."
        )

    env_parts.append(
        f"## Katalog danych twerk\n"
        f"Wszystkie wywołania `twerk` wykonuj ZAWSZE z flagą `--dir {twerk_dir_resolved}`. "
        f"NIGDY nie twórz katalogu `./twerked` wewnątrz repozytorium ani worktree."
    )
    env_section = "\n\n".join(env_parts) + "\n"

    artifacts_section = _format_artifacts_md(artifacts, parent_artifacts)

    actions_lines = []
    for act in next_actions:
        extras = []
        if act.artifact_required:
            extras.append(f"wymagany artefakt: `{act.artifact_required}`")
        if act.pr_required and not item.pr_url:
            extras.append("wymagany Pull Request: `--pr <URL>` lub `--create-pr`")
        extra = f" *({'; '.join(extras)})*" if extras else ""
        actions_lines.append(f"- **{act.label}** (`{act.id}`): `{act.command}`{extra}")
    actions_section = "\n".join(actions_lines) if actions_lines else "_Brak dostępnych akcji._"

    template = (task_def.prompt_template if task_def and task_def.prompt_template else DEFAULT_PROMPT_TEMPLATE)

    format_vars = {
        "slug": item.slug,
        "title": item.title,
        "task_type": task_type,
        "type": item.type or "task",
        "iteration": item.iteration,
        "key": item.key or "-",
        "tracker": item.tracker or "-",
        "state": item.state,
        "description": description,
        "gherkin": gherkin,
        "project": project.name if project else "-",
        "pr_url": item.pr_url or "-",
        "parent_section": parent_section,
        "flow_section": flow_section,
        "env_section": env_section,
        "artifacts_section": artifacts_section,
        "actions_section": actions_section,
        "artifact_required": (task_def.artifact_required if task_def and task_def.artifact_required else ""),
    }

    try:
        prompt_text = template.format(**format_vars)
    except KeyError:
        # Fallback if a custom template contains unknown placeholders
        prompt_text = DEFAULT_PROMPT_TEMPLATE.format(**format_vars)

    return {
        "slug": item.slug,
        "task_type": task_type,
        "project": project.name if project else None,
        "flow_id": primary_flow.id if primary_flow else None,
        "pr_url": item.pr_url,
        "pr_required": needs_pr,
        "prompt": prompt_text.strip() + "\n",
        "artifacts": [a.model_dump(mode="json") for a in artifacts],
        "parent_artifacts": [a.model_dump(mode="json") for a in parent_artifacts],
        "next_actions": [a.model_dump(mode="json") for a in next_actions],
    }


def create_pr_for_work_item(
    slug: str,
    storage: Storage,
    *,
    title: Optional[str] = None,
    body: Optional[str] = None,
    draft: bool = False,
) -> Dict[str, Any]:
    """Pushes the item's worktree branch (if needed), creates or reuses its GitHub PR, and saves pr_url on the item."""
    item = storage.load_item(slug)
    if not item:
        raise KeyError(f"Work item '{slug}' nie istnieje w {storage.root}.")

    had_pr = bool(item.pr_url)
    pr_url = resolve_or_create_pr(
        item,
        storage,
        create_pr=True,
        draft=draft,
        title=title,
        body=body,
    )
    if not pr_url:
        raise RuntimeError(f"Nie udało się ustalić ani utworzyć Pull Requesta dla '{slug}'.")

    if item.pr_url != pr_url:
        item.pr_url = pr_url
        item.updated_at = utc_now_iso()
        storage.save_item(item)

    ws = storage.get_workspace(slug)
    return {
        "slug": slug,
        "pr_url": pr_url,
        "reused": had_pr,
        "branch": ws.branch if ws else None,
        "base_branch": ws.base_branch if ws else None,
    }


def _run_git(repo_path: Path, args: List[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_path), *args],
        capture_output=True,
        text=True,
        check=True,
    )


def prepare_worktree(
    slug: str,
    storage: Storage,
    *,
    repo_path: Optional[Path | str] = None,
    worktree_dir: Optional[Path | str] = None,
    base_branch: Optional[str] = None,
    branch: Optional[str] = None,
    fetch_tracker: bool = False,
) -> Dict[str, Any]:
    """Optionally creates/reuses an isolated git worktree for a work item and returns its prompt."""
    item = storage.load_item(slug)
    if not item:
        raise KeyError(f"Work item '{slug}' nie istnieje w {storage.root}.")

    project = storage.find_project_for_item(item)

    resolved_repo_str = str(repo_path) if repo_path else (project.repo_path if project else None)
    if not resolved_repo_str:
        raise ValueError(
            "Brak ścieżki repozytorium git. Podaj --repo <ścieżka> albo skonfiguruj projekt przez "
            "'twerk project add <nazwa> --repo <ścieżka>'."
        )
    resolved_repo = Path(resolved_repo_str).resolve()
    if not resolved_repo.exists():
        raise FileNotFoundError(f"Katalog repozytorium git nie istnieje: {resolved_repo}")

    resolved_base = base_branch or (project.base_branch if project else "main")
    wt_root = Path(
        str(worktree_dir) if worktree_dir else (project.default_worktree_dir if project else "/tmp/twerk-worktrees")
    ).resolve()
    wt_root.mkdir(parents=True, exist_ok=True)

    existing_ws = storage.get_workspace(slug)
    if existing_ws and Path(existing_ws.worktree_path).exists():
        prompt_payload = build_work_prompt(slug, storage, fetch_tracker=fetch_tracker)
        return {
            "slug": slug,
            "reused": True,
            "worktree_path": existing_ws.worktree_path,
            "branch": existing_ws.branch,
            "repo_path": existing_ws.repo_path,
            "base_branch": existing_ws.base_branch,
            **{k: v for k, v in prompt_payload.items() if k != "slug"},
        }

    branch_tpl = project.branch_template if project else "twerk/{type}/{slug}"
    item_type_clean = (item.type or "task").lower().replace(" ", "-")
    resolved_branch = branch or branch_tpl.format(type=item_type_clean, slug=slug)
    wt_path = (wt_root / slug).resolve()

    # Check if branch already exists in git repo
    branch_check = subprocess.run(
        ["git", "-C", str(resolved_repo), "rev-parse", "--verify", f"refs/heads/{resolved_branch}"],
        capture_output=True,
        text=True,
    )

    try:
        if branch_check.returncode == 0:
            _run_git(resolved_repo, ["worktree", "add", str(wt_path), resolved_branch])
        else:
            # Verify base branch exists, fallback to HEAD if not
            base_check = subprocess.run(
                ["git", "-C", str(resolved_repo), "rev-parse", "--verify", resolved_base],
                capture_output=True,
                text=True,
            )
            start_ref = resolved_base if base_check.returncode == 0 else "HEAD"
            _run_git(resolved_repo, ["worktree", "add", "-b", resolved_branch, str(wt_path), start_ref])
    except subprocess.CalledProcessError as e:
        err = (e.stderr or e.stdout or str(e)).strip()
        raise RuntimeError(f"Nie udało się utworzyć git worktree w {wt_path}: {err}") from e

    session = WorktreeSession(
        slug=slug,
        project=project.name if project else None,
        repo_path=str(resolved_repo),
        worktree_path=str(wt_path),
        branch=resolved_branch,
        base_branch=resolved_base,
        created_at=utc_now_iso(),
    )
    storage.save_workspace(session)

    prompt_payload = build_work_prompt(slug, storage, fetch_tracker=fetch_tracker)
    return {
        "slug": slug,
        "reused": False,
        "worktree_path": str(wt_path),
        "branch": resolved_branch,
        "repo_path": str(resolved_repo),
        "base_branch": resolved_base,
        **{k: v for k, v in prompt_payload.items() if k != "slug"},
    }


def cleanup_worktree(
    slug: str,
    storage: Storage,
    *,
    force: bool = False,
    delete_branch: bool = False,
) -> Dict[str, Any]:
    """Removes a tracked git worktree session cleanly."""
    ws = storage.get_workspace(slug)
    if not ws:
        raise KeyError(f"Brak aktywnej sesji worktree dla '{slug}' w {storage.workspaces_path}.")

    repo_path = Path(ws.repo_path)
    wt_path = Path(ws.worktree_path)
    removed_dir = False

    if wt_path.exists() and repo_path.exists():
        args = ["worktree", "remove"]
        if force:
            args.append("--force")
        args.append(str(wt_path))
        try:
            _run_git(repo_path, args)
            removed_dir = True
        except subprocess.CalledProcessError as e:
            err = (e.stderr or e.stdout or str(e)).strip()
            raise RuntimeError(f"Nie udało się usunąć git worktree {wt_path}: {err}") from e
    elif repo_path.exists():
        # Prune stale git worktree metadata if directory was already deleted
        subprocess.run(["git", "-C", str(repo_path), "worktree", "prune"], capture_output=True, text=True)

    branch_deleted = False
    if delete_branch and repo_path.exists():
        flag = "-D" if force else "-d"
        res = subprocess.run(
            ["git", "-C", str(repo_path), "branch", flag, ws.branch],
            capture_output=True,
            text=True,
        )
        branch_deleted = res.returncode == 0

    storage.remove_workspace(slug)
    return {
        "slug": slug,
        "worktree_path": ws.worktree_path,
        "branch": ws.branch,
        "removed_worktree": removed_dir,
        "deleted_branch": branch_deleted,
    }
