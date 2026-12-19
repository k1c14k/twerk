from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_GITHUB_STATE_MAP: Dict[str, str] = {
    "to_do": "open",
    "in_progress": "open",
    "done": "closed",
    "blocked": "open",
}

_GH_ISSUE_URL_RE = re.compile(
    r"https?://github\.com/(?P<repo>[^/\s]+/[^/\s]+)/issues/(?P<num>\d+)",
    re.IGNORECASE,
)
_GH_REPO_URL_RE = re.compile(
    r"https?://github\.com/(?P<repo>[^/\s]+/[^/\s/.]+?)(?:\.git)?(?:/.*)?$",
    re.IGNORECASE,
)
_GH_REPO_HASH_RE = re.compile(r"^(?P<repo>[^/\s#]+/[^/\s#]+)#(?P<num>\d+)$")
_GH_PREFIX_NUM_RE = re.compile(r"^(?:[A-Za-z][A-Za-z0-9_]*[-#])?#?(?P<num>\d+)$")
_GH_MILESTONE_URL_RE = re.compile(
    r"https?://github\.com/(?P<repo>[^/\s]+/[^/\s]+)/milestone/(?P<num>\d+)",
    re.IGNORECASE,
)
_GH_SSH_REMOTE_RE = re.compile(
    r"(?:git@|ssh://git@)github\.com[:/](?P<repo>[^/\s]+/[^/\s/.]+?)(?:\.git)?$",
    re.IGNORECASE,
)
_PR_URL_RE = re.compile(
    r"^https?://[^\s]+/(?:pull|pulls|merge_requests|pull-requests)/\d+(?:[/?#].*)?$",
    re.IGNORECASE,
)


def is_valid_pr_url(url: Optional[str]) -> bool:
    if not url or not isinstance(url, str):
        return False
    return bool(_PR_URL_RE.match(url.strip()))


def resolve_github_repo_from_git_dir(repo_path: Optional[Path | str]) -> Optional[str]:
    """Resolves GitHub 'owner/repo' from a local git repository's 'origin' remote URL."""
    if not repo_path:
        return None
    p = Path(repo_path)
    if not p.exists():
        return None
    try:
        res = subprocess.run(
            ["git", "-C", str(p), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            check=True,
        )
        remote = res.stdout.strip()
    except Exception:
        return None

    m_ssh = _GH_SSH_REMOTE_RE.match(remote)
    if m_ssh:
        return m_ssh.group("repo")
    return extract_repo_from_url(remote)


def find_github_pr_for_branch(
    branch: str,
    repo: Optional[str] = None,
    cwd: Optional[Path | str] = None,
) -> Optional[Dict[str, Any]]:
    """Finds an OPEN or MERGED GitHub Pull Request for the given head branch via `gh pr list`."""
    if not is_gh_available() or not branch:
        return None

    cmd = [
        "gh",
        "pr",
        "list",
        "--head",
        branch,
        "--state",
        "all",
        "--limit",
        "10",
        "--json",
        "number,url,state,title,baseRefName,headRefName",
    ]
    if repo:
        cmd.extend(["-R", repo])

    try:
        res = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd and Path(cwd).exists() else None,
            capture_output=True,
            text=True,
            check=True,
        )
        prs = json.loads(res.stdout)
        if not isinstance(prs, list) or not prs:
            return None
    except Exception:
        return None

    # Prefer OPEN PR, then MERGED PR; ignore CLOSED (unmerged) PRs
    for preferred_state in ("OPEN", "MERGED"):
        for pr in prs:
            if str(pr.get("state") or "").upper() == preferred_state and pr.get("url"):
                return pr
    return None


