import pytest
from pathlib import Path
from typer.testing import CliRunner
from twerk.cli import app

runner = CliRunner()


def test_cli_item_add_and_show(tmp_path: Path):
    twerk_dir = tmp_path / "twerked"
    result = runner.invoke(
        app,
        [
            "item",
            "add",
            "create-user-setup-bug",
            "--tracker",
            "atlfin",
            "--key",
            "KGD-12",
            "--type",
            "bug",
            "--state",
            "created",
            "--dir",
            str(twerk_dir),
            "Użytkownik",
            "nie",
            "może",
            "się",
            "zarejestrować",
        ],
    )
    assert result.exit_code == 0
    assert "Added work item create-user-setup-bug" in result.output

    # List items
    res_list = runner.invoke(app, ["item", "list", "--dir", str(twerk_dir)])
    assert res_list.exit_code == 0
    assert "create-user-setup-bug" in res_list.output
    assert "KGD-12" in res_list.output

    # Show item
    res_show = runner.invoke(app, ["item", "show", "create-user-setup-bug", "--dir", str(twerk_dir)])
    assert res_show.exit_code == 0
    assert "Użytkownik nie może się zarejestrować" in res_show.output


def test_cli_item_transition(tmp_path: Path):
    twerk_dir = tmp_path / "twerked"
    runner.invoke(
        app,
        [
            "item",
            "add",
            "auth-fix",
            "--dir",
            str(twerk_dir),
            "Auth issue description",
        ],
    )

    log_file = tmp_path / "confirmation_log.md"
    log_file.write_text("Confirmed failure with 401 response", encoding="utf-8")

    result = runner.invoke(
        app,
        [
            "item",
            "transition",
            "auth-fix",
            "confirmed",
            str(log_file),
            "--dir",
            str(twerk_dir),
        ],
    )
    assert result.exit_code == 0
    assert "Transitioned auth-fix to confirmed" in result.output

    # Verify archived file in twerked/auth-fix/
    archived = twerk_dir / "auth-fix" / "confirmation_log.md"
    assert archived.exists()


def test_cli_skill_guide():
    result = runner.invoke(app, ["skill"])
    assert result.exit_code == 0
    assert "Twerk - Work Item & Task Management CLI" in result.output
    assert "twerk item add" in result.output


def test_cli_item_find(tmp_path: Path):
    twerk_dir = tmp_path / "twerked"
    runner.invoke(
        app,
        [
            "item",
            "add",
            "create-user-setup-bug",
            "--tracker",
            "atlfin",
            "--key",
            "KGD-12",
            "--type",
            "bug",
            "--state",
            "created",
            "--dir",
            str(twerk_dir),
            "Problem z rejestracją",
        ],
    )

    # Success: find by tracker and key
    res_found = runner.invoke(
        app,
        [
            "item",
            "find",
            "--tracker",
            "atlfin",
            "--key",
            "KGD-12",
            "--dir",
            str(twerk_dir),
        ],
    )
    assert res_found.exit_code == 0
    assert "create-user-setup-bug" in res_found.output
    assert "Problem z rejestracją" in res_found.output
    assert "KGD-12" in res_found.output

    # Failure: non-existent key
    res_not_found = runner.invoke(
        app,
        [
            "item",
            "find",
            "--tracker",
            "atlfin",
            "--key",
            "KGD-999",
            "--dir",
            str(twerk_dir),
        ],
    )
    assert res_not_found.exit_code == 1
    assert "Nie znaleziono work itemu o kluczu" in res_not_found.output


def test_cli_tracker_commands(tmp_path: Path):
    twerk_dir = tmp_path / "twerked"

    # Add tracker
    res_add = runner.invoke(
        app,
        [
            "tracker",
            "add",
            "atlfin",
            "--type",
            "youtrack",
            "--url",
            "https://atlfin.youtrack.cloud",
            "--project",
            "KGD",
            "--dir",
            str(twerk_dir),
        ],
    )
    assert res_add.exit_code == 0
    assert "Skonfigurowano tracker atlfin" in res_add.output

    # List trackers
    res_list = runner.invoke(app, ["tracker", "list", "--dir", str(twerk_dir)])
    assert res_list.exit_code == 0
    assert "atlfin" in res_list.output
    assert "https://atlfin" in res_list.output

    # List trackers JSON
    res_list_json = runner.invoke(app, ["tracker", "list", "--json", "--dir", str(twerk_dir)])
    assert res_list_json.exit_code == 0
    assert "https://atlfin.youtrack.cloud" in res_list_json.output

    # Show tracker
    res_show = runner.invoke(app, ["tracker", "show", "atlfin", "--dir", str(twerk_dir)])
    assert res_show.exit_code == 0
    assert "atlfin" in res_show.output
    assert "https://atlfin.youtrack.cloud" in res_show.output
    assert "KGD" in res_show.output

    # Remove tracker
    res_rm = runner.invoke(app, ["tracker", "remove", "atlfin", "--dir", str(twerk_dir)])
    assert res_rm.exit_code == 0
    assert "Usunięto tracker atlfin" in res_rm.output


