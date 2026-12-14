# Running processes (processes.db)

Written by `Artifacts_Collectors/Process_Claw.py` during a live parse. A
process list exists only on a running system, so offline and image cases have
no `processes.db`. Columns: `Global_schema_database_Reference.md`, section
`processes.db`.

## What the four tables are

- `process_snapshots`: one row per snapshot. When it was taken (`taken_at`,
  `finished_at`), why (`trigger`, `trigger_ref`), when the system booted
  (`boot_time`, the System process's start), the Windows build, and how many
  processes, modules and connections it saw. `not_read_count` is how many
  processes refused at least one field. Its own `not_read` says what the
  snapshot as a whole could not read: `connections:<reason>` when a TCP or UDP
  table could not be read (the other tables' rows are kept, and
  `connection_count` is then empty - unknown, not zero), `connections:exited`
  when a pid was found reused and its connections were left out. Empty means
  the snapshot is complete.
- `processes`: one row per process. A process is identified by `pid` and
  `process_create_time` together: Windows reuses pids, never a pid with the
  same start time. A process alive across several snapshots is one row.
- `process_modules`: the images (EXE, DLL) mapped into each process, with their
  base address and size. `mapped_as`:
  - `image`: the file Windows names is there;
  - `image_no_file`: Windows says the mapped file is no longer on disk - a
    program deleted after it started, or a module loaded from somewhere that
    is gone, is worth a look;
  - `image_unnamed`: Windows would not name the mapping (no path); this says
    nothing about the file.
- `process_connections`: the TCP and UDP endpoints each process owned, with the
  TCP state and when the endpoint was opened. Join to `processes` on `pid` and
  `process_create_time`.

## Reading a row

- `ppid` is the parent's pid when the process started. `parent_create_time` is
  the start time of the process holding that pid at the snapshot, filled only
  when it started no later than the child; empty when the parent has exited or
  its pid now belongs to a newer process. Join on `ppid` and
  `parent_create_time`, never on `ppid` alone: pids are reused.
- `command_line_state`:
  - `redacted` (the default): known secret patterns are replaced by
    `[redacted]`: password and token flags (including PsExec `-p`, plink
    `-pw`, mysql and 7-Zip `-p`, schtasks `/rp`, cmdkey `/pass:`, OpenSSL
    `pass:` and `-k`, curl `-u` / `--user` `user:password` (a quoted
    `"user:password"` goes whole), sqlcmd, osql and bcp `-P` or `/P` (also
    attached), PsExec `/p`, sshpass `-p` (also attached), `docker login -p`,
    winrs `-p:`, FreeRDP `/p:`, mimikatz `/ntlm:`, impacket `-hashes LM:NT`;
    a flag may start with an en or em dash, and its value may follow a TAB),
    `ConvertTo-SecureString` text, `NetworkCredential` passwords,
    connection-string secrets, URL credentials and an Azure SAS `sig=`,
    `Bearer`/`Basic` credentials, JWTs and known token prefixes (GitHub,
    GitLab, Slack), PEM blocks, long hex and base64 runs. An encoded
    PowerShell command keeps its length and SHA-256
    (`[redacted base64 length N sha256 ...]`) so two runs of the same script
    still match. An ordinary command line comes back byte-identical: a
    switch is never taken for a value, and a tool's rule (PsExec `-p`,
    sqlcmd `-P`, ...) applies only after that tool's own image and only up
    to the next `&`, `|` or `;`. A flag inside a quoted schtasks `/tr`
    action belongs to the task's command and stays. A fixed enum or boolean
    value (`key=clear`, `StrictHostKeyChecking=no`, true/false, on/off ...)
    is evidence and stays.
    **Not caught:** positional passwords - a password given as a plain
    argument with no flag before it, such as `net use \\srv\c$ /user:u
    <password>` or `net user bob <password> /add`; a known tool renamed or
    run by its 8.3 short name (`PSEXEC~1.EXE`); and a password that starts
    with `-` or `(`, which reads as a switch. Nothing in the line tells
    such a value apart from any other argument, so `redacted` does not promise
    that every password goes. Use `off` where that matters.
  - `full`: as Windows holds it.
  - `off`: not read at all (the setting `processes_command_lines`, Settings ->
    Parsing -> Processes).
  - `none`: the process has no command line at all: Windows answers not
    found AND the process has no PEB (System, and the minimal processes
    Registry and Memory Compression). Nothing was refused. A process with a
    PEB that answers not found says `not_read:not_found` instead.
  - `not_read:<reason>`: Windows refused it (see below).
- `integrity_level` (`low`, `medium`, `high`, `system` ...), `elevated` (1 =
  an elevated token), `user_name` and `logon_session_id` come from the process
  token.
- `protection` is `none`, or `PPL`/`PP` with the signer (`PPL Lsa` is lsass
  running as a protected process, `PP WinSystem` the System process).
- `services` names the Windows services the process hosts (svchost groups).

## not_read: what was refused

`not_read` lists each field Windows would not give, as `field:reason`, joined
by `;`. Reasons include:

- `access_denied`: Windows refused (run as Administrator to read other users'
  and system processes);
- `protected`: a protected (PP/PPL) process; its modules are not asked for;
- `isolated`: a secure (VBS) process such as Secure System, LsaIso or NgcIso;
  its command line and modules are out of the normal kernel's reach and are
  not asked for. Only its `command_line`, `modules` and `image_path` items say
  `isolated` (a protected secure process, such as Secure System, says
  `modules:protected`); every other item keeps its real reason, such as
  `token:access_denied`;
- `exited`: the process ended during the snapshot, or its pid was given to a
  new process between the list and the read (the creation times differ).
  Nothing more is read for it - what the pid reaches is another process - and
  the row keeps the identity the list gave;
- `partial`: `modules:partial`, the address-space walk stopped part-way; the
  images found before that are kept;
- `not_found`, `partial_copy` and others as Windows gives them.

Crow-Eye records a refusal and moves on; it never retries with more rights,
and it never reads process memory.

## Values at first sight

`thread_count`, `handle_count`, `working_set_bytes` and `private_bytes` change
all the time. They are kept as seen by the snapshot that first recorded the
process, and are not part of what makes a row new: a later snapshot does not
add a row because a process's memory grew.

## Timeline

`process_create_time` is plotted as "Process started" (executed) and
`connection_create_time` as "Connection opened". The snapshot's own times are
when Crow-Eye looked, not activity.
