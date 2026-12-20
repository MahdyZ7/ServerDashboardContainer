# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

This is a containerized server monitoring dashboard system that collects metrics from multiple remote servers and displays them in a web-based dashboard. The system consists of three main components:

1. **DataCollection Backend** (`srcs/DataCollection/`) - Python service that monitors remote servers via SSH
2. **Unified Dashboard** (`srcs/Backend/`) - Flask application serving both REST API and web dashboard
3. **PostgreSQL Database** - Stores collected metrics and user activity data

## Architecture

The system uses Docker Compose to orchestrate **three services**:
- `postgres`: PostgreSQL database container
- `datacollection`: Python service that executes monitoring scripts on remote servers
- `dashboard`: Unified Flask application serving API + web dashboard on port 80

### Data Flow
1. DataCollection service connects to remote servers via SSH using credentials from environment variables
2. Executes bash monitoring scripts (`mini_monitering.sh`, `TopUsers.sh`) on remote servers through `BashGetInfo.sh`: both in parallel in one SSH session (`collect_server` in `backend.py`), except on disk-scan runs where `TopUsers.sh` gets its own session
3. Parses output and stores metrics in PostgreSQL database
4. Dashboard service provides REST API endpoints and renders the web dashboard
5. Dashboard frontend (vanilla HTML/CSS/JS + Chart.js) queries API and renders interactive views

### Database Schema
- `server_metrics`: System metrics (CPU, RAM, disk usage, connections, users). `disk_*` totals cover mounted local filesystems only; `boot_id` changes on reboot (disk/network rates restart), `clock_skew_seconds` = server clock minus the collector's. Phase 5 adds `/proc/vmstat` counters with per-second rates (`oom_kills` NULL before kernel 4.13), the last OOM kill from dmesg (`oom_last_*`), `file_handles_*` (max = LONG_MAX means no limit), `reboot_required` / `reboot_reason` and `time_sync` / `time_synced` / `time_offset_ms` (+ = ahead)
- `server_inventory`: one row per server with the facts that only change across a reboot or OS upgrade (`architecture`, `operating_system`, `physical_cpus`, CPU model / base and max MHz / L3 / `isa_level` 1-4 = x86-64-v1..v4 / `cpu_extensions`, `virtual_machine`, kernel, glibc, `nofile_*` / `nproc_soft` login limits (-1 = unlimited), `edac_loaded`, `gpu_driver_version` / `gpu_cuda_version` (NVIDIA), and `mem_*` / `dimm*` from the root `hardware-info` cron cache, install in `Docs/Project-Overview/HARDWARE_INFO.md`; columns documented in `parsers.INVENTORY_TYPES`), refreshed by the daily disk run, on first contact and when `boot_id` changes (`mini_monitering.sh --known-boot-id`); new `server_metrics` rows leave those columns NULL and the dashboard fills them in (`_with_inventory` in `app.py`)
- `top_users`: Per-user resource consumption data (one row per server+user; `cpu` is percent of ONE logical CPU over a short sample, so 400 = four cores; `disk` NULL = unknown). `cg_*` are the user slice's cumulative cgroup counters and `cpu_avg` / `io_*_avg_bps` the averages since the previous run (NULL without per-user accounting, see `Docs/Project-Overview/USER_ACCOUNTING.md`); user-facing APIs return `cpu = COALESCE(cpu_avg, cpu)` with `cpu_sample` / `cpu_avg` alongside, server pages use the sample
- `top_users_history`: Append-only per-user activity (only rows above the activity thresholds in `backend.py`)
- `server_filesystems`, `server_disk_io`, `server_network`: Per-mount / per-device / per-interface rows for each collection run; I/O and network rates are averages since the previous run (`srcs/DataCollection/rates.py`). Filesystem `state` is mounted / unresponsive (no `stat -f` answer in 5 s; sizes NULL) / error, plus `read_only` and `media` (nvme / ssd / hdd / mixed / network / virtual, NULL = unknown; dm and md devices followed to their disks). Network rows also carry link state (`operstate`, `speed_mbps`, `duplex`, bond `master` / `mii_status`) and flaps since the previous run (`carrier_changes_delta`, `link_failures_delta`)
- `server_nfs`: per NFS mount per run, cumulative READ / WRITE / GETATTR counters from `/proc/self/mountstats` and since-previous-run calls/s, throughput, wait per call (`read_ms` / `write_ms` / `getattr_ms`, NULL under 10 calls) and resent / timed-out calls
- `server_gpus`, `server_gpu_processes`: every display / compute PCI device per run (BMC and virtual adapters skipped) with driver; live figures only for NVIDIA cards on the nvidia driver (`smi_state` ok / error = lost GPU / missing = no nvidia-smi), and the compute processes with their owners. `gpu_summary()` in `utils/insights.py` decides whether CUDA can use a card (old AMD FirePro and NVIDIA cards without the driver cannot)
- `server_md_arrays`, `server_disk_state`, `server_fs_errors`, `server_temperatures`: per-run hardware health read without root (software RAID incl. Intel RST, kernel disk state and `ioerr_cnt` growth, ext4 superblock error counts, hottest sensor per hwmon chip); `server_metrics.ecc_*` / `cpu_throttle_*` hold since-boot counters and their growth since the previous run
- `server_disk_health`: SMART summary per disk (by serial) from the root `disk-health` cron cache on physical servers (`srcs/DataCollection/host/`, install in `Docs/Project-Overview/DISK_HEALTH.md`); one row per disk per hourly cache rewrite, lifetime counters; `server_metrics.smart_cache_age_seconds` is NULL where it is not installed
- `server_services`: Per-run service states (active / inactive / failed / missing) per server
- `server_sessions`, `server_mount_checks`: Per-run open SSH/VNC sessions and required-mount states; rows share the run's `server_metrics` timestamp, so no session rows means none were open
- `server_collection_status`: one row per server with the latest host-metrics attempt, last success and `last_error` (NULL after a success); the dashboard shows the error for servers that are not reporting
- `license_snapshots`, `license_features`, `license_usage_history`, `license_checkouts`: EDA license pool status, current per-feature usage, in-use history and checkout owners (parsed by `srcs/DataCollection/license_parser.py`)
- `license_expiry`: every feature in each vendor's license file with its expiry (`lmstat -i`, via `LicenseUsage.sh --expiry`), replaced on each successful read; `license_validity()` in `utils/insights.py` turns it into valid / expiring / partly_expired / expired

