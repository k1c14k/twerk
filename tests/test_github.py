import json
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from twerk.cli import app
from twerk.github import (
    extract_github_issue_info,
    parse_github_issue_ref,
    parse_github_milestone_ref,
    resolve_github_repo,
)
from twerk.storage import Storage

runner = CliRunner()

KGD_FLOWDEF = Path("/home/marek/herdr-workspace/kgd/flowdef.yaml")

GOMUD_FLOWDEF_YAML = """
flows:
  GoMudMilestoneFlow:
    project: GOMUD
    props:
      milestone: GitHubMilestone
      milestoneStatus: str
      url: str
      description: str
    subflows:
      issues: GoMudIssueFlow
    logicalStatus:
      to_do: "all(issues).status == 'to_do'"
      done: "all(issues).status == 'done'"
      in_progress: "otherwise"

  GoMudIssueFlow:
    project: GOMUD
    props:
      issue: GitHubIssue
      issueStatus: str
      url: str
      labels: str
      milestone: str
      description: str
    tasks:
      code: GoMudCodeTask
      bug: GoMudBugTask
      review: GoMudReviewTask
    logicalStatus:
      blocked: "exist(tasks).status == 'blocked'"
      done: "all(tasks).status == 'done'"
      in_progress: "exist(tasks).status == 'in_progress' or (exist(tasks).status == 'done' and exist(tasks).status == 'to_do')"
      to_do: "otherwise"

tasks:
  GoMudCodeTask:
    props:
      issue: GitHubIssue
      description: str
    artifactRequired: testing_log.md
    trackerStateMap:
      to_do: open
      in_progress: open
      done: closed
      blocked: open
    rules:
      done: "GoMudReviewTask(this, pr)"
    promptTemplate: |
      # GoMud Code: {title}
      {description}
      {env_section}
      {actions_section}

  GoMudReviewTask:
    props:
      code: GoMudCodeTask
    artifactRequired: review_log.md
    trackerStateMap:
      in_progress: open
      done: closed
    rules:
      accept: "code.issue.status = 'done'"
      reject: "code.status = 'to_do'"
    promptTemplate: |
      # GoMud Review: {title}
      {actions_section}

  GoMudBugTask:
    inherits: GoMudCodeTask
    artifactRequired: fix_log.md
    trackerStateMap:
      to_do: open
      in_progress: open
      done: closed
      blocked: open
    rules:
      notabug: "issue.status = 'closed:not_planned'"
    promptTemplate: |
      # GoMud Bug: {title}
      {description}
      {env_section}
      {actions_section}
"""

MOCK_GH_ISSUE_6 = {
    "number": 6,
    "title": "Parser error handling",
    "body": "Currently parser calls `panic` every time it fails. It should fail gracefully.",
    "state": "OPEN",
    "stateReason": None,
    "labels": [{"name": "bug"}, {"name": "compiler"}, {"name": "not ready"}],
    "milestone": {
        "number": 3,
        "title": "3 - Barely close enough",
        "state": "open",
        "description": "Rewrite parser",
        "html_url": "https://github.com/k1c14k/gomud/milestone/3",
    },
    "url": "https://github.com/k1c14k/gomud/issues/6",
}

MOCK_GH_ISSUE_20 = {
    "number": 20,
    "title": "Remove package declaration",
    "body": "VM doesn't use package declaration.",
    "state": "CLOSED",
    "stateReason": "COMPLETED",
    "labels": [{"name": "improvement"}, {"name": "compiler"}],
    "milestone": {
        "number": 3,
        "title": "3 - Barely close enough",
        "state": "open",
        "description": "Rewrite parser",
        "html_url": "https://github.com/k1c14k/gomud/milestone/3",
    },
    "url": "https://github.com/k1c14k/gomud/issues/20",
}

MOCK_GH_MILESTONE_3 = {
    "number": 3,
    "title": "3 - Barely close enough",
    "state": "open",
    "description": "Rewrite parser",
    "html_url": "https://github.com/k1c14k/gomud/milestone/3",
}


