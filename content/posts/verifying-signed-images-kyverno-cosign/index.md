---
title: "Verifying Signed Images at Admission with Kyverno"
description: >-
  Kyverno 1.20 stops executing legacy ClusterPolicy verifyImages rules. Migrate to ImageValidatingPolicy and pin cosign keyless identity to one workflow.
date: 2026-12-24 15:30:00 +0000
author: ritesh
categories: [Security, Kubernetes]
tags: [kyverno, cosign, sigstore, image-signing, admission-control, kubernetes]
kind: Guide
draft: false
cover:
  image: cover.webp
  alt: "Cover: one admitted image signed by the release workflow, and two denied images, one unsigned or wrongly signed and one referenced by tag only."
---

This article targets **Kyverno v1.20.0** (released 2026-11-12, the supported release for Kubernetes v1.34 to v1.37), **cosign v3.1.7** (released 2026-12-17), and **Python 3.12**. The shipped code is [policy_check.py](policy_check.py), a checker and admission simulator for the documented policy fields, with [demo.py](demo.py) for the cases and [test_policy_check.py](test_policy_check.py), 21 tests, all passing. There is no cluster in the test environment, so nothing here claims a live Kyverno enforcement run: the policy YAML is the documented `ImageValidatingPolicy` shape, and the simulator models what that shape decides. Separately, cosign v3.1.7 itself was run locally for this article: a blob signed with a generated key verified OK, and the same bundle against a tampered blob was rejected.

Signing an image in CI is the easy half. The half that protects a cluster is admission: refusing to run an image whose signature does not check out. That refusal is a policy object, and in Kyverno that object changed underneath a lot of clusters this year. Kyverno 1.20 removed execution of the legacy `kyverno.io` policy kinds, including the `ClusterPolicy` with a `verifyImages` rule that most tutorials still show. The objects remain stored and readable, so `kubectl get clusterpolicy` still lists your image verification policy after the upgrade. Nothing acts on it. Unsigned images are admitted, and the only signal is that the policy reports not ready.

The replacement is `ImageValidatingPolicy` in `policies.kyverno.io/v1`, marked stable in Kyverno v1.20.0, with CEL validations calling `verifyImageSignatures`. Migrating is not a rename: the fields that decide whether verification actually binds, who may sign, which images match, what happens on error, and whether a tag or a digest is verified, all have to be set deliberately. This guide builds that policy for cosign keyless signing and shows the four ways it can look correct while enforcing nothing.

> [!NOTE]
> **In short**
> - On Kyverno 1.20, a legacy `ClusterPolicy` `verifyImages` rule is stored but not executed. Migrate to `ImageValidatingPolicy` before upgrading, not after.
> - Keyless verification must pin the exact certificate subject (repository, workflow file, ref) and the exact OIDC issuer. A wildcard subject admits any workflow that matches it, including a fork.
> - `validationActions: [Deny]` and `failurePolicy: Fail` are what make a failed check a refusal. `Audit`, or `Ignore` on error, admits the image.
> - Verify a digest, not a tag: set `verifyDigest`, `mutateDigest`, and `required` in `validationConfigurations`, or the image that runs may not be the image that was signed.
> - A signature proves who signed a digest. It does not prove the image is safe, current, or free of known vulnerabilities. That is a separate attestation and scanning decision.

## What changed: the policy kind, not the cryptography

Cosign keyless signing works the way it did before. A CI workflow presents its OIDC identity, Fulcio issues a short-lived certificate binding that identity to an ephemeral key, the workflow signs the image digest, and the signature, certificate, and transparency log entry travel with the image. Verification checks the signature against the certificate, the certificate against the Fulcio roots, the transparency log entry, and, critically, that the certificate identity is the one you expected. The Sigstore verification docs make the identity an explicit input: `cosign verify` takes `--certificate-identity` and `--certificate-oidc-issuer`, because a valid signature from the wrong signer is still a valid signature.

