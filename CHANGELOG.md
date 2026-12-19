# Unreleased — unified conversation and deployment candidate

- Unified bidirectional language rooms, strict translated-only destinations and native webhook presentation.
- Linked-message lifecycle, bounded recovery, guided setup and optional language-role access.
- Developer administration, privacy-focused diagnostics and SQLite migration safeguards.
- FastMT partial-batch recovery, optional provider fallback, bounded native concurrency, synthetic multilingual quality and latency benchmarks.
- Commit-addressed source ZIP with SHA-256 verification, side-by-side upgrade runbook, verified SQLite snapshots, and Windows startup safeguards.
- Not released: actual Windows VPS install/upgrade/rollback, Discord acceptance, bilingual evaluation and measured target-hardware performance remain required. No new model downgrade or Administrator permission.

## 1.8.1 — Native conversation presentation

- Restored ordinary webhook message bodies and the original sender’s displayed name/avatar in linked channels; ordinary translations no longer appear inside an app-generated embed or include a separate Profile link.
- Returned Discord’s default link/GIF/media preview handling for plain message URLs. Successfully re-uploaded attachments continue appearing as attachments; failed/slow image and video uploads use bare CDN URLs when possible to allow native previews.
- Replies alone show a compact linked author and quoted parent excerpt above the translated message text, without a chat-bubble/embed for the translation body. The preview updates in place when a destination-channel parent becomes available.
- Progressive quality edits update the plain webhook content in place without replacing native previews with translation embeds. Manual Translate and reply previews can still read legacy v1.7.3/v1.8.0 embed-only copies.
- Kept the v1.8.0 developer panel, server access controls, room settings, database schema and existing `.env` unchanged. Historic messages are not retroactively rewritten.
- Discord webhook usernames cannot link directly to a human author’s account. This release prioritizes native-looking display over a separate author-profile link.

## 1.8.0 — Developer server administration

- Added a developer-only, ephemeral `/developer` panel with server selection, pagination, connected-server overview, per-server room and usage totals, and local audit history.
- Developer controls: suspend/resume translation, remove the bot from a server, ban and immediately leave a server, and lift persistent bans (including servers not currently joined).
- Added independently enforced server access controls for incoming room traffic and application commands, with checks before mirrored output. Guild administrators cannot override a developer suspension.
- Bans persist across restarts and automatically reject attempts to rejoin. Developer actions are recorded in SQLite without message content.
- Existing `.env`, room configuration, usage history and stored webhook records are retained. New SQLite tables are created automatically on startup.

# Changelog

## 1.7.3 - 2026-09-19

- Replaced the separate English `Profile` link with a clickable original-author name and avatar in each translated message embed. The webhook header identifies ToffeeTranslate rather than presenting a webhook identity as the original user; Discord does not allow a webhook username to link to a separate user's profile.
- Moved the reply author, linked destination-message reference and excerpt **above** the translated body in the same embed, instead of placing the preview below the message.
- Kept delayed parent-preview reconciliation and background translation refinement in place. Right-click Translate can read new embedded translated copies.
- Room translations are now displayed in Discord embeds rather than ordinary message content. Discord's automatic previews/search for plain message text may differ; validate actual behavior on the target server.
- Existing earlier posts are not retroactively reformatted. No database migration, new dependency or `.env` update required.


## 1.7.2 - 2026-09-19

- Translated copies now include a direct **Profile** link for the original Discord user ID; the webhook author is not presented as the real account. Discord does not permit webhook author clicks to open the human author's profile.
- Replies now include a compact message-preview embed with the referenced author and text. The preview links to the matching destination-channel message when available, or to the original message when that mapping has not arrived yet.
- A short asynchronous refresh updates reply previews after the parent translation is posted or refined, without posting an extra message or delaying normal translation refinement.
- The profile link survives background translation edits, media-only messages and both room-delivery paths. No SQLite migration, additional dependency or `.env` change is required.
- Preview embeds are a webhook-compatible approximation of Discord replies; the Execute Webhook API does not support native reply references.

