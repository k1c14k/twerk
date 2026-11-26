# twerk

CLI tool for tracking work items, bug investigations, reproductions, and fixes with auditable log artifacts directly in developer workspaces.

## Features
- **Local file-based tracking**: Default directory `./twerked` (or configurable via `--dir` / `TWERK_DIR`).
- **Index & Work Item isolation**:
  - `items.yaml`: Central catalog/index of all tasks.
  - `{slug}.yaml`: Detailed task lifecycle with state transitions and references.
  - `{slug}/`: Dedicated directory storing logs and artifacts (`confirmation_log.md`, `testing_log.md`, etc.).
- **Built for AI Coding Agents**:
  - Includes `twerk skill` to teach agents how to track, reproduce, transition, and document tasks.
  - Integration with YouTrack CLI (`youtrack`) for issue metadata auto-enrichment.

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

### 1. Registering a work item
```bash
twerk item add create-user-setup-bug --tracker atlfin --key KGD-12 --type bug --state created Użytkownik nie może się zarejestrować używając maila w domenie @hotmail.com
```

### 2. Transitioning with an artifact
```bash
twerk item transition create-user-setup-bug confirmed /path/to/confirmation_log.md
```

### 3. Listing work items
```bash
twerk item list
# or with JSON output:
twerk item list --json
```

### 4. Finding & Viewing work item details
```bash
# View by slug:
twerk item show create-user-setup-bug

# Find by issue key & tracker:
twerk item find --tracker atlfin --key KGD-12
```

### 5. Configuring Trackers
```bash
# Add / configure tracker:
twerk tracker add atlfin --type youtrack --project KGD

# List configured trackers:
twerk tracker list

# Show tracker details:
twerk tracker show atlfin
```

### 6. AI Agent Guide
```bash
twerk skill
```
Or install local skill documentation:
```bash
twerk skill install
```

## Running Tests
```bash
uv run pytest
```
