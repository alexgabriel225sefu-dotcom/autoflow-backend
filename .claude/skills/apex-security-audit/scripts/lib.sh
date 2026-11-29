#!/usr/bin/env bash
# Shared helpers for run_scan.sh. Source only; do not execute.

# Expected: SCRIPT_DIR, AUDIT_DIR, ALLOWLIST_PY already set by the caller.

log() {
  local level="$1"
  shift
  printf '[%s] %s %s\n' "$level" "$(date '+%Y-%m-%d %H:%M:%S %Z')" "$*" | tee -a "$AUDIT_DIR/run.log"
}

info() { log INFO "$@"; }
warn() { log WARN "$@"; }
error() { log ERROR "$@"; }

append_event() {
  # Usage: append_event phase tool status [output_relpath] [reason]
  local phase="$1" tool="$2" status="$3" output="${4:-}" reason="${5:-}"
  python3 - "$AUDIT_DIR/raw/events.jsonl" "$phase" "$tool" "$status" "$output" "$reason" <<'PY'
import json, sys, datetime
path, phase, tool, status, output, reason = sys.argv[1:7]
event = {
    "ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    "phase": phase,
    "tool": tool,
    "status": status,
    "output": output or None,
    "reason": reason or None,
}
with open(path, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(event, ensure_ascii=False) + "\n")
PY
}

require_allowlisted_host() {
  local host="$1"
  python3 "$ALLOWLIST_PY" --check "$host" \
    --confirmed-file "$CONFIRMED_FILE" \
    ${CONFIRM_HOST_ARGS[@]+"${CONFIRM_HOST_ARGS[@]}"}
}

require_allowlisted_url() {
  local url="$1"
  python3 "$ALLOWLIST_PY" --check-url "$url" \
    --confirmed-file "$CONFIRMED_FILE" \
    ${CONFIRM_HOST_ARGS[@]+"${CONFIRM_HOST_ARGS[@]}"}
}


have_docker() {
  command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1
}

image_present() {
  local image="$1"
  docker image inspect "$image" >/dev/null 2>&1
}

ensure_image() {
  local image="$1"
  if image_present "$image"; then
    return 0
  fi
  if [[ "${PULL_IMAGES:-0}" == "1" ]]; then
    info "Pulling image $image"
    if docker pull "$image"; then
      return 0
    fi
    warn "Failed to pull $image"
    return 1
  fi
  warn "Image not present locally: $image (pass --pull to fetch it)"
  return 1
}


docker_run_logged() {
  local phase="$1" tool="$2" image="$3" output_rel="$4"
  shift 4
  if ! have_docker; then
    warn "Docker is not available; skipping $tool"
    append_event "$phase" "$tool" "skipped" "" "docker not available"
    return 1
  fi
  if ! ensure_image "$image"; then
    append_event "$phase" "$tool" "skipped" "" "image missing: $image"
    return 1
  fi
  mkdir -p "$(dirname "$AUDIT_DIR/raw/$output_rel")" "$(dirname "$AUDIT_DIR/raw/${output_rel}.docker.log")"
  if [[ "${DRY_RUN:-0}" == "1" ]]; then
    info "DRY-RUN: docker run --rm $*  (image $image, output $output_rel)"
    append_event "$phase" "$tool" "dry-run" "$output_rel" ""
    return 0
  fi
  info "Running $tool"
  local status=0
  # Intentionally unquoted-free: callers pass a safe, hard-coded argument array.
  if ! docker run --rm --network bridge "$@" >"$AUDIT_DIR/raw/${output_rel}.docker.log" 2>&1; then
    status=$?
    warn "$tool exited with status $status (see raw/${output_rel}.docker.log)"
    append_event "$phase" "$tool" "failed" "$output_rel" "exit $status"
    return 1
  fi
  append_event "$phase" "$tool" "ran" "$output_rel" ""
  return 0
}
