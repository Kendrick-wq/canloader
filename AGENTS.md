# Repository Guidelines

## Project Structure

- `python/canloader/` contains the Python CLI, firmware parser, CAN protocol, and PLCnext GDS transport. The root `canloader` script and `scripts/run-canloader-python.sh` are CLI launchers.
- `customer-upgrade/` contains the Windows PLC BMS Data Console, its local Python server, `index.html`, translations in `i18n/`, and release packaging scripts.
- `plc-can-rx/` contains PLCnext Structured Text, project exports, and runtime files. `canbus/` holds vendor libraries and documentation. See `docs/` for interface and deployment notes.
- `hypercharger-analysis/` is the offline CSV/XLSX analysis tool, with browser source files and a bundled SheetJS library in `vendor/`.

## Build and Run

From the repository root in PowerShell, use Python 3.12 for console development.

```powershell
python -m pip install -r python/requirements.txt -r customer-upgrade/requirements.txt
$env:PYTHONPATH = 'python'
python customer-upgrade/launcher.py
```

These commands install dependencies, expose the shared loader package, and start the console. Open `hypercharger-analysis/index.html` directly in Edge or Chrome. For Windows release builds, follow `customer-upgrade/README.md` to prepare the compiled PCWE runtime and gRPC assets before packaging with PyInstaller. On a PLC, use `python3 canloader --check` to verify CAN readiness or `python3 canloader --dry-run` to parse firmware without transmitting.

## Coding Style

Use four spaces in Python, `snake_case` for functions and modules, `PascalCase` for classes, and `UPPER_SNAKE_CASE` for constants. Match the browser code’s two-space indentation and `camelCase` names. Keep PLC GDS variable names aligned with the Python transport when changing the interface. Follow nearby formatting.

## Testing

With dependencies installed and `PYTHONPATH` set as above, run both standard-library `unittest` suites.

```powershell
python -m unittest discover -s python/tests -v
python -m unittest discover -s customer-upgrade/tests -v
```

Name test files `test_*.py` and methods `test_*`. Use mocks for PLC and network behavior in unit tests. For analysis UI changes, verify import, chart interaction, and export in a browser.

## Commits and Pull Requests

Recent commits use short, action-led Chinese subjects that name the affected behavior, such as `新增数据刷新间隔设置，修复 CAN 数据轮询过频`. In pull requests, summarize the change, link related issues when available, and record test results. Include screenshots for UI changes and the PLC model and runtime version for hardware validation.
