from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Optional, List
import yaml

from twerk.models import (
    IndexData,
    TrackerConfig,
    TrackersData,
    TransitionRecord,
    WorkItemDetail,
    WorkItemSummary,
    utc_now_iso,
)

DEFAULT_DIR_NAME = "./twerked"


class Storage:
    def __init__(self, root_dir: Optional[Path | str] = None) -> None:
        if root_dir is not None:
            self.root = Path(root_dir).resolve()
        else:
            env_dir = os.environ.get("TWERK_DIR")
            if env_dir:
                self.root = Path(env_dir).resolve()
            else:
                self.root = Path(DEFAULT_DIR_NAME).resolve()

    def ensure_root(self) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        return self.root

    @property
    def index_path(self) -> Path:
        return self.root / "items.yaml"

    @property
    def trackers_path(self) -> Path:
        return self.root / "trackers.yaml"

    def item_yaml_path(self, slug: str) -> Path:
        return self.root / f"{slug}.yaml"

    def item_dir_path(self, slug: str) -> Path:
        return self.root / slug

    # Index operations
    def load_index(self) -> IndexData:
        if not self.index_path.exists():
            return IndexData(items=[])
        with open(self.index_path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        return IndexData.model_validate(raw)

    def save_index(self, index: IndexData) -> None:
        self.ensure_root()
        data = index.model_dump(mode="json")
        with open(self.index_path, "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f, sort_keys=False, allow_unicode=True)

    # Item operations
    def item_exists(self, slug: str) -> bool:
        return self.item_yaml_path(slug).exists()

    def load_item(self, slug: str) -> Optional[WorkItemDetail]:
        path = self.item_yaml_path(slug)
        if not path.exists():
            return None
        with open(path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        return WorkItemDetail.model_validate(raw)

    def save_item(self, item: WorkItemDetail) -> None:
        self.ensure_root()
        # Ensure slug directory exists for artifacts/logs
        item_dir = self.item_dir_path(item.slug)
        item_dir.mkdir(parents=True, exist_ok=True)

        # Save item YAML
        data = item.model_dump(mode="json")
        with open(self.item_yaml_path(item.slug), "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f, sort_keys=False, allow_unicode=True)

        # Update index
        index = self.load_index()
        updated_items: List[WorkItemSummary] = []
        found = False
        summary = item.to_summary()
        for existing in index.items:
            if existing.slug == item.slug:
                updated_items.append(summary)
                found = True
            else:
                updated_items.append(existing)
        if not found:
            updated_items.append(summary)

        index.items = updated_items
        self.save_index(index)

    def add_artifact(self, slug: str, src_path: Path | str) -> str:
        """Copies artifact/log to .twerked/{slug}/filename and returns filename."""
        src = Path(src_path).resolve()
        if not src.exists():
            raise FileNotFoundError(f"Source artifact file not found: {src}")

        dest_dir = self.item_dir_path(slug)
        dest_dir.mkdir(parents=True, exist_ok=True)

        filename = src.name
        dest = dest_dir / filename
        shutil.copy2(src, dest)
        return filename

    def transition_item(
        self,
        slug: str,
        to_state: str,
        artifact_path: Optional[Path | str] = None,
        notes: Optional[str] = None,
    ) -> WorkItemDetail:
        item = self.load_item(slug)
        if not item:
            raise KeyError(f"Work item '{slug}' not found.")

        artifact_name = None
        if artifact_path:
            artifact_name = self.add_artifact(slug, artifact_path)
            if artifact_name not in item.artifacts:
                item.artifacts.append(artifact_name)

        transition = TransitionRecord(
            from_state=item.state,
            to_state=to_state,
            timestamp=utc_now_iso(),
            artifact=artifact_name,
            notes=notes,
        )
        item.transitions.append(transition)
        item.state = to_state
        item.updated_at = utc_now_iso()

        self.save_item(item)
        return item

    def find_item_by_key(
        self, key: str, tracker: Optional[str] = None
    ) -> Optional[WorkItemDetail]:
        index = self.load_index()
        key_norm = key.strip().lower()
        tracker_norm = tracker.strip().lower() if tracker else None

        for summary in index.items:
            if summary.key and summary.key.strip().lower() == key_norm:
                if tracker_norm is None:
                    return self.load_item(summary.slug)
                if summary.tracker and summary.tracker.strip().lower() == tracker_norm:
                    return self.load_item(summary.slug)

        return None

    # Tracker operations
    def load_trackers(self) -> TrackersData:
        if not self.trackers_path.exists():
            return TrackersData(trackers=[])
        with open(self.trackers_path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        return TrackersData.model_validate(raw)

    def save_trackers(self, data: TrackersData) -> None:
        self.ensure_root()
        d = data.model_dump(mode="json")
        with open(self.trackers_path, "w", encoding="utf-8") as f:
            yaml.safe_dump(d, f, sort_keys=False, allow_unicode=True)

    def get_tracker(self, name: str) -> Optional[TrackerConfig]:
        trackers = self.load_trackers()
        for t in trackers.trackers:
            if t.name.lower() == name.lower():
                return t
        return None

    def save_tracker(self, tracker: TrackerConfig) -> None:
        data = self.load_trackers()
        updated = []
        found = False
        for existing in data.trackers:
            if existing.name.lower() == tracker.name.lower():
                updated.append(tracker)
                found = True
            else:
                updated.append(existing)
        if not found:
            updated.append(tracker)
        data.trackers = updated
        self.save_trackers(data)

    def remove_tracker(self, name: str) -> bool:
        data = self.load_trackers()
        original_len = len(data.trackers)
        data.trackers = [t for t in data.trackers if t.name.lower() != name.lower()]
        if len(data.trackers) < original_len:
            self.save_trackers(data)
            return True
        return False