def create_github_pr(
    *,
    branch: str,
    base_branch: str,
    title: str,
    body: str,
    repo: Optional[str] = None,
    cwd: Optional[Path | str] = None,
    draft: bool = False,
) -> Tuple[bool, Optional[str], str]:
    """Creates a GitHub Pull Request via `gh pr create` and returns (ok, pr_url, message)."""
    if not is_gh_available():
        return False, None, "Narzędzie 'gh' CLI nie jest dostępne w PATH."

    cmd = [
        "gh",
        "pr",
        "create",
        "--base",
        base_branch,
        "--head",
        branch,
        "--title",
        title,
        "--body",
        body,
    ]
    if draft:
        cmd.append("--draft")
    if repo:
        cmd.extend(["-R", repo])

    try:
        res = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd and Path(cwd).exists() else None,
            capture_output=True,
            text=True,
            check=True,
        )
        out = (res.stdout or "").strip()
        url_match = re.search(r"https?://[^\s]+/pull/\d+", out)
        pr_url = url_match.group(0) if url_match else (out.splitlines()[-1].strip() if out else None)
        if pr_url and is_valid_pr_url(pr_url):
            return True, pr_url, f"Utworzono Pull Request: {pr_url}"
        return True, pr_url, out or "Utworzono Pull Request."
    except subprocess.CalledProcessError as e:
        err_msg = (e.stderr or e.stdout or str(e)).strip()
        # If PR already exists, recover its URL cleanly
        url_match = re.search(r"https?://[^\s]+/pull/\d+", err_msg)
        if url_match and "already exists" in err_msg.lower():
            return True, url_match.group(0), f"Pull Request już istnieje: {url_match.group(0)}"
        return False, None, f"Nie udało się utworzyć Pull Requesta w GitHub: {err_msg}"


def is_gh_available() -> bool:
    return shutil.which("gh") is not None


