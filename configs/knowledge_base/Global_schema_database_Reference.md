# Global Database Schema Reference

This document contains the comprehensive schema for all parsed artifacts and correlation databases. Use this reference to write precise SQL queries without needing to call `get_schema` first.

**`parsed_at` is parser bookkeeping** — it records when Crow-Eye parsed the artifact, not when the artifact activity occurred. Never use it as an event time. Case databases written by older Crow-Eye builds may still carry the legacy names `timestamp` (registry tables), `parsed_timestamp` (ShimCache), `parse_timestamp` (SRUM metadata) or `inserted_at` (USN); check the actual schema before querying an older case.

**`last_written` is an UPPER BOUND, not an event time.** It is the containing key's own last-write time, and writing any value under a key updates the whole key — so all it establishes is *"not written after T"*. `time_basis` says how it was derived, and the two values mean different things:

| `time_basis` | what `last_written` is |
|---|---|
| `value (txn log)` | the exact time that value changed, recovered from the transaction log |
| `key upper bound` | the key's write time — the value changed at or before this |

A key with one timestamp and three values under it gives the same `last_written` to all three, and that is wrong for at least two of them. Never present a `key upper bound` time as when something happened; say "at or before". The GUI renders these as `<= T` for exactly this reason, while the database keeps the bare timestamp so it can be sorted and compared.

**`*_decoded` columns hold the readable form, and are EMPTY when there was nothing to decode.** `value_decoded`, `data_decoded` and `row_decoded` are never a copy of the raw value — a blank means "this value is already plain, or Crow-Eye has no rule for it", not "decoding failed". So:

- to find the rows that carry a decode, use `WHERE data_decoded <> ''` (or the relevant `*_decoded` column), not `IS NOT NULL`;
- the raw column (`data`, `value`, `value_raw`, `row_data`) stays authoritative — quote it when the question is what the registry holds, and the decoded one when the question is what it means;
- what gets decoded: locale ids (`0409` -> `English (United States)`), 0/1 switches (-> `enabled` / `disabled`), `%VARIABLE%` paths expanded from the evidence's own environment, W32Time `NtpServer` flag bytes, FILETIMEs embedded in blobs, and the Taskband pinned-item list. Performance counters, enumerations and version numbers are deliberately left raw.


## Database: `amcache.db`

One table per `Root` subkey of `Amcache.hve`. `key_last_write` is the
registry key's own LastWriteTime - when Windows wrote the entry - and is
when the Compatibility Appraiser wrote the entry, not when anything ran, and
it is batch-written so it orders some tables usefully and others not at all.
`parsed_at` is when Crow-Eye
ran and belongs on no timeline.

Ten of these store one row per registry value (`entry`, `name`, `value`)
rather than fixed columns: `DeviceCensus`, which carries 237 distinct
value names and grows every Windows release, and nine subkeys that were
empty on every system available, whose columns therefore could not be
verified against real data.




### Table: `AmcacheCarvedKeys`

| Column | Type |
|---|---|
| `id` | TEXT |
| `cell_offset` | TEXT |
| `key_name` | TEXT |
| `key_path` | TEXT |
| `parent_resolved` | TEXT |
| `key_last_write` | TEXT |
| `subkey_count` | TEXT |
| `value_count` | TEXT |
| `record_state` | TEXT |
| `parsed_at` | TEXT |


### Table: `AmcacheCarvedValues`

| Column | Type |
|---|---|
| `id` | TEXT |
| `cell_offset` | TEXT |
| `parent_cell_offset` | TEXT |
| `key_path` | TEXT |
| `value_name` | TEXT |
| `value_type` | TEXT |
| `data_size` | TEXT |
| `is_inline` | TEXT |
| `data` | TEXT |
| `record_state` | TEXT |
| `parsed_at` | TEXT |


### Table: `AmcacheHiveState`

One row per Amcache.hve read, with the columns of `registry_hive_state`: how the hive was acquired, whether Windows had it open mid-transaction, and whether its `.LOG1`/`.LOG2` were replayed before parsing. `acquisition_route` is `file:collected` for a collected file (offline) and `export:ntsavekeyex` for a live parse, which reads the kernel's snapshot of the hive. That snapshot already holds what the logs would apply, so `was_dirty` is NULL ("not applicable") on that route, never 0. On `file:collected`, `was_dirty = 1` with `replayed = 0` means the AmCache rows may not be the hive's final state, and `reason` says why. `reorganized_at` is when Windows last compacted the hive. A recent date there means an empty `AmcacheCarvedKeys` is not evidence that nothing was deleted. A parse that reads the same hive in the same state again adds no row. All columns are stored as TEXT, as in every AmCache table.

| Column | Type |
|---|---|
| `id` | TEXT |
| `hive_name` | TEXT |
| `hive_path` | TEXT |
| `sequence_1` | TEXT |
| `sequence_2` | TEXT |
| `was_dirty` | TEXT |
| `logs_found` | TEXT |
| `log_format` | TEXT |
| `replayed` | TEXT |
| `entries_applied` | TEXT |
| `pages_applied` | TEXT |
| `highest_sequence` | TEXT |
| `source_sha256` | TEXT |
| `acquisition_route` | TEXT |
| `reorganized_at` | TEXT |
| `reason` | TEXT |
| `parsed_at` | TEXT |


### Table: `DeviceCensus`

| Column | Type |
|---|---|
| `id` | TEXT |
| `entry` | TEXT |
| `name` | TEXT |
| `value` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `DriverPackageExtended`

| Column | Type |
|---|---|
| `id` | TEXT |
| `entry` | TEXT |
| `name` | TEXT |
| `value` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryAcpiPhatHealthRecord`

| Column | Type |
|---|---|
| `id` | TEXT |
| `entry` | TEXT |
| `name` | TEXT |
| `value` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryAcpiPhatVersionElement`

| Column | Type |
|---|---|
| `id` | TEXT |
| `entry` | TEXT |
| `name` | TEXT |
| `value` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryApplication`

| Column | Type |
|---|---|
| `id` | TEXT |
| `program_id` | TEXT |
| `name` | TEXT |
| `version` | TEXT |
| `publisher` | TEXT |
| `language` | TEXT |
| `source` | TEXT |
| `root_dir_path` | TEXT |
| `default_value` | TEXT |
| `program_instance_id` | TEXT |
| `store_app_type` | TEXT |
| `inbox_modern_app` | TEXT |
| `manifest_path` | TEXT |
| `package_full_name` | TEXT |
| `install_date` | TEXT |
| `hidden_arp` | TEXT |
| `uninstall_string` | TEXT |
| `registry_key_path` | TEXT |
| `msi_package_code` | TEXT |
| `msi_product_code` | TEXT |
| `msi_install_date` | TEXT |
| `bundle_manifest_path` | TEXT |
| `user_sid` | TEXT |
| `install_date_utc` | TEXT |
| `msi_install_date_utc` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryApplicationAppV`

| Column | Type |
|---|---|
| `id` | TEXT |
| `entry` | TEXT |
| `name` | TEXT |
| `value` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryApplicationDriver`

| Column | Type |
|---|---|
| `id` | TEXT |
| `entry` | TEXT |
| `name` | TEXT |
| `value` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryApplicationFile`

| Column | Type |
|---|---|
| `id` | TEXT |
| `program_id` | TEXT |
| `file_id` | TEXT |
| `lower_case_long_path` | TEXT |
| `name` | TEXT |
| `binary_type` | TEXT |
| `link_date` | TEXT |
| `size` | TEXT |
| `language` | TEXT |
| `usn` | TEXT |
| `bin_file_version` | TEXT |
| `bin_product_version` | TEXT |
| `product_version` | TEXT |
| `version` | TEXT |
| `product_name` | TEXT |
| `publisher` | TEXT |
| `original_file_name` | TEXT |
| `appx_package_full_name` | TEXT |
| `is_os_component` | TEXT |
| `appx_package_relative_id` | TEXT |
| `link_date_utc` | TEXT |
| `file_id_is_partial` | TEXT |
| `file_id_verified` | TEXT |
| `program_association` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryApplicationFramework`

| Column | Type |
|---|---|
| `id` | TEXT |
| `entry` | TEXT |
| `name` | TEXT |
| `value` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryApplicationShortcut`

| Column | Type |
|---|---|
| `id` | TEXT |
| `shortcut_path` | TEXT |
| `shortcut_target_path` | TEXT |
| `shortcut_aumid` | TEXT |
| `shortcut_program_id` | TEXT |
| `default_value` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryDeviceContainer`

| Column | Type |
|---|---|
| `id` | TEXT |
| `model_name` | TEXT |
| `icon` | TEXT |
| `friendly_name` | TEXT |
| `model_number` | TEXT |
| `manufacturer` | TEXT |
| `model_id` | TEXT |
| `primary_category` | TEXT |
| `categories` | TEXT |
| `is_machine_container` | TEXT |
| `discovery_method` | TEXT |
| `is_connected` | TEXT |
| `is_active` | TEXT |
| `is_paired` | TEXT |
| `is_networked` | TEXT |
| `state` | TEXT |
| `default_value` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryDeviceInterface`

| Column | Type |
|---|---|
| `id` | TEXT |
| `accelerometer3_d` | TEXT |
| `activity_detection` | TEXT |
| `ambient_light` | TEXT |
| `barometer` | TEXT |
| `custom` | TEXT |
| `floor_elevation` | TEXT |
| `geomagnetic_orientation` | TEXT |
| `gravity_vector` | TEXT |
| `gyrometer3_d` | TEXT |
| `humidity` | TEXT |
| `linear_accelerometer` | TEXT |
| `magnetometer3_d` | TEXT |
| `orientation` | TEXT |
| `pedometer` | TEXT |
| `proximity` | TEXT |
| `relative_orientation` | TEXT |
| `simple_device_orientation` | TEXT |
| `temperature` | TEXT |
| `energy_meter` | TEXT |
| `hinge_angle` | TEXT |
| `presence_capabilities` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryDeviceMediaClass`

| Column | Type |
|---|---|
| `id` | TEXT |
| `audio_render_driver` | TEXT |
| `audio_capture_driver` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryDevicePci`

| Column | Type |
|---|---|
| `id` | TEXT |
| `entry` | TEXT |
| `name` | TEXT |
| `value` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryDevicePnp`

| Column | Type |
|---|---|
| `id` | TEXT |
| `model` | TEXT |
| `manufacturer` | TEXT |
| `driver_name` | TEXT |
| `parent_id` | TEXT |
| `matching_id` | TEXT |
| `class` | TEXT |
| `class_guid` | TEXT |
| `description` | TEXT |
| `enumerator` | TEXT |
| `service` | TEXT |
| `install_state` | TEXT |
| `device_state` | TEXT |
| `inf` | TEXT |
| `driver_ver_date` | TEXT |
| `install_date` | TEXT |
| `first_install_date` | TEXT |
| `driver_package_strong_name` | TEXT |
| `driver_ver_version` | TEXT |
| `container_id` | TEXT |
| `problem_code` | TEXT |
| `provider` | TEXT |
| `driver_id` | TEXT |
| `bus_reported_description` | TEXT |
| `hwid` | TEXT |
| `extended_infs` | TEXT |
| `compid` | TEXT |
| `stackid` | TEXT |
| `upper_class_filters` | TEXT |
| `lower_class_filters` | TEXT |
| `upper_filters` | TEXT |
| `lower_filters` | TEXT |
| `device_interface_classes` | TEXT |
| `location_paths` | TEXT |
| `default_value` | TEXT |
| `install_date_utc` | TEXT |
| `first_install_date_utc` | TEXT |
| `driver_ver_date_utc` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryDeviceSensor`

| Column | Type |
|---|---|
| `id` | TEXT |
| `entry` | TEXT |
| `name` | TEXT |
| `value` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryDeviceUsbHubClass`

| Column | Type |
|---|---|
| `id` | TEXT |
| `total_user_connectable_ports` | TEXT |
| `total_user_connectable_type_cports` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryDriverBinary`

| Column | Type |
|---|---|
| `id` | TEXT |
| `driver_name` | TEXT |
| `inf` | TEXT |
| `driver_version` | TEXT |
| `product` | TEXT |
| `product_version` | TEXT |
| `wdf_version` | TEXT |
| `driver_company` | TEXT |
| `driver_package_strong_name` | TEXT |
| `service` | TEXT |
| `driver_in_box` | TEXT |
| `driver_signed` | TEXT |
| `driver_is_kernel_mode` | TEXT |
| `driver_id` | TEXT |
| `driver_last_write_time` | TEXT |
| `driver_type` | TEXT |
| `driver_time_stamp` | TEXT |
| `driver_check_sum` | TEXT |
| `image_size` | TEXT |
| `default_value` | TEXT |
| `driver_last_write_time_utc` | TEXT |
| `driver_time_stamp_utc` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryDriverPackage`

| Column | Type |
|---|---|
| `id` | TEXT |
| `class_guid` | TEXT |
| `class` | TEXT |
| `directory` | TEXT |
| `date` | TEXT |
| `version` | TEXT |
| `provider` | TEXT |
| `submission_id` | TEXT |
| `driver_in_box` | TEXT |
| `inf` | TEXT |
| `flight_ids` | TEXT |
| `recovery_ids` | TEXT |
| `is_active` | TEXT |
| `hwids` | TEXT |
| `sysfile` | TEXT |
| `date_utc` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryMiscellaneous`

| Column | Type |
|---|---|
| `id` | TEXT |
| `exists` | TEXT |
| `value` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryMiscellaneousMemorySlotArrayInfo`

| Column | Type |
|---|---|
| `id` | TEXT |
| `slot` | TEXT |
| `type` | TEXT |
| `type_details` | TEXT |
| `speed` | TEXT |
| `capacity` | TEXT |
| `model` | TEXT |
| `manufacturer` | TEXT |
| `total_width` | TEXT |
| `data_width` | TEXT |
| `memory_error_correction` | TEXT |
| `default_value` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryMiscellaneousUser`

