"""Comprehensive mocked tests for global real cricket data integration (Phase 09.5).

Covers:
- CricketDataOrgClient HTTP handling, retries, timeouts, 401/403, 429 + Retry-After,
  5xx outages, invalid JSON, HTTP 200 status="failure", and apikey stripping/masking.
- Normalizer sanitization (HTML/control chars, https://-only logos, UTC datetimes,
  partial/missing fields, categories, women's detection, format normalization).
- CricketDataCacheService TTL, bounded memory fallback, Redis fallback, quota tracking.
- CricketDataSyncService idempotent upsert, demo isolation, filtering, pagination,
  error cooldowns, and scorecard caching.
- FastAPI endpoints: GET /api/global/status, GET /api/global/matches,
  GET /api/global/matches/{id}, and unified GET /api/matches/{id}/scorecard.
"""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import global_cricket as global_cricket_api
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models import Ball, Innings, Match, Team
from app.services.cricket_data.base import (
    CricketDataAuthError,
    CricketDataQuotaGuardError,
    CricketDataRateLimitError,
    CricketDataTimeoutError,
    CricketDataUnavailableError,
    ExternalInningsScore,
    ExternalMatch,
    ExternalMatchScorecard,
    ExternalScorecardInnings,
    ExternalTeam,
    ProviderListResponse,
    ProviderQuotaInfo,
    ProviderScorecardResponse,
)
from app.services.cricket_data.cache_service import CricketDataCacheService
from app.services.cricket_data.normalizer import (
    clean_text,
    normalize_cricketdata_cricscore,
    normalize_cricketdata_match,
    normalize_cricketdata_scorecard,
    parse_utc_datetime,
    safe_https_url,
    strip_sensitive_envelope,
)
from app.services.cricket_data.provider_client import CricketDataOrgClient
from app.services.cricket_data.status_validator import validate_match_status
from app.services.cricket_data.sync_service import CricketDataSyncService

FAKE_CRICKET_KEY = "cd_test_key_never_leak_or_log_987654321"


def _settings_with_key(
    key: str | None = FAKE_CRICKET_KEY,
    *,
    cricket_sync_enabled: bool = False,
) -> Settings:
    return Settings(
        _env_file=None,
        cricket_data_api_key=key,
        cricket_data_base_url="https://api.cricapi.com/v1",
        cricket_data_timeout_seconds=5.0,
        cricket_sync_enabled=cricket_sync_enabled,
    )


def _sample_provider_match(
    match_id: str = "ext-101",
    *,
    name: str = "India vs Australia, 1st T20I",
    match_type: str = "t20",
    started: bool = True,
    ended: bool = False,
    status_text: str = "India need 18 runs in 12 balls",
    date_gmt: str = "2026-12-23T14:00:00Z",
    venue: str = "Wankhede Stadium, Mumbai, India",
    logo_url: str | None = "https://cdn.example.com/ind.png",
) -> dict:
    return {
        "id": match_id,
        "name": name,
        "matchType": match_type,
        "status": status_text,
        "venue": venue,
        "dateTimeGMT": date_gmt,
        "matchStarted": started,
        "matchEnded": ended,
        "teams": ["India", "Australia"],
        "teamInfo": [
            {"name": "India", "shortname": "IND", "img": logo_url},
            {"name": "Australia", "shortname": "AUS", "img": "http://insecure.example.com/aus.png"},
        ],
        "score": [
            {"r": 182, "w": 4, "o": 20, "inning": "Australia Inning 1"},
            {"r": 165, "w": 3, "o": 18, "inning": "India Inning 1"},
        ],
        "tossWinner": "India",
        "tossChoice": "bowl",
    }


def _sample_external_match(
    match_id: str = "cricketdata:m-1",
    *,
    status: str = "live",
    fmt: str = "T20",
    category: str = "international",
    is_womens: bool = False,
    tournament: str | None = "Bilateral T20I Series",
    country: str | None = "India",
    home: str = "India",
    away: str = "Australia",
    scheduled_at: datetime | None = datetime(2026, 12, 23, 14, 0, tzinfo=timezone.utc),
    venue: str | None = "Wankhede Stadium, India",
) -> ExternalMatch:
    pid = match_id.split(":", 1)[-1]
    return ExternalMatch(
        id=match_id,
        provider="cricketdata",
        provider_match_id=pid,
        name=f"{home} vs {away}",
        match_status=status,  # type: ignore[arg-type]
        status_text="In progress" if status == "live" else ("Match scheduled" if status == "upcoming" else f"{home} won by 5 wickets"),
        match_format=fmt,  # type: ignore[arg-type]
        category=category,  # type: ignore[arg-type]
        is_womens=is_womens,
        tournament_name=tournament,
        country=country,
        venue=venue,
        scheduled_at=scheduled_at,
        home_team=ExternalTeam(name=home, short_name=home[:3].upper(), logo_url="https://cdn.example.com/logo.png"),
        away_team=ExternalTeam(name=away, short_name=away[:3].upper(), logo_url=None),
        scores=(ExternalInningsScore(inning=f"{home} 1st", runs=140, wickets=2, overs="15.0"),),
        result_summary=f"{home} won by 5 wickets" if status == "completed" else None,
        source_updated_at=datetime.now(timezone.utc),
        last_provider_fetch_at=datetime.now(timezone.utc),
        status_confidence="verified",
        status_reason="test_fixture_verified",
    )