## 1.7.1 - 2026-09-19

- Automatic multilingual rooms now send and refine copies only in other linked channels, regardless of language detection. Original source-channel messages are never accompanied by an automatic same-channel translation.
- Added a source-channel exclusion at the delivery and refinement boundaries, including the legacy internal delivery helper.
- Manual Translate commands and flag-reaction requests are unchanged. No `.env` changes or SQLite migration are required.
- Existing historical same-channel companion posts are not retroactively deleted by this update.

## 1.7.0 - 2026-08-08

- Rebuilt the room pipeline as an **Adaptive Real-Time Translation** architecture: no quality model may block first-visible Discord output.
- Added Google Cloud Translation NMT as the optional primary low-latency cloud fast path with persistent connection pooling, per-target requests, bounded concurrency, startup warm-up and circuit breaking.
- Changed local CTranslate2 FastMT from sequential fallback to a **150 ms hedged safety race** so local work starts before a cloud provider times out.
- Added a 750 ms first-visible soft deadline. Ready translations are posted; unresolved destinations receive a linked `Translating…` original-language copy that is edited in place as translation completes.
- Added a 4-second hard fast-stage deadline and original-language safety mirror so provider/model failure cannot create an unbounded chat backlog.
- Added Google **Translation LLM** (`general/translation-llm`) as an optional translation-specialized high-quality tier using the same Cloud Translation Basic/v2 API key plus project ID.
- Added optional Gemini 3.5 Flash-Lite contextual/slang quality translation using the Interactions API, structured JSON slots, `thinking_level=minimal`, and `store=false`. Gemini is not required and is documented as subject to its current age/data terms.
- Added adaptive quality routing: translation-specialized TLLM for straightforward messages, contextual Gemini when explicitly configured/eligible for slang-heavy messages, then local Qwen semantic relay for unresolved targets.
- Qwen3.5-2B **Q4_K_M remains unchanged** as the local contextual quality fallback, but its work waits for live FastMT CPU activity to drain and never gates first-visible output.
- Added cloud provider connection warm-up before local model warm-up; FastMT continues to warm before Qwen so cold startup does not make the two local models compete for all four CPU cores.
- Added per-provider circuit breakers. Rate-limit/server/auth failures can temporarily bypass a provider; one unsupported language/request-specific 4xx does not disable the provider for every target.
- Added strict protected-token integrity validation. Provider output that loses a Discord URL, mention, timestamp, code segment or custom-emoji placeholder is rejected and another engine/fallback can win.
- Media and emoji preparation overlap translation; first-visible text uses CDN attachment links if binary prefetch is not already complete.
- Added `scripts\setup-wizard.ps1`, `scripts\first-run.ps1`, `models.ps1 cloud-test`, and `models.ps1 realtime-test` for guided deployment and real-VPS acceptance testing.
- Added `/health` provider visibility and expanded `/performance` metrics for Google NMT, FastMT, Translation LLM, Gemini, Qwen semantic refinement and first-visible/final-quality latency.
- Added complete `SETUP_GUIDE.md`, `ARCHITECTURE.md`, and `CLOUD_PRIVACY_AND_TERMS.md`.
- SQLite remains the only persistent bot database; message bodies/context remain non-persistent.
- No SQLite migration is required.

## 1.6.0 - 2026-08-08

