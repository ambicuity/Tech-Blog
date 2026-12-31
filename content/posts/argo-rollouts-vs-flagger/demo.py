"""Print the numbers quoted in the article."""

from canary import (
    Step,
    basic_canary_replicas,
    canary_samples,
    effective_pod_share,
    intervals_for_samples,
    run_argo_steps,
    run_flagger,
    smallest_detectable_failure_rate,
)

print("Basic Argo canary, no traffic router:")
for replicas, weight in [(10, 41), (10, 25), (3, 5), (3, 10), (20, 5)]:
    pods = basic_canary_replicas(replicas, weight)
    share = effective_pod_share(replicas, weight)
    print(f"  {weight}% of {replicas} replicas -> {pods} canary pods "
          f"({share:.1f}% of pods)")

steps = [Step(10, 3600), Step(20, 3600), Step(50, 600)]
print("Argo steps, analysis fails at 20%:",
      run_argo_steps(steps, [True, False, True]))

print("Flagger stepWeight 5, maxWeight 50, threshold 3, "
      "checks pass/fail/pass/fail/fail:",
      run_flagger(5, 50, 3, [True, False, True, False, False]))

samples = canary_samples(20, 5, 60)
print(f"20 rps at 5% for 60s -> {samples:.0f} canary samples; "
      f"one failure reads as "
      f"{smallest_detectable_failure_rate(samples):.2f}%")
print("Intervals to collect 1,000 samples at 5%:",
      intervals_for_samples(20, 5, 60, 1000))
