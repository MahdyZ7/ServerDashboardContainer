"""Tests for utils.insights decision rules (no database needed)."""
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils.insights import (build_attention_items, hardware_profile, memory_ecc, parse_size_gb,  # noqa: E402
                            rank_placement, short_cpu_model)

NOW = datetime(2026, 10, 1, 12, 0)
THRESHOLDS = {"disk_warning": 85, "disk_critical": 95, "memory_warning": 85, "memory_critical": 95}


def server(name, **overrides):
    row = {
        "server_name": name, "timestamp": NOW - timedelta(minutes=5),
        "disk_percentage": 50, "ram_percentage": 40, "swap_percentage": 0,
        "virtual_cpus": 32, "cpu_load_5min": 1.0,
        "ram_total": "64.00G", "ram_used": "16.00G", "disk_used": "1T", "disk_total": "2T",
        "logged_users": 2,
    }
    row.update(overrides)
    return row


def test_parse_size_gb_handles_df_and_free_units():
    assert parse_size_gb("62.88G") == 62.88
    assert parse_size_gb("1.8T") == 1.8 * 1024
    assert parse_size_gb("512M") == 0.5
    assert parse_size_gb("garbage") is None
    assert parse_size_gb(None) is None


def test_healthy_fleet_has_no_items():
    assert build_attention_items([server("A")], {}, {}, THRESHOLDS, NOW) == []


def test_stale_server_is_critical_and_suppresses_other_checks():
    stale = server("A", timestamp=NOW - timedelta(hours=2), disk_percentage=99)
    items = build_attention_items([stale], {}, {}, THRESHOLDS, NOW)
    assert [(i["severity"], i["category"]) for i in items] == [("critical", "offline")]


def test_stale_server_reports_the_last_collection_error():
    stale = server("A", timestamp=NOW - timedelta(hours=2))
    items = build_attention_items([stale], {}, {}, THRESHOLDS, NOW,
                                  collection_errors={"A": "Server unreachable on the network"})
    assert "Reason: Server unreachable on the network." in items[0]["detail"]


def test_full_disk_names_largest_users():
    users = {"A": [{"username": "alice", "disk": 200, "mem": 1},
                   {"username": "bob", "disk": 50, "mem": 1},
                   {"username": "idle", "disk": 0, "mem": 0}]}
    items = build_attention_items([server("A", disk_percentage=96)], {}, users, THRESHOLDS, NOW)
    assert items[0]["severity"] == "critical"
    assert "alice (200 GB), bob (50 GB)" in items[0]["action"]
    assert "idle" not in items[0]["action"]


def test_growth_forecast_escalates_below_threshold():
    # 70% full growing 2 points/day -> full in 15 days -> warning despite < 85%
    items = build_attention_items([server("A", disk_percentage=70)], {"A": 2.0}, {}, THRESHOLDS, NOW)
    assert items[0]["severity"] == "warning"
    assert round(items[0]["metric"]["days_to_full"]) == 15


def test_slow_growth_is_informational():
    items = build_attention_items([server("A", disk_percentage=60)], {"A": 0.5}, {}, THRESHOLDS, NOW)
    assert items[0]["severity"] == "info"


def test_cpu_oversubscription():
    items = build_attention_items([server("A", cpu_load_5min=50)], {}, {}, THRESHOLDS, NOW)
    assert items[0]["category"] == "cpu" and items[0]["severity"] == "critical"


def test_items_sorted_by_severity():
    servers = [server("A", disk_percentage=60), server("B", disk_percentage=96)]
    items = build_attention_items(servers, {"A": 0.5}, {}, THRESHOLDS, NOW)
    assert [i["severity"] for i in items] == ["critical", "info"]


def test_placement_prefers_absolute_headroom_and_skips_offline():
    big = server("big", virtual_cpus=104, cpu_load_5min=1, ram_total="256G", ram_used="128G")
    small = server("small", virtual_cpus=8, cpu_load_5min=0, ram_total="32G", ram_used="4G")
    gone = server("gone", timestamp=NOW - timedelta(hours=3))
    ranked = rank_placement([small, gone, big], NOW)
    assert [r["server_name"] for r in ranked] == ["big", "small", "gone"]
    assert ranked[0]["best_for"] == "both"
    assert ranked[-1]["available"] is False and ranked[-1]["score"] == 0


