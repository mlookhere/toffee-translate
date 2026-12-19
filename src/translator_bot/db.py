from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterator

from .cache import TTLCache

log = logging.getLogger(__name__)

# A stale destination must never block a live conversation indefinitely.
ROOM_DELIVERY_MAX_AGE_SECONDS = 600


@dataclass(slots=True)
class GuildSettings:
    guild_id: int
    enabled: bool = True
    default_target: str = "en"
    reaction_enabled: bool = True


@dataclass(slots=True)
class ChannelRule:
    guild_id: int
    channel_id: int
    enabled: bool = True
    target_languages: tuple[str, ...] = ("en",)
    source_language: str | None = None
    translate_bots: bool = False
    reply_mode: str = "reply"  # reply | channel


@dataclass(slots=True)
class UserSettings:
    user_id: int
    preferred_language: str = "discord"
    opt_out: bool = False


@dataclass(slots=True)
class TranslationRoom:
    room_id: int
    guild_id: int
    primary_channel_id: int
    primary_language: str = "en"
    enabled: bool = True
    created_by: int | None = None


@dataclass(slots=True)
class TranslationRoomChannel:
    room_id: int
    guild_id: int
    channel_id: int
    language: str
    is_primary: bool = False
    enabled: bool = True


RoomSetupSnapshot = tuple[int | None, str | None, bool, tuple[tuple[int, str, bool, bool], ...]]


def room_setup_snapshot(
    room: TranslationRoom | None, members: list[TranslationRoomChannel],
) -> RoomSetupSnapshot:
    return (
        room.room_id if room else None,
        room.primary_language if room else None,
        room.enabled if room else False,
        tuple(sorted((m.channel_id, m.language, m.is_primary, m.enabled) for m in members)),
    )


@dataclass(slots=True)
class BridgeWebhook:
    guild_id: int
    channel_id: int
    webhook_id: int
    webhook_token: str = field(repr=False)


@dataclass(slots=True)
class BridgeMessageLink:
    guild_id: int
    origin_channel_id: int
    origin_message_id: int
    destination_channel_id: int
    part_index: int
    translated_message_id: int


@dataclass(frozen=True, slots=True)
class RoomDelivery:
    guild_id: int
    origin_channel_id: int
    origin_message_id: int
    destination_channel_id: int
    room_id: int
    language: str
    source_revision: str
    destination_revision: str
    state: str
    attempts: int
    available_at: float
    expected_parts: int = 0
    queued_at: float = 0

    @property
    def key(self) -> tuple[int, int, int, int]:
        return self.guild_id, self.origin_channel_id, self.origin_message_id, self.destination_channel_id


