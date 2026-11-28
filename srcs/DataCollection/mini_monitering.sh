#!/usr/bin/env bash
# Host metrics for one server.
#   --kv               machine output: one key=value per line (format_version=3);
#                      an empty value means "not measured", never zero
#   --sample-seconds N CPU sampling window (default 1)
#   --services "a b"   services to report (default "sshd crond"); state is active,
#                      inactive, failed or missing (not installed). Other failed
#                      systemd units are reported too, flagged as not monitored.
#   --mounts "a b"     filesystems that must be mounted, matched by name against the
#                      mount point or source (default "KSRC_lab_share"); state is
#                      mounted, unresponsive (stat timed out) or missing
#   --known-boot-id ID leave out the inventory keys (architecture, operating_system,
#                      physical_cpus, CPU model/clocks/ISA level, kernel, glibc, limits,
#                      memory modules) when the server is still on boot ID: they only
#                      change across a reboot or an OS upgrade, so the collector keeps
#                      them in server_inventory and refreshes them daily. Without this
#                      option they are always printed, followed by inventory=1.
# Diagnostics go to stderr; stdout carries only the report.

export LC_ALL=C

kv=false
SAMPLE_SECONDS=1
SERVICES="sshd crond"
MOUNTS="KSRC_lab_share"
KNOWN_BOOT_ID=""
while [ $# -ne 0 ]; do
	case "$1" in
		--kv) kv=true ;;
		--sample-seconds) SAMPLE_SECONDS="$2"; shift ;;
		--services) SERVICES="$2"; shift ;;
		--mounts) MOUNTS="$2"; shift ;;
		--known-boot-id) KNOWN_BOOT_ID="$2"; shift ;;
	esac
	shift
done

# Strip characters that would break a key=value line
clean() { printf '%s' "$1" | tr -d '\r\n'; }

# boot_id changes on every boot: kernel counters from different boots are not comparable
BOOT_ID=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)

# Inventory: facts that change only across a reboot (kernel, sockets) or an OS upgrade
INVENTORY=true
[ -n "$BOOT_ID" ] && [ "$BOOT_ID" = "$KNOWN_BOOT_ID" ] && INVENTORY=false
ARCH="" OS="" PCPU=""
if $INVENTORY || ! $kv; then
	ARCH=$(uname -srvmo 2>/dev/null)
	if [ -r /etc/os-release ]; then
		OS=$(. /etc/os-release && echo "${NAME:-} ${VERSION_ID:-}")
	elif [ -r /etc/redhat-release ]; then
		OS=$(sed 's/ release / /; s/ (.*//' /etc/redhat-release)
	elif command -v lsb_release >/dev/null 2>&1; then
		OS="$(lsb_release -si 2>/dev/null) $(lsb_release -sr 2>/dev/null)"
	fi

	# Sockets. Some VMs omit "physical id"; then ask lscpu, else leave empty (NULL), never 0
	PCPU=$(grep 'physical id' /proc/cpuinfo | sort -u | wc -l)
	if [ "$PCPU" -eq 0 ]; then
		PCPU=$(LC_ALL=C lscpu 2>/dev/null | awk -F: '/^Socket\(s\)/ { gsub(/ /, "", $2); print $2 }')
		case "$PCPU" in ''|*[!0-9]*|0) PCPU= ;; esac
	fi

	# CPU model, clocks and instruction set, from the first logical CPU (all CPUs of a host match)
	CPU_VENDOR=$(awk -F': *' '/^vendor_id/ {print $2; exit}' /proc/cpuinfo)
	CPU_MODEL=$(awk -F': *' '/^model name/ {gsub(/ +/, " ", $2); print $2; exit}' /proc/cpuinfo)
	CPU_FLAGS=" $(awk -F': *' '/^flags/ {print $2; exit}' /proc/cpuinfo) "
	has_flags() { local f; for f; do [[ $CPU_FLAGS == *" $f "* ]] || return 1; done; }
	# x86-64 microarchitecture level (the psABI levels glibc's ld.so --help lists). A VM
	# reports what the hypervisor passes through, which is what programs can use there.
	ISA_LEVEL=""
	if [ "$(uname -m)" = x86_64 ] && has_flags lm sse2; then
		ISA_LEVEL=1
		if has_flags cx16 lahf_lm popcnt pni sse4_1 sse4_2 ssse3; then
			ISA_LEVEL=2
			if has_flags avx avx2 bmi1 bmi2 f16c fma abm movbe xsave; then
				ISA_LEVEL=3
				has_flags avx512f avx512bw avx512cd avx512dq avx512vl && ISA_LEVEL=4
			fi
		fi
	fi
	CPU_EXT=$(for f in avx avx2 fma avx512f avx512_vnni avx512_bf16 amx_tile; do has_flags "$f" && printf '%s,' "$f"; done)
	CPU_EXT=${CPU_EXT%,}
	# Max = cpufreq's limit (turbo with intel_pstate/amd-pstate). Base = intel_pstate's
	# base_frequency, else the "@ 2.20GHz" in Intel model names, else (a VM without
	# cpufreq) the clock the hypervisor reports.
	khz_to_mhz() { awk '$1 ~ /^[0-9]+$/ && $1 > 0 {printf "%d", $1 / 1000}' "$1" 2>/dev/null; }
	CPUFREQ=/sys/devices/system/cpu/cpu0/cpufreq
	CPU_MAX_MHZ=$(khz_to_mhz "$CPUFREQ/cpuinfo_max_freq")
	CPU_BASE_MHZ=$(khz_to_mhz "$CPUFREQ/base_frequency")
	[ -z "$CPU_BASE_MHZ" ] && CPU_BASE_MHZ=$(printf '%s\n' "$CPU_MODEL" | awk 'match($0, /@ *[0-9.]+ *GHz/) {
		s = substr($0, RSTART, RLENGTH); gsub(/[@ GHz]/, "", s); printf "%d", s * 1000 }')
	[ -z "$CPU_BASE_MHZ" ] && [ ! -d "$CPUFREQ" ] && CPU_BASE_MHZ=$(awk -F': *' '/^cpu MHz/ {printf "%d", $2; exit}' /proc/cpuinfo)
	# acpi-cpufreq reports base + 1 MHz to mean "turbo available", not the turbo clock: unknown
	[ -n "$CPU_MAX_MHZ" ] && [ -n "$CPU_BASE_MHZ" ] && [ $((CPU_MAX_MHZ - CPU_BASE_MHZ)) -le 1 ] &&
		[ $((CPU_MAX_MHZ - CPU_BASE_MHZ)) -ge 0 ] && CPU_MAX_MHZ=""
	# L3 shared by CPU 0 (one socket on Intel, one core complex on AMD), in KiB
	L3_KB=""
	for c in /sys/devices/system/cpu/cpu0/cache/index*; do
		[ "$(cat "$c/level" 2>/dev/null)" = 3 ] &&
			L3_KB=$(awk '/^[0-9]+K$/ {print $0 + 0} /^[0-9]+M$/ {print $0 * 1024}' "$c/size" 2>/dev/null)
	done

	KERNEL=$(uname -r)
	GLIBC=$(getconf GNU_LIBC_VERSION 2>/dev/null | awk '{print $2}')
	[ -z "$GLIBC" ] && GLIBC=$(ldd --version 2>/dev/null | awk 'NR == 1 {print $NF}')
	# Limits of this login session (pam_limits gives SSH logins the same; a per-group
	# rule in limits.d can still differ for other accounts). -1 = unlimited.
	limit() { local v; v=$(ulimit "$@" 2>/dev/null); [ "$v" = unlimited ] && v=-1; [[ $v =~ ^-?[0-9]+$ ]] && echo "$v"; }
	NOFILE_SOFT=$(limit -Sn) NOFILE_HARD=$(limit -Hn) NPROC_SOFT=$(limit -Su)
	# An EDAC memory controller driver only registers where the platform reports memory errors
	EDAC=0
	ls -d /sys/devices/system/edac/mc/mc[0-9]* >/dev/null 2>&1 && EDAC=1

	# Memory modules (type, speed, ECC, slots) from dmidecode need root: the root
	# hardware-info cron job (host/hardware-info) caches them; no file = not installed
	HWINFO_CACHE=${HWINFO_CACHE:-/var/lib/server-monitor/hardware-info.tsv}
	HWINFO_LINES=""
	if [ -r "$HWINFO_CACHE" ] && head -n 1 "$HWINFO_CACHE" | grep -q '^#hardware-info format=1 '; then
		HWINFO_LINES=$(grep -E '^(mem_type|mem_speed_mts|mem_rated_mts|mem_ecc|mem_ecc_dimms|dimms_populated|dimm_slots)=' \
			"$HWINFO_CACHE" | tr -d '\r')
	fi
