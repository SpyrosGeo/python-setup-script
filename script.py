#!/usr/bin/env python3

import argparse
import concurrent.futures
import os
import shlex
import subprocess
import sys
import json
import time
from pathlib import Path
from typing import List, Optional, Tuple


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Run a set of shell commands over SSH in parallel against two or more targets.\n"
            "Targets should be specified as user@host or just host (then use --user)."
        )
    )
    parser.add_argument(
        "--target",
        "-t",
        action="append",
        dest="targets",
        required=True,
        help="SSH target in the form user@host or host (repeat for multiple).",
    )
    parser.add_argument(
        "--user",
        help="Default SSH username if not provided in target (optional).",
    )
    parser.add_argument(
        "--identity-file",
        "-i",
        dest="identity_file",
        help="Path to private key for SSH authentication (optional).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=22,
        help="SSH port (applies to all targets; default: 22).",
    )
    parser.add_argument(
        "--command",
        "-c",
        action="append",
        dest="commands",
        help="Shell command to run remotely (can be provided multiple times).",
    )
    parser.add_argument(
        "--command-file",
        dest="command_file",
        help="File containing commands to run (one per line).",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=None,
        help="Timeout in seconds for each host (optional).",
    )
    parser.add_argument(
        "--strict-host-key-checking",
        choices=["yes", "no", "accept-new"],
        default="accept-new",
        help="SSH StrictHostKeyChecking option (default: accept-new).",
    )
    parser.add_argument(
        "--max-parallel",
        type=int,
        default=None,
        help="Maximum number of parallel SSH sessions (default: number of targets).",
    )
    parser.add_argument(
        "--targets-file",
        help="File with targets (one per line; '#' comments allowed).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print planned SSH/vtysh commands per host and exit without executing.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print a JSON summary at the end with per-host results.",
    )
    parser.add_argument(
        "--stop-on-first-failure",
        action="store_true",
        help="Attempt to cancel remaining hosts after the first failure.",
    )
    parser.add_argument(
        "--retry",
        type=int,
        default=0,
        help="Retry failed hosts up to N additional times.",
    )
    parser.add_argument(
        "--retry-delay",
        type=float,
        default=2.0,
        help="Seconds to wait between retries (default: 2.0).",
    )
    parser.add_argument(
        "--vtysh",
        action="store_true",
        help="Interpret commands as vtysh -c <cmd> entries and run via vtysh.",
    )
    parser.add_argument(
        "--vtysh-sudo",
        action="store_true",
        help="Run vtysh with sudo -n (non-interactive).",
    )
    parser.add_argument(
        "--vtysh-config",
        action="store_true",
        help="Enter configuration mode by prepending 'configure terminal'.",
    )
    parser.add_argument(
        "--vtysh-write",
        action="store_true",
        help="Append 'write memory' after commands (only meaningful with --vtysh).",
    )
    parser.add_argument(
        "--vtysh-file",
        dest="vtysh_file",
        help=(
            "Run 'vtysh -f <REMOTE_PATH>' on the target. The file path must exist on the remote. "
            "Mutually exclusive with --command/--command-file/--vtysh-config/--vtysh-write."
        ),
    )

    args = parser.parse_args()

    # Validate commands
    collected_commands: List[str] = []
    if args.commands:
        collected_commands.extend([cmd for cmd in args.commands if cmd.strip()])
    if args.command_file:
        path = Path(args.command_file)
        if not path.exists():
            parser.error(f"--command-file not found: {path}")
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    collected_commands.append(line)

    # Validate vtysh-file exclusivity
    if args.vtysh_file:
        if args.commands or args.command_file:
            parser.error("--vtysh-file cannot be used with --command/--command-file.")
        if getattr(args, "vtysh_config", False) or getattr(args, "vtysh_write", False):
            parser.error("--vtysh-file cannot be combined with --vtysh-config/--vtysh-write.")

    if not collected_commands and not args.vtysh_file:
        parser.error("Provide at least one --command, a --command-file, or --vtysh-file.")

    # Load targets from file if provided
    targets_from_file: List[str] = []
    if args.targets_file:
        tpath = Path(args.targets_file)
        if not tpath.exists():
            parser.error(f"--targets-file not found: {tpath}")
        with tpath.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    targets_from_file.append(line)

    args.targets = (args.targets or []) + targets_from_file

    if len(args.targets) < 2:
        parser.error("Provide at least two --target entries (e.g., -t user@vm1 -t user@vm2).")

    args.collected_commands = collected_commands
    return args


