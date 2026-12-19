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

If deletion fails because a permission is missing, restore the grant; the bot retries automatically while connected. Pending group deletions remain in SQLite until all members are confirmed deleted. No additional permission beyond the ledger is needed for recovery.

## Optional setup grants (issue #13; PR #16, unreleased)

| Permission | Only needed for |
| --- | --- |
| Manage Channels | Optional automatic language-channel creation; both requester and bot need effective access in the primary channel and category (or guild for uncategorized channels) |
| Manage Roles | Optional role-restricted channel creation; requester and bot need effective grants and hierarchy above the selected role. Member self-service assignment requires the bot's Manage Roles and role hierarchy. |

Existing-channel setup works without these grants. Automatic creation uses the primary category's inherited access or uncategorized default access, and refuses custom primary overwrites. No existing role/channel access rules are edited. A failed setup can leave a new unlinked channel; explicitly select it on retry.  Explicitly preview and confirm any access changes; never require Administrator or modify unrelated roles. Check the role hierarchy and effective channel overrides. 

Pending source edits also retry on a fresh or resumed Discord session. Recovery fetches the latest original using Read Message History and reuses the existing mapped messages. No new permissions are needed.

Room recovery checks current linked-channel membership and destination language; pending source edits with a changed room membership snapshot are not replayed. No additional permission is required.

Historical webhook recovery uses existing Manage Webhooks, Read Message History and Manage Messages grants. If a previous webhook no longer exists, a confirmed surviving copy may need replacement; its Discord ID, timestamp and reactions cannot be retained in that case. No new permission is required.

M2 durable delivery uses existing Read Message History to retrieve original messages after restart, Manage Webhooks and existing delivery permissions. No additional grants are required. Uncertain sends are automatically reconciled or retired without blind reposting.

M2 delivery recovery is autonomous; no administrator commands or user intervention are required for routine failures. No extra bot grants or scopes are introduced. Genuine missing Discord permissions cannot be granted by the bot itself; initial installation and explicitly chosen configuration remain server-owner decisions. Optional notifications or advanced controls are opt-in only.

Optional View Original Profile message action uses existing application commands and Read Message History. It returns the real speaker's profile privately, never the source channel or message link. No new bot grants, gateway intents or installation scopes.

Native media metadata, spoiler fallback protection, silent delivery, link-preview suppression and current-room reaction validation use existing Attach Files, Embed Links, Read Message History and Add Reactions permissions. No new grants, intents or scopes.

Role-restricted creation uses `create_role` together with `create_language`. Only an unmanaged role with zero server permissions is accepted; the primary must have default public access and no custom overwrites. The new channel denies View Channel to @everyone and permits it for the selected role and bot member. Discord administrators/owner bypass channel restrictions. No existing roles, memberships or channel overwrites are modified. The requester must already hold that role or be an administrator. This is visibility, not confidentiality between linked channels; all linked room messages still mirror across the room.

Self-service authorization is disabled by default. `self_service:true` explicitly authorizes a dedicated zero-permission role for one non-age-restricted destination, provided there are no overwrites for the role in other channels. Administrators must reserve the role exclusively for language visibility (including third-party integrations). Authorization is scoped to the active room and invalidated on unlink or destination language change; `/mirror disable-role-access` revokes authorization without editing current memberships. Member-facing `/language access` changes one explicitly selected role on the invoking member only, after fresh role, member, channel and persisted authorization checks. No new intents or mandatory permissions. Discord permission changes cannot be atomic with a REST role mutation; administrators must keep these roles dedicated and revoke authorization before repurposing them.
