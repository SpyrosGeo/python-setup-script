#!/usr/bin/env python3

import argparse
import concurrent.futures
import os
import shlex
import subprocess
import sys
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

    if not collected_commands:
        parser.error("Provide at least one --command or a --command-file with commands.")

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

    if vtysh_mode:
        argv: List[str] = []
        if vtysh_sudo:
            argv.extend(["sudo", "-n", "vtysh"])
        else:
            argv.append("vtysh")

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

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_target = {
            executor.submit(
                run_on_target,
                t,
                args.port,
                args.identity_file,
                args.strict_host_key_checking,
                args.collected_commands,
                args.timeout,
            ): t
            for t in targets
        }

        for future in concurrent.futures.as_completed(future_to_target):
            target = future_to_target[future]
            try:
                tgt, rc, out, err = future.result()
            except Exception as e:  # Should be rare; already handled in worker
                tgt, rc, out, err = target, 255, "", f"Unexpected error: {e}"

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

    if failures:
        print("One or more targets failed:")
        for tgt, rc in failures:
            print(f"- {tgt}: exit {rc}")
        return 1

    print("All targets completed successfully.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("Interrupted.")
        sys.exit(130)
