# Crow-Eye Release Notes

---

## Version 0.15.2

---

### Overview

Version 0.15.2 does four things:

- **Tells a computer's day.** User Behavior opens on a new Workday and can replay the day, with each activity on an **AI agent** lane or an **Other** lane. Times can also be shown in the evidence machine's own zone or in yours, and activities read from a user's hive name that account.
- **Finds what is new and where it came from.** The Correlation Engine marks every program first seen on the machine, follows a program from arrival to auto-start to network use, and lists each alert in a **Signals** tab with its origin. A **Files and programs** search shows every program that read or changed a file, on a map of its own.
- **Reads the evidence on its own terms.** Registry hives are read by Crow-Eye's own hive reader. E01 chunks are checked as they are read, and with several partitions ticked each keeps its own MFT, owners and journal. The MFT names each file's owner from $Secure. ShellBags, browser history and the AI agents' memory and automations gain new detail.
- **Leaves the evidence as it found it.** Live reads hold each file's last-access time without writing to the file. A copy is either whole or absent. Recorded errors carry Windows' own words and no paths, and the chain of custody notes each file whose time could not be held.

**Groundwork for 0.16.0.** A live parse can also take a snapshot of the running processes ("Running processes" in the parse checklist) into a **Processes** tab, with command lines redacted by default (**Settings → Parsing → Processes**). It is the base of the next release's live-system work.

### What changed since 0.15.1

**New**
- **User Behavior:** the Workday, Replay the day, the **AI agent activity** and **Time in front** tabs, time in a call, the Actions filter, kinds of work as a list you edit, and a program's age when it is first seen.
- **Correlation Engine:** first seen on this machine, the **Signals** tab with each program's Origin, the **Files and programs** search and its map, four new default Wings (40 → 44), and **Resume** after a Stop.
- **AI Agents:** two new tables, **Memory** and **Automations** (5 → 7).
- **Registry:** Crow-Eye's own hive reader, OneDrive's signed-in accounts, and the handler of COM-handler scheduled tasks.
- **Disk images:** each E01 chunk is checked against its checksum as it is read, and a Prefetch file is recovered past its valid data length.
- **Chain of custody:** a note for each file whose last-access time Windows would not hold.
- **MFT:** a File Owners table from NTFS's $Secure, and the journal's id, version and record length on MFT–USN rows.
- **ShellBags:** explored or only traversed, View Configured, archives browsed as folders, StreamMRU, and an empty RecentDocs that explains itself.
- **Browser:** history read first, and who navigated (Visit Source and transitions).
- **Timeline:** sleep, hibernation and Modern Standby as bands, and a ShellBag's folder-view time.
- **Eye:** one writer and a case lock for the Narrative Map, and every Prefetch run as an event in timeline answers.
- **Settings:** File links - Prefetch run reach, and software drawing for the Timeline and dashboards.
- **Groundwork for 0.16.0:** a live process snapshot, described above.

**Changed**
- **User Behavior:**
  - 0.15.1's "driven by" kinds are grouped into two lanes, AI agent and Other.
  - Times can also be shown in the machine's own zone or yours, and on an AM/PM clock.
  - Activities read from a user's hive name that account.
  - A quick sign-out and sign-in is one session.
  - Icons sit on action-group tiles.
  - Bookmarks, Open/Save windows, the Partition log and camera or microphone use join the story.
  - SRUM's time in front is read in its own units.
  - A reopened window goes to the newest day.
- **Correlation Engine:** the run bar's shares follow the data each Wing reads, a stopped Wing is listed as paused, a failed Wing never replaces earlier results, and past runs show in local time.
- **Timeline and Database Search:** every kept Prefetch run, not only the last, is placed on its own day.
- **Registry:** Amcache's latest believable date comes from the hive, and machine-wide app permissions are labelled as such.
- **Disk images:** each partition keeps its own $MFT, $Secure and journal, App Acquisition takes an image's hives with their transaction logs, and records are counted per file.
- **Evidence handling:**
  - One helper holds each file's last-access time without writing to it.
  - A copy is whole or absent.
  - Recorded errors carry no paths.
  - A full disk stops every route.
  - Viewing a case opens the evidence databases read-only.
- **MFT and the File Browser:** names carry their record's sequence number, and a fragmented data stream is one row. The File Browser lists junctions, orphaned names and folders Windows will not list, with a wildcard search and each artifact's status.
- **Browser:** Opera's own folder layout is read, upgrade Snapshots are read as snapshots, and stored records keep their raw key, whole cache key and partition.
- **AI Agents:** the new tables name the kind of a secret and never keep its value, and the dashboard keeps its answer with the case.
- **Eye:** each Narrative Map change ends saved, pending or refused, a corrupt map is kept and flagged, and the investigator's verdict is never overwritten. The Eye mark is sharp at its true size.
- **Alerts:** red is kept for real risk.
- **Settings:** settings, the case list and case configurations live in `%APPDATA%\CrowEye`, copied there from beside the program on first start.

**Fixed:** 24 problems, listed under **Bug Fixes** below.

**Faster:** an Identity Wing over millions of file-system records finishes in minutes, Eye's check of a local AI server that is not running takes under 3 s instead of 14 s, and the Timeline's MFT/USN lane builds its day map in the background. See **Performance** below.

### 0.15.2 at a Glance

| | **0.15.2** |
|---|---:|
| Default Wings | **44** (40 in 0.15.1) |
| AI Agents tables | **7**, with Memory and Automations (5 in 0.15.1) |
| Prefetch runs placed per file on the Timeline, in Database Search and in Eye | **every kept run** (up to 8) |
| Lanes in Replay the day and the Workday | **2**: AI agent and Other |
| User Behavior, first open of a case with 157,000 activities | **about 90 s** |
| User Behavior, reopened from the kept analysis | **3 s** |
| Evidence databases changed by viewing a case | **0** |

### Highlights

- **The Workday and Replay the day.** The day is told as a working day: the time at the keyboard and mouse, the time in each app, the web, the files, and what is worth a look. Replay the day plays every activity back on its lane, AI agent or Other.
- **First seen, and where it came from.** A program's age on the machine is read only from times that mean a birth. The Signals tab names the program, when it was first seen, where it came from (a download's host, the mark of the web, a mail attachment, an archive or an installer) and the steps behind each alert.
- **Files and programs.** Search a file and see every program that read or changed it, or search a program and see its files. Each result opens on a map: proven links are drawn solid and say their source, and links in time only are dashed and say "changed while it ran".
- **Crow-Eye's own registry hive reader.** Hives are memory-mapped and never read whole. A damaged cell marks only its own key or value, and every value reads as Windows reads it.
- **The evidence untouched.** Every live reader opens evidence through one helper that holds the file's last-access time before the first byte is read, so nothing is written back afterwards. Every copy is written under a hidden temporary name and takes its real name only when it is whole.

---

### User Behavior

**User Behavior**, with two new tabs: **AI agent activity** and **Time in front**. The full User Behavior analysis is in Crow-Eye Sentinel.

- **The Workday.** One page for a person's day: time at the keyboard and mouse, the first and last activity, time in each app, the web, the files, and what is worth a look. Copy it, save it as a PDF or print it.
- **Replay the day.** Play the day back, step through it, change speed and zoom. The story follows the playhead.
- **Two lanes: AI agent and Other.** Each activity sits on the **AI agent** lane or on **Other**. Antigravity, Kiro, Windsurf and the Copilot agent are now named as AI agents.
- **AI agent activity.** Each agent session's requests, commands, file changes and the programs it ran.
- **Time in front.** How long each program was the window in front, active or left open, from Windows' App Timeline. Games are included.
- **Time in a call.** Time in a meeting or messaging app with the microphone in use, shown beside the time in front.
- **Time zones.** Times can also be shown in the machine's own zone or in yours, on a 24-hour or AM/PM clock. The evidence stays in UTC.
- **The Actions filter.** Narrow the story and the replay to sign-ins, devices, browser, programs, files, network, AI agents or system activity.
- **More activities name their account**, such as Office documents, Explorer's usage counters and the pinned taskbar.
- **Sessions.** A quick sign-out and sign-in of the same account is one session with a pause.
- **More of the day.** Browser bookmarks and reading list, Open/Save windows, every USB drive in Windows' Partition log, and each program's last use of the camera, microphone or location.
- **Kinds of work** are a list you edit in the Rules view.

### Correlation Engine

**Correlation Engine**, with a new **Signals** tab beside Behaviour Results and a new **Files and programs** search in the Identity results.

- **First seen on this machine.** A program's or an auto-start's age is read only from times that mean a birth:
  - the MFT's $FILE_NAME creation and the USN create record;
  - the Prefetch file, and its first kept run when its run count shows no older run;
  - the service install and the task registration;
  - the first SRUM hour.

  A program created after the last system-clock record says its age cannot be measured from the clock.
- **Four new default Wings (44 in all):**
  - **New Program in a Folder Anyone Can Write (Signal)**;
  - **Run From a User Folder, Then Set to Start, Then Online (Signal):** one program, within seven days, arrives, runs from Downloads, Temp, AppData or the Desktop, is set to start on its own (a service, task, Run value or COM server), and then uses the network;
  - the same chain **with no arrival seen**, for a program copied in by hand;
  - **ShellBag Explored by AI Agent:** each folder an AI agent worked in, beside Windows' record that the folder's view was rendered and the person's own traces of it (RecentDocs, LNK).
- **A run you can follow.** Each Wing's share of the run bar is sized by the data it reads, so a long feather read moves the bar too.
- **Resume.** A stopped Wing is listed as paused. **Resume** runs only the Wings that had not finished and names the ones it skips. A Resume replaces the earlier partial results only when it finishes or gets further, so stopping again early loses nothing. The results list each Wing once, in run order, with the same total as a run that was never stopped.
- **A Wing that fails.** A Wing that fails inside the engine is marked **FAILED**, keeps the matches it saved, and never replaces an earlier run's results.
- **Past runs.** The list shows each run in this computer's own time with its zone, with the stored UTC in its tooltip. A run and its Resume are one row, and loading it gives the same matches as the Summary. **File → Load Results** opens the list without touching the Wings you have selected.
- **The Signals tab.** It sits beside Behaviour Results whenever the case holds signal alerts, with the columns **Severity, Title, Program, First seen, Origin, Steps**.
  - Each alert is kept across runs with its first and last time and its highest severity.
  - A row's evidence is the Behaviour Results rows it rests on.
  - Profile folders and account names in a path read `<user>`.
- **Where a new program came from.** The Origin column names a browser download's host, the mark of the web, a mail attachment, an archive extraction, an installer, or "unknown" when nothing records the arrival. A risky origin raises an alert's severity, and an origin never raises an alert on its own.
- **Files and programs.** Search a file to see every program that read or changed it, or a program to see its files.
  - Each result opens the **File and program map** in a window of its own. The subject sits at the centre, with a time strip and a start/end window.
  - A **proven** link is solid and says its source: "loaded when it ran (Prefetch)", "in its Jump List", "in its recent files", "trusted it", "its save dialog's folder".
  - A **nearby** link is dashed and says "changed while it ran". It is never counted as proof.
  - Clicking a box or a link lists its evidence rows. The Time-Window results open the same map at their own window.
- **Prefetch run reach.** Prefetch records only when a run started. With no time window chosen, a run counts as running for a set number of minutes after its start when a file change is called "changed while it ran" (**Settings → General Settings → File links - Prefetch run reach**, 10 minutes by default).

### Timeline

- **Every Prefetch run on its own day.** Every kept run of a .pf (up to eight), not only its last, appears on its day in the day view. The heat map counts each run once in its own hour, and the case begins at its earliest kept run.
- **Power states as bands.** Sleep, hibernation, Modern Standby, a Fast Startup shut-down and a shut-down each have their own band, from the moment the machine went down to the moment it came back.
- **When a folder was displayed.** A ShellBag's View Configured time is a "Folder view (ShellBag)" key time.

### AI Agents

- **Memory.** One row per version of every file an AI agent reads as instructions or keeps as memory:
  - CLAUDE.md, AGENTS.md and GEMINI.md;
  - Copilot, Cursor, Windsurf and Cline rules;
  - auto-memory and memory banks;
  - subagents, commands, skills and prompt files.

  Each version has its SHA-256 and headings, and saved earlier copies show how an instruction changed over time.
- **Automations.** Everything that runs without a person starting it: hooks, an agent's own scheduled tasks, MCP servers, plugins, CI workflows an agent wrote, and the Windows tasks, Run values and services that start an AI command-line tool. Each one carries the folder its program runs from.
- **Secrets stay out of the new tables.** Memory and Automations name the kind of secret a file holds (an AWS key, a GitHub token, a password) and never keep its value. MCP servers list environment variable names only.
- **The AI Agents dashboard** keeps its answer with the case and its window while the case is unchanged, so it reopens at once.

### Registry

- **Crow-Eye's own hive reader.**
  - Hives are memory-mapped and never read whole.
  - A damaged cell marks only its own key or value, and the rest of the hive reads exactly as written.
- **Values as Windows reads them.**
  - The default value is named as Windows names it.
  - Compressed names are Latin-1, and value types keep all 32 bits.
  - Short inline strings, REG_MULTI_SZ lists and fixed-width numbers read as Windows reads them.
  - A number whose data is not its width keeps its stored bytes.
  - Key and value lookups ignore case by Windows' own rules.
- **Everywhere a hive is read:** the registry parse, ShimCache, Amcache, SRUM's account names, the event logs' time zone, Parse Status, USB device times and App Acquisition's registry view.
- **Amcache dates from the evidence.** The latest believable date in an Amcache hive comes from the hive's own times, never from today's clock, so a hive gives the same rows on any day it is parsed.
- **OneDrive's accounts.** Each user's OneDrive accounts are listed in Application Artifacts, live and offline: the email, user name, tenant, folder, and whether it is a work or school account. No token or sign-in secret is read.
- **Scheduled tasks name their COM handler.** A task that runs a COM handler carries the handler's CLSID and the server it resolves to, live and offline.
- **Machine-wide app permissions.** Camera, microphone and location consent rows kept for the whole machine read "(machine-wide)" as their user, and an older case's empty user names are relabelled the same way with no value lost.

### Forensic Images

- **Checked as read.** Each E01 chunk is checked against its own checksum the first time it is read. A chunk that fails stops the read, naming the image, the chunk, its offset and its segment. A partition over a missing piece or segment is marked incomplete.
- **Every partition is its own volume.** With all partitions ticked, each volume keeps its own $MFT, file owners and USN journal, and the MFT–USN correlation pairs each journal with its own volume.
- **App Acquisition replays the image's hives.** From an image, SOFTWARE and each user's NTUSER.DAT are taken with their transaction logs, so the registry view shows changes the hive was still waiting to write.
- **Prefetch past its valid data length.** When a Prefetch file's valid data length stops short of its size and the copy does not parse, its own clusters up to its size are read and parsed.
  - The row is flagged `recovered_beyond_valid_length`.
  - The chain of custody records the file, its size, its valid data length and the SHA-256 of the recovered bytes.
  - The collected copy stays exactly as the volume gives it.
- **Records counted per file.** Parse Status and the parse results agree on the rows each parser wrote.

### Collection and Chain of Custody

- **Last-access times held.** Every live reader opens evidence through one shared helper, which holds the file's last-access time before the first byte is read, so no time is written back afterwards. This covers:
  - Prefetch, LNK and Jump Lists, Recycle Bin $I and $R files;
  - every browser store and cache;
  - unloaded user hives and the SetupAPI log;
  - Crow-Claw's copies and the custody hashes.
- **Every refusal is on record.** Where Windows refuses to hold a file's time, the run's custody record notes that file. On a write-protected or write-blocked medium, the record holds one note for the volume, saying its access times cannot change.
- **A copy is whole or absent.** Each copy is written under a hidden temporary name beside its destination and renamed only when whole.
  - A copy that fails part-way leaves nothing behind, and an earlier copy is never left half-written.
  - At the start of a collection, Crow-Claw clears leftover temporary copies from its own output folder only.
  - A collected file whose name merely looks temporary (`movie.mkv.~partial`) is kept as evidence, and a hard-linked file is never touched.
- **Errors in Windows' words.** A recorded error gives the exception's class, Windows' own words and its error number, after "Failed to collect &lt;source&gt;:". Neither the examiner's paths nor account names appear in errors, statistics, reports or custody.
- **A full disk stops the run on every route.** The shadow-copy and raw routes also record DISK FULL and attempt no further file.
- **Viewing leaves the evidence databases unchanged.** The Timeline, dashboards, Database Search and Eye open the parsed evidence databases read-only and unchanged.

### MFT and the File Browser

