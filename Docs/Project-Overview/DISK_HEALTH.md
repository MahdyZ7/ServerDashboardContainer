# Disk health (SMART)

The dashboard shows each physical disk's SMART health, power-on time, wear and
temperature, and raises alerts for failing, degrading, worn-out or hot disks.

SMART needs root, and the collector does not run anything as root. A root cron
job on each **physical** server writes a summary file every hour, and the
collector only reads it. Virtual machines (ku1rpaaxv007, ku1rpaaxv016) have no
SMART, so don't install it there.

| Piece | Location | Notes |
| --- | --- | --- |
| `smartmontools` | RHEL package | Usually already installed (`rpm -q smartmontools`) |
| `disk-health` script | `/usr/local/sbin/disk-health` | From `srcs/DataCollection/host/disk-health`; only runs `smartctl -a -n standby` (no self-tests, no settings, doesn't wake sleeping disks) |
| Cron entry | `/etc/cron.d/disk-health` | From `srcs/DataCollection/host/disk-health.cron`; hourly at :17 |
| Summary file | `/var/lib/server-monitor/disk-health.tsv` | Mode 0644, replaced atomically; header has `format=1` and `written_at` |

There is no daemon, no open port and no sudo rule. Works on RHEL 6 (smartmontools
5.43, text output) through RHEL 9.

## Install (as root on each physical server)

From a checkout of this repository (or copy the two files over first):

```bash
yum install -y smartmontools                       # if rpm -q smartmontools says not installed
install -m 0755 srcs/DataCollection/host/disk-health /usr/local/sbin/disk-health
install -m 0644 srcs/DataCollection/host/disk-health.cron /etc/cron.d/disk-health
/usr/local/sbin/disk-health && cat /var/lib/server-monitor/disk-health.tsv
```

Each line after the header is one disk (`smart=sda	ata	<model>	<serial>	...`).
The next collection run (within 15 minutes) picks it up; the disks then appear
under Server Details → Machine detail → Disk health.

## Check / troubleshoot

- `head -1 /var/lib/server-monitor/disk-health.tsv`: `written_at` should be less
  than an hour old. The dashboard warns when it is more than 3 h old.
- `/var/log/disk-health.log` has the script's errors (e.g. smartctl missing).
- Disks behind a hardware RAID controller appear when `smartctl --scan-open`
  lists them (`-d megaraid,N`). The current fleet uses Intel RST software RAID, so
  member disks are visible directly.

## Remove

```bash
rm -f /etc/cron.d/disk-health /usr/local/sbin/disk-health
rm -rf /var/lib/server-monitor
```

With the file gone the collector reports nothing for the server; existing rows
expire with the normal retention.

## What raises an alert

Thresholds are in `srcs/Backend/utils/insights.py`.

| Severity | Condition |
| --- | --- |
| Critical | SMART says failing or a pre-failure attribute is at its threshold; any pending, offline-uncorrectable or NVMe media errors; NVMe spare below its threshold; wear 100%; HDD ≥ 60 °C, SSD/NVMe ≥ 80 °C |
| Warning | Reallocated sectors or errors the disk could not correct; growth in reallocated, pending, media or CRC (cable) errors over 7 days; a self-test failure; wear ≥ 80%; HDD ≥ 55 °C, SSD/NVMe ≥ 70 °C; summary file older than 3 h |

SMART's overall verdict alone is not enough. KSRC2's sde reported `PASSED` with
5,677 unreadable sectors.
