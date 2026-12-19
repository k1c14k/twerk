import json
import subprocess
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from twerk.cli import app
from twerk.storage import Storage

runner = CliRunner()

GOMUD_FLOWDEF = Path("/home/marek/herdr-workspace/gomud/flowdef.yaml")


def _init_git_repo_with_bare_origin(tmp_path: Path, base_branch: str = "develop") -> tuple[Path, Path]:
    bare_origin = tmp_path / "origin.git"
    repo_dir = tmp_path / "gomud"
    subprocess.run(["git", "init", "--bare", str(bare_origin)], check=True, capture_output=True)
    subprocess.run(["git", "init", "-b", base_branch, str(repo_dir)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Test User"], check=True)
    (repo_dir / "README.md").write_text("# GoMud\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", "Initial commit"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "remote", "add", "origin", str(bare_origin)], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "push", "-u", "origin", base_branch], check=True, capture_output=True)
    return repo_dir, bare_origin


def _setup_gomud_project(tmp_path: Path, repo_dir: Path | None = None) -> Path:
    twerk_dir = tmp_path / "twerked"
    runner.invoke(
        app,
        ["tracker", "add", "gomud", "--type", "github", "--project", "k1c14k/gomud", "--dir", str(twerk_dir)],
    )
    proj_cmd = [
        "project",
        "add",
        "GOMUD",
        "--tracker",
        "gomud",
        "--flowdef",
        str(GOMUD_FLOWDEF),
        "--base-branch",
        "develop",
        "--worktree-dir",
        str(tmp_path / "worktrees"),
        "--dir",
        str(twerk_dir),
    ]
    if repo_dir is not None:
        proj_cmd.extend(["--repo", str(repo_dir)])
    res = runner.invoke(app, proj_cmd)
    assert res.exit_code == 0, res.output
    return twerk_dir


@patch("twerk.actions.find_github_pr_for_branch", return_value=None)
def test_pr_guard_blocks_done_without_pr_and_allows_notabug_or_skip(mock_find_pr, tmp_path: Path):
    twerk_dir = _setup_gomud_project(tmp_path)

    runner.invoke(
        app,
        [
            "item",
            "add",
            "bug-gomud-6",
            "--project",
            "GOMUD",
            "--key",
            "#6",
            "--type",
            "bug",
            "--state",
            "in_progress",
            "--dir",
            str(twerk_dir),
            "Parser error handling",
        ],
    )

    # 1. `work prompt` includes PR instructions and `pr_required: True`
    res_prompt = runner.invoke(app, ["work", "prompt", "bug-gomud-6", "--json", "--dir", str(twerk_dir)])
    assert res_prompt.exit_code == 0, res_prompt.output
    prompt_data = json.loads(res_prompt.output)
    assert prompt_data["pr_required"] is True
    assert "Pull Request" in prompt_data["prompt"]
    assert "twerk work pr bug-gomud-6" in prompt_data["prompt"]
    complete_act = next(a for a in prompt_data["next_actions"] if a["id"] == "complete")
    assert complete_act["pr_required"] is True
    assert "--pr" in complete_act["command"]

    # 2. Transition to done WITHOUT PR is blocked (both `item transition` and `item act complete`)
    res_block = runner.invoke(app, ["item", "transition", "bug-gomud-6", "done", "--dir", str(twerk_dir)])
    assert res_block.exit_code == 1
    assert "wymaga otwartego Pull Requesta" in res_block.output
    assert Storage(twerk_dir).load_item("bug-gomud-6").state == "in_progress"

    res_act_block = runner.invoke(app, ["item", "act", "bug-gomud-6", "complete", "--dir", str(twerk_dir)])
    assert res_act_block.exit_code == 1
    assert "wymaga otwartego Pull Requesta" in res_act_block.output

    # 3. Invalid --pr URL is rejected
    res_bad_url = runner.invoke(
        app,
        ["item", "transition", "bug-gomud-6", "done", "--pr", "not-a-url", "--dir", str(twerk_dir)],
    )
    assert res_bad_url.exit_code == 1
    assert "Nieprawidłowy adres URL Pull Requesta" in res_bad_url.output

    # 4. `notabug` on a BugTask does NOT require a PR
    runner.invoke(
        app,
        [
            "item",
            "add",
            "bug-gomud-77",
            "--project",
            "GOMUD",
            "--key",
            "#77",
            "--type",
            "bug",
            "--state",
            "in_progress",
            "--dir",
            str(twerk_dir),
            "False positive",
        ],
    )
    res_notabug = runner.invoke(
        app,
        ["item", "act", "bug-gomud-77", "notabug", "--reason", "Works as designed", "--dir", str(twerk_dir)],
    )
    assert res_notabug.exit_code == 0, res_notabug.output
    assert Storage(twerk_dir).load_item("bug-gomud-77").state == "done"

    # 5. `--skip-pr-check` allows bypassing the guard explicitly
    res_skip = runner.invoke(
        app,
        ["item", "transition", "bug-gomud-6", "done", "--skip-pr-check", "--dir", str(twerk_dir)],
    )
    assert res_skip.exit_code == 0, res_skip.output
    assert Storage(twerk_dir).load_item("bug-gomud-6").state == "done"