fi

# A VM's disks and memory are the host's: no media type or ECC verdict from inside
VIRTUAL_MACHINE=0
grep -m 1 '^flags' /proc/cpuinfo | grep -qw hypervisor && VIRTUAL_MACHINE=1

# Logical CPUs stay per run: CPU hotplug and VM resizes change them, and free-core math needs today's value
VCPU=$(getconf _NPROCESSORS_ONLN 2>/dev/null || grep -c '^processor' /proc/cpuinfo)

# Memory from /proc/meminfo; "used" means not available to new work (MemTotal - MemAvailable)
read -r MEM_TOTAL_KB MEM_AVAIL_KB SWAP_TOTAL_KB SWAP_FREE_KB < <(awk '
	/^MemTotal:/ {t=$2} /^MemAvailable:/ {a=$2} /^MemFree:/ {f=$2}
	/^Buffers:/ {b=$2} /^Cached:/ {c=$2} /^SwapTotal:/ {st=$2} /^SwapFree:/ {sf=$2}
	END { if (a == "") a = f + b + c; print t, a, st, sf }' /proc/meminfo)
RAM_TOTAL=$(awk -v t="$MEM_TOTAL_KB" 'BEGIN {printf "%.2fG", t/1048576}')
RAM_USED=$(awk -v t="$MEM_TOTAL_KB" -v a="$MEM_AVAIL_KB" 'BEGIN {printf "%.2fG", (t-a)/1048576}')
RAM_PERC=$(awk -v t="$MEM_TOTAL_KB" -v a="$MEM_AVAIL_KB" 'BEGIN {if (t > 0) printf "%.0f", (t-a)/t*100}')
RAM_AVAIL_MB=$((MEM_AVAIL_KB / 1024))
SWAP_TOTAL_MB=$((SWAP_TOTAL_KB / 1024))
SWAP_USED_MB=$(((SWAP_TOTAL_KB - SWAP_FREE_KB) / 1024))
SWAP_PERC=$(awk -v t="$SWAP_TOTAL_KB" -v f="$SWAP_FREE_KB" 'BEGIN {if (t > 0) printf "%.0f", (t-f)/t*100; else print 0}')

read -r LOAD_1 LOAD_5 LOAD_15 _ < /proc/loadavg

# CPU utilisation over a real sampling window. /proc/stat "cpu" columns:
# user nice system idle iowait irq softirq steal guest guest_nice.
# guest/guest_nice are already included in user/nice, so they are not added again.
cpu_sample() { awk '/^cpu / {print $2+$3+$4+$5+$6+$7+$8+$9, $5, $6, $9; exit}' /proc/stat; }
read -r TOTAL1 IDLE1 IOWAIT1 STEAL1 < <(cpu_sample)
sleep "$SAMPLE_SECONDS"
read -r TOTAL2 IDLE2 IOWAIT2 STEAL2 < <(cpu_sample)
read -r CPU_USAGE CPU_IOWAIT CPU_STEAL < <(awk \
	-v t1="$TOTAL1" -v t2="$TOTAL2" -v i1="$IDLE1" -v i2="$IDLE2" \
	-v w1="$IOWAIT1" -v w2="$IOWAIT2" -v s1="$STEAL1" -v s2="$STEAL2" 'BEGIN {
	dt = t2 - t1
	if (dt <= 0) { print "", "", ""; exit }   # no valid sample: unknown, not 0%
	# Busy excludes idle, iowait and steal; those are reported separately
	printf "%.1f %.1f %.1f\n", (dt-(i2-i1)-(w2-w1)-(s2-s1))/dt*100, (w2-w1)/dt*100, (s2-s1)/dt*100
}')

# Boot time from the kernel: `uptime -s` is missing on RHEL 6, and `who -b`
# prints no year under LC_ALL=C
BTIME=$(awk '/^btime/ {print $2}' /proc/stat)
LAST_BOOT=$(date -d "@$BTIME" '+%Y-%m-%d %H:%M:%S' 2>/dev/null)
UPTIME_SECONDS=$(awk '{printf "%d", $1}' /proc/uptime)
USER_LOG=$(who | awk '{print $1}' | sort -u | wc -l)

read -r PROCS_RUNNING PROCS_BLOCKED < <(awk '/^procs_running/ {r=$2} /^procs_blocked/ {b=$2} END {print r, b}' /proc/stat)
# Zombies: exited children their parent has not reaped
PROCS_ZOMBIE=$(ps -e -o stat= 2>/dev/null | grep -c '^Z')

# Service health. systemd hosts use systemctl; RHEL 6 uses init scripts
# (service status: 0 running, 1-2 dead with pid/lock file, 3 stopped).
service_state() {
	local name="$1" out load active
	if [ -d /run/systemd/system ]; then
		out=$(systemctl show -p LoadState -p ActiveState "$name.service" 2>/dev/null)
		load=$(echo "$out" | sed -n 's/^LoadState=//p')
		active=$(echo "$out" | sed -n 's/^ActiveState=//p')
		if [ "$load" = "not-found" ] || [ -z "$load" ]; then echo missing
		elif [ "$active" = "active" ] || [ "$active" = "reloading" ] || [ "$active" = "activating" ]; then echo active
		elif [ "$active" = "failed" ]; then echo failed
		else echo inactive
		fi
	elif [ -x "/etc/init.d/$name" ]; then
		"/etc/init.d/$name" status >/dev/null 2>&1 </dev/null
		case $? in
			0) echo active ;;
			1|2) echo failed ;;
			*) echo inactive ;;
		esac
	else
		echo missing
	fi
}
# A function, not inline in $( ): older bash 4.1 builds (RHEL 6) misparse the
# `)` of a case pattern inside a command substitution as its end
service_lines() {
	for name in $SERVICES; do printf 'svc=%s\t%s\t1\n' "$name" "$(service_state "$name")"; done
	# Any other failed systemd unit is worth knowing about too
	if [ -d /run/systemd/system ]; then
		systemctl list-units --state=failed --no-legend --plain 2>/dev/null </dev/null | awk '{print $1}' |
			sed 's/\.service$//' | while read -r unit; do
				case " $SERVICES " in *" $unit "*) ;; *) printf 'svc=%s\tfailed\t0\n' "$unit" ;; esac
			done
	fi
}
SERVICE_LINES=$(service_lines)

