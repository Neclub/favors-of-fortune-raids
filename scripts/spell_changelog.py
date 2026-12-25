"""Store spell-data changelog rows and the last-checked and last-changed dates."""

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG_PATH = ROOT / "data" / "changelog.json"
STATUS_PATH = ROOT / "data" / "spell_status.json"
PATCH_STATE_PATH = ROOT / "data" / "patch_state.json"
ENDED_NOTE = "Spell data is no longer updated automatically."
EMPTY_NOTE = "No spell-data changes have been recorded."
SCHEDULE_END = "2027-12-31"


def _nth_weekday(year, month, weekday, n):
    first = datetime(year, month, 1)
    day = 1 + (weekday - first.weekday()) % 7 + 7 * (n - 1)
    return datetime(year, month, day)


def central_now():
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("America/Chicago"))
    except Exception:
        utc = datetime.now(timezone.utc)
        start = _nth_weekday(utc.year, 3, 6, 2).replace(hour=8, tzinfo=timezone.utc)
        end = _nth_weekday(utc.year, 11, 6, 1).replace(hour=7, tzinfo=timezone.utc)
        offset = timedelta(hours=-5 if start <= utc < end else -6)
        return utc.astimezone(timezone(offset))


def central_date():
    return central_now().date().isoformat()


def utc_stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read_json(path, fallback):
    if not path.is_file():
        return fallback
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_changelog(path=CHANGELOG_PATH):
    data = _read_json(path, {"note": "", "changes": []})
    if isinstance(data, list):
        return {"note": "", "changes": data}
    data.setdefault("note", "")
    data.setdefault("changes", [])
    return data


def save_changelog(data, path=CHANGELOG_PATH):
    _write_json(path, {"note": data.get("note") or "", "changes": list(data.get("changes") or [])})


def seed_status():
    checked = ""
    if PATCH_STATE_PATH.is_file():
        checked = _read_json(PATCH_STATE_PATH, {}).get("checked_at") or ""
    return {"lastChecked": checked, "lastChanged": checked}


def load_status(path=STATUS_PATH):
    data = _read_json(path, None)
    if not data:
        return seed_status()
    seeded = seed_status()
    return {
        "lastChecked": data.get("lastChecked") or seeded["lastChecked"],
        "lastChanged": data.get("lastChanged") or seeded["lastChanged"],
    }


def save_status(data, path=STATUS_PATH):
    _write_json(
        path,
        {
            "lastChecked": data.get("lastChecked") or "",
            "lastChanged": data.get("lastChanged") or "",
        },
    )


def mark_checked(when=None, path=STATUS_PATH):
    status = load_status(path)
    status["lastChecked"] = when or utc_stamp()
    save_status(status, path)
    return status


def record_spell_changes(changes, when=None, date=None, changelog_path=CHANGELOG_PATH, status_path=STATUS_PATH):
    """Append changelog rows only when the saved spell data changed."""
    stamp = when or utc_stamp()
    status = mark_checked(stamp, status_path)
    if not changes:
        return False
    changelog = load_changelog(changelog_path)
    day = date or central_date()
    for name, spell_id, field, previous, new in changes:
        changelog["changes"].append(
            {
                "date": day,
                "spell": name,
                "id": str(spell_id),
                "field": field,
                "previous": "" if previous is None else str(previous),
                "new": "" if new is None else str(new),
            }
        )
    save_changelog(changelog, changelog_path)
    status["lastChanged"] = stamp
    save_status(status, status_path)
    return True


def end_updates(changelog_path=CHANGELOG_PATH):
    changelog = load_changelog(changelog_path)
    if changelog.get("note") == ENDED_NOTE:
        return False
    changelog["note"] = ENDED_NOTE
    save_changelog(changelog, changelog_path)
    return True


def schedule_has_ended(today=None):
    return (today or central_date()) > SCHEDULE_END


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mark-checked", action="store_true", help="Save the current time as last checked.")
    parser.add_argument("--end-updates", action="store_true", help="Add the no-longer-updated changelog note.")
    parser.add_argument("--central-date", action="store_true", help="Print today's Central Time date.")
    parser.add_argument("--schedule-ended", action="store_true", help="Exit 0 when the Central date is after December 31, 2027.")
    args = parser.parse_args()
    if args.central_date:
        print(central_date())
        return 0
    if args.schedule_ended:
        return 0 if schedule_has_ended() else 1
    if args.mark_checked:
        mark_checked()
        print("Saved the last-checked date.")
        return 0
    if args.end_updates:
        if end_updates():
            print(ENDED_NOTE)
        else:
            print("The no-longer-updated note is already saved.")
        return 0
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