class LocalStore:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=10)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            with conn:
                yield conn
        finally:
            conn.close()

    def initialize_sync(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    name TEXT PRIMARY KEY
                );

                -- A pre-existing bidirectional schema is authoritative even when
                -- every room has since been deleted. Never replay legacy links.
                INSERT OR IGNORE INTO schema_migrations(name)
                    SELECT 'legacy_channel_mirrors'
                    WHERE EXISTS (
                        SELECT 1 FROM sqlite_master
                        WHERE type='table' AND name='translation_rooms'
                    );

                CREATE TABLE IF NOT EXISTS developer_guild_controls (
                    guild_id INTEGER PRIMARY KEY,
                    status TEXT NOT NULL CHECK(status IN ('paused', 'banned')),
                    reason TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS developer_audit (
                    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    actor_id INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS developer_audit_guild_idx
                    ON developer_audit(guild_id, audit_id DESC);

                CREATE TABLE IF NOT EXISTS guild_settings (
                    guild_id INTEGER PRIMARY KEY,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    default_target TEXT NOT NULL DEFAULT 'en',
                    reaction_enabled INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS channel_rules (
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    target_languages TEXT NOT NULL,
                    source_language TEXT,
                    translate_bots INTEGER NOT NULL DEFAULT 0,
                    reply_mode TEXT NOT NULL DEFAULT 'reply',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (guild_id, channel_id)
                );

                CREATE TABLE IF NOT EXISTS user_settings (
                    user_id INTEGER PRIMARY KEY,
                    preferred_language TEXT NOT NULL DEFAULT 'discord',
                    opt_out INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS usage_daily (
                    day TEXT NOT NULL,
                    guild_id INTEGER NOT NULL,
                    translations INTEGER NOT NULL DEFAULT 0,
                    characters INTEGER NOT NULL DEFAULT 0,
                    errors INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (day, guild_id)
                );

                CREATE TABLE IF NOT EXISTS translation_rooms (
                    room_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    primary_channel_id INTEGER NOT NULL,
                    primary_language TEXT NOT NULL DEFAULT 'en',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_by INTEGER,
                    updated_at TEXT NOT NULL,
                    UNIQUE(guild_id, primary_channel_id)
                );

                CREATE TABLE IF NOT EXISTS translation_room_channels (
                    room_id INTEGER NOT NULL,
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    language TEXT NOT NULL,
                    is_primary INTEGER NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (guild_id, channel_id),
                    UNIQUE(room_id, channel_id),
                    FOREIGN KEY(room_id) REFERENCES translation_rooms(room_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS translation_room_channels_room_idx
                    ON translation_room_channels(room_id, channel_id);

                CREATE TABLE IF NOT EXISTS room_language_roles (
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    role_id INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, channel_id),
                    UNIQUE (guild_id, role_id),
                    FOREIGN KEY (guild_id, channel_id)
                        REFERENCES translation_room_channels(guild_id, channel_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS room_access_revisions (
                    guild_id INTEGER PRIMARY KEY,
                    revision INTEGER NOT NULL
                );

                CREATE TRIGGER IF NOT EXISTS room_access_revision_insert
                    AFTER INSERT ON room_language_roles
                    
                    BEGIN
                        INSERT INTO room_access_revisions(guild_id, revision) VALUES(NEW.guild_id,1)
                        ON CONFLICT(guild_id) DO UPDATE SET revision=revision+1;
                    END;

                CREATE TRIGGER IF NOT EXISTS room_access_revision_delete
                    AFTER DELETE ON room_language_roles
                    
                    BEGIN
                        INSERT INTO room_access_revisions(guild_id, revision) VALUES(OLD.guild_id,1)
                        ON CONFLICT(guild_id) DO UPDATE SET revision=revision+1;
                    END;

                CREATE TRIGGER IF NOT EXISTS room_access_revision_update
                    AFTER UPDATE OF role_id ON room_language_roles
                    WHEN OLD.role_id<>NEW.role_id
                    BEGIN
                        INSERT INTO room_access_revisions(guild_id, revision) VALUES(NEW.guild_id,1)
                        ON CONFLICT(guild_id) DO UPDATE SET revision=revision+1;
                    END;

                CREATE TRIGGER IF NOT EXISTS room_language_role_invalidate
                    AFTER UPDATE OF language, enabled, room_id ON translation_room_channels
                    WHEN OLD.language<>NEW.language OR OLD.enabled<>NEW.enabled OR OLD.room_id<>NEW.room_id
                    BEGIN
                        DELETE FROM room_language_roles
                        WHERE guild_id=OLD.guild_id AND channel_id=OLD.channel_id;
                    END;

                CREATE TABLE IF NOT EXISTS bridge_webhooks (
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    webhook_id INTEGER NOT NULL,
                    webhook_token TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (guild_id, channel_id)
                );

                CREATE TABLE IF NOT EXISTS bridge_message_links (
                    guild_id INTEGER NOT NULL,
                    origin_channel_id INTEGER NOT NULL,
                    origin_message_id INTEGER NOT NULL,
                    destination_channel_id INTEGER NOT NULL,
                    part_index INTEGER NOT NULL,
                    translated_message_id INTEGER NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (
                        guild_id, origin_channel_id, origin_message_id,
                        destination_channel_id, part_index
                    ),
                    UNIQUE(guild_id, translated_message_id)
                );

                CREATE TABLE IF NOT EXISTS room_delivery_outbox (
                    guild_id INTEGER NOT NULL,
                    origin_channel_id INTEGER NOT NULL,
                    origin_message_id INTEGER NOT NULL,
                    destination_channel_id INTEGER NOT NULL,
                    room_id INTEGER NOT NULL,
                    language TEXT NOT NULL,
                    source_revision TEXT NOT NULL,
                    destination_revision TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending', 'sending', 'uncertain')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    available_at REAL NOT NULL DEFAULT 0,
                    expected_parts INTEGER NOT NULL DEFAULT 0,
                    queued_at REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY(guild_id, origin_channel_id, origin_message_id, destination_channel_id)
                );
                CREATE INDEX IF NOT EXISTS room_delivery_destination_idx
                    ON room_delivery_outbox(guild_id, destination_channel_id, origin_message_id);

                CREATE TABLE IF NOT EXISTS room_delivery_terminal (
                    guild_id INTEGER NOT NULL,
                    origin_channel_id INTEGER NOT NULL,
                    origin_message_id INTEGER NOT NULL,
                    destination_channel_id INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    PRIMARY KEY(guild_id, origin_channel_id, origin_message_id, destination_channel_id)
                );

                CREATE TABLE IF NOT EXISTS pending_room_edits (
                    guild_id INTEGER NOT NULL,
                    origin_channel_id INTEGER NOT NULL,
                    origin_message_id INTEGER NOT NULL,
                    room_scope TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (guild_id, origin_channel_id, origin_message_id)
                );

                CREATE TABLE IF NOT EXISTS pending_room_deletions (
                    guild_id INTEGER NOT NULL,
                    origin_channel_id INTEGER NOT NULL,
                    origin_message_id INTEGER NOT NULL,
                    delete_origin INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, origin_channel_id, origin_message_id)
                );

                CREATE INDEX IF NOT EXISTS bridge_message_links_origin_idx
                    ON bridge_message_links(guild_id, origin_channel_id, origin_message_id);
                CREATE INDEX IF NOT EXISTS bridge_message_links_translated_idx
                    ON bridge_message_links(guild_id, translated_message_id);
                """
            )
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(pending_room_edits)")}
            if "room_scope" not in columns:
                conn.execute("ALTER TABLE pending_room_edits ADD COLUMN room_scope TEXT NOT NULL DEFAULT ''")
            outbox_columns = {row["name"] for row in conn.execute("PRAGMA table_info(room_delivery_outbox)")}
            if "expected_parts" not in outbox_columns:
                # Older draft schemas did not distinguish prepared requests.
                conn.execute("UPDATE room_delivery_outbox SET state='uncertain' WHERE state='sending'")
                conn.execute("ALTER TABLE room_delivery_outbox ADD COLUMN expected_parts INTEGER NOT NULL DEFAULT 0")
            if "queued_at" not in outbox_columns:
                conn.execute("ALTER TABLE room_delivery_outbox ADD COLUMN queued_at REAL NOT NULL DEFAULT 0")
            conn.execute("UPDATE room_delivery_outbox SET queued_at=unixepoch() WHERE queued_at=0")
            if not conn.execute(
                "SELECT 1 FROM schema_migrations WHERE name='legacy_channel_mirrors'"
            ).fetchone():
                self._migrate_legacy_channel_mirrors(conn)
                conn.execute("INSERT INTO schema_migrations(name) VALUES('legacy_channel_mirrors')")

    def _migrate_legacy_channel_mirrors(self, conn: sqlite3.Connection) -> None:
        """Convert v1.2.x one-way mirrors into bidirectional translation rooms.

        The old source channel becomes the English primary channel. Each old
        destination becomes a room member using its configured target language.
        Initialization records completion in the same transaction as the schema
        and imported links. Legacy tables remain untouched for rollback.
        """
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='channel_mirrors'"
        ).fetchone()
        if not exists:
            return
        rows = conn.execute(
            """
            SELECT guild_id, source_channel_id, destination_channel_id,
                   target_language, enabled, created_by
            FROM channel_mirrors
            ORDER BY guild_id, source_channel_id, destination_channel_id
            """
        ).fetchall()
        if not rows:
            return

        migrated = 0
        for row in rows:
            guild_id = int(row["guild_id"])
            source_id = int(row["source_channel_id"])
            destination_id = int(row["destination_channel_id"])
            existing_source = conn.execute(
                "SELECT room_id FROM translation_room_channels WHERE guild_id=? AND channel_id=?",
                (guild_id, source_id),
            ).fetchone()
            if existing_source:
                room_id = int(existing_source["room_id"])
            else:
                cur = conn.execute(
                    """
                    INSERT INTO translation_rooms(
                        guild_id, primary_channel_id, primary_language, enabled, created_by, updated_at
                    ) VALUES(?,?,?,?,?,?)
                    """,
                    (
                        guild_id,
                        source_id,
                        "en",
                        int(bool(row["enabled"])),
                        int(row["created_by"]) if row["created_by"] is not None else None,
                        _now(),
                    ),
                )
                room_id = int(cur.lastrowid)
                conn.execute(
                    """
                    INSERT INTO translation_room_channels(
                        room_id, guild_id, channel_id, language, is_primary, enabled, updated_at
                    ) VALUES(?,?,?,?,1,1,?)
                    """,
                    (room_id, guild_id, source_id, "en", _now()),
                )

            existing_dest = conn.execute(
                "SELECT room_id FROM translation_room_channels WHERE guild_id=? AND channel_id=?",
                (guild_id, destination_id),
            ).fetchone()
            if existing_dest:
                if int(existing_dest["room_id"]) == room_id:
                    conn.execute(
                        """
                        UPDATE translation_room_channels
                        SET language=?, enabled=?, updated_at=?
                        WHERE guild_id=? AND channel_id=?
                        """,
                        (
                            str(row["target_language"] or "en"),
                            int(bool(row["enabled"])),
                            _now(),
                            guild_id,
                            destination_id,
                        ),
                    )
                continue

            conn.execute(
                """
                INSERT INTO translation_room_channels(
                    room_id, guild_id, channel_id, language, is_primary, enabled, updated_at
                ) VALUES(?,?,?,?,0,?,?)
                """,
                (
                    room_id,
                    guild_id,
                    destination_id,
                    str(row["target_language"] or "en"),
                    int(bool(row["enabled"])),
                    _now(),
                ),
            )
            migrated += 1

        if migrated:
            log.info("Migrated %d legacy channel mirror(s) into local translation rooms", migrated)

    async def initialize(self) -> None:
        await asyncio.to_thread(self.initialize_sync)

    # ---- Guild/user/passive rules -------------------------------------------------

    def get_guild_sync(self, guild_id: int) -> GuildSettings | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM guild_settings WHERE guild_id=?", (guild_id,)).fetchone()
        if not row:
            return None
        return GuildSettings(
            guild_id=int(row["guild_id"]),
            enabled=bool(row["enabled"]),
            default_target=str(row["default_target"]),
            reaction_enabled=bool(row["reaction_enabled"]),
        )

    def upsert_guild_sync(self, value: GuildSettings) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO guild_settings(guild_id, enabled, default_target, reaction_enabled, updated_at)
                VALUES(?,?,?,?,?)
                ON CONFLICT(guild_id) DO UPDATE SET
                    enabled=excluded.enabled,
                    default_target=excluded.default_target,
                    reaction_enabled=excluded.reaction_enabled,
                    updated_at=excluded.updated_at
                """,
                (value.guild_id, int(value.enabled), value.default_target, int(value.reaction_enabled), _now()),
            )

    def get_user_sync(self, user_id: int) -> UserSettings | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM user_settings WHERE user_id=?", (user_id,)).fetchone()
        if not row:
            return None
        return UserSettings(
            user_id=int(row["user_id"]),
            preferred_language=str(row["preferred_language"]),
            opt_out=bool(row["opt_out"]),
        )

    def upsert_user_sync(self, value: UserSettings) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO user_settings(user_id, preferred_language, opt_out, updated_at)
                VALUES(?,?,?,?)
                ON CONFLICT(user_id) DO UPDATE SET
                    preferred_language=excluded.preferred_language,
                    opt_out=excluded.opt_out,
                    updated_at=excluded.updated_at
                """,
                (value.user_id, value.preferred_language, int(value.opt_out), _now()),
            )

    def get_channel_rule_sync(self, guild_id: int, channel_id: int) -> ChannelRule | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM channel_rules WHERE guild_id=? AND channel_id=?",
                (guild_id, channel_id),
            ).fetchone()
        return _channel_from_sqlite(row) if row else None

    def list_channel_rules_sync(self, guild_id: int) -> list[ChannelRule]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM channel_rules WHERE guild_id=? ORDER BY channel_id", (guild_id,)
            ).fetchall()
        return [_channel_from_sqlite(row) for row in rows]

    def upsert_channel_rule_sync(self, value: ChannelRule) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO channel_rules(
                    guild_id, channel_id, enabled, target_languages, source_language,
                    translate_bots, reply_mode, updated_at
                ) VALUES(?,?,?,?,?,?,?,?)
                ON CONFLICT(guild_id, channel_id) DO UPDATE SET
                    enabled=excluded.enabled,
                    target_languages=excluded.target_languages,
                    source_language=excluded.source_language,
                    translate_bots=excluded.translate_bots,
                    reply_mode=excluded.reply_mode,
                    updated_at=excluded.updated_at
                """,
                (
                    value.guild_id,
                    value.channel_id,
                    int(value.enabled),
                    json.dumps(list(value.target_languages)),
                    value.source_language,
                    int(value.translate_bots),
                    value.reply_mode,
                    _now(),
                ),
            )

    def delete_channel_rule_sync(self, guild_id: int, channel_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM channel_rules WHERE guild_id=? AND channel_id=?", (guild_id, channel_id))

    # ---- Translation rooms ---------------------------------------------------------

    def link_translation_channel_sync(
        self, guild_id: int, source_channel_id: int, destination_channel_id: int,
        destination_language: str, created_by: int | None, primary_language: str | None = None,
    ) -> TranslationRoom:
        return self.link_translation_channels_sync(
            guild_id, source_channel_id, [(destination_channel_id, destination_language)],
            created_by, primary_language,
        )

    def link_translation_channels_sync(
        self, guild_id: int, source_channel_id: int, destinations: list[tuple[int, str]],
        created_by: int | None, primary_language: str | None = None,
        *, expected_snapshot: RoomSetupSnapshot | None = None,
        self_service_role: tuple[int, int] | None = None,
        expected_access_revision: int | None = None,
    ) -> TranslationRoom:
        """Apply a room configuration atomically, without moving existing members."""
        ids = [channel_id for channel_id, _ in destinations]
        if not ids or source_channel_id in ids or len(ids) != len(set(ids)):
            raise ValueError("Select distinct source and destination channels.")
        if self_service_role is not None and (
            expected_snapshot is None or expected_access_revision is None or self_service_role[0] not in ids
            or self_service_role[1] <= 0 or self_service_role[1] == guild_id
        ):
            raise ValueError("Self-service access requires a confirmed destination and a dedicated role.")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if self_service_role is not None and self._room_access_revision(conn, guild_id) != expected_access_revision:
                raise ValueError("Language access changed after preview. Run /setup again.")
            source = conn.execute(
                "SELECT * FROM translation_room_channels WHERE guild_id=? AND channel_id=?",
                (guild_id, source_channel_id),
            ).fetchone()
            if expected_snapshot is not None:
                room = None
                members = []
                if source is not None:
                    row = conn.execute(
                        "SELECT * FROM translation_rooms WHERE room_id=? AND guild_id=?",
                        (source["room_id"], guild_id),
                    ).fetchone()
                    if row is None:
                        raise ValueError("The room changed after preview. Run /setup again.")
                    room = _room_from_sqlite(row)
                    members = [_room_channel_from_sqlite(row) for row in conn.execute(
                        "SELECT * FROM translation_room_channels WHERE room_id=?",
                        (room.room_id,),
                    )]
                if room_setup_snapshot(room, members) != expected_snapshot:
                    raise ValueError("The room changed after preview. Run /setup again.")
                if conn.execute(
                    "SELECT 1 FROM developer_guild_controls WHERE guild_id=?",
                    (guild_id,),
                ).fetchone():
                    raise ValueError("ToffeeTranslate is unavailable in this server.")
            memberships = [
                conn.execute(
                    "SELECT * FROM translation_room_channels WHERE guild_id=? AND channel_id=?",
                    (guild_id, channel_id),
                ).fetchone() for channel_id in ids
            ]
            for member in memberships:
                if member is None:
                    continue
                if source is None or member["room_id"] != source["room_id"]:
                    raise ValueError("A destination channel already belongs to another translation room.")
                if member["is_primary"]:
                    raise ValueError("The primary channel cannot be re-added as a destination.")
            if source is not None:
                room_id = int(source["room_id"])
                if primary_language is not None:
                    if not source["is_primary"]:
                        raise ValueError("Select the existing primary channel to change its language.")
                    if source["language"] != primary_language:
                        conn.execute(
                            "UPDATE translation_rooms SET primary_language=?, updated_at=? WHERE room_id=?",
                            (primary_language, _now(), room_id),
                        )
                        conn.execute(
                            "UPDATE translation_room_channels SET language=?, updated_at=? WHERE guild_id=? AND channel_id=?",
                            (primary_language, _now(), guild_id, source_channel_id),
                        )
            else:
                language = primary_language or "en"
                cur = conn.execute(
                    """
                    INSERT INTO translation_rooms(
                        guild_id, primary_channel_id, primary_language, enabled, created_by, updated_at
                    ) VALUES(?,?,?,?,?,?)
                    """,
                    (guild_id, source_channel_id, language, 1, created_by, _now()),
                )
                room_id = int(cur.lastrowid)
                conn.execute(
                    """
                    INSERT INTO translation_room_channels(
                        room_id, guild_id, channel_id, language, is_primary, enabled, updated_at
                    ) VALUES(?,?,?,?,1,1,?)
                    """,
                    (room_id, guild_id, source_channel_id, language, _now()),
                )
            conn.executemany(
                """
                INSERT INTO translation_room_channels(
                    room_id, guild_id, channel_id, language, is_primary, enabled, updated_at
                ) VALUES(?,?,?,?,0,1,?)
                ON CONFLICT(guild_id, channel_id) DO UPDATE SET
                    language=excluded.language, enabled=1, updated_at=excluded.updated_at
                WHERE translation_room_channels.language<>excluded.language OR translation_room_channels.enabled<>1
                """,
                [(room_id, guild_id, channel_id, language, _now()) for channel_id, language in destinations],
            )
            if self_service_role is not None:
                channel_id, role_id = self_service_role
                conflict = conn.execute(
                    "SELECT channel_id FROM room_language_roles WHERE guild_id=? AND role_id=?",
                    (guild_id, role_id),
                ).fetchone()
                if conflict and conflict["channel_id"] != channel_id:
                    raise ValueError("That language role is already authorized for another channel.")
                conn.execute(
                    """
                    INSERT INTO room_language_roles(guild_id, channel_id, role_id) VALUES(?,?,?)
                    ON CONFLICT(guild_id, channel_id) DO UPDATE SET role_id=excluded.role_id
                    """,
                    (guild_id, channel_id, role_id),
                )
            row = conn.execute("SELECT * FROM translation_rooms WHERE room_id=?", (room_id,)).fetchone()
        assert row is not None
        return _room_from_sqlite(row)

    def list_room_language_roles_sync(self, guild_id: int, primary_id: int) -> list[tuple[int, str, int]]:
        """Return current opt-ins only, scoped to an active room and primary."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT c.channel_id, c.language, a.role_id FROM room_language_roles a
                JOIN translation_room_channels c ON c.guild_id=a.guild_id AND c.channel_id=a.channel_id
                JOIN translation_rooms r ON r.room_id=c.room_id AND r.guild_id=c.guild_id
                JOIN translation_room_channels p ON p.room_id=r.room_id AND p.channel_id=r.primary_channel_id
                LEFT JOIN guild_settings g ON g.guild_id=r.guild_id
                WHERE a.guild_id=? AND r.primary_channel_id=? AND r.enabled=1
                  AND p.enabled=1 AND p.is_primary=1 AND c.enabled=1 AND c.is_primary=0
                  AND COALESCE(g.enabled, 1)=1
                  AND NOT EXISTS (SELECT 1 FROM developer_guild_controls d WHERE d.guild_id=a.guild_id)
                ORDER BY c.channel_id
                """,
                (guild_id, primary_id),
            ).fetchall()
        return [(row["channel_id"], row["language"], row["role_id"]) for row in rows]

    @staticmethod
    def _room_access_revision(conn: sqlite3.Connection, guild_id: int) -> int:
        row = conn.execute("SELECT revision FROM room_access_revisions WHERE guild_id=?", (guild_id,)).fetchone()
        return int(row["revision"]) if row else 0

    def room_access_revision_sync(self, guild_id: int) -> int:
        with self._connect() as conn:
            return self._room_access_revision(conn, guild_id)

    def revoke_room_language_role_sync(self, guild_id: int, channel_id: int) -> bool:
        with self._connect() as conn:
            changed = conn.execute(
                "DELETE FROM room_language_roles WHERE guild_id=? AND channel_id=?",
                (guild_id, channel_id),
            ).rowcount > 0
            if not changed:
                # Explicit revocation also invalidates any pending grant preview.
                conn.execute(
                    "INSERT INTO room_access_revisions(guild_id, revision) VALUES(?,1) "
                    "ON CONFLICT(guild_id) DO UPDATE SET revision=revision+1", (guild_id,),
                )
            return changed

    def get_translation_room_for_channel_sync(self, guild_id: int, channel_id: int) -> TranslationRoom | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT r.* FROM translation_rooms r
                JOIN translation_room_channels c ON c.room_id=r.room_id
                WHERE c.guild_id=? AND c.channel_id=? AND c.enabled=1
                LIMIT 1
                """,
                (guild_id, channel_id),
            ).fetchone()
        return _room_from_sqlite(row) if row else None

    def room_route_active_sync(
        self, guild_id: int, origin_channel_id: int, destination_channel_id: int,
        room_id: int, language: str,
    ) -> bool:
        """Read current membership, never the routing cache, before a Discord mutation."""
        if origin_channel_id == destination_channel_id:
            return False
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT 1 FROM translation_rooms r
                JOIN translation_room_channels src ON src.room_id=r.room_id
                JOIN translation_room_channels dst ON dst.room_id=r.room_id
                LEFT JOIN guild_settings g ON g.guild_id=r.guild_id
                WHERE r.room_id=? AND r.guild_id=? AND r.enabled=1
                  AND src.guild_id=r.guild_id AND src.channel_id=? AND src.enabled=1
                  AND dst.guild_id=r.guild_id AND dst.channel_id=? AND dst.enabled=1
                  AND dst.language=? AND COALESCE(g.enabled, 1)=1
                  AND NOT EXISTS (SELECT 1 FROM developer_guild_controls c WHERE c.guild_id=r.guild_id)
                """,
                (room_id, guild_id, origin_channel_id, destination_channel_id, language),
            ).fetchone() is not None

    def get_translation_room_sync(self, room_id: int) -> TranslationRoom | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM translation_rooms WHERE room_id=?", (room_id,)).fetchone()
        return _room_from_sqlite(row) if row else None

    def list_translation_room_channels_sync(self, room_id: int) -> list[TranslationRoomChannel]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM translation_room_channels
                WHERE room_id=? AND enabled=1
                ORDER BY is_primary DESC, channel_id
                """,
                (room_id,),
            ).fetchall()
        return [_room_channel_from_sqlite(row) for row in rows]

    def list_translation_rooms_sync(
        self, guild_id: int, *, include_disabled: bool = False,
    ) -> list[tuple[TranslationRoom, list[TranslationRoomChannel]]]:
        with self._connect() as conn:
            conn.execute("BEGIN")
            room_rows = conn.execute(
                "SELECT * FROM translation_rooms WHERE guild_id=? ORDER BY room_id", (guild_id,)
            ).fetchall()
            result: list[tuple[TranslationRoom, list[TranslationRoomChannel]]] = []
            for room_row in room_rows:
                room = _room_from_sqlite(room_row)
                channel_rows = conn.execute(
                    """
                    SELECT * FROM translation_room_channels
                    WHERE room_id=? AND (enabled=1 OR ?)
                    ORDER BY is_primary DESC, channel_id
                    """,
                    (room.room_id, include_disabled),
                ).fetchall()
                result.append((room, [_room_channel_from_sqlite(row) for row in channel_rows]))
        return result

    def set_translation_room_channel_language_sync(self, guild_id: int, channel_id: int, language: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT room_id, is_primary, language FROM translation_room_channels WHERE guild_id=? AND channel_id=?",
                (guild_id, channel_id),
            ).fetchone()
            if not row:
                return False
            if row["language"] == language:
                return True
            if row["is_primary"]:
                conn.execute(
                    "UPDATE translation_rooms SET primary_language=?, updated_at=? WHERE room_id=?",
                    (language, _now(), row["room_id"]),
                )
            conn.execute(
                """
                UPDATE translation_room_channels SET language=?, updated_at=?
                WHERE guild_id=? AND channel_id=?
                """,
                (language, _now(), guild_id, channel_id),
            )
            return True

    def remove_translation_room_channel_sync(self, guild_id: int, channel_id: int) -> str:
        """Remove a satellite channel; return 'removed', 'primary', or 'missing'."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT room_id, is_primary FROM translation_room_channels WHERE guild_id=? AND channel_id=?",
                (guild_id, channel_id),
            ).fetchone()
            if not row:
                return "missing"
            if bool(row["is_primary"]):
                return "primary"
            room_id = int(row["room_id"])
            conn.execute(
                "DELETE FROM translation_room_channels WHERE guild_id=? AND channel_id=?",
                (guild_id, channel_id),
            )
            count = conn.execute(
                "SELECT COUNT(*) AS n FROM translation_room_channels WHERE room_id=?", (room_id,)
            ).fetchone()
            if count and int(count["n"]) <= 1:
                conn.execute("DELETE FROM translation_rooms WHERE room_id=?", (room_id,))
            return "removed"

    def delete_translation_room_for_channel_sync(self, guild_id: int, channel_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT room_id FROM translation_room_channels WHERE guild_id=? AND channel_id=?",
                (guild_id, channel_id),
            ).fetchone()
            if not row:
                return False
            room_id = int(row["room_id"])
            conn.execute("DELETE FROM translation_rooms WHERE room_id=?", (room_id,))
            return True

    # ---- Webhook credentials -------------------------------------------------------

    def get_bridge_webhook_sync(self, guild_id: int, channel_id: int) -> BridgeWebhook | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM bridge_webhooks WHERE guild_id=? AND channel_id=?",
                (guild_id, channel_id),
            ).fetchone()
        return _webhook_from_sqlite(row) if row else None

    def upsert_bridge_webhook_sync(self, value: BridgeWebhook) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO bridge_webhooks(guild_id, channel_id, webhook_id, webhook_token, updated_at)
                VALUES(?,?,?,?,?)
                ON CONFLICT(guild_id, channel_id) DO UPDATE SET
                    webhook_id=excluded.webhook_id,
                    webhook_token=excluded.webhook_token,
                    updated_at=excluded.updated_at
                """,
                (value.guild_id, value.channel_id, value.webhook_id, value.webhook_token, _now()),
            )

    def delete_bridge_webhook_sync(self, guild_id: int, channel_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM bridge_webhooks WHERE guild_id=? AND channel_id=?", (guild_id, channel_id))

    # ---- Mirrored message identity/linking ----------------------------------------

    def enqueue_room_deliveries_sync(self, guild_id: int, origin_channel_id: int, origin_message_id: int) -> int:
        """Capture current destination scope once; never add newly linked destinations on retry."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            # Repeated gateway events must not expand a partially delivered original's scope.
            key = (guild_id, origin_channel_id, origin_message_id)
            if conn.execute(
                """
                SELECT 1 FROM room_delivery_outbox WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=?
                UNION ALL
                SELECT 1 FROM bridge_message_links WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=?
                UNION ALL
                SELECT 1 FROM pending_room_deletions WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=?
                UNION ALL
                SELECT 1 FROM room_delivery_terminal WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=?
                LIMIT 1
                """,
                (*key, *key, *key, *key),
            ).fetchone():
                return 0
            cursor = conn.execute(
                """
                INSERT INTO room_delivery_outbox(
                    guild_id, origin_channel_id, origin_message_id, destination_channel_id,
                    room_id, language, source_revision, destination_revision, queued_at
                )
                SELECT r.guild_id, src.channel_id, ?, dst.channel_id, r.room_id,
                       dst.language, src.updated_at, dst.updated_at, unixepoch()
                FROM translation_rooms r
                JOIN translation_room_channels src ON src.room_id=r.room_id
                JOIN translation_room_channels dst ON dst.room_id=r.room_id
                LEFT JOIN guild_settings g ON g.guild_id=r.guild_id
                WHERE r.guild_id=? AND r.enabled=1
                  AND src.guild_id=r.guild_id AND src.channel_id=? AND src.enabled=1
                  AND dst.guild_id=r.guild_id AND dst.channel_id<>src.channel_id AND dst.enabled=1
                  AND COALESCE(g.enabled, 1)=1
                  AND NOT EXISTS (SELECT 1 FROM developer_guild_controls c WHERE c.guild_id=r.guild_id)
                """,
                (origin_message_id, guild_id, origin_channel_id),
            )
            return cursor.rowcount

    def list_room_deliveries_sync(self) -> list[RoomDelivery]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM room_delivery_outbox ORDER BY guild_id, destination_channel_id, origin_message_id"
            ).fetchall()
            return [RoomDelivery(**dict(row)) for row in rows]

    @staticmethod
    def _delivery_scope_matches(conn: sqlite3.Connection, delivery: RoomDelivery) -> bool:
        return conn.execute(
            """
            SELECT 1 FROM translation_rooms r
            JOIN translation_room_channels src ON src.room_id=r.room_id
            JOIN translation_room_channels dst ON dst.room_id=r.room_id
            WHERE r.guild_id=? AND r.room_id=?
              AND src.guild_id=r.guild_id AND src.channel_id=? AND src.enabled=1 AND src.updated_at=?
              AND dst.guild_id=r.guild_id AND dst.channel_id=? AND dst.enabled=1 AND dst.updated_at=?
              AND dst.language=?
            """,
            (delivery.guild_id, delivery.room_id, delivery.origin_channel_id, delivery.source_revision,
             delivery.destination_channel_id, delivery.destination_revision, delivery.language),
        ).fetchone() is not None

    def ready_room_deliveries_sync(self, now: float, limit: int = 32) -> list[RoomDelivery]:
        """Return independent pending heads; prune obsolete unsent scopes."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                """
                SELECT q.* FROM room_delivery_outbox q
                WHERE q.state='pending' AND q.available_at<=?
                  AND NOT EXISTS (SELECT 1 FROM developer_guild_controls c WHERE c.guild_id=q.guild_id)
                  AND NOT EXISTS (SELECT 1 FROM guild_settings g WHERE g.guild_id=q.guild_id AND g.enabled=0)
                  AND NOT EXISTS (SELECT 1 FROM translation_rooms r WHERE r.room_id=q.room_id AND r.enabled=0)
                  AND NOT EXISTS (
                      SELECT 1 FROM room_delivery_outbox older
                      WHERE older.guild_id=q.guild_id AND older.destination_channel_id=q.destination_channel_id
                        AND older.origin_message_id<q.origin_message_id
                  )
                ORDER BY q.origin_message_id LIMIT ?
                """, (now, limit),
            ).fetchall()
            ready = []
            for row in rows:
                delivery = RoomDelivery(**dict(row))
                if not self._delivery_scope_matches(conn, delivery):
                    conn.execute(
                        """
                        DELETE FROM room_delivery_outbox WHERE guild_id=? AND origin_channel_id=?
                          AND origin_message_id=? AND destination_channel_id=? AND state='pending'
                        """, delivery.key,
                    )
                    continue
                if conn.execute(
                    """
                    SELECT 1 FROM translation_rooms r
                    LEFT JOIN guild_settings g ON g.guild_id=r.guild_id
                    WHERE r.room_id=? AND r.enabled=1 AND COALESCE(g.enabled,1)=1
                      AND NOT EXISTS (SELECT 1 FROM developer_guild_controls c WHERE c.guild_id=r.guild_id)
                    """, (delivery.room_id,),
                ).fetchone():
                    ready.append(delivery)
            return ready

    def defer_room_delivery_sync(self, key: tuple[int, int, int, int], now: float) -> bool:
        """Back off an unsent item without recording a Discord send claim."""
        with self._connect() as conn:
            return conn.execute(
                """
                UPDATE room_delivery_outbox SET available_at=? + MIN(60, 1 << MIN(attempts, 6)),
                    attempts=attempts+1
                WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=? AND destination_channel_id=?
                  AND state='pending'
                """, (now, *key),
            ).rowcount == 1

    def cancel_pending_room_deliveries_sync(self, key: tuple[int, int, int], destination_channel_id: int | None = None) -> bool:
        """Cancel only unsent work; return whether any unresolved claims remain."""
        with self._connect() as conn:
            clause = "guild_id=? AND origin_channel_id=? AND origin_message_id=?"
            values = key
            if destination_channel_id is not None:
                clause += " AND destination_channel_id=?"
                values = (*key, destination_channel_id)
            conn.execute(f"DELETE FROM room_delivery_outbox WHERE {clause} AND state='pending'", values)
            return conn.execute(f"SELECT 1 FROM room_delivery_outbox WHERE {clause} LIMIT 1", values).fetchone() is not None

    def room_delivery_scope_active_sync(self, delivery: RoomDelivery) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM room_delivery_outbox WHERE guild_id=? AND origin_channel_id=?
                  AND origin_message_id=? AND destination_channel_id=? AND state='sending'
                """, delivery.key,
            ).fetchone()
            if not row or not self._delivery_scope_matches(conn, delivery):
                return False
            return conn.execute(
                """
                SELECT 1 FROM translation_rooms r
                LEFT JOIN guild_settings g ON g.guild_id=r.guild_id
                WHERE r.room_id=? AND r.enabled=1 AND COALESCE(g.enabled,1)=1
                  AND NOT EXISTS (SELECT 1 FROM developer_guild_controls c WHERE c.guild_id=r.guild_id)
                  AND NOT EXISTS (
                      SELECT 1 FROM pending_room_deletions d WHERE d.guild_id=?
                        AND d.origin_channel_id=? AND d.origin_message_id=?
                  )
                """, (delivery.room_id, *delivery.key[:3]),
            ).fetchone() is not None

    def has_room_deliveries_sync(self, key: tuple[int, int, int], destination_channel_id: int | None = None) -> bool:
        with self._connect() as conn:
            clause = "guild_id=? AND origin_channel_id=? AND origin_message_id=?"
            values = key
            if destination_channel_id is not None:
                clause += " AND destination_channel_id=?"
                values = (*key, destination_channel_id)
            return conn.execute(f"SELECT 1 FROM room_delivery_outbox WHERE {clause} LIMIT 1", values).fetchone() is not None

    def prepare_room_delivery_parts_sync(self, key: tuple[int, int, int, int], total: int) -> bool:
        if total < 1:
            raise ValueError("Expected at least one message part.")
        with self._connect() as conn:
            return conn.execute(
                """
                UPDATE room_delivery_outbox SET expected_parts=?
                WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=? AND destination_channel_id=?
                  AND state='sending' AND (expected_parts=0 OR expected_parts=?)
                """, (total, *key, total),
            ).rowcount == 1

    def acknowledge_room_delivery_part_sync(self, key: tuple[int, int, int, int], index: int, message_id: int) -> bool:
        """Immediately commit each returned Discord ID; never overwrite a different part."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT expected_parts FROM room_delivery_outbox
                WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=? AND destination_channel_id=?
                  AND state='sending'
                """, key,
            ).fetchone()
            if row is None or not 0 <= index < row["expected_parts"]:
                return False
            existing = conn.execute(
                """
                SELECT part_index, translated_message_id FROM bridge_message_links
                WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=? AND destination_channel_id=?
                ORDER BY part_index
                """, key,
            ).fetchall()
            if index < len(existing):
                return existing[index]["part_index"] == index and existing[index]["translated_message_id"] == message_id
            if index != len(existing):
                return False
            conn.execute(
                """
                INSERT INTO bridge_message_links(guild_id, origin_channel_id, origin_message_id,
                    destination_channel_id, part_index, translated_message_id, updated_at)
                VALUES(?,?,?,?,?,?,?)
                """, (*key, index, message_id, _now()),
            )
            return True

    @staticmethod
    def _delivery_fully_acknowledged(conn: sqlite3.Connection, delivery: RoomDelivery) -> bool:
        if delivery.expected_parts <= 0:
            return False
        rows = conn.execute(
            """
            SELECT part_index FROM bridge_message_links
            WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=? AND destination_channel_id=?
            ORDER BY part_index
            """, delivery.key,
        ).fetchall()
        return [row["part_index"] for row in rows] == list(range(delivery.expected_parts))

    def finish_mapped_room_delivery_sync(self, key: tuple[int, int, int, int]) -> bool:
        """Finalize only a completely acknowledged claim, including restart recovery."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT * FROM room_delivery_outbox
                WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=? AND destination_channel_id=?
                  AND state IN ('sending','uncertain')
                """, key,
            ).fetchone()
            if row is None:
                return False
            delivery = RoomDelivery(**dict(row))
            if not self._delivery_fully_acknowledged(conn, delivery):
                return False
            if not self._delivery_scope_matches(conn, delivery) and not conn.execute(
                "SELECT 1 FROM pending_room_deletions WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=?",
                key[:3],
            ).fetchone():
                return False
            conn.execute(
                """
                DELETE FROM room_delivery_outbox
                WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=? AND destination_channel_id=?
                """, key,
            )
            return True

    def claim_room_delivery_sync(self, guild_id: int, destination_channel_id: int, now: float,
                                 expected_key: tuple[int, int, int, int] | None = None) -> RoomDelivery | None:
        """Atomically claim the oldest known outstanding delivery for one destination.

        Claim immediately before an external send, not while translating. Sending
        and uncertain rows block younger deliveries until reconciled.
        """
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            while True:
                row = conn.execute(
                    """
                    SELECT * FROM room_delivery_outbox
                    WHERE guild_id=? AND destination_channel_id=?
                    ORDER BY origin_message_id LIMIT 1
                    """,
                    (guild_id, destination_channel_id),
                ).fetchone()
                if row is None:
                    return None
                delivery = RoomDelivery(**dict(row))
                if delivery.state != "pending":
                    return None
                if not self._delivery_scope_matches(conn, delivery) or conn.execute(
                    """
                    SELECT 1 FROM pending_room_deletions
                    WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=?
                    """,
                    delivery.key[:3],
                ).fetchone():
                    conn.execute(
                        """
                        DELETE FROM room_delivery_outbox WHERE guild_id=? AND origin_channel_id=?
                            AND origin_message_id=? AND destination_channel_id=?
                        """, delivery.key,
                    )
                    continue
                if delivery.queued_at and delivery.queued_at <= now - ROOM_DELIVERY_MAX_AGE_SECONDS:
                    self._terminal_room_delivery(conn, delivery, "retry_window_expired")
                    continue
                if expected_key is not None and delivery.key != expected_key:
                    return None
                if delivery.available_at > now:
                    return None
                if not conn.execute(
                    """
                    SELECT 1 FROM translation_rooms r
                    LEFT JOIN guild_settings g ON g.guild_id=r.guild_id
                    WHERE r.room_id=? AND r.guild_id=? AND r.enabled=1 AND COALESCE(g.enabled,1)=1
                      AND NOT EXISTS (SELECT 1 FROM developer_guild_controls c WHERE c.guild_id=r.guild_id)
                    """,
                    (delivery.room_id, delivery.guild_id),
                ).fetchone():
                    return None
                row = conn.execute(
                    """
                    UPDATE room_delivery_outbox SET state='sending', attempts=attempts+1
                    WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=? AND destination_channel_id=?
                    RETURNING *
                    """, delivery.key,
                ).fetchone()
                return RoomDelivery(**dict(row))

    def retry_room_delivery_sync(self, key: tuple[int, int, int, int], available_at: float) -> bool:
        """Only call for a proven no-send outcome or explicit rejection."""
        with self._connect() as conn:
            return conn.execute(
                """
                UPDATE room_delivery_outbox SET state='pending', available_at=?, expected_parts=0
                WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=? AND destination_channel_id=?
                  AND state='sending'
                  AND NOT EXISTS (
                      SELECT 1 FROM bridge_message_links l WHERE l.guild_id=room_delivery_outbox.guild_id
                        AND l.origin_channel_id=room_delivery_outbox.origin_channel_id
                        AND l.origin_message_id=room_delivery_outbox.origin_message_id
                        AND l.destination_channel_id=room_delivery_outbox.destination_channel_id
                  )
                """, (available_at, *key),
            ).rowcount == 1

    def mark_room_delivery_uncertain_sync(self, key: tuple[int, int, int, int]) -> bool:
        with self._connect() as conn:
            return conn.execute(
                """
                UPDATE room_delivery_outbox SET state='uncertain'
                WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=? AND destination_channel_id=?
                  AND state='sending'
                """, key,
            ).rowcount == 1

    def recover_room_delivery_claims_sync(self) -> int:
        """Recover claims before starting workers; retry only provably unsent claims."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            # prepare_room_delivery_parts is committed before the first webhook
            # request. A zero count and no receipts prove no send was attempted.
            conn.execute(
                """
                UPDATE room_delivery_outbox SET state='pending', available_at=0
                WHERE state='sending' AND expected_parts=0
                  AND NOT EXISTS (
                      SELECT 1 FROM bridge_message_links l WHERE l.guild_id=room_delivery_outbox.guild_id
                        AND l.origin_channel_id=room_delivery_outbox.origin_channel_id
                        AND l.origin_message_id=room_delivery_outbox.origin_message_id
                        AND l.destination_channel_id=room_delivery_outbox.destination_channel_id
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM pending_room_deletions d WHERE d.guild_id=room_delivery_outbox.guild_id
                        AND d.origin_channel_id=room_delivery_outbox.origin_channel_id
                        AND d.origin_message_id=room_delivery_outbox.origin_message_id
                  )
                """
            )
            return conn.execute("UPDATE room_delivery_outbox SET state='uncertain' WHERE state='sending'").rowcount

    @staticmethod
    def _terminal_room_delivery(conn: sqlite3.Connection, delivery: RoomDelivery, reason: str) -> None:
        # Keep a durable ID-only tombstone. An old gateway event or edit must not
        # recreate a destination whose previous send may have succeeded.
        conn.execute(
            """
            INSERT OR IGNORE INTO room_delivery_terminal
                (guild_id, origin_channel_id, origin_message_id, destination_channel_id, reason, recorded_at)
            VALUES(?,?,?,?,?,?)
            """, (*delivery.key, reason, _now()),
        )
        conn.execute(
            """
            DELETE FROM room_delivery_outbox WHERE guild_id=? AND origin_channel_id=?
              AND origin_message_id=? AND destination_channel_id=?
            """, delivery.key,
        )

    def reconcile_room_deliveries_sync(self, now: float) -> tuple[int, int]:
        """Resolve uncertain and expired unsent work without human intervention.

        Only durable complete receipts establish success. Missing response IDs
        cannot be inferred safely. Retire those attempts without resending,
        keeping acknowledged mappings for deletion and preventing later replay.
        Never touch an active sending claim.
        """
        completed = retired = 0
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                """
                SELECT * FROM room_delivery_outbox
                WHERE state='uncertain'
                   OR (state='pending' AND queued_at>0 AND queued_at<=?)
                """, (now - ROOM_DELIVERY_MAX_AGE_SECONDS,),
            ).fetchall()
            for row in rows:
                delivery = RoomDelivery(**dict(row))
                if delivery.state == "uncertain" and self._delivery_fully_acknowledged(conn, delivery):
                    deleting = conn.execute(
                        "SELECT 1 FROM pending_room_deletions WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=?",
                        delivery.key[:3],
                    ).fetchone()
                    if deleting or self._delivery_scope_matches(conn, delivery):
                        conn.execute(
                            """
                            DELETE FROM room_delivery_outbox WHERE guild_id=? AND origin_channel_id=?
                              AND origin_message_id=? AND destination_channel_id=?
                            """, delivery.key,
                        )
                        completed += 1
                        continue
                reason = "unknown_send_outcome" if delivery.state == "uncertain" else "retry_window_expired"
                self._terminal_room_delivery(conn, delivery, reason)
                retired += 1
        return completed, retired

    def terminal_room_destinations_sync(self, key: tuple[int, int, int]) -> set[int]:
        with self._connect() as conn:
            return {row[0] for row in conn.execute(
                """
                SELECT destination_channel_id FROM room_delivery_terminal
                WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=?
                """, key,
            )}

    def confirm_room_delivery_sync(self, key: tuple[int, int, int, int], translated_ids: list[int]) -> bool:
        """Atomically map verified Discord IDs and finish the claim; never infer success."""
        if not translated_ids or len(set(translated_ids)) != len(translated_ids):
            raise ValueError("A delivery requires unique confirmed message IDs.")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT state FROM room_delivery_outbox
                WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=? AND destination_channel_id=?
                """, key,
            ).fetchone()
            if row is None or row["state"] not in ("sending", "uncertain"):
                return False
            conn.executemany(
                """
                INSERT INTO bridge_message_links(guild_id, origin_channel_id, origin_message_id,
                    destination_channel_id, part_index, translated_message_id, updated_at)
                VALUES(?,?,?,?,?,?,?)
                """,
                [(*key, index, message_id, _now()) for index, message_id in enumerate(translated_ids)],
            )
            conn.execute(
                """
                DELETE FROM room_delivery_outbox
                WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=? AND destination_channel_id=?
                """, key,
            )
            return True

    def replace_bridge_message_links_sync(
        self,
        guild_id: int,
        origin_channel_id: int,
        origin_message_id: int,
        destination_channel_id: int,
        translated_message_ids: list[int],
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                DELETE FROM bridge_message_links
                WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=? AND destination_channel_id=?
                """,
                (guild_id, origin_channel_id, origin_message_id, destination_channel_id),
            )
            for index, translated_message_id in enumerate(translated_message_ids):
                conn.execute(
                    """
                    INSERT INTO bridge_message_links(
                        guild_id, origin_channel_id, origin_message_id, destination_channel_id,
                        part_index, translated_message_id, updated_at
                    ) VALUES(?,?,?,?,?,?,?)
                    """,
                    (
                        guild_id,
                        origin_channel_id,
                        origin_message_id,
                        destination_channel_id,
                        index,
                        translated_message_id,
                        _now(),
                    ),
                )

    def get_bridge_message_links_sync(
        self, guild_id: int, origin_channel_id: int, origin_message_id: int
    ) -> list[BridgeMessageLink]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM bridge_message_links
                WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=?
                ORDER BY destination_channel_id, part_index
                """,
                (guild_id, origin_channel_id, origin_message_id),
            ).fetchall()
        return [_bridge_link_from_sqlite(row) for row in rows]

    def get_bridge_message_links_for_destination_sync(
        self,
        guild_id: int,
        origin_channel_id: int,
        origin_message_id: int,
        destination_channel_id: int,
    ) -> list[BridgeMessageLink]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM bridge_message_links
                WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=? AND destination_channel_id=?
                ORDER BY part_index
                """,
                (guild_id, origin_channel_id, origin_message_id, destination_channel_id),
            ).fetchall()
        return [_bridge_link_from_sqlite(row) for row in rows]

    def get_bridge_origin_for_translated_sync(
        self, guild_id: int, translated_message_id: int
    ) -> BridgeMessageLink | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM bridge_message_links
                WHERE guild_id=? AND translated_message_id=?
                LIMIT 1
                """,
                (guild_id, translated_message_id),
            ).fetchone()
        return _bridge_link_from_sqlite(row) if row else None

    def delete_bridge_message_links_sync(
        self, guild_id: int, origin_channel_id: int, origin_message_id: int
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                DELETE FROM bridge_message_links
                WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=?
                """,
                (guild_id, origin_channel_id, origin_message_id),
            )

    @staticmethod
    def _room_edit_scope(conn: sqlite3.Connection, guild_id: int, origin_channel_id: int) -> str:
        rows = conn.execute(
            """
            SELECT r.room_id, dst.channel_id, dst.language, dst.updated_at
            FROM translation_rooms r
            JOIN translation_room_channels src ON src.room_id=r.room_id
            JOIN translation_room_channels dst ON dst.room_id=r.room_id
            WHERE r.guild_id=? AND src.guild_id=r.guild_id AND src.channel_id=? AND src.enabled=1
              AND dst.guild_id=r.guild_id AND dst.enabled=1
            ORDER BY dst.channel_id
            """,
            (guild_id, origin_channel_id),
        ).fetchall()
        return json.dumps([tuple(row) for row in rows], separators=(",", ":")) if rows else ""

    def mark_pending_room_edit_sync(self, guild_id: int, origin_channel_id: int, origin_message_id: int) -> bool:
        key = (guild_id, origin_channel_id, origin_message_id)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            scope = self._room_edit_scope(conn, guild_id, origin_channel_id)
            if not scope:
                return False
            conn.execute(
                """
                INSERT INTO pending_room_edits(guild_id, origin_channel_id, origin_message_id, room_scope)
                SELECT ?,?,?,? WHERE NOT EXISTS (
                    SELECT 1 FROM pending_room_deletions
                    WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=?
                )
                ON CONFLICT(guild_id, origin_channel_id, origin_message_id)
                DO UPDATE SET room_scope=excluded.room_scope
                """,
                (*key, scope, *key),
            )
            return conn.execute(
                "SELECT 1 FROM pending_room_edits WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=?",
                key,
            ).fetchone() is not None

    def pending_room_edit_scope_matches_sync(self, guild_id: int, origin_channel_id: int, origin_message_id: int) -> bool:
        with self._connect() as conn:
            conn.execute("BEGIN")
            row = conn.execute(
                "SELECT room_scope FROM pending_room_edits WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=?",
                (guild_id, origin_channel_id, origin_message_id),
            ).fetchone()
            return bool(row and row["room_scope"] and row["room_scope"] == self._room_edit_scope(
                conn, guild_id, origin_channel_id,
            ))

    def has_pending_room_edit_sync(self, guild_id: int, origin_channel_id: int, origin_message_id: int) -> bool:
        with self._connect() as conn:
            return conn.execute(
                "SELECT 1 FROM pending_room_edits WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=?",
                (guild_id, origin_channel_id, origin_message_id),
            ).fetchone() is not None

    def list_pending_room_edits_sync(self) -> list[tuple[int, int, int]]:
        with self._connect() as conn:
            return [tuple(row) for row in conn.execute(
                "SELECT guild_id, origin_channel_id, origin_message_id FROM pending_room_edits ORDER BY origin_message_id"
            ).fetchall()]

    def finish_pending_room_edit_sync(self, guild_id: int, origin_channel_id: int, origin_message_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM pending_room_edits WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=?",
                (guild_id, origin_channel_id, origin_message_id),
            )

    def mark_pending_room_deletion_sync(
        self, guild_id: int, origin_channel_id: int, origin_message_id: int, delete_origin: bool
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO pending_room_deletions VALUES(?,?,?,?)
                ON CONFLICT(guild_id, origin_channel_id, origin_message_id)
                DO UPDATE SET delete_origin=MAX(delete_origin, excluded.delete_origin)
                """,
                (guild_id, origin_channel_id, origin_message_id, int(delete_origin)),
            )
            conn.execute(
                "DELETE FROM pending_room_edits WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=?",
                (guild_id, origin_channel_id, origin_message_id),
            )
            # Do not discard a claim that might already have reached Discord.
            conn.execute(
                """
                DELETE FROM room_delivery_outbox WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=?
                  AND state='pending'
                """, (guild_id, origin_channel_id, origin_message_id),
            )

    def has_pending_room_deletion_sync(self, guild_id: int, origin_channel_id: int, origin_message_id: int) -> bool:
        with self._connect() as conn:
            return conn.execute(
                "SELECT 1 FROM pending_room_deletions WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=?",
                (guild_id, origin_channel_id, origin_message_id),
            ).fetchone() is not None

    def list_pending_room_deletions_sync(self) -> list[tuple[int, int, int, bool]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT guild_id, origin_channel_id, origin_message_id, delete_origin FROM pending_room_deletions"
            ).fetchall()
        return [(row[0], row[1], row[2], bool(row[3])) for row in rows]

    def finish_pending_room_deletion_sync(self, guild_id: int, origin_channel_id: int, origin_message_id: int) -> None:
        key = (guild_id, origin_channel_id, origin_message_id)
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM bridge_message_links WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=?",
                key,
            )
            conn.execute(
                "DELETE FROM pending_room_deletions WHERE guild_id=? AND origin_channel_id=? AND origin_message_id=?",
                key,
            )

    def delete_bridge_link_by_translated_sync(self, guild_id: int, translated_message_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM bridge_message_links WHERE guild_id=? AND translated_message_id=?",
                (guild_id, translated_message_id),
            )

    # ---- Usage --------------------------------------------------------------------

    def record_usage_sync(self, guild_id: int, translations: int, characters: int, errors: int) -> None:
        day = datetime.now(UTC).date().isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO usage_daily(day, guild_id, translations, characters, errors, updated_at)
                VALUES(?,?,?,?,?,?)
                ON CONFLICT(day, guild_id) DO UPDATE SET
                    translations=translations + excluded.translations,
                    characters=characters + excluded.characters,
                    errors=errors + excluded.errors,
                    updated_at=excluded.updated_at
                """,
                (day, guild_id, translations, characters, errors, _now()),
            )

    # ---- Developer access (independent of guild administrator settings) ---------

    def list_developer_controls_sync(self) -> dict[int, str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT guild_id, status FROM developer_guild_controls").fetchall()
        return {int(row["guild_id"]): str(row["status"]) for row in rows}

    def set_developer_control_sync(
        self, guild_id: int, status: str, actor_id: int, reason: str = ""
    ) -> None:
        if status not in {"active", "paused", "banned"}:
            raise ValueError("Invalid developer guild status")
        with self._connect() as conn:
            if status == "active":
                conn.execute("DELETE FROM developer_guild_controls WHERE guild_id=?", (guild_id,))
            else:
                conn.execute(
                    """INSERT INTO developer_guild_controls(guild_id, status, reason, updated_at)
                    VALUES(?,?,?,?) ON CONFLICT(guild_id) DO UPDATE SET
                    status=excluded.status, reason=excluded.reason, updated_at=excluded.updated_at""",
                    (guild_id, status, reason[:500], _now()),
                )
            conn.execute(
                "INSERT INTO developer_audit(guild_id, actor_id, action, reason, created_at) VALUES(?,?,?,?,?)",
                (guild_id, actor_id, status, reason[:500], _now()),
            )

    def record_developer_action_sync(
        self, guild_id: int, actor_id: int, action: str, reason: str = ""
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO developer_audit(guild_id, actor_id, action, reason, created_at) VALUES(?,?,?,?,?)",
                (guild_id, actor_id, action, reason[:500], _now()),
            )

    def list_developer_audit_sync(self, guild_id: int, limit: int = 10) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT actor_id, action, reason, created_at FROM developer_audit
                WHERE guild_id=? ORDER BY audit_id DESC LIMIT ?""",
                (guild_id, max(1, min(limit, 20))),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_usage_sync(self, guild_id: int, days: int = 30) -> dict[str, int]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(translations),0) translations,
                       COALESCE(SUM(characters),0) characters,
                       COALESCE(SUM(errors),0) errors
                FROM usage_daily
                WHERE guild_id=? AND day >= date('now', ?)
                """,
                (guild_id, f"-{max(1, days)-1} days"),
            ).fetchone()
        return {
            "translations": int(row["translations"]),
            "characters": int(row["characters"]),
            "errors": int(row["errors"]),
        }


class StateStore:
    """SQLite-only state store.

    Configuration, message IDs, webhook credentials, and aggregate counters are
    kept locally. Message content and attachment bytes are never persisted.
    """

    def __init__(self, local: LocalStore, default_user: str, default_guild: str, cache_ttl: int):
        self.local = local
        self.remote = None  # retained only for compatibility with older extensions
        self.default_user = default_user
        self.default_guild = default_guild
        self.guild_cache: TTLCache[int, GuildSettings] = TTLCache(500, cache_ttl)
        self.user_cache: TTLCache[int, UserSettings] = TTLCache(5000, cache_ttl)
        self.channel_cache: TTLCache[tuple[int, int], ChannelRule | bool] = TTLCache(5000, cache_ttl)
        self.room_cache: TTLCache[tuple[int, int], TranslationRoom | bool] = TTLCache(5000, cache_ttl)

    async def initialize(self) -> None:
        await self.local.initialize()
        log.info("Local SQLite state initialized at %s", self.local.path)

    async def get_guild(self, guild_id: int) -> GuildSettings:
        cached = self.guild_cache.get(guild_id)
        if cached:
            return cached
        value = await asyncio.to_thread(self.local.get_guild_sync, guild_id)
        value = value or GuildSettings(guild_id=guild_id, default_target=self.default_guild)
        self.guild_cache.set(guild_id, value)
        return value

    async def save_guild(self, value: GuildSettings) -> None:
        await asyncio.to_thread(self.local.upsert_guild_sync, value)
        self.guild_cache.set(value.guild_id, value)

    async def get_user(self, user_id: int) -> UserSettings:
        cached = self.user_cache.get(user_id)
        if cached:
            return cached
        value = await asyncio.to_thread(self.local.get_user_sync, user_id)
        value = value or UserSettings(user_id=user_id, preferred_language=self.default_user)
        self.user_cache.set(user_id, value)
        return value

    async def save_user(self, value: UserSettings) -> None:
        await asyncio.to_thread(self.local.upsert_user_sync, value)
        self.user_cache.set(value.user_id, value)

    async def get_channel_rule(self, guild_id: int, channel_id: int) -> ChannelRule | None:
        key = (guild_id, channel_id)
        cached = self.channel_cache.get(key)
        if cached is False:
            return None
        if isinstance(cached, ChannelRule):
            return cached
        value = await asyncio.to_thread(self.local.get_channel_rule_sync, guild_id, channel_id)
        self.channel_cache.set(key, value if value else False)
        return value

    async def list_channel_rules(self, guild_id: int) -> list[ChannelRule]:
        return await asyncio.to_thread(self.local.list_channel_rules_sync, guild_id)

    async def save_channel_rule(self, value: ChannelRule) -> None:
        await asyncio.to_thread(self.local.upsert_channel_rule_sync, value)
        self.channel_cache.set((value.guild_id, value.channel_id), value)

    async def delete_channel_rule(self, guild_id: int, channel_id: int) -> None:
        await asyncio.to_thread(self.local.delete_channel_rule_sync, guild_id, channel_id)
        self.channel_cache.set((guild_id, channel_id), False)

    async def link_translation_channel(
        self, guild_id: int, source_channel_id: int, destination_channel_id: int,
        destination_language: str, created_by: int | None, primary_language: str | None = None,
    ) -> TranslationRoom:
        return await self.link_translation_channels(
            guild_id, source_channel_id, [(destination_channel_id, destination_language)],
            created_by, primary_language,
        )

    async def link_translation_channels(
        self, guild_id: int, source_channel_id: int, destinations: list[tuple[int, str]],
        created_by: int | None, primary_language: str | None = None,
        *, expected_snapshot: RoomSetupSnapshot | None = None,
        self_service_role: tuple[int, int] | None = None,
        expected_access_revision: int | None = None,
    ) -> TranslationRoom:
        room = await asyncio.to_thread(
            self.local.link_translation_channels_sync, guild_id, source_channel_id,
            destinations, created_by, primary_language, expected_snapshot=expected_snapshot,
            self_service_role=self_service_role, expected_access_revision=expected_access_revision,
        )
        for member in await self.list_translation_room_channels(room.room_id):
            self.room_cache.pop((guild_id, member.channel_id))
        return room

    async def list_room_language_roles(self, guild_id: int, primary_id: int) -> list[tuple[int, str, int]]:
        return await asyncio.to_thread(self.local.list_room_language_roles_sync, guild_id, primary_id)

    async def room_access_revision(self, guild_id: int) -> int:
        return await asyncio.to_thread(self.local.room_access_revision_sync, guild_id)

    async def revoke_room_language_role(self, guild_id: int, channel_id: int) -> bool:
        return await asyncio.to_thread(self.local.revoke_room_language_role_sync, guild_id, channel_id)

    async def get_translation_room_for_channel(self, guild_id: int, channel_id: int) -> TranslationRoom | None:
        key = (guild_id, channel_id)
        cached = self.room_cache.get(key)
        if cached is False:
            return None
        if isinstance(cached, TranslationRoom):
            return cached
        value = await asyncio.to_thread(self.local.get_translation_room_for_channel_sync, guild_id, channel_id)
        self.room_cache.set(key, value if value else False)
        return value

    async def room_route_active(
        self, guild_id: int, origin_channel_id: int, destination_channel_id: int,
        room_id: int, language: str,
    ) -> bool:
        return await asyncio.to_thread(
            self.local.room_route_active_sync, guild_id, origin_channel_id,
            destination_channel_id, room_id, language,
        )

    async def list_translation_room_channels(self, room_id: int) -> list[TranslationRoomChannel]:
        return await asyncio.to_thread(self.local.list_translation_room_channels_sync, room_id)

    async def list_translation_rooms(
        self, guild_id: int, *, include_disabled: bool = False,
    ) -> list[tuple[TranslationRoom, list[TranslationRoomChannel]]]:
        return await asyncio.to_thread(self.local.list_translation_rooms_sync, guild_id, include_disabled=include_disabled)

    async def set_translation_room_channel_language(self, guild_id: int, channel_id: int, language: str) -> bool:
        room = await self.get_translation_room_for_channel(guild_id, channel_id)
        result = await asyncio.to_thread(
            self.local.set_translation_room_channel_language_sync, guild_id, channel_id, language
        )
        if room:
            for member in await self.list_translation_room_channels(room.room_id):
                self.room_cache.pop((guild_id, member.channel_id))
        self.room_cache.pop((guild_id, channel_id))
        return result

    async def remove_translation_room_channel(self, guild_id: int, channel_id: int) -> str:
        room = await self.get_translation_room_for_channel(guild_id, channel_id)
        members = await self.list_translation_room_channels(room.room_id) if room else []
        result = await asyncio.to_thread(self.local.remove_translation_room_channel_sync, guild_id, channel_id)
        self.room_cache.pop((guild_id, channel_id))
        for member in members:
            self.room_cache.pop((guild_id, member.channel_id))
        return result

    async def delete_translation_room_for_channel(self, guild_id: int, channel_id: int) -> bool:
        room = await self.get_translation_room_for_channel(guild_id, channel_id)
        members = await self.list_translation_room_channels(room.room_id) if room else []
        result = await asyncio.to_thread(
            self.local.delete_translation_room_for_channel_sync, guild_id, channel_id
        )
        for member in members:
            self.room_cache.pop((guild_id, member.channel_id))
        self.room_cache.pop((guild_id, channel_id))
        return result

    async def get_bridge_webhook(self, guild_id: int, channel_id: int) -> BridgeWebhook | None:
        return await asyncio.to_thread(self.local.get_bridge_webhook_sync, guild_id, channel_id)

    async def save_bridge_webhook(self, value: BridgeWebhook) -> None:
        await asyncio.to_thread(self.local.upsert_bridge_webhook_sync, value)

    async def delete_bridge_webhook(self, guild_id: int, channel_id: int) -> None:
        await asyncio.to_thread(self.local.delete_bridge_webhook_sync, guild_id, channel_id)

    async def enqueue_room_deliveries(self, guild_id: int, origin_channel_id: int, origin_message_id: int) -> int:
        return await asyncio.to_thread(self.local.enqueue_room_deliveries_sync, guild_id, origin_channel_id, origin_message_id)

    async def list_room_deliveries(self) -> list[RoomDelivery]:
        return await asyncio.to_thread(self.local.list_room_deliveries_sync)

    async def ready_room_deliveries(self, now: float, limit: int = 32) -> list[RoomDelivery]:
        return await asyncio.to_thread(self.local.ready_room_deliveries_sync, now, limit)

    async def defer_room_delivery(self, key: tuple[int, int, int, int], now: float) -> bool:
        return await asyncio.to_thread(self.local.defer_room_delivery_sync, key, now)

    async def cancel_pending_room_deliveries(self, key: tuple[int, int, int], destination_channel_id: int | None = None) -> bool:
        return await asyncio.to_thread(self.local.cancel_pending_room_deliveries_sync, key, destination_channel_id)

    async def room_delivery_scope_active(self, delivery: RoomDelivery) -> bool:
        return await asyncio.to_thread(self.local.room_delivery_scope_active_sync, delivery)

    async def has_room_deliveries(self, key: tuple[int, int, int], destination_channel_id: int | None = None) -> bool:
        return await asyncio.to_thread(self.local.has_room_deliveries_sync, key, destination_channel_id)

    async def prepare_room_delivery_parts(self, key: tuple[int, int, int, int], total: int) -> bool:
        return await asyncio.to_thread(self.local.prepare_room_delivery_parts_sync, key, total)

    async def acknowledge_room_delivery_part(self, key: tuple[int, int, int, int], index: int, message_id: int) -> bool:
        return await asyncio.to_thread(self.local.acknowledge_room_delivery_part_sync, key, index, message_id)

    async def finish_mapped_room_delivery(self, key: tuple[int, int, int, int]) -> bool:
        return await asyncio.to_thread(self.local.finish_mapped_room_delivery_sync, key)

    async def claim_room_delivery(self, guild_id: int, destination_channel_id: int, now: float,
                                  expected_key: tuple[int, int, int, int] | None = None) -> RoomDelivery | None:
        return await asyncio.to_thread(self.local.claim_room_delivery_sync, guild_id, destination_channel_id, now, expected_key)

    async def retry_room_delivery(self, key: tuple[int, int, int, int], available_at: float) -> bool:
        return await asyncio.to_thread(self.local.retry_room_delivery_sync, key, available_at)

    async def mark_room_delivery_uncertain(self, key: tuple[int, int, int, int]) -> bool:
        return await asyncio.to_thread(self.local.mark_room_delivery_uncertain_sync, key)

    async def recover_room_delivery_claims(self) -> int:
        return await asyncio.to_thread(self.local.recover_room_delivery_claims_sync)

    async def reconcile_room_deliveries(self, now: float) -> tuple[int, int]:
        return await asyncio.to_thread(self.local.reconcile_room_deliveries_sync, now)

    async def terminal_room_destinations(self, key: tuple[int, int, int]) -> set[int]:
        return await asyncio.to_thread(self.local.terminal_room_destinations_sync, key)

    async def confirm_room_delivery(self, key: tuple[int, int, int, int], translated_ids: list[int]) -> bool:
        return await asyncio.to_thread(self.local.confirm_room_delivery_sync, key, translated_ids)

    async def replace_bridge_message_links(
        self,
        guild_id: int,
        origin_channel_id: int,
        origin_message_id: int,
        destination_channel_id: int,
        translated_message_ids: list[int],
    ) -> None:
        await asyncio.to_thread(
            self.local.replace_bridge_message_links_sync,
            guild_id,
            origin_channel_id,
            origin_message_id,
            destination_channel_id,
            translated_message_ids,
        )

    async def get_bridge_message_links(
        self, guild_id: int, origin_channel_id: int, origin_message_id: int
    ) -> list[BridgeMessageLink]:
        return await asyncio.to_thread(
            self.local.get_bridge_message_links_sync, guild_id, origin_channel_id, origin_message_id
        )

    async def get_bridge_message_links_for_destination(
        self,
        guild_id: int,
        origin_channel_id: int,
        origin_message_id: int,
        destination_channel_id: int,
    ) -> list[BridgeMessageLink]:
        return await asyncio.to_thread(
            self.local.get_bridge_message_links_for_destination_sync,
            guild_id,
            origin_channel_id,
            origin_message_id,
            destination_channel_id,
        )

    async def get_bridge_origin_for_translated(
        self, guild_id: int, translated_message_id: int
    ) -> BridgeMessageLink | None:
        return await asyncio.to_thread(
            self.local.get_bridge_origin_for_translated_sync, guild_id, translated_message_id
        )

    async def delete_bridge_message_links(
        self, guild_id: int, origin_channel_id: int, origin_message_id: int
    ) -> None:
        await asyncio.to_thread(
            self.local.delete_bridge_message_links_sync, guild_id, origin_channel_id, origin_message_id
        )

    async def mark_pending_room_edit(self, guild_id: int, origin_channel_id: int, origin_message_id: int) -> bool:
        return await asyncio.to_thread(self.local.mark_pending_room_edit_sync, guild_id, origin_channel_id, origin_message_id)

    async def pending_room_edit_scope_matches(self, guild_id: int, origin_channel_id: int, origin_message_id: int) -> bool:
        return await asyncio.to_thread(
            self.local.pending_room_edit_scope_matches_sync, guild_id, origin_channel_id, origin_message_id,
        )

    async def has_pending_room_edit(self, guild_id: int, origin_channel_id: int, origin_message_id: int) -> bool:
        return await asyncio.to_thread(self.local.has_pending_room_edit_sync, guild_id, origin_channel_id, origin_message_id)

    async def list_pending_room_edits(self) -> list[tuple[int, int, int]]:
        return await asyncio.to_thread(self.local.list_pending_room_edits_sync)

    async def finish_pending_room_edit(self, guild_id: int, origin_channel_id: int, origin_message_id: int) -> None:
        await asyncio.to_thread(self.local.finish_pending_room_edit_sync, guild_id, origin_channel_id, origin_message_id)

    async def mark_pending_room_deletion(
        self, guild_id: int, origin_channel_id: int, origin_message_id: int, delete_origin: bool
    ) -> None:
        await asyncio.to_thread(
            self.local.mark_pending_room_deletion_sync, guild_id, origin_channel_id, origin_message_id, delete_origin
        )

    async def has_pending_room_deletion(self, guild_id: int, origin_channel_id: int, origin_message_id: int) -> bool:
        return await asyncio.to_thread(
            self.local.has_pending_room_deletion_sync, guild_id, origin_channel_id, origin_message_id
        )

    async def list_pending_room_deletions(self) -> list[tuple[int, int, int, bool]]:
        return await asyncio.to_thread(self.local.list_pending_room_deletions_sync)

    async def finish_pending_room_deletion(self, guild_id: int, origin_channel_id: int, origin_message_id: int) -> None:
        await asyncio.to_thread(
            self.local.finish_pending_room_deletion_sync, guild_id, origin_channel_id, origin_message_id
        )

    async def delete_bridge_link_by_translated(self, guild_id: int, translated_message_id: int) -> None:
        await asyncio.to_thread(
            self.local.delete_bridge_link_by_translated_sync, guild_id, translated_message_id
        )

    async def record_usage(self, guild_id: int, characters: int, error: bool = False) -> None:
        translations = 0 if error else 1
        errors = 1 if error else 0
        await asyncio.to_thread(self.local.record_usage_sync, guild_id, translations, characters, errors)

    async def flush_stats(self) -> None:
        # SQLite writes are immediate; retained as a compatibility no-op.
        return None

    async def get_usage(self, guild_id: int, days: int = 30) -> dict[str, int]:
        return await asyncio.to_thread(self.local.get_usage_sync, guild_id, days)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _channel_from_sqlite(row: sqlite3.Row) -> ChannelRule:
    try:
        targets = tuple(json.loads(row["target_languages"]))
    except Exception:
        targets = ("en",)
    return ChannelRule(
        guild_id=int(row["guild_id"]),
        channel_id=int(row["channel_id"]),
        enabled=bool(row["enabled"]),
        target_languages=targets or ("en",),
        source_language=row["source_language"] or None,
        translate_bots=bool(row["translate_bots"]),
        reply_mode=str(row["reply_mode"]),
    )


def _room_from_sqlite(row: sqlite3.Row) -> TranslationRoom:
    return TranslationRoom(
        room_id=int(row["room_id"]),
        guild_id=int(row["guild_id"]),
        primary_channel_id=int(row["primary_channel_id"]),
        primary_language=str(row["primary_language"] or "en"),
        enabled=bool(row["enabled"]),
        created_by=int(row["created_by"]) if row["created_by"] is not None else None,
    )


def _room_channel_from_sqlite(row: sqlite3.Row) -> TranslationRoomChannel:
    return TranslationRoomChannel(
        room_id=int(row["room_id"]),
        guild_id=int(row["guild_id"]),
        channel_id=int(row["channel_id"]),
        language=str(row["language"]),
        is_primary=bool(row["is_primary"]),
        enabled=bool(row["enabled"]),
    )


def _webhook_from_sqlite(row: sqlite3.Row) -> BridgeWebhook:
    return BridgeWebhook(
        guild_id=int(row["guild_id"]),
        channel_id=int(row["channel_id"]),
        webhook_id=int(row["webhook_id"]),
        webhook_token=str(row["webhook_token"]),
    )


def _bridge_link_from_sqlite(row: sqlite3.Row) -> BridgeMessageLink:
    return BridgeMessageLink(
        guild_id=int(row["guild_id"]),
        origin_channel_id=int(row["origin_channel_id"]),
        origin_message_id=int(row["origin_message_id"]),
        destination_channel_id=int(row["destination_channel_id"]),
        part_index=int(row["part_index"]),
        translated_message_id=int(row["translated_message_id"]),
    )
