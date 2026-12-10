#!/usr/bin/env python3
import subprocess
import psycopg2
import logging
from typing import Dict, List, Optional
import os
import re
import secrets
import shlex
import tempfile
from dotenv import load_dotenv
import time
from datetime import datetime
from parsers import DISK_NOT_COLLECTED, INVENTORY_KEYS, ParseError, parse_monitoring_data, parse_top_users
from rates import (DISK_COUNTERS, LINK_COUNTERS, NETWORK_COUNTERS, NFS_COUNTERS, cgroup_rates, counter_deltas,
                   disk_rates, network_rates, nfs_rates)
from license_parser import match_server, parse_license_report

RED = "\033[0;31m"
GREEN = "\033[0;32m"
YELLOW = "\033[0;33m"
BLUE = "\033[0;34m"
PURPLE = "\033[0;35m"
CYAN = "\033[0;36m"
NC = "\033[0m"  # No Color

load_dotenv(".env")

data_collection_interval: int = 15  # in minutes (only used in continuous mode)
user_disk_data_interval: int = 1 * int(
    60 * 24 / data_collection_interval
)  # 1 time a day (only used in continuous mode)
data_retention_days: int = 90  # 3 months data retention
# Per-user history keeps only rows where the account was doing something
HISTORY_MIN_CPU: float = 5.0  # percent of one CPU
HISTORY_MIN_RSS_KB: int = 1024 * 1024  # 1 GiB
HISTORY_MIN_IO_BPS: int = 1024 * 1024  # 1 MiB/s
RETENTION_TABLES = ["server_metrics", "top_users", "top_users_history",
                    "server_filesystems", "server_disk_io", "server_network",
                    "license_snapshots", "license_usage_history", "license_checkouts",
                    "server_services", "server_sessions", "server_mount_checks",
                    "server_md_arrays", "server_disk_state", "server_fs_errors", "server_temperatures",
                    "server_disk_health", "server_nfs", "server_gpus", "server_gpu_processes"]
# Services whose state is checked on every server (space separated)
MONITORED_SERVICES: str = os.getenv("MONITORED_SERVICES", "sshd crond")
# Filesystems that must be mounted on every server, by mount point or export name
REQUIRED_MOUNTS: str = os.getenv("REQUIRED_MOUNTS", "KSRC_lab_share")
LICENSE_TIMEOUT_SECONDS: int = 90
retention_cleanup_interval: int = 7 * int(
    60 * 24 / data_collection_interval
)  # Run cleanup weekly (only used in continuous mode)

# Deadlines for one remote script run (SSH connect is separately limited to 10 s)
METRICS_TIMEOUT_SECONDS: int = 90
TOP_USERS_TIMEOUT_SECONDS: int = 300
# Disk scans are low priority and limited per account on the remote side
DISK_SCAN_TIMEOUT_PER_USER: int = int(os.getenv("DISK_SCAN_TIMEOUT_PER_USER", "900"))
DISK_SCAN_TIMEOUT_SECONDS: int = int(os.getenv("DISK_SCAN_TIMEOUT_SECONDS", str(4 * 3600)))

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

# pg_advisory_lock key serialising init_db across concurrent cron jobs
SCHEMA_LOCK_ID = 7_301_001

# Database configuration
DB_CONFIG = {
    "host": "postgres",
    "user": "postgres",
    "password": os.getenv("POSTGRES_PASSWORD"),
    "database": "server_db",
}


