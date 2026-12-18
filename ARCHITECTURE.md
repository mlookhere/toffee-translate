# ToffeeTranslate v1.7 architecture

## Design goals

The room bridge is optimized for five properties, in this order:

1. **Never lose or silently drop a human message.**
2. **Make every linked room readable as quickly as possible.**
3. **Converge toward the best available translation without creating duplicate messages.**
4. **Keep Discord's gateway/event loop responsive under slow models, network errors and log I/O.**
5. **Remain functional when every optional cloud provider is unavailable.**

A translation engine is therefore not a single dependency. It is a set of independent latency/quality tiers with deadlines, hedges, circuit breakers and in-place convergence.

## Message state machine

A linked message moves through these visible states:

```text
SOURCE MESSAGE
    |
    v
PROTECTED + ROUTED
    |
    +--> READY TRANSLATION ---------------------+
    |                                           |
    +--> soft deadline --> PENDING VISIBLE COPY |
                                                v
                                      FAST TRANSLATION COPY
                                                |
                                      higher-quality result?
                                        /               \
                                      no                 yes
                                      |                   |
                                     DONE       EDIT SAME WEBHOOK MESSAGE
                                                          |
                                                         DONE
```

There is never a state in which the room must remain blank waiting for Qwen/Gemini/etc.

## Tier 0 — source resolution and token protection

Before translation:

- distinctive scripts can identify short messages;
- normal messages use the detector when confidence is useful;
- low-information Latin chat/noise falls back to the source channel's display language;
- channel language is a display/fallback language, not a required source language;
- automatic room fan-out excludes the originating channel, even when detection disagrees with its display language;
- URLs, mentions, roles, channel mentions, timestamps, inline/fenced code and custom emoji are replaced with opaque placeholders;
- provider output is accepted only if every protected placeholder survived.

This prevents a fast provider from winning by returning a translation that silently destroyed a Discord mention/URL/custom emoji.

## Tier 1 — first-visible race

### Google NMT

When configured, each destination language gets an independent low-latency Google Cloud Translation NMT request. A slow/unsupported target does not block other languages.

### Local CTranslate2 hedge

After `CLOUD_HEDGE_DELAY_SECONDS` (default 0.15 s), a warm local CTranslate2/M2M100 INT8 translation starts for unresolved targets. It uses one batched local operation and greedy `beam_size=1`.

The local job starts even while cloud requests are still in flight. This is a hedge, not a fallback-after-timeout.

### Soft deadline

`FIRST_VISIBLE_SOFT_DEADLINE_SECONDS` defaults to 0.75 s.

At the deadline, the listener immediately sends all destination webhook messages:

- ready target → translation;
- unresolved target → original text with a `Translating…` indicator.

The translation tasks continue. They are not cancelled by the soft deadline.

### Hard deadline

The fast job has a separate `FIRST_VISIBLE_HARD_DEADLINE_SECONDS` (default 4 s). Any still-unresolved target becomes an original-language safety mirror. This prevents provider queues from growing without bound.

The listener can still edit a pending visible copy when a result completes before the hard-stage task is finalized.

## Tier 2 — quality convergence

Quality work begins concurrently with Tier 1 but never blocks it.

### Straightforward text

Preferred quality provider:

1. Google Translation LLM when configured.
2. Gemini contextual quality if explicitly configured and eligible.
3. local Qwen semantic relay + CTranslate2 for unresolved targets.

### Slang/context-heavy text

Preferred quality provider:

1. optional Gemini 3.5 Flash-Lite structured multi-target translation;
2. Google Translation LLM for any target Gemini did not complete;
3. local Qwen semantic relay + CTranslate2.

Gemini receives only a short RAM-only context window and is instructed to translate the current message only. Target slots use synthetic IDs (`t0`, `t1`, ...) so a model cannot rename an internal language code such as Brazilian Portuguese `pb`.

### Local Qwen semantic relay

Qwen3.5-2B Q4_K_M does **not** generate every target language in the progressive room path. It rewrites the current message once in the same source language so slang/idioms/implied meaning are explicit while preserving conversational tone. CTranslate2 then fans that clarified meaning out to unresolved languages.

This changes the expensive decoder-only workload from N full translations to one short semantic rewrite.

Qwen waits for:

- local FastMT in-flight count to reach zero;
- the configured quiet window;
- its short queue timeout.

If live chat stays busy, refinement is allowed to skip. First-visible translations remain intact.

## Translation quality ordering

Results have tiers:

```text
Tier 0  original/pending safety mirror
Tier 1  Google NMT / DeepL latency / CTranslate2 fast translation
Tier 2  Google Translation LLM / Gemini / Qwen semantic refinement
```

An in-place edit is applied only when the incoming result's tier is at least as high as the current one. Late FastMT can never overwrite a completed quality translation.

Message-version guards also prevent a late background task from overwriting a newer source-message edit.

## Cloud-provider resilience

Every provider has:

- its own persistent `aiohttp` connection pool;
- DNS cache and keep-alive;
- bounded request timeout;
- concurrency limit;
- circuit breaker.

Transient 429/5xx/auth failures can open a provider-wide circuit. Request-specific errors such as one unsupported language pair do **not** disable the provider for every other language.

During an open circuit, new messages bypass that provider immediately. After cooldown, the provider is tried again automatically.

## Cold startup

The startup sequence is intentionally asymmetric:

```text
process starts
   |
   +--> cloud HTTP warm-up (DNS/TLS/auth probe)
   |
   +--> FastMT warm/load
             |
             +--> Qwen warm/load only after FastMT warm attempt
```

Why:

- cloud can cover first messages while the local model is loading;
- the four-core VPS does not load FastMT and Qwen at full CPU at the same time;
- the live message path never performs downloads/model conversion;
- local-only mode can publish a linked original immediately if a message arrives during the cold window.

## Attachments and emoji

Attachment download and external-emoji preparation overlap translation.

The first visible text is never forced to wait for a slow attachment download. If bytes are not already ready, the bridge uses the original Discord CDN URL; later conversation remains fluid.

External custom emoji are cloned once into application-owned emoji and reused. Message text and reaction bridging both use the application-owned equivalent when necessary.

## Reaction convergence

Reaction add/remove events are mapped across all message copies. Unicode reacts directly. External custom reaction emoji use the application emoji clone. The bridge synchronizes visual reaction presence; it cannot impersonate the original human reactor or reproduce Nitro Super Reaction animation/count semantics across channels.

## Persistence boundary

SQLite stores only bridge state required to keep the room coherent:

- configuration;
- room membership;
- webhook data;
- message links;
- aggregate operational state.

Message bodies and quality context are not persisted. Context is a bounded RAM-only buffer.

## Event-loop safety

Potentially slow work is kept away from Discord's gateway loop:

- CPU translation is executed through worker threads/subprocesses;
- HTTP operations are asynchronous and deadline-bounded;
- file/console logging uses `QueueHandler` → `QueueListener` background I/O;
- destination webhook sends run concurrently;
- Qwen subprocess is below-normal priority by default on Windows.

## Performance measurements

`/performance` and `models.ps1 realtime-test` separate perceived latency from final-quality latency:

- `room_first_visible`
- Google NMT
- local FastMT batch
- DeepL fast path
- Google Translation LLM
- Gemini quality
- Qwen semantic relay
- refined FastMT
- final quality/convergence

Optimize using p50/p95 from the actual VPS, not model-size intuition.
