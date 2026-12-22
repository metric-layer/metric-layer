# ml on Windows

ml runs natively on Windows 10 (version 1809 or later) and Windows 11. Every command works as on a
Mac: the page, MCP over stdio and over HTTP, ingestion, jobs, the local scheduler and the Snowflake
extra. WSL keeps working as Linux, so the Linux instructions apply there.

## Install

In PowerShell (Windows PowerShell 5.1 or PowerShell 7):

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://metric-layer.github.io/install.ps1 | iex"
```

The installer gets [uv](https://docs.astral.sh/uv/) if you don't have it, then installs ml with
the Python it needs (uv downloads one when you have none). Run the same line again to upgrade.
Then open a new terminal, and:

```powershell
ml setup my-project
cd my-project
ml build
ml dev        # http://localhost:4000
```

The installer reads these variables, all optional:

| Variable | Default | Meaning |
|---|---|---|
| `ML_VERSION` | the release the script came from | A tag, a branch or a commit. |
| `ML_FROM` | `pypi` | `git` installs from GitHub instead of PyPI. If the version isn't on PyPI yet, the installer uses GitHub by itself. |
| `ML_EXTRAS` | none | `snowflake` for Snowflake targets. |
| `ML_PYTHON` | `3.12`; on Windows on Arm, the x64 Python | The Python uv uses. |
| `ML_SOURCE` | none | A folder with ml's source, to install a branch you checked out. |
| `ML_NO_MODIFY_PATH` | unset | Set it to keep the uv installer from changing your PATH. |

For example, `$env:ML_EXTRAS = 'snowflake'` before the line above.

If PowerShell says `ml` isn't recognized, the folder uv installs commands into isn't on your PATH
yet: run `uv tool update-shell` and open a new terminal.

To remove ml: `uv tool uninstall metric-layer`.

## What runs where

| | |
|---|---|
| Windows 11, Windows 10 1809 or later, x64 | Native. Tested on every change with Python 3.11 and 3.14. |
| Windows 11 on Arm | Through the x64 Python, which Windows runs by emulation. dbt has no Arm64 build of its new parser yet, so a native Arm64 Python can't install dbt; the installer picks the x64 Python by itself. |
| Python | 3.11 to 3.14. |
| Git | [Git for Windows](https://git-scm.com/download/win), for `ml setup --git`, `ml sync` and dbt packages. |

Installing ml downloads dbt's parser (about 140 MB) from github.com, so the first install needs to
reach github.com as well as PyPI.

## Things you may meet

### `ml` is Microsoft's assembler

In a Visual Studio developer prompt, `ml` runs MASM, Microsoft's assembler. ml is also installed
under its long name, so use that there:

```powershell
metric-layer --version     # ml 0.2.0
ml --version               # MASM prints "Microsoft (R) Macro Assembler ...": that isn't ml
```

### A project inside OneDrive, or an antivirus scan

ml replaces its files in one step while `ml dev` keeps reading them. OneDrive and antivirus
programs open files while they sync or scan them, which can block that. ml tries again for about
3 seconds, then names the file and stops, changing nothing:

```
Windows wouldn't replace data/warehouse.duckdb: another program has it open (often antivirus or a sync tool like OneDrive). Close it, or keep the project outside OneDrive, and run the command again.
```

The surest fix is a project folder outside OneDrive, such as `C:\dev\my-project`.

### Long paths

Windows limits paths to 260 characters unless long paths are turned on, and dbt packages nest
deep. When a path is too long, ml says:

```
Windows refused a path longer than 260 characters: C:/Users/ada/.../dbt_packages/.../file.sql. Turn on long paths (docs/windows.md shows how) or keep the project in a short folder such as C:\dev\, and run the command again.
```

Turn long paths on once, in PowerShell run as administrator, then open a new terminal:

```powershell
New-ItemProperty -Path 'HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem' -Name LongPathsEnabled -Value 1 -PropertyType DWORD -Force
git config --global core.longpaths true
```

Or keep projects in a short folder such as `C:\dev\`.

### Saving query results

PowerShell's `>` re-encodes what it redirects, so `ml query ... --format csv > out.csv` can garble
accents. Let ml write the file in UTF-8:

```powershell
ml query gross_adds --by brand__name --last 30 --format csv --output out.csv
```

### Stopping ml

Ctrl+C stops `ml dev`, `ml schedule` and a running job, as on a Mac. Ctrl+Break does too.

### The firewall

`ml dev` listens on 127.0.0.1 only, so Windows shows no firewall prompt and nothing outside your
computer can reach it.

### Claude Desktop

Claude Desktop reads `%APPDATA%\Claude\claude_desktop_config.json` on Windows. The MCP page in
`ml dev` shows what to add, with the Windows paths.

### Scheduling without `ml dev`

Task Scheduler can run due jobs every 15 minutes. In PowerShell opened as administrator, register
the task so it runs whether you're signed in or not. Then it runs without a window, and Windows
stores no password for it:

```powershell
$ml = (Get-Command ml).Source
$action = New-ScheduledTaskAction -Execute $ml -Argument 'schedule --once --project "C:\dev\my-project"'
$every15 = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 15)
$you = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType S4U
Register-ScheduledTask -TaskName 'ml schedule' -Action $action -Trigger $every15 -Principal $you
```

The task runs as you, so it reads the project and reaches the internet (Snowflake, APIs) as you
do, but not network drives: Windows gives a task without a stored password local access only. Its
**Last Run Result** in Task Scheduler is ml's exit code: 0 when every run passed or nothing was
due, 1 when one didn't.

A task that runs only while you're signed in, which is what `schtasks /Create` makes without
`/RU`, runs your jobs too, but it opens a console window, in Windows Terminal on most computers,
for the whole of every run.

### Time zones

ml's own results never depend on the computer's zone: dbt gets `ml_today()`, and every query uses
the project's `timezone` from `ml.yml`. On Windows ml never passes a `TZ` variable to the programs
it starts, because Windows reads `TZ` in its own format and misreads names like `Europe/London`.
So project code that calls Python's `date.today()` sees this computer's zone; use `ml_today()` in
dbt models instead, which is the same day on every computer.
