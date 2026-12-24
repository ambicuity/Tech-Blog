"""Tests for policy_check.py. Run: python3 -m unittest test_policy_check"""

import copy
import unittest

from policy_check import (check_policy, decide, errors, good_policy,
                          parse_image)

DIGEST = "sha256:" + "a" * 64
IMAGE = f"ghcr.io/myorg/app:1.4.2@{DIGEST}"
SIGNER = {
    "subject": ("https://github.com/myorg/myrepo/"
                ".github/workflows/release.yaml@refs/heads/main"),
    "issuer": "https://token.actions.githubusercontent.com",
    "digest": DIGEST,
}


def mutated(fn):
    policy = copy.deepcopy(good_policy())
    fn(policy)
    return policy


class CheckPolicyTest(unittest.TestCase):
    def test_good_policy_has_no_findings(self):
        self.assertEqual(check_policy(good_policy()), [])

    def test_legacy_cluster_policy_is_an_error(self):
        legacy = {"apiVersion": "kyverno.io/v1", "kind": "ClusterPolicy",
                  "spec": {}}
        found = errors(check_policy(legacy))
        self.assertEqual(len(found), 1)
        self.assertIn("does not execute", found[0].message)

    def test_audit_only_does_not_block(self):
        policy = mutated(lambda p: p["spec"].update(
            validationActions=["Audit"]))
        self.assertTrue(any("no Deny" in f.message
                            for f in errors(check_policy(policy))))

    def test_failure_policy_must_fail_closed(self):
        policy = mutated(lambda p: p["spec"].update(failurePolicy="Ignore"))
        self.assertTrue(any("failurePolicy" in f.message
                            for f in errors(check_policy(policy))))

    def test_empty_match_constraints_rejected(self):
        policy = mutated(lambda p: p["spec"].update(matchConstraints={}))
        self.assertTrue(any("matchConstraints" in f.message
                            for f in errors(check_policy(policy))))

    def test_no_glob_never_fires(self):
        policy = mutated(lambda p: p["spec"].update(matchImageReferences=[]))
        self.assertTrue(any("matches" in f.message
                            for f in errors(check_policy(policy))))

    def test_verify_digest_required(self):
        policy = mutated(lambda p: p["spec"]["validationConfigurations"]
                         .update(verifyDigest=False))
        self.assertTrue(any("verifyDigest" in f.message
                            for f in errors(check_policy(policy))))

    def test_wildcard_subject_rejected(self):
        def break_it(p):
            ident = p["spec"]["attestors"][0]["cosign"]["keyless"]
            ident["identities"][0]["subject"] = "https://github.com/*"
        self.assertTrue(any("wildcard" in f.message
                            for f in errors(check_policy(mutated(break_it)))))

    def test_regexp_subject_warns(self):
        def break_it(p):
            ident = p["spec"]["attestors"][0]["cosign"]["keyless"]
            ident["identities"][0]["subjectRegExp"] = ".*github.*"
        findings = check_policy(mutated(break_it))
        self.assertTrue(any(f.level == "warning" and "subjectRegExp"
                            in f.message for f in findings))

    def test_insecure_ignore_tlog_rejected(self):
        def break_it(p):
            p["spec"]["attestors"][0]["cosign"]["ctlog"][
                "insecureIgnoreTlog"] = True
        self.assertTrue(any("insecureIgnoreTlog" in f.message
                            for f in errors(check_policy(mutated(break_it)))))

    def test_missing_init_containers_warns(self):
        policy = mutated(lambda p: p["spec"].update(
            validations=p["spec"]["validations"][:1]))
        findings = check_policy(policy)
        self.assertTrue(any("initContainers" in f.message
                            for f in findings))
        self.assertEqual(errors(findings), [])


class DecideTest(unittest.TestCase):
    def setUp(self):
        self.policy = good_policy()

    def test_signed_image_admitted(self):
        self.assertTrue(decide(self.policy, IMAGE, SIGNER).admitted)

    def test_unsigned_denied(self):
        self.assertFalse(decide(self.policy, IMAGE, None).admitted)

    def test_wrong_repository_denied(self):
        signer = {**SIGNER, "subject": SIGNER["subject"].replace(
            "myorg/myrepo", "attacker/fork")}
        self.assertFalse(decide(self.policy, IMAGE, signer).admitted)

    def test_wrong_issuer_denied(self):
        signer = {**SIGNER, "issuer": "https://accounts.google.com"}
        self.assertFalse(decide(self.policy, IMAGE, signer).admitted)

    def test_signature_for_other_digest_denied(self):
        signer = {**SIGNER, "digest": "sha256:" + "b" * 64}
        decision = decide(self.policy, IMAGE, signer)
        self.assertFalse(decision.admitted)
        self.assertIn("different digest", decision.reasons[0])

    def test_tag_only_denied(self):
        decision = decide(self.policy, "ghcr.io/myorg/app:1.4.2", SIGNER)
        self.assertFalse(decision.admitted)
        self.assertIn("no digest", decision.reasons[0])

    def test_image_outside_glob_denied(self):
        decision = decide(self.policy,
                          f"docker.io/library/nginx@{DIGEST}", SIGNER)
        self.assertFalse(decision.admitted)

    def test_broken_policy_admits_nothing(self):
        policy = mutated(lambda p: p["spec"].update(
            validationActions=["Audit"]))
        self.assertFalse(decide(policy, IMAGE, SIGNER).admitted)


class ParseImageTest(unittest.TestCase):
    def test_tag_and_digest(self):
        name, tag, digest = parse_image(IMAGE)
        self.assertEqual((name, tag, digest),
                         ("ghcr.io/myorg/app", "1.4.2", DIGEST))

    def test_registry_port_is_not_a_tag(self):
        name, tag, digest = parse_image("localhost:5000/app")
        self.assertEqual((name, tag, digest), ("localhost:5000/app",
                                               None, None))


if __name__ == "__main__":
    unittest.main()