class _FakeProvider:
    provider_name = "cricketdata"
    attribution = "Data powered by CricketData.org"

    def __init__(self) -> None:
        self.current_res: ProviderListResponse | Exception = ProviderListResponse()
        self.fixtures_res: ProviderListResponse | Exception = ProviderListResponse()
        self.scorecard_res: ProviderScorecardResponse | Exception | None = None
        self.calls: list[str] = []

    async def fetch_current_matches(self) -> ProviderListResponse:
        self.calls.append("current")
        if isinstance(self.current_res, Exception):
            raise self.current_res
        return self.current_res

    async def fetch_fixtures(self) -> ProviderListResponse:
        self.calls.append("fixtures")
        if isinstance(self.fixtures_res, Exception):
            raise self.fixtures_res
        return self.fixtures_res

    async def fetch_match_scorecard(self, provider_match_id: str) -> ProviderScorecardResponse:
        self.calls.append(f"scorecard:{provider_match_id}")
        if isinstance(self.scorecard_res, Exception):
            raise self.scorecard_res
        if self.scorecard_res is None:
            raise CricketDataUnavailableError("Not found.")
        return self.scorecard_res


def _make_demo_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fks(dbapi_connection, _record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    with factory() as db:
        t1 = Team(name="Krikbuzz Strikers", short_name="KBS")
        t2 = Team(name="Neon Titans", short_name="NTC")
        db.add_all([t1, t2])
        db.flush()
        match = Match(
            id="demo",
            home_team_id=t1.id,
            away_team_id=t2.id,
            competition_name="Krikbuzz Demo Series",
            venue="Digital Arena",
            match_status="live",
            current_innings=1,
            scheduled_at=datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc),
        )
        db.add(match)
        db.flush()
        inn = Innings(match_id="demo", innings_number=1, batting_team_id=t1.id, bowling_team_id=t2.id)
        db.add(inn)
        db.flush()
        db.add(
            Ball(
                match_id="demo",
                innings_id=inn.id,
                sequence_number=1,
                over_number=0,
                ball_in_over=1,
                batsman_runs=4,
                extras=0,
                total_runs=4,
                is_legal_delivery=True,
                striker_name="Demo Batter",
                bowler_name="Demo Bowler",
                is_simulated=True,
            )
        )
        db.commit()
    return engine, factory


# ── Normalizer & Sanitization ──────────────────────────────────────────────


def test_normalizer_strips_apikey_html_insecure_logos_and_parses_utc() -> None:
    cleaned = strip_sensitive_envelope({"apikey": FAKE_CRICKET_KEY, "status": "success", "data": []})
    assert "apikey" not in cleaned
    assert cleaned["status"] == "success"

    assert clean_text("  <b>Hello</b>\x00\nWorld  ") == "Hello World"
    assert clean_text("   ") is None
    assert safe_https_url("https://cdn.example.com/logo.png") == "https://cdn.example.com/logo.png"
    assert safe_https_url("http://cdn.example.com/logo.png") is None
    assert safe_https_url("javascript:alert(1)") is None

    dt = parse_utc_datetime("2026-12-23T14:30:00Z")
    assert dt == datetime(2026, 12, 23, 14, 30, tzinfo=timezone.utc)
    dt_naive = parse_utc_datetime("2026-12-23T14:30:00")
    assert dt_naive is not None and dt_naive.tzinfo == timezone.utc

    raw = _sample_provider_match(
        name="<b>India Women</b> vs Australia Women, 2nd ODI",
        match_type="odi",
        venue="Melbourne Cricket Ground, Australia",
    )
    norm = normalize_cricketdata_match(raw)
    assert norm is not None
    assert norm.id == "cricketdata:ext-101"
    assert norm.name == "India Women vs Australia Women, 2nd ODI"
    assert norm.match_format == "ODI"
    assert norm.category == "international"
    assert norm.is_womens is True
    assert norm.country == "Australia"
    assert norm.home_team.logo_url == "https://cdn.example.com/ind.png"
    # Insecure http:// logo MUST be dropped.
    assert norm.away_team.logo_url is None
    assert norm.toss_info == "India elected to bowl"
    assert len(norm.scores) == 2


