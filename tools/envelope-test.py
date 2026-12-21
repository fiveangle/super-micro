#!/usr/bin/env python3
"""Load tests used to characterise the OptiPlex 3050 Micro + i7-7700 power envelope.

  envelope-test.py reasons   # 30 s all-core load at STOCK settings, print why clocks drop
  envelope-test.py ab        # A/B: BD_PROCHOT enabled vs cleared, PL1=45W, 60 s each
  envelope-test.py heavy     # 7 min matrixprod (needs stress-ng), BD_PROCHOT cleared, PL1=45W

Run as root. The cpu-envelope service must be stopped first (it would fight the test):
    systemctl stop cpu-envelope.service
Everything this script changes is restored on exit (including on SIGTERM / abort).
Aborts automatically if package temperature reaches ABORT_C (default 90, heavy: 85).
Restart the service afterwards:  systemctl start cpu-envelope.service
"""
import glob, os, signal, struct, subprocess, sys, time

RAPL = "/sys/class/powercap/intel-rapl:0/"
POWER_CTL = 0x1FC
LIMIT_REASONS = 0x64F
TEMP = "/sys/class/thermal/thermal_zone2/temp"  # x86_pkg_temp; verify with: grep . /sys/class/thermal/thermal_zone*/type

# IA32 core perf limit reasons (MSR 0x64F); low 16 bits = status now, high 16 = sticky log.
REASONS = {0: "PROCHOT", 1: "THERMAL", 5: "AVG_THERM", 6: "VR_THERM", 7: "ICCMAX",
           8: "OTHER", 10: "PL1", 11: "PL2", 12: "TURBOLIM", 13: "TURBOATTN"}


def rd(p):
    with open(p) as f:
        return f.read().strip()


def wr(p, v):
    with open(p, "w") as f:
        f.write(str(v))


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


NCPU = os.cpu_count() or 8


def dec(v):
    return ",".join(n for b, n in REASONS.items() if v >> b & 1) or "-"


def set_bd(enabled, base):
    for c in range(NCPU):
        wrmsr(POWER_CTL, (base | 1) if enabled else (base & ~1), c)


def preflight():
    if os.geteuid() != 0:
        sys.exit("run as root")
    if subprocess.run(["systemctl", "is-active", "--quiet", "cpu-envelope.service"]).returncode == 0:
        sys.exit("cpu-envelope.service is active; stop it first: systemctl stop cpu-envelope.service")
    subprocess.run(["modprobe", "msr"])


class Saved:
    def __init__(self):
        self.pc = rdmsr(POWER_CTL)
        self.lim = [rd(RAPL + f) for f in ("constraint_0_power_limit_uw",
                                           "constraint_1_power_limit_uw",
                                           "constraint_0_time_window_us")]
        self.procs = []
        self.done = False

    def restore(self, *_):
        if self.done:
            return
        self.done = True
        for p in self.procs:
            try:
                p.kill()
            except Exception:
                pass
        subprocess.run(["pkill", "stress-ng"], stderr=subprocess.DEVNULL)
        for c in range(NCPU):
            wrmsr(POWER_CTL, self.pc, c)
        wr(RAPL + "constraint_0_power_limit_uw", self.lim[0])
        wr(RAPL + "constraint_1_power_limit_uw", self.lim[1])
        wr(RAPL + "constraint_0_time_window_us", self.lim[2])
        print("RESTORED POWER_CTL=%#x PL1=%s PL2=%s" % (rdmsr(POWER_CTL), rd(RAPL + "constraint_0_power_limit_uw"),
                                                         rd(RAPL + "constraint_1_power_limit_uw")), flush=True)


def fan_path():
    subprocess.run(["modprobe", "dell-smm-hwmon", "restricted=1", "ignore_dmi=1"], stderr=subprocess.DEVNULL)
    g = glob.glob("/sys/class/hwmon/hwmon*/fan1_input")
    return g[0] if g else None