def test_placement_requirements_move_unfit_servers_last_with_reasons():
    old = server("old", isa_level=2, edac_loaded=True, ram_total="512G", ram_used="16G")
    new = server("new", isa_level=4, mem_ecc="None", ram_total="64G", ram_used="16G")
    vm = server("vm", isa_level=3, virtual_machine=True, edac_loaded=True)
    ranked = rank_placement([old, new, vm], NOW, {"min_isa_level": 3, "ecc": True})
    assert [r["server_name"] for r in ranked] == ["old", "new", "vm"]  # none fits: input order kept
    by = {r["server_name"]: r for r in ranked}
    assert by["old"]["unmet"] == ["x86-64-v2, needs x86-64-v3"]
    assert by["new"]["unmet"] == ["no ECC memory"]
    assert by["vm"]["unmet"] == ["ECC unknown"]  # a VM's memory is the host's
    assert not any(r["eligible"] or r.get("best_for") or r["score"] for r in ranked)

    ranked = rank_placement([old, new], NOW, {"min_free_ram_gb": 100})
    assert [r["server_name"] for r in ranked] == ["old", "new"]
    assert ranked[0]["best_for"] == "both" and ranked[1]["unmet"] == ["48 GB free, needs 100 GB"]


def test_placement_weighs_clock_and_treats_unknown_clock_as_average():
    fast = server("fast", cpu_base_mhz=3900, cpu_max_mhz=4000)
    slow = server("slow", cpu_base_mhz=2600, cpu_max_mhz=4500)  # turbo does not count
    unknown = server("unknown")
    ranked = rank_placement([slow, unknown, fast], NOW)
    assert [r["server_name"] for r in ranked] == ["fast", "unknown", "slow"]
    assert ranked[0]["score"] == 100 and ranked[0]["clock_ghz"] == 3.9
    # Equal capacity, no clocks known: cores and RAM keep their full weight
    assert rank_placement([server("a"), server("b")], NOW)[0]["score"] == 100


def test_memory_ecc_verdict():
    assert memory_ecc({"edac_loaded": True}) == "yes"
    assert memory_ecc({"mem_ecc": "Multi-bit ECC"}) == "yes"
    assert memory_ecc({"mem_ecc": "None", "edac_loaded": False}) == "no"
    assert memory_ecc({"edac_loaded": False}) is None  # no driver is not proof of no ECC
    assert memory_ecc({"virtual_machine": True, "mem_ecc": "None"}) is None


def test_hardware_profile_display_values():
    hw = hardware_profile({"cpu_model": "Intel(R) Xeon(R) CPU E5-2660 v2 @ 2.20GHz", "cpu_base_mhz": 2200,
                           "cpu_max_mhz": 3000, "l3_cache_kb": 25600, "isa_level": 2, "cpu_extensions": "avx"})
    assert (hw["cpu_model"], hw["cpu_base_ghz"], hw["cpu_max_ghz"], hw["l3_cache_mb"]) == \
        ("Intel Xeon E5-2660 v2", 2.2, 3.0, 25.0)
    assert (hw["isa_name"], hw["cpu_extensions"]) == ("x86-64-v2", ["avx"])
    assert short_cpu_model("AMD EPYC 7543 32-Core Processor") == "AMD EPYC 7543"
    assert hardware_profile({})["isa_name"] is None


def mount(point, use, fstype="xfs", source=None, inodes=1.0):
    return {"mount_point": point, "fstype": fstype, "source": source or f"/dev/{point.strip('/') or 'root'}",
            "use_percent": use, "inode_percent": inodes, "avail_bytes": 10 * 1024 ** 3}


def test_full_mount_is_reported_even_when_total_looks_fine():
    fs = {"a": [mount("/", 96), mount("/data", 20)]}
    items = build_attention_items([server("a", disk_percentage=40)], {}, {}, THRESHOLDS, NOW,
                                  filesystems_by_server=fs)
    assert [(i["severity"], i["title"]) for i in items] == [("critical", "a / is 96% full")]
    assert "du -xh /" in items[0]["action"]


def test_boot_and_home_mounts_get_specific_actions():
    fs = {"a": [mount("/boot", 93), mount("/home", 90)]}
    users = {"a": [{"username": "alice", "disk": 300}]}
    items = build_attention_items([server("a")], {}, users, THRESHOLDS, NOW, filesystems_by_server=fs)
    actions = {i["metric"]["mount_point"]: i["action"] for i in items}
    assert "oldinstallonly" in actions["/boot"]
    assert "alice" in actions["/home"]


def test_shared_nfs_export_reported_once():
    share = lambda: mount("/share", 91, fstype="nfs4", source="nas:/share")
    fs = {"a": [share()], "b": [share()]}
    items = build_attention_items([server("a"), server("b")], {}, {}, THRESHOLDS, NOW,
                                  filesystems_by_server=fs)
    assert len(items) == 1
    assert items[0]["title"] == "Shared /share is 91% full"
    assert "mounted on a, b" in items[0]["detail"]