def test_normalizer_handles_missing_and_partial_fields_without_fabricating() -> None:
    assert normalize_cricketdata_match(None) is None
    assert normalize_cricketdata_match({"name": "Missing ID"}) is None

    minimal = normalize_cricketdata_match({"id": "min-1", "teams": ["Side A"]})
    assert minimal is not None
    assert minimal.match_status == "unknown"
    assert minimal.match_format == "OTHER"
    assert minimal.scores == ()
    assert minimal.venue is None
    assert minimal.toss_info is None
    assert minimal.result_summary is None
    assert minimal.scheduled_at is None
    assert minimal.home_team.name == "Side A"
    assert minimal.away_team.name == "TBD"

    sc, match = normalize_cricketdata_scorecard(
        {
            "id": "sc-1",
            "name": "Team A vs Team B, IPL Final",
            "matchType": "t20",
            "matchStarted": True,
            "matchEnded": True,
            "status": "Team A won by 6 runs",
            "scorecard": [
                {
                    "inning": "Team A Inning 1",
                    "batting": [
                        {
                            "batsman": {"name": "A. Batter"},
                            "dismissal-text": "not out",
                            "r": 55,
                            "b": 34,
                            "4s": 6,
                            "6s": 2,
                            "sr": 161.76,
                        }
                    ],
                    "bowling": [
                        {
                            "bowler": {"name": "B. Bowler"},
                            "o": 4,
                            "m": 0,
                            "r": 28,
                            "w": 2,
                            "eco": 7.0,
                        }
                    ],
                    "extras": {"r": 5, "w": 3, "lb": 2},
                    "totals": {"R": 180, "W": 5, "O": 20},
                }
            ],
        },
        fallback_match_id="sc-1",
    )
    assert match is not None and match.category == "franchise"
    assert sc.ball_by_ball_available is False
    assert sc.ball_by_ball == ()
    assert sc.partnerships == ()
    assert len(sc.innings) == 1
    assert sc.innings[0].extras_total == 5
    assert sc.innings[0].extras_detail == "wd 3, lb 2"
    assert sc.innings[0].total_summary == "180/5 (20 ov)"


# ── HTTP Client Security & Error Handling ──────────────────────────────────