def init_db():
    """Initialize the PostgreSQL database and create necessary tables if they do not exist."""
    create_table_query = """
		CREATE TABLE IF NOT EXISTS server_metrics (
				id BIGSERIAL PRIMARY KEY,
				timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
				server_name VARCHAR(255),
				architecture VARCHAR(255),
				operating_system VARCHAR(255),
				physical_cpus INT,
				virtual_cpus INT,
				ram_used VARCHAR(30),
				ram_total VARCHAR(30),
				ram_percentage INT,
				disk_used VARCHAR(30),
				disk_total VARCHAR(30),
				disk_percentage INT,
				cpu_load_1min NUMERIC(8,2),
				cpu_load_5min NUMERIC(8,2),
				cpu_load_15min NUMERIC(8,2),
				last_boot VARCHAR(255),
				tcp_connections INT,
				logged_users INT,
				active_vnc_users INT,
				active_ssh_users INT,
				cpu_usage_percent NUMERIC(5,2) DEFAULT NULL,
				swap_used_mb INT DEFAULT 0,
				swap_total_mb INT DEFAULT 0,
				swap_percentage INT DEFAULT 0,
				net_rx_bytes BIGINT DEFAULT 0,
				net_tx_bytes BIGINT DEFAULT 0,
				cpu_iowait_percent NUMERIC(5,2),
				cpu_steal_percent NUMERIC(5,2),
				ram_available_mb INT,
				net_interface VARCHAR(64),
				procs_running INT,
				procs_blocked INT,
				procs_zombie INT,
				psi_cpu_some_avg60 NUMERIC(6,2),
				psi_memory_some_avg60 NUMERIC(6,2),
				psi_memory_full_avg60 NUMERIC(6,2),
				psi_io_some_avg60 NUMERIC(6,2),
				psi_io_full_avg60 NUMERIC(6,2),
				boot_id VARCHAR(36),
				uptime_seconds BIGINT,
				script_seconds INT,
				clock_skew_seconds INT
		)
	"""

    # cpu is percent of ONE logical CPU (400 = four cores busy), measured over a
    # short sample. disk is allocated GiB, NULL when unknown; disk_collected_at
    # records when it was last measured. timestamp is the last observation.
    create_table_query_2 = """
		CREATE TABLE IF NOT EXISTS top_users (
			id BIGSERIAL PRIMARY KEY,
			timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
			server_name VARCHAR(255),
			username VARCHAR(255),
			cpu NUMERIC(9,2),
			mem NUMERIC(7,2),
			disk NUMERIC(12,2),
			process_count INT DEFAULT 0,
			top_process VARCHAR(255) DEFAULT NULL,
			last_login TIMESTAMP DEFAULT NULL,
			full_name VARCHAR(255) DEFAULT NULL,
			io_read_bytes BIGINT,
			io_write_bytes BIGINT,
			uid BIGINT,
			rss_kb BIGINT,
			io_read_bps BIGINT,
			io_write_bps BIGINT,
			disk_collected_at TIMESTAMP,
			UNIQUE (server_name, username)
		)
	"""

    # Migration: add new columns to existing tables if they don't exist yet
    migration_queries = [
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS cpu_usage_percent DECIMAL(5,2) DEFAULT NULL",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS swap_used_mb INT DEFAULT 0",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS swap_total_mb INT DEFAULT 0",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS swap_percentage INT DEFAULT 0",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS net_rx_bytes BIGINT DEFAULT 0",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS net_tx_bytes BIGINT DEFAULT 0",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS cpu_iowait_percent NUMERIC(5,2)",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS cpu_steal_percent NUMERIC(5,2)",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS ram_available_mb INT",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS net_interface VARCHAR(64)",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS procs_running INT",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS procs_blocked INT",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS procs_zombie INT",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS psi_cpu_some_avg60 NUMERIC(6,2)",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS psi_memory_some_avg60 NUMERIC(6,2)",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS psi_memory_full_avg60 NUMERIC(6,2)",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS psi_io_some_avg60 NUMERIC(6,2)",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS psi_io_full_avg60 NUMERIC(6,2)",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS boot_id VARCHAR(36)",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS uptime_seconds BIGINT",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS script_seconds INT",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS clock_skew_seconds INT",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS ecc_corrected BIGINT",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS ecc_uncorrected BIGINT",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS cpu_throttle_events BIGINT",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS ecc_corrected_delta BIGINT",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS cpu_throttle_delta BIGINT",
        "ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS smart_cache_age_seconds INT",
        # Memory events: /proc/vmstat counters since boot and their growth / rate since the
        # previous run, plus the latest OOM kill in the kernel log
        *(f"ALTER TABLE server_metrics ADD COLUMN IF NOT EXISTS {column}" for column in (
            "oom_kills BIGINT", "oom_kills_delta BIGINT", "swap_in_pages BIGINT", "swap_out_pages BIGINT",
            "major_faults BIGINT", "swap_in_pps NUMERIC(12,2)", "swap_out_pps NUMERIC(12,2)",
            "major_faults_ps NUMERIC(12,2)", "oom_last_at TIMESTAMP", "oom_last_process VARCHAR(255)",
            "oom_last_user VARCHAR(255)", "file_handles_used BIGINT", "file_handles_max BIGINT",
            "reboot_required BOOLEAN", "reboot_reason TEXT", "time_sync VARCHAR(16)", "time_synced BOOLEAN",
            "time_offset_ms NUMERIC(14,3)")),
        "ALTER TABLE server_filesystems ADD COLUMN IF NOT EXISTS state VARCHAR(16)",
        "ALTER TABLE server_filesystems ADD COLUMN IF NOT EXISTS read_only BOOLEAN",
        "ALTER TABLE top_users ADD COLUMN IF NOT EXISTS io_read_bytes BIGINT DEFAULT 0",
        "ALTER TABLE top_users ADD COLUMN IF NOT EXISTS io_write_bytes BIGINT DEFAULT 0",
        "ALTER TABLE top_users ADD COLUMN IF NOT EXISTS uid BIGINT",
        "ALTER TABLE top_users ADD COLUMN IF NOT EXISTS rss_kb BIGINT",
        "ALTER TABLE top_users ADD COLUMN IF NOT EXISTS io_read_bps BIGINT",
        "ALTER TABLE top_users ADD COLUMN IF NOT EXISTS io_write_bps BIGINT",
        "ALTER TABLE top_users ADD COLUMN IF NOT EXISTS disk_collected_at TIMESTAMP",
        # Per-user slice counters (cgroup accounting) and the averages since the previous run
        "ALTER TABLE top_users ADD COLUMN IF NOT EXISTS cg_id BIGINT",
        "ALTER TABLE top_users ADD COLUMN IF NOT EXISTS cg_cpu_usec BIGINT",
        "ALTER TABLE top_users ADD COLUMN IF NOT EXISTS cg_mem_bytes BIGINT",
        "ALTER TABLE top_users ADD COLUMN IF NOT EXISTS cg_io_read BIGINT",
        "ALTER TABLE top_users ADD COLUMN IF NOT EXISTS cg_io_write BIGINT",
        "ALTER TABLE top_users ADD COLUMN IF NOT EXISTS cpu_avg NUMERIC(9,2)",
        "ALTER TABLE top_users ADD COLUMN IF NOT EXISTS io_read_avg_bps BIGINT",
        "ALTER TABLE top_users ADD COLUMN IF NOT EXISTS io_write_avg_bps BIGINT",
        # Unknown readings are NULL, not 0
        "ALTER TABLE top_users ALTER COLUMN disk DROP DEFAULT",
        "ALTER TABLE top_users ALTER COLUMN io_read_bytes DROP DEFAULT",
        "ALTER TABLE top_users ALTER COLUMN io_write_bytes DROP DEFAULT",
    ]

    # Snapshot tables written once per collection run. Disk I/O and network
    # keep the raw kernel counters plus rates averaged since the previous run.
    detail_tables = [
        """
		CREATE TABLE IF NOT EXISTS server_filesystems (
			id BIGSERIAL PRIMARY KEY,
			timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
			server_name VARCHAR(255),
			mount_point TEXT,
			fstype VARCHAR(32),
			source TEXT,
			size_bytes BIGINT,
			used_bytes BIGINT,
			avail_bytes BIGINT,
			use_percent NUMERIC(5,1),
			inodes_total BIGINT,
			inodes_used BIGINT,
			inode_percent NUMERIC(5,1),
			state VARCHAR(16),
			read_only BOOLEAN
		)""",
        """
		CREATE TABLE IF NOT EXISTS server_disk_io (
			id BIGSERIAL PRIMARY KEY,
			timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
			server_name VARCHAR(255),
			device VARCHAR(64),
			name VARCHAR(255),
			reads BIGINT, sectors_read BIGINT, ms_reading BIGINT,
			writes BIGINT, sectors_written BIGINT, ms_writing BIGINT, ms_doing_io BIGINT,
			read_bps BIGINT,
			write_bps BIGINT,
			read_iops NUMERIC(12,2),
			write_iops NUMERIC(12,2),
			util_percent NUMERIC(5,1),
			await_ms NUMERIC(12,2)
		)""",
        """
		CREATE TABLE IF NOT EXISTS server_network (
			id BIGSERIAL PRIMARY KEY,
			timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
			server_name VARCHAR(255),
			interface VARCHAR(64),
			rx_bytes BIGINT, tx_bytes BIGINT, rx_packets BIGINT, tx_packets BIGINT,
			rx_errors BIGINT, tx_errors BIGINT, rx_dropped BIGINT, tx_dropped BIGINT,
			rx_bps BIGINT,
			tx_bps BIGINT,
			rx_errors_delta BIGINT,
			tx_errors_delta BIGINT,
			rx_dropped_delta BIGINT,
			tx_dropped_delta BIGINT
		)""",
        # top_users keeps only the latest row per account; this keeps who was
        # active over time (rows below the HISTORY_MIN_* thresholds are skipped)
        """
		CREATE TABLE IF NOT EXISTS top_users_history (
			id BIGSERIAL PRIMARY KEY,
			timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
			server_name VARCHAR(255),
			uid BIGINT,
			username VARCHAR(255),
			cpu NUMERIC(9,2),
			mem NUMERIC(7,2),
			rss_kb BIGINT,
			process_count INT,
			top_process VARCHAR(255),
			io_read_bps BIGINT,
			io_write_bps BIGINT
		)""",
        # monitored = requested via MONITORED_SERVICES; otherwise another failed unit
        """
		CREATE TABLE IF NOT EXISTS server_services (
			id BIGSERIAL PRIMARY KEY,
			timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
			server_name VARCHAR(255),
			service VARCHAR(255),
			state VARCHAR(16),
			monitored BOOLEAN
		)""",
        # SSH and VNC sessions open at collection time; a run with no sessions has no rows
        """
		CREATE TABLE IF NOT EXISTS server_sessions (
			id BIGSERIAL PRIMARY KEY,
			timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
			server_name VARCHAR(255),
			kind VARCHAR(8),
			username VARCHAR(255),
			session VARCHAR(64),
			remote_host TEXT,
			started_at TIMESTAMP,
			idle_seconds INT,
			viewers INT
		)""",
        """
		CREATE TABLE IF NOT EXISTS server_mount_checks (
			id BIGSERIAL PRIMARY KEY,
			timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
			server_name VARCHAR(255),
			name VARCHAR(255),
			state VARCHAR(16),
			mount_point TEXT,
			source TEXT,
			fstype VARCHAR(32)
		)""",
        "CREATE INDEX IF NOT EXISTS idx_server_sessions_server_time ON server_sessions (server_name, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_server_mount_checks_server_time ON server_mount_checks (server_name, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_server_services_server_time ON server_services (server_name, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_server_metrics_server_time ON server_metrics (server_name, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_server_filesystems_server_time ON server_filesystems (server_name, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_server_disk_io_device_time ON server_disk_io (server_name, device, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_server_network_iface_time ON server_network (server_name, interface, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_top_users_history_user_time ON top_users_history (username, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_top_users_history_server_time ON top_users_history (server_name, timestamp)",
        # Facts that only change across a reboot or an OS upgrade, one row per server.
        # Refreshed by the daily disk run, on first contact and whenever boot_id changes;
        # server_metrics rows from before this table hold them per run instead.
        """
		CREATE TABLE IF NOT EXISTS server_inventory (
			server_name VARCHAR(255) PRIMARY KEY,
			architecture VARCHAR(255),
			operating_system VARCHAR(255),
			physical_cpus INT,
			boot_id VARCHAR(64),
			collected_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
		)""",
        # Outcome of the latest host-metrics attempt per server; last_error is NULL after a success
        """
		CREATE TABLE IF NOT EXISTS server_collection_status (
			server_name VARCHAR(255) PRIMARY KEY,
			last_attempt_at TIMESTAMP,
			last_success_at TIMESTAMP,
			last_error TEXT
		)""",
        # Hardware health readable without root: software RAID, disk state, ext4
        # error counts and the hottest sensor per hwmon chip, one set per run
        """
		CREATE TABLE IF NOT EXISTS server_md_arrays (
			id BIGSERIAL PRIMARY KEY,
			timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
			server_name VARCHAR(255),
			array_name VARCHAR(64),
			level VARCHAR(16),
			state VARCHAR(32),
			raid_disks INT,
			degraded INT,
			failed INT,
			sync_action VARCHAR(16),
			sync_percent NUMERIC(5,1)
		)""",
        # ioerr_count also counts benign failed commands since boot; ioerr_delta is its growth since the previous run
        """
		CREATE TABLE IF NOT EXISTS server_disk_state (
			id BIGSERIAL PRIMARY KEY,
			timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
			server_name VARCHAR(255),
			device VARCHAR(64),
			model VARCHAR(255),
			state VARCHAR(32),
			ioerr_count BIGINT,
			iotimeout_count BIGINT,
			ioerr_delta BIGINT
		)""",
        """
		CREATE TABLE IF NOT EXISTS server_fs_errors (
			id BIGSERIAL PRIMARY KEY,
			timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
			server_name VARCHAR(255),
			device VARCHAR(64),
			name VARCHAR(255),
			errors_count INT,
			first_error_at TIMESTAMP,
			last_error_at TIMESTAMP
		)""",
        """
		CREATE TABLE IF NOT EXISTS server_temperatures (
			id BIGSERIAL PRIMARY KEY,
			timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
			server_name VARCHAR(255),
			sensor_id VARCHAR(32),
			chip VARCHAR(64),
			sensor VARCHAR(64),
			temp_c NUMERIC(5,1),
			limit_c NUMERIC(5,1)
		)""",
        # SMART summary per disk from the root disk-health cache; one row per disk each
        # time the cache is rewritten (hourly), not every run. Counters are lifetime values.
        """
		CREATE TABLE IF NOT EXISTS server_disk_health (
			id BIGSERIAL PRIMARY KEY,
			timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
			server_name VARCHAR(255),
			observed_at TIMESTAMP,
			cache_written_epoch BIGINT,
			device VARCHAR(64),
			protocol VARCHAR(8),
			model VARCHAR(255),
			serial VARCHAR(128),
			capacity_bytes BIGINT,
			rotation_rpm INT,
			exit_status INT,
			health VARCHAR(16),
			temperature_c INT,
			power_on_hours BIGINT,
			power_cycles BIGINT,
			reallocated BIGINT,
			pending BIGINT,
			offline_uncorrectable BIGINT,
			reported_uncorrect BIGINT,
			crc_errors BIGINT,
			media_errors BIGINT,
			percentage_used INT,
			available_spare INT,
			spare_threshold INT,
			data_written_bytes BIGINT
		)""",
        "CREATE INDEX IF NOT EXISTS idx_server_disk_health_serial_time ON server_disk_health (server_name, serial, observed_at)",
        "ALTER TABLE top_users_history ADD COLUMN IF NOT EXISTS cpu_avg NUMERIC(9,2)",
        "CREATE INDEX IF NOT EXISTS idx_server_md_arrays_server_time ON server_md_arrays (server_name, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_server_disk_state_device_time ON server_disk_state (server_name, device, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_server_fs_errors_server_time ON server_fs_errors (server_name, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_server_temperatures_server_time ON server_temperatures (server_name, timestamp)",
        # Hardware and software facts for EDA placement (parsers.INVENTORY_TYPES documents them)
        *(f"ALTER TABLE server_inventory ADD COLUMN IF NOT EXISTS {column}" for column in (
            "cpu_vendor VARCHAR(32)", "cpu_model VARCHAR(255)", "cpu_base_mhz INT", "cpu_max_mhz INT",
            "l3_cache_kb INT", "isa_level SMALLINT", "cpu_extensions VARCHAR(255)", "virtual_machine BOOLEAN",
            "kernel_release VARCHAR(128)", "glibc_version VARCHAR(32)", "nofile_soft BIGINT",
            "nofile_hard BIGINT", "nproc_soft BIGINT", "edac_loaded BOOLEAN", "mem_type VARCHAR(32)",
            "mem_speed_mts INT", "mem_rated_mts INT", "mem_ecc VARCHAR(32)", "mem_ecc_dimms BOOLEAN",
            "dimms_populated INT", "dimm_slots INT")),
        "ALTER TABLE server_filesystems ADD COLUMN IF NOT EXISTS media VARCHAR(16)",
        # NIC link state; carrier_changes / link_failures are since boot, *_delta since the previous run
        *(f"ALTER TABLE server_network ADD COLUMN IF NOT EXISTS {column}" for column in (
            "operstate VARCHAR(16)", "speed_mbps INT", "duplex VARCHAR(8)", "carrier_changes BIGINT",
            "master VARCHAR(64)", "mii_status VARCHAR(16)", "link_failures BIGINT",
            "carrier_changes_delta BIGINT", "link_failures_delta BIGINT")),
        "ALTER TABLE server_inventory ADD COLUMN IF NOT EXISTS gpu_driver_version VARCHAR(32)",
        "ALTER TABLE server_inventory ADD COLUMN IF NOT EXISTS gpu_cuda_version VARCHAR(16)",
        # NFS client counters per mount (rates.nfs_rates documents the averages)
        f"""
		CREATE TABLE IF NOT EXISTS server_nfs (
			id BIGSERIAL PRIMARY KEY,
			timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
			server_name VARCHAR(255),
			mount_point TEXT,
			source TEXT,
			{", ".join(f"{c} BIGINT" for c in NFS_COUNTERS)},
			ops_per_sec NUMERIC(14,2),
			read_bps BIGINT,
			write_bps BIGINT,
			read_ms NUMERIC(12,2),
			write_ms NUMERIC(12,2),
			getattr_ms NUMERIC(12,2),
			rtt_ms NUMERIC(12,2),
			retrans_delta BIGINT,
			timeouts_delta BIGINT,
			ops_delta BIGINT
		)""",
        "CREATE INDEX IF NOT EXISTS idx_server_nfs_mount_time ON server_nfs (server_name, mount_point, timestamp)",
        # Display and compute devices per run; live figures only for NVIDIA GPUs on the
        # nvidia driver (smi_state ok). Processes are the compute apps nvidia-smi lists.
        """
		CREATE TABLE IF NOT EXISTS server_gpus (
			id BIGSERIAL PRIMARY KEY,
			timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
			server_name VARCHAR(255),
			slot VARCHAR(16),
			vendor_id VARCHAR(4),
			device_id VARCHAR(4),
			name VARCHAR(255),
			driver VARCHAR(32),
			memory_total_mb INT,
			memory_used_mb INT,
			util_percent SMALLINT,
			mem_util_percent SMALLINT,
			temperature_c SMALLINT,
			power_w NUMERIC(8,2),
			power_limit_w NUMERIC(8,2),
			fan_percent SMALLINT,
			pstate VARCHAR(4),
			compute_mode VARCHAR(32),
			ecc_uncorrected BIGINT,
			compute_cap VARCHAR(8),
			smi_state VARCHAR(16)
		)""",
        "CREATE INDEX IF NOT EXISTS idx_server_gpus_server_time ON server_gpus (server_name, timestamp)",
        """
		CREATE TABLE IF NOT EXISTS server_gpu_processes (
			id BIGSERIAL PRIMARY KEY,
			timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
			server_name VARCHAR(255),
			slot VARCHAR(16),
			pid INT,
			username VARCHAR(255),
			used_memory_mb INT,
			process VARCHAR(255)
		)""",
        "CREATE INDEX IF NOT EXISTS idx_server_gpu_processes_server_time ON server_gpu_processes (server_name, timestamp)",
    ]

    # License pools are queried once (not per compute server). A failed query
    # is recorded as a failed snapshot and never overwrites the last good values.
    detail_tables += [
        """
		CREATE TABLE IF NOT EXISTS license_snapshots (
			id BIGSERIAL PRIMARY KEY,
			timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
			vendor VARCHAR(32),
			endpoint TEXT,
			status VARCHAR(16),
			daemon_status VARCHAR(64),
			error TEXT,
			features_total INT,
			features_counted INT,
			features_error INT,
			licenses_in_use INT,
			query_host VARCHAR(255)
		)""",
        # Current state per feature; observed_at = last snapshot that reported it
        """
		CREATE TABLE IF NOT EXISTS license_features (
			vendor VARCHAR(32),
			endpoint TEXT,
			feature VARCHAR(255),
			issued INT,
			in_use INT,
			error TEXT,
			version VARCHAR(64),
			expiry VARCHAR(32),
			observed_at TIMESTAMP,
			PRIMARY KEY (vendor, endpoint, feature)
		)""",
        """
		CREATE TABLE IF NOT EXISTS license_usage_history (
			id BIGSERIAL PRIMARY KEY,
			timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
			snapshot_id BIGINT REFERENCES license_snapshots(id) ON DELETE CASCADE,
			vendor VARCHAR(32),
			feature VARCHAR(255),
			issued INT,
			in_use INT
		)""",
        # start_raw is lmstat's text (no year); start_at is resolved, NULL if ambiguous.
        # server_name is the monitored server matching client_host, if any.
        """
		CREATE TABLE IF NOT EXISTS license_checkouts (
			id BIGSERIAL PRIMARY KEY,
			timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
			snapshot_id BIGINT REFERENCES license_snapshots(id) ON DELETE CASCADE,
			vendor VARCHAR(32),
			feature VARCHAR(255),
			username VARCHAR(255),
			client_host VARCHAR(255),
			server_name VARCHAR(255),
			display VARCHAR(255),
			version VARCHAR(64),
			server_host VARCHAR(255),
			server_port INT,
			handle BIGINT,
			start_raw VARCHAR(64),
			start_at TIMESTAMP,
			licenses INT
		)""",
        # Every feature in the served license file with its expiry (lmstat -i), replaced
        # per vendor on each successful read; one row per increment
        """
		CREATE TABLE IF NOT EXISTS license_expiry (
			vendor VARCHAR(32),
			endpoint TEXT,
			feature VARCHAR(255),
			daemon VARCHAR(64),
			version VARCHAR(64),
			licenses INT,
			expires DATE,
			permanent BOOLEAN,
			observed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
		)""",
        "CREATE INDEX IF NOT EXISTS idx_license_expiry_vendor ON license_expiry (vendor, endpoint)",
        "CREATE INDEX IF NOT EXISTS idx_license_snapshots_vendor_time ON license_snapshots (vendor, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_license_usage_feature_time ON license_usage_history (feature, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_license_checkouts_snapshot ON license_checkouts (snapshot_id)",
        "CREATE INDEX IF NOT EXISTS idx_license_checkouts_user_time ON license_checkouts (username, timestamp)",
    ]

    # Widen numeric columns that overflowed at 999.99 (table, column, precision)
    widen_columns = [
        ("server_metrics", "cpu_load_1min", 8),
        ("server_metrics", "cpu_load_5min", 8),
        ("server_metrics", "cpu_load_15min", 8),
        ("top_users", "cpu", 9),
        ("top_users", "mem", 7),
        ("top_users", "disk", 12),
    ]

    # Not `with conn:` — since psycopg2 2.9 that opens a transaction even in
    # autocommit mode, and one failed migration would then abort the rest.
    conn = psycopg2.connect(**DB_CONFIG)
    try:
        conn.autocommit = True
        with conn.cursor() as cursor:
            # Jobs start together (metrics + licenses); concurrent DDL deadlocks
            cursor.execute("SELECT pg_advisory_lock(%s)", (SCHEMA_LOCK_ID,))
            logger.info("Initializing database tables")
            cursor.execute(create_table_query)
            cursor.execute(create_table_query_2)
            for statement in detail_tables:
                cursor.execute(statement)
            for migration in migration_queries:
                try:
                    cursor.execute(migration)
                except Exception as e:
                    logger.warning(f"Migration skipped: {e}")
            for table, column, precision in widen_columns:
                cursor.execute(
                    "SELECT numeric_precision FROM information_schema.columns "
                    "WHERE table_name = %s AND column_name = %s",
                    (table, column),
                )
                row = cursor.fetchone()
                if row and row[0] is not None and row[0] < precision:
                    logger.info(f"Widening {table}.{column} to NUMERIC({precision},2)")
                    cursor.execute(
                        f"ALTER TABLE {table} ALTER COLUMN {column} TYPE NUMERIC({precision},2)"
                    )
    finally:
        conn.close()  # also releases the advisory lock


# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s [%(name)s:%(lineno)d] - %(message)s",
    datefmt="%d-%B-%Y %H:%M:%S",
)

# Create logger for this module
logger = logging.getLogger(__name__)


class CollectionError(Exception):
    """A remote script failed. The message never contains credentials.

    `reason` is a short, plain description for dashboard visitors (no script
    names or stderr); the full message is for the collector log.
    """

    def __init__(self, message: str, reason: str = "Monitoring check failed on the server"):
        super().__init__(message)
        self.reason = reason


# ssh stderr fragments -> visitor-facing reason for a failed connection (exit 255)
CONNECT_REASONS = [
    ("No route to host", "Server unreachable on the network"),
    ("timed out", "Connection timed out"),
    ("Connection refused", "Connection refused"),
]

# Visitor-facing reasons for the other BashGetInfo.sh exit statuses
PUBLIC_EXIT_REASONS = {
    5: "Monitoring login rejected",
    6: "Server identity check failed",
}

# Exit statuses from BashGetInfo.sh (ssh / sshpass)
SSH_EXIT_REASONS = {
    255: "SSH connection failed (host unreachable, refused or timed out)",
    5: "authentication failed (wrong password)",
    6: "host key verification failed",
}


def run_remote_script(server: Dict, script: str, args: List[str], timeout: int,
                      accept_status=(0,), label: Optional[str] = None) -> str:
    """Run a local script on the server over SSH and return its stdout.

    Credentials are passed through the environment so they never appear in the
    process list, in exception text or in logs. `script` is relative to this
    directory or absolute; `label` names it in errors (default: the script).
    """
    label = label or script
    env = dict(os.environ)
    env.pop("SSHPASS", None)
    env.pop("SSH_KEY_FILE", None)
    if server.get("key_file"):
        env["SSH_KEY_FILE"] = server["key_file"]
    elif server.get("password"):
        env["SSHPASS"] = server["password"]

    command = [
        os.path.join(SCRIPT_DIR, "BashGetInfo.sh"),
        server["ip"],
        server["username"],
        os.path.join(SCRIPT_DIR, script),
        *args,
    ]
    logger.debug(f"Running {label} on {server['name']}")
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, env=env, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        raise CollectionError(f"{label} on {server['name']} timed out after {timeout}s",
                              "Server took too long to respond") from None

    if result.returncode not in accept_status:
        reason = SSH_EXIT_REASONS.get(result.returncode, f"exit status {result.returncode}")
        public = PUBLIC_EXIT_REASONS.get(result.returncode, "Monitoring check failed on the server")
        if result.returncode == 255:
            public = next((text for fragment, text in CONNECT_REASONS if fragment in result.stderr),
                          "Could not connect to the server")
        if result.returncode == 5:
            # sshpass already names the cause; stderr holds only the login banner
            raise CollectionError(f"{label} on {server['name']}: {reason}", public)
        # Login banners can be long; the last lines carry the actual error
        stderr_tail = " | ".join(result.stderr.strip().splitlines()[-3:])
        raise CollectionError(f"{label} on {server['name']}: {reason}. stderr: {stderr_tail}", public)
    return result.stdout