def test_hung_export_on_every_server_is_one_critical_item():
    hung = lambda: dict(mount("/share", None, fstype="nfs4", source="nas:/share"), state="unresponsive")
    fs = {"a": [hung()], "b": [hung()]}
    items = build_attention_items([server("a"), server("b")], {}, {}, THRESHOLDS, NOW,
                                  filesystems_by_server=fs)
    assert [(i["severity"], i["title"]) for i in items] == [("critical", "Shared /share is not responding")]
    assert "on a, b." in items[0]["detail"]
    assert "NFS server" in items[0]["action"]


def test_export_hung_on_one_server_points_at_that_server_and_keeps_fill_level():
    ok = mount("/share", 92, fstype="nfs4", source="nas:/share")
    hung = dict(mount("/share", None, fstype="nfs4", source="nas:/share"), state="unresponsive")
    fs = {"a": [hung], "b": [dict(ok, state="mounted")]}
    items = build_attention_items([server("a"), server("b")], {}, {}, THRESHOLDS, NOW,
                                  filesystems_by_server=fs)
    by_title = {i["title"]: i for i in items}
    assert by_title["Shared /share is not responding"]["severity"] == "warning"
    assert "still reachable from b" in by_title["Shared /share is not responding"]["detail"]
    assert "Shared /share is 92% full" in by_title


def test_local_mount_hung_or_read_only():
    fs = {"a": [dict(mount("/data", None), state="unresponsive"),
                dict(mount("/scratch", 40), state="mounted", read_only=True),
                dict(mount("/tools", 40, fstype="nfs4", source="nas:/tools"), state="mounted", read_only=True)]}
    items = build_attention_items([server("a")], {}, {}, THRESHOLDS, NOW, filesystems_by_server=fs)
    assert sorted((i["severity"], i["title"]) for i in items) == [
        ("critical", "a /data is not responding"), ("warning", "a /scratch is read-only")]


def test_recent_reboot_and_clock_skew():
    items = build_attention_items([server("a", uptime_seconds=2 * 3600, clock_skew_seconds=-300),
                                   server("b", uptime_seconds=40 * 86400, clock_skew_seconds=2)],
                                  {}, {}, THRESHOLDS, NOW)
    assert sorted((i["severity"], i["title"]) for i in items) == [
        ("info", "a restarted 2.0 h ago"), ("warning", "a clock is 300 s behind")]


def test_inode_exhaustion():
    fs = {"a": [mount("/scratch", 30, inodes=96)]}
    items = build_attention_items([server("a")], {}, {}, THRESHOLDS, NOW, filesystems_by_server=fs)
    assert [(i["severity"], i["title"]) for i in items] == [("critical", "a /scratch is running out of inodes")]


def test_forecast_still_applies_with_mount_data():
    fs = {"a": [mount("/", 60)]}
    items = build_attention_items([server("a", disk_percentage=60)], {"a": 2.0}, {}, THRESHOLDS, NOW,
                                  filesystems_by_server=fs)
    assert [(i["severity"], i["category"]) for i in items] == [("warning", "disk")]


def test_pressure_saturated_disk_and_nic_errors():
    s = server("a", psi_io_full_avg60=25.0, psi_memory_full_avg60=None)
    io = {"a": [{"device": "dm-0", "name": "vg-root", "util_percent": 95, "await_ms": 40},
                {"device": "sdb", "name": "sdb", "util_percent": None}]}
    net = {"a": [{"interface": "eth0", "rx_errors_delta": 50, "tx_errors_delta": 0},
                 {"interface": "eth1", "rx_errors_delta": None, "tx_errors_delta": None}]}
    titles = sorted(i["title"] for i in build_attention_items(
        [s], {}, {}, THRESHOLDS, NOW, disk_io_by_server=io, network_by_server=net))
    assert titles == ["a disk vg-root is saturated", "a eth0 has network errors",
                      "a jobs are stalling on storage"]


from utils.insights import build_license_items  # noqa: E402


def snap(vendor, status="ok", minutes_ago=3, error=None):
    return {"vendor": vendor, "status": status, "error": error,
            "timestamp": NOW - timedelta(minutes=minutes_ago)}