| Column | Type |
|---|---|
| `id` | TEXT |
| `original_name` | TEXT |
| `exists` | TEXT |
| `value` | TEXT |
| `user_id` | TEXT |
| `standard_user_hash` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryMiscellaneousUupInfo`

| Column | Type |
|---|---|
| `id` | TEXT |
| `identifier` | TEXT |
| `version` | TEXT |
| `source` | TEXT |
| `previous_version` | TEXT |
| `last_activated_version` | TEXT |
| `default_value` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `InventoryMiscellaneousWAMAccounts`

| Column | Type |
|---|---|
| `id` | TEXT |
| `entry` | TEXT |
| `name` | TEXT |
| `value` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `Mare`

| Column | Type |
|---|---|
| `id` | TEXT |
| `flags` | TEXT |
| `default_value` | TEXT |
| `restore` | TEXT |
| `root_dir_path` | TEXT |
| `sdbentryguid` | TEXT |
| `path` | TEXT |
| `program_id` | TEXT |
| `far` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `MareBackupApps`

| Column | Type |
|---|---|
| `id` | TEXT |
| `hash` | TEXT |
| `sid_state` | TEXT |
| `default_value` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `UnknownSubkeys`

| Column | Type |
|---|---|
| `id` | TEXT |
| `subkey_name` | TEXT |
| `data` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |

## Database: `LnkDB.db`

### Table: `LNK_Files`

`Target_Source` names the structure the target was recovered from, because a shortcut does not have
to record it the same way twice:

- `LinkInfo` - a literal path, the classic case.
- `EnvironmentVariableDataBlock` - the shortcut sets ForceNoLinkInfo and stores the target as a
  variable reference, e.g. `%windir%\system32\mstsc.exe`. Most of a stock Start Menu is like this.
  **The value is stored unexpanded**: expanding it would use the environment of the machine running
  Crow-Eye, which for an image acquired elsewhere is the wrong machine.
- `IDList` - reconstructed from the shell item chain, and only used when it reduces to a
  drive-letter or UNC path. A shell-namespace path stays in `Property_Metadata.IDList_Path` rather
  than being presented as a target.
- empty - the entry records no recoverable target, e.g. a DestList row with no embedded shortcut.

Measured against Windows' own `WScript.Shell` resolver over 144 real shortcuts: 106 exact matches,
32 in variable form, none missing and none wrong.

| Column | Type |
|---|---|
| `Source_Name` | TEXT |
| `Source_Path` | TEXT |
| `Owner_UID` | INTEGER |
| `Owner_GID` | INTEGER |
| `File_Permission` | TEXT |
| `Num_Hard_Links` | INTEGER |
| `Device_ID` | INTEGER |
| `Inode_Number` | INTEGER |
| `Time_Access` | TEXT |
| `Time_Creation` | TEXT |
| `Time_Modification` | TEXT |
| `LNK_Class_ID` | TEXT |
| `Link_Flags` | TEXT |
| `File_Attributes_Flags` | TEXT |
| `FileSize` | TEXT |
| `IconIndex` | INTEGER |
| `Show_Window_Command` | TEXT |
| `Hot_Key_Flags` | TEXT |
| `Hot_Key_Value` | TEXT |
| `Local_Path` | TEXT |
| `Target_Source` | TEXT |
| `Network_Share_Name` | TEXT |
| `Common_Path` | TEXT |
| `Relative_Path` | TEXT |
| `Working_Directory` | TEXT |
| `Command_Line_Arguments` | TEXT |
| `Icon_Location` | TEXT |
| `Description` | TEXT |
| `Volume_Type` | TEXT |
| `Volume_Serial` | TEXT |
| `Volume_Label` | TEXT |
| `MFT_Entry_Number` | TEXT |
| `MFT_Sequence_Number` | TEXT |
| `Tracker_NetBIOS` | TEXT |
| `Tracker_MAC` | TEXT |
| `Property_Metadata` | TEXT |
| `Darwin_ID` | TEXT |
| `Environment_Variables` | TEXT |
| `Known_Folder_GUID` | TEXT |

### Table: `Automatic_JumpLists`

| Column | Type |
|---|---|
| `Source_Name` | TEXT |
| `Source_Path` | TEXT |
| `entry_number` | TEXT |
| `Owner_UID` | INTEGER |
| `Owner_GID` | INTEGER |
| `File_Permission` | TEXT |
| `Num_Hard_Links` | INTEGER |
| `Device_ID` | INTEGER |
| `Inode_Number` | INTEGER |
| `AppID` | TEXT |
| `AppType` | TEXT |
| `AppDesc` | TEXT |
| `Time_Access` | TEXT |
| `Time_Creation` | TEXT |
| `Time_Modification` | TEXT |
| `LNK_Class_ID` | TEXT |
| `Link_Flags` | TEXT |
| `File_Attributes_Flags` | TEXT |
| `FileSize` | TEXT |
| `IconIndex` | INTEGER |
| `Show_Window_Command` | TEXT |
| `Hot_Key_Flags` | TEXT |
| `Hot_Key_Value` | TEXT |
| `Local_Path` | TEXT |
| `Target_Source` | TEXT |
| `Network_Share_Name` | TEXT |
| `Common_Path` | TEXT |
| `Relative_Path` | TEXT |
| `Working_Directory` | TEXT |
| `Command_Line_Arguments` | TEXT |
| `Icon_Location` | TEXT |
| `Description` | TEXT |
| `Volume_Type` | TEXT |
| `Volume_Serial` | TEXT |
| `Volume_Label` | TEXT |
| `MFT_Entry_Number` | TEXT |
| `MFT_Sequence_Number` | TEXT |
| `Tracker_NetBIOS` | TEXT |
| `Tracker_MAC` | TEXT |
| `DestList_Version_Number` | INTEGER |
| `DestList_OS_Version` | TEXT |
| `DestList_Total_Current_Entries` | INTEGER |
| `DestList_Total_Pinned_Entries` | INTEGER |
| `DestList_Last_ID` | INTEGER |
| `DestList_Actions_Count` | INTEGER |
| `DestList_Checksum` | TEXT |
| `DestList_New_Volume_ID` | TEXT |
| `DestList_New_Object_ID` | TEXT |
| `Birth_Volume_ID` | TEXT |
| `Birth_Object_ID` | TEXT |
| `Birth_Object_ID_MAC` | TEXT |
| `DestList_Access_Counter` | INTEGER |
| `DestList_Pin_Status` | TEXT |
| `Embedded_LNK` | TEXT |
| `Property_Metadata` | TEXT |
| `Darwin_ID` | TEXT |
| `Environment_Variables` | TEXT |
| `Known_Folder_GUID` | TEXT |

### Table: `Custom_JumpLists`

| Column | Type |
|---|---|
| `entry_id` | INTEGER |
| `Source_Name` | TEXT |
| `Source_Path` | TEXT |
| `Owner_UID` | INTEGER |
| `Owner_GID` | INTEGER |
| `File_Permission` | TEXT |
| `Num_Hard_Links` | INTEGER |
| `Device_ID` | INTEGER |
| `Inode_Number` | INTEGER |
| `AppID` | TEXT |
| `AppType` | TEXT |
| `AppDesc` | TEXT |
| `Category` | TEXT |
| `Footer_Signature_Valid` | INTEGER |
| `Time_Access` | TEXT |
| `Time_Creation` | TEXT |
| `Time_Modification` | TEXT |
| `LNK_Class_ID` | TEXT |
| `Link_Flags` | TEXT |
| `File_Attributes_Flags` | TEXT |
| `FileSize` | TEXT |
| `IconIndex` | INTEGER |
| `Show_Window_Command` | TEXT |
| `Hot_Key_Flags` | TEXT |
| `Hot_Key_Value` | TEXT |
| `Local_Path` | TEXT |
| `Target_Source` | TEXT |
| `Network_Share_Name` | TEXT |
| `Common_Path` | TEXT |
| `Relative_Path` | TEXT |
| `Working_Directory` | TEXT |
| `Command_Line_Arguments` | TEXT |
| `Icon_Location` | TEXT |
| `Description` | TEXT |
| `Volume_Type` | TEXT |
| `Volume_Serial` | TEXT |
| `Volume_Label` | TEXT |
| `MFT_Entry_Number` | TEXT |
| `MFT_Sequence_Number` | TEXT |
| `Tracker_NetBIOS` | TEXT |
| `Tracker_MAC` | TEXT |
| `Embedded_LNK` | TEXT |
| `Property_Metadata` | TEXT |
| `Darwin_ID` | TEXT |
| `Environment_Variables` | TEXT |
| `Known_Folder_GUID` | TEXT |


## Database: `Log_Claw.db`

### Table: `SystemLogs`

| Column | Type |
|---|---|
| `EventID` | INTEGER |
| `Source` | TEXT |
| `EventType` | TEXT |
| `Category` | TEXT |
| `EventTimestampUTC` | TEXT |
| `ComputerName` | TEXT |
| `User` | TEXT |
| `Keywords` | TEXT |
| `EventDescription` | TEXT |


### Table: `ApplicationLogs`

| Column | Type |
|---|---|
| `EventID` | INTEGER |
| `Source` | TEXT |
| `EventType` | TEXT |
| `Category` | TEXT |
| `EventTimestampUTC` | TEXT |
| `ComputerName` | TEXT |
| `User` | TEXT |
| `Keywords` | TEXT |
| `EventDescription` | TEXT |


### Table: `SecurityLogs`

| Column | Type |
|---|---|
| `EventID` | INTEGER |
| `Source` | TEXT |
| `EventType` | TEXT |
| `Category` | TEXT |
| `EventTimestampUTC` | TEXT |
| `ComputerName` | TEXT |
| `User` | TEXT |
| `Keywords` | TEXT |
| `TaskCategory` | TEXT |
| `EventDescription` | TEXT |


### Table: `partition_diagnostic`

| Column | Type |
|---|---|
| `EventID` | INTEGER |
| `EventTimestampUTC` | TEXT |
| `ComputerName` | TEXT |
| `RecordNumber` | INTEGER |
| `DiskNumber` | INTEGER |
| `BusType` | INTEGER |
| `Manufacturer` | TEXT |
| `Model` | TEXT |
| `Revision` | TEXT |
| `SerialNumber` | TEXT |
| `ParentId` | TEXT |
| `Location` | TEXT |
| `Capacity` | INTEGER |
| `PartitionStyle` | INTEGER |
| `PartitionCount` | INTEGER |
| `DiskId` | TEXT |
| `AdapterId` | TEXT |
| `RegistryId` | TEXT |
| `UserRemovalPolicy` | TEXT |
| `EventData` | TEXT |


### Table: `driver_frameworks_usermode`

| Column | Type |
|---|---|
| `EventID` | INTEGER |
| `EventTimestampUTC` | TEXT |
| `ComputerName` | TEXT |
| `User` | TEXT |
| `RecordNumber` | INTEGER |
| `InstanceId` | TEXT |
| `SerialNumber` | TEXT |
| `LifetimeId` | TEXT |
| `MajorCode` | INTEGER |
| `MinorCode` | INTEGER |
| `Status` | INTEGER |
| `EventData` | TEXT |


### Table: `setupapi_dev_log`

| Column | Type |
|---|---|
| `section_title` | TEXT |
| `section_kind` | TEXT |
| `section_subject` | TEXT |
| `device_instance_id` | TEXT |
| `serial_number` | TEXT |
| `section_start_local` | TEXT |
| `section_start_utc` | TEXT |
| `section_end_local` | TEXT |
| `section_end_utc` | TEXT |
| `exit_status` | TEXT |
| `boot_session_local` | TEXT |
| `time_basis` | TEXT |
| `source_file` | TEXT |
| `parsed_at` | TEXT |


## Database: `mft_claw_analysis.db`

### Table: `mft_records`

| Column | Type |
|---|---|
| `record_number` | INTEGER |
| `file_name` | TEXT |
| `volume_letter` | TEXT |
| `extension` | TEXT |
| `file_size` | INTEGER |
| `in_use` | INTEGER |
| `is_directory` | INTEGER |
| `flags` | INTEGER |
| `mft_sequence_number` | INTEGER |
| `has_ads` | INTEGER |
| `ads_count` | INTEGER |
| `created_time` | TIMESTAMP |
| `modified_time` | TIMESTAMP |
| `accessed_time` | TIMESTAMP |
| `mft_modified_time` | TIMESTAMP |
| `file_attributes` | INTEGER |
| `lsn` | INTEGER |
| `fixup_ok` | INTEGER |

`lsn` is the record's $LogFile sequence number (header 0x08) as of the parse that last stored the
row; `fixup_ok` is 1 when the update-sequence check passed (0: a torn read, or a record written
without its update sequence). A delta re-parse leaves an unchanged record's row as it was.


### Table: `mft_standard_info`

| Column | Type |
|---|---|
| `record_number` | INTEGER |
| `file_name` | TEXT |
| `volume_letter` | TEXT |
| `created` | TIMESTAMP |
| `modified` | TIMESTAMP |
| `accessed` | TIMESTAMP |
| `mft_modified` | TIMESTAMP |
| `flags` | INTEGER |
| `max_versions` | INTEGER |
| `version_number` | INTEGER |
| `class_id` | INTEGER |
| `owner_id` | INTEGER |
| `security_id` | INTEGER |
| `quota_charged` | INTEGER |
| `usn` | INTEGER |
| `created_filetime` | INTEGER |
| `modified_filetime` | INTEGER |
| `accessed_filetime` | INTEGER |
| `mft_modified_filetime` | INTEGER |

The `*_filetime` columns are the raw FILETIME values (100 ns ticks since 1601, UTC); the TIMESTAMP
columns keep whole seconds. Compare ticks to judge a timestomp. NULL on rows from cases parsed
before these columns existed.


### Table: `mft_file_names`

| Column | Type |
|---|---|
| `record_number` | INTEGER |
| `file_name` | TEXT |
| `volume_letter` | TEXT |
| `parent_record` | INTEGER |
| `parent_sequence` | INTEGER |
| `namespace` | INTEGER |
| `created` | TIMESTAMP |
| `modified` | TIMESTAMP |
| `accessed` | TIMESTAMP |
| `mft_modified` | TIMESTAMP |
| `allocated_size` | INTEGER |
| `real_size` | INTEGER |
| `flags` | INTEGER |
| `created_filetime` | INTEGER |
| `modified_filetime` | INTEGER |
| `accessed_filetime` | INTEGER |
| `mft_modified_filetime` | INTEGER |
| `mft_sequence_number` | INTEGER |

`mft_sequence_number` is the sequence number of the record that held the name when it was read. A
re-parse keeps the names of a record's earlier occupants beside the current ones: the record's
current names are the rows whose `mft_sequence_number` equals `mft_records.mft_sequence_number`
(one less for a deleted record). NULL on rows from cases parsed before the column existed.


### Table: `mft_data_attributes`

| Column | Type |
|---|---|
| `record_number` | INTEGER |
| `file_name` | TEXT |
| `volume_letter` | TEXT |
| `attribute_name` | TEXT |
| `resident` | INTEGER |
| `size` | INTEGER |
| `data_type` | TEXT |


### Table: `ntfs_secure_owners`

The owner of each security descriptor in the volume's `$Secure` metafile: one row per
`security_id`, read through the `$SII` index from the `$SDS` stream (live), or by scanning a
collected `$Secure_$SDS` (offline). Join `mft_standard_info.security_id` (with `volume_letter`) to
name a file's owner - the account that owns the file, not who last used it. Every descriptor's
hash is checked; an id that does not check out is absent rather than guessed.

| Column | Type |
|---|---|
| `volume_letter` | TEXT |
| `security_id` | INTEGER |
| `owner_sid` | TEXT |
| `owner_name` | TEXT |
| `sds_offset` | INTEGER |
| `source` | TEXT |
| `parsed_at` | TEXT |


### Table: `ntfs_integrity_findings`

What the NTFS integrity checks found while the MFT was parsed. One row per finding;
`finding_id` (PRIMARY KEY) is rule.check|volume|record|sequence|LSN, so a re-parse that finds the
same thing stores nothing new. `evidence` is JSON with the values compared (FILETIME ticks with
their UTC text, LSNs, sizes). `manifest_id` names the integrity manifest written for that volume
and parse in the case's custody ledger (logs/custody_ledger.jsonl, event "ntfs integrity manifest").

| Column | Type |
|---|---|
| `finding_id` | TEXT |
| `volume_letter` | TEXT |
| `volume_id` | TEXT |
| `rule` | TEXT |
| `check_name` | TEXT |
| `check_group` | TEXT |
| `severity` | TEXT |
| `record_number` | INTEGER |
| `sequence_number` | INTEGER |
| `lsn` | INTEGER |
| `file_name` | TEXT |
| `detail` | TEXT |
| `evidence` | TEXT |
| `manifest_id` | TEXT |
| `parse_mode` | TEXT |
| `parsed_at` | TEXT |

`rule`: D1 change between parses (record_deleted, record_reused, record_cleared - severity info),
D3 record LSN above the highest $LogFile LSN, D4 USN journal state, D5 $LogFile restart pages,
D7 $STANDARD_INFORMATION earlier than $FILE_NAME (si_created_before_fn_created; si_mft_changed_before_fn_created =
created AND entry-changed both earlier), D9 a wiped or emptied in-use record, D10 structure (BAAD,
fixup mismatch, bytes in use, link count), D29 the $MFT bitmap against the in-use flag. A
`check_name` ending in `_volume` is one row for a volume-wide pattern; `_more` counts findings
past the per-check listing cap. `severity` is high / medium / low / info. `parse_mode` is full or
delta. An empty table is not proof of a clean volume when a check was turned off: the ledger has
an "integrity check disabled" line for each.


## Database: `mft_usn_correlated_analysis.db`

### Table: `mft_usn_correlated`

| Column | Type |
|---|---|
| `mft_record_number` | INTEGER |
| `fn_filename` | TEXT |
| `mft_sequence_number` | INTEGER |
| `mft_flags` | TEXT |
| `is_directory` | INTEGER |
| `is_deleted` | INTEGER |
| `si_creation_time` | TEXT |
| `si_modification_time` | TEXT |
| `si_access_time` | TEXT |
| `si_mft_entry_change_time` | TEXT |
| `si_file_attributes` | TEXT |
| `fn_parent_record_number` | INTEGER |
| `fn_parent_sequence_number` | INTEGER |
| `fn_namespace` | TEXT |
| `fn_creation_time` | TEXT |
| `fn_modification_time` | TEXT |
| `fn_access_time` | TEXT |
| `fn_mft_entry_change_time` | TEXT |
| `fn_allocated_size` | INTEGER |
| `fn_real_size` | INTEGER |
| `fn_file_attributes` | TEXT |
| `reconstructed_path` | TEXT |
| `usn_event_id` | INTEGER |
| `usn_timestamp` | TEXT |
| `usn_reason` | TEXT |
| `usn_source_info` | TEXT |
| `usn_file_attributes` | TEXT |
| `usn_filename` | TEXT |
| `usn_frn` | TEXT |
| `usn_parent_frn` | TEXT |
| `usn_security_id` | INTEGER |
| `usn_journal_id` | INTEGER |
| `usn_major_version` | INTEGER |
| `usn_record_length` | INTEGER |
| `has_mft_record` | INTEGER |
| `has_usn_event` | INTEGER |
| `correlation_confidence` | TEXT |
| `filename_change_timeline` | TEXT |
| `namespace_evolution` | TEXT |
| `created_at` | TEXT |

`reconstructed_path` is set on journal-only rows too (`has_mft_record = 0`): the
journal's name under its parent folder, the folder taken from the MFT or, when
the folder is gone, named from the journal's own records. A path segment
`[Reused Parent: N]` means the folder record now holds another folder (the
parent's sequence number no longer matches); `[Unknown Parent: N]` means no
source names it. `filename_change_timeline` lists the file's renames
("time old -> new", from `filename_changes`); `namespace_evolution` lists the
record's OTHER current names - hard links and a POSIX name beside the Win32
one ("POSIX: name"), never the 8.3 alias. File identity is volume_letter +
mft_record_number + mft_sequence_number; the table repeats a file once per
journal event, so count files with DISTINCT over those three.

### Table: `filename_changes`

One row per RENAME: the journal's RENAME_OLD_NAME record paired with the
RENAME_NEW_NAME that follows it for the same file (volume + file reference).
`old_parent_path` / `new_parent_path` are the folders; `is_move` = 1 when the
rename moved the file to another folder. The MFT keeps current names only, so
this table is the name history. A rename whose other half fell outside the
journal's window is not recorded.

| Column | Type |
|---|---|
| `volume_letter` | TEXT |
| `mft_record_number` | INTEGER |
| `mft_sequence_number` | INTEGER |
| `rename_time` | TEXT |
| `old_name` | TEXT |
| `new_name` | TEXT |
| `old_parent_path` | TEXT |
| `new_parent_path` | TEXT |
| `is_move` | INTEGER |
| `usn_old` | INTEGER |
| `usn_new` | INTEGER |
| `parsed_at` | TEXT |


## Database: `partition_analysis.db`

The disks and partitions of the machine at collection time, live only (an image has no partition
analysis of its own). Each run replaces the previous rows: this is a snapshot, not a history.
Sizes are bytes.

### Table: `disks`

| Column | Type |
|---|---|
| `disk_index` | INTEGER |
| `size` | INTEGER |
| `model` | TEXT |
| `interface_type` | TEXT |
| `partition_style` | TEXT |
| `boot_mode` | TEXT |
| `disk_signature` | TEXT |
| `disk_guid` | TEXT |
| `serial_number` | TEXT |
| `firmware_type` | TEXT |
| `is_removable` | INTEGER |
| `is_usb` | INTEGER |
| `media_type` | TEXT |
| `is_bootable` | INTEGER |
| `source` | TEXT |

### Table: `partitions`

| Column | Type |
|---|---|
| `disk_index` | INTEGER |
| `partition_index` | INTEGER |
| `device` | TEXT |
| `mountpoint` | TEXT |
| `fstype` | TEXT |
| `total_size` | INTEGER |
| `used_size` | INTEGER |
| `free_size` | INTEGER |
| `percent_used` | REAL |
| `partition_type` | TEXT |
| `volume_label` | TEXT |
| `partition_guid` | TEXT |
| `partition_offset` | INTEGER |
| `volume_serial` | TEXT |
| `is_boot`, `is_system`, `is_efi_system`, `is_hidden`, `is_active` | INTEGER |
| `cluster_size` | INTEGER |
| `mft_bytes` | INTEGER |
| `usn_bytes` | INTEGER |
| `vss_used` | INTEGER |
| `vss_allocated` | INTEGER |
| `vss_max` | INTEGER |
| `vss_copies` | INTEGER |
| `vss_diff_volume` | TEXT |
| `vss_oldest` | TEXT |
| `vss_newest` | TEXT |
| `layout_note` | TEXT |

The layout columns describe a mounted NTFS volume and are 0 / empty for every other partition.
`mft_bytes` is the $MFT's size on disk; `usn_bytes` is what the USN journal (`$UsnJrnl:$J`)
occupies on disk now, not its configured maximum. `vss_used` / `vss_allocated` / `vss_max` are
Windows' shadow-copy storage for the volume (Win32_ShadowStorage), `vss_copies` how many shadow
copies existed at collection, `vss_oldest` / `vss_newest` their creation times in UTC, and
`vss_diff_volume` the volume holding the storage when it is not the volume itself.
`layout_note` says why a value is missing (not elevated, no journal).

A volume with `vss_copies = 0` and `vss_allocated = 0` had no shadow copies **at that moment**;
it does not show that copies were deleted. Compare two collections, and the process evidence
for `vssadmin.exe` / `wmic.exe`, before calling it anti-forensics (MITRE T1490).

### Table: `volume_extents`

| Column | Type |
|---|---|
| `disk_index` | INTEGER |
| `partition_index` | INTEGER |
| `mountpoint` | TEXT |
| `kind` | TEXT |
| `offset_bytes` | INTEGER |
| `length_bytes` | INTEGER |

Where each structure physically sits: `kind` is `mft`, `usn` or `vss` (shadow-copy store
files in System Volume Information), `offset_bytes` counts from the start of the volume.
Touching runs are joined, so the row count is not the file's fragment count; past 2048 runs per
kind the closest are merged across their gaps, and `SUM(length_bytes)` then overstates the size.
For sizes use `mft_bytes`, `usn_bytes` and `vss_allocated` on `partitions`.

## Database: `prefetch_data.db`

### Table: `prefetch_data`

| Column | Type |
|---|---|
| `filename` | TEXT |
| `executable_name` | TEXT |
| `hash` | TEXT |
| `run_count` | INTEGER |
| `last_executed` | TIMESTAMP |
| `run_times` | JSON |
| `volumes` | JSON |
| `directories` | JSON |
| `resources` | JSON |
| `created_on` | TIMESTAMP |
| `modified_on` | TIMESTAMP |
| `accessed_on` | TIMESTAMP |
| `recovered_beyond_valid_length` | INTEGER |

`recovered_beyond_valid_length` is 1 on a row parsed from bytes read past the .pf file's NTFS
valid data length (image extraction only): the collected copy is zeros there, as the volume says,
and the Prefetch file's own clusters past it were read from the image and parsed. 0 on every
other row. The custody record and the Prefetch parse status name each such file with its size,
valid data length and the SHA-256 of the recovered bytes.


## Database: `recyclebin_analysis.db`

### Table: `recycle_bin_entries`

| Column | Type |
|---|---|
| `original_filename` | TEXT |
| `original_path` | TEXT |
| `deletion_time` | TEXT |
| `formatted_file_size` | TEXT |
| `user_sid` | TEXT |
| `recycle_bin_path` | TEXT |
| `r_file_path` | TEXT |
| `random_i_filename` | TEXT |
| `random_r_filename` | TEXT |
| `file_signature` | TEXT |
| `recovery_status` | TEXT |
| `parsed_at` | TEXT |


## Database: `registry_data.db`

### Table: `machine_run`

| Column | Type |
|---|---|
| `name` | TEXT |
| `row_data` | TEXT |
| `row_decoded` | TEXT |
| `type` | TEXT |


### Table: `machine_run_once`

| Column | Type |
|---|---|
| `name` | TEXT |
| `row_data` | TEXT |
| `type` | TEXT |


### Table: `user_run`

| Column | Type |
|---|---|
| `name` | TEXT |
| `row_data` | TEXT |
| `type` | TEXT |


### Table: `user_run_once`

| Column | Type |
|---|---|
| `name` | TEXT |
| `row_data` | TEXT |
| `type` | TEXT |


### Table: `Windows_lastupdate`

| Column | Type |
|---|---|
| `name` | TEXT |
| `row_data` | TEXT |
| `type` | TEXT |


### Table: `Windows_lastupdate_subkeys`

| Column | Type |
|---|---|
| `subkey` | TEXT |
| `name` | TEXT |
| `row_data` | TEXT |
| `row_decoded` | TEXT |
| `type` | TEXT |


### Table: `computer_Name`

| Column | Type |
|---|---|
| `name` | TEXT |
| `row_data` | TEXT |
| `type` | TEXT |


### Table: `time_zone`

| Column | Type |
|---|---|
| `name` | TEXT |
| `row_data` | TEXT |
| `decoded` | TEXT |
| `type` | TEXT |


### Table: `network_interfaces`

| Column | Type |
|---|---|
| `subkey` | TEXT |
| `name` | TEXT |
| `row_data` | TEXT |
| `decoded` | TEXT |
| `type` | TEXT |


### Table: `shutdown_information`

| Column | Type |
|---|---|
| `name` | TEXT |
| `row_data` | TEXT |
| `row_decoded` | TEXT |
| `type` | TEXT |


### Table: `ComputerNameInfo`

| Column | Type |
|---|---|
| `computer_name` | TEXT |
| `registered_owner` | TEXT |
| `registered_organization` | TEXT |
| `product_id` | TEXT |
| `installation_date` | TEXT |
| `parsed_at` | TEXT |


### Table: `TimeZoneInfo`

| Column | Type |
|---|---|
| `time_zone_name` | TEXT |
| `standard_name` | TEXT |
| `daylight_name` | TEXT |
| `bias` | INTEGER |
| `active_time_bias` | INTEGER |
| `daylight_bias` | INTEGER |
| `utc_offset` | TEXT |
| `display_name` | TEXT |
| `standard_name_raw` | TEXT |
| `daylight_name_raw` | TEXT |
| `standard_start_rule` | TEXT |
| `daylight_start_rule` | TEXT |
| `dynamic_dst_disabled` | TEXT |
| `agrees_with_tzi` | TEXT |
| `parsed_at` | TEXT |


### Table: `NetworkInterfacesInfo`

| Column | Type |
|---|---|
| `interface_id` | TEXT |
| `ip_address` | TEXT |
| `subnet_mask` | TEXT |
| `default_gateway` | TEXT |
| `dhcp_enabled` | INTEGER |
| `dhcp_server` | TEXT |
| `dns_servers` | TEXT |
| `mac_address` | TEXT |
| `gateway_ip` | TEXT |
| `gateway_hardware_mac` | TEXT |
| `dns_suffix` | TEXT |
| `lease_obtained` | TEXT |
| `lease_expires` | TEXT |
| `parsed_at` | TEXT |


### Table: `Auto`

| Column | Type |
|---|---|
| `last_install_time` | TEXT |
| `au_options` | INTEGER |
| `scheduled_install_day` | INTEGER |
| `scheduled_install_time` | INTEGER |
| `parsed_at` | TEXT |


### Table: `WindowsUpdateInfo`

| Column | Type |
|---|---|
| `last_check_time` | TEXT |
| `last_install_time` | TEXT |
| `au_options` | INTEGER |
| `scheduled_install_day` | INTEGER |
| `scheduled_install_time` | INTEGER |
| `parsed_at` | TEXT |


### Table: `ShutdownInfo`

| Column | Type |
|---|---|
| `shutdown_time` | TEXT |
| `shutdown_count` | INTEGER |
| `shutdown_type` | TEXT |
| `clean_shutdown` | INTEGER |
| `parsed_at` | TEXT |


### Table: `USBDevices`

| Column | Type |
|---|---|
| `device_id` | TEXT |
| `description` | TEXT |
| `manufacturer` | TEXT |
| `friendly_name` | TEXT |
| `last_connected` | TEXT |


### Table: `USBProperties`

| Column | Type |
|---|---|
| `device_id` | TEXT |
| `property_name` | TEXT |
| `property_value` | TEXT |
| `property_type` | TEXT |


### Table: `USBInstances`

| Column | Type |
|---|---|
| `device_id` | TEXT |
| `instance_id` | TEXT |
| `parent_id` | TEXT |
| `service` | TEXT |
| `status` | TEXT |


### Table: `USBStorageDevices`

| Column | Type |
|---|---|
| `device_id` | TEXT |
| `friendly_name` | TEXT |
| `serial_number` | TEXT |
| `vendor_id` | TEXT |
| `product_id` | TEXT |
| `revision` | TEXT |
| `first_connected` | TEXT |
| `last_connected` | TEXT |
| `last_removed` | TEXT |
| `parsed_at` | TEXT |


### Table: `USBStorageVolumes`

| Column | Type |
|---|---|
| `device_id` | TEXT |
| `volume_guid` | TEXT |
| `volume_name` | TEXT |
| `drive_letter` | TEXT |
| `parsed_at` | TEXT |


### Table: `registry_hive_state`

One row per hive: whether Windows had it open mid-transaction, whether its `.LOG1`/`.LOG2` were replayed, what the file hashed to as found, how it was acquired, and when Windows last compacted it. A hive with `was_dirty = 1` and `replayed = 0` may not be the final registry, and `reason` says why it was not replayed.

A live parse writes rows too. The sequence and replay columns are empty there — the running registry is the state, so there is no hive file to be mid-transaction — but `acquisition_route` and `reorganized_at` are the point: they say whether the carved tables could have found anything.

`reorganized_at` is when Windows last reorganized the hive, which discards its free space and with it every deleted record still sitting there. It is the column that makes a carve count readable: an empty `registry_carved_keys` means "nothing was deleted" when this is blank and "the deletions were dropped before the parse" when it holds a recent date. Three states, and they are distinct — `NULL` the hive was not walked so this is unknown, `''` the hive has never been reorganized, a timestamp it was reorganized then.

Hives covered: `SYSTEM`, `SOFTWARE`, `SAM`, `SECURITY`, `DEFAULT`, `COMPONENTS`, `DRIVERS`, `BBI`, `ELAM`, plus `NTUSER.DAT` and `UsrClass.dat` per user profile.

| Column | Type |
|---|---|
| `hive_name` | TEXT |
| `hive_path` | TEXT |
| `sequence_1` | INTEGER |
| `sequence_2` | INTEGER |
| `was_dirty` | INTEGER |
| `logs_found` | TEXT |
| `log_format` | TEXT |
| `replayed` | INTEGER |
| `entries_applied` | INTEGER |
| `pages_applied` | INTEGER |
| `highest_sequence` | INTEGER |
| `source_sha256` | TEXT |
| `acquisition_route` | TEXT |
| `reorganized_at` | TEXT |
| `reason` | TEXT |
| `parsed_at` | TEXT |


### Table: `registry_class_names`

A key can carry a class name, a second string separate from its name and stored in its own cell. Most keys have none. It is a place data can hide from tools that read only names and values - the four keys under `Control\Lsa` keep the machine's boot key there.

| Column | Type |
|---|---|
| `hive_name` | TEXT |
| `key_path` | TEXT |
| `key_name` | TEXT |
| `class_name` | TEXT |
| `class_length` | INTEGER |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `registry_security_descriptors`

One row per DISTINCT security descriptor. Keys do not get one each - identical descriptors are stored once and shared, and `reference_count` is how many keys use this one. A descriptor with a low reference count, where sibling keys share one used by thousands, is a key whose permissions differ from its neighbours. The SIDs are stored, not names: resolving them against the examiner's own machine is how an offline account gets mislabelled.

| Column | Type |
|---|---|
| `hive_name` | TEXT |
| `sk_offset` | INTEGER |
| `descriptor_hash` | TEXT |
| `reference_count` | INTEGER |
| `owner_sid` | TEXT |
| `group_sid` | TEXT |
| `dacl_ace_count` | INTEGER |
| `sacl_ace_count` | INTEGER |
| `descriptor_size` | INTEGER |
| `sample_key_path` | TEXT |
| `parsed_at` | TEXT |


### Table: `registry_carved_keys`

Keys recovered from FREE cells - unreachable from the registry tree and still present in the file, because deleting a key flips its cell's size field rather than erasing it. `key_last_write` is the key's own timestamp and dates the activity, not the deletion. **A key here was removed; that is not the same as somebody having removed it deliberately.** Windows frees cells constantly by itself. Empty on a live parse: free cells exist in a hive file, and a live read has none.

| Column | Type |
|---|---|
| `hive_name` | TEXT |
| `cell_offset` | INTEGER |
| `key_name` | TEXT |
| `key_path` | TEXT |
| `parent_resolved` | INTEGER |
| `key_last_write` | TEXT |
| `subkey_count` | INTEGER |
| `value_count` | INTEGER |
| `record_state` | TEXT |
| `parsed_at` | TEXT |


### Table: `registry_carved_values`

Values recovered from free cells, on the same terms as `registry_carved_keys`. `is_inline` marks a value small enough that its data sits in the offset field itself rather than in a cell of its own.

| Column | Type |
|---|---|
| `hive_name` | TEXT |
| `cell_offset` | INTEGER |
| `parent_cell_offset` | INTEGER |
| `key_path` | TEXT |
| `value_name` | TEXT |
| `value_type` | TEXT |
| `data_size` | INTEGER |
| `is_inline` | INTEGER |
| `data` | TEXT |
| `record_state` | TEXT |
| `parsed_at` | TEXT |


### Table: `registry_value_changes`

Which value each pending transaction changed, recovered by diffing the transaction logs against the hive. A key records when it was last written and its values record nothing at all, so this is the only place that names the value. `change_kind` is created, deleted or modified. `changed_at` is exact and present only where the transaction moved the owning key's timestamp. **Scope: transactions still in `.LOG1`/`.LOG2`, which is recent activity and not full history - an absence here means nothing.**

| Column | Type |
|---|---|
| `hive_name` | TEXT |
| `transaction_sequence` | INTEGER |
| `change_kind` | TEXT |
| `changed_at` | TEXT |
| `key_path` | TEXT |
| `value_name` | TEXT |
| `value_type` | TEXT |
| `changed_before` | TEXT |
| `changed_after` | TEXT |
| `value_before` | TEXT |
| `changed_bytes` | INTEGER |
| `cell_offset` | INTEGER |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `startup_approved`

Whether each autostart entry is allowed to launch, and when it was switched off. A Run value is a request; this is the answer.

| Column | Type |
|---|---|
| `hive` | TEXT |
| `scope` | TEXT |
| `entry_name` | TEXT |
| `state` | TEXT |
| `state_byte` | TEXT |
| `disabled_at` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `app_paths`

How a bare command name resolves to an executable. Change an entry and typing the name runs something else.

| Column | Type |
|---|---|
| `app_name` | TEXT |
| `executable_path` | TEXT |
| `app_dir` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `safe_boot_services`

Services and drivers that still start in Safe Mode - the boot people use to clean a machine.

| Column | Type |
|---|---|
| `boot_mode` | TEXT |
| `entry_name` | TEXT |
| `entry_type` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `zone_map`

Hosts and protocols assigned to an Internet Explorer security zone. A host moved to Trusted Sites runs what the others block.

| Column | Type |
|---|---|
| `scope` | TEXT |
| `host` | TEXT |
| `protocol` | TEXT |
| `zone` | TEXT |
| `zone_name` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `app_permissions`

Which applications hold consent for microphone, camera or location, and when each last used it. Two stores: the machine's (SOFTWARE hive, `user_name` = `(machine-wide)`, the label every machine-wide table carries; an older case's empty cells are relabelled on its next parse) and each user's own (NTUSER, `user_name` = the hive's owner), which holds most last-use times. A per-user row whose owner could not be resolved reads `(unattributed...)`. `capability` uses Windows' names: `webcam` is the camera. To ask who used the camera, filter `capability = 'webcam' AND user_name NOT LIKE '(%'` (people only, not the machine store or an unresolved owner) and read `last_used_start` / `last_used_stop`; the machine store's rows are `user_name = '(machine-wide)'`.

| Column | Type |
|---|---|
| `capability` | TEXT |
| `app` | TEXT |
| `user_name` | TEXT |
| `packaged` | INTEGER |
| `permission` | TEXT |
| `last_used_start` | TEXT |
| `last_used_stop` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `shared_dlls`

Reference counts for shared libraries. Mostly inventory, occasionally the only record a DLL was installed.

| Column | Type |
|---|---|
| `dll_path` | TEXT |
| `reference_count` | INTEGER |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `hid_devices`

Human interface devices the machine enumerated, including anything presenting itself as one.

| Column | Type |
|---|---|
| `device_id` | TEXT |
| `instance_id` | TEXT |
| `device_desc` | TEXT |
| `manufacturer` | TEXT |
| `service` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `network_cards`

The adapter inventory by installation index, naming cards that no longer have an interface.

| Column | Type |
|---|---|
| `card_index` | TEXT |
| `description` | TEXT |
| `service_name` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `system_configuration`

Settings rather than artifacts: power and fast startup, locale, time source, TCP/IP identity, search scope, shell folders, taskbar and zone policy.

| Column | Type |
|---|---|
| `setting` | TEXT |
| `value_raw` | TEXT |
| `value_decoded` | TEXT |
| `area` | TEXT |
| `meaning` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `registry_key_times`

One row per key with its last-write time. The key-level surface, where the timestamp is unambiguous because the row IS the key. Only keys some other table refers to are stored - a hive set holds around half a million and keeping all of them turned a 30,000-row case into a 520,000-row one.

| Column | Type |
|---|---|
| `hive_name` | TEXT |
| `key_path` | TEXT |
| `key_last_write` | TEXT |
| `cell_offset` | INTEGER |
| `parsed_at` | TEXT |


### Table: `BrowserHistory`

URLs typed into the Internet Explorer address bar, from `NTUSER\Software\Microsoft\Internet
Explorer\TypedURLs`. Registry-derived only - this is not a full browser history, and modern Edge
does not write here.

`last_visit` comes from the sibling `TypedURLsTime` key, which pairs each `urlN` with a FILETIME.
That key is Windows 8 and later, so an empty `last_visit` on an older system means the timestamp was
never recorded, not that it was missed.

| Column | Type |
|---|---|
| `browser` | TEXT |
| `url` | TEXT |
| `title` | TEXT |
| `visit_count` | INTEGER |
| `last_visit` | TEXT |
| `parsed_at` | TEXT |
| `user_name` | TEXT |


### Table: `InstalledSoftware`

| Column | Type |
|---|---|
| `display_name` | TEXT |
| `display_version` | TEXT |
| `publisher` | TEXT |
| `install_date` | TEXT |
| `install_location` | TEXT |
| `uninstall_string` | TEXT |
| `parsed_at` | TEXT |


### Table: `SystemServices`

| Column | Type |
|---|---|
| `service_name` | TEXT |
| `display_name` | TEXT |
| `description` | TEXT |
| `image_path` | TEXT |
| `start_type` | INTEGER |
| `service_type` | INTEGER |
| `error_control` | INTEGER |
| `status` | TEXT |
| `parsed_at` | TEXT |
| `service_dll` | TEXT |

`service_dll` is the service's `Parameters\ServiceDll`, or the service key's own `ServiceDll` when
`Parameters` holds none (DoSvc keeps it there), exactly as the hive holds it (unexpanded, e.g.
`%SystemRoot%\System32\qmgr.dll`): the code a svchost-hosted service runs, which its `image_path`
(`svchost.exe -k <group>`) does not name. Values come from the active ControlSet (`Select\Current`).
`''` = parsed, no ServiceDll anywhere; NULL = a row written before the column was filled. An older case
database gains the column on its next parse, and a re-parse fills it only where it is NULL.


### Persistence / ASEP tables

`winlogon`, `image_file_execution_options`, `appinit_dlls`, `appcert_dlls`, `active_setup`,
`run_services`, `run_services_once`, `policies_explorer_run`, `user_shell_folders`, `lsa_packages`,
`boot_execute`, `clsid_inprocserver32`, `command_processor`, `drivers32`,
`shell_service_object_delay_load`, `browser_helper_objects`, `shared_task_scheduler`,
`shell_icon_overlay_identifiers`, `credential_providers`, `netsh_helper_dlls`, `amsi_providers`,
`security_providers`, `print_monitors`, `print_processors`, `network_providers`,
`wmi_autorecover_mofs`, `windows_load_run`, `shell_open_command`.

Auto-start extensibility points, one table per registry launch point. All share one schema, and
anything naming an executable is also rolled up into `AutoStartPrograms`.

Tables are named for the artifact, never for the technique that abuses it - `shell_open_command`,
not "uac_bypass". `clsid_inprocserver32` was previously called `com_hijack`; case databases written
before the rename still carry the old table name.

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Forensic coverage tables

| Table | Key columns |
|---|---|
| `SecurityPosture` | `setting`, `value_raw`, `value_decoded`, `default_value`, `assessment`, `meaning`, `key_path`, `parsed_at` |
| `DefenderExclusions` | `exclusion_type`, `value`, `source`, `key_path`, `parsed_at` |
| `FirewallRules` | `rule_type`, `rule_name`, `display_name`, `action`, `direction`, `enabled`, `protocol`, `local_port`, `remote_port`, `application`, `service`, `profile`, `key_path`, `parsed_at` |
| `NetworkShares` | `share_name`, `share_path`, `remark`, `raw`, `key_path`, `parsed_at` |
| `ConnectedDevices` | `device_type`, `device_id`, `friendly_name`, `details`, `key_path`, `parsed_at` |
| `MountPoints2` | `user_name`, `mount_id`, `mount_type`, `key_path`, `parsed_at` |
| `RDPClientMRU` | `user_name`, `entry_type`, `server`, `username_hint`, `key_path`, `parsed_at` |
| `OfficeDocuments` | `user_name`, `application`, `version`, `kind`, `document`, `raw`, `key_path`, `parsed_at` |
| `FeatureUsage` | `user_name`, `usage_type`, `program`, `count`, `key_path`, `parsed_at` |
| `CompatibilityAssistant` | `user_name`, `program_path`, `blob_size`, `key_path`, `parsed_at` |
| `RecentApps` | `user_name`, `app_id`, `app_path`, `launch_count`, `last_accessed`, `key_path`, `parsed_at` |
| `ApplicationArtifacts` | `user_name`, `application`, `artifact`, `name`, `value`, `key_path`, `parsed_at` |
| `rdp_tcp` | `setting`, `value`, `default_value`, `meaning`, `key_path`, `parsed_at` |
| `usbstor_start` | `setting`, `value`, `decoded`, `default_value`, `key_path`, `parsed_at` |
| `windows_script_host` | `setting`, `value`, `default_value`, `meaning`, `key_path`, `parsed_at` |
| `dnscache_parameters` | `name`, `value`, `key_path`, `parsed_at` |
| `files_not_to_snapshot` | `entry`, `value`, `key_path`, `parsed_at` |
| `winevt_channels` | `channel`, `source`, `enabled`, `max_size`, `retention`, `log_file`, `reason`, `key_path`, `parsed_at` |
| `wpdbusenum` | `device_id`, `friendly_name`, `volume_guid`, `key_path`, `parsed_at` |
| `device_classes` | `class_guid`, `class_name`, `device_instance`, `key_path`, `parsed_at` |
| `volume_info_cache` | `drive_letter`, `volume_label`, `file_system`, `key_path`, `parsed_at` |
| `machine_guid` | `name`, `value`, `key_path`, `parsed_at` |
| `product_options` | `name`, `value`, `meaning`, `key_path`, `parsed_at` |
| `os_install_history` | `name`, `value`, `key_path`, `parsed_at` |
| `active_computer_name` | `name`, `value`, `key_path`, `parsed_at` |
| `hivelist` | `hive`, `file_path`, `key_path`, `parsed_at` |
| `system_environment` | `name`, `value`, `key_path`, `parsed_at` |
| `network_adapters` | `adapter_guid`, `name`, `value`, `key_path`, `parsed_at` |
| `group_policy_history` | `scope`, `gpo_id`, `name`, `value`, `key_path`, `parsed_at` |
| `file_exts` | `user_name`, `extension`, `choice_type`, `progid`, `key_path`, `parsed_at` |
| `cid_size_mru` | `user_name`, `position`, `application`, `key_path`, `parsed_at` |
| `programs_cache` | `user_name`, `value_name`, `blob_size`, `key_path`, `parsed_at` |
| `regedit_lastkey` | `user_name`, `name`, `value`, `key_path`, `parsed_at` |
| `printer_connections` | `user_name`, `connection`, `server`, `printer`, `key_path`, `parsed_at` |
| `explorer_advanced` | `user_name`, `setting`, `value`, `default_value`, `meaning`, `key_path`, `parsed_at` |
| `local_groups` | `scope`, `rid`, `group_name`, `comment`, `member_sid`, `member_name`, `member_count`, `last_write`, `parsed_at` — PK (scope, rid, member_sid) |
| `lsa_policy` | `name`, `key_path`, `value`, `meaning`, `last_write`, `parsed_at` — PK (name) |
| `audit_policy` | `name`, `key_path`, `decoded`, `raw_hex`, `raw_size`, `last_write`, `note`, `parsed_at` — PK (name) |
| `lsa_secrets` | `secret_name`, `key_path`, `value_kind`, `size_bytes`, `updated`, `last_write`, `parsed_at` — PK (secret_name, value_kind) |
| `cached_domain_logons` | `slot`, `key_path`, `size_bytes`, `occupied`, `last_write`, `parsed_at` — PK (slot) |

`assessment` in `SecurityPosture` is `default` / `hardened` / `weakened` / `informational`; only
`weakened` is a finding. Rows are written even when the registry value is absent.

`winevt_channels` merges two sources: `source` is `EventLog (classic)` for the legacy
Security/System/Application logs under `Services\EventLog`, or `WINEVT` for Vista-era channels.
Only classic logs, a watch list, and channels with a non-default `MaxSize` are recorded - `reason`
says which. Dumping all ~1166 WINEVT channels would bury the finding.

`active_computer_name` and `hivelist` come from **volatile** keys that Windows builds at runtime and
never writes to a hive file. They populate on live acquisitions and are correctly empty for image or
hive-set cases.

`local_groups` holds **one row per group member**, and one row with an empty `member_sid` for a
group with none — so an empty group and an unparsed one are distinguishable.

The four LSA tables come from the SECURITY hive, which the live parser exports with
`SeBackupPrivilege` because its root key denies Administrators. `audit_policy` stores the raw
blob and decodes it only when it validates against the legacy layout — see
`registry_knowledge.md`. `lsa_secrets` records secret names, sizes and update times, never
plaintext. `cached_domain_logons` is empty when the `Cache` key is absent, which is the normal
state for a machine no domain account has logged on to.

### Table: `UserAccounts`

Local accounts, SAM merged with ProfileList. The table that maps a SID to a person.

| Column | Type |
|---|---|
| `user_sid` | TEXT (PK) |
| `rid` | INTEGER |
| `username` | TEXT |
| `display_name` | TEXT |
| `full_name` | TEXT |
| `comment` | TEXT |
| `account_type` | TEXT |
| `well_known` | TEXT |
| `account_enabled` | INTEGER |
| `account_flags` | TEXT |
| `last_logon` | TEXT |
| `password_last_set` | TEXT |
| `account_expires` | TEXT |
| `last_incorrect_password` | TEXT |
| `login_count` | INTEGER |
| `bad_password_count` | INTEGER |
| `profile_path` | TEXT |
| `profile_loaded` | INTEGER |
| `source` | TEXT |
| `parsed_at` | TEXT |
| `account_created` | TEXT |

`account_created` is the last-write time of `SAM\Domains\Account\Users\Names\<username>` (UTC),
the usual source for when a local account was created. A rename creates a new Names key, and an
in-place Windows upgrade rewrites the built-in accounts' keys, so for those it is the rename or
upgrade time. Empty (`''`, not NULL) when there is no SAM Names key for the account: `source`
`'ProfileList'` or `'Artifact'`, or a SAM account without one; also empty for a Names key whose
last-write time is zero.

### Table: `ScheduledTasks`

Windows Task Scheduler entries, from `SOFTWARE\Microsoft\Windows NT\CurrentVersion\Schedule\TaskCache`.
Persistence and execution evidence: what runs, as whom, when it last ran and whether it succeeded.

| Column | Type |
|---|---|
| `task_path` | TEXT |
| `task_guid` | TEXT |
| `command` | TEXT |
| `arguments` | TEXT |
| `working_dir` | TEXT |
| `run_context` | TEXT |
| `triggers_index` | TEXT |
| `task_registered` | TEXT |
| `last_run` | TEXT |
| `last_completed` | TEXT |
| `last_result` | INTEGER |
| `parsed_at` | TEXT |
| `handler_clsid` | TEXT |
| `handler_path` | TEXT |

A COM-handler task (most of Windows' own under `\Microsoft\Windows\`) has no `command`: what it runs
is the COM handler `handler_clsid` names, and `handler_path` is that CLSID's `InprocServer32` (or
`LocalServer32`) server from the machine-wide registrations, as written (it may keep `%SystemRoot%`).
Empty when the task is an exec task, or when the CLSID registers no server path (a handler hosted by a
service through its `AppID`).

### Table: `AutoStartPrograms`

| Column | Type |
|---|---|
| `location` | TEXT |
| `program_name` | TEXT |
| `command` | TEXT |
| `key_path` | TEXT |
| `startup_state` | TEXT |
| `disabled_at` | TEXT |
| `record_state` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |


### Table: `DAM`

| Column | Type |
|---|---|
| `subkey` | TEXT |
| `name` | TEXT |
| `row_data` | TEXT |
| `type` | TEXT |
| `app_name` | TEXT |
| `process_path` | TEXT |
| `sid` | TEXT |
| `last_execution` | TEXT |
| `execution_count` | INTEGER |
| `decoded` | TEXT |
| `name_kind` | TEXT |
| `name_kind_raw` | INTEGER |
| `trailing_value` | INTEGER |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |


### Table: `BAM`

| Column | Type |
|---|---|
| `subkey` | TEXT |
| `name` | TEXT |
| `row_data` | TEXT |
| `type` | TEXT |
| `app_name` | TEXT |
| `process_path` | TEXT |
| `sid` | TEXT |
| `last_execution` | TEXT |
| `decoded` | TEXT |
| `name_kind` | TEXT |
| `name_kind_raw` | INTEGER |
| `trailing_value` | INTEGER |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |


### Table: `WordWheelQuery`

| Column | Type |
|---|---|
| `search_term` | TEXT |
| `search_type` | TEXT |
| `mru_position` | INTEGER |
| `access_date` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |
| `user_name` | TEXT |


### Table: `UserAssist`

| Column | Type |
|---|---|
| `program_path` | TEXT |
| `run_count` | INTEGER |
| `last_execution` | TEXT |
| `focus_count` | INTEGER |
| `focus_time` | INTEGER |
| `user_sid` | TEXT |
| `parsed_at` | TEXT |


### Table: `Shellbags`

| Column | Type |
|---|---|
| `file_name` | TEXT |
| `short_name` | TEXT |
| `shell_item_type` | TEXT |
| `mru_position` | TEXT |
| `created_date` | TEXT |
| `modified_date` | TEXT |
| `accessed_date` | TEXT |
| `attributes` | TEXT |
| `file_size` | INTEGER |
| `special_folder` | TEXT |
| `network_share` | TEXT |
| `server_name` | TEXT |
| `share_name` | TEXT |
| `drive_letter` | TEXT |
| `mft_record_number` | INTEGER |
| `registry_path` | TEXT |
| `parent_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `node_slot` | INTEGER |
| `bag_views` | TEXT |
| `bag_last_written` | TEXT |
| `archive_format` | TEXT |
| `parsed_at` | TEXT |
| `user_name` | TEXT |
| `value_name` | TEXT |

