"""Pull a CH1 waveform from the DPO 3012 and plot it with matplotlib.

Usage:
    python plot_ch1.py                         # auto-discover any DPO 3000 on USB
    python plot_ch1.py USB0::0x0699::0x0410::C012345::INSTR
    python plot_ch1.py --dummy                 # no hardware needed
"""

from __future__ import annotations

import sys
import time

import matplotlib.pyplot as plt
import numpy as np

from tek_dpo3012 import TekDPO3012, TriggerSlope


def main() -> None:
    args = sys.argv[1:]
    if "--dummy" in args:
        scope_cm = TekDPO3012.open_dummy()
    elif args:
        scope_cm = TekDPO3012.open_visa(args[0])
    else:
        scope_cm = TekDPO3012.open_visa()  # auto-discover on USB

    with scope_cm as scope:
        print("Connected to:", scope.identify())
        scope.set_channel(1, coupling="DC", display=True)
        # Free-run so we always capture something even without a stable trigger.
        scope.run()
        time.sleep(0.5)  # let at least one acquisition fill the record
        scope.stop()     # freeze the record before reading
        wf = scope.read_waveform(channel=1)

    print(f"Captured {len(wf)} samples at {wf.sample_rate:.3e} S/s")
    print(f"  Vmin = {wf.voltage.min():.4f} V")
    print(f"  Vmax = {wf.voltage.max():.4f} V")
    print(f"  Vpp  = {np.ptp(wf.voltage):.4f} V")
    print(f"  mean = {wf.voltage.mean():.4f} V")

    fig, ax = plt.subplots(figsize=(10, 4))
    ax.plot(wf.time * 1e3, wf.voltage, linewidth=0.8)
    ax.set_xlabel("Time (ms)")
    ax.set_ylabel("Voltage (V)")
    ax.set_title(
        f"DPO 3012 - CH{wf.channel}  "
        f"({wf.sample_rate / 1e6:.2f} MS/s, {len(wf)} pts)"
    )
    ax.grid(True, alpha=0.3)
    fig.tight_layout()
    plt.show()


if __name__ == "__main__":
    main()