def test_license_pool_exhausted_names_longest_holder():
    features = [{"vendor": "synopsys", "feature": "DC-Expert", "issued": 2, "in_use": 2}]
    checkouts = [
        {"vendor": "synopsys", "feature": "DC-Expert", "username": "bob", "server_name": "KSRC2",
         "client_host": "ksrc2.x", "start_at": NOW - timedelta(hours=3)},
        {"vendor": "synopsys", "feature": "DC-Expert", "username": "alice", "server_name": None,
         "client_host": "laptop7", "start_at": NOW - timedelta(days=3)},
    ]
    items = build_license_items([snap("synopsys")], features, checkouts, NOW)
    assert [(i["severity"], i["title"]) for i in items] == [("warning", "All 2 DC-Expert licenses are in use")]
    assert items[0]["detail"] == "Held by alice on laptop7 (3 d), bob on KSRC2 (3 h)."
    assert "longest held: alice" in items[0]["action"]


def test_license_query_states():
    items = build_license_items(
        [snap("all", "failed", error="SSH connection failed"), snap("cadence", "partial", error="239 features report errors"),
         snap("synopsys", minutes_ago=45)], [], [], NOW)
    assert sorted((i["severity"], i["title"]) for i in items) == [
        ("info", "Cadence license usage is incomplete"),
        ("warning", "License usage cannot be read"),
        ("warning", "Synopsys license usage is out of date"),
    ]


def test_busy_but_not_full_is_info_and_unissued_ignored():
    features = [{"vendor": "synopsys", "feature": "VCS", "issued": 10, "in_use": 8},
                {"vendor": "synopsys", "feature": "Odd", "issued": 0, "in_use": 1}]
    items = build_license_items([snap("synopsys")], features, [], NOW)
    assert [(i["severity"], i["title"]) for i in items] == [("info", "VCS: 8 of 10 licenses in use")]


def test_stopped_service_and_failed_units_and_zombies():
    svcs = {"a": [{"service": "sshd", "state": "failed", "monitored": True},
                  {"service": "crond", "state": "active", "monitored": True},
                  {"service": "autofs", "state": "missing", "monitored": True},
                  {"service": "insights-client", "state": "failed", "monitored": False}]}
    items = build_attention_items([server("a", procs_zombie=250)], {}, {}, THRESHOLDS, NOW,
                                  services_by_server=svcs)
    assert sorted((i["severity"], i["title"]) for i in items) == [
        ("info", "1 failed system unit on a"),
        ("info", "a has 250 zombie processes"),
        ("warning", "sshd is not running on a"),
    ]


from datetime import date  # noqa: E402

from utils.insights import license_validity  # noqa: E402

TODAY = date(2026, 10, 12)


def expiry(feature, expires=None, permanent=False):
    return {"feature": feature, "expires": expires, "permanent": permanent, "observed_at": NOW}


def test_license_validity_states():
    assert license_validity([], TODAY) is None  # never read: unknown, not invalid
    valid = license_validity([expiry("a", date(2028, 5, 17)), expiry("b", date(2026, 12, 12))], TODAY)
    assert (valid["state"], valid["next_expiry"], valid["days_left"], valid["valid_until"]) == \
        ("valid", "2026-12-12", 61, "2028-05-17")
    expiring = license_validity([expiry("a", date(2026, 11, 6)), expiry("b", date(2026, 11, 6))], TODAY)
    assert (expiring["state"], expiring["days_left"], expiring["next_expiry_features"]) == ("expiring", 25, 2)
    partly = license_validity([expiry("old", date(2026, 1, 1)), expiry("new", date(2028, 1, 1))], TODAY)
    assert (partly["state"], partly["expired"], partly["expired_examples"]) == ("partly_expired", 1, ["old"])
    assert license_validity([expiry("old", date(2026, 1, 1))], TODAY)["state"] == "expired"


def test_license_validity_newest_increment_and_permanent_win():
    v = license_validity([expiry("a", date(2026, 1, 1)), expiry("a", date(2027, 1, 1)),
                          expiry("p", permanent=True)], TODAY)
    assert (v["state"], v["expired"], v["features"], v["permanent"], v["valid_until"]) == \
        ("valid", 0, 2, True, None)


def test_license_expiry_attention_items():
    soon = {"synopsys": license_validity([expiry(f"f{i}", date(2026, 11, 6)) for i in range(3)], TODAY),
            "cadence": license_validity([expiry("x", date(2026, 10, 15)), expiry("y", date(2028, 1, 1))], TODAY),
            "never": None}
    items = build_license_items([snap("synopsys"), snap("cadence")], [], [], NOW, validity=soon)
    assert [(i["severity"], i["title"], i["detail"]) for i in items] == [
        ("critical", "Cadence licenses expire in 3 days", "1 of 2 Cadence features expire on 15 Oct 2026."),
        ("warning", "Synopsys licenses expire in 25 days", "All 3 Synopsys features expire on 6 Nov 2026."),
    ]


def _hardware(**details):
    return build_attention_items([server("A", **details.pop("metrics", {}))], {}, {}, THRESHOLDS, NOW,
                                 **{k: {"A": v} for k, v in details.items()})


