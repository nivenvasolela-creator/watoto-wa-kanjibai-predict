"""Simple chronological rating estimators for historical training data.

These are transparent baselines. Inputs must already be time-filtered and
competition-consistent. They are not substitutes for provider validation.
"""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime
from math import exp, log
from typing import Iterable

@dataclass(frozen=True)
class FootballTeamRating:
    attack: float
    defence: float

@dataclass(frozen=True)
class FootballRatingModel:
    intercept: float
    home_advantage_log: float
    teams: dict[str, FootballTeamRating]
    n_matches: int
    model_version: str = "poisson-ratings-0.1"

    def expected_goals(self, home_team: str, away_team: str) -> tuple[float,float]:
        if home_team not in self.teams or away_team not in self.teams:
            raise KeyError("Unknown team in fitted football ratings.")
        h,a=self.teams[home_team],self.teams[away_team]
        return exp(self.intercept+self.home_advantage_log+h.attack-a.defence), exp(self.intercept+a.attack-h.defence)

def fit_football_poisson_ratings(matches: list[dict], *, l2: float = 0.03, learning_rate: float = 0.03,
                                 iterations: int = 3000, half_life_days: float = 240.0) -> FootballRatingModel:
    """Fit a basic attack/defence Poisson model by penalised gradient descent.

    Each match row: home_team, away_team, home_goals, away_goals, date (aware datetime).
    Recent games receive exponential half-life weights. Train with matches available
    before the forecast cutoff; never pass a future match into this function.
    """
    if len(matches)<30:
        raise ValueError("At least 30 historical matches are required for a starter fit.")
    teams=sorted({m["home_team"] for m in matches}|{m["away_team"] for m in matches})
    if len(teams)<4:
        raise ValueError("Need at least four teams to fit competition strengths.")
    idx={t:i for i,t in enumerate(teams)}
    dates=[m["date"] for m in matches]
    if any(d.tzinfo is None for d in dates):
        raise ValueError("Match dates must be timezone-aware.")
    latest=max(dates)
    w=[]
    for m in matches:
        if m["home_goals"]<0 or m["away_goals"]<0:
            raise ValueError("Goals cannot be negative.")
        age=max(0.0,(latest-m["date"]).total_seconds()/86400)
        w.append(0.5**(age/half_life_days))
    total_w=sum(w)
    mean_goals=(sum(wi*(m["home_goals"]+m["away_goals"]) for wi,m in zip(w,matches))/(2*total_w))
    intercept=log(max(0.2,mean_goals))
    home_adv=0.05
    attack=[0.0]*len(teams); defence=[0.0]*len(teams)
    n=len(matches)
    for _ in range(iterations):
        gi=0.0; gh=0.0
        ga=[0.0]*len(teams); gd=[0.0]*len(teams)
        for wi,m in zip(w,matches):
            hi,ai=idx[m["home_team"]],idx[m["away_team"]]
            lh=exp(max(-3,min(3,intercept+home_adv+attack[hi]-defence[ai])))
            la=exp(max(-3,min(3,intercept+attack[ai]-defence[hi])))
            eh=(lh-m["home_goals"])*wi
            ea=(la-m["away_goals"])*wi
            gi += eh+ea
            gh += eh
            ga[hi] += eh; gd[ai] -= eh
            ga[ai] += ea; gd[hi] -= ea
        scale=1.0/total_w
        intercept -= learning_rate*gi*scale
        home_adv -= learning_rate*gh*scale
        for j in range(len(teams)):
            attack[j] -= learning_rate*(ga[j]*scale+l2*attack[j])
            defence[j] -= learning_rate*(gd[j]*scale+l2*defence[j])
        # Identifiability constraints: centre attack and defence at zero.
        mean_a=sum(attack)/len(attack); mean_d=sum(defence)/len(defence)
        # Shift means into the intercept so fitted lambdas are unchanged.
        intercept += mean_a - mean_d
        attack=[x-mean_a for x in attack]
        defence=[x-mean_d for x in defence]
    ratings={t:FootballTeamRating(attack[idx[t]],defence[idx[t]]) for t in teams}
    return FootballRatingModel(intercept,home_adv,ratings,len(matches))

