"""Platt-style logistic calibration trained on a separate time-ordered calibration set."""
from __future__ import annotations
from dataclasses import dataclass
from math import log, exp
from typing import Sequence
from .mathx import clamp_probability

@dataclass(frozen=True)
class PlattCalibrator:
    slope: float
    intercept: float
    observations: int
    version: str = "platt-0.1"

    def transform(self, probability: float) -> float:
        p=clamp_probability(probability)
        x=log(p/(1-p))
        z=max(-30.0,min(30.0,self.slope*x+self.intercept))
        return 1/(1+exp(-z))

def fit_platt_calibrator(probabilities: Sequence[float], outcomes: Sequence[int], *,
                         learning_rate: float=0.03, iterations: int=3000, l2: float=0.001) -> PlattCalibrator:
    if len(probabilities)!=len(outcomes) or len(probabilities)<50:
        raise ValueError("Need at least 50 matching calibration examples.")
    if any(y not in (0,1) for y in outcomes):
        raise ValueError("Outcomes must be binary 0/1.")
    xs=[]
    for p in probabilities:
        p=clamp_probability(p)
        xs.append(log(p/(1-p)))
    a,b=1.0,0.0
    n=len(xs)
    for _ in range(iterations):
        ga=0.0; gb=0.0
        for x,y in zip(xs,outcomes):
            z=max(-30.0,min(30.0,a*x+b))
            pred=1/(1+exp(-z))
            err=pred-y
            ga+=err*x; gb+=err
        a-=learning_rate*(ga/n+l2*(a-1.0))
        b-=learning_rate*(gb/n+l2*b)
    return PlattCalibrator(a,b,n)
