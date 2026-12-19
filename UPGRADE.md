# Operator upgrade and rollback

This procedure is for the service operator, not Discord customers. Do not deploy to production before the candidate passes CI and isolated live acceptance.

## Prepare

1. Obtain a checksummed source candidate from the trusted repository. Verify its SHA-256 with Get-FileHash before extracting.
2. Extract into a new private directory alongside the existing installation. Never overlay source or reuse a virtual environment from a different directory.
3. Verify Python 3.12 x64 and install dependencies in the new directory. Do not rerun the setup wizard or optimizer against existing configuration.
4. Identify the actual configured database and model directories, including absolute paths in .env. The old and candidate installations must not share a writable database during acceptance.
5. Verify available disk space for a complete independent state copy. Restrict directory access to the intended operator, administrators, SYSTEM and the intended service identity. Do not upload private state or backups.

## Stop and snapshot

1. Schedule an operator maintenance window. Disable the existing DiscordTranslatorBot scheduled task, stop it, and stop any manually launched bot or model process belonging to that installation. Confirm no old process remains; never run two bots against the same token.
2. Preserve the old installation, .env, runtime files and database untouched. Copy .env without changing its contents. Use the verified snapshot utility for the database, not a raw copy of its main file. All writers must be stopped before cutover. For configured external paths, make independent copies and update candidate paths explicitly.
3. Retain the old models and runtimes; copy required model files to the candidate or use known read-only models. Do not blindly copy executables from an untrusted location.
4. From the candidate directory, run the following with the actual old database path and an unused destination (default relative paths shown). The tool uses SQLite backup, includes committed WAL data, checks integrity and foreign keys and refuses existing files. If it fails, do not start the candidate.

   ```powershell
   .\.venv\Scripts\python.exe .\scripts\backup_state.py 'C:\dctrans\old\data\translator_bot.sqlite3' '.\data\translator_bot.sqlite3'
   ```

   To test restoration, run the same command with the verified snapshot as source and a new private destination. Never overwrite a live database.
5. Run self-check, FastMT smoke test, and applicable Qwen/cloud checks. Check the deployment checklist for required bilingual review and 1/3/8-target latency evidence. These may incur provider charges.

## Validate and activate

Use an isolated test guild and test bot token first. Do not point a test instance at production state or production webhooks. For actual upgrade validation use the same production bot identity only after the old instance is stopped, with the copied production state. Review effective Discord permissions; no Administrator grant.

Check that existing rooms/preferences survive without relinking. Confirm live messages, replies, edits, deletes, reactions, attachments and restart recovery. Verify that strict mode does not post foreign-language placeholders. Stop the manual candidate before registering its startup task. Confirm the task action points to the candidate path, service permissions are correct, and only one instance runs.

## Roll back

Disable and stop the candidate task and any manual candidate processes; confirm they have exited. Keep the candidate state in a restricted directory for investigation. Do not copy a migrated database into an older release. Restore the old task action using the preserved old installation, configuration and pre-upgrade state, then start only that installation.

Rollback to a pre-upgrade snapshot loses local state written after cutover and cannot undo Discord messages, role changes or webhook effects already made. Keep the acceptance window isolated or quiescent. If production traffic has occurred, reconcile post-cutover mappings and external effects before resuming; do not automatically replay old journals or discard new state. Record the operator's rollback decision and any reconciliation required.

Never delete the old installation until live acceptance and rollback validation are complete.
