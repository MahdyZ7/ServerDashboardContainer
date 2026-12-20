"""Rates from cumulative kernel counters stored on consecutive collection runs.

Rates are averages over the interval between two runs (normally 15 minutes).
They are None when there is no usable previous sample: first run, a gap longer
than MAX_GAP_SECONDS, or any counter going backwards (reboot, wrap, driver reset).
"""
from typing import Dict, Optional

MAX_GAP_SECONDS = 2 * 3600
SECTOR_BYTES = 512  # /proc/diskstats always counts 512-byte sectors

DISK_COUNTERS = ["reads", "sectors_read", "ms_reading", "writes", "sectors_written",
                 "ms_writing", "ms_doing_io"]
NETWORK_COUNTERS = ["rx_bytes", "tx_bytes", "rx_packets", "tx_packets",
                    "rx_errors", "tx_errors", "rx_dropped", "tx_dropped"]

DISK_RATE_FIELDS = ["read_bps", "write_bps", "read_iops", "write_iops", "util_percent", "await_ms"]
# Link events since boot; compared on their own, since RHEL 6 has no carrier_changes and
# only bond members have link_failures (a missing one must not hide the traffic rates)
LINK_COUNTERS = ["carrier_changes", "link_failures"]
NETWORK_RATE_FIELDS = ["rx_bps", "tx_bps", "rx_errors_delta", "tx_errors_delta",
                       "rx_dropped_delta", "tx_dropped_delta", "carrier_changes_delta", "link_failures_delta"]

NFS_OPS = {"read": ["ops", "trans", "timeouts", "bytes", "rtt_ms", "exec_ms"],
           "write": ["ops", "trans", "timeouts", "bytes", "rtt_ms", "exec_ms"],
           "getattr": ["ops", "trans", "timeouts", "rtt_ms", "exec_ms"]}
NFS_COUNTERS = [f"{op}_{c}" for op, counters in NFS_OPS.items() for c in counters]
NFS_RATE_FIELDS = ["ops_per_sec", "read_bps", "write_bps", "read_ms", "write_ms", "getattr_ms",
                   "rtt_ms", "retrans_delta", "timeouts_delta", "ops_delta"]
# Fewer calls than this in an interval give no latency: one slow call is not a trend
NFS_MIN_OPS = 10


def counter_deltas(prev: Optional[Dict], cur: Dict, elapsed: Optional[float], counters) -> Optional[Dict]:
    """Per-counter increase since `prev`, or None if the pair cannot be compared."""
    if prev is None or elapsed is None or not 0 < elapsed <= MAX_GAP_SECONDS:
        return None
    deltas = {}
    for c in counters:
        if prev.get(c) is None or cur.get(c) is None or cur[c] < prev[c]:
            return None
        deltas[c] = cur[c] - prev[c]
    return deltas


def disk_rates(prev: Optional[Dict], cur: Dict, elapsed: Optional[float]) -> Dict:
    d = counter_deltas(prev, cur, elapsed, DISK_COUNTERS)
    if d is None:
        return dict.fromkeys(DISK_RATE_FIELDS)
    ios = d["reads"] + d["writes"]
    return {
        "read_bps": round(d["sectors_read"] * SECTOR_BYTES / elapsed),
        "write_bps": round(d["sectors_written"] * SECTOR_BYTES / elapsed),
        "read_iops": round(d["reads"] / elapsed, 2),
        "write_iops": round(d["writes"] / elapsed, 2),
        # Share of wall time with at least one request in flight
        "util_percent": round(min(100.0, d["ms_doing_io"] / (elapsed * 1000) * 100), 1),
        # Average time per request, queueing included
        "await_ms": round((d["ms_reading"] + d["ms_writing"]) / ios, 2) if ios else None,
    }


def network_rates(prev: Optional[Dict], cur: Dict, elapsed: Optional[float]) -> Dict:
    d = counter_deltas(prev, cur, elapsed, NETWORK_COUNTERS)
    if d is None:
        return dict.fromkeys(NETWORK_RATE_FIELDS)
    return {
        "rx_bps": round(d["rx_bytes"] / elapsed),
        "tx_bps": round(d["tx_bytes"] / elapsed),
        "rx_errors_delta": d["rx_errors"],
        "tx_errors_delta": d["tx_errors"],
        "rx_dropped_delta": d["rx_dropped"],
        "tx_dropped_delta": d["tx_dropped"],
        **link_deltas(prev, cur, elapsed),
    }


def link_deltas(prev: Optional[Dict], cur: Dict, elapsed: Optional[float]) -> Dict:
    deltas = {}
    for c in LINK_COUNTERS:
        d = counter_deltas(prev, cur, elapsed, [c])
        deltas[f"{c}_delta"] = d[c] if d else None
    return deltas


def nfs_rates(prev: Optional[Dict], cur: Dict, elapsed: Optional[float]) -> Dict:
    """Throughput, call rate and average latency per NFS mount since the previous run.

    read_ms / write_ms / getattr_ms: average time a program waited for one call
    (execute time, client queueing included); rtt_ms: average network + server round
    trip over all three. retrans_delta: calls sent again because no reply came in time;
    timeouts_delta: major timeouts (the server stopped answering for a while).
    """
    d = counter_deltas(prev, cur, elapsed, NFS_COUNTERS)
    if d is None:
        return dict.fromkeys(NFS_RATE_FIELDS)
    ops = {op: d[f"{op}_ops"] for op in NFS_OPS}
    total = sum(ops.values())

    def avg(ms, n):
        return round(ms / n, 2) if n >= NFS_MIN_OPS else None
    return {
        "ops_per_sec": round(total / elapsed, 2),
        "read_bps": round(d["read_bytes"] / elapsed),
        "write_bps": round(d["write_bytes"] / elapsed),
        "read_ms": avg(d["read_exec_ms"], ops["read"]),
        "write_ms": avg(d["write_exec_ms"], ops["write"]),
        "getattr_ms": avg(d["getattr_exec_ms"], ops["getattr"]),
        "rtt_ms": avg(sum(d[f"{op}_rtt_ms"] for op in NFS_OPS), total),
        "retrans_delta": sum(max(0, d[f"{op}_trans"] - ops[op]) for op in NFS_OPS),
        "timeouts_delta": sum(d[f"{op}_timeouts"] for op in NFS_OPS),
        "ops_delta": total,
    }


CGROUP_RATE_FIELDS = ["cpu_avg", "io_read_avg_bps", "io_write_avg_bps"]


def cgroup_rates(prev: Optional[Dict], cur: Dict, elapsed: Optional[float]) -> Dict:
    """Per-user averages since the previous run from the user's slice counters.

    Counters only compare within one slice (same cg_id): a user who logged out
    completely and back in has a new slice whose counters started again at zero.
    cpu_avg is percent of one CPU, like the sampled `cpu`.
    """
    rates = dict.fromkeys(CGROUP_RATE_FIELDS)
    if prev is None or cur.get("cg_id") is None or prev.get("cg_id") != cur["cg_id"]:
        return rates
    d = counter_deltas(prev, cur, elapsed, ["cg_cpu_usec"])
    if d is not None:
        rates["cpu_avg"] = round(d["cg_cpu_usec"] / (elapsed * 1e6) * 100, 2)
    d = counter_deltas(prev, cur, elapsed, ["cg_io_read", "cg_io_write"])
    if d is not None:
        rates["io_read_avg_bps"] = round(d["cg_io_read"] / elapsed)
        rates["io_write_avg_bps"] = round(d["cg_io_write"] / elapsed)
    return rates
