"""Verified open-licensed player photograph resolver (Wikimedia Commons manifest).

Strict authenticity rules:
- Loads ONLY validated https://upload.wikimedia.org/ URLs with explicit open license metadata.
- Never assigns AI-generated portraits, random photos, or team logos as player photographs.
- Matches strictly by exact canonical player_id slug (never fuzzy-matches across players).
- Invalid, missing, or non-https records return None so UI falls back to neutral initials.
"""

from functools import lru_cache
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

MANIFEST_PATH = Path(__file__).with_name("player_photos_manifest.json")
_ALLOWED_HOSTS = frozenset({"upload.wikimedia.org", "thumb.wikimedia.org"})
_ALLOWED_LICENSE_TOKENS = ("cc by", "cc0", "public domain", "pd-", "godl-india", "ogl")


def is_valid_player_photo_entry(player_id: str, entry: Any) -> bool:
    """Validate URL scheme/host, canonical ID equality, source link, and open license."""
    if not isinstance(entry, dict):
        return False
    if entry.get("player_id") != player_id:
        return False
    img_url = entry.get("image_url")
    src_url = entry.get("source_page_url")
    lic = entry.get("license_name")
    if not isinstance(img_url, str) or not isinstance(src_url, str) or not isinstance(lic, str):
        return False
    parsed_img = urlsplit(img_url)
    parsed_src = urlsplit(src_url)
    if parsed_img.scheme != "https" or parsed_img.hostname not in _ALLOWED_HOSTS:
        return False
    if parsed_src.scheme != "https" or not parsed_src.hostname:
        return False
    lic_low = lic.strip().lower()
    if "fair use" in lic_low or "non-free" in lic_low or "copyrighted" in lic_low:
        return False
    return any(tok in lic_low for tok in _ALLOWED_LICENSE_TOKENS)


@lru_cache(maxsize=1)
def load_player_photo_manifest() -> dict[str, dict[str, Any]]:
    if not MANIFEST_PATH.is_file():
        return {}
    try:
        raw = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    photos = raw.get("photos")
    if not isinstance(photos, dict):
        return {}
    validated: dict[str, dict[str, Any]] = {}
    for pid, entry in photos.items():
        if isinstance(pid, str) and is_valid_player_photo_entry(pid, entry):
            validated[pid] = {
                "url": entry["image_url"],
                "source_name": entry.get("source_name") or "Wikimedia Commons",
                "source_page_url": entry["source_page_url"],
                "artist": entry.get("artist") or "Wikimedia Commons contributor",
                "license_name": entry["license_name"],
                "license_url": entry.get("license_url")
                if isinstance(entry.get("license_url"), str) and entry["license_url"].startswith("https://")
                else None,
            }
    return validated


def get_player_photo(player_id: str) -> dict[str, Any] | None:
    """Return validated open-licensed photo metadata for an exact canonical player_id."""
    if not player_id:
        return None
    return load_player_photo_manifest().get(player_id)