`node_slot` is present only when the folder's view was actually displayed
("has explored"); a folder merely traversed to reach a deeper target appears in
the tree with no `node_slot`. `bag_last_written` is the `Bags\<node_slot>` key
write time (when the view was configured / the folder was displayed), distinct
from `last_written` (the BagMRU node time) and from the shell item's own FAT
dates. `archive_format` names the archive format when an archive was browsed as
a folder (zip, and - since the Sept-2023 Win11 libarchive update - 7z/rar/tar/
tgz...), else `''`. A ShellBag records that the *shell* rendered a folder's view,
not that a *person* did it - scripts, RPA and AI agents mint identical bags.

`value_name` is the value the item is stored under in its BagMRU key (`"0"`,
`"15"`). `registry_path` is the **parent** key, so the item's own key is
`registry_path\value_name` - and two rows with the same `file_name` and
`registry_path` are two different items (e.g. two phones' storage, or a
`Pictures` folder in two libraries), told apart only by `value_name`. Items
whose name cannot be decoded are kept with a `file_name` such as
`(unnamed control panel item, class 0x71)`: they are real slots, and often the
first link of the paths beneath them.

`node_slot` is the `NodeSlot` DWORD on the folder's own BagMRU key, naming the
subkey of `Bags` that holds its view settings. `bag_views` is which subkeys are
there: `Shell` for an Explorer window, `ComDlg` for a common File Open/Save
dialog hosted inside some other program, `Shell,ComDlg` for both. It is the
only field in the table that speaks to **what created the view**, and it is
empty on rows whose key carries no `NodeSlot` - about 7% on a typical machine.