@dataclass(frozen=True)
class TennisEloModel:
    overall: dict[str,float]
    by_surface: dict[str,dict[str,float]]
    n_matches: int
    model_version: str = "tennis-elo-0.1"

def fit_tennis_elo(matches: list[dict], *, initial: float = 1500.0, k_factor: float = 32.0,
                   surface_k_factor: float = 20.0) -> TennisEloModel:
    """Chronological Elo. Each row: player_a, player_b, winner, surface, date."""
    if not matches:
        raise ValueError("No tennis matches supplied.")
    ordered=sorted(matches,key=lambda m:m["date"])
    if any(m["date"].tzinfo is None for m in ordered):
        raise ValueError("Tennis match dates must be timezone-aware.")
    overall={}; surface_ratings={}
    for m in ordered:
        a,b,s,w=m["player_a"],m["player_b"],m.get("surface","unknown"),m["winner"]
        if w not in (a,b):
            raise ValueError("winner must be either player_a or player_b")
        ra=overall.get(a,initial); rb=overall.get(b,initial)
        ea=1/(1+10**((rb-ra)/400))
        score=1.0 if w==a else 0.0
        overall[a]=ra+k_factor*(score-ea)
        overall[b]=rb+k_factor*((1-score)-(1-ea))
        sratings=surface_ratings.setdefault(s,{})
        rsa=sratings.get(a,initial); rsb=sratings.get(b,initial)
        esa=1/(1+10**((rsb-rsa)/400))
        sratings[a]=rsa+surface_k_factor*(score-esa)
        sratings[b]=rsb+surface_k_factor*((1-score)-(1-esa))
    # Surface ratings are residual deltas relative to each player's overall rating.
    deltas={surface:{player:rating-overall.get(player,initial) for player,rating in ratings.items()} for surface,ratings in surface_ratings.items()}
    return TennisEloModel(overall,deltas,len(ordered))

@dataclass(frozen=True)
class BasketballRollingRating:
    offensive_rating: float
    defensive_rating: float
    pace: float
    games: int

def fit_basketball_rolling_ratings(games: list[dict], *, min_games: int = 5, half_life_days: float = 90.0) -> dict[str,BasketballRollingRating]:
    """Compute recency-weighted ORtg/DRtg/pace from completed team game logs.

    Each game row: home_team, away_team, home_points, away_points,
    home_possessions, away_possessions, date. Each team's possessions are used
    separately; this baseline is not a lineup/possession-level model.
    """
    if not games:
        raise ValueError("No basketball game logs supplied.")
    latest=max(g["date"] for g in games)
    if latest.tzinfo is None or any(g["date"].tzinfo is None for g in games):
        raise ValueError("Basketball dates must be timezone-aware.")
    acc={}
    def add(team,pts_for,pts_against,poss,date):
        if poss<=0:
            return
        age=max(0.0,(latest-date).total_seconds()/86400)
        weight=0.5**(age/half_life_days)
        a=acc.setdefault(team,[0.0,0.0,0.0,0.0,0])
        a[0]+=weight*pts_for/poss*100
        a[1]+=weight*pts_against/poss*100
        a[2]+=weight*poss
        a[3]+=weight
        a[4]+=1
    for g in games:
        add(g["home_team"],g["home_points"],g["away_points"],g["home_possessions"],g["date"])
        add(g["away_team"],g["away_points"],g["home_points"],g["away_possessions"],g["date"])
    out={}
    for team,(of,df,pacew,w,n) in acc.items():
        if n>=min_games and w>0:
            out[team]=BasketballRollingRating(of/w,df/w,pacew/w,n)
    return out
