---
title: "Argo Rollouts vs Flagger: Who Owns the Workload?"
description: >-
  Argo Rollouts 1.11.0 replaces your Deployment, Flagger 1.45.0 wraps it. That ownership choice decides steps, analysis, Gateway API and rollback.
date: 2026-12-31 15:00:00 +0000
author: ritesh
categories: [Kubernetes, DevOps]
tags: [argo-rollouts, flagger, canary, progressive-delivery, gateway-api, kubernetes]
kind: Comparison
draft: false
cover:
  image: cover.webp
  alt: "Cover: a Rollout that owns the workload beside a Canary that wraps the Deployment, Argo Rollouts 1.11.0 vs Flagger 1.45.0."
---

This article targets **Argo Rollouts 1.11.0** (released 2026-12-09) and **Flagger 1.45.0** (released 2026-09-01), checked against both projects' documentation on 2026-12-31. The shipped code is [canary.py](canary.py), a dependency-free model of the documented step, threshold and replica-rounding arithmetic, [demo.py](demo.py), and [test_canary.py](test_canary.py), 22 tests, all passing on Python 3.12. Neither controller was run in a cluster for this article, and nothing here claims otherwise. The model exists so every number below can be checked, not so it can stand in for a staging cluster.

Both tools do the same job on paper: shift a little traffic to a new version, measure it, then promote or roll back. Teams still pick the wrong one, usually by comparing feature lists. The feature lists overlap almost completely. The difference that decides migrations, incidents and upgrades is ownership. Argo Rollouts replaces your Deployment with a `Rollout` object it owns. Flagger keeps your Deployment, wraps it in a `Canary` object, and generates the stable copy itself. Everything else in this comparison follows from that one choice.

> [!NOTE]
> **In short**
> - Pick Argo Rollouts when you want explicit steps (`setWeight`, `pause`, analysis between steps), blue-green in the same object, and you accept converting Deployments to Rollouts.
> - Pick Flagger when Deployments must stay Deployments (GitOps tooling, Helm charts, other controllers expect them), or when Gateway API traffic shifting must be built in rather than a plugin.
> - Gateway API is the sharpest 2026 split: Flagger ships it as a provider, Argo Rollouts reaches it through its traffic-router plugin system, which its own docs label alpha since 1.5.0.
> - Neither tool fixes a bad gate. At 20 requests per second, a 5% canary measured for one minute sees about 60 requests, so one failure already reads as 1.67%. Size the interval to the traffic, whichever controller you run.
> - Rollback moves traffic. It does not undo schema changes, queue messages or writes the canary already made.

## Ownership: replacement versus wrapper

An Argo `Rollout` is a workload controller in its own right. It carries the pod template, the replica count and the strategy, and it manages stable and canary ReplicaSets directly. There is no Deployment left to edit, scale or point an HPA at in the usual way. In exchange, the release process is spelled out as data: a list of steps the controller evaluates in order before the new ReplicaSet is promoted and the old one scaled down.

A Flagger `Canary` points at an existing Deployment or DaemonSet through `targetRef`. On initialization Flagger generates a `<name>-primary` Deployment (and a primary HPA if you reference one), routes all traffic to the primary, and scales your target Deployment to zero. Your Deployment becomes the canary: when its template changes, Flagger scales it up, shifts traffic in increments, runs metric checks, and on success copies the new spec into the primary. The object your team edits stays a plain Deployment, which is why Flagger drops into Flux and Helm workflows with less friction. The cost is a generated object nobody should edit by hand, plus copied Secrets and ConfigMaps with the `-primary` suffix unless config tracking is disabled.

![Argo Rollouts replaces the Deployment with a Rollout owning stable and canary ReplicaSets. Flagger wraps the Deployment in a Canary and generates the primary Deployment.](ownership.svg "Who owns the workload decides what your team edits, and what it must never edit."){: .figure}

That last point causes a real class of incident. An engineer paged at night edits `app-primary` to raise replicas, Flagger reconciles it back, and the change silently disappears. The Argo equivalent is editing a ReplicaSet the Rollout owns. Both tools punish editing generated objects; they just generate different ones.

## Steps versus arithmetic

Argo expresses a canary as explicit steps. The two basic steps are `setWeight`, the percentage of traffic for the canary, and `pause`, either timed or indefinite until an operator promotes:

```yaml
strategy:
  canary:
    steps:
      - setWeight: 10
      - pause: { duration: 1h }
      - setWeight: 20
      - pause: {}   # wait for a human
```

Flagger expresses the same release as arithmetic: `stepWeight` added every `interval` until `maxWeight`, with metric checks at each interval and a `threshold` of failed checks that triggers rollback:

