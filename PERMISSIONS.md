# Discord permissions and installation ledger

This document records effective permissions required by ToffeeTranslate. The [live roadmap ledger](https://github.com/mlookhere/toffee-translate/issues/9) tracks changes before they reach a release. Update both whenever a PR changes permissions, installation scopes, gateway intents or administrator requirements.

## Bot permissions in every linked text channel

| Permission | Since / status | Purpose |
| --- | --- | --- |
| View Channels | v1.8.1 baseline | See linked channels |
| Send Messages | v1.8.1 baseline | Bot responses and room operation |
| Read Message History | v1.8.1 baseline | Resolve replies, original messages and recovery |
| Add Reactions | v1.8.1 baseline | Synchronize reactions |
| Embed Links | v1.8.1 baseline | Normal media and URL previews, manual translation |
| Attach Files | v1.8.1 baseline | Mirror attachments |
| Manage Webhooks | v1.8.1 baseline | Create/reuse native-looking room webhooks |
| **Manage Messages** | **PR #11 / issue #3, upcoming release** | Delete a human-authored original when a linked copy is deleted; recover orphaned webhook copies via channel deletion |

## Installation and configuration

- OAuth2 installation scopes: `bot` and `applications.commands`.
- Enable **Message Content Intent** in the Discord Developer Portal and keep `ENABLE_MESSAGE_CONTENT=true`.
- Guild, message and reaction gateway intents are enabled in code.
- Server room administrators need Manage Server (Manage Guild) or Administrator for room-management commands. These are operator permissions, not bot permissions.
- Developer actions are restricted to the Discord application owner or configured `OWNER_IDS`.
- Users need access to application commands in the relevant channels to use manual translations and administrative commands appropriate to their roles.
- The bot does **not** need Administrator. Application-owned emoji use does not require granting server-wide emoji-management permissions.

## Upgrade checklist

- [ ] Review all permission deltas in the roadmap and release notes.
- [ ] Update the bot role in each participating server.
- [ ] Inspect channel/category overrides; the effective permissions must be granted in every linked channel.
- [ ] Confirm installation scopes and Message Content Intent.
- [ ] Test original and translated-copy deletion, editing, reactions, native replies and media in a private test room.
- [ ] Record any permission failures and recheck before enabling production rooms.

The new Manage Messages grant is pending until PR #11 is merged and deployed. Existing installed servers may require a manual role/channel-permission update; changing an invite URL does not automatically change current server grants.

If deletion fails because a permission is missing, restore the grant and restart/reconnect the bot. Pending group deletions remain in SQLite until all members are confirmed deleted. No additional permission beyond the ledger is needed for recovery.

## Planned optional setup grants (issue #13; not required or implemented yet)

| Permission | Only needed for |
| --- | --- |
| Manage Channels | Automatic language-channel creation |
| Manage Roles | Optional language-role assignment and channel permission overwrites |

Existing-channel setup must continue to work without these grants. Explicitly preview and confirm any access changes; never require Administrator or modify unrelated roles. Check the role hierarchy and effective channel overrides. 

Pending source edits also retry on a fresh or resumed Discord session. Recovery fetches the latest original using Read Message History and reuses the existing mapped messages. No new permissions are needed.

Room recovery checks current linked-channel membership and destination language; pending source edits with a changed room membership snapshot are not replayed. No additional permission is required.

Historical webhook recovery uses existing Manage Webhooks, Read Message History and Manage Messages grants. If a previous webhook no longer exists, a confirmed surviving copy may need replacement; its Discord ID, timestamp and reactions cannot be retained in that case. No new permission is required.

M2 durable delivery uses existing Read Message History to retrieve original messages after restart, Manage Webhooks and existing delivery permissions. No additional grants are required. Uncertain sends are deliberately held for reconciliation rather than reposted blindly.

M2 recovery commands `/mirror delivery-status` and `/mirror delivery-resolve` are private, current-channel-only operations requiring the existing operator Manage Server permission. No additional bot permission or installation scope is needed. An uncertain retry is only permitted with zero acknowledged message IDs, unchanged route, and no pending deletion. Operators must verify the actual destination first; release preserves known mappings and does not resend.
