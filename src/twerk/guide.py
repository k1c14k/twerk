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
- **Flow:** Aggregates tasks and subflows (e.g. `KGDFlow` -> `KGDStoryFlow` -> tasks: `code`, `review`, `testScenario`, `bug`, `feedback`). The flow's `logicalStatus` is dynamically evaluated based on conditions (`all(tasks).status == 'done'`, `exist(feedback).status != 'done' -> blocked`, etc.).

---

## Agent Usage & Workflow

### 1. Registering & Managing Work Items
- **Add work item:**
  ```bash
  twerk item add <slug> --tracker atlfin --key KGD-12 --type bug Użytkownik nie może się zarejestrować
  ```
- **Transition item:**
  ```bash
  # Start work:
  twerk item transition <slug> in_progress [log_file]

  # Block item:
  twerk item transition <slug> blocked --reason "Oczekiwanie na testy" --blocked-by other-task

  # Finish item:
  twerk item transition <slug> done [log_file]
  ```
- **Iterate on rejected task:**
  ```bash
  twerk item iterate <slug> --notes "Odrzucono w review: brak obsługi błędu 500"
  ```
- **Inspect items:**
  ```bash
  twerk item list
  twerk item show <slug>
  twerk item find --tracker atlfin --key KGD-12
  ```

### 2. Workflow Synchronization & Tracking (`twerk flow`)
- **Sync flow from tracker (e.g. YouTrack):**
  ```bash
  twerk flow sync KGD KGD-15
  ```
  Automatically fetches the story, parent epic, and all linked subtasks/tests/bugs, registers corresponding Kanban items, builds the `KGDStoryFlow` and parent `KGDFlow`, and computes `logicalStatus`.

- **Review flows:**
  ```bash
  twerk flow list
  twerk flow show kgd-15
  twerk flow check kgd-15
  ```

- **Register custom flow definitions:**
  ```bash
  twerk flow register /path/to/flowdef.yaml
  ```
"""
