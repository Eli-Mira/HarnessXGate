#!/usr/bin/env python3
"""Live terminal monitor for HarnessXGate (`hxg watch`)."""

from __future__ import annotations

import sys
import time

from harnessxgate import router


def render_watch(*, once: bool = False, interval: float = 1.0) -> int:
    interval = max(0.05, float(interval))
    while True:
        st = router.get_fleet_status(events_limit=12)
        if not once:
            sys.stdout.write("\x1b[2J\x1b[H")
        by_eng = ", ".join(f"{k}:{v}" for k, v in (st.get("by_engine") or {}).items()) or "none"
        lines = [
            f"=== HarnessXGate Live Monitor ({time.strftime('%H:%M:%S')}) ===",
            f"Active workers: {st.get('active_count', 0)} | By engine: {by_eng}",
            "",
            "-- Active --",
        ]
        if st.get("active_runs"):
            for r in st["active_runs"]:
                if not isinstance(r, dict):
                    continue
                lines.append(f"  [{r.get('run_id','?')}] {r.get('engine','?')} / {r.get('model','?')} ({r.get('elapsed_s','?')}s) :: {r.get('prompt_preview','')}")
        else:
            lines.append("  (idle)")
        lines.append("")
        lines.append("-- Recent Completed --")
        for r in (st.get("recent_runs") or [])[:5]:
            if not isinstance(r, dict):
                continue
            tag = "OK" if r.get("ok") else "FAIL"
            lines.append(f"  [{r.get('run_id','?')}] {tag} {r.get('engine','?')} / {r.get('model','?')} ({r.get('elapsed_s','?')}s) :: {r.get('prompt_preview','')}")
        lines.append("")
        lines.append("-- Live Events --")
        for ev in st.get("recent_events") or []:
            lines.append(f"  {ev}")
        sys.stdout.write("\n".join(lines) + "\n")
        sys.stdout.flush()
        if once:
            return 0
        time.sleep(interval)
