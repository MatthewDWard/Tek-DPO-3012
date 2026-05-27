"""Python driver for the Tektronix DPO 3012 oscilloscope.

The module exposes a single high-level class, :class:`TekDPO3012`, plus two
transport backends:

* :class:`VisaBackend` - wraps a PyVISA ``MessageBasedResource``.
* :class:`DummyBackend` - in-memory simulator for unit tests / dev work
  without hardware.

Both backends satisfy the same minimal :class:`Backend` Protocol used by
the driver, so swapping between them is transparent.

Examples
--------
Real scope over USB-TMC (auto-discover any Tek DPO 3000-family scope)::

    from tek_dpo3012 import TekDPO3012, TriggerSlope
    with TekDPO3012.open_visa() as scope:
        scope.reset()
        scope.set_channel(1, scale=0.5, coupling="DC")
        scope.set_timebase(scale=1e-4, record_length=10_000)
        scope.set_edge_trigger(source=1, slope=TriggerSlope.RISE, level=0.0)
        scope.single()
        wf = scope.read_waveform(1)
        print(wf.voltage[:5], wf.sample_rate)

Dummy scope for tests::

    with TekDPO3012.open_dummy() as scope:
        wf = scope.read_waveform(1)

All SCPI commands used here are documented in the *MSO3000 and DPO3000
Series Programmer Manual*.
"""

from __future__ import annotations

import logging
import math
import re
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, Protocol, runtime_checkable

import numpy as np

__all__ = [
    "TekDPO3012",
    "Waveform",
    "TriggerSlope",
    "TriggerMode",
    "AcquireMode",
    "Coupling",
    "InstrumentError",
    "VisaBackend",
    "DummyBackend",
    "DummyScope",
    "Backend",
]

__version__ = "0.1.0"

log = logging.getLogger(__name__)

CHANNELS = (1, 2)


# =====================================================================
# Errors and enums
# =====================================================================
class InstrumentError(RuntimeError):
    """Raised when the scope reports an error or input is rejected locally."""


class Coupling(str, Enum):
    # Note: the scope only allows DC when the channel termination is 50 ohm.
    # In 1 MOhm mode all three couplings are valid.
    AC = "AC"
    DC = "DC"
    GND = "GND"


class TriggerSlope(str, Enum):
    RISE = "RISE"
    FALL = "FALL"
    EITHER = "EITHER"


class TriggerMode(str, Enum):
    AUTO = "AUTO"
    NORMAL = "NORMAL"


class AcquireMode(str, Enum):
    SAMPLE = "SAMPLE"
    PEAKDETECT = "PEAKDETECT"
    HIRES = "HIRES"
    AVERAGE = "AVERAGE"
    ENVELOPE = "ENVELOPE"


@dataclass
class Waveform:
    """A single-channel time-domain trace returned by the scope."""

    channel: int
    time: np.ndarray         # seconds
    voltage: np.ndarray      # volts
    sample_rate: float       # Hz
    record_length: int

    def __len__(self) -> int:
        return int(self.record_length)


def _ensure_channel(ch: int) -> None:
    if ch not in CHANNELS:
        raise InstrumentError(f"Channel must be one of {CHANNELS}, got {ch!r}")


# =====================================================================
# Backend protocol
# =====================================================================
@runtime_checkable
class Backend(Protocol):
    """Minimal transport contract used by :class:`TekDPO3012`."""

    def write(self, command: str) -> None: ...
    def query(self, command: str) -> str: ...
    def query_binary(
        self,
        command: str,
        datatype: str = "b",
        is_big_endian: bool = True,
        container: type = bytes,
    ) -> Any: ...
    def close(self) -> None: ...