## Dashboard
Unified Flask app in `srcs/Backend/` (API + web dashboard on port 80). Its structure notes, conventions and the KU brand guidelines (source of truth `DesginGuideLine/KU_Guidelines_2020_V7.pdf`, follow it for all frontend work) live in `srcs/Backend/CLAUDE.md`.

## Development Commands
- Everything runs through the `Makefile` (`make build`, `make up`, `make logs-Dashboard`, `make restart-service SERVICE=...`, `make collect-once`, ...)
- Python deps use **uv**, not pip (`uv sync` / `uv add` in `srcs/Backend` or `srcs/DataCollection`; Dockerfiles run `uv sync --frozen`)

## Configuration

### Environment Variables
Create `.env` file with:
- `POSTGRES_PASSWORD`: Database password
- `SECRET_KEY`: Flask secret key
- `SERVER{1-9}_NAME`: Server display names
- `SERVER{1-9}_HOST`: Server hostnames (e.g. `ksrc2.kunet.ae`; server pages also resolve by it)
- `SERVER{1-9}_IP`: Address the collector connects to over SSH
- `SERVER{1-9}_USERNAME`: SSH usernames
- `SERVER{1-9}_PASSWORD`: SSH passwords (being replaced by keys)
- `SERVER{1-9}_KEY_FILE`: SSH private key path inside the container (used instead of the password; see `Docs/Project-Overview/SSH_KEY_MIGRATION.md`)
- `MONITORED_SERVICES`: services checked on every server (default `sshd crond`); other failed systemd units are reported too
- `REQUIRED_MOUNTS`: filesystems that must be mounted on every server, by mount point or export name (default `KSRC_lab_share`)
- `LICENSE_QUERY_SERVER`: name of a monitored server with the EDA vendor tools; `LicenseUsage.sh` runs there over SSH every 5 min (unset = license collection off)
- `LICENSE_CADENCE_SERVER` / `LICENSE_SYNOPSYS_SERVER`: `port@host` license endpoints; `LICENSE_CADENCE_LMUTIL` / `LICENSE_SYNOPSYS_LMUTIL`: absolute `lmutil` paths on that server
- `DEBUG`: Set to "True" for debug mode

