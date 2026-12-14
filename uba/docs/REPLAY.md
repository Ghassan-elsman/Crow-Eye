# Replay the day, the Actions filter and local time

This page describes three parts of the User Behavior window's Activity Story: Replay the day, the Actions row of the filter bar, and the time zone and clock choice. It also covers the bridge slots they read and the tests that hold them.

Replay the day is ported from Crow-Eye Sentinel's console. The action groups and the time preference use the same ids, words and order as the console's. "Sign-ins" and "machine time" therefore mean the same thing in both products.

## 1. Times stay UTC; only the screen converts

Every time the event store holds, and every time the bridge sends or receives, is UTC in the store's own form, `YYYY-MM-DD HH:MM:SS` (from `utils/time_utils`). Nothing in this feature changes that.

`react-uba/src/timepref.js` converts a time for display, and converts a time typed in the filter bar back to UTC before it is sent.

| Choice | What a time is read in |
|---|---|
| **UTC** | UTC, as stored. |
| **Machine** | The evidence machine's own zone. It comes from the case's registry, through `getCaseTimeZone`. Its daylight-saving rule is applied date by date. When the zone is not known, times stay in UTC and the words say so. |
| **Mine** | This computer's zone, the investigator's, as the browser reports it. Daylight saving is included. |

The clock is either **24h** or **AM/PM**. Noon is 12:00 PM and midnight is 12:00 AM.

**Every converted time names its zone.** The words come from `zoneWords`:

- "UTC"
- "machine time, UTC+02:00"
- "your time, UTC+01:00"
- "UTC (machine zone not known)"

These words appear in several places:

- beside the From and Until fields;
- in the replay's header, readout and tooltips;
- on each sign-in band, as the short `zoneTag`;
- in the tooltip of each card's time.

**One zone for the whole UBA window** (round D152-UBATIME3): the story, Replay, the Workday, Time in front and the AI agent page all read the one Time choice, and it starts at **Machine** time (`timepref.DEFAULT_PREF`, `uba_bridge.TIME_PREF_DEFAULT`). Switching it in the filter bar or in the Workday switches every view. It is saved under `uba_view_time_pref`; the older `uba_time_pref`, which held UTC by default, is never read for its zone, so an older version's UTC never pins the window. The global timestamp preference outside the UBA is not this one and is unchanged.