def host_metrics_args(known_boot_id: Optional[str] = None) -> List[str]:
    """known_boot_id: the boot server_inventory was read on; the script then skips the
    inventory keys unless the server has rebooted since. None = always collect them."""
    args = ["--kv", "--services", MONITORED_SERVICES, "--mounts", REQUIRED_MOUNTS]
    return args + ["--known-boot-id", known_boot_id] if known_boot_id else args


def inventory_boot_id(server_name: str) -> Optional[str]:
    """boot_id of the stored inventory, or None (not stored yet, or no database: collect it)."""
    try:
        with psycopg2.connect(**DB_CONFIG) as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT boot_id FROM server_inventory WHERE server_name = %s", (server_name,))
                row = cursor.fetchone()
                return row[0] if row else None
    except Exception as e:
        logger.warning(f"Could not read inventory for {server_name}, collecting it again: {e}")
        return None


def store_inventory(cursor, server_name: str, metrics: Dict):
    """Replace the server's inventory row when this run collected it."""
    if not metrics.get("inventory"):
        return
    cursor.execute(f"""
		INSERT INTO server_inventory (server_name, {", ".join(INVENTORY_KEYS)}, boot_id, collected_at)
		VALUES (%(server_name)s, {", ".join(f"%({k})s" for k in INVENTORY_KEYS)}, %(boot_id)s, CURRENT_TIMESTAMP)
		ON CONFLICT (server_name) DO UPDATE SET
			{", ".join(f"{k} = EXCLUDED.{k}" for k in INVENTORY_KEYS)},
			boot_id = EXCLUDED.boot_id, collected_at = EXCLUDED.collected_at
	""", dict(metrics, server_name=server_name))


def parse_host_metrics(output: str, received_at: float, remote_now: Optional[int] = None) -> Dict:
    """Parse host metrics; clock skew = server clock minus ours when the session ended
    (`remote_now`, else the script's own collected_at; SSH latency is well under a second)."""
    metrics = parse_monitoring_data(output)
    remote = remote_now or metrics.get("collected_at")
    metrics["clock_skew_seconds"] = round(remote - received_at) if remote else None
    return metrics


def run_monitoring_script(server: Dict) -> Dict:
    """Collect host metrics from one server, inventory included (the daily disk run)."""
    output = run_remote_script(server, "mini_monitering.sh", host_metrics_args(), METRICS_TIMEOUT_SECONDS)
    return parse_host_metrics(output, time.time())


def top_users_args(get_storage_usage: bool = False):
    """(arguments, timeout) for TopUsers.sh."""
    if get_storage_usage:
        return (["--no-headers", "--collect-disk", "--disk-timeout", str(DISK_SCAN_TIMEOUT_PER_USER)],
                DISK_SCAN_TIMEOUT_SECONDS)
    return ["--no-headers"], TOP_USERS_TIMEOUT_SECONDS


def get_top_users(server: Dict, get_storage_usage: bool = False) -> Dict:
    """Collect per-account usage from one server, optionally with disk scans."""
    args, timeout = top_users_args(get_storage_usage)
    output = run_remote_script(server, "TopUsers.sh", args, timeout)
    return parse_top_users(output)


def build_bundle(parts: List[tuple], token: str) -> str:
    """One remote script that runs several collector scripts in parallel and prints
    each one's stdout followed by "<token> end <n> rc=<status>", then
    "<token> done now=<epoch>". Running them together makes their CPU sampling
    windows overlap. Each script is fed to `bash -s` from a quoted here-document,
    exactly as BashGetInfo.sh feeds a single one."""
    lines = ['T=$(mktemp -d) || exit 1', "trap 'rm -rf \"$T\"' EXIT"]
    for n, (script, args) in enumerate(parts, start=1):
        with open(os.path.join(SCRIPT_DIR, script)) as f:
            body = f.read()
        if token in body:
            raise ValueError(f"bundle token occurs in {script}")
        quoted = " ".join(shlex.quote(a) for a in args)
        lines += [f'( bash -s -- {quoted} > "$T/{n}" <<\'{token}_{n}\'',
                  body.rstrip("\n"),
                  f"{token}_{n}",
                  f'echo $? > "$T/{n}.rc" ) &']
    lines.append("wait")
    for n in range(1, len(parts) + 1):
        lines.append(f'cat "$T/{n}"; printf \'\\n%s end %s rc=%s\\n\' {token} {n} "$(cat "$T/{n}.rc" 2>/dev/null)"')
    lines.append(f'echo "{token} done now=$(date +%s)"')
    return "\n".join(lines) + "\n"


def split_bundle_output(output: str, token: str, count: int):
    """([(rc, stdout), ...], remote epoch at the end) from build_bundle output.
    A part without its end marker (session cut short) has rc None."""
    parts, current, remote_now = {}, [], None
    marker = re.compile(rf"^{re.escape(token)} end (\d+) rc=(\d*)$")
    for line in output.splitlines():
        m = marker.match(line)
        if m:
            parts[int(m.group(1))] = (int(m.group(2)) if m.group(2) else None, "\n".join(current) + "\n")
            current = []
        elif line.startswith(f"{token} done now="):
            remote_now = int(line.rsplit("=", 1)[1])
        else:
            current.append(line)
    return [parts.get(n, (None, "")) for n in range(1, count + 1)], remote_now


