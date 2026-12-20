"""Parsers for the collector scripts' machine output (host metrics format 3,
per-user format 3; per-user format 2 is still read).

Empty fields mean "not measured" and become None, never 0, so the database and
dashboard can tell a missing reading from a genuine zero.
"""
from datetime import datetime
from typing import Dict, List, Optional

FORMAT_VERSION = "3"       # TopUsers.sh: format 3 appends the per-user cgroup columns
TOP_USERS_FORMATS = ("2", "3")
HOST_FORMAT_VERSION = "3"  # mini_monitering.sh: fs= gained state and read_only, run metadata keys
# New record types and keys are additive (an older parser ignores them), so they keep format 3;
# columns appended to an existing record are listed in OPTIONAL_TRAILING

# Sentinel for a disk scan that did not run or did not finish: keep the stored value
DISK_NOT_COLLECTED = object()

TOP_USERS_COLUMNS = [
    "uid", "user", "cpu", "mem", "rss_kb", "disk", "process_count", "top_process",
    "last_login", "full_name", "io_read_bytes", "io_write_bytes", "io_read_bps", "io_write_bps",
]
# Format 3: cumulative counters of the user's systemd slice (empty without cgroup
# accounting). cg_id is the slice directory's inode: a new slice restarts the counters.
CGROUP_COLUMNS = ["cg_id", "cg_cpu_usec", "cg_mem_bytes", "cg_io_read", "cg_io_write"]


class ParseError(ValueError):
    pass


def _int(value: str) -> Optional[int]:
    return int(value) if value != "" else None


def _float(value: str) -> Optional[float]:
    return float(value) if value != "" else None


def _str(value: str) -> Optional[str]:
    return value if value != "" else None


def _bool(value: str) -> Optional[bool]:
    if value == "":
        return None
    if value not in ("0", "1"):
        raise ValueError(value)
    return value == "1"


# Printed only with inventory=1 (see mini_monitering.sh --known-boot-id); stored in server_inventory
INVENTORY_TYPES = {
    "architecture": _str,
    "operating_system": _str,
    "physical_cpus": _int,
    # CPU 0's model and clocks (MHz); max is cpufreq's limit (turbo where the driver
    # knows it), base falls back to the model name or, in a VM, the reported clock
    "cpu_vendor": _str,
    "cpu_model": _str,
    "cpu_base_mhz": _int,
    "cpu_max_mhz": _int,
    "l3_cache_kb": _int,
    # x86-64 microarchitecture level 1-4 (x86-64-v2 ...); empty on other architectures
    "isa_level": _int,
    "cpu_extensions": _str,      # comma-separated: avx, avx2, fma, avx512f, avx512_vnni, avx512_bf16, amx_tile
    "virtual_machine": _bool,    # CPU has the hypervisor flag
    "kernel_release": _str,
    "glibc_version": _str,
    # ulimit of the collector's SSH login; -1 = unlimited
    "nofile_soft": _int,
    "nofile_hard": _int,
    "nproc_soft": _int,
    "edac_loaded": _bool,        # an EDAC memory controller driver is registered
    # From the root hardware-info cache (host/hardware-info documents them); all
    # empty when it is not installed
    "mem_type": _str,
    "mem_speed_mts": _int,
    "mem_rated_mts": _int,
    "mem_ecc": _str,
    "mem_ecc_dimms": _bool,
    "dimms_populated": _int,
    "dimm_slots": _int,
    # NVIDIA kernel module version and the newest CUDA it supports (empty without the driver)
    "gpu_driver_version": _str,
    "gpu_cuda_version": _str,
}
INVENTORY_KEYS = tuple(INVENTORY_TYPES)