Since round UBA-R4 (R4-9) the story is grouped by the **chosen zone's** day, and its sentences say their hours in that zone: `getBehaviorEvents` and `getDaySummary` take the view's zone (`uba_bridge._view_zone`), and `story_digest.group_repeats(..., zone=)` and `day_summary(..., zone=)` read hours and days through it. A span that ends past midnight names "the next day". The stored words carry UTC hours; `story_digest.zoned_words` says them again in the zone for the single-event lines (input lines, AI-agent turns and sessions), and a fold says its own span once. For **Mine** the page sends its IANA zone name (`tz_name`, from `Intl.DateTimeFormat().resolvedOptions().timeZone`); the bridge takes it out of the filters into `named_zone.NamedZone`, which gives each date its own offset through `zoneinfo` (this computer's local zone without a name). An AI agent's session is regrouped by the zone's day of each of its steps (the extractor keeps per-15-minute counts in `details.quarters`).

**A time typed in the chosen zone is sent as UTC.** `localToUtc` makes the conversion:

- for **Mine**, it uses the browser's own conversion, so a time inside a spring-forward gap moves on by the length of the gap, as the clock did;
- for **Machine**, it solves against the machine's own rule.

`dayBoundsUtc` gives a day of the chosen zone as UTC instants, from midnight to the next midnight. Such a day can be 23 or 25 hours long. The **First day**, **Last day** and **Working hours** presets (09:00 to 17:00) use these bounds.

**The preference is saved in Crow-Eye's global settings** as `uba_view_time_pref`, through `getTimePref` and `setTimePref` (`config.case_history_manager.read_global_setting` and `write_global_setting`). It is the UBA window's one zone: the story, Replay, the Workday, Time in front and the AI agent page all read it. A value that is not a valid choice reads as the default, machine time and 24h. A preference saved by an older version under `uba_time_pref` keeps only its clock, so an old UTC choice never pins the window to UTC (round D152-UBATIME3).

## 2. The machine's zone: `getCaseTimeZone`

`uba/engine/case_time_zone.py` reads the case's registry database, which Crow-Eye's registry parsers fill from `SYSTEM\CurrentControlSet\Control\TimeZoneInformation`.

| Source | What it gives |
|---|---|
| `time_zone` (raw values) | `Bias`, `ActiveTimeBias`, `DaylightBias`, `TimeZoneKeyName`, and the two transition rules, `DaylightStart` and `StandardStart`. Rule bytes may be stored as a Python bytes repr in an older parse or as hex. They are decoded with `registry_binary_parser.parse_tz_transition_rule`, the parser's own decoder; these 16 bytes are not a SYSTEMTIME. The value column is `row_data` in a current parse and `data` in an older one. |
| `TimeZoneInfo` (decoded row) | The name and the offsets when the raw Bias and ActiveTimeBias are missing or unusable; then its bias is the standard offset only when it agrees with its own active_time_bias. It keeps no rule bytes, so that answer has no daylight-saving rule, and its `dst_note` says so. Beside usable raw values it is read for the agreement only: its bias stands in for an unusable raw Bias, its active_time_bias for an unusable raw ActiveTimeBias, each only when it agrees with the other raw value, and its daylight_bias for an unusable raw DaylightBias in either check. |

A bias that an older parse stored unsigned (4294967176 for -120) is signed with `registry_binary_parser.usable_bias` (or `case_time_zone`'s headless copy of it). A bias it cannot use is unknown, never UTC. `TimeZoneInfo`'s bias is the standard offset only when it agrees with ActiveTimeBias: equal to it, or equal once DaylightBias is added. Otherwise the answer is ActiveTimeBias alone, with the standard offset not known. In the same way, with the raw Bias usable and the raw ActiveTimeBias missing or unusable, `TimeZoneInfo`'s active_time_bias is the offset at collection only when it equals the raw Bias, or the raw Bias plus a usable DaylightBias (the raw one first, then `TimeZoneInfo`'s); otherwise the raw Bias is used, and whether daylight saving was in force at collection is not known. An older parse's 0 is never taken. The Behavioural engine's `hour_local` reads the same `active_offset_minutes`. Windows keeps UTC = local + bias, so the offset a person reads is -bias.

The slot answers in one of two shapes:

- `{known: true, name, offset_minutes, active_offset_minutes, dst: {start, end, delta_minutes} | null, dst_note, source}`;
- `{known: false, reason}`.

`start` is when daylight saving begins, in the zone's standard time. `end` is when it ends, in its daylight time. That is the Windows convention, and `timepref.machineOffsetAt` applies it for each instant.

**Year by year.** Windows also holds year-specific rules under `Time Zones\<zone>\Dynamic DST` (FirstEntry, LastEntry, and one TZI per year), and uses a year's own entry before the static rule unless `DynamicDaylightTimeDisabled` is 1; a year before FirstEntry takes FirstEntry's rule, after LastEntry LastEntry's. Both registry parsers store those values in `time_zone` as rows named `Dynamic DST\<value>`, each with a sentence in `decoded` (`registry_binary_parser.dynamic_dst_rows`). The slot then also answers `years: {first, last, rules: {"<year>": {offset_minutes, dst}}}`, and `timepref.machineRuleForYear` / `workday.Zone` take the year's rule. Egypt is the reason: no daylight saving 2015-2022, while the static rule holds only today's. Checked against `SystemTimeToTzSpecificLocalTimeEx` on this zone, 2005-2027 (5,456 instants): no difference; the static rule alone differed on 1,528. A case parsed before this holds no `Dynamic DST` rows and keeps the static rule until it is parsed again.

## 3. The Actions row

`ACTION_GROUPS` in `react-uba/src/styles/tokens.js` is data. It has eight groups, in this order: Sign-ins, Devices, Browser, Programs, Files, Network, AI agents, System. Each group lists its kinds by name in `kinds`, and carries the words of its step, `next` (for example "Next sign-in"). The lists are the Sentinel console's own, so the two products file every kind in the same group. A browser-derived kind such as `credential_storage` or `crypto_wallet` is a Browser action, and `file_download` is a Browser action, not a Files one.

**A chip sets the existing `activities` filter** (`event_store._build_where`) to every kind its group stands for, including the kinds the case shows (`kindsOfGroups`). A group is shown as on when the filter holds all of its kinds (`groupsOn`). The counts on the chips come from the whole case, so a chip that is off still shows how much it would add.

A chip that is on wears the **selection look**: the selection blue, `SELECT_COLOR` (`#2861eb`). It never takes a status or an actor colour.

**`react-uba/test/actiongroups.test.mjs` reads `uba/config/behavior_rules.json`.** It fails when a rule's activity is not listed in a group (`listedGroupOf`), so a new rule cannot fall outside every Actions filter. At run time, a kind that no list names, such as one from an analyst's own rule, falls to its family's prefix (`file_`, `network_`, `ai_agent_`), else to System (`groupOf`), so no filter loses it.

## 4. Replay the day

The replay sits above the story's cards, on the story's own day. That is the day of the time range when the range covers one day of the chosen zone, and the newest day otherwise. A picker, with buttons for the day before and the day after, moves between days.

**The data:** `getDayEvents({day, start, end, filters})` returns one day, oldest first.

- `start` and `end` are the UTC bounds of the chosen zone's midnight to midnight, half-open.
- The day's activities are those that overlap it (`event_store.overlap_where`), not only those starting in it: an activity that began earlier and ends after the day's start is drawn too, and one ending exactly at the day's start is not. The read looks back as far as the longest stored activity reaches (`UBAEventStore.lookback_s`: the store's `longest_span_s` plus an hour). `events_for_day` (the day card) reads the same way.
- Each row carries Python's lane (`stored_lane`) and Python's driver (`event_store.DRIVER_SQL`, as `driver`); `replay.js` `driverLane` and `tokens.js` `driverOf`/`operatorLabel` use them whenever present.
- The story's own filters apply through `event_store._build_where`, so the replay draws exactly what the story lists.
- It returns at most 5,000 slim rows (no evidence), across the whole day, and says how many there were of each class (`flagged_total`/`flagged_sent`, `notable_total`/`notable_sent`, `input_total`/`input_sent`, `routine_total`/`routine_sent`). The rows are filled class by class (`uba_bridge.day_plan`): every suspicious and critical one, then the notable ones, then the input windows, then the routine ones (to about 2,000 rows in all). The input windows always keep 200 places (all of them when fewer), so the keyboard and mouse band never disappears. A class that does not fit is spread evenly over the day's hours (`spread_quota`: an equal share each, a quiet hour's rest to the busy ones, and fewer places than hours go to hours across the whole day, never only the morning), and evenly within each hour (`keep_evenly`).
- It runs off the GUI thread (`ASYNC_SLOTS`), under the store's lock.