def collect_server(server: Dict):
    """Host metrics and per-user data from ONE SSH session, both scripts in parallel.

    Returns (metrics, top_users, user_error); a connection or host-metrics failure
    raises like run_monitoring_script. The disk-scan run does not use this: a scan
    that takes hours must not hold back the host metrics.
    """
    token = "COLLECTOR_" + secrets.token_hex(8)
    users_args, users_timeout = top_users_args(False)
    parts = [("mini_monitering.sh", host_metrics_args(inventory_boot_id(server["name"]))),
             ("TopUsers.sh", users_args)]
    with tempfile.NamedTemporaryFile("w", prefix="bundle-", suffix=".sh", delete=False) as f:
        f.write(build_bundle(parts, token))
        bundle = f.name
    try:
        output = run_remote_script(server, bundle, [], max(METRICS_TIMEOUT_SECONDS, users_timeout),
                                   label="collector scripts")
    finally:
        os.unlink(bundle)
    received_at = time.time()
    [(host_rc, host_out), (users_rc, users_out)], remote_now = split_bundle_output(output, token, 2)
    if host_rc != 0:
        raise CollectionError(f"mini_monitering.sh on {server['name']}: exit status {host_rc}",
                              "Monitoring check failed on the server")
    metrics = parse_host_metrics(host_out, received_at, remote_now)
    if users_rc != 0:
        return metrics, None, CollectionError(f"TopUsers.sh on {server['name']}: exit status {users_rc}")
    try:
        return metrics, parse_top_users(users_out), None
    except ParseError as e:
        return metrics, None, e


def store_metrics(metrics: Dict):
    """Store the parsed metrics in the PostgreSQL database."""
    insert_query = """
	INSERT INTO server_metrics (
		server_name, virtual_cpus,
		ram_used, ram_total, ram_percentage, disk_used, disk_total,
		disk_percentage, cpu_load_1min, cpu_load_5min, cpu_load_15min,
		last_boot, tcp_connections, logged_users, active_vnc_users, active_ssh_users,
		cpu_usage_percent, swap_used_mb, swap_total_mb, swap_percentage,
		net_rx_bytes, net_tx_bytes,
		cpu_iowait_percent, cpu_steal_percent, ram_available_mb, net_interface,
		procs_running, procs_blocked, procs_zombie, psi_cpu_some_avg60, psi_memory_some_avg60,
		psi_memory_full_avg60, psi_io_some_avg60, psi_io_full_avg60,
		boot_id, uptime_seconds, script_seconds, clock_skew_seconds,
		ecc_corrected, ecc_uncorrected, cpu_throttle_events, ecc_corrected_delta, cpu_throttle_delta,
		smart_cache_age_seconds,
		oom_kills, oom_kills_delta, swap_in_pages, swap_out_pages, major_faults, swap_in_pps, swap_out_pps,
		major_faults_ps, oom_last_at, oom_last_process, oom_last_user, file_handles_used, file_handles_max,
		reboot_required, reboot_reason, time_sync, time_synced, time_offset_ms
	) VALUES (
		%(server_name)s, %(virtual_cpus)s,
		%(ram_used)s, %(ram_total)s, %(ram_percentage)s, %(disk_used)s, %(disk_total)s,
		%(disk_percentage)s, %(cpu_load_1min)s, %(cpu_load_5min)s, %(cpu_load_15min)s,
		%(last_boot)s, %(tcp_connections)s, %(logged_users)s, %(active_vnc_users)s, %(active_ssh_users)s,
		%(cpu_usage_percent)s, %(swap_used_mb)s, %(swap_total_mb)s, %(swap_percentage)s,
		%(net_rx_bytes)s, %(net_tx_bytes)s,
		%(cpu_iowait_percent)s, %(cpu_steal_percent)s, %(ram_available_mb)s, %(net_interface)s,
		%(procs_running)s, %(procs_blocked)s, %(procs_zombie)s, %(psi_cpu_some_avg60)s, %(psi_memory_some_avg60)s,
		%(psi_memory_full_avg60)s, %(psi_io_some_avg60)s, %(psi_io_full_avg60)s,
		%(boot_id)s, %(uptime_seconds)s, %(script_seconds)s, %(clock_skew_seconds)s,
		%(ecc_corrected)s, %(ecc_uncorrected)s, %(cpu_throttle_events)s, %(ecc_corrected_delta)s, %(cpu_throttle_delta)s,
		%(smart_cache_age_seconds)s,
		%(oom_kills)s, %(oom_kills_delta)s, %(swap_in_pages)s, %(swap_out_pages)s, %(major_faults)s,
		%(swap_in_pps)s, %(swap_out_pps)s, %(major_faults_ps)s, %(oom_last_time)s, %(oom_last_process)s,
		%(oom_last_user)s, %(file_handles_used)s, %(file_handles_max)s, %(reboot_required)s, %(reboot_reason)s,
		%(time_sync)s, %(time_synced)s, %(time_offset_ms)s
	)
	"""

    try:
        with psycopg2.connect(**DB_CONFIG) as conn:
            with conn.cursor() as cursor:
                # Counters from a different boot are not comparable: no rates this run
                cursor.execute(f"""
					SELECT boot_id, {", ".join(RUN_COUNTERS)}, EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - timestamp))
					FROM server_metrics WHERE server_name = %s ORDER BY timestamp DESC LIMIT 1
				""", (metrics["server_name"],))
                row = cursor.fetchone()
                rebooted = bool(row and row[0] and metrics.get("boot_id") and row[0] != metrics["boot_id"])
                previous = None if not row else dict(zip(RUN_COUNTERS, row[1:-1]), seconds_ago=float(row[-1]))
                metrics.update(run_counter_deltas(previous, metrics, rebooted))
                metrics["oom_last_time"] = server_time(metrics.get("oom_last_at"), metrics.get("clock_skew_seconds"))
                cursor.execute(insert_query, metrics)
                store_inventory(cursor, metrics["server_name"], metrics)
                store_filesystems(cursor, metrics["server_name"], metrics.get("filesystems", []))
                for svc in metrics.get("services", []):
                    cursor.execute(
                        "INSERT INTO server_services (server_name, service, state, monitored) VALUES (%s, %s, %s, %s)",
                        (metrics["server_name"], svc["service"], svc["state"], bool(svc["monitored"])),
                    )
                store_sessions(cursor, metrics["server_name"], metrics.get("sessions", []))
                for mnt in metrics.get("mount_checks", []):
                    cursor.execute("""
						INSERT INTO server_mount_checks (server_name, name, state, mount_point, source, fstype)
						VALUES (%s, %s, %s, %s, %s, %s)
					""", (metrics["server_name"], mnt["name"], mnt["state"],
                          mnt["mount_point"] or None, mnt["source"] or None, mnt["fstype"] or None))
                store_counter_rows(cursor, metrics["server_name"], "server_disk_io", "device",
                                   ["name"], DISK_COUNTERS, disk_rates, metrics.get("block_devices", []),
                                   reset=rebooted)
                store_counter_rows(cursor, metrics["server_name"], "server_network", "interface",
                                   NETWORK_LABELS, NETWORK_COUNTERS + LINK_COUNTERS, network_rates,
                                   metrics.get("network", []), reset=rebooted)
                store_counter_rows(cursor, metrics["server_name"], "server_nfs", "mount_point",
                                   ["source"], NFS_COUNTERS, nfs_rates, metrics.get("nfs_mounts", []),
                                   reset=rebooted)
                store_gpus(cursor, metrics["server_name"], metrics)
                store_hardware(cursor, metrics["server_name"], metrics, reset=rebooted)
                conn.commit()
        logger.info(
            f"Successfully stored metrics in database for {metrics['server_name']}"
        )
    except Exception as e:
        logger.error(
            f"Database error storing metrics for {metrics['server_name']}: {e}"
        )
        raise


def record_collection_status(server_name: str, error: Optional[str] = None):
    """Record the outcome of a host-metrics attempt so the dashboard can say why a
    server is not reporting. `error` is shown to visitors: a short reason, never
    script names or stderr. Never raises: this must not mask the original failure."""
    try:
        with psycopg2.connect(**DB_CONFIG) as conn:
            with conn.cursor() as cursor:
                cursor.execute("""
					INSERT INTO server_collection_status
						(server_name, last_attempt_at, last_success_at, last_error)
					VALUES (%(name)s, CURRENT_TIMESTAMP,
						CASE WHEN %(error)s IS NULL THEN CURRENT_TIMESTAMP END, %(error)s)
					ON CONFLICT (server_name) DO UPDATE SET
						last_attempt_at = EXCLUDED.last_attempt_at,
						last_success_at = COALESCE(EXCLUDED.last_success_at,
						                           server_collection_status.last_success_at),
						last_error = EXCLUDED.last_error
				""", {"name": server_name,
                      "error": error})
                conn.commit()
    except Exception as e:
        logger.error(f"Could not record collection status for {server_name}: {e}")


def store_filesystems(cursor, server_name: str, filesystems: List[Dict]):
    """Append this run's per-mount capacity rows."""
    for fs in filesystems:
        cursor.execute("""
			INSERT INTO server_filesystems (server_name, mount_point, fstype, source, size_bytes,
				used_bytes, avail_bytes, use_percent, inodes_total, inodes_used, inode_percent,
				state, read_only, media)
			VALUES (%(server_name)s, %(mount_point)s, %(fstype)s, %(source)s, %(size_bytes)s,
				%(used_bytes)s, %(avail_bytes)s, %(use_percent)s, %(inodes_total)s, %(inodes_used)s,
				%(inode_percent)s, %(state)s, %(read_only)s, %(media)s)
		""", dict(fs, server_name=server_name))


# Since-boot counters on server_metrics -> (column for the change since the previous
# run, "delta" = growth or "rate" = average per second)
RUN_COUNTERS = {
    "ecc_corrected": ("ecc_corrected_delta", "delta"),
    "cpu_throttle_events": ("cpu_throttle_delta", "delta"),
    "oom_kills": ("oom_kills_delta", "delta"),
    "swap_in_pages": ("swap_in_pps", "rate"),
    "swap_out_pages": ("swap_out_pps", "rate"),
    "major_faults": ("major_faults_ps", "rate"),
}
NETWORK_LABELS = ["operstate", "speed_mbps", "duplex", "master", "mii_status"]


