# Global Cricket Data Provider Research (Free API Only)

**Research Date:** 2026-12-23  
**Budget Constraint:** Strictly **\$0/month free API only** (no paid plans, no credit-card trials that auto-convert, no unauthorized scraping of Cricbuzz/ESPNcricinfo).

## 1. Provider Comparison Matrix

| Provider | Permanent Free Tier | Request Quota | Live Scores | Upcoming Fixtures | Completed / Scorecards | Intl / Domestic / Franchise | Women's Coverage | Ball-by-Ball on Free Tier | Public Website / Commercial Terms | API Key Required |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **CricketData.org (formerly CricAPI)** | **Yes** (`\$0/mo` Lifetime Free, no card) | **100 hits / day** (`info.hitsToday`, `info.hitsLimit`) | Yes (`currentMatches`, `cricScore`) | Yes (`matches`, `cricScore`) | Yes (`match_info`, `match_scorecard`) | Major international, domestic, and franchise series | Partial (depends on series feed; must not assume complete women's domestic coverage) | Often restricted/unavailable on basic free matches; endpoint docs exist (`match_bbb`) but free tier cannot be assumed to supply BBB | Commercial/public web use permitted under fair use; attribution requested/recommended; no multi-account key hoarding | Yes (free registered key; ~30s latency vs ~5m unregistered) |
| **OpenCricketAPI** | Yes (Starter key) | 1,000 req / month (10 req / min) | **No** (paid tier required) | **No** (paid tier required) | Yes (past 12 months archive, Cricsheet ODC-By) | Historical international & major leagues | Historical only (Cricsheet-sourced) | Historical archive only | Attribution (ODC-By) | Yes |
| **Sportmonks Cricket API** | **No** (14-day trial only, payment method required) | 2,000 calls / hr (trial/paid) | Trial/paid only | Trial/paid only | Trial/paid only | Paid plans scale by league count (`€29`–`€75+/mo`) | Trial/paid only | Trial/paid only | Commercial on paid subscription | Yes |
| **EntitySport Cricket API** | **No** (trial/sandbox only) | Paid from `~\$150/mo` | Trial/paid only | Trial/paid only | Trial/paid only | Broad on paid tiers | Paid tiers | Paid tiers | Commercial on paid plan | Yes |
| **TheSportsDB** | Yes (shared key `123`) | 30–100 req / min (heavily restricted search/bulk) | Limited / no live ball-by-ball | Limited metadata | Basic scores/metadata only | Heavily focused on non-cricket sports & artwork | Minimal | **No** | Community metadata; supporter tier `\$9/mo` for full access | Shared test key (`123`) |
| **Cricsheet (direct downloads)** | Yes (ODC-By open data) | Static archives | **No** (not live) | **No** | Historical JSON/YAML/CSV only | Extensive intl + major franchise | Good historical women's coverage | Historical only | Open Data Commons Attribution (ODC-By) | No |

## 2. Selected Provider

**Selected Provider:** **CricketData.org (formerly CricAPI)** (`https://api.cricapi.com/v1`)

### Selection Rationale
- It is the **only** legitimate provider verified with a **permanent \$0/month free tier** (no credit card, no expiring trial) that simultaneously delivers **live matches, upcoming fixtures, and recently completed match scorecards** via a documented REST API while permitting public-facing/commercial web usage.
- We integrate **one** provider cleanly behind a provider-independent adapter (`backend/app/services/cricket_data/`) so another provider can be swapped in later without rewriting the frontend.

### Official Documentation Links
- Pricing & free tier: https://cricketdata.org/
- API docs & endpoints (`currentMatches`, `matches`, `cricScore`, `match_info`, `match_scorecard`): https://cricketdata.org/cricket-data-formats/
- Terms & Fair Use / key security: https://cricketdata.org/terms-and-conditions/ *(verify active terms & attribution wording in your dashboard before public commercial launch)*

## 3. Verified Free-Tier Limitations & Coverage Gaps

1. **Strict 100 hits/day quota:** Every uncached upstream call consumes 1 hit. Without server-side TTL caching and shared sync intervals, even a few active users would exhaust the quota in minutes.
2. **Latency (~30 seconds):** Registered free keys update roughly every 30 seconds — **not** a sub-second live feed. Krikbuzz Live explicitly labels real provider matches as provider-polled rather than real-time WebSocket balls.
3. **Ball-by-ball (BBB) availability:** Free-tier responses commonly omit or restrict live ball-by-ball text commentary. When absent, the UI displays an explicit unavailable notice — Krikbuzz Live never synthesizes missing balls or commentary.
4. **Incomplete taxonomy fields:** `currentMatches` / `matches` payloads do not always include dedicated structured `category` (`international` / `domestic` / `franchise`), `country`, `is_womens`, `toss`, `partnerships`, or `logo_url` fields. Unknown fields are preserved as `null` / `"other"` rather than guessed aggressively.
5. **Response security quirk:** CricketData.org v1 JSON envelopes echo `"apikey": "<KEY>"`. Our backend client strips `apikey` immediately upon JSON parsing and never logs URLs, headers, or echoed keys.
6. **Logo/emblem licensing:** Team logos are rendered **only** when returned over `https://` by the provider (with safe fallbacks to short-name badges).
7. **Attribution:** Display `"Data powered by CricketData.org"` on real-match views and footer surfaces.

## 4. Rate-Limit & Caching Strategy (Staying Safely Under 100 Hits/Day)

| Sync / Endpoint | Default Interval / TTL | Estimated Hits / Day |
| --- | --- | --- |
| Live matches (`currentMatches`) | Every **30 min** (`CRICKET_LIVE_SYNC_INTERVAL_SECONDS=1800`) | **48 hits / day** |
| Upcoming & recent fixtures (`matches`) | Every **6 hours** (`CRICKET_FIXTURE_SYNC_INTERVAL_SECONDS=21600`) | **4 hits / day** |
| Completed refresh (`cricScore` optional) | Every **60 min** (`CRICKET_COMPLETED_SYNC_INTERVAL_SECONDS=3600`) | **24 hits / day** *(reuses cached snapshot when skipped)* |
| On-demand match info / scorecard (`match_scorecard`) | **10 min TTL** cache (live) / **24 hr TTL** (completed) | Bounded from remaining **~24–48 hits / day** headroom |

- Backend **never** allows individual browser tabs to hit CricketData.org directly.
- Quota telemetry (`info.hitsToday`, `info.hitsLimit`) is parsed from every response and exposed safely via `GET /api/global/status`. When `hitsToday >= hitsLimit` (or HTTP `429` occurs), requests pause until reset / `Retry-After` expires and serve the last verified cached snapshot marked as stale.
- If `CRICKET_DATA_API_KEY` is unset, Krikbuzz Live starts cleanly, serves empty honest lists with `provider_status="not_configured"`, and keeps the separate `DEMO / SIMULATOR` match fully operational.

## 5. Unsupported Features on Free Tier

- Guaranteed sub-second live ball-by-ball updates.
- Complete global coverage of every regional domestic/associate/women's tournament.
- Guaranteed partnership breakdowns, wagon wheels, Hawkeye, or live copyrighted commentary narration.
- High-traffic concurrent production scaling without upgrading to a paid API tier.
