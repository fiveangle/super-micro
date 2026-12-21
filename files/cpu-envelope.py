#!/usr/bin/env python3
"""i7-7700 in OptiPlex 3050 Micro: sustained 45W / burst 65W with BD_PROCHOT cleared,
plus a watchdog that re-enables BD_PROCHOT (the board's external throttle) if the
package gets hot or sustained power runs high. Restores stock values on exit.

Tunables can be overridden by environment variables for testing.
"""
import os, signal, struct, sys, time

RAPL = "/sys/class/powercap/intel-rapl:0/"
PL1_UW = int(os.environ.get("PL1_UW", 45_000_000))
PL2_UW = int(os.environ.get("PL2_UW", 65_000_000))
TAU_US = int(os.environ.get("TAU_US", 10_000_000))
TRIP_C = float(os.environ.get("TRIP_C", 88))        # re-enable BD_PROCHOT at/above this
CLEAR_C = float(os.environ.get("CLEAR_C", 72))      # allow clearing again below this
TRIP_W = float(os.environ.get("TRIP_W", 50))        # 60s average package watts
POLL_S = 2
AVG_WINDOW_S = 60
HOLD_S = int(os.environ.get("HOLD_S", 60))          # minimum time to stay in protected mode
TEMP_FILE = "/sys/class/thermal/thermal_zone2/temp"  # x86_pkg_temp

MSR_POWER_CTL = 0x1FC


def log(msg):
    print(msg, flush=True)


def rd(p):
    with open(p) as f:
        return f.read().strip()


def wr(p, v):
    with open(p, "w") as f:
        f.write(str(v))


def cpus():
    return sorted(int(d) for d in os.listdir("/dev/cpu") if d.isdigit())


def rdmsr(m, c=0):
    fd = os.open(f"/dev/cpu/{c}/msr", os.O_RDONLY)
    try:
        return struct.unpack("<Q", os.pread(fd, 8, m))[0]
    finally:
        os.close(fd)


def wrmsr(m, v, c=0):
    fd = os.open(f"/dev/cpu/{c}/msr", os.O_WRONLY)
    try:
        os.pwrite(fd, struct.pack("<Q", v), m)
    finally:
        os.close(fd)


def set_bdprochot(enabled):
    for c in cpus():
        v = rdmsr(MSR_POWER_CTL, c)
        v = (v | 1) if enabled else (v & ~1)
        wrmsr(MSR_POWER_CTL, v, c)


def bdprochot():
    return rdmsr(MSR_POWER_CTL) & 1


def apply_limits(pl1, pl2, tau):
    wr(RAPL + "constraint_0_power_limit_uw", pl1)
    wr(RAPL + "constraint_1_power_limit_uw", pl2)
    wr(RAPL + "constraint_0_time_window_us", tau)


def temp_c():
    return int(rd(TEMP_FILE)) / 1000.0


stock = {
    "pl1": rd(RAPL + "constraint_0_power_limit_uw"),
    "pl2": rd(RAPL + "constraint_1_power_limit_uw"),
    "tau": rd(RAPL + "constraint_0_time_window_us"),
    "bd": bdprochot(),
}
# Boot defaults are the stock values; if we're restarted while already tuned, fall back to known stock.
if int(stock["pl1"]) == PL1_UW:
    stock.update(pl1=65_000_000, pl2=81_250_000, tau=7_995_392, bd=1)


_restored = False


def restore(*_):
    global _restored
    if _restored:
        sys.exit(0)
    _restored = True
    try:
        apply_limits(stock["pl1"], stock["pl2"], stock["tau"])
        set_bdprochot(bool(stock["bd"]))
        log(f"restored stock: PL1={stock['pl1']} PL2={stock['pl2']} tau={stock['tau']} BD_PROCHOT={stock['bd']}")
    except Exception as e:  # noqa
        log(f"restore failed: {e}")
    sys.exit(0)


signal.signal(signal.SIGTERM, restore)
signal.signal(signal.SIGINT, restore)

apply_limits(PL1_UW, PL2_UW, TAU_US)
set_bdprochot(False)
log(f"applied: PL1={PL1_UW} PL2={PL2_UW} tau={TAU_US} BD_PROCHOT cleared; trip={TRIP_C}C/{TRIP_W}W")

protected = False
protected_since = 0.0
samples = []  # (time, energy_uj)
max_e = int(rd(RAPL + "max_energy_range_uj"))
last_e = int(rd(RAPL + "energy_uj"))
offset = 0  # unwrap counter
samples.append((time.time(), last_e))

try:
    while True:
        time.sleep(POLL_S)
        now = time.time()
        e = int(rd(RAPL + "energy_uj"))
        if e < last_e:
            offset += max_e
        last_e = e
        samples.append((now, e + offset))
        while samples and now - samples[0][0] > AVG_WINDOW_S:
            samples.pop(0)
        avg_w = 0.0
        if len(samples) > 1 and samples[-1][0] > samples[0][0]:
            avg_w = (samples[-1][1] - samples[0][1]) / 1e6 / (samples[-1][0] - samples[0][0])
        t = temp_c()

        if not protected:
            reason = None
            if t >= TRIP_C:
                reason = f"temp {t:.0f}C >= {TRIP_C}C"
            elif len(samples) >= AVG_WINDOW_S / POLL_S * 0.9 and avg_w > TRIP_W:
                reason = f"avg power {avg_w:.1f}W > {TRIP_W}W"
            if reason:
                set_bdprochot(True)
                protected, protected_since = True, now
                log(f"PROTECT: {reason} -> BD_PROCHOT re-enabled")
        else:
            if now - protected_since >= HOLD_S and t < CLEAR_C and avg_w <= TRIP_W:
                set_bdprochot(False)
                protected = False
                samples = [(now, e + offset)]
                log(f"RECOVER: temp {t:.0f}C -> BD_PROCHOT cleared again")

        # Reassert settings if something (resume, firmware) changed them.
        if not protected and bdprochot():
            set_bdprochot(False)
            log("reasserted BD_PROCHOT cleared")
        if int(rd(RAPL + "constraint_0_power_limit_uw")) != PL1_UW:
            apply_limits(PL1_UW, PL2_UW, TAU_US)
            log("reasserted power limits")
finally:
    restore()