**A row is not evidence that a person opened a folder.** A shellbag records
that a container was rendered as a shell view under that account; Explorer is
the commonest host of a shell view, not the only one. `bag_views` of `ComDlg`
says a file dialog did it. To name the program, join against `LastSaveMRU`,
whose `application` column comes from `ComDlg32\LastVisitedPidlMRU`.


### Table: `RunMRU`

| Column | Type |
|---|---|
| `command` | TEXT |
| `mru_position` | INTEGER |
| `access_date` | TEXT |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |
| `user_name` | TEXT |


### Table: `MUICache`

Application display names Windows caches when a program is shown in the shell - an execution
signal, from `MuiCache` and the older `ShellNoRoam\MUICache`.

Windows stores one registry value per PROPERTY of an executable, named `<path>.FriendlyAppName`,
`<path>.ApplicationCompany` and so on. Those are pivoted into **one row per executable**:
`app_path` is the real path with the property suffix removed, `app_name` is the friendly name and
`company` the publisher. Because `app_path` is the true path, it joins against Prefetch, Amcache,
ShimCache and BAM, which all record the same path.

| Column | Type |
|---|---|
| `app_path` | TEXT |
| `app_name` | TEXT |
| `company` | TEXT |
| `file_extension` | TEXT |
| `parsed_at` | TEXT |
| `user_name` | TEXT |