The sign-in bars come from `getSessions`. The keyboard and mouse band comes from the day's own `input` activities.

**The model** is `react-uba/src/replay.js`. It is pure, and `test/replay.test.mjs` holds it. Each place on the axis is the number of seconds since the day's midnight in the chosen zone. Each clock is the clock of that instant in the chosen zone, with the zone named.

- **Lanes by actor.** The lanes are the actor groups (`DRIVER_GROUPS`), each in its actor colour. The desktop's slim edition (`uba/edition.py`) draws two: AI agent, the agent's own session records, and Other.
- **Lanes: person.** There is one lane for each person the evidence names (an actor of type User, keyed by SID). Up to 8 people get their own lane, the busiest first; the rest go to "Other people", and activity that names nobody goes to "No person named". The account that was signed in is context, not the person who acted, so it never makes a lane.
- **The whole day is drawn, never only its first hours.** Every suspicious and critical activity the bridge sent is drawn (past its ceiling the cut says "N suspicious or critical ones spread evenly over the day", never "every one"); the notable ones too, up to 1,500 (more are drawn evenly across the day's hours); the routine ones are thinned evenly hour by hour to about 600 in all. The cut is stated on screen, for example "Drawn: 812 of the 9,350 activities of this day, across the whole day: ... (routine events thinned: 1 in 12 shown). 48,500 notable events not drawn; see the event list."
- **Controls:**
  - Play, at 15 minutes, 1 hour or 4 hours of the day per second;
  - Previous and Next;
  - Next sign-in, Next device and the rest, which step to the next activity of the chosen action group;
  - the scrubber;
  - Whole day;
  - Use as the time range, which sets the filter's From and Until in UTC.
- **Drag** across the hours to zoom.
- **Keys:** Space plays and pauses, the arrows step, Home and End jump, Z zooms to the two hours around the playhead, and Escape shows the whole day.
- **The story follows.** The card the playhead stands on is outlined in the selection blue and, while the option is on, scrolled into view. When the story does not show that activity (a filter or a folded lane hides it, or the page has not been read yet), the readout says so, and clicking the activity's mark opens its evidence instead.

**Colour:**

- An activity's mark is its actor's colour, drawn as an **outline**: an actor's colour is never a fill.
- A flagged activity has a red ring; red means urgent only.
- The playhead, the current activity and the drag are the selection blue.
- Sign-ins (context) and keyboard and mouse input (a measure) are neutral grey.

**Motion:** an activity lands as the playhead reaches it, and the drawing settles after a zoom. Both run only under `prefers-reduced-motion: no-preference`. Under reduced motion there is no Play and no speed choice: the whole day is drawn, and Next and Previous move the playhead one activity at a time. The frame loop holds while the window is hidden.

**Layout:** the drawing is as wide as its pane (measured with ResizeObserver), so its words keep their size at 1366 and at 1920 pixels. No flex `gap` is used anywhere, because QtWebEngine's Chromium 83 predates it (`docs/building-a-visualization.md`, section 4).

## 5. Tests

| Test | What it holds |
|---|---|
| `react-uba/test/actiongroups.test.mjs` | The groups' ids, words, order and step words. Every rule's kind is listed in a group. The run-time fall-through. A listed kind beats a prefix. No kind is in two groups. |
| `react-uba/test/timepref.test.mjs` | The machine zone's daylight-saving rule, date by date. An unknown machine zone falls back to UTC and says so. 12-hour clock at noon and midnight. A local range sent as UTC round-trips across the daylight-saving edges, for Mine (Europe/London) and for Machine. A time in the spring gap. Inputs that are not times. 23-hour days. Working hours. |
| `react-uba/test/replay.test.mjs` | The day's activities, in seconds since the zone's midnight. The cap. The input band. Sessions clipped to the day. Both lane modes. Step, the next activity of a group, play, ticks, drag and readout. |
| `uba/tests/test_replay_bridge.py` | `getDayEvents`: the day, the zone's bounds, the story's filters, refusals, and the async answer equal to the sync one. `getCaseTimeZone` from the fixture, a raw key (repr and hex), a zone without clock changes, no zone, and an unsigned bias. The saved time preference, and a value that is not a valid one. |

Run them with `npm test` in `uba/react-uba` and `python -m pytest uba/tests`. After any change under `src/`, run `npm run build`, because the dialog loads `dist/index.html`.