def test_degraded_raid1_is_critical_and_healthy_or_container_arrays_are_quiet():
    degraded = {"array_name": "md126", "level": "raid1", "state": "clean", "raid_disks": 2,
                "degraded": 1, "failed": 0, "sync_action": "idle", "sync_percent": None}
    items = _hardware(raid_by_server=[degraded])
    assert [(i["severity"], i["category"]) for i in items] == [("critical", "hardware")]
    assert "running on 1 of 2 disks; one more disk failure loses its data" in items[0]["detail"]

    healthy = dict(degraded, degraded=0)
    assert _hardware(raid_by_server=[healthy]) == []

    rebuilding = dict(degraded, sync_action="recover", sync_percent=42.0)
    assert "Recover is 42% done" in _hardware(raid_by_server=[rebuilding])[0]["detail"]
    resync = dict(healthy, sync_action="resync", sync_percent=10.0)
    assert [i["severity"] for i in _hardware(raid_by_server=[resync])] == ["info"]


def test_raid6_missing_one_disk_still_has_redundancy():
    md = {"array_name": "md0", "level": "raid6", "state": "clean", "raid_disks": 6,
          "degraded": 1, "failed": 0, "sync_action": "idle", "sync_percent": None}
    assert "less redundancy than designed" in _hardware(raid_by_server=[md])[0]["detail"]


def test_offline_disk_and_ext4_errors():
    disks = [{"device": "sda", "model": "WDC", "state": "running"},
             {"device": "nvme0n1", "model": "", "state": "live"},
             {"device": "sdb", "model": "ST2000", "state": "offline"}]
    items = _hardware(disk_states_by_server=disks)
    assert [i["title"] for i in items] == ["A disk sdb is offline"]

    fs = [{"device": "dm-0", "name": "vg-root", "errors_count": 3, "last_error_at": datetime(2026, 9, 30, 8, 0)},
          {"device": "dm-1", "name": "vg-home", "errors_count": 0, "last_error_at": None}]
    items = _hardware(fs_errors_by_server=fs)
    assert [i["severity"] for i in items] == ["warning"]
    assert "3 errors on dm-0, most recently 2026-09-30 08:00" in items[0]["detail"]


def test_ecc_errors_and_throttling():
    assert _hardware(metrics={"ecc_corrected": 5, "ecc_corrected_delta": 0, "ecc_uncorrected": 0}) == []
    items = _hardware(metrics={"ecc_corrected": 7, "ecc_corrected_delta": 2, "ecc_uncorrected": 0})
    assert [i["severity"] for i in items] == ["warning"]
    items = _hardware(metrics={"ecc_corrected": 7, "ecc_corrected_delta": 2, "ecc_uncorrected": 1})
    assert [i["severity"] for i in items] == ["critical"]
    items = _hardware(metrics={"cpu_throttle_delta": 12})
    assert [i["severity"] for i in items] == ["info"]


def test_temperatures_against_the_sensor_limit():
    temps = [{"sensor_id": "hwmon1", "chip": "coretemp", "sensor": "Package id 0", "temp_c": 60, "limit_c": 84},
             {"sensor_id": "hwmon2", "chip": "coretemp", "sensor": "Package id 1", "temp_c": 76, "limit_c": 84},
             {"sensor_id": "hwmon0", "chip": "", "sensor": "", "temp_c": 121, "limit_c": 120},
             {"sensor_id": "hwmon3", "chip": "acpitz", "sensor": "", "temp_c": 90, "limit_c": None}]
    items = _hardware(temperatures_by_server=temps)
    assert [(i["severity"], i["metric"]["sensor"]) for i in items] == [
        ("critical", "hwmon0"), ("warning", "coretemp Package id 1")]


def _disk(**overrides):
    d = {"device": "sda", "protocol": "ata", "model": "WDC WD2003FZEX", "serial": "WD-1", "rotation_rpm": 7200,
         "exit_status": 0, "health": "passed", "temperature_c": 40, "power_on_hours": 69986,
         "reallocated": 0, "pending": 0, "offline_uncorrectable": 0, "reported_uncorrect": None,
         "crc_errors": 0, "media_errors": None, "percentage_used": None, "available_spare": None,
         "spare_threshold": None, "reallocated_before": 0, "pending_before": 0,
         "media_errors_before": None, "crc_errors_before": 0}
    d.update(overrides)
    return d


