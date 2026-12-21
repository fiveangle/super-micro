#!/usr/bin/env bash
# Install the i7-7700 power envelope service on a fresh Proxmox/Debian host.
# Idempotent: safe to re-run. Run as root from this directory.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[[ $EUID -eq 0 ]] || { echo "run as root" >&2; exit 1; }

# --- sanity checks: don't blindly apply this to a different machine -------
model="$(grep -m1 'model name' /proc/cpuinfo | cut -d: -f2- | xargs)"
product="$(dmidecode -s system-product-name 2>/dev/null || echo unknown)"
echo "CPU: $model"
echo "Product: $product"
if [[ "${FORCE:-0}" != 1 ]]; then
  [[ "$model" == *"i7-7700 "* || "$model" == *"i7-7700 CPU"* ]] || {
    echo "This is tuned for an i7-7700 (non-T). Set FORCE=1 to override." >&2; exit 1; }
  [[ "$product" == *"OptiPlex 3050"* ]] || {
    echo "This is tuned for an OptiPlex 3050 Micro. Set FORCE=1 to override." >&2; exit 1; }
fi
command -v python3 >/dev/null || { echo "python3 required" >&2; exit 1; }
[[ -d /sys/class/powercap/intel-rapl:0 ]] || { echo "RAPL powercap interface missing" >&2; exit 1; }

# --- confirm the package power limit register is not locked ---------------
modprobe msr
if ! python3 -I - <<'PY'
import os, struct, sys
v = struct.unpack("<Q", os.pread(os.open("/dev/cpu/0/msr", os.O_RDONLY), 8, 0x610))[0]
sys.exit(1 if (v >> 63) & 1 else 0)
PY
then
  echo "MSR_PKG_POWER_LIMIT (0x610) is LOCKED by firmware; power limits cannot be changed. Aborting." >&2
  exit 1
fi

# --- install ---------------------------------------------------------------
install -m 0755 "$HERE/files/cpu-envelope.py"      /usr/local/sbin/cpu-envelope.py
install -m 0644 "$HERE/files/cpu-envelope.service" /etc/systemd/system/cpu-envelope.service
install -m 0644 "$HERE/files/msr.conf"             /etc/modules-load.d/msr.conf

systemctl daemon-reload
systemctl enable cpu-envelope.service
systemctl restart cpu-envelope.service
sleep 3

# --- verify ----------------------------------------------------------------
echo
systemctl is-active cpu-envelope.service
journalctl -u cpu-envelope.service -n 3 --no-pager | tail -n 3
echo "PL1/PL2 (uW) and tau (us):"
cat /sys/class/powercap/intel-rapl:0/constraint_0_power_limit_uw \
    /sys/class/powercap/intel-rapl:0/constraint_1_power_limit_uw \
    /sys/class/powercap/intel-rapl:0/constraint_0_time_window_us
python3 -I - <<'PY'
import os, struct
v = struct.unpack("<Q", os.pread(os.open("/dev/cpu/0/msr", os.O_RDONLY), 8, 0x1fc))[0]
print("POWER_CTL = %#x  (bit0 BD_PROCHOT = %d; expect 0 => ...5c)" % (v, v & 1))
PY
echo
echo "Done. Expected: active, PL1=45000000 PL2=65000000 tau~9994240, POWER_CTL ends in 5c."