# Login sessions, one line each: kind user session from started_epoch idle_seconds viewers
HZ=$(getconf CLK_TCK)
NOW=$(date +%s)
proc_start() {
	awk -v b="$BTIME" -v hz="$HZ" '{rest = $0; sub(/^.*\) /, "", rest); split(rest, f, " "); printf "%d", b + f[20] / hz}' \
		"/proc/$1/stat" 2>/dev/null
}
# The sshd process serving this collector, so its own connection is not reported
SELF_SSHD=""
p=$$
while [ -n "$p" ] && [ "$p" -gt 1 ]; do
	case "$(tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null)" in sshd*) SELF_SSHD=$p; break ;; esac
	p=$(awk '/^PPid:/ {print $2}' "/proc/$p/status" 2>/dev/null)
done
# SSH with a terminal: utmp entries from a remote host (":0"/":1" are X displays,
# tmux registers its panes too). Idle = time since the terminal last saw input.
# `who -u` ends with "idle pid (host)"; the date in between has 2 or 3 words.
SSH_TTY_LINES=$(who -u 2>/dev/null | while read -r -a f; do
	n=${#f[@]}
	[ "$n" -ge 4 ] || continue
	last=${f[n-1]}
	[[ $last == \(*\) ]] || continue
	host=${last:1:${#last}-2} pid=${f[n-2]} tty=${f[1]}
	[[ -z $host || $host == :* || $host == tmux* ]] && continue
	atime=$(stat -c %X "/dev/$tty" 2>/dev/null)
	idle=""
	[ -n "$atime" ] && idle=$((NOW > atime ? NOW - atime : 0))
	printf 'sess=ssh\t%s\t%s\t%s\t%s\t%s\t\n' "${f[0]}" "$tty" "$host" "$(proc_start "$pid")" "$idle"
done)
# SSH without a terminal (VS Code, sftp, scp, port forwards): "sshd: user@notty"
SSH_NOTTY_LINES=$(ps -e -o pid= -o args= 2>/dev/null | awk -v self="$SELF_SSHD" '
	$1 != self && $2 ~ /^sshd(-session)?:$/ && $3 ~ /@notty$/ { sub(/@notty$/, "", $3); print $1, $3 }' |
	while read -r pid user; do
		printf 'sess=ssh\t%s\tnotty\t\t%s\t\t\n' "$user" "$(proc_start "$pid")"
	done)
# Established TCP connections as "local_port remote_addr" (IPv4 and v4-mapped IPv6)
ESTABLISHED=$(awk '
	function hex(s,   i, n) { n = 0; s = toupper(s); for (i = 1; i <= length(s); i++) n = n * 16 + index("0123456789ABCDEF", substr(s, i, 1)) - 1; return n }
	function ip4(h) { return hex(substr(h, 7, 2)) "." hex(substr(h, 5, 2)) "." hex(substr(h, 3, 2)) "." hex(substr(h, 1, 2)) }
	FNR > 1 && $4 == "01" {
		split($2, l, ":"); split($3, r, ":"); a = r[1]
		if (length(a) == 8) addr = ip4(a)
		else if (substr(a, 1, 24) == "0000000000000000FFFF0000") addr = ip4(substr(a, 25))
		else if (a == "00000000000000000000000001000000") addr = "::1"
		else addr = "ipv6"
		print hex(l[2]), addr
	}' /proc/net/tcp /proc/net/tcp6 2>/dev/null)
# Established TCP sockets, IPv4 and IPv6 (a loopback connection has two)
TCP=$(printf '%s\n' "$ESTABLISHED" | grep -c .)
# VNC: one Xvnc per desktop. Its port is -rfbport, else 5900 + display number;
# viewers = clients connected to that port now (127.0.0.1 = through an SSH tunnel).
VNC_LINES=$(ps -C Xvnc,Xtigervnc,Xvnc-core -o pid= -o uid= -o args= 2>/dev/null | while read -r pid uid args; do
	user=$(getent passwd "$uid" | cut -d: -f1)
	read -r display port < <(awk '{
		d = ""; p = ""
		for (i = 1; i <= NF; i++) {
			if (d == "" && $i ~ /^:[0-9]+$/) d = $i
			if ($i == "-rfbport" && i < NF) p = $(i + 1)
			else if ($i ~ /^-?rfbport=/) { p = $i; sub(/^-?rfbport=/, "", p) }
		}
		if (p == "" && d != "") p = 5900 + substr(d, 2)
		print (d == "" ? "-" : d), (p ~ /^[0-9]+$/ && p > 0 ? p : "-")
	}' <<< "$args")
	viewers="" from=""
	if [ "$port" != "-" ]; then
		viewers=$(printf '%s\n' "$ESTABLISHED" | awk -v p="$port" '$1 == p' | grep -c .)
		from=$(printf '%s\n' "$ESTABLISHED" | awk -v p="$port" '$1 == p {print $2}' | sort -u | paste -sd, -)
	fi
	[ "$display" = "-" ] && display=""
	printf 'sess=vnc\t%s\t%s\t%s\t%s\t\t%s\n' "${user:-$uid}" "$display" "$from" "$(proc_start "$pid")" "$viewers"
done)
SESSION_LINES=$(printf '%s\n' "$VNC_LINES" "$SSH_TTY_LINES" "$SSH_NOTTY_LINES" | grep .)
# Distinct people, not sockets, counted from the session rows so the totals match them
distinct_users() { printf '%s\n' "$@" | awk -F'\t' 'NF > 1 {print $2}' | sort -u | grep -c .; }
ACTIVE_VNC=$(distinct_users "$VNC_LINES")
ACTIVE_SSH=$(distinct_users "$SSH_TTY_LINES" "$SSH_NOTTY_LINES")

# Required mounts, read from /proc/mounts (never hangs). A name matches a mount
# point or export path exactly or as its last component ("lab" matches /x/lab and
# nfs:/x/lab). An automount point is touched once to mount it; a mount that does
# not answer statfs within 10 s is unresponsive (SIGKILL: coreutils 8.4 on RHEL 6
# has no timeout -k).
find_mount() {
	awk -v n="$1" -v want="$2" '
		function ends(s, t) { return length(s) >= length(t) && substr(s, length(s) - length(t) + 1) == t }
		($3 == "autofs") == want && ($2 == n || ends($2, "/" n) || ends($1, ":" n) || ends($1, "/" n)) {
			print $2 "\t" $1 "\t" $3; exit
		}' /proc/mounts
}
MOUNT_LINES=$(for name in $MOUNTS; do
	found=$(find_mount "$name" 0)
	if [ -z "$found" ]; then
		auto=$(find_mount "$name" 1 | cut -f1)
		if [ -n "$auto" ]; then
			timeout -s KILL 10 stat -f -- "$auto/." >/dev/null 2>&1
			found=$(find_mount "$name" 0)
		fi
	fi
	if [ -z "$found" ]; then
		printf 'mnt=%s\tmissing\t\t\t\n' "$name"
		continue
	fi
	IFS=$'\t' read -r mp src fstype <<< "$found"
	state=unresponsive
	timeout -s KILL 10 stat -f -- "$mp" >/dev/null 2>&1 && state=mounted
	printf 'mnt=%s\t%s\t%s\t%s\t%s\n' "$name" "$state" "$mp" "$src" "$fstype"
done)

# Pressure stall information: share of the last 60 s that tasks waited on a
# resource. Empty when the kernel lacks PSI (before 4.20, or booted without psi=1).
psi() { awk -v kind="$2" '$1 == kind {sub("avg60=", "", $3); print $3}' "/proc/pressure/$1" 2>/dev/null; }
PSI_CPU_SOME=$(psi cpu some)
PSI_MEM_SOME=$(psi memory some)
PSI_MEM_FULL=$(psi memory full)
PSI_IO_SOME=$(psi io some)
PSI_IO_FULL=$(psi io full)

# Per-mount capacity and inodes, local and network. Mounts come from /proc/mounts
# (never hangs); each gets its own `stat -f`, all in parallel, so a hung NFS export
# costs at most STAT_TIMEOUT seconds and hides only itself. SIGKILL because NFS
# waits are killable but not interruptible (and RHEL 6 has no `timeout -k`).
# Line: mount fstype source size used avail inodes inodes_used state read_only media
#   (media is appended below, see fs_media)
#   state: mounted, unresponsive (no answer in time) or error (statfs failed);
#   sizes are empty unless mounted. Zero-size filesystems are left out, and one
#   filesystem mounted in several places (bind mounts) is reported once at its
#   shortest path, as df does.
STAT_TIMEOUT=5
PSEUDO_FS='^(proc|sysfs|devtmpfs|devpts|tmpfs|ramfs|rootfs|securityfs|cgroup2?|pstore|bpf|efivarfs|autofs|mqueue|hugetlbfs|debugfs|tracefs|configfs|fusectl|selinuxfs|binfmt_misc|rpc_pipefs|nfsd|usbfs|nsfs|squashfs|overlay|iso9660|udf|fuse[.](gvfsd-fuse|portal|lxcfs))$'
FILESYSTEMS=""
FS_TMP=$(mktemp -d 2>/dev/null)
if [ -n "$FS_TMP" ]; then
	trap 'rm -rf "$FS_TMP"' EXIT
	# mount fstype source read_only; a later mount on the same point hides the earlier one
	awk -v skip="$PSEUDO_FS" '
		function unescape(v) { gsub(/\\040/, " ", v); gsub(/\\011|\\012/, " ", v); return v }
		# /run/user/UID holds per-login desktop mounts (gvfs, document portal) that root cannot read
		$3 ~ skip || $1 ~ /^\/dev\/loop/ || $2 ~ /^\/run\/user\// { next }
		{
			mp = unescape($2)
			if (!(mp in row)) order[++n] = mp
			row[mp] = mp "\t" $3 "\t" unescape($1) "\t" ((("," $4 ",") ~ /,ro,/) ? 1 : 0)
		}
		END { for (k = 1; k <= n; k++) print row[order[k]] }' /proc/mounts > "$FS_TMP/mounts"
	count=0
	while IFS=$'\t' read -r mp _; do
		count=$((count + 1))
		# Output: "b f a S c d" from statfs, "dev N" (to merge bind mounts), then "rc N"
		{
			timeout -s KILL "$STAT_TIMEOUT" sh -c 'stat -f -c "%b %f %a %S %c %d" -- "$1" && stat -c "dev %d" -- "$1"' _ "$mp"
			echo "rc $?"
		} > "$FS_TMP/$count" 2>/dev/null </dev/null &
	done < "$FS_TMP/mounts"
	# Do not `wait`: a process stuck in uninterruptible I/O never exits. Results
	# missing at the deadline count as unresponsive.
	deadline=$((SECONDS + STAT_TIMEOUT + 2))
	while [ "$(cat "$FS_TMP"/[0-9]* 2>/dev/null | grep -c '^rc ')" -lt "$count" ] && [ "$SECONDS" -lt "$deadline" ]; do
		sleep 0.2
	done
	FILESYSTEMS=$(awk -F'\t' -v dir="$FS_TMP" '
		{
			f = dir "/" NR; rc = ""; dev = ""; b = ""
			while ((getline l < f) > 0) {
				split(l, x, " ")
				if (x[1] == "rc") rc = x[2]
				else if (x[1] == "dev") dev = x[2]
				else if (x[6] != "") { b = x[1]; fr = x[2]; av = x[3]; bs = x[4]; it = x[5]; ifree = x[6] }
			}
			close(f)
			if (rc == "0" && b != "") {
				if (b == 0) next
				state = "mounted"
				sizes = sprintf("%.0f\t%.0f\t%.0f\t%s\t%s", b * bs, (b - fr) * bs, av * bs, it, it - ifree)
			} else {
				state = (rc == "" || rc == "137") ? "unresponsive" : "error"
				sizes = "\t\t\t\t"
			}
			key = dev != "" ? "dev " dev : "src " $3
			if (key in best && length(mp[best[key]]) <= length($1)) next
			if (!(key in best)) order[++n] = key
			best[key] = NR; mp[NR] = $1
			line[NR] = sprintf("fs=%s\t%s\t%s\t%s\t%s\t%s", $1, $2, $3, sizes, state, $4)
		}
		END { for (k = 1; k <= n; k++) print line[best[order[k]]] }' "$FS_TMP/mounts")
fi

# Local disk totals from the mounted local filesystems (network filesystems are
# shared, so they are left out of a server's total), with df-style units
REMOTE_FS='^(nfs|nfs4|cifs|smbfs|smb3|lustre|gpfs|ceph|glusterfs|fuse[.](sshfs|glusterfs)|9p|afs)$'

# Storage under each filesystem, appended as the last fs= column: nvme, ssd, hdd, mixed
# (e.g. an LVM volume over SSD and HDD), network, virtual (VM disk) or empty (unknown,
# e.g. ZFS). Device-mapper and md devices are followed down to their disks.
block_media() {   # $1 = sysfs directory of a block device or partition
	local d=$1 s
	if [ -n "$(ls "$d/slaves" 2>/dev/null)" ]; then
		for s in "$d"/slaves/*; do block_media "$(readlink -f "$s")"; done
		return
	fi
	[ -e "$d/partition" ] && d=${d%/*}
	case ${d##*/} in
		nvme*) echo nvme ;;
		*) case $(cat "$d/queue/rotational" 2>/dev/null) in 1) echo hdd ;; 0) echo ssd ;; esac ;;
	esac
}
fs_media() {   # $1 = fstype, $2 = source
	if [[ $1 =~ $REMOTE_FS || $2 == *:* || $2 == //* ]]; then echo network; return; fi
	[[ $2 == /dev/* ]] || return 0
	[ "$VIRTUAL_MACHINE" = 1 ] && { echo virtual; return; }
	local name
	name=$(readlink -f "$2"); name=${name##*/}
	[ -e "/sys/class/block/$name" ] || return 0
	block_media "$(readlink -f "/sys/class/block/$name")" | sort -u | awk '{k = $0} END {if (NR) print (NR == 1 ? k : "mixed")}'
}
FILESYSTEMS=$(printf '%s\n' "$FILESYSTEMS" | while IFS= read -r line; do
	[ -n "$line" ] || continue
	IFS=$'\t' read -r _ fstype src _ <<< "$line"
	printf '%s\t%s\n' "$line" "$(fs_media "$fstype" "$src")"
done)

read -r DISK_USED DISK_TOTAL DISK_PERC < <(printf '%s\n' "$FILESYSTEMS" | awk -F'\t' -v remote="$REMOTE_FS" '
	function ceil(x) { return x == int(x) ? x : int(x) + 1 }   # df rounds up
	function human(v,   u, i) {
		split("K M G T P E", u, " "); v /= 1024; i = 1
		while (v >= 1024 && i < 6) { v /= 1024; i++ }
		return v < 10 ? sprintf("%.1f%s", ceil(v * 10) / 10, u[i]) : sprintf("%d%s", ceil(v), u[i])
	}
	$9 == "mounted" && $2 !~ remote && $3 !~ /:/ && $3 !~ /^\/\// { size += $4; used += $5; avail += $6; n++ }
	END { if (n && used + avail > 0) printf "%s %s %d\n", human(used), human(size), ceil(used / (used + avail) * 100) }')

# Per-device I/O counters for whole block devices. Line: device name reads
# sectors_read ms_reading writes sectors_written ms_writing ms_doing_io (sectors are 512 B)
BLOCK_DEVICES=$(awk '
	$3 ~ /^(loop|ram|sr|fd|zram)/ { next }
	{
		dev = $3; sysdir = "/sys/block/" dev
		# Partitions are not under /sys/block; every whole device has a "dev" file there
		devfile = sysdir "/dev"; ok = (getline line < devfile) > 0; close(devfile)
		if (!ok) next
		name = dev
		if ((getline line < (sysdir "/dm/name")) > 0) name = line
		close(sysdir "/dm/name")
		printf "blk=%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n", dev, name, $4, $6, $7, $8, $10, $11, $13
	}' /proc/diskstats)

# Per-interface counters for physical NICs and bonds (no lo, veth, bridges, docker)
NETWORK=$(for dir in /sys/class/net/*; do
	iface=${dir##*/}
	[ -e "$dir/device" ] || [[ $iface == bond* || $iface == team* ]] || continue
	st="$dir/statistics"
	printf 'net=%s' "$iface"
	for c in rx_bytes tx_bytes rx_packets tx_packets rx_errors tx_errors rx_dropped tx_dropped; do
		printf '\t%s' "$(cat "$st/$c" 2>/dev/null)"
	done
	printf '\n'
done)

# Hardware health readable without root. Every source is optional: a missing
# sysfs file gives no record or an empty value, never a zero.

# Software RAID. IMSM/DDF containers (no level) only hold metadata and are skipped.
# Line: name level state raid_disks degraded failed sync_action sync_percent
MD_ARRAYS=$(for md in /sys/block/md*/md; do
	level=$(cat "$md/level" 2>/dev/null)
	[ -n "$level" ] && [ "$level" != container ] || continue
	name=${md%/md}; name=${name##*/}
	failed=0
	for st in "$md"/dev-*/state; do
		grep -qs faulty "$st" && failed=$((failed + 1))
	done
	# sync_completed is "done / total" sectors while a resync or rebuild runs, else "none"
	pct=$(awk '$2 == "/" && $3 > 0 {printf "%.1f", $1 / $3 * 100}' "$md/sync_completed" 2>/dev/null)
	printf 'md=%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$name" "$level" "$(cat "$md/array_state" 2>/dev/null)" \
		"$(cat "$md/raid_disks" 2>/dev/null)" "$(cat "$md/degraded" 2>/dev/null)" "$failed" \
		"$(cat "$md/sync_action" 2>/dev/null)" "$pct"
done)

# Disk state (offline = the kernel gave up on it) and error counters since boot, for
# non-removable disks. ioerr_cnt also counts benign failed commands, so only its growth
# means anything. Line: device model state ioerr_count iotimeout_count
hex_file() { local v; v=$(cat "$1" 2>/dev/null) && [ -n "$v" ] && printf '%d' "$v"; }
DISK_STATES=$(for st in /sys/block/*/device/state; do
	[ -r "$st" ] || continue
	b=${st%/device/state}; dev=${b##*/}
	case $dev in sr*|loop*|fd*) continue ;; esac
	[ "$(cat "$b/removable" 2>/dev/null)" = 1 ] && continue
	model=$(cat "$b/device/model" 2>/dev/null | tr '\t' ' ' | sed 's/ *$//')
	printf 'hwdisk=%s\t%s\t%s\t%s\t%s\n' "$dev" "$model" "$(cat "$st" 2>/dev/null)" \
		"$(hex_file "$b/device/ioerr_cnt")" "$(hex_file "$b/device/iotmo_cnt")"
done)

# ext4 errors recorded in the superblock; they stay until fsck clears them (RHEL 7+ kernels).
# Line: device name errors_count first_error_epoch last_error_epoch
FS_ERRORS=$(for f in /sys/fs/ext4/*/errors_count; do
	[ -r "$f" ] || continue
	d=${f%/errors_count}; dev=${d##*/}
	name=$(cat "/sys/block/$dev/dm/name" 2>/dev/null) || name=$dev
	printf 'fserr=%s\t%s\t%s\t%s\t%s\n' "$dev" "$name" "$(cat "$f")" \
		"$(cat "$d/first_error_time" 2>/dev/null)" "$(cat "$d/last_error_time" 2>/dev/null)"
done)

# Hottest sensor per hwmon chip, millidegrees C, with that sensor's crit (else max) limit.
# RHEL 6 drivers keep the files under device/. Line: hwmonN chip sensor temp_mc limit_mc
TEMPERATURES=$(for h in /sys/class/hwmon/hwmon*; do
	dir=$h
	ls "$dir"/temp*_input >/dev/null 2>&1 || dir=$h/device
	chip=$(cat "$dir/name" 2>/dev/null || cat "$h/name" 2>/dev/null)
	best="" label="" limit=""
	for t in "$dir"/temp*_input; do
		v=$(cat "$t" 2>/dev/null)
		[[ $v =~ ^-?[0-9]+$ ]] || continue
		if [ -z "$best" ] || [ "$v" -gt "$best" ]; then
			p=${t%_input}
			best=$v
			label=$(cat "${p}_label" 2>/dev/null)
			limit=$(cat "${p}_crit" 2>/dev/null || cat "${p}_max" 2>/dev/null)
		fi
	done
	[ -n "$best" ] && printf 'temp=%s\t%s\t%s\t%s\t%s\n' "${h##*/}" "${chip//$'\t'/ }" "${label//$'\t'/ }" "$best" "$limit"
done)

# Memory errors since boot (EDAC; empty without a driver) and CPU thermal throttle
# events summed over logical CPUs (package events repeat on every CPU of the package)
sum_files() { cat "$@" 2>/dev/null | awk '{s += $1} END {if (NR) printf "%d", s}'; }
ECC_CE=$(sum_files /sys/devices/system/edac/mc/mc[0-9]*/ce_count)
ECC_UE=$(sum_files /sys/devices/system/edac/mc/mc[0-9]*/ue_count)
THROTTLE=$(sum_files /sys/devices/system/cpu/cpu[0-9]*/thermal_throttle/core_throttle_count \
	/sys/devices/system/cpu/cpu[0-9]*/thermal_throttle/package_throttle_count)

# SMART summary cached by the root disk-health cron job (host/disk-health); no file =
# feature not installed. Records pass through only for a cache format this script knows.
SMART_CACHE=${SMART_CACHE:-/var/lib/server-monitor/disk-health.tsv}
SMART_FORMAT="" SMART_WRITTEN="" SMART_AGE="" SMART_LINES=""
if [ -r "$SMART_CACHE" ]; then
	read -r SMART_FORMAT SMART_WRITTEN < <(awk 'NR == 1 && /^#disk-health / {
		for (i = 2; i <= NF; i++) { split($i, kv, "="); v[kv[1]] = kv[2] }
		print v["format"], v["written_at"] }' "$SMART_CACHE")
	[[ $SMART_WRITTEN =~ ^[0-9]+$ ]] && SMART_AGE=$(( $(date +%s) - SMART_WRITTEN ))
	[ "$SMART_FORMAT" = 1 ] && SMART_LINES=$(awk -F'\t' 'NR > 1 && /^smart=/ && NF == 21' "$SMART_CACHE")
fi

# Cumulative RX/TX counters of the default-route interface
NET_IFACE=$(ip route get 8.8.8.8 2>/dev/null | awk '{for (i = 1; i <= NF; i++) if ($i == "dev") {print $(i+1); exit}}')
if [ -z "$NET_IFACE" ]; then
	NET_IFACE=$(ip -o link show 2>/dev/null | awk -F': ' '$2 != "lo" {print $2; exit}')
fi
NET_RX_BYTES=""
NET_TX_BYTES=""
if [ -n "$NET_IFACE" ] && [ -r "/sys/class/net/${NET_IFACE}/statistics/rx_bytes" ]; then
	NET_RX_BYTES=$(cat "/sys/class/net/${NET_IFACE}/statistics/rx_bytes")
	NET_TX_BYTES=$(cat "/sys/class/net/${NET_IFACE}/statistics/tx_bytes")
fi

if $kv; then
	{
		echo "format_version=3"
		echo "boot_id=$BOOT_ID"
		echo "uptime_seconds=$UPTIME_SECONDS"
		if $INVENTORY; then
			echo "inventory=1"
			echo "architecture=$(clean "$ARCH")"
			echo "operating_system=$(clean "$OS")"
			echo "physical_cpus=$PCPU"
			echo "cpu_vendor=$(clean "$CPU_VENDOR")"
			echo "cpu_model=$(clean "$CPU_MODEL")"
			echo "cpu_base_mhz=$CPU_BASE_MHZ"
			echo "cpu_max_mhz=$CPU_MAX_MHZ"
			echo "l3_cache_kb=$L3_KB"
			echo "isa_level=$ISA_LEVEL"
			echo "cpu_extensions=$CPU_EXT"
			echo "virtual_machine=$VIRTUAL_MACHINE"
			echo "kernel_release=$(clean "$KERNEL")"
			echo "glibc_version=$(clean "$GLIBC")"
			echo "nofile_soft=$NOFILE_SOFT"
			echo "nofile_hard=$NOFILE_HARD"
			echo "nproc_soft=$NPROC_SOFT"
			echo "edac_loaded=$EDAC"
			[ -n "$HWINFO_LINES" ] && echo "$HWINFO_LINES"
		fi
		echo "virtual_cpus=$VCPU"
		echo "ram_used=$RAM_USED"
		echo "ram_total=$RAM_TOTAL"
		echo "ram_percentage=$RAM_PERC"
		echo "ram_available_mb=$RAM_AVAIL_MB"
		echo "swap_used_mb=$SWAP_USED_MB"
		echo "swap_total_mb=$SWAP_TOTAL_MB"
		echo "swap_percentage=$SWAP_PERC"
		echo "disk_used=$DISK_USED"
		echo "disk_total=$DISK_TOTAL"
		echo "disk_percentage=$DISK_PERC"
		echo "cpu_load_1min=$LOAD_1"
		echo "cpu_load_5min=$LOAD_5"
		echo "cpu_load_15min=$LOAD_15"
		echo "cpu_usage_percent=$CPU_USAGE"
		echo "cpu_iowait_percent=$CPU_IOWAIT"
		echo "cpu_steal_percent=$CPU_STEAL"
		echo "last_boot=$(clean "$LAST_BOOT")"
		echo "tcp_connections=$TCP"
		echo "logged_users=$USER_LOG"
		echo "active_vnc_users=$ACTIVE_VNC"
		echo "active_ssh_users=$ACTIVE_SSH"
		echo "net_interface=$NET_IFACE"
		echo "net_rx_bytes=$NET_RX_BYTES"
		echo "net_tx_bytes=$NET_TX_BYTES"
		echo "procs_running=$PROCS_RUNNING"
		echo "procs_blocked=$PROCS_BLOCKED"
		echo "procs_zombie=$PROCS_ZOMBIE"
		echo "psi_cpu_some_avg60=$PSI_CPU_SOME"
		echo "psi_memory_some_avg60=$PSI_MEM_SOME"
		echo "psi_memory_full_avg60=$PSI_MEM_FULL"
		echo "psi_io_some_avg60=$PSI_IO_SOME"
		echo "psi_io_full_avg60=$PSI_IO_FULL"
		[ -n "$FILESYSTEMS" ] && echo "$FILESYSTEMS"
		[ -n "$BLOCK_DEVICES" ] && echo "$BLOCK_DEVICES"
		[ -n "$NETWORK" ] && echo "$NETWORK"
		[ -n "$SERVICE_LINES" ] && echo "$SERVICE_LINES"
		[ -n "$SESSION_LINES" ] && echo "$SESSION_LINES"
		[ -n "$MOUNT_LINES" ] && echo "$MOUNT_LINES"
		echo "ecc_corrected=$ECC_CE"
		echo "ecc_uncorrected=$ECC_UE"
		echo "cpu_throttle_events=$THROTTLE"
		[ -n "$MD_ARRAYS" ] && echo "$MD_ARRAYS"
		[ -n "$DISK_STATES" ] && echo "$DISK_STATES"
		[ -n "$FS_ERRORS" ] && echo "$FS_ERRORS"
		[ -n "$TEMPERATURES" ] && echo "$TEMPERATURES"
		echo "smart_cache_format=$SMART_FORMAT"
		echo "smart_cache_written_at=$SMART_WRITTEN"
		echo "smart_cache_age_seconds=$SMART_AGE"
		[ -n "$SMART_LINES" ] && echo "$SMART_LINES"
		# Last, so they cover the whole run; the collector compares collected_at with its own clock
		echo "script_seconds=$SECONDS"
		echo "collected_at=$(date +%s)"
	}
else
	printf "%-25s: %s\n" "Architecture" "${ARCH}"
	printf "%-25s: %s\n" "OS" "${OS}"
	printf "%-25s: %s\n" "Physical CPUs" "${PCPU}"
	printf "%-25s: %s\n" "Virtual CPUs" "${VCPU}"
	printf "%-25s: %s (base %s MHz, max %s MHz, L3 %s KiB)\n" "CPU" "${CPU_MODEL}" "${CPU_BASE_MHZ:-?}" "${CPU_MAX_MHZ:-?}" "${L3_KB:-?}"
	printf "%-25s: x86-64-v%s (%s)\n" "Instruction set" "${ISA_LEVEL:-?}" "${CPU_EXT}"
	printf "%-25s: kernel %s, glibc %s, open files %s/%s, processes %s\n" "Software" "${KERNEL}" "${GLIBC}" "${NOFILE_SOFT}" "${NOFILE_HARD}" "${NPROC_SOFT}"
	printf "%-25s: %s\n" "Memory modules" "$([ -n "$HWINFO_LINES" ] && echo $HWINFO_LINES || echo "unknown (host/hardware-info not installed)")"
	printf "%-25s: %s/%s (%s%%), %s MB available\n" "RAM" "${RAM_USED}" "${RAM_TOTAL}" "${RAM_PERC}" "${RAM_AVAIL_MB}"
	printf "%-25s: %s/%s (%s%%)\n" "Disk" "${DISK_USED}" "${DISK_TOTAL}" "${DISK_PERC}"
	printf "%-25s: %s, %s, %s\n" "CPU Load (1, 5, 15 min)" "${LOAD_1}" "${LOAD_5}" "${LOAD_15}"
	printf "%-25s: %s%% busy, %s%% iowait, %s%% steal (%ss sample)\n" "CPU Utilization" "${CPU_USAGE}" "${CPU_IOWAIT}" "${CPU_STEAL}" "${SAMPLE_SECONDS}"
	printf "%-25s: %sMB/%sMB (%s%%)\n" "Swap" "${SWAP_USED_MB}" "${SWAP_TOTAL_MB}" "${SWAP_PERC}"
	printf "%-25s: %s\n" "Last Boot" "${LAST_BOOT}"
	printf "%-25s: %s\n" "TCP Connections" "${TCP}"
	printf "%-25s: %s\n" "User Logins" "${USER_LOG}"
	printf "%-25s: %s\n" "VNC Users" "${ACTIVE_VNC}"
	printf "%-25s: %s\n" "SSH Users" "${ACTIVE_SSH}"
	printf "%-25s: %s running, %s blocked, %s zombie\n" "Tasks" "${PROCS_RUNNING}" "${PROCS_BLOCKED}" "${PROCS_ZOMBIE}"
	printf "%s\n" "${MOUNT_LINES}" | awk -F'\t' 'NF {sub("mnt=", "", $1); printf "%-25s: %s %s\n", "Mount " $1, $2, $3}'
	printf "%s\n" "${SESSION_LINES}" | awk -F'\t' 'NF {sub("sess=", "", $1); printf "%-25s: %s %s %s viewers=%s idle=%ss\n", "Session " $1, $2, $3, $4, $7, $6}'
	printf "%s\n" "${SERVICE_LINES}" | awk -F'\t' 'NF {sub("svc=", "", $1); printf "%-25s: %s\n", "Service " $1, $2}'
	printf "%-25s: cpu %s, memory %s/%s, io %s/%s (some/full, %% of 60 s)\n" "Pressure" \
		"${PSI_CPU_SOME:-n/a}" "${PSI_MEM_SOME:-n/a}" "${PSI_MEM_FULL:-n/a}" "${PSI_IO_SOME:-n/a}" "${PSI_IO_FULL:-n/a}"
	printf "%s\n" "${FILESYSTEMS}" | awk -F'\t' 'NF {sub("fs=", "", $1); printf "%-25s: %s %s, %s%s%s\n", "Filesystem " $1, $2, $3, ($9 == "mounted" ? sprintf("%.0f%% used", $4 > 0 ? $5 / $4 * 100 : 0) : $9), ($10 == 1 ? ", read-only" : ""), ($11 != "" ? ", " $11 : "")}'
	printf "%s\n" "${MD_ARRAYS}" | awk -F'\t' 'NF {sub("md=", "", $1); printf "%-25s: %s %s, %s of %s disks missing, %s failed%s\n", "RAID " $1, $2, $3, $5, $4, $6, ($7 != "" && $7 != "idle" ? ", " $7 " " $8 "%" : "")}'
	printf "%s\n" "${DISK_STATES}" | awk -F'\t' 'NF {sub("hwdisk=", "", $1); printf "%-25s: %s, %s, io errors %s\n", "Disk " $1, $2, $3, $4}'
	printf "%s\n" "${FS_ERRORS}" | awk -F'\t' 'NF {sub("fserr=", "", $1); printf "%-25s: %s errors\n", "ext4 " $2, $3}'
	printf "%s\n" "${TEMPERATURES}" | awk -F'\t' 'NF {printf "%-25s: %.1f C (limit %s)\n", "Temp " $2 " " $3, $4 / 1000, ($5 != "" ? $5 / 1000 " C" : "n/a")}'
	printf "%s\n" "${SMART_LINES}" | awk -F'\t' 'NF {sub("smart=", "", $1); printf "%-25s: %s, %s, %s h on, %s C\n", "SMART " $1, $3, $8, $10, $9}'
	printf "%-25s: ECC %s corrected, %s uncorrected; %s CPU throttle events\n" "Hardware" "${ECC_CE:-n/a}" "${ECC_UE:-n/a}" "${THROTTLE:-n/a}"
	printf "%-25s: %s (RX: %s bytes, TX: %s bytes)\n" "Network" "${NET_IFACE}" "${NET_RX_BYTES}" "${NET_TX_BYTES}"
fi
