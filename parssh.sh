#!/usr/bin/env bash
set -euo pipefail

# Parallel SSH runner with vtysh support (Bash version)

print_usage() {
	cat <<'EOF'
Usage: parssh.sh -t TARGET [-t TARGET ...] [options]

Targets:
  -t, --target TARGET         SSH target (user@host or host) [repeatable]
  --user USER                 Default user if not in target

SSH options:
  -i, --identity-file PATH    SSH private key
  --port N                    SSH port (default: 22)
  --strict-host-key-checking {accept-new|yes|no} (default: accept-new)

Commands:
  -c, --command CMD           Command to run remotely [repeatable]
  --command-file FILE         File of commands (one per line; '#' comments)
  --targets-file FILE         File of targets (one per line; '#' comments)
  --timeout SECONDS           Per-host timeout
  --max-parallel N            Max concurrent SSH sessions (default: number of targets)
  --retry N                   Retry failed hosts up to N additional times (default: 0)
  --retry-delay SECONDS       Seconds between retries (default: 2)

VTYSH mode:
  --vtysh                     Treat commands as vtysh -c entries
  --vtysh-sudo                Run 'sudo -n vtysh'
  --vtysh-config              Prepend 'configure terminal'
  --vtysh-write               Append 'write memory'
  --vtysh-file REMOTE_PATH    Run 'vtysh -f REMOTE_PATH' on targets (exclusive with -c/--command-file/--vtysh-config/--vtysh-write)

General:
  --dry-run                   Print planned SSH/vtysh commands and exit
  --json                      Print JSON summary at the end
  --stop-on-first-failure     Attempt to cancel remaining hosts after first failure
  -h, --help                  Show this help
EOF
}

# Defaults
PORT=22
STRICT_HOST_KEY_CHECKING="accept-new"
TIMEOUT=""
MAX_PARALLEL=""
USER_DEFAULT=""
IDENTITY_FILE=""
RETRY=0
RETRY_DELAY=2
DID_FAIL=0
DRY_RUN=0
JSON_SUMMARY=0
STOP_ON_FIRST_FAILURE=0

VTYSH_MODE=0
VTYSH_SUDO=0
VTYSH_CONFIG=0
VTYSH_WRITE=0
VTYSH_FILE=""

TARGETS=()
COMMANDS=()
COMMAND_FILE=""
TARGETS_FILE=""

# Simple long-options parser
while [[ $# -gt 0 ]]; do
	case "$1" in
		-h|--help)
			print_usage; exit 0;
			;;
		-t|--target)
			[[ $# -lt 2 ]] && { echo "Missing value for $1" >&2; exit 2; }
			TARGETS+=("$2"); shift 2;
			;;
		--user)
			USER_DEFAULT=${2:-}; shift 2;
			;;
		-i|--identity-file)
			IDENTITY_FILE=${2:-}; shift 2;
			;;
		--port)
			PORT=${2:-22}; shift 2;
			;;
		--strict-host-key-checking)
			STRICT_HOST_KEY_CHECKING=${2:-accept-new}; shift 2;
			;;
		-c|--command)
			COMMANDS+=("$2"); shift 2;
			;;
		--command-file)
			COMMAND_FILE=${2:-}; shift 2;
			;;
		--targets-file)
			TARGETS_FILE=${2:-}; shift 2;
			;;
		--timeout)
			TIMEOUT=${2:-}; shift 2;
			;;
		--max-parallel)
			MAX_PARALLEL=${2:-}; shift 2;
			;;
		--retry)
			RETRY=${2:-0}; shift 2;
			;;
		--retry-delay)
			RETRY_DELAY=${2:-2}; shift 2;
			;;
		--vtysh)
			VTYSH_MODE=1; shift 1;
			;;
		--vtysh-sudo)
			VTYSH_SUDO=1; shift 1;
			;;
		--vtysh-config)
			VTYSH_CONFIG=1; shift 1;
			;;
		--vtysh-write)
			VTYSH_WRITE=1; shift 1;
			;;
		--vtysh-file)
			VTYSH_FILE=${2:-}; shift 2;
			;;
		--dry-run)
			DRY_RUN=1; shift 1;
			;;
		--json)
			JSON_SUMMARY=1; shift 1;
			;;
		--stop-on-first-failure)
			STOP_ON_FIRST_FAILURE=1; shift 1;
			;;
		*)
			echo "Unknown option: $1" >&2; print_usage; exit 2;
			;;
	esac