- Rebuilt translation rooms around **Progressive Hybrid Translation**: first-visible output no longer waits for Qwen.
- Added CTranslate2 4.8.1 as the optimized CPU translation runtime and pinned the Windows/Python dependency for reproducible installs.
- Added a one-time `facebook/m2m100_418M` -> CTranslate2 **INT8** conversion stored under `data\fastmt`.
- The instant room path uses greedy `beam_size=1` and one CTranslate2 `translate_batch` fan-out for all destination languages.
- Added `models.ps1 fastmt` for explicit model preparation and `models.ps1 fastmt-test` for an 8-language real-VPS latency benchmark.
- Qwen3.5-2B Q4_K_M remains installed and unchanged, but is now a background **same-language semantic/slang relay** instead of generating every room destination.
- Difficult chat is first translated immediately, then Qwen resolves slang/context once, FastMT re-fans the clarified meaning, and existing webhook messages are silently edited in place.
- Added message version guards so a late background refinement can never overwrite a newer source-message edit.
- Added an idle-aware refinement gate: sustained room traffic wins CPU priority and background Qwen refinement can skip instead of creating a backlog.
- Tuned the 4-vCPU profile to Qwen 2 threads/2 BLAS threads with Windows high-priority mode disabled and below-normal Windows process priority, reserving CPU headroom for the 4-thread CTranslate2 instant path.
- Added RAM-only `/performance` telemetry with median/P95 timings for first-visible output, FastMT, Qwen semantic relay and final quality edits.
- Live first-visible translation never downloads/converts a model and never cold-loads the legacy PyTorch M2M100 model.
- FastMT itself is now warm-only on the live room path: if its startup warm-up is still running, the message takes an immediate bounded fallback instead of waiting up to the model-load timeout.
- FastMT warm-up starts before Discord command sync and before Qwen warm-up so the first-visible engine gets startup CPU priority.
- Added `models.ps1 pipeline-test` to benchmark both first-visible eight-language latency and the background Qwen semantic/refined pass on the real VPS.
- Attachment prefetch is bounded to 1.5 seconds by default; slow Discord CDN reads fall back to attachment URLs instead of delaying translated text.
- Existing custom/Nitro emoji, reaction bridging, media, webhooks, replies, edits/deletes and SQLite-only persistence remain intact.
- No SQLite migration is required.

## 1.5.2 - 2026-08-08

- Fixed large multilingual Qwen fan-outs timing out or discarding all successful translations when one target was omitted.
- Fan-out prompts now use stable synthetic slot keys (`t0`, `t1`, ...) instead of internal language codes, preventing Brazilian Portuguese (`pb`) from being normalized by the model into an unexpected key.
- Fan-outs larger than four destinations are processed in bounded batches; successful batches are preserved and only unresolved targets fall back.
- Added source-length-aware Qwen output budgets so short Discord messages cannot reserve 1,536 generation tokens merely because many language channels are linked.
- Reduced the tuned Qwen request timeout to 60 seconds, added a 10-second queue timeout, and added a 15-second cooldown after timeout/reset so busy local inference cannot build an unbounded Discord backlog.
- Room fan-out fallbacks now prefer already-installed Argos paths before loading M2M100; M2M100 remains available when an Argos path is not already installed.
- Logging now uses `QueueHandler`/`QueueListener`, moving console and rotating-file I/O off Discord's asyncio event-loop thread to protect gateway heartbeats on Windows.
- Qwen timeout/connection failures invalidate the keep-alive session before fallback, improving recovery after WinError 10054/reset conditions.
- Q4_K_M remains unchanged. No SQLite migration is required.

## 1.5.1 - 2026-08-08

- Added bidirectional translation-room reaction synchronization for reaction adds and removes.
- Reactions made on the original human message or any translated webhook copy are reconciled across the linked room message set.
- External/Nitro custom reaction emoji are normalized through the existing application-owned emoji bridge, including animated emoji.
- Added reaction identity mapping so a source external emoji and its `tt<source_id>` application clone are treated as the same reaction across channels.
- Reaction sync mirrors presence without impersonating users or inflating local reaction counts; local human reactions replace the bot duplicate in that channel.
- Added `ENABLE_ROOM_REACTION_BRIDGE=true` and required `Add Reactions` permission checks for room channels.
- Fast reactions made before a slower Qwen fan-out finishes wait briefly for message-link creation so they are not silently lost.
- No SQLite migration is required.

## 1.5.0 - 2026-08-08

