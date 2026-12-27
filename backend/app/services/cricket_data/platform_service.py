"""Read-only Phase 10 platform aggregations derived strictly from cached real provider data.

Honesty invariants:
- Never triggers upstream provider calls or 10-hit scorecard fetches.
- Never invents fixtures, squads, points tables, ICC rankings, career stats, news, or videos.
- Clearly labels derived player/team/series stats as sample-scoped from synced records only.
"""

from collections import defaultdict
import re
from typing import Any

from app.core.config import Settings
from app.services.cricket_data.base import ExternalMatch, ExternalMatchScorecard
from app.services.cricket_data.normalizer import (
    _NATIONAL_TEAM_BASE_NAMES,
    is_placeholder_team_name,
    normalize_series_name,
)
from app.services.cricket_data.player_media import get_player_photo
from app.services.cricket_data.status_validator import is_eligible_live_match
from app.services.cricket_data.sync_service import CricketDataSyncService, serialize_external_match

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_TEAM_SUFFIX_RE = re.compile(
    r"\s+(?:women|women's|womens|men|men's|mens|u19|under[- ]19|a|xi)$",
    re.IGNORECASE,
)

# Canonical franchise identities across IPL (all 10 + historical aliases), BBL (all 8),
# PSL, SA20, CPL, The Hundred, and ILT20. Domestic state teams (Delhi, Mumbai, Gujarat,
# Punjab, Rajasthan) and softball clubs are intentionally excluded from this registry.
CANONICAL_FRANCHISE_MAP: dict[str, tuple[str, str, str, str]] = {
    # (canonical_id, canonical_name, short_code, country)
    # IPL (all 10)
    "chennai super kings": ("chennai-super-kings", "Chennai Super Kings", "CSK", "India"),
    "mumbai indians": ("mumbai-indians", "Mumbai Indians", "MI", "India"),
    "royal challengers bengaluru": ("royal-challengers-bengaluru", "Royal Challengers Bengaluru", "RCB", "India"),
    "royal challengers bangalore": ("royal-challengers-bengaluru", "Royal Challengers Bengaluru", "RCB", "India"),
    "kolkata knight riders": ("kolkata-knight-riders", "Kolkata Knight Riders", "KKR", "India"),
    "sunrisers hyderabad": ("sunrisers-hyderabad", "Sunrisers Hyderabad", "SRH", "India"),
    "rajasthan royals": ("rajasthan-royals", "Rajasthan Royals", "RR", "India"),
    "delhi capitals": ("delhi-capitals", "Delhi Capitals", "DC", "India"),
    "delhi daredevils": ("delhi-capitals", "Delhi Capitals", "DC", "India"),
    "punjab kings": ("punjab-kings", "Punjab Kings", "PBKS", "India"),
    "kings xi punjab": ("punjab-kings", "Punjab Kings", "PBKS", "India"),
    "gujarat titans": ("gujarat-titans", "Gujarat Titans", "GT", "India"),
    "lucknow super giants": ("lucknow-super-giants", "Lucknow Super Giants", "LSG", "India"),
    # BBL (all 8)
    "adelaide strikers": ("adelaide-strikers", "Adelaide Strikers", "ADS", "Australia"),
    "brisbane heat": ("brisbane-heat", "Brisbane Heat", "BRH", "Australia"),
    "hobart hurricanes": ("hobart-hurricanes", "Hobart Hurricanes", "HBH", "Australia"),
    "melbourne renegades": ("melbourne-renegades", "Melbourne Renegades", "MLR", "Australia"),
    "melbourne stars": ("melbourne-stars", "Melbourne Stars", "MLS", "Australia"),
    "perth scorchers": ("perth-scorchers", "Perth Scorchers", "PRS", "Australia"),
    "sydney sixers": ("sydney-sixers", "Sydney Sixers", "SYS", "Australia"),
    "sydney thunder": ("sydney-thunder", "Sydney Thunder", "SYT", "Australia"),
    # PSL
    "islamabad united": ("islamabad-united", "Islamabad United", "IU", "Pakistan"),
    "karachi kings": ("karachi-kings", "Karachi Kings", "KK", "Pakistan"),
    "lahore qalandars": ("lahore-qalandars", "Lahore Qalandars", "LQ", "Pakistan"),
    "multan sultans": ("multan-sultans", "Multan Sultans", "MS", "Pakistan"),
    "peshawar zalmi": ("peshawar-zalmi", "Peshawar Zalmi", "PZ", "Pakistan"),
    "quetta gladiators": ("quetta-gladiators", "Quetta Gladiators", "QG", "Pakistan"),
    # SA20
    "mi cape town": ("mi-cape-town", "MI Cape Town", "MICT", "South Africa"),
    "durban's super giants": ("durbans-super-giants", "Durban's Super Giants", "DSG", "South Africa"),
    "durbans super giants": ("durbans-super-giants", "Durban's Super Giants", "DSG", "South Africa"),
    "joburg super kings": ("joburg-super-kings", "Joburg Super Kings", "JSK", "South Africa"),
    "paarl royals": ("paarl-royals", "Paarl Royals", "PR", "South Africa"),
    "pretoria capitals": ("pretoria-capitals", "Pretoria Capitals", "PC", "South Africa"),
    "sunrisers eastern cape": ("sunrisers-eastern-cape", "Sunrisers Eastern Cape", "SEC", "South Africa"),
    # CPL
    "trinbago knight riders": ("trinbago-knight-riders", "Trinbago Knight Riders", "TKR", "West Indies"),
    "guyana amazon warriors": ("guyana-amazon-warriors", "Guyana Amazon Warriors", "GAW", "West Indies"),
    "barbados royals": ("barbados-royals", "Barbados Royals", "BR", "West Indies"),
    "jamaica tallawahs": ("jamaica-tallawahs", "Jamaica Tallawahs", "JT", "West Indies"),
    "saint lucia kings": ("saint-lucia-kings", "Saint Lucia Kings", "SLK", "West Indies"),
    "st kitts and nevis patriots": ("st-kitts-and-nevis-patriots", "St Kitts and Nevis Patriots", "SNP", "West Indies"),
    "antigua and barbuda falcons": ("antigua-and-barbuda-falcons", "Antigua and Barbuda Falcons", "ABF", "West Indies"),
    # The Hundred
    "birmingham phoenix": ("birmingham-phoenix", "Birmingham Phoenix", "BPH", "England"),
    "london spirit": ("london-spirit", "London Spirit", "LNS", "England"),
    "manchester originals": ("manchester-originals", "Manchester Originals", "MNR", "England"),
    "northern superchargers": ("northern-superchargers", "Northern Superchargers", "NOS", "England"),
    "oval invincibles": ("oval-invincibles", "Oval Invincibles", "OVI", "England"),
    "southern brave": ("southern-brave", "Southern Brave", "SOB", "England"),
    "trent rockets": ("trent-rockets", "Trent Rockets", "TRT", "England"),
    "welsh fire": ("welsh-fire", "Welsh Fire", "WEF", "England"),
    # ILT20
    "abu dhabi knight riders": ("abu-dhabi-knight-riders", "Abu Dhabi Knight Riders", "ADKR", "UAE"),
    "desert vipers": ("desert-vipers", "Desert Vipers", "DV", "UAE"),
    "dubai capitals": ("dubai-capitals", "Dubai Capitals", "DCAP", "UAE"),
    "gulf giants": ("gulf-giants", "Gulf Giants", "GG", "UAE"),
    "mi emirates": ("mi-emirates", "MI Emirates", "MIE", "UAE"),
    "sharjah warriorz": ("sharjah-warriorz", "Sharjah Warriorz", "SW", "UAE"),
    "sharjah warriors": ("sharjah-warriorz", "Sharjah Warriorz", "SW", "UAE"),
}