def test_github_ref_parsing_and_info_extraction():
    assert parse_github_issue_ref("#6", "k1c14k/gomud") == ("k1c14k/gomud", 6)
    assert parse_github_issue_ref("6", "k1c14k/gomud") == ("k1c14k/gomud", 6)
    assert parse_github_issue_ref("GOMUD-30", "k1c14k/gomud") == ("k1c14k/gomud", 30)
    assert parse_github_issue_ref("k1c14k/gomud#42") == ("k1c14k/gomud", 42)
    assert parse_github_issue_ref("https://github.com/k1c14k/gomud/issues/14") == ("k1c14k/gomud", 14)

    assert parse_github_milestone_ref("milestone:3") == "3"
    assert parse_github_milestone_ref("M3") == "3"
    assert parse_github_milestone_ref("m-4") == "4"
    assert parse_github_milestone_ref("https://github.com/k1c14k/gomud/milestone/3") == "3"
    assert parse_github_milestone_ref("#6") is None

    assert resolve_github_repo(project="k1c14k/gomud") == "k1c14k/gomud"
    assert resolve_github_repo(url="https://github.com/k1c14k/gomud") == "k1c14k/gomud"
    assert resolve_github_repo(key="owner/repo#9") == "owner/repo"

    info6 = extract_github_issue_info(MOCK_GH_ISSUE_6)
    assert info6["key"] == "#6"
    assert info6["type"] == "bug"
    assert info6["state"] == "open"
    assert "compiler" in info6["labels"]

    info20 = extract_github_issue_info(MOCK_GH_ISSUE_20)
    assert info20["key"] == "#20"
    assert info20["type"] == "code"
    assert info20["state"] == "closed"


