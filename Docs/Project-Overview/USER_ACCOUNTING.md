# Per-user CPU accounting

By default the dashboard's per-user CPU figure is a **2-second sample** taken
every 15 minutes. It misses any job that started and finished between two
samples, and it jumps around with bursty work.

Where the kernel keeps per-user counters (systemd's `user-UID.slice` cgroups),
`TopUsers.sh` also reads those counters and the collector turns them into a
**true 15-minute average**. That average includes processes that already exited.
The Users tab, the user drawer and the activity history then show the average.
Server pages keep the 2 s sample, because they answer "who is busy right now".

| RHEL | Cgroups | Per-user counters | What to do |
| --- | --- | --- | --- |
| 6 (KSRC1, KSRC2) | none | none | Nothing possible; the sample stays |
| 7 (KSRC4, KSRC6) | v1 | only with accounting enabled (off by default) | Enable accounting (below) |
| 8 | v1 (default) | as RHEL 7 | as RHEL 7 |
| 9 (KSRC7) | v2 | CPU and memory: on; I/O: off | Optional: enable I/O accounting |

The counters are world-readable, so the monitoring account needs no root.

## Enable on RHEL 7 / 8

As root:

```bash
mkdir -p /etc/systemd/system.conf.d
cat > /etc/systemd/system.conf.d/90-accounting.conf <<'EOF'
[Manager]
DefaultCPUAccounting=yes
DefaultMemoryAccounting=yes
DefaultBlockIOAccounting=yes
EOF
systemctl daemon-reexec
```

Slices created after this get the counters. A user who is already logged in
gets them after a full logout and a new login, or after a reboot. To check:

```bash
ls /sys/fs/cgroup/cpu,cpuacct/user.slice/      # user-UID.slice directories appear
cat /sys/fs/cgroup/cpu,cpuacct/user.slice/user-$(id -u).slice/cpuacct.usage
```

Try it on one server and confirm the directories appear before rolling it out.
Memory accounting on cgroup v1 costs a little CPU on memory-heavy workloads,
usually around 1–2%. To undo, delete the file and run `systemctl daemon-reexec`.

## Enable I/O on RHEL 9

```bash
systemctl set-property user.slice IOAccounting=yes
```

The per-user `io.stat` files then appear in each user slice.

## Limits

- Only processes in the user's slice are counted: work started from an SSH,
  VNC or console login, including `nohup`, `screen` and `tmux`. Jobs started by
  a system service or a batch scheduler run in other slices and still show up
  only in the 2 s sample.
- A full logout ends the slice. The next login starts new counters, and the
  collector skips the average for that interval instead of mixing the two
  (the slice's inode, `cg_id`, changes).
