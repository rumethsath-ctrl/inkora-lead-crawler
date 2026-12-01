#!/usr/bin/env bash
set -euo pipefail

fixture=$(mktemp -d)
trap 'rm -f -- "$fixture/gh" "$fixture/dispatch"; rmdir -- "$fixture"' EXIT
here=$(dirname "$0")
export PATH="$fixture:$PATH"
export GITHUB_REPOSITORY=example/crawler GITHUB_RUN_ID=42
export DISPATCH_LOG="$fixture/dispatch"

cat > "$fixture/gh" <<'BASH'
#!/usr/bin/env bash
set -euo pipefail
case "$1/$2" in
  run/list) printf '%s\n' "$RUNS" ;;
  workflow/run) printf '%s\n' "$*" >> "$DISPATCH_LOG" ;;
  *) exit 3 ;;
esac
BASH
chmod +x "$fixture/gh"

export RUNS='[{"databaseId":42,"status":"in_progress"},{"databaseId":43,"status":"pending"}]'
bash "$here/dispatch_if_idle.sh" email-finder.yml 0
test ! -e "$DISPATCH_LOG"

export RUNS='[{"databaseId":42,"status":"in_progress"}]'
bash "$here/dispatch_if_idle.sh" lead-crawler.yml 0 -f recovery_attempt=2
grep -Fx 'workflow run lead-crawler.yml --repo example/crawler --ref main -f recovery_attempt=2' "$DISPATCH_LOG"
: > "$DISPATCH_LOG"

record() {
  jq -nc --arg conclusion "$1" --arg updatedAt "$2" \
    '[{databaseId:43,status:"completed",conclusion:$conclusion,updatedAt:$updatedAt}]'
}
RUNS=$(record success "$(date -u +%Y-%m-%dT%H:%M:%SZ)")
bash "$here/dispatch_if_idle.sh" continuous-discovery.yml 40
test ! -s "$DISPATCH_LOG"

RUNS=$(record failure "$(date -u +%Y-%m-%dT%H:%M:%SZ)")
bash "$here/dispatch_if_idle.sh" continuous-discovery.yml 40
grep -Fx 'workflow run continuous-discovery.yml --repo example/crawler --ref main' "$DISPATCH_LOG"
: > "$DISPATCH_LOG"

RUNS=$(record success "$(date -u -d '45 minutes ago' +%Y-%m-%dT%H:%M:%SZ)")
bash "$here/dispatch_if_idle.sh" worldwide-discovery.yml 40
grep -Fx 'workflow run worldwide-discovery.yml --repo example/crawler --ref main' "$DISPATCH_LOG"
: > "$DISPATCH_LOG"

RUNS='bad JSON'
if bash "$here/dispatch_if_idle.sh" email-finder.yml 0; then
  echo "An invalid run list should fail closed." >&2
  exit 1
fi
test ! -s "$DISPATCH_LOG"