```yaml
analysis:
  interval: 1m
  threshold: 10
  maxWeight: 50
  stepWeight: 5
  metrics:
    - name: request-success-rate
      thresholdRange: { min: 99 }
      interval: 1m
```

Neither is more powerful for a plain canary. The difference shows up at the edges. An indefinite human gate mid-release is one line in Argo and awkward in Flagger, whose model is a timer. A uniform 5% every minute for an hour is three fields in Flagger and ten setWeight steps plus pauses in Argo. If your releases are mostly identical, arithmetic wins. If each release has its own shape, with a soak at 10%, a manual check, then a jump to 50%, steps win. This is also where [SLOs and error budgets](/posts/slos-and-error-budgets-for-one-service/) belong in the design: the gate should be a burn-rate style threshold with enough samples behind it, not a success-rate number copied from a tutorial.

## The 5% canary that is actually 33%

Without traffic management, an Argo canary approximates `setWeight` with pod counts. The documentation is explicit: the controller picks the whole number of replicas with the smallest delta, rounding up on a tie, so 41% of 10 replicas becomes 4 canary pods. Run that rule on a small service and the approximation stops being approximate. [canary.py](canary.py) encodes the documented rule:

```console
$ python demo.py
Basic Argo canary, no traffic router:
  41% of 10 replicas -> 4 canary pods (40.0% of pods)
  25% of 10 replicas -> 3 canary pods (30.0% of pods)
  5% of 3 replicas -> 1 canary pods (33.3% of pods)
  10% of 3 replicas -> 1 canary pods (33.3% of pods)
  5% of 20 replicas -> 1 canary pods (5.0% of pods)
```

A 5% step on 3 replicas puts a third of your pods on the new version. Pod share is not exactly traffic share, since connections and load balancing are uneven, but it is the right order of magnitude and it is not 5%. Flagger has the mirror-image property: it shifts traffic by weight through the mesh or ingress, so 5% means 5% even with 3 replicas, but only if a traffic provider is actually configured. Both tools therefore need the same decision made consciously: real traffic shifting through a router, or replica arithmetic with enough replicas to make the percentages honest.

![Without a traffic router, a 5 percent setWeight on 3 replicas runs 1 canary pod, a third of all pods. With 20 replicas, 5 percent is exactly 1 pod.](weight-steps.svg "Replica rounding turns small canaries into large ones. Count pods before trusting percentages."){: .figure}

## Analysis gates and sample size

Argo runs analysis as its own objects: an `AnalysisTemplate` defines metrics, an `AnalysisRun` executes them, either as a step or in the background during the rollout. A failed background analysis aborts the rollout and returns traffic to stable. Flagger runs metric checks inside the analysis loop: each interval evaluates the configured metrics and webhooks, a failure increments `failedChecks`, and reaching `threshold` rolls the canary back. Passing intervals raise the weight.

![Flagger accumulates failed checks to a threshold before rolling back. Argo aborts when a background analysis verdict fails.](failed-checks.svg "Flagger tolerates isolated failed checks up to a threshold. Argo aborts on a failed analysis run."){: .figure}

The model in [canary.py](canary.py) walks both rules:

```console
Argo steps, analysis fails at 20%: ArgoResult(outcome='aborted', weights_visited=[10, 20, 0], paused_at=None)
Flagger stepWeight 5, maxWeight 50, threshold 3, checks pass/fail/pass/fail/fail: FlaggerResult(outcome='rolled-back', weights_visited=[5, 10, 0], failed_checks=3, intervals=5)
```

Flagger's threshold is a genuinely useful default: one flaky metric scrape does not kill a release. Argo can express the same tolerance inside the analysis metric itself, but you have to configure that tolerance per template rather than inheriting it from the loop.

The bigger gate problem is shared, and it is arithmetic, not tooling. Expected canary samples in one interval are request rate times weight times interval length:

```console
20 rps at 5% for 60s -> 60 canary samples; one failure reads as 1.67%
Intervals to collect 1,000 samples at 5%: 17
```

A `request-success-rate` gate of 99% evaluated on 60 samples fails on a single error and passes on zero, with nothing in between. It is a coin flip dressed as a measurement. At 20 rps you need 17 one-minute intervals at 5% to collect 1,000 samples, or a higher starting weight, or a longer interval. At 2,000 rps the same gate is solid in one interval. Copying the tutorial values (`interval: 1m`, `stepWeight: 5`, success rate 99) without this calculation is the most common way both tools get blamed for a rollback that was really a sample-size error. The same discipline applies to [retries with exponential backoff and jitter](/posts/retries-with-exponential-backoff-and-jitter/): a retrying client inflates canary request counts and can mask the very failures the gate is watching, so measure success at the server, not at the retrying client.

