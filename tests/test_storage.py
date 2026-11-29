import pytest
from pathlib import Path
from twerk.storage import Storage
from twerk.models import WorkItemDetail


def test_storage_add_and_load(tmp_path: Path):
    storage = Storage(root_dir=tmp_path / "twerked")
    assert not storage.item_exists("item-1")

    item = WorkItemDetail(
        slug="item-1",
        title="Test item 1",
        tracker="atlfin",
        key="KGD-10",
        type="bug",
        state="to_do",
    )
    storage.save_item(item)

    assert storage.item_exists("item-1")
    loaded = storage.load_item("item-1")
    assert loaded is not None
    assert loaded.slug == "item-1"
    assert loaded.title == "Test item 1"
    assert loaded.state == "to_do"
    assert loaded.tracker == "atlfin"
    assert loaded.key == "KGD-10"

    index = storage.load_index()
    assert len(index.items) == 1
    assert index.items[0].slug == "item-1"
    assert index.items[0].state == "to_do"


def test_storage_kanban_transitions_and_artifacts(tmp_path: Path):
    storage = Storage(root_dir=tmp_path / "twerked")
    item = WorkItemDetail(
        slug="bug-repro",
        title="Bug reproduction item",
        state="to_do",
    )
    storage.save_item(item)

    # 1. to_do -> in_progress (with artifact)
    dummy_log = tmp_path / "confirmation_log.md"
    dummy_log.write_text("# Reproduction Successful\nError observed at line 42.", encoding="utf-8")

    updated = storage.transition_item(
        slug="bug-repro",
        to_state="in_progress",
        artifact_path=dummy_log,
        notes="Rozpoczęto odtwarzanie",
    )
    assert updated.state == "in_progress"
    assert len(updated.transitions) == 1
    assert updated.transitions[0].from_state == "to_do"
    assert updated.transitions[0].to_state == "in_progress"
    assert updated.transitions[0].artifact == "confirmation_log.md"

    # Archived artifact exists
    archived_file = storage.item_dir_path("bug-repro") / "confirmation_log.md"
    assert archived_file.exists()

    # 2. in_progress -> blocked (with reason and blocked_by)
    updated_blocked = storage.transition_item(
        slug="bug-repro",
        to_state="blocked",
        reason="Brak środowiska testowego",
        blocked_by=["infra-task"],
    )
    assert updated_blocked.state == "blocked"
    assert updated_blocked.blocked_reason == "Brak środowiska testowego"
    assert updated_blocked.blocked_by == ["infra-task"]

    # 3. blocked -> in_progress (unblock)
    updated_unblocked = storage.transition_item(
        slug="bug-repro",
        to_state="in_progress",
        notes="Środowisko gotowe",
    )
    assert updated_unblocked.state == "in_progress"
    assert updated_unblocked.blocked_reason is None
    assert updated_unblocked.blocked_by == []

    # 4. in_progress -> done
    updated_done = storage.transition_item(
        slug="bug-repro",
        to_state="done",
    )
    assert updated_done.state == "done"

    # 5. done -> to_do must FAIL (done is terminal)
    with pytest.raises(ValueError, match="done.*zakończone.*nową iterację"):
        storage.transition_item(slug="bug-repro", to_state="to_do")


def test_storage_create_iteration(tmp_path: Path):
    storage = Storage(root_dir=tmp_path / "twerked")
    item = WorkItemDetail(
        slug="code-be-401",
        title="BE-401: Implement FIFO",
        state="done",
    )
    storage.save_item(item)

    # Create next iteration
    iter2 = storage.create_iteration("code-be-401", notes="Odrzucono w review: brak testów edge case")
    assert iter2.slug == "code-be-401-v2"
    assert iter2.iteration == 2
    assert iter2.state == "to_do"
    assert iter2.parent_slug == "code-be-401"
    assert "iteracja 2" in iter2.title

    # Create 3rd iteration
    iter3 = storage.create_iteration("code-be-401-v2")
    assert iter3.slug == "code-be-401-v3"
    assert iter3.iteration == 3
    assert iter3.state == "to_do"


def test_storage_find_by_key(tmp_path: Path):
    storage = Storage(root_dir=tmp_path / "twerked")
    item = WorkItemDetail(
        slug="kgd-task",
        title="KGD Task",
        tracker="atlfin",
        key="KGD-12",
        type="bug",
        state="to_do",
    )
    storage.save_item(item)

    found = storage.find_item_by_key("KGD-12", "atlfin")
    assert found is not None
    assert found.slug == "kgd-task"

    assert storage.find_item_by_key("kgd-12", "ATLFIN") is not None
    assert storage.find_item_by_key("KGD-12") is not None
    assert storage.find_item_by_key("KGD-999") is None
    assert storage.find_item_by_key("KGD-12", "other_tracker") is None


def test_storage_tracker_crud(tmp_path: Path):
    from twerk.models import TrackerConfig
    storage = Storage(root_dir=tmp_path / "twerked")

    assert len(storage.load_trackers().trackers) == 0

    cfg = TrackerConfig(name="atlfin", type="youtrack", url="https://atlfin.youtrack.cloud", project="KGD")
    storage.save_tracker(cfg)

    loaded = storage.get_tracker("atlfin")
    assert loaded is not None
    assert loaded.name == "atlfin"
    assert loaded.url == "https://atlfin.youtrack.cloud"
    assert loaded.project == "KGD"

    assert storage.remove_tracker("atlfin") is True
    assert storage.get_tracker("atlfin") is None
    assert storage.remove_tracker("atlfin") is False