def test_provider_client_success_strips_apikey_and_never_logs_secret(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params.get("apikey") == FAKE_CRICKET_KEY
        return httpx.Response(
            200,
            json={
                "apikey": FAKE_CRICKET_KEY,
                "status": "success",
                "info": {"hitsToday": 12, "hitsLimit": 100},
                "data": [_sample_provider_match()],
            },
        )

    client = CricketDataOrgClient(transport=httpx.MockTransport(_handler))
    with caplog.at_level(logging.DEBUG):
        res = asyncio.run(
            client.fetch_current_matches(settings=_settings_with_key(cricket_sync_enabled=True))
        )

    assert len(res.matches) == 1
    assert res.quota.hits_today == 12
    assert res.quota.hits_limit == 100
    assert FAKE_CRICKET_KEY not in caplog.text
    assert FAKE_CRICKET_KEY not in json.dumps(res.matches[0].name)


def test_provider_client_error_modes_and_retries(caplog: pytest.LogCaptureFixture) -> None:
    # 1. Missing API key
    client_no_key = CricketDataOrgClient(transport=httpx.MockTransport(lambda _r: httpx.Response(200)))
    with pytest.raises(CricketDataAuthError):
        asyncio.run(
            client_no_key.fetch_current_matches(
                settings=_settings_with_key(None, cricket_sync_enabled=True)
            )
        )

    # 2. HTTP 401/403
    for code in (401, 403):
        c = CricketDataOrgClient(transport=httpx.MockTransport(lambda _r, s=code: httpx.Response(s)))
        with pytest.raises(CricketDataAuthError):
            asyncio.run(c.fetch_current_matches(settings=_settings_with_key(cricket_sync_enabled=True)))

    # 3. HTTP 429 with Retry-After
    c429 = CricketDataOrgClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(429, headers={"Retry-After": "120"}))
    )
    with pytest.raises(CricketDataRateLimitError) as exc_429:
        asyncio.run(c429.fetch_current_matches(settings=_settings_with_key(cricket_sync_enabled=True)))
    assert exc_429.value.retry_after_seconds == 120.0

    # 4. Invalid JSON
    cbad = CricketDataOrgClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=b"not-json"))
    )
    with pytest.raises(CricketDataUnavailableError, match="invalid JSON"):
        asyncio.run(cbad.fetch_current_matches(settings=_settings_with_key(cricket_sync_enabled=True)))

    # 5. HTTP 200 status="failure" quota & auth
    cquota = CricketDataOrgClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                json={"apikey": FAKE_CRICKET_KEY, "status": "failure", "reason": "Blocked hits limit"},
            )
        )
    )
    with pytest.raises(CricketDataRateLimitError):
        asyncio.run(cquota.fetch_fixtures(settings=_settings_with_key(cricket_sync_enabled=True)))

    # 6. Transient 500 recovers on retry
    attempts = {"n": 0}

    def _flaky(_req: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={"status": "success", "info": {"hitsToday": 2, "hitsLimit": 100}, "data": []},
        )

    cflaky = CricketDataOrgClient(
        transport=httpx.MockTransport(_flaky),
        max_retries=2,
        base_backoff_seconds=0.01,
    )
    res = asyncio.run(cflaky.fetch_current_matches(settings=_settings_with_key(cricket_sync_enabled=True)))
    assert attempts["n"] == 2
    assert res.matches == []

    # 7. Timeout raises CricketDataTimeoutError
    def _timeout(_req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    ct = CricketDataOrgClient(
        transport=httpx.MockTransport(_timeout),
        max_retries=1,
        base_backoff_seconds=0.01,
    )
    with caplog.at_level(logging.WARNING):
        with pytest.raises(CricketDataTimeoutError):
            asyncio.run(ct.fetch_current_matches(settings=_settings_with_key(cricket_sync_enabled=True)))
    assert FAKE_CRICKET_KEY not in caplog.text


# ── Cache, Quota, Sync Service ─────────────────────────────────────────────


def test_cache_service_ttl_and_quota_exhaustion() -> None:
    fake_redis = MagicMock(is_connected=False, client=None)
    cache = CricketDataCacheService(redis_mgr=fake_redis)

    assert cache.is_quota_exhausted() is False
    cache.record_quota(99, 100)
    assert cache.is_quota_exhausted() is False
    cache.record_quota(100, 100)
    assert cache.is_quota_exhausted() is True

    asyncio.run(cache.set_json("k1", {"hello": "world"}, ttl_seconds=60))
    assert asyncio.run(cache.get_json("k1")) == {"hello": "world"}
    assert asyncio.run(cache.get_json("missing")) is None

    cache.set_cooldown(15)
    assert cache.is_in_cooldown() is True
    assert cache.remaining_cooldown_seconds() >= 1


def test_sync_service_deduplicates_isolates_demo_filters_and_caches_scorecard() -> None:
    provider = _FakeProvider()
    cache = CricketDataCacheService(redis_mgr=MagicMock(is_connected=False, client=None))
    service = CricketDataSyncService(provider=provider, cache=cache)
    cfg = _settings_with_key()

    # Provider accidentally returning id="demo" must be ignored.
    demo_impostor = _sample_external_match("demo", home="Fake", away="Fake2")
    m1 = _sample_external_match("cricketdata:1", status="live", fmt="T20", category="international", country="India")
    m2 = _sample_external_match(
        "cricketdata:2",
        status="upcoming",
        fmt="ODI",
        category="franchise",
        tournament="WPL 2026",
        is_womens=True,
        home="Mumbai Women",
        away="Delhi Women",
        scheduled_at=datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc),
    )
    m3 = _sample_external_match(
        "cricketdata:3",
        status="completed",
        fmt="TEST",
        category="domestic",
        tournament="Ranji Trophy",
        country="India",
        home="Karnataka",
        away="Tamil Nadu",
        scheduled_at=datetime(2026, 12, 20, 4, 0, tzinfo=timezone.utc),
    )
    provider.current_res = ProviderListResponse(
        matches=[demo_impostor, m1, m1],
        quota=ProviderQuotaInfo(hits_today=5, hits_limit=100),
    )
    provider.fixtures_res = ProviderListResponse(
        matches=[m2, m3],
        quota=ProviderQuotaInfo(hits_today=6, hits_limit=100),
    )

    assert asyncio.run(service.sync_live(settings=cfg)) == 3
    assert asyncio.run(service.sync_fixtures(settings=cfg)) == 2
    assert service.get_match("demo") is None

    all_items, total, tournaments = service.query_matches()
    assert total == 3
    assert [m.match_status for m in all_items] == ["live", "upcoming", "completed"]
    assert "WPL 2026" in tournaments

    womens, w_total, _ = service.query_matches(category="women")
    assert w_total == 1 and womens[0].id == "cricketdata:2"

    ranji, r_total, _ = service.query_matches(q="karnataka", date_prefix="2026-12-20")
    assert r_total == 1 and ranji[0].id == "cricketdata:3"

    p1, _, _ = service.query_matches(page=1, page_size=2)
    p2, _, _ = service.query_matches(page=2, page_size=2)
    assert len(p1) == 2 and len(p2) == 1

    # Scorecard caching prevents duplicate provider calls
    provider.scorecard_res = ProviderScorecardResponse(
        scorecard=ExternalMatchScorecard(
            match_id="cricketdata:1",
            provider="cricketdata",
            provider_match_id="1",
            innings=(ExternalScorecardInnings(inning="India 1st"),),
            ball_by_ball_available=False,
        ),
        match=m1,
        quota=ProviderQuotaInfo(hits_today=7, hits_limit=100),
    )
    sc1 = asyncio.run(service.get_scorecard("cricketdata:1", settings=cfg))
    sc2 = asyncio.run(service.get_scorecard("cricketdata:1", settings=cfg))
    assert sc1 is not None and sc2 is not None
    assert provider.calls.count("scorecard:1") == 1

    # Rate limit error sets cooldown and skips subsequent polls
    provider.current_res = CricketDataRateLimitError("Limit hit", retry_after_seconds=300)
    assert asyncio.run(service.sync_live(settings=cfg)) == 0
    assert service.get_status(cfg).status == "rate_limited"
    calls_before = len(provider.calls)
    assert asyncio.run(service.sync_live(settings=cfg)) == 0
    assert len(provider.calls) == calls_before


# ── FastAPI Global Cricket & Unified Scorecard Endpoints ───────────────────