@patch("twerk.cli.fetch_github_issue", return_value=MOCK_GH_ISSUE_6)
@patch("twerk.actions.add_github_issue_comment", return_value=(True, "Comment OK"))
@patch("twerk.actions.update_github_issue_state", return_value=(True, "Closed #6"))
def test_github_tracker_ensure_multiproject_prompt_and_sync(
    mock_update, mock_comment, mock_fetch, tmp_path: Path
):
    twerk_dir = tmp_path / "twerked"
    gomud_flowdef = tmp_path / "gomud_flowdef.yaml"
    gomud_flowdef.write_text(GOMUD_FLOWDEF_YAML, encoding="utf-8")

    # 1. Configure GitHub tracker (auto-derives URL from owner/repo)
    res_tr = runner.invoke(
        app,
        [
            "tracker",
            "add",
            "gomud",
            "--type",
            "github",
            "--project",
            "k1c14k/gomud",
            "--dir",
            str(twerk_dir),
        ],
    )
    assert res_tr.exit_code == 0, res_tr.output
    storage = Storage(twerk_dir)
    tr_cfg = storage.get_tracker("gomud")
    assert tr_cfg is not None
    assert tr_cfg.type == "github"
    assert tr_cfg.url == "https://github.com/k1c14k/gomud"

    # 2. Register both KGD and GOMUD projects/flowdefs in the same workspace
    storage.register_flow_file(KGD_FLOWDEF)
    res_proj = runner.invoke(
        app,
        [
            "project",
            "add",
            "GOMUD",
            "--tracker",
            "gomud",
            "--flowdef",
            str(gomud_flowdef),
            "--base-branch",
            "develop",
            "--env-instructions",
            "Uruchom testy: go test ./...",
            "--dir",
            str(twerk_dir),
        ],
    )
    assert res_proj.exit_code == 0, res_proj.output

    # 3. Ensure item by numeric key '6' -> fetches from GitHub, creates bug-gomud-6 with key '#6'
    res_ens = runner.invoke(
        app,
        [
            "item",
            "ensure",
            "--key",
            "6",
            "--tracker",
            "gomud",
            "--json",
            "--dir",
            str(twerk_dir),
        ],
    )
    assert res_ens.exit_code == 0, res_ens.output
    ens = json.loads(res_ens.output)
    assert ens["created"] is True
    assert ens["slug"] == "bug-gomud-6"
    assert ens["key"] == "#6"
    assert ens["type"] == "bug"
    assert ens["title"] == "Parser error handling"

    # Re-ensuring with '#6' or '6' is idempotent
    res_ens2 = runner.invoke(
        app,
        ["item", "ensure", "--key", "#6", "--tracker", "gomud", "--json", "--dir", str(twerk_dir)],
    )
    assert res_ens2.exit_code == 0
    assert json.loads(res_ens2.output)["created"] is False

    # 4. Prompt uses GoMudBugTask (not KGD's BugTask) even without a FlowInstance
    res_prompt = runner.invoke(
        app,
        ["work", "prompt", "bug-gomud-6", "--json", "--dir", str(twerk_dir)],
    )
    assert res_prompt.exit_code == 0, res_prompt.output
    p_data = json.loads(res_prompt.output)
    assert p_data["task_type"] == "GoMudBugTask"
    assert p_data["project"] == "GOMUD"
    assert "# GoMud Bug: Parser error handling" in p_data["prompt"]
    assert "go test ./..." in p_data["prompt"]

    # 5. Transition to in_progress -> done with --sync-tracker calls GitHub CLI helpers & spawns GoMudReviewTask
    runner.invoke(app, ["item", "transition", "bug-gomud-6", "in_progress", "--dir", str(twerk_dir)])
    fix_log = tmp_path / "fix_log.md"
    fix_log.write_text("# Fixed parser panic", encoding="utf-8")
    res_done = runner.invoke(
        app,
        [
            "item",
            "transition",
            "bug-gomud-6",
            "done",
            str(fix_log),
            "--pr",
            "https://github.com/k1c14k/gomud/pull/6",
            "--sync-tracker",
            "--json",
            "--dir",
            str(twerk_dir),
        ],
    )
    assert res_done.exit_code == 0, res_done.output
    done_data = json.loads(res_done.output)
    assert done_data["pr_url"] == "https://github.com/k1c14k/gomud/pull/6"
    assert done_data["tracker_sync"]["synced"] is True
    assert done_data["tracker_sync"]["tracker_state"] == "closed"
    mock_update.assert_called_once_with(key="#6", target_state="closed", repo="k1c14k/gomud")
    mock_comment.assert_called_once()
    assert "fix_log.md" in mock_comment.call_args.kwargs["text"]
    assert "https://github.com/k1c14k/gomud/pull/6" in mock_comment.call_args.kwargs["text"]

    assert len(done_data["created_items"]) == 1
    assert done_data["created_items"][0]["slug"] == "review-bug-gomud-6"
    assert done_data["created_items"][0]["pr_url"] == "https://github.com/k1c14k/gomud/pull/6"


