# ToffeeTranslate v1.7.0 — complete setup guide

This guide assumes a clean Windows Server machine. The example installation path is:

```text
C:\dctrans\discord-translator-bot
```

The recommended architecture is **Hybrid Boost**:

- Google Cloud Translation NMT = first-visible cloud fast path
- Google Translation LLM = high-quality cloud refinement
- CTranslate2/M2M100 INT8 = local instant hedge/safety engine
- Qwen3.5-2B Q4_K_M = local slang/context quality fallback
- Gemini 3.5 Flash-Lite = optional contextual cloud quality provider only for deployments eligible under its current terms
- SQLite = all persistent bot state

You can omit every cloud key and run Local Only.

---

## 1. Server requirements

Recommended minimum for the local safety stack:

```text
Windows Server 2016 or newer
64-bit OS
Python 3.12 x64
4 CPU/vCPU
16 GB RAM
~10+ GB free disk for environments/models/logs
Outbound HTTPS access to Discord, model downloads and any configured cloud providers
```

No GPU is required.

### Install Python

Install **Python 3.12 x64** and make sure the Python Launcher (`py.exe`) is installed.

Verify in PowerShell:

```powershell
py -3.12 -c "import sys,platform; print(sys.version); print(platform.architecture())"
```

The installer intentionally refuses Python 3.13 for this release so the Windows dependency set remains reproducible.

---

## 2. Create the Discord application

1. Open the Discord Developer Portal.
2. Create a **New Application**.
3. Open **Bot** and create/add the bot user if needed.
4. Reset/copy the bot token. Keep it secret.
5. Under **Privileged Gateway Intents**, enable **Message Content Intent**.
6. Open **OAuth2 → URL Generator**.
7. Select scopes:
   - `bot`
   - `applications.commands`
8. Give the bot these permissions:
   - View Channels
   - Send Messages
   - Read Message History
   - Add Reactions
   - Embed Links
   - Attach Files
   - Manage Webhooks
   - Manage Messages (required for linked-copy deletion propagation)
9. Use the generated URL to invite the bot to your Discord server.

Administrator is not required. See [the permission ledger](PERMISSIONS.md) for changes and upgrade verification.

---

## 3. Extract ToffeeTranslate

Extract the release to:

```text
C:\dctrans\discord-translator-bot
```

Open PowerShell:

```powershell
cd C:\dctrans\discord-translator-bot
Set-ExecutionPolicy -Scope Process Bypass
```

For the simplest setup, you can now run:

```powershell
.\scripts\first-run.ps1
```

`first-run.ps1` walks through the remainder of the software setup automatically. The sections below explain every step and cloud credential in detail.

---

# 4. Google Cloud Translation — recommended

Google NMT is the recommended fast cloud path. The same Cloud Translation API/project can also provide the Translation LLM quality tier.

Official setup documentation:

https://docs.cloud.google.com/translate/docs/setup

## 4.1 Create/select a Google Cloud project

1. Open Google Cloud Console.
2. Create a new project or select an existing project dedicated to ToffeeTranslate.
3. Copy the **Project ID** (not only the display name). You will place it into:

```dotenv
GOOGLE_CLOUD_PROJECT_ID=your-project-id
```

The project ID is what enables the Translation LLM model resource.

## 4.2 Enable Cloud Translation API

In Google Cloud Console:

1. Open **APIs & Services → Library**.
2. Search for **Cloud Translation API**.
3. Click **Enable**.

## 4.3 Create the Cloud Translation API key

1. Open **APIs & Services → Credentials**.
2. Choose **Create credentials → API key**.
3. Copy the key.
4. Edit/restrict the key:
   - **API restrictions:** restrict it to **Cloud Translation API**.
   - **Application restrictions:** for a fixed VPS, restrict to the VPS public IP if practical.

Google recommends both API and application restrictions for API keys.

Put it in `.env` through the setup wizard, or manually:

```dotenv
GOOGLE_TRANSLATE_API_KEY=your-key-here
GOOGLE_CLOUD_PROJECT_ID=your-project-id
GOOGLE_TLLM_LOCATION=global
```

ToffeeTranslate uses this key for:

```text
NMT:              model=nmt
Translation LLM:  projects/PROJECT_ID/locations/global/models/general/translation-llm
```

You do **not** need a second key for Translation LLM in this Basic/v2 integration.

## 4.4 Quotas/billing protection

In Google Cloud Console, review Cloud Translation quotas and billing. Set budget alerts/quotas appropriate for the server before broad use.