# =====================================================================
# VISA backend
# =====================================================================
class VisaBackend:
    """Thin wrapper around a PyVISA message-based resource."""

    def __init__(
        self,
        resource_name: str,
        timeout_ms: int = 5000,
        resource_manager: Any | None = None,
    ) -> None:
        try:
            import pyvisa
        except ImportError as exc:  # pragma: no cover
            raise ImportError(
                "pyvisa is required for VisaBackend. "
                "Install with `pip install tek_dpo3012[visa]` or `pip install pyvisa`."
            ) from exc

        self._rm = resource_manager or pyvisa.ResourceManager()
        self._owns_rm = resource_manager is None
        self.resource_name = resource_name
        self._inst = self._rm.open_resource(resource_name)
        self._inst.timeout = timeout_ms
        self._inst.read_termination = "\n"
        self._inst.write_termination = "\n"

    def write(self, command: str) -> None:
        log.debug("VISA write: %s", command)
        self._inst.write(command)

    def query(self, command: str) -> str:
        log.debug("VISA query: %s", command)
        return self._inst.query(command).strip()

    def query_binary(
        self,
        command: str,
        datatype: str = "b",
        is_big_endian: bool = True,
        container: type = bytes,
    ) -> Any:
        log.debug("VISA query_binary: %s", command)
        return self._inst.query_binary_values(
            command,
            datatype=datatype,
            is_big_endian=is_big_endian,
            container=container,
        )

    def close(self) -> None:
        try:
            self._inst.close()
        finally:
            if self._owns_rm:
                try:
                    self._rm.close()
                except Exception:  # pragma: no cover
                    pass


# =====================================================================
# Dummy scope state machine
# =====================================================================
@dataclass
class _Channel:
    scale: float = 1.0        # volts/div
    position: float = 0.0     # divisions
    offset: float = 0.0       # volts
    coupling: str = "DC"
    bandwidth: str = "FULL"
    display: bool = True
    probe_gain: float = 1.0