_FRANCHISE_COMPETITION_BY_ID: dict[str, str] = {
    "chennai-super-kings": "IPL",
    "mumbai-indians": "IPL",
    "royal-challengers-bengaluru": "IPL",
    "kolkata-knight-riders": "IPL",
    "sunrisers-hyderabad": "IPL",
    "rajasthan-royals": "IPL",
    "delhi-capitals": "IPL",
    "punjab-kings": "IPL",
    "gujarat-titans": "IPL",
    "lucknow-super-giants": "IPL",
    "adelaide-strikers": "BBL",
    "brisbane-heat": "BBL",
    "hobart-hurricanes": "BBL",
    "melbourne-renegades": "BBL",
    "melbourne-stars": "BBL",
    "perth-scorchers": "BBL",
    "sydney-sixers": "BBL",
    "sydney-thunder": "BBL",
    "islamabad-united": "PSL",
    "karachi-kings": "PSL",
    "lahore-qalandars": "PSL",
    "multan-sultans": "PSL",
    "peshawar-zalmi": "PSL",
    "quetta-gladiators": "PSL",
    "mi-cape-town": "SA20",
    "durbans-super-giants": "SA20",
    "joburg-super-kings": "SA20",
    "paarl-royals": "SA20",
    "pretoria-capitals": "SA20",
    "sunrisers-eastern-cape": "SA20",
    "trinbago-knight-riders": "CPL",
    "guyana-amazon-warriors": "CPL",
    "barbados-royals": "CPL",
    "jamaica-tallawahs": "CPL",
    "saint-lucia-kings": "CPL",
    "st-kitts-and-nevis-patriots": "CPL",
    "antigua-and-barbuda-falcons": "CPL",
    "birmingham-phoenix": "The Hundred",
    "london-spirit": "The Hundred",
    "manchester-originals": "The Hundred",
    "northern-superchargers": "The Hundred",
    "oval-invincibles": "The Hundred",
    "southern-brave": "The Hundred",
    "trent-rockets": "The Hundred",
    "welsh-fire": "The Hundred",
    "abu-dhabi-knight-riders": "ILT20",
    "desert-vipers": "ILT20",
    "dubai-capitals": "ILT20",
    "gulf-giants": "ILT20",
    "mi-emirates": "ILT20",
    "sharjah-warriorz": "ILT20",
}

