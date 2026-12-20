#!/usr/bin/env python3
"""
Unified Flask Application
Khalifa University Server Monitoring Dashboard
Combines API backend and Frontend dashboard in one application
Following Single Responsibility Principle and KU Brand Guidelines 2020
"""
from flask import Flask, render_template, jsonify, request
from flask_cors import CORS
import psycopg2
import logging
import os
from dotenv import load_dotenv
from datetime import datetime, timedelta
from decimal import Decimal
import requests

from flask_config import Config, KU_COLORS, DASHBOARD_CONFIG, FONTS, PERFORMANCE_THRESHOLDS
from blueprints.dashboard import dashboard_bp
from utils.insights import (SEVERITY_ORDER, STALE_AFTER_MINUTES, build_attention_items,
                            build_license_items, format_held, gpu_summary, hardware_profile,
                            license_validity, rank_placement)
from utils.server_page import (build_capacity, build_fleet, build_sessions, configured_servers,
                               resolve_server, server_status, top_accounts)

# Load environment variables
load_dotenv(".env")

# Database configuration
DB_CONFIG = {
    "host": "postgres",
    "user": "postgres",
    "password": os.getenv("POSTGRES_PASSWORD"),
    "database": "server_db",
}

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


def get_db_connection():
    """Get database connection."""
    try:
        return psycopg2.connect(**DB_CONFIG)
    except Exception as e:
        logger.error(f"Database connection error: {e}")
        raise


# Newest server_metrics row per server (one row even when timestamps tie)
# Kept once per server in server_inventory, not per run (see _with_inventory)
INVENTORY_COLUMNS = ("architecture", "operating_system", "physical_cpus", "cpu_vendor", "cpu_model",
                     "cpu_base_mhz", "cpu_max_mhz", "l3_cache_kb", "isa_level", "cpu_extensions",
                     "virtual_machine", "kernel_release", "glibc_version", "nofile_soft", "nofile_hard",
                     "nproc_soft", "edac_loaded", "mem_type", "mem_speed_mts", "mem_rated_mts", "mem_ecc",
                     "mem_ecc_dimms", "dimms_populated", "dimm_slots", "gpu_driver_version", "gpu_cuda_version")


def placement_requirements(args) -> dict:
    """Job requirements from query parameters: min_isa (1-4), ecc (1/true), gpu (1/true:
    an NVIDIA GPU CUDA can use), min_free_ram_gb. Anything missing or malformed is no requirement."""
    req = {}
    try:
        isa = int(args.get("min_isa", 0))
        if 1 <= isa <= 4:
            req["min_isa_level"] = isa
    except ValueError:
        pass
    if args.get("ecc", "").lower() in ("1", "true", "yes"):
        req["ecc"] = True
    if args.get("gpu", "").lower() in ("1", "true", "yes"):
        req["gpu"] = True
    try:
        ram = float(args.get("min_free_ram_gb", 0))
        if 0 < ram < 1e6:
            req["min_free_ram_gb"] = ram
    except ValueError:
        pass
    return req

LATEST_METRICS_SQL = """
SELECT DISTINCT ON (server_name) *
FROM server_metrics
ORDER BY server_name, timestamp DESC
"""