- **File owners from $Secure.** The MFT parse reads NTFS's $Secure, and a File Owners table names each file's owner, online or from a collected case. Crow-Claw collects $Secure's $SDS stream beside every $MFT.
- **Each name knows its record's generation.** Every $FILE_NAME row carries the sequence number of the record that held it, and a fragmented file's data stream is one row with its true size.
- **MFT–USN rows keep their journal record.** Each joined row carries the journal's id, the record's version and its length.
- **The File Browser shows every folder:**
  - junctions and links with their targets;
  - MFT names gathered under Orphaned entries;
  - folders Windows will not list, each saying why.

  A new search finds a name, with * and ? wildcards, in every folder below. For the selected path, each artifact is named as found, silent, unreadable right now (with the reason), or not in the case.

### Browser

- **History first.** Every profile's history, downloads, cookies, bookmarks and sessions are read and stored before the caches and site storage.
- **Opera and Opera GX** profiles kept in Opera's own folder, with no User Data folder, are read, with their cache from AppData\Local.
- **Snapshots.** The copies Chromium keeps at each upgrade are read as snapshots, never as extra profiles, and every row they give names its snapshot.
- **Who navigated.** Each visit keeps its Visit Source (browsed, synced, extension, imported, agent) and its full transition with qualifiers.
- **Every stored record its own row.** IndexedDB and extension storage keep each record's raw key (Key Hex) and sequence. The cache keeps each entry's whole cache key, naming the site a resource was fetched under. Network State names each partition, and Service Worker entries name their cache.

### ShellBags

- **Explored or only traversed:** whether a folder's view was rendered, or the folder was only passed through.
- **View Configured:** when the folder's view was last set up, shown as a column, in the item's detail and on the Timeline.
- **Archives browsed as folders.** An Archive column names ZIP, 7z, RAR, TAR and TGZ.
- **StreamMRU** is read into the same table.
- **An empty RecentDocs explains itself** when Windows is set not to keep recent items.

### Database Search

- **Prefetch runs in Database Search.** A time-filtered search finds a Prefetch row on the day of any of its kept runs, and the match names the run's time.

### Eye

- **The Narrative Map.**
  - **The investigator's word stays theirs.** Only the investigator sets what a case needs or rules out, and building the map never overwrites a verdict the investigator set or proved.
  - **Every change ends in words.** Each change to the map's hash-chained log ends saved, pending or refused. A corrupt or hand-edited map is kept and flagged.
  - **One writer.** A case lock keeps a second program from writing the map at the same time.
- **Every Prefetch run is an event** in Eye's timeline answers, at the run's own time.
- **The Eye mark** sits in the top bar at its true size, sharp on every screen.

---

### Performance

- **User Behavior** reads each time and each program name once per case, not once per event. A case of 157,000 activities opens in about 90 s and reopens from its kept analysis in 3 s.
- **The Timeline's MFT/USN lane** builds its day map in the background a few seconds after the Timeline opens, so the first day you click opens without scanning the whole table (3.9 million rows on a large case).
- **Eye's setup** checks a local AI server that is not running in under 3 s, instead of 14 s.
- **Correlation results for Eye.** The statistics Eye reads from a run of 300,000 matches come back in 0.06 s.
- **Identity Wings** read an identity's rows only when it can meet the Wing's corroboration floor. On a case of 5.8 million file-system records, the Account Logon Wing correlates 618,394 identities in about 15 s and the whole Wing finishes in about 6½ minutes.
- **Correlation Engine runs.** Feathers are copied in one SQLite statement, identities are extracted with less work per row, and file links are built in sorted batches with a larger cache.
- **The AI Agents dashboard** counts its overview in SQLite and reads only the rows it shows, so its opening time does not grow with the case.

### Bug Fixes

- **Timeline:** a BAM execution is one mark, one row and one count in the Week view and the pills.
- **Timeline:** event labels follow the provider as well as the event ID, so Winlogon's 7001 and another provider's 4624 or 4800 are named for what they are.
- **Timeline:** the heat map and Day Details count imported evidence on its day.
- **Timeline and dashboards:** kept answers and the day map refresh after every re-parse, including one that leaves a database the same size.
- **User Behavior:** each burst of renames is its own card with its own span.
- **User Behavior:** durations read naturally ("1 second", "1 day", "2 days"), and an open-ended span is shown without an error.
- **User Behavior:** network connections are placed at their true time, and each network profile is told once.
- **User Behavior:** Crow-Eye's own case and temporary folders are not counted as the user's file activity.
- **SRUM:** the CPU cycle columns read as cycle counts.
- **Registry (offline and image cases):** BAM, DAM, USB devices, USBSTOR and network interfaces take their values from the active control set, and a device instance or USB serial held only by another control set is kept.
- **ShellBags tab:** the tab shows its declared columns under their labels, and its time search uses the times the tab shows.
- **LNK & Jump Lists dashboard:** fixed disks are not counted as external volumes, and a stray byte is not read as a network share.
- **Correlation Engine:** Stop completes cleanly when the run ends while Stop is waiting for it.
- **Correlation Engine:** Stop takes effect within seconds during a long Identity Wing, its behaviour step included, and the matches found so far are kept.
- **Correlation Engine:** the run's last status line reaches the Execution log, after a failure or a Stop too.
- **Tables:** a table removed while its scroll position is being restored no longer closes Crow-Eye.
- **Closing Crow-Eye** ends cleanly, with no access violation.
- **Loading screens** close when their view is ready, a slow call made while Crow-Eye is busy runs to the end, and **Retry** runs again what failed.
- **Narrative Map:** cards keep their positions and evidence content when the map reloads, and their evidence rows load again.
- **Narrative Map:** Make absolute and Make base work on the first click, Delete asks first, links stay on their cards while panning and zooming, and a refused change puts the board back and says why.
- **Eye:** saving or loading the Narrative Map keeps the Eye window responsive, and closing Eye does not wait for a save.
- **Eye:** with no AI backend set up, the diagnostics say so plainly.
- **Logs:** a case without some databases notes each missing database once, and cancelling Eye setup or a missing amcache.db writes no traceback.
- **Dialogs:** a disabled OK button looks disabled.

### Known Limitations

- **Signers are not checked by the desktop parse.** A program in an application's own folder is judged by its path and name, and its Signals note says "signer not checked on this case".
- **Very large file-system feathers.** On a case of several million MFT/USN records, the Correlation Engine window can pause for several seconds while a Wing finishes loading that feather.
- **Ex01 chunks.** In an Ex01 (EWF version 2) image, chunk checksums are left to the image library.
- **Past the valid data length.** Registry hives, event logs and SRUM keep the zeros the volume gives past their valid data length.

### Compatibility and Upgrading

- **Cases from 0.15.1 open as they are.**
- **Settings live in your own user folder** (`%APPDATA%\CrowEye`), so nothing is written beside the installed program. Case configurations, and the Correlation output and Eye reports made with no case open, are kept there too. On its first start, 0.15.2 copies the settings, case list, saved rules and case configurations an earlier version kept beside the program. The originals stay where they were.
- **Browser tables gain their new columns** on the case's next browser parse, and every row is kept.
- **A full parse of each machine fills file owners**, which need the $MFT and $Secure parsed together. The first MFT parse of a case after the update reads every record once. The parses after it read only what changed.
- **A re-parse fills** the ShellBags View Configured and Archive columns and StreamMRU, adding only what is new.
- **The Timeline counts each case's days afresh** the first time it opens a case.
- **New settings:**
  - **Settings → General Settings → File links - Prefetch run reach:** 10 minutes by default;
  - **Software drawing for the Timeline and dashboards:** for a graphics card that draws them poorly, `"web_software_rendering": true` in `%APPDATA%\CrowEye\config\global_config.json` draws them in software.
- **Correlation:** use **Update Default Wings** in existing cases to add the four new Wings. A case resumed in 0.15.2 keeps the partial results a Resume replaced, marked as replaced. 0.15.1 does not read that mark, so if the case is opened in 0.15.1 those rows are listed too.

### Updating

Installed copies update themselves: the built-in updater fetches 0.15.2 and applies it in place, keeping your cases and settings. A fresh installer is also on the download page.

---

## Version 0.15.1

**Release date:** 2026-11-09

---

### Overview

AI agents now run programs, change files and drive browsers on Windows machines of their own accord. This release reads everything those agents leave behind, ties each AI action to the Windows record of the same act, and says — for every piece of activity on the machine — whether a person, a person working remotely, a program on its own, or an AI agent was behind it.

Around that, the application tells a day as a story, reads large cases far faster with its heavy work off the interface, and carries new device, NTFS and RDP evidence. As in 0.15.0, several of these tools were built for Crow-Eye Sentinel, our paid enterprise platform, and are given to the community in the open-source Crow-Eye, free.

### Highlights

- **AI agent forensics.** A new AI Agents view and parser find every AI coding agent on the machine — Claude Code, Codex, Gemini CLI and more — online or inside a forensic image, and read what each was asked, the commands it ran (with the program each command started, its exit code and how long it took), the files it changed and the versions it kept, the pages it drove, the permissions in force and the processes it started. The profile owner's SID is on every AI table, and credential files are never opened.
- **Linked to Windows' own record.** Each AI step is joined to the artifact that recorded the same act — a command to Prefetch, SRUM, Amcache, ShimCache and 4688; a file change to MFT, USN and the saved versions; a page to browser history — each link naming its rule and both rows. An AI badge marks those rows on the Timeline, with a count where a row carries many links, and the AI Agents dashboard shows what the agents ran and changed. AI-agent feathers, artifact types and Wings bring it into the correlation engine.
- **A clearer card.** User Behavior gives every card actor colours and an organised filter bar, and every program activity now says whether that program was the window in front while it ran.
- **The Activity Story.** The day told as plain sentences — printing, outbound RDP, cloud sync, USB copies, files gathered — and as a clickable strip of icons across a 00–24 h line.
- **More evidence.** Device records in the event logs (Partition/Diagnostic 1006, DriverFrameworks-UserMode 2003/2100), the SetupAPI device log, RDPClientMRU dated per server, and NTFS integrity history with journal rollbacks.
- **Faster on large cases.** Heavy reads run off the interface across case-open, User Behavior, Database Search, the Timeline, the dashboards and Eye; large tables are paged by index; the Timeline reads a day from indexed ranges and a day map rather than full scans; and times are shown as UTC, not shifted by the examiner's zone.
- **The analysis surfaces open together.** The Correlation Engine now prepares itself in the background as a case loads — the way User Behavior and Eye come up with the case — so it opens ready instead of doing its heavy preparation on the click, and the launch buttons show their progress while a surface is loading.
- **A clearer User Behavior story.** The first 100 activities load by default; each activity's time now rides the rail beside its dot so the times line up in one column, and every tag sits on the left in one row.
- **Fleet correlation (built for Sentinel).** Every Wing declares the machines it reasons over; the rules — absence, threshold, sequence and composition — say what they mean across machines; one identity key covers each account and program fleet-wide; and the engine can read several machines in one call.

### User Behavior

**User Behavior → Activity Story.**

- **Each step on its card.** Actor colours, fact badges and an organised filter bar are on every card.
- **Foreground or background.** Each program activity says whether the program was the window in front while it ran.
- **The day in short.** A day opens with plain sentences — printing, outbound RDP, cloud sync, USB copies, files gathered — and a strip of icons across a 00–24 h line that opens the card on a click.
- **A tidier card.** The first 100 activities load straight away; each activity's time sits on the left rail beside its dot, aligned in one column with the others, and the actor and status tags all sit on the left in a single row.

### AI Agents

**User Behavior → AI Agents**, and **Offline Analysis** for an image.

- **Every agent on the machine.** Claude Code (CLI and desktop), Codex, Gemini CLI and others, found on this machine or inside a forensic image.
- **What each one did.** The prompts it was given and who sent them; every command, with the program it started, its exit code and how long it took; the files it changed and the versions it kept, listed and hashed; the web pages it drove; the permissions and MCP servers in force; and the processes it started, matched to their PIDs.
- **Saved file versions** are listed and hashed; a button copies the chosen versions into the case, and a setting (off by default) copies them all at parse time.
- **Everywhere it belongs:** the AI Agents dashboard, an AI badge on the Timeline, AI-agent feathers and Wings in the correlation engine, the AI tables in Database Search, and AI-agent knowledge in Eye.

### Across the application

- **Every table** carries a status bar, a filter, a right-click menu, copy-with-headers and **Go to tab**; **Show in table** reaches a row from the Timeline and Database Search; **Ctrl+L** opens the case's logs.
- **Database Search** runs on threads and handles Regex, wildcards, Exact Match and saved searches.
- **Sent and received** network figures wear one upload/download badge everywhere.
- **Eye** keeps each answer for the session, runs its evidence and log reads off the interface, exports a PDF without extra system libraries, and draws on one shared data source for every evidence tool.

### Updating

Installed copies update themselves: the built-in updater fetches 0.15.1 and applies it in place, keeping your cases and settings. A fresh installer is also on the download page.

---

## Version 0.15.0 — Sentinel Glance

**Release date:** 2026-11-02 · Figures are measured on the build machine and the cases named.

---

### Overview

Many of the tools in this release were **built for Crow-Eye Sentinel**, our paid enterprise platform, and we are giving them to the community in the open-source Crow-Eye, **free**. Every investigator working a case and every researcher studying a machine should have them.

Sentinel itself is much more than Crow-Eye on many machines. It is **Continuous Forensic Reconstruction**: agents parse every endpoint fully, on their own schedules, and keep its history, so the evidence is already gathered when a breach is found months later. It compares each scan with the last to show what changed, learns how people normally work and flags the patterns that come before data leaves, runs Wing Rules across the whole fleet, works alongside the EDR you already have and forwards to your SIEM or SOAR. Its control plane, cases and chain of custody stay on your own servers.

This release does five things:

- **Puts every file within reach.** The **File Browser** opens this machine, any shadow copy, a forensic image or the case's saved file listing, and shows beside each file what the case knows about it. **App Acquisition** takes a program and everything that belongs to it into the case in one step, each item with the reason it was taken.
- **Recovers what was lost.** Shadow copies, including those Windows no longer lists, can be browsed, compared and recovered from. Deleted files come back from their MFT record, with a warning when their space has been reused.
- **Says how far the file system can be trusted.** NTFS integrity checks run with every MFT parse, and a re-parse reads only the records that changed.
- **Reads behaviour as chains, person by person.** A third correlation engine, the **Behavioural engine**, runs 18 new Behaviour Wings over what User Behavior finds. Analysts can write their own behaviour rules and switch any rule off.
- **Proves every step.** Every collection, recovery, restore, export and integrity check is written to the case's chain of custody and its logs.

The release at a glance, in numbers, is at the end of these notes.

### Highlights

- **File Browser, live and offline.** Browse this machine now or at any shadow copy, a forensic image (any partition or its own shadow copies), or the case's saved file listing with its deleted entries, long after the machine is gone. Select any file and see every artifact that names it: Prefetch, Amcache, ShimCache, BAM/DAM, UserAssist, LNK, Jump Lists, Recycle Bin, MFT and USN, SRUM, browser downloads and Shellbags. Collect files into the case, put an earlier version back, or recover a deleted file from its MFT record, each hashed and recorded in the chain of custody.
- **App Acquisition.** Name a program and Crow-Eye gathers everything that belongs to it, from this machine or an image: its program folder, per-user data and caches, ProgramData, Prefetch, shortcuts, Jump Lists and registry keys. Each item comes with the reason it was taken, everything is hashed into the chain of custody, and its databases open straight in Database Search and Eye.
- **Shadow Copies window:** every copy of a volume, hidden ones included, where its storage sits, what made it, which were removed, and what changed between any two.
- **Recover into the case:** files from a shadow copy, a changed file from the **What changed** list, or a **deleted file from its MFT record**, each with its SHA-256 and a chain-of-custody record. Everything is listed under **Case → Recovered & Collected Files…**.
- **NTFS integrity checks and delta MFT parsing:** timestomping, wiped records, structure, bitmap, LSN and journal checks; a re-parse reads only what changed.
- **The Behavioural engine** and **35 default Wings**: 11 Identity, 6 Time and 18 Behaviour.
- **A new side menu and top bar**, and an **Export** that asks what and how.
- **A live Parse All starts parsing in seconds, and the MFT parses on several cores:** a first parse of a 3.3-million-record C: takes 194 s.
- **Eye answers precisely with few model calls,** checks the values in each answer against the evidence it read, and can use a Claude Code or Codex sign-in as its model.

---

### File Browser

**Side menu → Tools → Live File Browser** opens this machine, choosing **Now** or any shadow copy. **Side menu → Offline Analysis → Offline File Browser** opens a forensic image (any partition, or one of its own shadow copies) or the **saved listing**: the case's parsed `$MFT`, browsable later with no access to the machine, deleted entries included.