What changed is where that check is expressed in Kyverno, and whether it runs at all. The v1.20.0 release notes list the removal directly: legacy policy execution was removed from the admission, background, and reports binaries, legacy policy writes are blocked, and remaining legacy policies are signalled on startup and in metrics. The same release fixes `ImageValidatingPolicy` details that matter below, including rejecting a policy with empty `matchConstraints` and making the `required` validation configuration take effect.

Cosign v3.1.7, released 2026-12-17, is mostly about the next key transition: its stated goal is ECDSA P-384 support so the Sigstore public-good infrastructure can move to those keys, and it adds `--rekor-threshold` and `--timestamp-threshold` verify flags. Note the version skew before you assume parity: Kyverno v1.20.0 bundles cosign v3.1.3 as a library (its go.mod at the v1.20.0 tag), so admission verification and a cosign v3.1.7 CLI are not the same build. Pin both, and test the policy against signatures your actual CI produces.

![CI signs an image digest keyless, the signature attaches in the registry, and Kyverno checks the exact subject and issuer at admission, admitting a digest-pinned pod or denying it.](admission-flow.svg "The signature covers a digest, and admission binds who signed to what runs."){: .figure}

## The policy

The policy below admits pods in `ghcr.io/myorg/*` only when every container, init container, and ephemeral container image is signed by one GitHub Actions workflow, on one ref, through the GitHub OIDC issuer. Replace `myorg/myrepo` and the workflow path with yours; keep the shape.

```yaml
apiVersion: policies.kyverno.io/v1
kind: ImageValidatingPolicy
metadata:
  name: verify-signed-images
spec:
  validationActions: [Deny]
  failurePolicy: Fail
  matchConstraints:
    resourceRules:
      - apiGroups: ['']
        apiVersions: ['v1']
        resources: ['pods']
        operations: ['CREATE', 'UPDATE']
  matchImageReferences:
    - glob: 'ghcr.io/myorg/*'
  validationConfigurations:
    mutateDigest: true
    verifyDigest: true
    required: true
  attestors:
    - name: github
      cosign:
        keyless:
          identities:
            - subject: >-
                https://github.com/myorg/myrepo/.github/workflows/release.yaml@refs/heads/main
              issuer: 'https://token.actions.githubusercontent.com'
        ctlog:
          url: 'https://rekor.sigstore.dev'
  validations:
    - expression: >-
        images.containers.map(image,
          verifyImageSignatures(image, [attestors.github])).all(e, e > 0)
      message: image must be signed by the release workflow
    - expression: >-
        images.initContainers.map(image,
          verifyImageSignatures(image, [attestors.github])).all(e, e > 0)
      message: init image must be signed by the release workflow
    - expression: >-
        images.ephemeralContainers.map(image,
          verifyImageSignatures(image, [attestors.github])).all(e, e > 0)
      message: ephemeral image must be signed by the release workflow
```

Read it as five separate decisions, each of which can silently default the wrong way.

**Which resources.** `matchConstraints` selects pods on `CREATE` and `UPDATE`. Kyverno 1.20 rejects an `ImageValidatingPolicy` with empty `matchConstraints`, which is a useful guard, but it cannot tell you that you forgot `UPDATE`, after which an edit can swap in an unverified image, or that your workloads arrive as a custom resource whose pod template is never extracted. For custom resources, the `images` field declares CEL expressions that extract image references from the payload.

**Which images.** `matchImageReferences` is a glob over image references. Too narrow, and the policy never fires for the images you care about. Too broad, `*` or `*/*`, and it demands your signature on public images you do not sign, which usually ends with someone widening an exception until the policy is decorative. Scope it to the registry and organisation you actually publish, and pair it with `required: true` so an image no policy validates does not slip through unvalidated.

