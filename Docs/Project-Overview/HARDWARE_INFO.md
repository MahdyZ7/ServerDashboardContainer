# Hardware info (memory modules)

The dashboard shows each server's CPU model and clocks, x86-64 level
(v1–v4, plus AVX2 / AVX-512 / AMX), glibc and kernel, login limits and the
storage type under each filesystem without any setup: the collector reads them
as an ordinary user.

Memory **type, speed, ECC mode and DIMM slots** come from the firmware's SMBIOS
tables (`dmidecode`), which only root can read. A small root cron job on each
**physical** server writes a summary file after every boot and once a day, and the
collector only reads it. Without it, ECC still shows as "yes" where an EDAC memory
driver is loaded, and as unknown elsewhere. Virtual machines (ku1rpaaxv007,
ku1rpaaxv016) report the hypervisor's made-up values, so don't install it there.

| Piece | Location | Notes |
| --- | --- | --- |
| `dmidecode` | RHEL package | Usually already installed (`rpm -q dmidecode`) |
| `hardware-info` script | `/usr/local/sbin/hardware-info` | From `srcs/DataCollection/host/hardware-info`; only runs `dmidecode -t 16 -t 17` (reads, changes nothing) |
| Cron entry | `/etc/cron.d/hardware-info` | From `srcs/DataCollection/host/hardware-info.cron`; at boot and daily at 03:41 |
| Summary file | `/var/lib/server-monitor/hardware-info.tsv` | Mode 0644, replaced atomically; header has `format=1` and `written_at` |

No daemon, no open port, no sudo rule. Works on RHEL 6 (dmidecode 2.12) through RHEL 9.

## Install (as root on each physical server)

```bash
yum install -y dmidecode                           # if rpm -q dmidecode says not installed
install -m 0755 srcs/DataCollection/host/hardware-info /usr/local/sbin/hardware-info
install -m 0644 srcs/DataCollection/host/hardware-info.cron /etc/cron.d/hardware-info
/usr/local/sbin/hardware-info && cat /var/lib/server-monitor/hardware-info.tsv
```

```bash
cd /tmp
scp ayassin@10.10.19.173:/home/ayassin/Developer/ServerDashboardContainer/srcs/DataCollection/host/hardware-info.cron ./
scp ayassin@10.10.19.173:/home/ayassin/Developer/ServerDashboardContainer/srcs/DataCollection/host/hardware-info ./
install -m 0755 hardware-info /usr/local/sbin/hardware-info
install -m 0644 hardware-info.cron /etc/cron.d/hardware-info
/usr/local/sbin/hardware-info && cat /var/lib/server-monitor/hardware-info.tsv
```

### No repo (RHEL 6/7: KSRC1, KSRC2, KSRC4, KSRC6)

Check first: `rpm -q dmidecode || ls -l /usr/sbin/dmidecode`; most RHEL 6/7 installs
already have it. Otherwise download on KSRC7 (it has internet) and copy it over.
`dmidecode` needs only glibc.

**Option 1: CentOS vault RPM** (CentOS 6/7 are built from the RHEL sources). If a URL
returns 404, open its `Packages/` folder and take the `dmidecode-*` file listed there.

```bash
# on KSRC7
cd /tmp
curl -fLO https://vault.centos.org/6.10/os/x86_64/Packages/dmidecode-2.12-7.el6.x86_64.rpm      # RHEL 6
curl -fLO https://vault.centos.org/7.9.2009/os/x86_64/Packages/dmidecode-3.2-5.el7.x86_64.rpm   # RHEL 7

# on the server, as root (pick the el6 or el7 file)
scp ayassin@10.10.19.173:/tmp/dmidecode-2.12-7.el6.x86_64.rpm /tmp/
rpm -ivh /tmp/dmidecode-*.rpm      # a NOKEY signature warning is expected
dmidecode --version
```

**Option 2: one static binary for every server**, built on KSRC7 in an Alpine container:

```bash
docker run --rm -v /tmp:/out alpine:3.20 sh -c '
  apk add --no-cache build-base curl &&
  cd /tmp && curl -fsSL https://download.savannah.gnu.org/releases/dmidecode/dmidecode-3.6.tar.xz | tar xJ &&
  cd dmidecode-3.6 && make CFLAGS="-O2 -static" LDFLAGS="-static" dmidecode && strip dmidecode && cp dmidecode /out/'

# on the server, as root
scp ayassin@10.10.19.173:/tmp/dmidecode /tmp/ && install -m 0755 /tmp/dmidecode /usr/sbin/dmidecode
```

Install it in `/usr/sbin`: `hardware-info` sets `PATH=/usr/sbin:/usr/bin:/sbin:/bin` and
does not look in `/usr/local/sbin`. RHEL 6 has no `/sys/firmware/dmi/tables`, so
dmidecode reads `/dev/mem` instead (fine as root). The script parses dmidecode 2.12 output.

Expected output, for example:

```
#hardware-info format=1 written_at=1795586021 dmidecode=3.3
mem_type=DDR4
mem_speed_mts=2666
mem_rated_mts=2933
mem_ecc=Multi-bit ECC
mem_ecc_dimms=1
dimms_populated=12
dimm_slots=24
```

These are inventory facts, refreshed by the collector after a reboot and on the daily
disk run, so a new install shows up on the dashboard within a day (or right away
after `UPDATE server_inventory SET boot_id = NULL WHERE server_name = '...'`).

## What the values mean

- `mem_speed_mts` is the speed the memory actually runs at (slowest module). Lower
  than `mem_rated_mts` is normal with many DIMMs per channel or an older CPU.
- `mem_ecc` is the memory array's error correction as the firmware reports it.
  `mem_ecc_dimms=1` with `mem_ecc=None` means ECC modules in a board or BIOS mode
  that does not use them.
- The dashboard's ECC verdict: yes if an EDAC driver is loaded or the array reports
  ECC; no if the array reports none; unknown otherwise and on every VM.

## Check / troubleshoot

- `/var/log/hardware-info.log` has the script's errors (e.g. dmidecode missing).
- All memory fields empty on the dashboard: the file is missing or unreadable by the
  collector's account, or its header is not `format=1`.
