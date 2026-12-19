# Deployment checklist — ToffeeTranslate release candidate

## Candidate verification

- [ ] Build from the intended committed Git revision using `py -3.12 scripts/package_release.py` in a trusted checkout. Verify the ZIP against its SHA-256 sidecar with Get-FileHash. CI artifact upload is not yet configured.
- [ ] Confirm the Windows regression job parses all PowerShell scripts and builds the source ZIP. This is not a full installer or scheduled-task execution test.
- [ ] Extract to a separate private directory and follow [UPGRADE.md](UPGRADE.md). Never overlay an existing installation.

## Backups

- [ ] Back up `.env`.
- [ ] Stop all writers before cutover and create a verified standalone snapshot with `scripts/backup_state.py` using the actual database path; verify independent restoration into a new path. Never copy only the main file while WAL writes are active.
- [ ] Keep .env, .env backups, SQLite/WAL/SHM and historical logs in a private location; verify only intended service/operator accounts can read them. Do not commit or upload them.
- [ ] Verify a legacy-only database upgrades once; restart after unlinking/changing language/deleting a room and verify legacy rows cannot restore access. Existing modern databases, including empty room sets, are authoritative.
- [ ] Preserve `data\qwen`, `data\fastmt`, `data\m2m100`, and `data\argos-packages` during upgrades.

## Discord

- [ ] Message Content Intent enabled.
- [ ] Bot invited with `bot` + `applications.commands` scopes.
- [ ] Every room channel grants View Channel, Send Messages, Read Message History, Add Reactions, Embed Links, Attach Files, Manage Webhooks, Manage Messages.
- [ ] Review [PERMISSIONS.md](PERMISSIONS.md) and verify effective channel/category overrides in every linked room.
- [ ] Test deletion from a translated copy with Manage Messages granted.
- [ ] In an isolated test room, remove Manage Messages, trigger reverse deletion, restore the grant and restart; confirm pending deletion recovery.
- [ ] Trigger a failed mirrored source edit, restore permissions/connectivity, resume/restart; confirm latest source text updates the same mapped message IDs, not duplicate posts.

## Google Cloud Translation (recommended)

- [ ] Dedicated/known Google Cloud project selected.
- [ ] Cloud Translation API enabled.
- [ ] API key created and restricted to Cloud Translation API.
- [ ] Server/VPS IP application restriction added where practical.
- [ ] `GOOGLE_TRANSLATE_API_KEY` configured.
- [ ] `GOOGLE_CLOUD_PROJECT_ID` configured if Translation LLM quality is desired.
- [ ] Quotas/budget alerts reviewed.

## Gemini (optional)

- [ ] Deployment is eligible under current Gemini Developer API age/use terms before enabling it.
- [ ] Current Gemini auth key created/restricted.
- [ ] Paid/unpaid data-use terms reviewed for the deployment.
- [ ] `GEMINI_API_KEY` left blank when Gemini is not appropriate.

## Local safety stack

- [ ] `scripts\install.ps1` succeeds.
- [ ] `scripts\models.ps1 fastmt` succeeds.
- [ ] `scripts\models.ps1 fastmt-test` succeeds.
- [ ] Qwen Q4_K_M prepared with `scripts\models.ps1 qwen`.
- [ ] `scripts\models.ps1 qwen-test` succeeds or Qwen is intentionally disabled.
- [ ] Optional M2M100/Argos deep fallbacks prepared if desired.

## Adaptive pipeline

- [ ] `scripts\models.ps1 cloud-test` reports expected providers.
- [ ] `scripts\models.ps1 realtime-test` completes without missing targets.
- [ ] Run `scripts\models.ps1 performance-test --samples 20` with the live bot stopped; save cold observations, warm p50/p95 and target coverage for 1/3/8 targets. Record actual Discord delivery latency separately.
- [ ] Run `scripts\models.ps1 quality-test` and have bilingual reviewers compare fast/refined results against the supplied meaning notes (slang, mixed languages, negation and token fidelity). Record failures and missing destinations, not just successes.
- [ ] `FIRST_VISIBLE_SOFT_DEADLINE_SECONDS` is bounded (default 0.75).
- [ ] `FIRST_VISIBLE_HARD_DEADLINE_SECONDS` is bounded (default 4.0).
- [ ] Fast local hedge is warm at startup.
- [ ] Qwen uses 2 threads / below-normal priority on the 4-vCPU profile.

## Regression

- [ ] `scripts\self-check.ps1` passes all tests.
- [ ] `python -m compileall`/self-check reports no syntax errors.

## Live Discord acceptance

- [ ] Normal message appears in all linked rooms quickly.
- [ ] Slang/context message appears quickly and can improve in place.
- [ ] Arbitrary-language input works in every channel.
- [ ] Unresolved destinations receive no foreign-language placeholder; valid results are delivered once, then refined in place.
- [ ] No late FastMT result downgrades a quality result.
- [ ] URLs/mentions/code/custom emoji survive translation.
- [ ] External static and animated Nitro emoji render.
- [ ] Unicode/custom reaction add/remove syncs both directions.
- [ ] Image/GIF/file/URL/sticker bridging works.
- [ ] Edits/deletes/reply links work.
- [ ] `/health` shows expected provider/local state.
- [ ] `/performance` shows first-visible p50/p95 after 20–50 messages.

## Cold-start acceptance

- [ ] Restart the server/bot from cold.
- [ ] Send a message while local FastMT/Qwen are warming.
- [ ] With cloud configured, cloud first-pass keeps the room responsive.
- [ ] With cloud disabled/unavailable, unresolved destinations wait for valid translations; verify autonomous bounded retry without reposting the human original.
- [ ] Later messages automatically use recovered/warmed engines.

## Service

- [ ] Manual run validated before registering startup.
- [ ] `scripts\register-startup-task.ps1` run as Administrator if desired.
- [ ] Scheduled task runs under Network Service and logs are writable.
- [ ] Verify actual Windows ACLs (including inherited access) on .env, backups, data and logs; confirm unrelated local users cannot read them. Managed model processes must not inherit known app credentials or produce raw prompt/response logs.
- [ ] Restart behavior tested.

## Guided setup and optional language access (M4)

- [ ] Existing rooms and personal language preferences survive an upgrade without running setup.
- [ ] With only core bot grants, link existing English, Korean, Chinese and Spanish channels using /setup; preview, cancel and confirm; verify no existing overwrites changed.
- [ ] With optional Manage Channels, create one language channel; repeat setup and confirm no duplicate channel.
- [ ] With optional Manage Roles, authorize a dedicated zero-permission language role using self_service:true; ordinary members can show/hide only their own authorized channel from the public primary.
- [ ] Verify private primary, age restriction, privileged role, unrelated role overwrite, missing hierarchy and screening rejection.
- [ ] Revoke role access, unlink or change destination language; stale selections must fail without changing any role. Existing memberships remain unchanged by revocation.
- [ ] Concurrent member access and administrative room mutations serialize within one bot process.
- [ ] Verify native Discord command registration, autocomplete, permission failures and private responses in a test guild.