_EXTRA_FRANCHISE_ALIASES: dict[str, list[str]] = {
    "chennai-super-kings": ["chennai", "chennai super kings ipl", "csk ipl"],
    "mumbai-indians": ["mumbai indians ipl", "mi ipl"],
    "royal-challengers-bengaluru": [
        "royal challengers bangalore",
        "bengaluru royal challengers",
        "bangalore royal challengers",
        "rcb ipl",
    ],
    "kolkata-knight-riders": ["kolkata", "kolkata knight riders ipl", "kkr ipl"],
    "sunrisers-hyderabad": ["sunrisers hyderabad ipl", "srh ipl"],
    "rajasthan-royals": ["rajasthan royals ipl", "rr ipl"],
    "delhi-capitals": ["delhi daredevils", "delhi capitals ipl", "dc ipl"],
    "punjab-kings": ["kings xi punjab", "kxip", "punjab kings ipl", "pbks ipl"],
    "gujarat-titans": ["gujarat titans ipl", "gt ipl"],
    "lucknow-super-giants": ["lucknow", "lucknow super giants ipl", "lsg ipl"],
}

_FRANCHISE_ALIASES_BY_ID: dict[str, list[str]] = defaultdict(list)
for _alias_key, (_cid, _cname, _cshort, _ccountry) in CANONICAL_FRANCHISE_MAP.items():
    if _alias_key not in _FRANCHISE_ALIASES_BY_ID[_cid]:
        _FRANCHISE_ALIASES_BY_ID[_cid].append(_alias_key)
for _cid, _extras in _EXTRA_FRANCHISE_ALIASES.items():
    for _ex in _extras:
        if _ex not in _FRANCHISE_ALIASES_BY_ID[_cid]:
            _FRANCHISE_ALIASES_BY_ID[_cid].append(_ex)


def _norm_lookup_text(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.strip().lower()).strip()


def lookup_canonical_franchise(name: str) -> tuple[str, str, str, str] | None:
    low = " ".join(name.strip().lower().split())
    if low in CANONICAL_FRANCHISE_MAP:
        return CANONICAL_FRANCHISE_MAP[low]
    norm = _norm_lookup_text(name)
    if not norm:
        return None
    compact = norm.replace(" ", "")
    base = re.sub(r"\s+(?:women|womens|w)$", "", norm).strip()
    for candidate in (norm, base):
        if candidate in CANONICAL_FRANCHISE_MAP:
            return CANONICAL_FRANCHISE_MAP[candidate]
    # Also resolve exact short codes (e.g. 'C.S.K.', 'RCB', 'MI', 'PBKS', 'KXIP') unambiguously.
    short_hits = {
        val[0]: val
        for val in CANONICAL_FRANCHISE_MAP.values()
        if val[2].lower() == compact or val[0].replace("-", " ") == base
    }
    if len(short_hits) == 1:
        return next(iter(short_hits.values()))
    for cid, aliases in _FRANCHISE_ALIASES_BY_ID.items():
        if any(_norm_lookup_text(a) == base or _norm_lookup_text(a).replace(" ", "") == compact for a in aliases):
            for val in CANONICAL_FRANCHISE_MAP.values():
                if val[0] == cid:
                    return val
    return None


def _team_matches_query(entry: dict[str, Any], q_norm: str) -> bool:
    """Case-insensitive, punctuation- and whitespace-normalized, alias-aware team search."""
    if not q_norm:
        return True
    cleaned_q = _norm_lookup_text(q_norm)
    if not cleaned_q:
        return True
    compact_q = cleaned_q.replace(" ", "")
    tokens = cleaned_q.split()
    cid = entry["id"]
    comp = entry.get("competition") or _FRANCHISE_COMPETITION_BY_ID.get(cid) or ""
    aliases = _FRANCHISE_ALIASES_BY_ID.get(cid, [])
    extra_terms = []
    if comp == "IPL":
        extra_terms.extend(["ipl", "indian premier league", "franchise"])
    elif comp == "BBL":
        extra_terms.extend(["bbl", "big bash league", "franchise"])
    elif comp:
        extra_terms.extend([comp.lower(), "franchise"])
    haystack = _norm_lookup_text(
        " ".join(
            filter(
                None,
                [
                    entry["name"],
                    entry.get("short_name"),
                    comp,
                    " ".join(aliases),
                    " ".join(extra_terms),
                ],
            )
        )
    )
    if compact_q and len(compact_q) >= 2:
        exact_hit = lookup_canonical_franchise(q_norm)
        if exact_hit is not None:
            return entry["id"] == exact_hit[0]
    haystack_words = haystack.split()
    return all(any(w.startswith(tok) for w in haystack_words) for tok in tokens)


