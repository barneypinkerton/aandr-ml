"""Write (and optionally install) the macOS launchd job that runs the daily pipeline from 8am.

    python scripts/schedule_daily.py            # print the job file only
    python scripts/schedule_daily.py --install  # save it to ~/Library/LaunchAgents and load it
    python scripts/schedule_daily.py --remove   # unload and delete it

launchd checks at 8am, at login and every hour; each check runs `daily.py run --if-due`, which runs
today's study run only if it's due (src/catchup.py: after 8am, not already done, on mains power
until noon). So a day the Mac was shut down or asleep at 8am still gets its run the first time it's
on later that day. Checks with nothing to do exit at once and log nothing. caffeinate keeps the Mac
awake while a run is going. The job spends Chartmetric credits every day, within the budgets in
.env. Output goes to data/ops/daily.log.
The file holds local paths, so it is generated here rather than kept in the repo.
"""
import argparse
import os
import plistlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import config  # noqa: E402

LABEL = "local.aandr-ml.daily"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def job() -> dict:
    hour, minute = (int(x) for x in config.DAILY_START.split(":"))   # 8am, the same time the check uses
    return {
        "Label": LABEL,
        "ProgramArguments": ["/usr/bin/caffeinate", "-i", str(ROOT / ".venv" / "bin" / "python"),
                             str(ROOT / "src" / "daily.py"), "run", "--if-due"],
        "WorkingDirectory": str(ROOT),
        "StartCalendarInterval": {"Hour": hour, "Minute": minute},   # on time when the Mac is on
        "StartInterval": 3600,                                        # catch-up checks, hourly
        "RunAtLoad": True,                                            # and at login
        "StandardOutPath": str(ROOT / "data" / "ops" / "daily.log"),
        "StandardErrorPath": str(ROOT / "data" / "ops" / "daily.log"),
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--install", action="store_true")
    ap.add_argument("--remove", action="store_true")
    a = ap.parse_args()
    domain = f"gui/{os.getuid()}"
    if a.remove:
        subprocess.run(["launchctl", "bootout", domain, str(PLIST)], check=False)
        PLIST.unlink(missing_ok=True)
        print(f"removed {PLIST}")
        return
    data = plistlib.dumps(job())
    if not a.install:
        sys.stdout.write(data.decode())
        return
    (ROOT / "data" / "ops").mkdir(parents=True, exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    PLIST.write_bytes(data)
    subprocess.run(["launchctl", "bootout", domain, str(PLIST)], check=False, capture_output=True)
    subprocess.run(["launchctl", "bootstrap", domain, str(PLIST)], check=True)
    print(f"installed {PLIST}: runs daily from {config.DAILY_START}; checks hourly and at login to catch up")
    print(f"run a check now with:  launchctl kickstart {domain}/{LABEL}")


if __name__ == "__main__":
    main()