def test_healthy_disks_and_stale_smart_cache():
    assert _hardware(disk_health_by_server=[_disk(), _disk(device="nvme0", protocol="nvme", rotation_rpm=0,
                                                          percentage_used=9, available_spare=100,
                                                          spare_threshold=5, media_errors=0)]) == []
    items = _hardware(metrics={"smart_cache_age_seconds": 5 * 3600})
    assert [(i["severity"], i["title"]) for i in items] == [("warning", "A disk health data is 5 h old")]


def test_disk_with_pending_sectors_is_failing_even_when_smart_passes():
    # KSRC2 sde as recorded: overall PASSED, but thousands of unreadable sectors
    d = _disk(exit_status=192, reallocated=7691, pending=5677, offline_uncorrectable=5677,
              reported_uncorrect=8076, power_on_hours=21404, model="ST2000DM001-1CH164", serial="W1")
    items = _hardware(disk_health_by_server=[d])
    assert len(items) == 1
    item = items[0]
    assert (item["severity"], item["title"]) == ("critical", "A disk sda is failing")
    assert "5677 sectors cannot be read (pending)" in item["detail"]
    assert "7691 sectors already reallocated" in item["detail"]
    assert "self-test" in item["detail"]
    assert "2.4 years powered on" in item["detail"]
    assert "serial W1" in item["action"] and "do not add it back" in item["action"]


def test_growth_wear_spare_and_temperature():
    grew = _disk(reallocated=12, reallocated_before=4)
    item = _hardware(disk_health_by_server=[grew])[0]
    assert item["severity"] == "warning" and "8 new reallocated sectors in the last 7 days" in item["detail"]

    crc = _disk(crc_errors=30, crc_errors_before=2)
    assert "cable" in _hardware(disk_health_by_server=[crc])[0]["action"]

    nvme = dict(protocol="nvme", rotation_rpm=0, media_errors=0, available_spare=100, spare_threshold=10)
    assert _hardware(disk_health_by_server=[_disk(**nvme, percentage_used=85)])[0]["severity"] == "warning"
    assert _hardware(disk_health_by_server=[_disk(**dict(nvme, available_spare=5))])[0]["severity"] == "critical"
    # Flash runs warmer than spinning disks before it matters
    assert _hardware(disk_health_by_server=[_disk(**nvme, temperature_c=60)]) == []
    hot = _hardware(disk_health_by_server=[_disk(temperature_c=58)])[0]
    assert (hot["severity"], hot["title"]) == ("warning", "A disk sda is running hot")


def test_standby_and_unsupported_disks_are_quiet():
    quiet = [_disk(health="standby", exit_status=2, temperature_c=None),
             _disk(device="sdb", health="unsupported", exit_status=4, temperature_c=None, power_on_hours=None)]
    assert _hardware(disk_health_by_server=quiet) == []


# ── Phase 5: memory events, system state, NFS, NIC links, GPUs ──────────────

from utils.insights import gpu_display_name, gpu_summary  # noqa: E402


def _titles(items):
    return sorted((i["severity"], i["title"]) for i in items)


def test_oom_kill_names_the_program_and_its_owner_for_a_day():
    recent = server("a", oom_last_at=NOW - timedelta(hours=3), oom_last_process="vcs", oom_last_user="alice",
                    oom_kills_delta=2)
    old = server("b", oom_last_at=NOW - timedelta(days=3), oom_last_process="java")
    counter_only = server("c", oom_kills_delta=1)  # kernel log not readable: the counter still tells
    items = build_attention_items([recent, old, counter_only], {}, {}, THRESHOLDS, NOW)
    assert _titles(items) == [("warning", "a ran out of memory and killed vcs (alice)"),
                              ("warning", "c killed 1 process for lack of memory")]
    a = next(i for i in items if i["server"] == "a")
    assert "3 h ago" in a["detail"] and "2 processes were killed" in a["detail"] and "Tell alice" in a["action"]


def test_swap_traffic_decides_between_thrashing_and_idle_pages():
    thrash = server("a", swap_percentage=20, swap_in_pps=300.0, swap_out_pps=100.0)
    idle = server("b", swap_percentage=80, swap_in_pps=0.0, swap_out_pps=1.5)
    unknown = server("c", swap_percentage=80)  # first run after an upgrade: no rate yet
    assert _titles(build_attention_items([thrash, idle, unknown], {}, {}, THRESHOLDS, NOW)) == [
        ("info", "b swap is 80% used but quiet"), ("warning", "a is swapping heavily"),
        ("warning", "c swap is 80% used")]


