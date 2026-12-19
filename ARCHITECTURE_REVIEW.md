# Unified conversation architecture review

Approved product contract: one conversation; every linked text channel is an equal participant with its own display language. The primary channel is a view, not a translation pivot. Original human posts stay in their source channel, untouched. Every other eligible member receives a direct rendering from the original; no duplicate source-channel messages, routine embeds, visible profile links, or foreign-language pending copies in strict mode.

## Keep / port forward

- Existing discord.py incoming webhooks (one per destination channel), original display name and avatar, normal message body, native attachments/previews.
- SQLite room memberships and bridge message mappings; the original guild/channel/message tuple is already the logical message identity. Do not replace it with an additional ID system without need.
- Hybrid Google/local CTranslate2/Qwen translation, per-message detection, grouped target languages, token protection, progressive quality and local-only operation.
- Existing administration, usage, opt-out, commands and configuration. Additive migrations only. Python 3.12 Windows CPU VPS remains the production target.
- One authoritative human message; mirror IDs are derived views. A normal Discord user can edit their original, not the webhook copy. An external webhook-token edit is not authorized to rewrite a human original or fan out as a new message. Handle tampering through explicit repair and token rotation, not reverse editing.

## Audit findings and tracked acceptance

| Area | Current behavior or gap | Follow-up |
| --- | --- | --- |
| Routing | Direct all-to-all already present; source excluded | #12: validate active membership at dispatch, exact same-language bypass, strict target-language output |
| Delivery | Soft deadline posts original-language fallback, concurrent jobs can reorder and queue cap drops work | #12: strict delivery, per-destination order without global head-of-line blocking, bounded durable recovery and idempotent reconciliation |
| Identity | Human display name/avatar copied, profile belongs to webhook | #4: private original-profile action, avoid source-channel disclosure |
| Replies | Inline preview and mapped jump link; limited delayed refresh | #4: localized safe preview, eventual mapping reconciliation and stable reply IDs |
| Media | Prefetch falls back to CDN link, late bytes not promoted | #4: preserve real attachments/ spoilers and upgrade fallback media without overwriting newer content |
| Lifecycle | Draft #11 adds reverse deletion, pending-delete persistence, in-place edits, generation guards and multipart updates | #3: durable source-edit recovery and first-send/edit serialization added; review remaining failure cases and permissions behavior |
| Reactions | Bot mirrors reaction presence, not remote individuals/counts | #3/#4: recheck mappings under lock; test add/remove, multipart and deletion |
| Privacy | Linked channels deliberately share conversation content | #12/#13: only bridge explicitly approved channels, never silently cross access boundaries; explain shared visibility before setup |
| Setup | Existing channel picker and /mirror commands | #13: guided /setup, optional channel creation and language roles; preserve existing setup |
| Developer controls | Owner-only panel; permission/check coverage still incomplete | #5: authorization, pause/ban during queued work, audit and isolation |
| Validation | Regression tests use mocked delivery and provider tests | #3: actual pinned SDK API contract tests; #7: real Windows/Discord acceptance and upgrades |
| Performance | Provider pipeline and metrics exist; no new live VPS evidence | #6: benchmark first-visible and final latency, CPU/RAM, target fan-out and failure behavior |

## Delivery semantics for #12

Separate routing from rendering. An exact language match gets the original text, with Discord-safe token handling. A different-language destination receives only a valid translation, or no post until retry succeeds in strict mode. A language-neutral payload (media, URL, emoji, code) can be mirrored immediately. Do not claim perfect language detection or original message timestamp preservation. A user posting a foreign language directly in their own channel remains an unavoidable exception. Preserve the original-language legacy behavior only as an explicit compatibility option, not the strict default.

Order translated deliveries within each destination using source event order, without holding other destinations or the gateway hostage. Preserve the existing logical message key and mappings. Persist only what recovery requires; prefer fetching original messages by ID rather than storing raw conversations. Check access, opt-out, membership and deletion state again before retrying. Never promise exactly-once delivery under ambiguous network responses without reconciliation.

## Native fidelity boundaries

Official Discord webhook APIs support username/avatar overrides and ordinary content/files; they do not accept a human author ID, original timestamp, or native reply message_reference. The APP label and webhook identity are platform-controlled. One bot cannot replicate other users' reactions as those users. See https://docs.discord.com/developers/resources/webhook and https://discordpy.readthedocs.io/en/latest/api.html. Do not use user tokens, self-bots or client modifications.

## Release acceptance

Four or more language views with simultaneous human speakers, duplicate display-language channel, foreign text in source, cross-language replies, images/GIFs/spoilers, emoji/mentions, edit/delete/reactions, permission denial, provider failure, reconnect, restart, role/channel isolation, and opt-out. Compare desktop and mobile Discord rendering. Validate production VPS performance separately. Track permissions in PERMISSIONS.md and roadmap #9. No platform rewrite or dependency/model upgrade is justified by this review alone.

### Lifecycle follow-up