def run_counter_deltas(previous: Optional[Dict], metrics: Dict, rebooted: bool) -> Dict:
    """Growth (or per-second rate) of the RUN_COUNTERS since the previous run.

    previous: the previous run's counters plus seconds_ago, or None. Each is None after
    a reboot, on the first run, after a long gap or when either reading is unknown.
    """
    prev = None if rebooted else previous
    elapsed = previous["seconds_ago"] if previous else None
    result = {}
    for counter, (column, kind) in RUN_COUNTERS.items():
        d = counter_deltas(prev, metrics, elapsed, [counter])
        if d is None:
            result[column] = None
        else:
            result[column] = d[counter] if kind == "delta" else round(d[counter] / elapsed, 2)
    return result


def server_time(epoch: Optional[int], skew: Optional[int]) -> Optional[datetime]:
    """An epoch read from the server's clock, as the collector's local time."""
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch - (skew or 0))


GPU_COLUMNS = ["slot", "vendor_id", "device_id", "name", "driver", "memory_total_mb", "memory_used_mb",
               "util_percent", "mem_util_percent", "temperature_c", "power_w", "power_limit_w",
               "fan_percent", "pstate", "compute_mode", "ecc_uncorrected", "compute_cap", "smi_state"]
GPU_PROCESS_COLUMNS = ["slot", "pid", "username", "used_memory_mb", "process"]


def store_gpus(cursor, server_name: str, metrics: Dict):
    """Append this run's GPUs and the compute processes on them."""
    for table, columns, rows in (("server_gpus", GPU_COLUMNS, metrics.get("gpus", [])),
                                 ("server_gpu_processes", GPU_PROCESS_COLUMNS, metrics.get("gpu_processes", []))):
        for row in rows:
            cursor.execute(f"INSERT INTO {table} (server_name, {', '.join(columns)}) "
                           f"VALUES (%(server_name)s, {', '.join(f'%({c})s' for c in columns)})",
                           dict(row, server_name=server_name))


def ioerr_growth(prev: Optional[Dict], cur: Dict, elapsed: Optional[float]) -> Dict:
    d = counter_deltas(prev, cur, elapsed, ["ioerr_count"])
    return {"ioerr_delta": d["ioerr_count"] if d else None}


def store_hardware(cursor, server_name: str, metrics: Dict, reset: bool = False):
    """Append this run's RAID, disk-state, ext4-error and temperature rows."""
    for md in metrics.get("md_arrays", []):
        cursor.execute("""
			INSERT INTO server_md_arrays (server_name, array_name, level, state, raid_disks,
				degraded, failed, sync_action, sync_percent)
			VALUES (%(server_name)s, %(array)s, %(level)s, %(state)s, %(raid_disks)s,
				%(degraded)s, %(failed)s, %(sync_action)s, %(sync_percent)s)
		""", dict(md, server_name=server_name, sync_action=md["sync_action"] or None))
    store_counter_rows(cursor, server_name, "server_disk_state", "device",
                       ["model", "state", "iotimeout_count"], ["ioerr_count"], ioerr_growth,
                       metrics.get("disk_states", []), reset=reset)
    for fs in metrics.get("fs_errors", []):
        cursor.execute("""
			INSERT INTO server_fs_errors (server_name, device, name, errors_count, first_error_at, last_error_at)
			VALUES (%(server_name)s, %(device)s, %(name)s, %(errors_count)s, %(first_error_at)s, %(last_error_at)s)
		""", dict(fs, server_name=server_name))
    for t in metrics.get("temperatures", []):
        cursor.execute("""
			INSERT INTO server_temperatures (server_name, sensor_id, chip, sensor, temp_c, limit_c)
			VALUES (%(server_name)s, %(sensor_id)s, %(chip)s, %(sensor)s, %(temp_c)s, %(limit_c)s)
		""", dict(t, server_name=server_name))
    store_disk_health(cursor, server_name, metrics)


DISK_HEALTH_COLUMNS = ["device", "protocol", "model", "serial", "capacity_bytes", "rotation_rpm",
                       "exit_status", "health", "temperature_c", "power_on_hours", "power_cycles",
                       "reallocated", "pending", "offline_uncorrectable", "reported_uncorrect",
                       "crc_errors", "media_errors", "percentage_used", "available_spare",
                       "spare_threshold", "data_written_bytes"]


def store_disk_health(cursor, server_name: str, metrics: Dict):
    """Store the SMART cache's disks once per cache rewrite (it is read every run).

    observed_at uses the database clock (now minus the cache age), so server
    clock skew does not shift it.
    """
    written, age = metrics.get("smart_cache_written_at"), metrics.get("smart_cache_age_seconds")
    disks = metrics.get("disk_health", [])
    if not disks or written is None or age is None:
        return
    cursor.execute("SELECT MAX(cache_written_epoch) FROM server_disk_health WHERE server_name = %s",
                   (server_name,))
    row = cursor.fetchone()
    if row and row[0] == written:
        return
    columns = ["server_name", "cache_written_epoch", *DISK_HEALTH_COLUMNS]
    for disk in disks:
        values = dict(disk, server_name=server_name, cache_written_epoch=written, age=max(age, 0),
                      serial=disk["serial"] or None, model=disk["model"] or None,
                      protocol=disk["protocol"] or None)
        cursor.execute(f"INSERT INTO server_disk_health (observed_at, {', '.join(columns)}) "
                       f"VALUES (CURRENT_TIMESTAMP - %(age)s * INTERVAL '1 second', "
                       f"{', '.join(f'%({c})s' for c in columns)})", values)


def store_sessions(cursor, server_name: str, sessions: List[Dict]):
    """Append this run's open sessions. Rows share the server_metrics row's timestamp
    (same transaction), which is how the dashboard tells "none open" from "not collected"."""
    for sess in sessions:
        epoch = sess["started_epoch"]
        cursor.execute("""
			INSERT INTO server_sessions (server_name, kind, username, session, remote_host,
				started_at, idle_seconds, viewers)
			VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
		""", (server_name, sess["kind"], sess["username"], sess["session"] or None,
              sess["remote_host"] or None, datetime.fromtimestamp(epoch) if epoch else None,
              sess["idle_seconds"], sess["viewers"]))


def store_counter_rows(cursor, server_name: str, table: str, key: str, labels: List[str],
                       counters: List[str], rate_fn, rows: List[Dict], reset: bool = False):
    """Append counter rows, with rates computed against each key's previous row.

    reset: the server rebooted since the previous run, so there is no previous row.
    `table`, `key`, `labels` and `counters` are code constants, never user input.
    """
    if not rows:
        return
    cursor.execute(f"""
		SELECT DISTINCT ON ({key}) {key}, {", ".join(counters)},
			EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - timestamp))
		FROM {table}
		WHERE server_name = %s AND timestamp > CURRENT_TIMESTAMP - INTERVAL '1 day'
		ORDER BY {key}, timestamp DESC
	""", (server_name,))
    previous = {}
    for row in cursor.fetchall():
        previous[row[0]] = (dict(zip(counters, row[1:-1])), float(row[-1]))
    if reset:
        previous = {}

    for row in rows:
        prev, elapsed = previous.get(row[key], (None, None))
        values = dict(row, **rate_fn(prev, row, elapsed), server_name=server_name)
        columns = ["server_name", key, *labels, *counters, *rate_fn(None, row, None).keys()]
        cursor.execute(
            f"INSERT INTO {table} ({', '.join(columns)}) "
            f"VALUES ({', '.join(f'%({c})s' for c in columns)})",
            values,
        )


