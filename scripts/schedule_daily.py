"""Write (and optionally install) the macOS launchd job that runs the daily pipeline at 8am.

    python scripts/schedule_daily.py            # print the job file only
    python scripts/schedule_daily.py --install  # save it to ~/Library/LaunchAgents and load it
    python scripts/schedule_daily.py --remove   # unload and delete it

launchd runs a missed 8am job when the Mac wakes from sleep (not if it was shut down). The job
spends Chartmetric credits every day, within the budgets in .env. Output goes to data/ops/daily.log.
The file holds local paths, so it is generated here rather than kept in the repo.
"""
import argparse
import os
import plistlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LABEL = "local.aandr-ml.daily"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def job(hour: int = 8, minute: int = 0) -> dict:
    return {
        "Label": LABEL,
        "ProgramArguments": [str(ROOT / ".venv" / "bin" / "python"), str(ROOT / "src" / "daily.py"), "run"],
        "WorkingDirectory": str(ROOT),
        "StartCalendarInterval": {"Hour": hour, "Minute": minute},
        "StandardOutPath": str(ROOT / "data" / "ops" / "daily.log"),
        "StandardErrorPath": str(ROOT / "data" / "ops" / "daily.log"),
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--install", action="store_true")
    ap.add_argument("--remove", action="store_true")
    ap.add_argument("--hour", type=int, default=8)
    a = ap.parse_args()
    domain = f"gui/{os.getuid()}"
    if a.remove:
        subprocess.run(["launchctl", "bootout", domain, str(PLIST)], check=False)
        PLIST.unlink(missing_ok=True)
        print(f"removed {PLIST}")
        return
    data = plistlib.dumps(job(a.hour))
    if not a.install:
        sys.stdout.write(data.decode())
        return
    (ROOT / "data" / "ops").mkdir(parents=True, exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    PLIST.write_bytes(data)
    subprocess.run(["launchctl", "bootout", domain, str(PLIST)], check=False, capture_output=True)
    subprocess.run(["launchctl", "bootstrap", domain, str(PLIST)], check=True)
    print(f"installed {PLIST}: runs daily at {a.hour:02d}:00")


if __name__ == "__main__":
    main()