@patch("twerk.flow_sync.fetch_github_sub_issues", return_value=[])
@patch("twerk.flow_sync.fetch_github_milestone_issues", return_value=[MOCK_GH_ISSUE_6, MOCK_GH_ISSUE_20])
@patch("twerk.flow_sync.fetch_github_milestone", return_value=MOCK_GH_MILESTONE_3)
def test_github_flow_sync_milestone_and_status_propagation(
    mock_ms, mock_ms_issues, mock_sub, tmp_path: Path
):
    twerk_dir = tmp_path / "twerked"
    gomud_flowdef = tmp_path / "gomud_flowdef.yaml"
    gomud_flowdef.write_text(GOMUD_FLOWDEF_YAML, encoding="utf-8")

    runner.invoke(
        app,
        ["tracker", "add", "gomud", "--type", "github", "--project", "k1c14k/gomud", "--dir", str(twerk_dir)],
    )
    runner.invoke(
        app,
        ["project", "add", "GOMUD", "--tracker", "gomud", "--flowdef", str(gomud_flowdef), "--dir", str(twerk_dir)],
    )

    # Sync milestone:3 -> creates gomud-m3 with subflows gomud-6 (to_do) & gomud-20 (done)
    res_sync = runner.invoke(
        app,
        ["flow", "sync", "GOMUD", "milestone:3", "--json", "--dir", str(twerk_dir)],
    )
    assert res_sync.exit_code == 0, res_sync.output
    payload = json.loads(res_sync.output)
    assert payload["flow"]["id"] == "gomud-m3"
    assert payload["flow"]["flow_def"] == "GoMudMilestoneFlow"
    assert payload["flow"]["logical_status"] == "in_progress"
    assert set(payload["flow"]["subflows"]) == {"gomud-6", "gomud-20"}

    storage = Storage(twerk_dir)
    f6 = storage.load_flow_instance("gomud-6")
    f20 = storage.load_flow_instance("gomud-20")
    assert f6 is not None and f6.logical_status == "to_do"
    assert f20 is not None and f20.logical_status == "done"
    assert f6.tasks[0].type == "GoMudBugTask"
    assert f20.tasks[0].type == "GoMudCodeTask"

    # Complete bug-gomud-6 -> spawns review-bug-gomud-6 -> gomud-6 stays in_progress
    runner.invoke(app, ["item", "transition", "bug-gomud-6", "in_progress", "--dir", str(twerk_dir)])
    res_fix_done = runner.invoke(
        app,
        [
            "item",
            "transition",
            "bug-gomud-6",
            "done",
            "--pr",
            "https://github.com/k1c14k/gomud/pull/6",
            "--dir",
            str(twerk_dir),
        ],
    )
    assert res_fix_done.exit_code == 0, res_fix_done.output
    f6_after_fix = storage.load_flow_instance("gomud-6")
    assert f6_after_fix is not None and f6_after_fix.logical_status == "in_progress"
    assert any(t.slug == "review-bug-gomud-6" and t.type == "GoMudReviewTask" for t in f6_after_fix.tasks)

    # Accept review-bug-gomud-6 -> gomud-6 becomes done -> propagates to gomud-m3 becoming done!
    runner.invoke(app, ["item", "act", "review-bug-gomud-6", "start", "--dir", str(twerk_dir)])
    runner.invoke(app, ["item", "act", "review-bug-gomud-6", "accept", "--dir", str(twerk_dir)])

    f6_done = storage.load_flow_instance("gomud-6")
    ms_done = storage.load_flow_instance("gomud-m3")
    assert f6_done is not None and f6_done.logical_status == "done"
    assert ms_done is not None and ms_done.logical_status == "done"


@patch("twerk.flow_sync.fetch_github_sub_issues", return_value=[])
@patch("twerk.flow_sync.fetch_github_issue", return_value=MOCK_GH_ISSUE_6)
def test_github_flow_sync_single_issue_links_milestone(mock_issue, mock_sub, tmp_path: Path):
    twerk_dir = tmp_path / "twerked"
    gomud_flowdef = tmp_path / "gomud_flowdef.yaml"
    gomud_flowdef.write_text(GOMUD_FLOWDEF_YAML, encoding="utf-8")

    runner.invoke(
        app,
        ["tracker", "add", "gomud", "--type", "github", "--project", "k1c14k/gomud", "--dir", str(twerk_dir)],
    )
    runner.invoke(
        app,
        ["project", "add", "GOMUD", "--tracker", "gomud", "--flowdef", str(gomud_flowdef), "--dir", str(twerk_dir)],
    )

    res = runner.invoke(app, ["flow", "sync", "GOMUD", "#6", "--dir", str(twerk_dir)])
    assert res.exit_code == 0, res.output
    assert "GoMudIssueFlow" in res.output
    assert "gomud-m3" in res.output
    assert "bug-gomud-6" in res.output