SERVER_METRIC_TYPES = {
    **INVENTORY_TYPES,
    "virtual_cpus": _int,
    "ram_used": _str,
    "ram_total": _str,
    "ram_percentage": _int,
    "ram_available_mb": _int,
    "swap_used_mb": _int,
    "swap_total_mb": _int,
    "swap_percentage": _int,
    "disk_used": _str,
    "disk_total": _str,
    "disk_percentage": _int,
    "cpu_load_1min": _float,
    "cpu_load_5min": _float,
    "cpu_load_15min": _float,
    "cpu_usage_percent": _float,
    "cpu_iowait_percent": _float,
    "cpu_steal_percent": _float,
    "last_boot": _str,
    "tcp_connections": _int,
    "logged_users": _int,
    "active_vnc_users": _int,
    "active_ssh_users": _int,
    "net_interface": _str,
    "net_rx_bytes": _int,
    "net_tx_bytes": _int,
    "procs_running": _int,
    "procs_blocked": _int,
    "procs_zombie": _int,
    "psi_cpu_some_avg60": _float,
    "psi_memory_some_avg60": _float,
    "psi_memory_full_avg60": _float,
    "psi_io_some_avg60": _float,
    "psi_io_full_avg60": _float,
    # Run metadata: boot_id changes on every boot; collected_at is the server's
    # clock (epoch) at the end of the run, compared with the collector's clock
    "boot_id": _str,
    "uptime_seconds": _int,
    "script_seconds": _int,
    "collected_at": _int,
    # Hardware counters since boot; empty when the kernel has no EDAC driver / throttle files
    "ecc_corrected": _int,
    "ecc_uncorrected": _int,
    "cpu_throttle_events": _int,
    # SMART cache written by the root disk-health job; all empty when it is not installed
    "smart_cache_format": _str,
    "smart_cache_written_at": _int,
    "smart_cache_age_seconds": _int,
    # /proc/vmstat counters since boot; oom_kills is empty before kernel 4.13
    "oom_kills": _int,
    "swap_in_pages": _int,
    "swap_out_pages": _int,
    "major_faults": _int,
    # Most recent OOM kill in the kernel log: epoch, program, owner (empty if unknown)
    "oom_last_at": _int,
    "oom_last_process": _str,
    "oom_last_user": _str,
    "file_handles_used": _int,
    "file_handles_max": _int,
    # Newer kernel installed than running, or glibc / systemd updated since boot
    "reboot_required": _bool,
    "reboot_reason": _str,
    # chrony, ntp or none; offset = this clock minus the reference, ms (+ = ahead)
    "time_sync": _str,
    "time_synced": _bool,
    "time_offset_ms": _float,
}

