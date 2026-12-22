"""Read-side HydraDB lineage projection, OpenCypher emitter, and local GraphRAG queries."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import IdeaItem, IwqError
from .store import IdeaStore

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_WORKER_EVENT_TYPES: frozenset[str] = frozenset({
    "claimed",
    "completed",
    "failed",
    "reaped",
    "heartbeat",
    "phase_changed",
})
_SHARED_LINEAGE_LABELS: frozenset[str] = frozenset({
    "Repository",
    "Tag",
    "Capability",
})
_LOOPBACK_HOSTS: frozenset[str] = frozenset({
    "127.0.0.1",
    "localhost",
    "::1",
})


def _validate_ident(value: str, kind: str) -> str:
    if not _IDENT_RE.match(value):
        raise ValueError(f"Invalid Cypher {kind}: {value!r}")
    return value


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _is_loopback_url(url: str) -> bool:
    host = urllib.parse.urlparse(url).hostname
    return host in _LOOPBACK_HOSTS


def escape_cypher_str(val: str) -> str:
    """Escape a string value for safe single-quoted OpenCypher literal embedding."""
    cleaned = val.replace("\x00", "")
    return (
        cleaned.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )


def _cypher_literal(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(value) if math.isfinite(value) else "null"
    if isinstance(value, str):
        return f"'{escape_cypher_str(value)}'"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_cypher_literal(item) for item in value) + "]"
    if isinstance(value, dict):
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"))
        return f"'{escape_cypher_str(encoded)}'"
    return f"'{escape_cypher_str(str(value))}'"


@dataclass(slots=True)
class LineageNode:
    """Typed node in the read-side lineage graph."""

    node_id: str
    label: str
    properties: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "label": self.label,
            "properties": dict(self.properties),
        }


@dataclass(slots=True)
class LineageEdge:
    """Directed typed relationship between two lineage nodes."""

    src_id: str
    dst_id: str
    rel_type: str
    properties: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "src_id": self.src_id,
            "dst_id": self.dst_id,
            "rel_type": self.rel_type,
            "properties": dict(self.properties),
        }


@dataclass(slots=True)
class LineageGraph:
    """In-memory lineage graph supporting deterministic export and local queries."""

    nodes: dict[str, LineageNode] = field(default_factory=dict)
    edges: list[LineageEdge] = field(default_factory=list)
    _edge_index: dict[tuple[str, str, str], int] = field(
        default_factory=dict,
        init=False,
        repr=False,
        compare=False,
    )

    def __post_init__(self) -> None:
        deduped: list[LineageEdge] = []
        self._edge_index = {}
        for edge in self.edges:
            key = (edge.src_id, edge.dst_id, edge.rel_type)
            if key in self._edge_index:
                deduped[self._edge_index[key]].properties.update(edge.properties)
            else:
                self._edge_index[key] = len(deduped)
                deduped.append(edge)
        self.edges = deduped

    def add_node(
        self,
        node_id: str,
        label: str,
        properties: dict[str, Any] | None = None,
    ) -> LineageNode:
        """Insert or update a lineage node."""
        props = dict(properties) if properties is not None else {}
        existing = self.nodes.get(node_id)
        if existing is not None:
            existing.label = label
            existing.properties.update(props)
            return existing
        node = LineageNode(node_id=node_id, label=label, properties=props)
        self.nodes[node_id] = node
        return node

    def add_edge(
        self,
        src_id: str,
        dst_id: str,
        rel_type: str,
        properties: dict[str, Any] | None = None,
    ) -> LineageEdge:
        """Insert or update a directed edge deduplicated by (src_id, dst_id, rel_type)."""
        props = dict(properties) if properties is not None else {}
        key = (src_id, dst_id, rel_type)
        idx = self._edge_index.get(key)
        if idx is not None:
            edge = self.edges[idx]
            edge.properties.update(props)
            return edge
        edge = LineageEdge(src_id=src_id, dst_id=dst_id, rel_type=rel_type, properties=props)
        self._edge_index[key] = len(self.edges)
        self.edges.append(edge)
        return edge

    def _resolve_idea_node_id(self, idea_id: str) -> str:
        if idea_id in self.nodes and self.nodes[idea_id].label == "Idea":
            return idea_id
        prefixed = f"idea:{idea_id}"
        return prefixed

    def query_idea_lineage(self, idea_id: str) -> dict[str, Any]:
        """Return direct edges and related ideas sharing repo, tag, or capability nodes."""
        node_id = self._resolve_idea_node_id(idea_id)
        node = self.nodes.get(node_id)
        if node is None or node.label != "Idea":
            return {
                "found": False,
                "idea_id": idea_id,
                "node": None,
                "outgoing": [],
                "incoming": [],
                "related_ideas": [],
            }

        outgoing: list[dict[str, Any]] = []
        incoming: list[dict[str, Any]] = []
        shared_targets: set[str] = set()

        for edge in self.edges:
            if edge.src_id == node_id:
                dst = self.nodes.get(edge.dst_id)
                entry = edge.to_dict()
                entry["node"] = dst.to_dict() if dst is not None else None
                outgoing.append(entry)
                if dst is not None and dst.label in _SHARED_LINEAGE_LABELS:
                    shared_targets.add(dst.node_id)
            elif edge.dst_id == node_id:
                src = self.nodes.get(edge.src_id)
                entry = edge.to_dict()
                entry["node"] = src.to_dict() if src is not None else None
                incoming.append(entry)

        outgoing.sort(key=lambda e: (e["rel_type"], e["dst_id"]))
        incoming.sort(key=lambda e: (e["rel_type"], e["src_id"]))

        related_map: dict[str, set[str]] = {}
        if shared_targets:
            for edge in self.edges:
                if edge.dst_id not in shared_targets or edge.src_id == node_id:
                    continue
                other = self.nodes.get(edge.src_id)
                if other is not None and other.label == "Idea":
                    related_map.setdefault(other.node_id, set()).add(edge.dst_id)

        related_ideas: list[dict[str, Any]] = []
        for other_id in sorted(related_map):
            other = self.nodes[other_id]
            related_ideas.append({
                "idea_id": str(other.properties.get("idea_id", other_id.removeprefix("idea:"))),
                "node_id": other_id,
                "title": str(other.properties.get("title", "")),
                "status": str(other.properties.get("status", "")),
                "shared_nodes": sorted(related_map[other_id]),
            })

        return {
            "found": True,
            "idea_id": str(node.properties.get("idea_id", idea_id)),
            "node": node.to_dict(),
            "outgoing": outgoing,
            "incoming": incoming,
            "related_ideas": related_ideas,
        }

    def _find_named_node(self, label: str, prefix: str, query: str) -> LineageNode | None:
        raw = query.strip()
        if not raw:
            return None
        needle = raw.lower()
        stripped = needle.removeprefix(f"{prefix}:")

        candidates = [
            self.nodes[key]
            for key in sorted(self.nodes)
            if self.nodes[key].label == label
        ]
        # Prefer exact node_id/name match before case-insensitive normalized match.
        for node in candidates:
            if node.node_id == raw or str(node.properties.get("name", "")) == raw:
                return node
        for node in candidates:
            name_norm = str(node.properties.get("name", "")).strip().lower()
            id_norm = node.node_id.strip().lower()
            if id_norm == needle or id_norm == f"{prefix}:{stripped}" or name_norm == stripped:
                return node
        return None

    def _ideas_connected_to(self, target_node_id: str) -> list[dict[str, Any]]:
        rel_map: dict[str, set[str]] = {}
        for edge in self.edges:
            if edge.dst_id != target_node_id:
                continue
            src = self.nodes.get(edge.src_id)
            if src is not None and src.label == "Idea":
                rel_map.setdefault(src.node_id, set()).add(edge.rel_type)

        ideas: list[dict[str, Any]] = []
        for idea_nid in sorted(rel_map):
            idea_node = self.nodes[idea_nid]
            ideas.append({
                "idea_id": str(idea_node.properties.get("idea_id", idea_nid.removeprefix("idea:"))),
                "node_id": idea_nid,
                "title": str(idea_node.properties.get("title", "")),
                "status": str(idea_node.properties.get("status", "")),
                "rel_types": sorted(rel_map[idea_nid]),
                "node": idea_node.to_dict(),
            })
        return ideas

    def query_by_repo(self, repo: str) -> dict[str, Any]:
        """Return ideas targeting or producing the matched Repository node."""
        node = self._find_named_node("Repository", "repo", repo)
        if node is None:
            return {"repo": repo, "found": False, "node": None, "ideas": []}
        return {
            "repo": repo,
            "found": True,
            "node": node.to_dict(),
            "ideas": self._ideas_connected_to(node.node_id),
        }

    def query_by_capability(self, capability: str) -> dict[str, Any]:
        """Return ideas requiring the matched Capability node."""
        node = self._find_named_node("Capability", "cap", capability)
        if node is None:
            return {"capability": capability, "found": False, "node": None, "ideas": []}
        return {
            "capability": capability,
            "found": True,
            "node": node.to_dict(),
            "ideas": self._ideas_connected_to(node.node_id),
        }

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable snapshot of the graph."""
        sorted_nodes = [self.nodes[key].to_dict() for key in sorted(self.nodes)]
        sorted_edges = [
            edge.to_dict()
            for edge in sorted(self.edges, key=lambda e: (e.src_id, e.dst_id, e.rel_type))
        ]
        return {"nodes": sorted_nodes, "edges": sorted_edges}