---

# 5. Gemini contextual boost — optional, not required

Do not confuse this with Google Cloud Translation. The Gemini Developer API has separate terms and credentials.

ToffeeTranslate works without Gemini. For a general-audience Discord deployment, the recommended quality path is Google Translation LLM + local Qwen.

**Important current terms note:** As of this release, Gemini Developer API terms prohibit API clients directed toward or likely accessed by people under 18. Do not enable Gemini for a deployment that does not satisfy the current terms.

If the deployment is eligible and you want contextual/slang cloud refinement:

1. Open Google AI Studio.
2. Import/select the Google Cloud project you want to use.
3. Open **API Keys**.
4. Create a new current **auth key**.
5. Apply/review restrictions in AI Studio/Cloud Console.
6. For production data handling, review current paid/unpaid Gemini data terms. A billing-enabled project changes the current data-use treatment described by Google's terms.
7. Put the key into:

```dotenv
GEMINI_API_KEY=your-gemini-auth-key
GEMINI_MODEL=gemini-3.5-flash-lite
```

ToffeeTranslate sends `store=false`, structured JSON output, and `thinking_level=minimal` for this low-latency translation workload.

Official references:

https://ai.google.dev/gemini-api/docs/api-key
https://ai.google.dev/gemini-api/terms

---

# 6. DeepL — optional redundancy

DeepL is not required. Add it only if you want a second independent cloud fast provider.

```dotenv
DEEPL_API_KEY=your-key
DEEPL_FREE_API=true
DEEPL_MODEL_TYPE=latency_optimized
```

Default `FAST_CLOUD_PROVIDER=auto` uses Google when available and uses DeepL when Google is absent. Set `FAST_CLOUD_PROVIDER=race` if you intentionally want Google + DeepL + local FastMT racing each other (this can increase API usage/cost).

---

# 7. Install ToffeeTranslate

From the project directory:

```powershell
.\scripts\install.ps1
```

This:

- validates 64-bit Python 3.12;
- creates `.venv`;
- installs CPU-only PyTorch;
- installs discord.py, CTranslate2, Argos, Lingua, Transformers, etc.;
- creates runtime directories;
- installs the KoboldCpp no-CUDA executable when possible;
- creates `.env` from `.env.example` if needed.

If PowerShell blocks scripts for the current terminal:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
```

---

# 8. Run the interactive configuration wizard

```powershell
.\scripts\setup-wizard.ps1
```

Choose one of:

### Mode 1 — Hybrid Boost (recommended)

```text
Google NMT fast path
Google Translation LLM quality
optional Gemini contextual quality
local FastMT safety hedge
local Qwen contextual fallback
```

### Mode 2 — Local Only

```text
CTranslate2 FastMT first-visible
Qwen local contextual refinement
no message text sent to cloud translation providers
```

### Mode 3 — Cloud Fast + Local Quality

```text
Google NMT first-visible
local Qwen quality fallback
```

The wizard securely prompts for the Discord token/API keys and writes `.env`. It does not print secrets to the console.

It creates a backup:

```text
.env.before-setup-wizard
```

Treat that backup as secret too.

---

# 9. Prepare the local always-available FastMT engine

Run once:

```powershell
.\scripts\models.ps1 fastmt
```

This downloads `facebook/m2m100_418M` and converts it to CTranslate2 INT8 under:

```text
data\fastmt\m2m100-418m-int8
```

Live Discord messages **never** perform this conversion/download.

Test it:

```powershell
.\scripts\models.ps1 fastmt-test
```

---

# 10. Prepare Qwen3.5-2B Q4_K_M

The Q4 model remains the local contextual/slang fallback:

```powershell
.\scripts\models.ps1 qwen
```

Expected file:

```text
data\qwen\Qwen3.5-2B-Q4_K_M.gguf
```

Test the actual local runtime:

```powershell
.\scripts\models.ps1 qwen-test
```

On Windows, the default managed runtime is KoboldCpp no-CUDA bound only to `127.0.0.1`.

---

# 11. Optional deep local fallbacks

These are not required for the fastest path, but are useful for maximum redundancy:

```powershell
.\scripts\models.ps1 m2m
.\scripts\models.ps1 bootstrap
```

`m2m` prepares the legacy PyTorch M2M100 fallback. `bootstrap` prepares common Argos pairs.

---

# 12. Validate cloud providers

```powershell
.\scripts\models.ps1 cloud-test
```

It reports each configured provider separately:

```text
Google NMT
Google Translation LLM
Gemini quality
DeepL
```

A missing optional provider is not fatal. At least the local FastMT safety tier should be ready for production.

---

# 13. Run the real-time acceptance benchmark

```powershell
.\scripts\models.ps1 realtime-test
```

This measures the actual architecture on the VPS and prints timings such as:

```text
FIRST-VISIBLE DEADLINE
FAST STAGE FINAL
QUALITY STAGE
```

Use these numbers rather than assuming model performance from another computer.

Recommended initial acceptance goal:

```text
first visible: preferably ~sub-second to low-single-digit seconds
no missing destination messages
quality may converge later in place
```

The bot is intentionally designed so a slow quality stage is not a first-visible failure.

---

# 14. Run regression self-check

```powershell
.\scripts\self-check.ps1
```

Do not deploy a build that fails the self-check.

---

# 15. Start the bot

```powershell
.\scripts\run.ps1
```

On startup, expect this sequence:

1. Discord/client startup.
2. Cloud provider connection warm-up.
3. CTranslate2 FastMT warm-up.
4. Qwen warm-up after FastMT warm-up.
5. Application commands synchronize.

A message arriving during local cold start can still use configured cloud NMT. If cloud is absent too, the bridge creates a readable linked original-language copy instead of blocking.

---

# 16. Verify health in Discord

Run:

```text
/health
```

Check that the providers you expect are configured/ready.

After sending test messages, run:

```text
/performance
```

Pay particular attention to:

```text
First visible
Google NMT
FastMT batch
Google Translation LLM
Gemini quality (if enabled)
Qwen semantic
Final quality
```

---

# 17. Create a translation room

For each language channel:

1. Right-click any message in the channel.
2. Choose **Apps → Auto-Translate Channel**.
3. Choose the language from the dropdown.
4. Choose the linked destination channel.
5. Repeat until all desired channels are members of the same room.

Example:

```text
#general   English display/fallback
#korea     Korean
#spanish   Spanish
#japanese  Japanese
```

People can type Korean in `#general`, English in `#korea`, etc. The configured channel language is the language readers should see there, not a restriction on what authors may type.