### Table: `NetworkProfiles`

One row per network the machine has joined, built by joining
`NetworkList\Signatures\Unmanaged` (gateway MAC, DNS suffix) to
`NetworkList\Profiles` (name, category, dates) on `ProfileGuid`.
`Network_list` keeps the raw values one row per registry value; this
is the joined view, and it is where a network's MAC and its
connection dates appear together.

### Table: `NetworkProfiles`

| Column | Type |
|---|---|
| `profile_guid` | TEXT |
| `profile_name` | TEXT |
| `description` | TEXT |
| `signature` | TEXT |
| `first_network` | TEXT |
| `gateway_mac` | TEXT |
| `dns_suffix` | TEXT |
| `category` | INTEGER |
| `category_label` | TEXT |
| `name_type` | INTEGER |
| `name_type_label` | TEXT |
| `managed` | INTEGER |
| `managed_label` | TEXT |
| `source` | INTEGER |
| `date_created` | TEXT |
| `date_last_connected` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |


### Table: `Network_list`

| Column | Type |
|---|---|
| `subkey` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `decoded` | TEXT |
| `type` | TEXT |
| `network_name` | TEXT |
| `connection_date` | TEXT |
| `gateway_mac` | TEXT |
| `parsed_at` | TEXT |


### Table: `OpenSaveMRU`

| Column | Type |
|---|---|
| `subkey` | TEXT |
| `name` | TEXT |
| `type` | TEXT |
| `file_path` | TEXT |
| `file_name` | TEXT |
| `extension` | TEXT |
| `drive_letter` | TEXT |
| `access_date` | TEXT |
| `key_last_write` | TEXT |
| `row_data` | TEXT |
| `parsed_at` | TEXT |
| `user_name` | TEXT |

`access_date` is empty by design. An MRU list carries no per-entry timestamp,
so the only time this artifact holds is the key's own last-write, in
`key_last_write` - a fact about the key, not about whichever entry sits at MRU
position 0. `mru_position` gives the recency order.

### Table: `LastSaveMRU`

| Column | Type |
|---|---|
| `mru_number` | TEXT |
| `type` | TEXT |
| `application` | TEXT |
| `folder_path` | TEXT |
| `folder_name` | TEXT |
| `drive_letter` | TEXT |
| `access_date` | TEXT |
| `key_last_write` | TEXT |
| `row_data` | TEXT |
| `parsed_at` | TEXT |
| `user_name` | TEXT |

`access_date` is empty for the same reason as `OpenSaveMRU` above; the key's
own last-write is in `key_last_write`.

### Table: `UserProfiles`

| Column | Type |
|---|---|
| `user_sid` | TEXT |
| `username` | TEXT |
| `profile_path` | TEXT |
| `profile_image_path` | TEXT |
| `profile_loaded` | INTEGER |
| `parsed_at` | TEXT |
| `profile_load_time` | TEXT |
| `profile_unload_time` | TEXT |

`profile_load_time` / `profile_unload_time` are ProfileList's `LocalProfileLoadTimeHigh/Low` and
`LocalProfileUnloadTimeHigh/Low`, each pair one FILETIME (UTC): when the User Profile Service last
loaded the profile's hive - an interactive logon, but also RunAs, a scheduled task set to run
whether the user is logged on or not, or a service running as the user, so it is not by itself
proof of an interactive logon - and last unloaded it (logoff, shutdown, the end of that use). A
load later than the unload means the profile was loaded when the hive was captured, or was not
cleanly unloaded (a crash or power loss). Empty (`''`) for service profiles, which carry neither
value. Both follow the evidence: a re-parse of newer hives updates them.


### Table: `RecentDocs`

Documents opened through Explorer, from `NTUSER\...\Explorer\RecentDocs`. The main key holds every
recent item (`subkey` = `main`); one subkey per file extension holds the same items grouped by type,
and `Folder` holds folders.

`mru_position` is decoded from that key's `MRUListEx`: **0 is the most recently opened**, and the
value `name` is only the entry's slot number, not its order. `key_last_write` is the containing key's
own last-write time - for `.pdf` it is when a PDF was most recently opened, so the per-extension rows
give a last-use time per file type. The registry stores no per-entry timestamp, so `key_last_write`
tells you about the newest entry in that key, not about the row it sits on.

| Column | Type |
|---|---|
| `subkey` | TEXT |
| `name` | TEXT |
| `row_data` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `mru_position` | INTEGER |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `TypedPaths`

Paths typed into the Explorer address bar, from `NTUSER\...\Explorer\TypedPaths`. Strong evidence
of intent: the user typed this rather than clicking to it, and entries survive after the location is
gone.

Values are named `url1`, `url2`, ... where **`url1` is the most recent**; `mru_position` normalises
that to 0-based to match every other MRU table. There is no `MRUListEx` here. `key_last_write` is
when the most recent path was typed - it applies to the key, so only the `mru_position = 0` row can
be tied to it.

| Column | Type |
|---|---|
| `name` | TEXT |
| `row_data` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `mru_position` | INTEGER |
| `key_last_write` | TEXT |
| `parsed_at` | TEXT |


### Table: `ApplicationArtifacts`

What remote-access, archive and sync tools leave in each user's hive (PuTTY, WinSCP, WinRAR, 7-Zip, TeamViewer, FileZilla, VNC), and which accounts OneDrive is signed in with: `application` = `OneDrive`, `artifact` = `account`, `name` = `<account key>\<value>` (Personal, Business1, Business2... one per tenant), `key_path` = `Software\Microsoft\OneDrive\Accounts\<account key>`. Only UserEmail, UserName, DisplayName (the tenant's name), ConfiguredTenantId, cid, UserFolder and Business (1 = a work or school account) are read; no token or sign-in secret is ever stored.

| Column | Type |
|---|---|
| `user_name` | TEXT |
| `application` | TEXT |
| `artifact` | TEXT |
| `name` | TEXT |
| `value` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `CompatibilityAssistant`

| Column | Type |
|---|---|
| `user_name` | TEXT |
| `program_path` | TEXT |
| `blob_size` | INTEGER |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `ConnectedDevices`

| Column | Type |
|---|---|
| `device_type` | TEXT |
| `device_id` | TEXT |
| `friendly_name` | TEXT |
| `details` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `DefenderExclusions`

| Column | Type |
|---|---|
| `exclusion_type` | TEXT |
| `value` | TEXT |
| `source` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `FeatureUsage`

| Column | Type |
|---|---|
| `user_name` | TEXT |
| `usage_type` | TEXT |
| `program` | TEXT |
| `count` | INTEGER |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `FirewallRules`

| Column | Type |
|---|---|
| `rule_type` | TEXT |
| `rule_name` | TEXT |
| `display_name` | TEXT |
| `action` | TEXT |
| `direction` | TEXT |
| `enabled` | TEXT |
| `protocol` | TEXT |
| `local_port` | TEXT |
| `remote_port` | TEXT |
| `application` | TEXT |
| `service` | TEXT |
| `profile` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `MountPoints2`

| Column | Type |
|---|---|
| `user_name` | TEXT |
| `mount_id` | TEXT |
| `mount_type` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `NetworkShares`

| Column | Type |
|---|---|
| `share_name` | TEXT |
| `share_path` | TEXT |
| `remark` | TEXT |
| `raw` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `OfficeDocuments`

| Column | Type |
|---|---|
| `user_name` | TEXT |
| `application` | TEXT |
| `version` | TEXT |
| `kind` | TEXT |
| `document` | TEXT |
| `raw` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `RDPClientMRU`

| Column | Type |
|---|---|
| `user_name` | TEXT |
| `entry_type` | TEXT |
| `server` | TEXT |
| `username_hint` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

A `Server` row's `key_path` is that server's own key (`...\Servers\<server>`) and its
`last_written` that key's last-write time ("key upper bound"): when the client last saved the
server. `MRU` rows carry the `Default` key's time.

### Table: `RecentApps`

| Column | Type |
|---|---|
| `user_name` | TEXT |
| `app_id` | TEXT |
| `app_path` | TEXT |
| `launch_count` | INTEGER |
| `last_accessed` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `SecurityPosture`

| Column | Type |
|---|---|
| `setting` | TEXT |
| `value_raw` | TEXT |
| `value_decoded` | TEXT |
| `default_value` | TEXT |
| `assessment` | TEXT |
| `meaning` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `active_computer_name`

| Column | Type |
|---|---|
| `name` | TEXT |
| `value` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `active_setup`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `amsi_providers`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `appcert_dlls`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `appinit_dlls`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `audit_policy`

| Column | Type |
|---|---|
| `name` | TEXT |
| `key_path` | TEXT |
| `decoded` | TEXT |
| `raw_hex` | TEXT |
| `raw_size` | INTEGER |
| `last_write` | TEXT |
| `note` | TEXT |
| `parsed_at` | TEXT |

### Table: `boot_execute`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `browser_helper_objects`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `cached_domain_logons`

| Column | Type |
|---|---|
| `slot` | TEXT |
| `key_path` | TEXT |
| `size_bytes` | INTEGER |
| `occupied` | INTEGER |
| `last_write` | TEXT |
| `parsed_at` | TEXT |

### Table: `cid_size_mru`

| Column | Type |
|---|---|
| `user_name` | TEXT |
| `position` | INTEGER |
| `application` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `clsid_inprocserver32`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `command_processor`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `credential_providers`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `device_classes`

| Column | Type |
|---|---|
| `class_guid` | TEXT |
| `class_name` | TEXT |
| `device_instance` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `dnscache_parameters`

| Column | Type |
|---|---|
| `name` | TEXT |
| `value` | TEXT |
| `value_decoded` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `drivers32`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `explorer_advanced`

| Column | Type |
|---|---|
| `user_name` | TEXT |
| `setting` | TEXT |
| `value` | TEXT |
| `value_decoded` | TEXT |
| `default_value` | TEXT |
| `meaning` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `file_exts`

| Column | Type |
|---|---|
| `user_name` | TEXT |
| `extension` | TEXT |
| `choice_type` | TEXT |
| `progid` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `files_not_to_snapshot`

| Column | Type |
|---|---|
| `entry` | TEXT |
| `value` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `group_policy_history`

| Column | Type |
|---|---|
| `scope` | TEXT |
| `gpo_id` | TEXT |
| `name` | TEXT |
| `value` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `hivelist`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `file_path` | TEXT |
| `key_path` | TEXT |
| `parsed_at` | TEXT |

### Table: `image_file_execution_options`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `local_groups`

| Column | Type |
|---|---|
| `scope` | TEXT |
| `rid` | INTEGER |
| `group_name` | TEXT |
| `comment` | TEXT |
| `member_sid` | TEXT |
| `member_name` | TEXT |
| `member_count` | INTEGER |
| `last_write` | TEXT |
| `parsed_at` | TEXT |

### Table: `lsa_packages`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `lsa_policy`

| Column | Type |
|---|---|
| `name` | TEXT |
| `key_path` | TEXT |
| `value` | TEXT |
| `meaning` | TEXT |
| `last_write` | TEXT |
| `parsed_at` | TEXT |

### Table: `lsa_secrets`

| Column | Type |
|---|---|
| `secret_name` | TEXT |
| `key_path` | TEXT |
| `value_kind` | TEXT |
| `size_bytes` | INTEGER |
| `updated` | TEXT |
| `last_write` | TEXT |
| `parsed_at` | TEXT |

