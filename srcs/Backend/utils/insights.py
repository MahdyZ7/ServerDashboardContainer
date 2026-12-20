"""
Actionable insights
Single Responsibility: turn raw metric rows into decisions for people —
what needs an admin's attention, and where a user should run a job.

Pure functions only (no database access) so the rules are easy to test.
"""
import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

# A server that has not reported for two collection cycles (2 x 15 min) is offline.
STALE_AFTER_MINUTES = 30

# Disks growing faster than this (percentage points per day) get a fill forecast.
MIN_GROWTH_PER_DAY = 0.05
FORECAST_HORIZON_DAYS = 30

SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}

# Network filesystems are shared between servers: report each export once.
REMOTE_FSTYPES = {"nfs", "nfs4", "cifs", "smbfs", "smb3", "lustre", "gpfs", "fuse.sshfs", "ceph", "glusterfs"}
INODE_WARNING = 90
INODE_CRITICAL = 95
# Share of the last minute in which all non-idle tasks were stalled (PSI "full")
PRESSURE_WARNING = 10
# Device busy for this share of the collection interval
DISK_UTIL_WARNING = 80
# Interface errors per collection interval worth investigating
NIC_ERRORS_WARNING = 10
# Unreaped processes worth chasing (each holds a PID slot)
ZOMBIE_INFO = 100
# A boot this recent is worth mentioning: jobs running before it were lost
RECENT_REBOOT_SECONDS = 24 * 3600
# Server clock vs the collector's; builds, license checkouts and NFS need agreement
CLOCK_SKEW_WARNING = 60
# Degrees C below a sensor's own critical (or max) limit that count as running hot
TEMP_MARGIN_C = 10
# Disk states that mean the device is working (SCSI/SATA "running", NVMe "live")
DISK_OK_STATES = {"running", "live"}
# SMART cache (root disk-health job, hourly) older than this means the job stopped
SMART_CACHE_STALE_SECONDS = 3 * 3600
# SSD / NVMe rated endurance used, percent
DISK_WEAR_WARNING = 80
# Drive temperatures, degrees C: spinning disks age fast above ~55; flash tolerates more
HDD_TEMP_WARNING, HDD_TEMP_CRITICAL = 55, 60
SSD_TEMP_WARNING, SSD_TEMP_CRITICAL = 70, 80
# Counters whose growth over the comparison window (7 days) is a warning
SMART_GROWTH_COUNTERS = {"reallocated": "reallocated sectors", "pending": "unreadable sectors",
                         "media_errors": "media errors", "crc_errors": "link (CRC) errors"}
# An OOM kill this recent is still worth telling the job's owner about
OOM_RECENT_HOURS = 24
# Swap traffic (pages in + out per second, averaged since the previous run) that slows
# every job: 256 pages of 4 KiB = 1 MiB/s sustained for a quarter of an hour
SWAP_THRASH_PAGES_PER_SEC = 256
PAGE_BYTES = 4096
# Share of the system-wide open-file limit in use
FILE_HANDLES_WARNING, FILE_HANDLES_CRITICAL = 80, 95
# NFS: average wait per call (execute time) worth reporting, and retransmitted calls
NFS_SLOW_DATA_MS = 100      # READ / WRITE
NFS_SLOW_META_MS = 50       # GETATTR (every ls, stat and make dependency check)
NFS_RETRANS_RATIO = 0.01
NFS_RETRANS_MIN = 10
# A link that negotiated below this is usually a bad cable or switch port
LINK_SPEED_EXPECTED_MBPS = 1000
# GPU core temperature, degrees C: NVIDIA GPUs slow themselves down in the high 80s
GPU_TEMP_WARNING, GPU_TEMP_CRITICAL = 85, 90
# GPU memory held while the GPU does nothing: blocks other users' jobs
GPU_IDLE_UTIL = 5
GPU_HELD_MEMORY = 50

_SIZE_UNITS = {"K": 1 / (1024 * 1024), "M": 1 / 1024, "G": 1, "T": 1024, "P": 1024 * 1024}


def parse_size_gb(value: Any) -> Optional[float]:
    """Parse sizes reported by `free -h`/`df -h` ("62.88G", "801G", "1.8T") into GiB."""
    if value is None:
        return None
    match = re.match(r"^\s*([\d.]+)\s*([KMGTP])?i?B?\s*$", str(value), re.IGNORECASE)
    if not match:
        return None
    number = float(match.group(1))
    unit = (match.group(2) or "G").upper()
    return number * _SIZE_UNITS[unit]


def minutes_since(timestamp: Optional[datetime], now: datetime) -> Optional[float]:
    if timestamp is None:
        return None
    return (now - timestamp).total_seconds() / 60


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def _names(users: List[Dict[str, Any]], field: str, unit: str, limit: int = 3) -> str:
    """Render 'alice (226 GB), bob (120 GB)' for the heaviest users by `field`."""
    ranked = sorted(users, key=lambda u: _num(u.get(field)), reverse=True)
    picked = [u for u in ranked if _num(u.get(field)) > 0][:limit]
    return ", ".join(f"{u['username']} ({_num(u.get(field)):.0f}{unit})" for u in picked)


