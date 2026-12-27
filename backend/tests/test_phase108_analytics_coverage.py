"""Phase 10.8 backend tests: grounded broadcast cricket analytics (Worm, Manhattan,
Run Rate/RRR, Phase Breakdown, Wicket Timeline, Partnerships, Boundary Distribution),
honest unavailable handling for provider matches, IND vs SL alias search, CSA Three-Day
& >50-over multi-day TEST coverage, and strict ODI/quota protections."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

from app.core.config import Settings
from app.services.cricket_analytics import (
    build_analytics_from_balls,
    build_analytics_from_provider,
)
from app.services.cricket_data.base import (
    ExternalBattingEntry,
    ExternalFallOfWicket,
    ExternalMatchScorecard,
    ExternalScorecardInnings,
)
from app.services.cricket_data.cache_service import CricketDataCacheService
from app.services.cricket_data.normalizer import normalize_cricketdata_cricscore
from app.services.cricket_data.sync_service import CricketDataSyncService


def _ball(
    seq: int,
    inn: int,
    over: int,
    ball_in_over: int,
    bat_runs: int,
    extras: int = 0,
    extra_type: str | None = None,
    is_wicket: bool = False,
    wicket_type: str | None = None,
    is_legal: bool = True,
    striker: str = "Batter A",
    non_striker: str = "Batter B",
    bowler: str = "Bowler X",
):
    return SimpleNamespace(
        sequence_number=seq,
        innings_number=inn,
        over_number=over,
        ball_in_over=ball_in_over,
        batsman_runs=bat_runs,
        extras=extras,
        total_runs=bat_runs + extras,
        extra_type=extra_type,
        is_wicket=is_wicket,
        wicket_type=wicket_type,
        is_legal_delivery=is_legal,
        striker_name=striker,
        non_striker_name=non_striker,
        bowler_name=bowler,
    )


class TestBroadcastAnalyticsEngine:
    def test_builds_worm_manhattan_run_rate_rrr_phases_wickets_partnerships_and_boundaries(self) -> None:
        balls = [
            # Innings 1: 2 overs (18 runs, 1 wicket)
            _ball(1, 1, 0, 1, 4, striker="A", non_striker="B"),
            _ball(2, 1, 0, 2, 0, striker="A", non_striker="B"),
            _ball(3, 1, 0, 3, 6, striker="A", non_striker="B"),
            _ball(4, 1, 0, 4, 1, extras=1, extra_type="no_ball", is_legal=False, striker="A", non_striker="B"),
            _ball(5, 1, 0, 5, 0, is_wicket=True, wicket_type="caught", striker="A", non_striker="B"),
            _ball(6, 1, 0, 6, 2, striker="C", non_striker="B"),
            _ball(7, 1, 1, 1, 4, striker="C", non_striker="B"),
            # Innings 2: chasing target 19 in 20 overs
            _ball(8, 2, 0, 1, 4, striker="D", non_striker="E"),
            _ball(9, 2, 0, 2, 2, striker="D", non_striker="E"),
            _ball(10, 2, 0, 3, 0, striker="D", non_striker="E"),
            _ball(11, 2, 0, 4, 1, striker="D", non_striker="E"),
            _ball(12, 2, 0, 5, 0, striker="E", non_striker="D"),
            _ball(13, 2, 0, 6, 4, striker="E", non_striker="D"),
        ]
        res = build_analytics_from_balls(
            match_id="demo",
            innings_meta=[
                {"innings_number": 1, "batting_team_name": "Krikbuzz Strikers", "target_runs": None, "is_completed": True},
                {"innings_number": 2, "batting_team_name": "Neon Titans", "target_runs": 19, "is_completed": False},
            ],
            balls=balls,
            overs_limit=20,
            is_demo=True,
        )
        assert res.has_over_by_over is True
        assert res.has_wickets_timeline is True
        assert res.has_partnerships is True
        assert res.has_boundaries is True
        assert res.shot_zone_available is False

        inn1 = res.innings[0]
        assert inn1.total_runs == 18
        assert inn1.wickets == 1
        assert [p.cumulative_runs for p in inn1.overs_summary] == [14, 18]
        assert inn1.overs_summary[0].wickets == 1
        assert inn1.overs_summary[0].boundaries_fours == 1
        assert inn1.overs_summary[0].boundaries_sixes == 1
        assert inn1.overs_summary[0].extras == 1
        assert inn1.required_run_rate is None
        assert inn1.wicket_timeline[0].batter == "A"
        assert inn1.wicket_timeline[0].team_score == "12/1"
        assert inn1.partnerships[0].runs == 12
        assert inn1.partnerships[1].runs == 6
        assert inn1.boundary_distribution is not None
        assert inn1.boundary_distribution.fours == 2
        assert inn1.boundary_distribution.sixes == 1
        assert inn1.phase_breakdown[0].phase == "Powerplay"

        inn2 = res.innings[1]
        assert inn2.target_runs == 19
        assert inn2.runs_remaining == 8
        assert inn2.required_run_rate is not None

    def test_provider_match_never_fabricates_over_by_over_progression(self) -> None:
        match = normalize_cricketdata_cricscore(
            {
                "id": "03a16c03-ea25-4b69-9a95-e99c91961310",
                "dateTimeGMT": "2026-12-19T08:30:00",
                "matchType": "",
                "status": "India won by 9 wkts",
                "ms": "result",
                "t1": "India [IND]",
                "t2": "Sri Lanka [SL]",
                "t1s": "314/1 (47.2)",
                "t2s": "311/5 (50)",
                "series": "Sri Lanka tour of India, 2026",
            },
            fetched_at=datetime.now(timezone.utc),
        )
        assert match is not None
        sc = ExternalMatchScorecard(
            match_id=match.id,
            provider="cricketdata",
            provider_match_id=match.provider_match_id,
            partnerships=("1st wkt: 112 (86)",),
            innings=(
                ExternalScorecardInnings(
                    inning="India Inning 1",
                    batting=(ExternalBattingEntry(player_name="V. Kohli", runs=120, balls=100, fours=12, sixes=2),),
                    fall_of_wickets=(ExternalFallOfWicket(label="1-112 Rohit 18.2 ov"),),
                ),
            ),
        )
        res = build_analytics_from_provider(match, sc)
        assert res.has_over_by_over is False
        assert res.shot_zone_available is False
        assert res.unavailable_reason == "Over-by-over data is not available for this match."
        assert res.has_boundaries is True
        assert res.innings[0].boundary_distribution.fours == 12
        assert res.innings[0].boundary_distribution.sixes == 2
        assert res.has_wickets_timeline is True
        assert res.innings[0].wicket_timeline[0].wicket_number == 1
        assert res.innings[0].wicket_timeline[0].over_ball == "18.2"
        assert res.has_partnerships is True
        assert all(i.overs_summary == [] for i in res.innings)


class TestWorldwideCoverageAndIndSlAliases:
    def test_ind_vs_sl_alias_search_finds_recovered_dec_19_odi_and_t20i(self) -> None:
        now = datetime.now(timezone.utc)
        odi = normalize_cricketdata_cricscore(
            {
                "id": "03a16c03-ea25-4b69-9a95-e99c91961310",
                "dateTimeGMT": "2026-12-19T08:30:00",
                "matchType": "",
                "status": "India won by 9 wkts",
                "ms": "result",
                "t1": "India [IND]",
                "t2": "Sri Lanka [SL]",
                "t1s": "314/1 (47.2)",
                "t2s": "311/5 (50)",
                "series": "Sri Lanka tour of India, 2026",
            },
            fetched_at=now,
        )
        t20 = normalize_cricketdata_cricscore(
            {
                "id": "5c4e90b8",
                "dateTimeGMT": "2026-12-22T13:30:00",
                "matchType": "t20",
                "status": "India won by 5 wkts",
                "ms": "result",
                "t1": "India [IND]",
                "t2": "Sri Lanka [SL]",
                "t1s": "169/5 (16.3)",
                "t2s": "168/8 (20)",
                "series": "Sri Lanka tour of India, 2026",
            },
            fetched_at=now,
        )
        csa_3d = normalize_cricketdata_cricscore(
            {
                "id": "csa-3d-1",
                "dateTimeGMT": "2026-12-17T08:00:00",
                "matchType": "",
                "status": "Match drawn",
                "ms": "result",
                "t1": "Border [BOR]",
                "t2": "Eastern Storm [EST]",
                "t1s": "159/10 (58.1)",
                "t2s": "132/3 (32)",
                "series": "CSA Three-Day Series Division Two 2026-27",
            },
            fetched_at=now,
        )
        eng_sa_test = normalize_cricketdata_cricscore(
            {
                "id": "eng-sa-3313",
                "dateTimeGMT": "2026-12-17T08:00:00",
                "matchType": "",
                "status": "England won by 218 runs",
                "ms": "result",
                "t1": "England [ENG]",
                "t2": "South Africa [SA]",
                "t1s": "328/8 (72)",
                "t2s": "332/10 (92.2)",
                "series": "England tour of South Africa, 2026-27",
            },
            fetched_at=now,
        )
        assert odi and t20 and csa_3d and eng_sa_test
        assert odi.match_format == "ODI"
        assert t20.match_format == "T20"
        assert csa_3d.category == "domestic" and csa_3d.match_format == "TEST"
        assert eng_sa_test.category == "international" and eng_sa_test.match_format == "TEST"

        svc = CricketDataSyncService(
            provider=MagicMock(provider_name="cricketdata", attribution="Data powered by CricketData.org"),
            cache=CricketDataCacheService(redis_mgr=MagicMock(is_connected=False, client=None)),
        )
        svc._upsert_matches([odi, t20, csa_3d, eng_sa_test])
        cfg = Settings(_env_file=None, cricket_data_api_key="cd_fake", cricket_sync_enabled=False, simulator_enabled=False)

        rows, total, _ = svc.query_matches(q="IND vs SL ODI", date_from="2026-12-17", date_to="2026-12-23", settings=cfg)
        assert total == 1
        assert rows[0].id == "cricketdata:03a16c03-ea25-4b69-9a95-e99c91961310"

        all_ind_sl, t_ind_sl, _ = svc.query_matches(q="SL vs IND", date_from="2026-12-17", date_to="2026-12-23", settings=cfg)
        assert t_ind_sl == 2
        assert {m.match_format for m in all_ind_sl} == {"ODI", "T20"}
