from datetime import datetime, timedelta, timezone
import tempfile
import pytest
from oddsintel.mathx import devig_probabilities, expected_value, overround
from oddsintel.models.football import predict_score_markets, expected_goals_from_xg
from oddsintel.models.basketball import TeamRating, predict_game
from oddsintel.models.tennis import predict_match
from oddsintel.domain import SelectionCandidate, TipsterPick
from oddsintel.accumulators import build_accumulator, daily_window, weekly_window
from oddsintel.validation import SettledPrediction, evaluate_predictions
from oddsintel.ledger import PredictionLedger
from oddsintel.tipsters import evaluate_tipster
from oddsintel.training import fit_tennis_elo, fit_football_poisson_ratings, fit_basketball_rolling_ratings
from oddsintel.calibration import fit_platt_calibrator
from oddsintel.uncertainty import conservative_probability_bound

UTC=timezone.utc

def test_devig_normalises():
    fair=devig_probabilities([2.0,3.5,4.0])
    assert sum(fair)==pytest.approx(1.0)
    assert overround([2.0,3.5,4.0])>0

def test_expected_value():
    assert expected_value(0.58,2.0)==pytest.approx(0.16)

def test_football_probabilities_sum():
    lh,la=expected_goals_from_xg(1.6,1.1,1.3,1.2)
    p=predict_score_markets(lh,la)
    assert sum(p.probabilities[k] for k in ("home_win","draw","away_win"))==pytest.approx(1.0,abs=1e-8)
    assert p.probabilities["over_2_5"]+p.probabilities["under_2_5"]==pytest.approx(1.0)

def test_basketball_probabilities_sum():
    p=predict_game(TeamRating(118,110,100),TeamRating(112,117,98),total_line=224.5)
    assert p.probabilities["home_win"]+p.probabilities["away_win"]==pytest.approx(1.0)
    assert p.probabilities["home_win"] > 0.5
    assert p.probabilities["over_total"]+p.probabilities["under_total"]==pytest.approx(1.0)

def test_tennis_monotonic():
    strong=predict_match(1900,1700).probabilities["player_a_match_win"]
    weak=predict_match(1700,1900).probabilities["player_a_match_win"]
    assert strong>0.5>weak

def make_candidate(i, now, odds=1.5, p=.72):
    return SelectionCandidate(
        event_id=f"event-{i}",sport="football",competition="Demo League",
        home_or_player_a=f"Home {i}",away_or_player_b=f"Away {i}",
        commence_time=now+timedelta(days=i+1),market="h2h",market_line=None,selection="home_win",
        bookmaker="DemoBook",decimal_odds=odds,model_probability=p,model_probability_lower=p-0.02,market_probability=.64,
        model_name="test",model_version="0.0",source_provider="test",
        captured_at=now,price_updated_at=now,calibrated_model=True,data_quality_pass=True)

def test_weekly_accumulator_not_publishable_by_default():
    now=datetime(2026,12,29,10,tzinfo=UTC)
    candidates=[make_candidate(i,now,odds=1.58,p=.68) for i in range(0,5)]
    start,end=weekly_window(now.date())
    result=build_accumulator(candidates,target_odds=10,start=start,end=end,now=now,period="weekly")
    assert result is not None
    assert result.actual_odds==pytest.approx(1.58**5)
    assert result.naive_joint_probability==pytest.approx((0.66)**5)
    assert result.period=="weekly"
    assert result.publishable is False
    assert "publication_not_enabled" in result.rejection_reasons

def test_stale_candidate_rejected():
    now=datetime(2026,12,29,10,tzinfo=UTC)
    from dataclasses import replace
    c=replace(make_candidate(1,now),price_updated_at=now-timedelta(hours=1),captured_at=now)
    start,end=daily_window(now.date())
    result=build_accumulator([c],target_odds=1.5,start=start,end=end,now=now)
    assert result is None

def test_validation_gate_fails_small_sample():
    now=datetime(2026,12,29,10,tzinfo=UTC)
    rows=[SettledPrediction(now,now+timedelta(hours=1),.7,.6,1,1.8,"football","h2h") for _ in range(20)]
    report=evaluate_predictions(rows,min_n=300)
    assert report.passed is False
    assert any("insufficient_sample" in r for r in report.reasons)

def test_prediction_record_rejects_after_kickoff():
    now=datetime(2026,12,29,10,tzinfo=UTC)
    with pytest.raises(ValueError):
        SettledPrediction(now+timedelta(hours=2),now+timedelta(hours=1),.7,.6,1,1.8,"football","h2h")