def _classify_team_identity(name: str, categories: set[str]) -> tuple[str, str | None]:
    """Distinguish national teams, canonical franchises, and domestic clubs accurately."""
    franchise = lookup_canonical_franchise(name)
    if franchise is not None:
        return "franchise_team", franchise[3]
    base = _TEAM_SUFFIX_RE.sub("", name.strip()).strip().lower()
    if base in _NATIONAL_TEAM_BASE_NAMES:
        canonical_country = "United States" if base == "usa" else "UAE" if base == "uae" else "Papua New Guinea" if base == "png" else base.title()
        return "national_team", canonical_country
    if "franchise" in categories:
        return "franchise_team", None
    return "domestic_team", None
_INVALID_PLAYER_NAMES = frozenset(
    {
        "extras",
        "extra",
        "sub",
        "substitute",
        "total",
        "did not bat",
        "yet to bat",
        "fall of wickets",
        "byes",
        "leg byes",
        "wides",
        "no balls",
        "tba",
    }
)
_SUB_PREFIX_RE = re.compile(r"^(?:sub|substitute)\s*\(", re.IGNORECASE)


def _is_valid_venue(venue: str | None) -> bool:
    if not venue:
        return False
    parts = [p.strip() for p in venue.split(",") if p.strip()]
    if not parts:
        return False
    return any(not is_placeholder_team_name(p) for p in parts)


def _is_valid_player_name(name: str | None) -> bool:
    """Reject empty, placeholder, or scorecard summary labels from player profiles."""
    if not name:
        return False
    cleaned = " ".join(name.strip().split())
    if not cleaned:
        return False
    lowered = cleaned.lower()
    if lowered in _INVALID_PLAYER_NAMES or _SUB_PREFIX_RE.match(cleaned):
        return False
    return not is_placeholder_team_name(cleaned)


def make_slug(value: str) -> str:
    return _SLUG_RE.sub("-", value.strip().lower()).strip("-") or "unknown"


def _all_fresh_matches(service: CricketDataSyncService, settings: Settings | None = None) -> list[ExternalMatch]:
    matches, _, _ = service.query_matches(page=1, page_size=1000, settings=settings)
    return matches


def _all_cached_scorecards(
    service: CricketDataSyncService,
    settings: Settings | None = None,
) -> list[ExternalMatchScorecard]:
    """Return cached scorecards strictly belonging to verified public matches only."""
    verified_ids = {m.id for m in _all_fresh_matches(service, settings=settings)}
    return [
        sc
        for sc in service._scorecards_by_id.values()  # noqa: SLF001
        if sc.match_id in verified_ids
    ]


def _canonical_series_name(match: ExternalMatch) -> str:
    return normalize_series_name(match.tournament_name or match.name)


def list_series(
    service: CricketDataSyncService,
    *,
    category: str | None = None,
    match_format: str | None = None,
    q: str | None = None,
    settings: Settings | None = None,
) -> list[dict[str, Any]]:
    matches = _all_fresh_matches(service, settings=settings)
    groups: dict[str, list[ExternalMatch]] = defaultdict(list)
    for m in matches:
        s_name = _canonical_series_name(m)
        groups[s_name].append(m)

    results: list[dict[str, Any]] = []
    q_norm = (q or "").strip().lower()
    for s_name, rows in groups.items():
        cats = sorted({r.category for r in rows})
        fmts = sorted({r.match_format for r in rows})
        is_womens = any(r.is_womens for r in rows)
        if category and category.lower() != "all":
            cat_l = category.strip().lower()
            if cat_l in {"women", "womens", "women's"}:
                if not is_womens:
                    continue
            elif cat_l not in cats:
                continue
        if match_format and match_format.lower() != "all":
            if match_format.strip().upper() not in fmts:
                continue
        if q_norm and q_norm not in s_name.lower() and not any(
            q_norm in r.home_team.name.lower() or q_norm in r.away_team.name.lower()
            for r in rows
        ):
            continue

        teams = sorted(
            {
                t.name
                for r in rows
                for t in (r.home_team, r.away_team)
                if not t.is_placeholder
            }
        )
        venues = sorted({r.venue for r in rows if _is_valid_venue(r.venue)})
        results.append(
            {
                "id": make_slug(s_name),
                "name": s_name,
                "provider": rows[0].provider,
                "attribution": service.provider.attribution,
                "categories": cats,
                "formats": fmts,
                "is_womens": is_womens,
                "match_count": len(rows),
                "live_count": sum(1 for r in rows if is_eligible_live_match(r)),
                "upcoming_count": sum(1 for r in rows if r.match_status == "upcoming"),
                "completed_count": sum(1 for r in rows if r.match_status in {"completed", "abandoned"}),
                "teams": teams,
                "venues": venues,
            }
        )

    results.sort(key=lambda s: (-s["live_count"], -s["match_count"], s["name"]))
    return results


