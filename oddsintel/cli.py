from __future__ import annotations
import argparse, json, csv
from datetime import datetime
from pathlib import Path
from .models.football import expected_goals_from_xg, predict_score_markets
from .models.basketball import TeamRating, predict_game
from .models.tennis import predict_match
from .validation import SettledPrediction, evaluate_predictions
from .ingest_csv import load_football_matches, load_basketball_games, load_tennis_matches
from .training import fit_football_poisson_ratings, fit_basketball_rolling_ratings, fit_tennis_elo

def demo():
    print("WATOTO WA KANJIBAI PREDICT 0.4 — SYNTHETIC DEMONSTRATION ONLY\n")
    lh, la = expected_goals_from_xg(1.65,1.10,1.30,1.25)
    football = predict_score_markets(lh,la)
    basketball = predict_game(TeamRating(117,112,99),TeamRating(114,116,98),total_line=224.5)
    tennis = predict_match(1850,1780,surface="hard",player_a_surface_delta=15,player_b_surface_delta=-5)
    for title, result in (("Football",football),("Basketball",basketball),("Tennis",tennis)):
        print(title)
        print(json.dumps({"model":result.model_name,"version":result.model_version,"probabilities":result.probabilities,"diagnostics":result.diagnostics},indent=2))
        print()
    print("All inputs above are invented demo values. They are not real fixtures, picks or validated probabilities.")
    print("No output is currently approved for publication.")

def _parse_dt(value: str):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))

def backtest_csv(path: str):
    rows=[]
    with open(path,newline="",encoding="utf-8") as f:
        for row in csv.DictReader(f):
            rows.append(SettledPrediction(
                predicted_at=_parse_dt(row["predicted_at"]),
                event_start=_parse_dt(row["event_start"]),
                probability=float(row["probability"]),
                market_probability=float(row["market_probability"]),
                outcome=int(row["outcome"]),
                decimal_odds=float(row["decimal_odds"]),
                sport=row["sport"], market=row["market"],
                closing_odds=float(row["closing_odds"]) if row.get("closing_odds") else None,
            ))
    report=evaluate_predictions(rows)
    print(json.dumps({**report.__dict__,"reasons":list(report.reasons)},indent=2))

def train_csv(sport: str, path: str, output: str):
    if sport == "football":
        model=fit_football_poisson_ratings(load_football_matches(path))
        payload={"model_version":model.model_version,"n_matches":model.n_matches,"intercept":model.intercept,"home_advantage_log":model.home_advantage_log,"teams":{k:{"attack":v.attack,"defence":v.defence} for k,v in model.teams.items()}}
    elif sport == "basketball":
        ratings=fit_basketball_rolling_ratings(load_basketball_games(path))
        payload={"model_version":"basketball-rolling-0.1","teams":{k:{"offensive_rating":v.offensive_rating,"defensive_rating":v.defensive_rating,"pace":v.pace,"games":v.games} for k,v in ratings.items()}}
    else:
        model=fit_tennis_elo(load_tennis_matches(path))
        payload={"model_version":model.model_version,"n_matches":model.n_matches,"overall":model.overall,"surface_deltas":model.by_surface}
    Path(output).parent.mkdir(parents=True,exist_ok=True)
    Path(output).write_text(json.dumps(payload,indent=2),encoding="utf-8")
    print(f"Trained {sport} baseline and saved {output}")
    print("Research output only. Do not publish until walk-forward validation and calibration pass.")

def main():
    parser = argparse.ArgumentParser(prog="oddsintel",description="WATOTO WA KANJIBAI PREDICT research engine")
    sub=parser.add_subparsers(dest="command",required=True)
    sub.add_parser("demo",help="run synthetic model demonstrations")
    sub.add_parser("serve",help="run local FastAPI service")
    backtest=sub.add_parser("backtest",help="evaluate a chronological CSV from one sport/market segment")
    backtest.add_argument("csv_path")
    train=sub.add_parser("train",help="fit baseline ratings from a historical CSV")
    train.add_argument("sport",choices=["football","basketball","tennis"])
    train.add_argument("csv_path")
    train.add_argument("--output",default=None)
    args = parser.parse_args()
    if args.command == "demo":
        demo()
    elif args.command == "backtest":
        backtest_csv(args.csv_path)
    elif args.command == "train":
        output=args.output or f"artifacts/{args.sport}_ratings.json"
        train_csv(args.sport,args.csv_path,output)
    else:
        try:
            import uvicorn
        except ImportError as exc:
            raise SystemExit("Install requirements first: pip install -r requirements.txt") from exc
        uvicorn.run("oddsintel.main:app",host="127.0.0.1",port=8010,reload=False)
if __name__ == "__main__": main()