def normalize_target(target: str, default_user: Optional[str]) -> str:
    if "@" in target:
        return target
    if default_user:
        return f"{default_user}@{target}"
    return target


def build_ssh_command(
    target: str,
    port: int,
    identity_file: Optional[str],
    strict_host_key_checking: str,
    remote_command: str,
) -> List[str]:
    cmd: List[str] = [
        "ssh",
        "-p",
        str(port),
        "-o",
        "BatchMode=yes",
        "-o",
        f"StrictHostKeyChecking={strict_host_key_checking}",
    ]
    if identity_file:
        cmd.extend(["-i", identity_file])

    # Use bash -lc to ensure the compound command is executed in a shell
    cmd.extend([target, "bash", "-lc", remote_command])
    return cmd


def run_on_target(
    target: str,
    port: int,
    identity_file: Optional[str],
    strict_host_key_checking: str,
    commands: List[str],
    timeout: Optional[int],
) -> Tuple[str, int, str, str]:
    # Detect vtysh mode via closure over 'args' in main using environment variable handoff
    # To avoid global state, inspect an env flag set by main
    vtysh_mode = os.environ.get("PAR_SSH_VTYSH_MODE", "0") == "1"
    vtysh_sudo = os.environ.get("PAR_SSH_VTYSH_SUDO", "0") == "1"
    vtysh_config = os.environ.get("PAR_SSH_VTYSH_CONFIG", "0") == "1"
    vtysh_write = os.environ.get("PAR_SSH_VTYSH_WRITE", "0") == "1"
    vtysh_file = os.environ.get("PAR_SSH_VTYSH_FILE")

    if vtysh_mode:
        argv: List[str] = []
        if vtysh_sudo:
            argv.extend(["sudo", "-n", "vtysh"])
        else:
            argv.append("vtysh")

        if vtysh_file:
            argv.extend(["-f", vtysh_file])
        else:
            vtysh_cmds: List[str] = []
            if vtysh_config:
                vtysh_cmds.append("configure terminal")
            vtysh_cmds.extend(commands)
            if vtysh_write:
                vtysh_cmds.append("write memory")

            for c in vtysh_cmds:
                argv.extend(["-c", c])

        # Build a safe shell string: bash -lc "<joined>"
        remote_command = shlex.join(argv)
    else:
        joined = " && ".join(commands)
        # Protect the command string for bash -lc
        remote_command = shlex.quote(joined)

    ssh_cmd = build_ssh_command(
        target=target,
        port=port,
        identity_file=identity_file,
        strict_host_key_checking=strict_host_key_checking,
        remote_command=remote_command,
    )

    try:
        proc = subprocess.run(
            ssh_cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return target, proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as e:
        return target, 124, e.stdout or "", e.stderr or f"Timeout after {timeout}s"
    except Exception as e:
        return target, 255, "", f"Execution failed: {e}"


def main() -> int:
    args = parse_args()

    targets = [normalize_target(t, args.user) for t in args.targets]

    max_workers = args.max_parallel or len(targets)

    failures: List[Tuple[str, int]] = []
    results_json = []

    print(
        f"Running {len(args.collected_commands)} command(s) on {len(targets)} target(s) in parallel...",
        flush=True,
    )

    # Propagate vtysh options to worker via environment (threads share env at start of run)
    if args.vtysh:
        os.environ["PAR_SSH_VTYSH_MODE"] = "1"
    if args.vtysh_sudo:
        os.environ["PAR_SSH_VTYSH_SUDO"] = "1"
    if args.vtysh_config:
        os.environ["PAR_SSH_VTYSH_CONFIG"] = "1"
    if args.vtysh_write:
        os.environ["PAR_SSH_VTYSH_WRITE"] = "1"
    if args.vtysh_file:
        os.environ["PAR_SSH_VTYSH_FILE"] = args.vtysh_file

    # Dry run: print planned commands and exit
    if args.dry_run:
        for t in targets:
            # Build remote command preview
            os.environ.pop("PAR_SSH_VTYSH_FILE", None)  # preview uses current args
            vtysh_mode = args.vtysh
            vtysh_sudo = args.vtysh_sudo
            vtysh_config = args.vtysh_config
            vtysh_write = args.vtysh_write
            if vtysh_mode:
                argv: List[str] = []
                argv.extend(["sudo", "-n", "vtysh"] if vtysh_sudo else ["vtysh"])
                if args.vtysh_file:
                    argv.extend(["-f", args.vtysh_file])
                else:
                    if vtysh_config:
                        argv.extend(["-c", "configure terminal"])
                    for c in args.collected_commands:
                        argv.extend(["-c", c])
                    if vtysh_write:
                        argv.extend(["-c", "write memory"])
                remote_command = shlex.join(argv)
            else:
                joined = " && ".join(args.collected_commands)
                remote_command = shlex.quote(joined)

            ssh_cmd = build_ssh_command(
                target=t,
                port=args.port,
                identity_file=args.identity_file,
                strict_host_key_checking=args.strict_host_key_checking,
                remote_command=remote_command,
            )
            print("DRY-RUN:", " ".join(shlex.quote(x) for x in ssh_cmd))
        return 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_target = {
            executor.submit(
                _run_with_retries,
                t,
                args,
            ): t
            for t in targets
        }

        for future in concurrent.futures.as_completed(future_to_target):
            target = future_to_target[future]
            try:
                start = time.perf_counter()
                tgt, rc, out, err, attempts, duration = future.result()
            except Exception as e:  # Should be rare; already handled in worker
                tgt, rc, out, err, attempts, duration = target, 255, "", f"Unexpected error: {e}", 1, 0.0

            header = f"==== {tgt} (exit={rc}) ===="
            print(header)
            if out:
                print(out.rstrip())
            if err:
                print("[stderr]")
                print(err.rstrip())
            print("=" * len(header))
            print()

            if rc != 0:
                failures.append((tgt, rc))
                if args.stop_on_first_failure:
                    # Attempt to cancel remaining futures
                    for f2 in future_to_target:
                        if f2 is not future:
                            f2.cancel()
                    break

            results_json.append({
                "target": tgt,
                "exitCode": rc,
                "stdout": out,
                "stderr": err,
                "attempts": attempts,
                "durationSec": duration,
            })

    if failures:
        print("One or more targets failed:")
        for tgt, rc in failures:
            print(f"- {tgt}: exit {rc}")
        if args.json:
            print(json.dumps({"ok": False, "results": results_json}, ensure_ascii=False))
        return 1

    print("All targets completed successfully.")
    if args.json:
        print(json.dumps({"ok": True, "results": results_json}, ensure_ascii=False))
    return 0


def _run_with_retries(t: str, args: argparse.Namespace) -> Tuple[str, int, str, str, int, float]:
    attempts = 0
    start = time.perf_counter()
    last: Tuple[str, int, str, str] = (t, 255, "", "")
    while True:
        attempts += 1
        last = run_on_target(
            target=t,
            port=args.port,
            identity_file=args.identity_file,
            strict_host_key_checking=args.strict_host_key_checking,
            commands=args.collected_commands,
            timeout=args.timeout,
        )
        _, rc, _, _ = last
        if rc == 0:
            break
        if attempts > args.retry:
            break
        time.sleep(args.retry_delay)
    duration = time.perf_counter() - start
    return last[0], last[1], last[2], last[3], attempts, duration


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("Interrupted.")
        sys.exit(130)