def get_series_detail(
    service: CricketDataSyncService,
    series_id: str,
    *,
    settings: Settings | None = None,
) -> dict[str, Any] | None:
    matches = _all_fresh_matches(service, settings=settings)
    target_rows = [m for m in matches if make_slug(_canonical_series_name(m)) == series_id]
    if not target_rows:
        return None
    s_name = _canonical_series_name(target_rows[0])
    # Sort series fixtures chronologically so match numbering reads sequentially while keeping IDs distinct.
    ordered_rows = sorted(
        target_rows,
        key=lambda r: (
            r.scheduled_at is None,
            r.scheduled_at.timestamp() if r.scheduled_at else 0.0,
            r.provider_match_id,
            r.id,
        ),
    )
    teams = sorted(
        {t.name for r in ordered_rows for t in (r.home_team, r.away_team) if not t.is_placeholder}
    )
    venues = sorted({r.venue for r in ordered_rows if _is_valid_venue(r.venue)})
    match_ids = {r.id for r in ordered_rows}
    series_stats = _compute_stats_from_scorecards(
        [sc for sc in _all_cached_scorecards(service, settings=settings) if sc.match_id in match_ids]
    )
    return {
        "id": series_id,
        "name": s_name,
        "provider": ordered_rows[0].provider,
        "attribution": service.provider.attribution,
        "categories": sorted({r.category for r in ordered_rows}),
        "formats": sorted({r.match_format for r in ordered_rows}),
        "is_womens": any(r.is_womens for r in ordered_rows),
        "match_count": len(ordered_rows),
        "live_count": sum(1 for r in ordered_rows if is_eligible_live_match(r)),
        "upcoming_count": sum(1 for r in ordered_rows if r.match_status == "upcoming"),
        "completed_count": sum(1 for r in ordered_rows if r.match_status in {"completed", "abandoned"}),
        "teams": teams,
        "venues": venues,
        "matches": [serialize_external_match(r) for r in ordered_rows],
        "points_table_available": False,
        "points_table_note": "",
        "squads_available": False,
        "squads_note": "",
        "news_available": False,
        "news_note": "",
        "statistics": series_stats,
    }


def list_teams(
    service: CricketDataSyncService,
    *,
    q: str | None = None,
    include_directory: bool = False,
    settings: Settings | None = None,
) -> list[dict[str, Any]]:
    matches = _all_fresh_matches(service, settings=settings)
    team_map: dict[str, dict[str, Any]] = {}
    q_norm = " ".join((q or "").strip().lower().split())

    for m in matches:
        for team in (m.home_team, m.away_team):
            if team.is_placeholder or is_placeholder_team_name(team.name):
                continue
            # Key strictly by canonical franchise ID (collapsing official aliases like
            # 'Royal Challengers Bangalore' -> 'royal-challengers-bengaluru') or full name slug.
            # NEVER key by short_name ('CAN' collides across 'Canada' and 'Canterbury').
            franchise = lookup_canonical_franchise(team.name)
            slug = franchise[0] if franchise is not None else make_slug(team.name)
            canonical_name = franchise[1] if franchise is not None else team.name
            canonical_short = franchise[2] if franchise is not None else team.short_name
            entry = team_map.setdefault(
                slug,
                {
                    "id": slug,
                    "name": canonical_name,
                    "short_name": canonical_short,
                    "logo_url": team.logo_url,
                    "is_womens": m.is_womens,
                    "categories": set(),
                    "formats": set(),
                    "series": set(),
                    "match_count": 0,
                    "live_count": 0,
                    "upcoming_count": 0,
                    "completed_count": 0,
                    "wins_in_synced": 0,
                    "provider": m.provider,
                    "attribution": service.provider.attribution,
                },
            )
            if not entry["short_name"] and team.short_name:
                entry["short_name"] = team.short_name
            if not entry["logo_url"] and team.logo_url:
                entry["logo_url"] = team.logo_url
            entry["categories"].add(m.category)
            entry["formats"].add(m.match_format)
            if m.tournament_name:
                entry["series"].add(m.tournament_name)
            entry["match_count"] += 1
            if is_eligible_live_match(m):
                entry["live_count"] += 1
            elif m.match_status == "upcoming":
                entry["upcoming_count"] += 1
            elif m.match_status in {"completed", "abandoned"}:
                entry["completed_count"] += 1
                res = (m.result_summary or "").lower()
                if res.startswith(team.name.lower() + " won"):
                    entry["wins_in_synced"] += 1

    # Seed canonical franchise directory identities (e.g., all 10 IPL franchises)
    # when searching or when include_directory=True — zero fabricated matches/stats.
    if q_norm or include_directory:
        seen_dir: set[str] = set()
        for cid, cname, cshort, ccountry in CANONICAL_FRANCHISE_MAP.values():
            if cid in seen_dir or cid in team_map:
                continue
            seen_dir.add(cid)
            comp = _FRANCHISE_COMPETITION_BY_ID.get(cid)
            team_map[cid] = {
                "id": cid,
                "name": cname,
                "short_name": cshort,
                "logo_url": None,
                "is_womens": False,
                "categories": {"franchise"},
                "formats": {"T20"},
                "series": set(),
                "match_count": 0,
                "live_count": 0,
                "upcoming_count": 0,
                "completed_count": 0,
                "wins_in_synced": 0,
                "provider": "krikbuzz-identity-directory",
                "attribution": "Canonical franchise identity (no current source matches)",
                "competition": comp,
                "directory_only": True,
                "_country_override": ccountry,
            }

    out: list[dict[str, Any]] = []
    for entry in team_map.values():
        if not _team_matches_query(entry, q_norm):
            continue
        entity_type, country = _classify_team_identity(entry["name"], entry["categories"])
        country = entry.pop("_country_override", country) or country
        has_logo = bool(entry["logo_url"] and str(entry["logo_url"]).startswith("https://"))
        comp = entry.get("competition") or _FRANCHISE_COMPETITION_BY_ID.get(entry["id"])
        out.append(
            {
                **entry,
                "entity_type": entity_type,
                "country": country,
                "competition": comp,
                "directory_only": bool(entry.get("directory_only", False)),
                "logo_source": service.provider.attribution if has_logo else None,
                "logo_license_note": "Source-provided emblem" if has_logo else None,
                "categories": sorted(entry["categories"]),
                "formats": sorted(entry["formats"]),
                "series": sorted(entry["series"]),
            }
        )
    out.sort(key=lambda t: (bool(t["directory_only"]), -t["match_count"], t["name"]))
    return out


