#!/bin/bash
# SessionStart hook — puts the `cbh` CLI on PATH in cloud/mobile Claude Code
# sessions. Skills and slash commands load from the committed .claude/ tree with
# no hook; this only covers the deterministic `cbh` runner (engine/ also works
# directly as `python3 engine/<x>.py` from the repo root). Idempotent: installs
# only when the packaging inputs change. cbh is zero-dependency, so this is fast.
set -euo pipefail

cd "${CLAUDE_PROJECT_DIR:-.}"

# cbh installs into the system Python's site-packages (outside the checkout), so
# the install's freshness marker lives there too — it vanishes with the packages
# when a new container keeps the checkout but not the install.
purelib="$(python3 -I -c 'import sysconfig; print(sysconfig.get_path("purelib"))' 2>/dev/null || echo)"
if [ -n "$purelib" ]; then
  hashes="$purelib/.cbh-session-start.sha256"
  if ! sha256sum --check --status "$hashes" 2>/dev/null; then
    rm -f "$hashes"
    python3 -m pip install -e . --quiet --disable-pip-version-check
    sha256sum .claude/hooks/session-start.sh pyproject.toml cbh/cli.py 2>/dev/null > "$hashes" || rm -f "$hashes"
  fi
fi
