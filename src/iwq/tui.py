"""Interactive zero-dependency curses TUI (`iwq tui` / `iwq-tui`) with headless controller."""

from __future__ import annotations

import argparse
import curses
import os
from typing import Any

from .intake import IntakeClient, open_in_editor, parse_idea_markdown
from .models import ALLOWED_PROFILES, IwqError

STATUS_PRESETS: tuple[str, ...] = (
    "all",
    "pending",
    "leased",
    "completed",
    "dead_letter",
)


class TuiController:
    """Headless state controller for the IWQ curses TUI (unit-testable without a TTY)."""

    def __init__(self, client: IntakeClient) -> None:
        self.client = client
        self.items: list[dict[str, Any]] = []
        self.selected_index: int = 0
        self.status_filter: str = "all"
        self.search_query: str = ""
        self.selected_events: list[dict[str, Any]] = []
        self.status_message: str = "Ready"

    def refresh(self) -> list[dict[str, Any]]:
        status_arg = None if self.status_filter == "all" else self.status_filter
        self.items = self.client.list_ideas(status=status_arg, limit=200)
        visible = self.filtered_items()
        if not visible:
            self.selected_index = 0
            self.selected_events = []
        else:
            self.selected_index = max(0, min(self.selected_index, len(visible) - 1))
            self._load_selected_events()
        return visible

    def filtered_items(self) -> list[dict[str, Any]]:
        q = self.search_query.strip().lower()
        if not q:
            return list(self.items)
        out: list[dict[str, Any]] = []
        for it in self.items:
            hay = " ".join([
                str(it.get("idea_id", "")),
                str(it.get("title", "")),
                " ".join(str(t) for t in it.get("tags", [])),
            ]).lower()
            if q in hay:
                out.append(it)
        return out

    def selected_item(self) -> dict[str, Any] | None:
        visible = self.filtered_items()
        if not visible:
            return None
        idx = max(0, min(self.selected_index, len(visible) - 1))
        return visible[idx]

    def _load_selected_events(self) -> None:
        item = self.selected_item()
        if item is None:
            self.selected_events = []
            return
        try:
            self.selected_events = self.client.list_events(idea_id=str(item["idea_id"]), limit=20)
        except IwqError:
            self.selected_events = []

    def move(self, delta: int) -> dict[str, Any] | None:
        visible = self.filtered_items()
        if not visible:
            self.selected_index = 0
            self.selected_events = []
            return None
        self.selected_index = max(0, min(len(visible) - 1, self.selected_index + delta))
        self._load_selected_events()
        return self.selected_item()

    def set_status_filter(self, status: str) -> list[dict[str, Any]]:
        self.status_filter = status if status in STATUS_PRESETS else "all"
        self.selected_index = 0
        return self.refresh()

    def set_search(self, query: str) -> list[dict[str, Any]]:
        self.search_query = query
        self.selected_index = 0
        visible = self.filtered_items()
        self._load_selected_events()
        return visible

    def quick_add(
        self,
        *,
        title: str,
        spec_markdown: str = "",
        priority: int = 50,
        target_profile: str = "auto",
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        item, dedup = self.client.enqueue(
            title=title,
            spec_markdown=spec_markdown,
            priority=priority,
            target_profile=target_profile,
            tags=tags or [],
            actor="tui",
        )
        self.status_message = (
            f"Deduplicated: {item['idea_id']}" if dedup else f"Queued: {item['idea_id']}"
        )
        self.refresh()
        return item

    def cancel_selected(self, reason: str = "cancelled from tui") -> dict[str, Any] | None:
        item = self.selected_item()
        if item is None:
            self.status_message = "No idea selected"
            return None
        updated = self.client.cancel(idea_id=str(item["idea_id"]), reason=reason, actor="tui")
        self.status_message = f"Cancelled {updated['idea_id']}"
        self.refresh()
        return updated

    def reap_expired(self) -> dict[str, list[str]]:
        res = self.client.reap_expired(actor="tui-reaper")
        self.status_message = (
            f"Reaped: requeued={len(res['requeued'])} dead={len(res['dead_lettered'])}"
        )
        self.refresh()
        return res


def _prompt_line(stdscr: Any, prompt: str, default: str = "") -> str:
    h, w = stdscr.getmaxyx()
    curses.echo()
    curses.curs_set(1)
    try:
        stdscr.move(h - 1, 0)
        stdscr.clrtoeol()
        text = f"{prompt} [{default}]: " if default else f"{prompt}: "
        stdscr.addnstr(h - 1, 0, text, max(1, w - 1))
        stdscr.refresh()
        raw = stdscr.getstr(h - 1, min(len(text), max(1, w - 2)), max(1, w - len(text) - 2))
        val = raw.decode("utf-8", errors="replace").strip()
        return val or default
    finally:
        curses.noecho()
        curses.curs_set(0)


def _draw_tui(stdscr: Any, ctrl: TuiController) -> None:
    stdscr.erase()
    h, w = stdscr.getmaxyx()
    if h < 10 or w < 40:
        stdscr.addnstr(0, 0, "Terminal too small (min 40x10)", max(1, w - 1))
        stdscr.refresh()
        return

    header = (
        f" IWQ TUI ({ctrl.client.mode}) | Filter:[{ctrl.status_filter}] "
        f"Search:[{ctrl.search_query or '-'}] | n:New e:Editor /:Search 1-5:Filter c:Cancel R:Reap q:Quit "
    )
    stdscr.attron(curses.A_REVERSE)
    stdscr.addnstr(0, 0, header.ljust(w), w - 1)
    stdscr.attroff(curses.A_REVERSE)

    split_x = max(24, w // 2)
    visible = ctrl.filtered_items()
    body_h = h - 3

    for row_idx in range(body_h):
        stdscr.addch(1 + row_idx, split_x, curses.ACS_VLINE)

    for idx, item in enumerate(visible[:body_h]):
        line = f"{'>' if idx == ctrl.selected_index else ' '} [{item['status'][:7]:<7}] p={item['priority']:<3} {item['title']}"
        attr = curses.A_BOLD | curses.A_REVERSE if idx == ctrl.selected_index else curses.A_NORMAL
        stdscr.addnstr(1 + idx, 0, line.ljust(split_x)[:split_x], split_x - 1, attr)

    sel = ctrl.selected_item()
    detail_x = split_x + 2
    detail_w = max(10, w - detail_x - 1)
    if sel is None:
        stdscr.addnstr(2, detail_x, "No ideas in current view. Press 'n' to capture.", detail_w)
    else:
        lines = [
            f"ID: {sel['idea_id']}  Status: {sel['status']}",
            f"Title: {sel['title']}",
            f"Profile: {sel['target_profile']}  Priority: {sel['priority']}  Attempt: {sel['attempt']}/{sel['max_attempts']}",
            f"Lease: {sel.get('lease_owner') or '-'} (epoch={sel.get('lease_epoch', 0)})",
            "--- Spec ---",
        ]
        spec_lines = (sel.get("spec_markdown") or "(empty)").splitlines() or ["(empty)"]
        lines.extend(spec_lines[: max(2, body_h // 2)])
        lines.append("--- Events ---")
        for ev in ctrl.selected_events[-5:]:
            lines.append(f"#{ev['event_id']} {ev['event_type']} by {ev['actor']} (epoch={ev['lease_epoch']})")
        for i, txt in enumerate(lines[:body_h]):
            stdscr.addnstr(1 + i, detail_x, txt, detail_w)

    stdscr.attron(curses.A_REVERSE)
    stdscr.addnstr(h - 2, 0, f" {ctrl.status_message}".ljust(w), w - 1)
    stdscr.attroff(curses.A_REVERSE)
    stdscr.refresh()


def _curses_main(stdscr: Any, client: IntakeClient) -> None:
    curses.curs_set(0)
    stdscr.keypad(True)
    ctrl = TuiController(client)
    ctrl.refresh()

    while True:
        _draw_tui(stdscr, ctrl)
        ch = stdscr.getch()
        if ch in (ord("q"), 27):
            return
        if ch in (ord("j"), curses.KEY_DOWN):
            ctrl.move(1)
        elif ch in (ord("k"), curses.KEY_UP):
            ctrl.move(-1)
        elif ch == ord("r"):
            ctrl.refresh()
            ctrl.status_message = "Refreshed"
        elif ch == ord("/"):
            q = _prompt_line(stdscr, "Search", ctrl.search_query)
            ctrl.set_search(q)
        elif ch in (ord("1"), ord("2"), ord("3"), ord("4"), ord("5")):
            ctrl.set_status_filter(STATUS_PRESETS[ch - ord("1")])
        elif ch == ord("n"):
            title = _prompt_line(stdscr, "Title")
            if title:
                profile = _prompt_line(stdscr, "Profile", "auto")
                if profile not in ALLOWED_PROFILES:
                    profile = "auto"
                prio_raw = _prompt_line(stdscr, "Priority (0-100)", "50")
                try:
                    prio = max(0, min(100, int(prio_raw)))
                except ValueError:
                    prio = 50
                spec = _prompt_line(stdscr, "Short Spec (or leave blank for title)", title)
                try:
                    ctrl.quick_add(title=title, spec_markdown=spec, priority=prio, target_profile=profile)
                except IwqError as exc:
                    ctrl.status_message = f"Error: {exc}"
        elif ch == ord("e"):
            curses.def_prog_mode()
            curses.endwin()
            try:
                template = "---\ntitle: \npriority: 50\nprofile: auto\ntags: []\n---\n\n"
                edited = open_in_editor(template)
                if edited.strip():
                    parsed = parse_idea_markdown(edited, fallback_title="Captured Idea")
                    ctrl.quick_add(
                        title=parsed["title"],
                        spec_markdown=parsed["spec_markdown"],
                        priority=parsed["priority"],
                        target_profile=parsed["target_profile"],
                        tags=parsed["tags"],
                    )
            except IwqError as exc:
                ctrl.status_message = f"Editor error: {exc}"
            finally:
                curses.reset_prog_mode()
                stdscr.refresh()
        elif ch == ord("c"):
            try:
                ctrl.cancel_selected()
            except IwqError as exc:
                ctrl.status_message = f"Cancel error: {exc}"
        elif ch == ord("R"):
            try:
                ctrl.reap_expired()
            except IwqError as exc:
                ctrl.status_message = f"Reap error: {exc}"


def run_tui(client: IntakeClient) -> int:
    """Launch the interactive curses TUI."""
    if not os.isatty(0) or not os.isatty(1):
        raise IwqError("iwq tui requires an interactive TTY")
    curses.wrapper(_curses_main, client)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="iwq-tui", description="Interactive curses TUI for Idea Work Queue")
    p.add_argument("--db", default=None, help="Path to SQLite database")
    p.add_argument("--url", default=None, help="Connect to iwq-httpd URL (e.g. http://127.0.0.1:8796)")
    args = p.parse_args(argv)
    client = IntakeClient(db_path=args.db, base_url=args.url)
    return run_tui(client)