Revalidate active source/destination membership, room identity and target language directly in SQLite before progressive webhook delivery and edits; the room cache is not an authority for sends. Already-in-flight HTTP requests cannot be atomically revoked. Retain known successful multipart IDs after a later request fails. Do not blindly retry ambiguous upload failures. This is not exactly-once delivery: unknown IDs after lost responses, replacement webhook ownership, durable destination snapshots and initial-delivery reconciliation remain tracked in #12. Pending source edits now record a room membership snapshot (IDs, language, membership timestamps only). Reconfigured-room pending edits are discarded instead of replayed; a new human edit can synchronize using the new configuration. Durable per-destination initial delivery snapshots and lost-response reconciliation remain #12.

Historical webhook recovery: when a webhook reports a missing mapped message, verify via the channel API. Reuse the exact bot-owned historical webhook if executable. If the webhook no longer exists but its copy survives, a source edit can delete and replace that specific copy. Background refinement defers this repair to full source recovery so attachments are not silently discarded. A genuine channel-confirmed deletion triggers the normal group cascade. Unknown response IDs remain a delivery reconciliation problem in #12.

### M2 dispatcher increment

Initial room events now enqueue a scoped destination outbox before translation. A bounded dispatcher groups available destination heads by original, uses the existing progressive provider race, and claims only the exact destination immediately before the webhook request. Unresolved foreign-language results do not produce a visible placeholder. Pending work backs off; valid late results are held briefly in bounded RAM, not SQLite. A response with uncertain outcome blocks subsequent deliveries in that destination until reconciled. Explicit rejected sends may retry; errors after a successful send are not treated as rejection. Existing mapped edits remain in place; pending initial copies are not created through the edit path. Runtime integration remains draft pending full reconciliation, per-part durable confirmation, and real Discord testing. Discord.py may internally retry HTTP requests; no exactly-once guarantee is claimed.

M2 recovery records the expected number of parts before sending and commits each returned ID before the next part. Recovery is autonomous by default. Every 30 seconds while connected (and at startup), it completes fully acknowledged claims, retires unknown/partial outcomes without guessing or resending, and releases expired unsent work after a ten-minute retry window. ID-only terminal records prevent duplicate events, source edits, and refinement from recreating an unresolved copy. Known mappings remain available to deletion recovery. A rare delivery may be omitted or partially visible if Discord accepted a request without returning its ID; the alternative is potentially duplicating messages or blocking a busy channel indefinitely. No server administrator must resolve routine failures. The timeout is a conservative initial policy, subject to performance/availability tuning before release. SDK retries and the remote/local commit gap still prevent exact-once guarantees.

Public product requirement: managed, subscription-backed service with autonomous recovery and minimal setup. Server owners configure their own rooms and may opt into advanced controls or notifications; routine support tasks must not require actions from customers. Subscription entitlements and service operations are tracked in M8; no payment provider, pricing or hosting architecture is assumed here.

M2 final review: edits target existing mapped destinations only, even after the outbox is empty; newly linked channels never receive historical text through source edits. Gateway intake uses durable enqueue instead of treating an early edit generation as proof of delivery. At startup, a claim with no prepared parts, no receipts and no pending deletion can safely return to pending; prepared claims remain conservative. Each queued webhook request is bounded to 60 seconds, without cancelling SQLite claim/receipt transactions (timeout after possible send remains uncertain). Unknown-channel/access failures are not proof of original-message deletion. No permission changes.

### Native media fidelity

Use supported Discord webhook fields for silent messages and source link-preview suppression, and native File uploads with filename, spoiler flag and accessibility description. Attachment prefetch runs concurrently with translation and is bounded by the existing timeout (default 0.75 seconds per file). Spoiler fallbacks are hidden links with embed suppression on initial delivery; client rendering needs live validation. Keep actual destination fallback lines in a bounded RAM cache for refinement, so text edits do not remove media after upload rejection. If this receipt expires, skip that media-bearing refinement rather than risk losing the link. No new permission or database schema. Incoming webhooks cannot set native human author IDs, native reply references or sticker IDs. Webhooks can create polls, but independent copies split votes; synchronized polls are outside this increment. References: https://docs.discord.com/developers/resources/webhook and https://discordpy.readthedocs.io/en/latest/api.html.

Temporary attachment download failures get one bounded background retry, without calling translation providers again. For an unambiguous single mapped copy, verify the exact delivered fallback suffix, retain native attachments, replace the suffix with uploaded files in place, and update the RAM receipt. Serialize this edit with text refinement and check the current source generation and room route. Failed or ambiguous promotion leaves the existing link alone; multipart and sticker-bearing messages retain fallbacks in this pass. No extra database or customer actions.

Final native review: preserve changed link-preview suppression on mapped edits with the public channel Message.edit(suppress=...) operation, only when the returned webhook flag differs; this uses the already required Manage Messages grant. Recheck generation and active route, never change human-authored messages. Flags-only source edits enter normal recovery, ordinary uncached unfurls do not. New multipart edit chunks are silent. No new dependencies, permissions or schema. Actual Discord rendering and moderation behavior must be checked in #7.
