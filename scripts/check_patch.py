"""Check whether the live EverQuest spell files changed since the last saved check.

Prints "changed=true" or "changed=false". When GITHUB_OUTPUT is set, the result is
also written there for GitHub Actions. The new fingerprint goes to --candidate.
The saved state file is updated only after the spell update succeeds, so a failed
run is tried again on the next scheduled check.
"""

import argparse
import hashlib
import json
import lzma
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import compare_spells

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATE = ROOT / "data" / "patch_state.json"


def live_manifest():
    server = compare_spells.SERVERS["live"]
    url = (
        "http://manifest.patch.daybreakgames.com/patch/sha/manifest/eq/"
        f"eq-en{server}/live/eq-en{server}.sha.soe"
    )
    blob = compare_spells.fetch(url)
    try:
        return compare_spells.decompress_lzma(blob)
    except lzma.LZMAError:
        return blob


def live_fingerprint():
    manifest = live_manifest()
    files = []
    for name in compare_spells.SPELL_FILES:
        info = compare_spells.find_manifest_file(manifest, name)
        if info is None:
            raise RuntimeError(f"{name} is not in the live manifest")
        files.append({"name": name, "path": info["path"]})
    digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode("utf-8")).hexdigest()
    return {"fingerprint": digest, "files": files}


def saved_fingerprint(state_path):
    if not state_path.is_file():
        return None
    return json.loads(state_path.read_text(encoding="utf-8")).get("fingerprint")


def write_github_output(changed):
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(f"changed={'true' if changed else 'false'}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE, help="Saved fingerprint file.")
    parser.add_argument("--candidate", type=Path, help="Write the current fingerprint to this file.")
    args = parser.parse_args()

    try:
        current = live_fingerprint()
    except Exception as exc:
        print(f"Could not read the live patch manifest: {exc}")
        return 1

    previous = saved_fingerprint(args.state)
    changed = previous != current["fingerprint"]
    current["checked_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if args.candidate:
        args.candidate.parent.mkdir(parents=True, exist_ok=True)
        args.candidate.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")

    if previous is None:
        print("No saved check yet. Treating the live spell files as changed.")
    elif changed:
        print("The live spell files changed since the last check.")
    else:
        print("The live spell files have not changed since the last check.")
    print(f"Fingerprint: {current['fingerprint']}")
    write_github_output(changed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
