"""Predicts what each customer will have paid in total five years from now.

A survival model, written in plain Python. It learns, from every renewal that ever came due, how
likely a customer is to leave at the next one, given their plan, channel, country and how long they
have stayed. Then it adds up what each customer is still expected to pay.

ml build runs this file after the pipeline and stores what it returns as predictions.customer_ltv.
pipeline/models/marts/fct_customer_ltv.sql reads that table, and its .yml makes it the metric
predicted_ltv, which works like any other: by channel, by plan, by the week customers started.
"""

import numpy as np
import pandas as pd

from metric_layer import model, query

TRAITS = ["customer__plan", "channel__name", "channel__medium", "customer__country"]
YEARS = 5
RENEWALS = YEARS * 13  # plans renew every four weeks


@model(output="customer_ltv")
def customer_ltv() -> pd.DataFrame:
    # 1. Each customer's history, from the same metrics the dashboards show.
    customers = query(["revenue", "renewals", "cancelled_customers"], ["customer", *TRAITS]).fillna(0)
    left = customers["cancelled_customers"] > 0
    stayed = customers["renewals"].astype(int).to_numpy()
    paid = customers["revenue"].astype(float).to_numpy()

    # 2. Learn the chance of leaving at each renewal.
    traits = pd.get_dummies(customers[TRAITS], drop_first=True, dtype=float).to_numpy()
    due = stayed + left  # renewals that came due, counting the one they left at
    rows = np.repeat(np.arange(len(customers)), due)
    number = np.concatenate([np.arange(1, n + 1) for n in due])
    leaves = (number == due[rows]) & left.to_numpy()[rows]
    weights = fit(inputs(traits[rows], number), leaves)

    # 3. What is still to come: the chance they are still here at each renewal, times what they pay.
    per_payment = paid / (stayed + 1)
    here = np.where(left, 0.0, 1.0)
    expected = np.zeros(len(customers))
    for ahead in range(1, RENEWALS + 1):
        here = here * (1 - chance(inputs(traits, stayed + ahead), weights))
        expected += here * per_payment

    return pd.DataFrame({"customer_id": customers["customer"], "paid_so_far": paid.round(2),
                         "predicted_ltv": (paid + expected).round(2)})


def inputs(traits: np.ndarray, number: np.ndarray) -> np.ndarray:
    return np.column_stack([np.ones(len(traits)), np.log(number), traits])


def chance(x: np.ndarray, weights: np.ndarray) -> np.ndarray:
    return 1 / (1 + np.exp(-x @ weights))


def fit(x: np.ndarray, y: np.ndarray, steps: int = 12) -> np.ndarray:
    """Logistic regression by Newton's method, with a little shrinkage towards zero."""
    weights = np.zeros(x.shape[1])
    for _ in range(steps):
        p = chance(x, weights)
        slope = x.T @ (y - p) - weights
        curve = (x * (p * (1 - p))[:, None]).T @ x + np.eye(x.shape[1])
        weights += np.linalg.solve(curve, slope)
    return weights
