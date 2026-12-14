# MFT Artifact Knowledge

## 📖 Visual Anatomy Reference (binary structure)

For the **byte-level layout** of an MFT record — `FILE0`/`FILE*` signature, fixup array, sequence number, hard-link count, attribute list (`$STANDARD_INFORMATION`, `$FILE_NAME`, `$DATA`), MACB timestamps in `$SIA` vs `$FNA` streams, resident vs non-resident attributes, data runs — consult the interactive anatomy page:

**https://crow-eye.com/eye-describe/mft_anatomy.html**

This is the authoritative answer to *"how is an MFT record structured on disk?"*. The page renders every byte with annotations and walks the structure attribute by attribute. Cite this URL when surfacing MFT byte-layout questions to the user.

For platform context (where the `$MFT` lives on disk, $LogFile, $UsnJrnl, MBR vs GPT, NTFS boot sector): see **https://crow-eye.com/eye-describe/windows_boot_disk_explorer.html**.

The rest of this file covers the **semantic / forensic** side: what MFT proves, what fields mean, how Crow-Eye parses it.

## Forensic Significance
The Master File Table (MFT) is the core metadata structure of NTFS file systems.
Each file and directory has an MFT entry containing:
- File creation, modification, access, and MFT change timestamps (MACB)
- File size and attributes
- File name and parent directory
- Resident data for small files

## Crow-eye Parsing Logic
Crow-eye uses `MFT_Claw.py` to parse MFT entries.

