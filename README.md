# Tek-DPO-3012

[![Tests](https://github.com/MatthewDWard/Tek-DPO-3012/actions/workflows/tests.yml/badge.svg)](https://github.com/MatthewDWard/Tek-DPO-3012/actions/workflows/tests.yml)
[![Python](https://img.shields.io/badge/python-3.9%20%E2%80%93%203.13-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A small, well-tested Python driver for the **Tektronix DPO 3012** digital
phosphor oscilloscope (and other MSO/DPO 3000-series scopes). Written for
laboratory automation work, with a focus on:

- a **clean, typed, context-managed API** instead of raw SCPI strings;
- a **swappable transport layer** (`VisaBackend` for real hardware,
  `DummyBackend` for tests / CI / development without a scope on the desk);
- a **hardware-in-the-loop test suite** that exercises the real instrument
  non-destructively and restores its state afterwards.

The whole driver is a single module (`tek_dpo3012.py`) with no required
dependency beyond NumPy. PyVISA is only needed if you want to talk to a real
scope.

## Features

- High-level `TekDPO3012` class covering channels, timebase, edge trigger,
  acquisition, waveform readout, and front-panel measurements.
- Strongly-typed enums for couplings, trigger slopes/modes, and acquire modes.
- `Waveform` dataclass with scaled NumPy `time` and `voltage` arrays plus
  sample rate and record length.
- `Backend` `Protocol` decouples transport from logic, so the same code path
  is exercised by unit tests against a pure-Python `DummyScope` state machine.
- `open_visa()` auto-discovers any Tektronix DPO 3000-family scope on USB
  via VID `0x0699` / PID `0x0410`.
- 17 dummy-backend unit tests + 13 hardware-in-the-loop tests, all passing
  against a real DPO 3012.

## Installation

```powershell
# Core only (dummy backend, useful for CI and offline development)
pip install -e .

# With PyVISA for real-hardware support
pip install -e .[visa]

# Plus matplotlib for the plotting example
pip install -e .[visa,plot]

# Plus pytest for the test suites
pip install -e .[visa,plot,test]
```

On Linux you may also need the USB-TMC backend for `pyvisa-py`
(`pip install pyusb`) and udev rules granting access to the Tek VID `0x0699`.

## Quick start

### Against a real scope

```python
from tek_dpo3012 import TekDPO3012, TriggerSlope

# No address: auto-discover any DPO 3000-series scope on USB.
with TekDPO3012.open_visa() as scope:
    print(scope.identify())
    scope.set_channel(1, scale=0.5, coupling="DC")
    scope.set_timebase(scale=1e-4, record_length=10_000)
    scope.set_edge_trigger(source=1, slope=TriggerSlope.RISE, level=0.0)
    scope.single(timeout=5.0)
    wf = scope.read_waveform(1)
    print(f"{len(wf)} samples @ {wf.sample_rate:.3e} S/s")
```

You can also pass an explicit VISA resource string, e.g.
`TekDPO3012.open_visa("USB0::0x0699::0x0410::C012345::INSTR")` or a TCPIP
address.

### Without hardware

```python
from tek_dpo3012 import TekDPO3012

with TekDPO3012.open_dummy() as scope:
    wf = scope.read_waveform(1)        # synthesised sine wave
    assert len(wf) == 10_000
```

### Plot a live capture

`plot_ch1.py` is a small standalone script that grabs a CH1 trace and plots
it with matplotlib:

```powershell
python plot_ch1.py            # real scope (auto-discovered)
python plot_ch1.py --dummy    # synthetic trace, no hardware
```

## Coupling and termination

The DPO 3012 supports `DC`, `AC`, and `GND` coupling on analog channels,
**but only when the channel termination is 1 MΩ**. In 50 Ω termination mode
only `DC` is valid; `AC`/`GND` requests are silently ignored by the
instrument. The driver exposes `termination` as a kwarg on `set_channel`
so you can switch modes explicitly:

```python
scope.set_channel(1, termination=1.0e6, coupling="AC")
```

## Testing

### Unit tests (no hardware)

```powershell
pytest
```

Runs the 17-test dummy-backend suite. This is what CI executes on every push.

### Hardware-in-the-loop tests

Connect a DPO 3012 over USB and run:

```powershell
pytest test_hardware.py
# or pass an explicit VISA address:
$env:TEK_VISA = "USB0::0x0699::0x0410::C012345::INSTR"; pytest test_hardware.py
```

Tests are skipped automatically if no scope is reachable. They avoid `*RST`
and `AUTOSET`, snapshot the channel/trigger/acquire state at fixture setup,
and restore it on teardown so the operator's session is left undisturbed.

## Repository layout

```
tek_dpo3012.py         # the driver (single module)
test_tek_dpo3012.py    # dummy-backend unit tests (run in CI)
test_hardware.py       # hardware-in-the-loop tests (skipped without scope)
example_basic_usage.py # end-to-end example, works with or without VISA
plot_ch1.py            # matplotlib plot of a real CH1 capture
pyproject.toml         # PEP 621 metadata + optional extras
.github/workflows/     # CI configuration
```

## References

- [MSO3000 and DPO3000 Series Programmer Manual (Tektronix)](https://www.tek.com/manual/mso3000-and-dpo3000-series-programmer-manual)
- [PyVISA documentation](https://pyvisa.readthedocs.io/)

## License

[MIT](LICENSE) © Matthew D. Ward

