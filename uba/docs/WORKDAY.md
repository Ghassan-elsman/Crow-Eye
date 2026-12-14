# The Workday

The Workday tells one account's day as a working day. It replaces "The day in short" at the top of the User Behavior window's Activity Story, and Crow-Eye Sentinel shows the same day at the top of a machine's Behaviour story. It is written for a manager or an HR reader as well as an analyst. It was built in round WD (2026-11-12) from a real production day: an operation laptop on which the old summary said "signed out at 9:00" for a person who worked until 11:39.

## 1. The pieces

| Piece | What it is |
|---|---|
| `uba/engine/workday.py` | The model. It is pure: data in, words out. It uses the standard library only, plus `site_categories` inside one function and, where it is present, Crow-Eye Sentinel's own predicate, which decides the lanes for `numbers` and the computer's line. Without it (the desktop's slim edition, `uba/edition.py`) the Workday counts two lanes, AI agent and Other (`lanes`), and keeps no computer's line and no `why`. Crow-Eye Sentinel generates its server copy from this file (`gate/extract-workday.py`, which copies the predicate and its two rules files too), so nothing else from the engine may be imported here. |
| `uba/engine/workday_input.py` | The desktop's input for the model, gathered from the open case. It reads the day's stored events, the sign-in sessions, SRUM's input windows, the machine's time zone, the Behaviour Results' correlation matches and the saved work kinds. |
| `uba/config/work_kinds.json` | The kinds of work and the programs in each (data). It is the same file, byte for byte, as Crow-Eye Sentinel's. |
| `uba/config/workday.json` | The rest of the data: the words that mark a built-in device, the kinds of site, a profile's own folders, the unusual hours and the idle minutes. |
| `uba_bridge.getWorkday` | `{day, person, zone, offset_minutes, clock}`. It runs off the GUI thread. |
| `getWorkKinds` / `setWorkKinds` | Read and save the administrator's work-kind changes (global setting `uba_work_kinds`). |
| `copyWorkdayText` / `printWorkday` | Copy the summary to the clipboard; save it as a PDF or print it (the window, through Qt). |
| `react-uba/src/components/WorkdayPanel.jsx` | The panel. |
| `react-uba/src/workday.js` | The panel's colours, the strip's geometry, and the copied and printed text. |
| `react-uba/src/components/WorkKindsEditor.jsx` | The editor, in the Rules view. |
| `uba/tests/fixtures/workday_day.json` | The shared fixture: the real day's shape with synthetic values, as `input` and `expected`. Crow-Eye Sentinel's port is held to the same `expected`. |

`build_workday(day_input, kinds=None, config=None)` takes:

```
{day, machine, account,
 zone: {known, offset_minutes, name, kind: machine|utc|mine, dst},
 sessions: [{account, start, end, end_basis, is_open, failed_before, logon_type, pauses}],
 locks: [{ts, kind: lock|unlock}],
 input: [{app, start, end, keyboard_s, mouse_s, focus_s, fg}],
 events: [stored event rows],
 correlation: [{wing_name, event_ids, first_ts}],
 drift: [{feature, text}],
 browser_reason,
 settings: {pause_gap_minutes, idle_minutes, clock}}
```

All times are UTC (`YYYY-MM-DD HH:MM:SS`), and `day` is a day of `zone`.

It returns:

```
{day, date_words, machine, account, zone{words, kind, known, offset_minutes, clock},
 account_sid, account_count, account_picked,   # getWorkday: the account's SID, how many accounts it reads, true when the Workday chose the busiest on its own
 bounds{start, end},
 lines[{id: hours|apps|web|files, label, text, event_ids, evidence, confidence, filter}],
 hours{worked_seconds, input_seconds, idle_minutes, first_active, last_active, last_record,
       work[{start, end}], idle[{start, end, kind, failed, seconds}]},
 sessions[{account, start, end, open, logon_type, pauses[...]}],
 kinds[{id, label, seconds, apps[{name, seconds, input_seconds, programs, first, last,
                                  front_seconds, active_seconds,
                                  call_seconds, calls[{start, end, seconds}]}]}],
                                  # call_seconds and calls only for an app that was in a call
 not_work[{id: helpers|pauses, label, seconds, programs}],
 blocks[{kind, label, start, end, apps}],
 microphone[{name, seconds}],      # only when a program that is no meetings or messaging app used the microphone
 web{available, categories[{id, label, visits, sites[{host, visits}]}], searches, engines,
     downloads, uploads, reason, event_ids},
 files[{name, folder, program, time, event_id}],
 worth_a_look[{family, family_label, time, clock, text, why, evidence, confidence,
               event_ids, steps[{time, clock, text, event_ids}], matches, filter}],
 computer{text, counts, event_ids, total, filter},
 numbers{activities, people, apps, ai, undecided, needs_review, computer, person},
 text}
```

## 2. The zone and the clock

The Workday reads times in the UBA window's one zone (round D152-UBATIME3): the zone of the filter bar's Time choice, which the story, Replay, Time in front and the AI agent page read too. It starts at the computer's own zone, and switching it in the Workday switches it for every view of the window. The Workday's clock is its own, AM/PM by default: "10:30 AM", in "computer time, Egypt, UTC+02:00". The window keeps its zone in the global settings under `uba_view_time_pref` (`uba_bridge.TIME_PREF_KEY`); the key used before this round, `uba_time_pref`, held UTC by default and is never read for its zone, so a window from an older version starts at machine time (only its clock is kept). The machine's zone and its daylight-saving rule come from the case's registry (`case_time_zone`); `Zone.offset_at` applies the rule the way `timepref.machineOffsetAt` does. When the zone is not known, the words say "UTC (the computer's time zone is not known)". The reader can switch the panel to UTC or their own zone, and to a 24-hour clock. Their own zone is the page's zone through the whole day, as Time in front reads its day: the page sends the offset at the day's midnight and each change within the day (`workday.js` `mineZone`, `offset_changes`), so a daylight-saving day is 23 or 25 hours in both views (round D152-UBATIME3, L3). An offset that is not a finite number of minutes within 18 hours either way, or a change time that is not one, reads the machine's zone instead (`MAX_OFFSET_MINUTES`). Times are stored and sent in UTC; only the screen converts them.

The day runs from the zone's midnight to the next midnight. A SRUM window that crosses a midnight is cut at it, and its seconds are scaled by the share that falls inside the day.

## 3. Actual work time

The rule: **the clock runs while there is keyboard or mouse input, and it stops at the last input once 10 minutes pass with none** (`idle_minutes`, set in `workday.json`).

- An input stretch is any SRUM App Timeline window with keyboard or mouse seconds, in any program except the sign-in and lock screens.
- The stretches are joined across a gap **shorter** than `idle_minutes`. A gap of `idle_minutes` or more is time not working. A 9-minute gap counts as work; a 10-minute gap does not.
- A pause is cut out of the work time:
  - a lock and unlock;
  - the sign-in or lock screen (LogonUI, LockApp) in front;
  - a sign-out followed by a sign-in of the same account within `pause_gap_minutes` (5).
- **How a window with input is bounded.** SRUM gives a window per program and stretch: its start, its end and its seconds of input, not a time for each key. The rule is the conservative one, so it never counts more than the evidence shows:
  - when no idle gap could fit inside the window (its span minus its input seconds is under `idle_minutes`), the whole window counts;
  - otherwise only its input seconds count, from the window's start (`start + input seconds`). An hour-long window with 30 seconds of input counts 30 seconds.
- An app's work time (`seconds`) is its time in front (its focus seconds; keyboard and mouse with no focus are work time but never time in front, round D152-UBATIME3) for the share of its window that is work time. The Windows helpers and the sign-in screen are never counted as work (`not_work`).
- **Time in front and active time, as Time in front counts them** (round D152-UBATIME3, ruling B). Each app also carries `front_seconds` and `active_seconds`, exactly the figures of the Time in front view (`drivers.input_layer`) for the same day and zone: each program's focus per SRUM write, capped at the time that write's rows cover (`workday.front_and_active`, over `hours_of_use`), and its active part, the windows whose keyboard and mouse reach 10% of their focus (`workday.window_active`, the R4-11 rule of `input_windows.active`). They are not cut to the work time or to the signed-in time, so the two views agree **for the same account**. The Workday reads one account: the one the filter names, or else the busiest account that day, which it chooses on its own. Time in front reads the account the filter names (`getInputLayer`'s `person`, `workday.js` `workdayPerson`, the same person the Workday is asked for), and every account when the filter names none; it then says "All accounts", and the Workday says whose figures it shows ("alice's account, the busiest this day", `getWorkday`'s `account_sid` and `account_picked`). On a machine one account uses, the two are the same; on a shared machine with no person chosen, Time in front adds up every account. Whose row is whose is one rule in both (`workday_input.same_account`, round D152-UBATIME3, M1): a row's SID matches the account's SID whatever its case, a row with no SID matches by its user name (with or without its domain), and with no account asked every row counts. The person asked is resolved the same way for both views (`workday_input.resolve_person`, re-review N1 and L1): a SID, in any case, is always that SID, with its profile's name, or with no profile (a deleted user, a SID only the records know) its events' name, never every account; a name is every profile of that name, so a name two profiles share is read as both, and both views say "2 accounts named alice" (`account_count`). A row with no SID is the account's by the user name the account's own rows carry, else its profile's name (`workday_input.rows_name`, re-review L2). Both read each row's times in whole seconds, as the Workday's input carries them, so the figures are the same to the second; before, a row whose times held part of a second could differ by up to a second. The account's sign-ins and locks are its own the same way (`workday_input.session_is_mine`): by the SID where the session carries one, else by the user name with or without its domain; a SID no record names keeps no other account's sign-ins, and the panel names it by its SID. The line reads "Web: Brave 3 h 17 min in front, 3 h 17 min active", and "Utilities: Settings 39 min in front, not active" for an app with no active use; it never says "idle". An app only in front, with no work time, is listed by these figures with `seconds` 0; the kinds' `seconds` stay work time. An app under 30 seconds of work, in front and in a call (`APP_MIN_SECONDS`) is not listed.
- A program name many vendors use (`workday.GENERIC_PROGRAMS`: launcher, update, setup and the like) is the listed app only when its own path or recorded name names it (in the apps, and in the files' programs: `workday._listed_app`): a `launcher.exe` in an Opera folder is Opera, any other is listed by its own name.
- **A call is use** (round D152-UBATIME, from a real day tested on 12 December 2026: a video meeting of about 3 hours, mostly behind other windows, that the Workday showed as 6 minutes). An app with microphone input that day (the App Timeline's `audio_in_s`, sent as `audio_in_s` with each window's SRUM write time, `record`) is counted by its **hours of use** instead:
  - SRUM writes the App Timeline about once an hour, often with two rows for one program in one write (two instances, each with its own span). Each write's seconds are added up and never counted past the time its rows cover (`workday.hours_of_use`), so two instances never count one hour twice.
  - In each write, the app's time is the longer of its whole time in front and its time in a call, at most that hour: an hour in front and in a call is counted once. The record gives each one's seconds, not when they fell, so this never counts more than the evidence shows.
  - The app's entry keeps both as their own figures: `front_seconds` and `call_seconds`, and `calls[{start, end, seconds}]`, each call placed on the day (`workday.call_spans`: writes with a call that follow one another are one call, from the first write's end less its call seconds to the last write's start plus its call seconds). The call is a block on its kind's row of the strip.
  - Time in front says when each call was too (round D152-UBATIME3): `drivers.input_layer` gives each program its `calls[{start, end, seconds}]`, placed by the same `workday.call_spans` on the same writes, and the program's row reads "in a call 3.2 h, about 6:12–9:23 AM" in the window's one zone (`workday.js` `callRanges`); calls apart are listed apart. Time in front knows no sittings, so a call is not cut at a lock there; where the account's sittings cut a call, the Workday lists its pieces.
  - The line reads "Meetings: Zoom 39 min in front, 12 min active (in a call 3 h 11 min). ... In a call: Zoom from about 6:12 AM to about 9:23 AM.", in the day's zone; an app in a call whose window was never in front reads "Zoom in a call 3 h 11 min".
  - Sound out alone (`audio_out_s`: music, a video) is playing sound, never a call, and is not counted as use.
  - Only an app of the Meetings or Messaging kind (`workday.CALL_KINDS`, with the administrator's work-kind overrides: an app added to Messaging is in a call in the Workday, Time in front, the hourly labels and the day card alike, read again when the setting changes) is in a call. Any other program with microphone input (a screen recorder, a browser, a game) **used the microphone**: listed at the end of the line as "Used the microphone, not counted as work time: obs64 1 h 15 min." and in the output's `microphone[{name, seconds}]`, never a call and never counted as use. A browser's call on a meeting site is not told apart yet: it reads as used the microphone.
  - A call, and the microphone time, count only for the signed-in, unlocked part of each window (the account's sittings less their sign-outs, locks and lock screens), as time in front does, and each placed call is cut the same way: a call broken by a lock is two calls, each at its own times. The pieces only say where the call was: their seconds are scaled to the call counted, each capped at its own length, so where the placement is shorter than the call (a lock ending its hour) they add up to less than the call's total, which stays the counted figure. A call whose placed time falls wholly in a lock keeps its place and its figures. A change to the work-kind overrides is part of the stored analysis's stamp (`work_kinds_hash`, only when there are overrides), so stored labels are read again. With no sitting recorded for the day, nothing is cut.
  - An app with no call keeps the measure above, and a day input with no microphone figures gives the same answer as before.
- **What the Workday measures is said beside it** (round UBA-R4, R7-10): working time, from keyboard and mouse (`workday.MEASURE_WORDS`). `getWorkday` sends it as `measure`, and the panel shows "Measures: working time, from keyboard and mouse" under the zone line (`WorkdayPanel.jsx`, `data-ua="workday-measure"`); that measure is the headline's, "Actual work time". Since round D152-UBATIME3 the time in each app is Time in front's own, in front and active (above), and each app bar's tooltip gives both with the app's work time beside them.
- An app in no list is named as Windows recorded it ("Cyberpunk2077", never "cyberpunk2077"): `workday_input` sends the App Timeline's own label beside the program key.

**What the report says, and what it does not.** The line is "Actual work time: 1 h 42 min. First activity at 8:31 AM, last at 11:39 AM.", followed by the sign-ins: when the first one was, and either "signed out at ..." or "still signed in at the last record, ...". Time without input is never put into words in the report, the copied text or the PDF. That means no "not working", break, idle or locked lines, and no explanation in brackets. The idle gaps stay in `hours.idle`, and they show as gaps on the panel's work-block strip. The method is explained only behind the "?" beside the line. `test_the_report_and_the_share_say_nothing_about_time_without_input` holds this.

## 4. Sessions

`sessions.py` (the desktop) and the model (both products) chain the sign-ins:

- **A sign-out followed by a sign-in of the same account within 5 minutes is one session with a pause** (`pauses`). It is not two sessions. A sign-in that starts before the previous sign-out (an overlapping token) also continues the session. Remote Desktop and at-the-keyboard sessions never chain into each other.
- **A sign-out recorded in the same second as the sign-in.**
  - In `sessions.py`, it closes the session only when every LogonId of the session was logged off. On the real day, the 09:01 sign-in's linked token was logged off in its own second, and that one record closed the session: the 253 activities after it had "no sign-in session".
  - In the model, such a session counts only as the account's last sign-in, and then it is open. An earlier one is a token torn down, not a sitting.
- **A re-authentication is not a new session** (`sessions.py`, round D152-UBAFACTS). A sign-in whose every LogonId was logged off within 5 seconds, while the account's sitting still ran, is a check of that sitting (a UAC prompt, a credential check): it is kept in the sitting's `reauths`, never a session of its own. The sitting's bound (`context_end_ts`, the end of an open sitting) is worked out after the chaining, so a re-authentication's start never bounds it: the next machine start, stop or crash, or the account's next real sitting, does.
- **A type-7 logon is an unlock only after a lock.** After a lock (4800) no unlock has closed yet, it is an unlock, even with a sign-in beside it. Else, within 5 seconds of a sign-in or a re-authentication, it is part of that check. Else, from the account's first lock record (4800 or 4801) on, the case audits its locks, and with no lock open it is a re-authentication; before that record it is an unlock.
- **Never across a machine start, stop or crash.** A mark at the very second a session started is the one it followed, not one between. A shutdown asked for (1074) with no 6006, 6008, Kernel-General 12 or 13 within 10 minutes after it was cancelled (`shutdown /a`) and is no mark.
- **An open last session stays open:** "still signed in at the last record, 11:39 AM". The last record is the last window time, or the last activity of the person's.

## 5. Kinds of work

`work_kinds.json` lists 13 kinds:

- Messaging, Email, Web, Documents, Spreadsheets, Presentations, Meetings, Development, Design, Translation & writing aids, Utilities, Remote access;
- Other programs.

Each kind lists apps by a plain name, each with the programs it runs as. A program is matched on its lower-case file name, with or without `.exe`. A trailing `!App` (a Store app id) is dropped, and a Store package family matches by its whole name or by the part before `_`. A program in no kind shows under Other programs by its own name ("OInstall").

Games (Cyberpunk2077, Warframe, PioneerGame and other known games) show under "Games": the file's `games` section, beside the 13 kinds and read the same way (round UBA-R4, revision 17, I). A program an administrator puts in a kind keeps it. The day's first and last activity are its own: a window carried over from the evening before and cut at midnight never says the day began at 12:00 AM.

Two lists are never work:

- `helpers`: svchost, dllhost, rundll32, RuntimeBroker, ApplicationFrameHost, ShellHost, explorer, taskhostw, backgroundTaskHost, msedgewebview2 and the rest. They show as "Windows programs".
- `pauses`: LogonUI, LockApp, the sign-in or lock screen.

**An administrator's changes** are saved in the global setting `uba_work_kinds`. The editor is in the Rules view, under "Kinds of work in the Workday". The changes are merged over the shipped list:

```
{"apps": [{"name": "Our CRM", "kind": "documents", "programs": ["crm.exe"]}]}
```

A change takes its programs out of wherever the shipped list had them. Kind `helpers` puts a program under Windows programs, and `pauses` makes it the sign-in or lock screen. `validate_overrides` refuses an unknown kind, an entry with no programs, and a path where a file name is expected.

## 6. The web

The sites come from the day's browser activities:

- `web_browsing` carries `details.hosts`, the visits per host (added to `browser_web_history` in round WD);
- `site_visit` carries its category and hosts;
- `web_search` is counted with its search engines. **The words searched are never quoted.** They stay one press away in the evidence.
- `file_download` is named by the file and its site;
- `file_upload` (inferred) is named by its site.

A site's kind is taken from UBA's own `site_categories.json` first (file sharing, paste, anonymiser, cryptocurrency, remote access, AI chat, hacking resource). Then come `workday.json`'s site kinds (work tools, web email, social media, video and music, shopping, news, search engines); a site in neither is under Other sites.

**No browser evidence for the day is said plainly:** "No web history reached Crow-Eye for this day", with the reason when it is known ("the browsers were not parsed for this case"). When browsers were in front, the line also says "Chrome, Edge and Opera were in use for 23 min; what was opened in them is not in the evidence". It never says the person did not browse.

## 7. Files

Files opened (LNK, jump lists, RecentDocs, Open/Save, Office MRU) from a profile's own folders are listed with the program that opened them: Desktop, Documents, Downloads, Pictures, Videos, Music and OneDrive. AppData is never in the list.

## 8. Worth a look

Each item is a sentence with its evidence, its confidence and why it matters, in four families.

| Family | What |
|---|---|
| Security changes | Defender exclusions, told as linked steps (files unpacked into the tool's folder, the exclusion, the tool run); a security setting changed; the clock changed; a log erased; a service, task or autostart a person made |
| Sign-in trouble | Failed sign-ins, and whether a sign-in followed; a sign-in outside the usual hours (`unusual_hours`, 6 AM to 10 PM machine time); a Remote Desktop sign-in |
| Data movement | A USB **storage** drive (never a built-in camera, fingerprint reader, Bluetooth radio, hub or composite device, and never a non-storage device); files written to USB; files gathered into one folder; an inferred upload; 100 or more files deleted from the account's own folders; 1,000 or more deleted from a folder the record does not name, said as not known. AppData churn never counts. |
| Unusual for this person | Drift changes in words (Crow-Eye Sentinel's sentence, else `DRIFT_WORDS`); correlation matches on the person's own activities, as linked steps; the behaviour rules' flagged activities (up to 3, then a count) |

**Correlation matches** (desktop: `behaviour_hits` in the case's `correlation_results.db`) are handled three ways:

- A match on steps that another item already tells joins that item (`matches`, and a sentence in `why`).
- A match on the person's activities becomes its own item, with linked steps.
- A match with no step among the person's activities is not an item of its own.

## 9. The computer itself

The desktop's Workday has no computer line: its numbers count the day's activities in its two lanes, AI agent and Other, and what is to review when a row is flagged. Crow-Eye Sentinel's full edition adds a line for the computer's activity, documented with that edition.

## 10. The panel and the share

The panel is the first thing on the Activity Story. From the top:

1. Its lines: actual work time, time in each app, the web, the files. Each opens the story filter it stands for.
2. The time in each app as ranked bars, by kind: each bar its time in front (or its call, when longer), with its active time and its call under it, and its work time in the tooltip (`appFigures`, `appTitle`).
3. The work-block strip, with these rows:
   - Signed in, with the pauses;
   - Working, whose gaps are the time without input;
   - one row per kind of work;
   - Worth a look marks.
4. Worth a look.
5. The computer's line.
6. The numbers "The day in short" carried. Each opens what it counts.

**Colours.** The kinds of work take no hue. A categorical palette was searched with the dataviz validator (`validate_palette.js`, both modes), and no four hues, nor three, stayed clear of the 18 colours that already mean something in this window while passing it. Those colours are red, the status colours, the four actor colours, violet, the selection blue and the eight action-group tile colours of `activityIcons.js`; the best pair still sat beside red. So the strip is faceted, the dataviz rule past what a palette carries:

- one labelled row per kind;
- the blocks and the app bars in the window's value white, because work time is a measure and a measure carries no hue (`tokens.js` `MEASURE_COLOR`);
- Other programs as an outline.

Colour keeps the meanings it already has.

**Share.** "Copy summary" puts the model's `text` on the clipboard as plain text, with the line saying where it came from ("Generated by Crow-Eye from the machine's records" on the desktop) and when, on the reader's clock. "Save as PDF" and "Print" give a one-page view of the summary only: the machine, the account, the date, the zone and the generation time. No raw evidence is in it. The window lays it out with Qt's `QTextDocument` and `QPrinter`.

## 11. Tests

| Test | What it holds |
|---|---|
| `uba/tests/test_workday.py` | The fixture gives its `expected`; the real day's shape reads as a working day. Negatives: internal devices are never "plugged in" or data movement; helpers are never work; a removable USB drive still is data movement; a document in Documents is still the person's work; nothing in the report or the share speaks of time without input. Edges: 12 AM and 12 PM; a day across UTC midnight; an unknown zone; daylight saving. Work time: a 9-minute gap against a 10-minute gap; a lock in the middle; a long window with a few seconds of input. Sessions: 5 against 6 minutes, same-second ends, and `SessionBuilder`'s chaining and linked token. Also: the web wording, searches never quoted, the Defender steps, the computer's matches, Drift words, work-kind matching and overrides, the module's imports, and the bridge slots. |
| `uba/tests/test_d152_ubatime.py` (round D152-UBATIME3) | Every app's `front_seconds` and `active_seconds` equal Time in front's for the same day and zone; an app only in front is listed by them with its kind's seconds still work time; under 30 seconds is not listed; input with no focus is never time in front; a generic `launcher.exe` is Opera only in an Opera folder, in the apps and in the files' programs; the active test is `input_windows.active`'s; the UBA window's zone starts at machine time and an old saved UTC never pins it; Time in front says when a call was, as the Workday places it; on a machine two accounts use, Time in front for the Workday's account (by SID in any case or by name, a row with no SID by its user name) gives the Workday's figures, and with no person it counts every account; the reader's own zone changes within a daylight-saving day; a SID with no profile or in lower case is that one account in both views, a name two profiles share is both, a row with no SID takes the profile's name, and an offset that is not one reads the machine's zone. |
| `react-uba/test/ubatime3.test.mjs` | The UBA window's one zone: machine time by default, the Workday's zone is the window's (never its own state) and its switch sets the window's preference, and Time in front reads the same. |
| `uba/tests/test_d152_ubatime.py` | A call is use (round D152-UBATIME), on a synthetic day shaped like a real case: two instances per write, a 3-hour call with low focus, a terminal in front. The exact minutes in front, in a call and their union; one write's instances capped at its hour; sound out alone is not a call; the call placed at 6:12 to 9:23 AM machine time and 4:12 to 7:23 AM UTC; the terminal's records never the AI agent's lane; an hourly record's foreground or background from its hour's focus, never its stamp or face_time, "not known" said when the App Timeline holds no row; and an hourly record across midnight in the machine's zone, UTC or the reader's own counts only its share of each day, in front, in a call and their union; and the day card's "In front" line says the same minutes per program as Time in front, a call included, in the machine's zone and UTC. After review: only a meetings or messaging app is in a call (a recorder used the microphone, shown, never use), a call counts only while signed in and unlocked, a Store app's hourly record finds its program among that write's rows, an hourly record never claims more than 60 min, a write 85 s either side of the stamp is still its write, a case with no App Timeline says nothing of a program, a stored basis names no clock time, a call with no time in front has its own line on the day card, a card for one person reads that person's Time in front, the card reads Time in front once and outside the store's lock, and a frozen build folds its own build into the stored analysis's stamp. Re-review: an app the overrides add to Messaging is in a call everywhere, a call broken by a lock is two calls at their own times, the day card's cache is locked and follows the -wal file, and a card for one person matches DOMAIN\\user and falls back to its rows when the account has none. |
| `react-uba/test/ubatime.test.mjs` | The Time in front lane's words and figures for a call, for sound and for a program that only used the microphone, and the Workday bar's tooltip for an app in a call. |
| `react-uba/test/workday.test.mjs` | The work ink has no hue and stays clear of every reserved colour, the actor and tile colours included; every kind wears it and Other programs is an outline; noon and midnight; the strip's window; the copied text and the printed page (no idle lines, no raw evidence); the method kept off the report. |

Each negative was watched failing with its rule broken (a pytest plugin that breaks one rule at a time).