### Dashboard Configuration
Edit `srcs/Backend/flask_config.py`:
- `DASHBOARD_CONFIG`: Title, refresh interval (default 15min), logo
- `PERFORMANCE_THRESHOLDS`: Alert thresholds for CPU/RAM/disk
- `KU_COLORS`: Khalifa University brand colors
- `CHART_CONFIG`: Default chart settings and time ranges
- `FONTS`: Font families and CDN URLs

## API Endpoints

Routes are in `srcs/Backend/app.py` under `/api/`. Endpoints with non-obvious semantics:

### Actionable Insights (rules in `utils/insights.py`, tests in `tests/test_insights.py`)
- `GET /api/insights/attention` - Ranked issues with a suggested next step (offline, per-mount fill and inodes with shared NFS reported once, hung or read-only mounts, recent reboot, pending reboot, clock skew and time sync, degraded RAID, offline disks, SMART failing / degrading / worn / hot disks and stale SMART data, ext4 errors, ECC errors, throttling, hot sensors, 14-day fill forecast, memory, OOM kills, swap thrashing, open-file limit, CPU oversubscription, pressure stalls, saturated disks, NIC errors, link down / flapping / slow, NFS exports that are slow, resend or time out (grouped across servers), lost or driverless NVIDIA GPUs, hot GPUs, GPU memory held by idle jobs); thresholds from `PERFORMANCE_THRESHOLDS`
- `GET /api/insights/placement` - Servers ranked by free cores (5-min load vs. logical CPUs), free RAM and CPU clock (`CLOCK_WEIGHT`), each with a `hardware` profile; optional job requirements `?min_isa=1-4&ecc=1&gpu=1&min_free_ram_gb=N` (`gpu` = an NVIDIA GPU CUDA can use) put servers that miss them last with the reasons in `unmet` (never starred). ECC verdict: `memory_ecc()` in `utils/insights.py`
- `GET /api/overview/fleet` - Overview table: every configured server ranked by free capacity (placement order), with CPU/memory/disk, hardware (clock, x86-64 level, memory type/ECC, GPUs), VNC/SSH counts and required-mount state; never-reported servers last; takes the same requirement filters as placement
- `GET /api/users/<username>/footprint` - One account's recorded usage across all servers, plus the licenses it holds (404 if unknown)
- `GET /api/users/<username>/history/<hours>` - When and where an account was active (default 24 h, max 90 days)
- `GET /api/servers/<server_name>/filesystems|disk-io|network|services|raid|disks|fs-errors|temperatures|disk-health|nfs|gpus` - Latest per-mount, per-device, per-interface, per-service or hardware-health rows (`disk-health` adds 7-day-old counters as `*_before`; `gpus` adds `processes` and a `summary` with the CUDA verdict)
- `GET /api/servers/<name|host|ip>/summary` - Everything a server page shows (capacity, mounts, sessions, top users) from the latest run
- `GET /api/licenses/summary` - Per-vendor query status, validity (expiry dates, from the license file, even with nothing checked out) and features in use with holders
- `GET /api/licenses/history/<feature>?hours=24&vendor=` - In-use count over time for one feature

## Legacy Files
- `srcs/Backend/api.py` - Previous standalone Flask API entry point. The Compose stack runs `srcs/Backend/app.py`.
- `srcs/DataCollection/Dockerfile.old` - Previous DataCollection Dockerfile retained for reference.

## Development Notes

- Services communicate via Docker network `backend`
- Dashboard served on `localhost:80` (unified port for API + frontend)
- Database persisted in Docker volume `postgres_data`
- Source code mounted as volumes for live development
- Dashboard uses API endpoints internally (never direct DB from browser)
- All containers configured with `init: true` for proper signal handling
- Dark mode: toggle button or Ctrl+D keyboard shortcut
- Export: JSON and CSV formats via dropdown menu