**Who may sign.** The `attestors` block is the trust decision. For keyless signing, `identities` pairs a certificate `subject` with an `issuer`. The subject for a GitHub Actions workflow encodes the repository, the workflow file, and the ref. Pin all three, exactly. The Kyverno docs also support `subjectRegExp` and `issuerRegExp`, and `additionalExtensions` for pinning Fulcio certificate extensions such as `sourceRepositoryURI`, `runnerEnvironment`, and `buildTrigger`, compared exactly. If you use a regexp, anchor it and pin the repository and ref inside it. This is the same lesson as [validating the issuer in OAuth discovery](/posts/oauth-discovery-issuer-validation/): the check only protects you if the value it compares against is one you chose, not one the other side supplied.

**Tag or digest.** A tag is a mutable pointer. `verifyDigest: true` ensures verification happens against a digest, `mutateDigest: true` rewrites the admitted pod to the verified digest so the kubelet pulls what was checked, and the Kyverno docs describe `mutateDigest` as recommended to avoid mutable tags. Without these, you can verify `app:1.4.2` at admission and run whatever `app:1.4.2` points to when the pod is scheduled. The digest is also what the signature covers: cosign signature payloads include the digest of the image they are attached to, and verification validates that it matches.

**What failure means.** `validationActions: [Deny]` blocks; `[Audit]` records and admits, which is the right setting for a rollout week and the wrong steady state. `failurePolicy: Fail` decides what happens when Kyverno itself, or the registry lookup behind verification, errors. With `Ignore`, an outage in the verifier becomes an open gate, the admission version of a client that [fails open instead of failing safe](/posts/firebase-outage-fail-safe-clients/). Fail closed, and alert on the errors so a registry outage is paged as an availability problem rather than discovered as a silent bypass.

One more field deserves a grep in any policy you inherit: `insecureIgnoreTlog` and `insecureIgnoreSCT` under `ctlog`. The docs mark both as testing only. Either one set to `true` in production removes the transparency and timestamp evidence that makes keyless signing auditable after the short-lived certificate expires.

![Kyverno 1.19 executes a legacy ClusterPolicy verifyImages rule, Kyverno 1.20 stores the same object without executing it, and the current ImageValidatingPolicy executes as a stable CEL policy.](legacy-vs-ivpol.svg "Upgrading the controller without rewriting the policy turns enforcement off."){: .figure}

## Checking the policy before it reaches a cluster

A policy that enforces nothing usually parses fine. The failures are semantic: wrong kind for the Kyverno version, `Audit` instead of `Deny`, a wildcard subject, no digest verification, a glob that matches nothing. Those are checkable in CI, on the parsed YAML, before anyone applies it. That is what [policy_check.py](policy_check.py) does. It takes the policy as a dict, which is what any YAML parser hands you, and returns findings split into errors, which block enforcement, and warnings, which weaken it.

```python
findings = check_policy(policy)
for finding in findings:
    print(finding.level, finding.message)
```

The legacy check comes first, because it is the one that changed under existing clusters:

```python
LEGACY_KINDS = {"ClusterPolicy", "Policy", "CleanupPolicy",
                "ClusterCleanupPolicy"}

if kind in LEGACY_KINDS:
    error(f"{kind} is a legacy policy kind: Kyverno 1.20 stores it "
          "but does not execute it, so nothing is verified")
    return findings
```

The rest of the checker walks the five decisions from the previous section: `Deny` present, `failurePolicy: Fail`, non-empty `matchConstraints` covering pods on `CREATE` and `UPDATE`, at least one `matchImageReferences` glob and none that matches everything, `verifyDigest` set with `mutateDigest` and `required` warned on, keyless identities with no wildcard subject and an exact `https` issuer, no `insecureIgnoreTlog` or `insecureIgnoreSCT`, and validations that call `verifyImageSignatures` for containers, init containers, and ephemeral containers. That last one is easy to miss: a policy that only checks `images.containers` leaves init and ephemeral container images, which run with the pod's privileges and network, completely unverified.

The same file simulates the admission decision for one image, given the signature facts cosign would have verified: signer subject, issuer, and signed digest.

