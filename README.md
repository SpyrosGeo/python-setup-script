## Parallel SSH Command Runner (with vtysh support)

Run shell commands over SSH in parallel across two or more targets. Supports FRRouting `vtysh` mode with optional sudo, config mode, and write.

### Requirements
- Python 3.8+
- `ssh` available on the running machine
- Remote hosts reachable via SSH
- For vtysh mode: `vtysh` installed on remote hosts, and sudo privileges if using `--vtysh-sudo`

### File layout
- `script.py`: main entry point

### Quick start

Run two commands on two hosts in parallel:
```bash
python3 /home/thatguy/Projects/python-setup-script/script.py \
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
python3 /home/thatguy/Projects/python-setup-script/script.py \
  -t frr@vm1 -t frr@vm2 \
  --vtysh \
  -c "show ip route" \
  -c "show bgp summary"
```

- Apply config and write memory (with sudo):
```bash
python3 /home/thatguy/Projects/python-setup-script/script.py \
  -t vm1 -t vm2 --user frr \
  --vtysh --vtysh-sudo --vtysh-config --vtysh-write \
  -c "router bgp 65001" \
  -c "neighbor 10.0.0.2 remote-as 65002" \
  -c "address-family ipv4 unicast" \
  -c "network 10.1.0.0/24"
```

- Using a command file (one vtysh command per line; `#` comments allowed):
```bash
python3 /home/thatguy/Projects/python-setup-script/script.py \
  -t vm1 -t vm2 --user frr \
  --vtysh --vtysh-sudo --vtysh-config --vtysh-write \
  --command-file /home/thatguy/Projects/python-setup-script/vtysh.cmds
```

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

vtysh-specific:
- `--vtysh`: Treat commands as `vtysh -c` entries.
- `--vtysh-sudo`: Run `sudo -n vtysh` remotely.
- `--vtysh-config`: Prepend `configure terminal`.
- `--vtysh-write`: Append `write memory`.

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
python3 /home/thatguy/Projects/python-setup-script/script.py \
  -t user@vm1 -t user@vm2 -t user@vm3 \
  -i ~/.ssh/id_rsa \
  -c "df -h" -c "free -m" -c "date" \
  --max-parallel 3 --timeout 60
```

Use a custom port:
```bash
python3 /home/thatguy/Projects/python-setup-script/script.py \
  -t user@vm1 -t user@vm2 \
  --port 2222 \
  -c "echo hello"
```

### License
MIT (adjust as needed)
