from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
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
    ArtifactInfo,
    IndexData,
    ProjectConfig,
    ProjectsData,
    TrackerConfig,
    TrackersData,
    TransitionRecord,
    WorkItemDetail,
    WorkItemSummary,
    WorkspacesData,
    WorktreeSession,
    infer_artifact_kind,
    normalize_state,
    utc_now_iso,
)

DEFAULT_DIR_NAME = "./twerked"


def _slugify(text: str) -> str:
    cleaned = re.sub(r"[^\w\s-]", "", text).strip().lower()
    return re.sub(r"[-\s]+", "-", cleaned)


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

    @property
    def projects_path(self) -> Path:
        return self.root / "projects.yaml"

    @property
    def workspaces_path(self) -> Path:
        return self.root / "workspaces.yaml"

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
        """Copies artifact/log to twerked/{slug}/filename and returns filename."""
        src = Path(src_path).resolve()
        if not src.exists():
            raise FileNotFoundError(f"Source artifact file not found: {src}")

        dest_dir = self.item_dir_path(slug)
        dest_dir.mkdir(parents=True, exist_ok=True)

        filename = src.name
        dest = dest_dir / filename
        if src != dest.resolve():
            shutil.copy2(src, dest)
        return filename

    def get_item_artifacts_info(
        self, slug: str, item: Optional[WorkItemDetail] = None
    ) -> List[ArtifactInfo]:
        """Returns rich metadata with absolute paths for all artifacts of an item."""
        if item is None:
            item = self.load_item(slug)
        item_dir = self.item_dir_path(slug)

        names: List[str] = []
        seen: set[str] = set()

        if item:
            for name in item.artifacts:
                if name not in seen:
                    names.append(name)
                    seen.add(name)

        if item_dir.exists() and item_dir.is_dir():
            for child in sorted(item_dir.iterdir(), key=lambda p: p.name):
                if child.is_file() and child.name not in seen:
                    names.append(child.name)
                    seen.add(child.name)

        result: List[ArtifactInfo] = []
        for name in names:
            art_path = (item_dir / name).resolve()
            result.append(
                ArtifactInfo(
                    name=name,
                    path=str(art_path),
                    exists=art_path.exists(),
                    kind=infer_artifact_kind(name),
                )
            )
        return result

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
        pr_url: Optional[str] = None,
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

        if pr_url:
            item.pr_url = pr_url.strip()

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
            pr_url=pr_url.strip() if pr_url else None,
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
        root_slug = re.sub(r"-v\d+$", "", item.slug)
        next_slug = f"{root_slug}-v{next_iter}"
        while self.item_exists(next_slug):
            next_iter += 1
            next_slug = f"{root_slug}-v{next_iter}"

        resolved_project = item.project or self.resolve_project_name(
            tracker=item.tracker, key=item.key, slug=item.slug
        )
        base_title = re.sub(r"\s*\(iteracja\s+\d+\)$", "", item.title)
        new_title = title or f"{base_title} (iteracja {next_iter})"
        new_item = WorkItemDetail(
            slug=next_slug,
            title=new_title,
            project=resolved_project,
            tracker=item.tracker,
            key=item.key,
            type=item.type,
            state="to_do",
            iteration=next_iter,
            parent_slug=item.slug,
            description=item.description,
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

        # Attach new iteration to any flow that owns the predecessor
        for flow in self.find_flows_for_item(item.slug):
            prev_ref = next((t for t in flow.tasks if t.slug == item.slug), None)
            if prev_ref and not any(t.slug == new_item.slug for t in flow.tasks):
                flow.tasks.append(
                    FlowTaskRef(
                        role=prev_ref.role,
                        type=prev_ref.type,
                        slug=new_item.slug,
                        key=new_item.key,
                        status=new_item.state,
                    )
                )
                self.save_flow_instance(flow)
                self.evaluate_and_update_flow_status(flow.id, visited=set())

        return new_item

    def find_item_by_key(
        self,
        key: str,
        tracker: Optional[str] = None,
        type_: Optional[str] = None,
    ) -> Optional[WorkItemDetail]:
        """Finds the latest iteration of a work item matching key (and optional tracker/type)."""
        index = self.load_index()
        key_norm = key.strip().lower()
        key_stripped = key_norm.lstrip("#")
        is_numeric_key = key_stripped.isdigit()
        tracker_norm = tracker.strip().lower() if tracker else None
        type_norm = type_.strip().lower() if type_ else None

        matches: List[WorkItemSummary] = []
        for summary in index.items:
            if not summary.key:
                continue
            s_key_norm = summary.key.strip().lower()
            key_matches = s_key_norm == key_norm or (
                is_numeric_key and s_key_norm.lstrip("#") == key_stripped
            )
            if key_matches:
                if tracker_norm is not None:
                    if not summary.tracker or summary.tracker.strip().lower() != tracker_norm:
                        continue
                if type_norm is not None:
                    if not summary.type or summary.type.strip().lower() != type_norm:
                        continue
                matches.append(summary)

        if not matches:
            return None

        # When type is unspecified, prefer primary work items over follow-up review items,
        # then highest iteration, then most recently updated.
        best = max(
            matches,
            key=lambda s: (
                1 if (type_norm is not None or (s.type or "").lower() != "review") else 0,
                s.iteration,
                s.updated_at or "",
            ),
        )
        return self.load_item(best.slug)

    def ensure_item(
        self,
        *,
        slug: Optional[str] = None,
        key: Optional[str] = None,
        project: Optional[str] = None,
        tracker: Optional[str] = None,
        type_: Optional[str] = None,
        title: Optional[str] = None,
        description: Optional[str] = None,
        state: str = "to_do",
    ) -> Tuple[WorkItemDetail, bool]:
        """Idempotently fetches an existing item (by slug or key+tracker+type) or creates a new one.

        Returns (item, created).
        """
        existing: Optional[WorkItemDetail] = None
        if slug and self.item_exists(slug):
            existing = self.load_item(slug)
        elif key:
            existing = self.find_item_by_key(key=key, tracker=tracker, type_=type_)

        if existing:
            if not existing.project:
                resolved_proj = self.resolve_project_name(
                    project=project,
                    tracker=existing.tracker or tracker,
                    key=existing.key or key,
                    slug=existing.slug,
                )
                if resolved_proj:
                    existing.project = resolved_proj
                    existing.updated_at = utc_now_iso()
                    self.save_item(existing)
            return existing, False

        norm_state = normalize_state(state)
        if norm_state not in VALID_ITEM_STATES:
            valid_list = ", ".join(sorted(VALID_ITEM_STATES))
            raise ValueError(f"Nieznany stan '{state}'. Dozwolone stany Kanban: {valid_list}")

        resolved_slug = slug
        if not resolved_slug:
            base_parts = []
            if type_:
                base_parts.append(type_)
            if key:
                # For numeric/GitHub-style keys (e.g. '#6' or '6'), include tracker name to avoid collisions across projects
                if tracker and key.strip().lstrip("#").isdigit():
                    base_parts.append(tracker)
                base_parts.append(key)
            elif title:
                base_parts.append(title[:40])
            if not base_parts:
                raise ValueError("Wymagany co najmniej jeden z parametrów: --slug lub --key.")
            slug_base = _slugify("-".join(base_parts))
            resolved_slug = slug_base
            counter = 2
            while self.item_exists(resolved_slug):
                resolved_slug = f"{slug_base}-{counter}"
                counter += 1

        resolved_project = self.resolve_project_name(
            project=project,
            tracker=tracker,
            key=key,
        )
        resolved_title = (title or "").strip() or key or resolved_slug
        now = utc_now_iso()
        new_item = WorkItemDetail(
            slug=resolved_slug,
            title=resolved_title,
            project=resolved_project,
            tracker=tracker,
            key=key,
            type=type_,
            state=norm_state,
            description=description,
            created_at=now,
            updated_at=now,
            transitions=[
                TransitionRecord(
                    from_state=None,
                    to_state=norm_state,
                    timestamp=now,
                    notes="Zarejestrowano zadanie (ensure)",
                )
            ],
            artifacts=[],
        )
        self.save_item(new_item)
        return new_item, True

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

    # Project operations (multi-project support)
    def load_projects(self) -> ProjectsData:
        if not self.projects_path.exists():
            return ProjectsData(projects=[])
        with open(self.projects_path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        return ProjectsData.model_validate(raw)

    def save_projects(self, data: ProjectsData) -> None:
        self.ensure_root()
        d = data.model_dump(mode="json")
        with open(self.projects_path, "w", encoding="utf-8") as f:
            yaml.safe_dump(d, f, sort_keys=False, allow_unicode=True)

    def get_project(self, name: str) -> Optional[ProjectConfig]:
        projects = self.load_projects()
        for p in projects.projects:
            if p.name.lower() == name.lower():
                return p
        return None

    def save_project(self, project: ProjectConfig) -> None:
        data = self.load_projects()
        updated = []
        found = False
        for existing in data.projects:
            if existing.name.lower() == project.name.lower():
                updated.append(project)
                found = True
            else:
                updated.append(existing)
        if not found:
            updated.append(project)
        data.projects = updated
        self.save_projects(data)

    def remove_project(self, name: str) -> bool:
        data = self.load_projects()
        original_len = len(data.projects)
        data.projects = [p for p in data.projects if p.name.lower() != name.lower()]
        if len(data.projects) < original_len:
            self.save_projects(data)
            return True
        return False

    def resolve_project_name(
        self,
        *,
        project: Optional[str] = None,
        tracker: Optional[str] = None,
        key: Optional[str] = None,
        slug: Optional[str] = None,
        flow_project: Optional[str] = None,
        projects: Optional[List[ProjectConfig]] = None,
        trackers: Optional[List[TrackerConfig]] = None,
        flows_by_item: Optional[Dict[str, List[FlowInstance]]] = None,
    ) -> Optional[str]:
        """Deterministically resolves canonical project name from explicit arg, flow, key prefix, or tracker."""
        proj_list = projects if projects is not None else self.load_projects().projects
        proj_by_lower = {p.name.lower(): p for p in proj_list}

        def _canonical(name: Optional[str]) -> Optional[str]:
            if not name:
                return None
            cleaned = name.strip()
            if not cleaned:
                return None
            match = proj_by_lower.get(cleaned.lower())
            return match.name if match else cleaned

        # 1. Explicit project argument
        if project and project.strip():
            return _canonical(project)

        # 2. Explicit flow project context
        if flow_project and flow_project.strip():
            return _canonical(flow_project)

        # 3. Owning flow's project
        if slug:
            item_flows = (
                flows_by_item.get(slug, [])
                if flows_by_item is not None
                else self.find_flows_for_item(slug)
            )
            for fl in item_flows:
                if fl.project:
                    return _canonical(fl.project)

        # 4. Key prefix matching a configured project (e.g. KGD-180 -> KGD)
        if key and "-" in key:
            prefix = key.split("-", 1)[0].strip()
            if prefix and prefix.lower() in proj_by_lower:
                return proj_by_lower[prefix.lower()].name

        # 5. Configured project whose tracker matches `tracker`
        if tracker:
            t_lower = tracker.strip().lower()
            matching_projs = [
                p for p in proj_list if p.tracker and p.tracker.strip().lower() == t_lower
            ]
            if len(matching_projs) == 1:
                return matching_projs[0].name
            if len(matching_projs) > 1:
                # Try matching tracker.project to one of the configured projects
                tr_list = trackers if trackers is not None else self.load_trackers().trackers
                tr_cfg = next((t for t in tr_list if t.name.lower() == t_lower), None)
                if tr_cfg and tr_cfg.project:
                    for p in matching_projs:
                        if p.name.lower() == tr_cfg.project.strip().lower():
                            return p.name
                return matching_projs[0].name

            # Fallback: tracker config's default project key (only if not GitHub owner/repo)
            tr_list = trackers if trackers is not None else self.load_trackers().trackers
            tr_cfg = next((t for t in tr_list if t.name.lower() == t_lower), None)
            if tr_cfg and tr_cfg.project and "/" not in tr_cfg.project:
                return _canonical(tr_cfg.project)

        return None

    def find_project_for_item(
        self,
        item: WorkItemDetail | WorkItemSummary,
        *,
        projects: Optional[List[ProjectConfig]] = None,
        flows_by_item: Optional[Dict[str, List[FlowInstance]]] = None,
    ) -> Optional[ProjectConfig]:
        proj_list = projects if projects is not None else self.load_projects().projects
        proj_by_lower = {p.name.lower(): p for p in proj_list}

        # 0. Explicit project field on WorkItem (deterministic)
        if item.project:
            proj = proj_by_lower.get(item.project.strip().lower())
            if proj:
                return proj

        # 1. Check owning flow's project
        item_flows = (
            flows_by_item.get(item.slug, [])
            if flows_by_item is not None
            else self.find_flows_for_item(item.slug)
        )
        for fl in item_flows:
            if fl.project:
                proj = proj_by_lower.get(fl.project.strip().lower())
                if proj:
                    return proj

        # 2. Check key prefix (e.g. KGD-180 -> KGD)
        if item.key and "-" in item.key:
            prefix = item.key.split("-", 1)[0].strip()
            proj = proj_by_lower.get(prefix.lower())
            if proj:
                return proj

        # 3. Check tracker matching project
        if item.tracker:
            for p in proj_list:
                if p.tracker and p.tracker.lower() == item.tracker.lower():
                    return p

        return None

    def load_all_items(self) -> List[WorkItemDetail]:
        """Loads full WorkItemDetail for all indexed items in a single pass."""
        index = self.load_index()
        result: List[WorkItemDetail] = []
        for summary in index.items:
            detail = self.load_item(summary.slug)
            if detail:
                result.append(detail)
        return result

    def load_all_flow_instances(self) -> List[FlowInstance]:
        """Loads full FlowInstance for all indexed flows in a single pass."""
        index = self.load_flows_index()
        result: List[FlowInstance] = []
        for summary in index.flows:
            inst = self.load_flow_instance(summary.id)
            if inst:
                result.append(inst)
        return result

    # Worktree session operations
    def load_workspaces(self) -> WorkspacesData:
        if not self.workspaces_path.exists():
            return WorkspacesData(workspaces=[])
        with open(self.workspaces_path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        return WorkspacesData.model_validate(raw)

    def save_workspaces(self, data: WorkspacesData) -> None:
        self.ensure_root()
        d = data.model_dump(mode="json")
        with open(self.workspaces_path, "w", encoding="utf-8") as f:
            yaml.safe_dump(d, f, sort_keys=False, allow_unicode=True)

    def get_workspace(self, slug: str) -> Optional[WorktreeSession]:
        data = self.load_workspaces()
        for ws in data.workspaces:
            if ws.slug == slug:
                return ws
        return None

    def save_workspace(self, session: WorktreeSession) -> None:
        data = self.load_workspaces()
        updated = []
        found = False
        for ws in data.workspaces:
            if ws.slug == session.slug:
                updated.append(session)
                found = True
            else:
                updated.append(ws)
        if not found:
            updated.append(session)
        data.workspaces = updated
        self.save_workspaces(data)

    def remove_workspace(self, slug: str) -> bool:
        data = self.load_workspaces()
        original_len = len(data.workspaces)
        data.workspaces = [ws for ws in data.workspaces if ws.slug != slug]
        if len(data.workspaces) < original_len:
            self.save_workspaces(data)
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
                f_copy = dict(f_data)
                f_copy["name"] = name
                if "logicalStatus" in f_copy and "logical_status" not in f_copy:
                    f_copy["logical_status"] = f_copy.pop("logicalStatus")
                catalog.flows[name] = FlowDefinition.model_validate(f_copy)
        raw_tasks = raw.get("tasks", {})
        for name, t_data in raw_tasks.items():
            if isinstance(t_data, dict):
                t_copy = dict(t_data)
                t_copy["name"] = name
                if "logicalStatus" in t_copy and "logical_status" not in t_copy:
                    t_copy["logical_status"] = t_copy.pop("logicalStatus")
                if "artifactRequired" in t_copy and "artifact_required" not in t_copy:
                    t_copy["artifact_required"] = t_copy.pop("artifactRequired")
                if "promptTemplate" in t_copy and "prompt_template" not in t_copy:
                    t_copy["prompt_template"] = t_copy.pop("promptTemplate")
                if "trackerStateMap" in t_copy and "tracker_state_map" not in t_copy:
                    t_copy["tracker_state_map"] = t_copy.pop("trackerStateMap")
                catalog.tasks[name] = TaskDefinition.model_validate(t_copy)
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

    def find_flows_for_item(self, item_slug: str) -> List[FlowInstance]:
        result: List[FlowInstance] = []
        index = self.load_flows_index()
        for summary in index.flows:
            inst = self.load_flow_instance(summary.id)
            if inst and any(t.slug == item_slug for t in inst.tasks):
                result.append(inst)
        return result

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
            "subflows": [],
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

            # Plural / role aliases
            if role_key == "bug" or tref.type.endswith("BugTask"):
                context["bugs"].append(t_dict)
            if role_key != "code" and tref.type.endswith("CodeTask"):
                context["code"].append(t_dict)
            if role_key != "review" and tref.type.endswith("ReviewTask"):
                context["review"].append(t_dict)
            if role_key != "testScenario" and tref.type.endswith("TestTask"):
                context["testScenario"].append(t_dict)

        flow_def = self.get_flow_def(instance.flow_def)

        # Update each subflow
        for sub_id in instance.subflows:
            sub = self.load_flow_instance(sub_id)
            if sub:
                s_dict = {"id": sub.id, "status": sub.logical_status, "flow_def": sub.flow_def}
                context["stories"].append(s_dict)
                context["subflows"].append(s_dict)
                if flow_def:
                    for sf_role, sf_def_name in flow_def.subflows.items():
                        if sf_def_name == sub.flow_def:
                            context.setdefault(sf_role, []).append(s_dict)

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