```python
decision = decide(policy, image_ref, signature)
# Decision(admitted=True, reasons=[...]) or admitted=False with the reason
```

[demo.py](demo.py) runs the cases that matter. Its output, measured on Python 3.12:

```console
good policy: 0 errors, 0 warnings
ADMIT signed by release workflow: signed by https://github.com/myorg/myrepo/.github/workflows/release.yaml@refs/heads/main via https://token.actions.githubusercontent.com
DENY  unsigned: ghcr.io/myorg/app:1.4.2@sha256:aaa... is unsigned
DENY  signed by another repo: signer 'https://github.com/attacker/fork/.github/workflows/release.yaml@refs/heads/main' via 'https://token.actions.githubusercontent.com' is not a trusted identity
DENY  signed, but a different digest: signature covers a different digest than the image being admitted
DENY  tag only, no digest: ghcr.io/myorg/app:1.4.2 has no digest: a tag is mutable, so the verified image may not be the image that runs
DENY  image outside the glob: docker.io/library/nginx@sha256:aaa... matches no matchImageReferences glob, and required validation does not let it through
```

(Digests shortened here; the script prints them in full.)

Two of these deserve emphasis because they are the ones real policies get wrong. The fork case is a perfectly valid keyless signature: same workflow file name, same issuer, real transparency log entry. Only the repository in the subject differs. Any subject pattern loose enough to match your repository and a fork of it, `https://github.com/*/.github/workflows/*` being the classic, admits both. And the different-digest case is what a replayed signature looks like: last release's signature attached to this release's image. It verifies as a signature. It does not cover the digest being admitted, so it must not count.

![Five admission cases: the release workflow on main is admitted, while a fork signer, a signature over an old digest, a tag-only reference, and an unsigned image are all denied.](identity-check.svg "Exact subject, exact issuer, admitted digest. Anything looser admits a signer you did not choose."){: .figure}

## What cosign itself guarantees, measured

The simulator models policy logic. It does not prove anything about signatures, so cosign v3.1.7 was run directly for this article, with a locally generated key pair, signing a blob into a bundle with no transparency log service in the signing config, then verifying:

```console
$ cosign sign-blob --key cosign.key --signing-config sc.json \
    --bundle blob.sigstore.json --yes blob.txt
Wrote bundle to file blob.sigstore.json
$ cosign verify-blob --key cosign.pub --rekor-threshold=0 \
    --bundle blob.sigstore.json blob.txt
Verified OK
$ cosign verify-blob --key cosign.pub --rekor-threshold=0 \
    --bundle blob.sigstore.json tampered.txt
Error: failed to verify signature: could not verify message
```

Three observations from that run are worth carrying into production. First, the bundle is the unit of verification: signature, certificate or key material, and log evidence in one file, which is what admission verification consumes from the registry. Second, `--rekor-threshold=0` prints a warning that skipping transparency log verification lacks auditability, every time. In a cluster policy, the equivalent is `insecureIgnoreTlog: true`, which prints nothing. Treat its presence in a policy diff the way you would treat that warning. Third, key-based signing like this run is the fallback, not the goal: a long-lived private key in CI is a secret that can be copied, while a keyless identity is bound to a workflow run and expires with the certificate. If you do use a key, the policy attestor takes the public key directly, and key custody becomes the security boundary.

## Failure modes

