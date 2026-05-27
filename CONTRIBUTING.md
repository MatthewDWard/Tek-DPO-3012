# Contributing

Thanks for taking a look! Patches, bug reports and SCPI quirks for other
3000-series Tek scopes are all welcome.

## Development setup

```powershell
git clone https://github.com/MatthewDWard/Tek-DPO-3012
cd Tek-DPO-3012
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .[visa,plot,test]
```

## Running the tests

```powershell
pytest                            # dummy-backend suite (always runs)
pytest test_hardware.py           # only useful with a real scope attached
```

The hardware suite snapshots and restores the scope state on each test, so
it's safe to run on a live bench. It is skipped automatically when no
instrument is reachable.

## Coding conventions

- Single-module driver; new transport types should implement the `Backend`
  `Protocol` rather than subclassing.
- New high-level methods should be covered by a dummy-backend test in
  `test_tek_dpo3012.py`; add a hardware test in `test_hardware.py` if the
  behaviour depends on a real instrument response.
- Public methods get type hints and short docstrings.

## Reporting issues

Please include:

- The exact scope model and firmware version (`*IDN?` output).
- The transport (USB-TMC, LAN, GPIB-USB).
- A minimal reproducer using `TekDPO3012` and, if possible, the
  corresponding SCPI exchange.
