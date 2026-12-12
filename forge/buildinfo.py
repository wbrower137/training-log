"""Write build.json for the container image: the git commit it was built from.

The Dockerfile runs this in a throwaway stage with the repo's .git, so the image itself
carries only the JSON. The server reports it at /api/health and stamps it into the
logger page, which lets the Status page tell when the phone has an older page than forge.

    python3 forge/buildinfo.py <repo dir> <output json>
"""
import json
import subprocess
import sys
from datetime import datetime, timezone


def info(repo):
    try:
        out = subprocess.run(["git", "-c", "safe.directory=*", "-C", str(repo), "log", "-1", "--format=%h%n%cI%n%s"],
                             capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return {"commit": "dev"}
    commit, committed, subject = (out.split("\n", 2) + ["", ""])[:3]
    return {"commit": commit.strip() or "dev", "committed": committed.strip(), "subject": subject.strip()}


if __name__ == "__main__":
    b = info(sys.argv[1])
    b["built"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with open(sys.argv[2], "w") as f:
        json.dump(b, f)
    print(json.dumps(b))
