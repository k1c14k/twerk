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
        state="created",
    )
    storage.save_item(item)

    assert storage.item_exists("item-1")
    loaded = storage.load_item("item-1")
    assert loaded is not None
    assert loaded.slug == "item-1"
    assert loaded.title == "Test item 1"
    assert loaded.state == "created"
    assert loaded.tracker == "atlfin"
    assert loaded.key == "KGD-10"

    index = storage.load_index()
    assert len(index.items) == 1
    assert index.items[0].slug == "item-1"
    assert index.items[0].state == "created"


def test_storage_transition_with_artifact(tmp_path: Path):
    storage = Storage(root_dir=tmp_path / "twerked")
    item = WorkItemDetail(
        slug="bug-repro",
        title="Bug reproduction item",
        state="created",
    )
    storage.save_item(item)

    # Create dummy artifact file
    dummy_log = tmp_path / "confirmation_log.md"
    dummy_log.write_text("# Reproduction Successful\nError observed at line 42.", encoding="utf-8")

    updated = storage.transition_item(
        slug="bug-repro",
        to_state="confirmed",
        artifact_path=dummy_log,
        notes="Reproduced locally",
    )

    assert updated.state == "confirmed"
    assert len(updated.transitions) == 1
    assert updated.transitions[0].from_state == "created"
    assert updated.transitions[0].to_state == "confirmed"
    assert updated.transitions[0].artifact == "confirmation_log.md"
    assert updated.transitions[0].notes == "Reproduced locally"

    # Check that artifact is placed inside slug subfolder
    archived_file = storage.item_dir_path("bug-repro") / "confirmation_log.md"
    assert archived_file.exists()
    assert "Reproduction Successful" in archived_file.read_text(encoding="utf-8")

    # Check updated index
    index = storage.load_index()
    assert index.items[0].state == "confirmed"


def test_storage_find_by_key(tmp_path: Path):
    storage = Storage(root_dir=tmp_path / "twerked")
    item = WorkItemDetail(
        slug="kgd-task",
        title="KGD Task",
        tracker="atlfin",
        key="KGD-12",
        type="bug",
        state="created",
    )
    storage.save_item(item)

    # Find matching key and tracker
    found = storage.find_item_by_key("KGD-12", "atlfin")
    assert found is not None
    assert found.slug == "kgd-task"

    # Case insensitive
    assert storage.find_item_by_key("kgd-12", "ATLFIN") is not None

    # Key only
    assert storage.find_item_by_key("KGD-12") is not None

    # Non-existent key
    assert storage.find_item_by_key("KGD-999") is None

    # Wrong tracker
    assert storage.find_item_by_key("KGD-12", "other_tracker") is None


def test_storage_tracker_crud(tmp_path: Path):
    from twerk.models import TrackerConfig
    storage = Storage(root_dir=tmp_path / "twerked")

    # Initial empty
    assert len(storage.load_trackers().trackers) == 0

    cfg = TrackerConfig(name="atlfin", type="youtrack", url="https://atlfin.youtrack.cloud", project="KGD")
    storage.save_tracker(cfg)

    loaded = storage.get_tracker("atlfin")
    assert loaded is not None
    assert loaded.name == "atlfin"
    assert loaded.url == "https://atlfin.youtrack.cloud"
    assert loaded.project == "KGD"

    # Remove tracker
    assert storage.remove_tracker("atlfin") is True
    assert storage.get_tracker("atlfin") is None
    assert storage.remove_tracker("atlfin") is False