def sample_loop(saved, label, seconds, interval, abort_c, fan):
    print("\n== " + label, flush=True)
    wrmsr(LIMIT_REASONS, 0)  # clear sticky log bits
    e0 = int(rd(RAPL + "energy_uj"))
    t0 = time.time()
    peak = 0.0
    for i in range(1, int(seconds // interval) + 1):
        time.sleep(interval)
        e1 = int(rd(RAPL + "energy_uj"))
        t1 = time.time()
        watts = (e1 - e0) / 1e6 / (t1 - t0) if e1 >= e0 else float("nan")
        e0, t0 = e1, t1
        temp = int(rd(TEMP)) / 1000
        peak = max(peak, temp)
        mhz = sum(int(rd(f"/sys/devices/system/cpu/cpu{c}/cpufreq/scaling_cur_freq")) for c in range(NCPU)) / NCPU / 1000
        lr = rdmsr(LIMIT_REASONS)
        fanrpm = rd(fan) if fan else "-"
        print(f"t={int(i*interval):3d}s pkg={watts:5.1f}W temp={temp:4.1f}C MHz={mhz:5.0f} fan={fanrpm:>5} "
              f"status=[{dec(lr & 0xffff)}] log=[{dec(lr >> 16)}]", flush=True)
        if temp >= abort_c:
            print(f"ABORT: package {temp}C >= {abort_c}C", flush=True)
            return True, peak
    return False, peak


def set_envelope(pl1_w, pl2_w, tau_s):
    wr(RAPL + "constraint_0_power_limit_uw", int(pl1_w * 1e6))
    wr(RAPL + "constraint_1_power_limit_uw", int(pl2_w * 1e6))
    wr(RAPL + "constraint_0_time_window_us", int(tau_s * 1e6))


def cmd_reasons(s):
    """Stock settings: show why the clocks drop under all-core load."""
    s.procs = [subprocess.Popen(["timeout", "35", "sha256sum", "/dev/zero"], stdout=subprocess.DEVNULL) for _ in range(NCPU)]
    sample_loop(s, "stock settings, all-core sha256sum", 30, 5, 90, fan_path())


def cmd_ab(s):
    set_envelope(45, 65, 10)
    for label, bd in (("A: BD_PROCHOT ENABLED (stock behaviour), PL1=45W", True),
                      ("B: BD_PROCHOT CLEARED, PL1=45W", False)):
        set_bd(bd, s.pc)
        s.procs = [subprocess.Popen(["timeout", "65", "sha256sum", "/dev/zero"], stdout=subprocess.DEVNULL) for _ in range(NCPU)]
        aborted, _ = sample_loop(s, label, 60, 5, 90, fan_path())
        for p in s.procs:
            p.kill()
            p.wait()
        if aborted:
            break
        time.sleep(20)  # cool down between runs


def cmd_heavy(s):
    if subprocess.run(["which", "stress-ng"], capture_output=True).returncode:
        sys.exit("stress-ng not installed: apt install stress-ng")
    set_envelope(45, 65, 10)
    set_bd(False, s.pc)
    s.procs = [subprocess.Popen(["stress-ng", "--cpu", str(NCPU), "--cpu-method", "matrixprod",
                                 "--timeout", "420s", "--quiet"])]
    _, peak = sample_loop(s, "BD_PROCHOT cleared, PL1=45W, stress-ng matrixprod 7 min", 420, 10, 85, fan_path())
    print("peak package temp:", peak, " package throttle count:",
          rd("/sys/devices/system/cpu/cpu0/thermal_throttle/package_throttle_count"))


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("reasons", "ab", "heavy"):
        sys.exit(__doc__)
    preflight()
    s = Saved()
    signal.signal(signal.SIGTERM, lambda *a: (s.restore(), sys.exit(1)))
    signal.signal(signal.SIGINT, lambda *a: (s.restore(), sys.exit(1)))
    try:
        {"reasons": cmd_reasons, "ab": cmd_ab, "heavy": cmd_heavy}[sys.argv[1]](s)
    finally:
        s.restore()
        subprocess.run(["rmmod", "dell_smm_hwmon"], stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
