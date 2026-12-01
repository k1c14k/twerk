import json
import subprocess
from pathlib import Path
from typer.testing import CliRunner

from twerk.cli import app
from twerk.flow_models import FlowInstance, FlowTaskRef
from twerk.models import WorkItemDetail
from twerk.storage import Storage

runner = CliRunner()
KGD_FLOWDEF = Path("/home/marek/herdr-workspace/kgd/flowdef.yaml")


def _init_temp_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True, capture_output=True)
    (repo_dir / "README.md").write_text("# Temp repo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)


def test_project_config_and_work_prompt(tmp_path: Path):
    twerk_dir = tmp_path / "twerked"
    repo_dir = tmp_path / "fake-kgd-repo"
    _init_temp_git_repo(repo_dir)

    # Register project with flowdef & env instructions
    res_proj = runner.invoke(
        app,
        [
            "project",
            "add",
            "KGD",
            "--repo",
            str(repo_dir),
            "--tracker",
            "atlfin",
            "--flowdef",
            str(KGD_FLOWDEF),
            "--env-instructions",
            "Uruchom testy: docker compose -f docker-compose.test.yml up",
            "--dir",
            str(twerk_dir),
        ],
    )
    assert res_proj.exit_code == 0, res_proj.output

    # Verify project list & show
    res_list = runner.invoke(app, ["project", "list", "--json", "--dir", str(twerk_dir)])
    assert res_list.exit_code == 0
    assert json.loads(res_list.output)["projects"][0]["name"] == "KGD"

    storage = Storage(twerk_dir)
    bug = WorkItemDetail(
        slug="bug-037-kgd-180",
        title="BUG-037: HTTP 500 on EUR opening balance",
        tracker="atlfin",
        key="KGD-180",
        type="bug",
        state="to_do",
        description="Szczegóły błędu 500 dla EUR",
    )
    storage.save_item(bug)

    flow = FlowInstance(
        id="kgd-15",
        flow_def="KGDStoryFlow",
        project="KGD",
        title="US-4.1: FIFO",
        props={"gherkin": "Scenario: FIFO 100 EUR\n  Given konto EUR"},
        tasks=[FlowTaskRef(role="bug", type="BugTask", slug="bug-037-kgd-180", key="KGD-180", status="to_do")],
    )
    storage.save_flow_instance(flow)

    # Generate prompt
    res_prompt = runner.invoke(
        app,
        ["work", "prompt", "bug-037-kgd-180", "--json", "--dir", str(twerk_dir)],
    )
    assert res_prompt.exit_code == 0, res_prompt.output
    data = json.loads(res_prompt.output)
    assert data["task_type"] == "BugTask"
    assert data["project"] == "KGD"
    assert data["flow_id"] == "kgd-15"
    assert "Naprawa błędu:" in data["prompt"]
    assert "Scenario: FIFO 100 EUR" in data["prompt"]
    assert "docker-compose.test.yml" in data["prompt"]
    assert "fix_log.md" in data["prompt"]
    assert f"--dir {twerk_dir.resolve()}" in data["prompt"]
    assert all(f"--dir {twerk_dir.resolve()}" in a["command"] for a in data["next_actions"])


def test_work_prepare_and_cleanup_git_worktree(tmp_path: Path):
    twerk_dir = tmp_path / "twerked"
    repo_dir = tmp_path / "repo"
    wt_dir = tmp_path / "worktrees"
    _init_temp_git_repo(repo_dir)

    runner.invoke(
        app,
        [
            "project",
            "add",
            "KGD",
            "--repo",
            str(repo_dir),
            "--worktree-dir",
            str(wt_dir),
            "--flowdef",
            str(KGD_FLOWDEF),
            "--dir",
            str(twerk_dir),
        ],
    )

    storage = Storage(twerk_dir)
    storage.save_item(
        WorkItemDetail(
            slug="bug-kgd-180",
            title="Fix EUR 500",
            tracker="atlfin",
            key="KGD-180",
            type="bug",
            state="to_do",
        )
    )

    # 1. Prepare worktree
    res_prep = runner.invoke(
        app,
        ["work", "prepare", "bug-kgd-180", "--json", "--dir", str(twerk_dir)],
    )
    assert res_prep.exit_code == 0, res_prep.output
    prep = json.loads(res_prep.output)
    assert prep["reused"] is False
    assert prep["branch"] == "twerk/bug/bug-kgd-180"
    assert Path(prep["worktree_path"]).exists()
    assert (Path(prep["worktree_path"]) / "README.md").exists()
    assert "prompt" in prep

    # 2. Second prepare reuses existing worktree idempotently
    res_prep2 = runner.invoke(
        app,
        ["work", "prepare", "bug-kgd-180", "--json", "--dir", str(twerk_dir)],
    )
    assert res_prep2.exit_code == 0
    assert json.loads(res_prep2.output)["reused"] is True

    # 3. List active worktrees
    res_ws_list = runner.invoke(app, ["work", "list", "--json", "--dir", str(twerk_dir)])
    assert res_ws_list.exit_code == 0
    assert len(json.loads(res_ws_list.output)["workspaces"]) == 1

    # 4. Cleanup worktree + delete branch
    res_clean = runner.invoke(
        app,
        ["work", "cleanup", "bug-kgd-180", "--delete-branch", "--json", "--dir", str(twerk_dir)],
    )
    assert res_clean.exit_code == 0, res_clean.output
    clean = json.loads(res_clean.output)
    assert clean["removed_worktree"] is True
    assert clean["deleted_branch"] is True
    assert not Path(prep["worktree_path"]).exists()
