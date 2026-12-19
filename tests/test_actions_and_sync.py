import json
from pathlib import Path
from unittest.mock import patch
from typer.testing import CliRunner

from twerk.cli import app
from twerk.flow_models import FlowInstance, FlowTaskRef
from twerk.models import TrackerConfig, WorkItemDetail
from twerk.storage import Storage

runner = CliRunner()
KGD_FLOWDEF = Path("/home/marek/herdr-workspace/kgd/flowdef.yaml")


def test_next_actions_and_act_for_test_and_review_tasks(tmp_path: Path):
    twerk_dir = tmp_path / "twerked"
    storage = Storage(twerk_dir)
    storage.register_flow_file(KGD_FLOWDEF)

    # Create a story flow containing CodeTask, ReviewTask, and TestTask
    code = WorkItemDetail(slug="code-1", title="Implement feature", type="code", state="done", tracker="atlfin", key="KGD-80")
    review = WorkItemDetail(slug="review-1", title="Review feature", type="review", state="to_do", tracker="atlfin", key="KGD-80")
    test_item = WorkItemDetail(slug="test-1", title="Verify FIFO", type="testScenario", state="to_do", tracker="atlfin", key="KGD-128")
    storage.save_item(code)
    storage.save_item(review)
    storage.save_item(test_item)

    flow = FlowInstance(
        id="kgd-15",
        flow_def="KGDStoryFlow",
        project="KGD",
        title="US-4.1",
        tasks=[
            FlowTaskRef(role="code", type="CodeTask", slug="code-1", key="KGD-80", status="done"),
            FlowTaskRef(role="review", type="ReviewTask", slug="review-1", key="KGD-80", status="to_do"),
            FlowTaskRef(role="testScenario", type="TestTask", slug="test-1", key="KGD-128", status="to_do"),
        ],
    )
    storage.save_flow_instance(flow)

    # 1. Done item only offers 'iterate' (no reopen)
    res_code = runner.invoke(app, ["item", "show", "code-1", "--json", "--dir", str(twerk_dir)])
    assert res_code.exit_code == 0
    code_json = json.loads(res_code.output)
    assert [a["id"] for a in code_json["next_actions"]] == ["iterate"]

    # 2. Start ReviewTask -> offers accept & reject (creating iteration)
    res_r_start = runner.invoke(app, ["item", "act", "review-1", "start", "--json", "--dir", str(twerk_dir)])
    assert res_r_start.exit_code == 0
    r_actions = {a["id"]: a for a in json.loads(res_r_start.output)["item"]["next_actions"]}
    assert "accept" in r_actions
    assert "reject" in r_actions
    assert r_actions["reject"]["creates_item"] == "iteration"

    # Reject ReviewTask -> marks review done & creates code-1-v2
    res_r_rej = runner.invoke(
        app,
        ["item", "act", "review-1", "reject", "--reason", "Brak testów jednostkowych", "--json", "--dir", str(twerk_dir)],
    )
    assert res_r_rej.exit_code == 0, res_r_rej.output
    rej_data = json.loads(res_r_rej.output)
    assert rej_data["item"]["state"] == "done"
    assert len(rej_data["created_items"]) == 1
    assert rej_data["created_items"][0]["slug"] == "code-1-v2"
    assert rej_data["created_items"][0]["state"] == "to_do"

    # 3. Start TestTask -> reject creates BugTask & blocks TestTask by it
    runner.invoke(app, ["item", "act", "test-1", "start", "--dir", str(twerk_dir)])
    res_t_rej = runner.invoke(
        app,
        ["item", "act", "test-1", "reject", "--reason", "Błąd zaokrąglenia groszy", "--json", "--dir", str(twerk_dir)],
    )
    assert res_t_rej.exit_code == 0, res_t_rej.output
    t_rej = json.loads(res_t_rej.output)
    assert t_rej["item"]["state"] == "blocked"
    assert len(t_rej["created_items"]) == 1
    created_bug_slug = t_rej["created_items"][0]["slug"]
    assert created_bug_slug in t_rej["item"]["blocked_by"]

    # New bug should offer 'notabug' once in_progress
    runner.invoke(app, ["item", "act", created_bug_slug, "start", "--dir", str(twerk_dir)])
    res_bug_nb = runner.invoke(
        app,
        ["item", "act", created_bug_slug, "notabug", "--reason", "Zgodne ze specyfikacją", "--json", "--dir", str(twerk_dir)],
    )
    assert res_bug_nb.exit_code == 0, res_bug_nb.output
    assert json.loads(res_bug_nb.output)["item"]["state"] == "done"


