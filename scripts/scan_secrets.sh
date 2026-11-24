#!/usr/bin/env bash
# Quick secret scan for frontend + extension code. Run from the repo root.
# Also add gitleaks to CI / pre-commit for full-history coverage.
set -u
status=0
PATTERNS='sk-ant-|sb_secret_|service_role|SERVICE_ROLE|postgres(ql)?://[^ "'"'"']+:[^ "'"'"']+@|-----BEGIN (RSA |EC )?PRIVATE KEY-----|re_[A-Za-z0-9]{20,}'

for dir in frontend extension; do
  [ -d "$dir" ] || continue
  if grep -rEn --exclude-dir=node_modules --exclude-dir=.next --exclude-dir=dist --exclude-dir=.git \
       --exclude='*.example' -e "$PATTERNS" "$dir"; then
    echo "!! Possible secret in $dir/ (see lines above)"; status=1
  fi
done

# Real .env files must never be tracked by git.
if git rev-parse --git-dir >/dev/null 2>&1; then
  if git ls-files | grep -E '(^|/)\.env($|\.)' | grep -v '\.example$'; then
    echo "!! .env file is tracked by git"; status=1
  fi
fi

[ $status -eq 0 ] && echo "No obvious secrets found."
exit $status
