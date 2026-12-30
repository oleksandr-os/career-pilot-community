"""Create a local search configuration, preserving any existing documents."""

import os
from pathlib import Path
from zoneinfo import ZoneInfo

from .discovery import Preferences


def _create(path, text):
    try:
        with open(path, "x", encoding="utf-8", opener=lambda name, flags: os.open(name, flags, 0o600)) as file:
            file.write(text)
    except FileExistsError:
        pass


def _terms(prompt):
    return [value.strip() for value in input(prompt).split(",") if value.strip()]


def initialize_search(directory: Path):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / "preferences.json"
    if path.exists():
        Preferences.model_validate_json(path.read_bytes())
    else:
        roles = _terms("Target titles, separated by commas: ")
        regions = _terms("Remote hiring regions, e.g. Canada, Anywhere (blank for hybrid only): ")
        cities = _terms("Hybrid cities (blank for remote only): ")
        floor = input("Minimum annual base salary in USD (blank for no filter): ").strip()
        prefs = Preferences(roles=roles, remote_regions=regions, hybrid_locations=cities,
                            preferred_employment=["Full Time"], annual_usd_min=floor or None,
                            public_feeds=[], jobicy_industry=None)
        _create(path, prefs.model_dump_json(indent=2) + "\n")
    zone_path = directory / "timezone.txt"
    if not zone_path.exists():
        zone = input("Reporting timezone, e.g. Europe/Berlin [UTC]: ").strip() or "UTC"
        _create(zone_path, ZoneInfo(zone).key + "\n")
    zone = configured_zone(directory)
    if not (directory / "resume-profile.json").exists():
        for stem in ("master-resume", "experience-bank"):
            if not (directory / f"{stem}.docx").exists():
                _create(directory / f"{stem}.txt", "")
    return {"preferences": str(path), "timezone": zone.key,
            "next": "Fill master-resume.txt and experience-bank.txt with reviewed experience, or use one DOCX per source. Then run run-daily."}


def configured_zone(directory: Path) -> ZoneInfo:
    path = directory / "timezone.txt"
    return ZoneInfo(path.read_text().strip() if path.exists() else "UTC")