def test_global_cricket_api_unconfigured_configured_and_unified_scorecard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, factory = _make_demo_db()
    provider = _FakeProvider()
    fake_service = CricketDataSyncService(
        provider=provider,
        cache=CricketDataCacheService(redis_mgr=MagicMock(is_connected=False, client=None)),
    )

    def _override_db():
        with factory() as session:
            yield session

    monkeypatch.setattr(global_cricket_api, "cricket_data_sync_service", fake_service)
    monkeypatch.setattr(global_cricket_api, "get_settings", lambda: _settings_with_key(None))
    import app.main as app_main

    monkeypatch.setattr(app_main, "get_settings", lambda: _settings_with_key(None))
    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: _settings_with_key(None)

    try:
        with TestClient(app) as client:
            # Unconfigured status & empty list (no fake matches)
            st = client.get("/api/global/status")
            assert st.status_code == 200
            assert st.json()["status"] == "not_configured"
            assert st.json()["is_configured"] is False
            assert st.json()["persistence_mode"] == "memory"

            gm = client.get("/api/global/matches")
            assert gm.status_code == 200
            assert gm.json()["total"] == 0
            assert gm.json()["matches"] == []

            # Provider scorecard returns 503 when not configured
            assert client.get("/api/matches/cricketdata:1/scorecard").status_code == 503
            # Unknown global match returns 404
            assert client.get("/api/global/matches/cricketdata:missing").status_code == 404

            # Demo scorecard remains fully functional and clearly marked
            demo_sc = client.get("/api/matches/demo/scorecard")
            assert demo_sc.status_code == 200
            body = demo_sc.json()
            assert body["source"] == "simulator"
            assert body["is_demo"] is True
            assert body["ball_by_ball_available"] is True
            assert len(body["demo_innings"]) == 1

            # Existing /api/matches stays backward-compatible array containing only demo
            demo_list = client.get("/api/matches")
            assert demo_list.status_code == 200
            assert isinstance(demo_list.json(), list)
            assert [m["id"] for m in demo_list.json()] == ["demo"]

            # Invalid date filter rejected with 422
            assert client.get("/api/global/matches?date=23-12-2026").status_code == 422

        # Configured provider with synced match & scorecard
        app.dependency_overrides[get_settings] = lambda: _settings_with_key()
        monkeypatch.setattr(global_cricket_api, "get_settings", lambda: _settings_with_key())
        m1 = _sample_external_match("cricketdata:99", status="live", fmt="T20", tournament="Asia Cup")
        provider.current_res = ProviderListResponse(
            matches=[m1],
            quota=ProviderQuotaInfo(hits_today=3, hits_limit=100),
        )
        provider.scorecard_res = ProviderScorecardResponse(
            scorecard=ExternalMatchScorecard(
                match_id="cricketdata:99",
                provider="cricketdata",
                provider_match_id="99",
                innings=(ExternalScorecardInnings(inning="India 1st"),),
                ball_by_ball_available=False,
            ),
            match=m1,
            quota=ProviderQuotaInfo(hits_today=4, hits_limit=100),
        )
        asyncio.run(fake_service.sync_live(settings=_settings_with_key()))

        with TestClient(app) as client:
            listed = client.get("/api/global/matches?status=live&format=T20&tournament=Asia")
            assert listed.status_code == 200
            payload = listed.json()
            assert payload["total"] == 1
            assert payload["matches"][0]["id"] == "cricketdata:99"
            assert FAKE_CRICKET_KEY not in json.dumps(payload)

            detail = client.get("/api/global/matches/cricketdata:99")
            assert detail.status_code == 200
            assert detail.json()["tournament_name"] == "Asia Cup"

            sc = client.get("/api/matches/cricketdata:99/scorecard")
            assert sc.status_code == 200
            sc_body = sc.json()
            assert sc_body["source"] == "provider"
            assert sc_body["is_demo"] is False
            assert sc_body["ball_by_ball_available"] is False
            assert sc_body["attribution"] == "Data powered by CricketData.org"
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


# ── Phase 09.5.2 Normalization Regression Tests ────────────────────────────


