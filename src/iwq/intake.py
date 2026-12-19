"""Shared intake facade, Markdown frontmatter parser, watch-folder ingestion, and $EDITOR handoff."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Sequence

from .models import ALLOWED_PROFILES, IwqError, ValidationError
from .store import IdeaStore


def _parse_list_value(raw: str) -> list[str]:
    val = raw.strip()
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        return [item.strip().strip("'\"") for item in inner.split(",") if item.strip().strip("'\"")]
    return [item.strip().strip("'\"") for item in val.split(",") if item.strip().strip("'\"")]


def _unquote(raw: str) -> str:
    val = raw.strip()
    if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
        return val[1:-1]
    return val


def parse_idea_markdown(text: str, fallback_title: str = "Untitled Idea") -> dict[str, Any]:
    """Parse optional YAML-style `---` frontmatter and Markdown spec body using stdlib only."""
    lines = text.splitlines()
    meta: dict[str, str] = {}
    list_meta: dict[str, list[str]] = {}
    current_list_key: str | None = None
    body_lines = lines

    if lines and lines[0].strip() == "---":
        end_idx: int | None = None
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                end_idx = i
                break
        if end_idx is not None:
            for fm_line in lines[1:end_idx]:
                stripped = fm_line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                if current_list_key is not None and (stripped.startswith("- ") or stripped == "-"):
                    raw_item = stripped[1:].strip()
                    if not (raw_item.startswith('"') or raw_item.startswith("'")):
                        raw_item = raw_item.split(" #", 1)[0].strip()
                    val = _unquote(raw_item)
                    if val:
                        list_meta.setdefault(current_list_key, []).append(val)
                    continue
                if ":" in stripped:
                    key, raw_val = stripped.split(":", 1)
                    k = key.strip().lower()
                    v = raw_val.strip()
                    meta[k] = v
                    if v == "":
                        current_list_key = k
                        list_meta.setdefault(k, [])
                    else:
                        current_list_key = None
                else:
                    current_list_key = None
            body_lines = lines[end_idx + 1 :]

    body = "\n".join(body_lines).lstrip("\n")
    title = _unquote(meta["title"]) if "title" in meta and _unquote(meta["title"]) else ""
    if not title:
        for line in body_lines:
            s = line.strip()
            if s.startswith("# "):
                title = s[2:].strip()
                break
    if not title:
        title = fallback_title

    priority = 50
    if "priority" in meta:
        try:
            priority = max(0, min(100, int(_unquote(meta["priority"]))))
        except ValueError:
            priority = 50

    profile_raw = _unquote(meta.get("profile") or meta.get("target_profile") or "auto")
    target_profile = profile_raw if profile_raw in ALLOWED_PROFILES else "auto"

    max_attempts = 3
    if "max_attempts" in meta:
        try:
            max_attempts = max(1, int(_unquote(meta["max_attempts"])))
        except ValueError:
            max_attempts = 3

    tags = (
        list_meta["tags"]
        if list_meta.get("tags")
        else (_parse_list_value(meta["tags"]) if "tags" in meta else [])
    )
    capabilities_required = (
        list_meta.get("caps")
        or list_meta.get("capabilities_required")
        or _parse_list_value(meta.get("caps") or meta.get("capabilities_required") or "")
    )

    return {
        "title": title[:160],
        "spec_markdown": body.strip() or text.strip(),
        "priority": priority,
        "target_profile": target_profile,
        "repo_target": _unquote(meta.get("repo") or meta.get("repo_target") or ""),
        "tags": tags,
        "capabilities_required": capabilities_required,
        "max_attempts": max_attempts,
        "idempotency_key": _unquote(meta["idempotency_key"]) if "idempotency_key" in meta else None,
    }


def _urlopen_loopback_safe(req: urllib.request.Request, timeout: float) -> Any:
    hostname = urllib.parse.urlparse(req.full_url).hostname
    if hostname in {"127.0.0.1", "localhost", "::1"}:
        return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


class IntakeClient:
    """Unified queue client operating against either local SQLite (`db_path`) or `iwq-httpd` (`base_url`)."""

    def __init__(
        self,
        *,
        db_path: str | Path | None = None,
        base_url: str | None = None,
        timeout: float = 5.0,
    ) -> None:
        self.base_url = base_url.rstrip("/") if base_url else None
        self.timeout = timeout
        self.store = None if self.base_url else IdeaStore(db_path=db_path)

    @property
    def mode(self) -> str:
        return "http" if self.base_url else "sqlite"

    def _http(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        assert self.base_url is not None
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        if payload is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with _urlopen_loopback_safe(req, timeout=self.timeout) as resp:
                return dict(json.loads(resp.read().decode("utf-8")))
        except urllib.error.HTTPError as err:
            try:
                raw = err.read().decode("utf-8", errors="replace")
            finally:
                err.close()
            try:
                msg = str(json.loads(raw).get("error", raw))
            except json.JSONDecodeError:
                msg = raw
            raise IwqError(f"HTTP {err.code}: {msg}") from err
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise IwqError(f"iwq-httpd unreachable ({url}): {exc}") from exc

    def init_store(self) -> dict[str, Any]:
        if self.store is not None:
            self.store.init_db()
            return {"ok": True, "db_path": str(self.store.db_path)}
        return self.doctor()

    def enqueue(
        self,
        *,
        title: str,
        spec_markdown: str = "",
        priority: int = 50,
        target_profile: str = "auto",
        repo_target: str = "",
        tags: Sequence[str] = (),
        capabilities_required: Sequence[str] = (),
        max_attempts: int = 3,
        idempotency_key: str | None = None,
        actor: str = "intake",
    ) -> tuple[dict[str, Any], bool]:
        if self.store is not None:
            item, dedup = self.store.enqueue(
                title=title,
                spec_markdown=spec_markdown,
                priority=priority,
                target_profile=target_profile,
                repo_target=repo_target,
                tags=tags,
                capabilities_required=capabilities_required,
                max_attempts=max_attempts,
                idempotency_key=idempotency_key,
                actor=actor,
            )
            return item.to_dict(), dedup

        payload: dict[str, Any] = {
            "title": title,
            "spec_markdown": spec_markdown,
            "priority": int(priority),
            "target_profile": target_profile,
            "repo_target": repo_target,
            "tags": list(tags),
            "capabilities_required": list(capabilities_required),
            "max_attempts": int(max_attempts),
            "actor": actor,
        }
        if idempotency_key:
            payload["idempotency_key"] = idempotency_key
        res = self._http("POST", "/v1/ideas", payload)
        return dict(res["idea"]), bool(res.get("deduplicated", False))

    def list_ideas(self, *, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        if self.store is not None:
            return [i.to_dict() for i in self.store.list_ideas(status=status, limit=limit)]
        qs: dict[str, str] = {"limit": str(limit)}
        if status:
            qs["status"] = status
        res = self._http("GET", f"/v1/ideas?{urllib.parse.urlencode(qs)}")
        return [dict(i) for i in res.get("ideas", [])]

    def get_idea(self, idea_id: str) -> dict[str, Any]:
        if self.store is not None:
            return self.store.get_idea(idea_id).to_dict()
        return dict(self._http("GET", f"/v1/ideas/{urllib.parse.quote(idea_id)}")["idea"])

    def list_events(self, *, idea_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        if self.store is not None:
            return [e.to_dict() for e in self.store.list_events(idea_id=idea_id, limit=limit)]
        if idea_id:
            res = self._http(
                "GET",
                f"/v1/ideas/{urllib.parse.quote(idea_id)}/events?limit={int(limit)}",
            )
            return [dict(e) for e in res.get("events", [])]
        # Global recent events across listed ideas when using HTTP without idea_id
        events: list[dict[str, Any]] = []
        for item in self.list_ideas(limit=25):
            sub = self._http(
                "GET",
                f"/v1/ideas/{urllib.parse.quote(str(item['idea_id']))}/events?limit=20",
            )
            events.extend(dict(e) for e in sub.get("events", []))
        events.sort(key=lambda e: int(e.get("event_id", 0)), reverse=True)
        return events[:limit]

    def cancel(self, *, idea_id: str, reason: str = "", actor: str = "operator") -> dict[str, Any]:
        if self.store is not None:
            return self.store.cancel(idea_id=idea_id, reason=reason, actor=actor).to_dict()
        res = self._http(
            "POST",
            f"/v1/ideas/{urllib.parse.quote(idea_id)}/cancel",
            {"reason": reason, "actor": actor},
        )
        return dict(res["idea"])

    def reap_expired(self, *, actor: str = "reaper") -> dict[str, list[str]]:
        if self.store is not None:
            return self.store.reap_expired(actor=actor)
        res = self._http("POST", "/v1/reap", {"actor": actor})
        return {
            "requeued": list(res.get("requeued", [])),
            "dead_lettered": list(res.get("dead_lettered", [])),
        }

    def doctor(self) -> dict[str, Any]:
        if self.store is not None:
            return self.store.doctor()
        return self._http("GET", "/health")


def ingest_path(client: IntakeClient, path: str | Path) -> list[dict[str, Any]]:
    """Ingest a Markdown file or directory of `*.md` files into IWQ idempotently."""
    target = Path(os.path.expanduser(str(path)))
    if not target.exists():
        raise ValidationError(f"ingest path does not exist: {target}")

    files = [target] if target.is_file() else sorted(p for p in target.glob("*.md") if p.is_file())
    results: list[dict[str, Any]] = []
    for file_path in files:
        text = file_path.read_text(encoding="utf-8")
        if not text.strip():
            continue
        fallback_title = file_path.stem.replace("-", " ").replace("_", " ").strip() or "Untitled Idea"
        parsed = parse_idea_markdown(text, fallback_title=fallback_title)
        item, dedup = client.enqueue(
            title=parsed["title"],
            spec_markdown=parsed["spec_markdown"],
            priority=parsed["priority"],
            target_profile=parsed["target_profile"],
            repo_target=parsed["repo_target"],
            tags=parsed["tags"],
            capabilities_required=parsed["capabilities_required"],
            max_attempts=parsed["max_attempts"],
            idempotency_key=parsed["idempotency_key"],
            actor="ingest",
        )
        results.append({
            "file": str(file_path),
            "idea_id": item["idea_id"],
            "title": item["title"],
            "deduplicated": dedup,
        })
    return results


def watch_ingest(
    client: IntakeClient,
    path: str | Path,
    *,
    interval: float = 2.0,
    max_cycles: int | None = None,
) -> list[dict[str, Any]]:
    """Poll a Markdown file or directory and ingest new/modified files."""
    target = Path(os.path.expanduser(str(path)))
    if not target.exists():
        raise ValidationError(f"watch path does not exist: {target}")

    seen_stamps: dict[str, tuple[int, int]] = {}
    all_results: list[dict[str, Any]] = []
    cycles = 0

    try:
        while max_cycles is None or cycles < max_cycles:
            cycles += 1
            candidates = [target] if target.is_file() else sorted(p for p in target.glob("*.md") if p.is_file())
            for file_path in candidates:
                st = file_path.stat()
                stamp = (st.st_mtime_ns, st.st_size)
                key = str(file_path.resolve())
                if seen_stamps.get(key) == stamp:
                    continue
                seen_stamps[key] = stamp
                all_results.extend(ingest_path(client, file_path))
            if max_cycles is not None and cycles >= max_cycles:
                break
            time.sleep(max(0.05, interval))
    except KeyboardInterrupt:
        pass
    return all_results


def open_in_editor(initial_text: str = "") -> str:
    """Open $VISUAL/$EDITOR safely via argv (no shell=True) and return edited Markdown."""
    editor_cmd = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
    argv = shlex.split(editor_cmd)
    if not argv:
        argv = ["vi"]

    fd, tmp_name = tempfile.mkstemp(prefix="iwq-idea-", suffix=".md")
    try:
        os.chmod(tmp_name, 0o600)
        os.write(fd, initial_text.encode("utf-8"))
        os.close(fd)
        proc = subprocess.run([*argv, tmp_name], check=False)
        if proc.returncode != 0:
            raise IwqError(f"editor exited with status {proc.returncode}")
        return Path(tmp_name).read_text(encoding="utf-8")
    finally:
        Path(tmp_name).unlink(missing_ok=True)
