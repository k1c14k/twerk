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
            "to_do",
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


def test_cli_item_transition_kanban_and_iterate(tmp_path: Path):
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

    # 1. to_do -> in_progress (with artifact)
    log_file = tmp_path / "confirmation_log.md"
    log_file.write_text("Confirmed failure with 401 response", encoding="utf-8")

    result = runner.invoke(
        app,
        [
            "item",
            "transition",
            "auth-fix",
            "in_progress",
            str(log_file),
            "--dir",
            str(twerk_dir),
        ],
    )
    assert result.exit_code == 0
    assert "Transitioned auth-fix to in_progress" in result.output

    # 2. in_progress -> blocked (with reason and blocked-by)
    res_blocked = runner.invoke(
        app,
        [
            "item",
            "transition",
            "auth-fix",
            "blocked",
            "--reason",
            "Oczekiwanie na klucz API",
            "--blocked-by",
            "api-key-task",
            "--dir",
            str(twerk_dir),
        ],
    )
    assert res_blocked.exit_code == 0
    assert "Transitioned auth-fix to blocked" in res_blocked.output

    # 3. blocked -> in_progress -> done
    res_unblock = runner.invoke(
        app,
        ["item", "transition", "auth-fix", "in_progress", "--dir", str(twerk_dir)],
    )
    assert res_unblock.exit_code == 0

    res_done = runner.invoke(
        app,
        ["item", "transition", "auth-fix", "done", "--dir", str(twerk_dir)],
    )
    assert res_done.exit_code == 0

    # 4. done -> to_do should FAIL
    res_fail = runner.invoke(
        app,
        ["item", "transition", "auth-fix", "to_do", "--dir", str(twerk_dir)],
    )
    assert res_fail.exit_code == 1
    assert "nie może zmieniać stanu" in res_fail.output

    # 5. create iteration
    res_iter = runner.invoke(
        app,
        [
            "item",
            "iterate",
            "auth-fix",
            "--notes",
            "Poprawka po testach akceptacyjnych",
            "--dir",
            str(twerk_dir),
        ],
    )
    assert res_iter.exit_code == 0
    assert "auth-fix-v2" in res_iter.output
    assert "iteracja: 2" in res_iter.output


def test_cli_skill_guide():
    result = runner.invoke(app, ["skill"])
    assert result.exit_code == 0
    assert "Twerk - Work Item & Flow Management CLI" in result.output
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
            "to_do",
            "--dir",
            str(twerk_dir),
            "Problem z rejestracją",
        ],
    )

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

    res_list = runner.invoke(app, ["tracker", "list", "--dir", str(twerk_dir)])
    assert res_list.exit_code == 0
    assert "atlfin" in res_list.output
    assert "https://atlfin" in res_list.output

    res_list_json = runner.invoke(app, ["tracker", "list", "--json", "--dir", str(twerk_dir)])
    assert res_list_json.exit_code == 0
    assert "https://atlfin.youtrack.cloud" in res_list_json.output

    res_show = runner.invoke(app, ["tracker", "show", "atlfin", "--dir", str(twerk_dir)])
    assert res_show.exit_code == 0
    assert "atlfin" in res_show.output
    assert "https://atlfin.youtrack.cloud" in res_show.output
    assert "KGD" in res_show.output

    res_rm = runner.invoke(app, ["tracker", "remove", "atlfin", "--dir", str(twerk_dir)])
    assert res_rm.exit_code == 0
    assert "Usunięto tracker atlfin" in res_rm.output
