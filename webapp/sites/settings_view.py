"""A site-specific settings view for existing brush workers."""

from __future__ import annotations

from typing import Any

from ..settings_schema import DEFAULT_SETTINGS, GENERIC_BRUSH_DEFAULTS, MTEAM_SITE_SETTING_KEYS, NEXUSPHP_DEFAULTS, KAMEPT_DEFAULTS


class SiteSettingsView:
    def __init__(self, parent: Any, site_id: str) -> None:
        self.parent = parent
        self.path = parent.path
        self.site_id = site_id

    @property
    def torrent_directory(self):
        return self.parent.torrent_directory

    def load(self) -> dict[str, Any]:
        values = self.parent.load()
        site = values["site_configs"].get(self.site_id)
        if site is None:
            raise RuntimeError(f"站点已删除：{self.site_id}")
        # Never inherit another site's credentials, rules or notification settings.
        for key in MTEAM_SITE_SETTING_KEYS:
            values[key] = DEFAULT_SETTINGS[key]
        for key in ("mt_api_key", "bark_api_key", "mt_rss_url_brush", "mt_rss_url_movie"):
            values[key] = ""
        settings = site["settings"]
        if site["adapter_type"] == "mteams":
            values.update(settings)
        else:
            defaults = KAMEPT_DEFAULTS if site["adapter_type"] == "kamept" else NEXUSPHP_DEFAULTS if site["adapter_type"] == "nexusphp" else GENERIC_BRUSH_DEFAULTS
            settings = {**defaults, **settings}
            values.update(settings)
            values.update({
                "brush_enabled": settings["enabled"],
                "brush_interval_seconds": settings["interval_seconds"],
                "brush_category": settings["qbit_category"],
                "brush_tags": settings["qbit_tag"],
                "brush_min_torrent_size_gb": settings["min_torrent_size_gb"],
                "brush_max_torrent_size_gb": settings["max_torrent_size_gb"],
                "brush_max_space_gb": settings["max_space_gb"],
                "brush_seed_publish_before_hours": settings["publish_before_hours"],
                "brush_max_unfinished_downloads": settings["max_unfinished_downloads"],
                "brush_delete_unfinished_not_free": settings["delete_unfinished_not_free"],
                "common_delete_unfinished_not_free": settings["delete_unfinished_not_free"],
                "brush_rss_cache_enabled": False,
                "brush_rss_cache_reset_on_start": False,
                "brush_check_tracker_status": False,
                "brush_retention_downloaders_to_seeders_ratio": 0,
                "brush_retention_upload_mb_per_hour": 0,
                "brush_score_min": 0,
                "common_free_remaining_hours": settings["free_remaining_hours"],
                "brush_free_only": settings["free_only"],
                "brush_downloaders_to_seeders_ratio": settings["downloaders_to_seeders_ratio"],
                "seedbox_auto_pause_tasks": False,
                "bark_enabled": settings.get("bark_enabled", False),
                "common_api_delay_min_seconds": 0,
                "common_api_delay_max_seconds": 0,
            })
            values["generic_rss_url"] = settings.get("rss_url", "")
        values["current_site_id"] = self.site_id
        return values

    def save_site_cookie(self, cookie: str, *, expected_cookie: str, expected_url: str) -> bool:
        return self.parent.save_site_cookie(self.site_id, cookie, expected_cookie=expected_cookie, expected_url=expected_url)

    def update(self, payload: dict[str, Any]) -> dict[str, Any]:
        site = self.parent.load()["site_configs"][self.site_id]
        if site["adapter_type"] == "mteams":
            return self.parent.update_site(self.site_id, {"settings": payload})
        aliases = {
            "brush_enabled": "enabled",
            "brush_interval_seconds": "interval_seconds",
            "brush_max_space_gb": "max_space_gb",
        }
        patch = {aliases[key]: value for key, value in payload.items() if key in aliases}
        return self.parent.update_site(self.site_id, {"settings": patch})

    def set_brush_enabled(self, enabled: bool) -> dict[str, bool]:
        return self.parent.set_brush_enabled(enabled, site_ids=(self.site_id,))
