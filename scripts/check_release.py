"""Check staged and reachable Git blobs, emitting counts without file contents."""

import argparse
import json
import re
import subprocess
from pathlib import PurePosixPath


ROOT_FILES = {".gitignore", ".gitattributes", ".env.example", "AGENTS.md", "LICENSE",
              "README.md", "requirements.txt", "name_capstone2.txt", "demo-captions.srt"}
DIRECTORIES = {"docs", "prompts", "scripts", "src", "tests"}
TEXT_SUFFIXES = {".md", ".txt", ".srt", ".py", ".css", ".html", ".js"}
PRIVATE_NAMES = {"exports", "company_files", "capstone2_student", "instance", "vault", "data",
                 "raw", "index", "screenshots", "__pycache__", ".venv", "node_modules"}
TOKEN = re.compile(
    rb"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bsk-(?:proj-)?[A-Za-z0-9_-]{25,}\b"
    rb"|\bgh[pousr]_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{35,}\b"
    rb"|\b\d{8,12}:[A-Za-z0-9_-]{30,}\b|\bAKIA[A-Z0-9]{16}\b"
)
ASSIGNMENT = re.compile(
    rb"(?im)^\s*(?:export\s+|set\s+\"?)?(?:FREIGHT_VAULT_KEY|STAFF_SESSION_SECRET|TELEGRAM_BOT_TOKEN"
    rb"|LOCAL_AI_API_KEY|CITATION_ACCESS_TOKEN)\s*=\s*[^\s]+"
)


def git(*args):
    return subprocess.run(["git", *args], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout


def allowed(name, mode):
    path = PurePosixPath(name)
    if mode not in {b"100644", b"100755"} or any(part.lower() in PRIVATE_NAMES for part in path.parts):
        return False
    return (name in ROOT_FILES or name == "logs/masked-run.log" or
            len(path.parts) > 1 and path.parts[0] in DIRECTORIES and path.suffix.lower() in TEXT_SUFFIXES)


def staged():
    for entry in git("ls-files", "-z", "--stage").split(b"\0"):
        if entry:
            metadata, name = entry.split(b"\t", 1)
            mode, oid, stage = metadata.split()
            yield name.decode("utf-8"), mode if stage == b"0" else b"", oid


def history():
    for commit in git("rev-list", "--all", "--reflog").decode().split():
        for entry in git("ls-tree", "-r", "-z", commit).split(b"\0"):
            if entry:
                metadata, name = entry.split(b"\t", 1)
                mode, _, oid = metadata.split()
                yield name.decode("utf-8"), mode, oid


def scan(entries, reviewed):
    total, unsafe_paths, unsafe_content = 0, 0, 0
    for name, mode, oid in entries:
        total += 1
        if not allowed(name, mode):
            unsafe_paths += 1
            continue
        if oid not in reviewed:
            data = git("cat-file", "blob", oid.decode())
            try:
                data.decode("utf-8")
                binary = b"\0" in data
            except UnicodeError:
                binary = True
            reviewed[oid] = binary or bool(TOKEN.search(data))
        exact_config = name == ".env.example" and bool(ASSIGNMENT.search(git("cat-file", "blob", oid.decode())))
        unsafe_content += reviewed[oid] or exact_config
    return {"files": total, "path_flags": unsafe_paths, "content_flags": unsafe_content}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-history", action="store_true")
    args = parser.parse_args()
    reviewed = {}
    try:
        index = scan(staged(), reviewed)
        revisions = scan(set(history()), reviewed)
    except (OSError, subprocess.CalledProcessError, UnicodeError, ValueError):
        raise SystemExit("Could not scan this Git repository.") from None
    print(json.dumps({"staged": index, "history": revisions, "unique_blobs": len(reviewed)}))
    if not index["files"] or args.require_history and not revisions["files"]:
        return 1
    return int(any(section[key] for section in (index, revisions) for key in ("path_flags", "content_flags")))


if __name__ == "__main__":
    raise SystemExit(main())