---

# 18. Test the complete conversation bridge

Test all of these before production:

### Normal multilingual fan-out

Send a normal sentence and verify every linked language channel receives a translated webhook copy quickly.

### Slang/context

Example:

```text
previous: my GPU hit 110c
current: bro that thing is cooked 💀
```

The fast version should appear quickly; a higher-quality contextual result may edit it in place.

### Arbitrary source language

Post Korean into the English/general channel. The original stays with no automatic translation in that same channel; other linked channels receive their configured languages. The same rule holds for English slang and uncertain language detection.

### External/Nitro emoji

Post an external static/animated custom emoji from another server. The translated copies should render an application-owned clone instead of raw `<:name:id>` text.

### Reactions

Add/remove Unicode and custom/Nitro reactions on either the source message or translated copy. Reaction presence should propagate across the linked message set.

### Media

Test:

- image upload
- GIF
- normal file
- URL/embed
- sticker

Text should not wait on a slow attachment download; when necessary the first copy uses the original CDN URL.

### Edits/deletes/replies

Verify edits/deletes propagate; translated replies show the referenced author and excerpt **above** the translated message, with a jump link to the corresponding destination copy. Click the original author name at the top of the translation embed to open the original author’s Discord profile. The ToffeeTranslate webhook header is the app identity, not the original user.

---

# 19. Register Windows startup

Only after manual validation, open **PowerShell as Administrator**:

```powershell
cd C:\dctrans\discord-translator-bot
.\scripts\register-startup-task.ps1
```

The task runs under **Network Service** and restarts after failures.

Check it:

```powershell
Get-ScheduledTask -TaskName DiscordTranslatorBot
```

Remove it:

```powershell
.\scripts\unregister-startup-task.ps1
```

Logs:

```text
logs\translator-bot.log
```

---

Managed Qwen runtime output is discarded by default to prevent raw prompts/responses from being persisted. Application diagnostics retain readiness, exit code and failure type. If manually debugging a standalone runtime, use synthetic input only; do not expose a runtime endpoint beyond loopback. Protect historical runtime logs, .env backups and SQLite (including WAL/SHM files) from unrelated OS accounts. Git ignores generated .env backups, but does not remove already-tracked files. Use a dedicated service-private directory and verify effective ACLs before enabling the startup task.

# 20. Recommended `.env` production values for a 4-vCPU / 16-GB VPS

