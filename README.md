# ToffeeTranslate v1.8.1 — Adaptive Real-Time Translation Rooms

ToffeeTranslate turns language-specific Discord channels into one shared conversation. People can type in any language, keep their own display name/avatar, images, files, GIFs, custom/Nitro emoji and reactions, while the bot continuously keeps every linked channel readable in its configured display language.

v1.7 is a full latency/reliability redesign. The critical rule is:

> **A slow quality model is never allowed to make a Discord room wait.**

The recommended deployment uses Google Cloud Translation NMT for the fastest first-pass translation, Google Translation LLM for a higher-quality background result, a warm local CTranslate2/M2M100 INT8 engine as an always-available hedge, and Qwen3.5-2B Q4_K_M as the local contextual/slang fallback. Gemini 3.5 Flash-Lite is an optional contextual quality provider for deployments that satisfy its current API terms.

## Architecture at a glance

```text
Human Discord message
        |
        +--> protect mentions / URLs / code / custom emoji
        |
        +--> resolve actual source language per message
        |
        +------------------- FIRST-VISIBLE RACE -------------------+
        |                                                          |
        |   Google Cloud NMT (per target, persistent connections)  |
        |                   |                                      |
        |       150 ms hedge|                                      |
        |                   v                                      |
        |   warm CTranslate2 + M2M100 INT8 (one local batch)       |
        |                                                          |
        +-------------------- first valid result -------------------+
                                |
                         webhook copies appear
                                |
            unresolved channel at soft deadline?
                         /                 \
                       no                  yes
                       |                    |
                       |           defer unresolved destination
                       |                    |
                       +--------- edit in place when ready
                                |
                     BACKGROUND QUALITY TIER
                                |
                +---------------+----------------+
                |                                |
       straightforward text             slang/context-heavy
                |                                |
       Google Translation LLM      optional Gemini 3.5 Flash-Lite
                |                                |
                +---------------+----------------+
                                |
                    unresolved / cloud unavailable
                                |
                     local Qwen semantic rewrite
                                |
                     CTranslate2 multilingual fan-out
                                |
                       edit same webhook messages
```

No quality result can be overwritten by a later lower-quality result. No live message can trigger a model download or conversion.

## Why this is faster and more reliable

- **Google NMT is the primary fast path when configured.** Google currently describes NMT as its fastest translation model and recommends it for real-time/latency-critical workloads.
- **Local FastMT hedges after ~150 ms.** We do not wait for a cloud timeout before starting local work.
- **Targets complete independently.** One slow Arabic/Chinese/etc. request cannot hold Korean/Spanish/etc. hostage.
- **Soft first-visible deadline is 750 ms by default.** Valid translations are posted; unresolved destinations wait for a valid result or autonomous retry. No foreign-language fallback is posted.
- **Hard fast deadline is 4 seconds.** A provider cannot create an unbounded queue.
- **Circuit breakers bypass unhealthy providers.** Rate limits/outages do not repeatedly stall new messages. In auto mode, a rejected Google result can try configured DeepL for that destination within the existing hard deadline.
- **Persistent HTTP sessions reuse TLS/DNS connections.** Cloud warm-up happens at startup.
- **FastMT is warm-only during live traffic.** Cold loading/conversion is owned by startup/setup, never by the Discord gateway task.
- **Qwen is background-only for rooms.** It runs with fewer CPU threads and waits for the live local translation path to be idle.
- **Protected Discord tokens are validated.** If a provider loses a URL, mention, timestamp, code block or custom-emoji placeholder, that result is rejected and another engine wins.
- **Logging is off the Discord event loop.** Queue-based logging protects gateway heartbeats.

## Recommended production profile

For a general-audience Discord server:

```text
Fast:       Google Cloud Translation NMT
Quality:    Google Translation LLM
Safety:     CTranslate2/M2M100 INT8
Context:    local Qwen3.5-2B Q4_K_M
Deep fallbacks: resident M2M100 / installed Argos
```

Gemini 3.5 Flash-Lite is optional. Current Gemini Developer API terms prohibit API clients directed toward or likely to be accessed by people under 18. Do not enable it for a general-audience Discord deployment unless your use is eligible under the current terms. See `CLOUD_PRIVACY_AND_TERMS.md`.

## Quick setup