def create_app(config_class=Config):
    """
    Application factory pattern for creating Flask app
    Combines API backend and dashboard frontend
    """
    app = Flask(__name__)
    app.config.from_object(config_class)

    # Enable CORS
    CORS(app)

    # Register dashboard blueprint
    app.register_blueprint(dashboard_bp)

    # Static files are cached for a year in production, so version every
    # url_for('static', ...) by file mtime: a changed file gets a new URL.
    @app.url_defaults
    def static_cache_buster(endpoint, values):
        if endpoint == "static" and "filename" in values:
            path = os.path.join(app.static_folder, values["filename"])
            if os.path.isfile(path):
                values["v"] = int(os.stat(path).st_mtime)

    # Inject global template variables
    @app.context_processor
    def inject_globals():
        """Inject KU brand colors and config into all templates"""
        return {
            'KU_COLORS': KU_COLORS,
            'DASHBOARD_CONFIG': DASHBOARD_CONFIG,
            'FONTS': FONTS,
        }

    # ==========================================
    # API Endpoints (formerly in api.py)
    # ==========================================

    @app.route('/health')
    @app.route('/api/health')
    def health_check():
        """Health check endpoint"""
        return jsonify({
            'status': 'healthy',
            'service': 'unified-dashboard',
            'timestamp': datetime.now().isoformat()
        })

    @app.route("/api/health/<server_name>", methods=["GET"])
    def get_server_health(server_name: str):
        """Get server health for a specific server."""
        ip_address_name = None
        for name, value in os.environ.items():
            if server_name in value:
                ip_address_name = name.split("_")[0] + "_IP"
                break
        server_ip = os.getenv(ip_address_name)
        if not server_ip:
            return jsonify(
                {"success": False, "error": f"No IP address found for {server_name}"}
            ), 404
        try:
            response = requests.get(f"http://{server_ip}", timeout=5)
            if response.status_code == 200:
                return jsonify(
                    {
                        "success": True,
                        "data": {
                            "server_name": server_name,
                            "ip_address": server_ip,
                            "timestamp": datetime.now().isoformat(),
                        },
                    }
                )
            else:
                return jsonify(
                    {"success": False, "error": f"Server {server_name} is not responding"}
                ), 500
        except Exception as e:
            return jsonify(
                {"success": False, "error": f"Error checking server health: {e}"}
            ), 500

    @app.route("/api/servers/metrics/latest", methods=["GET"])
    def get_latest_server_metrics():
        """Get the latest server metrics for all servers."""
        conn = None
        cursor = None
        try:
            conn = get_db_connection()
            cursor = conn.cursor()

            metrics = _with_inventory(cursor, _fetch_dicts(cursor, LATEST_METRICS_SQL))
            addresses = {s["name"]: s for s in configured_servers()}

            # Convert datetime objects to ISO format strings
            for metric in metrics:
                configured = addresses.get(metric["server_name"], {})
                metric["host"] = configured.get("host")
                metric["ip_address"] = configured.get("ip")
                if "timestamp" in metric and metric["timestamp"]:
                    metric["timestamp"] = metric["timestamp"].isoformat()
                metric["hardware"] = hardware_profile(metric)

            return jsonify({"success": True, "data": metrics, "count": len(metrics)})
        except Exception as e:
            logger.error(f"Error fetching latest server metrics: {e}")
            return jsonify({"success": False, "error": str(e)}), 500
        finally:
            if cursor:
                cursor.close()
            if conn:
                conn.close()

    @app.route("/api/servers/<server_name>/metrics/historical", methods=["GET"])
    @app.route("/api/servers/<server_name>/metrics/historical/<int:hours>", methods=["GET"])
    def get_historical_metrics(server_name, hours=24):
        """Get historical metrics for a specific server. Up to 90 days."""
        hours = max(1, min(hours, 90 * 24))
        conn = None
        cursor = None
        try:
            conn = get_db_connection()
            cursor = conn.cursor()

            query = """
            SELECT timestamp, ram_percentage, disk_percentage, cpu_load_1min,
                   cpu_load_5min, cpu_load_15min, tcp_connections, logged_users,
                   cpu_usage_percent, swap_used_mb, swap_total_mb, swap_percentage,
                   net_rx_bytes, net_tx_bytes
            FROM server_metrics
            WHERE server_name = %s AND timestamp > NOW() - %s * INTERVAL '1 hour'
            ORDER BY timestamp
            """

            cursor.execute(query, (server_name, hours))
            columns = [desc[0] for desc in cursor.description]
            metrics = [dict(zip(columns, row)) for row in cursor.fetchall()]

            # Convert datetime objects to ISO format strings
            for metric in metrics:
                if "timestamp" in metric and metric["timestamp"]:
                    metric["timestamp"] = metric["timestamp"].isoformat()

            return jsonify(
                {
                    "success": True,
                    "data": metrics,
                    "server_name": server_name,
                    "hours": hours,
                    "count": len(metrics),
                }
            )
        except Exception as e:
            logger.error(f"Error fetching historical metrics for {server_name}: {e}")
            return jsonify({"success": False, "error": str(e)}), 500
        finally:
            if cursor:
                cursor.close()
            if conn:
                conn.close()

    @app.route("/api/users/top", methods=["GET"])
    def get_top_users():
        """Get top users data from all servers."""
        conn = None
        cursor = None
        try:
            conn = get_db_connection()
            cursor = conn.cursor()

            query = """
            SELECT server_name, username, COALESCE(cpu_avg, cpu) AS cpu, cpu AS cpu_sample, cpu_avg, mem, disk, process_count,
                   top_process, last_login, full_name, timestamp,
                   rss_kb, io_read_bps, io_write_bps, disk_collected_at
            FROM top_users
            ORDER BY server_name, COALESCE(cpu_avg, cpu) DESC
            """

            cursor.execute(query)
            columns = [desc[0] for desc in cursor.description]
            users = [dict(zip(columns, row)) for row in cursor.fetchall()]

            # Licenses each account holds, from the latest successful license
            # snapshot. A checkout from an unmonitored host goes on every row of
            # that user (with its client host); otherwise on the matching server.
            _, _, checkouts = _current_licenses(cursor)
            now = datetime.now()
            held = {}
            for c in checkouts:
                minutes = (now - c["start_at"]).total_seconds() / 60 if c["start_at"] else None
                held.setdefault(c["username"].lower(), []).append({
                    "feature": c["feature"], "vendor": c["vendor"], "server_name": c["server_name"],
                    "client_host": c["client_host"], "licenses": c["licenses"],
                    "start_at": c["start_at"].isoformat() if c["start_at"] else None,
                    "start_raw": c["start_raw"],
                    "held": format_held(c["start_at"], now),
                    "held_minutes": round(minutes) if minutes is not None else None,
                })

            # Convert datetime objects to ISO format strings
            for user in users:
                for key in ("timestamp", "last_login", "disk_collected_at"):
                    if user.get(key):
                        user[key] = user[key].isoformat()
                user["licenses"] = [
                    lic for lic in held.get((user["username"] or "").lower(), [])
                    if lic["server_name"] in (None, user["server_name"])
                ]

            return jsonify({"success": True, "data": users, "count": len(users)})
        except Exception as e:
            logger.error(f"Error fetching top users: {e}")
            return jsonify({"success": False, "error": str(e)}), 500
        finally:
            if cursor:
                cursor.close()
            if conn:
                conn.close()

    @app.route("/api/users/top/<server_name>", methods=["GET"])
    def get_top_users_by_server(server_name):
        """Get top users data for a specific server."""
        conn = None
        cursor = None
        try:
            conn = get_db_connection()
            cursor = conn.cursor()

            query = """
            SELECT username, COALESCE(cpu_avg, cpu) AS cpu, cpu AS cpu_sample, cpu_avg, mem, disk, process_count,
                   top_process, last_login, full_name, timestamp
            FROM top_users
            WHERE server_name = %s
            ORDER BY COALESCE(cpu_avg, cpu) DESC
            """

            cursor.execute(query, (server_name,))
            columns = [desc[0] for desc in cursor.description]
            users = [dict(zip(columns, row)) for row in cursor.fetchall()]

            # Convert datetime objects to ISO format strings
            for user in users:
                if "timestamp" in user and user["timestamp"]:
                    user["timestamp"] = user["timestamp"].isoformat()
                if "last_login" in user and user["last_login"]:
                    user["last_login"] = user["last_login"].isoformat()

            return jsonify(
                {
                    "success": True,
                    "data": users,
                    "server_name": server_name,
                    "count": len(users),
                }
            )
        except Exception as e:
            logger.error(f"Error fetching top users for {server_name}: {e}")
            return jsonify({"success": False, "error": str(e)}), 500
        finally:
            if cursor:
                cursor.close()
            if conn:
                conn.close()

    @app.route("/api/servers/list", methods=["GET"])
    def get_server_list():
        """Get list of available servers."""
        conn = None
        cursor = None
        try:
            conn = get_db_connection()
            cursor = conn.cursor()

            query = """
            SELECT DISTINCT server_name
            FROM server_metrics
            ORDER BY server_name
            """

            cursor.execute(query)
            servers = [row[0] for row in cursor.fetchall()]

            return jsonify({"success": True, "data": servers, "count": len(servers)})
        except Exception as e:
            logger.error(f"Error fetching server list: {e}")
            return jsonify({"success": False, "error": str(e)}), 500
        finally:
            if cursor:
                cursor.close()
            if conn:
                conn.close()

    @app.route("/api/servers/<server_name>/status", methods=["GET"])
    def get_server_status(server_name):
        """Get current status for a specific server."""
        conn = None
        cursor = None
        try:
            conn = get_db_connection()
            cursor = conn.cursor()

            query = """
            SELECT *
            FROM server_metrics
            WHERE server_name = %s
            ORDER BY timestamp DESC
            LIMIT 1
            """

            cursor.execute(query, (server_name,))
            columns = [desc[0] for desc in cursor.description]
            result = cursor.fetchone()

            if not result:
                return jsonify(
                    {"success": False, "error": f"No data found for server {server_name}"}
                ), 404

            metric = _with_inventory(cursor, [dict(zip(columns, result))])[0]

            # Convert datetime objects to ISO format strings
            if "timestamp" in metric and metric["timestamp"]:
                metric["timestamp"] = metric["timestamp"].isoformat()

            # Determine server status
            ram_percentage = metric.get("ram_percentage", 0)
            disk_percentage = metric.get("disk_percentage", 0)
            cpu_load = float(metric.get("cpu_load_5min", 0))
            cpu_usage = metric.get("cpu_usage_percent")
            swap_percentage = metric.get("swap_percentage", 0) or 0

            # Use actual CPU utilization if available, otherwise fall back to load heuristic
            cpu_high = (float(cpu_usage) > 85) if cpu_usage is not None else (cpu_load > 5)

            if datetime.now() - datetime.fromisoformat(metric["timestamp"]) > timedelta(
                minutes=STALE_AFTER_MINUTES
            ):
                status = "offline"
            elif ram_percentage > 90 or disk_percentage > 90 or cpu_high or swap_percentage > 90:
                status = "warning"
            else:
                status = "online"

            metric["status"] = status

            return jsonify({"success": True, "data": metric})
        except Exception as e:
            logger.error(f"Error fetching server status for {server_name}: {e}")
            return jsonify({"success": False, "error": str(e)}), 500
        finally:
            if cursor:
                cursor.close()
            if conn:
                conn.close()

    @app.route("/api/system/overview", methods=["GET"])
    def get_system_overview():
        """Get system overview statistics."""
        conn = None
        cursor = None
        try:
            conn = get_db_connection()
            cursor = conn.cursor()

            # Get latest metrics for all servers
            metrics = _with_inventory(cursor, _fetch_dicts(cursor, LATEST_METRICS_SQL))

            # Calculate statistics
            total_servers = len(metrics)
            online_servers = 0
            warning_servers = 0
            offline_servers = 0

            total_cpu_load = 0
            total_cpu_usage = 0
            cpu_usage_count = 0
            total_ram_usage = 0
            total_disk_usage = 0
            total_swap_usage = 0
            total_users = 0
            total_rx_bytes = 0
            total_tx_bytes = 0

            for metric in metrics:
                ram_percentage = metric.get("ram_percentage", 0)
                disk_percentage = metric.get("disk_percentage", 0)
                cpu_load = float(metric.get("cpu_load_5min", 0))
                cpu_usage = metric.get("cpu_usage_percent")
                swap_percentage = metric.get("swap_percentage", 0) or 0

                cpu_high = (float(cpu_usage) > 85) if cpu_usage is not None else (cpu_load > 5)

                # Offline when no data within the stale window
                timestamp = metric.get("timestamp")
                if (
                    timestamp
                    and (datetime.now() - timestamp).total_seconds() > STALE_AFTER_MINUTES * 60
                ):
                    offline_servers += 1
                elif ram_percentage > 90 or disk_percentage > 90 or cpu_high or swap_percentage > 90:
                    warning_servers += 1
                else:
                    online_servers += 1

                # Accumulate totals
                total_cpu_load += cpu_load
                if cpu_usage is not None:
                    total_cpu_usage += float(cpu_usage)
                    cpu_usage_count += 1
                total_ram_usage += ram_percentage
                total_disk_usage += disk_percentage
                total_swap_usage += swap_percentage
                total_users += metric.get("logged_users", 0)
                total_rx_bytes += int(metric.get("net_rx_bytes") or 0)
                total_tx_bytes += int(metric.get("net_tx_bytes") or 0)

            # Calculate averages
            avg_cpu_load = total_cpu_load / total_servers if total_servers > 0 else 0
            avg_cpu_usage = total_cpu_usage / cpu_usage_count if cpu_usage_count > 0 else None
            avg_ram = total_ram_usage / total_servers if total_servers > 0 else 0
            avg_disk = total_disk_usage / total_servers if total_servers > 0 else 0
            avg_swap = total_swap_usage / total_servers if total_servers > 0 else 0

            # Get historical data for trends
            trend_query = """
            SELECT
                COUNT(DISTINCT server_name) as server_count,
                AVG(cpu_usage_percent) as avg_cpu_usage,
                AVG(cpu_load_5min) as avg_cpu_load,
                AVG(ram_percentage) as avg_ram
            FROM server_metrics
            WHERE timestamp > NOW() - INTERVAL '48 hours'
            AND timestamp <= NOW() - INTERVAL '24 hours'
            """

            cursor.execute(trend_query)
            prev_stats = cursor.fetchone()

            # Calculate trends
            server_trend = "stable"
            cpu_trend = "stable"
            ram_trend = "stable"

            if prev_stats and prev_stats[0]:
                if total_servers > prev_stats[0]:
                    server_trend = "up"
                elif total_servers < prev_stats[0]:
                    server_trend = "down"

                # Use cpu_usage_percent for trend if available, else load
                prev_cpu_usage = float(prev_stats[1]) if prev_stats[1] is not None else None
                prev_cpu_load = float(prev_stats[2]) if prev_stats[2] is not None else None
                prev_ram = float(prev_stats[3]) if prev_stats[3] is not None else None

                current_cpu = avg_cpu_usage if avg_cpu_usage is not None else avg_cpu_load
                prev_cpu = prev_cpu_usage if prev_cpu_usage is not None else prev_cpu_load

                if prev_cpu and current_cpu > prev_cpu * 1.1:
                    cpu_trend = "up"
                elif prev_cpu and current_cpu < prev_cpu * 0.9:
                    cpu_trend = "down"

                if prev_ram and avg_ram > prev_ram * 1.1:
                    ram_trend = "up"
                elif prev_ram and avg_ram < prev_ram * 0.9:
                    ram_trend = "down"

            overview_data = {
                "total_servers": total_servers,
                "online_servers": online_servers,
                "warning_servers": warning_servers,
                "offline_servers": offline_servers,
                "avg_cpu_load": round(avg_cpu_load, 1),
                "avg_cpu_usage": round(avg_cpu_usage, 1) if avg_cpu_usage is not None else None,
                "avg_ram_usage": round(avg_ram, 1),
                "avg_disk_usage": round(avg_disk, 1),
                "avg_swap_usage": round(avg_swap, 1),
                "total_net_rx_bytes": total_rx_bytes,
                "total_net_tx_bytes": total_tx_bytes,
                "total_active_users": total_users,
                "uptime_percentage": round((online_servers / total_servers * 100), 1)
                if total_servers > 0
                else 0,
                "trends": {"servers": server_trend, "cpu": cpu_trend, "ram": ram_trend},
            }

            return jsonify({"success": True, "data": overview_data})

        except Exception as e:
            logger.error(f"Error fetching system overview: {e}")
            return jsonify({"success": False, "error": str(e)}), 500
        finally:
            if cursor:
                cursor.close()
            if conn:
                conn.close()

    # ==========================================
    # Actionable insights
    # ==========================================

    def _fetch_dicts(cursor, query, params=None):
        cursor.execute(query, params)
        columns = [desc[0] for desc in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]

    def _with_inventory(cursor, rows):
        """Fill the INVENTORY_COLUMNS (OS, CPU model, ISA level, memory modules, ...)
        from server_inventory. The collector stores them there once (daily and after
        a reboot) instead of in every server_metrics row; older rows still carry their
        own values. Columns the collector has not added yet are skipped. Also attaches
        each server's GPUs from its latest run as `gpus` (hardware_profile reads them)."""
        if not rows:
            return rows
        gpus = _group_by_server(_gpu_rows(cursor))
        for row in rows:
            row["gpus"] = gpus.get(row["server_name"], [])
        cursor.execute("SELECT to_regclass('server_inventory')")
        if cursor.fetchone()[0] is None:
            return rows
        inventory = {r["server_name"]: {c: r.get(c) for c in INVENTORY_COLUMNS}
                     for r in _fetch_dicts(cursor, "SELECT * FROM server_inventory WHERE server_name = ANY(%s)",
                                           ([row["server_name"] for row in rows],))}
        for row in rows:
            for column, value in inventory.get(row["server_name"], {}).items():
                if value is not None:
                    row[column] = value
        return rows

    # Rows from one collection run share a timestamp (one transaction), so the
    # latest run per server is the rows at that server's newest timestamp.
    DETAIL_TABLES = {"filesystems": "server_filesystems", "disk-io": "server_disk_io",
                     "network": "server_network", "services": "server_services",
                     "raid": "server_md_arrays", "disks": "server_disk_state",
                     "fs-errors": "server_fs_errors", "temperatures": "server_temperatures",
                     "nfs": "server_nfs"}

    def _latest_detail_rows(cursor, table, server_name=None):
        # Newer tables exist only once the collector has run its schema setup
        cursor.execute("SELECT to_regclass(%s)", (table,))
        if cursor.fetchone()[0] is None:
            return []
        return _fetch_dicts(cursor, f"""
            SELECT d.* FROM {table} d
            JOIN (SELECT server_name, MAX(timestamp) AS ts FROM {table}
                  WHERE timestamp > NOW() - INTERVAL '1 day'
                  {"AND server_name = %s" if server_name else ""}
                  GROUP BY server_name) latest
              ON d.server_name = latest.server_name AND d.timestamp = latest.ts
            ORDER BY d.server_name, d.id
        """, (server_name,) if server_name else None)

    def _disk_health_rows(cursor, server_name=None):
        """Latest SMART row per disk (by serial) seen in the last day, with the
        oldest values from the last 7 days as *_before for growth checks."""
        cursor.execute("SELECT to_regclass('server_disk_health')")
        if cursor.fetchone()[0] is None:
            return []
        where = "AND server_name = %s" if server_name else ""
        return _fetch_dicts(cursor, f"""
            SELECT l.*, o.reallocated AS reallocated_before, o.pending AS pending_before,
                   o.media_errors AS media_errors_before, o.crc_errors AS crc_errors_before,
                   o.observed_at AS before_at
            FROM (SELECT DISTINCT ON (server_name, COALESCE(serial, device)) * FROM server_disk_health
                  WHERE observed_at > NOW() - INTERVAL '1 day' {where}
                  ORDER BY server_name, COALESCE(serial, device), observed_at DESC) l
            LEFT JOIN (SELECT DISTINCT ON (server_name, COALESCE(serial, device))
                              server_name, COALESCE(serial, device) AS disk_key,
                              reallocated, pending, media_errors, crc_errors, observed_at
                       FROM server_disk_health
                       WHERE observed_at > NOW() - INTERVAL '7 days' {where}
                       ORDER BY server_name, COALESCE(serial, device), observed_at) o
              ON o.server_name = l.server_name AND o.disk_key = COALESCE(l.serial, l.device)
            ORDER BY l.server_name, l.device
        """, (server_name, server_name) if server_name else None)

    def _gpu_rows(cursor, server_name=None):
        """GPUs from each server's latest run, each with the compute `processes` on it
        (same run, matched by PCI slot). JSON-ready."""
        gpus = [_jsonable(g) for g in _latest_detail_rows(cursor, "server_gpus", server_name)]
        if not gpus:
            return []
        procs = {}
        for p in _latest_detail_rows(cursor, "server_gpu_processes", server_name):
            if any(g["server_name"] == p["server_name"] and g["timestamp"] == p["timestamp"].isoformat() for g in gpus):
                procs.setdefault((p["server_name"], p["slot"]), []).append(
                    {k: p[k] for k in ("pid", "username", "used_memory_mb", "process")})
        for g in gpus:
            g["processes"] = sorted(procs.get((g["server_name"], g["slot"]), []),
                                    key=lambda p: -(p["used_memory_mb"] or 0))
        return gpus

    def _group_by_server(rows):
        grouped = {}
        for row in rows:
            grouped.setdefault(row["server_name"], []).append(row)
        return grouped

    def _current_licenses(cursor):
        """Latest snapshot per vendor, features in use, and checkouts from each
        vendor's latest successful snapshot (a failed query keeps the last good data)."""
        snapshots = _fetch_dicts(cursor, """
            SELECT DISTINCT ON (s.vendor) s.*,
                   (SELECT MAX(timestamp) FROM license_snapshots ok
                    WHERE ok.vendor = s.vendor AND ok.status <> 'failed') AS last_ok_at
            FROM license_snapshots s
            ORDER BY s.vendor, s.timestamp DESC
        """)
        # A whole-query failure ("all") only matters if newer than every vendor snapshot
        vendor_times = [x["timestamp"] for x in snapshots if x["vendor"] != "all"]
        snapshots = [x for x in snapshots
                     if x["vendor"] != "all" or not vendor_times or x["timestamp"] > max(vendor_times)]
        features = _fetch_dicts(cursor, """
            SELECT vendor, endpoint, feature, issued, in_use, version, expiry, observed_at
            FROM license_features WHERE in_use > 0
            ORDER BY in_use::float / NULLIF(issued, 0) DESC NULLS LAST, in_use DESC, feature
        """)
        checkouts = _fetch_dicts(cursor, """
            SELECT c.* FROM license_checkouts c
            JOIN (SELECT DISTINCT ON (vendor) id FROM license_snapshots
                  WHERE status <> 'failed' ORDER BY vendor, timestamp DESC) latest
              ON c.snapshot_id = latest.id
            ORDER BY c.feature, c.start_at NULLS LAST
        """)
        return snapshots, features, checkouts

    def _license_validity(cursor, today):
        """license_validity() per vendor from the stored lmstat -i rows."""
        rows = _fetch_dicts(cursor, """
            SELECT vendor, feature, expires, permanent, observed_at FROM license_expiry
        """)
        by_vendor = {}
        for r in rows:
            by_vendor.setdefault(r["vendor"], []).append(r)
        return {vendor: license_validity(vrows, today) for vendor, vrows in by_vendor.items()}

    def _collection_errors(cursor):
        """{server_name: reason} for servers whose latest collection attempt failed.
        Empty until the collector has created its status table."""
        cursor.execute("SELECT to_regclass('server_collection_status')")
        if cursor.fetchone()[0] is None:
            return {}
        cursor.execute("SELECT server_name, last_error FROM server_collection_status WHERE last_error IS NOT NULL")
        return dict(cursor.fetchall())

    def _jsonable(row):
        return {k: float(v) if isinstance(v, Decimal) else v.isoformat() if isinstance(v, datetime) else v
                for k, v in row.items()}

    @app.route("/api/insights/attention", methods=["GET"])
    def get_attention_items():
        """Ranked list of issues that need an admin, each with a suggested action."""
        conn = None
        cursor = None
        try:
            conn = get_db_connection()
            cursor = conn.cursor()

            servers = _with_inventory(cursor, _fetch_dicts(cursor, LATEST_METRICS_SQL))

            # Disk growth in percentage points per day over the last 14 days
            cursor.execute("""
                SELECT server_name,
                       regr_slope(disk_percentage, EXTRACT(EPOCH FROM timestamp) / 86400.0)
                FROM server_metrics
                WHERE timestamp > NOW() - INTERVAL '14 days'
                  AND disk_percentage IS NOT NULL
                GROUP BY server_name
            """)
            disk_growth = {name: float(slope) for name, slope in cursor.fetchall() if slope is not None}

            users_by_server = {}
            for row in _fetch_dicts(cursor, "SELECT server_name, username, COALESCE(cpu_avg, cpu) AS cpu, mem, disk FROM top_users"):
                users_by_server.setdefault(row["server_name"], []).append(row)

            details = {key: _group_by_server(_latest_detail_rows(cursor, table))
                       for key, table in DETAIL_TABLES.items()}

            now = datetime.now()
            items = build_attention_items(
                servers, disk_growth, users_by_server, PERFORMANCE_THRESHOLDS, now,
                filesystems_by_server=details["filesystems"],
                disk_io_by_server=details["disk-io"],
                network_by_server=details["network"],
                services_by_server=details["services"],
                raid_by_server=details["raid"],
                disk_states_by_server=details["disks"],
                fs_errors_by_server=details["fs-errors"],
                temperatures_by_server=details["temperatures"],
                disk_health_by_server=_group_by_server(_disk_health_rows(cursor)),
                nfs_by_server=details["nfs"],
                gpus_by_server={s["server_name"]: s["gpus"] for s in servers},
                collection_errors=_collection_errors(cursor),
            ) + build_license_items(*_current_licenses(cursor), now,
                                    validity=_license_validity(cursor, now.date()))
            items.sort(key=lambda i: (SEVERITY_ORDER[i["severity"]], i["server"]))
            return jsonify({
                "success": True,
                "data": items,
                "count": len(items),
                "generated_at": now.isoformat(),
            })
        except Exception as e:
            logger.error(f"Error building attention items: {e}", exc_info=True)
            return jsonify({"success": False, "error": str(e)}), 500
        finally:
            if cursor:
                cursor.close()
            if conn:
                conn.close()

    @app.route("/api/insights/placement", methods=["GET"])
    def get_placement():
        """Servers ranked by spare CPU, memory and clock for starting a new job.
        Optional filters: ?min_isa=3&ecc=1&min_free_ram_gb=64 (see placement_requirements)."""
        conn = None
        cursor = None
        try:
            conn = get_db_connection()
            cursor = conn.cursor()
            servers = _with_inventory(cursor, _fetch_dicts(cursor, LATEST_METRICS_SQL))
            return jsonify({"success": True, "data": rank_placement(servers, datetime.now(),
                                                                      placement_requirements(request.args))})
        except Exception as e:
            logger.error(f"Error ranking placement: {e}", exc_info=True)
            return jsonify({"success": False, "error": str(e)}), 500
        finally:
            if cursor:
                cursor.close()
            if conn:
                conn.close()

    @app.route("/api/overview/fleet", methods=["GET"])
    def get_fleet():
        """Overview table: every server ranked by free capacity, with load, open
        sessions and required mounts from its latest collection run."""
        conn = None
        cursor = None
        try:
            conn = get_db_connection()
            cursor = conn.cursor()
            servers = _with_inventory(cursor, _fetch_dicts(cursor, LATEST_METRICS_SQL))
            # Session and mount rows share their run's server_metrics timestamp
            latest_run = """
                JOIN (SELECT DISTINCT ON (server_name) server_name, timestamp FROM server_metrics
                      ORDER BY server_name, timestamp DESC) run
                  ON d.server_name = run.server_name AND d.timestamp = run.timestamp
            """
            sessions = _fetch_dicts(cursor, f"SELECT d.* FROM server_sessions d {latest_run}")
            mounts = _fetch_dicts(cursor, f"SELECT d.* FROM server_mount_checks d {latest_run} ORDER BY d.id")
            now = datetime.now()
            rows = build_fleet(servers, _group_by_server(sessions), _group_by_server(mounts),
                               now, PERFORMANCE_THRESHOLDS, [c["name"] for c in configured_servers()],
                               _collection_errors(cursor), placement_requirements(request.args))
            return jsonify({"success": True, "data": rows, "count": len(rows),
                            "generated_at": now.isoformat()})
        except Exception as e:
            logger.error(f"Error building fleet overview: {e}", exc_info=True)
            return jsonify({"success": False, "error": str(e)}), 500
        finally:
            if cursor:
                cursor.close()
            if conn:
                conn.close()

    @app.route("/api/users/<username>/footprint", methods=["GET"])
    def get_user_footprint(username):
        """One user's recorded footprint (disk, processes, last login) across all servers."""
        conn = None
        cursor = None
        try:
            conn = get_db_connection()
            cursor = conn.cursor()
            rows = _fetch_dicts(cursor, """
                SELECT server_name, username, full_name, COALESCE(cpu_avg, cpu) AS cpu, cpu AS cpu_sample, cpu_avg, mem, disk, process_count,
                       top_process, last_login, io_read_bytes, io_write_bytes, timestamp
                FROM top_users
                WHERE LOWER(username) = LOWER(%s)
                ORDER BY disk DESC NULLS LAST, server_name
            """, (username,))

            if not rows:
                return jsonify({"success": False, "message": f"No records for user '{username}'"}), 404

            for row in rows:
                for key in ("cpu", "cpu_sample", "cpu_avg", "mem", "disk"):
                    row[key] = float(row[key]) if row[key] is not None else None
                for key in ("last_login", "timestamp"):
                    row[key] = row[key].isoformat() if row[key] else None

            _, _, checkouts = _current_licenses(cursor)
            now = datetime.now()
            licenses = [dict(_jsonable(c), held=format_held(c["start_at"], now))
                        for c in checkouts if c["username"].lower() == username.lower()]

            return jsonify({
                "success": True,
                "data": {
                    "licenses": licenses,
                    "username": rows[0]["username"],
                    "full_name": next((r["full_name"] for r in rows if r["full_name"] and r["full_name"] != "N/A"), None),
                    "servers": rows,
                    "total_disk_gb": round(sum(r["disk"] or 0 for r in rows), 1),
                    "total_processes": sum(r["process_count"] or 0 for r in rows),
                },
            })
        except Exception as e:
            logger.error(f"Error fetching footprint for {username}: {e}", exc_info=True)
            return jsonify({"success": False, "error": str(e)}), 500
        finally:
            if cursor:
                cursor.close()
            if conn:
                conn.close()

    @app.route("/api/servers/<server_name>/<any(filesystems, 'disk-io', network, services, raid, disks, 'fs-errors', temperatures, 'disk-health', nfs, gpus):detail>", methods=["GET"])
    def get_server_detail(server_name, detail):
        """Latest per-mount, per-device, per-interface, per-service, NFS, GPU or
        hardware-health (RAID, disk state, ext4 errors, temperatures, SMART) rows for one server.

        Disk I/O, network and NFS rates are averages since the previous collection run.
        GPU rows carry their compute `processes` and a `summary` (gpu_summary: name,
        whether CUDA can use it and why not).
        """
        conn = None
        cursor = None
        try:
            conn = get_db_connection()
            cursor = conn.cursor()
            if detail == "gpus":
                inventory = _with_inventory(cursor, [{"server_name": server_name}])[0]
                rows = [dict(g, summary=gpu_summary(g, inventory)) for g in inventory["gpus"]]
            else:
                rows = [_jsonable(r) for r in (_disk_health_rows(cursor, server_name) if detail == "disk-health"
                                               else _latest_detail_rows(cursor, DETAIL_TABLES[detail], server_name))]
            return jsonify({
                "success": True,
                "data": rows,
                "server_name": server_name,
                "collected_at": rows[0]["timestamp"] if rows else None,
                "count": len(rows),
            })
        except Exception as e:
            logger.error(f"Error fetching {detail} for {server_name}: {e}", exc_info=True)
            return jsonify({"success": False, "error": str(e)}), 500
        finally:
            if cursor:
                cursor.close()
            if conn:
                conn.close()

    @app.route("/api/servers/<server_key>/summary", methods=["GET"])
    def get_server_summary(server_key):
        """Everything one server's status page shows, from its latest collection run:
        spare CPU and memory, required mounts, open SSH/VNC sessions, heaviest accounts.

        server_key may be the display name, hostname, short hostname or IP.
        """
        conn = None
        cursor = None
        try:
            conn = get_db_connection()
            cursor = conn.cursor()
            server_name = resolve_server(server_key, configured_servers())
            if server_name is None:
                cursor.execute("SELECT DISTINCT server_name FROM server_metrics")
                server_name = resolve_server(server_key, [{"name": r[0]} for r in cursor.fetchall()])
            if server_name is None:
                return jsonify({"success": False, "message": f"Unknown server '{server_key}'"}), 404

            rows = _fetch_dicts(cursor, """
                SELECT * FROM server_metrics WHERE server_name = %s ORDER BY timestamp DESC LIMIT 1
            """, (server_name,))
            _with_inventory(cursor, rows)
            if not rows:
                return jsonify({"success": False, "message": f"No data collected for {server_name} yet"}), 404
            metrics = rows[0]

            # Sessions and mount checks are written in the same transaction as the
            # metrics row, so they share its timestamp; no rows means none were open.
            run = (server_name, metrics["timestamp"])
            sessions = _fetch_dicts(cursor, """
                SELECT kind, username, session, remote_host, started_at, idle_seconds, viewers
                FROM server_sessions WHERE server_name = %s AND timestamp = %s
            """, run)
            mounts = _fetch_dicts(cursor, """
                SELECT name, state, mount_point, source, fstype
                FROM server_mount_checks WHERE server_name = %s AND timestamp = %s ORDER BY id
            """, run)
            users = _fetch_dicts(cursor, """
                SELECT username, uid, full_name, cpu, mem, rss_kb, process_count, top_process, timestamp
                FROM top_users WHERE server_name = %s
            """, (server_name,))

            now = datetime.now()
            full_names = {u["username"]: u["full_name"] for u in users
                          if u["full_name"] and u["full_name"] != "N/A"}
            session_data = build_sessions(sessions, full_names)
            for group in ("vnc", "ssh"):
                session_data[group] = [_jsonable(s) for s in session_data[group]]
            server = next((s for s in configured_servers() if s["name"] == server_name), {"name": server_name})
            status = server_status(metrics, now, PERFORMANCE_THRESHOLDS)
            if status["status"] == "offline":
                status["last_error"] = _collection_errors(cursor).get(server_name)
            return jsonify({
                "success": True,
                "data": {
                    "server_name": server_name,
                    "host": server.get("host"),
                    **status,
                    "collected_at": metrics["timestamp"].isoformat(),
                    "capacity": build_capacity(metrics),
                    "hardware": hardware_profile(metrics),
                    "gpus": [dict(g, summary=gpu_summary(g, metrics)) for g in metrics["gpus"]],
                    "mounts": mounts,
                    # Collectors older than the session/mount checks write neither
                    "detail_collected": bool(mounts or sessions),
                    "sessions": session_data,
                    "top_users": [_jsonable(u) for u in top_accounts(users)],
                    "metrics": _jsonable({k: v for k, v in metrics.items() if k != "gpus"}),
                },
            })
        except Exception as e:
            logger.error(f"Error building summary for {server_key}: {e}", exc_info=True)
            return jsonify({"success": False, "error": str(e)}), 500
        finally:
            if cursor:
                cursor.close()
            if conn:
                conn.close()

    @app.route("/api/users/<username>/history", methods=["GET"])
    @app.route("/api/users/<username>/history/<int:hours>", methods=["GET"])
    def get_user_history(username, hours=24):
        """When and where an account was active (CPU, memory or I/O above the
        collector's history thresholds), newest first. Up to 90 days."""
        hours = max(1, min(hours, 90 * 24))
        conn = None
        cursor = None
        try:
            conn = get_db_connection()
            cursor = conn.cursor()
            rows = _fetch_dicts(cursor, """
                SELECT timestamp, server_name, username, COALESCE(cpu_avg, cpu) AS cpu, cpu AS cpu_sample, cpu_avg, mem, rss_kb, process_count,
                       top_process, io_read_bps, io_write_bps
                FROM top_users_history
                WHERE LOWER(username) = LOWER(%s) AND timestamp > NOW() - %s * INTERVAL '1 hour'
                ORDER BY timestamp DESC
            """, (username, hours))
            return jsonify({
                "success": True,
                "data": [_jsonable(r) for r in rows],
                "username": username,
                "hours": hours,
                "count": len(rows),
            })
        except Exception as e:
            logger.error(f"Error fetching history for {username}: {e}", exc_info=True)
            return jsonify({"success": False, "error": str(e)}), 500
        finally:
            if cursor:
                cursor.close()
            if conn:
                conn.close()

    @app.route("/api/licenses/summary", methods=["GET"])
    def get_license_summary():
        """Per-vendor query status plus every feature currently in use, with holders.

        A vendor whose latest query failed keeps its last successful figures and is
        flagged; its usage is unknown, not zero.
        """
        conn = None
        cursor = None
        try:
            conn = get_db_connection()
            cursor = conn.cursor()
            snapshots, features, checkouts = _current_licenses(cursor)
            now = datetime.now()
            validity = _license_validity(cursor, now.date())
            holders = {}
            for c in checkouts:
                holders.setdefault((c["vendor"], c["feature"]), []).append(
                    dict(_jsonable(c), held=format_held(c["start_at"], now)))
            vendors = []
            for snap in snapshots:
                row = _jsonable(snap)
                age = (now - snap["timestamp"]).total_seconds() / 60
                row["minutes_since_query"] = round(age)
                row["stale"] = snap["status"] == "failed" or age > 20
                # Expiry from the license file; None = not read yet (unknown, not invalid)
                v = validity.get(snap["vendor"])
                row["validity"] = _jsonable(v) if v else None
                vendors.append(row)
            return jsonify({
                "success": True,
                "data": {
                    "vendors": vendors,
                    "features": [dict(_jsonable(f), holders=holders.get((f["vendor"], f["feature"]), []))
                                 for f in features],
                    "checkout_count": len(checkouts),
                },
            })
        except Exception as e:
            logger.error(f"Error building license summary: {e}", exc_info=True)
            return jsonify({"success": False, "error": str(e)}), 500
        finally:
            if cursor:
                cursor.close()
            if conn:
                conn.close()

    @app.route("/api/licenses/history/<path:feature>", methods=["GET"])
    def get_license_history(feature):
        """In-use count over time for one feature (?hours=24, ?vendor=). Times with no
        row and a successful snapshot mean zero in use."""
        hours = max(1, min(request.args.get("hours", 24, type=int), 90 * 24))
        vendor = request.args.get("vendor")
        conn = None
        cursor = None
        try:
            conn = get_db_connection()
            cursor = conn.cursor()
            rows = _fetch_dicts(cursor, """
                SELECT timestamp, vendor, feature, issued, in_use FROM license_usage_history
                WHERE feature = %s AND (%s::text IS NULL OR vendor = %s)
                  AND timestamp > NOW() - %s * INTERVAL '1 hour'
                ORDER BY timestamp
            """, (feature, vendor, vendor, hours))
            return jsonify({"success": True, "data": [_jsonable(r) for r in rows],
                            "feature": feature, "hours": hours, "count": len(rows)})
        except Exception as e:
            logger.error(f"Error fetching license history for {feature}: {e}", exc_info=True)
            return jsonify({"success": False, "error": str(e)}), 500
        finally:
            if cursor:
                cursor.close()
            if conn:
                conn.close()

    # ==========================================
    # Error Handlers
    # ==========================================

    @app.errorhandler(404)
    def not_found_error(error):
        """Custom 404 page"""
        return render_template('errors/404.html'), 404

    @app.errorhandler(500)
    def internal_error(error):
        """Custom 500 page"""
        logger.error(f"Internal server error: {error}")
        return render_template('errors/500.html'), 500

    logger.info("Unified Flask Dashboard Application initialized successfully")
    return app


# Create the application instance
app = create_app()


if __name__ == '__main__':
    logger.info("Starting Khalifa University Server Monitoring Dashboard...")
    logger.info(f"Debug mode: {app.config['DEBUG']}")
    logger.info("Combined API + Frontend on single port")
    app.run(
        debug=app.config['DEBUG'],
        host='0.0.0.0',
        port=5000  # Unified port for both API and frontend
    )
