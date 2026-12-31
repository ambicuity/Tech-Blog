import unittest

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


class BasicCanaryReplicas(unittest.TestCase):
    def test_documented_example_41_percent_of_10(self):
        self.assertEqual(basic_canary_replicas(10, 41), 4)

    def test_documented_example_10_percent_of_10(self):
        self.assertEqual(basic_canary_replicas(10, 10), 1)

    def test_tie_rounds_up(self):
        # 25% of 10 is 2.5; documented tie rule rounds up to 3.
        self.assertEqual(basic_canary_replicas(10, 25), 3)

    def test_small_deployment_overshoots(self):
        # 5% of 3 replicas cannot be expressed; one pod is 33%.
        self.assertEqual(basic_canary_replicas(3, 5), 1)
        self.assertAlmostEqual(effective_pod_share(3, 5), 33.33, places=2)

    def test_zero_weight_keeps_zero_pods(self):
        self.assertEqual(basic_canary_replicas(3, 0), 0)

    def test_full_weight(self):
        self.assertEqual(basic_canary_replicas(7, 100), 7)

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            basic_canary_replicas(0, 10)
        with self.assertRaises(ValueError):
            basic_canary_replicas(3, 101)


class ArgoSteps(unittest.TestCase):
    def test_happy_path_visits_each_weight(self):
        steps = [Step(10, 3600), Step(20, 3600), Step(50, 600)]
        result = run_argo_steps(steps, [True, True, True])
        self.assertEqual(result.outcome, "promoted")
        self.assertEqual(result.weights_visited, [10, 20, 50])

    def test_failed_analysis_aborts_to_zero(self):
        steps = [Step(10, 3600), Step(20, 3600), Step(50, 600)]
        result = run_argo_steps(steps, [True, False, True])
        self.assertEqual(result.outcome, "aborted")
        self.assertEqual(result.weights_visited, [10, 20, 0])

    def test_indefinite_pause_stops_walk(self):
        steps = [Step(10, 3600), Step(20, None), Step(50, 600)]
        result = run_argo_steps(steps, [True, True, True])
        self.assertEqual(result.outcome, "paused")
        self.assertEqual(result.paused_at, 20)
        self.assertEqual(result.weights_visited, [10, 20])

    def test_missing_verdicts_default_to_pass(self):
        steps = [Step(10, 60), Step(100, 60)]
        self.assertEqual(run_argo_steps(steps, []).outcome, "promoted")


class FlaggerAnalysis(unittest.TestCase):
    def test_step_weight_climbs_to_max_then_promotes(self):
        result = run_flagger(5, 50, 10, [True] * 20)
        self.assertEqual(result.outcome, "promoted")
        self.assertEqual(result.weights_visited,
                         [5, 10, 15, 20, 25, 30, 35, 40, 45, 50])
        self.assertEqual(result.intervals, 10)

    def test_failed_checks_accumulate_to_threshold(self):
        checks = [True, False, True, False, False]
        result = run_flagger(5, 50, 3, checks)
        self.assertEqual(result.outcome, "rolled-back")
        self.assertEqual(result.failed_checks, 3)
        self.assertEqual(result.weights_visited, [5, 10, 0])

    def test_failures_below_threshold_do_not_roll_back(self):
        checks = [False, False] + [True] * 10
        result = run_flagger(5, 50, 10, checks)
        self.assertEqual(result.outcome, "promoted")
        self.assertEqual(result.failed_checks, 2)

    def test_failed_interval_does_not_raise_weight(self):
        result = run_flagger(10, 30, 5, [True, False, True, True])
        self.assertEqual(result.weights_visited, [10, 20, 30])

    def test_invalid_configuration(self):
        with self.assertRaises(ValueError):
            run_flagger(0, 50, 3, [])
        with self.assertRaises(ValueError):
            run_flagger(5, 50, 0, [])


class SampleSize(unittest.TestCase):
    def test_five_percent_of_20_rps_for_a_minute(self):
        self.assertEqual(canary_samples(20, 5, 60), 60)

    def test_resolution_at_60_samples(self):
        self.assertAlmostEqual(smallest_detectable_failure_rate(60),
                               1.67, places=2)

    def test_resolution_at_1000_samples(self):
        self.assertAlmostEqual(smallest_detectable_failure_rate(1000),
                               0.1, places=6)

    def test_intervals_to_collect_1000_samples(self):
        # 60 samples per interval, so 17 intervals for 1,000.
        self.assertEqual(intervals_for_samples(20, 5, 60, 1000), 17)

    def test_higher_weight_collects_faster(self):
        self.assertEqual(intervals_for_samples(20, 25, 60, 1000), 4)

    def test_zero_samples_rejected(self):
        with self.assertRaises(ValueError):
            smallest_detectable_failure_rate(0)
        with self.assertRaises(ValueError):
            intervals_for_samples(20, 0, 60, 1000)


if __name__ == "__main__":
    unittest.main()