# Repeated records in the key=value output: key -> (result list name, TSV columns).
# The first column is text, the rest are integer counters (empty = unknown).
RECORD_TYPES = {
    # state: mounted, unresponsive or error (sizes empty unless mounted); read_only 0/1;
    # media: nvme, ssd, hdd, mixed, network, virtual or empty (unknown)
    "fs": ("filesystems", ["mount_point", "fstype", "source", "size_bytes", "used_bytes",
                           "avail_bytes", "inodes_total", "inodes_used", "state", "read_only", "media"]),
    "blk": ("block_devices", ["device", "name", "reads", "sectors_read", "ms_reading", "writes",
                              "sectors_written", "ms_writing", "ms_doing_io"]),
    # Link state after the counters: operstate, speed_mbps (empty when down), duplex,
    # carrier_changes (since boot; not on RHEL 6), the bond/team it belongs to, and a
    # bond member's MII status and link failure count
    "net": ("network", ["interface", "rx_bytes", "tx_bytes", "rx_packets", "tx_packets",
                        "rx_errors", "tx_errors", "rx_dropped", "tx_dropped",
                        "operstate", "speed_mbps", "duplex", "carrier_changes", "master",
                        "mii_status", "link_failures"]),
    # monitored: 1 = requested service, 0 = some other failed systemd unit
    "svc": ("services", ["service", "state", "monitored"]),
    # kind ssh: session = tty or "notty", idle_seconds since terminal input;
    # kind vnc: session = display, viewers = clients connected now, remote_host = their addresses
    "sess": ("sessions", ["kind", "username", "session", "remote_host", "started_epoch",
                          "idle_seconds", "viewers"]),
    # state: mounted, unresponsive or missing
    "mnt": ("mount_checks", ["name", "state", "mount_point", "source", "fstype"]),
    # Software RAID (containers skipped); degraded = missing members, failed = members marked faulty
    "md": ("md_arrays", ["array", "level", "state", "raid_disks", "degraded", "failed",
                         "sync_action", "sync_percent"]),
    # Non-removable SCSI/SATA/NVMe disks; state running (or live for NVMe) is healthy
    "hwdisk": ("disk_states", ["device", "model", "state", "ioerr_count", "iotimeout_count"]),
    # ext4 superblock error count (kept until fsck); times are epochs, 0 = none
    "fserr": ("fs_errors", ["device", "name", "errors_count", "first_error_epoch", "last_error_epoch"]),
    # Hottest sensor per hwmon chip, millidegrees C; limit = the chip's crit (else max) value
    "temp": ("temperatures", ["sensor_id", "chip", "sensor", "temp_mc", "limit_mc"]),
    # One disk from the disk-health cache (host/disk-health documents the columns);
    # health: passed, failed, standby, unsupported or unknown; exit_status: smartctl bitmask
    "smart": ("disk_health", ["device", "protocol", "model", "serial", "capacity_bytes", "rotation_rpm",
                              "exit_status", "health", "temperature_c", "power_on_hours", "power_cycles",
                              "reallocated", "pending", "offline_uncorrectable", "reported_uncorrect",
                              "crc_errors", "media_errors", "percentage_used", "available_spare",
                              "spare_threshold", "data_written_bytes"]),
    # NFS client counters per mount (shared superblocks once); per operation: ops,
    # transmissions (ops + retransmits), major timeouts, bytes, cumulative rtt / execute ms
    "nfs": ("nfs_mounts", ["mount_point", "source",
                           "read_ops", "read_trans", "read_timeouts", "read_bytes", "read_rtt_ms", "read_exec_ms",
                           "write_ops", "write_trans", "write_timeouts", "write_bytes", "write_rtt_ms", "write_exec_ms",
                           "getattr_ops", "getattr_trans", "getattr_timeouts", "getattr_rtt_ms", "getattr_exec_ms"]),
    # Display / compute device (PCI class 03xx). driver: kernel driver bound to it, empty =
    # none. Figures from nvidia-smi (nvidia driver only); smi_state ok, error or missing
    "gpu": ("gpus", ["slot", "vendor_id", "device_id", "name", "driver", "memory_total_mb",
                     "memory_used_mb", "util_percent", "mem_util_percent", "temperature_c", "power_w",
                     "power_limit_w", "fan_percent", "pstate", "compute_mode", "ecc_uncorrected",
                     "compute_cap", "smi_state"]),
    # Compute process on a GPU (nvidia-smi --query-compute-apps); slot matches gpu=
    "gpuproc": ("gpu_processes", ["slot", "pid", "username", "used_memory_mb", "process"]),
}
# Columns besides the first that hold text rather than numbers
TEXT_COLUMNS = {"media", "fstype", "source", "name", "state", "username", "session", "remote_host", "mount_point",
                "level", "sync_action", "model", "chip", "sensor", "protocol", "serial", "health",
                "operstate", "duplex", "master", "mii_status", "vendor_id", "device_id", "driver",
                "pstate", "compute_mode", "compute_cap", "smi_state", "process"}
FLOAT_COLUMNS = {"sync_percent", "power_w", "power_limit_w"}
# Trailing columns a record from an older script may lack (read as empty)
OPTIONAL_TRAILING = {"fs": 1, "net": 7}


def parse_monitoring_data(data: str) -> Dict:
    """Parse `mini_monitering.sh --kv` output into a dict keyed by server_metrics column."""
    raw = {}
    records = {name: [] for name, _ in RECORD_TYPES.values()}
    for line in data.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key in RECORD_TYPES:
            name, columns = RECORD_TYPES[key]
            records[name].append(_parse_record(key, value, columns))
        else:
            raw[key] = value.strip()

    if raw.get("format_version") != HOST_FORMAT_VERSION:
        raise ParseError(
            f"expected format_version={HOST_FORMAT_VERSION}, got {raw.get('format_version')!r}"
        )

    metrics = {}
    for key, convert in SERVER_METRIC_TYPES.items():
        try:
            metrics[key] = convert(raw.get(key, ""))
        except ValueError as e:
            raise ParseError(f"bad value for {key}: {raw.get(key)!r}") from e
    metrics.update(records)
    # Inventory keys (INVENTORY_KEYS) are left out when the collector already has them for this boot
    metrics["inventory"] = raw.get("inventory") == "1"
    return metrics


