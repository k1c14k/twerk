import pytest
from pathlib import Path
from unittest.mock import patch
from typer.testing import CliRunner
from twerk.cli import app
from twerk.storage import Storage

runner = CliRunner()

MOCK_ISSUE_KGD_15 = {
    "idReadable": "KGD-15",
    "summary": "US-4.1: Wycena Rozchodu Waluty Obcej Metodą FIFO",
    "description": "Opis US-4.1\n```gherkin\nScenario: Wycena rozchodu 100 EUR\n  Given ...\n```",
    "customFields": [
        {"name": "Type", "value": {"name": "Feature"}},
        {"name": "State", "value": {"name": "Submitted"}},
    ],
}

MOCK_LINKS_KGD_15 = [
    {
        "direction": "INWARD",
        "linkType": {"name": "Subtask"},
        "issues": [
            {
                "idReadable": "KGD-14",
                "summary": "EPIC-4: Moduł Walutowy",
                "customFields": [
                    {"name": "Type", "value": {"name": "Epic"}},
                    {"name": "State", "value": {"name": "Submitted"}},
                ],
            }
        ],
    },
    {
        "direction": "OUTWARD",
        "linkType": {"name": "Subtask"},
        "issues": [
            {
                "idReadable": "KGD-80",
                "summary": "BE-401: Silnik partii walutowych FIFO",
                "customFields": [{"name": "Type", "value": {"name": "Task"}}],
            },
            {
                "idReadable": "KGD-128",
                "summary": "TC-FX-FIFO-01: Podgląd salda konta walutowego",
                "customFields": [{"name": "Type", "value": {"name": "Scenariusz testowy"}}],
            },
            {
                "idReadable": "KGD-178",
                "summary": "BUG-036: Brak możliwości utworzenia konta walutowego",
                "customFields": [{"name": "Type", "value": {"name": "Bug"}}],
            },
        ],
    },
]


def test_flow_register_cli(tmp_path: Path):
    twerk_dir = tmp_path / "twerked"
    flowdef_file = tmp_path / "test_flowdef.yaml"
    flowdef_file.write_text(
        """
flows:
  TestFlow:
    project: TEST
    logicalStatus:
      done: "all(tasks).status == 'done'"
      to_do: "otherwise"
""",
        encoding="utf-8",
    )

    res = runner.invoke(app, ["flow", "register", str(flowdef_file), "--dir", str(twerk_dir)])
    assert res.exit_code == 0
    assert "Zarejestrowano definicje" in res.output
    assert "TestFlow" in res.output


@patch("twerk.flow_sync.fetch_issue_data")
@patch("twerk.flow_sync.fetch_issue_links")
def test_flow_sync_and_status_evaluation(mock_links, mock_data, tmp_path: Path):
    mock_data.return_value = MOCK_ISSUE_KGD_15
    mock_links.return_value = MOCK_LINKS_KGD_15

    twerk_dir = tmp_path / "twerked"
    # Ensure flowdef is registered
    storage = Storage(twerk_dir)
    storage.register_flow_file(Path("/home/marek/herdr-workspace/kgd/flowdef.yaml"))

    # Execute sync
    res_sync = runner.invoke(app, ["flow", "sync", "KGD", "KGD-15", "--dir", str(twerk_dir)])
    assert res_sync.exit_code == 0
    assert "Zsynchronizowano flow dla KGD-15" in res_sync.output
    assert "kgd-14" in res_sync.output

    # List flows
    res_list = runner.invoke(app, ["flow", "list", "--dir", str(twerk_dir)])
    assert res_list.exit_code == 0
    assert "kgd-15" in res_list.output
    assert "kgd-14" in res_list.output

    # Show flow
    res_show = runner.invoke(app, ["flow", "show", "kgd-15", "--dir", str(twerk_dir)])
    assert res_show.exit_code == 0
    assert "Kryteria Akceptacji (Gherkin)" in res_show.output
    assert "KGD-80" in res_show.output
    assert "KGD-128" in res_show.output
    assert "KGD-178" in res_show.output

    # Find the created slug for KGD-80
    inst = storage.load_flow_instance("kgd-15")
    assert inst is not None
    code_task = next(t for t in inst.tasks if t.key == "KGD-80")

    # Transition KGD-80 to in_progress
    res_trans = runner.invoke(
        app,
        ["item", "transition", code_task.slug, "in_progress", "--dir", str(twerk_dir)],
    )
    assert res_trans.exit_code == 0

    # Verify flow status was automatically updated to in_progress
    inst_updated = storage.load_flow_instance("kgd-15")
    assert inst_updated.logical_status == "in_progress"

    # Transition initial tasks to done (CodeTask/BugTask require PR and auto-spawn ReviewTasks in to_do)
    for idx, t in enumerate(inst_updated.tasks, start=1):
        if t.status != "done":
            if t.status == "to_do":
                runner.invoke(app, ["item", "transition", t.slug, "in_progress", "--dir", str(twerk_dir)])
            cmd = ["item", "transition", t.slug, "done", "--dir", str(twerk_dir)]
            if t.role in ("code", "bug"):
                cmd.extend(["--pr", f"https://github.com/k1c14k/kgd/pull/{idx}"])
            res_t_done = runner.invoke(app, cmd)
            assert res_t_done.exit_code == 0, res_t_done.output

    # Flow must still be in_progress because ReviewTasks spawned for CodeTask/BugTask are pending
    inst_pending_review = storage.load_flow_instance("kgd-15")
    assert inst_pending_review.logical_status == "in_progress"
    review_tasks = [t for t in inst_pending_review.tasks if t.role == "review"]
    assert len(review_tasks) >= 2
    assert all(rt.status == "to_do" for rt in review_tasks)

    # Complete all spawned ReviewTasks -> flow becomes done
    for rt in review_tasks:
        runner.invoke(app, ["item", "act", rt.slug, "start", "--dir", str(twerk_dir)])
        runner.invoke(app, ["item", "act", rt.slug, "accept", "--dir", str(twerk_dir)])

    # Check flow status
    runner.invoke(app, ["flow", "check", "kgd-15", "--dir", str(twerk_dir)])
    inst_done = storage.load_flow_instance("kgd-15")
    assert inst_done.logical_status == "done"