@patch("twerk.actions.create_github_pr")
@patch("twerk.actions.find_github_pr_for_branch")
def test_work_pr_auto_detection_and_create_pr_flow(mock_find_pr, mock_create_pr, tmp_path: Path):
    repo_dir, bare_origin = _init_git_repo_with_bare_origin(tmp_path, base_branch="develop")
    twerk_dir = _setup_gomud_project(tmp_path, repo_dir=repo_dir)

    runner.invoke(
        app,
        [
            "item",
            "add",
            "bug-gomud-6",
            "--project",
            "GOMUD",
            "--key",
            "#6",
            "--type",
            "bug",
            "--state",
            "in_progress",
            "--dir",
            str(twerk_dir),
            "Parser error handling",
        ],
    )
    res_prep = runner.invoke(app, ["work", "prepare", "bug-gomud-6", "--json", "--dir", str(twerk_dir)])
    assert res_prep.exit_code == 0, res_prep.output
    wt_path = Path(json.loads(res_prep.output)["worktree_path"])

    # Without commits ahead of develop, `work pr` refuses to push an empty branch
    mock_find_pr.return_value = None
    res_empty = runner.invoke(app, ["work", "pr", "bug-gomud-6", "--dir", str(twerk_dir)])
    assert res_empty.exit_code == 1
    assert "nie ma żadnych nowych commitów" in res_empty.output

    # Add a commit in the worktree
    (wt_path / "parser.go").write_text("package parser\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(wt_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(wt_path), "commit", "-m", "Fix parser panic"], check=True, capture_output=True)

    # `twerk work pr bug-gomud-6 --json` pushes branch to bare origin, creates PR, and stores pr_url
    mock_create_pr.return_value = (
        True,
        "https://github.com/k1c14k/gomud/pull/42",
        "Utworzono Pull Request",
    )
    res_pr = runner.invoke(app, ["work", "pr", "bug-gomud-6", "--json", "--dir", str(twerk_dir)])
    assert res_pr.exit_code == 0, res_pr.output
    pr_payload = json.loads(res_pr.output)
    assert pr_payload["pr_url"] == "https://github.com/k1c14k/gomud/pull/42"
    assert pr_payload["branch"] == "twerk/bug/bug-gomud-6"
    assert pr_payload["base_branch"] == "develop"

    # Verify branch was actually pushed to origin
    ls_remote = subprocess.run(
        ["git", "-C", str(bare_origin), "branch", "--list", "twerk/bug/bug-gomud-6"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "twerk/bug/bug-gomud-6" in ls_remote.stdout

    # Now `twerk item transition bug-gomud-6 done` succeeds without repeating --pr and propagates PR to ReviewTask
    res_done = runner.invoke(
        app,
        ["item", "transition", "bug-gomud-6", "done", "--json", "--dir", str(twerk_dir)],
    )
    assert res_done.exit_code == 0, res_done.output
    done_data = json.loads(res_done.output)
    assert done_data["pr_url"] == "https://github.com/k1c14k/gomud/pull/42"
    review = done_data["created_items"][0]
    assert review["slug"] == "review-bug-gomud-6"
    assert review["pr_url"] == "https://github.com/k1c14k/gomud/pull/42"
    assert "https://github.com/k1c14k/gomud/pull/42" in review["description"]

    # ReviewTask prompt includes the PR URL & `gh pr view`/`gh pr diff` instructions
    res_rev_prompt = runner.invoke(
        app, ["work", "prompt", "review-bug-gomud-6", "--json", "--dir", str(twerk_dir)]
    )
    assert res_rev_prompt.exit_code == 0, res_rev_prompt.output
    rev_prompt = json.loads(res_rev_prompt.output)
    assert rev_prompt["pr_url"] == "https://github.com/k1c14k/gomud/pull/42"
    assert rev_prompt["pr_required"] is False
    assert "https://github.com/k1c14k/gomud/pull/42" in rev_prompt["prompt"]


@patch("twerk.actions.find_github_pr_for_branch")
def test_pr_auto_detected_from_github_for_worktree_branch(mock_find_pr, tmp_path: Path):
    repo_dir, _ = _init_git_repo_with_bare_origin(tmp_path, base_branch="develop")
    twerk_dir = _setup_gomud_project(tmp_path, repo_dir=repo_dir)

    runner.invoke(
        app,
        [
            "item",
            "add",
            "code-gomud-29",
            "--project",
            "GOMUD",
            "--key",
            "#29",
            "--type",
            "code",
            "--state",
            "in_progress",
            "--dir",
            str(twerk_dir),
            "Clean Assembly types",
        ],
    )
    runner.invoke(app, ["work", "prepare", "code-gomud-29", "--dir", str(twerk_dir)])

    # Agent manually pushed and ran `gh pr create`; `twerk` auto-detects the open PR on `done`
    mock_find_pr.return_value = {
        "number": 55,
        "url": "https://github.com/k1c14k/gomud/pull/55",
        "state": "OPEN",
    }
    res_done = runner.invoke(
        app,
        ["item", "transition", "code-gomud-29", "done", "--json", "--dir", str(twerk_dir)],
    )
    assert res_done.exit_code == 0, res_done.output
    payload = json.loads(res_done.output)
    assert payload["pr_url"] == "https://github.com/k1c14k/gomud/pull/55"
    assert payload["created_items"][0]["pr_url"] == "https://github.com/k1c14k/gomud/pull/55"