@dataclass
class DummyScope:
    """Minimal stateful model of a DPO 3012 front panel."""

    idn: str = "TEKTRONIX,DPO3012,DUMMY,CF:91.1CT FV:dummy"
    channels: dict = field(
        default_factory=lambda: {i: _Channel() for i in (1, 2)}
    )
    horizontal_scale: float = 1e-3
    horizontal_position: float = 0.0
    record_length: int = 10_000

    trigger_source: str = "CH1"
    trigger_slope: str = "RISE"
    trigger_level: float = 0.0
    trigger_mode: str = "AUTO"
    trigger_type: str = "EDGE"

    acquire_mode: str = "SAMPLE"
    acquire_state: int = 1
    acquire_stopafter: str = "RUNSTOP"

    data_source: str = "CH1"
    data_encdg: str = "RIBINARY"
    data_width: int = 1
    data_start: int = 1
    data_stop: int = 10_000

    measurements: dict = field(default_factory=dict)

    waveform_frequency: float = 1_000.0
    waveform_amplitude: float = 1.0
    waveform_noise: float = 0.02

    # ----- helpers ------------------------------------------------------
    def _channel(self, name: str) -> _Channel:
        m = re.match(r"CH(\d)", name.upper())
        if not m:
            raise ValueError(f"Unknown channel {name!r}")
        idx = int(m.group(1))
        if idx not in self.channels:
            raise ValueError(f"Unknown channel CH{idx}")
        return self.channels[idx]

    @property
    def sample_rate(self) -> float:
        return self.record_length / (self.horizontal_scale * 10.0)

    # ----- SCPI write dispatch -----------------------------------------
    def handle_write(self, cmd: str) -> None:
        if cmd == "*RST":
            self.__init__()  # type: ignore[misc]
            return
        if cmd in ("*CLS",):
            return
        if cmd.upper() == "AUTOSET EXECUTE":
            self.horizontal_scale = 1e-3
            for ch in self.channels.values():
                ch.scale = 0.5
            return
        up = cmd.upper()
        if up in ("ACQUIRE:STATE RUN", "ACQ:STATE RUN", "ACQUIRE:STATE 1"):
            # In SEQUENCE mode a single acquisition completes immediately on
            # the simulator and the scope returns to the stopped state.
            if self.acquire_stopafter in ("SEQUENCE", "SEQ"):
                self.acquire_state = 0
            else:
                self.acquire_state = 1
            return
        if up in ("ACQUIRE:STATE STOP", "ACQ:STATE STOP", "ACQUIRE:STATE 0"):
            self.acquire_state = 0
            return

        m = re.match(r"([^\s]+)\s+(.*)", cmd)
        if not m:
            return
        name, value = m.group(1).upper(), m.group(2).strip()

        ch_match = re.match(r"CH(\d):(\w+)", name)
        if ch_match:
            ch = self.channels[int(ch_match.group(1))]
            attr = ch_match.group(2)
            if attr in ("SCALE", "SCA"):
                ch.scale = float(value)
            elif attr in ("POSITION", "POS"):
                ch.position = float(value)
            elif attr in ("OFFSET", "OFFS"):
                ch.offset = float(value)
            elif attr in ("COUPLING", "COUP"):
                ch.coupling = value.upper().strip('"')
            elif attr in ("BANDWIDTH", "BAN"):
                ch.bandwidth = value.upper().strip('"')
            return

        if name.startswith("SELECT:CH"):
            idx = int(name[-1])
            self.channels[idx].display = value in ("1", "ON")
            return

        if name in ("HORIZONTAL:SCALE", "HOR:SCA"):
            self.horizontal_scale = float(value)
            return
        if name in ("HORIZONTAL:POSITION", "HOR:POS"):
            self.horizontal_position = float(value)
            return
        if name in ("HORIZONTAL:RECORDLENGTH", "HOR:RECO"):
            self.record_length = int(float(value))
            self.data_stop = self.record_length
            return

        if name in ("TRIGGER:A:EDGE:SOURCE", "TRIG:A:EDGE:SOU"):
            self.trigger_source = value.upper().strip('"')
            return
        if name in ("TRIGGER:A:EDGE:SLOPE", "TRIG:A:EDGE:SLO"):
            self.trigger_slope = value.upper().strip('"')
            return
        if name in ("TRIGGER:A:LEVEL", "TRIG:A:LEV"):
            self.trigger_level = float(value)
            return
        if name in ("TRIGGER:A:MODE", "TRIG:A:MOD"):
            self.trigger_mode = value.upper().strip('"')
            return
        if name in ("TRIGGER:A:TYPE", "TRIG:A:TYP"):
            self.trigger_type = value.upper().strip('"')
            return

        if name in ("ACQUIRE:MODE", "ACQ:MOD"):
            self.acquire_mode = value.upper().strip('"')
            return
        if name in ("ACQUIRE:STOPAFTER", "ACQ:STOPA"):
            self.acquire_stopafter = value.upper().strip('"')
            return

        if name in ("DATA:SOURCE", "DAT:SOU"):
            self.data_source = value.upper().strip('"')
            return
        if name in ("DATA:ENCDG", "DAT:ENC"):
            self.data_encdg = value.upper().strip('"')
            return
        if name in ("DATA:WIDTH", "DAT:WID"):
            self.data_width = int(value)
            return
        if name in ("DATA:START", "DAT:STAR"):
            self.data_start = int(value)
            return
        if name in ("DATA:STOP", "DAT:STOP"):
            self.data_stop = int(value)
            return

        meas = re.match(r"MEASUREMENT:MEAS(\d):(TYPE|SOURCE1?)", name)
        if meas:
            slot = int(meas.group(1))
            kind = meas.group(2)
            entry = self.measurements.setdefault(slot, "FREQUENCY|CH1").split("|")
            if kind == "TYPE":
                entry[0] = value.upper().strip('"')
            else:
                entry[1] = value.upper().strip('"')
            self.measurements[slot] = "|".join(entry)
            return
        # Anything else: silently ignored (matches real scope tolerance).

    # ----- SCPI query dispatch ----------------------------------------
    def handle_query(self, cmd: str) -> str:
        up = cmd.upper()
        if up == "*IDN?":
            return self.idn
        if up == "*OPC?":
            return "1"
        if up == "*ESR?":
            return "0"
        if up == "BUSY?":
            return "0"

        ch_match = re.match(r"CH(\d):(\w+)\?", up)
        if ch_match:
            ch = self.channels[int(ch_match.group(1))]
            attr = ch_match.group(2)
            if attr in ("SCALE", "SCA"):
                return f"{ch.scale:.6E}"
            if attr in ("POSITION", "POS"):
                return f"{ch.position:.6E}"
            if attr in ("OFFSET", "OFFS"):
                return f"{ch.offset:.6E}"
            if attr in ("COUPLING", "COUP"):
                return ch.coupling
            if attr in ("BANDWIDTH", "BAN"):
                return ch.bandwidth

        if up in ("HORIZONTAL:SCALE?", "HOR:SCA?"):
            return f"{self.horizontal_scale:.6E}"
        if up in ("HORIZONTAL:RECORDLENGTH?", "HOR:RECO?"):
            return str(self.record_length)
        if up in ("HORIZONTAL:SAMPLERATE?", "HOR:SAMPLER?"):
            return f"{self.sample_rate:.6E}"

        if up in ("ACQUIRE:STATE?", "ACQ:STATE?"):
            return str(self.acquire_state)
        if up in ("ACQUIRE:MODE?", "ACQ:MOD?"):
            return self.acquire_mode

        if up in ("TRIGGER:A:EDGE:SOURCE?", "TRIG:A:EDGE:SOU?"):
            return self.trigger_source
        if up in ("TRIGGER:A:EDGE:SLOPE?", "TRIG:A:EDGE:SLO?"):
            return self.trigger_slope
        if up in ("TRIGGER:A:LEVEL?", "TRIG:A:LEV?"):
            return f"{self.trigger_level:.6E}"
        if up in ("TRIGGER:STATE?", "TRIG:STATE?"):
            return "TRIGGER" if self.acquire_state else "SAVE"

        if up in ("DATA:SOURCE?", "DAT:SOU?"):
            return self.data_source
        if up in ("DATA:ENCDG?", "DAT:ENC?"):
            return self.data_encdg
        if up in ("DATA:WIDTH?", "DAT:WID?"):
            return str(self.data_width)

        if up in ("WFMOUTPRE?", "WFMOUTPRE:PREAMBLE?", "WFMO?"):
            return self._preamble_string()
        if up.startswith("WFMOUTPRE:"):
            return self._preamble_field(up.split(":", 1)[1].rstrip("?"))

        meas_q = re.match(r"MEASUREMENT:MEAS(\d):VALUE\?", up)
        if meas_q:
            slot = int(meas_q.group(1))
            return f"{self._measure(slot):.6E}"

        return "0"

    # ----- waveform synthesis -----------------------------------------
    def _generate_samples(self) -> np.ndarray:
        ch = self._channel(self.data_source)
        n = self.data_stop - self.data_start + 1
        t = np.arange(n) / self.sample_rate
        volts = ch.offset + self.waveform_amplitude * np.sin(
            2 * math.pi * self.waveform_frequency * t
        )
        rng = np.random.default_rng(seed=0)
        volts = volts + rng.normal(0.0, self.waveform_noise, n)
        ymult, yoff, yzero = self._scale_params(ch)
        raw = np.round((volts - yzero) / ymult + yoff)
        if self.data_width == 1:
            return np.clip(raw, -128, 127).astype(np.int8)
        return np.clip(raw, -32768, 32767).astype(np.int16)

    def _scale_params(self, ch: _Channel) -> tuple[float, float, float]:
        full_scale_volts = ch.scale * 10.0
        codes = 250.0 if self.data_width == 1 else 64000.0
        ymult = full_scale_volts / codes
        yoff = 0.0
        yzero = ch.offset
        return ymult, yoff, yzero

    def _preamble_string(self) -> str:
        ch = self._channel(self.data_source)
        ymult, yoff, yzero = self._scale_params(ch)
        xincr = 1.0 / self.sample_rate
        n = self.data_stop - self.data_start + 1
        fields = [
            str(self.data_width),
            str(self.data_width * 8),
            "BIN",
            "RI",
            "MSB",
            str(n),
            f'"{self.data_source}, DC coupling"',
            "Y",
            '"s"',
            f"{xincr:.6E}",
            "0.0",
            "0",
            '"V"',
            f"{ymult:.6E}",
            f"{yoff:.6E}",
            f"{yzero:.6E}",
        ]
        return ";".join(fields)

    def _preamble_field(self, field_name: str) -> str:
        ch = self._channel(self.data_source)
        ymult, yoff, yzero = self._scale_params(ch)
        xincr = 1.0 / self.sample_rate
        n = self.data_stop - self.data_start + 1
        lookup = {
            "BYT_NR": str(self.data_width),
            "BIT_NR": str(self.data_width * 8),
            "ENCDG": "BIN",
            "BN_FMT": "RI",
            "BYT_OR": "MSB",
            "NR_PT": str(n),
            "XINCR": f"{xincr:.6E}",
            "XZERO": "0.0",
            "PT_OFF": "0",
            "YMULT": f"{ymult:.6E}",
            "YOFF": f"{yoff:.6E}",
            "YZERO": f"{yzero:.6E}",
        }
        return lookup.get(field_name, "0")

    def handle_curve(self) -> bytes:
        return self._generate_samples().tobytes()

    def _measure(self, slot: int) -> float:
        kind = self.measurements.get(slot, "FREQUENCY|CH1").split("|")[0]
        if kind in ("FREQUENCY", "FREQ"):
            return self.waveform_frequency
        if kind in ("PERIOD", "PER"):
            return 1.0 / self.waveform_frequency
        if kind in ("PK2PK", "PEAK2PEAK"):
            return 2.0 * self.waveform_amplitude
        if kind in ("AMPLITUDE", "AMP"):
            return 2.0 * self.waveform_amplitude
        if kind == "MEAN":
            ch = self._channel(self.data_source)
            return ch.offset
        if kind == "RMS":
            return self.waveform_amplitude / math.sqrt(2)
        return 0.0