| What you see | Cause | Fix |
| :--- | :--- | :--- |
| Policy exists, unsigned images run, after a Kyverno upgrade | Legacy `ClusterPolicy` on Kyverno 1.20: stored, not executed | Rewrite as `ImageValidatingPolicy` before upgrading; alert on legacy policies reported not ready |
| Every image denied after migration, including signed ones | Glob matches, but subject does not: wrong workflow path, ref, or issuer string | Compare against the certificate identity from a real signature, character for character; check the ref is the one that signs releases |
| A fork or another team's workflow can sign deployable images | Wildcard or unanchored regexp subject | Exact subject and issuer, or an anchored regexp pinning repository and ref; add `additionalExtensions` for source repository and runner |
| Verified at admission, different image runs | Tag verified, tag repointed before scheduling | `verifyDigest` and `mutateDigest` on, so the admitted pod carries the verified digest |
| Registry outage admits everything | `failurePolicy: Ignore`, or `Audit` left on after rollout | `failurePolicy: Fail`, `validationActions: [Deny]`, and alert on verification errors |
| Init or debug containers run unverified images | Validations only cover `images.containers` | Add `images.initContainers` and `images.ephemeralContainers` validations |
| Private registry images always fail verification | `ImageValidatingPolicy` does not pick up pod `imagePullSecrets`; credentials are declared per policy, and secrets must live in the Kyverno namespace | Declare `credentials` providers or secrets in the policy; copy pull secrets into the Kyverno namespace |
| Verification passes locally with cosign CLI, fails at admission | Version skew between the CLI and the cosign library bundled in Kyverno, or a signature format one side cannot read | Pin both versions, test admission against signatures from the real CI pipeline, and read the Kyverno release notes for its bundled cosign version |

The private registry row is a documented limitation, not a bug to work around silently: the Kyverno docs state that `ImageValidatingPolicy` does not automatically use pod `imagePullSecrets`, does not support cross-namespace secrets, and requires credential providers to be declared per policy. Plan the secret placement as part of the migration, or the first private image will teach you about it during a deploy.

## Proving it works

The test suite is the contract for the checker and simulator: 21 tests, all passing on Python 3.12 with deprecation warnings as errors.

```console
$ python3 -m unittest test_policy_check
Ran 21 tests in 0.002s
OK
```

The tests cover each enforcement decision in both directions: the good policy produces no findings; legacy kinds, `Audit`, `failurePolicy: Ignore`, empty `matchConstraints`, a missing glob, `verifyDigest` off, a wildcard subject, and `insecureIgnoreTlog` each produce the specific error; a regexp subject and missing init-container coverage warn without erroring. The decision tests admit exactly one case, the release workflow signing the admitted digest, and deny unsigned, wrong repository, wrong issuer, wrong digest, tag-only, and outside-the-glob images, plus the meta-case that a broken policy admits nothing in the simulator, so a checker error cannot be laundered into an admission.

What the tests do not prove is that Kyverno enforces this policy in your cluster. For that, the honest sequence is: apply the policy with `validationActions: [Audit]` in a staging namespace, deploy a signed image, an unsigned image, and an image signed by a different workflow, and read the policy reports until all three decisions match the simulator. Then flip to `[Deny]`, repeat, and only then roll it out. Keep one deliberately unsigned test image and a scheduled admission attempt against it, so a future upgrade that stops enforcement fails a check you own instead of passing silently. That canary is the difference between discovering the 1.20 legacy removal in your monitoring and discovering it in an audit.

## Operating it

- Alert on Kyverno reporting legacy `kyverno.io` policies as not ready, and on any remaining legacy policy objects after an upgrade. On 1.20 they are inert, and their presence means something you think is enforced is not.
- Alert on verification errors separately from verification denials. Denials are the policy working. Errors with `failurePolicy: Fail` are an availability incident, usually registry or transparency log reachability, and they block deploys.
- Record, per admission denial, the image digest, the signer subject and issuer if a signature existed, and the policy name. "Unsigned" and "signed by the wrong workflow" are different incidents; the second one means someone is producing signatures.
- Rotate the trusted identity deliberately. Renaming a workflow file or moving a repository changes the subject, so the policy change and the CI change land together, with both subjects trusted during the overlap and the old one removed after.
- Re-check the bundled cosign version in each Kyverno release against the cosign version your CI signs with, especially across the ECDSA P-384 transition that cosign v3.1.7 prepares for. A verifier that cannot read a new signature format fails closed, which is safe and still an outage.

## Trade-offs and alternatives

