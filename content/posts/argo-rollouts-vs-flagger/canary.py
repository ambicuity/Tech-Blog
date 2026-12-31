"""Model the documented canary arithmetic of Argo Rollouts and Flagger.

This is not either controller. It encodes only the step, threshold and
replica-rounding rules stated in the two projects' documentation, so the
numbers in the article can be checked without a cluster:

- Argo Rollouts canary steps: setWeight / pause, evaluated in order.
  Without traffic management, setWeight is approximated by replica counts:
  the whole number with the smallest delta, rounding up on a tie
  (41% of 10 replicas gives 4 canary pods, per the docs).
- Flagger analysis: weight rises by stepWeight every interval until
  maxWeight, then promotion; failed metric checks accumulate and the
  canary rolls back when they reach threshold.
- Sample size: how many canary requests a weight and interval actually
  produce at a given request rate.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field


def basic_canary_replicas(replicas: int, weight: int) -> int:
    """Canary pods for a basic (no traffic router) Argo canary step.

    Documented rule: closest whole number to weight% of replicas,
    rounding up when the deltas tie. Weight 0 keeps zero canary pods;
    any positive weight keeps at least one, which is exactly how a 5%
    step on 3 replicas silently becomes 33% of pods.
    """
    if replicas < 1:
        raise ValueError("replicas must be at least 1")
    if not 0 <= weight <= 100:
        raise ValueError("weight must be between 0 and 100")
    if weight == 0:
        return 0
    exact = replicas * weight / 100
    # Round half up, matching the documented tie behaviour.
    return max(1, math.floor(exact + 0.5))


def effective_pod_share(replicas: int, weight: int) -> float:
    """Share of pods that are canary in a basic canary, as a percentage."""
    return 100.0 * basic_canary_replicas(replicas, weight) / replicas


@dataclass
class Step:
    weight: int
    pause_seconds: int | None  # None means pause indefinitely


@dataclass
class ArgoResult:
    outcome: str  # "promoted", "aborted" or "paused"
    weights_visited: list[int] = field(default_factory=list)
    paused_at: int | None = None


def run_argo_steps(steps: list[Step], analysis: list[bool]) -> ArgoResult:
    """Walk Argo canary steps; a failed background analysis aborts.

    `analysis` is the sequence of background analysis verdicts, one per
    step that carries a weight. An indefinite pause stops the walk until
    an operator promotes, so later steps are not visited.
    """
    result = ArgoResult(outcome="promoted")
    verdicts = iter(analysis)
    for index, step in enumerate(steps):
        result.weights_visited.append(step.weight)
        verdict = next(verdicts, True)
        if not verdict:
            result.outcome = "aborted"
            result.weights_visited.append(0)  # traffic returns to stable
            return result
        if step.pause_seconds is None and index < len(steps) - 1:
            result.outcome = "paused"
            result.paused_at = step.weight
            return result
    return result


@dataclass
class FlaggerResult:
    outcome: str  # "promoted" or "rolled-back"
    weights_visited: list[int] = field(default_factory=list)
    failed_checks: int = 0
    intervals: int = 0


def run_flagger(step_weight: int, max_weight: int, threshold: int,
                checks: list[bool]) -> FlaggerResult:
    """Walk Flagger analysis intervals.

    Each interval runs the metric checks first. A failed check counts
    toward `threshold`; reaching it rolls back before any further
    weight increase. Passing intervals raise the weight by step_weight
    until max_weight, after which the canary promotes.
    """
    if step_weight < 1 or max_weight < step_weight:
        raise ValueError("need 1 <= step_weight <= max_weight")
    if threshold < 1:
        raise ValueError("threshold must be at least 1")
    result = FlaggerResult(outcome="promoted")
    weight = 0
    for passed in checks:
        result.intervals += 1
        if not passed:
            result.failed_checks += 1
            if result.failed_checks >= threshold:
                result.outcome = "rolled-back"
                result.weights_visited.append(0)
                return result
            continue
        weight = min(weight + step_weight, max_weight)
        result.weights_visited.append(weight)
        if weight >= max_weight:
            return result
    return result


def canary_samples(requests_per_second: float, weight: int,
                   interval_seconds: int) -> float:
    """Expected canary requests in one analysis interval."""
    if requests_per_second < 0 or interval_seconds < 1:
        raise ValueError("rate must be >= 0 and interval at least 1s")
    return requests_per_second * weight / 100 * interval_seconds


def smallest_detectable_failure_rate(samples: float) -> float:
    """Failure-rate resolution of one interval, in percent.

    With N samples the finest non-zero failure rate you can observe is
    100/N percent: one failure in 60 samples already reads as 1.67%.
    """
    if samples <= 0:
        raise ValueError("samples must be positive")
    return 100.0 / samples


def intervals_for_samples(requests_per_second: float, weight: int,
                          interval_seconds: int, target: int) -> int:
    """Whole intervals needed to collect `target` canary samples."""
    per_interval = canary_samples(requests_per_second, weight,
                                  interval_seconds)
    if per_interval <= 0:
        raise ValueError("weight and rate must produce samples")
    return math.ceil(target / per_interval)
