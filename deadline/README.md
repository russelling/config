# Buffalo Farm

A simple view of the Deadline farm for artists, as a lighter alternative to Deadline Monitor.

**To open it:** double-click `Buffalo Farm.bat`. A window opens showing your jobs.

- Jobs are grouped by shot. Each row shows a progress bar, an error count and when the job was submitted.
- Switch between **My jobs** and **Everyone**. Filter by status, or search by shot, name or user.
- Click a job to see its tasks, which worker each ran on, how long it took and peak RAM.
- **Retry failed**, **Suspend / Resume**, **Re-render all** and per-task requeue
  work on your own jobs only. Other people's jobs are view-only.
- **Errors** and per-task **log** read the job reports from the farm.
- **Priority**: set it on your own jobs (artists up to 75, wranglers up to 100).
  The window shows where the job is in line for its group's workers.
- **Open output** opens the render folder in Explorer.

Nothing to install, and nothing changes on the farm. It uses the Deadline client
that is already on your machine: every read and every action is a
`deadlinecommand` call, made as you. It runs on the Python that ships with
Deadline and opens in Edge without tabs or an address bar.

## Files

| File | What it is |
|---|---|
| `Buffalo Farm.bat` | Launcher (Windows) |
| `buffalo_farm/server.py` | Local-only web server (127.0.0.1, per-run token); quits when the window closes |
| `buffalo_farm/farm.py` | All `deadlinecommand` calls and the status mapping |
| `buffalo_farm/report_dump.py` | Runs inside `deadlinecommand -ExecuteScriptNoGui` to read report text |
| `buffalo_farm/index.html` | The window |
| `probe_deadlinecommand.ps1`, `run_probe.bat` | Read-only probe used to build this; rerun after a Deadline upgrade |

## Options (environment variables)

- `BUF_FARM_ANY_JOB=1`: allow actions on anyone's job and priority up to 100 (wranglers).
- `BUF_FARM_ARTIST_MAX_PRIORITY`: highest priority an artist may set (default 75).
- `BUF_FARM_DEADLINECOMMAND`: point at a specific `deadlinecommand`.
- `BUF_FARM_NO_BROWSER=1`: print the URL instead of opening a window.

## Troubleshooting

The log is at `%LOCALAPPDATA%\BuffaloFarm\buffalo_farm.log`. Every action is
recorded there with the job and the user.