Admission verification is the last gate, not the only one. Verifying in the deployment pipeline, with `cosign verify` against the exact digest before applying manifests, catches a bad image earlier and with better error messages, but it only covers deploys that go through that pipeline. Admission covers `kubectl apply` from a laptop at 2 a.m. as well. Most teams want both, with the same pinned identity in each place, generated from one source so they cannot drift.

Sigstore's policy-controller is the alternative admission verifier: purpose-built for image signature and attestation policy, with its own `ClusterImagePolicy` type. It wins when image verification is the only admission policy you run, or when you want Sigstore's attestation handling without a general policy engine. Kyverno wins when you already run it for other admission rules, which is also exactly the situation where the 1.20 legacy removal bites. Either way, the identity, digest, and fail-closed decisions in this article are the same; only the YAML changes.

Key-based signing instead of keyless wins when there is no OIDC identity to bind to, for example an air-gapped builder, at the cost of long-lived key custody. And a signature alone, however verified, says nothing about vulnerabilities, provenance, or whether the image was built from the commit it claims. That is what attestations are for: `ImageValidatingPolicy` can require attestation signatures and inspect the in-toto payload, for example that an SBOM attestation exists and is CycloneDX. Require the signature first, then layer provenance and scanning attestations once the identity plumbing is boring. A smaller, well-built image, as in [multi-stage Docker builds](/posts/effective-containerization-with-multi-stage-docker-builds/), is still worth having; it just is not a substitute for knowing who built it.

Recommendation: if you run Kyverno, treat the move to 1.20 as a policy migration with a deadline, not a controller upgrade. Rewrite `verifyImages` as `ImageValidatingPolicy` with an exact subject and issuer, digest verification and mutation on, `Deny` and `Fail` set, and a checker like the one shipped here in CI so the next silent non-enforcement is caught by a test instead of an auditor.

## Checklist

- No legacy `ClusterPolicy`, `Policy`, or cleanup kinds remain on a Kyverno 1.20 cluster, or each remaining one is tracked as unenforced.
- The policy is `ImageValidatingPolicy` in `policies.kyverno.io/v1`, with non-empty `matchConstraints` covering pods on `CREATE` and `UPDATE`.
- `validationActions: [Deny]` and `failurePolicy: Fail` in the steady state, with `Audit` used only during a dated rollout.
- Keyless subject and issuer are exact strings for one repository, workflow, and ref; any regexp is anchored, and `additionalExtensions` pins source repository where it matters.
- `matchImageReferences` is scoped to registries you sign for, and `required`, `verifyDigest`, and `mutateDigest` are all `true`.
- Validations cover containers, init containers, and ephemeral containers.
- No `insecureIgnoreTlog` or `insecureIgnoreSCT` outside a test policy.
- A canary unsigned image is denied on a schedule, and denial logs distinguish unsigned from wrongly signed.

## References

- [ImageValidatingPolicy](https://kyverno.io/docs/policy-types/image-validating-policy/), *Kyverno documentation*, stable in v1.20.0: attestors, keyless identities, `validationConfigurations`, credential limitations, and `additionalExtensions`.
- [Kyverno v1.20.0 release](https://github.com/kyverno/kyverno/releases/tag/v1.20.0), *GitHub*: legacy policy execution removed from admission, background, and reports; legacy writes blocked; empty `matchConstraints` rejected.
- [Kyverno releases](https://kyverno.io/docs/installation/releases/), *Kyverno documentation*: v1.20 supported release, November 2026, Kubernetes v1.34 to v1.37.
- [Verifying signatures](https://docs.sigstore.dev/cosign/verifying/verify/), *Sigstore documentation*: `--certificate-identity` and `--certificate-oidc-issuer`, signature payloads carrying the image digest, and bundle verification.
- [cosign v3.1.7 release](https://github.com/sigstore/cosign/releases/tag/v3.1.7), *GitHub*: ECDSA P-384 support and `--rekor-threshold` and `--timestamp-threshold` verify flags.