@patch("twerk.actions.add_issue_comment")
@patch("twerk.actions.update_issue_state")
def test_transition_sync_tracker_opt_in_and_state_mapping(mock_update, mock_comment, tmp_path: Path):
    mock_update.return_value = (True, "OK")
    mock_comment.return_value = (True, "Comment OK")

    twerk_dir = tmp_path / "twerked"
    storage = Storage(twerk_dir)
    storage.register_flow_file(KGD_FLOWDEF)
    storage.save_tracker(
        TrackerConfig(
            name="atlfin",
            type="youtrack",
            project="KGD",
            state_map={"done": "Fixed"},
            auto_sync=False,
        )
    )
    storage.save_item(
        WorkItemDetail(
            slug="tc-1",
            title="Test scenario 1",
            tracker="atlfin",
            key="KGD-128",
            type="testScenario",
            state="to_do",
        )
    )

    # Without --sync-tracker -> must NOT call YouTrack CLI
    res1 = runner.invoke(app, ["item", "transition", "tc-1", "in_progress", "--dir", str(twerk_dir)])
    assert res1.exit_code == 0
    mock_update.assert_not_called()

    # With --sync-tracker -> TestTask maps done -> Verified (from KGD flowdef) and posts comment with artifact
    log = tmp_path / "testing_log.md"
    log.write_text("# All green", encoding="utf-8")
    res2 = runner.invoke(
        app,
        [
            "item",
            "transition",
            "tc-1",
            "done",
            str(log),
            "--sync-tracker",
            "--json",
            "--dir",
            str(twerk_dir),
        ],
    )
    assert res2.exit_code == 0, res2.output
    payload = json.loads(res2.output)
    assert payload["tracker_sync"]["synced"] is True
    assert payload["tracker_sync"]["tracker_state"] == "Verified"

    mock_update.assert_called_once_with(key="KGD-128", target_state="Verified", tracker="atlfin")
    mock_comment.assert_called_once()
    assert "testing_log.md" in mock_comment.call_args.kwargs["text"]


def test_done_rule_auto_creates_review_task_and_reconcile(tmp_path: Path):
    twerk_dir = tmp_path / "twerked"
    storage = Storage(twerk_dir)
    storage.register_flow_file(KGD_FLOWDEF)

    # 1. BugTask -> in_progress -> done via `item transition` creates review-bug-kgd-180
    storage.save_item(
        WorkItemDetail(
            slug="bug-kgd-180",
            title="BUG-037: HTTP 500",
            tracker="atlfin",
            key="KGD-180",
            type="bug",
            state="in_progress",
        )
    )
    fix_log = tmp_path / "fixed_log.md"
    fix_log.write_text("# Fixed", encoding="utf-8")

    res_done = runner.invoke(
        app,
        [
            "item",
            "transition",
            "bug-kgd-180",
            "done",
            str(fix_log),
            "--pr",
            "https://github.com/k1c14k/kgd/pull/180",
            "--json",
            "--dir",
            str(twerk_dir),
        ],
    )
    assert res_done.exit_code == 0, res_done.output
    done_payload = json.loads(res_done.output)
    assert done_payload["pr_url"] == "https://github.com/k1c14k/kgd/pull/180"
    assert len(done_payload["created_items"]) == 1
    review = done_payload["created_items"][0]
    assert review["slug"] == "review-bug-kgd-180"
    assert review["type"] == "review"
    assert review["state"] == "to_do"
    assert review["parent_slug"] == "bug-kgd-180"
    assert review["pr_url"] == "https://github.com/k1c14k/kgd/pull/180"

    # 2. Ensure with --type bug still returns bug-kgd-180 (not the review)
    res_ens_bug = runner.invoke(
        app,
        ["item", "ensure", "--key", "KGD-180", "--tracker", "atlfin", "--type", "bug", "--json", "--dir", str(twerk_dir)],
    )
    assert res_ens_bug.exit_code == 0
    assert json.loads(res_ens_bug.output)["slug"] == "bug-kgd-180"

    # 3. Rejecting review-bug-kgd-180 iterates bug-kgd-180 -> bug-kgd-180-v2 even without FlowInstance
    runner.invoke(app, ["item", "act", "review-bug-kgd-180", "start", "--dir", str(twerk_dir)])
    res_rej = runner.invoke(
        app,
        ["item", "act", "review-bug-kgd-180", "reject", "--reason", "Brak testu", "--json", "--dir", str(twerk_dir)],
    )
    assert res_rej.exit_code == 0, res_rej.output
    rej_data = json.loads(res_rej.output)
    assert rej_data["item"]["state"] == "done"
    assert rej_data["created_items"][0]["slug"] == "bug-kgd-180-v2"

    # 4. Reconcile creates missing review for an already-done CodeTask and is idempotent
    storage.save_item(
        WorkItemDetail(
            slug="code-legacy",
            title="Legacy completed code task",
            tracker="atlfin",
            key="KGD-200",
            type="code",
            state="done",
        )
    )
    res_rec1 = runner.invoke(app, ["item", "reconcile", "code-legacy", "--json", "--dir", str(twerk_dir)])
    assert res_rec1.exit_code == 0
    assert json.loads(res_rec1.output)["created_items"][0]["slug"] == "review-code-legacy"

    res_rec2 = runner.invoke(app, ["item", "reconcile", "code-legacy", "--json", "--dir", str(twerk_dir)])
    assert res_rec2.exit_code == 0
    assert json.loads(res_rec2.output)["created_items"] == []

    # 5. notabug does NOT create a ReviewTask
    storage.save_item(
        WorkItemDetail(
            slug="bug-false-alarm",
            title="False alarm",
            type="bug",
            state="in_progress",
        )
    )
    res_nb = runner.invoke(
        app,
        ["item", "act", "bug-false-alarm", "notabug", "--reason", "By design", "--json", "--dir", str(twerk_dir)],
    )
    assert res_nb.exit_code == 0
    assert json.loads(res_nb.output)["created_items"] == []
    assert not storage.item_exists("review-bug-false-alarm")