- Kept Qwen3.5-2B **Q4_K_M** as the primary model.
- Added multilingual Qwen fan-out: one inference can translate a room message to all required target languages.
- Added per-target cache reuse/deduplication before fan-out.
- Added concurrent destination webhook delivery.
- Attachments are prefetched once and reused across room destinations; media preparation overlaps Qwen inference.
- Added persistent loopback HTTP connection reuse and short readiness caching for the Qwen runtime.
- Tuned CPU defaults for the target 4-vCPU/16-GB VPS: 2048 context, one context message, 256 output tokens per target, 4 BLAS threads, batch 512, SmartCache 4, high-priority mode, greedy translation.
- Added `scripts\optimize-vps.ps1` to safely update an existing `.env` to the new performance profile without changing the Discord token or Q4 model selection.
- Added application-owned custom emoji mirroring. External/Nitro custom emoji are cloned once and reused so translated messages render the emoji instead of raw `<:name:id>` text.
- Added emoji prewarming concurrent with model inference.
- No SQLite migration is required.

## 1.4.2

- Fixed Windows Qwen/KoboldCpp startup when the GGUF path is configured relatively. The launcher now passes absolute runtime and model paths before changing the KoboldCpp working directory.
- Added regression coverage for the absolute-path launch contract.


## 1.4.1

- Fixed `models.ps1 qwen-test` on fresh installs: it now checks for the configured Qwen GGUF and automatically downloads it before launching KoboldCpp.
- Added explicit model-size validation and clearer diagnostics when the GGUF is missing or incomplete.
- No SQLite migration or configuration change is required from v1.4.0.

## 1.4.0

- Rebuilt the primary translation path around local **Qwen3.5-2B Q4_K_M GGUF** for more natural conversational/slang translation.
- Windows now defaults to **KoboldCpp no-CUDA** as the managed Qwen runtime; `QWEN_RUNTIME=auto` prefers it on Windows and retains llama.cpp as an optional alternate.
- Avoids depending on native Windows llama-server for the default CJK path while the upstream Windows/MSVC malformed UTF-8 issue remains open; corrupt Qwen output is still detected and falls through safely.
- Translation engine order is now Qwen3.5 -> M2M100 -> Argos. Every layer is local; failures automatically fall through instead of taking the room offline.
- Added a RAM-only recent-room context window so Qwen can disambiguate slang from the last few human messages. Context is never stored in SQLite.
- Added prompt-injection-resistant translation instructions: user text is treated as untrusted content and Qwen is told to output only the translation while preserving slang, profanity, humor, emojis, formatting, URLs and Discord placeholders.
- Added `scripts\koboldcpp.ps1` to install/status/remove the latest official Windows no-CUDA KoboldCpp runtime.
- Kept `scripts\llama.ps1` for administrators who deliberately want the alternate llama.cpp runtime.
- Added `scripts\models.ps1 qwen`, `qwen-test`, and `status`. The smoke test intentionally exercises English -> Korean slang and validates the selected runtime's Unicode/API path.
- Added selected Qwen runtime visibility to Discord `/health`.
- Added CPU-safe serialized Qwen inference and bounded queue waiting for the 4-vCPU / 16-GB VPS profile.
- Kept M2M100 and Argos as automatic offline fallbacks.
- Expanded Qwen regression coverage for prompt/context behavior, engine priority, RAM-only context, KoboldCpp and llama.cpp installers, portable OpenAI payloads, and corrupt-Unicode fallback handling.

## 1.3.3

- Translation rooms now resolve the **actual source language per message** instead of blindly treating every post as the channel's display language.
- The primary/General channel remains English display + ambiguity fallback, but users may type any supported language there.
- Linked language channels are also multilingual inputs: a user may type Japanese in the Korean channel, for example, and each room view is still normalized to its configured display language.
- Hybrid source resolution order: low-information chat guard → strict Lingua detection → distinctive Unicode-script fallback → conservative Lingua confidence guess → channel-language fallback.
- Short ambiguous Latin chat such as `hahahaha`, `lol`, names, and typo-heavy slang falls back to the channel language instead of becoming a detection error.
- Distinctive short scripts such as Korean Hangul/Jamo, Japanese kana, Greek, Thai, Armenian, and several South/Southeast Asian scripts can be recognized even when statistical detection is inconclusive.
- If a user writes a language different from the source channel's display language, the bot adds a same-channel translated companion for local readers while preserving the human's untouched original message.
- Same-channel companions do not duplicate the original image/file/sticker; media is still fully re-uploaded to every *other* linked room channel.
- Added Lingua probability inspection for conservative fallback decisions; normal `/translate`, Apps → Translate, flag translation, and legacy passive behavior remain unchanged.
- No SQLite migration is required.