def get_team_profile(
    service: CricketDataSyncService,
    team_id: str,
    *,
    settings: Settings | None = None,
) -> dict[str, Any] | None:
    # Resolve aliases/short codes directly (e.g. 'csk' -> 'chennai-super-kings',
    # 'royal-challengers-bangalore' -> 'royal-challengers-bengaluru').
    alias_lookup = lookup_canonical_franchise(team_id.replace("-", " "))
    canonical_id = alias_lookup[0] if alias_lookup is not None else team_id

    matches = _all_fresh_matches(service, settings=settings)

    def _team_matches_slug(team_name: str) -> bool:
        fr = lookup_canonical_franchise(team_name)
        return (fr[0] if fr is not None else make_slug(team_name)) == canonical_id

    team_matches = [
        m
        for m in matches
        if (not m.home_team.is_placeholder and _team_matches_slug(m.home_team.name))
        or (not m.away_team.is_placeholder and _team_matches_slug(m.away_team.name))
    ]
    teams = {t["id"]: t for t in list_teams(service, include_directory=True, settings=settings)}
    summary = teams.get(canonical_id)
    if summary is None:
        return None
    if not team_matches:
        return {
            **summary,
            "recent_matches": [],
            "upcoming_matches": [],
            "observed_players": [],
            "stats_scope_note": "No matches for this franchise are in the current synced feed.",
            "rankings_available": False,
            "rankings_note": "",
        }

    # Extract player names seen only in already-cached scorecards for this team's matches.
    match_ids = {m.id for m in team_matches}
    observed_players: set[str] = set()
    for sc in _all_cached_scorecards(service, settings=settings):
        if sc.match_id not in match_ids:
            continue
        for inn in sc.innings:
            if summary["name"].lower() in inn.inning.lower():
                for b in inn.batting:
                    if _is_valid_player_name(b.player_name):
                        observed_players.add(b.player_name)

    return {
        **summary,
        "recent_matches": [
            serialize_external_match(m)
            for m in team_matches
            if m.match_status in {"completed", "abandoned", "live"}
        ][:12],
        "upcoming_matches": [
            serialize_external_match(m)
            for m in team_matches
            if m.match_status in {"upcoming", "postponed"}
        ][:12],
        "observed_players": [
            {"id": make_slug(p), "name": p, "photo": get_player_photo(make_slug(p))}
            for p in sorted(observed_players)
        ],
        "stats_scope_note": (
            "Match counts reflect verified matches currently available on Krikbuzz Live — "
            "not official career statistics."
        ),
        "rankings_available": False,
        "rankings_note": "",
    }