## Traffic routing and Gateway API

This is where the 2026 versions genuinely diverge. Flagger treats the traffic provider as a first-class choice, with Gateway API supported as a built-in provider alongside Istio, Linkerd and ingress controllers. Argo Rollouts supports several routers natively, but Gateway API arrives through the traffic-router plugin system: a plugin executable mounted into the controller or fetched over HTTP(S) at startup, configured through the `argo-rollouts-config` ConfigMap. The plugin documentation labels the system an alpha feature since 1.5.0, and warns that the controller will not start if it cannot download or find the plugin executable.

Alpha here does not mean broken; the Gateway API plugin is widely used. It means the failure mode is different. A Flagger Gateway API problem is a routing problem. An Argo plugin problem can be a controller that does not start after a pod restart, taking every rollout in the cluster with it. If your platform standard is Gateway API and you run many services, that operational difference can outweigh every other row in this comparison. If your standard is Istio or an ingress Argo supports natively, it disappears. Verify the router against the version you will actually run, the same way [verifying signed images at admission with Kyverno](/posts/verifying-signed-images-kyverno-cosign/) insists on checking the policy engine version rather than the tutorial version.

## Rollback, promotion and what neither tool undoes

Both tools roll back by returning traffic weight to the stable version and scaling the canary down. Argo aborts to the stable ReplicaSet, which with traffic routing is left scaled at 100% by default precisely so an abort shifts traffic back without waiting for pods. Flagger returns weight to the primary and scales the target Deployment back to zero, leaving the failed spec in place for inspection; `lastAppliedSpec` and `lastPromotedSpec` in the Canary status show whether what is running is what was last promoted.

Neither rollback touches state. A canary that ran a migration, wrote rows in a new format, published messages or charged cards keeps those effects after traffic returns to stable. Progressive delivery limits blast radius; it does not make releases reversible. Pair either controller with expand-and-contract schema changes and idempotent consumers, and treat the canary window as production traffic that happens to be small, because it is.

## Failure modes

| Failure | What happens | Defence |
| :--- | :--- | :--- |
| `setWeight: 5` on 3 replicas, no traffic router | 1 of 3 pods is canary, about 33% of pod share | Configure a traffic router, or keep replicas at 20 or more for 5% steps |
| Success-rate gate on 60 samples | One error fails a 99% gate; rollback on noise | Size interval and weight from request rate; target 1,000 samples per decision |
| Editing the generated `-primary` Deployment | Flagger reconciles the change away silently | Edit the target Deployment and Canary only; alert on primary drift |
| Argo traffic-router plugin unreachable at startup | Controller does not start; all rollouts stall | Pin and mirror the plugin, mount it in the image, test controller restarts |
| Indefinite pause forgotten | Release sits at 20% for days, stable and canary both serving | Alert on paused rollouts older than your release window |
| Rollback after a data migration | Traffic returns, new-format data remains | Expand and contract; make the old version read new data before canarying |
| Metric provider down during analysis | Checks fail or go inconclusive; release stalls or rolls back | Decide in advance whether missing metrics pause or abort, and test it |

## Recommendation

Choose **Flagger 1.45.0** if your platform already standardizes on Deployments and Gateway API, your releases are uniform, and you want failed-check tolerance built into the loop. Choose **Argo Rollouts 1.11.0** if releases need explicit human gates, blue-green and canary in one object, or analysis as reusable templates, and you can convert workloads to Rollouts. If you are already on Argo CD, that alone is not a reason: Rollouts is a separate controller and works without Argo CD, just as Flagger works without Flux.

Whichever you pick, do the sample-size calculation before the first production canary, decide the traffic router before the first percentage, and rehearse a rollback in staging with the metric provider deliberately broken. The controller choice is reversible with a migration project. A gate that rolls back on noise, or promotes on 60 samples, will teach your team to bypass the system entirely, and that habit is much harder to reverse.

## References

- [Argo Rollouts v1.11.0 release](https://github.com/argoproj/argo-rollouts/releases/tag/v1.11.0), *GitHub*
- [Flagger v1.45.0 release](https://github.com/fluxcd/flagger/releases/tag/v1.45.0), *GitHub*
- [Canary deployment strategy](https://argoproj.github.io/argo-rollouts/features/canary/), *Argo Rollouts documentation*
- [Traffic router plugins](https://argoproj.github.io/argo-rollouts/features/traffic-management/plugins/), *Argo Rollouts documentation*
- [How it works](https://docs.flagger.app/usage/how-it-works), *Flagger documentation*
- [Gateway API progressive delivery](https://docs.flagger.app/tutorials/gatewayapi-progressive-delivery), *Flagger documentation*
