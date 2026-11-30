#!/usr/bin/env python3
"""Mirror the plugin's skills/ and commands/ into a committed .claude/ tree.

Cloud / mobile Claude Code sessions (claude.ai/code) never read a machine's
~/.claude/ — they auto-load only what a repo commits under .claude/skills/ and
.claude/commands/, scanned from the repo root at session start. The plugin keeps
its source of truth in skills/ and commands/ (the layout /plugin install reads on
desktop). This generator copies that source of truth into .claude/ so the same
bundle loads with zero account config in a web or mobile session started on this
repo.

Source of truth: skills/, commands/.  Generated + committed: .claude/skills/,
.claude/commands/.  Run with --check in CI to fail on drift.
"""
import filecmp
import os
import shutil
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAIRS = [
    (os.path.join(REPO, "skills"), os.path.join(REPO, ".claude", "skills")),
    (os.path.join(REPO, "commands"), os.path.join(REPO, ".claude", "commands")),
]
HEADER = (
    "# AUTO-GENERATED — do not edit by hand.\n"
    "# Mirror of the plugin's skills/ and commands/ so cloud & mobile Claude Code\n"
    "# sessions auto-load the bundle. Regenerate: python3 scripts/sync_claude_dir.py\n"
)


def _trees_match(src, dst):
    if not os.path.isdir(dst):
        return False
    cmp = filecmp.dircmp(src, dst)
    if cmp.left_only or cmp.right_only or cmp.diff_files or cmp.funny_files:
        return False
    for sub in cmp.common_dirs:
        if not _trees_match(os.path.join(src, sub), os.path.join(dst, sub)):
            return False
    return True


def check():
    drift = []
    for src, dst in PAIRS:
        if not _trees_match(src, dst):
            drift.append(os.path.relpath(dst, REPO))
    if drift:
        sys.stderr.write(
            "ERROR: committed .claude/ tree is out of sync with the source:\n"
        )
        for d in drift:
            sys.stderr.write(f"  - {d}\n")
        sys.stderr.write("Run: python3 scripts/sync_claude_dir.py\n")
        return 1
    print("OK: .claude/ mirror is in sync.")
    return 0


def build():
    for src, dst in PAIRS:
        if os.path.isdir(dst):
            shutil.rmtree(dst)
        shutil.copytree(src, dst)
    readme = os.path.join(REPO, ".claude", "README.md")
    os.makedirs(os.path.dirname(readme), exist_ok=True)
    with open(readme, "w", encoding="utf-8") as fh:
        fh.write(HEADER)
    total_skills = sum(
        1
        for n in os.listdir(PAIRS[0][1])
        if os.path.isdir(os.path.join(PAIRS[0][1], n))
    )
    total_cmds = sum(1 for n in os.listdir(PAIRS[1][1]) if n.endswith(".md"))
    print(f"Synced {total_skills} skills + {total_cmds} commands into .claude/")
    return 0


if __name__ == "__main__":
    sys.exit(check() if "--check" in sys.argv[1:] else build())