def test_normalizer_classifies_domestic_list_a_vs_international_and_t20() -> None:
    # Domestic List A with provider matchType="odi" must NOT be classified as international.
    vht = normalize_cricketdata_match(
        {
            "id": "vht-1",
            "name": "Karnataka vs Tamil Nadu, Group A, Vijay Hazare Trophy Elite 2026-27",
            "matchType": "odi",
            "matchStarted": True,
            "matchEnded": True,
            "status": "Karnataka won by 4 wickets",
            "teams": ["Karnataka", "Tamil Nadu"],
        }
    )
    assert vht is not None
    assert vht.category == "domestic"
    assert vht.match_format == "LIST_A"
    assert vht.tournament_name == "Vijay Hazare Trophy Elite 2026-27 (Group A)"

    # Domestic T20 (Syed Mushtaq Ali Trophy).
    smat = normalize_cricketdata_match(
        {
            "id": "smat-1",
            "name": "Mumbai vs Baroda, Semi-Final, Syed Mushtaq Ali Trophy 2026",
            "matchType": "t20",
            "matchStarted": False,
            "matchEnded": False,
            "teams": ["Mumbai", "Baroda"],
        }
    )
    assert smat is not None
    assert smat.category == "domestic"
    assert smat.match_format == "T20"
    assert smat.tournament_name == "Syed Mushtaq Ali Trophy 2026"

    # International T20I tri-series with match-number prefix removed cleanly.
    intl_t20 = normalize_cricketdata_match(
        {
            "id": "th-3",
            "name": "Philippines vs Thailand, 3rd Match, Thailand T20I Tri-Series, 2026",
            "matchType": "t20",
            "matchStarted": True,
            "matchEnded": True,
            "status": "Thailand won by 20 runs",
            "teams": ["Philippines", "Thailand"],
        }
    )
    assert intl_t20 is not None
    assert intl_t20.category == "international"
    assert intl_t20.match_format == "T20"
    assert intl_t20.tournament_name == "Thailand T20I Tri-Series, 2026"

    # Unknown clubs with matchType="odi" must NOT be inferred international from format alone.
    unknown_club = normalize_cricketdata_match(
        {
            "id": "club-1",
            "name": "Greenfield XI vs Harbour Club",
            "matchType": "odi",
            "teams": ["Greenfield XI", "Harbour Club"],
        }
    )
    assert unknown_club is not None
    assert unknown_club.category == "other"
    assert unknown_club.match_format == "ODI"
    assert unknown_club.tournament_name is None

    # Test cricket stays TEST (national teams -> international; County -> domestic).
    intl_test = normalize_cricketdata_match(
        {
            "id": "tst-1",
            "name": "Australia vs South Africa, 1st Test",
            "matchType": "test",
            "teams": ["Australia", "South Africa"],
        }
    )
    assert intl_test is not None
    assert intl_test.category == "international"
    assert intl_test.match_format == "TEST"
    assert intl_test.tournament_name is None

    county = normalize_cricketdata_match(
        {
            "id": "cnt-1",
            "name": "Kent vs Sussex, County Championship 2026",
            "matchType": "test",
            "teams": ["Kent", "Sussex"],
        }
    )
    assert county is not None
    assert county.category == "domestic"
    assert county.match_format == "TEST"


def test_normalizer_handles_placeholder_teams_and_status_accuracy() -> None:
    # Real CricketData anomaly: TBC vs TBC flagged matchStarted=True with "Match starts at ..."
    tbc_match = normalize_cricketdata_match(
        {
            "id": "tbc-1",
            "name": "Tbc vs Tbc, Final",
            "matchType": "t20",
            "matchStarted": True,
            "matchEnded": False,
            "status": "Match starts at Dec 21, 02:30 GMT",
            "teams": ["Tbc", "Tbc"],
            "teamInfo": [{"name": "Tbc"}, {"name": "Tbc"}],
        }
    )
    assert tbc_match is not None
    assert tbc_match.home_team.is_placeholder is True
    assert tbc_match.away_team.is_placeholder is True
    assert tbc_match.home_team.name == "TBD"
    assert tbc_match.match_status == "upcoming"

    # Abandoned / No result
    abandoned = normalize_cricketdata_match(
        {
            "id": "abn-1",
            "name": "Team X vs Team Y",
            "matchType": "t20",
            "matchStarted": True,
            "matchEnded": False,
            "status": "Match abandoned due to rain",
            "teams": ["Team X", "Team Y"],
        }
    )
    assert abandoned is not None
    assert abandoned.match_status == "abandoned"
    assert abandoned.result_summary == "Match abandoned due to rain"

    # Postponed
    postponed = normalize_cricketdata_match(
        {
            "id": "post-1",
            "name": "Team X vs Team Y",
            "matchType": "odi",
            "matchStarted": False,
            "matchEnded": False,
            "status": "Match postponed",
            "teams": ["Team X", "Team Y"],
        }
    )
    assert postponed is not None
    assert postponed.match_status == "postponed"

    # Ambiguous TBC with matchStarted=True and no status/scores -> unknown (not live)
    unknown = normalize_cricketdata_match(
        {
            "id": "unk-1",
            "name": "TBD vs TBD",
            "matchType": "t20",
            "matchStarted": True,
            "matchEnded": False,
            "teams": ["TBD", "TBD"],
        }
    )
    assert unknown is not None
    assert unknown.match_status == "unknown"

    # Recent filter includes completed and abandoned matches honestly.
    service = CricketDataSyncService(
        provider=_FakeProvider(),
        cache=CricketDataCacheService(redis_mgr=MagicMock(is_connected=False, client=None)),
    )
    service._upsert_matches([abandoned, postponed, tbc_match, unknown])  # type: ignore[list-item]
    recent_items, recent_total, _ = service.query_matches(status="recent")
    assert recent_total == 1
    assert recent_items[0].id == "cricketdata:abn-1"


# ── Phase 09.5.3 Strict Status Validation, Freshness, Search & Quota Guard ──