## 1.3.2

- Translation rooms now use each source channel's configured room language instead of auto-detecting every message.
- Fixes short/slang/ambiguous chat such as `hahahaha`, `lol`, `bruh`, names, and typo-heavy one-liners failing with `I couldn't confidently detect the source language.`
- English primary channels are translated as English; Korean room channels are translated as Korean; every other linked room uses its configured language as the source hint.
- Automatic language detection remains unchanged for `/translate`, Apps → Translate, flag reactions, and legacy passive rules where the source really is unknown.
- Improved translation-room failure logs to include both source and destination language codes.
- Permission failures now log the destination channel name and any currently missing Discord permissions.
- No SQLite migration is required.

## 1.3.1

- Fixed in-place upgrades from v1.2.x leaving the obsolete `tests/test_channel_mirror.py` regression test behind.
- `scripts/self-check.ps1` now removes known legacy test/cache artifacts before unittest discovery.
- `scripts/install.ps1` now cleans the obsolete Supabase SQL schema and stale Python/test caches from pre-1.3 installations.
- Added an upgrade-hygiene regression test so removed one-way mirror tests cannot break future self-checks.
- No runtime translation-room behavior or SQLite schema changes.

## 1.3.0

- Removed Supabase entirely; SQLite is now the only persistent state store.
- Replaced one-way channel mirrors with bidirectional/multilingual **translation rooms**.
- The first room channel is always the English primary; each linked channel has its own target language.
- Messages from any room channel fan out to every other room channel, translated for each destination.
- Added bot-owned per-channel webhooks so translated copies preserve the original sender display name/avatar.
- Re-upload images, GIF files, and attachments to each linked room; preserve normal GIF/web URLs for native preview regeneration.
- If Discord rejects an attachment re-upload, retry the mirrored post with the original attachment URL so media-only messages are not dropped.
- Preserve stickers as links and replies as destination-aware `↪ Reply` jump links.
- Added webhook/message-link SQLite tables and reverse message lookup for loop prevention and reply mapping.
- Source edits rebuild translated room copies; source deletes remove known translated copies.
- Added automatic migration from v1.2.x `channel_mirrors` SQLite data into English-primary translation rooms.
- Added `/mirror language`, `/mirror remove`, and `/mirror delete-room`; updated `/mirror add` to join bidirectional rooms.
- Translation-room setup now validates Manage Webhooks and Attach Files in addition to normal message permissions.
- Expanded regression suite to 21 tests.

## 1.2.1

- Replaced free-text target-language entry in the right-click channel-mirror setup with Discord dropdowns.
- Shows 24 common target languages immediately plus **More languages…** for the complete supported set.
- Added alphabetized follow-up language pages so all supported languages remain selectable despite Discord's 25-option select-menu limit.
- Right-click mirror setup now defaults source language to automatic detection; `/mirror add` retains the advanced fixed-source override.
- Added regression tests proving every supported language is reachable and no dropdown exceeds Discord limits.


## 1.2.0 - 2026-08-08

