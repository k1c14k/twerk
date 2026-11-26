SKILL_GUIDE_TEXT = """# Twerk - Work Item & Task Management CLI for AI Coding Agents

`twerk` is a local task registration and transition management tool designed to track work items, bug investigations, reproductions, and fixes with auditable log artifacts directly in the repository workspace.

## Key Storage Concepts
- Default root directory: `./twerked` (can be overridden via `--dir <path>` or environment variable `TWERK_DIR`).
- **`items.yaml`**: The central index listing all work items, their slugs, tracker keys, types, current states, and modification dates.
- **`{slug}.yaml`**: A dedicated YAML file per work item containing its full metadata and chronological state transition history.
- **`./twerked/{slug}/`**: A dedicated subfolder for each work item where all associated log files (e.g. `confirmation_log.md`, `testing_log.md`, reproduction scripts) are permanently archived upon transition.

---

## Agent Usage & Best Practices

As an autonomous AI agent working on codebases, use `twerk` throughout your lifecycle:

### 1. Registering a Work Item (`twerk item add`)
When starting work on an issue, bug, or feature, create a corresponding work item:
```bash
twerk item add <slug> --tracker <tracker_profile> --key <issue_key> --type <type> --state created <description>
```
*Example:*
```bash
twerk item add create-user-setup-bug --tracker atlfin --key KGD-12 --type bug --state created Użytkownik nie może się zarejestrować używając maila w domenie @hotmail.com
```
- If `--tracker` and `--key` match an issue in YouTrack, `twerk` can automatically fetch or cross-reference issue metadata.
- A clean, kebab-case `slug` should be chosen, e.g. `reproduce-500-on-opening-balance`.

### 2. Transitioning with Audit Logs (`twerk item transition`)
State transitions should be accompanied by structured markdown artifacts documenting what was done and verified.

```bash
twerk item transition <slug> <new_state> [path_to_log_file] [--notes "Optional notes"]
```

#### Typical Agent Lifecycle & Log Types:
1. **Confirmation / Reproduction (`confirmed`):**
   - Reproduce the bug with a minimal script or test.
   - Generate a markdown report: `confirmation_log.md` (detailing environment, steps to reproduce, actual vs expected result, and root cause analysis).
   - Execute:
     ```bash
     twerk item transition create-user-setup-bug confirmed ./path/to/confirmation_log.md
     ```
   - `twerk` will automatically copy `confirmation_log.md` into `./twerked/create-user-setup-bug/confirmation_log.md` and record the transition.

2. **In Progress (`in_progress`):**
   - When beginning the implementation of the fix or feature.
   - Execute:
     ```bash
     twerk item transition create-user-setup-bug in_progress
     ```

3. **Testing & Verification (`fixed` / `verified`):**
   - Run tests, compile checks, and verification commands.
   - Save output into `testing_log.md`.
   - Execute:
     ```bash
     twerk item transition create-user-setup-bug fixed ./path/to/testing_log.md
     ```

### 3. Reviewing Status (`twerk item list`, `twerk item show` & `twerk item find`)
- To list all tracked work items and their current states:
  ```bash
  twerk item list
  ```
- To inspect a specific work item, its transitions, and attached artifacts:
  ```bash
  twerk item show <slug>
  ```
- To look up a work item by its issue key and tracker:
  ```bash
  twerk item find --tracker atlfin --key KGD-12
  ```
  Returns the same detailed view as `twerk item show` if found, or an error if not found.

### 4. Configuring Trackers (`twerk tracker add`)
Configure issue tracker profiles (e.g. YouTrack, Jira):
```bash
twerk tracker add atlfin --type youtrack --project KGD
```
- Available tracker commands: `twerk tracker add`, `twerk tracker list`, `twerk tracker show <name>`, `twerk tracker remove <name>`.
- Configured trackers are stored in `./twerked/trackers.yaml`.

---

## CLI Options Summary
- `--dir / -d <path>`: Specify custom twerk directory (defaults to `./twerked`).
- `--tracker / -t <name>`: Tracker profile name (e.g. `atlfin`).
- `--key / -k <key>`: Issue key in tracker (e.g. `KGD-12`).
- `--type <type>`: Work item type (`bug`, `feature`, `task`, etc.).
- `--state / -s <state>`: Initial state for add command (defaults to `created`).
- `--json`: Output item details or list in JSON format for easy programmatic parsing.
"""
