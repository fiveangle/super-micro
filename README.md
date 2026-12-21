# super-micro: OptiPlex 3050 Micro + i7-7700 power envelope for Proxmox

(The name is a pun: a "Super" OptiPlex "Micro". It has nothing to do with Supermicro.)

A 65 W desktop CPU (i7-7700) in a chassis built for 35 W "T" parts, tuned for
sustained all-core performance **without** giving up turbo for short or
single-threaded work. Applied as a systemd service so it survives reinstalls
(just run `install.sh`).

**Result:** sustained ~3.8–3.9 GHz all-core at ~45 W and ≤78 °C, versus stock
behaviour that collapsed to 1.6–3.4 GHz / 23–35 W after ~10 s of load.

## TL;DR: reinstall procedure

Use a tagged [release](https://github.com/fiveangle/super-micro/releases), not the
`main` branch. Releases are the tested versions; `main` may contain work in progress.

```bash
# fresh Proxmox install on the same hardware, as root:
apt install -y python3 git stress-ng  # stress-ng only needed for tools/
git clone --depth 1 --branch v1.0.0 https://github.com/fiveangle/super-micro
cd super-micro
./install.sh                          # refuses to run on other CPUs/models unless FORCE=1
```

(Or download the `v1.0.0` source archive from the releases page and extract it.)

Expected output: service `active`, PL1/PL2/tau `45000000 / 65000000 / ~9994240`,
`POWER_CTL = 0x2c005c`. To revert: `./uninstall.sh`.

## What it sets

| Setting | Value | Stock (this BIOS) |
|---|---|---|
| PL1 (sustained) | 45 W | 65 W |
| PL2 (burst) | 65 W | 81.25 W |
| Tau (burst window) | 10 s | ~8 s |
| BD_PROCHOT (MSR 0x1FC bit 0) | **cleared** | set |
| Tjmax | 100 °C (untouched) | 100 °C |

Plus a watchdog (polls every 2 s). It re-enables BD_PROCHOT if the package
reaches **88 °C** or the **60 s average package power exceeds 50 W**. It
clears again after ≥60 s once the package is <72 °C and average power ≤50 W.
On stop or crash it restores all stock values.

## Hardware and software this was done on

- Dell OptiPlex 3050 Micro, BIOS 1.32.0 (2024-09-06)
- Intel Core i7-7700 (4C/8T, 3.6 GHz base, 4.2 GHz turbo, 65 W TDP); original CPU was an i5-6500T
- **Dell 120 W adapter via a dongle.** The BIOS recognises it. Earlier, the
  system logged an "unknown power adapter" error and, with the i7-7700 and the
  unapproved adapter dongle, refused to boot (flash code pointing at CPU/RAM).
  The adapter situation matters; see "Risks".
- Proxmox, kernel `7.0.14-35-pve`, microcode `0xf8`, `intel_pstate` active with HWP,
  governor `powersave`, EPP `balance_performance`

## What we found (in order)

### 1. Stock behaviour at idle

The BIOS leaves the CPU's own fused defaults in place: PL1 65 W, PL2 81.25 W
(1.25 × PL1), tau ≈ 8 s. `MSR_PKG_POWER_LIMIT` (0x610) is **not locked**, so the limits
are writable from software. Tjmax is 100 °C. Idle: ~29 °C package.

### 2. Under load, performance collapsed with no thermal cause

8-thread `sha256sum` load, stock settings:

| Time | Package power | Package temp | Clocks |
|---|---|---|---|
| start | 47 W | 57 °C | 4.0 GHz |
| ~30 s | 30 W | 52–59 °C | 1.6–4.0 GHz, erratic |
| 75 s | 22 W | ~50 °C | 1.6–3.2 GHz |

The kernel's package thermal throttle counter stayed at **0**, and no cgroup CPU
limit applied. The temperature never passed 66 °C.

### 3. Why: external PROCHOT

`MSR_CORE_PERF_LIMIT_REASONS` (0x64F) showed **PROCHOT** logged, but **not**
"Thermal", "VR_THERM", "IccMax" or PL1/PL2. So an external agent (the board's
embedded controller or a board sensor) was asserting PROCHOT, ~10 s into the
load at ~63 °C, long before the CPU was in any trouble.

The source of that signal is **not identified**. Candidates: a VRM or board
thermistor, an adapter/power-draw check in the embedded controller, or the
controller reacting to a non-T CPU.

### 4. Clearing BD_PROCHOT fixed it

`MSR_POWER_CTL` (0x1FC) bit 0 is "bi-directional PROCHOT". When set, the CPU
honours external PROCHOT. Clearing it on all CPUs (it's package-scoped, but we write
every CPU) stops the external throttle. This is the same thing as ThrottleStop's
"BD PROCHOT" checkbox.

A/B test, PL1 capped at 45 W / PL2 65 W / tau 10 s, 60 s of `sha256sum` each
(`tools/envelope-test.py ab`):

| | A: BD_PROCHOT enabled | B: BD_PROCHOT cleared |
|---|---|---|
| Package power | 47 W falling to 23 W | steady 40–41 W |
| Clocks | 4.0 GHz falling to 1.7–3.4 GHz, erratic | steady 3.8 GHz |
| Max package temp | 65 °C | 72 °C |
| Limit reasons | PROCHOT from ~10 s | none except OTHER, TURBOLIM |

### 5. Heavy-load validation

7 minutes of `stress-ng --cpu 8 --cpu-method matrixprod`, BD_PROCHOT cleared,
PL1 45 W (`tools/envelope-test.py heavy`):

| | |
|---|---|
| Package power | 47–48 W for ~30 s, then pinned at 44.9 W (PL1 binding) |
| All-core clocks | 4.0 GHz initially, then 3.8–3.9 GHz sustained |
| Package temp | 60 °C start, 75–77 °C from ~3 min, **max 78 °C** |
| Fan | 1918 RPM idle → ~3200 RPM (max 4500), smooth ramp, plateau |
| Package throttle count | 0 |
| Limit reasons | PL1, OTHER, TURBOLIM, TURBOATTN. **No PROCHOT, VR_THERM, or IccMax** |

### 6. Sensors

- `coretemp` (package/cores) and two `acpitz` zones (~28–30 °C, likely chassis/ambient) are exposed.
- Loading `dell-smm-hwmon restricted=1 ignore_dmi=1` worked cleanly and exposed **a fan RPM and a "CPU" temperature that stayed stuck at 37 °C**. No VRM or board sensor exists anywhere. The module was unloaded afterwards (the test tool loads it temporarily for fan RPM).
- **VRM temperature is unobservable from software.** "No VR_THERM" only means the CPU didn't report a problem.
- `OTHER` (bit 8 of the limit reasons) is undocumented by Intel; its source is unidentified. It appeared in B/heavy runs but didn't coincide with any visible slowdown beyond what PL1 explains.

## How the values were chosen

- **PL1 = 45 W.** The heavy test settled at 76–78 °C with PL1 binding, i.e. ~22 °C below Tjmax. The chassis/heatsink comfortably sustains this. We deliberately stopped there. Going to 55 W would likely gain 100–200 MHz but moves toward an **unmeasurable VRM limit** for a few percent. The original i5-6500T design point is 35 W, so 45 W is ~10 W over the design target, and the chassis showed no sign of distress. This is the "aggressive but not hyper-optimised" point.
- **PL2 = 65 W, tau = 10 s.** Allows a brief multi-core burst well below the stock 81 W peak, with a window short enough that the heatsink doesn't soak before PL1 takes over. Single-thread turbo (4.2 GHz) draws ~20–25 W and is unaffected by any of this.
- **BD_PROCHOT cleared.** It's the only way to stop the board throttling a CPU it considers out of spec (see step 4). It's also the riskiest change; hence the watchdog.
- **Watchdog trip 88 °C / 50 W-average.** Chosen from the observed envelope: normal sustained operation is ~76–78 °C and ~45 W. 88 °C is ~10 °C above anything observed, well under Tjmax; 50 W/60 s average is above PL1 plus normal burst effects (PL2 bursts only last ~10 s), so only a misbehaving setup trips it. The 72 °C clear threshold gives hysteresis.
- Tested with a low trip temperature (55 °C) to confirm the protect/recover/restore logic works.

## Risks and caveats (read these)

- **Clearing BD_PROCHOT removes board-level thermal protection** if the external
  PROCHOT came from a VRM or board thermistor. The CPU's own thermal throttle
  (100 °C) still works, as do PL1/PL2, but nothing watches the VRM itself. The
  watchdog is a partial safety net based on CPU temperature and power, not VRM
  temperature.
- The 7-minute test used a matrix workload at 45 W. A much longer or more
  AVX2-heavy run, a hot room, or a dusty heatsink could differ. If you ever see
  a hard shutdown or random reboots under load, revert (`./uninstall.sh`) first.
- **Adapter:** keep the 120 W Dell adapter + working dongle. The original issue was an adapter the BIOS didn't recognise.
- **Kernel taint:** the MSR writes make the kernel log `msr: Write to unrecognized MSR 0x1fc ... tainting CPU_OUT_OF_SPEC` once per boot. It's harmless. If a future kernel blocks MSR writes entirely, add `msr.allow_writes=on` to the kernel command line.
- Settings from software don't survive reboot on their own; the service re-applies them each boot.
- If the BIOS is ever updated, re-check that `0x610` is not locked: `./install.sh` does this check and aborts if locked.

## Not done / ideas

- **PL1 55 W test:** deliberately skipped (unknown VRM risk for ~100–200 MHz).
- **i5-6500T comparison:** a swap test was considered to see whether PROCHOT fires on the designed-for CPU at 35–44 W. Expected stock values for it: PL1 35 W, PL2 43.75 W, tau ~8 s (inferred, not measured). Not done.
- **Direct VRM temperature:** only possible with an IR thermometer or thermocouple on the inductors/MOSFETs near the socket.
- **Undervolting:** not available; the BIOS exposes no offset and microcode mitigations block MSR 0x150 on Kaby Lake.
- **Dell tools:** Dell Command | Monitor (Windows/WMI) might expose more thermal probes; not tried. Nothing from Dell can label the `OTHER` bit.

## Files

```
install.sh                  idempotent installer (+ CPU/model/lock sanity checks)
uninstall.sh                revert to stock and remove
files/cpu-envelope.py       daemon: applies limits, watchdog, restores stock on exit
files/cpu-envelope.service  systemd unit -> /etc/systemd/system/
files/msr.conf              loads the msr module at boot -> /etc/modules-load.d/
tools/envelope-test.py      reasons | ab | heavy: the tests behind the numbers above
```

Running the tools: `systemctl stop cpu-envelope.service`, then e.g.
`./tools/envelope-test.py ab`, then `systemctl start cpu-envelope.service`. The tool
refuses to run while the service is active, restores all settings on exit, and aborts at
90 °C (heavy: 85 °C).

## Useful commands

```bash
systemctl status cpu-envelope.service
journalctl -u cpu-envelope.service            # look for PROTECT / RECOVER lines
cat /sys/class/powercap/intel-rapl:0/constraint_{0,1}_power_limit_uw
# BD_PROCHOT: ends in ...5c = cleared (applied), ...5d = set (stock)
python3 -c "import os,struct;print(hex(struct.unpack('<Q',os.pread(os.open('/dev/cpu/0/msr',os.O_RDONLY),8,0x1fc))[0]))"
# why clocks drop right now (needs msr module): bits of MSR 0x64F, see tools/envelope-test.py
```

To change the limits: edit `PL1_UW`, `PL2_UW`, `TAU_US`, `TRIP_C`, `TRIP_W` in
`files/cpu-envelope.py` (they can also be set as environment variables), reinstall or
`systemctl restart cpu-envelope.service`.
