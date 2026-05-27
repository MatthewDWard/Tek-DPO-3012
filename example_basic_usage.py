"""End-to-end example for the Tek DPO 3012 driver.

Run against the dummy backend::

    python example_basic_usage.py

Run against the real scope (USB-TMC)::

    python example_basic_usage.py --visa USB0::0x0699::0x0410::C012345::INSTR
"""

from __future__ import annotations

import argparse

from tek_dpo3012 import TekDPO3012, TriggerSlope


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--visa",
        help="VISA resource name; omit to use the in-memory dummy backend.",
    )
    args = parser.parse_args()

    if args.visa:
        scope = TekDPO3012.open_visa(args.visa)
    else:
        scope = TekDPO3012.open_dummy()

    with scope:
        print("IDN:", scope.identify())
        scope.reset()
        scope.set_channel(1, scale=0.5, coupling="DC", display=True)
        scope.set_timebase(scale=1e-4, record_length=10_000)
        scope.set_edge_trigger(source=1, slope=TriggerSlope.RISE, level=0.0)
        scope.single(timeout=5.0)
        wf = scope.read_waveform(channel=1)
        print(f"Captured {len(wf)} samples at {wf.sample_rate:.3e} S/s")
        print(f"  Vmin={wf.voltage.min():.3f} V, Vmax={wf.voltage.max():.3f} V")

        scope.configure_measurement(1, "FREQUENCY", source=1)
        print(f"Frequency: {scope.read_measurement(1):.3e} Hz")


if __name__ == "__main__":
    main()
