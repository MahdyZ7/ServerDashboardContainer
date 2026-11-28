"""Collector scripts and parsers, exercised locally without SSH or a database."""
from datetime import datetime
import os
from pathlib import Path
import math
import re
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

from parsers import (  # noqa: E402
    DISK_NOT_COLLECTED, ParseError, TOP_USERS_COLUMNS, parse_monitoring_data, parse_top_users,
)
from rates import NETWORK_COUNTERS, cgroup_rates, disk_rates, network_rates  # noqa: E402

try:
    import backend  # noqa: E402  (needs psycopg2 and dotenv: run inside the collector image)
except ImportError:
    backend = None


def run_script(name, *args, timeout=60, env=None):
    """Run a collector the way BashGetInfo.sh does: script on stdin to `bash -s`."""
    with open(HERE / name) as script:
        result = subprocess.run(["bash", "-s", "--", *args], stdin=script, env=env,
                                capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        raise AssertionError(f"{name} exited {result.returncode}: {result.stderr}")
    return result.stdout


class HostMetricsTests(unittest.TestCase):
    def test_live_output_parses_with_types(self):
        metrics = parse_monitoring_data(run_script("mini_monitering.sh", "--kv"))
        self.assertGreater(metrics["virtual_cpus"], 0)
        self.assertIsInstance(metrics["cpu_load_1min"], float)
        for key in ("cpu_usage_percent", "cpu_iowait_percent", "cpu_steal_percent"):
            self.assertIsNotNone(metrics[key], key)
            self.assertTrue(0 <= metrics[key] <= 100, (key, metrics[key]))
        self.assertTrue(0 <= metrics["ram_percentage"] <= 100)
        self.assertTrue(metrics["ram_total"].endswith("G"))

    def test_empty_values_are_unknown_not_zero(self):
        metrics = parse_monitoring_data("format_version=3\ncpu_usage_percent=\nnet_rx_bytes=\n")
        self.assertIsNone(metrics["cpu_usage_percent"])
        self.assertIsNone(metrics["net_rx_bytes"])
        self.assertIsNone(metrics["disk_percentage"])  # key absent entirely

    def test_values_may_contain_equals_and_commas(self):
        metrics = parse_monitoring_data("format_version=3\narchitecture=Linux #1 SMP, a=b\n")
        self.assertEqual(metrics["architecture"], "Linux #1 SMP, a=b")

    def test_inventory_skipped_only_on_the_known_boot(self):
        full = parse_monitoring_data(run_script("mini_monitering.sh", "--kv"))
        self.assertTrue(full["inventory"])
        self.assertIsNotNone(full["architecture"])
        same = parse_monitoring_data(run_script("mini_monitering.sh", "--kv", "--known-boot-id", full["boot_id"]))
        self.assertFalse(same["inventory"])
        self.assertIsNone(same["architecture"])
        self.assertIsNone(same["physical_cpus"])
        self.assertGreater(same["virtual_cpus"], 0)  # per-run, not inventory
        rebooted = parse_monitoring_data(run_script("mini_monitering.sh", "--kv", "--known-boot-id", "old-boot"))
        self.assertTrue(rebooted["inventory"])
        self.assertEqual(rebooted["operating_system"], full["operating_system"])

    def test_live_inventory_has_cpu_software_and_limits(self):
        m = parse_monitoring_data(run_script("mini_monitering.sh", "--kv"))
        self.assertTrue(m["cpu_model"])
        self.assertIsInstance(m["virtual_machine"], bool)
        self.assertIsInstance(m["edac_loaded"], bool)
        self.assertEqual(m["kernel_release"], os.uname().release)
        self.assertRegex(m["glibc_version"], r"^\d+\.\d+")
        self.assertTrue(m["nofile_soft"] == -1 or 0 < m["nofile_soft"] <= m["nofile_hard"] or m["nofile_hard"] == -1)
        if os.uname().machine == "x86_64":
            # glibc 2.33+ prints the levels it supports; the flag rules must agree
            help_text = subprocess.run(["/lib64/ld-linux-x86-64.so.2", "--help"],
                                       capture_output=True, text=True).stdout
            supported = [int(v) for v in re.findall(r"x86-64-v(\d) \(supported", help_text)]
            self.assertEqual(m["isa_level"], max(supported, default=1) if help_text else m["isa_level"])
        # Same boot: none of it is sent again
        same = parse_monitoring_data(run_script("mini_monitering.sh", "--kv", "--known-boot-id", m["boot_id"]))
        self.assertIsNone(same["cpu_model"])
        self.assertIsNone(same["isa_level"])

    def test_live_filesystems_report_media(self):
        m = parse_monitoring_data(run_script("mini_monitering.sh", "--kv"))
        allowed = {None, "nvme", "ssd", "hdd", "mixed", "network", "virtual"}
        for fs in m["filesystems"]:
            self.assertIn(fs["media"], allowed, fs)
            if fs["fstype"].startswith("nfs"):
                self.assertEqual(fs["media"], "network")

    def test_fs_record_without_media_from_an_older_script(self):
        m = parse_monitoring_data("format_version=3\nfs=/\txfs\t/dev/sda1\t10\t5\t5\t1\t1\tmounted\t0\n")
        self.assertIsNone(m["filesystems"][0]["media"])

    def test_live_output_has_mounts_devices_and_nics(self):
        metrics = parse_monitoring_data(run_script("mini_monitering.sh", "--kv"))
        mounts = {fs["mount_point"]: fs for fs in metrics["filesystems"]}
        self.assertIn("/", mounts)
        self.assertTrue(0 <= mounts["/"]["use_percent"] <= 100)
        self.assertFalse([m for m in mounts.values() if m["fstype"] in ("tmpfs", "devtmpfs")])
        self.assertTrue(metrics["block_devices"])
        self.assertFalse([d for d in metrics["block_devices"] if d["device"].startswith("loop")])
        self.assertFalse([n for n in metrics["network"] if n["interface"] == "lo"])
        self.assertIsNotNone(metrics["procs_running"])
        self.assertIsNotNone(metrics["procs_zombie"])

    def test_services_report_state_and_missing(self):
        metrics = parse_monitoring_data(run_script("mini_monitering.sh", "--kv", "--services", "sshd no-such-svc"))
        states = {s["service"]: s for s in metrics["services"]}
        self.assertEqual(states["no-such-svc"]["state"], "missing")
        self.assertEqual(states["no-such-svc"]["monitored"], 1)
        self.assertIn(states["sshd"]["state"], ("active", "inactive", "failed"))
        self.assertTrue(all(s["monitored"] == 0 for name, s in states.items()
                            if name not in ("sshd", "no-such-svc")))

    def test_required_mounts_by_name_or_path(self):
        metrics = parse_monitoring_data(run_script("mini_monitering.sh", "--kv", "--mounts", "/ no_such_share"))
        mounts = {m["name"]: m for m in metrics["mount_checks"]}
        self.assertEqual(mounts["/"]["state"], "mounted")
        self.assertEqual(mounts["/"]["mount_point"], "/")
        self.assertEqual(mounts["no_such_share"]["state"], "missing")
        self.assertEqual(mounts["no_such_share"]["mount_point"], "")

    def test_live_sessions_parse(self):
        metrics = parse_monitoring_data(run_script("mini_monitering.sh", "--kv"))
        for sess in metrics["sessions"]:
            self.assertIn(sess["kind"], ("ssh", "vnc"))
            self.assertTrue(sess["username"])
            if sess["kind"] == "ssh" and sess["session"] != "notty":
                self.assertGreaterEqual(sess["idle_seconds"], 0)

    def test_session_records(self):
        metrics = parse_monitoring_data(
            "format_version=3\n"
            "sess=vnc\talice\t:3\t10.0.0.5,10.0.0.6\t1791787016\t\t2\n"
            "sess=vnc\tbob\t\t\t1791787016\t\t\n"
            "sess=ssh\tcarol\tpts/1\tlaptop.kunet.ae\t1791787016\t75\t\n"
            "mnt=KSRC_lab_share\tunresponsive\t/KSRC_lab_share\tnfs:/KSRC_lab_share\tnfs4\n"
        )
        vnc, no_port, ssh = metrics["sessions"]
        self.assertEqual((vnc["session"], vnc["viewers"], vnc["idle_seconds"]), (":3", 2, None))
        self.assertIsNone(no_port["viewers"])  # unknown, not "nobody connected"
        self.assertEqual((ssh["remote_host"], ssh["idle_seconds"], ssh["started_epoch"]),
                         ("laptop.kunet.ae", 75, 1791787016))
        self.assertEqual(metrics["mount_checks"][0]["state"], "unresponsive")

    def test_records_parse_mount_with_spaces_and_unknown_inodes(self):
        metrics = parse_monitoring_data(
            "format_version=3\n"
            "fs=/mnt/my data\tvfat\t/dev/sdz1\t1000\t900\t50\t0\t0\tmounted\t1\n"
            "net=eth0\t1\t2\t3\t4\t\t\t0\t0\n"
        )
        fs = metrics["filesystems"][0]
        self.assertEqual(fs["mount_point"], "/mnt/my data")
        self.assertEqual(fs["use_percent"], 94.7)  # used / (used + avail), like df
        self.assertIsNone(fs["inode_percent"])
        self.assertIsNone(metrics["network"][0]["rx_errors"])
        with self.assertRaises(ParseError):
            parse_monitoring_data("format_version=3\nblk=sda\tsda\t1\n")

    def test_last_boot_is_kernel_boot_time(self):
        # `who -b` under LC_ALL=C has no year, which broke this on RHEL 6
        metrics = parse_monitoring_data(run_script("mini_monitering.sh", "--kv"))
        with open("/proc/stat") as stat:
            btime = next(int(line.split()[1]) for line in stat if line.startswith("btime"))
        expected = datetime.fromtimestamp(btime).strftime("%Y-%m-%d %H:%M:%S")
        self.assertEqual(metrics["last_boot"], expected)

    def test_user_counts_match_session_rows(self):
        metrics = parse_monitoring_data(run_script("mini_monitering.sh", "--kv"))
        for kind, key in (("vnc", "active_vnc_users"), ("ssh", "active_ssh_users")):
            users = {s["username"] for s in metrics["sessions"] if s["kind"] == kind}
            self.assertEqual(metrics[key], len(users), key)
        self.assertGreaterEqual(metrics["tcp_connections"], 0)

    def test_run_metadata(self):
        metrics = parse_monitoring_data(run_script("mini_monitering.sh", "--kv"))
        self.assertEqual(metrics["boot_id"], Path("/proc/sys/kernel/random/boot_id").read_text().strip())
        self.assertGreater(metrics["uptime_seconds"], 0)
        self.assertLess(abs(metrics["collected_at"] - time.time()), 30)
        self.assertGreaterEqual(metrics["script_seconds"], 0)

    def test_filesystem_states_and_local_totals(self):
        metrics = parse_monitoring_data(run_script("mini_monitering.sh", "--kv"))
        mounts = {fs["mount_point"]: fs for fs in metrics["filesystems"]}
        self.assertEqual((mounts["/"]["state"], mounts["/"]["read_only"]), ("mounted", False))
        self.assertTrue(all(fs["state"] in ("mounted", "unresponsive", "error") for fs in mounts.values()))
        local = [fs for fs in mounts.values() if fs["state"] == "mounted"
                 and fs["fstype"] not in ("nfs", "nfs4", "cifs") and ":" not in fs["source"]]
        used = sum(fs["used_bytes"] for fs in local)
        avail = sum(fs["avail_bytes"] for fs in local)
        self.assertEqual(metrics["disk_percentage"], math.ceil(used / (used + avail) * 100))

    def test_hung_or_failing_mount_hides_only_itself(self):
        with tempfile.TemporaryDirectory() as stub:
            # A `stat` that hangs (or fails) for "/" only
            Path(stub, "stat").write_text(
                '#!/bin/sh\nfor a; do last=$a; done\n'
                'if [ "$last" = / ]; then [ "$STUB_MODE" = hang ] && sleep 60; exit 1; fi\n'
                'exec "$REAL_STAT" "$@"\n')
            os.chmod(Path(stub, "stat"), 0o755)
            env = dict(os.environ, PATH=f"{stub}:{os.environ['PATH']}",
                       REAL_STAT=subprocess.run(["sh", "-c", "command -v stat"], capture_output=True,
                                                text=True).stdout.strip())
            for mode, state in (("hang", "unresponsive"), ("fail", "error")):
                started = time.monotonic()
                metrics = parse_monitoring_data(run_script(
                    "mini_monitering.sh", "--kv", "--mounts", "/", env=dict(env, STUB_MODE=mode)))
                self.assertLess(time.monotonic() - started, 20, mode)
                mounts = {fs["mount_point"]: fs for fs in metrics["filesystems"]}
                self.assertEqual(mounts["/"]["state"], state)
                self.assertIsNone(mounts["/"]["size_bytes"])
                self.assertIsNone(mounts["/"]["use_percent"])
                others = [fs for m, fs in mounts.items() if m != "/"]
                self.assertTrue(all(fs["state"] == "mounted" for fs in others), mode)

    def test_unresponsive_record_has_unknown_sizes(self):
        fs = parse_monitoring_data(
            "format_version=3\nfs=/lab\tnfs4\tnas:/lab\t\t\t\t\t\tunresponsive\t1\n"
        )["filesystems"][0]
        self.assertEqual((fs["state"], fs["read_only"]), ("unresponsive", True))
        self.assertIsNone(fs["size_bytes"])
        self.assertIsNone(fs["use_percent"])
        self.assertIsNone(fs["inode_percent"])

    def test_hardware_records_parse(self):
        metrics = parse_monitoring_data(
            "format_version=3\necc_corrected=4\necc_uncorrected=\ncpu_throttle_events=0\n"
            "md=md126\traid1\tclean\t2\t1\t0\trecover\t42.5\n"
            "md=md0\traid0\tclean\t2\t\t0\t\t\n"
            "hwdisk=sda\tWDC WD2003FZEX-0\trunning\t195686\t\n"
            "fserr=dm-0\tvg-root\t3\t1759219200\t0\n"
            "temp=hwmon1\tcoretemp\tPackage id 0\t44000\t100000\n"
            "temp=hwmon0\t\t\t56500\t0\n")
        self.assertEqual((metrics["ecc_corrected"], metrics["ecc_uncorrected"]), (4, None))
        rebuild, raid0 = metrics["md_arrays"]
        self.assertEqual((rebuild["degraded"], rebuild["sync_action"], rebuild["sync_percent"]), (1, "recover", 42.5))
        self.assertIsNone(raid0["degraded"])  # raid0 has no redundancy to lose
        self.assertEqual(metrics["disk_states"][0]["iotimeout_count"], None)
        fs = metrics["fs_errors"][0]
        self.assertEqual((fs["errors_count"], fs["last_error_at"]), (3, None))
        self.assertEqual(fs["first_error_at"], datetime.fromtimestamp(1759219200))
        hot, nolimit = metrics["temperatures"]
        self.assertEqual((hot["temp_c"], hot["limit_c"]), (44.0, 100.0))
        self.assertEqual((nolimit["temp_c"], nolimit["limit_c"]), (56.5, None))

    def test_live_hardware_records_match_sysfs(self):
        metrics = parse_monitoring_data(run_script("mini_monitering.sh", "--kv"))
        for d in metrics["disk_states"]:
            block = Path("/sys/block") / d["device"]
            self.assertEqual((block / "removable").read_text().strip(), "0", d)
            self.assertEqual(d["state"], (block / "device/state").read_text().strip())
        arrays = sorted(md.parent.parent.name for md in Path("/sys/block").glob("md*/md")
                        if (md / "level").read_text().strip() not in ("", "container"))
        self.assertEqual(sorted(md["array"] for md in metrics["md_arrays"]), arrays)
        for t in metrics["temperatures"]:
            self.assertTrue(-40 < t["temp_c"] < 150, t)
        edac = list(Path("/sys/devices/system/edac/mc").glob("mc[0-9]*/ce_count"))
        self.assertEqual(metrics["ecc_corrected"] is None, not edac)

    def test_old_or_unknown_format_is_rejected(self):
        with self.assertRaises(ParseError):
            parse_monitoring_data("Linux,RHEL 9,2,8,1G/2G,50,1T/2T,50%,0.1,0.2,0.3")
        with self.assertRaises(ParseError):
            parse_monitoring_data("format_version=3\nvirtual_cpus=eight\n")
        with self.assertRaises(ParseError):  # format 2 had 8 fs= columns
            parse_monitoring_data("format_version=2\n")


SMART_FIXTURES = HERE / "tests" / "fixtures" / "smartctl"
# Replays recorded `smartctl -a` output per device; the scan lists one device per fixture
SMARTCTL_STUB = """#!/bin/bash
case "$1" in
  --version) echo "smartctl 7.0 2018-12-30 r4883 [x86_64-linux] (local build)"; exit 0 ;;
  --scan-open)
    echo "/dev/sda -d sat # /dev/sda [SAT], ATA device"
    echo "/dev/nvme0 -d nvme # /dev/nvme0, NVMe device"
    echo "/dev/sdb -d sat # /dev/sdb [SAT], ATA device"
    echo "/dev/sdc -d sat # /dev/sdc [SAT], ATA device"
    echo "/dev/sdd -d scsi # /dev/sdd, SCSI device"
    echo "/dev/bus/0 -d megaraid,1 # /dev/bus/0 [megaraid_disk_01], SCSI device"
    exit 0 ;;
esac
for dev; do case "$dev" in /dev/*) break ;; esac; done
case "$dev" in
  /dev/sda) cat "$FIX/ata-failing-5.43.txt"; exit 192 ;;
  /dev/nvme0) cat "$FIX/nvme-7.0.txt"; exit 0 ;;
  /dev/sdb) cat "$FIX/ssd-7.0.txt"; exit 0 ;;
  /dev/sdc) cat "$FIX/standby.txt"; exit 2 ;;
  /dev/sdd) cat "$FIX/vm-unsupported.txt"; exit 4 ;;
  *) echo "Smartctl open device: $dev failed: No such device"; exit 2 ;;
esac
"""


class DiskHealthTests(unittest.TestCase):
    """host/disk-health against recorded smartctl output, then through mini_monitering.sh."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        stub = Path(cls.tmp.name) / "smartctl"
        stub.write_text(SMARTCTL_STUB)
        stub.chmod(0o755)
        cls.cache = Path(cls.tmp.name) / "cache" / "disk-health.tsv"
        env = dict(os.environ, SMARTCTL=str(stub), FIX=str(SMART_FIXTURES))
        subprocess.run(["bash", str(HERE / "host" / "disk-health"), str(cls.cache)],
                       env=env, check=True, timeout=60)
        cls.metrics = parse_monitoring_data(run_script(
            "mini_monitering.sh", "--kv", env=dict(os.environ, SMART_CACHE=str(cls.cache))))
        cls.disks = {d["device"]: d for d in cls.metrics["disk_health"]}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_cache_is_world_readable_with_header(self):
        self.assertEqual(self.cache.stat().st_mode & 0o777, 0o644)
        self.assertTrue(self.cache.read_text().startswith("#disk-health format=1 written_at="))
        self.assertEqual(self.metrics["smart_cache_format"], "1")
        self.assertTrue(0 <= self.metrics["smart_cache_age_seconds"] < 60)
        self.assertEqual(list(Path(self.tmp.name, "cache").iterdir()), [self.cache])  # no temp files left

    def test_failing_ata_disk_on_smartctl_5_43(self):
        d = self.disks["sda"]
        self.assertEqual((d["protocol"], d["model"], d["serial"]), ("ata", "ST2000DM001-1CH164", "TESTSERIAL1"))
        self.assertEqual(d["health"], "passed")  # SMART still says PASSED; the counters do not
        self.assertEqual((d["exit_status"], d["reallocated"], d["pending"], d["offline_uncorrectable"],
                          d["reported_uncorrect"], d["crc_errors"]), (192, 7691, 5677, 5677, 8076, 0))
        self.assertEqual((d["power_on_hours"], d["power_cycles"], d["temperature_c"]), (21404, 108, 39))
        self.assertEqual(d["capacity_bytes"], 2000398934016)
        self.assertEqual(d["data_written_bytes"], 38105673647 * 512)

    def test_nvme_health_log(self):
        d = self.disks["nvme0"]
        self.assertEqual((d["protocol"], d["rotation_rpm"], d["health"]), ("nvme", 0, "passed"))
        self.assertEqual((d["percentage_used"], d["available_spare"], d["spare_threshold"], d["media_errors"]),
                         (9, 100, 5, 0))
        self.assertEqual(d["data_written_bytes"], 15176717 * 512000)
        self.assertEqual(d["temperature_c"], 37)
        self.assertIsNone(d["reallocated"])

    def test_sata_ssd_wear_from_normalized_value(self):
        d = self.disks["sdb"]
        self.assertEqual((d["rotation_rpm"], d["percentage_used"]), (0, 1))
        self.assertIsNone(d["pending"])  # Samsung has no attribute 197: unknown, not 0

    def test_standby_unsupported_and_unopenable(self):
        self.assertEqual(self.disks["sdc"]["health"], "standby")
        vm = self.disks["sdd"]
        self.assertEqual((vm["health"], vm["temperature_c"], vm["model"]), ("unsupported", None, "Virtual disk"))
        self.assertEqual(self.disks["0:megaraid,1"]["health"], "unknown")

    def test_unknown_cache_format_is_not_passed_through(self):
        other = Path(self.tmp.name) / "future.tsv"
        other.write_text(self.cache.read_text().replace("format=1", "format=2", 1))
        metrics = parse_monitoring_data(run_script(
            "mini_monitering.sh", "--kv", env=dict(os.environ, SMART_CACHE=str(other))))
        self.assertEqual((metrics["smart_cache_format"], metrics["disk_health"]), ("2", []))

    def test_no_cache_means_feature_off(self):
        metrics = parse_monitoring_data(run_script(
            "mini_monitering.sh", "--kv", env=dict(os.environ, SMART_CACHE="/nonexistent/disk-health.tsv")))
        self.assertEqual((metrics["smart_cache_age_seconds"], metrics["disk_health"]), (None, []))


DMI_FIXTURES = HERE / "tests" / "fixtures" / "dmidecode"


class HardwareInfoTests(unittest.TestCase):
    """host/hardware-info against recorded dmidecode output, then through mini_monitering.sh."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def collect(self, fixture):
        stub = Path(self.tmp.name) / "dmidecode"
        stub.write_text(f'#!/bin/sh\n[ "$1" = --version ] && {{ echo 3.3; exit; }}\ncat "{DMI_FIXTURES / fixture}"\n')
        stub.chmod(0o755)
        cache = Path(self.tmp.name) / "cache" / "hardware-info.tsv"
        subprocess.run(["bash", str(HERE / "host" / "hardware-info"), str(cache)],
                       env=dict(os.environ, DMIDECODE=str(stub)), check=True, timeout=60)
        self.assertEqual(cache.stat().st_mode & 0o777, 0o644)
        self.assertEqual(list(cache.parent.iterdir()), [cache])  # no temp files left
        return parse_monitoring_data(run_script(
            "mini_monitering.sh", "--kv", env=dict(os.environ, HWINFO_CACHE=str(cache))))

    def memory(self, m):
        return tuple(m[k] for k in ("mem_type", "mem_speed_mts", "mem_rated_mts", "mem_ecc", "mem_ecc_dimms",
                                    "dimms_populated", "dimm_slots"))

    def test_two_socket_ecc_server_skips_empty_slots_and_flash(self):
        self.assertEqual(self.memory(self.collect("server-ddr4-ecc.txt")),
                         ("DDR4", 2666, 2666, "Multi-bit ECC", True, 3, 8))

    def test_old_dmidecode_configured_clock_speed(self):
        self.assertEqual(self.memory(self.collect("rhel6-ddr3.txt")),
                         ("DDR3", 1333, 1600, "Single-bit ECC", True, 2, 2))

    def test_workstation_without_ecc(self):
        self.assertEqual(self.memory(self.collect("workstation-no-ecc.txt")),
                         ("DDR5", 4400, 4800, "None", False, 2, 4))

    def test_no_cache_or_unknown_format_means_unknown(self):
        other = Path(self.tmp.name) / "future.tsv"
        other.write_text("#hardware-info format=2 written_at=1\nmem_type=DDR9\n")
        for path in ("/nonexistent/hardware-info.tsv", str(other)):
            m = parse_monitoring_data(run_script("mini_monitering.sh", "--kv", env=dict(os.environ, HWINFO_CACHE=path)))
            self.assertEqual(self.memory(m), (None,) * 7)


def tsv(**overrides):
    row = dict(uid="1000", user="alice", cpu="412.50", mem="3.20", rss_kb="2048", disk="",
               process_count="7", top_process="spectre x", last_login="2026-09-30 08:15:00",
               full_name="Alice Example", io_read_bytes="", io_write_bytes="",
               io_read_bps="", io_write_bps="")
    row.update(overrides)
    return "\t".join(row[c] for c in TOP_USERS_COLUMNS)


class TopUsersTests(unittest.TestCase):
    def test_live_output_parses(self):
        users = parse_top_users(run_script("TopUsers.sh", "--no-headers", "--sample-seconds", "1"))
        rows = users["top_users"]
        self.assertTrue(rows)
        me = [r for r in rows if r["uid"] == os.getuid()]
        self.assertEqual(len(me), 1, "the caller's own UID owns processes and must be listed")
        self.assertGreater(me[0]["process_count"], 0)
        # Own processes are readable, so I/O is measured rather than unknown
        self.assertIsNotNone(me[0]["io_read_bytes"])
        self.assertIs(me[0]["disk"], DISK_NOT_COLLECTED)

    def test_last_login_matches_per_user_last(self):
        rows = parse_top_users(run_script("TopUsers.sh", "--no-headers", "--sample-seconds", "1"))
        for row in rows["top_users"]:
            if row["user"] not in (os.environ.get("USER"), "root"):
                continue
            out = subprocess.run(["last", "-F", "-w", "-n", "1", row["user"]],
                                 capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"}).stdout
            match = re.search(r"[A-Z][a-z]{2} [A-Z][a-z]{2} +\d+ \d{2}:\d{2}:\d{2} \d{4}", out)
            expected = datetime.strptime(match.group(0), "%a %b %d %H:%M:%S %Y") if match else None
            self.assertEqual(row["last_login"], expected, row["user"])

    def test_io_of_process_started_in_window_is_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            fstype = subprocess.run(["stat", "-f", "-c", "%T", tmp], capture_output=True, text=True).stdout
            if fstype.strip() == "tmpfs":
                self.skipTest("tmpfs writes are not counted in write_bytes")
            # Forked after the first sample and still alive at the second
            writer = (f"sleep 1; python3 -c \"import os, time; fd = os.open('{tmp}/f', os.O_WRONLY | os.O_CREAT); "
                      f"os.write(fd, bytes(16 << 20)); os.fsync(fd); time.sleep(5)\"; true")
            background = subprocess.Popen(["bash", "-c", writer])
            try:
                rows = parse_top_users(run_script("TopUsers.sh", "--no-headers", "--sample-seconds", "3"))
            finally:
                background.wait()
        me = next(r for r in rows["top_users"] if r["uid"] == os.getuid())
        self.assertGreaterEqual(me["io_write_bps"], (16 << 20) / 3 / 2)

    def test_cpu_above_one_core_and_unknown_io(self):
        row = parse_top_users("#format=2 sample_seconds=2\n" + tsv())["top_users"][0]
        self.assertEqual(row["cpu"], 412.5)
        self.assertEqual(row["top_process"], "spectre x")
        self.assertIsNone(row["io_read_bytes"])
        self.assertEqual(row["last_login"].isoformat(), "2026-09-30T08:15:00")

    def test_disk_states(self):
        data = "#format=2\n" + "\n".join([
            tsv(user="a", disk=""), tsv(user="b", disk="none"),
            tsv(user="c", disk="0.00"), tsv(user="d", disk="1234.56"),
        ])
        disks = [r["disk"] for r in parse_top_users(data)["top_users"]]
        self.assertIs(disks[0], DISK_NOT_COLLECTED)
        self.assertEqual(disks[1:], [None, 0.0, 1234.56])

    def test_wrong_field_count_and_missing_header_are_errors(self):
        with self.assertRaises(ParseError):
            parse_top_users("#format=2\n" + tsv() + "\textra")
        with self.assertRaises(ParseError):
            parse_top_users("#format=3\n" + tsv())  # format 3 has five more columns
        with self.assertRaises(ParseError):
            parse_top_users(tsv())

    def test_format_3_cgroup_columns(self):
        row = parse_top_users("#format=3 sample_seconds=2\n" + tsv() + "\t1234\t9862222155\t8667242496\t\t")["top_users"][0]
        self.assertEqual((row["cg_id"], row["cg_cpu_usec"], row["cg_mem_bytes"]), (1234, 9862222155, 8667242496))
        self.assertIsNone(row["cg_io_read"])  # no io controller: unknown
        old = parse_top_users("#format=2\n" + tsv())["top_users"][0]
        self.assertIsNone(old["cg_id"])

    def test_live_cgroup_counters_match_the_slice(self):
        slice_dir = Path(f"/sys/fs/cgroup/user.slice/user-{os.getuid()}.slice")
        rows = parse_top_users(run_script("TopUsers.sh", "--no-headers", "--sample-seconds", "1"))["top_users"]
        me = next(r for r in rows if r["uid"] == os.getuid())
        if not (slice_dir / "cpu.stat").exists():
            self.assertIsNone(me["cg_id"])
            return
        self.assertEqual(me["cg_id"], slice_dir.stat().st_ino)
        usage = int(next(l.split()[1] for l in (slice_dir / "cpu.stat").read_text().splitlines()
                         if l.startswith("usage_usec ")))
        self.assertTrue(0 < me["cg_cpu_usec"] <= usage, (me["cg_cpu_usec"], usage))


class FakeCursor:
    """Records INSERTs; SELECTs return `previous` rows."""
    def __init__(self, previous):
        self.previous, self.inserts = previous, []

    def execute(self, query, params=None):
        if query.lstrip().startswith("INSERT"):
            self.inserts.append(params)

    def fetchall(self):
        return self.previous


@unittest.skipIf(backend is None, "backend needs psycopg2 and dotenv (run in the collector image)")
class BackendTests(unittest.TestCase):
    NIC = dict(interface="eth0", rx_bytes=2000, tx_bytes=2000, rx_packets=0, tx_packets=0,
               rx_errors=0, tx_errors=0, rx_dropped=0, tx_dropped=0)

    def store(self, reset):
        previous = [("eth0", 1000, 1000, 0, 0, 0, 0, 0, 0, 100.0)]  # counters, then seconds ago
        cursor = FakeCursor(previous)
        backend.store_counter_rows(cursor, "a", "server_network", "interface", [], NETWORK_COUNTERS,
                                   network_rates, [dict(self.NIC)], reset=reset)
        return cursor.inserts[0]

    def test_rates_continue_within_a_boot_and_restart_after_reboot(self):
        self.assertEqual(self.store(reset=False)["rx_bps"], 10)
        self.assertIsNone(self.store(reset=True)["rx_bps"])

    def test_hardware_counter_growth(self):
        previous = ("boot-1", 5, 100, 900.0)
        cur = {"ecc_corrected": 7, "cpu_throttle_events": 100}
        self.assertEqual(backend.hardware_deltas(previous, cur, rebooted=False),
                         {"ecc_corrected_delta": 2, "cpu_throttle_delta": 0})
        self.assertEqual(backend.hardware_deltas(previous, cur, rebooted=True),
                         {"ecc_corrected_delta": None, "cpu_throttle_delta": None})
        # No EDAC driver: unknown, while the throttle delta still works
        self.assertEqual(backend.hardware_deltas(("b", None, 90, 900.0), {"ecc_corrected": None, "cpu_throttle_events": 95}, False),
                         {"ecc_corrected_delta": None, "cpu_throttle_delta": 5})

    def test_disk_io_error_growth(self):
        cursor = FakeCursor([("sda", 1000, 900.0)])
        disk = dict(device="sda", model="WDC", state="running", ioerr_count=1004, iotimeout_count=None)
        backend.store_hardware(cursor, "a", {"disk_states": [disk]})
        self.assertEqual(cursor.inserts[0]["ioerr_delta"], 4)

    def test_disk_health_stored_once_per_cache_rewrite(self):
        disk = dict.fromkeys(backend.DISK_HEALTH_COLUMNS)
        disk.update(device="sda", protocol="ata", model="WDC", serial="X1", health="passed")
        metrics = {"disk_health": [disk], "smart_cache_written_at": 1000, "smart_cache_age_seconds": 30}

        class Cursor(FakeCursor):
            def fetchone(self):
                return (self.previous,)
        same = Cursor(1000)
        backend.store_disk_health(same, "a", metrics)
        self.assertEqual(same.inserts, [])
        newer = Cursor(400)
        backend.store_disk_health(newer, "a", metrics)
        self.assertEqual((newer.inserts[0]["serial"], newer.inserts[0]["age"]), ("X1", 30))

    def test_bundle_runs_parts_in_parallel_and_splits_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "a.sh").write_text('printf "args=%s|%s\\n" "$1" "$2"; sleep 1\n')
            Path(tmp, "b.sh").write_text('echo "b ran"; sleep 1; exit 3\n')
            with unittest.mock.patch.object(backend, "SCRIPT_DIR", tmp):
                bundle = backend.build_bundle([("a.sh", ["x y", "it's"]), ("b.sh", [])], "TOK_1")
            start = time.time()
            out = subprocess.run(["bash", "-s", "--"], input=bundle, capture_output=True, text=True).stdout
            elapsed = time.time() - start
        parts, remote_now = backend.split_bundle_output(out, "TOK_1", 2)
        self.assertEqual(parts[0], (0, "args=x y|it's\n\n"))
        self.assertEqual(parts[1], (3, "b ran\n\n"))
        self.assertTrue(abs(remote_now - time.time()) < 5)
        self.assertLess(elapsed, 1.9)  # both slept 1 s at the same time

    def test_bundle_cut_short_has_unknown_status(self):
        parts, remote_now = backend.split_bundle_output("partial output\n", "TOK_1", 2)
        self.assertEqual((parts, remote_now), ([(None, ""), (None, "")], None))

    def test_user_cgroup_rates_from_previous_rows(self):
        cursor = FakeCursor([("alice", 7, 1_000_000, None, None, 900.0)])
        previous = backend.previous_cgroup_counters(cursor, "a")
        user = {"user": "alice", "cg_id": 7, "cg_cpu_usec": 901_000_000, "cg_io_read": None, "cg_io_write": None}
        self.assertEqual(backend.user_cgroup_rates(previous, user)["cpu_avg"], 100.0)
        self.assertIsNone(backend.user_cgroup_rates(previous, dict(user, user="bob"))["cpu_avg"])

    def test_clock_skew_from_collected_at(self):
        ahead = int(time.time()) + 120
        with unittest.mock.patch.object(backend, "run_remote_script",
                                        return_value=f"format_version=3\ncollected_at={ahead}\n"):
            metrics = backend.run_monitoring_script({"name": "a"})
        self.assertTrue(118 <= metrics["clock_skew_seconds"] <= 121, metrics["clock_skew_seconds"])


    def test_inventory_stored_only_when_collected(self):
        cursor = unittest.mock.MagicMock()
        backend.store_inventory(cursor, "a", {"inventory": False, "architecture": None})
        cursor.execute.assert_not_called()
        backend.store_inventory(cursor, "a", {"inventory": True, "architecture": "Linux", "operating_system": "RHEL 9",
                                              "physical_cpus": 2, "boot_id": "b1"})
        sql, values = cursor.execute.call_args[0]
        self.assertIn("ON CONFLICT (server_name)", sql)
        self.assertEqual((values["server_name"], values["boot_id"], values["physical_cpus"]), ("a", "b1", 2))

    def test_known_boot_id_passed_only_when_stored(self):
        self.assertNotIn("--known-boot-id", backend.host_metrics_args(None))
        self.assertEqual(backend.host_metrics_args("b1")[-2:], ["--known-boot-id", "b1"])


class RateTests(unittest.TestCase):
    PREV = dict(reads=100, sectors_read=2000, ms_reading=50, writes=10, sectors_written=400,
                ms_writing=30, ms_doing_io=100)

    def test_disk_rates_over_interval(self):
        cur = dict(reads=200, sectors_read=4048, ms_reading=250, writes=110, sectors_written=2448,
                   ms_writing=230, ms_doing_io=500)
        r = disk_rates(self.PREV, cur, 10.0)
        self.assertEqual(r["read_bps"], round(2048 * 512 / 10))
        self.assertEqual(r["read_iops"], 10.0)
        self.assertEqual(r["util_percent"], 4.0)  # 400 ms busy in 10 s
        self.assertEqual(r["await_ms"], 2.0)      # 400 ms over 200 requests

    def test_reset_first_run_and_long_gap_are_unknown(self):
        cur = dict(self.PREV, reads=5)            # counter went backwards: reboot
        self.assertIsNone(disk_rates(self.PREV, cur, 10.0)["read_bps"])
        self.assertIsNone(disk_rates(None, self.PREV, None)["util_percent"])
        self.assertIsNone(disk_rates(self.PREV, self.PREV, 3 * 3600)["read_bps"])

    def test_cgroup_averages_only_within_one_slice(self):
        prev = {"cg_id": 7, "cg_cpu_usec": 1_000_000, "cg_io_read": 0, "cg_io_write": 0}
        cur = {"cg_id": 7, "cg_cpu_usec": 1_000_000 + 450_000_000, "cg_io_read": 900_000, "cg_io_write": None}
        rates = cgroup_rates(prev, cur, 900.0)
        self.assertEqual(rates["cpu_avg"], 50.0)  # half a CPU over 15 minutes
        self.assertIsNone(rates["io_read_avg_bps"])  # write counter unknown: no I/O pair
        self.assertIsNone(cgroup_rates(prev, dict(cur, cg_id=8), 900.0)["cpu_avg"])  # new slice
        self.assertIsNone(cgroup_rates(prev, dict(cur, cg_cpu_usec=5), 900.0)["cpu_avg"])  # went backwards
        self.assertIsNone(cgroup_rates(None, cur, None)["cpu_avg"])

    def test_network_errors_are_interval_counts(self):
        prev = dict(rx_bytes=0, tx_bytes=0, rx_packets=0, tx_packets=0, rx_errors=5,
                    tx_errors=0, rx_dropped=7, tx_dropped=0)
        cur = dict(prev, rx_bytes=9000, rx_errors=8, rx_dropped=7)
        r = network_rates(prev, cur, 900.0)
        self.assertEqual((r["rx_bps"], r["rx_errors_delta"], r["rx_dropped_delta"]), (10, 3, 0))


class SshWrapperTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        bin_dir = Path(self.temp.name)
        self.log = bin_dir / "argv"
        # Fake ssh/sshpass record their argv and whether SSHPASS reached them
        for name in ("ssh", "sshpass"):
            fake = bin_dir / name
            fake.write_text(
                "#!/bin/bash\n"
                f'printf "%s\\n" "{name}" "$@" "SSHPASS_SET=${{SSHPASS:+yes}}" >> "{self.log}"\n'
                'if [ "$1" = "-e" ]; then shift; exec ssh "$@"; fi\n'
                "cat > /dev/null\n"
            )
            fake.chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if k not in ("SSHPASS", "SSH_KEY_FILE")}
        self.env["PATH"] = f"{bin_dir}:{self.env['PATH']}"

    def run_wrapper(self, *args, **env):
        return subprocess.run(
            ["bash", str(HERE / "BashGetInfo.sh"), "10.0.0.1", "svc@example",
             str(HERE / "mini_monitering.sh"), *args],
            env={**self.env, **env}, capture_output=True, text=True, timeout=10,
        )

    def test_password_is_never_on_the_command_line(self):
        result = self.run_wrapper("--kv", SSHPASS="s3cret p@ss")
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = self.log.read_text()
        self.assertNotIn("s3cret", argv)
        self.assertIn("sshpass\n-e\n", argv)
        self.assertIn("SSHPASS_SET=yes", argv)
        self.assertIn("ConnectTimeout=10", argv)

    def test_remote_arguments_are_quoted(self):
        self.run_wrapper("--kv", "a b; rm -rf /", SSHPASS="x")
        self.assertIn("bash -s -- --kv a\\ b\\;\\ rm\\ -rf\\ /\n", self.log.read_text())

    def test_key_file_uses_batch_mode_without_sshpass(self):
        result = self.run_wrapper("--kv", SSH_KEY_FILE="/keys/k", SSHPASS="ignored")
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = self.log.read_text()
        self.assertTrue(argv.startswith("ssh\n-i\n/keys/k\n-o\nBatchMode=yes\n"), argv)
        self.assertNotIn("sshpass", argv)

    def test_missing_credentials_fail(self):
        result = self.run_wrapper("--kv")
        self.assertEqual(result.returncode, 1)
        self.assertIn("No credentials", result.stderr)


if __name__ == "__main__":
    unittest.main()