def test_file_handles_reboot_pending_and_time_sync():
    items = build_attention_items([
        server("a", file_handles_used=96, file_handles_max=100),
        server("b", reboot_required=True, reboot_reason="kernel 5.14.0-741.32.1.el9_9.x86_64 installed"),
        server("c", time_sync="none"),
        server("d", time_sync="chrony", time_synced=False),
        server("e", time_sync="ntp", time_synced=False, clock_skew_seconds=-400),  # folded into the skew item
        server("f", time_sync="chrony", time_synced=True, file_handles_used=10, file_handles_max=2 ** 63 - 1),
    ], {}, {}, THRESHOLDS, NOW)
    assert _titles(items) == [("critical", "a is running out of open files"),
                              ("info", "b needs a reboot to finish updates"),
                              ("warning", "c has no time synchronisation running"),
                              ("warning", "d clock is not synchronised"),
                              ("warning", "e clock is 400 s behind")]
    skew = next(i for i in items if i["server"] == "e")
    assert "ntpd is running but has no usable time server" in skew["detail"] and "ntpq -pn" in skew["action"]
    assert next(i for i in items if i["server"] == "b")["detail"].startswith("Kernel 5.14.0")


def _nfs(source="nas:/lab", **rates):
    row = {"mount_point": "/lab", "source": source, "read_ms": 5.0, "write_ms": 8.0, "getattr_ms": 1.0,
           "retrans_delta": 0, "timeouts_delta": 0, "ops_delta": 5000}
    row.update(rates)
    return row


def test_nfs_problems_are_grouped_per_export():
    servers = [server("a"), server("b"), server("c")]
    # Slow everywhere: the NFS server; timeouts on one: that client's path
    nfs = {"a": [_nfs(read_ms=250.0)], "b": [_nfs(read_ms=180.0, timeouts_delta=3)], "c": [_nfs(getattr_ms=60.0)]}
    items = build_attention_items(servers, {}, {}, THRESHOLDS, NOW, nfs_by_server=nfs)
    assert _titles(items) == [("warning", "NFS /lab is slow"), ("warning", "NFS /lab stopped answering")]
    slow = next(i for i in items if i["title"].endswith("slow"))
    assert "every server that mounts it" in slow["detail"] and "storage administrator" in slow["action"]
    stopped = next(i for i in items if "stopped" in i["title"])
    assert stopped["server"] == "b" and "(fine on a, c)" in stopped["detail"]


def test_nfs_retransmits_need_a_rate_and_a_count():
    nfs = {"a": [_nfs(retrans_delta=60, ops_delta=1000)], "b": [_nfs(retrans_delta=5, ops_delta=50)]}
    items = build_attention_items([server("a"), server("b")], {}, {}, THRESHOLDS, NOW, nfs_by_server=nfs)
    assert [(i["server"], i["title"]) for i in items] == [("a", "NFS /lab calls are being resent")]
    assert "a 60 (6.0%)" in items[0]["detail"]


def test_link_state_items():
    nics = [
        {"interface": "em1", "operstate": "up", "speed_mbps": 100, "duplex": "full", "carrier_changes_delta": 0},
        {"interface": "em2", "operstate": "up", "speed_mbps": 1000, "duplex": "full", "carrier_changes_delta": 6},
        {"interface": "em3", "operstate": "down", "master": "bond0", "mii_status": "down"},
        {"interface": "em4", "operstate": "up", "speed_mbps": 10000, "master": "bond0", "mii_status": "up",
         "link_failures_delta": 1},
        {"interface": "p1p1", "operstate": "down", "speed_mbps": None, "carrier_changes_delta": 1},  # unused port
        {"interface": "em5", "operstate": "up", "speed_mbps": 1000, "duplex": "half"},
    ]
    items = build_attention_items([server("a")], {}, {}, THRESHOLDS, NOW, network_by_server={"a": nics})
    assert _titles(items) == [("warning", "a bond0 member em3 is down"), ("warning", "a em1 is linked at 100 Mb/s"),
                              ("warning", "a em2 link is dropping"), ("warning", "a em4 link is dropping"),
                              ("warning", "a em5 runs at half duplex")]
    assert "3 times" in next(i for i in items if "em2" in i["title"])["detail"]


def _gpu(**overrides):
    row = {"slot": "0000:3b:00.0", "vendor_id": "10de", "device_id": "1c30", "name": "Quadro P2000",
           "driver": "nvidia", "smi_state": "ok", "memory_total_mb": 5120, "memory_used_mb": 512,
           "util_percent": 60, "temperature_c": 60, "ecc_uncorrected": None, "compute_cap": "6.1", "processes": []}
    row.update(overrides)
    return row


