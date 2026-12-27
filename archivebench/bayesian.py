"""Cost-aware integer proposals for one encoder, effort and set of tuning sections."""

import math
from statistics import NormalDist, fmean, pstdev
from typing import Any

Row = dict[str, Any]
_cdf = NormalDist().cdf


def _posterior(rows: list[Row], span: int):
    """Independent Gaussian processes sharing a linear + smooth covariance matrix."""
    origin = fmean(r["quality"] for r in rows)

    def kernel(a, b):
        x, y = (a - origin) * 4 / span, (b - origin) * 4 / span
        return x * y + math.exp(-0.5 * (x - y) ** 2)

    # At most six observations. Solve Lz = y once per output and Lw = k per proposal.
    lower: list[list[float]] = []

    def solve(values):
        z = []
        for row, value in zip(lower, values):
            z.append((value - math.sumprod(row[:-1], z)) / row[-1])
        return z

    controls = [r["quality"] for r in rows]
    for q in controls:
        weights = solve(kernel(q, t) for t in controls)
        pivot = kernel(q, q) + 0.05**2 - math.sumprod(weights, weights)
        if not pivot > 1e-10:
            raise ValueError("Ill-conditioned observations")
        lower.append([*weights, math.sqrt(pivot)])

    models = {}
    for name in ("vmaf", "bytes", "encode_seconds", "evaluation_seconds"):
        # Log-space keeps sizes and times positive, including for extrapolated controls.
        values = [r[name] if name == "vmaf" else math.log(r[name]) for r in rows]
        mean = fmean(values)
        scale = max(pstdev(values), 0.5 if name == "vmaf" else 0.05)
        models[name] = mean, scale, solve(v - mean for v in values)

    def predict(q: int):
        weights = solve(kernel(q, t) for t in controls)
        variance = kernel(q, q) - math.sumprod(weights, weights)
        if not variance > 0:
            raise ValueError("Invalid posterior variance")
        return {
            name: (mean + math.sumprod(weights, z), scale * math.sqrt(variance))
            for name, (mean, scale, z) in models.items()
        }

    return predict


def propose(
    rows: list[Row],
    candidates: list[int],
    span: int,
    incumbent: Row,
    goal: str,
    floor: float,
    max_bytes: float | None,
    threshold: float,
) -> Row | None:
    """Return an unmeasured suggestion or an economic stop. None uses the curve fallback."""
    if len(rows) < 2 or not candidates:
        return None
    objective = "bytes" if goal == "smallest" else "encode_seconds"
    try:
        predict = _posterior(rows, span)
        best = incumbent[objective]
        options = []
        for q in candidates:
            posterior = predict(q)
            quality, sd = posterior["vmaf"]
            p_quality = _cdf((quality - floor) / sd)
            p_size = 1.0
            if max_bytes is not None:
                mu, sigma = posterior["bytes"]
                p_size = _cdf((math.log(max_bytes) - mu) / sigma)
            prediction: Row = {"vmaf": {"mean": quality, "sd": sd}}
            for name, (mu, sigma) in posterior.items():
                if name != "vmaf":
                    mean = math.exp(mu + sigma**2 / 2)
                    spread = mean * math.sqrt(math.expm1(sigma**2))
                    if not 0 < mean < math.inf or not math.isfinite(spread):
                        return None
                    prediction[name] = {"mean": mean, "sd": spread}
            # Log-normal expected reduction. Any improvement in bytes already meets the cap.
            mu, sigma = posterior[objective]
            z = (math.log(best) - mu) / sigma
            gain = _cdf(z) - prediction[objective]["mean"] / best * _cdf(z - sigma)
            gain = 100 * max(0.0, gain) * p_quality * (p_size if goal == "fastest" else 1)
            rate = gain / prediction["evaluation_seconds"]["mean"]
            if not math.isfinite(rate):
                return None
            prediction.update(
                feasibility=p_quality * p_size,
                expected_improvement_pct=gain,
                expected_improvement_pct_per_second=rate,
            )
            options.append((rate, gain, q, prediction))
    except ArithmeticError, ValueError:
        return None

    eligible = [o for o in options if len(rows) < 3 or o[1] >= threshold]
    if not eligible:
        _, gain, _, prediction = max(options, key=lambda o: o[1])
        return {"best_expected_improvement_pct": gain, "best_prediction": prediction}
    rate, _, q, prediction = max(eligible)
    return {"quality": q, "prediction": prediction} if rate > 0 else None
