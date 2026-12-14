# SRUM Artifact Knowledge

## Forensic Significance
System Resource Usage Monitor (SRUM) tracks application resource usage in Windows 8+.
It provides evidence of:
- Application execution, with CPU, disk and network cost per hour
- Network usage by application, and which wireless profile carried it
- How an application was used, not only that it ran: focus time, keyboard and mouse input
- Energy consumption and battery state transitions
- User context for every one of the above

SRUM aggregates into roughly hourly windows and typically retains 30-60 days, so it answers
"was this running, and was someone using it" over a longer period than Prefetch.

## Crow-eye Parsing Logic
**Parser Source**: [Artifacts_Collectors/SRUM_Claw.py](https://github.com/crow-eye/crow-eye/blob/main/Artifacts_Collectors/SRUM_Claw.py)
**Offline Parser**: [Artifacts_Collectors/offline_parsers/offline_SRUM_Claw.py](https://github.com/crow-eye/crow-eye/blob/main/Artifacts_Collectors/offline_parsers/offline_SRUM_Claw.py)

Both read `SRUDB.dat` (an ESE database) and resolve the numeric `AppId` and `UserId` on every row
through `SruDbIdMapTable`.

Crow-Eye collects the ESE checkpoint set - `SRU.chk` (checkpoint), `SRUDB.jfm` (flush map) and the
`SRU*.log` transaction logs - alongside `SRUDB.dat`. A database that was not cleanly shut down is
**soft-recovered** by replaying those logs (`esentutl /r`) before any `esentutl /p` repair, because
replay restores committed rows where repair can discard damaged pages. `srum_metadata.db_state`
records which happened (`clean` / `recovered` / `repaired`), and `jfm_collected` /
`log_files_collected` record what was collected.

## Database Schema
Database: `srum_data.db`. There is no single `srum_data` table - each SRUM provider becomes its own
table:

| Table | Holds |
|---|---|
| `srum_application_usage` | CPU cycle counts, face time (100 ns, summed over processes), context switches, bytes read and written, per app per hour |
| `srum_network_data_usage` | Bytes sent and received, per app, per interface; plus `wake_count`, `l2_profile_flags` |
| `srum_network_connectivity` | Interface connection windows: `connected_time`, `connect_start_time` |
| `srum_energy_usage` | Battery charge level, state transitions, `event_timestamp`; plus battery health: `designed_capacity`, `full_charged_capacity` (the two together are battery wear), `battery_count`, `configuration_hash`, `battery_charge_limited` |
| `srum_app_timeline` | Focus, keyboard and mouse seconds, duration, `hosted_services`, the build that ran (`pe_link_time`, `pe_checksum`); plus the full native `*_timeline` and `*_breakdown` packed counters (`cpu_timeline`, `disk_timeline`, `network_timeline`, `cycles_breakdown`, `mbb_*`, etc.) |
| `srum_metadata` | One row per parse: `parsed_at`, source path, record counts, and the recovery record (`jfm_collected`, `log_files_collected`, `db_state`, `recovery_notes`) |

Crow-Eye captures **every native column** each provider table defines (not a fixed subset), so nothing
SRUM records is dropped; live and offline emit the identical column set. All metrics are stored as raw
integers - format in the display/query layer, never in the column. `db_state` is `clean` when the ESE
header reads *Clean Shutdown / Log Required 0-0* (everything was already flushed to SRUDB.dat, nothing
left in the logs), or `recovered`/`repaired` when a dirty database's logs had to be replayed; the exact
state is quoted in `recovery_notes`.

## Timestamp Interpretation
`timestamp` is the **event time** - the SRUM aggregation window, taken from the provider's own
`TimeStamp` column. Use it for timeline analysis.

`parsed_at`, in `srum_metadata` only, is when Crow-Eye read the database. It is bookkeeping and
never evidence.

`event_timestamp`, `connect_start_time` and `end_time` are Int64 FILETIME columns, distinct from
`timestamp`, giving the moment inside the window that the row is really about.

## Identifying a shared host process
Two identity forms appear, and which one is used decides how svchost.exe is told apart:

- The resource and network tables store a **device path** with the service appended:
  `\Device\HarddiskVolume3\Windows\System32\svchost.exe [DcomLaunch]`. Query `app_path`, not
  `app_name` - `app_name` is only the basename and is `svchost.exe` for every one of them.
- `srum_app_timeline` uses the `!!svchost.exe!2054/02/06:15:19:25!1642e![netsvcs] [Winmgmt]` form.
  Crow-Eye splits it: the executable into `app_name`, the service list into `hosted_services`.
  `app_path` is empty on those rows because that form names no path.
- `srum_app_timeline` also uses the modern Store / packaged form
  `PackageFamily!PRAID!SomeApp.exe!2026/07/28:21:01:46!e276f`. Crow-Eye takes the `.exe` token as
  `app_name` and the package family name as `app_path`. (An earlier build ran `os.path.basename` over
  this and, because the launch timestamp contains `/`, returned a timestamp fragment like
  `28:21:01:46!e276f` as the app name; that is fixed - `app_name` is now the real executable.)
- Both `!` forms carry the **build** that ran, after the executable: the
  `YYYY/MM/DD:HH:MM:SS` token is the PE header's link time (TimeDateStamp, UTC) and the hex token is
  the PE header's CheckSum - not a launch time and not the file size. Crow-Eye stores them as
  `pe_link_time` and `pe_checksum` (`0x0001642E`). They tell builds of one name apart where
  `app_path` is empty: `python.exe` from a venv, from the Store and from python.org have different
  link times. Windows' own binaries are linked reproducibly, so their link time is a hash that reads
  as a year like 2054 or 1978 - a build identifier, never a date the program was built or run. A
  checksum of `0x00000000` means the linker wrote none (common for Python and Rust builds), not a
  failed decode; a link time of `1970-01-01 00:00:00` likewise means the linker wrote 0. The `.exe` token taken as `app_name` is the one the link time follows, so a PRAID
  ending in `.Exe` (`Py.Manager.Exe`) is never mistaken for the program.

## Sparse columns are sparse for a reason
In `srum_app_timeline`, `in_focus_s`, `keyboard_input_s` and `mouse_input_s` are set on only a small
share of rows. A service accrues CPU cycles for hours and never sees a keystroke. A NULL there means
no such activity in that window, not a failed decode - so a non-NULL keyboard or mouse value is
strong evidence a person was present.

## What the time columns mean
The three "time" measures SRUM keeps are not the same kind of thing, and only one of them is time in front:

- `foreground_cycle_time` and `background_cycle_time` (`srum_application_usage`) are **CPU cycle counts**, never a
  time. Show them as counts ("1,234,567 cycles"); never convert them to seconds or minutes. A build before the fix
  stored a unit string ("1.02 hrs"); such a value says only that the count was non-zero.
- `face_time` (`srum_application_usage`) is in **100-nanosecond units** (divide by 10,000,000 for seconds), and it
  is **summed over every process of the program** in that hour: a multi-process browser routinely records more
  than 3,600 s in one hourly record. It is therefore never a duration, never "time in front" and never "active
  use". Report it only as a labelled raw sum ("face time, summed over processes"), and never rank or chart
  programs by it.
- `in_focus_s`, `keyboard_input_s` and `mouse_input_s` (`srum_app_timeline`) are the **only** source of time in
  front and of active use. Active use is keyboard + mouse at least 10% of the focus time; below that the window
  was left open in front, idle. A program can have a foreground row (its focus) and a background row (its input)
  for one stretch; read them together.

A `srum_application_usage` record stamped T covers about the hour before it, [T - 1 h, T]; match it to the App
Timeline windows of that hour, never to the window that starts at T.

## SQL Query Templates
- **Network usage by application:**
  ```sql
  SELECT app_name, app_path, bytes_sent, bytes_received, timestamp
  FROM srum_network_data_usage
  ORDER BY timestamp DESC LIMIT 20;
  ```
- **Application execution timeline:**
  ```sql
  SELECT app_name, app_path, user_name, timestamp
  FROM srum_application_usage
  ORDER BY timestamp DESC LIMIT 20;
  ```
- **Evidence a person was at the keyboard:**
  ```sql
  SELECT timestamp, app_name, in_focus_s, keyboard_input_s, mouse_input_s, user_name
  FROM srum_app_timeline
  WHERE keyboard_input_s > 0 OR mouse_input_s > 0
  ORDER BY timestamp DESC LIMIT 20;
  ```
- **Telling one svchost.exe apart from another:**
  ```sql
  SELECT timestamp, hosted_services, in_focus_s, duration_ms
  FROM srum_app_timeline
  WHERE app_name = 'svchost.exe' AND hosted_services != ''
  ORDER BY timestamp DESC LIMIT 20;
  ```
- **Which builds of one program ran, and when each was first and last seen:**
  ```sql
  SELECT pe_link_time, pe_checksum, MIN(timestamp) AS first_seen, MAX(timestamp) AS last_seen,
         COUNT(*) AS rows
  FROM srum_app_timeline
  WHERE app_name = 'python.exe'
  GROUP BY pe_link_time, pe_checksum ORDER BY first_seen;
  ```

## Who was driving: the input record (tested 2026-11-03)

`srum_app_timeline` holds, per program and account, the seconds of focus (`in_focus_s`), keyboard
(`keyboard_input_s`) and mouse (`mouse_input_s`) input in a stretch of about an hour, and a finer
record of the last minutes of that stretch.

**Input sent by software counts as keyboard input.** On a test machine a script typed by SendInput
for 3 x 30 s into its own window. SRUM recorded 84 s of keyboard input for it, the same way it
recorded 107 s for a person typing in Notepad. Remote control (RDP, AnyDesk) delivers input the same
way. So input in SRUM means that input reached the program, not that a hand was on the keyboard. Say
"received keyboard input", never "the person typed", unless other evidence (sign-in type, the
program's parent, no automation tools) supports it. **No input at all is the strong fact:** nothing
typed or clicked in that program at that time.

**The 4-second record.** These parts were decoded and checked against the scripted run; the decoded
times fell within about 8 s of the real ones:
- `timeline_end` is Unix time counted in 4096 ms units.
- Each `*_timeline` column (`user_input_timeline`, `keyboard_input_timeline`, `in_focus_timeline`) is
  a bitmap of up to 64 slots of 4096 ms. Bit 0 is the slot ending at `timeline_end`, and bit i ends
  i slots earlier.
- Together they cover the last ~4.4 minutes of the stretch at ~4-second resolution.

**What Crow-Eye does with it.** User Behavior's "Used the keyboard or mouse" activity lists the
programs that received input in each stretch: input reached the program, which is not proof that a
hand was on the keyboard (input sent by software counts the same). Where the case's User Behavior
gives a verdict on an activity, it comes with the facts behind it (`driven_by_basis` in
`query_user_behavior`). Quote those facts.
