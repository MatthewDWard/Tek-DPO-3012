"""Tests for the dummy backend and high-level driver.

Run with::

    pytest
"""

from __future__ import annotations

import pytest

from tek_dpo3012 import (
    AcquireMode,
    Coupling,
    DummyScope,
    InstrumentError,
    TekDPO3012,
    TriggerSlope,
    Waveform,
)


@pytest.fixture
def scope():
    with TekDPO3012.open_dummy() as s:
        yield s


def test_identify(scope):
    idn = scope.identify()
    assert "TEKTRONIX" in idn.upper()
    assert "DPO3012" in idn


def test_reset_restores_defaults(scope):
    scope.set_channel(1, scale=2.0)
    assert scope.get_channel_scale(1) == pytest.approx(2.0)
    scope.reset()
    assert scope.get_channel_scale(1) == pytest.approx(1.0)


def test_autoset(scope):
    scope.autoset()
    assert scope.get_channel_scale(1) == pytest.approx(0.5)


def test_channel_settings_roundtrip(scope):
    scope.set_channel(1, scale=0.25, offset=0.1, coupling=Coupling.AC)
    assert scope.get_channel_scale(1) == pytest.approx(0.25)
    assert scope.get_channel_offset(1) == pytest.approx(0.1)
    assert scope.query("CH1:COUPLING?") == "AC"


def test_set_channel_display(scope):
    scope.set_channel(2, display=False)
    # No public getter; check raw state via backend.
    assert scope._backend.scope.channels[2].display is False
    scope.set_channel(2, display=True)
    assert scope._backend.scope.channels[2].display is True


def test_invalid_channel(scope):
    with pytest.raises(InstrumentError):
        scope.set_channel(3, scale=1.0)
    with pytest.raises(InstrumentError):
        scope.read_waveform(channel=0)
    with pytest.raises(InstrumentError):
        scope.get_channel_scale(99)


def test_timebase_settings(scope):
    scope.set_timebase(scale=2e-4, record_length=5000)
    assert scope.get_record_length() == 5000
    assert float(scope.query("HORIZONTAL:SCALE?")) == pytest.approx(2e-4)
    # sample_rate = record_length / (scale*10)
    assert scope.get_sample_rate() == pytest.approx(5000 / (2e-4 * 10))


def test_trigger_setup(scope):
    scope.set_edge_trigger(
        source=1, slope=TriggerSlope.FALL, level=0.25, mode="NORMAL"
    )
    assert scope.query("TRIGGER:A:EDGE:SLOPE?") == "FALL"
    assert float(scope.query("TRIGGER:A:LEVEL?")) == pytest.approx(0.25)
    assert scope.query("TRIGGER:A:EDGE:SOURCE?") == "CH1"


def test_acquire_modes(scope):
    scope.set_acquire_mode(AcquireMode.AVERAGE)
    assert scope.query("ACQUIRE:MODE?") == "AVERAGE"
    scope.stop()
    assert scope.query("ACQUIRE:STATE?") == "0"
    scope.run()
    assert scope.query("ACQUIRE:STATE?") == "1"


def test_single_acquisition(scope):
    scope.single(timeout=1.0)
    assert scope.query("ACQUIRE:STATE?") == "0"


def test_read_waveform_default(scope):
    scope.set_timebase(scale=1e-4, record_length=1000)
    wf = scope.read_waveform(channel=1)
    assert isinstance(wf, Waveform)
    assert wf.voltage.shape == (1000,)
    assert wf.time.shape == (1000,)
    assert wf.sample_rate > 0
    assert len(wf) == 1000
    # The synthesised 1 kHz sine has zero mean and ~0.707 V RMS.
    assert abs(wf.voltage.mean()) < 0.1
    assert 0.4 < wf.voltage.std() < 1.0


def test_read_waveform_uses_preamble_scaling():
    dummy = DummyScope()
    dummy.channels[1].scale = 0.5
    dummy.waveform_amplitude = 1.0
    dummy.waveform_noise = 0.0
    dummy.waveform_frequency = 1000.0
    with TekDPO3012.open_dummy(dummy) as s:
        wf = s.read_waveform(1, stop=2000)
    assert wf.voltage.max() == pytest.approx(1.0, abs=0.05)
    assert wf.voltage.min() == pytest.approx(-1.0, abs=0.05)


def test_read_waveform_width2(scope):
    scope.set_timebase(record_length=500)
    wf = scope.read_waveform(channel=1, stop=500, width=2)
    assert wf.voltage.shape == (500,)


def test_read_waveform_invalid_width(scope):
    with pytest.raises(InstrumentError):
        scope.read_waveform(1, width=4)


def test_measurements(scope):
    scope.configure_measurement(1, "FREQUENCY", source=1)
    assert scope.read_measurement(1) == pytest.approx(1000.0)
    scope.configure_measurement(2, "PK2PK", source=1)
    assert scope.read_measurement(2) == pytest.approx(2.0)
    with pytest.raises(InstrumentError):
        scope.read_measurement(7)
    with pytest.raises(InstrumentError):
        scope.configure_measurement(0, "FREQUENCY")


def test_context_manager_close_is_idempotent():
    s = TekDPO3012.open_dummy()
    s.close()
    s.close()


def test_read_all_waveforms(scope):
    scope.set_timebase(record_length=200)
    waves = scope.read_all_waveforms()
    assert set(waves.keys()) == {1, 2}
    for ch, wf in waves.items():
        assert wf.channel == ch
        assert wf.voltage.shape == (200,)