### Table: `machine_guid`

| Column | Type |
|---|---|
| `name` | TEXT |
| `value` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `netsh_helper_dlls`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `network_adapters`

| Column | Type |
|---|---|
| `adapter_guid` | TEXT |
| `name` | TEXT |
| `value` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `network_providers`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `os_install_history`

| Column | Type |
|---|---|
| `name` | TEXT |
| `value` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `policies_explorer_run`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `print_monitors`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `print_processors`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `printer_connections`

| Column | Type |
|---|---|
| `user_name` | TEXT |
| `connection` | TEXT |
| `server` | TEXT |
| `printer` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `product_options`

| Column | Type |
|---|---|
| `name` | TEXT |
| `value` | TEXT |
| `meaning` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `programs_cache`

| Column | Type |
|---|---|
| `user_name` | TEXT |
| `value_name` | TEXT |
| `blob_size` | INTEGER |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `rdp_tcp`

| Column | Type |
|---|---|
| `setting` | TEXT |
| `value` | TEXT |
| `value_decoded` | TEXT |
| `default_value` | TEXT |
| `meaning` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `regedit_lastkey`

| Column | Type |
|---|---|
| `user_name` | TEXT |
| `name` | TEXT |
| `value` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `run_services`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `run_services_once`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `security_providers`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `shared_task_scheduler`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `shell_icon_overlay_identifiers`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `shell_open_command`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `shell_service_object_delay_load`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `system_environment`

| Column | Type |
|---|---|
| `name` | TEXT |
| `value` | TEXT |
| `value_decoded` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `usbstor_start`

| Column | Type |
|---|---|
| `setting` | TEXT |
| `value` | TEXT |
| `decoded` | TEXT |
| `default_value` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `user_shell_folders`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `volume_info_cache`

| Column | Type |
|---|---|
| `drive_letter` | TEXT |
| `volume_label` | TEXT |
| `file_system` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `windows_load_run`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `windows_script_host`

| Column | Type |
|---|---|
| `setting` | TEXT |
| `value` | TEXT |
| `value_decoded` | TEXT |
| `default_value` | TEXT |
| `meaning` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `winevt_channels`

| Column | Type |
|---|---|
| `channel` | TEXT |
| `source` | TEXT |
| `enabled` | TEXT |
| `max_size` | TEXT |
| `retention` | TEXT |
| `log_file` | TEXT |
| `reason` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |

### Table: `winlogon`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `wmi_autorecover_mofs`

| Column | Type |
|---|---|
| `hive` | TEXT |
| `key_path` | TEXT |
| `name` | TEXT |
| `data` | TEXT |
| `data_decoded` | TEXT |
| `type` | TEXT |
| `user_name` | TEXT |
| `parsed_at` | TEXT |

### Table: `wpdbusenum`

| Column | Type |
|---|---|
| `device_id` | TEXT |
| `friendly_name` | TEXT |
| `volume_guid` | TEXT |
| `key_path` | TEXT |
| `last_written` | TEXT |
| `time_basis` | TEXT |
| `parsed_at` | TEXT |


## Database: `shadow_copies.db`

What changed between a volume's shadow copies and now, written by the Shadow Copies window's
**Compare** (Artifacts_Collectors/shadow_compare.py). Each run reads the $MFT of every chosen state -
the copies, oldest first, then the volume as it was when the run read it - and compares consecutive
states record by record. A file is the same file in two states when its MFT sequence number is the
same. States are numbered from 0 in `shadow_compare_runs.states` order; interval `k` is state `k` ->
state `k + 1`. Paths are below the volume root, without the drive letter. Times are UTC.

### Table: `shadow_compare_runs`

| Column | Type |
|---|---|
| `run_id` | TEXT |
| `volume` | TEXT |
| `scope` | TEXT |
| `states` | TEXT |
| `finished_utc` | TEXT |
| `status` | TEXT |
| `file_rows` | INTEGER |

`states` is JSON: one object per state with its `label` (`#232`, `hidden 19:48`, `now`) and how it
was read. `scope` is the folder compared, empty for the whole volume. `status` `cancelled` means the
counts are partial.

### Table: `shadow_compare_folders`

| Column | Type |
|---|---|
| `run_id` | TEXT |
| `path` | TEXT |
| `depth` | INTEGER |
| `state` | INTEGER |
| `size_bytes` | INTEGER |
| `files` | INTEGER |

A folder's size in one state: the sum of the logical sizes of every file below it, and how many.
Hard links count once per name, so a folder's total can exceed the space it occupies. `path` ''
is the volume root.

### Table: `shadow_compare_folder_changes`

| Column | Type |
|---|---|
| `run_id` | TEXT |
| `path` | TEXT |
| `interval` | INTEGER |
| `added` | INTEGER |
| `deleted` | INTEGER |
| `changed` | INTEGER |

Counted over everything below the folder. A file deleted and added again under the same name in
one interval (most programs save that way) counts once, as changed.

### Table: `shadow_compare_files`

| Column | Type |
|---|---|
| `run_id` | TEXT |
| `interval` | INTEGER |
| `path` | TEXT |
| `change` | TEXT |
| `is_dir` | INTEGER |
| `size_before` | INTEGER |
| `size_after` | INTEGER |
| `modified_before` | TEXT |
| `modified_after` | TEXT |
| `record` | INTEGER |

`change` is `added`, `deleted`, `changed` (same file, new size or modified time) or `replaced`
(deleted and re-created under the same name). At most 200,000 rows per run; the folder counts are
never capped. `modified_*` is the $STANDARD_INFORMATION modified time, which a user-mode program can
set: compare it with the USN journal before relying on it.

## Database: `shimcache.db`

### Table: `shimcache_entries`

Windows Application Compatibility Cache - evidence that a program was present, and on many builds
that it ran. Read from `SYSTEM\CurrentControlSet\Control\Session Manager\AppCompatCache`.

**Not every entry names a file.** Store and UWP applications are recorded as seven tab-separated
fields instead of a path, so each row carries `entry_type`:

- `file` - `path` and `filename` are a real filesystem path, as before.
- `packaged app` - `path` is empty and the identity is `package_family_name`
  (`Claude_pzs8sxrjxfjjc`), with `package_version` and `architecture` decoded alongside. The
  original record is kept verbatim in `raw_entry`.

`package_family_name` is the column to join on for packaged applications - it is the same identifier
Amcache and `Get-AppxPackage` use. On a live machine all 65 distinct family names matched an
installed package exactly.

`last_modified` is the file's modification time as the cache recorded it, not an execution time.

| Column | Type |
|---|---|
| `id` | INTEGER |
| `filename` | TEXT |
| `path` | TEXT |
| `entry_type` | TEXT |
| `package_family_name` | TEXT |
| `package_version` | TEXT |
| `architecture` | TEXT |
| `raw_entry` | TEXT |
| `last_modified` | TEXT |
| `last_modified_readable` | TEXT |
| `data_size` | INTEGER |
| `entry_size` | INTEGER |
| `cache_entry_position` | INTEGER |
| `cache_index` | INTEGER |
| `record_id` | TEXT |
| `shim_flags` | TEXT |
| `entry_hash` | TEXT |
| `parsed_at` | TIMESTAMP |


### Table: `sqlite_sequence`

| Column | Type |
|---|---|
| `name` | UNKNOWN |
| `seq` | UNKNOWN |


## Database: `srum_data.db`

### Table: `srum_application_usage`

`user_sid` is a plain SID (`S-1-5-21-...`), decoded from the binary structure rather than through
`win32security` - whose `str()` returns a Python repr (`PySID:S-1-5-...`) that matches nothing else
in a case.

SRUM records an application identity two ways, and which one a table uses decides how a shared host
process is told apart.

The resource and network tables use a device path, and Windows appends the hosted service to it -
`\Device\HarddiskVolume3\Windows\System32\svchost.exe [DcomLaunch]`. 35546 of 221230 application
usage rows carry a service that way, so svchost rows are distinguished by `app_path`; `app_name` is
only the basename and reads `svchost.exe` for all of them.

The `!!name!time!hex![services]` form is used exclusively by `srum_app_timeline`, which is why
`hosted_services` exists only on that table. Adding the column to the four tables above produced a
column empty on every row, because none of them reference an AppId of that form.

The time columns are three different measures. `foreground_cycle_time` and `background_cycle_time` are CPU cycle
counts, never a time. `face_time` is in 100-nanosecond units (/ 10,000,000 = seconds) summed over every process of
the program in the record's hour, so it can exceed 3,600 s; it is never a duration, never time in front and never
active use, and is shown only as a labelled raw sum. Time in front and active use come only from
`srum_app_timeline` (`in_focus_s`, `keyboard_input_s`, `mouse_input_s`; active when keyboard + mouse reach 10% of
the focus). A record stamped T covers about [T - 1 h, T].

| Column | Type |
|---|---|
| `id` | INTEGER |
| `timestamp` | TEXT |
| `app_name` | TEXT |
| `app_path` | TEXT |
| `user_sid` | TEXT |
| `user_name` | TEXT |
| `foreground_cycle_time` | INTEGER |
| `background_cycle_time` | INTEGER |
| `face_time` | INTEGER |
| `foreground_context_switches` | INTEGER |
| `background_context_switches` | INTEGER |
| `foreground_bytes_read` | INTEGER |
| `foreground_bytes_written` | INTEGER |
| `foreground_num_read_operations` | INTEGER |
| `foreground_num_write_operations` | INTEGER |
| `foreground_number_of_flushes` | INTEGER |
| `background_bytes_read` | INTEGER |
| `background_bytes_written` | INTEGER |
| `background_num_read_operations` | INTEGER |
| `background_num_write_operations` | INTEGER |
| `background_number_of_flushes` | INTEGER |
| `auto_inc_id` | INTEGER |


### Table: `sqlite_sequence`

| Column | Type |
|---|---|
| `name` | UNKNOWN |
| `seq` | UNKNOWN |


### Table: `srum_network_connectivity`

| Column | Type |
|---|---|
| `id` | INTEGER |
| `timestamp` | TEXT |
| `app_name` | TEXT |
| `app_path` | TEXT |
| `user_sid` | TEXT |
| `user_name` | TEXT |
| `interface_luid` | INTEGER |
| `l2_profile_id` | INTEGER |
| `l2_profile_flags` | INTEGER |
| `connected_time` | INTEGER |
| `connect_start_time` | TEXT |
| `auto_inc_id` | INTEGER |


### Table: `srum_network_data_usage`

| Column | Type |
|---|---|
| `id` | INTEGER |
| `timestamp` | TEXT |
| `app_name` | TEXT |
| `app_path` | TEXT |
| `user_sid` | TEXT |
| `user_name` | TEXT |
| `interface_luid` | INTEGER |
| `l2_profile_id` | INTEGER |
| `bytes_sent` | INTEGER |
| `bytes_received` | INTEGER |
| `wake_count` | INTEGER |
| `l2_profile_flags` | INTEGER |
| `auto_inc_id` | INTEGER |


### Table: `srum_energy_usage`

| Column | Type |
|---|---|
| `id` | INTEGER |
| `timestamp` | TEXT |
| `app_name` | TEXT |
| `app_path` | TEXT |
| `user_sid` | TEXT |
| `user_name` | TEXT |
| `event_timestamp` | TEXT |
| `state_transition` | INTEGER |
| `charge_level` | INTEGER |
| `cycle_count` | INTEGER |
| `designed_capacity` | INTEGER |
| `full_charged_capacity` | INTEGER |
| `battery_count` | INTEGER |
| `configuration_hash` | INTEGER |
| `battery_charge_limited` | INTEGER |
| `auto_inc_id` | INTEGER |

`designed_capacity` vs `full_charged_capacity` (both mWh) is battery wear.


### Table: `srum_app_timeline`

Application timeline provider. Records how an application was used, not only
that it ran: seconds in focus, seconds of keyboard and mouse input. This is the
only SRUM table whose AppId uses the `!!name!time!hash![services]` form, so it
is the only one that carries `hosted_services` - the service list that tells one
svchost.exe record from another - and the build that ran (`pe_link_time`,
`pe_checksum`), which tells two programs of one name apart.

The interaction columns are sparse by nature. A service accrues CPU cycles for
hours and never sees a keystroke, so a NULL there means no such activity in that
window, not a failed decode.

| Column | Type |
|---|---|
| `id` | INTEGER |
| `timestamp` | TEXT |
| `app_name` | TEXT |
| `app_path` | TEXT |
| `hosted_services` | TEXT |
| `pe_link_time` | TEXT - the PE link time (TimeDateStamp, UTC) the AppId names; a reproducible-build hash on Windows binaries, so a year like 2054 is normal |
| `pe_checksum` | TEXT - the PE header CheckSum the AppId names, `0x%08X`; `0x00000000` = none written |
| `user_sid` | TEXT |
| `user_name` | TEXT |
| `end_time` | TEXT |
| `duration_ms` | INTEGER |
| `span_ms` | INTEGER |
| `timeline_end` | INTEGER |
| `flags` | INTEGER |
| `in_focus_s` | INTEGER |
| `psm_foreground_s` | INTEGER |
| `user_input_s` | INTEGER |
| `keyboard_input_s` | INTEGER |
| `mouse_input_s` | INTEGER |
| `display_required_s` | INTEGER |
| `comp_rendered_s` | INTEGER |
| `comp_dirtied_s` | INTEGER |
| `comp_propagated_s` | INTEGER |
| `audio_in_s` | INTEGER |
| `audio_out_s` | INTEGER |
| `cycles` | INTEGER |
| `cycles_attr` | INTEGER |
| `cycles_wob` | INTEGER |
| `disk_raw` | INTEGER |
| `network_bytes_raw` | INTEGER |
| `network_tail_raw` | INTEGER |
| `in_focus_timeline` | INTEGER |
| `user_input_timeline` | INTEGER |
| `comp_rendered_timeline` | INTEGER |
| `comp_dirtied_timeline` | INTEGER |
| `comp_propagated_timeline` | INTEGER |
| `audio_in_timeline` | INTEGER |
| `audio_out_timeline` | INTEGER |
| `cpu_timeline` | INTEGER |
| `disk_timeline` | INTEGER |
| `network_timeline` | INTEGER |
| `mbb_timeline` | INTEGER |
| `display_required_timeline` | INTEGER |
| `keyboard_input_timeline` | INTEGER |
| `cycles_breakdown` | INTEGER |
| `cycles_attr_breakdown` | INTEGER |
| `cycles_wob_breakdown` | INTEGER |
| `mbb_tail_raw` | INTEGER |
| `mbb_bytes_raw` | INTEGER |
| `auto_inc_id` | INTEGER |

`auto_inc_id` is SRUDB.dat's own record number (AutoIncId). SRUM assigns it when it writes the record, so a higher number was written later. Empty on rows parsed before 2026-11-03.

Crow-Eye captures every native column this provider defines. The `*_s` columns are second-counts; the
`*_timeline` and `*_breakdown` columns are the raw packed per-window counters SRUM stores alongside them.


### Table: `srum_metadata`

| Column | Type |
|---|---|
| `id` | INTEGER |
| `parsed_at` | TEXT |
| `srudb_path` | TEXT |
| `total_records_parsed` | INTEGER |
| `parsing_duration_seconds` | REAL |
| `windows_version` | TEXT |
| `jfm_collected` | INTEGER |
| `jfm_path` | TEXT |
| `jfm_size` | INTEGER |
| `jfm_modified` | TEXT |
| `log_files_collected` | INTEGER |
| `db_state` | TEXT |
| `recovery_notes` | TEXT |
| `notes` | TEXT |

`db_state` is one of `clean`, `recovered` (the collected transaction logs were replayed with `esentutl /r`) or `repaired` (`esentutl /p`, which can discard damaged pages). `jfm_*` and `log_files_collected` record the ESE checkpoint set (`SRU.chk`, `SRUDB.jfm`, `SRU*.log`) collected alongside `SRUDB.dat`.


## Database: `USN_journal.db`

### Table: `journal_events`

| Column | Type |
|---|---|
| `volume_letter` | TEXT |
| `filename` | TEXT |
| `usn` | INTEGER |
| `major_version` | INTEGER |
| `frn` | TEXT |
| `parent_frn` | TEXT |
| `timestamp` | TEXT |
| `reason` | TEXT |
| `source_info` | TEXT |
| `security_id` | INTEGER |
| `file_attributes` | TEXT |
| `record_length` | INTEGER |
| `parsed_at` | TEXT |
| `usn_journal_id` | INTEGER |