# =====================================================================
# Dummy backend
# =====================================================================
class DummyBackend:
    """In-memory backend that mimics a DPO 3012 well enough for tests."""

    def __init__(self, scope: DummyScope | None = None) -> None:
        self.scope = scope or DummyScope()

    def write(self, command: str) -> None:
        log.debug("DUMMY write: %s", command)
        for part in command.split(";"):
            part = part.strip()
            if part:
                self.scope.handle_write(part)

    def query(self, command: str) -> str:
        log.debug("DUMMY query: %s", command)
        return self.scope.handle_query(command.strip())

    def query_binary(
        self,
        command: str,
        datatype: str = "b",
        is_big_endian: bool = True,
        container: type = bytes,
    ) -> Any:
        log.debug("DUMMY query_binary: %s", command)
        # Honour the data width currently configured on the scope.
        raw_arr = self.scope._generate_samples()
        if datatype in ("b", "B"):
            arr = raw_arr.astype(np.int8)
        else:
            arr = raw_arr.astype(np.int16)
        if is_big_endian and arr.dtype.itemsize > 1:
            arr = arr.astype(arr.dtype.newbyteorder(">"))
        if container is bytes:
            return arr.tobytes()
        if container is list:
            return arr.tolist()
        return container(arr)

    def close(self) -> None:
        return None


