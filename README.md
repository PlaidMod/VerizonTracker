# Verizon Bill Updater

Opens My Verizon in a browser (you sign in yourself), downloads your monthly bill PDF, parses
every line's charges, and updates the `Monthly bill estimate` tab in your `.ods` spreadsheet
while leaving other tabs (like `New phone cost`) untouched.

All commands below are for **Windows Command Prompt (`cmd`)**.

## Prerequisites

- **Python 3.11+** (with the `py` launcher installed)
- **Google Chrome** or **Microsoft Edge** (Edge is pre-installed on Windows)
- **LibreOffice Calc** (to open `.ods` files)

## Setup (Windows `cmd`)

```cmd
cd /d C:\path\to\verizon-tracker
py -m venv .venv
.venv\Scripts\pip install -e .
```

If neither Chrome nor Edge is installed, run this once:

```cmd
.venv\Scripts\playwright install chromium
```

## Configure your lines

Copy `line_map.example.json` to:

```cmd
mkdir "%LOCALAPPDATA%\verizon-tracker"
copy line_map.example.json "%LOCALAPPDATA%\verizon-tracker\line_map.json"
```

Edit `%LOCALAPPDATA%\verizon-tracker\line_map.json` with your real phone numbers, labels,
person groupings, colors, constant payback amounts, and `"shared": true` / `false` flags.
Lines with `"shared": false` are excluded from the payback and military discount split.

You can also keep the file anywhere else and pass `--map "C:\path\to\line_map.json"`.

## Run manually (Windows `cmd`)

1. Sign in once (a browser window opens; enter your password and 2FA code yourself):

   ```cmd
   .venv\Scripts\verizon-tracker login
   ```

2. Close your `.ods` file in LibreOffice, then fetch the latest bill PDF and update it:

   ```cmd
   .venv\Scripts\verizon-tracker fetch -o "C:\path\to\Verizon_PlanCost0.ods"
   ```

   Optional flags:
   - `--statements-dir "C:\path\to\verizon_statements"` — where downloaded PDFs are saved (default: `%USERPROFILE%\Documents\verizon_statements`)
   - `--map "C:\path\to\line_map.json"` — custom line mapping file

3. Or parse a PDF you already downloaded:

   ```cmd
   .venv\Scripts\verizon-tracker parse "C:\path\to\MyBill_12.08.2026.pdf" -o "C:\path\to\Verizon_PlanCost0.ods"
   ```

## Schedule it to run every month (Windows `cmd`)

Use Windows Task Scheduler via `schtasks`. Replace:
- `15` with whatever day of the month you want (`1` to `28` runs every month; days `29`–`31` skip shorter months)
- `09:00` with your preferred 24-hour time
- `C:\path\to\...` with your real full paths

```cmd
schtasks /Create /F /SC MONTHLY /D 15 /ST 09:00 /TN "VerizonTracker" /TR "\"C:\path\to\verizon-tracker\.venv\Scripts\verizon-tracker.exe\" fetch -o \"C:\path\to\Verizon_PlanCost0.ods\""
```

Helpful Task Scheduler commands:

```cmd
REM Check the scheduled task
schtasks /Query /TN "VerizonTracker" /V /FO LIST

REM Test-run the scheduled task right now
schtasks /Run /TN "VerizonTracker"

REM Change the day or time (just re-run /Create with /F and the new /D or /ST)
schtasks /Create /F /SC MONTHLY /D 20 /ST 10:30 /TN "VerizonTracker" /TR "\"C:\path\to\verizon-tracker\.venv\Scripts\verizon-tracker.exe\" fetch -o \"C:\path\to\Verizon_PlanCost0.ods\""

REM Remove the scheduled task
schtasks /Delete /TN "VerizonTracker" /F
```

### Notes for scheduled runs

- Your PC needs to be turned on and signed in to Windows at the scheduled time (a visible browser window opens).
- Make sure `Verizon_PlanCost0.ods` is closed in LibreOffice before it runs.
- If Verizon asks you to sign in again, run `.venv\Scripts\verizon-tracker login` in `cmd`.
- The tool never stores your password and never tries to bypass CAPTCHAs or verification prompts.
- On Windows, the spreadsheet font automatically falls back from `Helvetica Neue` to `Arial`.
- If your `Documents` folder is synced by OneDrive, pass the full path with `-o` explicitly.

## Tests

```cmd
.venv\Scripts\pip install -e ".[dev]"
.venv\Scripts\pytest
```