def test_ledger_immutable_and_settle_once():
    now=datetime(2026,12,29,10,tzinfo=UTC)
    with tempfile.TemporaryDirectory() as tmp:
        ledger=PredictionLedger(f"{tmp}/test.sqlite")
        ledger.record({"id":"p1","source_type":"model","source_name":"ODDSINTEL","source_url":"https://example.test","sport":"football","event_id":"e1","event_name":"A vs B","market":"h2h","selection":"A","decimal_odds":2.0,"published_at":now.isoformat(),"captured_at":now.isoformat(),"commence_time":(now+timedelta(hours=3)).isoformat()})
        with pytest.raises(Exception):
            with ledger._connect() as db: db.execute("UPDATE prediction_ledger SET selection='B' WHERE id='p1'")
        ledger.settle("p1","win",settled_at=now+timedelta(hours=4))
        with pytest.raises(ValueError): ledger.settle("p1","loss")

def test_tipster_roi_uses_actual_odds():
    now=datetime(2026,12,29,10,tzinfo=UTC)
    picks=[]
    for i,(result,price) in enumerate([("win",2.0),("loss",2.0)]):
        picks.append(TipsterPick("Analyst X","https://example.test","id"+str(i),now,now,now+timedelta(hours=1),"tennis","e"+str(i),"match_winner","A",price,"Book",result))
    report=evaluate_tipster(picks)[0]
    assert report.hit_rate==pytest.approx(.5)
    assert report.roi==pytest.approx(0.0)


def test_platt_calibration_returns_probability():
    probs=[0.6 if i%2==0 else 0.4 for i in range(100)]
    outcomes=[1 if i%2==0 else 0 for i in range(100)]
    cal=fit_platt_calibrator(probs,outcomes)
    assert 0 < cal.transform(0.6) < 1

def test_tennis_elo_training_chronological():
    now=datetime(2026,1,1,tzinfo=UTC)
    matches=[]
    for i in range(60):
        matches.append({"date":now+timedelta(days=i),"player_a":"A","player_b":"B","winner":"A" if i%3 else "B","surface":"hard"})
    model=fit_tennis_elo(matches)
    assert model.n_matches==60
    assert model.overall["A"]>model.overall["B"]

def test_football_rating_fit_and_prediction():
    now=datetime(2026,1,1,tzinfo=UTC)
    teams=["A","B","C","D"]
    matches=[]
    for i in range(80):
        h=teams[i%4]; a=teams[(i+1)%4]
        matches.append({"date":now+timedelta(days=i),"home_team":h,"away_team":a,"home_goals":2 if h=="A" else 1,"away_goals":0 if a=="A" else 1})
    model=fit_football_poisson_ratings(matches,iterations=1000)
    lh,la=model.expected_goals("A","B")
    assert lh>0 and la>0

def test_basketball_rolling_ratings():
    now=datetime(2026,1,1,tzinfo=UTC)
    games=[]
    for i in range(10):
        games.append({"date":now+timedelta(days=i),"home_team":"A","away_team":"B","home_points":110,"away_points":100,"home_possessions":100,"away_possessions":99})
    ratings=fit_basketball_rolling_ratings(games,min_games=5)
    assert ratings["A"].offensive_rating==pytest.approx(110.0)
    assert ratings["A"].defensive_rating>0

def test_market_compare_devigs_each_bookmaker():
    from oddsintel.domain import OddsQuote
    from oddsintel.markets import compare_market_quotes
    now=datetime(2026,12,29,10,tzinfo=UTC)
    kickoff=now+timedelta(hours=5)
    quotes=[]
    for book,prices in (("A",[2.0,3.5,4.0]),("B",[1.9,3.6,4.2])):
        for outcome,price in zip(("home","draw","away"),prices):
            quotes.append(OddsQuote("e1","football",book,"1x2",None,outcome,price,now,now,kickoff,"test"))
    priced=compare_market_quotes(quotes)
    assert len(priced)==6
    assert sum(x.devigged_market_probability for x in priced if x.bookmaker=="A")==pytest.approx(1.0)