def build_attention_items(
    servers: List[Dict[str, Any]],
    disk_growth: Dict[str, float],
    users_by_server: Dict[str, List[Dict[str, Any]]],
    thresholds: Dict[str, float],
    now: datetime,
    filesystems_by_server: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    disk_io_by_server: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    network_by_server: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    services_by_server: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    collection_errors: Optional[Dict[str, str]] = None,
    raid_by_server: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    disk_states_by_server: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    fs_errors_by_server: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    temperatures_by_server: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    disk_health_by_server: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    nfs_by_server: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    gpus_by_server: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> List[Dict[str, Any]]:
    """
    Produce a ranked list of issues, each with a concrete next step.

    servers         latest server_metrics row per server
    disk_growth     server -> disk growth in percentage points per day (14-day trend)
    users_by_server server -> top_users rows
    thresholds      PERFORMANCE_THRESHOLDS from flask_config
    *_by_server     latest per-mount / per-device / per-interface / hardware rows (optional);
                    with mounts, fill levels are judged per mount, not on the total;
                    gpus_by_server rows carry their compute `processes`
    """
    items: List[Dict[str, Any]] = []

    def add(severity, category, server, title, detail, action, **metric):
        items.append({
            "severity": severity,
            "category": category,
            "server": server,
            "title": title,
            "detail": detail,
            "action": action,
            "metric": metric,
        })

    shared_mounts: Dict[str, Dict[str, Any]] = {}
    nfs_exports: Dict[str, Dict[str, Any]] = {}

    for s in servers:
        name = s["server_name"]
        users = users_by_server.get(name, [])
        age = minutes_since(s.get("timestamp"), now)

        # Offline / stale data takes precedence: the other numbers are not current.
        if age is not None and age > STALE_AFTER_MINUTES:
            error = (collection_errors or {}).get(name)
            add("critical", "offline", name,
                f"{name} has stopped reporting",
                f"Last data received {age / 60:.1f} h ago; figures shown for it are out of date."
                + (f" Reason: {error}." if error else ""),
                "Check SSH reachability from the DataCollection container "
                "(make logs-DataCollection) and whether the host is up.",
                minutes_since_report=round(age))
            continue

        uptime = s.get("uptime_seconds")
        if uptime is not None and _num(uptime) < RECENT_REBOOT_SECONDS:
            add("info", "reboot", name, f"{name} restarted {_num(uptime) / 3600:.1f} h ago",
                f"Booted {s.get('last_boot') or 'recently'}; jobs and sessions from before then are gone.",
                "If the restart was not planned, find out why: last -x reboot shutdown | head, then "
                "journalctl -b -1 -e (RHEL 7+) or /var/log/messages (RHEL 6).",
                uptime_seconds=_num(uptime))

        skew = s.get("clock_skew_seconds")
        sync_problem = _time_sync_problem(s)
        if skew is not None and abs(_num(skew)) >= CLOCK_SKEW_WARNING:
            add("warning", "time", name,
                f"{name} clock is {abs(_num(skew)):.0f} s {'ahead' if _num(skew) > 0 else 'behind'}",
                "Build tools, license checkouts and NFS file times assume clocks agree."
                + (f" {sync_problem[1]}" if sync_problem else ""),
                sync_problem[2] if sync_problem else
                "Check time sync: chronyc tracking (RHEL 7+) or ntpq -p (RHEL 6), and that "
                "chronyd / ntpd is running and enabled.",
                clock_skew_seconds=_num(skew))
        elif sync_problem:
            add("warning", "time", name, f"{name} {sync_problem[0]}", sync_problem[1], sync_problem[2],
                time_sync=s.get("time_sync"))

        if s.get("reboot_required"):
            add("info", "updates", name, f"{name} needs a reboot to finish updates",
                f"{(s.get('reboot_reason') or 'Updated system packages').capitalize()}; the running system "
                "still uses the old versions until it restarts.",
                "Schedule a reboot in a maintenance window and tell the users first: running jobs and "
                "VNC sessions end.",
                reason=s.get("reboot_reason"))

        # Disk: current fill level, and a fill-date forecast from the 14-day trend.
        disk = _num(s.get("disk_percentage"))
        growth = disk_growth.get(name, 0.0) or 0.0
        days_to_full = (100 - disk) / growth if growth >= MIN_GROWTH_PER_DAY and disk < 100 else None
        disk_users = _names(users, "disk", " GB")
        cleanup = (f"Ask the largest users to archive or clean up: {disk_users}."
                   if disk_users else "Identify large directories and archive or clean up.")

        mounts = (filesystems_by_server or {}).get(name)
        if mounts:
            mount_alerts = 0
            for m in mounts:
                if (m.get("fstype") or "") in REMOTE_FSTYPES:
                    key = m.get("source") or m["mount_point"]
                    entry = shared_mounts.setdefault(key, dict(m, servers=[], hung_on=[]))
                    # Fill levels come from any server that could read the export
                    if entry.get("use_percent") is None and m.get("use_percent") is not None:
                        entry.update(m)
                    entry["servers"].append(name)
                    if m.get("state") == "unresponsive":
                        entry["hung_on"].append(name)
                    continue
                mount_alerts += _mount_state_items(add, name, m)
                mount_alerts += _mount_items(add, name, m, users, thresholds)
            if days_to_full is not None and not mount_alerts:
                soon = days_to_full <= FORECAST_HORIZON_DAYS
                add("warning" if soon else "info", "disk", name,
                    f"{name} disk filling steadily",
                    f"Local disks {disk:.0f}% full in total, growing {growth:.2f} points/day "
                    f"— full in about {days_to_full:.0f} days.",
                    cleanup if soon else "No action yet; plan capacity before it crosses "
                    f"{thresholds['disk_warning']:.0f}%.",
                    disk_percentage=disk, days_to_full=days_to_full)
        else:
            if disk >= thresholds["disk_critical"]:
                add("critical", "disk", name, f"{name} disk is {disk:.0f}% full",
                    f"{s.get('disk_used', '?')} of {s.get('disk_total', '?')} used"
                    + (f"; full in about {days_to_full:.0f} days at the current rate." if days_to_full else "."),
                    cleanup, disk_percentage=disk, days_to_full=days_to_full)
            elif disk >= thresholds["disk_warning"] or (days_to_full is not None and days_to_full <= FORECAST_HORIZON_DAYS):
                add("warning", "disk", name, f"{name} disk is {disk:.0f}% full",
                    (f"Growing {growth:.2f} points/day — full in about {days_to_full:.0f} days."
                     if days_to_full else f"{s.get('disk_used', '?')} of {s.get('disk_total', '?')} used; no growth trend."),
                    cleanup, disk_percentage=disk, days_to_full=days_to_full)
            elif days_to_full is not None:
                add("info", "disk", name, f"{name} disk filling steadily",
                    f"{disk:.0f}% full, growing {growth:.2f} points/day — full in about {days_to_full:.0f} days.",
                    "No action yet; plan capacity before it crosses "
                    f"{thresholds['disk_warning']:.0f}%.",
                    disk_percentage=disk, days_to_full=days_to_full)

        # Resource stalls (Linux PSI; absent on older kernels)
        mem_stall = s.get("psi_memory_full_avg60")
        if mem_stall is not None and _num(mem_stall) >= PRESSURE_WARNING:
            add("warning", "memory", name, f"{name} jobs are stalling on memory",
                f"All running tasks were stalled waiting for memory {_num(mem_stall):.0f}% of the last minute.",
                "Find the job driving memory pressure and move it to a host with more free RAM.",
                psi_memory_full=_num(mem_stall))
        io_stall = s.get("psi_io_full_avg60")
        if io_stall is not None and _num(io_stall) >= PRESSURE_WARNING:
            add("warning", "io", name, f"{name} jobs are stalling on storage",
                f"All running tasks were stalled waiting for I/O {_num(io_stall):.0f}% of the last minute.",
                "Check which users have the highest I/O rates and whether a disk is saturated.",
                psi_io_full=_num(io_stall))

        for dev in (disk_io_by_server or {}).get(name, []):
            util = dev.get("util_percent")
            if util is not None and _num(util) >= DISK_UTIL_WARNING:
                label = dev.get("name") or dev["device"]
                await_ms = dev.get("await_ms")
                add("warning", "io", name, f"{name} disk {label} is saturated",
                    f"Busy {_num(util):.0f}% of the last collection interval"
                    + (f", {_num(await_ms):.0f} ms per request." if await_ms is not None else "."),
                    "Spread heavy I/O jobs across servers or move scratch data to a faster disk.",
                    device=label, util_percent=_num(util))

        services = (services_by_server or {}).get(name, [])
        for svc in services:
            if svc.get("monitored") and svc.get("state") in ("inactive", "failed"):
                add("warning", "service", name, f"{svc['service']} is not running on {name}",
                    f"The service is {svc['state']}.",
                    f"Check it with systemctl status {svc['service']} (service {svc['service']} status "
                    "on RHEL 6) and restart it if it should be running.",
                    service=svc["service"], state=svc["state"])
        other_failed = sorted(svc["service"] for svc in services
                              if not svc.get("monitored") and svc.get("state") == "failed")
        if other_failed:
            add("info", "service", name,
                f"{len(other_failed)} failed system unit{'s' if len(other_failed) > 1 else ''} on {name}",
                ", ".join(other_failed[:6]) + ("…" if len(other_failed) > 6 else "") + ".",
                "Review with systemctl --failed; reset units that are not needed (systemctl reset-failed).",
                units=other_failed)

        zombies = _num(s.get("procs_zombie"))
        if zombies >= ZOMBIE_INFO:
            add("info", "processes", name, f"{name} has {zombies:.0f} zombie processes",
                "Exited processes whose parent has not collected them; harmless in small numbers.",
                "Find the parents: ps -eo ppid=,stat= | awk '$2 ~ /^Z/ {print $1}' | sort | uniq -c | sort -rn | head",
                zombies=zombies)

        for nic in (network_by_server or {}).get(name, []):
            errors = _num(nic.get("rx_errors_delta")) + _num(nic.get("tx_errors_delta"))
            if errors >= NIC_ERRORS_WARNING:
                add("warning", "network", name, f"{name} {nic['interface']} has network errors",
                    f"{errors:.0f} receive/transmit errors since the previous collection.",
                    "Check the cable, switch port and NIC (ethtool -S) for faults.",
                    interface=nic["interface"], errors=errors)
            _link_items(add, name, nic)

        for mount in (nfs_by_server or {}).get(name, []):
            entry = nfs_exports.setdefault(mount.get("source") or mount["mount_point"],
                                           {"mount_point": mount["mount_point"], "servers": [], "slow": {},
                                            "timeouts": {}, "retrans": {}})
            entry["servers"].append(name)
            _nfs_findings(entry, name, mount)

        _memory_event_items(add, name, s, now)
        _gpu_items(add, name, s, (gpus_by_server or {}).get(name, []))

        _hardware_items(add, name, s,
                        (raid_by_server or {}).get(name, []),
                        (disk_states_by_server or {}).get(name, []),
                        (fs_errors_by_server or {}).get(name, []),
                        (temperatures_by_server or {}).get(name, []))
        _disk_health_items(add, name, s, (disk_health_by_server or {}).get(name, []))

        # Memory pressure
        ram = _num(s.get("ram_percentage"))
        if ram >= thresholds["memory_warning"]:
            mem_users = _names(users, "mem", "%")
            add("critical" if ram >= thresholds["memory_critical"] else "warning", "memory", name,
                f"{name} memory is {ram:.0f}% used",
                f"{s.get('ram_used', '?')} of {s.get('ram_total', '?')} in use; new jobs may swap or be killed.",
                f"Check the largest memory users: {mem_users}." if mem_users
                else "Check which processes hold the most memory (ps --sort=-rss).",
                ram_percentage=ram)

        # Swap traffic is what slows jobs; a full swap area with no traffic holds idle pages
        swap = _num(s.get("swap_percentage"))
        swap_in, swap_out = s.get("swap_in_pps"), s.get("swap_out_pps")
        swap_rate = _num(swap_in) + _num(swap_out) if swap_in is not None and swap_out is not None else None
        if swap_rate is not None and swap_rate >= SWAP_THRASH_PAGES_PER_SEC:
            add("warning", "swap", name, f"{name} is swapping heavily",
                f"{swap_rate * PAGE_BYTES / 1024 ** 2:.1f} MiB/s moved to and from swap on average since the "
                f"previous collection (swap {swap:.0f}% used); every job on the machine slows down.",
                "Find the process driving memory pressure (ps --sort=-rss) and move it to a server with "
                "more free memory.",
                swap_percentage=swap, swap_pages_per_sec=round(swap_rate, 1))
        elif swap >= 50:
            if swap_rate is None:
                add("warning", "swap", name, f"{name} swap is {swap:.0f}% used",
                    "Heavy swapping slows every job on the machine.",
                    "Find the process driving memory pressure and move it to a larger host.",
                    swap_percentage=swap)
            else:
                add("info", "swap", name, f"{name} swap is {swap:.0f}% used but quiet",
                    "Little is moving to or from swap, so these are idle pages pushed out earlier; "
                    "jobs are not slowed by it.",
                    "No action needed; a reboot or swapoff -a && swapon -a (as root, with enough free "
                    "memory) empties it.",
                    swap_percentage=swap)

        # CPU oversubscription: 5-minute load per logical CPU
        vcpus = _num(s.get("virtual_cpus"))
        load = _num(s.get("cpu_load_5min"))
        if vcpus > 0 and load / vcpus >= 1.0:
            ratio = load / vcpus
            add("critical" if ratio >= 1.5 else "warning", "cpu", name,
                f"{name} CPU is oversubscribed",
                f"Load {load:.1f} on {vcpus:.0f} logical CPUs ({ratio:.1f}× capacity); jobs are queueing.",
                "Steer new jobs to a less busy server (see Where to run).",
                load_per_cpu=round(ratio, 2))

    for source, entry in nfs_exports.items():
        _nfs_items(add, source, entry)

    # Each network export once, listing the servers that mount it
    for entry in shared_mounts.values():
        servers_list = sorted(set(entry["servers"]))
        hung = sorted(set(entry["hung_on"]))
        if hung:
            everywhere = hung == servers_list
            source = entry.get("source") or entry["mount_point"]
            add("critical" if everywhere else "warning", "disk", hung[0],
                f"Shared {entry['mount_point']} is not responding",
                f"No answer from {source} within 5 s on {', '.join(hung)}"
                + ("." if everywhere else f"; still reachable from {', '.join(s for s in servers_list if s not in hung)}.")
                + " Anything touching the path hangs.",
                "Check the NFS server and the network path to it."
                if everywhere else
                f"Check the network and NFS client on {', '.join(hung)} (dmesg | grep -i nfs; nfsstat -rc).",
                mount_point=entry["mount_point"], hung_on=hung)
        _mount_items(add, servers_list[0], entry, [], thresholds,
                     shared_on=servers_list)

    items.sort(key=lambda i: (SEVERITY_ORDER[i["severity"]], i["server"]))
    return items


def _mount_items(add, server: str, m: Dict[str, Any], users: List[Dict[str, Any]],
                 thresholds: Dict[str, float], shared_on: Optional[List[str]] = None) -> int:
    """Add fill-level and inode items for one mount; returns how many were added."""
    mount = m["mount_point"]
    where = f"Shared {mount}" if shared_on else f"{server} {mount}"
    on = f" (mounted on {', '.join(shared_on)})" if shared_on else ""
    added = 0

    use = m.get("use_percent")
    if use is not None and _num(use) >= thresholds["disk_warning"]:
        use = _num(use)
        free = m.get("avail_bytes")
        free_text = f"{_num(free) / 1024 ** 3:.0f} GiB free" if free is not None else "little space left"
        add("critical" if use >= thresholds["disk_critical"] else "warning", "disk", server,
            f"{where} is {use:.0f}% full",
            f"{free_text} on {m.get('source') or mount}{on}.",
            _mount_action(mount, users, bool(shared_on)),
            mount_point=mount, use_percent=use)
        added += 1

    inodes = m.get("inode_percent")
    if inodes is not None and _num(inodes) >= INODE_WARNING:
        add("critical" if _num(inodes) >= INODE_CRITICAL else "warning", "disk", server,
            f"{where} is running out of inodes",
            f"{_num(inodes):.0f}% of inodes used{on}; new files will fail even with free space.",
            "Find directories with huge numbers of small files (find <dir> -xdev -type f | "
            "cut -d/ -f2-3 | sort | uniq -c | sort -n) and archive them.",
            mount_point=mount, inode_percent=_num(inodes))
        added += 1
    return added


def _mount_state_items(add, server: str, m: Dict[str, Any]) -> int:
    """Items for a local filesystem that hangs or has gone read-only; returns how many."""
    mount = m["mount_point"]
    if m.get("state") == "unresponsive":
        add("critical", "disk", server, f"{server} {mount} is not responding",
            f"{m.get('source') or mount} did not answer within 5 s; anything touching it hangs.",
            "Check the kernel log (dmesg | tail -50) for disk or controller errors.",
            mount_point=mount, state="unresponsive")
        return 1
    # A block-device filesystem that turned read-only usually hit I/O or metadata errors
    if m.get("read_only") and m.get("state") == "mounted" and (m.get("source") or "").startswith("/dev/"):
        add("warning", "disk", server, f"{server} {mount} is read-only",
            f"{m['source']} is mounted read-only, so writes fail. XFS and ext4 switch to "
            "read-only after disk or metadata errors.",
            "Check dmesg for filesystem errors; if it was not intended, repair "
            "(xfs_repair / e2fsck on the unmounted device) and remount.",
            mount_point=mount, read_only=True)
        return 1
    return 0


def _hardware_items(add, server: str, s: Dict[str, Any], raids: List[Dict[str, Any]],
                    disks: List[Dict[str, Any]], fs_errors: List[Dict[str, Any]],
                    temps: List[Dict[str, Any]]) -> None:
    """Software RAID, disk, filesystem-error, memory-error and temperature items."""
    for md in raids:
        array = md["array_name"]
        missing = int(_num(md.get("degraded")))
        failed = int(_num(md.get("failed")))
        disks_total = int(_num(md.get("raid_disks")))
        action = md.get("sync_action") or "idle"
        progress = (f" {action.capitalize()} is {_num(md['sync_percent']):.0f}% done."
                    if action != "idle" and md.get("sync_percent") is not None else "")
        if missing or failed or md.get("state") in ("inactive", "broken", "readonly"):
            if missing:
                what = f"is running on {disks_total - missing} of {disks_total} disks"
            elif failed:
                what = f"has {failed} failed disk{'s' if failed > 1 else ''}"
            else:
                what = f"is {md.get('state')}"
            spares = {"raid1": disks_total - 1, "raid4": 1, "raid5": 1, "raid6": 2, "raid10": 1}.get(md.get("level"))
            if not (missing or failed):
                risk = "."
            elif spares is not None and missing + failed >= spares:
                risk = "; one more disk failure loses its data."
            else:
                risk = "; it has less redundancy than designed."
            add("critical", "hardware", server, f"{server} RAID {array} is degraded",
                f"{array} ({md.get('level')}) {what}{risk}{progress}",
                "Check cat /proc/mdstat and mdadm --detail /dev/" + array + "; test the missing disk "
                "(smartctl -a) and replace it, then add the new one with mdadm --add (for Intel RST "
                "arrays, add it to the container).",
                array=array, degraded=missing, failed=failed)
        elif action in ("resync", "recover", "reshape"):
            add("info", "hardware", server, f"{server} RAID {array} is rebuilding",
                f"{array} ({md.get('level')}) is running a {action}.{progress} Disk I/O is slower until it ends.",
                "No action needed unless it stalls; watch cat /proc/mdstat.",
                array=array, sync_action=action)

    for d in disks:
        state = d.get("state")
        if state and state not in DISK_OK_STATES:
            add("critical", "hardware", server, f"{server} disk {d['device']} is {state}",
                f"The kernel marked {d['device']} ({d.get('model') or 'unknown model'}) {state}; "
                "I/O to it fails.",
                "Check dmesg for the reset/timeout messages and the disk's SMART status; "
                "replace the disk or reseat its cable.",
                device=d["device"], state=state)

    for fs in fs_errors:
        count = int(_num(fs.get("errors_count")))
        if count:
            last = fs.get("last_error_at")
            add("warning", "hardware", server, f"{server} filesystem {fs.get('name') or fs['device']} has recorded errors",
                f"ext4 has logged {count} error{'s' if count > 1 else ''} on {fs['device']}"
                + (f", most recently {last:%Y-%m-%d %H:%M}." if isinstance(last, datetime) else "."),
                "Check dmesg for EXT4-fs errors and run e2fsck on the unmounted filesystem at the next "
                "maintenance window.",
                device=fs["device"], errors_count=count)

    uncorrected = _num(s.get("ecc_uncorrected"))
    corrected_new = _num(s.get("ecc_corrected_delta"))
    if uncorrected > 0:
        add("critical", "hardware", server, f"{server} has uncorrectable memory errors",
            f"{uncorrected:.0f} uncorrectable ECC error{'s' if uncorrected > 1 else ''} since boot; "
            "processes may have crashed or computed wrong results.",
            "Find the failing DIMM (edac-util -v or the BMC event log) and replace it.",
            ecc_uncorrected=uncorrected)
    elif corrected_new > 0:
        add("warning", "hardware", server, f"{server} memory is reporting corrected errors",
            f"{corrected_new:.0f} new corrected ECC error{'s' if corrected_new > 1 else ''} since the "
            f"previous run ({_num(s.get('ecc_corrected')):.0f} since boot). A DIMM that keeps "
            "correcting errors often fails later.",
            "Identify the DIMM (edac-util -v or the BMC event log) and plan a replacement.",
            ecc_corrected_delta=corrected_new)

    throttled = _num(s.get("cpu_throttle_delta"))
    if throttled > 0:
        add("info", "hardware", server, f"{server} CPUs are being thermally throttled",
            f"{throttled:.0f} throttle events since the previous run (counted per logical CPU); "
            "jobs run slower while it lasts.",
            "Check fans, airflow and dust; compare with the temperatures in Server Details.",
            cpu_throttle_delta=throttled)

    for t in temps:
        temp, limit = t.get("temp_c"), t.get("limit_c")
        if temp is None or not limit:
            continue
        temp, limit = _num(temp), _num(limit)
        if temp >= limit - TEMP_MARGIN_C:
            label = " ".join(x for x in (t.get("chip"), t.get("sensor")) if x) or t["sensor_id"]
            add("critical" if temp >= limit else "warning", "hardware", server,
                f"{server} {label} is at {temp:.0f} °C",
                f"Limit {limit:.0f} °C; hardware throttles or shuts down near it.",
                "Check fans, airflow and the room temperature.",
                sensor=label, temp_c=temp, limit_c=limit)


def _smart_findings(d: Dict[str, Any]) -> List[tuple]:
    """(severity, headline, detail, action) for each problem on one disk, worst first."""
    found = []
    replace = ("Back up its data and replace the disk" + (f" (serial {d['serial']})" if d.get("serial") else "")
               + "; if it belongs to a RAID array, do not add it back.")
    status = int(_num(d.get("exit_status")))
    if d.get("health") == "failed" or status & 8:
        found.append(("critical", "is failing", "SMART reports the disk as failing", replace))
    if status & 16:
        found.append(("critical", "is failing", "a pre-failure attribute has reached its threshold", replace))
    for key, text in (("pending", "sectors cannot be read (pending)"),
                      ("offline_uncorrectable", "sectors are uncorrectable"),
                      ("media_errors", "media errors")):
        n = _num(d.get(key))
        if n > 0:
            found.append(("critical", "is failing", f"{n:.0f} {text}", replace))
    spare, threshold = d.get("available_spare"), d.get("spare_threshold")
    if spare is not None and threshold and _num(spare) < _num(threshold):
        found.append(("critical", "is out of spare blocks",
                      f"spare blocks at {_num(spare):.0f}% (threshold {_num(threshold):.0f}%)", replace))

    for key, text in SMART_GROWTH_COUNTERS.items():
        before, now = d.get(f"{key}_before"), d.get(key)
        if before is not None and now is not None and _num(now) > _num(before):
            action = ("Reseat or replace the SATA/SAS cable and check the port."
                      if key == "crc_errors" else "Plan a replacement; check it again in a few days.")
            found.append(("warning", "is degrading", f"{_num(now) - _num(before):.0f} new {text} in the last 7 days",
                          action))
    for key, text in (("reallocated", "sectors already reallocated"),
                      ("reported_uncorrect", "errors the disk could not correct")):
        n = _num(d.get(key))
        if n > 0:
            found.append(("warning", "shows wear", f"{n:.0f} {text}",
                          "Plan a replacement and keep a current backup of its data."))
    if status & 128:
        found.append(("warning", "failed a self-test", "its self-test log records a failure",
                      "Run smartctl -a on it to see the failed test and plan a replacement."))

    used = d.get("percentage_used")
    if used is not None and _num(used) >= DISK_WEAR_WARNING:
        found.append(("critical" if _num(used) >= 100 else "warning", "is worn out" if _num(used) >= 100 else "is wearing out",
                      f"{_num(used):.0f}% of its rated write endurance used",
                      "Plan a replacement; move write-heavy scratch data off it."))
    temp = d.get("temperature_c")
    if temp is not None:
        flash = d.get("protocol") == "nvme" or d.get("rotation_rpm") == 0
        warn, crit = (SSD_TEMP_WARNING, SSD_TEMP_CRITICAL) if flash else (HDD_TEMP_WARNING, HDD_TEMP_CRITICAL)
        if _num(temp) >= warn:
            found.append(("critical" if _num(temp) >= crit else "warning", "is running hot",
                          f"temperature {_num(temp):.0f} °C (limit {warn} °C)",
                          "Check the case fans and airflow around the drive bays."))
    found.sort(key=lambda f: SEVERITY_ORDER[f[0]])
    return found


def _disk_health_items(add, server: str, s: Dict[str, Any], disks: List[Dict[str, Any]]) -> None:
    """One item per disk with SMART problems, and one if the SMART cache went stale."""
    age = s.get("smart_cache_age_seconds")
    if age is not None and _num(age) > SMART_CACHE_STALE_SECONDS:
        add("warning", "hardware", server, f"{server} disk health data is {_num(age) / 3600:.0f} h old",
            "The hourly disk-health job has stopped updating, so SMART problems would go unnoticed.",
            "Check /etc/cron.d/disk-health and run /usr/local/sbin/disk-health by hand as root.",
            smart_cache_age_seconds=_num(age))
    for d in disks:
        findings = _smart_findings(d)
        if not findings:
            continue
        severity, headline, _, action = findings[0]
        hours = d.get("power_on_hours")
        about = ", ".join(x for x in (
            d.get("model"),
            f"{_num(hours) / 8766:.1f} years powered on" if hours is not None else None) if x)
        add(severity, "hardware", server, f"{server} disk {d['device']} {headline}",
            (f"{about}: " if about else "") + "; ".join(f[2] for f in findings) + ".",
            action, device=d["device"], serial=d.get("serial"), problems=[f[2] for f in findings])


def _time_sync_problem(s: Dict[str, Any]) -> Optional[tuple]:
    """(title, detail, action) when time sync is off or not synchronised, else None."""
    daemon = s.get("time_sync")
    if daemon == "none":
        return ("has no time synchronisation running",
                "Neither chronyd nor ntpd answered, so the clock drifts freely.",
                "Enable time sync: systemctl enable --now chronyd (RHEL 7+), or chkconfig ntpd on && "
                "service ntpd start (RHEL 6).")
    if daemon and s.get("time_synced") is False:
        tool = "chronyc sources -v" if daemon == "chrony" else "ntpq -pn"
        return ("clock is not synchronised",
                f"{'chronyd' if daemon == 'chrony' else 'ntpd'} is running but has no usable time server.",
                f"Check the configured servers are reachable ({tool}); UDP port 123 must be open to them.")
    return None


def _memory_event_items(add, server: str, s: Dict[str, Any], now: datetime) -> None:
    """OOM kills, and file handles running out."""
    last = s.get("oom_last_at")
    new_kills = s.get("oom_kills_delta")
    hours = (now - last).total_seconds() / 3600 if isinstance(last, datetime) else None
    if hours is not None and -1 <= hours <= OOM_RECENT_HOURS:
        who = s.get("oom_last_user")
        victim = (s.get("oom_last_process") or "a process") + (f" ({who})" if who else "")
        ago = "less than an hour ago" if hours < 1 else f"{hours:.0f} h ago"
        more = f" {_num(new_kills):.0f} processes were killed since the previous collection." if _num(new_kills) > 1 else ""
        add("warning", "memory", server, f"{server} ran out of memory and killed {victim}",
            f"The kernel ended {victim} {ago} to free memory; whatever it was computing is lost.{more}",
            (f"Tell {who} the job needs more memory than was free: " if who else "Find the job's owner: ")
            + "restart it on a server with more free memory (Fleet), or limit its memory. "
            "Details: dmesg -T | grep -i -B5 'killed process'.",
            process=s.get("oom_last_process"), user=who, hours_ago=round(hours, 1))
    elif _num(new_kills) > 0:
        add("warning", "memory", server,
            f"{server} killed {_num(new_kills):.0f} process{'es' if _num(new_kills) > 1 else ''} for lack of memory",
            "The kernel's out-of-memory killer ended them since the previous collection; their work is lost.",
            "Find them in the kernel log (dmesg -T | grep -i 'killed process') and tell their owners.",
            oom_kills=_num(new_kills))

    used, limit = s.get("file_handles_used"), s.get("file_handles_max")
    if used is not None and limit:
        pct = _num(used) / _num(limit) * 100
        if pct >= FILE_HANDLES_WARNING:
            add("critical" if pct >= FILE_HANDLES_CRITICAL else "warning", "processes", server,
                f"{server} is running out of open files",
                f"{_num(used):,.0f} of {_num(limit):,.0f} system-wide file handles in use ({pct:.0f}%); "
                "programs fail with 'Too many open files' when it runs out.",
                "Find the process holding the most (ls /proc/*/fd | wc -l per PID, or lsof | awk "
                "'{print $2}' | sort | uniq -c | sort -n | tail) and raise fs.file-max if the load is legitimate.",
                file_handles_percent=round(pct, 1))


def _link_items(add, server: str, nic: Dict[str, Any]) -> None:
    """Bond members down, link flaps, slow or half-duplex links."""
    iface = nic["interface"]
    up = nic.get("operstate") == "up"
    master = nic.get("master")
    if master and (not up or (nic.get("mii_status") or "up") != "up"):
        add("warning", "network", server, f"{server} {master} member {iface} is down",
            f"{iface} in {master} has no link, so the bond runs without redundancy.",
            f"Check the cable and switch port of {iface}; cat /proc/net/bonding/{master} shows the member state.",
            interface=iface, master=master)
        return
    failures = nic.get("link_failures_delta")
    flaps = nic.get("carrier_changes_delta")
    if _num(failures) > 0 or (up and _num(flaps) >= 2):
        count = int(_num(failures)) if _num(failures) > 0 else int(_num(flaps) // 2)
        add("warning", "network", server, f"{server} {iface} link is dropping",
            f"The link went down and came back {count} time{'s' if count != 1 else ''} since the previous "
            "collection; connections and NFS stall each time.",
            "Reseat or replace the cable and check the switch port's error log (ethtool -S for NIC counters).",
            interface=iface, link_drops=count)
    if not up:
        return
    speed = nic.get("speed_mbps")
    if speed and _num(speed) < LINK_SPEED_EXPECTED_MBPS:
        add("warning", "network", server, f"{server} {iface} is linked at {_num(speed):.0f} Mb/s",
            f"The link negotiated {_num(speed):.0f} Mb/s instead of 1 Gb/s or more, so copies and NFS are "
            "at least ten times slower.",
            "Usually a damaged cable or a pair not connected: replace the cable (Cat 5e or better) and check "
            "the switch port; ethtool " + iface + " shows what was negotiated.",
            interface=iface, speed_mbps=_num(speed))
    elif nic.get("duplex") == "half":
        add("warning", "network", server, f"{server} {iface} runs at half duplex",
            "Half duplex causes collisions and slow transfers on modern switches.",
            "Set both ends to auto-negotiation (ethtool -s " + iface + " autoneg on) and check the switch port.",
            interface=iface, duplex="half")


def _nfs_findings(entry: Dict[str, Any], server: str, m: Dict[str, Any]) -> None:
    """Record one server's view of an NFS export: slow calls, retransmits, timeouts."""
    slow = [f"{label} {_num(m[key]):.0f} ms" for key, label, limit in (
        ("read_ms", "reads", NFS_SLOW_DATA_MS), ("write_ms", "writes", NFS_SLOW_DATA_MS),
        ("getattr_ms", "file lookups", NFS_SLOW_META_MS)) if m.get(key) is not None and _num(m[key]) >= limit]
    if slow:
        entry["slow"][server] = slow
    if _num(m.get("timeouts_delta")) > 0:
        entry["timeouts"][server] = int(_num(m["timeouts_delta"]))
    retrans, ops = _num(m.get("retrans_delta")), _num(m.get("ops_delta"))
    if retrans >= NFS_RETRANS_MIN and ops and retrans / ops >= NFS_RETRANS_RATIO:
        entry["retrans"][server] = (int(retrans), retrans / ops * 100)


def _nfs_items(add, source: str, e: Dict[str, Any]) -> None:
    """One item per problem per NFS export, naming the servers that see it: on every
    server that mounts it the NFS server is the suspect, on some only their client side."""
    servers = sorted(set(e["servers"]))
    mount = e["mount_point"]

    def where(affected):
        affected = sorted(affected)
        if len(servers) > 1 and affected == servers:
            return affected[0], f"on every server that mounts it ({', '.join(affected)})", True
        return affected[0], f"on {', '.join(affected)}" + (
            f" (fine on {', '.join(s for s in servers if s not in affected)})" if len(servers) > 1 else ""), False

    if e["timeouts"]:
        first, text, everywhere = where(e["timeouts"])
        total = sum(e["timeouts"].values())
        add("warning", "nfs", first, f"NFS {mount} stopped answering",
            f"{source} did not answer {total} time{'s' if total != 1 else ''} for long enough to time out {text}, "
            "since the previous collection; programs touching it froze meanwhile.",
            "Check the NFS server's load and the network path to it." if everywhere else
            "Check the network between these servers and the NFS server (dmesg | grep -i nfs).",
            mount_point=mount, timeouts=e["timeouts"])
    if e["slow"]:
        first, text, everywhere = where(e["slow"])
        detail = "; ".join(f"{srv}: {', '.join(v)}" for srv, v in sorted(e["slow"].items()))
        add("warning", "nfs", first, f"NFS {mount} is slow",
            f"Average wait per call {text}: {detail}. Builds, simulations and ls on it crawl.",
            "Ask the storage administrator to check the NFS server's disks and load." if everywhere else
            "Look for heavy NFS users on the slow servers (the Disks and Users tabs), or a congested "
            "network path; nfsiostat 5 shows it live.",
            mount_point=mount, servers=sorted(e["slow"]))
    if e["retrans"]:
        first, text, _ = where(e["retrans"])
        detail = ", ".join(f"{srv} {n} ({pct:.1f}%)" for srv, (n, pct) in sorted(e["retrans"].items()))
        add("warning", "nfs", first, f"NFS {mount} calls are being resent",
            f"Calls to {source} needed retransmitting {text}: {detail}. Replies are lost or late.",
            "Check for packet loss on the path to the NFS server (network errors, a busy switch port).",
            mount_point=mount, retransmits=e["retrans"])


VENDOR_NAMES = {"10de": "NVIDIA", "1002": "AMD", "8086": "Intel", "1a03": "ASPEED", "102b": "Matrox"}
# Newest CUDA each legacy driver branch supports, for drivers older than 410 whose
# nvidia-smi does not print it (CUDA toolkit release notes, table 3)
CUDA_BY_DRIVER = [(410, "10.0"), (396, "9.2"), (390, "9.1"), (384, "9.0"), (375, "8.0"),
                  (367, "8.0"), (352, "7.5"), (346, "7.0"), (340, "6.5")]


def gpu_display_name(g: Dict[str, Any]) -> tuple:
    """(full name, short name): 'Oland GL [FirePro W2100]' -> ('AMD FirePro W2100',
    'FirePro W2100'); 'Quadro P2000' -> ('NVIDIA Quadro P2000', 'Quadro P2000')."""
    vendor = VENDOR_NAMES.get((g.get("vendor_id") or "").lower(), "")
    name = (g.get("name") or "").strip()
    bracket = re.search(r"\[([^\]]+)\]", name)
    if bracket:
        name = bracket.group(1)
    if not name:
        return (f"{vendor or 'Unknown'} GPU (device {g.get('device_id') or '?'})", f"{vendor or ''} GPU".strip())
    short = re.sub(rf"^{vendor}\s+", "", name, flags=re.IGNORECASE) if vendor else name
    return (f"{vendor} {short}".strip(), short)


def _cuda_for_driver(version: Optional[str]) -> Optional[str]:
    try:
        branch = int(str(version).split(".")[0])
    except (TypeError, ValueError):
        return None
    return next((cuda for minimum, cuda in CUDA_BY_DRIVER if branch >= minimum), None)


def gpu_summary(g: Dict[str, Any], s: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """What one GPU is and whether CUDA jobs can use it, ready to display.

    status: cuda (NVIDIA on the nvidia driver, figures available), cuda_unmonitored
    (nvidia driver but no nvidia-smi), not_responding (nvidia-smi failed: lost GPU),
    no_driver / nouveau / other_driver (an NVIDIA card CUDA cannot reach), display
    (AMD, Intel or other graphics: no CUDA)."""
    s = s or {}
    vendor_id = (g.get("vendor_id") or "").lower()
    driver = g.get("driver")
    name, short = gpu_display_name(g)
    cuda_version = s.get("gpu_cuda_version") or _cuda_for_driver(s.get("gpu_driver_version"))
    nvidia = vendor_id == "10de"
    if nvidia and driver == "nvidia":
        state = g.get("smi_state")
        status = {"ok": "cuda", "missing": "cuda_unmonitored"}.get(state, "not_responding")
        cap = g.get("compute_cap")
        if status == "not_responding":
            verdict = "Not responding: nvidia-smi cannot read it"
        else:
            verdict = " · ".join(x for x in (f"CUDA {cuda_version}" if cuda_version else "CUDA",
                                             f"compute {cap}" if cap else None,
                                             None if status == "cuda" else "no nvidia-smi") if x)
    elif nvidia:
        status = {None: "no_driver", "": "no_driver", "nouveau": "nouveau"}.get(driver, "other_driver")
        verdict = {"no_driver": "No CUDA: NVIDIA driver not installed",
                   "nouveau": "No CUDA: runs on the open-source nouveau driver"}.get(
                       status, f"No CUDA: assigned to the {driver} driver")
    else:
        status = "display"
        kind = "Integrated graphics" if vendor_id == "8086" else "Graphics only"
        verdict = f"{kind} · no CUDA" + (f" ({driver} driver)" if driver else "")
    total = g.get("memory_total_mb")
    used = g.get("memory_used_mb")
    return {
        "slot": g.get("slot"),
        "vendor": VENDOR_NAMES.get(vendor_id),
        "name": name,
        "short_name": short,
        "driver": driver,
        "status": status,
        "cuda": status in ("cuda", "cuda_unmonitored"),
        "verdict": verdict,
        "cuda_version": cuda_version if nvidia and driver == "nvidia" else None,
        "compute_cap": g.get("compute_cap"),
        "memory_total_gb": round(_num(total) / 1024, 1) if total else None,
        "memory_free_gb": round((_num(total) - _num(used)) / 1024, 1) if total and used is not None else None,
        "util_percent": g.get("util_percent"),
        "temperature_c": g.get("temperature_c"),
    }


def _gpu_items(add, server: str, s: Dict[str, Any], gpus: List[Dict[str, Any]]) -> None:
    """Lost GPUs, NVIDIA cards CUDA cannot use, heat, memory errors and memory held by idle jobs."""
    for g in gpus:
        info = gpu_summary(g, s)
        name = info["name"]
        if info["status"] == "not_responding":
            add("critical", "gpu", server, f"{server} GPU {name} is not responding",
                f"The NVIDIA driver is loaded but nvidia-smi cannot read the GPU at {g.get('slot')}; "
                "CUDA jobs on it fail or hang.",
                "Look for Xid or 'fallen off the bus' messages (dmesg | grep -i -E 'xid|nvrm'). A lost GPU "
                "needs a reboot; if it keeps happening, reseat it and check its power cables.",
                slot=g.get("slot"))
            continue
        if info["status"] in ("no_driver", "nouveau", "other_driver"):
            add("info", "gpu", server, f"{server} has an NVIDIA GPU that CUDA cannot use",
                f"{name}: {info['verdict'][len('No CUDA: '):] if info['verdict'].startswith('No CUDA: ') else info['verdict']}. "
                "GPU jobs cannot run on this server until the NVIDIA driver drives it.",
                "Install the NVIDIA driver for this card (dnf install nvidia-driver from NVIDIA's CUDA "
                "repository, or the .run installer for older cards), then check it with nvidia-smi.",
                slot=g.get("slot"), driver=g.get("driver"))
            continue
        temp = g.get("temperature_c")
        if temp is not None and _num(temp) >= GPU_TEMP_WARNING:
            add("critical" if _num(temp) >= GPU_TEMP_CRITICAL else "warning", "gpu", server,
                f"{server} GPU {name} is at {_num(temp):.0f} °C",
                "The GPU slows itself down near this temperature, so jobs on it run slower.",
                "Check the GPU fans and the case airflow; clean dust filters.",
                slot=g.get("slot"), temperature_c=_num(temp))
        if _num(g.get("ecc_uncorrected")) > 0:
            add("critical", "gpu", server, f"{server} GPU {name} has uncorrectable memory errors",
                f"{_num(g['ecc_uncorrected']):.0f} uncorrectable ECC errors since the driver loaded; jobs "
                "may have crashed or computed wrong results.",
                "Drain the GPU, reset it (nvidia-smi -r -i <index>) or reboot; replace it if errors return.",
                slot=g.get("slot"))
        total, used = g.get("memory_total_mb"), g.get("memory_used_mb")
        procs = g.get("processes") or []
        if (total and used is not None and procs and g.get("util_percent") is not None
                and _num(g["util_percent"]) <= GPU_IDLE_UTIL and _num(used) / _num(total) * 100 >= GPU_HELD_MEMORY):
            holders = {}
            for p in procs:
                holders[p.get("username") or "unknown"] = holders.get(p.get("username") or "unknown", 0) + _num(p.get("used_memory_mb"))
            who = ", ".join(f"{u} ({mb / 1024:.1f} GB)" for u, mb in sorted(holders.items(), key=lambda x: -x[1]))
            add("info", "gpu", server, f"{server} GPU {name} memory is held by idle jobs",
                f"{who} hold{'s' if len(holders) == 1 else ''} {_num(used) / _num(total) * 100:.0f}% of its memory "
                f"while it is {_num(g['util_percent']):.0f}% busy; other GPU jobs may not fit.",
                "Ask them to end idle GPU sessions (notebook kernels, paused or debugged runs) that keep memory.",
                slot=g.get("slot"), holders=sorted(holders))


def _mount_action(mount: str, users: List[Dict[str, Any]], shared: bool) -> str:
    if shared:
        return "Ask the storage administrator to extend the export, or archive old project data."
    if mount == "/boot":
        return "Remove old kernels (dnf remove --oldinstallonly, or package-cleanup --oldkernels on RHEL 7)."
    if mount.startswith(("/home", "/eda_work")):
        names = _names(users, "disk", " GB")
        if names:
            return f"Ask the largest users to archive or clean up: {names}."
    if mount == "/":
        return "Check /var, /tmp and /opt for large files (du -xh / --max-depth=2 | sort -h)."
    return f"Find the largest directories (du -xh {mount} --max-depth=2 | sort -h) and archive or clean up."


ISA_NAMES = {1: "x86-64", 2: "x86-64-v2", 3: "x86-64-v3", 4: "x86-64-v4"}
# Share of the placement score from the CPU clock (per-core speed); cores and RAM split the rest
CLOCK_WEIGHT = 0.2


def short_cpu_model(model: Optional[str]) -> Optional[str]:
    """'Intel(R) Xeon(R) CPU E5-2660 v2 @ 2.20GHz' -> 'Intel Xeon E5-2660 v2'."""
    if not model:
        return None
    m = re.sub(r"\((R|TM|tm|r)\)", "", model)
    m = re.sub(r"\s*@.*$|\b(CPU|Processor)\b|\b\d+-Core\b", "", m)
    return re.sub(r"\s+", " ", m).strip() or model


def memory_ecc(s: Dict[str, Any]) -> Optional[str]:
    """'yes', 'no' or None (unknown). A registered EDAC memory controller or an ECC
    memory array in the firmware tables means yes; an array without error correction
    means no. A VM cannot tell: its memory is the host's."""
    if s.get("virtual_machine"):
        return None
    if s.get("edac_loaded"):
        return "yes"
    ecc = (s.get("mem_ecc") or "").lower()
    if "ecc" in ecc or ecc == "crc":
        return "yes"
    return "no" if ecc == "none" else None


def _ghz(mhz: Any) -> Optional[float]:
    return round(float(mhz) / 1000, 2) if mhz else None


def hardware_profile(s: Dict[str, Any]) -> Dict[str, Any]:
    """CPU, memory and software facts from server_inventory, ready to display."""
    isa = int(s["isa_level"]) if s.get("isa_level") else None
    l3 = s.get("l3_cache_kb")
    gpus = sorted((gpu_summary(g, s) for g in s.get("gpus") or []),
                  key=lambda g: (not g["cuda"], g["vendor"] != "NVIDIA", g["slot"] or ""))
    return {
        "cpu_model": short_cpu_model(s.get("cpu_model")),
        "cpu_model_full": s.get("cpu_model"),
        "cpu_vendor": s.get("cpu_vendor"),
        "cpu_base_ghz": _ghz(s.get("cpu_base_mhz")),
        "cpu_max_ghz": _ghz(s.get("cpu_max_mhz")),
        "l3_cache_mb": round(l3 / 1024, 1) if l3 else None,
        "isa_level": isa,
        "isa_name": ISA_NAMES.get(isa),
        "cpu_extensions": [e for e in (s.get("cpu_extensions") or "").split(",") if e],
        "virtual_machine": s.get("virtual_machine"),
        "physical_cpus": s.get("physical_cpus"),
        "mem_type": s.get("mem_type"),
        "mem_speed_mts": s.get("mem_speed_mts"),
        "mem_rated_mts": s.get("mem_rated_mts"),
        "dimms_populated": s.get("dimms_populated"),
        "dimm_slots": s.get("dimm_slots"),
        "ecc": memory_ecc(s),
        "kernel_release": s.get("kernel_release"),
        "glibc_version": s.get("glibc_version"),
        "nofile_soft": s.get("nofile_soft"),
        "nofile_hard": s.get("nofile_hard"),
        "nproc_soft": s.get("nproc_soft"),
        # Every display / compute device (gpu_summary), NVIDIA compute GPUs first
        "gpus": gpus,
        "cuda_gpus": sum(1 for g in gpus if g["cuda"]),
        "gpu_driver_version": s.get("gpu_driver_version"),
    }


def _unmet(hw: Dict[str, Any], free_ram: Optional[float], req: Dict[str, Any]) -> List[str]:
    """Why a server does not meet the job's requirements (empty = it does)."""
    unmet = []
    need_isa = req.get("min_isa_level")
    if need_isa:
        if hw["isa_level"] is None:
            unmet.append("instruction set unknown")
        elif hw["isa_level"] < need_isa:
            unmet.append(f"{hw['isa_name']}, needs {ISA_NAMES[need_isa]}")
    if req.get("ecc") and hw["ecc"] != "yes":
        unmet.append("no ECC memory" if hw["ecc"] == "no" else "ECC unknown")
    if req.get("gpu") and not hw.get("cuda_gpus"):
        nvidia = [g for g in hw.get("gpus", []) if g["vendor"] == "NVIDIA"]
        unmet.append("NVIDIA GPU without a working driver" if nvidia else "no CUDA GPU")
    need_ram = req.get("min_free_ram_gb")
    if need_ram and (free_ram is None or free_ram < need_ram):
        unmet.append(f"{free_ram or 0:.0f} GB free, needs {need_ram:g} GB")
    return unmet


def rank_placement(servers: List[Dict[str, Any]], now: datetime,
                   requirements: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """
    Rank servers by spare capacity for a new job.

    Free cores use the 5-minute load average rather than cpu_usage_percent,
    which is a short instantaneous sample and too noisy for placement. The score
    (0-100) weighs free cores and free RAM equally, relative to the server with
    the most of each, plus CLOCK_WEIGHT for the CPU clock relative to the fastest:
    EDA steps such as synthesis, timing and simulation are largely single-threaded.
    The base clock is used because every server reports it the same way (turbo
    clocks are missing with older cpufreq drivers); a server without it gets the average.

    requirements (all optional): min_isa_level (1-4), ecc (True = ECC memory
    required), gpu (True = an NVIDIA GPU CUDA can use), min_free_ram_gb. Servers that miss one are listed after those that
    meet them, with the reasons in `unmet`, and never get a score or a star.
    """
    req = requirements or {}
    ranked = []
    for s in servers:
        age = minutes_since(s.get("timestamp"), now)
        vcpus = _num(s.get("virtual_cpus"))
        load = _num(s.get("cpu_load_5min"))
        ram_total = parse_size_gb(s.get("ram_total"))
        ram_used = parse_size_gb(s.get("ram_used"))
        free_cores = max(0.0, vcpus - load)
        free_ram = max(0.0, ram_total - ram_used) if ram_total is not None and ram_used is not None else None
        available = age is not None and age <= STALE_AFTER_MINUTES and _num(s.get("disk_percentage")) < 98
        hw = hardware_profile(s)
        unmet = _unmet(hw, free_ram, req)

        ranked.append({
            "server_name": s["server_name"],
            "available": available,
            "eligible": available and not unmet,
            "unmet": unmet,
            "score": 0,
            "free_cores": round(free_cores, 1),
            "virtual_cpus": int(vcpus),
            "load_5min": round(load, 2),
            "free_ram_gb": round(free_ram, 1) if free_ram is not None else None,
            "ram_total_gb": round(ram_total, 1) if ram_total is not None else None,
            "sessions": int(_num(s.get("logged_users"))),
            "disk_percentage": int(_num(s.get("disk_percentage"))),
            "clock_ghz": hw["cpu_base_ghz"] or hw["cpu_max_ghz"],
            "gpu_free_gb": (round(sum(g["memory_free_gb"] or 0 for g in hw["gpus"] if g["cuda"]), 1)
                            if hw["cuda_gpus"] else None),
            "hardware": hw,
        })

    # Score absolute headroom against the roomiest eligible server, so a large
    # host with lots of spare capacity outranks a small idle one.
    candidates = [r for r in ranked if r["eligible"]]
    max_cores = max((r["free_cores"] for r in candidates), default=0) or 1
    max_ram = max((r["free_ram_gb"] or 0 for r in candidates), default=0) or 1
    clocks = [r["clock_ghz"] for r in candidates if r["clock_ghz"]]
    clock_weight = CLOCK_WEIGHT if clocks else 0.0
    max_clock = max(clocks, default=1)
    mean_clock = sum(clocks) / len(clocks) if clocks else 0
    share = (1 - clock_weight) / 2
    for r in candidates:
        r["score"] = round(100 * (share * r["free_cores"] / max_cores + share * (r["free_ram_gb"] or 0) / max_ram
                                  + clock_weight * (r["clock_ghz"] or mean_clock) / max_clock))

    ranked.sort(key=lambda r: (not r["eligible"], not r["available"], -r["score"]))

    if candidates:
        max(candidates, key=lambda r: r["free_cores"])["best_for"] = "cpu"
        best_ram = max(candidates, key=lambda r: r["free_ram_gb"] or 0)
        best_ram["best_for"] = "both" if best_ram.get("best_for") == "cpu" else "memory"
    return ranked


# License snapshots are taken every 5 minutes; four missed queries is stale.
LICENSE_STALE_MINUTES = 20
LICENSE_BUSY_RATIO = 0.8


def format_held(start_at: Optional[datetime], now: datetime) -> Optional[str]:
    """'3 h' / '2 d' since a checkout started, or None if the start is unknown."""
    minutes = minutes_since(start_at, now)
    if minutes is None or minutes < 0:
        return None
    if minutes < 60:
        return f"{minutes:.0f} min"
    if minutes < 48 * 60:
        return f"{minutes / 60:.0f} h"
    return f"{minutes / 1440:.0f} d"


# Days before a license feature expires at which it becomes a warning / critical
LICENSE_EXPIRY_WARNING_DAYS = 30
LICENSE_EXPIRY_CRITICAL_DAYS = 7


def license_validity(rows: List[Dict[str, Any]], today: date) -> Optional[Dict[str, Any]]:
    """
    Whether a vendor's license file is still valid, from `lmstat -i` rows
    (license_expiry: one row per increment). A feature is valid while any of its
    increments is; permanent increments never expire. None when never read.

    state: valid | expiring (a feature ends within LICENSE_EXPIRY_WARNING_DAYS)
           | partly_expired (some features ended) | expired (every feature ended)
    """
    if not rows:
        return None
    latest: Dict[str, date] = {}
    for r in rows:
        until = date.max if r.get("permanent") else r.get("expires")
        if until is not None and (r["feature"] not in latest or until > latest[r["feature"]]):
            latest[r["feature"]] = until
    if not latest:
        return None
    expired = sorted(f for f, d in latest.items() if d < today)
    remaining = sorted(d for d in latest.values() if d >= today)
    next_expiry = remaining[0] if remaining else None
    days_left = (next_expiry - today).days if next_expiry and next_expiry != date.max else None
    soon = [f for f, d in latest.items() if today <= d <= today + timedelta(days=LICENSE_EXPIRY_WARNING_DAYS)]
    if not remaining:
        state = "expired"
    elif expired:
        state = "partly_expired"
    elif days_left is not None and days_left <= LICENSE_EXPIRY_WARNING_DAYS:
        state = "expiring"
    else:
        state = "valid"
    final = max(latest.values())
    return {
        "state": state,
        "features": len(latest),
        "expired": len(expired),
        "expired_examples": expired[:5],
        "next_expiry": next_expiry.isoformat() if next_expiry and next_expiry != date.max else None,
        "next_expiry_features": sum(1 for d in latest.values() if d == next_expiry) if next_expiry else 0,
        "days_left": days_left,
        "expiring_soon": len(soon),
        "valid_until": None if final == date.max else final.isoformat(),
        "permanent": final == date.max,
        "checked_at": max((r["observed_at"] for r in rows if r.get("observed_at")), default=None),
    }


def _license_expiry_items(vendor: str, v: Dict[str, Any]) -> List[Dict[str, Any]]:
    label = vendor.title()
    items = []
    renew = (f"Confirm the {label} renewal with the license administrator and install the new "
             "license file on the license server before then; jobs needing these features will fail after it.")
    if v["expired"]:
        examples = ", ".join(v["expired_examples"]) + (" …" if v["expired"] > len(v["expired_examples"]) else "")
        items.append(("critical" if v["state"] == "expired" else "warning", label,
                      f"{v['expired']} of {v['features']} {label} features have expired",
                      f"Expired: {examples}.",
                      f"Renew them, or remove them from the {label} license file if no longer needed.",
                      {"expired": v["expired"]}))
    if v["days_left"] is not None and v["days_left"] <= LICENSE_EXPIRY_WARNING_DAYS:
        expiry = date.fromisoformat(v["next_expiry"])
        when = f"{expiry.day} {expiry:%b %Y}"
        scope = (f"All {v['features']}" if v["next_expiry_features"] == v["features"]
                 else f"{v['next_expiry_features']} of {v['features']}")
        days = "today" if v["days_left"] == 0 else f"in {v['days_left']} day{'s' if v['days_left'] != 1 else ''}"
        items.append(("critical" if v["days_left"] <= LICENSE_EXPIRY_CRITICAL_DAYS else "warning", label,
                      f"{label} licenses expire {days}",
                      f"{scope} {label} features expire on {when}.",
                      renew, {"days_left": v["days_left"], "features": v["next_expiry_features"]}))
    return items


def build_license_items(
    snapshots: List[Dict[str, Any]],
    features: List[Dict[str, Any]],
    checkouts: List[Dict[str, Any]],
    now: datetime,
    validity: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """
    License issues with a suggested next step.

    snapshots  latest license_snapshots row per vendor ("all" = the whole query failed)
    features   license_features rows with licenses in use
    checkouts  checkouts from the latest successful snapshot per vendor
    validity   license_validity() per vendor (expired or soon-expiring features)
    """
    items: List[Dict[str, Any]] = []

    def add(severity, server, title, detail, action, **metric):
        items.append({"severity": severity, "category": "license", "server": server,
                      "title": title, "detail": detail, "action": action, "metric": metric})

    for snap in snapshots:
        vendor = snap["vendor"]
        label = "Licenses" if vendor == "all" else vendor.title()
        subject = "License usage" if vendor == "all" else f"{label} license usage"
        age = minutes_since(snap.get("timestamp"), now)
        if snap["status"] == "failed":
            add("warning", label, f"{subject} cannot be read",
                f"The last query failed: {snap.get('error') or 'no details'}.",
                "Check that LICENSE_QUERY_SERVER reaches the license server (lmutil lmstat -c <port@host>). "
                "Figures shown are from the last successful query, not zero.",
                minutes_since_report=round(age) if age is not None else None)
        elif age is not None and age > LICENSE_STALE_MINUTES:
            add("warning", label, f"{subject} is out of date",
                f"Last queried {age:.0f} min ago.",
                "Check the licenses job in the DataCollection logs (make logs-DataCollection).",
                minutes_since_report=round(age))
        elif snap["status"] == "partial":
            add("info", label, f"{subject} is incomplete",
                snap.get("error") or "Some features reported errors.",
                "Ask the license administrator why lmstat reports these errors; "
                "usage for the affected features is unknown, not zero.")

    for vendor, v in (validity or {}).items():
        if v:
            for severity, server, title, detail, action, metric in _license_expiry_items(vendor, v):
                add(severity, server, title, detail, action, **metric)

    holders: Dict[tuple, List[Dict[str, Any]]] = {}
    for c in checkouts:
        holders.setdefault((c["vendor"], c["feature"]), []).append(c)

    for f in features:
        issued, in_use = _num(f.get("issued")), _num(f.get("in_use"))
        if issued <= 0:
            continue
        held = sorted(holders.get((f["vendor"], f["feature"]), []),
                      key=lambda c: c.get("start_at") or now)
        who = ", ".join(
            f"{c['username']}" + (f" on {c['server_name'] or c['client_host']}" if (c.get('server_name') or c.get('client_host')) else "")
            + (f" ({format_held(c.get('start_at'), now)})" if format_held(c.get("start_at"), now) else "")
            for c in held[:4])
        vendor = f["vendor"].title()
        if in_use >= issued:
            add("warning", vendor, f"All {issued:.0f} {f['feature']} licenses are in use",
                f"Held by {who}." if who else "No checkout details reported.",
                "New jobs needing this feature will wait or fail. Ask holders who are no longer "
                "using the tool to exit it" + (f" — longest held: {held[0]['username']}." if held else "."),
                feature=f["feature"], in_use=in_use, issued=issued)
        elif in_use / issued >= LICENSE_BUSY_RATIO:
            add("info", vendor, f"{f['feature']}: {in_use:.0f} of {issued:.0f} licenses in use",
                f"Held by {who}." if who else "",
                "No action yet; expect waits if more users start this tool.",
                feature=f["feature"], in_use=in_use, issued=issued)

    items.sort(key=lambda i: (SEVERITY_ORDER[i["severity"]], i["server"]))
    return items