def _collect_players(
    service: CricketDataSyncService,
    settings: Settings | None = None,
) -> dict[str, dict[str, Any]]:
    scorecards = _all_cached_scorecards(service, settings=settings)
    players: dict[str, dict[str, Any]] = {}
    for sc in scorecards:
        for inn in sc.innings:
            for bat in inn.batting:
                if not _is_valid_player_name(bat.player_name):
                    continue
                slug = make_slug(bat.player_name)
                p = players.setdefault(
                    slug,
                    {
                        "id": slug,
                        "name": bat.player_name,
                        "matches_seen": set(),
                        "innings_batted": 0,
                        "runs": 0,
                        "balls_faced": 0,
                        "fours": 0,
                        "sixes": 0,
                        "highest_score": 0,
                        "wickets": 0,
                        "runs_conceded": 0,
                        "balls_bowled": 0,
                        "best_bowling_wickets": 0,
                        "best_bowling_runs": None,
                        "recent_performances": [],
                        "provider": sc.provider,
                        "attribution": service.provider.attribution,
                    },
                )
                p["matches_seen"].add(sc.match_id)
                p["innings_batted"] += 1
                r = bat.runs or 0
                b = bat.balls or 0
                p["runs"] += r
                p["balls_faced"] += b
                p["fours"] += bat.fours or 0
                p["sixes"] += bat.sixes or 0
                if r > p["highest_score"]:
                    p["highest_score"] = r
                p["recent_performances"].append(
                    {
                        "match_id": sc.match_id,
                        "inning": inn.inning,
                        "type": "batting",
                        "summary": f"{r} ({b})" + (f" · {bat.dismissal}" if bat.dismissal else ""),
                    }
                )
            for bw in inn.bowling:
                if not _is_valid_player_name(bw.player_name):
                    continue
                slug = make_slug(bw.player_name)
                p = players.setdefault(
                    slug,
                    {
                        "id": slug,
                        "name": bw.player_name,
                        "matches_seen": set(),
                        "innings_batted": 0,
                        "runs": 0,
                        "balls_faced": 0,
                        "fours": 0,
                        "sixes": 0,
                        "highest_score": 0,
                        "wickets": 0,
                        "runs_conceded": 0,
                        "balls_bowled": 0,
                        "best_bowling_wickets": 0,
                        "best_bowling_runs": None,
                        "recent_performances": [],
                        "provider": sc.provider,
                        "attribution": service.provider.attribution,
                    },
                )
                p["matches_seen"].add(sc.match_id)
                w = bw.wickets or 0
                rc = bw.runs or 0
                p["wickets"] += w
                p["runs_conceded"] += rc
                if bw.overs:
                    parts = bw.overs.split(".")
                    try:
                        ov = int(parts[0])
                        extra_b = int(parts[1]) if len(parts) > 1 else 0
                        p["balls_bowled"] += ov * 6 + extra_b
                    except ValueError:
                        pass
                if (
                    w > p["best_bowling_wickets"]
                    or (w == p["best_bowling_wickets"] and w > 0 and (p["best_bowling_runs"] is None or rc < p["best_bowling_runs"]))
                ):
                    p["best_bowling_wickets"] = w
                    p["best_bowling_runs"] = rc
                p["recent_performances"].append(
                    {
                        "match_id": sc.match_id,
                        "inning": inn.inning,
                        "type": "bowling",
                        "summary": f"{bw.overs or '-'} ov · {rc} runs · {w} wkts",
                    }
                )
    return players


def _format_player_record(p: dict[str, Any]) -> dict[str, Any]:
    bf = p["balls_faced"]
    bb = p["balls_bowled"]
    sr = round((p["runs"] / bf) * 100.0, 2) if bf > 0 else None
    econ = round((p["runs_conceded"] / (bb / 6.0)), 2) if bb > 0 else None
    best_bowl = (
        f"{p['best_bowling_wickets']}/{p['best_bowling_runs']}"
        if p["best_bowling_wickets"] > 0 and p["best_bowling_runs"] is not None
        else None
    )
    return {
        "id": p["id"],
        "name": p["name"],
        "provider": p["provider"],
        "attribution": p["attribution"],
        "photo": get_player_photo(p["id"]),
        "matches_in_cache": len(p["matches_seen"]),
        "innings_batted": p["innings_batted"],
        "runs": p["runs"],
        "balls_faced": bf,
        "fours": p["fours"],
        "sixes": p["sixes"],
        "highest_score": p["highest_score"],
        "strike_rate": sr,
        "wickets": p["wickets"],
        "runs_conceded": p["runs_conceded"],
        "economy": econ,
        "best_bowling": best_bowl,
        "recent_performances": p["recent_performances"][:10],
        "scope_note": (
            "Match-derived stats from loaded scorecards only — NOT official career statistics."
        ),
    }


def list_players(
    service: CricketDataSyncService,
    *,
    q: str | None = None,
    settings: Settings | None = None,
) -> tuple[list[dict[str, Any]], int]:
    raw_players = _collect_players(service, settings=settings)
    cached_sc_count = len(_all_cached_scorecards(service, settings=settings))
    q_norm = (q or "").strip().lower()
    items = [
        _format_player_record(p)
        for p in raw_players.values()
        if not q_norm or q_norm in p["name"].lower()
    ]
    items.sort(key=lambda x: (-x["runs"], -x["wickets"], x["name"]))
    return items, cached_sc_count


def get_player_profile(
    service: CricketDataSyncService,
    player_id: str,
    *,
    settings: Settings | None = None,
) -> dict[str, Any] | None:
    raw = _collect_players(service, settings=settings).get(player_id)
    if raw is None:
        return None
    return _format_player_record(raw)