def test_oddsrelay_flatten_raw_board():
    from oddsintel.providers.oddsrelay import OddsRelayClient
    payload={"meta":{"processed_at":"2026-12-29T10:00:00Z"},"data":[{"id":"e1","sport_key":"soccer_epl","sport_title":"Premier League","commence_time":"2026-12-29T18:00:00Z","home_team":"A","away_team":"B","bookmakers":[{"key":"sportybet_tz","title":"SportyBet","last_update":"2026-12-29T09:59:00Z","markets":[{"key":"h2h","last_update":"2026-12-29T09:59:00Z","outcomes":[{"name":"A","price":2.1},{"name":"Draw","price":3.2},{"name":"B","price":3.4}]}]}]}]}
    rows=OddsRelayClient.flatten_raw_board(payload,sport="soccer")
    assert len(rows)==3
    assert rows[0]["decimal_odds"]==2.1


def test_lower_probability_bound_from_bootstrap_draws():
    draws=[0.70 + (i/1000)*0.1 for i in range(100)]
    lower=conservative_probability_bound(draws)
    assert 0.70 <= lower <= 0.71

def test_strict_validation_requires_roi_and_clv():
    now=datetime(2026,1,1,tzinfo=UTC)
    rows=[]
    for i in range(1000):
        result=1 if i%5 else 0  # 80% observed hit rate
        rows.append(SettledPrediction(now+timedelta(days=i),now+timedelta(days=i,hours=2),.8,.65,result,1.5,"football","over_1_5",1.45))
    report=evaluate_predictions(rows)
    assert report.passed is True
    assert report.roi_ci_lower_95 > 0
    assert report.clv_ci_lower_95 > 0


def test_week_window_is_monday_to_monday_dar_es_salaam():
    from datetime import date
    start,end=weekly_window(date(2026,12,29))
    assert start.weekday()==0 and start.hour==0
    assert end.weekday()==0 and end.hour==0
    assert (end.date()-start.date()).days==7

def test_accumulator_rejects_partial_week_window():
    now=datetime(2026,12,29,10,tzinfo=UTC)
    candidates=[make_candidate(i,now,odds=1.58,p=.68) for i in range(0,5)]
    with pytest.raises(ValueError):
        build_accumulator(candidates,target_odds=10,start=now,end=now+timedelta(days=7),now=now,period="weekly")

def test_tipster_pick_captured_after_kickoff_rejected():
    now=datetime(2026,12,29,10,tzinfo=UTC)
    with pytest.raises(ValueError):
        TipsterPick("Late Capture","https://example.test","post1",now-timedelta(hours=2),now+timedelta(minutes=1),now,"tennis","e1","match_winner","A",2.0,"Book")

def test_tipster_performance_splits_market_lines():
    now=datetime(2026,12,29,10,tzinfo=UTC)
    picks=[]
    for i,line in enumerate((2.5,3.5)):
        picks.append(TipsterPick("Lines","https://example.test",str(i),now-timedelta(hours=1),now,now+timedelta(hours=2),"football","e"+str(i),"over_under","Over",2.0,"Book","win",market_line=line))
    report=evaluate_tipster(picks)
    assert len(report)==2
    assert {x.market_line for x in report}=={2.5,3.5}

def test_value_endpoint_calculates_devigged_probability():
    from fastapi.testclient import TestClient
    from oddsintel.api import app
    client=TestClient(app)
    response=client.post("/value",json={"market_odds":[2.0,3.5,4.0],"selected_outcome_index":0,"selected_odds":2.1,"model_probability":0.58})
    assert response.status_code==200
    body=response.json()
    assert body["selected_market_probability"]==pytest.approx(0.4827586207)
    assert body["selected_market_edge"]==pytest.approx(0.0972413793)

def test_football_loader_rejects_mixed_competitions(tmp_path):
    from oddsintel.ingest_csv import load_football_matches
    f=tmp_path/"mixed.csv"
    f.write_text("competition,date,home_team,away_team,home_goals,away_goals\nEPL,2026-01-01T12:00:00Z,A,B,1,0\nLaLiga,2026-01-02T12:00:00Z,C,D,0,0\n",encoding="utf-8")
    with pytest.raises(ValueError,match="exactly one competition"):
        load_football_matches(f)

def test_tennis_loader_requires_one_tour(tmp_path):
    from oddsintel.ingest_csv import load_tennis_matches
    f=tmp_path/"mixed.csv"
    f.write_text("tour,date,surface,player_a,player_b,winner\nATP,2026-01-01T12:00:00Z,hard,A,B,A\nWTA,2026-01-02T12:00:00Z,clay,C,D,D\n",encoding="utf-8")
    with pytest.raises(ValueError,match="exactly one tour"):
        load_tennis_matches(f)
