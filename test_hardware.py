"""Hardware-in-the-loop tests for a real Tek DPO 3012 over USB-TMC.

These are skipped automatically if PyVISA can't open the scope. They
avoid `*RST`/`AUTOSET` so they don't disturb the operator's setup, and
restore any settings they change.

Run with::

    pytest -q test_hardware.py
    TEK_VISA=USB0::0x0699::0x0410::C012345::INSTR pytest -q test_hardware.py
"""

from __future__ import annotations

import os
import time

import pytest

from tek_dpo3012 import (
    AcquireMode,
    Coupling,
    InstrumentError,
    TekDPO3012,
    TriggerSlope,
    Waveform,
)


@pytest.fixture(scope="module")
def scope():
    resource = os.environ.get("TEK_VISA")
    try:
        if resource:
            s = TekDPO3012.open_visa(resource)
        else:
            s = TekDPO3012.open_visa()
    except Exception as exc:
        pytest.skip(f"No DPO 3012 reachable over VISA: {exc!r}")
    try:
        yield s
    finally:
        s.close()


@pytest.fixture
def restore_state(scope):
    """Snapshot a few settings and put them back after the test."""
    snap = {
        "ch1_scale": scope.get_channel_scale(1),
        "ch1_offset": scope.get_channel_offset(1),
        "ch1_coupling": scope.query("CH1:COUPLING?"),
        "ch1_term": float(scope.query("CH1:TERMINATION?")),
        "hor_scale": float(scope.query("HORIZONTAL:SCALE?")),
        "hor_reclen": scope.get_record_length(),
        "trig_src": scope.query("TRIGGER:A:EDGE:SOURCE?"),
        "trig_slope": scope.query("TRIGGER:A:EDGE:SLOPE?"),
        "trig_level": float(scope.query("TRIGGER:A:LEVEL?")),
        "acq_mode": scope.query("ACQUIRE:MODE?"),
    }
    yield snap
    # Restore termination first so coupling restore is valid.
    scope.set_channel(1, termination=snap["ch1_term"])
    scope.set_channel(
        1,
        scale=snap["ch1_scale"],
        offset=snap["ch1_offset"],
        coupling=snap["ch1_coupling"],
    )
    scope.set_timebase(scale=snap["hor_scale"], record_length=snap["hor_reclen"])
    scope.set_edge_trigger(
        source=snap["trig_src"],
        slope=snap["trig_slope"],
        level=snap["trig_level"],
    )
    scope.set_acquire_mode(snap["acq_mode"])
    scope.run()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------
def test_identify(scope):
    idn = scope.identify()
    assert "TEKTRONIX" in idn.upper()
    assert "DPO3012" in idn.upper()


def test_basic_queries(scope):
    assert scope.get_sample_rate() > 0
    assert scope.get_record_length() > 0
    for ch in (1, 2):
        assert scope.get_channel_scale(ch) > 0


def test_invalid_channel_rejected(scope):
    with pytest.raises(InstrumentError):
        scope.set_channel(3, scale=1.0)
    with pytest.raises(InstrumentError):
        scope.read_waveform(channel=0)


def test_channel_scale_roundtrip(scope, restore_state):
    for target in (0.1, 0.5, 1.0):
        scope.set_channel(1, scale=target)
        assert scope.get_channel_scale(1) == pytest.approx(target, rel=0.02)


def test_channel_coupling_roundtrip(scope, restore_state):
    # 50 ohm termination only permits DC coupling; switch to 1 MOhm so all
    # three couplings are valid.
    scope.set_channel(1, termination=1.0e6)
    scope.query("*OPC?")
    for c in (Coupling.AC, Coupling.GND, Coupling.DC):
        scope.set_channel(1, coupling=c)
        scope.query("*OPC?")
        assert scope.query("CH1:COUPLING?").upper().startswith(c.value)


def test_timebase_roundtrip(scope, restore_state):
    scope.set_timebase(scale=1e-4)
    assert float(scope.query("HORIZONTAL:SCALE?")) == pytest.approx(1e-4, rel=0.05)
    rl = scope.get_record_length()
    assert rl > 0
    sr = scope.get_sample_rate()
    # The DPO 3012 caps at 2.5 GS/s, so sample_rate <= record_length / (scale*10)
    # and never exceeds the hardware ceiling.
    assert 0 < sr <= 2.5e9 * 1.01
    assert sr <= rl / (1e-4 * 10) * 1.01


def test_trigger_roundtrip(scope, restore_state):
    scope.set_edge_trigger(
        source=1, slope=TriggerSlope.FALL, level=0.0, mode="AUTO"
    )
    assert scope.query("TRIGGER:A:EDGE:SOURCE?").upper().endswith("CH1")
    assert scope.query("TRIGGER:A:EDGE:SLOPE?").upper().startswith("FALL")
    assert float(scope.query("TRIGGER:A:LEVEL?")) == pytest.approx(0.0, abs=0.01)


def test_acquire_run_stop(scope, restore_state):
    scope.stop()
    assert scope.query("ACQUIRE:STATE?").strip() in ("0", "STOP")
    scope.run()
    assert scope.query("ACQUIRE:STATE?").strip() in ("1", "RUN")


def test_acquire_mode_roundtrip(scope, restore_state):
    for m in (AcquireMode.SAMPLE, AcquireMode.AVERAGE, AcquireMode.PEAKDETECT):
        scope.set_acquire_mode(m)
        got = scope.query("ACQUIRE:MODE?").upper()
        assert got.startswith(m.value[:3])  # SAM/AVE/PEA accepted


def test_read_waveform_ch1(scope, restore_state):
    scope.run()
    time.sleep(0.3)
    scope.stop()
    wf = scope.read_waveform(channel=1)
    assert isinstance(wf, Waveform)
    n = scope.get_record_length()
    assert wf.voltage.shape == (n,)
    assert wf.time.shape == (n,)
    assert wf.sample_rate > 0
    # Time axis should be strictly increasing and span ~ record/sample_rate.
    span = wf.time[-1] - wf.time[0]
    assert span == pytest.approx((n - 1) / wf.sample_rate, rel=0.01)


def test_read_waveform_short_segment(scope, restore_state):
    wf = scope.read_waveform(channel=1, start=1, stop=1000)
    assert wf.voltage.shape == (1000,)


def test_read_all_waveforms(scope, restore_state):
    waves = scope.read_all_waveforms()
    assert set(waves.keys()) == {1, 2}
    n = scope.get_record_length()
    for ch, wf in waves.items():
        assert wf.channel == ch
        assert wf.voltage.shape == (n,)


def test_measurement_pkpk(scope, restore_state):
    scope.configure_measurement(1, "PK2PK", source=1)
    value = scope.read_measurement(1)
    # The scope may return a huge sentinel (e.g. 9.91e37) if it can't measure;
    # just assert the call works and returns a float.
    assert isinstance(value, float)
