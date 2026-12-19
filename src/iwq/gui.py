"""Native stdlib tkinter/ttk desktop GUI (`iwq gui` / `iwq-gui`) with headless ViewModel."""

from __future__ import annotations

import argparse
import webbrowser
from typing import Any

from .intake import IntakeClient
from .models import ALLOWED_PROFILES, IwqError


def _split_csv(raw: str) -> list[str]:
    return [part.strip() for part in raw.split(",") if part.strip()]


class GuiViewModel:
    """Headless view-model for the IWQ tkinter GUI (unit-testable without a display)."""

    def __init__(self, client: IntakeClient) -> None:
        self.client = client
        self.items: list[dict[str, Any]] = []
        self.selected_idea: dict[str, Any] | None = None
        self.selected_events: list[dict[str, Any]] = []
        self.last_status: str = "Ready"

    def refresh(self, *, status_filter: str = "all", search: str = "") -> list[dict[str, Any]]:
        status_arg = None if not status_filter or status_filter == "all" else status_filter
        raw = self.client.list_ideas(status=status_arg, limit=200)
        q = search.strip().lower()
        if q:
            self.items = [
                it
                for it in raw
                if q in f"{it['idea_id']} {it['title']} {' '.join(it.get('tags', []))}".lower()
            ]
        else:
            self.items = raw
        return list(self.items)

    def submit_idea(
        self,
        *,
        title: str,
        spec_markdown: str = "",
        priority: int = 50,
        target_profile: str = "auto",
        repo_target: str = "",
        tags_csv: str = "",
        caps_csv: str = "",
    ) -> dict[str, Any]:
        clean_title = title.strip()
        if not clean_title:
            return {"ok": False, "error": "Title is required"}
        if target_profile not in ALLOWED_PROFILES:
            return {"ok": False, "error": f"Invalid profile: {target_profile}"}
        try:
            prio = int(priority)
        except (TypeError, ValueError):
            return {"ok": False, "error": "Priority must be an integer 0..100"}
        if not (0 <= prio <= 100):
            return {"ok": False, "error": "Priority must be between 0 and 100"}

        try:
            item, dedup = self.client.enqueue(
                title=clean_title,
                spec_markdown=spec_markdown,
                priority=prio,
                target_profile=target_profile,
                repo_target=repo_target.strip(),
                tags=_split_csv(tags_csv),
                capabilities_required=_split_csv(caps_csv),
                actor="gui",
            )
            self.last_status = (
                f"Deduplicated {item['idea_id']}" if dedup else f"Queued {item['idea_id']}"
            )
            return {"ok": True, "idea": item, "deduplicated": dedup}
        except IwqError as exc:
            self.last_status = f"Error: {exc}"
            return {"ok": False, "error": str(exc)}

    def inspect(self, idea_id: str) -> dict[str, Any]:
        idea = self.client.get_idea(idea_id)
        events = self.client.list_events(idea_id=idea_id, limit=100)
        self.selected_idea = idea
        self.selected_events = events
        return {"idea": idea, "events": events}

    def cancel(self, idea_id: str, reason: str = "cancelled from gui") -> dict[str, Any]:
        updated = self.client.cancel(idea_id=idea_id, reason=reason, actor="gui")
        self.last_status = f"Cancelled {idea_id}"
        return updated

    def reap_expired(self) -> dict[str, list[str]]:
        res = self.client.reap_expired(actor="gui-reaper")
        self.last_status = (
            f"Reaped: requeued={len(res['requeued'])} dead={len(res['dead_lettered'])}"
        )
        return res