done

# Validate
if [[ -n "$TARGETS_FILE" ]]; then
	if [[ ! -f "$TARGETS_FILE" ]]; then
		echo "--targets-file not found: $TARGETS_FILE" >&2; exit 2;
	fi
	while IFS= read -r line || [[ -n "$line" ]]; do
		line="${line%%$'\r'}"
		[[ -z "$line" || "${line:0:1}" == "#" ]] && continue
		TARGETS+=("$line")
	done < "$TARGETS_FILE"
fi

if [[ ${#TARGETS[@]} -lt 2 ]]; then
	echo "Provide at least two --target entries." >&2; exit 2;
fi

# Load commands from file if provided
if [[ -n "$COMMAND_FILE" ]]; then
	if [[ ! -f "$COMMAND_FILE" ]]; then
		echo "--command-file not found: $COMMAND_FILE" >&2; exit 2;
	fi
	while IFS= read -r line || [[ -n "$line" ]]; do
		line="${line%%$'\r'}"
		[[ -z "$line" || "${line:0:1}" == "#" ]] && continue
		COMMANDS+=("$line")
	done < "$COMMAND_FILE"
fi

# vtysh-file exclusivity
if [[ -n "$VTYSH_FILE" ]]; then
	if [[ ${#COMMANDS[@]} -gt 0 || -n "$COMMAND_FILE" ]]; then
		echo "--vtysh-file cannot be used with --command/--command-file." >&2; exit 2;
	fi
	if [[ $VTYSH_CONFIG -eq 1 || $VTYSH_WRITE -eq 1 ]]; then
		echo "--vtysh-file cannot be combined with --vtysh-config/--vtysh-write." >&2; exit 2;
	fi
fi

if [[ ${#COMMANDS[@]} -eq 0 && -z "$VTYSH_FILE" ]]; then
	echo "Provide at least one --command, a --command-file, or --vtysh-file." >&2; exit 2;
fi

# Normalize targets with default user
normalize_target() {
	local t="$1"
	if [[ "$t" == *"@"* ]]; then
		printf '%s' "$t"
	else
		if [[ -n "$USER_DEFAULT" ]]; then
			printf '%s@%s' "$USER_DEFAULT" "$t"
		else
			printf '%s' "$t"
		fi
	fi
}

# Build SSH command (array)
build_ssh_cmd() {
	local target="$1"; shift
	local -a cmd=(ssh -p "$PORT" -o BatchMode=yes -o "StrictHostKeyChecking=$STRICT_HOST_KEY_CHECKING")
	if [[ -n "$IDENTITY_FILE" ]]; then
		cmd+=( -i "$IDENTITY_FILE" )
	fi
	cmd+=("$target" bash -lc "$1")
	printf '%s\0' "${cmd[@]}"
}

# Construct remote command string
build_remote_command() {
	if [[ $VTYSH_MODE -eq 1 ]]; then
		local -a v=( )
		if [[ $VTYSH_SUDO -eq 1 ]]; then
			v+=(sudo -n vtysh)
		else
			v+=(vtysh)
		fi
		if [[ -n "$VTYSH_FILE" ]]; then
			v+=(-f "$VTYSH_FILE")
		else
			if [[ $VTYSH_CONFIG -eq 1 ]]; then
				v+=(-c "configure terminal")
			fi
			local c
			for c in "${COMMANDS[@]}"; do
				v+=(-c "$c")
			done
			if [[ $VTYSH_WRITE -eq 1 ]]; then
				v+=(-c "write memory")
			fi
		fi
		printf -v joined '%q ' "${v[@]}"
		printf '%s' "$joined"
	else
		local joined=""
		local i
		for i in "${COMMANDS[@]}"; do
			if [[ -z "$joined" ]]; then
				joined="$i"
			else
				joined+=" && $i"
			fi
		done
		printf '%q' "$joined"
	fi
}

# Concurrency control
SEM_LIMIT=${MAX_PARALLEL:-0}
JOB_COUNT=0
declare -A PID_TO_TARGET
RESULTS_DIR="$(mktemp -d)"

wait_for_slot() {
	if [[ $SEM_LIMIT -le 0 ]]; then return 0; fi
	while (( JOB_COUNT >= SEM_LIMIT )); do
		wait -n || true
		(( JOB_COUNT-- ))
	done
}

json_escape() {
	local s="$1"
	s=${s//\/\\}
	s=${s//"/\"}
	s=${s//$'\n'/\\n}
	s=${s//$'\r'/}
	s=${s//$'\t'/\\t}
	printf '%s' "$s"
}

run_target() {
	local target_raw="$1"
	local target; target=$(normalize_target "$target_raw")
	local remote_cmd; remote_cmd=$(build_remote_command)
	local ssh_argv
	ssh_argv=$(build_ssh_cmd "$target" "$remote_cmd")

	local out err rc hdr
	local tmpdir; tmpdir=$(mktemp -d)
	local out_f="$tmpdir/out" err_f="$tmpdir/err"
    local start_ts end_ts duration
    start_ts=$(date +%s.%N)

	if [[ -n "$TIMEOUT" ]]; then
		set +e
		timeout "$TIMEOUT" xargs -0 -n1 -- ${ssh_argv} >"$out_f" 2>"$err_f"
		rc=$?
		set -e
	else
		set +e
		xargs -0 -n1 -- ${ssh_argv} >"$out_f" 2>"$err_f"
		rc=$?
		set -e
	fi

    end_ts=$(date +%s.%N)
    duration=$(awk -v s="$start_ts" -v e="$end_ts" 'BEGIN{printf "%.3f", (e-s)}')

	out="$(sed -e 's/\r$//' "$out_f" || true)"
	err=""; err="$(sed -e 's/\r$//' "$err_f" || true)"
	rm -rf "$tmpdir"

	hdr="==== $target (exit=$rc) ===="
	echo "$hdr"
	[[ -n "$out" ]] && echo "$out"
	if [[ -n "$err" ]]; then
		echo "[stderr]"
		echo "$err"
	fi
	printf '%*s\n\n' "${#hdr}" '' | tr ' ' '='

    if [[ $JSON_SUMMARY -eq 1 ]]; then
        local jout jerr
        jout=$(json_escape "$out")
        jerr=$(json_escape "$err")
        printf '{"target":"%s","exitCode":%d,"stdout":"%s","stderr":"%s","attempts":%d,"durationSec":%s}\n' \
            "$target" "$rc" "$jout" "$jerr" 1 "$duration" >"$RESULTS_DIR/$target.json"
    fi
	return $rc
}

FAIL=0
if [[ $DRY_RUN -eq 1 ]]; then
    for t in "${TARGETS[@]}"; do
        target=$(normalize_target "$t")
        remote_cmd=$(build_remote_command)
        ssh_cmd=$(build_ssh_cmd "$target" "$remote_cmd" | tr '\0' ' ')
        echo DRY-RUN: $ssh_cmd
    done
    rm -rf "$RESULTS_DIR"
    exit 0
fi

for t in "${TARGETS[@]}"; do
	wait_for_slot
	(
	    attempts=0
	    while true; do
	        (( attempts++ ))
	        if run_target "$t"; then
	            break
	        fi
	        if (( attempts > RETRY )); then
	            break
	        fi
	        sleep "$RETRY_DELAY"
	    done
	) &
	PID=$!
	PID_TO_TARGET[$PID]="$t"
	(( JOB_COUNT++ ))

done

while (( JOB_COUNT > 0 )); do
	if wait -n; then
		:
	else
		FAIL=1
		if [[ $STOP_ON_FIRST_FAILURE -eq 1 ]]; then
			# kill remaining jobs
			for pid in "${!PID_TO_TARGET[@]}"; do
				if kill -0 "$pid" 2>/dev/null; then
					kill "$pid" 2>/dev/null || true
				fi
			done
			break
		fi
	fi
	(( JOB_COUNT-- ))
	done

if [[ $JSON_SUMMARY -eq 1 ]]; then
    printf '{"ok": %s, "results": [' "$([[ $FAIL -eq 0 ]] && echo true || echo false)"
    first=1
    for f in "$RESULTS_DIR"/*.json 2>/dev/null; do
        [[ -e "$f" ]] || continue
        if [[ $first -eq 1 ]]; then first=0; else printf ','; fi
        cat "$f"
    done
    printf ']}'
    echo
fi

rm -rf "$RESULTS_DIR"
exit $FAIL
