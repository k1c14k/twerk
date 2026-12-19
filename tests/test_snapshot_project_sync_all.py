import json
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from twerk.cli import app
from twerk.models import WorktreeSession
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
    rules:
      done: "GoMudReviewTask(this, pr)"

  GoMudReviewTask:
    props:
      code: GoMudCodeTask
    artifactRequired: review_log.md
    rules:
      accept: "code.issue.status = 'done'"
      reject: "code.status = 'to_do'"

  GoMudBugTask:
    inherits: GoMudCodeTask
    artifactRequired: fix_log.md
    rules:
      notabug: "issue.status = 'closed:not_planned'"
"""

MOCK_GH_MILESTONE_3 = {
    "number": 3,
    "title": "3 - Barely close enough",
    "state": "open",
    "description": "Rewrite parser",
    "html_url": "https://github.com/k1c14k/gomud/milestone/3",
}

MOCK_GH_ISSUE_6_OPEN = {
    "number": 6,
    "title": "Parser error handling",
    "body": "Fail gracefully.",
    "state": "OPEN",
    "labels": [{"name": "bug"}],
    "milestone": MOCK_GH_MILESTONE_3,
    "url": "https://github.com/k1c14k/gomud/issues/6",
}

MOCK_GH_ISSUE_6_CLOSED = {
    **MOCK_GH_ISSUE_6_OPEN,
    "state": "CLOSED",
}

MOCK_GH_ISSUE_99_OPEN = {
    "number": 99,
    "title": "New standalone compiler fix",
    "body": "Fix edge case.",
    "state": "OPEN",
    "labels": [{"name": "enhancement"}],
    "milestone": MOCK_GH_MILESTONE_3,
    "url": "https://github.com/k1c14k/gomud/issues/99",
}

MOCK_YT_EPIC_14 = {
    "idReadable": "KGD-14",
    "summary": "EPIC-4: Moduł Walutowy",
    "description": "Epic walutowy",
    "customFields": [
        {"name": "Type", "value": {"name": "Epic"}},
        {"name": "State", "value": {"name": "Submitted"}},
    ],
}

MOCK_YT_STORY_15 = {
    "idReadable": "KGD-15",
    "summary": "US-4.1: Wycena FIFO",
    "description": "Opis\n```gherkin\nScenario: FIFO\n  Given 100 EUR\n```",
    "customFields": [
        {"name": "Type", "value": {"name": "Feature"}},
        {"name": "State", "value": {"name": "Submitted"}},
    ],
}

MOCK_YT_EPIC_LINKS = [
    {
        "direction": "OUTWARD",
        "linkType": {"name": "Subtask"},
        "issues": [MOCK_YT_STORY_15],
    }
]


def _setup_two_projects(tmp_path: Path) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    twerk_dir = tmp_path / "twerked"
    gomud_flowdef = tmp_path / "gomud_flowdef.yaml"
    gomud_flowdef.write_text(GOMUD_FLOWDEF_YAML, encoding="utf-8")

    runner.invoke(
        app,
        ["tracker", "add", "atlfin", "--type", "youtrack", "--project", "KGD", "--dir", str(twerk_dir)],
    )
    runner.invoke(
        app,
        ["tracker", "add", "gomud", "--type", "github", "--project", "k1c14k/gomud", "--dir", str(twerk_dir)],
    )
    runner.invoke(
        app,
        ["project", "add", "KGD", "--tracker", "atlfin", "--flowdef", str(KGD_FLOWDEF), "--dir", str(twerk_dir)],
    )
    runner.invoke(
        app,
        ["project", "add", "GOMUD", "--tracker", "gomud", "--flowdef", str(gomud_flowdef), "--dir", str(twerk_dir)],
    )
    return twerk_dir


@patch("twerk.cli.fetch_github_issue", return_value=MOCK_GH_ISSUE_6_OPEN)
@patch("twerk.cli.fetch_issue_data", return_value=None)
def test_work_item_project_field_inheritance_and_cli_filtering(
    mock_yt, mock_gh, tmp_path: Path
):
    twerk_dir = _setup_two_projects(tmp_path)

    # 1. Standalone GitHub issue (outside any flow!) ensured with --tracker gomud -> auto-inherits project=GOMUD
    res_gh = runner.invoke(
        app,
        ["item", "ensure", "--key", "#6", "--tracker", "gomud", "--json", "--dir", str(twerk_dir)],
    )
    assert res_gh.exit_code == 0, res_gh.output
    gh_item = json.loads(res_gh.output)
    assert gh_item["project"] == "GOMUD"
    assert gh_item["slug"] == "bug-gomud-6"
    assert gh_item["flow_ids"] == []

    # 2. Standalone item added with --project GOMUD (auto-resolves tracker too)
    res_add = runner.invoke(
        app,
        [
            "item",
            "add",
            "manual-gomud-task",
            "--project",
            "gomud",
            "--type",
            "code",
            "--json",
            "--dir",
            str(twerk_dir),
            "Refactor",
            "lexer",
        ],
    )
    assert res_add.exit_code == 0, res_add.output
    manual_item = json.loads(res_add.output)
    assert manual_item["project"] == "GOMUD"
    assert manual_item["tracker"] == "gomud"

    # 3. YouTrack item ensured -> auto-inherits project=KGD
    res_yt = runner.invoke(
        app,
        [
            "item",
            "ensure",
            "--key",
            "KGD-180",
            "--tracker",
            "atlfin",
            "--type",
            "bug",
            "--json",
            "--dir",
            str(twerk_dir),
            "HTTP 500 on FX",
        ],
    )
    assert res_yt.exit_code == 0, res_yt.output
    yt_item = json.loads(res_yt.output)
    assert yt_item["project"] == "KGD"

    # 4. Done transition spawns ReviewTask inheriting project=GOMUD & pr_url, and iterate inherits project=GOMUD
    runner.invoke(app, ["item", "transition", "bug-gomud-6", "in_progress", "--dir", str(twerk_dir)])
    res_done = runner.invoke(
        app,
        [
            "item",
            "transition",
            "bug-gomud-6",
            "done",
            "--pr",
            "https://github.com/k1c14k/gomud/pull/6",
            "--json",
            "--dir",
            str(twerk_dir),
        ],
    )
    assert res_done.exit_code == 0, res_done.output
    done_payload = json.loads(res_done.output)
    assert done_payload["created_items"][0]["slug"] == "review-bug-gomud-6"
    assert done_payload["created_items"][0]["project"] == "GOMUD"
    assert done_payload["created_items"][0]["pr_url"] == "https://github.com/k1c14k/gomud/pull/6"

    res_iter = runner.invoke(
        app,
        ["item", "iterate", "bug-gomud-6", "--json", "--dir", str(twerk_dir)],
    )
    assert res_iter.exit_code == 0, res_iter.output
    assert json.loads(res_iter.output)["project"] == "GOMUD"

    # 5. Deterministic CLI filtering with `item list --project`
    res_gomud = runner.invoke(
        app,
        ["item", "list", "--project", "GOMUD", "--json", "--dir", str(twerk_dir)],
    )
    assert res_gomud.exit_code == 0, res_gomud.output
    gomud_slugs = {it["slug"] for it in json.loads(res_gomud.output)["items"]}
    assert gomud_slugs == {
        "bug-gomud-6",
        "manual-gomud-task",
        "review-bug-gomud-6",
        "bug-gomud-6-v2",
    }

    res_kgd = runner.invoke(
        app,
        ["item", "list", "--project", "KGD", "--json", "--dir", str(twerk_dir)],
    )
    assert res_kgd.exit_code == 0, res_kgd.output
    kgd_items = json.loads(res_kgd.output)["items"]
    assert [it["slug"] for it in kgd_items] == ["bug-kgd-180"]
    assert kgd_items[0]["project"] == "KGD"

    # 6. `item list --full --json` includes description, transitions, artifacts_detail, next_actions, flow_ids
    res_full = runner.invoke(
        app,
        ["item", "list", "--project", "GOMUD", "--full", "--json", "--dir", str(twerk_dir)],
    )
    assert res_full.exit_code == 0, res_full.output
    full_items = {it["slug"]: it for it in json.loads(res_full.output)["items"]}
    assert "transitions" in full_items["bug-gomud-6"]
    assert len(full_items["bug-gomud-6"]["transitions"]) >= 3
    assert "next_actions" in full_items["bug-gomud-6"]
    assert "artifacts_detail" in full_items["bug-gomud-6"]
    assert "flow_ids" in full_items["bug-gomud-6"]
    assert full_items["bug-gomud-6"]["description"] == "Fail gracefully."


@patch("twerk.flow_sync.fetch_github_sub_issues", return_value=[])
@patch("twerk.flow_sync.fetch_github_milestone_issues", return_value=[MOCK_GH_ISSUE_6_OPEN])
@patch("twerk.flow_sync.fetch_github_milestone", return_value=MOCK_GH_MILESTONE_3)
@patch("twerk.flow_sync.fetch_issue_links")
@patch("twerk.flow_sync.fetch_issue_data")
def test_snapshot_and_flow_list_full_single_call(
    mock_yt_data, mock_yt_links, mock_gh_ms, mock_gh_issues, mock_gh_sub, tmp_path: Path
):
    twerk_dir = _setup_two_projects(tmp_path)

    mock_yt_data.return_value = MOCK_YT_STORY_15
    mock_yt_links.return_value = [
        {
            "direction": "INWARD",
            "linkType": {"name": "Subtask"},
            "issues": [MOCK_YT_EPIC_14],
        },
        {
            "direction": "OUTWARD",
            "linkType": {"name": "Subtask"},
            "issues": [
                {
                    "idReadable": "KGD-80",
                    "summary": "BE-401: Silnik FIFO",
                    "description": "Implementacja FIFO",
                    "customFields": [
                        {"name": "Type", "value": {"name": "Task"}},
                        {"name": "State", "value": {"name": "In Progress"}},
                    ],
                }
            ],
        },
    ]

    assert runner.invoke(app, ["flow", "sync", "KGD", "KGD-15", "--dir", str(twerk_dir)]).exit_code == 0
    assert runner.invoke(app, ["flow", "sync", "GOMUD", "milestone:3", "--dir", str(twerk_dir)]).exit_code == 0

    # Add a workspace session and an artifact to verify snapshot includes everything
    storage = Storage(twerk_dir)
    storage.save_workspace(
        WorktreeSession(
            slug="bug-gomud-6",
            project="GOMUD",
            repo_path="/tmp/gomud",
            worktree_path="/tmp/wt/bug-gomud-6",
            branch="twerk/bug/bug-gomud-6",
            base_branch="develop",
        )
    )
    art = tmp_path / "confirmation_log.md"
    art.write_text("# Repro", encoding="utf-8")
    storage.transition_item("bug-gomud-6", "in_progress", artifact_path=art)

    # 1. Full workspace snapshot in a single CLI call
    res_snap = runner.invoke(app, ["snapshot", "--json", "--dir", str(twerk_dir)])
    assert res_snap.exit_code == 0, res_snap.output
    snap = json.loads(res_snap.output)

    assert {p["name"] for p in snap["projects"]} == {"KGD", "GOMUD"}
    assert {t["name"] for t in snap["trackers"]} == {"atlfin", "gomud"}
    assert len(snap["workspaces"]) == 1
    assert snap["workspaces"][0]["slug"] == "bug-gomud-6"

    flows_by_id = {f["id"]: f for f in snap["flows"]}
    assert {"kgd-14", "kgd-15", "gomud-m3", "gomud-6"} == set(flows_by_id.keys())
    # Full flows include props (gherkin), subflows, tasks
    assert "Given 100 EUR" in flows_by_id["kgd-15"]["props"]["gherkin"]
    assert flows_by_id["kgd-14"]["subflows"] == ["kgd-15"]
    assert len(flows_by_id["kgd-15"]["tasks"]) == 1
    assert flows_by_id["gomud-m3"]["subflows"] == ["gomud-6"]

    items_by_slug = {it["slug"]: it for it in snap["items"]}
    assert "bug-gomud-6" in items_by_slug
    assert "be-401-kgd-80" in items_by_slug
    gh_it = items_by_slug["bug-gomud-6"]
    assert gh_it["project"] == "GOMUD"
    assert gh_it["flow_ids"] == ["gomud-6"]
    assert len(gh_it["transitions"]) >= 2
    assert any(a["name"] == "confirmation_log.md" for a in gh_it["artifacts_detail"])
    assert any(a["id"] == "complete" for a in gh_it["next_actions"])

    yt_it = items_by_slug["be-401-kgd-80"]
    assert yt_it["project"] == "KGD"
    assert yt_it["flow_ids"] == ["kgd-15"]
    assert yt_it["description"] == "Implementacja FIFO"

    # 2. Filtered snapshot (`twerk snapshot --project GOMUD --json`)
    res_snap_gm = runner.invoke(
        app, ["snapshot", "--project", "GOMUD", "--json", "--dir", str(twerk_dir)]
    )
    assert res_snap_gm.exit_code == 0, res_snap_gm.output
    snap_gm = json.loads(res_snap_gm.output)
    assert snap_gm["project"] == "GOMUD"
    assert [p["name"] for p in snap_gm["projects"]] == ["GOMUD"]
    assert {f["id"] for f in snap_gm["flows"]} == {"gomud-m3", "gomud-6"}
    assert [it["slug"] for it in snap_gm["items"]] == ["bug-gomud-6"]
    assert [ws["slug"] for ws in snap_gm["workspaces"]] == ["bug-gomud-6"]

    # 3. `twerk flow list --full --json` returns full FlowInstance objects (with props/subflows/tasks)
    res_fl_full = runner.invoke(
        app, ["flow", "list", "--project", "KGD", "--full", "--json", "--dir", str(twerk_dir)]
    )
    assert res_fl_full.exit_code == 0, res_fl_full.output
    kgd_flows = {f["id"]: f for f in json.loads(res_fl_full.output)}
    assert set(kgd_flows.keys()) == {"kgd-14", "kgd-15"}
    assert "gherkin" in kgd_flows["kgd-15"]["props"]
    assert kgd_flows["kgd-15"]["tasks"][0]["key"] == "KGD-80"


@patch("twerk.flow_sync.fetch_github_sub_issues", return_value=[])
@patch("twerk.flow_sync.fetch_github_milestone", return_value=MOCK_GH_MILESTONE_3)
@patch("twerk.flow_sync.fetch_github_milestone_issues")
@patch("twerk.flow_sync.fetch_issue_links")
@patch("twerk.flow_sync.fetch_issue_data")
def test_flow_sync_all_diffing_filtering_and_project_sync_roots(
    mock_yt_data, mock_yt_links, mock_gh_issues, mock_gh_ms, mock_gh_sub, tmp_path: Path
):
    twerk_dir = _setup_two_projects(tmp_path)

    # Initial tracker state: KGD-80 is Submitted (to_do), GitHub #6 is OPEN (to_do)
    yt_subtasks_v1 = [
        {
            "direction": "INWARD",
            "linkType": {"name": "Subtask"},
            "issues": [MOCK_YT_EPIC_14],
        },
        {
            "direction": "OUTWARD",
            "linkType": {"name": "Subtask"},
            "issues": [
                {
                    "idReadable": "KGD-80",
                    "summary": "BE-401: Silnik FIFO",
                    "customFields": [
                        {"name": "Type", "value": {"name": "Task"}},
                        {"name": "State", "value": {"name": "Submitted"}},
                    ],
                }
            ],
        },
    ]

    def yt_data_v1(key, tracker=None):
        if key.upper() == "KGD-14":
            return MOCK_YT_EPIC_14
        if key.upper() == "KGD-15":
            return MOCK_YT_STORY_15
        return None

    def yt_links_v1(key, tracker=None):
        if key.upper() == "KGD-14":
            return MOCK_YT_EPIC_LINKS
        if key.upper() == "KGD-15":
            return yt_subtasks_v1
        return []

    mock_yt_data.side_effect = yt_data_v1
    mock_yt_links.side_effect = yt_links_v1
    mock_gh_issues.return_value = [MOCK_GH_ISSUE_6_OPEN]

    # Initial sync of KGD-15 (creates parent Epic kgd-14) and GOMUD milestone:3
    assert runner.invoke(app, ["flow", "sync", "KGD", "KGD-15", "--dir", str(twerk_dir)]).exit_code == 0
    assert runner.invoke(app, ["flow", "sync", "GOMUD", "milestone:3", "--dir", str(twerk_dir)]).exit_code == 0

    # 1. No-op `flow sync --all --json` -> 0 added, 0 updated, 0 status_changed!
    res_noop = runner.invoke(app, ["flow", "sync", "--all", "--json", "--dir", str(twerk_dir)])
    assert res_noop.exit_code == 0, res_noop.output
    noop = json.loads(res_noop.output)
    assert noop["counts"]["roots_synced"] == 2
    assert noop["counts"]["roots_failed"] == 0
    assert noop["counts"]["flows_added"] == 0
    assert noop["counts"]["items_added"] == 0
    assert noop["counts"]["flows_updated"] == 0
    assert noop["counts"]["items_updated"] == 0
    assert noop["counts"]["flows_status_changed"] == 0
    assert noop["counts"]["items_status_changed"] == 0
    assert {r["flow_id"] for r in noop["synced_roots"]} == {"kgd-14", "gomud-m3"}

    # 2. Tracker changes happen:
    #    - GitHub: #6 becomes CLOSED, new issue #99 is added to milestone 3
    #    - YouTrack: KGD-80 becomes Fixed, new bug KGD-190 is added to KGD-15
    yt_subtasks_v2 = [
        {
            "direction": "INWARD",
            "linkType": {"name": "Subtask"},
            "issues": [MOCK_YT_EPIC_14],
        },
        {
            "direction": "OUTWARD",
            "linkType": {"name": "Subtask"},
            "issues": [
                {
                    "idReadable": "KGD-80",
                    "summary": "BE-401: Silnik FIFO",
                    "customFields": [
                        {"name": "Type", "value": {"name": "Task"}},
                        {"name": "State", "value": {"name": "Fixed"}},
                    ],
                },
                {
                    "idReadable": "KGD-190",
                    "summary": "BUG-040: Zaokrąglenie PLN",
                    "customFields": [
                        {"name": "Type", "value": {"name": "Bug"}},
                        {"name": "State", "value": {"name": "Submitted"}},
                    ],
                },
            ],
        },
    ]

    def yt_links_v2(key, tracker=None):
        if key.upper() == "KGD-14":
            return MOCK_YT_EPIC_LINKS
        if key.upper() == "KGD-15":
            return yt_subtasks_v2
        return []

    mock_yt_links.side_effect = yt_links_v2
    mock_gh_issues.return_value = [MOCK_GH_ISSUE_6_CLOSED, MOCK_GH_ISSUE_99_OPEN]

    # 3. Sync ONLY GOMUD first (`twerk flow sync --all --project GOMUD --json`)
    res_gm = runner.invoke(
        app, ["flow", "sync", "--all", "--project", "GOMUD", "--json", "--dir", str(twerk_dir)]
    )
    assert res_gm.exit_code == 0, res_gm.output
    gm_sync = json.loads(res_gm.output)
    assert gm_sync["counts"]["roots_synced"] == 1
    assert gm_sync["synced_roots"][0]["project"] == "GOMUD"
    assert gm_sync["added"]["flows"] == ["gomud-99"]
    assert gm_sync["added"]["items"] == ["code-gomud-99"]
    assert any(
        sc["slug"] == "bug-gomud-6" and sc["from"] == "to_do" and sc["to"] == "done"
        for sc in gm_sync["status_changed"]["items"]
    )
    assert any(
        sc["id"] == "gomud-6" and sc["from"] == "to_do" and sc["to"] == "done"
        for sc in gm_sync["status_changed"]["flows"]
    )
    assert any(
        sc["id"] == "gomud-m3" and sc["from"] == "to_do" and sc["to"] == "in_progress"
        for sc in gm_sync["status_changed"]["flows"]
    )

    # KGD should not have been synced yet
    storage = Storage(twerk_dir)
    assert storage.find_item_by_key("KGD-190") is None

    # 4. Sync ALL (`twerk flow sync --all --json`) -> now picks up KGD changes (while GOMUD is no-op!)
    res_all = runner.invoke(app, ["flow", "sync", "--all", "--json", "--dir", str(twerk_dir)])
    assert res_all.exit_code == 0, res_all.output
    all_sync = json.loads(res_all.output)
    assert all_sync["counts"]["roots_synced"] == 2
    assert all_sync["added"]["items"] == ["bug-040-kgd-190"]
    assert any(
        sc["slug"] == "be-401-kgd-80" and sc["from"] == "to_do" and sc["to"] == "done"
        for sc in all_sync["status_changed"]["items"]
    )
    assert any(
        sc["id"] == "kgd-15" and sc["from"] == "to_do" and sc["to"] == "in_progress"
        for sc in all_sync["status_changed"]["flows"]
    )
    assert storage.find_item_by_key("KGD-190").project == "KGD"

    # 5. ProjectConfig.sync_roots works even before a flow exists
    twerk_dir2 = _setup_two_projects(tmp_path / "fresh")
    runner.invoke(
        app,
        [
            "project",
            "add",
            "GOMUD",
            "--tracker",
            "gomud",
            "--sync-root",
            "milestone:3",
            "--dir",
            str(twerk_dir2),
        ],
    )
    res_fresh = runner.invoke(
        app, ["flow", "sync", "--all", "--project", "GOMUD", "--json", "--dir", str(twerk_dir2)]
    )
    assert res_fresh.exit_code == 0, res_fresh.output
    fresh_data = json.loads(res_fresh.output)
    assert fresh_data["counts"]["roots_synced"] == 1
    assert "gomud-m3" in fresh_data["added"]["flows"]
    assert "bug-gomud-6" in fresh_data["added"]["items"]


@patch("twerk.flow_sync.fetch_github_sub_issues", return_value=[])
@patch("twerk.flow_sync.fetch_github_milestone", return_value=MOCK_GH_MILESTONE_3)
@patch("twerk.flow_sync.fetch_github_milestone_issues", return_value=[MOCK_GH_ISSUE_6_OPEN])
@patch("twerk.flow_sync.fetch_issue_data", return_value=None)
def test_flow_sync_all_partial_and_total_errors(
    mock_yt_data, mock_gh_issues, mock_gh_ms, mock_gh_sub, tmp_path: Path
):
    twerk_dir = _setup_two_projects(tmp_path)
    runner.invoke(
        app,
        ["project", "add", "KGD", "--tracker", "atlfin", "--sync-root", "KGD-15", "--dir", str(twerk_dir)],
    )
    runner.invoke(
        app,
        ["project", "add", "GOMUD", "--tracker", "gomud", "--sync-root", "milestone:3", "--dir", str(twerk_dir)],
    )

    # Partial failure: KGD fails (fetch_issue_data returns None), GOMUD succeeds -> exit 0 with structured errors
    res_partial = runner.invoke(app, ["flow", "sync", "--all", "--json", "--dir", str(twerk_dir)])
    assert res_partial.exit_code == 0, res_partial.output
    partial = json.loads(res_partial.output)
    assert partial["counts"]["roots_synced"] == 1
    assert partial["counts"]["roots_failed"] == 1
    assert len(partial["errors"]) == 1
    assert partial["errors"][0]["project"] == "KGD"
    assert "gomud-m3" in partial["added"]["flows"]

    # Total failure when syncing only failing project -> exit 1 with structured JSON error
    res_fail = runner.invoke(
        app, ["flow", "sync", "--all", "--project", "KGD", "--json", "--dir", str(twerk_dir)]
    )
    assert res_fail.exit_code == 1
    fail_data = json.loads(res_fail.output)
    assert fail_data["counts"]["roots_synced"] == 0
    assert fail_data["counts"]["roots_failed"] == 1
