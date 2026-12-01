from __future__ import annotations

import json
import shutil
import subprocess
from typing import Optional, Dict, Any, List, Tuple


DEFAULT_YOUTRACK_STATE_MAP: Dict[str, str] = {
    "to_do": "Open",
    "in_progress": "In Progress",
    "done": "Fixed",
    "blocked": "To be discussed",
}


def is_youtrack_available() -> bool:
    return shutil.which("youtrack") is not None


def fetch_issue_data(key: str, tracker: Optional[str] = None) -> Optional[Dict[str, Any]]:
    if not is_youtrack_available():
        return None

    cmd = ["youtrack", "issue", "view", key, "-j"]
    if tracker:
        cmd.extend(["-s", tracker])

    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        data = json.loads(res.stdout)
        return data
    except Exception:
        # Fallback to raw API if standard view failed or needs customFields
        try:
            raw_path = f"/api/issues/{key}?fields=idReadable,summary,description,customFields(name,value(name))"
            raw_cmd = ["youtrack", "raw", raw_path]
            if tracker:
                raw_cmd.extend(["-s", tracker])
            res_raw = subprocess.run(raw_cmd, capture_output=True, text=True, check=True)
            return json.loads(res_raw.stdout)
        except Exception:
            return None


def fetch_issue_links(key: str, tracker: Optional[str] = None) -> List[Dict[str, Any]]:
    if not is_youtrack_available():
        return []

    raw_path = (
        f"/api/issues/{key}/links"
        "?fields=direction,linkType(name,sourceToTarget,targetToSource),"
        "issues(idReadable,summary,description,customFields(name,value(name)))"
    )
    cmd = ["youtrack", "raw", raw_path]
    if tracker:
        cmd.extend(["-s", tracker])

    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        data = json.loads(res.stdout)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def update_issue_state(
    key: str, target_state: str, tracker: Optional[str] = None
) -> Tuple[bool, str]:
    """Updates an issue's State field in YouTrack via the youtrack CLI."""
    if not is_youtrack_available():
        return False, "Narzędzie 'youtrack' CLI nie jest dostępne w PATH."

    cmd = ["youtrack", "issue", "field", "set", key, "State", target_state]
    if tracker:
        cmd.extend(["-s", tracker])

    try:
        subprocess.run(cmd, capture_output=True, text=True, check=True)
        return True, f"Zaktualizowano stan {key} w YouTrack na '{target_state}'."
    except subprocess.CalledProcessError as first_err:
        # Fallback to youtrack issue command
        query = f"State {{{target_state}}}" if " " in target_state else f"State {target_state}"
        fallback_cmd = ["youtrack", "issue", "command", key, query]
        if tracker:
            fallback_cmd.extend(["-s", tracker])
        try:
            subprocess.run(fallback_cmd, capture_output=True, text=True, check=True)
            return True, f"Zaktualizowano stan {key} w YouTrack na '{target_state}'."
        except subprocess.CalledProcessError as second_err:
            err_msg = (second_err.stderr or first_err.stderr or str(second_err)).strip()
            return False, f"Nie udało się zaktualizować stanu {key} w YouTrack: {err_msg}"


def add_issue_comment(
    key: str, text: str, tracker: Optional[str] = None
) -> Tuple[bool, str]:
    """Adds a comment to an issue in YouTrack via the youtrack CLI."""
    if not is_youtrack_available():
        return False, "Narzędzie 'youtrack' CLI nie jest dostępne w PATH."

    cmd = ["youtrack", "issue", "comment", "create", key, "--text", text]
    if tracker:
        cmd.extend(["-s", tracker])

    try:
        subprocess.run(cmd, capture_output=True, text=True, check=True)
        return True, f"Dodano komentarz do {key} w YouTrack."
    except subprocess.CalledProcessError as e:
        err_msg = (e.stderr or str(e)).strip()
        return False, f"Nie udało się dodać komentarza do {key} w YouTrack: {err_msg}"


def extract_issue_info(data: Dict[str, Any]) -> Dict[str, Optional[str]]:
    summary = data.get("summary")
    description = data.get("description")
    issue_type = None
    state = None

    custom_fields = data.get("customFields", [])
    if isinstance(custom_fields, list):
        for cf in custom_fields:
            if not isinstance(cf, dict):
                continue
            name = cf.get("name", "").lower()
            val = cf.get("value")
            val_name = val.get("name") if isinstance(val, dict) else (val if isinstance(val, str) else None)
            if name == "type":
                issue_type = val_name
            elif name == "state":
                state = val_name

    return {
        "summary": summary,
        "description": description,
        "type": issue_type,
        "state": state,
    }


def find_instance_url(name: str) -> Optional[str]:
    if not is_youtrack_available():
        return None
    try:
        res = subprocess.run(["youtrack", "instance", "list"], capture_output=True, text=True, check=True)
        for line in res.stdout.splitlines():
            parts = line.strip().split()
            if parts and parts[0] in ("✓", "*"):
                parts = parts[1:]
            if len(parts) >= 2 and parts[0].lower() == name.lower():
                return parts[1]
    except Exception:
        pass
    return None