- **What the case knows about it.** Select a file or folder and the side panel lists every parsed artifact that names it: Prefetch, Amcache, ShimCache, BAM/DAM, UserAssist, LNK, Jump Lists, Recycle Bin, MFT and USN, SRUM, browser downloads and Shellbags.
- **Folder sizes**, a **Share of this folder** column, a typed path bar, Back / Forward / Up, and a right-click menu.
- **Collect ticked into the case** copies files with their SHA-256, a check against the source, a manifest and a chain-of-custody record. SQLite databases among them get a working copy that Database Search and Eye read at once.
- **Recover ticked…** puts an earlier version back: into the case, onto the machine (beside the current file, never over it, hashed and recorded), or both.
- **Recover deleted files from their MFT record.** In the saved listing, right-click a deleted file and choose **Recover deleted … into the case**. Its bytes are read back through its MFT record from this machine's volume or from the image the case came from.
  - **Checked first:** the record is still deleted, its sequence number is the one the listing showed, and it holds the same name. A record reused since is refused in words.
  - **Every cluster checked** against the volume's bitmap. A file whose clusters are in use again is still saved, and marked **may be overwritten** with how many.
  - **Read before anything is written,** so the case's own new files can never take the freed records first.
  - **Tested on this machine's C:**: a 300,000-byte file and a 14-byte file, deleted and recovered byte for byte.
  - **Refused, with the reason:** compressed and encrypted (EFS) files.
- **Opens at once,** in about 0.6 s on the build machine. It finds the saved listing's volumes from each volume's system records (4 ms on a 3.3-million-record case), and lists fixed drives and removable drives with media, so a disconnected network drive or an empty card reader never holds the window.

### App Acquisition

**Side menu → Tools → Live App Acquisition**, or **Offline Analysis → Offline App Acquisition** for an image.

- **A program and everything that belongs to it:**
  - its program folder;
  - per-user data and caches, and ProgramData;
  - Prefetch, shortcuts and Jump Lists;
  - its registry keys (for example "4 registry keys (HKLM 3, HKU 1)").

  Each item comes with the reason it was included, so you can untick what you don't want.
- Copies are hashed into the chain of custody with an `app_manifest.json`. Databases are made ready for Database Search and Eye.
- **Precise matching:** generic names such as `uninstall.exe` are never taken as part of a program on their own.
- The 7-Zip footprint is gathered in **1.2 s**.
- A program can also be recovered from a shadow copy.

### Shadow Copies and Recovery

Open **Side menu → Tools → Shadow Copies**.