For a clean Windows Server install, open PowerShell in the extracted project directory:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\first-run.ps1
```

That script runs the installer, interactive `.env` wizard, FastMT preparation, optional Qwen preparation, cloud checks, the real-time benchmark, and the regression self-check.

For the full manual procedure, including Discord Developer Portal, Google Cloud, Gemini and startup-task instructions, read:

**`SETUP_GUIDE.md`**

## Core Discord features retained

- Right-click message → **Apps → Translate**; target follows the invoking user's Discord client locale unless overridden.
- `/language reset` restores automatic Discord-locale targeting.
- Flag reactions produce public in-channel translations.
- Right-click a message → **Apps → Auto-Translate Channel** to build multilingual rooms with language/channel selectors.
- Any linked channel accepts any source language; channel language is a display/fallback language, not an input restriction.
- Original posts remain untouched in their source channel, regardless of the detected language; automatic translations appear only in other linked channels.
- Translated copies use ordinary webhook messages displaying the **original sender’s name and avatar**, with translated text in the normal message body. No identity embed or extra Profile link is added. Discord still opens the webhook identity if someone clicks the displayed username; webhooks cannot link that click to a different user’s profile.
- Images, uploaded GIFs, files, stickers and URLs bridge across rooms. Ordinary URLs use Discord’s native link previews; when image/video upload falls back to a CDN link, the bare media URL permits a native preview where Discord supports it.
- Only replies get a compact linked author and quoted excerpt **above** their translated text, inside the normal message body. The linked destination-channel parent is used when available; previews recover as the parent copy becomes available. Webhook messages cannot create Discord-native reply references.
- External/Nitro custom emoji are cloned into application-owned emoji so translated webhook copies render them graphically.
- Unicode/custom reaction add/remove events synchronize bidirectionally across linked copies.
- Message text is **not persisted**. SQLite stores configuration, webhook/message mappings and aggregate state only; recent context is RAM-only.

## Translation modes

### Hybrid Boost — recommended

```dotenv
ENABLE_CLOUD_BOOST=true
FAST_CLOUD_PROVIDER=auto
QUALITY_CLOUD_PROVIDER=adaptive
```

With a Google Translation key/project configured, NMT handles the fast path and Translation LLM handles general quality refinement. Gemini is only used if you explicitly configure a Gemini key and the message is contextual/slang-heavy.

### Local Only

```dotenv
ENABLE_CLOUD_BOOST=false
FAST_CLOUD_PROVIDER=local
QUALITY_CLOUD_PROVIDER=local
```

No Discord message text is sent to cloud translation providers. CTranslate2 is first-visible; Qwen provides local semantic/context refinement.

### Cloud Fast + Local Quality

```dotenv
ENABLE_CLOUD_BOOST=true
FAST_CLOUD_PROVIDER=google
QUALITY_CLOUD_PROVIDER=local
```

Google NMT gives low-latency first output; local Qwen handles contextual quality without sending context to a generative cloud model.

## Local model/runtime stack

- **Fast local safety:** `facebook/m2m100_418M` converted once to CTranslate2 INT8, greedy beam size 1.
- **Contextual local quality:** Qwen3.5-2B **Q4_K_M** GGUF through KoboldCpp no-CUDA on Windows.
- **Legacy broad fallback:** PyTorch M2M100 418M.
- **Installed direct fallback:** Argos Translate.

Prepare local engines explicitly:

```powershell
.\scripts\models.ps1 fastmt
.\scripts\models.ps1 qwen
```

Optional deeper fallbacks:

```powershell
.\scripts\models.ps1 m2m
.\scripts\models.ps1 bootstrap
```

## Diagnostics

Before production:

```powershell
.\scripts\models.ps1 cloud-test
.\scripts\models.ps1 realtime-test
.\scripts\self-check.ps1
```

Inside Discord, service developers (application owner or `OWNER_IDS`) can run:

```text
/health
/performance
/models list
```

These commands expose global engine/provider diagnostics and are not available to customer server administrators. `/stats` remains a per-server usage view for users with Manage Server.

`realtime-test` checks the provider race and fails if a target remains untranslated. Run `scripts\\models.ps1 performance-test --samples 20` for cold observations and warm p50/p95, coverage and quality completion across 1/3/8 destinations. Warm samples cycle through synthetic English, Korean, Chinese, Spanish and mixed-language chat. Run `scripts\\models.ps1 quality-test` to print first-pass and refined translations alongside intended meaning for bilingual review. Neither command measures Discord delivery or automatically rates linguistic quality. Soft-deadline coverage is conservative when a polling interval crosses the deadline. Cold misses are reported separately from warmed incomplete trials. Cloud providers may incur charges. Stop the live bot first to avoid CPU contention.

## Cold-start policy

On boot:

1. Discord starts connecting and cloud HTTP pools begin warming.
2. CTranslate2 FastMT loads with priority.
3. Qwen waits until FastMT warm-up finishes before loading.
4. If a message arrives before FastMT is warm, cloud can translate it.
5. If both cloud and FastMT are unavailable during the cold window, unresolved destinations are deferred for bounded automatic recovery; the human original stays untouched.
6. Once engines recover, later messages automatically use them again; circuit breakers close after cooldown.

See `ARCHITECTURE.md` for the full state/failure model.

## Persistence and privacy

SQLite only:

```text
data\translator_bot.sqlite3
```

Persisted:

- guild/channel/user configuration
- translation-room membership
- webhook credentials required for the bridge
- message-ID mappings for edit/delete/reply/reaction sync
- aggregate operational state

Not persisted:

- message bodies
- conversation history used for translation context
- cloud prompts/responses

Application logging removes configured credentials, webhook URL tokens, raw exception messages and provider error bodies before queueing records. Diagnostic locations, error types and HTTP codes remain available. Managed Qwen child stdout/stderr is discarded to avoid persisting prompts or outputs; known Discord/cloud credentials are excluded from its environment. Historical logs and externally managed runtimes remain separate; restrict access to them and never upload them without review. `.env` and generated `.env.*` backups are secret and ignored by Git; only `.env.example` is tracked. Keep backups and SQLite in a service-private location. The bot cannot control provider-side processing. Read `CLOUD_PRIVACY_AND_TERMS.md` before enabling any cloud provider.

## Permissions

See [the permission ledger](PERMISSIONS.md) for required grants and upgrade changes.

The bot should have these permissions in every translation-room channel:

- View Channel
- Send Messages
- Read Message History
- Add Reactions
- Embed Links
- Attach Files
- Manage Webhooks
- Manage Messages (delete the original when any linked translation is removed)

Enable **Message Content Intent** in the Discord Developer Portal.

## Startup service

After validating a manual run, open **Administrator PowerShell**:

```powershell
.\scripts\register-startup-task.ps1
```

This registers a Windows startup task under **Network Service**, not SYSTEM. Remove it with:

```powershell
.\scripts\unregister-startup-task.ps1
```

## Documentation

- `SETUP_GUIDE.md` — exact installation/configuration procedure
- `ARCHITECTURE.md` — real-time pipeline, cold starts, failure convergence
- `CLOUD_PRIVACY_AND_TERMS.md` — cloud/BYOK privacy and current Gemini caveats
- `DEPLOYMENT_CHECKLIST.md` — production acceptance checklist
- `CHANGELOG.md` — release history

## Project status

v1.8.1 is designed for Windows Server 2016+, Python 3.12 x64, SQLite-only persistence, and a 4-vCPU / 16-GB CPU-only local safety tier. Cloud acceleration is optional and BYOK.

### Developer control panel

Run `/developer` from an account listed in `OWNER_IDS` (your Discord account ID) or the Discord application owner account. The response is ephemeral and contains a paginated server selector, per-server usage and room counts, action audit, pause/resume, ban/unban and remove-bot controls. Use `/developer guild_id:<server ID>` to manage a server that is no longer connected (for example, to unban it).

**Remove bot** leaves a server but permits reinviting; **Ban** saves a durable block and leaves the server, and any future join is automatically rejected. **Pause** disables translation/service in the server without leaving it. Removing or banning does not erase saved channel configuration, message links or prior usage data. The bot can only leave servers where its bot account is installed; it cannot remove a separate user-installed Discord application integration.

The panel is a private Discord interaction, not a separately hosted website. Stale controls require a refresh, even if the server status changed and then returned to its previous value; an interrupted status write finishes before releasing the server lock; removal audit entries distinguish attempts from confirmed or unconfirmed Discord results. A confirmed ban remains durable even if leaving Discord fails; automatic retry continues. You do not need a new database or environment variable: `OWNER_IDS` already exists; setting it explicitly is recommended. The bot must be running to access the panel.

### Guided room setup (PR #16, unreleased)

Use `/setup` with `primary` and `primary_language`, then up to three existing destination/target pairs. Optionally set `create_language` to create one additional language channel after the private preview is confirmed. Creation requires Manage Channels for both the requester and bot and a primary with category-synced or default access. New channels use deterministic `toffee-<language>-<primary-id>` names, the primary category and age restriction; no existing permissions are edited. If creation succeeds but linking fails, explicitly select the resulting channel on retry. Existing installations need no re-linking. Review all channel audiences before confirming. Setup re-fetches current Discord roles, members and channel access before preparing webhooks and again before committing; queued room/configuration changes revalidate current administrator access.

Optionally select `create_role` with `create_language` to limit the new channel's visibility to an existing language-only role, the bot and Discord administrators/owner. This requires Manage Roles for both the requester and bot and a public primary without custom access rules. The role must be unmanaged, have no server permissions, and sit below both operators' highest roles (server owner excepted). Existing channels and role memberships are never changed by this option. Linked channels still share conversation content; visibility is not a separate private conversation.

For opt-in member language roles, set `self_service:true` alongside `create_language` and `create_role`. Only dedicated roles with no other channel overwrites and non-age-restricted channels qualify. Authorization is persisted atomically with room linking. `/mirror disable-role-access` revokes future self-service changes without altering existing role memberships. Unlinking or changing the destination language invalidates the authorization. Members run `/language access` in the public primary channel, select an authorized language and set `enabled:true` to show it or `enabled:false` to remove that role. This changes only their own selected role, including if it was manually assigned; other roles and personal translation preferences remain unchanged. The bot rechecks the live role, current room authorization and channel overwrites on each request. Members who have not completed server screening cannot use it. Other Discord roles or Administrator may still allow access after removing a language role.
