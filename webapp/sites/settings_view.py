"""A site-specific settings view for existing brush workers."""

from __future__ import annotations

from typing import Any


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
        settings = site["settings"]
        if site["adapter_type"] == "mteams":
            values.update(settings)
        else:
            values.update({
                "brush_enabled": settings["enabled"],
                "brush_interval_seconds": settings["interval_seconds"],
                "brush_category": site["name"],
                "brush_tags": settings["qbit_tag"],
                "brush_min_torrent_size_gb": settings["min_torrent_size_gb"],
                "brush_max_torrent_size_gb": settings["max_torrent_size_gb"],
                "brush_max_space_gb": settings["max_space_gb"],
                "brush_seed_publish_before_hours": settings["publish_before_hours"],
                "brush_max_unfinished_downloads": settings["max_unfinished_downloads"],
                "brush_delete_unfinished_not_free": False,
                "common_delete_unfinished_not_free": False,
                "brush_rss_cache_enabled": False,
                "brush_rss_cache_reset_on_start": False,
                "brush_check_tracker_status": False,
                "brush_retention_downloaders_to_seeders_ratio": 0,
                "brush_retention_upload_mb_per_hour": 0,
                "brush_score_min": 0,
                "common_free_remaining_hours": 0,
            })
            values["generic_rss_url"] = settings["rss_url"]
        values["current_site_id"] = self.site_id
        return values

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
