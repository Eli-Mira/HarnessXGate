#!/usr/bin/env python3
"""Live terminal monitor for HarnessXGate (active workers, engine counts, recent events)."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import vex_fleet_dispatch as fleet  # noqa: E402


def render(once: bool = False, interval: float = 1.0) -> int:
    interval = max(0.05, float(interval))
    while True:
        st = fleet.get_fleet_status(events_limit=12)
        if not once:
            sys.stdout.write("\x1b[2J\x1b[H")
        lines = [
            f"=== HarnessXGate Live Monitor ({time.strftime('%H:%M:%S')}) ===",
            f"Active workers: {st.get('active_count', 0)} | By engine: {st.get('by_engine') or 'none'}",
            "",
            "-- Active --",
        ]
        if st.get("active_runs"):
            for r in st["active_runs"]:
                if isinstance(r, dict):
                    lines.append(
                        f"  [{r.get('run_id','?')}] {r.get('engine','?')} / {r.get('model','?')} ({r.get('elapsed_s','?')}s) :: {r.get('prompt_preview','')}"
                    )
        else:
            lines.append("  (idle)")
        lines.append("")
        lines.append("-- Recent Completed --")
        for r in (st.get("recent_runs") or [])[:5]:
            if not isinstance(r, dict):
                continue
            tag = "OK" if r.get("ok") else "FAIL"
            lines.append(
                f"  [{r.get('run_id','?')}] {tag} {r.get('engine','?')} / {r.get('model','?')} ({r.get('elapsed_s','?')}s) :: {r.get('prompt_preview','')}"
            )
        lines.append("")
        lines.append("-- Live Events --")
        for ev in st.get("recent_events") or []:
            lines.append(f"  {ev}")
        sys.stdout.write("\n".join(lines) + "\n")
        sys.stdout.flush()
        if once:
            return 0
        time.sleep(interval)


def main() -> int:
    p = argparse.ArgumentParser(description="HarnessXGate live worker & engine monitor")
    p.add_argument("--once", action="store_true", help="Print snapshot once and exit")
    p.add_argument("--interval", type=float, default=1.0, help="Refresh interval in seconds")
    args = p.parse_args()
    try:
        return render(once=args.once, interval=args.interval)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
