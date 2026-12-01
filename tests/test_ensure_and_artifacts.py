import json
from pathlib import Path
from unittest.mock import patch
from typer.testing import CliRunner

from twerk.cli import app
from twerk.storage import Storage

runner = CliRunner()


@patch("twerk.cli.fetch_issue_data", return_value=None)
def test_cli_item_ensure_idempotent_and_latest_iteration(mock_fetch, tmp_path: Path):
    twerk_dir = tmp_path / "twerked"

    # 1. First call creates item
    res1 = runner.invoke(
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
            "--dir",
            str(twerk_dir),
            "--json",
            "HTTP 500 on opening balance",
        ],
    )
    assert res1.exit_code == 0, res1.output
    data1 = json.loads(res1.output)
    assert data1["created"] is True
    assert data1["key"] == "KGD-180"
    assert data1["state"] == "to_do"
    assert data1["slug"] == "bug-kgd-180"
    assert any(a["id"] == "start" for a in data1["next_actions"])

    # 2. Second call returns existing item without creating duplicate
    res2 = runner.invoke(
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
            "--dir",
            str(twerk_dir),
            "--json",
        ],
    )
    assert res2.exit_code == 0, res2.output
    data2 = json.loads(res2.output)
    assert data2["created"] is False
    assert data2["slug"] == "bug-kgd-180"

    # 3. Complete v1 and create v2 iteration -> ensure must return latest iteration (v2)
    storage = Storage(twerk_dir)
    storage.transition_item("bug-kgd-180", "in_progress")
    storage.transition_item("bug-kgd-180", "done")
    v2 = storage.create_iteration("bug-kgd-180", notes="Re-opened via new iteration")
    assert v2.slug == "bug-kgd-180-v2"

    res3 = runner.invoke(
        app,
        [
            "item",
            "ensure",
            "--key",
            "KGD-180",
            "--tracker",
            "atlfin",
            "--dir",
            str(twerk_dir),
            "--json",
        ],
    )
    assert res3.exit_code == 0, res3.output
    data3 = json.loads(res3.output)
    assert data3["created"] is False
    assert data3["slug"] == "bug-kgd-180-v2"
    assert data3["iteration"] == 2
    assert data3["state"] == "to_do"


def test_cli_item_list_with_artifacts_and_actions(tmp_path: Path):
    twerk_dir = tmp_path / "twerked"

    runner.invoke(
        app,
        [
            "item",
            "add",
            "bug-kgd-181",
            "--tracker",
            "atlfin",
            "--key",
            "KGD-181",
            "--type",
            "bug",
            "--dir",
            str(twerk_dir),
            "Missing exchange rate input",
        ],
    )

    conf_log = tmp_path / "confirmation_log.md"
    conf_log.write_text("# Confirmed", encoding="utf-8")
    runner.invoke(
        app,
        [
            "item",
            "transition",
            "bug-kgd-181",
            "in_progress",
            str(conf_log),
            "--dir",
            str(twerk_dir),
        ],
    )

    # Also drop an untracked file directly in twerked/bug-kgd-181/ to verify discovery
    extra_log = twerk_dir / "bug-kgd-181" / "testing_log.md"
    extra_log.write_text("# Test run passed", encoding="utf-8")

    res = runner.invoke(
        app,
        [
            "item",
            "list",
            "--with-artifacts",
            "--with-actions",
            "--json",
            "--dir",
            str(twerk_dir),
        ],
    )
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert len(payload["items"]) == 1
    entry = payload["items"][0]
    assert entry["slug"] == "bug-kgd-181"

    arts = {a["name"]: a for a in entry["artifacts"]}
    assert "confirmation_log.md" in arts
    assert arts["confirmation_log.md"]["kind"] == "confirmation_log"
    assert arts["confirmation_log.md"]["exists"] is True
    assert Path(arts["confirmation_log.md"]["path"]).is_absolute()

    assert "testing_log.md" in arts
    assert arts["testing_log.md"]["kind"] == "testing_log"

    action_ids = {a["id"] for a in entry["next_actions"]}
    assert {"complete", "pause", "block"}.issubset(action_ids)