def _project_idea(graph: LineageGraph, item: IdeaItem) -> str:
    idea_nid = f"idea:{item.idea_id}"
    graph.add_node(
        idea_nid,
        "Idea",
        {
            "idea_id": item.idea_id,
            "title": item.title,
            "status": item.status,
            "priority": item.priority,
            "attempt": item.attempt,
            "lease_epoch": item.lease_epoch,
            "target_profile": item.target_profile,
            "created_at": item.created_at,
            "updated_at": item.updated_at,
        },
    )

    repo_target = item.repo_target.strip()
    if repo_target:
        repo_nid = f"repo:{repo_target}"
        graph.add_node(repo_nid, "Repository", {"name": repo_target, "kind": "target"})
        graph.add_edge(idea_nid, repo_nid, "TARGETS")

    if isinstance(item.result_summary, dict):
        produced_raw = item.result_summary.get("repo_path")
        if isinstance(produced_raw, str):
            produced_path = produced_raw.strip()
            if produced_path:
                prod_nid = f"repo:{produced_path}"
                graph.add_node(prod_nid, "Repository", {"name": produced_path, "kind": "produced"})
                graph.add_edge(idea_nid, prod_nid, "PRODUCED")

    profile = item.target_profile.strip()
    if profile:
        profile_nid = f"profile:{profile}"
        graph.add_node(profile_nid, "Profile", {"name": profile})
        graph.add_edge(idea_nid, profile_nid, "USES_PROFILE")

    for raw_tag in item.tags:
        tag = str(raw_tag).strip()
        if tag:
            tag_nid = f"tag:{tag}"
            graph.add_node(tag_nid, "Tag", {"name": tag})
            graph.add_edge(idea_nid, tag_nid, "TAGGED")

    for raw_cap in item.capabilities_required:
        cap = str(raw_cap).strip()
        if cap:
            cap_nid = f"cap:{cap}"
            graph.add_node(cap_nid, "Capability", {"name": cap})
            graph.add_edge(idea_nid, cap_nid, "REQUIRES")

    if item.lease_owner:
        owner = item.lease_owner.strip()
        if owner:
            worker_nid = f"worker:{owner}"
            graph.add_node(worker_nid, "Worker", {"name": owner})
            graph.add_edge(idea_nid, worker_nid, "CLAIMED_BY")

    return idea_nid


