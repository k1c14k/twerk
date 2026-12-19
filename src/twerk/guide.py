SKILL_GUIDE_TEXT = """# Twerk - Work Item & Flow Management CLI for AI Coding Agents

`twerk` separates the concept of an individual task (strict Kanban state machine) from the project workflow (hierarchical Flow engine).

## Philosophy: Task Kanban vs. Flow
- **Task (Work Item):** Strictly adheres to classical Kanban states:
  - `to_do`: Item is pending work.
  - `in_progress`: Work is actively being performed.
  - `done`: Work is finished. `done` is terminal. Once done, an item cannot be reopened.
  - `blocked`: Item cannot proceed (accompanied by `--reason` and/or `--blocked-by <slugs...>`).
- **Iterations over Reopening:**
  When a task is rejected in review or requires a follow-up fix, use `twerk item iterate <slug>` instead of reopening. This creates a new iteration item (e.g. `code-v2`) in `to_do` state linked to its predecessor.
- **Flow:** Aggregates tasks and subflows (e.g. `KGDFlow` -> `KGDStoryFlow` -> tasks: `code`, `review`, `testScenario`, `bug`, `feedback`). The flow's `logicalStatus` is dynamically evaluated based on declarative rules (`all(tasks).status == 'done'`, `exist(feedback).status != 'done' -> blocked`, etc.).

---

## Agent & UI Usage Workflow

### 1. Single-Pass Snapshot, Registering, Ensuring & Inspecting Work Items
- **Single-pass workspace snapshot (projects, trackers, full flows, full items with artifacts/next_actions/flow_ids, workspaces):**
  ```bash
  twerk snapshot --json
  twerk snapshot --project GOMUD --json
  ```
- **Idempotent ensure (find latest iteration or create; auto-resolves `project`):**
  ```bash
  twerk item ensure --key KGD-180 --tracker atlfin --type bug --json
  twerk item ensure --key "#6" --project GOMUD --json
  ```
- **Add work item explicitly:**
  ```bash
  twerk item add <slug> --project KGD --tracker atlfin --key KGD-12 --type bug Opis zadania
  ```
- **List with project filter, full details, artifact paths & declarative next actions:**
  ```bash
  twerk item list --project GOMUD --with-artifacts --with-actions --json
  twerk item list --project GOMUD --full --json
  ```
- **Inspect items (JSON includes `project`, `artifacts_detail`, `next_actions`, and `flow_ids`):**
  ```bash
  twerk item show <slug> --json
  twerk item find --tracker atlfin --key KGD-12 --json
  ```

### 2. Transitions, Declarative Actions & Tracker Sync
- **Direct Kanban transition (tasks with `pr` in `flowdef` require an existing PR before `done` — pass `--pr <URL>`, use `--create-pr`, or create via `twerk work pr <slug>` first; optional `--sync-tracker` updates YouTrack/GitHub):**
  ```bash
  twerk item transition <slug> in_progress [log_file] [--sync-tracker]
  twerk item transition <slug> blocked --reason "Brak środowiska" --blocked-by other-task
  twerk work pr <slug> --json
  twerk item transition <slug> done /path/to/testing_log.md --pr <PR_URL> [--sync-tracker]
  ```
- **Execute declarative action from `next_actions` (`start`, `complete`, `accept`, `reject`, `notabug`, `iterate`):**
  ```bash
  twerk item act <slug> accept /path/to/testing_log.md --sync-tracker
  twerk item act <slug> reject --reason "Nie przechodzi walidacja EUR"
  ```
- **Iterate on completed task:**
  ```bash
  twerk item iterate <slug> --notes "Poprawka po review"
  ```

### 3. Trackers & Workflow Synchronization (`twerk tracker` & `twerk flow`)
- **Configure YouTrack or GitHub Issues tracker:**
  ```bash
  twerk tracker add atlfin --type youtrack --project KGD
  twerk tracker add gomud --type github --project k1c14k/gomud
  ```
- **Sync flow from YouTrack or GitHub Issues (single issue/milestone or all registered roots):**
  ```bash
  twerk flow sync KGD KGD-15
  twerk flow sync GOMUD #6
  twerk flow sync GOMUD milestone:3
  twerk flow sync --all --json
  twerk flow sync --all --project GOMUD --json
  ```
- **Review & re-evaluate flows (use `--full --json` to include props, gherkin, subflows, and tasks):**
  ```bash
  twerk flow list --project GOMUD --full --json
  twerk flow show kgd-15
  twerk flow check kgd-15
  twerk flow register /path/to/flowdef.yaml
  ```

### 4. Multi-Project Config, Agent Prompts & Optional Worktrees (`twerk project` & `twerk work`)
- **Configure a project:**
  ```bash
  twerk project add KGD --repo /path/to/kgd --tracker atlfin --flowdef /path/to/kgd/flowdef.yaml
  ```
- **Generate structured prompt for an item (from `flowdef` templates, Gherkin, artifacts, and `next_actions`):**
  ```bash
  twerk work prompt <slug> --json
  ```
- **Optionally prepare worktree, push & create GitHub PR, and clean up:**
  ```bash
  twerk work prepare <slug> --worktree-dir /tmp/twerk-worktrees --json
  twerk work pr <slug> --json
  twerk work cleanup <slug>
  ```
"""