- Added translated **channel mirrors**: one source channel can feed one or more destination channels, each with its own target language.
- Added admin message context action **Apps → Auto-Translate Channel**. Because Discord exposes app context menus for messages/users rather than channels, admins invoke it on any message in the desired source channel.
- Context setup opens a target/source language modal, then a native Discord channel picker for the destination.
- Added `/mirror add`, `/mirror remove`, and `/mirror list` for direct administration and any supported language.
- Mirrored posts preserve the source author display name/avatar, source-message jump link, attachment links, image previews, stickers, and reply relationships when a mirrored parent exists.
- Source message edits refresh translated mirror copies; source deletions and bulk deletions remove known mirror copies.
- Added hard loop prevention: the bot never re-mirrors its own translated output.
- Added `channel_mirrors` to Supabase and SQLite. Mirror message linkage stores Discord IDs locally only; message text is still never persisted.
- Added migration-safe Supabase startup behavior when the new table has not yet been created.
- Added mirror permission checks and regression coverage.

## 1.1.4 - 2026-08-08

- Changed flag-reaction translation delivery from DM to an in-channel reply on the original message.
- Flag translations are now visible in the conversation to everyone who can view the channel.
- Public flag translations are de-duplicated per message + target language so multiple users adding the same flag do not create duplicate translation replies.
- Apps → Translate remains private/ephemeral to the invoking user; Discord reaction events cannot produce ephemeral responses.

## 1.1.3 - 2026-08-08

- Fixed message context-menu availability when `DEV_GUILD_ID` is set: application commands are now always synced globally, then additionally synced to the development guild for immediate testing.
- Renamed the message context command to **Translate**, yielding **right-click → Apps → Translate** in Discord.
- Startup logging now prints every synced command and its Discord command type so message-command registration is directly visible in the console.

## 1.1.2 - 2026-08-08

- Fixed startup failure `NoEntryPointError` for `translator_bot.cogs.listeners`.
- Added the required async `setup(bot)` extension entry point to `listeners.py`.
- Added a regression test that verifies every extension loaded by the bot defines exactly one async `setup(bot)` entry point.
- Corrected the package runtime `__version__` to match the release version.

## 1.1.1 - 2026-08-08

- Fixed Windows SQLite handle cleanup in `LocalStore`.
- `LocalStore._connect()` now closes every SQLite connection deterministically after commit/rollback.
- Fixes `PermissionError: [WinError 32]` during `tests.test_local_store` temporary-directory cleanup on Windows Server.
- Prevents the same connection-handle leak during normal long-running bot operation.

## 1.1.0 - 2026-08-07

- Changed the new-user default language from fixed English to `discord`.
- **Apps → Translate message** now resolves its target from the invoking user's Discord interaction locale by default.
- `/translate` with no target now uses the same personal/Discord-locale behavior.
- Added `/language reset` and an explicit **Use my Discord client language** choice; fixed user overrides still take precedence.
- Added mappings for the complete current Discord client-locale set, including regional variants.
- Added a lazy local M2M100 418M fallback for broad 100-language model coverage when Argos has no usable route.
- Added code mapping between Argos regional codes (`nb`, `pb`, `zt`) and M2M100 equivalents (`no`, `pt`, `zh`).
- Added `scripts\models.ps1 m2m` support to pre-download/load the fallback before production traffic.
- Added CPU-only PyTorch, Transformers, and SentencePiece dependencies and installer checks.
- Added M2M100 health visibility and deployment tests.

## 1.0.1

- Added bounded backpressure for passive/reaction translation jobs to prevent unbounded task growth during message bursts.
- Language detection now ignores protected Discord/code/URL tokens.
- Flag-reaction translation now honors the message author's passive-translation opt-out and configured length limits.
- Clarified that `BOOTSTRAP_LANGUAGES` is installed by the model bootstrap script, not automatically at process startup.
- Normalized Norwegian to Argos' current `nb` model code and added Tagalog to language selection.
- Added model index/download/install timeouts and made the guild default target a real `/translate` fallback.
- Added `/guildconfig show`.

## 1.0.0 - 2026-08-07

- Initial complete Windows Server 2016 self-hosted release.
- Discord slash commands and message context translation.
- Passive channel rules and flag-reaction DM translation.
- Argos offline translation with automatic model-path installation.
- Lingua offline language detection.
- Supabase configuration mirror with local SQLite fallback.
- Aggregate usage stats without persistent message content.
- Windows PowerShell deployment and Task Scheduler scripts.