def build_lineage_graph(
    store: IdeaStore,
    *,
    since_event_id: int = 0,
) -> tuple[LineageGraph, int]:
    """Read SQLite state and events into a LineageGraph without mutating the store."""
    ideas = store.list_ideas(limit=10_000)
    events = store.list_events(limit=100_000)
    new_events = sorted(
        (ev for ev in events if ev.event_id > since_event_id),
        key=lambda ev: ev.event_id,
    )
    max_event_id = max((ev.event_id for ev in new_events), default=since_event_id)

    if since_event_id > 0:
        touched_ids = {ev.idea_id for ev in new_events}
        target_ideas = [item for item in ideas if item.idea_id in touched_ids]
    else:
        target_ideas = ideas

    graph = LineageGraph()
    projected_idea_nids: dict[str, str] = {}
    for item in sorted(target_ideas, key=lambda i: i.idea_id):
        projected_idea_nids[item.idea_id] = _project_idea(graph, item)

    for ev in new_events:
        if ev.event_type not in _WORKER_EVENT_TYPES:
            continue
        idea_nid = projected_idea_nids.get(ev.idea_id)
        actor = ev.actor.strip()
        if idea_nid is None or not actor:
            continue
        worker_nid = f"worker:{actor}"
        graph.add_node(worker_nid, "Worker", {"name": actor})
        if ev.event_type == "claimed":
            graph.add_edge(idea_nid, worker_nid, "CLAIMED_BY")
        graph.add_edge(
            idea_nid,
            worker_nid,
            "EVENT_ACTOR",
            {"event_type": ev.event_type, "event_id": ev.event_id},
        )

    return graph, max_event_id


