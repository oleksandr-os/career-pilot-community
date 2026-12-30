"""Manage one opt-in LaunchAgent in the current macOS user's login session."""

import os
import plistlib
import subprocess
import sys
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo

LABEL = "local.careerpilot.community.daily"
ROOT = Path(__file__).resolve().parents[2]


def definition(at: str, zone: ZoneInfo, database: Path, preferences: Path, output: Path,
               email_config: Path | None = None) -> dict:
    try:
        clock = time.fromisoformat(at)
        if clock.strftime("%H:%M") != at:
            raise ValueError
    except ValueError as exc:
        raise ValueError("Use a 24-hour local time such as 07:17.") from exc
    database = database.resolve()
    args = [sys.executable, "-m", "backend.app.cli", "run-daily", "--timezone", zone.key,
            "--preferences", str(preferences.resolve()), "--output-dir", str(output.resolve())]
    if email_config is not None:
        args.extend(["--email-config", str(email_config.resolve())])
    return {
        "Label": LABEL,
        "ProgramArguments": args,
        "EnvironmentVariables": {"CAREERPILOT_DB_PATH": str(database)},
        "WorkingDirectory": str(ROOT),
        "StartCalendarInterval": {"Hour": clock.hour, "Minute": clock.minute},
        "StandardOutPath": str(database.parent / "schedule.log"),
        "StandardErrorPath": str(database.parent / "schedule-error.log"),
    }


def manage(action: str, config: dict | None = None) -> dict:
    if sys.platform != "darwin":
        raise ValueError("The schedule manager requires macOS. Other POSIX timers can invoke run-daily.")
    path = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    domain = f"gui/{os.getuid()}"
    service = f"{domain}/{LABEL}"
    if action == "enable":
        path.parent.mkdir(parents=True, exist_ok=True)
        Path(config["StandardOutPath"]).parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            plistlib.dump(config, stream)
        try:
            subprocess.run(["/bin/launchctl", "bootstrap", domain, str(path)], check=True)
        except (subprocess.CalledProcessError, OSError):
            path.unlink()
            raise
        return {"status": "enabled", "label": LABEL, "plist": str(path)}
    loaded = subprocess.run(["/bin/launchctl", "print", service], capture_output=True).returncode == 0
    if action == "status":
        return {"installed": path.exists(), "loaded": loaded, "label": LABEL}
    if loaded:
        subprocess.run(["/bin/launchctl", "bootout", service], check=True)
    path.unlink(missing_ok=True)
    return {"status": "disabled", "label": LABEL}
