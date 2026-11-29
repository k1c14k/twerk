from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Optional, List
import yaml

from twerk.flow_evaluator import evaluate_logical_status
from twerk.flow_models import (
    FlowCatalog,
    FlowDefinition,
    FlowIndexData,
    FlowInstance,
    FlowSummary,
    FlowTaskRef,
    TaskDefinition,
)
from twerk.models import (
    ALLOWED_TRANSITIONS,
    VALID_ITEM_STATES,
    IndexData,
    TrackerConfig,
    TrackersData,
    TransitionRecord,
    WorkItemDetail,
    WorkItemSummary,
    normalize_state,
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

    def validate_transition(self, current_state: str, new_state: str) -> None:
        curr_norm = normalize_state(current_state)
        new_norm = normalize_state(new_state)

        if new_norm not in VALID_ITEM_STATES:
            valid_list = ", ".join(sorted(VALID_ITEM_STATES))
            raise ValueError(f"Nieznany stan '{new_state}'. Dozwolone stany Kanban: {valid_list}")

        if curr_norm == "done":
            raise ValueError(
                "Zadanie w stanie 'done' jest zakończone i nie może zmieniać stanu. "
                "Aby kontynuować pracę, utwórz nową iterację za pomocą 'twerk item iterate <slug>'."
            )

        allowed = ALLOWED_TRANSITIONS.get(curr_norm, set())
        if new_norm not in allowed:
            allowed_str = ", ".join(sorted(allowed)) if allowed else "brak"
            raise ValueError(
                f"Niedozwolone przejście stanu z '{curr_norm}' do '{new_norm}'. "
                f"Dozwolone przejścia z tego stanu: {allowed_str}"
            )

    def transition_item(
        self,
        slug: str,
        to_state: str,
        artifact_path: Optional[Path | str] = None,
        notes: Optional[str] = None,
        reason: Optional[str] = None,
        blocked_by: Optional[List[str]] = None,
    ) -> WorkItemDetail:
        item = self.load_item(slug)
        if not item:
            raise KeyError(f"Work item '{slug}' not found.")

        target_state = normalize_state(to_state)
        self.validate_transition(item.state, target_state)

        artifact_name = None
        if artifact_path:
            artifact_name = self.add_artifact(slug, artifact_path)
            if artifact_name not in item.artifacts:
                item.artifacts.append(artifact_name)

        if target_state == "blocked":
            item.blocked_reason = reason
            item.blocked_by = blocked_by or []
        else:
            item.blocked_reason = None
            item.blocked_by = []

        transition = TransitionRecord(
            from_state=item.state,
            to_state=target_state,
            timestamp=utc_now_iso(),
            artifact=artifact_name,
            notes=notes,
            reason=reason if target_state == "blocked" else None,
            blocked_by=blocked_by if target_state == "blocked" and blocked_by else [],
        )
        item.transitions.append(transition)
        item.state = target_state
        item.updated_at = utc_now_iso()

        self.save_item(item)
        self.recheck_flows_for_item(item.slug)
        return item

    def create_iteration(
        self,
        slug: str,
        title: Optional[str] = None,
        notes: Optional[str] = None,
    ) -> WorkItemDetail:
        item = self.load_item(slug)
        if not item:
            raise KeyError(f"Work item '{slug}' not found.")

        next_iter = item.iteration + 1
        root_slug = item.parent_slug or item.slug
        next_slug = f"{root_slug}-v{next_iter}"

        new_title = title or f"{item.title} (iteracja {next_iter})"
        new_item = WorkItemDetail(
            slug=next_slug,
            title=new_title,
            tracker=item.tracker,
            key=item.key,
            type=item.type,
            state="to_do",
            iteration=next_iter,
            parent_slug=item.slug,
            created_at=utc_now_iso(),
            updated_at=utc_now_iso(),
            transitions=[
                TransitionRecord(
                    from_state=None,
                    to_state="to_do",
                    timestamp=utc_now_iso(),
                    notes=f"Kolejna iteracja po zadaniu {item.slug}" + (f": {notes}" if notes else ""),
                )
            ],
            artifacts=[],
        )
        self.save_item(new_item)
        return new_item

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

    # Flow Definition Catalog Operations
    @property
    def flowdefs_path(self) -> Path:
        return self.root / "flowdefs.yaml"

    @property
    def flows_index_path(self) -> Path:
        return self.root / "flows.yaml"

    @property
    def flows_dir_path(self) -> Path:
        return self.root / "flows"

    def flow_yaml_path(self, flow_id: str) -> Path:
        return self.flows_dir_path / f"{flow_id}.yaml"

    def _load_flow_catalog_from_file(self, path: Path) -> FlowCatalog:
        catalog = FlowCatalog()
        if not path.exists():
            return catalog
        with open(path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        raw_flows = raw.get("flows", {})
        for name, f_data in raw_flows.items():
            if isinstance(f_data, dict):
                f_data["name"] = name
                if "logicalStatus" in f_data and "logical_status" not in f_data:
                    f_data["logical_status"] = f_data.pop("logicalStatus")
                catalog.flows[name] = FlowDefinition.model_validate(f_data)
        raw_tasks = raw.get("tasks", {})
        for name, t_data in raw_tasks.items():
            if isinstance(t_data, dict):
                t_data["name"] = name
                catalog.tasks[name] = TaskDefinition.model_validate(t_data)
        return catalog

    def load_flow_catalog(self) -> FlowCatalog:
        if self.flowdefs_path.exists():
            return self._load_flow_catalog_from_file(self.flowdefs_path)

        # Check default locations like kgd/flowdef.yaml if in workspace
        candidate = Path("kgd/flowdef.yaml").resolve()
        if not candidate.exists():
            candidate = self.root.parent / "kgd" / "flowdef.yaml"
        if candidate.exists():
            cat = self._load_flow_catalog_from_file(candidate)
            self.save_flow_catalog(cat)
            return cat

        return FlowCatalog()

    def save_flow_catalog(self, catalog: FlowCatalog) -> None:
        self.ensure_root()
        data = {
            "flows": {k: v.model_dump(mode="json", exclude={"name"}) for k, v in catalog.flows.items()},
            "tasks": {k: v.model_dump(mode="json", exclude={"name"}) for k, v in catalog.tasks.items()},
        }
        with open(self.flowdefs_path, "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f, sort_keys=False, allow_unicode=True)

    def register_flow_file(self, file_path: Path | str) -> FlowCatalog:
        src = Path(file_path).resolve()
        if not src.exists():
            raise FileNotFoundError(f"Flow definition file not found: {src}")

        catalog = (
            self._load_flow_catalog_from_file(self.flowdefs_path)
            if self.flowdefs_path.exists()
            else FlowCatalog()
        )
        new_defs = self._load_flow_catalog_from_file(src)
        catalog.flows.update(new_defs.flows)
        catalog.tasks.update(new_defs.tasks)

        self.save_flow_catalog(catalog)
        return catalog

    def get_flow_def(self, name: str) -> Optional[FlowDefinition]:
        catalog = self.load_flow_catalog()
        return catalog.flows.get(name)

    # Flow Instances Operations
    def load_flows_index(self) -> FlowIndexData:
        if not self.flows_index_path.exists():
            return FlowIndexData(flows=[])
        with open(self.flows_index_path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        return FlowIndexData.model_validate(raw)

    def save_flows_index(self, data: FlowIndexData) -> None:
        self.ensure_root()
        d = data.model_dump(mode="json")
        with open(self.flows_index_path, "w", encoding="utf-8") as f:
            yaml.safe_dump(d, f, sort_keys=False, allow_unicode=True)

    def load_flow_instance(self, flow_id: str) -> Optional[FlowInstance]:
        path = self.flow_yaml_path(flow_id)
        if not path.exists():
            return None
        with open(path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        return FlowInstance.model_validate(raw)

    def save_flow_instance(self, instance: FlowInstance) -> None:
        self.ensure_root()
        self.flows_dir_path.mkdir(parents=True, exist_ok=True)

        data = instance.model_dump(mode="json")
        with open(self.flow_yaml_path(instance.id), "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f, sort_keys=False, allow_unicode=True)

        index = self.load_flows_index()
        summary = instance.to_summary()
        updated_flows = []
        found = False
        for ex in index.flows:
            if ex.id == instance.id:
                updated_flows.append(summary)
                found = True
            else:
                updated_flows.append(ex)
        if not found:
            updated_flows.append(summary)

        index.flows = updated_flows
        self.save_flows_index(index)

    def evaluate_and_update_flow_status(
        self, flow_id: str, visited: Optional[set[str]] = None
    ) -> FlowInstance:
        if visited is None:
            visited = set()
        if flow_id in visited:
            inst = self.load_flow_instance(flow_id)
            if not inst:
                raise KeyError(f"Flow instance '{flow_id}' not found.")
            return inst
        visited.add(flow_id)

        instance = self.load_flow_instance(flow_id)
        if not instance:
            raise KeyError(f"Flow instance '{flow_id}' not found.")

        # Update each task status from items.yaml
        context: Dict[str, List[Dict[str, Any]]] = {
            "tasks": [],
            "stories": [],
            "bugs": [],
            "feedback": [],
            "code": [],
            "review": [],
            "testScenario": [],
        }

        for tref in instance.tasks:
            item = self.load_item(tref.slug)
            if item:
                tref.status = item.state
            t_dict = {"status": tref.status, "slug": tref.slug, "role": tref.role, "type": tref.type}
            context["tasks"].append(t_dict)

            role_key = tref.role
            if role_key not in context:
                context[role_key] = []
            context[role_key].append(t_dict)

            # Plural aliases
            if role_key == "bug" or tref.type == "BugTask":
                context["bugs"].append(t_dict)
            if role_key == "code" or tref.type == "CodeTask":
                context["code"].append(t_dict)
            if role_key == "review" or tref.type == "ReviewTask":
                context["review"].append(t_dict)
            if role_key == "testScenario" or tref.type == "TestTask":
                context["testScenario"].append(t_dict)

        # Update each subflow
        for sub_id in instance.subflows:
            sub = self.load_flow_instance(sub_id)
            if sub:
                context["stories"].append({"id": sub.id, "status": sub.logical_status, "flow_def": sub.flow_def})

        flow_def = self.get_flow_def(instance.flow_def)
        if flow_def and flow_def.logical_status:
            new_status = evaluate_logical_status(flow_def.logical_status, context, default_status="to_do")
            instance.logical_status = new_status

        instance.updated_at = utc_now_iso()
        self.save_flow_instance(instance)

        # If has parent flow, propagate status check upward
        if instance.parent_flow_id and instance.parent_flow_id not in visited:
            try:
                self.evaluate_and_update_flow_status(instance.parent_flow_id, visited=visited)
            except Exception:
                pass

        return instance

    def recheck_flows_for_item(self, item_slug: str) -> None:
        index = self.load_flows_index()
        for summary in index.flows:
            inst = self.load_flow_instance(summary.id)
            if inst and any(t.slug == item_slug for t in inst.tasks):
                self.evaluate_and_update_flow_status(inst.id, visited=set())

