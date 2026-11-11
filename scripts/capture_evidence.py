#!/usr/bin/env python3
"""Display verified recorded kernel evidence in a GTK window and screenshot it.

Requires a desktop X11/Xwayland session, python3-gi and GTK3. This captures
an actual window; it never fabricates a terminal or callback counter.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    from verify_demo import read_jsonl, verify
    # Refuse to make a success screenshot from unverified logs.
    lines = ["CSE506 — signal timing refinement", "Recorded Linux run; synthetic producer signals before target wakeup", ""]
    environment = json.loads((args.evidence / "environment.json").read_text())
    lines += ["Kernel: " + environment["kernel"]["release"], ""]
    for mode in ("disabled", "enabled"):
        scheduler = args.evidence / f"{mode}.scheduler.jsonl"
        workload = args.evidence / f"{mode}.workload.jsonl"
        s, w = read_jsonl(scheduler), read_jsonl(workload)
        verify(s, w, no_boost=mode == "disabled")
        run = json.loads((args.evidence / f"{mode}.run.json").read_text())
        stats = [r["stats"] for r in s if r.get("type") == "stats"][-1]
        lines += [f"{mode.upper()} PREFERENCE — {run['utc']}",
                  f"Active: {run['active']['state']}   ops: {run['active']['root/ops']}   partial switching",
                  "Callbacks: " + "   ".join(f"{k}={stats[k]}" for k in ("init", "enqueue", "dispatch", "running")),
                  "Admissions: " + "   ".join(f"{k}={stats[k]}" for k in ("boost_request_ready", "boost_response_ready")),
                  "Dispatches: " + "   ".join(f"{k}={stats[k]}" for k in ("boost_dispatch", "normal_dispatch", "fairness_turn"))]
        for worker in (r for r in w if r.get("type") == "worker"):
            lines.append(f"  {worker['kind']} PID {worker['pid']}: CPU {worker['cpu_ns'] / 1e6:.1f} ms, rounds {worker['rounds']}")
        lines += [f"Verified PASS; detached to {run['after']['state']}",
                  "Scheduler log SHA256: " + hashlib.sha256(scheduler.read_bytes()).hexdigest(), ""]
        if mode == "enabled":
            for phase in ("REQUEST_READY", "RESPONSE_READY"):
                release = next(r for r in w if r.get("type") == "release" and r.get("phase") == phase)
                pair = {r["kind"]: r for r in s if r.get("type") == "trace" and
                        r["event_id"] == release["event_id"]}
                base = release["committed_ns"]
                points = (release["wake_before_ns"], pair["enqueue"]["ts_ns"], pair["running"]["ts_ns"])
                lines += [f"{phase} event {release['event_id']}, target PID {release['pid']}, preferred first wake:",
                          "  map committed: 0 us; pipe write / BPF enqueue / first running: " +
                          " / ".join(f"{(point - base) / 1000:.1f} us" for point in points)]
            lines.append("")
    lines += ["Source logs: " + str(args.evidence.resolve()),
              "This demonstrates execution and policy activity, not a performance improvement."]
    os.environ["GDK_BACKEND"] = "x11"
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk, GLib, Gtk, Pango
    if not Gtk.init_check()[0]:
        raise RuntimeError("No usable X11/Xwayland display; run in the local desktop session")
    window = Gtk.Window(title="CSE506 — verified scheduler evidence")
    window.set_default_size(1160, 1000)
    view = Gtk.TextView()
    view.set_editable(False)
    view.set_monospace(True)
    view.set_left_margin(20)
    view.set_right_margin(20)
    view.set_top_margin(15)
    view.override_font(Pango.FontDescription("Monospace 11"))
    view.get_buffer().set_text("\n".join(lines))
    window.add(view)
    window.show_all()
    failed = []

    def capture():
        try:
            native = window.get_window()
            pixbuf = Gdk.pixbuf_get_from_window(native, 0, 0, native.get_width(), native.get_height())
            if pixbuf is None:
                raise RuntimeError("Unable to capture evidence window")
            pixbuf.savev(str(args.output), "png", [], [])
        except Exception as exc:
            failed.append(exc)
        finally:
            Gtk.main_quit()
        return False

    GLib.timeout_add(1500, capture)
    Gtk.main()
    window.destroy()
    if failed:
        raise failed[0]
    print(args.output)


if __name__ == "__main__":
    main()