def extract_repo_from_url(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    m = _GH_REPO_URL_RE.match(url.strip())
    return m.group("repo") if m else None


def resolve_github_repo(
    project: Optional[str] = None,
    url: Optional[str] = None,
    key: Optional[str] = None,
) -> Optional[str]:
    """Resolves GitHub 'owner/repo' from issue key, tracker project, or tracker URL."""
    if key:
        k = key.strip()
        m_url = _GH_ISSUE_URL_RE.match(k)
        if m_url:
            return m_url.group("repo")
        m_ms_url = _GH_MILESTONE_URL_RE.match(k)
        if m_ms_url:
            return m_ms_url.group("repo")
        m_hash = _GH_REPO_HASH_RE.match(k)
        if m_hash:
            return m_hash.group("repo")

    if project and "/" in project.strip():
        return project.strip()

    from_url = extract_repo_from_url(url)
    if from_url:
        return from_url

    return None


def parse_github_issue_ref(
    key: str, default_repo: Optional[str] = None
) -> Tuple[Optional[str], Optional[int]]:
    """Parses issue references like '#6', '6', 'GOMUD-6', 'owner/repo#6', or GitHub issue URL."""
    k = key.strip()
    m_url = _GH_ISSUE_URL_RE.match(k)
    if m_url:
        return m_url.group("repo"), int(m_url.group("num"))

    m_hash = _GH_REPO_HASH_RE.match(k)
    if m_hash:
        return m_hash.group("repo"), int(m_hash.group("num"))

    m_num = _GH_PREFIX_NUM_RE.match(k)
    if m_num:
        return default_repo, int(m_num.group("num"))

    return default_repo, None


def parse_github_milestone_ref(key: str) -> Optional[str]:
    """Recognizes milestone references like 'milestone:3', 'm3', 'M3', or GitHub milestone URL."""
    k = key.strip()
    m_url = _GH_MILESTONE_URL_RE.match(k)
    if m_url:
        return m_url.group("num")

    lower = k.lower()
    if lower.startswith("milestone:"):
        val = k.split(":", 1)[1].strip()
        return val or None

    m_short = re.match(r"^m-?(\d+)$", lower)
    if m_short:
        return m_short.group(1)

    return None


def fetch_github_issue(
    key: str, repo: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """Fetches a single GitHub issue via `gh issue view`."""
    if not is_gh_available():
        return None

    resolved_repo, num = parse_github_issue_ref(key, default_repo=repo)
    if num is None:
        return None

    fields = "number,title,body,state,stateReason,labels,milestone,assignees,url,comments"
    cmd = ["gh", "issue", "view", str(num), "--json", fields]
    if resolved_repo:
        cmd.extend(["-R", resolved_repo])

    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        return json.loads(res.stdout)
    except Exception:
        return None


def fetch_github_sub_issues(issue_number: int, repo: str) -> List[Dict[str, Any]]:
    """Fetches GitHub sub-issues for a parent issue via REST API (returns [] if none/unsupported)."""
    if not is_gh_available() or not repo:
        return []

    cmd = ["gh", "api", f"repos/{repo}/issues/{issue_number}/sub_issues"]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        data = json.loads(res.stdout)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def fetch_github_milestone(
    milestone_ref: str, repo: str
) -> Optional[Dict[str, Any]]:
    """Fetches a GitHub milestone by number or title via `gh api`."""
    if not is_gh_available() or not repo:
        return None

    cmd = ["gh", "api", f"repos/{repo}/milestones?state=all&per_page=100"]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        milestones = json.loads(res.stdout)
        if not isinstance(milestones, list):
            return None
    except Exception:
        return None

    ref_clean = milestone_ref.strip()
    ref_lower = ref_clean.lower()

    for m in milestones:
        if str(m.get("number", "")) == ref_clean:
            return m
    for m in milestones:
        if str(m.get("title", "")).strip().lower() == ref_lower:
            return m
    for m in milestones:
        if str(m.get("title", "")).strip().lower().startswith(ref_lower):
            return m
    return None


def fetch_github_milestone_issues(
    milestone_title: str, repo: str
) -> List[Dict[str, Any]]:
    """Lists all issues (open & closed) belonging to a GitHub milestone."""
    if not is_gh_available() or not repo:
        return []

    fields = "number,title,body,state,stateReason,labels,milestone,url"
    cmd = [
        "gh",
        "issue",
        "list",
        "-R",
        repo,
        "--state",
        "all",
        "--milestone",
        milestone_title,
        "--limit",
        "100",
        "--json",
        fields,
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        data = json.loads(res.stdout)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def extract_github_issue_info(data: Dict[str, Any]) -> Dict[str, Any]:
    """Normalizes GitHub issue JSON (from `gh issue view/list` or REST API) into standard fields."""
    number = data.get("number")
    title = data.get("title")
    body = (data.get("body") or "").strip()
    url = data.get("url") or data.get("html_url")
    raw_state = str(data.get("state") or "OPEN").strip().lower()

    raw_labels = data.get("labels") or []
    labels: List[str] = []
    for lbl in raw_labels:
        if isinstance(lbl, dict) and lbl.get("name"):
            labels.append(str(lbl["name"]))
        elif isinstance(lbl, str) and lbl:
            labels.append(lbl)

    labels_lower = {l.strip().lower() for l in labels}

    # Infer work item type from GitHub labels
    if labels_lower & {"bug", "defect"}:
        issue_type = "bug"
    elif labels_lower & {"test", "testing", "qa"}:
        issue_type = "testScenario"
    elif labels_lower & {"review"}:
        issue_type = "review"
    elif labels_lower & {"feature", "enhancement"}:
        issue_type = "feature"
    else:
        issue_type = "code"

    # Determine effective tracker state from GitHub state + optional workflow labels
    if raw_state == "closed":
        effective_state = "closed"
    elif labels_lower & {"in progress", "in-progress", "in_progress", "wip"}:
        effective_state = "in_progress"
    elif labels_lower & {"blocked"}:
        effective_state = "blocked"
    else:
        effective_state = "open"

    return {
        "number": number,
        "key": f"#{number}" if number is not None else None,
        "summary": title,
        "description": body or None,
        "type": issue_type,
        "state": effective_state,
        "raw_state": raw_state.upper(),
        "labels": labels,
        "milestone": data.get("milestone"),
        "url": url,
    }


def update_github_issue_state(
    key: str, target_state: str, repo: Optional[str] = None
) -> Tuple[bool, str]:
    """Updates a GitHub issue state (open/closed) and optional +label:<name> via `gh` CLI."""
    if not is_gh_available():
        return False, "Narzędzie 'gh' CLI nie jest dostępne w PATH."

    resolved_repo, num = parse_github_issue_ref(key, default_repo=repo)
    if num is None:
        return False, f"Nieprawidłowy klucz zgłoszenia GitHub: '{key}'."

    repo_args = ["-R", resolved_repo] if resolved_repo else []

    # Support optional '+label:<name>' suffix or standalone 'label:<name>'
    parts = [p.strip() for p in target_state.split("+") if p.strip()]
    base_action: Optional[str] = None
    labels_to_add: List[str] = []
    for part in parts:
        if part.lower().startswith("label:"):
            lbl = part.split(":", 1)[1].strip()
            if lbl:
                labels_to_add.append(lbl)
        elif base_action is None:
            base_action = part.lower()

    messages: List[str] = []

    if base_action in ("closed", "close", "closed:completed", "completed"):
        cmd = ["gh", "issue", "close", str(num), "--reason", "completed", *repo_args]
        try:
            subprocess.run(cmd, capture_output=True, text=True, check=True)
            messages.append(f"Zamknięto issue #{num} (completed)")
        except subprocess.CalledProcessError as e:
            err_msg = (e.stderr or e.stdout or str(e)).strip()
            if "already closed" in err_msg.lower():
                messages.append(f"Issue #{num} jest już zamknięte")
            else:
                return False, f"Nie udało się zamknąć issue #{num} w GitHub: {err_msg}"
    elif base_action in ("closed:not_planned", "not_planned", "wontfix"):
        cmd = ["gh", "issue", "close", str(num), "--reason", "not planned", *repo_args]
        try:
            subprocess.run(cmd, capture_output=True, text=True, check=True)
            messages.append(f"Zamknięto issue #{num} (not planned)")
        except subprocess.CalledProcessError as e:
            err_msg = (e.stderr or e.stdout or str(e)).strip()
            if "already closed" in err_msg.lower():
                messages.append(f"Issue #{num} jest już zamknięte")
            else:
                return False, f"Nie udało się zamknąć issue #{num} w GitHub: {err_msg}"
    elif base_action in ("open", "reopen"):
        # Avoid unnecessary reopen error if already open
        current = fetch_github_issue(str(num), repo=resolved_repo)
        if current and str(current.get("state", "")).upper() == "OPEN":
            messages.append(f"Issue #{num} jest otwarte (open)")
        else:
            cmd = ["gh", "issue", "reopen", str(num), *repo_args]
            try:
                subprocess.run(cmd, capture_output=True, text=True, check=True)
                messages.append(f"Ponownie otwarto issue #{num} (open)")
            except subprocess.CalledProcessError as e:
                err_msg = (e.stderr or e.stdout or str(e)).strip()
                if "already open" in err_msg.lower():
                    messages.append(f"Issue #{num} jest już otwarte")
                else:
                    return False, f"Nie udało się otworzyć issue #{num} w GitHub: {err_msg}"
    elif base_action is not None:
        return False, f"Nieobsługiwany docelowy stan GitHub: '{target_state}'."

    if labels_to_add:
        edit_cmd = ["gh", "issue", "edit", str(num), *repo_args]
        for lbl in labels_to_add:
            edit_cmd.extend(["--add-label", lbl])
        try:
            subprocess.run(edit_cmd, capture_output=True, text=True, check=True)
            messages.append(f"dodano etykiety: {', '.join(labels_to_add)}")
        except subprocess.CalledProcessError as e:
            err_msg = (e.stderr or e.stdout or str(e)).strip()
            return False, f"Nie udało się zaktualizować etykiet dla #{num} w GitHub: {err_msg}"

    return True, "; ".join(messages) if messages else f"Zsynchronizowano #{num} w GitHub."


def add_github_issue_comment(
    key: str, text: str, repo: Optional[str] = None
) -> Tuple[bool, str]:
    """Adds a comment to a GitHub issue via `gh issue comment`."""
    if not is_gh_available():
        return False, "Narzędzie 'gh' CLI nie jest dostępne w PATH."

    resolved_repo, num = parse_github_issue_ref(key, default_repo=repo)
    if num is None:
        return False, f"Nieprawidłowy klucz zgłoszenia GitHub: '{key}'."

    cmd = ["gh", "issue", "comment", str(num), "--body", text]
    if resolved_repo:
        cmd.extend(["-R", resolved_repo])

    try:
        subprocess.run(cmd, capture_output=True, text=True, check=True)
        return True, f"Dodano komentarz do #{num} w GitHub."
    except subprocess.CalledProcessError as e:
        err_msg = (e.stderr or e.stdout or str(e)).strip()
        return False, f"Nie udało się dodać komentarza do #{num} w GitHub: {err_msg}"
