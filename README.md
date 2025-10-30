## Parallel SSH Command Runner (with vtysh support)

Run shell commands over SSH in parallel across two or more targets. Supports FRRouting `vtysh` mode with optional sudo, config mode, and write.

### Requirements

- Python 3.8+
- `ssh` available on the running machine
- Remote hosts reachable via SSH
- For vtysh mode: `vtysh` installed on remote hosts, and sudo privileges if using `--vtysh-sudo`

### File layout

- `script.py`: main entry point

### Install (CLI)

Install locally as a CLI named `parssh`:

Using pipx (recommended):

```bash
pipx install /home/thatguy/Projects/python-setup-script
```

Using pip (user site):

```bash
python3 -m pip install --user /home/thatguy/Projects/python-setup-script
```

After installing, run `parssh --help`.

### Bash version

You can also use the Bash script directly without installing Python package:

```bash
chmod +x /home/thatguy/Projects/python-setup-script/parssh.sh
/home/thatguy/Projects/python-setup-script/parssh.sh --help
```

Example (vtysh):

```bash
/home/thatguy/Projects/python-setup-script/parssh.sh \
  -t vm1 -t vm2 --user frr \
  --vtysh --vtysh-sudo --vtysh-config --vtysh-write \
  --command-file /home/thatguy/Projects/python-setup-script/vtysh.cmds
```

### Quick start

Run two commands on two hosts in parallel:

```bash
parssh \
  -t user@vm1.example.com \
  -t user@vm2.example.com \
  -i ~/.ssh/id_ed25519 \
  -c "uname -a" \
  -c "uptime"
```

### vtysh mode

Interpret each command as a `vtysh -c` command, optionally entering config mode and saving the config.

- Show commands:

```bash
parssh \
  -t frr@vm1 -t frr@vm2 \
  --vtysh \
  -c "show ip route" \
  -c "show bgp summary"
```

- Apply config and write memory (with sudo):

```bash
parssh \
  -t vm1 -t vm2 --user frr \
  --vtysh --vtysh-sudo --vtysh-config --vtysh-write \
  -c "router bgp 65001" \
  -c "neighbor 10.0.0.2 remote-as 65002" \
  -c "address-family ipv4 unicast" \
  -c "network 10.1.0.0/24"
```

- Using a command file (one vtysh command per line; `#` comments allowed):

```bash
parssh \
  -t vm1 -t vm2 --user frr \
  --vtysh --vtysh-sudo --vtysh-config --vtysh-write \
  --command-file /home/thatguy/Projects/python-setup-script/vtysh.cmds
```

- Using a native vtysh script on the remote with `-f`:

```bash
parssh \
  -t vm1 -t vm2 --user frr \
  --vtysh --vtysh-sudo \
  --vtysh-file /etc/frr/my-config.script
```

Notes for `--vtysh-file`:

- The file path must exist on the remote hosts.
- Mutually exclusive with `--command`, `--command-file`, `--vtysh-config`, and `--vtysh-write`.

### Options

- `-t, --target`: SSH target `user@host` or `host` (repeat for multiple). At least two required.
- `--user`: Default username when not provided in target.
- `-i, --identity-file`: SSH private key path.
- `--port`: SSH port (default: 22).
- `-c, --command`: Command to run (repeatable). Alternatively `--command-file` with one command per line.
- `--command-file`: File containing commands; empty lines and lines starting with `#` are ignored.
- `--timeout`: Per-host timeout in seconds.
- `--strict-host-key-checking`: `accept-new` (default), `yes`, or `no`.
- `--max-parallel`: Max concurrent SSH sessions (default: number of targets).
- `--targets-file`: File with targets (one per line; `#` comments allowed).
- `--dry-run`: Print planned SSH/vtysh commands and exit.
- `--json`: Print a JSON summary at the end with per-host results.
- `--stop-on-first-failure`: Attempt to cancel remaining hosts when one fails.
- `--retry N` / `--retry-delay S`: Retry failed hosts up to N times with delay S.

vtysh-specific:

- `--vtysh`: Treat commands as `vtysh -c` entries.
- `--vtysh-sudo`: Run `sudo -n vtysh` remotely.
- `--vtysh-config`: Prepend `configure terminal`.
- `--vtysh-write`: Append `write memory`.
- `--vtysh-file`: Run `vtysh -f <remote-file>` on the targets.

### Output and exit codes

- The script prints a section per host with its exit code, stdout, and stderr.
- The script exits non-zero if any host returns a non-zero exit code or times out.

### Tips

- Use `--strict-host-key-checking accept-new` (default) to automatically accept new hosts.
- Ensure the SSH key is authorized on targets; consider using an agent or `~/.ssh/config`.
- For long-running ops, set `--timeout` appropriately or omit it.

### Examples

Run three commands across three hosts:

```bash
parssh \
  -t user@vm1 -t user@vm2 -t user@vm3 \
  -i ~/.ssh/id_rsa \
  -c "df -h" -c "free -m" -c "date" \
  --max-parallel 3 --timeout 60
```

Use a custom port:

```bash
parssh \
  -t user@vm1 -t user@vm2 \
  --port 2222 \
  -c "echo hello"
```

Dry run with targets file and JSON:

```bash
parssh \
  --targets-file /home/thatguy/Projects/python-setup-script/targets.txt \
  --vtysh --vtysh-sudo --vtysh-config \
  --command-file /home/thatguy/Projects/python-setup-script/vtysh.cmds \
  --dry-run --json
```

Stop on first failure and retry up to 2 times:

```bash
parssh \
  -t vm1 -t vm2 -t vm3 --user frr \
  --vtysh --vtysh-sudo --vtysh-file /etc/frr/my-config.script \
  --stop-on-first-failure --retry 2 --retry-delay 3
```

### License

MIT (adjust as needed)