def hydradb_vertex_id(node_id: str) -> int:
    """Return a deterministic positive 63-bit integer vertex ID for HydraDB."""
    digest = hashlib.sha256(node_id.encode("utf-8")).digest()
    return (int.from_bytes(digest[:8], "big") & 0x7FFFFFFFFFFFFFFF) or 1


def _normalize_hydradb_prop(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else ""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, (list, tuple, dict)):
        return json.dumps(value, sort_keys=True, separators=(",", ":"))
    return str(value).replace("\x00", "")


def to_hydradb_batches(graph: LineageGraph) -> list[dict[str, Any]]:
    """Emit deterministic HydraDB UNWIND node/edge batches (integer vertex IDs)."""
    batches: list[dict[str, Any]] = []

    nodes_by_label: dict[str, list[LineageNode]] = {}
    for node_id in sorted(graph.nodes):
        node = graph.nodes[node_id]
        label = _validate_ident(node.label, "label")
        nodes_by_label.setdefault(label, []).append(node)

    for label in sorted(nodes_by_label):
        nodes = nodes_by_label[label]
        prop_keys: list[str] = sorted({
            _validate_ident(k, "property")
            for node in nodes
            for k in node.properties
            if k not in {"id", "node_id"}
        })
        set_clauses = [f"n:{label}", "n.node_id = row.node_id"]
        set_clauses.extend(f"n.{key} = row.{key}" for key in prop_keys)
        rows: list[dict[str, Any]] = []
        for node in nodes:
            row: dict[str, Any] = {
                "id": hydradb_vertex_id(node.node_id),
                "node_id": node.node_id.replace("\x00", ""),
            }
            for key in prop_keys:
                row[key] = _normalize_hydradb_prop(node.properties.get(key))
            rows.append(row)
        batches.append({
            "kind": "nodes",
            "label": label,
            "query": f"UNWIND $rows AS row MERGE (n {{id: row.id}}) SET {', '.join(set_clauses)}",
            "parameters": {"rows": rows},
        })

    edges_by_type: dict[str, list[LineageEdge]] = {}
    for edge in sorted(graph.edges, key=lambda e: (e.rel_type, e.src_id, e.dst_id)):
        rel_type = _validate_ident(edge.rel_type, "relationship type")
        edges_by_type.setdefault(rel_type, []).append(edge)

    for rel_type in sorted(edges_by_type):
        rows = [
            {
                "src": hydradb_vertex_id(edge.src_id),
                "dst": hydradb_vertex_id(edge.dst_id),
            }
            for edge in edges_by_type[rel_type]
        ]
        batches.append({
            "kind": "edges",
            "rel_type": rel_type,
            "query": f"UNWIND $rows AS row CREATE (a {{id: row.src}})-[:{rel_type}]->(b {{id: row.dst}})",
            "parameters": {"rows": rows},
        })

    return batches


