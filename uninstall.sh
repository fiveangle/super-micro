#!/usr/bin/env bash
# Revert to stock behaviour and remove the service. Run as root.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "run as root" >&2; exit 1; }

# Stopping the service restores PL1/PL2/tau and BD_PROCHOT to their stock values.
systemctl disable --now cpu-envelope.service 2>/dev/null || true
rm -f /etc/systemd/system/cpu-envelope.service /usr/local/sbin/cpu-envelope.py
systemctl daemon-reload
# /etc/modules-load.d/msr.conf is left in place (harmless; remove manually if you want).

echo "Removed. Current values (stock expected: 65000000 / 81250000 / ~7995392, POWER_CTL ...5d):"
cat /sys/class/powercap/intel-rapl:0/constraint_{0,1}_power_limit_uw /sys/class/powercap/intel-rapl:0/constraint_0_time_window_us
python3 -I -c "
import os,struct
print(hex(struct.unpack('<Q',os.pread(os.open('/dev/cpu/0/msr',os.O_RDONLY),8,0x1fc))[0]))"