def test_strict_status_validation_prevents_false_live_and_preserves_evidence() -> None:
    # 1. Exact Australia Women vs Sri Lanka Women anomaly: scores present, matchStarted=False, no timestamp.
    aus_sl_stale = normalize_cricketdata_match(
        {
            "id": "be888eef",
            "name": "Sri Lanka Women vs Australia Women, 1st ODI, Australia Women tour of Sri Lanka, 2026",
            "matchType": "odi",
            "matchStarted": False,
            "matchEnded": False,
            "status": "Match reduced to 45 overs due to rain - Australia Women opt to bowl",
            "teams": ["Australia Women", "Sri Lanka Women"],
            "score": [{"r": 92, "w": 5, "o": 21, "inning": "Sri Lanka Women Inning 1"}],
        },
        source_endpoint="matches",
    )
    assert aus_sl_stale is not None
    assert aus_sl_stale.match_status == "unknown"
    assert aus_sl_stale.status_confidence == "unverified"
    assert aus_sl_stale.status_reason == "contradictory_scores_with_not_started"
    assert aus_sl_stale.raw_status["match_started"] is False
    assert aus_sl_stale.provider_updated_at is None

    # 2. Old matchStarted=True with no scores or timestamp -> unknown (never live).
    old_started = validate_match_status(
        status_text=None,
        match_started=True,
        match_ended=False,
        provider_ms=None,
        has_scores=False,
        has_scheduled_at=False,
        both_teams_placeholder=False,
        source_endpoint="matches",
    )
    assert old_started.status == "unknown"
    assert old_started.confidence == "unverified"

    # 3. Completed match with old matchStarted=True stays completed.
    done = validate_match_status(
        status_text="India won by 5 wkts",
        match_started=True,
        match_ended=False,
        provider_ms=None,
        has_scores=True,
        has_scheduled_at=True,
        both_teams_placeholder=False,
    )
    assert done.status == "completed"
    assert done.confidence == "verified"

    # 4. Abandoned match with scores stays abandoned.
    abn = validate_match_status(
        status_text="No result due to rain",
        match_started=True,
        match_ended=False,
        provider_ms=None,
        has_scores=True,
        has_scheduled_at=True,
        both_teams_placeholder=False,
    )
    assert abn.status == "abandoned"

    # 5. Missing provider timestamp with toss/delay text stays unknown.
    missing_ts = validate_match_status(
        status_text="Australia opt to bowl",
        match_started=None,
        match_ended=False,
        provider_ms=None,
        has_scores=False,
        has_scheduled_at=False,
        both_teams_placeholder=False,
    )
    assert missing_ts.status == "unknown"

    # 6. Genuine live match with reliable provider evidence passes.
    genuine_live = validate_match_status(
        status_text="India need 24 runs in 18 balls",
        match_started=True,
        match_ended=False,
        provider_ms=None,
        has_scores=True,
        has_scheduled_at=True,
        both_teams_placeholder=False,
    )
    assert genuine_live.status == "live"
    assert genuine_live.confidence == "verified"

    # 7. Genuine cricScore live signal passes.
    cs_live = validate_match_status(
        status_text="SL 92/5 (21)",
        match_started=None,
        match_ended=None,
        provider_ms="live",
        has_scores=True,
        has_scheduled_at=True,
        both_teams_placeholder=False,
        source_endpoint="cricScore",
    )
    assert cs_live.status == "live"
    assert cs_live.confidence == "verified"