`usn_journal_id` is the id of the journal the event was read from (UsnJournalID). A journal that was deleted and created again has a new id and starts its USNs low again, so two events with the same USN and different ids are different events. Empty on rows parsed before 2026-11-03 and on offline parses (the journal's $Max stream is not collected).


### Table: `deleted_entries`

| Column | Type |
|---|---|
| `volume_letter` | TEXT |
| `gap_start_usn` | INTEGER |
| `gap_end_usn` | INTEGER |
| `gap_size` | INTEGER |
| `detection_timestamp` | TEXT |
| `last_known_usn` | INTEGER |
| `next_valid_usn` | INTEGER |
| `forensic_significance` | TEXT |
| `potential_activity` | TEXT |
| `parsed_at` | TEXT |


## Database: `correlation_results.db`

### Table: `executions`

| Column | Type |
|---|---|
| `execution_id` | INTEGER |
| `run_name` | TEXT |
| `pipeline_name` | TEXT |
| `execution_time` | TIMESTAMP |
| `execution_duration_seconds` | REAL |
| `total_wings` | INTEGER |
| `total_matches` | INTEGER |
| `total_records_scanned` | INTEGER |
| `output_directory` | TEXT |
| `case_name` | TEXT |
| `investigator` | TEXT |
| `errors` | TEXT |
| `warnings` | TEXT |
| `engine_type` | TEXT |
| `wing_config_json` | TEXT |
| `pipeline_config_json` | TEXT |
| `time_period_start` | TEXT |
| `time_period_end` | TEXT |
| `identity_filters_json` | TEXT |
| `run_number` | INTEGER |


### Table: `sqlite_sequence`

| Column | Type |
|---|---|
| `name` | UNKNOWN |
| `seq` | UNKNOWN |


### Table: `results`

| Column | Type |
|---|---|
| `result_id` | INTEGER |
| `execution_id` | INTEGER |
| `wing_id` | TEXT |
| `wing_name` | TEXT |
| `total_matches` | INTEGER |
| `feathers_processed` | INTEGER |
| `total_records_scanned` | INTEGER |
| `duplicates_prevented` | INTEGER |
| `matches_failed_validation` | INTEGER |
| `execution_duration_seconds` | REAL |
| `anchor_feather_id` | TEXT |
| `anchor_selection_reason` | TEXT |
| `filters_applied` | TEXT |
| `feather_metadata` | TEXT |
| `status` | TEXT |
| `progress_info` | TEXT |


### Table: `matches`

| Column | Type |
|---|---|
| `match_id` | TEXT |
| `result_id` | INTEGER |
| `timestamp` | TEXT |
| `match_score` | REAL |
| `confidence_score` | REAL |
| `confidence_category` | TEXT |
| `feather_count` | INTEGER |
| `time_spread_seconds` | REAL |
| `anchor_feather_id` | TEXT |
| `anchor_artifact_type` | TEXT |
| `matched_application` | TEXT |
| `matched_file_path` | TEXT |
| `matched_event_id` | TEXT |
| `is_duplicate` | BOOLEAN |
| `weighted_score_value` | REAL |
| `weighted_score_interpretation` | TEXT |
| `feather_records` | TEXT |
| `score_breakdown` | TEXT |
| `anchor_start_time` | TEXT |
| `anchor_end_time` | TEXT |
| `anchor_record_count` | INTEGER |
| `semantic_data` | TEXT |
| `compressed` | BOOLEAN |


### Table: `feather_metadata`

| Column | Type |
|---|---|
| `metadata_id` | INTEGER |
| `result_id` | INTEGER |
| `feather_id` | TEXT |
| `artifact_type` | TEXT |
| `database_path` | TEXT |
| `total_records` | INTEGER |
| `identities_extracted` | INTEGER |
| `identities_found` | INTEGER |


## Database: `browser_analysis.db`

Written by `Browser_Claw`. Chromium (Chrome/Edge/Brave/…), Gecko (Firefox) and
Electron-app browser artifacts. **Every** table starts with the provenance
columns `browser, vendor, user_name, sid, profile, source_path, parsed_at`
(omitted from the per-table lists below to avoid repetition; `browser_files` and
`browser_metadata` carry a subset). All time columns are UTC
`YYYY-MM-DD HH:MM:SS`. `parsed_at` is parser run time, never an event time.
Cookie/password `*_encrypted_b64` columns hold base64 of the **encrypted** blob
and are never decrypted here; `encryption_version` is `v10`/`v11`/`v20`/`dpapi`/
`plaintext`. The DPAPI-wrapped master key lives in
`browser_metadata.os_crypt_key_b64`.

### Table: `browser_history`

| Column | Type |
|---|---|
| `url` | TEXT |
| `title` | TEXT |
| `visit_count` | INTEGER |
| `typed_count` | INTEGER |
| `last_visit_time` | TEXT |
| `visit_time` | TEXT |
| `transition` | TEXT |
| `from_visit_url` | TEXT |
| `visit_id` | INTEGER |
| `visit_source` | TEXT |
| `visit_source_raw` | INTEGER |
| `transition_raw` | INTEGER |
| `transition_qualifiers` | TEXT |
| `snapshot` | TEXT |

`visit_source` is where Chromium says the visit came from, read from the History DB's `visit_source`
table, as a word: `browsed` (no row there: the visit was made in this profile), `synced` (another
device of the same account), `extension`, `imported_firefox` / `imported_ie` / `imported_safari` /
`imported_os_migration`, `agent` (the browser's built-in AI agent, Gemini in Chrome), or
`source_<n>` for a value newer than this list. Empty when the History DB has no `visit_source` table,
and NULL on rows parsed before the column existed. Query it by word (`visit_source = 'agent'`).
`visit_source_raw` is Chromium's own number for the same thing (1 where the table exists without a row
for the visit; NULL when the History has no `visit_source` table, and on rows parsed before the column
existed). `transition` is the core type word (link, typed, form_submit ...); `transition_raw` is the
whole Chromium transition mask, unsigned 32-bit. `transition_qualifiers` names the mask's high bits,
comma-separated with no space, in bit order: `blocked`, `forward_back`, `from_address_bar`,
`home_page`, `from_api` (a navigation made through an API, an extension or automation, not a click),
`chain_start`, `chain_end`, `client_redirect`, `server_redirect`; empty for none. `snapshot` is the
version of the Chromium `Snapshots\<version>\` copy the row was read from (the copy the browser takes
of a profile at an upgrade), NULL for a live profile's row.

### Table: `browser_downloads`

| Column | Type |
|---|---|
| `target_path` | TEXT |
| `source_url` | TEXT |
| `referrer` | TEXT |
| `tab_url` | TEXT |
| `received_bytes` | INTEGER |
| `total_bytes` | INTEGER |
| `start_time` | TEXT |
| `end_time` | TEXT |
| `state` | INTEGER |
| `mime_type` | TEXT |
| `download_id` | INTEGER |

### Table: `browser_cookies`

| Column | Type |
|---|---|
| `host_key` | TEXT |
| `name` | TEXT |
| `path` | TEXT |
| `creation_time` | TEXT |
| `expires_time` | TEXT |
| `last_access_time` | TEXT |
| `is_secure` | INTEGER |
| `is_httponly` | INTEGER |
| `encrypted_value_b64` | TEXT |
| `encryption_version` | TEXT |

### Table: `browser_credentials`

| Column | Type |
|---|---|
| `origin_url` | TEXT |
| `action_url` | TEXT |
| `username_value` | TEXT |
| `password_encrypted_b64` | TEXT |
| `encryption_version` | TEXT |
| `signon_realm` | TEXT |
| `date_created` | TEXT |
| `date_last_used` | TEXT |
| `times_used` | INTEGER |

### Table: `browser_autofill`

| Column | Type |
|---|---|
| `field_name` | TEXT |
| `value` | TEXT |
| `count` | INTEGER |
| `date_created` | TEXT |
| `date_last_used` | TEXT |

### Table: `browser_shortcuts`

| Column | Type |
|---|---|
| `text` | TEXT |
| `fill_into_edit` | TEXT |
| `url` | TEXT |
| `last_access_time` | TEXT |
| `number_of_hits` | INTEGER |

### Table: `browser_network_predictor`

| Column | Type |
|---|---|
| `user_text` | TEXT |
| `url_id` | TEXT |
| `hit_count` | INTEGER |
| `miss_count` | INTEGER |

`url_id` is the predictor row's own `id`, a TEXT GUID in Chromium (it was
declared INTEGER before round PR-B; an older case keeps that declaration and
still stores the GUID as text).

### Table: `browser_cache`

| Column | Type |
|---|---|
| `url` | TEXT |
| `response_time` | TEXT |
| `http_status` | INTEGER |
| `content_type` | TEXT |
| `content_length` | INTEGER |
| `content_encoding` | TEXT |
| `extracted_body_path` | TEXT |
| `cache_format` | TEXT |
| `cache_key` | TEXT |

`cache_key` is the entry's whole cache key as the browser stored it (on a
`blockfile_scan` row, the string the scan recovered). Chromium double-keys its
cache: `1/0/_dk_<top-frame site> <frame site> <url>`, with `_dk_s_` for a
subframe document and `_dk_cn_` for a cross-site main-frame navigation; a
byte-range request's entry is prefixed `Range_`, and a single-keyed entry is
`_sk_<url>`. `url` is only the resource, the key's last field, whole; the top-frame site that loaded it is in
`cache_key`, so one resource fetched under two sites is two rows.

`cache_format` says what a row actually is. `blockfile` and `firefox_cache2` rows
are real cache entries walked from the index, so they carry a status and headers.
`blockfile_scan` rows are URL strings recovered from block data the index did not
account for — evidence a URL appeared, not evidence of a cache record — so their
`http_status` is NULL by design, not by failure.

`request_time` / `response_time` differ by engine. Chromium stores both inside the
cache entry's `HttpResponseInfo` (int64 Chromium Times at offsets 12 and 20 of
stream 0). Firefox cache2 records only `lastFetched`, which fills `response_time`;
`request_time` stays empty there rather than being filled with `lastModified`,
which means when the entry was written, not when the request was sent.

### Table: `browser_service_worker`

CacheStorage entries, backed by the Simple Cache. The response metadata is a
protobuf, not a serialized `HttpResponseInfo`, and it is stored *after* the body
stream — which is why these columns were empty before 2026-09.

| Column | Type |
|---|---|
| `scope` | TEXT |
| `resource_url` | TEXT |
| `response_time` | TEXT |
| `content_length` | INTEGER |
| `extracted_body_path` | TEXT |
| `request_method` | TEXT |
| `http_status` | INTEGER |
| `content_type` | TEXT |
| `content_encoding` | TEXT |
| `server_headers` | TEXT |
| `cache_name` | TEXT |

`scope` is the origin the CacheStorage belongs to and `cache_name` the name of
the cache (`caches.open(name)`) the entry sits in, both decoded from the
folder's `index.txt`, a CacheStorageIndex protobuf. Both are empty when the
folder has no index.

### Table: `browser_indexeddb`

One LevelDB record of an IndexedDB database. Every version of a key is its own
row, deletes included (`is_deleted` 1).

| Column | Type |
|---|---|
| `origin` | TEXT |
| `database_name` | TEXT |
| `object_store` | TEXT |
| `key` | TEXT |
| `value` | TEXT |
| `blob_path` | TEXT |
| `is_deleted` | INTEGER |
| `index_id` | INTEGER |
| `key_hex` | TEXT |
| `seq` | INTEGER |

`key` is a display: non-printable bytes shown as dots, cut at 2048 characters,
so two different keys can print alike. `key_hex` is the whole raw LevelDB key in
lower-case hex, never cut; `index_id` is its KeyPrefix's index id (1 a data
record, 2 an exists-entry, 3 a blob entry, 30 and above an index of the store);
`seq` is the record's own LevelDB sequence number (a higher one is a later
write). Firefox rows have `key_hex` only.

### Table: `browser_extension_storage`

| Column | Type |
|---|---|
| `extension_id` | TEXT |
| `store_kind` | TEXT |
| `key` | TEXT |
| `value` | TEXT |
| `is_deleted` | INTEGER |
| `seq` | INTEGER |
| `key_hex` | TEXT |

As in `browser_indexeddb`: `key` is the display, `key_hex` the raw key in hex,
`seq` the entry's own LevelDB sequence.

### Table: `browser_network_state`

| Column | Type |
|---|---|
| `source` | TEXT |
| `host_or_key` | TEXT |
| `detail` | TEXT |
| `expiry` | TEXT |
| `partition_key` | TEXT |
| `key_hex` | TEXT |
| `seq` | INTEGER |

`source` is `alt_svc`, `broken_alt_svc` (Network Persistent State), `hsts`
(TransportSecurity) or `reporting_nel` (the Reporting and NEL LevelDB).
`partition_key` is the network partition of an `alt_svc` / `broken_alt_svc`
entry, readable: the top-frame site of its network anonymization key, with
`(cross-site)` when the key's cross-site flag is set, or an older profile's
`isolation` sites. NULL when the entry has no partition. Chromium keeps one entry
per host and partition, so one host can have several rows. `key_hex` and `seq`
are filled on `reporting_nel` rows: the raw LevelDB key in hex and the entry's
own sequence.

### Table: `browser_sessions`

One navigation entry from a saved session (SNSS). `window_index` is a 0-based
ordinal over the windows in the file, not the raw session window id; both it and
`tab_index` come from the placement commands, so they are NULL for streams that
carry none rather than being guessed.

| Column | Type |
|---|---|
| `session_file` | TEXT |
| `window_index` | INTEGER |
| `tab_index` | INTEGER |
| `url` | TEXT |
| `title` | TEXT |
| `referrer` | TEXT |
| `form_text` | TEXT |
| `entry_type` | TEXT |

`form_text` is text scavenged from the serialized page state — including values
typed into a form and never submitted.

### Table: `browser_local_storage`

| Column | Type |
|---|---|
| `store_kind` | TEXT |
| `origin` | TEXT |
| `key` | TEXT |
| `value` | TEXT |
| `is_deleted` | INTEGER |
| `seq` | INTEGER |

### Table: `browser_metadata`

| Column | Type |
|---|---|
| `browser` | TEXT |
| `profile` | TEXT |
| `source_path` | TEXT |
| `os_crypt_key_b64` | TEXT |
| `key_scheme` | TEXT |
| `parsed_at` | TEXT |

### Table: `browser_files`

| Column | Type |
|---|---|
| `artifact` | TEXT |
| `original_path` | TEXT |
| `extracted_path` | TEXT |
| `size` | INTEGER |
| `sha1` | TEXT |
| `mtime` | TEXT |

Other tables in this database:
- Chromium extras: `browser_favicons`, `browser_bookmarks`, `browser_reading_list`,
  `browser_extensions` (`state` TEXT: `enabled`, `disabled:<n>` from Chromium's
  `disable_reasons`, or the stored value as text),
  `browser_preferences`, `browser_push` (`app_id`, `origin` and `sender_id` split
  out of the GCM registration key), `browser_media_router`.
- Web Data extras: `browser_addresses` (saved addresses; field values joined from
  `address_type_tokens`), `browser_payments` (card / bank / IBAN metadata + the
  encrypted PAN blob, never the plaintext number), `browser_search_engines`
  (`keywords`; `is_default` from Preferences).
- Network / behavioural: `browser_dips` (bounce-tracking interaction/storage times), `browser_media_history`
  (playback / watch time), `browser_top_sites`.
- Firefox set: `browser_gecko_history`, `browser_gecko_downloads`,
  `browser_gecko_bookmarks`, `browser_gecko_cookies`, `browser_gecko_formhistory`,
  `browser_gecko_credentials` (encrypted; key material in browser_metadata /
  browser_extracted), `browser_gecko_localstorage` (webappsstore + storage/default),
  `browser_gecko_sessions`.


## Database: `ai_agents.db`

Written by `AI_Agent_Claw`. The records AI agents keep in each user profile:
Claude Code (`.claude`: projects, file-history, sessions, todos, plans,
history.jsonl, jobs), Claude desktop (`AppData\Roaming\Claude`), Codex
(`.codex`: rollouts, state_5.sqlite, thread_history_1.sqlite, config.toml),
Gemini CLI (`.gemini\tmp\*\chats`, logs.json), GitHub Copilot CLI
(`.copilot`), Antigravity (`.gemini\antigravity`) and Roo/Kilo/Cline (VS Code
globalStorage tasks). Times are UTC `YYYY-MM-DD HH:MM:SS`; `parsed_at` is
parser run time. Secrets are masked at parse time (`[masked: kind]`).
Knowledge: `ai_agent_knowledge.md`. Every table carries `user_sid`, the profile owner's SID from this machine's ProfileList (live) or the case's SOFTWARE hive (offline, one source only); empty when no ProfileList names the folder.

### Table: `ai_agent_sessions`

| Column | Type |
|---|---|
| `agent` | TEXT |
| `user_name` | TEXT |
| `session_id` | TEXT |
| `parent_session_id` | TEXT |
| `title` | TEXT |
| `project_path` | TEXT |
| `model` | TEXT |
| `agent_version` | TEXT |
| `entrypoint` | TEXT |
| `git_branch` | TEXT |
| `approval_mode` | TEXT |
| `first_ts` | TEXT |
| `last_ts` | TEXT |
| `prompts` | INTEGER |
| `commands` | INTEGER |
| `file_changes` | INTEGER |
| `tool_calls` | INTEGER |
| `source_path` | TEXT |
| `source_size` | INTEGER |
| `source_modified` | TEXT |
| `parsed_at` | TEXT |
| `app` | TEXT |
| `pid` | INTEGER |
| `process_start` | TEXT |
| `git_sha` | TEXT |
| `git_origin` | TEXT |
| `sandbox_policy` | TEXT |
| `name` | TEXT |
| `user_sid` | TEXT |

`app`: `cli`, `desktop`, `desktop-agent-mode`, `vscode`, `job`. `prompts`
counts requests the person typed; `commands` and `file_changes` what the agent
itself ran and changed (a sub-agent's are on its own row, linked by
`parent_session_id`). `approval_mode` / `sandbox_policy`: how freely commands
ran. `pid` / `process_start`: the agent process where its record names it.

### Table: `ai_agent_steps`

| Column | Type |
|---|---|
| `agent` | TEXT |
| `user_name` | TEXT |
| `session_id` | TEXT |
| `step_id` | TEXT |
| `ts` | TEXT |
| `role` | TEXT |
| `kind` | TEXT |
| `tool` | TEXT |
| `command` | TEXT |
| `target` | TEXT |
| `cwd` | TEXT |
| `status` | TEXT |
| `text` | TEXT |
| `text_length` | INTEGER |
| `is_sidechain` | INTEGER |
| `source_path` | TEXT |
| `parsed_at` | TEXT |
| `program` | TEXT |
| `exit_code` | INTEGER |
| `duration_ms` | INTEGER |
| `output` | TEXT |
| `approval` | TEXT |
| `origin` | TEXT |
| `seq` | INTEGER |
| `turn` | INTEGER |
| `instruction` | TEXT |
| `ordered_by` | TEXT |
| `session_name` | TEXT |
| `user_sid` | TEXT |

`role`: `user` (the person), `assistant` (the agent), `agent` (the main agent
instructing a sub-agent, or - with `is_sidechain = 0` - another agent session's
message), `tool` (a call's output), `system` (a prompt nobody typed: scheduled
task, `claude -p`, automatic continuation; or an injected notice). `origin` on a
prompt says who sent it (`person (typed)`, `scheduled task <id>`, `another agent
session <name>`, `a program (claude -p / Agent SDK)`, `automatic continuation`).
`approval` on a call says who let it run (`allowed by the person (once)`,
`allowed by the auto-mode classifier`, `refused by a settings rule` ...);
`status = 'rejected'` - it never ran. `output` is the first 1,000 characters of
the call's result. `seq` is the step's place in its session; `turn` the
instruction (prompt) it answers, `instruction` that prompt's opening 300
characters and `ordered_by` who gave it; `session_name` is the session's
`name` (its recorded title, or `first request: ...`).
`kind`: `prompt`, `answer`, `command`, `file_read`, `file_write`, `file_edit`,
`search`, `web`, `browser`, `computer`, `screenshot`, `mcp`, `subagent`,
`todo`, `plan`, `job`, `tool`, `result`, `notice`. The person's requests:
`role = 'user' AND kind = 'prompt'`. Commands the agent ran: `role =
'assistant' AND kind = 'command'`; `program` lists the executables each
started, comma-separated (`python, git`), so match one with
`(', ' || program || ', ') LIKE '%, git, %'`. `exit_code` is set where the
agent recorded it; `duration_ms` is the step's duration. `text` of a `result`
is cut at 4000 characters; `text_length` is the full length.

### Table: `ai_agent_file_versions`

| Column | Type |
|---|---|
| `agent` | TEXT |
| `user_name` | TEXT |
| `session_id` | TEXT |
| `file_path` | TEXT |
| `version` | INTEGER |
| `saved_at` | TEXT |
| `size` | INTEGER |
| `sha1` | TEXT |
| `backup_path` | TEXT |
| `in_case_path` | TEXT |
| `parsed_at` | TEXT |
| `user_sid` | TEXT |

The copy an agent saved **before** changing `file_path` (Claude Code
file-history, Copilot session files). `sha1` empty: the file was new.
`in_case_path` is set once the copy is saved into the case.

### Table: `ai_agent_processes`

| Column | Type |
|---|---|
| `agent` | TEXT |
| `user_name` | TEXT |
| `pid` | INTEGER |
| `process_start` | TEXT |
| `session_id` | TEXT |
| `cwd` | TEXT |
| `started_at` | TEXT |
| `kind` | TEXT |
| `entrypoint` | TEXT |
| `version` | TEXT |
| `source_path` | TEXT |
| `parsed_at` | TEXT |
| `user_sid` | TEXT |

Agent processes: `.claude\sessions\<pid>.json`, the daemon attach journal,
Copilot `process-<ms>-<PID>.log` names. `process_start` is the process
creation time the agent recorded.

### Table: `ai_agent_settings`

| Column | Type |
|---|---|
| `agent` | TEXT |
| `user_name` | TEXT |
| `scope` | TEXT |
| `setting` | TEXT |
| `value` | TEXT |
| `source_path` | TEXT |
| `source_modified` | TEXT |
| `parsed_at` | TEXT |
| `user_sid` | TEXT |

What the agent was allowed and set up to do: `permissions.allow` / `deny`, MCP
servers (environment variable names only), plugins and skills, approval and
sandbox modes, computer-use configuration. `scope`: `user`, `user local`,
`project <path>`, `desktop agent session <id>`, `computer use`.

### Table: `ai_agent_memory`

| Column | Type |
|---|---|
| `agent` | TEXT |
| `user_name` | TEXT |
| `scope` | TEXT |
| `kind` | TEXT |
| `name` | TEXT |
| `description` | TEXT |
| `path` | TEXT |
| `version` | INTEGER |
| `is_current` | INTEGER |
| `version_source` | TEXT |
| `saved_at` | TEXT |
| `session_id` | TEXT |
| `size` | INTEGER |
| `sha256` | TEXT |
| `created` | TEXT |
| `modified` | TEXT |
| `line_count` | INTEGER |
| `headings` | TEXT |
| `heading_count` | INTEGER |
| `content` | TEXT |
| `content_length` | INTEGER |
| `content_cut` | INTEGER |
| `secret_kinds` | TEXT |
| `secrets` | TEXT |
| `parsed_at` | TEXT |
| `user_sid` | TEXT |

What an AI agent remembers or is told, one row per file version: CLAUDE.md /
AGENTS.md / GEMINI.md and the Copilot, Cursor, Windsurf and Cline rules
(`kind` `instructions`), Claude Code's auto-memory (`memory`, `memory_index`),
sub-agents, commands, skills, output styles, workflows and prompt files.
`scope` `user`, `project` or `enterprise`. `version` 1, 2 ... in time order,
`is_current` 1 for the file on disk, `version_source` `disk` or `file-history`
(`session_id`, `saved_at`). `content` masked and cut at
`ai_agents_memory_chars` (`content_cut`, `content_length` the whole file's);
`sha256`, `size` and `secret_kinds` describe the whole file. `secrets` is empty
on the desktop.

### Table: `ai_agent_automations`

| Column | Type |
|---|---|
| `agent` | TEXT |
| `user_name` | TEXT |
| `kind` | TEXT |
| `name` | TEXT |
| `trigger` | TEXT |
| `matcher` | TEXT |
| `action` | TEXT |
| `program` | TEXT |
| `program_dir` | TEXT |
| `scope` | TEXT |
| `path` | TEXT |
| `enabled` | INTEGER |
| `created` | TEXT |
| `modified` | TEXT |
| `last_run` | TEXT |
| `run_as` | TEXT |
| `evidence` | TEXT |
| `created_by_session` | TEXT |
| `created_by_step` | TEXT |
| `caused_sessions` | TEXT |
| `secret_kinds` | TEXT |
| `secrets` | TEXT |
| `parsed_at` | TEXT |
| `user_sid` | TEXT |

What runs without a person starting it: `kind` `hook` (`trigger` the event,
`matcher` as written), `scheduled_task` (Claude Code's
`.claude\scheduled_tasks.json`, `trigger` the cron), `windows_task`, `run_key`
and `service` (only when the command starts an AI CLI or a script that does;
`evidence` names the Tasks XML, TaskCache, Run key or script), `mcp_server`
(`trigger` `on demand`), `plugin`, `ci_workflow`. `run_as` SYSTEM / the profile
/ the SID. `program_dir` is the folder the action's program starts from ('' when
from the PATH). `created_by_session` and `created_by_step` name the step that
wrote or registered it; `caused_sessions` the sessions a scheduled task started.


## Database: `processes.db`

Written by `Process_Claw` (live only: a process list exists only on a running
system). One snapshot of what was running, read with the rights Windows grants
for listing (no process memory is read). Times are naive UTC
`YYYY-MM-DD HH:MM:SS`; `parsed_at` is the snapshot's time. A second snapshot
into the same case adds only what is new: a process alive across snapshots is
one row, identity (`pid`, `process_create_time`). Knowledge:
`processes_knowledge.md`.

### Table: `process_snapshots`

| Column | Type |
|---|---|
| `snapshot_id` | TEXT |
| `taken_at` | TEXT |
| `finished_at` | TEXT |
| `trigger` | TEXT |
| `trigger_ref` | TEXT |
| `boot_time` | TEXT |
| `os_build` | TEXT |
| `process_count` | INTEGER |
| `module_count` | INTEGER |
| `connection_count` | INTEGER |
| `not_read_count` | INTEGER |
| `throttle_level` | INTEGER |
| `duration_ms` | INTEGER |
| `collector_version` | TEXT |
| `not_read` | TEXT |
| `parsed_at` | TEXT |

One row per snapshot. `trigger` is why it was taken (`scheduled`, or what asked
for it, with `trigger_ref` naming that request). `boot_time` is when the system
started: the System process's (pid 4) creation time from the process list, the
same value as its row's `process_create_time`. The counts are the distinct
processes, modules and connections the snapshot saw; `not_read_count` how many
processes refused at least one field (a `none` command line is not a refusal).
`not_read` is what the snapshot as a whole could not read, `field:reason`
joined by `;`: `connections:<reason>` when a TCP or UDP table could not be
read (each of the four is read on its own, so the others' rows are kept; all
four are read right after the process list, before any process is opened), and
`connections:exited` when a pid was found reused and its connection rows were
left out. Then `connection_count` is NULL (unknown, never a count that looks
complete). Empty `not_read`: a complete snapshot. `throttle_level` is the
Sentinel agent's load level when it ran (NULL on the desktop). `duration_ms` is
how long the snapshot took.

### Table: `processes`

| Column | Type |
|---|---|
| `pid` | INTEGER |
| `ppid` | INTEGER |
| `process_create_time` | TEXT |
| `parent_create_time` | TEXT |
| `image_path` | TEXT |
| `image_name` | TEXT |
| `command_line` | TEXT |
| `command_line_state` | TEXT |
| `user_sid` | TEXT |
| `user_name` | TEXT |
| `logon_session_id` | TEXT |
| `session_id` | INTEGER |
| `integrity_level` | TEXT |
| `elevated` | INTEGER |
| `architecture` | TEXT |
| `protection` | TEXT |
| `services` | TEXT |
| `thread_count` | INTEGER |
| `handle_count` | INTEGER |
| `working_set_bytes` | INTEGER |
| `private_bytes` | INTEGER |
| `not_read` | TEXT |
| `parsed_at` | TEXT |

One row per process. `process_create_time` is when it started;
`parent_create_time` is the start of the process now holding `ppid`, filled only
when that process still runs and started no later than the child (a reused
parent pid is told apart by it).
`command_line_state` is `redacted` (known secret patterns are replaced by
`[redacted]`; positional passwords such as `net user bob <pw> /add` are not
caught; an ordinary line is kept byte-identical), `full`, `off` (not read),
`none` (the process has no command line: Windows answers not found and the
process has no PEB - System, Registry, Memory Compression; not a refusal), or
`not_read:<reason>` (a process with a PEB answering not found says
`not_read:not_found`).
`user_name` is `DOMAIN\user`;
`logon_session_id` the token's logon session (hex). `integrity_level` is
`untrusted`, `low`, `medium`, `medium_plus`, `high`, `system` or `protected`.
`architecture` `x64`, `x86`, `arm64`. `protection` `none`, or `PPL`/`PP` and the
signer (`PPL Lsa`, `PP WinSystem`). `services` the Win32 services hosted, by
name, comma-separated. `not_read` lists what Windows refused, `field:reason`
joined by `;` (`modules:protected`, `token:access_denied`, ...); a refusal is
recorded, never forced. Reason `isolated`: a secure (VBS) process such as
Secure System or LsaIso, not asked for its command line or modules; its
`command_line`, `modules` and `image_path` items say `isolated`
(`modules:protected` stays), and every other item keeps its real reason
(`token:access_denied`, ...). Reason `exited`: the process ended, or its pid
belonged to another process when opened (its creation time is not the
list's); the row keeps the list's identity and nothing more is read.
`modules:partial`: the module walk stopped part-way (the images found are
kept).

`thread_count`, `handle_count`, `working_set_bytes` and `private_bytes` are
volatile: values at first sight, from the snapshot that first saw the process.
They are outside the row's identity, and the Sentinel server leaves them out of
its row hash, so a process that only changed these is not a new row.

### Table: `process_modules`

| Column | Type |
|---|---|
| `pid` | INTEGER |
| `process_create_time` | TEXT |
| `module_path` | TEXT |
| `base_address` | TEXT |
| `size_bytes` | INTEGER |
| `mapped_as` | TEXT |
| `parsed_at` | TEXT |

Every image (EXE, DLL) mapped into a process, found by walking its address
space (not the loader list). `base_address` is hex (`0x7ffa...`). `mapped_as`
is `image`, `image_no_file` when Windows says the mapped file is no longer on
disk, or `image_unnamed` (with no `module_path`) when Windows would not name
the mapping. Protected and isolated processes have no rows here
(`modules:protected`, `modules:isolated`).

### Table: `process_connections`

| Column | Type |
|---|---|
| `pid` | INTEGER |
| `process_create_time` | TEXT |
| `protocol` | TEXT |
| `local_address` | TEXT |
| `local_port` | INTEGER |
| `remote_address` | TEXT |
| `remote_port` | INTEGER |
| `state` | TEXT |
| `connection_create_time` | TEXT |
| `parsed_at` | TEXT |

The TCP and UDP endpoints each process owned. `protocol` `tcp4`, `tcp6`,
`udp4`, `udp6`. `state` is the TCP state (`LISTEN`, `ESTABLISHED`,
`TIME_WAIT`, ...); NULL for UDP, which also has no remote end.
`connection_create_time` is when the endpoint was opened (NULL when Windows
does not say). A pid found reused has no rows here (they would belong to the
new process; the snapshot's `not_read` says `connections:exited`).


## `last_written` and `time_basis`

Every table that records which key its rows came from carries this pair.

`time_basis` says what kind of time `last_written` is:

| Value | Meaning |
|---|---|
| `value (txn log)` | Exact. The transaction log named this specific value. |
| `key upper bound` | The KEY's last-write time. The value was written **at or before** it, never after - writing any value updates its key. At most one value in a key matches it, and nothing says which. |
| empty | No key was recorded for the row, so there is no bound to give it. |

The GUI renders a bound as `<= T`. The stored value stays a clean sortable timestamp, because Eye, the correlation engine and the timeline all have to compare it.

`AutoStartPrograms.startup_state` is `enabled`, `disabled` or **`unknown`** - most autostart locations have no `StartupApproved` equivalent, so a row without one is never called enabled. `disabled_at` is set only for a disabled entry, because a timestamp exists only once something has been switched off.

`NetworkInterfacesInfo.mac_address` follows the same principle: the registry holds a MAC only when one has been **overridden** (`NetworkAddress` under the adapter's class key). An empty cell means no override was set, not that the MAC is unknown.