def store_top_users(server_name: str, top_users_dict: Dict):
    """Store the top users data in the PostgreSQL database.

    Every write refreshes `timestamp` (last observation). Disk is only replaced
    when this run measured it, so a skipped or timed-out scan keeps the old value.
    """
    top_users: List[Dict] = top_users_dict.get("top_users", [])
    usernames = [user["user"] for user in top_users]
    upsert_query = """
		INSERT INTO top_users (server_name, username, uid, cpu, mem, rss_kb, disk, disk_collected_at,
			process_count, top_process, last_login, full_name,
			io_read_bytes, io_write_bytes, io_read_bps, io_write_bps,
			cg_id, cg_cpu_usec, cg_mem_bytes, cg_io_read, cg_io_write,
			cpu_avg, io_read_avg_bps, io_write_avg_bps, timestamp)
		VALUES (%(server_name)s, %(user)s, %(uid)s, %(cpu)s, %(mem)s, %(rss_kb)s, %(disk)s,
			CASE WHEN %(disk_collected)s THEN CURRENT_TIMESTAMP END,
			%(process_count)s, %(top_process)s, %(last_login)s, %(full_name)s,
			%(io_read_bytes)s, %(io_write_bytes)s, %(io_read_bps)s, %(io_write_bps)s,
			%(cg_id)s, %(cg_cpu_usec)s, %(cg_mem_bytes)s, %(cg_io_read)s, %(cg_io_write)s,
			%(cpu_avg)s, %(io_read_avg_bps)s, %(io_write_avg_bps)s, CURRENT_TIMESTAMP)
		ON CONFLICT (server_name, username) DO UPDATE SET
			uid = EXCLUDED.uid,
			cpu = EXCLUDED.cpu,
			mem = EXCLUDED.mem,
			rss_kb = EXCLUDED.rss_kb,
			disk = CASE WHEN %(disk_collected)s THEN EXCLUDED.disk ELSE top_users.disk END,
			disk_collected_at = COALESCE(EXCLUDED.disk_collected_at, top_users.disk_collected_at),
			process_count = EXCLUDED.process_count,
			top_process = EXCLUDED.top_process,
			last_login = EXCLUDED.last_login,
			full_name = EXCLUDED.full_name,
			io_read_bytes = EXCLUDED.io_read_bytes,
			io_write_bytes = EXCLUDED.io_write_bytes,
			io_read_bps = EXCLUDED.io_read_bps,
			io_write_bps = EXCLUDED.io_write_bps,
			cg_id = EXCLUDED.cg_id,
			cg_cpu_usec = EXCLUDED.cg_cpu_usec,
			cg_mem_bytes = EXCLUDED.cg_mem_bytes,
			cg_io_read = EXCLUDED.cg_io_read,
			cg_io_write = EXCLUDED.cg_io_write,
			cpu_avg = EXCLUDED.cpu_avg,
			io_read_avg_bps = EXCLUDED.io_read_avg_bps,
			io_write_avg_bps = EXCLUDED.io_write_avg_bps,
			timestamp = EXCLUDED.timestamp
	"""
    try:
        with psycopg2.connect(**DB_CONFIG) as conn:
            with conn.cursor() as cursor:
                previous = previous_cgroup_counters(cursor, server_name)
                for user in top_users:
                    row = dict(user, server_name=server_name)
                    row.update(user_cgroup_rates(previous, user))
                    row["disk_collected"] = user["disk"] is not DISK_NOT_COLLECTED
                    if not row["disk_collected"]:
                        row["disk"] = None
                    cursor.execute(upsert_query, row)
                    # The average also catches jobs that ran between two samples
                    if (row["cpu"] >= HISTORY_MIN_CPU or (row["cpu_avg"] or 0) >= HISTORY_MIN_CPU
                            or row["rss_kb"] >= HISTORY_MIN_RSS_KB
                            or (row["io_read_bps"] or 0) + (row["io_write_bps"] or 0) >= HISTORY_MIN_IO_BPS):
                        cursor.execute("""
							INSERT INTO top_users_history (server_name, uid, username, cpu, cpu_avg, mem, rss_kb,
								process_count, top_process, io_read_bps, io_write_bps)
							VALUES (%(server_name)s, %(uid)s, %(user)s, %(cpu)s, %(cpu_avg)s, %(mem)s, %(rss_kb)s,
								%(process_count)s, %(top_process)s, %(io_read_bps)s, %(io_write_bps)s)
						""", row)
                # Remove users not in the current top_users list
                if usernames:
                    delete_query = f"""
						DELETE FROM top_users WHERE server_name = %s AND username NOT IN ({", ".join(["%s"] * len(usernames))})
					"""
                    cursor.execute(delete_query, [server_name] + usernames)
                else:
                    delete_query = "DELETE FROM top_users WHERE server_name = %s"
                    cursor.execute(delete_query, (server_name,))
                conn.commit()
        logger.info(f"Successfully stored top users in database for {server_name}")
    except Exception as e:
        logger.error(f"Database error storing top users for {server_name}: {e}")
        raise


CGROUP_COUNTERS = ["cg_id", "cg_cpu_usec", "cg_io_read", "cg_io_write"]


def previous_cgroup_counters(cursor, server_name: str) -> Dict:
    """{username: (counters, seconds since stored)} from the rows this run replaces."""
    cursor.execute(f"""
		SELECT username, {", ".join(CGROUP_COUNTERS)}, EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - timestamp))
		FROM top_users WHERE server_name = %s AND cg_id IS NOT NULL
	""", (server_name,))
    return {row[0]: (dict(zip(CGROUP_COUNTERS, row[1:-1])), float(row[-1])) for row in cursor.fetchall()}


def user_cgroup_rates(previous: Dict, user: Dict) -> Dict:
    prev, elapsed = previous.get(user["user"], (None, None))
    return cgroup_rates(prev, user, elapsed)


def read_license_config() -> Dict:
    """License query settings; empty dict when license collection is not configured.

    LICENSE_QUERY_SERVER   name of a monitored server (SERVER{n}_NAME) with the vendor
                           tools installed; the report runs there over SSH
    LICENSE_CADENCE_SERVER / LICENSE_SYNOPSYS_SERVER   port@host specs
    LICENSE_CADENCE_LMUTIL / LICENSE_SYNOPSYS_LMUTIL   absolute lmutil paths on that server
    """
    host = os.getenv("LICENSE_QUERY_SERVER")
    if not host:
        return {}
    options = {
        "--cadence-server": os.getenv("LICENSE_CADENCE_SERVER"),
        "--synopsys-server": os.getenv("LICENSE_SYNOPSYS_SERVER"),
        "--cadence-lmutil": os.getenv("LICENSE_CADENCE_LMUTIL"),
        "--synopsys-lmutil": os.getenv("LICENSE_SYNOPSYS_LMUTIL"),
    }
    args = ["--expiry"]
    for option, value in options.items():
        if value:
            args += [option, value]
    return {"host": host, "args": args}


def collect_licenses() -> bool:
    """Query the license servers once and store one snapshot per vendor."""
    config = read_license_config()
    if not config:
        logger.info("License collection not configured (LICENSE_QUERY_SERVER unset); skipping")
        return True
    servers = readServerList()
    query_server = next((s for s in servers if s["name"] == config["host"]), None)
    if query_server is None:
        logger.error(f"LICENSE_QUERY_SERVER={config['host']} is not one of the configured servers")
        return False
    try:
        # Exit 1 = a vendor query reported errors; the parser judges each vendor's status
        report = run_remote_script(query_server, "LicenseUsage.sh", config["args"],
                                   LICENSE_TIMEOUT_SECONDS, accept_status=(0, 1))
    except CollectionError as e:
        logger.error(f"License query failed: {e}")
        store_failed_license_query(config["host"], str(e))
        return False

    snapshots = parse_license_report(report)
    if not snapshots:
        logger.error("License report contained no vendor sections")
        store_failed_license_query(config["host"], "report contained no vendor sections")
        return False
    store_license_snapshots(snapshots, servers, config["host"])
    for snap in snapshots:
        log = logger.info if snap["status"] == "ok" else logger.warning
        log(f"License {snap['vendor']}: {snap['status']}, "
            f"{sum(f['in_use'] or 0 for f in snap['features'])} in use, "
            f"{len(snap['checkouts'])} checkouts" + (f" ({snap['error']})" if snap["error"] else ""))
    return any(s["status"] != "failed" for s in snapshots)


def store_failed_license_query(query_host: str, error: str):
    with psycopg2.connect(**DB_CONFIG) as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO license_snapshots (vendor, status, error, query_host) VALUES ('all', 'failed', %s, %s)",
                (error[:2000], query_host),
            )


def store_license_snapshots(snapshots: List[Dict], servers: List[Dict], query_host: str):
    with psycopg2.connect(**DB_CONFIG) as conn:
        with conn.cursor() as cursor:
            for snap in snapshots:
                features = snap["features"]
                cursor.execute("""
					INSERT INTO license_snapshots (vendor, endpoint, status, daemon_status, error,
						features_total, features_counted, features_error, licenses_in_use, query_host)
					VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id
				""", (snap["vendor"], snap["endpoint"], snap["status"], snap["daemon_status"],
                      snap["error"], len(features),
                      sum(f["in_use"] is not None for f in features),
                      sum(bool(f["error"]) for f in features),
                      sum(f["in_use"] or 0 for f in features), query_host))
                snapshot_id = cursor.fetchone()[0]
                if snap.get("expiries") is not None:  # None = not read: keep the last good list
                    cursor.execute("DELETE FROM license_expiry WHERE vendor = %s AND endpoint = %s",
                                   (snap["vendor"], snap["endpoint"]))
                    for e in snap["expiries"]:
                        cursor.execute("""
							INSERT INTO license_expiry (vendor, endpoint, feature, daemon, version,
								licenses, expires, permanent)
							VALUES (%(vendor)s, %(endpoint)s, %(feature)s, %(daemon)s, %(version)s,
								%(licenses)s, %(expires)s, %(permanent)s)
						""", dict(e, vendor=snap["vendor"], endpoint=snap["endpoint"]))
                if snap["status"] == "failed":
                    continue  # keep the last good feature state

                for f in features:
                    cursor.execute("""
						INSERT INTO license_features (vendor, endpoint, feature, issued, in_use, error,
							version, expiry, observed_at)
						VALUES (%(vendor)s, %(endpoint)s, %(feature)s, %(issued)s, %(in_use)s, %(error)s,
							%(version)s, %(expiry)s, CURRENT_TIMESTAMP)
						ON CONFLICT (vendor, endpoint, feature) DO UPDATE SET
							issued = EXCLUDED.issued, in_use = EXCLUDED.in_use, error = EXCLUDED.error,
							version = COALESCE(EXCLUDED.version, license_features.version),
							expiry = COALESCE(EXCLUDED.expiry, license_features.expiry),
							observed_at = EXCLUDED.observed_at
					""", dict(f, vendor=snap["vendor"], endpoint=snap["endpoint"]))
                    if f["in_use"]:
                        cursor.execute("""
							INSERT INTO license_usage_history (snapshot_id, vendor, feature, issued, in_use)
							VALUES (%s, %s, %s, %s, %s)
						""", (snapshot_id, snap["vendor"], f["feature"], f["issued"], f["in_use"]))
                # Features no longer served by this endpoint
                cursor.execute("""
					DELETE FROM license_features WHERE vendor = %s AND endpoint = %s
					AND observed_at < CURRENT_TIMESTAMP - INTERVAL '7 days'
				""", (snap["vendor"], snap["endpoint"]))

                for c in snap["checkouts"]:
                    cursor.execute("""
						INSERT INTO license_checkouts (snapshot_id, vendor, feature, username, client_host,
							server_name, display, version, server_host, server_port, handle,
							start_raw, start_at, licenses)
						VALUES (%(snapshot_id)s, %(vendor)s, %(feature)s, %(username)s, %(client_host)s,
							%(server_name)s, %(display)s, %(version)s, %(server_host)s, %(server_port)s,
							%(handle)s, %(start_raw)s, %(start_at)s, %(licenses)s)
					""", dict(c, snapshot_id=snapshot_id, vendor=snap["vendor"],
                              server_name=match_server(c["client_host"], servers)))
            conn.commit()
    logger.info("Stored license snapshots")