- **Every copy, including the hidden ones.** Windows lists only the copies it still exposes. Crow-Eye reads the volume's own VSS catalog with its own reader and rebuilds the rest from their stores. Checked against Windows' own devices, it found 0 differences in 22,800 sampled blocks.
- **Where each copy's storage sits on the disk**, drawn to scale with the `$MFT` and the USN journal, and how much space shadow storage takes against what Windows has allocated and the maximum it may use.
- **What made each copy**, from:
  - System Restore's own metadata;
  - events 8193/8194, 8300–8302 and VSS 8231 (the requester's command line);
  - the `VSS\Diag` key;
  - Crow-Eye's own custody records.
- **Which copies were removed**, from the removals Windows logged, so a copy that vanished with no logged removal stands out.
- **What changed:** compare any copies with each other and with now, for the whole volume or one folder. Each folder gets its size in every state and added / deleted / changed counts, and each file is listed with its sizes and times before and after.
- **Recover from What changed.** Select files and click **Recover selected into the case**, or right-click one. A deleted file is taken from the copy it was still in, and an added or changed file from the newer state. **Open in the File Browser at …** shows it in place.
- **Browse this copy** opens the copy in the File Browser.
- The live copies are listed in **1.3 s**.
- **When a volume has no shadow copies, the window says why.** It names the removals Windows logged (for example "5 removals in the last 24 hours, the last at 11:26 UTC (volsnap event 33)": the oldest copy deleted to keep shadow storage under its limit), or says that none were ever logged. It adds the storage used, allocated and allowed, and the volume's free space. The File Browser's **Moment** row says the same.

### Recovered & Collected Files

**Case → Recovered & Collected Files…** lists every run that took files from evidence into the case, newest first:
- programs acquired;
- files collected;
- files recovered from a shadow copy;
- deleted files recovered from their MFT record;
- files restored onto the machine.

For each file it shows its SHA-256, whether the copy matched its source, and the overwrite risk for a deleted file. The folder and the run's custody record open from there.

### NTFS Integrity and Delta MFT Parsing

- **NTFS integrity checks, on by default.** They run while the MFT is parsed, live or from a collected `$MFT`:
  - timestomping ($STANDARD_INFORMATION earlier than $FILE_NAME, judged in 100 ns ticks);
  - in-use records wiped or emptied;
  - record structure (BAAD, update-sequence mismatches, sizes, link counts);
  - the `$MFT` bitmap against each record;
  - record LSNs against `$LogFile`;
  - the state of the USN journal and `$LogFile`.

  Records deleted or reused between two parses are listed too. The findings are in the new **MFT → Integrity Findings** tab.
- **A re-parse of the MFT parses only what changed.** Every record is still read, digested and compared with a sealed digest map kept in the case. On the build machine's C: (3.3 million records) the whole compare took **31 s** and found 54 changed records; only those 54 were parsed again. Turn it off in **Settings → Parsing**.
- **Linked to the chain of custody.** One integrity manifest per volume is written to the case ledger. A check that is switched off is recorded at every parse, so an empty result is never mistaken for a clean one.
- **Focused timestomping findings.** "MFT-entry-changed earlier than $FILE_NAME created" fires only when the creation time was moved back too, so files that installers, pip and archive extraction create with an older change time are left out: 5,851 findings on the build machine's C:, each one worth a look. The volume-wide findings say what the files have in common.
- **Raw times and record state:** `mft_records` gains `lsn` and `fixup_ok`. `mft_standard_info` and `mft_file_names` gain the raw FILETIME of each time. 4Kn volumes are read with their real record size.

### The Behavioural Engine and Behaviour Wings

- **A third correlation engine.** The **Time-Window engine** finds traces from different artifacts in one time window. The **Identity engine** groups everything about one program or file. The new **Behavioural engine** reads the behaviours User Behavior found, one person (SID) at a time, and finds chains of them: in order or in any order, within a set number of minutes. Two people's actions are never chained together.
- **Every Wing has a category** (Time, Identity or Behaviour) that decides which engine runs it. The Wing Creator has a type picker and a step editor for Behaviour Wings. A Wing given to the wrong engine is skipped with the reason.
- **18 Behaviour Wings ship ready to run.** Among them:
  - USB Insert, Then Mass Copy;
  - Files Gathered, Then Uploaded;
  - Remote-Access Site, Then a Program Download;
  - Failed Sign-ins, Then a Successful One;
  - Off-Hours Sign-in, Then a Credential Tool;
  - Log Clearing After an Admin Sign-in;
  - Mass Encryption With Recovery Inhibition.

  Crow-Eye now ships **35 default Wings**: 11 Identity, 6 Time and 18 Behaviour.
- **Behaviour Results** lists each hit with the person, the Wing and its steps in order. **Open in User Behavior** goes back to the behaviours themselves.
- **Behaviour is context, never corroboration.** A behaviour hit is shown beside Time and Identity matches (`behaviour_context`) but never adds to their score.

### User Behavior

- **Your own behaviour rules** in the Behaviour Rule Creator, saved beside the 81 built-in ones and usable as steps of a Behaviour Wing.
- **Rule switches** in **Settings → User Behavior** and in the window's new **Rules** tab. Each event names the user (SID) behind it.
- **The analysis is kept with the case** (`UBA/uba_events.db`) and reopened at once, and is rebuilt when the rules change (rules version 3).
- **USB events say whether the device was a storage drive.** "Volume opened" says whether the volume is a USB volume, a network share or an internal disk; C: and internal partitions are never called removable.
- **A System-log clear (event 104) names who did it.**

### Correlation Engine

- **Feathers build in the background.** Crow-Eye stays usable while they build, and a compact progress list in the Pipeline tab shows each Feather as it starts, its time, and why one was skipped or failed. Opening the Correlation Engine rebuilds only the Feathers that are missing or out of date. On the build machine all 42 build in 12 s.
- **Wings for another engine are shown as what they are.** They are a normal part of a pipeline, so they are listed in muted text with the engine that runs them. A Wing with no category, or a Time Wing carrying Identity-only rules, shows as a warning.
- **A progress bar for the whole run:** Wing N of M, then the current phase, always moving forward. The log and the diagnostics list are written in batches, so the window stays responsive through runs with tens of thousands of log lines.
- **Repeatable runs.** Each Wing reads its own copy of every feather and Wings load in name order, so a pipeline gives the same results every time it runs.
- **Built-in date reading.** Crow-Eye reads every date format itself, AmCache's slash dates included, so matches group by time identically on every system.
- **Correlation results load in the background.** After a run, or with Load Results, the matches are read and grouped into identities on a worker. The Identity tab shows its loading steps and fills when they are done.
- **The Identities Found chart is in the Summary tab**, leaving each Wing's results to its matches.
- **Double-clicking an identity shows everything.** A Summary tab gives the type, variants, anchors, records, Feathers, Wings, score, confidence, first and last seen, the per-Feather and per-Wing tables and the rule and ATT&CK hits. The Records tab shows which Wing and anchor each record came from, sorts, and hides internal fields. An anchor shows its Wing, score, confidence, time spread and file, and the Behavioural engine's context.
- **The Time-Window and Identity engines are fast and deterministic:** the same results and match ids on every run. Feathers are built in SQLite, and stale ones are rebuilt. Wing targets and anchor priority are honoured, and so is the Identity engine's minimum match count.
- **Precise removable-media matches.** The USB / Removable Media Wings count a drive as removable only on real evidence: the LNK drive type stays the proof, and other drives are named "a drive other than C:".
- **More remote-control, transfer and tunnel tools recognised, matched precisely:**
  - remote control: ScreenConnect, Splashtop, Atera, NinjaOne, MeshAgent, Action1 and others;
  - transfer: MEGAcmd, restic, azcopy, gsutil and croc;
  - tunnels: cloudflared, chisel, frpc and loclx.

  `nc.exe`, `ncat` and `ftp` match those tools only, never Windows' own `mobsync.exe` or `truncate.exe`, or Git's `git-remote-ftp.exe`. Webhook and bot upload endpoints count as file-sharing sites.
- **Engine, Wing and Feather icons** throughout, and each Results tab shows the engine that made it. The Correlation window scrolls to keep every panel at full size.
- **Numbered tabs and a clear Pipeline Manager.** The tabs read **1 Pipeline Manager**, **2 Execution**, **3 Results**: the order you use them. Pipeline Metadata is laid out in two columns, with Output Directory in the form, so the Feathers and Wings lists are in view on a 768 px screen and the whole tab fits at 1080 p.

### Parsers

- **The MFT is parsed on several cores.** Records are parsed in worker processes, and on a first parse each record's integrity checks run there too; the rows, the findings and the digest map are the ones a single process writes. A first live parse of C: (3,320,633 records, integrity checks on) takes **194 s**, and the bulk load writes without waiting on the disk at every commit. Up to four workers, by the machine's cores; a small `$MFT` is parsed in one process.
- **Open/Save and LastVisited MRU paths decode in full:** 288 of 288 live entries.
- **ShimCache includes packaged-app (Store) records.**
- **AmCache feathers use each table's own time column.** SYSTEM-hive tables carry their last-written dates, and ActiveComputerName is dated.
- **User accounts get their creation time** (SAM `Names\<user>`), and profiles their load and unload times.
- **The same evidence read two ways is stored once.** SRUM opened clean and then recovered, AmCache and a browser profile parsed live and then from Crow-Claw's copy, and event logs read live and from an exported `.evtx` each add their rows once.
- **A collected `$MFT` from a disk already in the case is stored as that disk**, not as a second full copy.
- **A browser database copied while the browser was writing is read as committed**, never half-written.
- **Per-user copies past 260 characters** are copied where long paths are off (the Windows default), and a refused destination is said as "destination path too long".
- **SRUM or Prefetch switched off on the host** reads **Disabled on host**, with the date its data ends.
- **The SRUM application timeline names the build that ran:** two new columns, PE Link Time (UTC) and PE CheckSum, tell apart programs with one name, such as `python.exe` from a venv, the Store and python.org. Cases parsed earlier are filled in on their next SRUM parse, with no row stored twice. Windows binaries are built reproducibly, so a link time in a year like 2054 is a build hash, not a date.
- **SRUM names the program for a Store app** whose app id ends in `.Exe` (`py-manager.exe`).

### Partition Window

- **The disk bar shows `$MFT`, the USN journal and shadow-copy storage at their real positions**, with a used / allocated / maximum meter. There is one card per disk, with partitions coloured by role.
- It opens in **2.5 s**.

### Interface

- **A new side menu:**
  - **Parse all Artifacts** and **Run Correlation** on top, then **Export** and **Linking**;
  - three collapsible sections: Live Analysis, Tools and Offline Analysis;
  - a green dot beside each artifact the case holds.
- **A new top bar:** Create case and Open case, Database Search, Timeline, User Behavior and Eye AI, with Settings one click away (**Ctrl+,**).
- **Export asks what and how:** CSV, JSON, both, or an HTML report, any of the case's tables (MFT/USN, SRUM, Browser and Recycle Bin included), and the folder.
- **Parse all Artifacts stands out:** a green button with a soft, breathing glow and a new icon whose scan line sweeps the evidence; **Run Correlation** has a new linked-nodes icon in violet. Both pause while Crow-Eye is busy and when the window is minimised.
- **Clear previous and next tab buttons.** When a row of tabs is too wide for the window, its scroll buttons are cyan chevrons in their own outlined buttons, brighter on hover and dimmed when there is nothing more on that side.
- **A welcome on the first start** points to the User Guide on crow-eye.com, and **Help → Welcome…** opens it again.
- **Export runs in the background.** Crow-Eye stays usable while tables are written. Its own window shows each table's progress on Crow-Eye's loading bar, and **Stop** works within a table. When it finishes, the window becomes a result card listing what was written and where, with **Open report** and **Open folder** buttons.
- **A styled HTML report:** a header card (case, UTC time, tables, rows), sticky column headings and readable rows, in the site's colours.
- **Tool buttons with a calm hover:** Database Search, Timeline, User Behavior and Eye AI deepen slightly and their edge lights.
- **Dynamic Linking runs in the background.** Link Gathering runs its rules on a worker, with its own database connection, and the linked-row counts after **Run Dynamic Linking** are counted in the background too.
- **Database Search opens at once** and finds and samples the case's databases in the background.
- **User Behavior opens fast:** its first screen appears in 0.06 s on a test case.
- **A quiet tab hover:** a darker tab with a teal edge.
- **Sentinel's artifact icons** on the parser buttons and tabs, clearer text rendering, and loading screens with steps in the new windows.
- **The updater has its own version details.** `updater.exe` shows its description, product and version in Explorer and Task Manager, like `CrowEye.exe`.

### Timeline

- **Registry, event-log and Prefetch links are drawn.** A link card opens its full row, the Prefetch last-access time is plotted, and SRUM marks stay in range.

### Eye AI

- **The Eye opens without a wait.** The model check runs in the background with a time limit, the opening splash and the loading screen show the real steps, and the screen closes as soon as the case context and history are in.
- **Connect first.** When no model answers, or none is set up, the Eye opens on a **Connect a model** panel. It names the backend and model and gives the reason in plain words (key refused, model not found, rate limit, no answer in time, server unreachable), with **Open setup** and **Retry**. The header shows checking, connected or failed.
- **Slow answers and errors are reported.** After 20 s with no reply the chat says the model is slow to answer. A backend error is given as a sentence plus the error type the SDK returned. Cloud APIs get 120 s per request and one retry; the connection check gives up after 20 s.
- **Claude Code as Eye's model.** Eye can run on the Claude Code installed on the machine, on the analyst's own Claude sign-in. No API key is needed.
  - Choose it in Settings -> Eye AI -> Local command-line agent -> Claude Code. Models: sonnet, opus, fable, haiku. Effort applies too.
  - Claude Code's own tools, plug-ins, hooks and project files stay switched off. Only Eye's tools touch the evidence, and every call still goes through Eye's guardrails.
  - Eye's tool requests come back as structured JSON, the whole conversation is sent, and Claude's prompt cache is reused between steps.
  - An API key in the environment is never passed on, so the sign-in is what gets used.
  - One Claude Code process stays open for each investigation and receives only what is new at each step. Earlier steps are read back from Claude's cache, and there is no start-up wait per step, which keeps a Claude plan's usage low.
  - Errors are said plainly: not signed in, the plan's usage limit, a conversation too long for the model, an unknown model, or Claude being busy (which Eye retries). When the plan's limit is reached, Eye says it covers every Claude model.
  - The model badge shows the session's model calls, tokens sent, cached and written, and their list-price value.
- **Codex CLI as Eye's model.**
  - **Your sign-in.** Eye can also run on OpenAI's Codex CLI, using your ChatGPT sign-in; no API key is needed.
  - **How to choose it.** Settings -> Eye AI -> Local command-line agent -> Codex CLI.
  - **Read-only, in an empty folder.** Codex runs read-only, in an empty folder, with its replies in a fixed structure.
  - **Only Eye reads the evidence.** If Codex tries to run a command, change a file or browse on its own, that turn is stopped.
- **Token use from every model.**
  - **Every backend reports it.** Claude Code and the Anthropic, OpenAI, Gemini, Ollama and LM Studio backends report tokens sent, read from cache and written. The model badge shows each session's totals.
  - **Clear Claude Code errors.** A Claude Code turn that fails says why.
  - **Retried once.** A turn that fails without a provider error is retried once in a fresh session.
- **Gemini CLI note.** Google has retired the Gemini CLI's free individual tier. The setup page says so and points to the Gemini API backend.
- **Precise answers.**
  - **Proven means proven by data.** A step is proven only by a tool result that succeeded, holds rows, and bears on the step.
  - **Plans fit the question.** A direct question gets a short plan. An open question ("what happened") gets a full one. The defaults are up to 4 narratives with 3 steps each.
  - **Sweeps when they matter.** The six-database sweep (Amcache, Prefetch, Uninstall keys, ShimCache, SRUM, MFT) is asked for when the question is whether something exists, was installed or was run.
  - **Background knowledge that matches the question.**
    - USB and device, storage, logon, account, shutdown, Wi-Fi, service and recycle questions bring in the knowledge that covers them.
    - Knowledge files go in by relevant section, so each step carries only what bears on it.
  - **Every answer is checked against the evidence.** Each time, device ID, SID, hash and path in an answer is looked up in what the tools returned in the conversation. Any not found are listed under the answer and recorded in the compliance trail. A time that matches the evidence only after a whole-hour shift is listed apart, with the shift, because the time-zone conversion is the part to verify. Times under *Next steps* are plans, not findings, and are not checked.
- **Lean investigations.**
  - **Compact tool results.**
    - Tool results reach the model in compact JSON, with the full row set kept for the data viewer.
    - Older tool results are sent as one-line digests once they grow large. The new `recall_result` tool reads any of them back in full, and the stored, sealed history keeps them whole.
  - **A call budget.** A question has a budget of model calls (30 by default), after which Eye answers from what it has and says so.
  - **Only the tools a question needs.** The Correlation Engine authoring tools are offered for questions about Wings, mappings or correlation.
  - **A question set for measuring Eye.** `python -m eye.evals.run_eval` runs a set of questions with verified answers through Eye on any backend. It scores each answer and records model calls, tokens, time and the values the claim check could not find.
- **Prompt caching for a whole investigation.** The case-memory overview (each narrative's verdict and status) leads the per-step context, so the fixed part of the prompt stays cached on the Anthropic API and on Claude Code from the first step to the last, and the overview is never cut.
- **Claude's prompt is cached.** The stable part of the Eye's prompt stays identical between calls, and the part rebuilt for every call comes after the conversation, so Claude reads the rest back from its cache at a tenth of the price.
- **Report layout.**
  - The report opens with the case: name, reason, and what it contains. Below that, a Key findings strip lists each finding with its first sentence; select one to jump to it.
  - Sections are numbered. On wide screens a contents list stays beside the report, and two small charts (pie, doughnut, radar) share a row.
  - Colour carries meaning: a finding marked high or medium severity is edged amber, and only critical is red.
  - The exported HTML report starts with the same case facts, key findings and numbered contents, with indigo accents.
- **Report charts, redrawn.**
  - Each chart is headed by its own title and a readout: total, peak or largest share, and the number of labels and series.
  - Values are written on the bars, shares on the slices, and a doughnut shows its total in the middle. **Show the numbers** lists the data behind the chart.
  - Horizontal bar, radar and scatter charts are supported.
  - Charts use Crow-Eye's chart palette and dark axis colours; red is kept for what is urgent.
  - Timelines are drawn as a timeline: each event with its time as recorded, the gap since the one before, and its category.
  - Heatmaps draw their grid, with labels, values and a scale.
  - The exported HTML report draws the same charts, in the dark theme.
- **Case Summary window.**
  - The case overview and the conclusion sit side by side, which leaves more room for the tables.
  - The conclusion has its own card, with its markdown rendered.
  - Report Findings uses the same split view as the other tabs. Its detail pane renders text as markdown, tables in the report palette, and charts as bars.
- **Claude 5 models:** Opus 5.5, Sonnet 5.5, Haiku 5.5 and Fable 5.1 are in the model list, each with a 1M-token context. Haiku 5.5 is marked **lowest cost**.
- **A setup check for every model backend.** The Eye checks, in order:
  - the provider and the model name, including typos such as "opuse" for Claude Code's "opus";
  - the API key: whether it is stored, whether it belongs to that provider, and whether it is a shortened copy;
  - whether the command-line tool is installed, or the local server is running;
  - the connection, and one tiny real request that catches an account out of credit;
  - tool use and effort.

  Each problem comes with its fix ("Use 'opus'", "Use medium", the billing page). It runs on its own when the Eye opens, from **Check everything** on the connect panel, from **Check model setup** in the model menu, and when you type "check model setup" in the chat, which works even while the model is down. Every result is written to the case's `EYE_Logs`.
- **Effort** in Settings -> Eye AI: how much the model thinks and works per reply. Claude 5 models take it as their effort level, OpenAI reasoning models as `reasoning_effort`. Medium is recommended for investigations.
- **An investigation stops once the question is answered.** A plan can end early when the evidence already settles the question, for example when no USB storage device exists, so per-device times are moot. The steps it skips are recorded as not checked, never as disproven.
- **Errors say what to do.** An account out of credit is named as such, with the billing page. A failed investigation offers **Check the model setup**.
- **Initialize Case Context redesigned**, and Edit Case Context restyled.
- **Exporting the model's settings needs approval** and is written to the chain of custody.
- Engine, Wing and Feather icons appear in the trace. Eye can write Behaviour Wings and reads the stored User Behavior analysis.

### Chain of Custody and Logs

Every new tool writes to the case's chain of custody (the per-run record and the hash-chained ledger) and to the case's logs:
- App Acquisition, File Browser collections and restores;
- recoveries from shadow copies, and deleted files carved from the MFT (with the record, sequence and overwrite risk of each);
- sources opened for reading;
- NTFS integrity manifests;
- feathers built, Wings and pipelines saved, the stored behaviour analysis, and the Eye's model export.

A file read from a shadow copy rebuilt by Crow-Eye's own reader is recorded with the copy that held it.

**A live Parse All starts parsing in seconds.** The size and times of each evidence file are taken before the parse, in about 1 s; the files are then hashed from the run's own shadow copy, the same point-in-time bytes the parsers read, while the parsers work, and the run waits for the hashes before it deletes the copy. Locked hives such as SAM and SECURITY get a SHA-256 too, read from the copy. Without a shadow copy (not elevated, or creation switched off) the files are hashed before parsing, four at a time. The shadow copy is made without the 5-second VSS writer check, which runs only when a creation fails. On this machine the steps before the first parser take 6.5 s (20 s with the VSS service cold).

---

### Known Limitations

- **Deleted-file recovery reads NTFS only**, and refuses NTFS-compressed and EFS-encrypted files. A file whose clusters were reused is recovered as it lies and marked **may be overwritten**; its bytes may belong to another file.
- **Recover deleted files from the case's own drive with care.** Recovery reads every file before it writes anything, but files larger than 256 MB are read after the case's own files are written. Where possible, keep the case on another drive.
- **The saved listing** recovers deleted files from this machine's volume or from an image you choose. A listing made from a collected `$MFT` alone has no volume to read the bytes from.

### Compatibility and Upgrading

- **Existing cases open as they are.** Parse the MFT again to get the integrity findings and the delta map. The first parse after the upgrade is a full one.
- **User Behavior rebuilds a stored analysis** the first time it opens a case (rules version 3).
- **New settings:**
  - **Settings → Parsing:** the NTFS integrity checks, one switch each, and **Re-parse only the MFT records that changed**;
  - **Settings → User Behavior:** rule switches and your own rules.
- **New case folders:**
  - `app_acquisition/` holds programs acquired, files collected, and files recovered (`Recovered_<source>_<UTC>/`);
  - `Restores/` holds the record of files put back onto the machine;
  - `state/` holds the MFT digest map.

### 0.15.0 at a Glance

| | **0.15.0** |
|---|---:|
| Default Wings | **35** (11 Identity, 6 Time, 18 Behaviour) |
| Correlation engines | **3** (Time-Window, Identity, Behavioural) |
| Re-parsing C: (3.3M records), records parsed again | **54**, the ones that changed |
| First live MFT parse of C: (3.3M records) | **194 s**, on several cores |
| Live Open/Save MRU paths decoded | **288 of 288** |
| Deleted files recoverable from their MFT record | **yes** |
| Eye question set answered correctly (13 verified questions, Claude Haiku) | **13 of 13** |
| Eye model calls per question on that set | **about 8** |

---

## Version 0.14.1 — Visualizations, Browser Forensics, Whole-Disk Evidence & Chain of Custody

**Release date:** 2026-10-10 · **Baseline:** 0.13.0, the previous installer release. This update includes everything from 0.14.0, which was published as a source pre-release only. Figures are measured against 0.13.0 unless a row says otherwise.

---

### Overview

Version 0.14.1 brings the work of 0.14.0 and 0.14.1 to the installer. It does four things:

- **Shows the evidence.** Six interactive dashboards open from the artifact table under review. They cover SRUM, MFT/USN, LNK and Jump Lists, Prefetch, User Activity and Browser.
- **Reads more of it.** Browser data is a parsed artifact, on live systems, collected folders and forensic images. The MFT is read through its own data runs, so every record is found, with real file sizes and correct names. Every user's registry hive replays its own transaction logs.
- **Proves how it was handled.** Every collection and parse writes a chain-of-custody record:
  - what was read, and how;
  - what Crow-Eye changed on the machine.

  Copies are verified against their source, and shadow copies Crow-Eye creates are deleted when the run ends. Each case keeps a hash-chained ledger.
- **Says what happened.** Every parse records why each artifact did or did not produce data. Every case keeps its own logs. Re-parsing adds only what is new. The Correlation Engine handles large cases and keeps the statistics of a stopped run.

The GUI and UI are enhanced across the application. A measured comparison with 0.13.0 is at the end of these notes.

### Highlights

- **Six visualization dashboards**, each opened by a **Charts** button above the table it describes.
- **Browser forensics:** 37 tables from Chromium-family browsers, Firefox-family browsers and Electron applications, on live, offline and image cases. Stored secrets are preserved and never decrypted.
- **The whole MFT:** deleted entries, NTFS fixups, real file sizes, long names and a rename log, old name → new name.
- **Chain of custody:** a record per run, a case ledger and a viewer under **Case → Chain of Custody…**.
- **Parse Status Report:** an outcome for every artifact, new and already-present counts, and a **Why empty?** button on every empty table.
- **Re-parsing adds only what is new.** A second parse of the same machine no longer duplicates or drops rows.
- **Forensic images are checked before extraction**, and problems are named with the fix.
- **No feature opens on half-written data**, and dashboards no longer freeze the window.

---

### Visualization Dashboards

Each dashboard opens from a **Charts** button in the row above an artifact table, beside **Anatomy**.

| Dashboard | Opens from | Insights raised |
|---|---|---|
| **SRUM** | The five SRUM tables, each on its own provider | Applications that sent far more than they received; applications seen on a single day |
| **MFT / USN** | The MFT, USN and correlated tables | Timestomp candidates; journal gaps; files deleted but still in the MFT; alternate data streams |
| **LNK & Jump Lists** | LNK and Automatic Jump List tables | Targets on removable volumes, network shares, and Temp / Downloads / AppData |
| **Prefetch** | Prefetch table | Programs run from user-writable locations; programs run only once; resources loaded from outside System and Program Files |
| **User Activity** | 28 Shell Items and registry user-activity tables, including UserAssist, BAM and DAM, and camera, microphone and location use | Network and removable targets; Shellbag folder times that disagree with the registry write |
| **Browser** | History, downloads, cookies, cache, shortcuts and search-engine tables | Domains with traces but no history row; flagged downloads; executables and scripts downloaded |

**Common behaviour across all six dashboards:**
- **A continuous day strip:** one cell is one day, empty days included, so gaps stay visible.
- **A six-month window** with a whole-range overview. Step with **Previous / Next 6 months**, **Latest** or the arrow keys, or jump by clicking the overview.
- **Drill-down to the source:** day → hour → item. Every item view ends with the full source record.
- **Insights carry their subjects:** "7 programs ran from Temp" opens those seven programs.
- **Secrets are withheld, not hidden.** Passwords, cookie values and card fields appear as *present but withheld*.
- **Undated records** (MUICache, User Shell Folders, shell extensions) are listed in **All items** and never placed on the strip.
- **Fast on large cases.** Queries run off the interface thread, and the newest request wins. On the MFT/USN dashboard every aggregate is counted in SQL. On a 3.5-million-row case the overview opens in 2.9 s and the strip in 4.7 s.

### Browser Forensics

A new parser, `Browser_Claw`, writes **37 tables** to `browser_analysis.db`.

- **Coverage:**
  - **Chromium family:** 25 named builds, including Chrome, Edge, Brave, Opera, Vivaldi and Yandex. Any other Chromium browser is found by its profile layout.
  - **Firefox family:** Firefox, LibreWolf, Waterfox, Pale Moon, SeaMonkey and Tor Browser.
  - **Electron:** 15 named applications, including Slack, Discord, Teams, Signal, WhatsApp, Telegram and VS Code, plus any application with a LevelDB or IndexedDB store.
- **Artifacts:**
  - history, downloads, cookies and cache;
  - sessions, autofill and addresses, bookmarks;
  - extensions and extension storage, local storage, IndexedDB, service workers;
  - top sites, shortcuts, search engines, favicons, media history, bounce tracking and network state.
- **Live, offline and image cases.** The Offline Importer, Parse Offline Artifacts and Forensic Image Parsing produce the same 37 tables as a live parse. On the same machine, 34 tables match the live parse row for row.
- **Evidence handling:**
  - Every row carries browser, vendor, user, SID, profile and source path.
  - Uncheckpointed rows in `-wal` files are read.
  - The owner comes from the evidence's own `Users` folder and SOFTWARE hive, never the analyst's machine.
- **Stored secrets are preserved and never decrypted.** They are recorded as found, with their encryption scheme.
- **Include browser cache** (on by default). Turning it off skips the HTTP and Service Worker caches: on the test machine, a 19-minute parse becomes 41 seconds.
- **Older Chrome formats on images:** pre-2018 cookies, pre-M86 sessions and the old top-sites table.
- **Connected everywhere:**
  - a **Browser** lane on the Timeline;
  - a **Browser Activity** category in Database Search;
  - User Behavior Analytics rules;
  - the Eye's knowledge base.

### MFT and USN Journal

- **Every fragment of the `$MFT`.** Record N was located at a fixed offset from the start of the `$MFT`, which holds only within its first fragment. On the test machine that read 205,056 of 3,320,832 records, and the rest were dropped without an error. The `$MFT` is now read through its data runs, live and offline: 3,320,633 records, deleted entries included, matching the MFT size Windows reports.
- **NTFS fixups are applied.** 13,601 corrupted names on one `$MFT` are now none.
- **Real file sizes.** Every file stored outside its MFT record read as size 0. The size is now read from the attribute header.
- **Extension records are merged into their file**, and long names are preferred to 8.3 aliases.
- **Renames, old name → new name.** `filename_changes` pairs each journal rename with its new name, folder and a *moved* flag: 4,107 renames on one case.
- **Correlation:**
  - Journal-only events get a full path.
  - A reused parent folder is marked `[Reused Parent]`.
  - Re-correlating rebuilds rather than duplicating rows.
  - An offline case is never correlated with the examiner's own disk.
- **Counted in records, not rows.** Parse Status reported four MFT tables added together (18 million). It now reports MFT records. An 8.3 alias is no longer a second hard link.
- **USN Journal timestamps restored.** 244,014 rows had no time.
- **The journal is collected into a readable file** rather than an alternate data stream behind a 0-byte file.
- **Faster:** live MFT insert of 1.4 million records 101 s → 51 s; offline MFT 30 s → 16 s per 200,000 records; MFT–USN correlation 322 s → 258 s.

### Registry

- **Every user's hive replays its own transaction logs.**
  - Before, all users' hives were collected into one folder, so one user's log could be replayed into another's hive.
  - Each user's files now keep their folder, and a log is replayed only into the hive its header names.
  - Two parses of the same image give identical counts in all 124 registry tables.
- **Rows name their owner** (`NTUSER.DAT[<name>]`). The analyst's name is no longer put on the evidence.
- **Shellbags:**
  - same-name items are kept apart;
  - items without a decodable name are recorded;
  - each folder carries its own write time;
  - `ShellNoRoam` is enumerated.
- **Four more hives**, COMPONENTS, DRIVERS, BBI and ELAM, are collected with their logs and carved for deleted keys and values.
- **Hive reorganisation is recorded**, so a low carved count can be read in context.
- **SAM and SECURITY are exported** on elevated live parses again.

### SRUM

- **ESE recovery:** a database left dirty is soft-recovered before it is opened, and the path taken is recorded.
- **Application names are decoded.** About 18% of timeline rows showed timestamp fragments as names.
- **Byte-identical duplicates are removed.**
- **Numbers are stored as numbers**, so totals are correct.
- **25 additional native columns.**

### Event Logs

- **617 events have their own description**, keyed by provider and Event ID. On the measured case, rows with a real description rose from 11.0% to 74.8% for System and from 33.4% to 100% for Security.
- **Each event's record number is stored**, so identical-looking events stay distinct.
- **Live timestamps are converted to UTC.**
- **Offline event logs are written again.** The parse reported success while writing no rows.
- **Paged loading:** 2.9 s → 0.30 s on one case, with sorting, search and export over every row.

### Chain of Custody

- **One record per run**, `<case>/logs/custody_<run>.json`, with its SHA-256 beside it. It covers every collection and parse. Each record holds:
  - who ran it, where and when, and with which settings;
  - each source file's size and times, how it was read, and the SHA-256 of source and copy, which must match;
  - every process, service and shadow copy Crow-Eye started or created;
  - the rows read, new and already present per artifact.
- **A case ledger**, `<case>/logs/custody_ledger.jsonl`, records every open, run, export, import, settings change and correlation. Each line carries the hash of the one before it, so an edit breaks the chain.
- **Case → Chain of Custody…** shows each record with an integrity badge, every source's verdict and the ledger.
- **Shadow copies:**
  - a snapshot Crow-Eye creates is deleted when the run ends;
  - existing snapshots are never touched;
  - the setting that forbids snapshots works.
- **File headers are checked** for hives, logs, event logs, SRUM, Prefetch, LNK, Jump Lists, `$I` and `$MFT`.
- **Image integrity:** an E01 that holds only part of its disk is a pre-flight warning.
- **Nothing is written to the target's system drive.** Crow-Eye warns when the case folder is on the drive being examined.

### Parse Status and Forensic Image Diagnostics

- **Ten outcomes per artifact.** *Source not found* and *feature disabled* are not failures; a machine without an artifact is a normal machine.
- **The Parse Status Report** appears after each parse and from **Case → Parse Status Report…**. Each run shows its records read, new and already in the case. Failed and partial rows expand to the error and its traceback.
- **Why empty?** on every empty table names the artifact, database and recorded reason.
- **Forensic images are checked before extraction:**
  - formats are identified by content, and each partition's boot sector is read, BitLocker included;
  - mistakes and problems are named with the fix: a later segment chosen, segments missing, a folder instead of an image, an encrypted volume, no Windows installation;
  - errors stop the run, and warnings ask before continuing.
- **The image window is redesigned:** setup on the left, the run on the right, and the Windows partition pre-selected.

### Re-parsing Adds Only What Is New

- A second live parse of the same machine used to duplicate or drop data:
  - Amcache stored every row twice;
  - the MFT child tables were plain inserts;
  - Event Logs and Browsers dropped their earlier rows.
- Every parser now stores only rows the case does not hold, through one shared writer.
- On a second parse of the same evidence: Amcache 0 new of 6,235; MFT 0 new of 1,208,321 records; Event Logs 0 new of 70,895, with earlier events kept.

### Collection and Parsing

- **Administrator rights:** before a parse that needs rights, Crow-Eye offers *Restart as Administrator*, *Run anyway* or *Cancel*. After one Windows refused, a single pop-up names what was refused.
- **Cancel stops everything:** queued parsers are dropped, and running ones are ended with their child processes. A cancelled run still leaves its custody record.
- **Every subprocess call has a timeout.** A hung parser could hold a live Parse All indefinitely.
- **A live checklist** in the parsing dialog: status, records, time and warnings per artifact.
- **Offline Importer:** *Select Files* collects only the chosen files, *Cancel* keeps what was copied, and EVTX, SRUM and LNK are read from Crow-Claw collections.
- **Parse automatically after collection**, a new setting under **Settings → Parsing**.
- **Faster:** registry offline parse 153 s → 84 s; LNK and Jump List walk 30.6 s → 18.1 s.

### Loading and Responsiveness

- **No feature opens on half-written data.** 39 features are held while a parse or load runs.
  - Another parse or case switch is refused with what is running.
  - Views offer **Open when ready**.
- **The loading window no longer blocks the application.** Its progress bar always moves and shows elapsed time, and progress is mirrored on the taskbar.
- **Dashboards no longer freeze the window:** the longest stall on the measured case is 172 ms. A timeline day click went from 70 s to 3.1 s.
- **Tables are filled once per case open**, so rows no longer land in the wrong place.

### Case Logging

- **Logs per case** under `<case>/logs/`:
  - a combined log;
  - one log per component (parsers, timeline, correlation, Eye, UBA, semantic mapping, Offline Importer, Crow-Claw, image parsing);
  - `console.log`, which captures the output the windowless build used to discard.
- **Settings → Logs** lists every log, **in colour**, with a level filter, find and follow.

### Anatomy

- **The anatomy pages ship with Crow-Eye** (13 pages) and open in an in-app viewer, with no internet needed.
- **Every User Activity table has its own section:** where the data lives, its format, which timestamp exists, and what the table proves.

### User Behavior Analytics

- **Behaviours: 53 → 81.**
  - **Sign-in:** failed logons, plus Winlogon sign-in and sign-out notifications.
  - **Browser rules (25):**
    - visits by site category;
    - web searches;
    - downloads graded by risk;
    - inferred uploads, marked as inferred;
    - risky extensions;
    - stored secrets, counted, never read;
    - history gaps;
    - chat applications and wallet extensions.
- **Sign-in sessions are rebuilt** by Logon ID. A session with no sign-out has no invented duration.
- **Files, not journal records:** "N files were created" counted every journal record, about 3.4 times the files.
- **Collected cases are no longer read as the examiner's activity.**
- **A Sign-ins view and a day rail** across the whole case.

### Eye AI

- **`query_user_behavior`** runs the UBA rules once per case and answers for any day, range or user, with the evidence behind each event. Tools: 31 → 32.
- **Browser knowledge:** a knowledge file, schema reference and retrieval keywords.
- **Setup in four steps.** An API key is stored only after its connection test passes.
- **The Eye's logs** go to the case's `eye.log`.

### Correlation Engine and Timeline

- **Large cases run.** One 3.8-million-row MFT feather needed about 18 GB of memory on a 15 GB machine. Feathers now stream, using about 2.1 GB on that case.
- **Semantic mapping finishes:** 138 s → 86 s on a 105,309-match wing, with identical labels. **Settings → Semantic Mappings** sets its threads, prefilter and chunk size.
- **Stop works**, inside semantic mapping too, and the run keeps what it found.
- **A stopped or unfinished run still has a Summary**, with statistics and charts, marked **CANCELLED** or **NOT FINISHED**.
- **Correlation Engine 1.8.0:** the full test pipeline 3,968 s → 2,278 s, with identical matches.
- **Wing conditions** named MFT/USN columns that do not exist, so the mass-delete and ransomware rules never fired. Use **Update default wings**.
- **Matches by Feather counts every feather.**
- **Dynamic Linking statistics:** a window shows what was linked, by source, category and table.
- **Timeline:**
  - a Browser lane;
  - LNK and Jump List lanes drawn;
  - the MFT/USN lane covers all its rows;
  - labels hidden when crowded.

### Interface

- **GUI and UI enhancements across the application:** Settings, Database Search, the Correlation Engine, Crow-Claw, the Offline Importer, Forensic Images, Row Details and the loading dialog have a refreshed, consistent design.
- **Colour that carries meaning is kept:** status, score and severity.
- **Standard columns are colour-coded** in every artifact table: times, paths, hashes, users, sizes, names and IDs.
- **Bundled fonts** (Barlow Semi Condensed, JetBrains Mono) and **one scroll-bar style** everywhere.
- **Row Details** groups fields by kind, with a filter, *Copy all* and *Export* (TXT, CSV, JSON).
- **A busy notice** says when a click lands while Crow-Eye is working.
- **Settings, the Eye, UBA, Dynamic Linking and the Correlation Engine** have their own taskbar buttons.

### Bug Fixes

- **Offline and image LNK and Jump List parsing failed every time.**
- **The Eye did not open**, raising `NameError`.
- **A live Parse All could sit in the browser stage for 40 minutes.**
- **MFT ended "Partial, exit code 1"** because 24 invalid extension records rolled back the whole merge.
- **A purged USN journal range ended the volume's parse.**
- **ShimCache reported "Failed"** when every entry was already in the case.
- **Opening a case broke the next correlation** by closing the engine's database connection.
- **An exception inside a Qt slot no longer closes the application.**
- **The USN parser disabled application-wide logging.**
- **The Parse Status report showed plain white table headers.**

### Known Limitations

- With browser data from more than one source in a case, SIDs are left empty: a collected SOFTWARE hive cannot be tied to its source.
- On offline and image cases, browser path columns point into the case folder. The part after `Users\` is the original location on the evidence drive.
- Hives collected before this version have no owner folder and stay labelled `NTUSER.DAT[1]`. Re-collect to name the owner.
- A stopped correlation keeps only the semantic labels found before the stop.

### Compatibility and Upgrading

- **Existing cases are not modified**, and they open as before.
- **Parse the evidence into a new case** to apply the MFT, browser, registry, SRUM and event-log fixes. A re-parse into an existing case adds only new rows, so rows produced by the earlier version remain.
- **Correlation:** use **Update default wings** in existing cases.
- **New settings:**
  - Settings → Parsing → *Parse automatically after collection*;
  - Settings → Semantic Mappings → *Semantic mapping engine*.
- **Updating:** from 0.13.0 the update installs as an incremental patch; older versions take the full installer.

### Measured Against 0.13.0

| Measure | 0.13.0 | 0.14.1 |
|---|---:|---:|
| Visualization dashboards | 0 | **6** |
| Browser tables | 0 | **37** |
| Modes that parse browsers | none | **live, offline, image** |
| Renames recorded old → new (one case) | 0 | **4,107** |
| Copies verified against their source | none | **every copy** |
| Shadow copies Crow-Eye created, left on the target | all | **none** |
| Rows stored again by a second parse of the same machine | all (Amcache, MFT) | **none** |
| Registry hive types carved for deleted keys and values | 6 | **10** |
| Written explanations for empty tables | 0 | **86** |
| Features held during parsing and loading | 0 | **39** |
| User Behavior Analytics behaviours | 53 | **81** |
| Eye forensic tools | 31 | **32** |

---

## Version 0.13.0 — Registry Depth & Timeline Coverage Release

**Release date:** 2026-09-05

> **For the installed build:** the update, rollback and version-choice flow is unchanged since 0.12.7 — background download, install on close, and **Settings → Updates** for rollback or installing any published version. This release changes what Crow-Eye parses and reports, not how it updates itself.

**Baseline:** **v0.12.7**, the previous release. Every figure below was measured against that tree.

Two themes. The registry is now read as a **file** as well as through the running system, which reaches keys the live API will not return, the free space where deleted keys and values still sit, and two structures a tree walk cannot see at all — registry tables go from 29 to 81. And the artifacts the parsers already collect now reach the rest of the application: the Timeline plots 133 time columns where it plotted 53, Database Search resolves each artifact to its own database, and the Eye gains a chronology tool that sweeps every database in the case.

| | v0.12.7 | 0.13.0 |
|---|---:|---:|
| Registry tables | 29 | **81** |
| AmCache tables | 17 | **29** |
| Timeline artifact types / time columns / databases | 13 / 53 / 8 | **17 / 133 / 11** |
| UBA behaviours | 40 | **53** |
| Eye forensic tools | 30 | **31** |
| Default Wings | 10 | **11** |
| Test files in this repository | 59 | **68** |

---

### The registry read as a file, past the ACL

A live parse reads the running registry through `winreg`, which is the right way to reach the merged view, volatile keys, `CurrentControlSet` and the redirected 32-bit view — none of which exist in a hive file. Some keys, though, are denied to `winreg` even for an elevated administrator, and the API returns nothing rather than an error that distinguishes denied from empty.

- Measured on a live machine, elevated: walking `HKLM\SYSTEM\CurrentControlSet\Enum\USB` through `winreg` reaches **110 keys**; the same hive read as a file yields **868**. The device `Properties` subkeys are among those denied, and they hold the FILETIMEs recording when a USB device was last connected.
- Crow-Eye already had two ways through, and the registry parser could reach neither: `crow_claw`'s file accessor (standard copy → Volume Shadow Copy → raw disk) and the `SeBackupPrivilege` + `NtSaveKeyEx` export used for `HKLM\SAM` and `HKLM\SECURITY`. Both are now available to it. It falls back through them in order and records which one it used.
- **The evidence is never written to.** The hive file is copied out and the copy is what gets read; the copy's SHA-256 is recorded with the parse, so the case itself carries the proof rather than a test.
- **Every hive reader replays the transaction logs.** A hive Windows has not finished writing keeps its most recent changes in `.LOG1`/`.LOG2`, and replaying them onto a working copy is what makes the read reflect the state the machine was in. The offline registry parser did this; AmCache, ShimCache, SRUM, the SECURITY hive reader and the user-identity reader each opened the raw file. The replay is now done once per hive and shared by all of them.
- **A parse can decline to create a Volume Shadow Copy.** Acquisition wants one made if none exists; a parse should not have to write to the machine holding the evidence in order to read it. That choice now belongs to the analyst rather than the accessor.

### Deleted keys and values, class names, and key security

Deleting a registry key does not erase it. Windows flips the cell's size field from negative to positive, marks the space free, and moves on; the signature, the name, the timestamp and the pointers remain until something allocates over them. Walking the registry *tree* cannot see any of it.

Crow-Eye now walks the hive's **allocator** as well as its tree, and records what only that pass reaches:

- **Deleted keys and values.** On the hives this was written against, **1,451 keys and 6,347 values** sat in free space in `SOFTWARE` alone. They land in `registry_carved_keys` and `registry_carved_values`, with the time still attached where the record carries one.
- **Class names.** An `nk` record can carry a second string beside its name, in its own cell, and it is where the four keys under `Control\Lsa` keep the machine's boot key. Most registry viewers do not render the field. It is now in `registry_class_names`.
- **Key security.** Owner, group and DACL, from the shared security descriptors a hive stores once and points many keys at (`registry_security_descriptors`). The SACL is deliberately not requested: it needs a privilege that, if refused, fails the whole call rather than that one part.
- **Every row recovered from free space is marked as such**, in a `record_state` column present in each table that can show one, so an analyst reading any table can tell a carved row from a live one without knowing which table means what.
- A hive is compacted from time to time, which rewrites its free space, so the parser also records **how much recoverable history the file still holds** — absence of carved records is then a measurement rather than an implication.

### Nineteen keys that nothing was reading

Publishing an article listing every registry key Crow-Eye opens made the opposite question answerable — what does it not open — and **nineteen keys** came back that hold real data on a reference system.

- **Explorer's `StartupApproved` records whether each autostart entry is allowed to launch.** Six of ten HKCU `Run` entries on the reference system are disabled, which `AutoStartPrograms` now reports alongside the entry itself.
- The rest arrive as **ten new tables** — `app_paths`, `app_permissions`, `hid_devices`, `network_cards`, `safe_boot_services`, `SecurityPosture`, `shared_dlls`, `startup_approved`, `system_configuration` and `zone_map`. Nineteen keys make ten tables because `StartupApproved` is read in both HKLM and HKCU, seven keys aggregate into `system_configuration`, and three more into `SecurityPosture` — which also reads one of those seven, `Session Manager\Power`. The other new registry tables come from the hive-structure pass above and from accuracy work that had not yet reached a release: **52 new registry tables in a parsed case since v0.12.7, 29 → 81**, with nothing removed.
- The collectors take the *reader* as an argument, so the live parser passes its `winreg` readers and the offline parser its hive readers, and **the two produce the same rows from the same code**. A key absent on a given Windows build produces a shorter list, never a failed parse. Every new table is listed with the key it reads in the appendix at the end of this section.

### Shellbag timestamps are converted with the evidence machine's bias

A DOS date/time — the format Shellbags and shell items store — carries no timezone. It is the **evidence machine's** wall clock, and labelling it UTC relabels a local reading rather than converting it.

- The parse now takes the evidence machine's UTC bias and converts with it, so the value becomes a real UTC moment.
- Where the bias is not known, the local reading is returned **unchanged and recorded as local** rather than given a zone it does not have. Not knowing is something the case can now state.
- Shellbag times in a case parsed by an earlier version were stored as local time under a UTC label; re-parsing the evidence produces the corrected value.

### AmCache records what the hive actually holds

- **17 → 29 tables.** Every column is a registry value name *observed* in a real `Amcache.hve` rather than inferred from documentation, and the comment above each table records how many entries that subkey held on the reference system.
- **`key_last_write` is captured** — the moment the Compatibility Appraiser wrote the entry. It is a bound rather than an event time, and how much ordering it supports differs per table because the Appraiser writes in batches: all 373 `Mare` entries share one timestamp, 90% of 445 driver binaries share one, while `InventoryApplicationFile` has 1,086 distinct times across 5,212 rows. The notes on the column say so.
- **`DeviceCensus` and nine subkeys that were empty on every available system now use a name/value shape** — `WHERE name = 'AADDeviceId'` — rather than a fixed column list. `DeviceCensus` alone carries 237 distinct value names across 16 entries and Windows adds more each release, so a hand-written column list is stale on arrival. Anything Microsoft adds next lands in `UnknownSubkeys` rather than being dropped.
- **AmCache's dates are locale-formatted text in at least three shapes**, and are now normalised on the way in — which is also what lets AmCache appear on the Timeline. The twelve new tables are listed in the appendix.

### The ShimCache trailing blob is decoded

The data blob at the end of a ShimCache record is an **array of 12-byte slots**, each `(tag, type, value)` as three little-endian DWORDs. Every blob length on 165 live records was a multiple of 12.

Only the tags the bytes established are named, each checked against something read independently of the cache:

- **The executable's machine type** agreed with the PE header of the file on disk on **296 of 300** files that still exist; the four disagreements are files replaced since the cache recorded them, which is the artifact being right rather than the decode being wrong.
- **An operating-system-binary flag**, 164 of 165 against "path under `C:\Windows`", where the single exception is a third-party driver package staged in `DriverStore` — the flag is right and the path was the imperfect proxy.
- The remaining tags sit at 94–97% correlation, close enough to the base rates to be coincidence. They are recorded and left unnamed.

### One map decides what the Timeline plots

The map deciding what the Timeline plots lived in two files that had drifted apart: one filed Shellbags under `Shellbags` and the other under `ShellBag`; one had DAM and USB storage and the other did not; one carried `UserAssist.focus_time`, which is a duration rather than a time. There is now one map, `timeline/data/artifact_map.py`, and both halves of it are required for an artifact to appear.

- **53 → 133 mapped time columns, 13 → 17 artifact types, 8 → 11 databases.**
- **AmCache plots for the first time.** Its dates are locale text (`MM/DD/YYYY …`) and SQLite's `datetime()` returns NULL for those rather than raising, so the lane drew nothing; normalising them on ingest fixes it.
- **Windows Event Log coverage is no longer a handful of event IDs.** 65 significant IDs are mapped by name, and the remaining records are reachable rather than absent.
- **Deleted-file activity, `$FILE_NAME` times and filename changes** from the MFT/USN correlation now plot, as do user accounts, network profiles and app permissions.
- **A registry key's write time is drawn as an upper bound**, not an event time — writing any value under a key updates the whole key. Those columns are labelled as bounded (`≤ T`) in the lane, the tooltip and the detail view, and can be switched off so a timeline reads as exact times only.
- **`parsed_at` — when Crow-Eye ran — is bookkeeping and cannot be plotted as evidence** anywhere.
- DAM, Scheduled Tasks and registry changes have their own colours; the renderer's palette is kept in step with the map the shipping timeline draws from.

### Database Search resolves each artifact to its own database

- **Each entry in the search tree now searches the database that holds it.** The resolver consulted a name map before the table signatures, and `Log_Claw.db` was listed there for almost everything, so five entries named after registry and LNK artifacts offered the three Windows Event Log tables. Signatures decide now.
- **Imported evidence can be searched.** Imported and custom databases were discovered and enhanced with their table lists, then dropped before reaching the tree, because the tree was built from five hand-written category lists. Databases are grouped by the category each one already carries, which `DatabaseManager` had been setting all along.
- **One read per physical file.** Six logical names resolve to the single `Log_Claw.db`; the search now reads it once, reports each hit once, and no longer spends five other databases' share of the per-database result cap on duplicates.
- **The timestamp detector reads the Timeline's map** instead of guessing from column names, and no longer treats `account_expires` and `account_created` as counters because "account" contains "count".

### Eye: chronology, and knowing what the model can do

- **New tool — `query_timeline`.** One chronological sweep across every database in the case, driven by the same map the Timeline plots from. It needs no correlation run and no embedding server, and it replaces a per-database `query_database` walk in which any database the model does not think of is simply missing from the answer.
- **Sealed chronology answers record what was searched.** The window and the artifacts reached are part of the provenance, because "nothing happened then" is a claim about coverage; without it an absent database cannot be told from an empty one. The exact-versus-bounded split is sealed too, so a key's upper bound cannot be used to support "X happened at T".

### User Behavior Analytics — 40 → 53 behaviours

- Thirteen new rule-driven behaviours, chiefly around registry-recorded activity.
- **A bag's view kind is stated where it is known.** Windows files an Explorer window's view settings separately from a common file dialog's, and the parser records which, so the caveat is kept only where the case genuinely cannot tell.
- **A key write time is phrased as a bound** in the narrative, for the same reason the Timeline labels it as one.
- The coverage panel names the new registry artifacts rather than showing the bare table name.

### Correlation: rules, feathers and run records

- **Semantic rules keep every declared field.** Rules were rebuilt by hand-listing constructor arguments, so `technique_id`, `tactic`, `rule_type`, the multi-indicator flags and the advanced-rule blocks were parsed and then discarded. Rules are now built through the same path that declares them, and `disabled` is read from a field that exists, so switching a rule off works.
- **Time-window queries keep one timezone convention.** Timestamps inside the time-based engine are naive UTC; converting to and from Unix seconds through the standard library's defaults reads a naive value as local, and asking for an aware one yields a value that cannot be compared against the window. Both conversions now go through helpers that hold the convention, and the reason is written where the next person will look.
- **The user column survives feather generation.** The generator dropped the last column by position to strip parser bookkeeping; the schema had moved, and `user_name` was the column being dropped from Shellbags, MUICache, OpenSaveMRU and LastSaveMRU — the column those wings correlate on. Bookkeeping columns are excluded by name now.
- **A result row is written after the numbers it describes exist**, and the two writers of that table agree on its columns.
- **Sub-threshold groups are no longer emitted by default.** `low_confidence_review_mode` defaulted to on so that nothing would be discarded silently. Nothing is silent with it off either: every dropped group is counted, a sample is kept with its identities and feathers, both are reported in the run's evidence accounting, and the log names the flag that shows them as Low matches.
- **Execution totals are derived from the result rows they summarise** rather than from whatever the caller passed.
- **Semantic evidence names what matched** — the value the analyst can see and the source it came from — instead of echoing the rule's own pattern.
- **The ATT&CK catalogue names the techniques the registry Wings cite**, so a coverage roll-up can name what it covers.
- **The cascade-tree setting is read.** The identity view's configuration import raised on every launch and the exception was swallowed.
- **Code that could never run has been removed** rather than left as a spare: Python keeps the last definition of a repeated name, and one of the dead copies was a `query_identities_by_anchor_time` that ignored the time window the live one honours.
- **A new default Wing: Security Control Tampering** (10 → 11 rule packs shipped).

### Wings validate against the artifact types they name

A wing's `anchor_priority` is the order in which it prefers to anchor a correlation, and anchor selection matches those entries against the artifact types of **the wing's own feathers**. Validation compared them against a list of 17 coarse categories instead (`Registry`, `Logs`, `Persistence`), so a wing naming a concrete type — `SecurityLogs`, `ShellBags`, `AutoStartPrograms`, `SystemConfiguration`, `SystemLogs` — was rejected before it started, and a rejected wing looks on screen like a wing that found nothing.

- Anchor priority is now checked against the wing's own feathers, and an entry that matches nothing is a **warning rather than a refusal**: a preference that cannot apply is inert. All eleven shipped Wings run.
- **Eleven artifact types reached the artifact detector under their table names only.** The sixteen registry tables added this release arrived as `startup_approved` and `zone_map` while the feather generator and the Wings use the CamelCase artifact type (`StartupApproved`, `ZoneMap`). Both forms are registered now, so the Feather Builder offers them.
- **Each identity wing writes one result row.** The row is created when the wing starts and updated when it reports; the identity engine now records which row it streamed into, so the report updates that row rather than adding a second copy of it.

### Changes that affect a case correlated by an earlier version

Three changes alter how findings from an earlier version read. Existing cases are never modified — they are read correctly by 0.13.0 — but a case correlated before this release should be re-read with these in mind, and re-correlating it is the way to get the new definitions applied.

- **What counts as a match.** `minimum_matches` meant "the feathers that must corroborate" in the wing schema and in the validator, and "total feathers" in both engines, so a wing saying `1` accepted a single feather and corroborated nothing. There is now one definition of the floor — one feather to observe, plus `minimum_matches` to corroborate, never below two — and every engine asks for it. A run made by an earlier version therefore contains single-feather rows that this release would not emit.
- **What a confidence score means.** With weighted scoring off, the score was the number of feathers a match spanned, written into the field consumers read as a normalised 0–1 value and judge against the 0.7 / 0.4 / 0.2 thresholds, so a match could render above "Confirmed" on a raw count. The score is now normalised; the count is still reported, under a name that says what it is.
- **Match counts recorded per identity wing.** Execution totals are the sum of a run's result rows, and an identity wing's row was written twice, so totals recorded by an earlier version count each identity wing's matches twice. A case opened in 0.13.0 is read correctly without being rewritten.

### A multi-wing run reads each feather once

- **Results are built once, when the run finishes.** Each completed wing used to rebuild the unified identity view from the database — every match of every wing so far, re-read and re-parsed on the interface thread — while the next wing was already running. Wings now report as they finish and the results are assembled once, at the end.
- **A feather is read once per run, not once per wing.** Each wing executes in its own pipeline run, so each re-opened every feather it names and re-derived every identity, and the shipped Wings share feathers heavily (`mft_usn` appears in eight of eleven). A run-scoped cache keyed on the feather file's identity rather than its path does that work once and hands each wing its own copy. A feather rewritten mid-run is never served from the previous contents, and the cache reports what it reused in the execution log.
- **Results start loading the moment the run ends.** The "Execution Complete" notice ran its own event loop, so the signal that builds the Results Viewer fired only after it was dismissed. The notice no longer blocks, and the results load underneath it with the same "Loading identity data…" progress the load-from-database path uses.
- **One wing is ticked when a pipeline loads — the widest one.** Every wing used to arrive checked, so pressing Execute on a default pipeline ran all eleven. The default is the wing drawing on the most feathers (Execution Proof, with 14); **Select All** is one click away.
- **The Identity engine is the default.** The pipeline default was the Time-Window engine while the Execution tab's dropdown said Identity-Based, so which one ran depended on whether a pipeline had been loaded. A new pipeline — including the one a new case creates for itself — now says `identity_based`, and the dropdown resolves its default by name rather than by position in a list whose order is not a contract. **Pipelines you already have are left alone:** a saved pipeline naming an engine keeps it, and one saved before the field existed still reads as time-window, because changing that would alter how an existing case runs.
- **The Correlation Engine opens on Pipeline Manager**, rather than reopening wherever the last session stopped. The explicit **Load Session** action still restores the tab it recorded.

### The Wing Breakdown says what happened to each wing

- A **Status** column — Completed, Failed or Skipped — with the wing's own error or skip reason in the tooltip, so a wing that could not run does not read as a wing that found nothing.
- Each wing's **own** duration rather than the pipeline run's wall clock, so a live run and the same run read back from the database agree.
- Wings are numbered once across the run; the numbering used to restart inside each execution.
- **The header no longer clips its own labels**, and a wing's full name is shown rather than elided. A stylesheet on the surrounding frame was being inherited by the table inside it — a `QTableWidget` is a `QFrame` — which pushed the header into its own border.

### Eye-Describe: every section addressable, every byte map drawn from a real artifact

The anatomy pages at **crow-eye.com/Eye-Describe** take each artifact apart byte by byte. They are part of the product but not part of the download: they are live on the site, and they are what the Anatomy button in the application opens.

- **Every section is addressable — 130 of 130.** `registry_anatomy`, which documents UserAssist, BAM and DAM, RecentDocs, TypedPaths, WordWheelQuery, USBSTOR, MountedDevices, TaskCache and MUICache, had eleven sections, five sub-headings and no ids, so nothing could link into it and a search for "UserAssist forensics" had nowhere to land. Slugs are named for the artifact (`#userassist`, `#bam-dam`, `#usb-devices`) rather than for the phrasing of a heading.
- **The hub is an index rather than a card wall** — a 23-row artifact table saying what each artifact records and where it is taken apart, with the registry artifacts pointing at the sections that document them, and the two long-form guides (the boot process, and the registry's own internals) reachable from the front door.
- **A page that names a structure another page dissects says so.** Cross-page references went **14 → 22**, and the link check now matches single-quoted `href`s as well as double-quoted ones.
- **The byte maps are drawn from real artifacts, not hand-written hex.** Four pages carry a live map — AmCache, Registry, ShimCache and Shellbags — and three of them are regenerated from the machine's own hive by their own generator, so the page cannot drift from the artifact. A test runs each generator and fails if the committed page moves.

### An Anatomy button above every documented table

An examiner reading a table of Shellbag rows had no route from the row in front of them to what that row is.

- **51 tables across 11 artifact pages** carry a button that opens the Eye-Describe explanation at the section describing their own records, rather than at the top of a page.
- Only tables a page genuinely documents get one; a button that landed on a directory instead of an explanation would teach an examiner to stop trusting it.
- The anchors are a contract with the site, and a test checks every one of them against the pages themselves, so a section renamed there cannot quietly break a button here. They are the ids the addressability pass created, which is why the two halves ship together.

### Fixes

- **The five forensic-image parsing strategies (E01 and the rest) load.** They were imported under a bare module name with no package, so the import ladder inside each one fell through to an absolute branch that could not resolve. They are imported as a package now, and a test loads all five.
- **Parsing in a separate process reports to the loading screen.** `print()` from a spawned process reaches nobody, because the dialog captures stdout in the parent; those log lines are forwarded through the same progress channel the rest of the run uses.
- **Registry tables are filled by column name rather than by position**, so a schema change cannot reorder what an examiner is reading.

### Under the hood

- **59 → 68 test files in this repository.** The correlation engine's own suite (another ninety-odd checks) is not published: its fixtures carry case state, so `correlation_engine/tests/` stays out of the repo. The ones here are mostly the uncomfortable kind — that both registry parsers agree on *content* rather than on row count, that every decoded value matches something read independently of the artifact, that no GUI column is written by nothing, that a semantic rule can actually fire, that a parser's console output survives a `cp1252` terminal, and that the Timeline's map and the databases agree.
- **`docs/changing-a-parser.md`** — the canonical procedure for changing or adding a parser, including the places a new table has to be registered or its rows are written and never displayed.
- The README architecture diagram shows **dirty-hive replay**: transaction logs applied to a working copy, so a hive Windows had not finished writing is read in the state it was in.


### Appendix: what 0.13.0 added, key by key

Counted from the shipped code at both tags: **53 new `CREATE TABLE` statements**
across the registry parsers and **12** in AmCache. The 29 → 81 figure quoted
above counts the tables a parsed case ends up holding; this counts the table
definitions that are new since v0.12.7 — one of the 53 is not exercised on the reference system, which is why a parsed case gains 52. Paths are relative to the hive root —
`HKCU\` marks the per-user ones. Every key each table reads is documented in
`configs/knowledge_base/registry_knowledge.md`.

#### Autostart, execution and scheduling

| Table | Key | What it records |
|---|---|---|
| `startup_approved` | `CurrentVersion\Explorer\StartupApproved` (HKLM + HKCU) | Whether each autostart entry is **allowed to launch**, and when it was switched off. A Run value is a request; this is the answer |
| `safe_boot_services` | `Control\SafeBoot\{Minimal,Network}` | What still starts in Safe Mode — the boot used to clean a machine, which is why persistence gets placed here |
| `app_paths` | `CurrentVersion\App Paths` | How a bare command name resolves to an executable, from the key's default value |
| `ScheduledTasks` | `SOFTWARE\Microsoft\Windows NT\CurrentVersion\Schedule\TaskCache` | Registered tasks, their actions and their triggers |
| `CompatibilityAssistant` | `HKCU\Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Compatibility Assistant\Store` | A value name here is a program that ran |
| `RecentApps` | `HKCU\Software\Microsoft\Windows\CurrentVersion\Search\RecentApps` | Per-user program execution; absent on some builds |
| `FeatureUsage` | `HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\FeatureUsage` | Explorer's own per-program counters |

#### User activity and Explorer

| Table | Key | What it records |
|---|---|---|
| `explorer_advanced` | `HKCU\…\Explorer\Advanced` | `ShowSuperHidden=1` is off by default — switching it on means somebody went looking for protected OS files |
| `file_exts` | `Explorer\FileExts\<.ext>` | `UserChoice\ProgId` is the association the **user picked**, which outranks the machine default |
| `cid_size_mru` | `Explorer\ComDlg32\CIDSizeMRU` | Applications that opened a common file dialog, `position` 0 most recent |
| `MountPoints2` | `HKCU\…\Explorer\MountPoints2` and `…\Map Network Drive MRU` | `##server#share` entries prove this user mounted that remote share |
| `OfficeDocuments` | `HKCU\Software\Microsoft\Office` | Files opened, and files the user **enabled content** for |
| `ApplicationArtifacts` | `HKCU\Software\` — `SimonTatham\PuTTY` (Sessions, SshHostKeys), `Martin Prikryl\WinSCP 2\Sessions`, `WinRAR`, `7-Zip`, `Sysinternals`, `TeamViewer`, `FileZilla Client`, `RealVNC` | Host names and file paths left behind by remote-access and archive tools |
| `regedit_lastkey` | `Applets\Regedit` | The key this user last had selected in regedit, plus saved Favorites |
| `programs_cache` | `Explorer\StartPage2` | Start-menu program list as a shell-item blob; presence and size only |
| `printer_connections` | `HKCU\Printers\Connections` | Network printers this user attached; the subkey encodes `,,server,printer` |

#### Network and remote access

| Table | Key | What it records |
|---|---|---|
| `NetworkProfiles` | `SOFTWARE\Microsoft\Windows NT\CurrentVersion\NetworkList`, both subtrees — `Profiles` and `Signatures\Unmanaged` | One row per network: name, category, dates, gateway MAC and DNS suffix, joined on `ProfileGuid`. Flattened into one row-per-value table the two halves never meet |
| `network_adapters` | `Control\Network\{4d36e972-…}` | Adapter GUID to the name shown in `ncpa.cpl`, so an interface GUID elsewhere in the case can be named |
| `network_cards` | `Windows NT\CurrentVersion\NetworkCards` | The adapter inventory by installation index — names cards that no longer have an interface |
| `NetworkShares` | `SYSTEM\CurrentControlSet\Services\LanmanServer\Shares` | Shares this machine offered |
| `RDPClientMRU` | `HKCU\Software\Microsoft\Terminal Server Client` | **Outbound** RDP — servers this user connected to, with the username hint |
| `rdp_tcp` | `Control\Terminal Server\WinStations\RDP-Tcp` | A changed `PortNumber` hides RDP from a port scan; `UserAuthentication` 0 disables NLA |
| `dnscache_parameters` | `Services\Dnscache\Parameters` | `ServiceDll` should be `dnsrslvr.dll`; a replacement is a svchost-hosted load point |

#### Devices and storage

| Table | Key | What it records |
|---|---|---|
| `hid_devices` | `Enum\HID` | Human interface devices — keyboards, mice, and anything presenting itself as one |
| `device_classes` | `Control\DeviceClasses\{GUID}` | Device arrival per class; only the disk, volume, storage-adapter and USB class GUIDs |
| `wpdbusenum` | `Enum\SWD\WPDBUSENUM` | The missing hop in USB attribution: ties a volume GUID to the device that provided it |
| `usbstor_start` | `Services\usbstor` | `Start` 4 means USB storage is **disabled**, so an empty USB history is a setting rather than an absence |
| `ConnectedDevices` | `SOFTWARE\Microsoft\Windows Portable Devices\Devices`, `Services\BTHPORT\Parameters\Devices`, `Windows NT\CurrentVersion\EMDMgmt` | Portable, Bluetooth and ReadyBoost-eligible devices seen by this machine |
| `volume_info_cache` | `CurrentVersion\Explorer\VolumeInfoCache` | Drive letter to the volume label the user actually saw |

#### Security posture and policy

| Table | Key | What it records |
|---|---|---|
| `SecurityPosture` | `Policies\Attachments`, `Control\DeviceGuard`, `Services\LanmanWorkstation\Parameters`, `Control\Session Manager\Power` | Six settings — `SaveZoneInformation`, `EnableVirtualizationBasedSecurity`, `LsaCfgFlags`, `RequireSecuritySignature`, `AllowInsecureGuestAuth`, `HiberbootEnabled` — recorded **whether or not the value is present**, with the Windows default beside it |
| `DefenderExclusions` | `SOFTWARE\Microsoft\Windows Defender\Exclusions` and the `Policies\` copy | Paths, extensions and processes excluded from scanning, and which of the two set it |
| `FirewallRules` | `Services\SharedAccess\Parameters\FirewallPolicy\FirewallRules` and `Services\PortProxy\<proto>\<transport>` | Rules as stored, and port-proxy forwards |
| `zone_map` | `Internet Settings\ZoneMap` | A host moved into Trusted Sites runs content every other zone blocks |
| `app_permissions` | `CapabilityAccessManager\ConsentStore` | Which applications hold consent for microphone, camera or location, and when each last used it |
| `windows_script_host` | `Microsoft\Windows Script Host\Settings` | Usually absent, which means enabled; an explicit `Enabled=0` is someone turning scripting off |
| `files_not_to_snapshot` | `Control\BackupRestore\FilesNotToSnapshot` | An added entry removes a file from every shadow copy taken afterwards |
| `group_policy_history` | `CurrentVersion\Group Policy\History` | Which GPOs applied, and when |

#### System identity and configuration

| Table | Key | What it records |
|---|---|---|
| `machine_guid` | `Microsoft\Cryptography` | Survives profile reimaging — the steadiest single answer to "is this the same host" |
| `active_computer_name` | `Control\ComputerName\ActiveComputerName` | The name in use **this boot**; differs from `ComputerName` after a rename with no reboot |
| `product_options` | `Control\ProductOptions` | `ProductType`: `WinNT` is a workstation, `ServerNT`/`LanmanNT` a server |
| `os_install_history` | `SYSTEM\Setup` and its `Source OS` subkeys | The in-place upgrade trail: which build the machine came from, and when |
| `system_configuration` | `Session Manager\Power`, `Nls\Language`, `Services\W32Time\Parameters`, `Services\Tcpip\Parameters`, `Windows Search\Gather`, `Explorer\Shell Folders`, `Explorer\Taskband` | Settings rather than artifacts, each decoded or left unsaid |
| `system_environment` | `Control\Session Manager\Environment` | Machine-wide `PATH` and friends — a prepended directory is a hijack primitive |
| `shared_dlls` | `CurrentVersion\SharedDLLs` | Reference counts for shared libraries; occasionally the only surviving record that a DLL was installed |
| `hivelist` | `Control\hivelist` | Backing file of every loaded hive — how you confirm the hives collected are the ones in use |
| `winevt_channels` | `Services\EventLog` and `CurrentVersion\WINEVT\Channels` | Which logs were on, and how big |

#### Hive structure — no key path, read from the file itself

| Table | Source | What it records |
|---|---|---|
| `registry_carved_keys` | free space (`nk` cells with a positive size field) | Keys unlinked from the tree and still in the file |
| `registry_carved_values` | free space (`vk` cells) | Values the same way, with the time where the record carries one |
| `registry_class_names` | the `nk` class cell | The second string a key can carry — where `Control\Lsa` keeps the boot key |
| `registry_security_descriptors` | the hive's shared `sk` cells | Owner, group and DACL, with the count of keys sharing each descriptor |
| `registry_key_times` | every `nk` last-write time | The write times themselves, as bounds rather than event times |
| `registry_value_changes` | tree walk vs allocator walk | Values that differ between what the tree reaches and what the file holds |
| `registry_hive_state` | the hive header and log files | Whether the hive was dirty, which transaction logs were replayed, and how much free space remains to carve |

#### AmCache — 12 new tables (17 → 29)

Every column is a value name observed in a real `Amcache.hve`. Each table is
named for the `Root\` subkey it reads, bar the two carving tables, which come
from the hive's free space.

| Table | What it records |
|---|---|
| `InventoryApplicationAppV` | App-V virtualised application packages |
| `InventoryApplicationDriver` | Drivers an installed application brought with it |
| `InventoryApplicationFramework` | Runtimes and frameworks an application depends on |
| `InventoryDevicePci` | PCI devices by vendor, device and subsystem id |
| `InventoryDeviceSensor` | Sensors present on the machine |
| `InventoryMiscellaneousWAMAccounts` | Web Account Manager accounts — cloud identities bound to the machine |
| `InventoryAcpiPhatHealthRecord` | ACPI platform health records |
| `InventoryAcpiPhatVersionElement` | ACPI firmware component versions |
| `DriverPackageExtended` | Driver packages, one row per registry value |
| `MareBackupApps` | The Appraiser's backup application list — hash and SID state, 85 entries on the reference system |
| `AmcacheCarvedKeys` | Keys carved from the hive's free space, marked as carved |
| `AmcacheCarvedValues` | Values the same way |
---

## Version 0.12.7 — Correlation Correctness & Provenance Release

**Release date:** 2026-08-08

This release fixes a **correctness bug in MFT ↔ USN correlation that could attribute a deleted file's journal history to a different file**, and removes a long-standing source of timeline confusion by giving the parser's own bookkeeping timestamp a single, unmistakable name. Both change what Crow-Eye reports on a case, so read the two sections below before working an existing investigation. Alongside them, the Eye now determines — and tells you — whether the model you selected can actually call forensic tools, and the installed build gains a rebuilt update, rollback and version-choice flow.

### 🔗 Fixed: MFT ↔ USN correlation was joining on the wrong key

Correlation matched a journal event to an MFT record using **only the record number**. That is not an identity.

- **The sequence number was discarded.** NTFS reuses an MFT record when the file occupying it is deleted, incrementing the record's sequence number to mark that it now means something else. Matching on the record number alone attached the **deleted file's journal events to whichever file later inherited its record** — a complete, confident-looking timeline for the wrong file, with nothing to indicate anything was wrong. Correlation is now keyed on the full file reference (record **and** sequence number).
- **The volume was ignored.** An MFT record number is unique per volume, not per machine, so record 5000 on `C:` was merged with record 5000 on `D:` — two unrelated files collapsed into one row, each one's timestamps attributed to the other. Every join, lookup and correlated row now carries the volume letter.
- **Reconstructed paths could cross disks.** Path rebuilding followed parent record numbers without regard to volume, splicing one disk's directory tree into another's.
- **Journal-only activity was silently dropped.** Correlation walked MFT records, so an event whose file has no MFT record was discarded — and the "has MFT record" column was hard-coded to say it did. A file created and deleted between two collections leaves **no MFT record at all**; the journal is the only place it ever existed. Those events are now kept and marked `JOURNAL_ONLY`.
- **The name the journal recorded at the time of the event is now stored** (`usn_filename`, plus the file reference and security ID). The difference between that name and the name the MFT holds now *is* the rename evidence — it was being fetched and thrown away.
- Correlated rows now also carry file extension, size, in-use state and alternate-data-stream counts, and the "standard information present" flag reports the real answer instead of always saying yes.

**What this means for existing cases.** A case correlated by an earlier version holds rows produced by the broken match. On first open, Crow-Eye **detects that and rebuilds the correlated table**, telling you on the loading screen that it is doing so and why. Nothing is lost: the correlated database is derived entirely from the MFT and USN databases in the case folder, which are never modified. Leaving the old rows in place would have meant known-wrong correlations sitting alongside correct ones with no way to tell them apart.

### 🕒 Changed: one name for the parser's own timestamp — `parsed_at`

Every parser records **when Crow-Eye parsed the artifact** next to each row. That column shipped under four different names, and in the Registry tables it was called `timestamp` — which reads, to any analyst, as the time the activity happened. It was worse than cosmetic: `timestamp` was ranked as a *real activity* time, so the Correlation Engine and the Timeline could anchor findings on the moment Crow-Eye ran.

- All parsers — live and offline — now write **`parsed_at`**, and every tab displays it as **"Parsed At"**.
- **Existing cases are not modified and stay fully readable.** Crow-Eye resolves whichever name a database actually uses and relabels it on screen, so an older case opens exactly as before, with the column now clearly identified.
- The Correlation Engine and Timeline treat `parsed_at` and all its legacy spellings as bookkeeping only — they can no longer be mistaken for evidence.
- **Removed the Network Interfaces lane from the Timeline.** Its only timestamp was the bookkeeping column, so the lane was plotting *when Crow-Eye ran* as though it were network activity. Interface configuration is still available in the Registry tab. A second lane, Network List Profiles, queried a table no parser has ever created and always returned nothing.

### 🤖 New: the Eye tells you whether your model can call tools

The Eye is agentic — everything it does for you runs through forensic tool calls — yet it decided whether a model could call tools by matching its **name** against `gemma`, and optimistically assumed every other model could. A local GGUF, a fine-tune or a fresh provider model that could not function-call was sent the full tool payload anyway, and the failure surfaced as an opaque server error in the middle of a query.

- Capability is now **determined**, through a ladder of increasingly expensive checks — cached result, the provider's own metadata, known model families, then a live probe against the model itself — and Crow-Eye records **how it knew**.
- **Settings → Eye shows the verdict with its provenance**, plus a **Re-test** button that probes the live model. "Verified by a live probe" and "assumed because we recognise the name" are very different claims, and you can see which one you have.
- A model confirmed unable to function-call is **no longer sent a tool payload at all** — it is taught the text tool-call protocol instead, and told so once, clearly. A merely *assumed* verdict never changes what is sent, so a wrong guess can never quietly disable tools on a model that supports them.

### 🖥️ Fixed: User Behavior Analytics could not open from a source checkout

Running Crow-Eye from a clone of the repository and opening **User Behavior Analytics** produced *"UBA interface build not found — run npm install && npm run build"*, and nothing in the application ever built it.

- **UBA is now built at startup like the Timeline and the Eye.** Crow-Eye's start-up build step handled those two but had no step for UBA at all — it was added after that step was written and never wired in, so the interface was never built by anything.
- **The UBA and Timeline interfaces now ship prebuilt.** A packaging rule intended for Python build output was also matching the compiled interfaces, so they never reached the repository. Both are now included (about 300 KB each), which means **neither needs Node.js to open** — this matters on an isolated or air-gapped workstation, where Crow-Eye cannot download Node.
- **A clone no longer rebuilds an interface it already has.** Start-up treated a missing `node_modules` folder as reason to rebuild, so a fresh checkout tried to download Node and rebuild files that were already present and current. It now rebuilds only when the interface is genuinely missing, or when you have edited its source with a development environment installed.

The Eye's own interface is still built on first launch — it is a 9 MB bundle, and shipping it prebuilt would add that to the repository on every rebuild.

### 🔄 Updates install when you close, not while you work

*(This section and the three that follow apply to the installer build. If you run Crow-Eye from source there is no auto-updater to change.)*

- **The download happens in the background while you investigate.** Crow-Eye fetches and verifies the update as you work, then installs it as you close. Closing is instant either way — it is never the download you are waiting on, and an update is never a dialog in the middle of a case.
- When the update is ready, the status bar says so. Nothing interrupts you, and nothing is applied until you close.
- **The next launch is the new version.** No "install now?" prompt, no separate step.
- You can turn this off in **Settings → Updates** and go back to being asked first.

### ⏪ Roll back to an earlier version

- **One-click return to your previous build.** Updating now keeps the files it replaced, so **Settings → Updates** offers *"Roll back to v…"*. It needs no download and works with no internet — which matters on an isolated workstation. Your cases and settings are untouched.
- **Install any published version.** The same panel lists every release and installs the one you pick, so you can go further back than the last update.
- The installer now **allows installing an older version over a newer one**, which it previously refused outright.

### 📋 Choose which version to keep when installing

- Running the installer when Crow-Eye is **already installed** now asks first, naming the version in the installer, and lets you **install it** or **keep what you have**. Previously it replaced the existing install with no confirmation.
- This is what makes going backwards safe: a downgrade is never silent.
- Silent installs are unaffected, so the in-app updater still installs without prompting.

### 📰 What changed, after it changes

- **The first launch after an update shows what was fixed and added**, read from the release notes shipped with the build. It appears once, then not again.

### 🔧 Fixes

- **The Pipeline Builder could not be opened from Settings.** Both **Edit** and **Create** in Settings → Pipeline Management failed immediately with *"Failed to open Pipeline Builder"* — the builder was being handed the wrong configuration manager, one that carries none of the signals it listens to. It now shares the same configuration manager as the Correlation Engine, so a feather or wing added in one appears in the other while both are open. Opening the builder from the Correlation Engine window was never affected.
- **Renaming a pipeline while editing it no longer leaves a duplicate behind.** The file is named after the pipeline, so renaming used to write a second pipeline and keep the original — the rename now moves it.
- **Local CLI agents were invoked with flags that do not exist.** The Claude CLI profile passed `--prompt` and `--system-prompt` (the real flags are `-p` and `--append-system-prompt`), so every invocation failed on flag parsing. The Ollama CLI profile hard-coded `llama3` as an argument, so **the model you configured was ignored** and every investigation ran against whatever `llama3` happened to be installed.
- **Choosing certain providers silently failed to save.** The configuration schema's list of valid backends had not kept up with the provider catalogue, so connectivity validated, the write then failed, and the choice was never persisted. There is now a single list of supported backends that the schema is tested against.
- **Ollama can now be configured as a local server during setup** — the router always supported it, but the wizard only offered it as a CLI agent, so a LAN Ollama could not be set up at all. A placeholder model name is also resolved to a model that is actually installed, rather than being sent literally.
- **"Connect to <provider>…" no longer leaves an unusable model name behind.** The placeholder is resolved to a model the provider actually serves before it is saved, preferring one that is both live and recommended — a provider's catalogue can list models that reject every request.
- **Retry classification now reads the HTTP status code** instead of searching the error text. A real 503 whose message mentioned a previous 429 was never retried, and a permanent 400 complaining about `max_tokens: 500` was retried three times with backoff.
- Retired Gemini 1.5 models were removed from the model menu — they no longer serve requests, so offering them handed you a broken selection.
- The Eye's configuration is now located relative to the application rather than the working directory, so it is found however Crow-Eye is launched.
- **Terminal colour codes no longer appear as escape sequences in the loading screen log**, which now also has a status line for long-running steps.
- Icons in the Settings, Eye, image-parsing and offline-importer dialogs are drawn at a consistent size.

### 📋 Wording: how we describe defensibility

Crow-Eye's documentation and the Ghassan Elsman Protocol now describe outputs as **traceable to source records and backed by an auditable, tamper-evident chain**, rather than "court-defensible" or "legal-grade". Nothing about the evidence handling changed — the hash chain, the Evidence Seal and the Compliance trail are the same. The new wording states precisely what the tool guarantees and leaves admissibility, which depends on jurisdiction and process, to the people who decide it.

---

## Version 0.12.6 — Bring-Your-Own-Model & Evidence Custody Release

**Release date:** 2026-07-26

This release makes the Eye work with **whatever model the investigator already has a key for**, and turns imported evidence into a first-class, tamper-evident part of the case. You can now connect OpenRouter, NVIDIA, Groq, Mistral, xAI (Grok), DeepSeek, and Kimi alongside OpenAI/Anthropic/Gemini — a single API key each — and the Eye picks the most capable *tool-calling* model automatically. Every piece of external evidence you bring in — a database, a third-party report, an email export, browser-tool output — is now hashed, listed with a live integrity check, and readable by the Eye. Plus a broad responsiveness pass so the model menu and suggested actions feel instant.

### 🔌 New: Bring-your-own-model — seven more providers

Connect the AI backend you already use. Every new provider is a **single-key, OpenAI-compatible** setup in Settings.

- **Added providers** — **OpenRouter**, **NVIDIA**, **Groq**, **Mistral**, **xAI (Grok)**, **DeepSeek**, and **Kimi (Moonshot)**, alongside the existing OpenAI, Anthropic, and Gemini. OpenRouter alone fans out to essentially every model behind one key.
- **Fixed Google AI Studio / Gemini key detection** — the model list came back empty on the modern `google-genai` SDK, making a valid `AIza…` key look broken. It now discovers models correctly, and any provider falls back to a built-in "common models" list when live detection is unavailable.
- **Smarter recommendations** — because the Eye is agentic (it calls forensic tools), the **recommended** model for each provider is now the most powerful one that **supports tool calling** (e.g. DeepSeek-Chat over the non-tool Reasoner). Every provider ships an offline "common models" quick-pick.

### 🔀 New: Model switching that verifies itself

- Switching model or provider now **validates the key and model on a background thread** before committing. If it can't connect, the Eye **reverts to the previous model** and tells you exactly why — no silent hangs.
- The switch persists the correct backend configuration for **every** provider (previously only OpenAI/Anthropic/Gemini were mapped correctly).

### 🗂️ New: Imported Evidence window + chain of custody

- A dedicated **Imported Evidence window** (top bar and Case Settings) lists **every** imported item — databases and documents — with **SHA-256 hashes of both the original file and the in-case copy**, size, source path, and a **live integrity verdict** (Verified / mismatch / missing). Hashing runs off the UI thread, so multi-GB databases never freeze the app.
- **Import reports, email, and browser-tool output *verbatim*** — PDF, HTML, TXT/MD/LOG, and email exports (`.eml`/`.mbox`) are copied into the case **without conversion** (because third-party output is often a report, not a table), hashed, and readable by the Eye via the new **`read_imported_evidence`** tool.
- Imported evidence — databases *and* documents — now appears in the **Compliance** activity stream as `IMPORT` entries with their hashes, and the list **auto-refreshes** the moment an import finishes.

### 🧭 Improved: Narrative Map shows the real evidence

- Evidence cards now display the **actual source rows** — auto-loaded in the inspector and in the double-click detail popup — for both native and imported evidence, correctly resolving native-vs-imported databases that share a filename.
- Evidence produced by a **non-database tool or a text-mode (non-function-calling) model** now shows its **full captured text** instead of a dead-end "no source" message.
- Compliance entries **deep-link** to their Verdict / Narrative / Evidence card in the Narrative Map.

### ⚡ Improved: Responsiveness

- **The model dropdown opens instantly.** It used to freeze the UI on every open (a live network call plus up to ten OS-keychain reads on the GUI thread). It now opens immediately from a cached list and refreshes in the background.
- **Suggested-action chips run on a single click** with an instant running indicator; a small pencil icon inserts the action into the message box to edit first. Typing in long conversations no longer lags.

---

## Version 0.12.5 — Universal Import & Investigator Experience Release

**Release date:** 2026-07-18

This release opens Crow-Eye up to the *rest of the world's* forensic data and makes the Eye AI reason over it as a first-class citizen. You can now bring an external dataset — a SQLite database, or a CSV/JSON export from Plaso, Autopsy, Volatility, an EDR, or any custom tool — straight into a case, and the Eye will query it, correlate it against the artifacts Crow-Eye already parsed, and place it on the Timeline. Alongside that, a broad experience pass fixes readability, removes emoji from the UI in favor of designed icons, and closes several launch-crash bugs.

*(Versions 0.12.1–0.12.4 were installer-only builds; this is the next published source release, so the changes below span everything since 0.12.0.)*

### 📥 New: Universal Evidence Import

Bring third-party forensic data into an open case and analyze it next to the natively-parsed artifacts.

- **Two entry points** — an **"Add Evidence"** button in the Eye AI top bar, and an **Import Evidence** action in the Settings/onboarding dialog (both share one flow).
- **Any of three formats** — import a **SQLite `.db`/`.sqlite`** directly, or a **CSV / JSON / JSONL** that is **auto-converted to SQLite** using the built-in Feather converter (headless `FeatherImporter`): columns are sanitized, nested JSON is flattened, and the primary timestamp column is auto-detected and normalized to ISO-8601. Conversion runs on a background thread so large files never freeze the UI.
- Imported data lands in a dedicated `Target_Artifacts/Imported_Evidence/` folder and is **auto-discovered** by the Eye — no manual registration; the model's schema view refreshes immediately.

### 🔗 New: The Eye analyzes imported evidence *with* the case — and finds correlations

- Imported databases are surfaced to the Eye as **first-class "Imported Evidence"**, and the assistant is directed to cross-reference them against native artifacts (corroborate / conflict / silent).
- A new deterministic tool, **`correlate_imported_evidence`**, checks whether the imported data shares **identities** (filenames, users, IPs, hashes) or **timestamps** with native artifacts, returning concrete `database:table:rowid` matches. It runs **proactively at case-open triage** (adding an "Imported Evidence Correlation" report section) *and* on demand.
- The Eye now also has **full query access to the Correlation Engine's results database** (`query_database` / `get_schema` on `correlation_results.db`), on top of the existing time/identity/statistics tool.

### 🕒 Timeline: imported evidence, on the grid

- Imported events are rendered in the Timeline's **Artifacts lane** and are **connected** to matching native events by the existing shared-name + time-window correlation, so external data lines up with what the machine actually did.
- Removed the non-functional default browser right-click menu ("View page source" / "Save page") from the Timeline; the app's own row context menus are unaffected.

### 🎨 Experience: readability, iconography, and behavior analytics

- **App-wide dark theme for dialogs** — a global palette + popup stylesheet fixes the unreadable *black-text-on-dark-background* popups that appeared in message boxes and several dialogs.
- **Emoji → designed icons** — replaced the remaining colorful emojis across the **Timeline**, the **Eye** UI, the **PyQt dialogs** (settings, database search, partition, startup), and the **collector GUIs** with clean inline-SVG / CrowEyeIcons iconography; the "default" and "advanced" markers were redesigned as line icons to match the set.
- **User Behavior Analytics (UBA)** now opens reliably — the analytics UI is shipped built, resolving the "Build Missing" prompt on first open.

### 🔧 Fixes & correctness

- **Cross-database search fixed** — the Eye's `search_artifacts` tool now actually searches *every* database in the case and tags each hit with its source database (previously it silently returned nothing).
- **No duplicate-evidence analysis** — the Eye no longer double-counts the Correlation Engine's auto-generated "feather" copies of native artifacts.
- Fixed **launch crashes** in the **Offline Importer** and the **Forensics Image Parsing** dialog, and the **Eye AI first-run** splash issue.

---

## Version 0.12.0 — Behavioral Intelligence & Case Narrative Release

**Release date:** 2026-07-04

The 0.12.0 release turns Crow-Eye's parsed artifacts into answers a human can read. Two new subsystems headline the release: **UBA (User Behavior Analytics)** — a plain-English "what did this user do" storyline built from every artifact in the case — and the **Narrative Map** — a persistent, tamper-evident case-memory board shared between the investigator and the Eye AI assistant. Underneath them, case management was hardened end to end.

### 🧠 New: User Behavior Analytics (UBA)

A brand-new analysis window (`uba/`, toolbar button or `Ctrl+Shift+B`) that reads the case's parsed artifact databases and renders user, application, and system behavior as a plain-English activity storyline — readable by a manager or HR reviewer, defensible by a forensic examiner.

**Three views**
- **Activity Story** — a chronological, day-grouped feed of behavior events. Each card is a plain-English sentence with an activity icon; expand it inline for the forensic proof (confidence tier + `source → detail` evidence list + evidentiary caveats), or double-click for full paged drill-down into the actual source records.
- **Activity Map** — a per-day × hour-of-day heatmap. Brightness = activity volume, color = the most serious activity that hour; click a cell to filter the storyline to it.
- **What we can see** — an honesty report. Every detection is labeled **Working / Limited / No data / By design** for this specific case, with *how* it detects and *which* artifacts it draws on — so absence of data is never silently read as absence of activity.

**40 declarative behavior detections** (`uba/config/behavior_rules.json`) spanning routine → notable → suspicious → critical:
- Sign-in / sign-out, workstation unlock, remote-desktop logons, admin logons, credential use, account creation/changes (incl. admin-group additions)
- Programs opened (UserAssist), programs run (Prefetch, expanded to per-run events), process creation (4688), program presence (ShimCache/AmCache/MUICache), app installs, app crashes (Application Event Log 1001)
- File open/create/delete/copy/rename — renames show the **full name history** (`old → … → current`) reconstructed from the USN journal, with soft-delete (`$R/$I`) resolution
- Folder browsing (ShellBags), recent documents, typed locations, website visits
- USB device connect, device presence, network shares, network connections and per-app data transferred (SRUM)
- Autostart persistence (Run keys + services, escalated when the target runs from a user-writable path), service/driver installs, service state changes
- System start/shutdown, **clock changes**, **event-log clearing**

**Filters:** free-text search, user/actor (incl. "Unattributed" and a signed-in-session toggle), behavior class (user/application/system), severity, application (searchable multi-select across 200+ programs), and datetime range with quick presets (all time / first day / last day / last hour of activity).

**Forensic guarantees**
- Source databases are opened **read-only**; the analysis never touches the evidence.
- Every event carries its provenance (`database → table → rowid`) and opens the real source rows on demand.
- **Actor attribution never guesses**: an event is attributed to a User, an Application, the System — or left empty. Interactive logon sessions are used only as context labels ("during `<user>`'s session"), never to attribute an action.
- Wording distinguishes deliberate interaction (UserAssist, SRUM foreground) from artifacts an application can also generate (ShellBags, LNK, JumpLists), with explicit caveats on the card.

**Data sources:** Security/System/Application Event Logs, USN Journal, MFT, UserAssist, BAM, Prefetch, ShimCache, AmCache, MUICache, ShellBags, LNK / JumpLists, Recycle Bin, SRUM (application, network, connectivity), and registry hives.

### 🗺️ New: Narrative Map — the Eye's persistent case memory

The Eye AI assistant is stateless between turns; the Narrative Map (`eye/services/narrative_map_service.py` + a new board UI in the Eye window) gives it — and you — a persistent, auditable, tamper-evident working memory for the case.

- **A strict three-level story structure**: one **Verdict** (open / proven / unproven) → **Narratives** (the claims being established: proven, open, negative finding, hypothesis, stipulated fact) → **Evidence** (artifact-backed facts). Rendered as a free-form 2D board: drag cards anywhere, collapse/expand, link/unlink narratives, attach/detach evidence, park unassigned evidence in a tray.
- **Human and AI edit the same map.** Investigator notes are injected verbatim into the Eye's next prompt, so human guidance actually steers the model. An **"Investigate this narrative"** action hands any narrative back to the Eye to work.
- **Tamper-evident chain of custody.** Every change flows through a single commit choke point that enforces the Ghassan Elsman Protocol (GEP) rules — reason required, evidence linked, eye-stamped — and appends to a **hash-chained audit log** (`narrative_map.json` + `narrative_map_audit.jsonl` under the case's `EYE_Logs/`). `verify_chain()` re-walks the log and detects tampering, even of human-readable fields; the Audit tab and Compliance panel surface the full history.
- **Forensic guardrail:** an AI-authored narrative can never be marked *proven* with zero evidence — removing its last evidence auto-converts it to a **negative finding** (the absence becomes the finding).
- Evidence cards store the source SQL query and database, so the detail window reloads the real rows on demand — the map never becomes a copy of the evidence, only a pointer to it.

### 📁 Improved: Case Management

- **Recent-case history** (`config/case_history_manager.py`): every case gets a UUID with created / last-accessed / last-opened timestamps, **favorites**, tags, and status. The startup menu lists recent cases; history auto-dedupes by path and evicts oldest non-favorites when full.
- **Crash-safe persistence**: history and global config are written atomically (`.tmp` write → `.bak` backup → atomic rename), so a crash mid-save can no longer corrupt them.
- **Case validation**: opening a case checks the directory, `Target_Artifacts/`, and expected databases, returning structured errors and warnings instead of failing silently.
- **Case config import/export** as standalone JSON, plus importing another case's data into the current case.
- **Case templates** (`cases/templates/templates.json`): new cases start with ready-made semantic mappings (e.g. 4624 → "User Login") and default scoring weights.
- **Schema validation + migration**: older case configs upgrade cleanly on open — no manual editing.

### 👁️ Eye AI Assistant improvements

- **Cloud model backends**: Google **Gemini** and **OpenAI** backends (`eye/backends/cloud_api/`) alongside the existing Anthropic and local-model support. API keys are stored in the **OS keyring** via the credential manager — never in files, never in the repo.
- **Report Builder** (`ReportBuilderPanel.tsx`): a drag-and-drop, AI/investigator-collaborative report editor that pulls narratives and findings straight from the Narrative Map.
- **GEP Protocol Compliance panel**: live view of protocol-rule compliance over the Eye's actions.

### 🔧 Other changes

- New UBA toolbar icon and a dedicated crimson theme for the UBA window.
- UBA engine ships with its own pytest suite (89 tests, including an end-to-end run against a real case).
- New competitive-analysis and pitch docs under `docs/positioning/`.

---

## Version 0.11.0 — Reliability & Extensibility Release

A deep reliability and accuracy pass over the Correlation Engine, closing the most common "where did my evidence go?" gaps. Full details live in the [README's Correlation Engine section](README.md#-correlation-engine).

**Highlights**
- **No dropped evidence**: multi-timestamp fan-out (every Prefetch `run_time` correlated, not just the latest), tolerant timestamp parser (FILETIME, `YYYYMMDD`, annotated strings), duplicates preserved as evidence, 290+ identity-field synonyms.
- **Accuracy fixes from a real ~700K-record case**: identity engine records-seen went from 3,558 → **745,615** (a filter bug was aborting per-row iteration); log records no longer collapse to their event provider as the identity; placeholder strings (`N/A`, `Unknown`, nil-GUIDs) rejected as identities; path-based **impersonation alerts** (trusted vs suspicious install locations).
- **Honest diagnostics**: per-window drop ledger with named buckets — every record either lands in a match or in a named drop bucket.
- **One source of truth**: field synonyms in `config/standard_fields/*.json` (98 identity categories, 1,146 column synonyms), per-table feather metadata in `feather_schemas.json` — extend by editing JSON, not code.
- **FeatherWriter**: transactional batched inserts (50–200× faster large imports), schema metadata stamped into the feather DB.
- **96-test regression suite** locking in every fix.