def to_opencypher_statements(graph: LineageGraph) -> list[str]:
    """Emit deterministic, idempotent OpenCypher MERGE statements for a LineageGraph."""
    statements: list[str] = []

    for node_id in sorted(graph.nodes):
        node = graph.nodes[node_id]
        label = _validate_ident(node.label, "label")
        escaped_id = escape_cypher_str(node.node_id)
        if node.properties:
            assignments = [
                f"n.{_validate_ident(k, 'property')} = {_cypher_literal(v)}"
                for k, v in sorted(node.properties.items())
            ]
            statements.append(
                f"MERGE (n:{label} {{id: '{escaped_id}'}}) SET " + ", ".join(assignments)
            )
        else:
            statements.append(f"MERGE (n:{label} {{id: '{escaped_id}'}})")

    for edge in sorted(graph.edges, key=lambda e: (e.src_id, e.dst_id, e.rel_type)):
        rel_type = _validate_ident(edge.rel_type, "relationship type")
        escaped_src = escape_cypher_str(edge.src_id)
        escaped_dst = escape_cypher_str(edge.dst_id)
        base = (
            f"MATCH (a {{id: '{escaped_src}'}}), (b {{id: '{escaped_dst}'}}) "
            f"MERGE (a)-[r:{rel_type}]->(b)"
        )
        if edge.properties:
            assignments = [
                f"r.{_validate_ident(k, 'property')} = {_cypher_literal(v)}"
                for k, v in sorted(edge.properties.items())
            ]
            statements.append(base + " SET " + ", ".join(assignments))
        else:
            statements.append(base)

    return statements