def test_stale_live_cache_downgrades_and_cricscore_search_makes_zero_provider_calls() -> None:
    provider = _FakeProvider()
    cache = CricketDataCacheService(redis_mgr=MagicMock(is_connected=False, client=None))
    service = CricketDataSyncService(provider=provider, cache=cache)
    cfg = _settings_with_key()

    old_fetch = datetime.now(timezone.utc) - timedelta(hours=3)
    stale_live = normalize_cricketdata_match(
        {
            "id": "stale-1",
            "name": "Team A vs Team B, 1st T20I",
            "matchType": "t20",
            "matchStarted": True,
            "matchEnded": False,
            "dateTimeGMT": "2026-12-23T10:00:00Z",
            "status": "Team A need 10 runs",
            "teams": ["Team A", "Team B"],
            "score": [{"r": 120, "w": 3, "o": 15, "inning": "Team A Inning 1"}],
        },
        fetched_at=old_fetch,
    )
    ind_sl = normalize_cricketdata_cricscore(
        {
            "id": "5c4e90b8-1b4a-40b4-bf1d-6e524b5cd3bc",
            "dateTimeGMT": "2026-12-22T13:30:00",
            "matchType": "t20",
            "status": "India won by 5 wkts",
            "ms": "result",
            "t1": "India [IND]",
            "t2": "Sri Lanka [SL]",
            "t1s": "169/5 (16.3)",
            "t2s": "168/8 (20)",
            "t1img": "https://cdn.example.com/ind.png",
            "t2img": "http://insecure.example.com/sl.png",
            "series": "Sri Lanka tour of India, 2026",
        },
        fetched_at=datetime.now(timezone.utc),
    )
    assert ind_sl is not None
    assert ind_sl.match_status == "completed"
    assert ind_sl.status_confidence == "verified"
    assert ind_sl.home_team.name == "India"
    assert ind_sl.home_team.short_name == "IND"
    assert ind_sl.away_team.logo_url is None  # http:// dropped
    assert ind_sl.scores[0].runs == 169 and ind_sl.scores[0].overs == "16.3"
    assert ind_sl.scores[1].runs == 168 and ind_sl.scores[1].overs == "20"
    assert ind_sl.tournament_name == "Sri Lanka tour of India, 2026"
    assert ind_sl.scheduled_at == datetime(2026, 12, 22, 13, 30, tzinfo=timezone.utc)

    assert stale_live is not None
    service._upsert_matches([stale_live, ind_sl])

    # Stale cached live match MUST be quarantined out of ALL public queries (including status=unverified)!
    live_rows, live_total, _ = service.query_matches(status="live", settings=cfg)
    assert live_total == 0 and live_rows == []
    unverified_rows, unv_total, _ = service.query_matches(status="unverified", settings=cfg)
    assert unv_total == 0 and unverified_rows == []
    assert service.get_diagnostics(cfg)["quarantined_match_count"] == 1
    assert "cricketdata:stale-1" in service._quarantined_by_id
    quarantined_match, quarantine_reason = service._quarantined_by_id["cricketdata:stale-1"]
    assert quarantined_match.match_status == "live"
    assert quarantine_reason == "stale_live_record"

    # Cached searches MUST trigger zero provider requests.
    calls_before = len(provider.calls)
    for query in ("India", "Sri Lanka", "India vs Sri Lanka", "ind", "Sri Lanka tour", "2026-12-22"):
        hits, total, _ = service.query_matches(q=query, settings=cfg)
        assert total == 1
        assert hits[0].id == "cricketdata:5c4e90b8-1b4a-40b4-bf1d-6e524b5cd3bc"
    assert len(provider.calls) == calls_before

    # Unverified contradictory /matches row MUST NOT degrade verified /cricScore row!
    bad_dup = normalize_cricketdata_match(
        {
            "id": "5c4e90b8-1b4a-40b4-bf1d-6e524b5cd3bc",
            "name": "India vs Sri Lanka",
            "matchStarted": False,
            "matchEnded": False,
            "teams": ["India", "Sri Lanka"],
            "venue": "Niranjan Shah Stadium, Rajkot",
        },
        source_endpoint="matches",
    )
    assert bad_dup is not None
    service._upsert_matches([bad_dup])
    preserved = service.get_match("cricketdata:5c4e90b8-1b4a-40b4-bf1d-6e524b5cd3bc", settings=cfg)
    assert preserved is not None
    assert preserved.match_status == "completed"
    assert preserved.venue == "Niranjan Shah Stadium, Rajkot"


def test_scorecard_quota_guard_blocks_uncached_expensive_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _FakeProvider()
    cache = CricketDataCacheService(redis_mgr=MagicMock(is_connected=False, client=None))
    cache.record_quota(90, 100)  # only 10 remaining < min_remaining_hits (15)
    service = CricketDataSyncService(provider=provider, cache=cache)
    cfg = Settings(
        _env_file=None,
        cricket_data_api_key=FAKE_CRICKET_KEY,
        cricket_sync_enabled=False,
        cricket_scorecard_hit_cost=10,
        cricket_scorecard_min_remaining_hits=15,
    )

    service._upsert_matches([_sample_external_match("cricketdata:uncached-1", status="completed")])
    with pytest.raises(CricketDataQuotaGuardError):
        asyncio.run(service.get_scorecard("cricketdata:uncached-1", settings=cfg))
    assert provider.calls == []

    # Endpoint surfaces HTTP 429 cleanly.
    import app.main as app_main

    monkeypatch.setattr(global_cricket_api, "cricket_data_sync_service", service)
    monkeypatch.setattr(global_cricket_api, "get_settings", lambda: cfg)
    monkeypatch.setattr(app_main, "get_settings", lambda: _settings_with_key(None))
    with TestClient(app) as client:
        res = client.get("/api/matches/cricketdata:uncached-1/scorecard")
        assert res.status_code == 429
        assert "quota" in res.json()["detail"].lower()


def test_scorecard_single_flight_prevents_duplicate_concurrent_fetches() -> None:
    class _SlowProvider(_FakeProvider):
        async def fetch_match_scorecard(self, provider_match_id: str) -> ProviderScorecardResponse:
            self.calls.append(f"scorecard:{provider_match_id}")
            await asyncio.sleep(0.05)
            return ProviderScorecardResponse(
                scorecard=ExternalMatchScorecard(
                    match_id=f"cricketdata:{provider_match_id}",
                    provider="cricketdata",
                    provider_match_id=provider_match_id,
                    innings=(),
                    ball_by_ball_available=False,
                ),
                quota=ProviderQuotaInfo(hits_today=10, hits_limit=100),
            )

    provider = _SlowProvider()
    cache = CricketDataCacheService(redis_mgr=MagicMock(is_connected=False, client=None))
    service = CricketDataSyncService(provider=provider, cache=cache)
    cfg = _settings_with_key()

    service._upsert_matches([_sample_external_match("cricketdata:sf-1", status="completed")])

    async def _run_both():
        return await asyncio.gather(
            service.get_scorecard("cricketdata:sf-1", settings=cfg),
            service.get_scorecard("cricketdata:sf-1", settings=cfg),
        )

    r1, r2 = asyncio.run(_run_both())
    assert r1 is not None and r2 is not None
    assert provider.calls == ["scorecard:sf-1"]
