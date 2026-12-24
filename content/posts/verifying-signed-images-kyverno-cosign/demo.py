"""Run the admission cases from the article. Python 3.12, stdlib only."""

import copy

from policy_check import check_policy, decide, errors, good_policy

DIGEST = "sha256:" + "a" * 64
OTHER_DIGEST = "sha256:" + "b" * 64
IMAGE = f"ghcr.io/myorg/app:1.4.2@{DIGEST}"
SIGNER = {
    "subject": ("https://github.com/myorg/myrepo/"
                ".github/workflows/release.yaml@refs/heads/main"),
    "issuer": "https://token.actions.githubusercontent.com",
    "digest": DIGEST,
}


def main():
    policy = good_policy()
    findings = check_policy(policy)
    print(f"good policy: {len(errors(findings))} errors, "
          f"{len(findings) - len(errors(findings))} warnings")

    cases = [
        ("signed by release workflow", IMAGE, SIGNER),
        ("unsigned", IMAGE, None),
        ("signed by another repo", IMAGE,
         {**SIGNER, "subject": SIGNER["subject"].replace("myorg/myrepo",
                                                         "attacker/fork")}),
        ("signed, but a different digest", IMAGE,
         {**SIGNER, "digest": OTHER_DIGEST}),
        ("tag only, no digest", "ghcr.io/myorg/app:1.4.2", SIGNER),
        ("image outside the glob", f"docker.io/library/nginx@{DIGEST}",
         SIGNER),
    ]
    for label, image, signature in cases:
        decision = decide(policy, image, signature)
        verdict = "ADMIT" if decision.admitted else "DENY "
        print(f"{verdict} {label}: {decision.reasons[0]}")

    legacy = {"apiVersion": "kyverno.io/v1", "kind": "ClusterPolicy",
              "metadata": {"name": "verify-images"}, "spec": {}}
    print("legacy ClusterPolicy on Kyverno 1.20:",
          errors(check_policy(legacy))[0].message)

    audit = copy.deepcopy(policy)
    audit["spec"]["validationActions"] = ["Audit"]
    print("Audit instead of Deny:", errors(check_policy(audit))[0].message)

    wildcard = copy.deepcopy(policy)
    identity = wildcard["spec"]["attestors"][0]["cosign"]["keyless"]
    identity["identities"][0]["subject"] = (
        "https://github.com/*/.github/workflows/*@refs/heads/main")
    print("wildcard subject:", errors(check_policy(wildcard))[0].message)


if __name__ == "__main__":
    main()