class HydraDBProjector:
    """Incremental read-side projector from IdeaStore to OpenCypher files or HydraDB HTTP."""

    def __init__(
        self,
        store: IdeaStore,
        *,
        cursor_path: Path | None = None,
        hydradb_url: str | None = None,
        timeout: float = 5.0,
        graph_id: str = "default",
        cell_id: str = "cell-0",
        auth_token: str | None = None,
        token_file: Path | None = None,
        api_mode: str = "auto",
    ) -> None:
        if api_mode not in {"auto", "hydradb", "legacy"}:
            raise ValueError(f"Unsupported api_mode: {api_mode!r}")
        self.store = store
        self.cursor_path = (
            Path(cursor_path)
            if cursor_path is not None
            else Path(f"{store.db_path}.lineage_cursor.json")
        )
        self.hydradb_url = hydradb_url.strip() if hydradb_url else None
        self.timeout = float(timeout)
        self.graph_id = graph_id.strip() or "default"
        self.cell_id = cell_id.strip() or "cell-0"
        self.auth_token = auth_token.strip() if auth_token else None
        self.token_file = Path(os.path.expanduser(str(token_file))) if token_file is not None else None
        self.api_mode = api_mode

    def _resolve_auth_token(self) -> str | None:
        if self.auth_token:
            return self.auth_token
        if self.token_file is not None:
            try:
                tok = self.token_file.read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise IwqError(f"Failed to read HydraDB token file {self.token_file}: {exc}") from exc
            return tok or None
        env_tok = os.environ.get("IWQ_HYDRADB_TOKEN", "").strip()
        if env_tok:
            return env_tok
        env_file = os.environ.get("IWQ_HYDRADB_TOKEN_FILE", "").strip()
        if env_file:
            path = Path(os.path.expanduser(env_file))
            try:
                tok = path.read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise IwqError(f"Failed to read HydraDB token file {path}: {exc}") from exc
            return tok or None
        return None

    def _effective_api_mode(self) -> str:
        if self.api_mode in {"hydradb", "legacy"}:
            return self.api_mode
        return "hydradb" if self._resolve_auth_token() else "legacy"

    def query_hydradb(self, query: str, parameters: dict[str, Any] | None = None) -> dict[str, Any]:
        """Execute an OpenCypher query against HydraDB POST /v1/graphs/{graph_id}/query."""
        if not self.hydradb_url:
            raise IwqError("hydradb_url is required for query_hydradb")
        graph_seg = urllib.parse.quote(self.graph_id, safe="")
        endpoint = f"{self.hydradb_url.rstrip('/')}/v1/graphs/{graph_seg}/query"
        payload = {
            "cell_id": self.cell_id,
            "query": query,
            "parameters": parameters or {},
        }
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        token = self._resolve_auth_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
        handlers: list[urllib.request.BaseHandler] = []
        if _is_loopback_url(endpoint):
            handlers.append(urllib.request.ProxyHandler({}))
        opener = urllib.request.build_opener(*handlers)
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace").strip()
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace").strip()
            except OSError:
                pass
            finally:
                exc.close()
            raise IwqError(f"HydraDB HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise IwqError(f"HydraDB request failed: {exc}") from exc
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise IwqError(f"HydraDB returned invalid JSON: {exc}") from exc
        if isinstance(data, dict) and data.get("error"):
            raise IwqError(f"HydraDB query error: {data['error']}")
        return data if isinstance(data, dict) else {"result": data}

    def _post_hydradb_batches(self, batches: list[dict[str, Any]]) -> int:
        for batch in batches:
            self.query_hydradb(batch["query"], batch["parameters"])
        return len(batches)

    def read_cursor(self) -> int:
        """Read last projected event_id from cursor_path (0 when absent)."""
        if not self.cursor_path.exists():
            return 0
        try:
            payload = json.loads(self.cursor_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise IwqError(f"Failed to read lineage cursor {self.cursor_path}: {exc}") from exc
        if not isinstance(payload, dict) or "last_event_id" not in payload:
            raise IwqError(f"Invalid lineage cursor format in {self.cursor_path}")
        try:
            return max(0, int(payload["last_event_id"]))
        except (TypeError, ValueError) as exc:
            raise IwqError(f"Invalid last_event_id in {self.cursor_path}") from exc

    def write_cursor(self, event_id: int) -> None:
        """Atomically persist the last projected event_id."""
        content = json.dumps({"last_event_id": int(event_id)}, sort_keys=True) + "\n"
        _atomic_write_text(self.cursor_path, content)

    def _post_cypher(self, statements: list[str]) -> None:
        assert self.hydradb_url is not None
        endpoint = f"{self.hydradb_url.rstrip('/')}/v1/cypher"
        body = json.dumps({"statements": statements}, separators=(",", ":")).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        handlers: list[urllib.request.BaseHandler] = []
        if _is_loopback_url(endpoint):
            handlers.append(urllib.request.ProxyHandler({}))
        opener = urllib.request.build_opener(*handlers)
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                resp.read()
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace").strip()
            except OSError:
                pass
            finally:
                exc.close()
            raise IwqError(f"HydraDB HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise IwqError(f"HydraDB request failed: {exc}") from exc

    def project_once(
        self,
        *,
        dry_run: bool = False,
        export_path: Path | None = None,
        export_format: str = "cypher",
        force_full: bool = False,
    ) -> dict[str, Any]:
        """Project incremental or full lineage graph to export_path and/or HydraDB HTTP."""
        if export_format not in {"cypher", "json"}:
            raise ValueError(f"Unsupported export_format: {export_format!r}")

        since = 0 if force_full else self.read_cursor()
        graph, max_event_id = build_lineage_graph(self.store, since_event_id=since)

        if max_event_id == since and not force_full and export_path is None:
            return {
                "projected": False,
                "cursor": since,
                "new_cursor": since,
                "nodes": 0,
                "edges": 0,
                "statements": 0,
            }

        statements = to_opencypher_statements(graph)

        if export_path is not None:
            out_path = Path(export_path)
            if export_format == "cypher":
                content = ";\n".join(statements) + ";\n" if statements else ""
            else:
                content = json.dumps(graph.to_dict(), indent=2, sort_keys=True) + "\n"
            _atomic_write_text(out_path, content)

        hydradb_api_mode: str | None = None
        hydradb_batches = 0
        if self.hydradb_url and not dry_run:
            hydradb_api_mode = self._effective_api_mode()
            if hydradb_api_mode == "hydradb":
                batches = to_hydradb_batches(graph)
                if batches:
                    hydradb_batches = self._post_hydradb_batches(batches)
            elif statements:
                self._post_cypher(statements)

        new_cursor = since
        if not dry_run and max_event_id > since:
            self.write_cursor(max_event_id)
            new_cursor = max_event_id

        summary: dict[str, Any] = {
            "projected": True,
            "cursor": since,
            "new_cursor": new_cursor,
            "nodes": len(graph.nodes),
            "edges": len(graph.edges),
            "statements": len(statements),
            "dry_run": dry_run,
        }
        if export_path is not None:
            summary["export_path"] = str(export_path)
            summary["export_format"] = export_format
        if self.hydradb_url is not None:
            summary["hydradb_url"] = self.hydradb_url
            if hydradb_api_mode is not None:
                summary["hydradb_api_mode"] = hydradb_api_mode
                summary["hydradb_batches"] = hydradb_batches
        return summary
