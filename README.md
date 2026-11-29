# twerk

CLI tool for tracking work items, Kanban state machines, and hierarchical workflows (Flows) with auditable artifacts directly in developer workspaces.

## Features
- **Separation of Task Kanban and Project Flow**:
  - Tasks strictly follow Kanban states: `to_do`, `in_progress`, `done`, `blocked`.
  - Terminal `done` state: use `twerk item iterate <slug>` for subsequent iterations rather than reopening completed tasks.
  - Hierarchical Flows (`KGDFlow`, `KGDStoryFlow`) aggregating tasks and subflows with declarative rules for `logicalStatus`.
- **Local file-based tracking**:
  - `./twerked/items.yaml` & `./twerked/{slug}.yaml`: Work items and audit log history.
  - `./twerked/flows.yaml` & `./twerked/flows/{flow_id}.yaml`: Flow instances and relations.
  - `./twerked/flowdefs.yaml`: Registered flow definitions.
  - `./twerked/trackers.yaml`: Configured issue trackers.
- **YouTrack CLI Flow Synchronization**:
  - `twerk flow sync <project> <key>` automatically builds stories, parent epics, and subtasks (code, tests, bugs).

## Installation

Using `uv`:
```bash
cd twerk
uv sync
```

Symlink or add to your `PATH`:
```bash
ln -sf $(pwd)/.venv/bin/twerk ~/.local/bin/twerk
```

## Usage Examples

### 1. Work Items & Kanban Lifecycle
```bash
# Register item:
twerk item add auth-fix --tracker atlfin --key KGD-12 --type bug Problem z rejestracją

# Start work:
twerk item transition auth-fix in_progress /path/to/confirmation_log.md

# Block item if waiting on dependency:
twerk item transition auth-fix blocked --reason "Brak dostępu do API" --blocked-by infra-setup

# Complete item:
twerk item transition auth-fix done /path/to/testing_log.md

# Create next iteration upon rejection:
twerk item iterate auth-fix --notes "Poprawka po testach akceptacyjnych"
```

### 2. Workflow Synchronization & Inspection
```bash
# Synchronize story and tasks from YouTrack:
twerk flow sync KGD KGD-15

# List active flows and their logical statuses:
twerk flow list

# View flow details, props, Gherkin scenarios, and tasks:
twerk flow show kgd-15

# Re-evaluate logical statuses:
twerk flow check kgd-15
```

### 3. Trackers & Flow Definitions
```bash
# Configure tracker:
twerk tracker add atlfin --type youtrack --project KGD

# Register custom flow definitions:
twerk flow register /path/to/flowdef.yaml
```

## Running Tests
```bash
uv run pytest
```