def _compute_stats_from_scorecards(scorecards: list[ExternalMatchScorecard]) -> dict[str, Any]:
    bat_rows: list[dict[str, Any]] = []
    bowl_rows: list[dict[str, Any]] = []
    by_batter: dict[str, dict[str, Any]] = {}
    by_bowler: dict[str, dict[str, Any]] = {}

    for sc in scorecards:
        for inn in sc.innings:
            for b in inn.batting:
                if not _is_valid_player_name(b.player_name):
                    continue
                slug = make_slug(b.player_name)
                r = b.runs or 0
                bl = b.balls or 0
                bat_rows.append(
                    {
                        "player_id": slug,
                        "player_name": b.player_name,
                        "runs": r,
                        "balls": bl,
                        "strike_rate": b.strike_rate,
                        "match_id": sc.match_id,
                        "inning": inn.inning,
                    }
                )
                agg = by_batter.setdefault(slug, {"player_id": slug, "player_name": b.player_name, "runs": 0, "balls": 0, "innings": 0})
                agg["runs"] += r
                agg["balls"] += bl
                agg["innings"] += 1
            for bw in inn.bowling:
                if not _is_valid_player_name(bw.player_name):
                    continue
                slug = make_slug(bw.player_name)
                w = bw.wickets or 0
                rc = bw.runs or 0
                bowl_rows.append(
                    {
                        "player_id": slug,
                        "player_name": bw.player_name,
                        "wickets": w,
                        "runs": rc,
                        "overs": bw.overs,
                        "economy": bw.economy,
                        "match_id": sc.match_id,
                        "inning": inn.inning,
                    }
                )
                agg = by_bowler.setdefault(slug, {"player_id": slug, "player_name": bw.player_name, "wickets": 0, "runs": 0, "innings": 0})
                agg["wickets"] += w
                agg["runs"] += rc
                agg["innings"] += 1

    top_scorers = sorted(
        [
            {
                **v,
                "photo": get_player_photo(v["player_id"]),
                "strike_rate": round((v["runs"] / v["balls"]) * 100.0, 2) if v["balls"] > 0 else None,
            }
            for v in by_batter.values()
        ],
        key=lambda x: (-x["runs"], x["balls"]),
    )[:10]
    top_wickets = sorted(
        [{**v, "photo": get_player_photo(v["player_id"])} for v in by_bowler.values()],
        key=lambda x: (-x["wickets"], x["runs"]),
    )[:10]
    highest_scores = sorted(
        [{**v, "photo": get_player_photo(v["player_id"])} for v in bat_rows],
        key=lambda x: (-x["runs"], x["balls"]),
    )[:10]
    best_bowling = sorted(
        [{**r, "photo": get_player_photo(r["player_id"])} for r in bowl_rows if r["wickets"] > 0],
        key=lambda x: (-x["wickets"], x["runs"]),
    )[:10]

    return {
        "cached_scorecards_count": len(scorecards),
        "top_run_scorers": top_scorers,
        "top_wicket_takers": top_wickets,
        "highest_scores": highest_scores,
        "best_bowling_figures": best_bowling,
        "disclaimer": (
            "Match-derived figures from loaded match scorecards only — NOT official career or "
            "tournament-wide statistics."
        ),
    }


def get_platform_statistics(
    service: CricketDataSyncService,
    *,
    match_format: str | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    scorecards = _all_cached_scorecards(service, settings=settings)
    if match_format and match_format.lower() != "all":
        fmt = match_format.strip().upper()
        matches_by_id = {m.id: m for m in _all_fresh_matches(service, settings=settings)}
        scorecards = [
            sc for sc in scorecards if sc.match_id in matches_by_id and matches_by_id[sc.match_id].match_format == fmt
        ]
    return {
        "period": "Currently cached scorecards",
        "format": (match_format or "all").upper(),
        "attribution": service.provider.attribution,
        **_compute_stats_from_scorecards(scorecards),
    }


def global_platform_search(
    service: CricketDataSyncService,
    *,
    q: str,
    match_format: str | None = None,
    category: str | None = None,
    status: str | None = None,
    page: int = 1,
    page_size: int = 20,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Unified zero-provider-hit search over cached matches, series, teams, and cached players."""
    matches, matches_total, _ = service.query_matches(
        q=q,
        match_format=match_format,
        category=category,
        status=status,
        page=page,
        page_size=page_size,
        settings=settings,
    )
    series = list_series(service, q=q, match_format=match_format, category=category, settings=settings)[:8]
    teams = list_teams(service, q=q, settings=settings)[:8]
    players, cached_sc_count = list_players(service, q=q, settings=settings)
    return {
        "query": q.strip(),
        "matches_total": matches_total,
        "matches": [serialize_external_match(m) for m in matches],
        "series": series,
        "teams": teams,
        "players": players[:8],
        "cached_scorecards_count": cached_sc_count,
        "attribution": service.provider.attribution,
    }
