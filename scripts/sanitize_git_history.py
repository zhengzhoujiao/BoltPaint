"""Preview local history anonymization. --apply rewrites the current branch only.

Creates a private recovery bundle under .git before rewriting. Does not push,
delete remote refs, expire reflogs, or touch working files. Old local objects and
the bundle remain private; publish by pushing Git refs, never by uploading .git.
"""
import argparse
import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

NAME = "BoltPaint Contributors"
EMAIL = "contributors@users.noreply.github.com"
SANITIZED_PATHS = ("deploy/README.md", "backend/database/init_db.py")


def git(*args, data=None, env=None):
    return subprocess.check_output(["git", *args], input=data, env=env)


def sanitize(path, content):
    text = content.decode("utf-8")
    if path == "deploy/README.md":
        text = re.sub(r"The deployed project lives at `[^`]+`\.",
                      "Deploy the checkout in a directory managed by your deployment account.", text)
        text = re.sub(r"The administrator's initial credentials are stored separately on the server\s+at `[^`]+` \(mode `600`\)\.",
                      "Store initial administrator credentials in your private secret manager.", text)
        text = re.sub(r"The public gateway configuration backup is stored beside its original file\s+under `[^`]+`\.",
                      "Keep gateway configuration backups in private deployment storage.", text)
    elif path == "backend/database/init_db.py":
        # The demonstration user does not require a real-looking phone number.
        text = re.sub(r'(?m)^\s*"phone": "1[3-9][0-9]{9}",\r?\n', "", text)
    return text.encode("utf-8")


def check_history(refs=None):
    """Report locations and categories only; never print the private values."""
    if refs:
        targets = [git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
                   for ref in refs]
        commits = git("rev-list", *targets).decode().splitlines()
    else:
        commits = git("rev-list", "--all", "--reflog").decode().splitlines()
    findings = []
    for commit in commits:
        raw = git("cat-file", "commit", commit)
        header = raw.split(b"\n\n", 1)[0].decode("utf-8")
        for role in ("author", "committer"):
            identity = next(line for line in header.splitlines() if line.startswith(role + " "))
            expected = f"{role} {NAME} <{EMAIL}> "
            if not identity.startswith(expected):
                findings.append({"commit": commit, "kind": "personal_commit_identity", "role": role})
        for path in SANITIZED_PATHS:
            entry = git("ls-tree", commit, "--", path).decode().strip()
            if not entry:
                continue
            blob = entry.split("\t", 1)[0].split()[2]
            original = git("cat-file", "blob", blob)
            if sanitize(path, original) != original:
                findings.append({"commit": commit, "kind": "private_content", "path": path})
    git_dir = Path(git("rev-parse", "--absolute-git-dir").decode().strip())
    report = {
        "scope": refs or ["all local refs and reflogs"],
        "commits_checked": len(commits),
        "findings": findings,
        "private_recovery_bundles": len(list((git_dir / "privacy-backups").glob("*.bundle"))),
        "note": "Checks known identity/deployment/phone findings, not arbitrary secrets. "
                "Remote state, unreachable objects and recovery bundle contents need separate scans.",
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if findings else 0


def main(apply=False):
    if git("rev-parse", "--is-shallow-repository").strip() != b"false":
        raise RuntimeError("Use a complete clone before rewriting history")
    branch = git("symbolic-ref", "HEAD").decode().strip()
    if git("diff", "--cached", "--name-only").strip():
        raise RuntimeError("Unstage changes before applying history cleanup")
    old_head = git("rev-parse", "HEAD").decode().strip()
    commits = git("rev-list", "--reverse", "--topo-order", "HEAD").decode().splitlines()
    print(f"{'APPLY' if apply else 'PREVIEW'}: {len(commits)} commits on {branch}")
    print(f"Replacement identity: {NAME} <{EMAIL}>")
    print("Paths: deploy/README.md, backend/database/init_db.py")
    if not apply:
        return

    git_dir = Path(git("rev-parse", "--absolute-git-dir").decode().strip())
    backup_dir = git_dir / "privacy-backups"
    backup_dir.mkdir(exist_ok=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup = backup_dir / f"before-sanitize-{stamp}.bundle"
    git("bundle", "create", str(backup), "--all")
    mapping = {}
    with tempfile.TemporaryDirectory(prefix="boltpaint-history-") as temporary:
        environment = os.environ.copy()
        environment["GIT_INDEX_FILE"] = str(Path(temporary) / "index")
        for commit in commits:
            raw = git("cat-file", "commit", commit)
            header, message = raw.split(b"\n\n", 1)
            lines = header.decode().splitlines()
            if any(line.startswith(("gpgsig ", "mergetag ", "encoding ")) for line in lines):
                raise RuntimeError("Signed or non-default-encoded commits require manual review; branch unchanged")
            tree = next(line[5:] for line in lines if line.startswith("tree "))
            git("read-tree", tree, env=environment)
            for path in SANITIZED_PATHS:
                entry = git("ls-tree", tree, "--", path).decode().strip()
                if not entry:
                    continue
                metadata, _ = entry.split("\t", 1)
                mode, _, blob = metadata.split()
                original = git("cat-file", "blob", blob)
                cleaned = sanitize(path, original)
                if cleaned != original:
                    replacement = git("hash-object", "-w", "--stdin", data=cleaned).decode().strip()
                    git("update-index", "--cacheinfo", mode, replacement, path, env=environment)
            new_tree = git("write-tree", env=environment).decode().strip()
            commit_env = environment.copy()
            for role in ("author", "committer"):
                identity = next(line for line in lines if line.startswith(role + " "))
                _, timestamp, zone = identity.rsplit(" ", 2)
                prefix = "GIT_" + role.upper()
                commit_env[prefix + "_NAME"] = NAME
                commit_env[prefix + "_EMAIL"] = EMAIL
                commit_env[prefix + "_DATE"] = timestamp + " " + zone
            args = ["commit-tree", new_tree]
            for line in lines:
                if line.startswith("parent "):
                    args.extend(["-p", mapping[line[7:]]])
            mapping[commit] = git(*args, data=message, env=commit_env).decode().strip()
    new_head = mapping[old_head]
    git("update-ref", branch, new_head, old_head)
    # Match the index to the new base while preserving all unstaged working edits.
    git("read-tree", new_head)
    git("config", "--local", "user.name", NAME)
    git("config", "--local", "user.email", EMAIL)
    print(f"Rewritten HEAD: {old_head[:12]} -> {new_head[:12]}")
    print(f"Private recovery bundle: {backup}")
    print("Remote refs are unchanged. A remote history replacement needs a separate force-with-lease push.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--check", action="store_true", help="Check known historical privacy findings without rewriting")
    parser.add_argument("--ref", action="append", help="Limit --check to a reviewed commit/ref; repeatable")
    args = parser.parse_args()
    if args.ref and not args.check:
        parser.error("--ref requires --check")
    if args.check:
        raise SystemExit(check_history(args.ref))
    main(args.apply)