```dotenv
ENABLE_CLOUD_BOOST=true
FAST_CLOUD_PROVIDER=auto
GOOGLE_NMT_TIMEOUT_SECONDS=2.0
GOOGLE_NMT_CONCURRENCY=8
GOOGLE_TLLM_LOCATION=global
GOOGLE_TLLM_TIMEOUT_SECONDS=4.0
QUALITY_CLOUD_PROVIDER=adaptive

CLOUD_HEDGE_DELAY_SECONDS=0.15
FIRST_VISIBLE_SOFT_DEADLINE_SECONDS=0.75
FIRST_VISIBLE_HARD_DEADLINE_SECONDS=4.0
PROVIDER_CIRCUIT_FAILURES=3
PROVIDER_CIRCUIT_COOLDOWN_SECONDS=20
CLOUD_WARM_ON_START=true

ENABLE_FASTMT=true
FASTMT_COMPUTE_TYPE=int8
FASTMT_CPU_THREADS=4
FASTMT_BEAM_SIZE=1
FASTMT_TIMEOUT_SECONDS=5
FASTMT_WARM_ON_START=true

ENABLE_QWEN_PRIMARY=true
QWEN_CPU_THREADS=2
QWEN_BLAS_THREADS=2
QWEN_CONTEXT_SIZE=2048
QWEN_HIGH_PRIORITY=false
QWEN_CONTEXT_MESSAGES=1

ENABLE_PROGRESSIVE_REFINEMENT=true
REFINEMENT_IDLE_SECONDS=0.75
REFINEMENT_MAX_WAIT_SECONDS=6.0
REFINEMENT_QUEUE_TIMEOUT_SECONDS=2.0

ROOM_ATTACHMENT_PREFETCH_TIMEOUT_SECONDS=0.75
```

Do not enable `FAST_CLOUD_PROVIDER=race` casually; racing two paid providers can improve redundancy but also duplicates cloud usage.

---

# 21. Updating from v1.6 or earlier

Back up first:

```powershell
Copy-Item .env .env.before-v1.7.0
Copy-Item data\translator_bot.sqlite3 data\translator_bot.sqlite3.before-v1.7.0
```

Preserve:

```text
.env
data\translator_bot.sqlite3
data\qwen\
data\fastmt\
data\m2m100\
data\argos-packages\
```

Replace application/source/scripts with v1.7, then:

```powershell
.\scripts\install.ps1
.\scripts\optimize-vps.ps1
.\scripts\models.ps1 cloud-test
.\scripts\models.ps1 realtime-test
.\scripts\self-check.ps1
.\scripts\run.ps1
```

There is no Supabase dependency. Persistent state remains SQLite-only.

---

# 22. Troubleshooting

## `Google NMT: not configured`

Check:

```dotenv
GOOGLE_TRANSLATE_API_KEY=...
```

and confirm Cloud Translation API is enabled for the project/key.

## `Google Translation LLM: not configured (project ID required)`

Set:

```dotenv
GOOGLE_CLOUD_PROJECT_ID=your-project-id
```

The standard TLLM model resource is built automatically.

## Gemini fails with auth/key errors

Create a current Gemini auth key in AI Studio and review current API restrictions. Do not reuse a Cloud Translation-only restricted key for Gemini.

## First message shows `Translating…`

That is an intentional safety state, not message loss. It means no acceptable provider result beat the soft deadline. The bot should edit the same webhook copy when the bounded fast/quality result arrives. Run `/performance` and `models.ps1 realtime-test` to identify which tier is slow.

## Qwen is slow

Qwen is background-only for translation rooms in v1.7. It should not determine first-visible latency. Verify `QWEN_HIGH_PRIORITY=false` and `QWEN_CPU_THREADS=2` on a 4-vCPU VPS.

## Discord heartbeat blocked

The release uses queued logging and async/threaded slow work. If heartbeat blocking reappears, capture the full stack; it indicates a code path still executing blocking work on the gateway loop.

## A URL/mention/custom emoji disappeared in a translation

v1.7 rejects translations that lose protected placeholders. If this still occurs, capture the exact source/output and engine shown in logs because it is a regression.

### Developer panel (v1.8.0)

In your existing `.env` add your own Discord user ID (not the bot ID) to `OWNER_IDS` if it is not already set. Example: `OWNER_IDS=123456789012345678` (replace this placeholder with your actual user ID). Restart and run `/developer` in Discord. The application owner can also authenticate without this setting. Server bans/pauses and the audit log are saved in new SQLite tables automatically; no manual migration or new dependencies are required.
