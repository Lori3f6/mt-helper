"""Version 1 schema for magic tables; existing columns are preserved."""

from .schema_utils import ensure_columns


def initialize(connection):
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS magic_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS magic_torrents (
            mteam_id TEXT PRIMARY KEY,
            qbit_hash TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL DEFAULT '',
            tags TEXT NOT NULL DEFAULT '',
            size_bytes INTEGER NOT NULL DEFAULT 0,
            discount TEXT NOT NULL DEFAULT '',
            free_end_at TEXT NOT NULL DEFAULT '',
            mteam_created_at TEXT NOT NULL DEFAULT '',
            seeders INTEGER,
            leechers INTEGER,
            candidate_a REAL,
            density REAL,
            local_a REAL,
            state TEXT NOT NULL DEFAULT 'active',
            progress REAL NOT NULL DEFAULT 0,
            added_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            pause_source TEXT NOT NULL DEFAULT 'none',
            last_site_snapshot_id INTEGER,
            last_action_id TEXT NOT NULL DEFAULT '',
            last_action_reason TEXT NOT NULL DEFAULT '',
            added_snapshot_seq INTEGER
        )
        """
    )

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS magic_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fetched_at TEXT NOT NULL,
            fetched_unix REAL NOT NULL,
            snapshot_seq INTEGER NOT NULL UNIQUE,
            site_a REAL,
            site_count INTEGER,
            site_final_bs REAL,
            formula_b REAL,
            count_b REAL,
            target_final_b REAL,
            formula_target_b_estimate REAL,
            target_a_estimate REAL,
            a_gap_estimate REAL,
            pending_a REAL NOT NULL DEFAULT 0,
            local_a REAL,
            local_final_bs REAL,
            a_delta REAL,
            final_delta REAL,
            local_valid_count INTEGER NOT NULL DEFAULT 0,
            local_invalid_count INTEGER NOT NULL DEFAULT 0,
            source_status TEXT NOT NULL DEFAULT 'success',
            formula_params_json TEXT NOT NULL DEFAULT '{}',
            raw_json TEXT NOT NULL DEFAULT '{}'
        )
        """
    )

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS magic_actions (
            action_id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            created_unix REAL NOT NULL,
            action_type TEXT NOT NULL,
            snapshot_seq INTEGER,
            qbit_hashes TEXT NOT NULL DEFAULT '[]',
            estimated_delta_a REAL NOT NULL DEFAULT 0,
            wait_until TEXT NOT NULL DEFAULT '',
            wait_until_unix REAL,
            status TEXT NOT NULL DEFAULT 'pending',
            finished_at TEXT NOT NULL DEFAULT '',
            finished_unix REAL,
            reason TEXT NOT NULL DEFAULT '',
            message TEXT NOT NULL DEFAULT ''
        )
        """
    )

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS magic_candidates (
            mteam_id TEXT PRIMARY KEY,
            name TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT '',
            size_bytes INTEGER NOT NULL DEFAULT 0,
            discount TEXT NOT NULL DEFAULT '',
            discount_end_at TEXT NOT NULL DEFAULT '',
            seeders INTEGER,
            leechers INTEGER,
            candidate_a_estimate REAL,
            density REAL,
            last_checked_at TEXT NOT NULL DEFAULT '',
            last_checked_unix REAL,
            search_kind TEXT NOT NULL DEFAULT '',
            cooldown_until TEXT NOT NULL DEFAULT '',
            cooldown_until_unix REAL,
            failure_reason TEXT NOT NULL DEFAULT '',
            source_page INTEGER,
            predicted_seeders INTEGER,
            raw_json TEXT NOT NULL DEFAULT '{}'
        )
        """
    )

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS magic_metrics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            qbit_hash TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            observed_unix REAL NOT NULL,
            progress REAL NOT NULL DEFAULT 0,
            downloaded_bytes INTEGER,
            uploaded_bytes INTEGER,
            download_speed INTEGER,
            upload_speed INTEGER,
            amount_left INTEGER,
            state TEXT NOT NULL DEFAULT '',
            local_a REAL
        )
        """
    )

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS magic_cooldowns (
            mteam_id TEXT PRIMARY KEY,
            cooldown_until TEXT NOT NULL,
            cooldown_until_unix REAL NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        )
        """
    )

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS magic_replacements (
            replacement_id INTEGER PRIMARY KEY AUTOINCREMENT,
            old_mteam_id TEXT NOT NULL,
            new_mteam_id TEXT NOT NULL,
            old_hash TEXT NOT NULL DEFAULT '',
            new_hash TEXT NOT NULL DEFAULT '',
            old_size_bytes INTEGER NOT NULL DEFAULT 0,
            new_size_bytes INTEGER NOT NULL DEFAULT 0,
            old_local_a REAL NOT NULL DEFAULT 0,
            new_local_a REAL NOT NULL DEFAULT 0,
            delta_a REAL NOT NULL DEFAULT 0,
            old_density REAL NOT NULL DEFAULT 0,
            new_density REAL NOT NULL DEFAULT 0,
            density_gain_ratio REAL NOT NULL DEFAULT 0,
            site_a_before REAL,
            site_final_b_before REAL,
            site_count_before INTEGER,
            delta_b_formula REAL,
            status TEXT NOT NULL DEFAULT 'pending_validation',
            created_at TEXT NOT NULL,
            created_unix REAL NOT NULL,
            validate_after TEXT NOT NULL DEFAULT '',
            validate_after_unix REAL,
            validation_min_snapshot_seq INTEGER,
            validation_deadline TEXT NOT NULL DEFAULT '',
            validation_deadline_unix REAL,
            validated_at TEXT NOT NULL DEFAULT '',
            validated_unix REAL,
            validation_success_count INTEGER NOT NULL DEFAULT 0,
            verified_old_local_a REAL,
            verified_new_local_a REAL,
            verified_delta_a REAL,
            verified_delta_b_formula REAL,
            site_final_b_after REAL,
            site_count_after INTEGER,
            validation_snapshot_id INTEGER,
            old_deleted_at TEXT NOT NULL DEFAULT '',
            old_deleted_unix REAL,
            failure_reason TEXT NOT NULL DEFAULT '',
            action_id TEXT NOT NULL DEFAULT ''
        )
        """
    )

    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_magic_metrics_hash_time
        ON magic_metrics (qbit_hash, observed_unix)
        """
    )

    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_magic_actions_time
        ON magic_actions (created_unix, action_id)
        """
    )

    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_magic_replacements_status_time
        ON magic_replacements (status, created_unix, replacement_id)
        """
    )

    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_magic_replacements_old_new
        ON magic_replacements (old_mteam_id, new_mteam_id)
        """
    )

    ensure_columns(
        connection,
        "magic_torrents",
        (
            ("tags", "TEXT NOT NULL DEFAULT ''"),
            ("free_end_at", "TEXT NOT NULL DEFAULT ''"),
            ("mteam_created_at", "TEXT NOT NULL DEFAULT ''"),
            ("seeders", "INTEGER"),
            ("leechers", "INTEGER"),
            ("candidate_a", "REAL"),
            ("density", "REAL"),
            ("local_a", "REAL"),
            ("pause_source", "TEXT NOT NULL DEFAULT 'none'"),
            ("last_site_snapshot_id", "INTEGER"),
            ("last_action_id", "TEXT NOT NULL DEFAULT ''"),
            ("last_action_reason", "TEXT NOT NULL DEFAULT ''"),
            ("added_snapshot_seq", "INTEGER"),
        ),
    )

    ensure_columns(
        connection,
        "magic_snapshots",
        (
            ("local_a", "REAL"),
            ("local_final_bs", "REAL"),
            ("a_delta", "REAL"),
            ("final_delta", "REAL"),
            ("local_valid_count", "INTEGER NOT NULL DEFAULT 0"),
            ("local_invalid_count", "INTEGER NOT NULL DEFAULT 0"),
            ("source_status", "TEXT NOT NULL DEFAULT 'success'"),
            ("formula_params_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("raw_json", "TEXT NOT NULL DEFAULT '{}'"),
        ),
    )

    ensure_columns(
        connection,
        "magic_replacements",
        (
            ("old_hash", "TEXT NOT NULL DEFAULT ''"),
            ("new_hash", "TEXT NOT NULL DEFAULT ''"),
            ("old_size_bytes", "INTEGER NOT NULL DEFAULT 0"),
            ("new_size_bytes", "INTEGER NOT NULL DEFAULT 0"),
            ("old_local_a", "REAL NOT NULL DEFAULT 0"),
            ("new_local_a", "REAL NOT NULL DEFAULT 0"),
            ("delta_a", "REAL NOT NULL DEFAULT 0"),
            ("old_density", "REAL NOT NULL DEFAULT 0"),
            ("new_density", "REAL NOT NULL DEFAULT 0"),
            ("density_gain_ratio", "REAL NOT NULL DEFAULT 0"),
            ("site_a_before", "REAL"),
            ("site_final_b_before", "REAL"),
            ("site_count_before", "INTEGER"),
            ("delta_b_formula", "REAL"),
            ("status", "TEXT NOT NULL DEFAULT 'pending_validation'"),
            ("created_at", "TEXT NOT NULL DEFAULT ''"),
            ("created_unix", "REAL NOT NULL DEFAULT 0"),
            ("validate_after", "TEXT NOT NULL DEFAULT ''"),
            ("validate_after_unix", "REAL"),
            ("validation_min_snapshot_seq", "INTEGER"),
            ("validation_deadline", "TEXT NOT NULL DEFAULT ''"),
            ("validation_deadline_unix", "REAL"),
            ("validated_at", "TEXT NOT NULL DEFAULT ''"),
            ("validated_unix", "REAL"),
            ("validation_success_count", "INTEGER NOT NULL DEFAULT 0"),
            ("verified_old_local_a", "REAL"),
            ("verified_new_local_a", "REAL"),
            ("verified_delta_a", "REAL"),
            ("verified_delta_b_formula", "REAL"),
            ("site_final_b_after", "REAL"),
            ("site_count_after", "INTEGER"),
            ("validation_snapshot_id", "INTEGER"),
            ("old_deleted_at", "TEXT NOT NULL DEFAULT ''"),
            ("old_deleted_unix", "REAL"),
            ("failure_reason", "TEXT NOT NULL DEFAULT ''"),
            ("action_id", "TEXT NOT NULL DEFAULT ''"),
        ),
    )