def readServerList() -> List[Dict]:
    """Read server configurations from environment variables."""
    servers = []
    for i in range(1, 10):
        server_name = os.getenv(f"SERVER{i}_NAME")
        if not server_name:
            continue
        logger.debug(f"Server {i} ({server_name}) found in environment variables")
        servers.append(
            {
                "name": server_name,
                "host": os.getenv(f"SERVER{i}_HOST"),
                "ip": os.getenv(f"SERVER{i}_IP"),
                "username": os.getenv(f"SERVER{i}_USERNAME"),
                "password": os.getenv(f"SERVER{i}_PASSWORD"),
                "key_file": os.getenv(f"SERVER{i}_KEY_FILE"),
            }
        )
    return servers


def cleanup_old_data():
    """Remove data older than the retention period from the database."""
    try:
        logger.info(
            f"Starting data retention cleanup (removing data older than {data_retention_days} days)"
        )

        with psycopg2.connect(**DB_CONFIG) as conn:
            with conn.cursor() as cursor:
                deleted = {}
                for table in RETENTION_TABLES:
                    cursor.execute(
                        f"DELETE FROM {table} WHERE timestamp < NOW() - %s * INTERVAL '1 day'",
                        (data_retention_days,),
                    )
                    deleted[table] = cursor.rowcount
                conn.commit()

                logger.info("Data retention cleanup completed:")
                for table, count in deleted.items():
                    logger.info(f"  - Removed {count} {table} records")

                if any(deleted.values()):
                    # Run VACUUM to reclaim disk space
                    conn.autocommit = True
                    cursor.execute(f"VACUUM ANALYZE {', '.join(RETENTION_TABLES)}")
                    conn.autocommit = False
                    logger.info("Database vacuum completed to reclaim disk space")

    except Exception as e:
        logger.error(f"Error during data retention cleanup: {e}")
        raise


def run_single_collection_cycle(collect_disk_usage=False, run_cleanup=False):
    """Run a single data collection cycle for all servers."""
    try:
        # Initialize the database
        init_db()
        logger.info("Database initialized successfully")

        # Get server list
        server_list = readServerList()
        if not server_list:
            logger.error("No servers found in environment variables. Exiting.")
            return False

        logger.info(f"Found {len(server_list)} servers to monitor:")
        for server in server_list:
            logger.info(f"  - {server['name']} ({server['ip']})")

        # Run data retention cleanup if requested
        if run_cleanup:
            logger.info("Running data retention cleanup...")
            try:
                cleanup_old_data()
            except Exception as e:
                logger.error(f"Data retention cleanup failed: {e}")

        # Collect data from all servers. Host metrics and per-user data are
        # stored independently so a slow or failing user scan keeps host data.
        success_count = 0
        for server in server_list:
            top_users, user_error = None, None
            try:
                if collect_disk_usage:
                    metrics = run_monitoring_script(server)
                else:
                    metrics, top_users, user_error = collect_server(server)
                metrics["server_name"] = server["name"]
                store_metrics(metrics)
                success_count += 1
                record_collection_status(server["name"])
            except (CollectionError, ParseError) as e:
                logger.error(f"Host metrics failed for {server['name']}: {e}")
                record_collection_status(
                    server["name"],
                    e.reason if isinstance(e, CollectionError) else "Server returned unreadable data")
                continue  # unreachable or broken: skip the per-user run as well
            except Exception as e:
                logger.error(f"Error storing host metrics for {server['name']}: {e}", exc_info=True)
                record_collection_status(server["name"], "Collected data could not be saved")
                continue

            try:
                if user_error:
                    raise user_error
                if top_users is None:
                    top_users = get_top_users(server, collect_disk_usage)
                store_top_users(server["name"], top_users)
                logger.info(f"Successfully collected data for {server['name']}")
            except (CollectionError, ParseError) as e:
                logger.error(f"Per-user data failed for {server['name']}: {e}")
            except Exception as e:
                logger.error(f"Error storing per-user data for {server['name']}: {e}", exc_info=True)

        logger.info(
            f"Collection cycle completed. Successfully processed {success_count}/{len(server_list)} servers."
        )
        return success_count > 0

    except Exception as e:
        logger.critical(f"Critical error in collection cycle: {e}")
        logger.debug("Collection cycle traceback:", exc_info=True)
        return False


def main_continuous():
    """Run in continuous mode with periodic data collection."""
    try:
        logger.info("=" * 50)
        logger.info("Starting DataCollection Backend Service (Continuous Mode)")
        logger.info(f"Data collection interval: {data_collection_interval} minutes")
        logger.info(
            f"User disk data collection interval: {user_disk_data_interval} cycles"
        )
        logger.info(f"Data retention period: {data_retention_days} days")
        logger.info(f"Retention cleanup interval: {retention_cleanup_interval} cycles")
        logger.info("=" * 50)

        disk_data_counter: int = 0
        cleanup_counter: int = 0

        # Run initial setup and cleanup
        run_single_collection_cycle(collect_disk_usage=False, run_cleanup=True)

        logger.info("Starting continuous monitoring loop...")
        while True:
            # Handle periodic tasks
            logger.debug(
                f"Starting monitoring cycle (disk data counter: {disk_data_counter}, cleanup counter: {cleanup_counter})"
            )

            # Determine if we should collect disk usage this cycle
            collect_disk_usage = disk_data_counter >= user_disk_data_interval
            if collect_disk_usage:
                disk_data_counter = 0
                logger.debug("This cycle will collect disk usage data for users")
            else:
                disk_data_counter += 1

            # Determine if we should run cleanup this cycle
            run_cleanup = cleanup_counter >= retention_cleanup_interval
            if run_cleanup:
                cleanup_counter = 0
            else:
                cleanup_counter += 1

            # Run collection cycle
            run_single_collection_cycle(
                collect_disk_usage=collect_disk_usage, run_cleanup=run_cleanup
            )

            logger.debug(
                f"Monitoring cycle completed. Sleeping for {data_collection_interval} minutes..."
            )
            time.sleep(60 * data_collection_interval)

    except Exception as e:
        logger.critical(f"Critical error in continuous mode: {e}")
        logger.debug("Continuous mode traceback:", exc_info=True)
        raise


def main_scheduled():
    """Run in scheduled mode for single execution."""
    logger.info("=" * 50)
    logger.info("Starting DataCollection Backend Service (Scheduled Mode)")
    logger.info(f"Data retention period: {data_retention_days} days")
    logger.info("=" * 50)

    # Determine what to do based on environment variables
    collect_disk_usage = os.getenv("COLLECT_DISK_USAGE", "false").lower() == "true"
    run_cleanup = os.getenv("RUN_CLEANUP", "false").lower() == "true"

    logger.info(
        f"Collection mode: disk_usage={collect_disk_usage}, cleanup={run_cleanup}"
    )

    # Run single collection cycle
    success = run_single_collection_cycle(
        collect_disk_usage=collect_disk_usage, run_cleanup=run_cleanup
    )

    if success:
        logger.info("Scheduled execution completed successfully.")
        return 0
    else:
        logger.error("Scheduled execution completed with errors.")
        return 1


if __name__ == "__main__":
    # Determine execution mode based on environment variables
    mode = os.getenv("EXECUTION_MODE", "continuous").lower()

    if os.getenv("LICENSES_ONLY") == "true":
        # License snapshot only (scheduled separately from host metrics)
        try:
            init_db()
            exit(0 if collect_licenses() else 1)
        except Exception as e:
            logger.error(f"License collection failed: {e}", exc_info=True)
            exit(1)

    elif os.getenv("CLEANUP_ONLY") == "true":
        # Legacy cleanup-only mode
        logger.info("Running in cleanup-only mode")
        try:
            init_db()
            cleanup_old_data()
            logger.info("Cleanup completed successfully. Exiting.")
            exit(0)
        except Exception as e:
            logger.error(f"Cleanup failed: {e}")
            exit(1)

    elif mode == "scheduled":
        # Scheduled execution mode - runs once then exits
        exit_code = main_scheduled()
        exit(exit_code)

    elif mode == "continuous":
        # Continuous execution mode (default) - runs forever
        main_continuous()

    else:
        logger.error(
            f"Unknown execution mode: {mode}. Valid modes: continuous, scheduled"
        )
        exit(1)