def run_gui(client: IntakeClient, web_url: str = "http://127.0.0.1:8796/") -> int:
    """Launch the native tkinter/ttk desktop GUI."""
    import tkinter as tk
    from tkinter import messagebox, ttk
    from tkinter.scrolledtext import ScrolledText

    vm = GuiViewModel(client)
    root = tk.Tk()
    root.title(f"IWQ — Idea Work Queue ({client.mode})")
    root.geometry("1120x720")

    status_var = tk.StringVar(value="Ready")
    filter_var = tk.StringVar(value="all")
    search_var = tk.StringVar(value="")

    toolbar = ttk.Frame(root, padding=8)
    toolbar.pack(fill=tk.X)

    notebook = ttk.Notebook(root)
    paned = ttk.PanedWindow(root, orient=tk.HORIZONTAL)
    paned.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 6))

    left = ttk.Frame(paned, padding=4)
    right = ttk.Frame(paned, padding=4)
    paned.add(left, weight=2)
    paned.add(right, weight=3)

    # Left: filters + treeview
    filter_bar = ttk.Frame(left)
    filter_bar.pack(fill=tk.X, pady=(0, 6))
    status_box = ttk.Combobox(
        filter_bar,
        textvariable=filter_var,
        values=("all", "pending", "leased", "building", "completed", "dead_letter", "cancelled"),
        state="readonly",
        width=14,
    )
    status_box.pack(side=tk.LEFT, padx=(0, 6))
    search_entry = ttk.Entry(filter_bar, textvariable=search_var)
    search_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)

    cols = ("id", "status", "priority", "profile", "title")
    tree = ttk.Treeview(left, columns=cols, show="headings", selectmode="browse")
    for c, label, width in (
        ("id", "Idea ID", 150),
        ("status", "Status", 95),
        ("priority", "Prio", 48),
        ("profile", "Profile", 110),
        ("title", "Title", 220),
    ):
        tree.heading(c, text=label)
        tree.column(c, width=width, anchor=tk.W)
    tree.pack(fill=tk.BOTH, expand=True)

    # Right: notebook tabs
    notebook = ttk.Notebook(right)
    notebook.pack(fill=tk.BOTH, expand=True)
    tab_capture = ttk.Frame(notebook, padding=10)
    tab_inspect = ttk.Frame(notebook, padding=10)
    notebook.add(tab_capture, text="Capture Idea")
    notebook.add(tab_inspect, text="Inspect & Events")

    title_var = tk.StringVar()
    prio_var = tk.IntVar(value=50)
    profile_var = tk.StringVar(value="auto")
    repo_var = tk.StringVar()
    tags_var = tk.StringVar()
    caps_var = tk.StringVar()

    for row, (lbl, widget_fn) in enumerate([
        ("Title *", lambda p: ttk.Entry(p, textvariable=title_var)),
        ("Priority (0..100)", lambda p: ttk.Spinbox(p, from_=0, to=100, textvariable=prio_var, width=8)),
        ("Target Profile", lambda p: ttk.Combobox(p, textvariable=profile_var, values=sorted(ALLOWED_PROFILES), state="readonly")),
        ("Target Repo", lambda p: ttk.Entry(p, textvariable=repo_var)),
        ("Tags (CSV)", lambda p: ttk.Entry(p, textvariable=tags_var)),
        ("Capabilities (CSV)", lambda p: ttk.Entry(p, textvariable=caps_var)),
    ]):
        ttk.Label(tab_capture, text=lbl).grid(row=row, column=0, sticky=tk.W, pady=3, padx=(0, 8))
        w = widget_fn(tab_capture)
        w.grid(row=row, column=1, sticky=tk.EW, pady=3)
    tab_capture.columnconfigure(1, weight=1)

    ttk.Label(tab_capture, text="Spec (Markdown)").grid(row=6, column=0, sticky=tk.NW, pady=4)
    spec_text = ScrolledText(tab_capture, height=14, wrap=tk.WORD)
    spec_text.grid(row=6, column=1, sticky=tk.NSEW, pady=4)
    tab_capture.rowconfigure(6, weight=1)

    detail_text = ScrolledText(tab_inspect, state=tk.DISABLED, wrap=tk.WORD)
    detail_text.pack(fill=tk.BOTH, expand=True)

    def _refresh(_ev: Any = None) -> None:
        try:
            items = vm.refresh(status_filter=filter_var.get(), search=search_var.get())
            tree.delete(*tree.get_children())
            for it in items:
                tree.insert(
                    "",
                    tk.END,
                    iid=it["idea_id"],
                    values=(it["idea_id"], it["status"], it["priority"], it["target_profile"], it["title"]),
                )
            status_var.set(f"Loaded {len(items)} ideas")
        except IwqError as exc:
            status_var.set(f"Error: {exc}")

    def _submit(_ev: Any = None) -> None:
        res = vm.submit_idea(
            title=title_var.get(),
            spec_markdown=spec_text.get("1.0", tk.END),
            priority=prio_var.get(),
            target_profile=profile_var.get(),
            repo_target=repo_var.get(),
            tags_csv=tags_var.get(),
            caps_csv=caps_var.get(),
        )
        if not res["ok"]:
            messagebox.showerror("Validation Error", str(res["error"]))
            return
        title_var.set("")
        spec_text.delete("1.0", tk.END)
        status_var.set(vm.last_status)
        _refresh()

    def _on_select(_ev: Any = None) -> None:
        sel = tree.selection()
        if not sel:
            return
        try:
            data = vm.inspect(sel[0])
            idea = data["idea"]
            events = data["events"]
            lines = [
                f"ID: {idea['idea_id']}",
                f"Title: {idea['title']}",
                f"Status: {idea['status']} | Priority: {idea['priority']} | Profile: {idea['target_profile']}",
                f"Lease: {idea.get('lease_owner') or '-'} (epoch={idea.get('lease_epoch', 0)})",
                "",
                "--- Spec Markdown ---",
                idea.get("spec_markdown") or "(empty)",
                "",
                "--- Audit Events ---",
            ]
            for ev in events:
                lines.append(f"#{ev['event_id']} [{ev['event_type']}] actor={ev['actor']} @ {ev['created_at']}")
            detail_text.configure(state=tk.NORMAL)
            detail_text.delete("1.0", tk.END)
            detail_text.insert("1.0", "\n".join(lines))
            detail_text.configure(state=tk.DISABLED)
            notebook.select(tab_inspect)
        except IwqError as exc:
            status_var.set(f"Inspect error: {exc}")

    def _cancel_selected() -> None:
        sel = tree.selection()
        if not sel:
            return
        try:
            vm.cancel(sel[0])
            status_var.set(vm.last_status)
            _refresh()
        except IwqError as exc:
            messagebox.showerror("Cancel Error", str(exc))

    def _reap() -> None:
        try:
            vm.reap_expired()
            status_var.set(vm.last_status)
            _refresh()
        except IwqError as exc:
            messagebox.showerror("Reap Error", str(exc))

    ttk.Button(tab_capture, text="Enqueue Idea (Ctrl+Enter)", command=_submit).grid(
        row=7, column=1, sticky=tk.E, pady=(6, 0)
    )
    ttk.Button(toolbar, text="New Idea (Ctrl+N)", command=lambda: notebook.select(tab_capture)).pack(side=tk.LEFT, padx=3)
    ttk.Button(toolbar, text="Refresh (F5)", command=_refresh).pack(side=tk.LEFT, padx=3)
    ttk.Button(toolbar, text="Cancel Selected", command=_cancel_selected).pack(side=tk.LEFT, padx=3)
    ttk.Button(toolbar, text="Reap Expired", command=_reap).pack(side=tk.LEFT, padx=3)
    ttk.Button(toolbar, text="Open Web UI", command=lambda: webbrowser.open(client.base_url or web_url)).pack(side=tk.RIGHT, padx=3)

    status_bar = ttk.Label(root, textvariable=status_var, relief=tk.SUNKEN, anchor=tk.W, padding=(8, 3))
    status_bar.pack(fill=tk.X)

    tree.bind("<<TreeviewSelect>>", _on_select)
    status_box.bind("<<ComboboxSelected>>", _refresh)
    search_entry.bind("<Return>", _refresh)
    root.bind("<F5>", _refresh)
    root.bind("<Control-n>", lambda _e: notebook.select(tab_capture))
    root.bind("<Control-Return>", _submit)

    _refresh()
    root.mainloop()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="iwq-gui", description="Native tkinter desktop GUI for Idea Work Queue")
    p.add_argument("--db", default=None, help="Path to SQLite database")
    p.add_argument("--url", default=None, help="Connect to iwq-httpd URL (e.g. http://127.0.0.1:8796)")
    args = p.parse_args(argv)
    client = IntakeClient(db_path=args.db, base_url=args.url)
    return run_gui(client)