def test_gpu_names_and_cuda_verdicts():
    assert gpu_display_name({"vendor_id": "1002", "name": "Oland GL [FirePro W2100]"}) == ("AMD FirePro W2100", "FirePro W2100")
    assert gpu_display_name({"vendor_id": "10de", "name": "NVIDIA T400 4GB"}) == ("NVIDIA T400 4GB", "T400 4GB")
    assert gpu_display_name({"vendor_id": "10de", "device_id": "1fb2", "name": None}) == ("NVIDIA GPU (device 1fb2)", "NVIDIA GPU")

    ok = gpu_summary(_gpu(), {"gpu_cuda_version": "12.2"})
    assert (ok["status"], ok["cuda"], ok["verdict"], ok["memory_total_gb"], ok["memory_free_gb"]) == \
        ("cuda", True, "CUDA 12.2 · compute 6.1", 5.0, 4.5)
    legacy = gpu_summary(_gpu(compute_cap=None), {"gpu_driver_version": "390.157"})  # no CUDA line before 410
    assert legacy["verdict"] == "CUDA 9.1"
    assert gpu_summary(_gpu(driver=None, smi_state=None), {})["verdict"] == "No CUDA: NVIDIA driver not installed"
    assert gpu_summary(_gpu(driver="nouveau", smi_state=None), {})["status"] == "nouveau"
    assert gpu_summary(_gpu(smi_state="error"), {})["status"] == "not_responding"
    amd = gpu_summary({"vendor_id": "1002", "name": "Cayman LE GL [FirePro V5900]", "driver": "radeon"}, {})
    assert (amd["status"], amd["cuda"], amd["verdict"]) == ("display", False, "Graphics only · no CUDA (radeon driver)")
    assert gpu_summary({"vendor_id": "8086", "name": "UHD 630", "driver": "i915"})["verdict"].startswith("Integrated")


def test_hardware_profile_lists_cuda_gpus_first_and_placement_can_require_one():
    amd = {"slot": "0000:05:00.0", "vendor_id": "1002", "name": "Cayman [FirePro V5900]", "driver": "radeon"}
    cuda_server = server("gpu", gpus=[amd, _gpu()], gpu_cuda_version="12.2")
    unbound = server("unbound", gpus=[_gpu(driver=None, smi_state=None, memory_total_mb=None)])
    display = server("display", gpus=[amd])
    hw = hardware_profile(cuda_server)
    assert [g["status"] for g in hw["gpus"]] == ["cuda", "display"] and hw["cuda_gpus"] == 1
    ranked = rank_placement([display, unbound, cuda_server], NOW, {"gpu": True})
    assert [r["server_name"] for r in ranked] == ["gpu", "display", "unbound"]
    by = {r["server_name"]: r for r in ranked}
    assert by["gpu"]["gpu_free_gb"] == 4.5 and by["gpu"]["best_for"]
    assert by["display"]["unmet"] == ["no CUDA GPU"]
    assert by["unbound"]["unmet"] == ["NVIDIA GPU without a working driver"]
    assert hardware_profile({})["gpus"] == [] and rank_placement([display], NOW)[0]["gpu_free_gb"] is None


def test_gpu_attention_items():
    gpus = [
        _gpu(slot="0000:01:00.0", smi_state="error", memory_total_mb=None),
        _gpu(slot="0000:02:00.0", temperature_c=91, ecc_uncorrected=2),
        _gpu(slot="0000:03:00.0", util_percent=0, memory_used_mb=4800,
             processes=[{"username": "bob", "used_memory_mb": 4000}, {"username": "bob", "used_memory_mb": 800}]),
        _gpu(slot="0000:04:00.0", util_percent=0, memory_used_mb=4800, processes=[]),  # display server, no jobs
        {"slot": "0000:2d:00.0", "vendor_id": "10de", "device_id": "1fb2", "name": None, "driver": None},
        {"slot": "0000:05:00.0", "vendor_id": "1002", "name": "Cayman [FirePro V5900]", "driver": "radeon"},
    ]
    items = build_attention_items([server("a")], {}, {}, THRESHOLDS, NOW, gpus_by_server={"a": gpus})
    assert _titles(items) == [("critical", "a GPU NVIDIA Quadro P2000 has uncorrectable memory errors"),
                              ("critical", "a GPU NVIDIA Quadro P2000 is at 91 °C"),
                              ("critical", "a GPU NVIDIA Quadro P2000 is not responding"),
                              ("info", "a GPU NVIDIA Quadro P2000 memory is held by idle jobs"),
                              ("info", "a has an NVIDIA GPU that CUDA cannot use")]
    held = next(i for i in items if "idle" in i["title"])
    assert held["detail"].startswith("bob (4.7 GB) holds 94%")
    unusable = next(i for i in items if "cannot use" in i["title"])
    assert unusable["detail"].startswith("NVIDIA GPU (device 1fb2): NVIDIA driver not installed.")
