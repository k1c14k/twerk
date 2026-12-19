# twerk

CLI tool for tracking work items, strict Kanban state machines, and hierarchical workflows (Flows) with auditable artifacts and multi-project support.

## Features
- **Separation of Task Kanban and Project Flow**:
  - Tasks strictly follow Kanban states: `to_do`, `in_progress`, `done`, `blocked`.
  - Terminal `done` state: use `twerk item iterate <slug>` for subsequent iterations rather than reopening completed tasks.
  - Hierarchical Flows (`KGDFlow`, `KGDStoryFlow`) aggregating tasks and subflows with declarative `logicalStatus` rules.
- **UI & Automation Ready JSON API**:
  - Single-pass `twerk snapshot [--project X] --json` returning `projects`, `trackers`, full `flows`, full `items` (with `project`, `artifacts_detail`, `next_actions`, `flow_ids`), and `workspaces` in one process call.
  - Full listing options: `twerk flow list --full [--project X] --json` and `twerk item list --full [--project X] --json`.
  - Explicit `project` field on every `WorkItem` (auto-inherited from tracker/flow/project config) + deterministic `--project` filtering.
  - Idempotent `twerk item ensure --key ... --json` (returns latest iteration or creates a new item).
  - `twerk item list --with-artifacts --with-actions --json` with absolute artifact paths and inferred `kind`.
  - Declarative `next_actions` computed from Kanban state + `flowdef.yaml` task rules, executable via `twerk item act <slug> <action_id>`.
- **Tracker Synchronization (via CLI)**:
  - One-command full resync: `twerk flow sync --all [--project X] --json` refreshes all registered root flows from YouTrack/GitHub and reports `added`, `updated`, and `status_changed`.
  - `twerk item transition ... --sync-tracker` and `twerk item act ... --sync-tracker` map Kanban states to YouTrack (`youtrack` CLI) or GitHub Issues (`gh` CLI) states (per `flowdef.yaml` / `trackers.yaml`) and post summary comments.
- **Flow-Driven Prompts & Optional Isolated Git Worktrees**:
  - Multi-project config (`./twerked/projects.yaml`).
  - `twerk work prompt <slug> --json` builds prompts from `flowdef.yaml` templates, Flow Gherkin, artifacts, and `next_actions`.
  - Optional `twerk work prepare <slug> --json` and `twerk work cleanup <slug>` manage isolated git worktrees (default `/tmp/twerk-worktrees`) tracked separately in `./twerked/workspaces.yaml`.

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

### 1. Idempotent Ensure, Listing with Artifacts & Kanban Lifecycle
```bash
# Ensure item exists (returns existing latest iteration or creates new):
twerk item ensure --key KGD-180 --tracker atlfin --type bug --json

# List with full artifact metadata & declarative next actions:
twerk item list --with-artifacts --with-actions --json

# Transition item and optionally sync to YouTrack:
twerk item transition bug-kgd-180 in_progress /path/to/confirmation_log.md --sync-tracker
# Create PR from worktree branch and transition to done (PR guard enforced for tasks with `pr` in flowdef):
twerk work pr bug-kgd-180 --json
twerk item transition bug-kgd-180 done /path/to/fix_log.md --pr https://github.com/owner/repo/pull/42 --sync-tracker

# Execute declarative flow action (e.g. accept/reject/notabug/iterate):
twerk item act tc-fx-fifo-01-kgd-128 reject --reason "Brak kolumny kursu"
```

### 2. Workflow Synchronization & Multi-Project Config
```bash
# Configure project (also registers flowdef.yaml):
twerk project add KGD --repo /path/to/kgd --tracker atlfin --flowdef /path/to/kgd/flowdef.yaml

# Configure tracker with custom state mapping (YouTrack or GitHub Issues):
twerk tracker add atlfin --type youtrack --project KGD --state-map done=Fixed --state-map "in_progress=In Progress"
twerk tracker add gomud --type github --project k1c14k/gomud

# Single-pass workspace snapshot for UIs / boards:
twerk snapshot --json
twerk snapshot --project GOMUD --json

# Synchronize story/issue/milestone or resync all registered root flows:
twerk flow sync KGD KGD-15
twerk flow sync GOMUD #6
twerk flow sync GOMUD milestone:3
twerk flow sync --all --json
twerk flow sync --all --project GOMUD --json
twerk flow list --full --json
twerk flow show kgd-15
```

### 3. Prompts & Optional Git Worktrees
```bash
# Generate prompt for AI agent without touching git:
twerk work prompt bug-kgd-180 --json

# Prepare isolated git worktree + prompt in /tmp:
twerk work prepare bug-kgd-180 --worktree-dir /tmp/twerk-worktrees --json

# Clean up worktree after completion:
twerk work cleanup bug-kgd-180
```

## Running Tests
```bash
uv run pytest
```