**Parser Source**: [Artifacts_Collectors/MFT and USN journal/MFT_Claw.py](https://github.com/crow-eye/crow-eye/blob/main/Artifacts_Collectors/MFT%20and%20USN%20journal/MFT_Claw.py)  
**Offline Parser**: [Artifacts_Collectors/offline_parsers/offline_MFTClaw.py](https://github.com/crow-eye/crow-eye/blob/main/Artifacts_Collectors/offline_parsers/offline_MFTClaw.py)

### Key Fields
The whole $MFT is read through its own data runs (record 0's $DATA), so every
fragment is parsed - including deleted entries (`in_use = 0`). A file's
attributes stored in extension records are merged into its base record.

- `record_number` + `mft_sequence_number` (+ `volume_letter`): the file's identity.
  A record number is reused after a delete; the sequence number says which occupant.
- `file_name`: the long (Win32) name when the record has one; the 8.3 alias only when not.
- `file_size`: the unnamed $DATA stream's real size, resident or not (alternate
  data streams are separate rows in `mft_data_attributes`).
- `in_use`, `is_directory`, `has_ads`, `ads_count`, `file_attributes`
- `created_time`, `modified_time`, `accessed_time`, `mft_modified_time`:
  $STANDARD_INFORMATION times (user-settable - the timestomp target).
- `mft_file_names`: every $FILE_NAME of the record (`namespace` 0 POSIX, 1 Win32,
  2 DOS 8.3, 3 Win32+DOS), with its own four times and `parent_record` /
  `parent_sequence`, and `mft_sequence_number`: the sequence of the record that held the
  name. A reused record keeps its earlier occupants' names beside its own; the current names
  are the rows whose `mft_sequence_number` equals the record's in `mft_records`.

## Database Schema
Database `mft_claw_analysis.db`: `mft_records`, `mft_standard_info`,
`mft_file_names`, `mft_data_attributes`. The MFT joined with the USN journal is
`mft_usn_correlated_analysis.db` -> `mft_usn_correlated`, and renames
(old name -> new name) are `mft_usn_correlated_analysis.db` -> `filename_changes`.

## Timestamp Interpretation
`created_time`, `modified_time`, `accessed_time`, `mft_modified_time` in
`mft_records` are the $STANDARD_INFORMATION times (UTC). `mft_file_names` has
the $FILE_NAME times (`created`, `modified`, `accessed`, `mft_modified`), written
by the kernel - $SI creation later than $FN creation is the classic timestomp
signature. A $SI time of 1601 is a zero FILETIME, not a date.

## Who owns a file: $Secure (`ntfs_secure_owners`)
Every record's $STANDARD_INFORMATION holds a `security_id` (`mft_standard_info.security_id`). The
descriptor it names is kept once per volume in the `$Secure` metafile (record 9): the `$SDS` stream
holds the descriptors, the `$SII` index finds one by id. Each parse reads it and stores ONE row per
security_id in `ntfs_secure_owners` (`volume_letter`, `security_id`, `owner_sid`, `owner_name`,
`sds_offset`, `source` = `$SII` live or `$SDS scan` from a collected copy). Every descriptor's hash
is checked; an id that does not check out is left out, never guessed.
- The owner is who OWNS the file (usually the account that created it, or SYSTEM /
  Administrators / TrustedInstaller for Windows' files) - not who last read or changed it.
- `owner_name` is filled for well-known SIDs, and on a live parse from the machine's own accounts;
  otherwise resolve `owner_sid` through the case's user accounts.
- Offline: read only when the volume's `$Secure_$SDS` was collected beside the `$MFT`. Crow-Claw
  collects it with every `$MFT` (raw, after the `$MFT`, named as KAPE names it); the image and
  folder imports file it beside its `$MFT`. It is used only when it is that volume's: its size is
  the size the `$MFT`'s record 9 records for `$SDS`, and it holds the security ids the records use.
  Otherwise (missing, another volume's, or older than the `$MFT`) the table stays empty and the
  parse says why - never another volume's owners. Every record still has its `security_id`.
- A record's history rows (earlier occupants) keep their own security_id; match the current file
  on `mft_records.mft_sequence_number`.

## NTFS integrity checks and the delta parse
Every MFT parse (live or from a collected $MFT) digests each record and runs the integrity
checks; their findings are in `ntfs_integrity_findings` (same database). A second parse of the
same volume in the same case reads every record but parses only those whose stored fields
changed (`parse_mode = 'delta'`); records deleted or reused in between get D1 rows. A change to
the last-access time alone is not re-parsed, so `accessed_time` can be older than the volume's.

How to weigh the rules:
- D7 `si_created_before_fn_created` is common on any Windows install (files deployed from the
  image keep the image's SI times; FN takes the install date) - low on its own, and reported once
  per volume (`_volume`) when widespread. Fresh rows on a delta parse are the interesting ones.
- D3, D9, D10 BAAD and fixup mismatches, D29 on an image: high. D29 on a live volume is low (the
  on-disk bitmap can lag its record by minutes).
- D2 `semantic_changed_lsn_same` (high): a record's content changed since the last parse while its
  LSN did not - written round NTFS (offline, or with raw disk access). Needs a previous parse.
- D4 `usn_journal_deleted` / `usn_journal_recreated` (high): the USN journal the last parse saw is
  gone, or was deleted and created again (a new journal ID) - every change in between is lost from it.
- D6 (high), one row per event, never one per record: `volume_rollback` (the same journal's next USN
  went back - a VM snapshot reverted, an image restored), `logfile_lsn_backwards` ($LogFile went back
  while the journal did not - an offline mount reset the log), `records_lsn_backwards` (records hold
  an older LSN with the same sequence number). `evidence` lists how many records went back.
- Absence of findings is not a clean result when a check was off: check the custody ledger for
  "integrity check disabled".

- Identify files created in a specific time range
- Find deleted files (`in_use = 0` - the record survives, the data may not)
- Trace file system activity by directory (`reconstructed_path` in the correlated DB)

## SQL Query Templates

**IMPORTANT PRIORITY:** If the database `mft_usn_correlated_analysis.db` exists in the case directory, query it instead of `mft_claw_analysis.db`: it has full paths and both time sets per file.

- **Files and their times (`mft_usn_correlated_analysis.db`):**
  ```sql
  SELECT reconstructed_path, si_creation_time, si_modification_time, fn_creation_time, file_size FROM mft_usn_correlated WHERE has_mft_record = 1 GROUP BY volume_letter, mft_record_number, mft_sequence_number ORDER BY si_modification_time DESC LIMIT 20;
  ```

- **Timestomp candidates (`mft_usn_correlated_analysis.db`):**
  ```sql
  SELECT DISTINCT reconstructed_path, si_creation_time, fn_creation_time FROM mft_usn_correlated WHERE has_mft_record = 1 AND si_creation_time > fn_creation_time AND fn_creation_time >= '2008-01-01' LIMIT 50;
  ```

- **NTFS integrity findings, most serious first (`mft_claw_analysis.db`):**
  ```sql
  SELECT severity, rule, check_name, record_number, file_name, detail, evidence FROM ntfs_integrity_findings ORDER BY CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 WHEN 'low' THEN 2 ELSE 3 END, rule LIMIT 50;
  ```

- **Files and their owners (`mft_claw_analysis.db`):**
  ```sql
  SELECT r.file_name, o.owner_sid, o.owner_name FROM mft_records r JOIN mft_standard_info s ON s.record_number = r.record_number AND s.volume_letter = r.volume_letter JOIN ntfs_secure_owners o ON o.volume_letter = s.volume_letter AND o.security_id = s.security_id WHERE r.in_use = 1 AND o.owner_sid LIKE 'S-1-5-21-%' LIMIT 50;
  ```

- **Timestomp judged in ticks (`mft_claw_analysis.db`):**
  ```sql
  SELECT s.record_number, s.file_name, s.created_filetime, f.created_filetime AS fn_created_filetime FROM mft_standard_info s JOIN mft_file_names f ON f.record_number = s.record_number AND f.volume_letter = s.volume_letter AND f.namespace <> 2 WHERE s.created_filetime < f.created_filetime LIMIT 50;
  ```

- **Deleted entries (`mft_claw_analysis.db` - ONLY if the correlated DB is missing):**
  ```sql
  SELECT record_number, mft_sequence_number, file_name, file_size, modified_time FROM mft_records WHERE in_use = 0 ORDER BY modified_time DESC LIMIT 20;
  ```
