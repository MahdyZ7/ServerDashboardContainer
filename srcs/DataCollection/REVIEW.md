# Data collection review — 2026-09-24

The current scripts provide a useful inventory, but several measurements do not
answer “who is making this server busy right now?” Fix measurement semantics and
failure reporting before adding more columns. Findings below refer to the scripts
as reviewed; only the license helper and Dockerfile packaging change are implemented.

## Fix status — 2026-10-01

Implementation steps 1–4 are done and were verified against the live
servers (RHEL 6.6 → 9.8). Tests: `python3 -m unittest discover -s srcs/DataCollection/tests -v`.

| Finding | Status |
| --- | --- |
| Since-boot CPU in `mini_monitering.sh` | **Fixed.** Two explicit `/proc/stat` samples; busy, iowait and steal reported separately (new `cpu_iowait_percent`, `cpu_steal_percent`); guest not double-counted; no sample → NULL, never a fallback. Memory now uses `MemAvailable` (`ram_available_mb`). |
| Lifetime `ps %CPU` per user | **Fixed** in `TopUsers.sh`: per-process tick deltas keyed by (pid, start time), summed by numeric UID. Unit: percent of one logical CPU. `UserInfo.sh` has been removed. |
| `DECIMAL(5,2)` overflow | **Fixed.** `top_users.cpu` → `NUMERIC(9,2)`, `mem` → `(7,2)`, `disk` → `(12,2)`, load averages → `(8,2)`; guarded migrations. |
| Cumulative / silently-zero I/O | **Fixed.** New `io_read_bps` / `io_write_bps` interval rates; I/O is NULL when none of an account's processes is readable. `io_*_bytes` remains the live-process cumulative total. Coverage is still partial without root. |
| Account discovery by shell | **Fixed.** Union of process-owner UIDs, login-shell accounts and logged-in users; names resolved with `getent passwd UID`. |
| Password on command line / in logs | **Fixed.** Password goes through `SSHPASS` (`sshpass -e`); errors never include the command. `SERVER{n}_KEY_FILE` is supported (BatchMode). SSH connect/keepalive limits and Python deadlines added; absolute script paths; remote args quoted. |
| `top_users.timestamp` never refreshed | **Fixed.** Every upsert sets the observation time. |
| Disk sentinel 0 | **Fixed.** Disk is NULL when unknown; `disk_collected_at` added. Not-collected/timed-out scans keep the old value. |
| Disk scan roots | **Partly fixed.** Home from passwd (not `/home/$user`), null-safe paths, allocated size (`du -k`), `nice`/`ionice`, per-account timeout, unreadable roots reported unknown. Quotas not used. |
| Fragile parsing | **Fixed.** Versioned output: `key=value` for host metrics, `#format=2` + TSV for users, `LC_ALL=C`, exact UID matching, field-count validation, ISO login times. |
| Cron overlap / env quoting / ICMP gate | **Fixed.** `run-collection.sh` (NUL-safe env load + `flock` per job); SSH tried directly; per-user failures no longer discard host metrics; weekly cleanup no longer collides with the 15-min run. Needs an image rebuild to take effect. |
| Filesystem totals hide full mounts | **Fixed.** `server_filesystems`: per-mount size/used/avail, df-style use %, inodes, including NFS (local-only fallback if a network mount hangs). Insights judge fill per mount, report each NFS export once and flag inode exhaustion. |
| Per-device storage I/O | **Added.** `server_disk_io`: `/proc/diskstats` counters per whole device (dm names resolved) with read/write B/s, IOPS, utilisation and await averaged since the previous run. |
| Network: one interface, counters only | **Fixed.** `server_network`: every physical NIC/bond with rates and per-interval error/drop counts; counter resets give NULL rates. |
| SSH/VNC socket counts | **Fixed.** VNC = distinct Xvnc owners, SSH = distinct users with a remote utmp session (no root needed). Per-session detail is stored too (see below). |
| Pressure / runnable tasks | **Added.** `psi_*_avg60` (NULL where the kernel lacks PSI — none of the current hosts enable it; boot with `psi=1` on RHEL 8/9) and `procs_running` / `procs_blocked`. |
| No per-user history | **Added.** `top_users_history`: rows where an account used ≥ 5 % of a CPU, ≥ 1 GiB RSS or ≥ 1 MiB/s I/O. API: `/api/users/<name>/history/<hours>`. |
| License integration | **Done.** Every 5 min `LicenseUsage.sh` runs over SSH on `LICENSE_QUERY_SERVER` (vendor tools stay on the EDA host). `license_parser.py` (tested on an anonymised capture) gives per-vendor status ok/partial/failed; a failed query never overwrites the last good figures. Tables: `license_snapshots`, `license_features` (current), `license_usage_history` (in-use only), `license_checkouts` (owner, client host matched to a monitored server, display, raw + resolved start). API `/api/licenses/summary`, `/api/licenses/history/<feature>`; footprint lists a user's checkouts; insights flag exhausted pools, failed/stale/incomplete queries. Cadence currently reports 239 of 257 features as "unsupported by licensed server" — shown as incomplete, still for the license administrator. |
| Host and per-user samples are taken seconds apart in separate SSH sessions | **Fixed 2026-10-15** (phase 4.3): one session, both scripts in parallel; disk-scan runs excepted. |
| Former RECOMMENDATIONS.md medium priority: process states, service health | **Added.** `procs_zombie`; `server_services` with the state of `MONITORED_SERVICES` (default `sshd crond`) plus any other failed systemd unit (`service … status` on RHEL 6). Insights warn on a stopped monitored service and list other failed units. |
| Unused schema generator / `UserInfo.sh` | **Removed.** `schema/`, generated parsers/models/migrations/docs and the lifetime-CPU `UserInfo.sh` were deleted; `init_db()` in `backend.py` is the schema source of truth. |
| Who is on a server (added 2026-10-12) | **Added.** `server_sessions`: SSH logins with idle time (terminal last input), terminal-less SSH (`sshd: user@notty`), and VNC desktops with viewers connected (established TCP on the Xvnc port, from `/proc/net/tcp`). No root needed; the collector's own connection is excluded. |
| Required mounts (added 2026-10-12) | **Added.** `server_mount_checks`: `REQUIRED_MOUNTS` (default `KSRC_lab_share`) from `/proc/mounts`, then `stat -f` under `timeout -s KILL 10` (RHEL 6 coreutils 8.4 has no `timeout -k`): mounted / unresponsive / missing. |
| License validity (added 2026-10-12) | **Added.** `LicenseUsage.sh --expiry` adds `lmstat -i` (every feature's expiry, checked out or not) → `license_expiry`; the dashboard shows valid / expiring / expired per vendor. |

## Findings, in priority order

| Priority | Location | Finding and recommended change |
| --- | --- | --- |
| High | `mini_monitering.sh:31–40` | The first `awk` assigns variables inside awk and prints nothing. The second awk receives empty shell variables, so the supposed half-second delta is actually a since-boot average. Capture both samples explicitly, include steal time, avoid double-counting guest fields, and report idle, iowait and steal separately. A valid 0% sample must not trigger the fallback. |
| High | `TopUsers.sh:35`, `UserInfo.sh:8` | `ps %CPU` is a lifetime average. Sample process CPU deltas over the same interval as host metrics. Aggregate by numeric UID, resolve display names afterwards, and label 100% as one logical CPU (also expose percent of whole-host capacity). |
| High | `backend.py:79–81` | Per-user CPU is `DECIMAL(5,2)`, allowing only 999.99. A user consuming ten or more cores can exceed that and reject the write. Increase precision and decide whether to store core equivalents or host-normalized percent. The disk field also tops out at 999.99 GiB. |
| High | `TopUsers.sh:17–30` | I/O is the cumulative sum of currently alive processes, not a rate or a stable user counter. Exits cause totals to fall; permission failures silently become zero. Calculate deltas per `(boot_id, PID, start_time)` before summing by UID; report inaccessible/exited processes and sample coverage. Consider cgroup accounting for persistent job totals. |
| High | `TopUsers.sh:89` | Selecting accounts by shell omits service/batch accounts and can miss directory users when NSS enumeration is disabled. Discover UIDs from running processes and union with login sessions; use `getent passwd UID` to resolve each owner. |
| High | `BashGetInfo.sh:8`, `backend.py:154–168,187–205` | Passwords enter the wrapper's command line, and logging a `CalledProcessError` can include that command and password. Follow the existing SSH-key migration plan, sanitize errors, set SSH connect/keepalive limits and a Python subprocess deadline. Use absolute script paths and safe remote argument quoting. |
| Medium | `backend.py:370–393`, `backend.py:cleanup_old_data()` | Upserts never refresh `top_users.timestamp`; cleanup can delete active rows based on their original insertion time. Update observation time on every write. Keep timestamped history separately if the dashboard should answer who used a resource earlier. |
| Medium | `backend.py:229,366` | Missing disk data and a measured zero share the same sentinel. Skipped scans preserve the existing value, but so does a genuine zero. Use nullable values plus `disk_collected_at` and an explicit collection status. |
| Medium | `TopUsers.sh:4–13` | Scanning `/home/user` and directories owned by that user in `/eda_work` measures selected trees, not ownership of every file. It misses nested ownership and nonstandard homes; `du -b` measures apparent size. Use filesystem quotas where available, or clearly label scan roots and allocated vs apparent size. Use null-delimited paths/arrays, one scan per root, and daily low-priority scans with time limits. |
| Medium | `mini_monitering.sh:23–26,47–64` | Filesystem totals hide individual full mounts (and omit NFS); SSH/VNC socket counts are not distinct people/sessions. Network fields are counters for only one chosen interface. Store per-mount capacity/inodes, separate connection/session/user counts, and interface identity plus RX/TX deltas, errors and drops. |
| Medium | `TopUsers.sh:35,66,70`, `backend.py:217,248` | The process table includes a header, usernames have a fixed width, process names are whitespace-split, usernames become regex patterns, login dates depend on locale, and “CSV” is parsed with `split(',')`. Prefer versioned JSON with numeric units, ISO timestamps, nulls and per-field status. Until then, use headerless UID-based output, exact comparisons and `LC_ALL=C`; validate field counts. |
| Medium | `crontab`, `backend.py:server_online()` | Scheduled jobs can overlap; reading the container environment through `xargs` destroys quoting. Use a single scheduler or `flock`, preserve environment values safely, and try SSH directly rather than requiring ICMP success. Separate disk/license failures from successful host metrics. |
| Medium (fixed here) | `Dockerfile:30` | The image omitted `mini_monitering.sh`; the Compose source bind mount masked the omission. The image now includes all collector scripts and the new license helper. Vendor `lmutil` remains an external runtime requirement. |

The CPU interpretation above follows the [procps ps manual](https://man7.org/linux/man-pages/man1/ps.1.html).

## What to collect next

| Question | Recommended measurements | Suggested cadence |
| --- | --- | --- |
| Is the host CPU saturated? | Sampled user/system/idle/iowait/steal %, load divided by online logical CPUs, runnable and uninterruptible tasks, CPU pressure | 1–5 second sample every 30–60 seconds |
| Is memory slowing jobs down? | `MemAvailable`, RSS by user, optional proportional set size (PSS), swap-in/out rates, major faults, memory pressure | 30–60 seconds; PSS less frequently |
| Is storage the bottleneck? | Per-device read/write bytes/s, IOPS, latency and queue depth; per-mount free bytes/inodes; I/O pressure; separate NFS client metrics where relevant | I/O every 30–60 seconds; capacity every 5 minutes |
| Who is consuming resources? | UID/user, PID/PPID, process start time, elapsed time, CPU rate, RSS/PSS, read/write rate, threads, state, executable, cgroup/job ID | Shared 1–5 second sample every 30–60 seconds |
| Who is logged in? | User, session ID, remote address, login time, terminal/display | Every 1–5 minutes; separate from process owners |
| Which license pool is busy? | Endpoint, vendor, feature, issued/in-use count, checkout owner/client host/time, query status/time | Start at 5 minutes, once per unique pool; tune after measuring query cost |

These intervals are starting recommendations. Fifteen-minute snapshots can miss
short EDA jobs entirely. A one-second sample each minute also misses activity between
samples; continuous collection or job accounting is needed for complete history.
RSS sums can double-count shared memory; label the metric or collect PSS when
permissions and overhead allow. A high CPU percentage alone does not imply overload:
queueing, memory/I/O pressure and job latency explain whether users are waiting.

Linux exposes resource-stall measurements under `/proc/pressure/{cpu,memory,io}`;
mark unsupported kernels as unavailable. See the [kernel PSI documentation](https://docs.kernel.org/accounting/psi.html).

For immediate interactive diagnosis, install sysstat on the monitored host and run:

```bash
LC_ALL=C mpstat -P ALL 1 5
LC_ALL=C pidstat -u -r -d -w -p ALL 1 5
LC_ALL=C iostat -y -dx 1 5
ps -eo uid,user:32,pid,ppid,etimes,nlwp,stat,rss,comm --sort=-rss
```

`pidstat` supplies interval CPU, faults and I/O by process; `iostat -y` skips the
initial since-boot report. Some process data needs additional read permissions.
Use field names or supported structured output rather than fixed column positions
when automating these tools. See [pidstat](https://man7.org/linux/man-pages/man1/pidstat.1.html)
and [iostat](https://man7.org/linux/man-pages/man1/iostat.1.html).

For the existing scripts, keep machine-readable output on stdout and diagnostics
on stderr. Add collection timestamps, duration, timeout/error status and coverage.
Use dependency checks and explicit handling of optional commands; blindly enabling
`set -e` on the current pipelines would turn expected missing data into aborted runs.
Full command arguments should be an opt-in diagnostic because they can contain
credentials or confidential design paths; executable/job identity is safer by default.

## Cadence and Synopsys license report

`LicenseUsage.sh` now queries the vendor daemons with `lmutil lmstat -S cdslmd`
and `-S snpslmd`. The report preserves the utility's feature totals and individual
checkout rows, including owner, client host/display and start time when provided.
It supports different vendor binaries, connection and whole-query timeouts, and
continues to the second vendor when the first fails. Known errors, including
per-feature errors, produce a nonzero exit code while retaining diagnostic output.
The collector parses this report (see Fix status); it remains usable as a CLI.

With the endpoints confirmed for this installation:

```bash
export CDS_LIC_FILE='5280@ku1bpaawv043.kunet.ae'
export SNPSLMD_LICENSE_FILE='27030@ku1bpaawv043'
bash srcs/DataCollection/LicenseUsage.sh --active-only

# Select just one vendor, or omit --active-only to include unused features.
bash srcs/DataCollection/LicenseUsage.sh --vendor synopsys --active-only
```

The script uses `lmutil` from PATH by default. Override `CADENCE_LMUTIL` and
`SYNOPSYS_LMUTIL` (or the corresponding command-line options) with binaries from
your installed vendor distributions. For example, the Synopsys binary found here is
`/opt/synopsys/Installs/scl/2025.03-SP2/linux64/bin/lmutil`.
No proprietary binaries are downloaded or bundled with this project.
In a container, mount the vendor tools and required runtime libraries and explicitly
provide the environment; host shell settings are not automatically copied into Docker.
Alternatively, run the script over SSH on an EDA host where those tools already work.
For `BashGetInfo.sh`, use an absolute local script path and configure the environment
on the remote side; noninteractive SSH may not load the usual EDA setup files.

The live check on 2026-09-24 reached both daemons. Synopsys returned active checkout
owners and hosts. Cadence returned many `unsupported by licensed server` feature
errors, alongside some valid totals. Treat Cadence usage as incomplete and have the
license administrator investigate using the supported vendor utilities. This result
does not identify the underlying cause and does not mean those features are unused.

`lmstat` is a snapshot of served licenses. It does not prove that a process is
actively computing, and a handle is not a PID. Shared/duplicate-grouped licenses,
queued users and unserved licenses are not fully represented. Checkout time formats
may omit a year/timezone; retain the raw value and query timestamp instead of guessing.
The vendor documents the options and limits in the [FlexNet lmstat manual](https://docs.revenera.com/fnp/2025r1/LicAdmin_Guide/Content/helplibrary/lmstat.htm).
Cadence also documents [the license-path setting and lmutil command](https://community.cadence.com/cadence_technology_forums/pcb-design/f/pcb-design/35325/how-to-find-out-which-license-server-is-being-used).

For dashboard integration, add separate license-pool snapshots and checkout rows:

- Pool snapshot: observed time, configured endpoint/pool ID, vendor, feature,
  issued and in-use counts, query status, duration and last successful observation.
- Checkout: snapshot ID, feature/version, username, client host, display,
  license-server host/port, handle, raw checkout time, and seat count when reported.
- Correlate using normalized client host and username, with explicit host aliases;
  do not assume a checkout identifies a particular PID unless the vendor supplies it.
- Query a shared pool once rather than once per compute server. Keep feature IDs
  intact and maintain an optional friendly product-name mapping.
- Preserve the last successful snapshot as stale on failure; never turn failure into
  zero usage. Keep history for trends; investigate vendor reporting/accounting logs
  separately if denied requests or complete checkout durations are required.

## Implementation order and validation

1. Fix CPU sampling, CPU/disk numeric ranges, credentials in errors and timeouts.
2. Add versioned structured output, unknown/error states and correct observation times.
3. Add interval per-user CPU/I/O, pressure, per-device/per-mount data and history.
4. Integrate the license report using real output fixtures from the installed vendors.
   Update schema source, migrations, collector, API and UI together; generated and
   handwritten schema/parser definitions already need reconciliation.

Tests for the new helper run without a server:

```bash
python3 -m unittest discover -s srcs/DataCollection/tests -v
bash -n srcs/DataCollection/LicenseUsage.sh
```

They cover quoting/server lists, explicit configuration, checkout-owner preservation,
partial failures, errors with exit status zero, active-only filtering and deadlines.
Live checks validate connectivity and installed output formats; they do not establish
complete accounting coverage. No database migrations or production schedules were changed.

# Script review — 2026-10-15

Second pass over `mini_monitering.sh` and `TopUsers.sh` after the fixes above.
Both scripts now sample CPU and I/O correctly, keep empty = unknown, use versioned
output, cope with RHEL 6 and need no root. The findings below are what remains,
followed by better collection methods and the metrics still missing (disk health
and power-on time in particular). Line numbers refer to the scripts as of `ad0fdd3`.

## Correctness findings

| # | Priority | Location | Finding and recommended change |
| --- | --- | --- | --- |
| R1 | High | `mini_monitering.sh:89` | `last_boot` is wrong on RHEL 6. `uptime -s` does not exist in procps 3.2.8, so `who -b` is used; under `LC_ALL=C` it prints `system boot  Oct 12 09:26` (verified), and `$3 " " $4` yields `Oct 12` with no year or time. Derive it from `btime` in `/proc/stat` (already read at `:135`): `date -d "@$BTIME" '+%F %T'`. |
| R2 | Medium | `mini_monitering.sh:95–96` | `active_vnc_users` matches only `Xvnc`, while `VNC_LINES` (`:184`) also matches `Xtigervnc` and `Xvnc-core`. `active_ssh_users` counts only utmp sessions and misses terminal-less SSH (VS Code, sftp) that `SSH_NOTTY_LINES` reports. Count distinct users from `SESSION_LINES` so the summary and the session table always agree. |
| R3 | High | `mini_monitering.sh:249–254` | One hung NFS export hides every network filesystem: on timeout `df_all` falls back to `df -l`, so all healthy NFS mounts drop out of `server_filesystems` without a trace. Query each mount separately (`stat -f` under `timeout -s KILL`) and report a hung mount as `unresponsive`, as the required-mount check already does. |
| R4 | Medium | `mini_monitering.sh:66,249–270`, `backend.py:47` | Worst-case runtime is close to `METRICS_TIMEOUT_SECONDS=90`: `df` total 20 s + `df -T` 15 s + `df -i` 15 s + 20 s per autofs required mount + sample. Two hung automounts lose the whole run, including CPU and RAM. Drop the separate `df -h --total` (derive totals from the `fs=` lines, which also gives byte-exact `disk_total`), and give the script an internal deadline per section. |
| R5 | Low | `mini_monitering.sh:90` | `tcp_connections` is the IPv4 `inuse` count from `/proc/net/sockstat`: it includes LISTEN sockets and excludes TCP6. Count established connections from `ESTABLISHED` (v4 + v6), or rename the field. |
| R6 | Low | `mini_monitering.sh:278` | `system("test -d " sysdir)` forks a shell per `/proc/diskstats` line; use `(getline < (sysdir "/dev")) > 0`. dm devices and the `sd` devices beneath them are both reported, so sums across devices double-count; mark stacked devices (`/sys/block/X/slaves`, `holders`). |
| R7 | Medium | `TopUsers.sh:91–92` | A process that started inside the window contributes all its CPU ticks (`d = ticks2`) but zero I/O. All its I/O also happened inside the window: use `same ? r2 - r1 : r2`. |
| R8 | Medium | `TopUsers.sh:155` | `last -n 1 user` runs once per UID and scans all of wtmp for accounts that never logged in: O(accounts × wtmp). Read wtmp once (`last -F -w \| awk '!seen[$1]++'`) and look the user up, or use `lastlog -u` (indexed by UID). |
| R9 | Medium | `TopUsers.sh` (design) | Processes that exit during the 2 s window, and all short jobs between 15-minute runs, are invisible. Inherent to sampling; fixed by cgroup accounting (M1). |

## Better methods

| # | Now | Better | Why |
| --- | --- | --- | --- |
| M1 | 2 s `/proc/*/stat` sample per user | Per-user cgroup counters: `/sys/fs/cgroup/user.slice/user-UID.slice/{cpu.stat,memory.current,io.stat}` on RHEL 9 (cgroup v2); `cpuacct.usage` / `memory.usage_in_bytes` on RHEL 7/8 (cgroup v1, needs `CPUAccounting`/`MemoryAccounting` on `user.slice`) | Cumulative, include exited processes, world-readable. Deltas between runs (as `rates.py` does for disks) give the true 15-minute average. Keep the short sample for "top process right now". Not available on RHEL 6: keep the sample there. |
| M2 | Host and user metrics in two SSH sessions | One SSH session runs both scripts, or `TopUsers.sh` reuses the host CPU window | Same snapshot; one handshake instead of two. |
| M3 | Counter resets detected only by "went backwards" | Emit `boot_id` (`/proc/sys/kernel/random/boot_id`), `uptime_seconds` and `collected_at=$(date +%s)` | Exact reboot detection, including unexpected reboots between runs. `collected_at` vs the collector clock gives clock skew for free. |
| M4 | Daily `du` per account on every server | Quotas where they exist (`xfs_quota -x -c 'report -n'`, root); otherwise scan each NFS export once, from one designated host | If homes or `/eda_work` are NFS-shared, every server scans the same tree. Mirrors "query each license pool once". |
| M5 | RSS / `%mem` sums | Add `Pss` from `/proc/PID/smaps_rollup` (kernel 4.14+, own processes or root), less often | RSS counts shared libraries once per process. |

## Disk health and power-on time

SMART needs root (raw device ioctls); the collector rightly runs unprivileged.

**Recommended: a root job writes a cache, the collector reads it.** A root cron
entry (hourly) runs `/usr/local/sbin/disk-health`, which loops over
`smartctl --scan-open` and writes `smartctl --json -x` results to
`/var/lib/server-monitor/smart.json` (mode 0644, written to a temp file then
renamed). `mini_monitering.sh` only reads the file and reports its age, so a
stale cache shows as stale. No sudo, the monitoring account never triggers
anything as root, and SMART reads stay out of the 15-minute path.

Alternative: sudo through a wrapper that takes no arguments
(`monitoring ALL=(root) NOPASSWD: /usr/local/sbin/disk-health ""`). Never allow
`smartctl /dev/*` in sudoers: sudo's `*` also matches spaces, so `-s off` or
`-t long` could be appended.

Fields to keep (smartctl 7.x JSON):

| Protocol | Health / failure signals | Age and wear |
| --- | --- | --- |
| All | `smart_status.passed`; smartctl exit-status bitmask (bit 3 failing, bit 4 prefail attribute below threshold, bit 6 errors in the error log, bit 7 self-test errors); `temperature.current` | `power_on_time.hours`, `power_cycle_count`; identity: `model_name`, `serial_number`, `user_capacity.bytes`, `rotation_rate` |
| SATA/SAS HDD | Attributes 5 Reallocated_Sector_Ct, 197 Current_Pending_Sector, 198 Offline_Uncorrectable, 187 Reported_Uncorrect, 188 Command_Timeout, 199 UDMA_CRC_Error_Count (cabling); any `when_failed`; SAS: `scsi_grown_defect_list` | Attribute 9 Power_On_Hours, 12 Power_Cycle_Count |
| SATA SSD | As above, plus 232 Available_Reservd_Space | 177 / 233 / 231 wear indicators, 241 Total_LBAs_Written |
| NVMe | `critical_warning`, `media_errors`, `available_spare` below `available_spare_threshold` | `percentage_used`, `data_units_written` (× 512 000 bytes), `unsafe_shutdowns`, `power_on_hours` |

Alert on growth of reallocated / pending / media-error counters between runs,
not only on non-zero values: store raw counters, let `rates.py` compute deltas.

Caveats:

- **VMs** (virtio / VMware disks) have no SMART: report `unsupported`, never healthy.
- **Hardware RAID** (PERC/MegaRAID, HPE Smart Array) hides member disks: use
  `-d megaraid,N` / `-d cciss,N`, or the vendor CLI (`perccli /c0/eall/sall show all`, `ssacli`).
- **RHEL 6** ships smartmontools 5.43 without `--json`: parse the text attribute
  table or skip SMART there.
- **Out of band:** the collector container can query BMCs (iDRAC / iLO) over
  Redfish for drive, RAID, PSU, fan and temperature state with nothing on the
  host, and it keeps working when the OS hangs.

Disk signals that need no root (collect directly in `mini_monitering.sh`):

- `/proc/mdstat`: software RAID arrays degraded (`[U_]`) or resyncing.
- `/sys/block/sd*/device/ioerr_cnt` and `device/state`: SCSI command errors and
  offline disks. Use the delta; the absolute value includes harmless errors
  (this workstation shows `0x9c3`).
- `/sys/fs/ext4/*/errors_count`, and mount options from `/proc/mounts`: a
  filesystem that should be `rw` but is `ro` usually means XFS/ext4 shut it
  down after errors.

## Other metrics to collect (cheap, no root)

| Metric | Source | Why |
| --- | --- | --- |
| OOM kills | `/proc/vmstat` `oom_kill` (delta; kernel 4.13+) | "Why did my simulation die?" |
| Swap thrashing, major faults | `/proc/vmstat` `pswpin`, `pswpout`, `pgmajfault` | Swap use alone means little without the rate |
| NFS client health | `/proc/self/mountstats`: per-mount RPC RTT, execute time, retransmits, major timeouts (what `nfsiostat` reads) | A slow `/eda_work` or lab share shows before users complain |
| ECC memory errors | `/sys/devices/system/edac/mc/mc*/ce_count`, `ue_count` | Growing correctable errors predict DIMM failure |
| Temperatures, throttling | `/sys/class/hwmon/*/temp*_input`, `/sys/devices/system/cpu/cpu*/thermal_throttle/core_throttle_count` | Explains "the server is slow" on physical hosts |
| NIC link state | `/sys/class/net/X/{operstate,speed,carrier_changes}`, `/proc/net/bonding/*` | Link flaps, ports at 1G, failed bond members |
| File handles | `/proc/sys/fs/file-nr` | EDA tools exhaust them |
| Reboot pending | `needs-restarting -r` (RHEL 7+), running vs newest `rpm -q --last kernel` | Patch hygiene |
| Time sync | `chronyc -n tracking` (RHEL 7+), `ntpq -pn` (RHEL 6), or `collected_at` skew (M3) | License checkouts, make and NFS depend on it |
| GPU (if present) | `nvidia-smi --query-gpu=... --format=csv,noheader` | Per-GPU use and memory |

# Upgrade plan — 2026-10-15

Ground rules for every phase:

- Scripts are copied from the container on every run (`BashGetInfo.sh`), so a
  script and its parser always deploy together. New scalar `key=value` lines are
  ignored by the current parser, so they are backward compatible; **adding a
  column to an existing record (`fs=`, `blk=`, ...) is not** (`_parse_record`
  checks the field count). Change the record and `RECORD_TYPES` in the same
  commit, or add a new record prefix.
- Empty = unknown, never 0. Every new source is optional: a missing file or
  command gives empty values, never an aborted run.
- No root on the monitored hosts except the opt-in disk-health job in phase 3.
- Every phase must run on RHEL 6.6 through 9.8 (bash 4.1, coreutils 8.4, gawk 3.1).
- Each phase: fixture-based tests in `tests/test_collectors.py`, `bash -n` on
  the scripts, a live run on one RHEL 6 and one RHEL 9 host, then the fleet.
- Schema changes go in `init_db()` in `backend.py` as guarded
  `ADD COLUMN IF NOT EXISTS` / `CREATE TABLE IF NOT EXISTS`, with matching
  retention in `cleanup_old_data()`.

## Phase 1 — Correctness fixes (scripts and parser only, no schema change)

| Task | Finding | Change |
| --- | --- | --- |
| 1.1 | R1 | `LAST_BOOT` from `BTIME`; move the `BTIME` read above its first use. |
| 1.2 | R2 | `ACTIVE_VNC` / `ACTIVE_SSH` = distinct users in `VNC_LINES` / `SSH_*_LINES`. |
| 1.3 | R7 | I/O delta for new processes = full `r2` / `w2`. |
| 1.4 | R8 | One `last -F -w` pass into `$WORK/lastlogin`; `get_last_login` becomes a lookup. |
| 1.5 | R6 | Replace `system("test -d ...")` with `getline`. |
| 1.6 | R5 | `tcp_connections` = established v4 + v6 from `ESTABLISHED`; note the meaning change in the CLAUDE.md schema line. |

Tests: fixtures for `who -b` C-locale output (regression), a session list with
notty SSH and Xtigervnc, and a stat/io snapshot pair with a new PID.
Done when the dashboard's last-boot column is a full timestamp on the RHEL 6
hosts and VNC/SSH counts match the server pages.

**Status 2026-10-15: implemented, verified locally (RHEL 9.8); fleet check pending.**
Tests added: `last_boot` equals kernel `btime`; VNC/SSH totals equal distinct users
in the session rows; `last_login` equals per-user `last` for the caller and root;
I/O of a process forked inside the window is counted (fails on the old script:
4 KB/s vs 22 MB/s actual). Output otherwise unchanged against a baseline run
(logins identical for every account, same block devices). Behaviour changes to
expect on the dashboard:

- `active_ssh_users` now includes terminal-less SSH (VS Code, sftp), so counts rise
  where people use them; tmux panes are no longer counted as SSH users.
- `tcp_connections` is now established sockets (v4 + v6) instead of IPv4 sockets in
  use (which included LISTEN), so the history chart drops at the change.
- `last_boot` comes from `btime` and can differ from `uptime -s` by one second.

## Phase 2 — Robust filesystems and run metadata

| Task | Finding | Change |
| --- | --- | --- |
| 2.1 | R3 | Per-mount collection: list mounts from `/proc/mounts`, `timeout -s KILL 5 stat -f -c '%b %f %a %S %c %d'` each (blocks, free, avail, block size, inodes, free inodes). A timed-out mount is still emitted, with empty sizes and state `unresponsive`. Removes `df_all`. |
| 2.2 | R3 | `fs=` record gains `state` and `options` (`rw`/`ro`). Parser, `server_filesystems` columns and an insight: "mounted read-only" and "NFS mount not responding". |
| 2.3 | R4 | Derive `disk_used` / `disk_total` / `disk_percentage` from local `fs=` rows; delete the `df -h --total` call. Keep the keys so history stays comparable. |
| 2.4 | M3 | New keys `boot_id`, `uptime_seconds`, `collected_at`, `script_seconds`. Collector stores them on `server_metrics`; `rates.py` treats a changed `boot_id` as a reset; insight for "rebooted since last run" and for clock skew > 60 s. |
| 2.5 | R4 | Overall time budget: total stat calls capped (skip remaining mounts after 40 s and report them unresponsive), so the script always finishes well under 90 s. |

Tests: a `/proc/mounts` fixture with a hung mount (stubbed `stat`), a `ro`
remount, and a `boot_id` change across two runs in `rates.py`.

**Status 2026-10-15: implemented and live.** Verified locally (RHEL 9.8), on KSRC2
(RHEL 6.6) and KSRC4 (RHEL 7.9), then by a collection run on the fleet.

- 2.1/2.5: mounts from `/proc/mounts`, every `stat -f` in parallel under
  `timeout -s KILL 5`, no `wait` on stragglers, so the filesystem section takes
  at most ~7 s however many mounts hang; this replaces the separate time budget.
  Bind mounts are merged by device number (as df does); pseudo filesystems,
  zero-size filesystems and per-user `/run/user/UID` desktop mounts are skipped.
  On KSRC2 a stubbed hang of `/` gave `/` unresponsive, the other mounts measured,
  9 s total, no leftover processes.
- 2.2: `fs=` gains `state` (mounted / unresponsive / error) and `read_only`; host
  output is `format_version=3` (TopUsers stays 2). Insights: local mount hung
  (critical), local block-device filesystem read-only (warning; read-only NFS
  tool mounts are not flagged), shared export hung on every server (critical,
  NFS server) or on some (warning, names the servers and those still reaching it).
- 2.3: `disk_*` totals from mounted local `fs=` rows, rounded up like `df -h`;
  equal to `df --total` on KSRC2 and locally. `df` is no longer run.
- 2.4: `boot_id`, `uptime_seconds`, `script_seconds`, `collected_at`; the collector
  stores `clock_skew_seconds` and restarts disk/network rates when `boot_id`
  changes. Insights: restarted in the last 24 h (info), clock off by ≥ 60 s
  (warning). First live result: **KSRC4 is 1371 s behind**.
- Dashboard: Server Details filesystem table shows "not responding" /
  "unreadable" and "read-only". The new insight rules need a dashboard restart
  (`make restart-service SERVICE=dashboard`); the collector picks up changes on
  its next run.
- Incident: the 11:00 run on 2026-10-15 fell between the script and parser edits
  (fs= field count mismatch) and stored nothing; a manual run at 11:05 restored
  collection. Next time, change parser-side code first or work on a copy, since
  the container bind-mounts the working tree.

## Phase 3 — Hardware and disk health

| Task | Change |
| --- | --- |
| 3.1 | New no-root records in `mini_monitering.sh`: `md=` (array, level, state, members, failed, sync %), `blk=` gains `ioerr_cnt` and `state` (or new `blkerr=` record), ext4 `errors_count`. |
| 3.2 | New script `srcs/DataCollection/host/disk-health` (installed by an admin to `/usr/local/sbin`, root cron hourly; install steps in `Docs/Project-Overview/DISK_HEALTH.md`). Writes one JSON document: per device protocol, model, serial, capacity, rotation rate, `smartctl` exit status, passed flag, temperature, power-on hours, power cycles, and the counters in the field table above; `unsupported` for VMs; RAID members via `-d megaraid,N` when `--scan-open` reports them. Text-table fallback for smartmontools < 7. |
| 3.3 | `mini_monitering.sh` emits `smart=` records from that file plus `smart_cache_age_seconds`; nothing when the file is absent (feature off). |
| 3.4 | Table `server_disk_health` (server, serial, model, protocol, observed_at, health, power_on_hours, temperature, reallocated, pending, uncorrectable, media_errors, crc_errors, percentage_used, available_spare, data_written_bytes, exit_status). Keyed by serial so a moved or replaced disk is tracked correctly. |
| 3.5 | Insights: SMART failed / prefail (critical), growth in reallocated, pending, media errors or CRC errors (warning), NVMe `percentage_used` ≥ 80 or spare below threshold, temperature above limit, degraded md array, cache older than 3 h. Thresholds in `PERFORMANCE_THRESHOLDS`. |
| 3.6 | Server Details / server page: per-disk table with health, power-on time (years), wear and temperature. |
| 3.7 | ECC (`/sys/devices/system/edac`), hwmon temperatures and throttle counts as `hw=` records; insight on growing correctable ECC errors. |

Prerequisite (admin decision): which hosts are physical, which use hardware
RAID and which controller. Ship 3.1 first; it needs no host changes.

**Status 2026-10-15: part A (3.1, 3.7) implemented, verified on RHEL 9.8 (local),
KSRC2 (RHEL 6.6) and KSRC4 (RHEL 7.9).** All new output is additive (`md=`,
`hwdisk=`, `fserr=`, `temp=` records and `ecc_*` / `cpu_throttle_events` keys),
so the format stays 3 and the previous parser ignores it; the parser was changed
before the script. Records instead of extending `blk=`: diskstats has no
removable flag and changing its field count would break older parsers. Notes from
the live hosts:

- **KSRC2 md126 (Intel RST RAID1) is degraded**: `[2/1] [_U]`, only sdf is in
  the array; sde (ST2000DM001-1CH1) is present and running but not a member.
- IMSM containers (md0 / md127, no level) are skipped; arrays report
  `array_state` clean / active, so degraded is read from `md/degraded`.
- `ioerr_cnt` is not a health signal: healthy disks show thousands (local ~2.6 k,
  KSRC4 ~196 k) and every disk on a host has about the same value, so it is stored
  with its growth (`ioerr_delta`) but not alerted on until a baseline exists.
- Card readers report `removable=1` and are skipped; optical drives by name.
- RHEL 6 (2.6.32) has no ext4 `errors_count` and its hwmon chip has no name
  (shown by `hwmonN`); KSRC4 has EDAC (0 / 0); the local host and KSRC2 do not.
- Thresholds live in `utils/insights.py` with the other rule constants
  (`TEMP_MARGIN_C` = 10 °C below the sensor's own crit / max limit), not in
  `PERFORMANCE_THRESHOLDS`: the limit comes from each sensor.
- No UI yet: the rows are at `/api/servers/<name>/raid|disks|fs-errors|temperatures`
  and the issues in Needs attention; the per-disk table (3.6) comes with SMART.

**Status 2026-10-15: part B (3.2–3.6) implemented; not yet installed on any server.**
Fleet: KSRC1–7 are physical (Dell Precision, Intel AHCI / RST), ku1rpaaxv007 and
ku1rpaaxv016 are VMs. No hardware RAID controller, so `--scan-open` reaches
every disk, NVMe included (KSRC6). smartmontools: 5.43 on KSRC1/2 (RHEL 6),
7.0 on KSRC4/6, 7.2 on KSRC7. Differences from the plan:

- The cache is TSV `smart=` records (header `#disk-health format=1 written_at=…`),
  not JSON: the root job parses `smartctl -a` text, which reads the same on
  5.43 and 7.x, so there is one code path and no JSON parser is needed on RHEL 6.
  `mini_monitering.sh` passes the records through only for a format it knows.
- Stored once per cache rewrite (`cache_written_epoch`), not every 15-min run;
  `observed_at` uses the database clock minus the cache age. Growth checks
  compare with the oldest row of the last 7 days (`*_before`), since the
  counters are lifetime values.
- `-n standby`: sleeping disks are not woken and report `standby`.
- Test runs as root on KSRC2, KSRC4 and KSRC6 (output to a temp file, removed):
  0.2–12 s per host. **KSRC2 sde, the disk missing from md126, is failing**:
  SMART says PASSED, but 7,691 reallocated, 5,677 pending / offline
  uncorrectable, 8,076 reported uncorrectable, a failed extended self-test.
- Fixtures in `tests/fixtures/smartctl/` are real output with serials removed.

## Phase 4 — Better per-user accounting

| Task | Finding | Change |
| --- | --- | --- |
| 4.1 | M1 | `TopUsers.sh` reads per-user cgroup counters when present (v2 `cpu.stat usage_usec`, `memory.current`, `io.stat rbytes/wbytes`; v1 `cpuacct.usage`, `memory.usage_in_bytes`). New TSV columns `cg_cpu_usec`, `cg_mem_bytes`, `cg_io_read`, `cg_io_write`; `#format=3`. Collector computes 15-minute averages with `rates.py`; the dashboard prefers them over the 2 s sample when available. |
| 4.2 | M1 | Document enabling accounting on RHEL 7/8 (`systemctl set-property user.slice CPUAccounting=yes MemoryAccounting=yes`). |
| 4.3 | M2 | `BashGetInfo.sh` accepts several scripts in one session (output separated by a marker line); `backend.py` splits the output and parses each part. Closes the open item in Fix status. |
| 4.4 | M5 | Optional `Pss` per user from `smaps_rollup` on the disk-scan run only (expensive); RSS stays the default. |

**Status 2026-10-15: 4.1–4.3 implemented; 4.4 skipped.**

- 4.1: `TopUsers.sh` `#format=3` appends `cg_id cg_cpu_usec cg_mem_bytes
  cg_io_read cg_io_write` (v2 `cpu.stat` / `memory.current` / `io.stat`; v1
  `cpuacct.usage` / `memory.usage_in_bytes` / `blkio.throttle.io_service_bytes`).
  The parser was changed first and reads formats 2 and 3. `cg_id` is the slice
  directory's inode: when a user logs out fully, the slice and its counters
  go, so averages are computed only within one slice (`rates.cgroup_rates`).
  Fleet check: counters exist only on KSRC7 (RHEL 9, cgroup v2; no `io.stat`,
  IOAccounting off). KSRC4 / KSRC6 (RHEL 7) mount v1, but accounting is off on
  `user.slice`, so there are no per-user directories. RHEL 6 has no cgroups. The
  dashboard shows `COALESCE(cpu_avg, cpu)` in the Users tab, footprint, history
  and insights; server pages keep the live sample. History rows are now also
  written when only the average is above the threshold.
- 4.2: `Docs/Project-Overview/USER_ACCOUNTING.md` (system.conf.d `Default*Accounting`
  + `daemon-reexec` on RHEL 7/8, `IOAccounting` on RHEL 9). Not applied to any
  server: it changes systemd on production hosts.
- 4.3: `collect_server()` sends one bundle that runs both scripts **in parallel**
  (quoted here-documents fed to `bash -s`, output split on a random marker),
  so the two CPU windows overlap and a server needs one SSH login per run. Disk-scan
  runs keep a separate `TopUsers.sh` session, so a scan of up to 4 h never holds
  back host metrics. Clock skew uses the bundle's final `date +%s`. Side effect:
  the collector account's CPU now includes the host script running alongside.
  This closes the "separate SSH sessions" open item in Fix status.
- 4.4 skipped: `smaps_rollup` needs kernel 4.14+ (only KSRC7 among the hosts
  reachable today), and reading other users' processes needs root, which the
  collector does not have on KSRC7. It would add cost but no data for this fleet.
  Revisit when hosts move to RHEL 8+.

## Phase 5 — Remaining metrics

| Task | Change |
| --- | --- |
| 5.1 | `/proc/vmstat` counters (`oom_kill`, `pswpin`, `pswpout`, `pgmajfault`) as scalar keys; rates in `rates.py`; insight "N processes killed by OOM since last run". |
| 5.2 | `nfs=` records from `/proc/self/mountstats` (per mount: ops, retransmits, major timeouts, cumulative RTT and execute ms for READ/WRITE/GETATTR); rates and an insight for high latency or retransmits. |
| 5.3 | NIC `operstate`, `speed`, `carrier_changes`, bond member state appended to `net=`. |
| 5.4 | `file-nr`, reboot pending, time-sync offset as scalar keys. |
| 5.5 | GPU records when `nvidia-smi` exists. |

**Status 2026-12-10: 5.1–5.5 implemented and live; dashboard updated.**

- 5.1: `oom_kills`, `swap_in_pages`, `swap_out_pages`, `major_faults` from
  `/proc/vmstat`, with per-second rates and `oom_kills_delta` (`RUN_COUNTERS` /
  `run_counter_deltas` in `backend.py`, which replaced `hardware_deltas`). The
  last "Killed process" line in `dmesg` gives `oom_last_at` / `_process` /
  `_user`. Kernels before 4.13 (RHEL 6 and 7) have no `oom_kill` counter, so
  `oom_kills` is NULL there and the insight falls back to the dmesg line. Swap
  insight: thrashing (≥ 256 pages/s) is a warning. Swap ≥ 50 % used with no
  paging is only info. If the rate is unknown, the old rule applies.
- 5.2: `nfs=` records (READ / WRITE / GETATTR ops, transmissions, timeouts,
  bytes, RTT and execute ms) go into `server_nfs`. Mounts of one superblock
  are deduplicated by server + age + counters. `rates.nfs_rates` gives calls/s,
  throughput, wait per call (none under 10 calls) and resent calls. The insights
  group one export across servers ("on every server" points at the NFS server;
  "fine on …" points at the client's network).
- 5.3: `net=` gains `operstate speed duplex carrier_changes master mii_status
  link_failures`. These are optional trailing columns, so old output still
  parses. Flaps are deltas per run. Insights cover a bond member down, a link
  dropping, a link under 1 Gb/s and half duplex. A spare port with no cable is
  not flagged. RHEL 6 has no `carrier_changes`.
- 5.4: `file_handles_used/max` (RHEL 9 reports LONG_MAX, meaning no limit),
  `reboot_required` / `reboot_reason` and `time_sync` / `time_synced` /
  `time_offset_ms`.
  - Reboot pending: the newest installed kernel differs from the running one,
    or glibc / systemd was updated since boot. Each rpm call runs under
    `timeout -s KILL 10`.
  - Time sync reads chrony (`chronyc -n tracking`) or else `ntpq -pn`.
  - Time-sync problems fold into the clock-skew item.
- 5.5: every display / 3D PCI device is recorded, not only NVIDIA ones, so the
  dashboard can say what a server *cannot* do. BMC / virtual adapters (ASPEED,
  Matrox, VMware, QEMU, …) are skipped.
  - `nvidia-smi` is queried only when a device is bound to the nvidia driver.
    Field lists fall back for old drivers (no `compute_cap` / ECC). Compute
    processes are recorded in `server_gpu_processes`, with the owner taken
    from `/proc/<pid>`.
  - `smi_state` is ok / error / missing. A failed query on a card the driver
    holds means the GPU is lost.
  - Driver and CUDA versions are inventory. For drivers older than 410,
    `utils/insights.CUDA_BY_DRIVER` supplies the CUDA version.
  - `gpu_summary()` gives each card a status (cuda, cuda_unmonitored,
    not_responding, no_driver, nouveau, other_driver, display) and a one-line
    verdict. Placement takes `?gpu=1` (the "CUDA GPU" fleet filter).
  - RHEL 6 bash 4.1 cannot parse a `case` inside `$( )`, so the device scan is
    a function (`gpu_devices`).
- Fleet on 2026-12-10:
  - No server has a GPU that CUDA can use.
  - KSRC1–4 have an AMD FirePro V5900 and KSRC7 an AMD FirePro W2100, all
    graphics-only on radeon.
  - KSRC6 has an NVIDIA card (10de:1fb2, Turing; the RHEL 7 `pci.ids` does
    not name it, and newer lists call it a Quadro T400) with **no driver
    bound**. It is reported as an info item until the NVIDIA driver is
    installed.
  - KSRC7 needs a reboot for kernel 5.14.0-741.32.1.
  - KSRC2 has swapped about 200k pages since boot.
  - RHEL 6 hosts use ntpd and the others use chrony; all are within 11 ms.
- Dashboard:
  - Fleet: a GPU line under the server name (CUDA GPUs, or "NVIDIA GPU · no
    driver"). Graphics-only cards add nothing there.
  - Job needs: a "CUDA GPU" filter.
  - Spec sheet: a GPU / Graphics row per card.
  - Machine detail: memory events, open files, clock and pending-reboot lines;
    a GPU table with live columns only when a card reports figures; an NFS
    table, shown only when a server has NFS mounts; link state under each
    interface.
  - Server page: a GPU sentence in the lede, and a "GPU memory free" figure
    per CUDA GPU.

## Phase 6 — Disk usage scans (M4)

Group `fs=` sources across servers; scan each shared export once from one
designated host (`DISK_SCAN_SERVER`), use XFS quotas where the admin enables a
read-only sudo rule for `xfs_quota -x -c 'report -n'`, and keep per-server `du`
only for local filesystems.

## Order and effort

| Phase | Depends on | Host changes | Rough size |
| --- | --- | --- | --- |
| 1 | — | none | small |
| 2 | — | none | medium |
| 3 | 2 (`boot_id` for deltas) | root cron for SMART (3.2 only) | large |
| 4 | — | accounting setting on RHEL 7/8 | medium |
| 5 | 2 | none | medium |
| 6 | 2 | optional sudo rule | medium |

Phases 1 and 2 are the next step: they fix data that is wrong today and need no
access beyond what the collector already has.
