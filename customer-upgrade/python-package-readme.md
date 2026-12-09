# PLC BCMU Upgrader for Python

Use an organization-approved Python 3.12 for Windows x64, with pip available. Python must be available through `py` or `python`.

1. Extract the entire ZIP.
2. Double-click `Start-PLC-Upgrader.cmd`.

On the first launch, the starter installs missing SSH dependencies from the wheels in the ZIP into the extracted folder. No package downloads are needed. Subsequent launches reuse the dependencies.

Open the local URL shown in the terminal if your browser does not open automatically. Keep the terminal open during upgrades. The computer running the app must be able to reach the PLC over SSH.

To check startup without opening a browser or connecting to a PLC, run `Start-PLC-Upgrader.cmd --startup-check` from a terminal. The startup log is stored in `%LOCALAPPDATA%\PLC-CAN-Upgrader\startup.log` on Windows.