# =====================================================================
# High-level driver
# =====================================================================
class TekDPO3012:
    """Driver for a Tektronix DPO 3012 (2-channel, 100 MHz, 2.5 GS/s)."""

    NUM_CHANNELS = 2

    def __init__(self, backend: Backend, *, check_idn: bool = True) -> None:
        self._backend = backend
        self._closed = False
        if check_idn:
            idn = self.identify()
            if "TEKTRONIX" not in idn.upper():
                log.warning(
                    "Connected instrument does not look like a Tektronix scope: %r",
                    idn,
                )

    # -- constructors ---------------------------------------------------
    # Tektronix USB-TMC vendor/product IDs for the MSO/DPO 3000 family.
    _TEK_USB_VID = 0x0699
    _TEK_USB_PID = 0x0410

    @classmethod
    def open_visa(
        cls,
        resource_name: str | None = None,
        *,
        timeout_ms: int = 5000,
        check_idn: bool = True,
    ) -> "TekDPO3012":
        """Open a real scope over PyVISA.

        If ``resource_name`` is ``None`` the method auto-discovers the first
        attached Tektronix DPO 3000-family scope on USB (VID ``0x0699`` /
        PID ``0x0410``). Pass an explicit VISA resource string (USB-TMC,
        TCPIP, GPIB, ...) to target a specific instrument.
        """
        if resource_name is None:
            resource_name = cls._discover_visa_resource()
        backend = VisaBackend(resource_name, timeout_ms=timeout_ms)
        return cls(backend, check_idn=check_idn)

    @staticmethod
    def _discover_visa_resource() -> str:
        try:
            import pyvisa
        except ImportError as exc:  # pragma: no cover
            raise ImportError(
                "pyvisa is required for VisaBackend. "
                "Install with `pip install tek_dpo3012[visa]`."
            ) from exc
        rm = pyvisa.ResourceManager()
        try:
            pattern = re.compile(
                rf"USB\d*::0x0*{TekDPO3012._TEK_USB_VID:X}"
                rf"::0x0*{TekDPO3012._TEK_USB_PID:X}::",
                re.IGNORECASE,
            )
            matches = [r for r in rm.list_resources() if pattern.match(r)]
        finally:
            try:
                rm.close()
            except Exception:  # pragma: no cover
                pass
        if not matches:
            raise InstrumentError(
                "No Tektronix DPO 3000-family scope found on USB "
                f"(looked for VID 0x{TekDPO3012._TEK_USB_VID:04X} / "
                f"PID 0x{TekDPO3012._TEK_USB_PID:04X}). Pass an explicit "
                "VISA resource string to open_visa()."
            )
        if len(matches) > 1:
            log.warning(
                "Multiple Tek DPO 3000 scopes found; using the first: %s",
                matches[0],
            )
        return matches[0]

    @classmethod
    def open_dummy(cls, scope: DummyScope | None = None) -> "TekDPO3012":
        return cls(DummyBackend(scope), check_idn=False)

    # -- context management --------------------------------------------
    def __enter__(self) -> "TekDPO3012":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        if not self._closed:
            try:
                self._backend.close()
            finally:
                self._closed = True

    # -- raw transport --------------------------------------------------
    def write(self, command: str) -> None:
        self._backend.write(command)

    def query(self, command: str) -> str:
        return self._backend.query(command)

    # -- common SCPI ----------------------------------------------------
    def identify(self) -> str:
        return self.query("*IDN?")

    def reset(self) -> None:
        self.write("*RST")
        self.write("*CLS")
        self._wait_for_opc()

    def clear_status(self) -> None:
        self.write("*CLS")

    def autoset(self) -> None:
        self.write("AUTOSET EXECUTE")
        self._wait_for_opc(timeout=10.0)

    def _wait_for_opc(self, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if self.query("*OPC?").strip().startswith("1"):
                    return
            except Exception:
                pass
            time.sleep(0.05)
        raise InstrumentError("Timed out waiting for *OPC?")

    # -- vertical (channels) -------------------------------------------
    def set_channel(
        self,
        channel: int,
        *,
        scale: float | None = None,
        offset: float | None = None,
        position: float | None = None,
        coupling: str | Coupling | None = None,
        bandwidth: str | None = None,
        termination: float | None = None,
        display: bool | None = None,
    ) -> None:
        """Configure one channel. Only provided fields are written.

        ``termination`` is the input impedance in ohms (50 or 1e6 on the
        DPO 3012). 50 ohm termination forces DC coupling.
        """
        _ensure_channel(channel)
        prefix = f"CH{channel}"
        if termination is not None:
            self.write(f"{prefix}:TERMINATION {float(termination):G}")
        if scale is not None:
            self.write(f"{prefix}:SCALE {scale:G}")
        if offset is not None:
            self.write(f"{prefix}:OFFSET {offset:G}")
        if position is not None:
            self.write(f"{prefix}:POSITION {position:G}")
        if coupling is not None:
            self.write(f"{prefix}:COUPLING {Coupling(coupling).value}")
        if bandwidth is not None:
            self.write(f"{prefix}:BANDWIDTH {bandwidth}")
        if display is not None:
            self.write(f"SELECT:CH{channel} {'ON' if display else 'OFF'}")

    def get_channel_scale(self, channel: int) -> float:
        _ensure_channel(channel)
        return float(self.query(f"CH{channel}:SCALE?"))

    def get_channel_offset(self, channel: int) -> float:
        _ensure_channel(channel)
        return float(self.query(f"CH{channel}:OFFSET?"))

    # -- horizontal -----------------------------------------------------
    def set_timebase(
        self,
        *,
        scale: float | None = None,
        position: float | None = None,
        record_length: int | None = None,
    ) -> None:
        if scale is not None:
            self.write(f"HORIZONTAL:SCALE {scale:G}")
        if position is not None:
            self.write(f"HORIZONTAL:POSITION {position:G}")
        if record_length is not None:
            self.write(f"HORIZONTAL:RECORDLENGTH {int(record_length)}")

    def get_sample_rate(self) -> float:
        return float(self.query("HORIZONTAL:SAMPLERATE?"))

    def get_record_length(self) -> int:
        return int(float(self.query("HORIZONTAL:RECORDLENGTH?")))

    # -- trigger --------------------------------------------------------
    def set_edge_trigger(
        self,
        source: str | int = 1,
        *,
        slope: str | TriggerSlope = TriggerSlope.RISE,
        level: float | None = None,
        mode: str | TriggerMode | None = None,
    ) -> None:
        src = f"CH{source}" if isinstance(source, int) else str(source).upper()
        self.write("TRIGGER:A:TYPE EDGE")
        self.write(f"TRIGGER:A:EDGE:SOURCE {src}")
        self.write(f"TRIGGER:A:EDGE:SLOPE {TriggerSlope(slope).value}")
        if level is not None:
            self.write(f"TRIGGER:A:LEVEL {level:G}")
        if mode is not None:
            self.write(f"TRIGGER:A:MODE {TriggerMode(mode).value}")

    def trigger_state(self) -> str:
        return self.query("TRIGGER:STATE?")

    # -- acquisition ----------------------------------------------------
    def set_acquire_mode(self, mode: str | AcquireMode) -> None:
        self.write(f"ACQUIRE:MODE {AcquireMode(mode).value}")

    def run(self) -> None:
        self.write("ACQUIRE:STOPAFTER RUNSTOP")
        self.write("ACQUIRE:STATE RUN")

    def stop(self) -> None:
        self.write("ACQUIRE:STATE STOP")

    def single(self, timeout: float = 5.0) -> None:
        """Acquire a single sequence and wait for it to complete."""
        self.write("ACQUIRE:STOPAFTER SEQUENCE")
        self.write("ACQUIRE:STATE RUN")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.query("ACQUIRE:STATE?").strip() in ("0", "STOP"):
                return
            time.sleep(0.02)
        raise InstrumentError("Timed out waiting for single acquisition to complete")

    # -- waveforms ------------------------------------------------------
    def read_waveform(
        self,
        channel: int = 1,
        *,
        start: int = 1,
        stop: int | None = None,
        width: int = 1,
    ) -> Waveform:
        """Fetch one channel's curve and return calibrated time/voltage arrays."""
        _ensure_channel(channel)
        if width not in (1, 2):
            raise InstrumentError("width must be 1 or 2 bytes per sample")
        if stop is None:
            stop = self.get_record_length()
        if stop < start:
            raise InstrumentError("stop must be >= start")

        self.write(f"DATA:SOURCE CH{channel}")
        self.write("DATA:ENCDG RIBINARY")
        self.write(f"DATA:WIDTH {width}")
        self.write(f"DATA:START {start}")
        self.write(f"DATA:STOP {stop}")

        preamble = self._read_preamble()
        datatype = "b" if width == 1 else "h"
        raw = self._backend.query_binary(
            "CURVE?", datatype=datatype, is_big_endian=True, container=list
        )
        samples = np.asarray(raw, dtype=np.float64)

        voltage = (samples - preamble["yoff"]) * preamble["ymult"] + preamble["yzero"]
        n = voltage.size
        time_axis = preamble["xzero"] + np.arange(n) * preamble["xincr"]
        sample_rate = 1.0 / preamble["xincr"] if preamble["xincr"] else float("nan")
        return Waveform(
            channel=channel,
            time=time_axis,
            voltage=voltage,
            sample_rate=sample_rate,
            record_length=n,
        )

    def _read_preamble(self) -> dict:
        raw = self.query("WFMOUTPRE?")
        fields = [f.strip() for f in raw.split(";")]
        names = [
            "byt_nr", "bit_nr", "encdg", "bn_fmt", "byt_or",
            "nr_pt", "wfid", "pt_fmt", "xunit", "xincr",
            "xzero", "pt_off", "yunit", "ymult", "yoff", "yzero",
        ]
        d = dict(zip(names, fields))

        def f(key: str, default: float = 0.0) -> float:
            try:
                return float(d.get(key, default))
            except ValueError:
                return default

        return {
            "xincr": f("xincr"),
            "xzero": f("xzero"),
            "ymult": f("ymult"),
            "yoff": f("yoff"),
            "yzero": f("yzero"),
            "nr_pt": f("nr_pt"),
        }

    # -- measurements ---------------------------------------------------
    def configure_measurement(
        self, slot: int, kind: str, source: int | str = 1
    ) -> None:
        """Set up an immediate measurement slot (1..4)."""
        if slot not in (1, 2, 3, 4):
            raise InstrumentError("Measurement slot must be 1..4")
        src = f"CH{source}" if isinstance(source, int) else str(source).upper()
        self.write(f"MEASUREMENT:MEAS{slot}:TYPE {kind.upper()}")
        self.write(f"MEASUREMENT:MEAS{slot}:SOURCE {src}")

    def read_measurement(self, slot: int) -> float:
        if slot not in (1, 2, 3, 4):
            raise InstrumentError("Measurement slot must be 1..4")
        return float(self.query(f"MEASUREMENT:MEAS{slot}:VALUE?"))

    # -- helpers --------------------------------------------------------
    def read_all_waveforms(
        self, channels: Iterable[int] = CHANNELS
    ) -> dict:
        return {ch: self.read_waveform(ch) for ch in channels}