def _parse_record(key: str, value: str, columns: List[str]) -> Dict:
    fields = value.split("\t")
    missing = len(columns) - len(fields)
    if 0 < missing <= OPTIONAL_TRAILING.get(key, 0):
        fields += [""] * missing
    if len(fields) != len(columns):
        raise ParseError(f"{key}= record: expected {len(columns)} fields, got {len(fields)}")
    record = {}
    for column, field in zip(columns, fields):
        try:
            if column == columns[0] or column in TEXT_COLUMNS:
                record[column] = field
            else:
                record[column] = (_float if column in FLOAT_COLUMNS else _int)(field)
        except ValueError as e:
            raise ParseError(f"{key}= record: bad {column} {field!r}") from e
    if key == "fs":
        record["read_only"] = bool(record["read_only"])
        record["media"] = record["media"] or None
        used, avail, inodes, iused = (record[c] for c in ("used_bytes", "avail_bytes", "inodes_total", "inodes_used"))
        # Same basis as df's Use%: space reserved for root counts as unavailable
        record["use_percent"] = round(used / (used + avail) * 100, 1) if used is not None and avail and used + avail else None
        record["inode_percent"] = round(iused / inodes * 100, 1) if inodes and iused is not None else None
    elif key == "temp":
        record["temp_c"] = record["temp_mc"] / 1000 if record["temp_mc"] is not None else None
        # Drivers report 0 when they know no limit
        record["limit_c"] = record["limit_mc"] / 1000 if record["limit_mc"] else None
    elif key in ("net", "gpu", "gpuproc"):
        for column in ("operstate", "duplex", "master", "mii_status", "name", "driver", "pstate",
                       "compute_mode", "compute_cap", "smi_state", "username", "process"):
            if column in record and column != columns[0]:
                record[column] = record[column] or None
    elif key == "fserr":
        for edge in ("first", "last"):
            epoch = record.pop(f"{edge}_error_epoch")
            record[f"{edge}_error_at"] = datetime.fromtimestamp(epoch) if epoch else None
    return record


def parse_top_users(data: str) -> Dict:
    """Parse `TopUsers.sh --no-headers` output (a #format line, then TSV rows)."""
    lines = data.splitlines()
    version = lines[0].split()[0].partition("=")[2] if lines and lines[0].startswith("#format=") else None
    if version not in TOP_USERS_FORMATS:
        raise ParseError(f"missing #format={FORMAT_VERSION} header")
    columns = TOP_USERS_COLUMNS + (CGROUP_COLUMNS if version == "3" else [])

    top_users: List[Dict] = []
    for number, line in enumerate(lines[1:], start=2):
        if not line.strip():
            continue
        fields = line.split("\t")
        if len(fields) != len(columns):
            raise ParseError(
                f"line {number}: expected {len(columns)} fields, got {len(fields)}"
            )
        row = dict(zip(columns, fields))
        try:
            top_users.append({
                "uid": int(row["uid"]),
                "user": row["user"],
                "cpu": float(row["cpu"]),
                "mem": float(row["mem"]),
                "rss_kb": int(row["rss_kb"]),
                "disk": _parse_disk(row["disk"]),
                "process_count": int(row["process_count"]),
                "top_process": _str(row["top_process"]),
                "last_login": (datetime.strptime(row["last_login"], "%Y-%m-%d %H:%M:%S")
                               if row["last_login"] else None),
                "full_name": _str(row["full_name"]),
                "io_read_bytes": _int(row["io_read_bytes"]),
                "io_write_bytes": _int(row["io_write_bytes"]),
                "io_read_bps": _int(row["io_read_bps"]),
                "io_write_bps": _int(row["io_write_bps"]),
                **{c: _int(row.get(c, "")) for c in CGROUP_COLUMNS},
            })
        except ValueError as e:
            raise ParseError(f"line {number}: {e}") from e
    return {"top_users": top_users}


def _parse_disk(value: str):
    if value == "":
        return DISK_NOT_COLLECTED
    if value == "none":
        return None  # scanned: the account has no directory to measure
    return float(value)
