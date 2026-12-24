"""Check a Kyverno ImageValidatingPolicy for the ways it silently stops
enforcing, and simulate the admission decision it describes.

Targets Kyverno v1.20.0 (ImageValidatingPolicy, policies.kyverno.io/v1)
and cosign v3.1.7 keyless verification. This is a model of the documented
policy fields, not a Kyverno engine: it catches configuration that cannot
enforce, before the policy reaches a cluster. Run demo.py for the cases.
"""

import fnmatch
import re
from dataclasses import dataclass, field

# Kyverno 1.20 removed execution of the legacy kyverno.io policy kinds.
# The objects stay stored and readable; nothing acts on them.
LEGACY_KINDS = {"ClusterPolicy", "Policy", "CleanupPolicy",
                "ClusterCleanupPolicy"}

DIGEST_RE = re.compile(r"@sha256:[0-9a-f]{64}$")


@dataclass
class Finding:
    level: str  # "error" blocks enforcement, "warning" weakens it
    message: str


@dataclass
class Decision:
    admitted: bool
    reasons: list = field(default_factory=list)


def check_policy(policy):
    """Return findings for a parsed ImageValidatingPolicy dict."""
    findings = []

    def error(msg):
        findings.append(Finding("error", msg))

    def warning(msg):
        findings.append(Finding("warning", msg))

    kind = policy.get("kind")
    if kind in LEGACY_KINDS:
        error(f"{kind} is a legacy policy kind: Kyverno 1.20 stores it "
              "but does not execute it, so nothing is verified")
        return findings
    if kind != "ImageValidatingPolicy":
        error(f"kind is {kind!r}, expected ImageValidatingPolicy")
    if policy.get("apiVersion") != "policies.kyverno.io/v1":
        error("apiVersion must be policies.kyverno.io/v1")

    spec = policy.get("spec") or {}

    actions = spec.get("validationActions") or []
    if "Deny" not in actions:
        error("validationActions has no Deny: failures are audited, "
              "not blocked, and unsigned images are admitted")
    if spec.get("failurePolicy") != "Fail":
        error("failurePolicy is not Fail: if Kyverno or the registry "
              "errors, the pod is admitted unverified")

    rules = (spec.get("matchConstraints") or {}).get("resourceRules") or []
    if not rules:
        error("matchConstraints.resourceRules is empty: Kyverno 1.20 "
              "rejects an ImageValidatingPolicy with empty matchConstraints")
    else:
        ops = {op for r in rules for op in (r.get("operations") or [])}
        resources = {res for r in rules for res in (r.get("resources") or [])}
        if "pods" not in resources:
            warning("resourceRules do not include pods")
        if not {"CREATE", "UPDATE"} <= ops:
            warning("operations should cover CREATE and UPDATE, or an "
                    "update can swap in an unverified image")

    globs = [m["glob"] for m in (spec.get("matchImageReferences") or [])
             if isinstance(m, dict) and m.get("glob")]
    if not globs:
        error("matchImageReferences has no glob: the policy matches "
              "no images and never fires")
    for glob in globs:
        if glob in ("*", "*/*", "**"):
            warning(f"glob {glob!r} matches every image, including "
                    "registries you do not sign for")

    config = spec.get("validationConfigurations") or {}
    if not config.get("verifyDigest"):
        error("validationConfigurations.verifyDigest is not true: a "
              "tag can be repointed after verification")
    if not config.get("mutateDigest"):
        warning("mutateDigest is not true: admitted pods keep the "
                "mutable tag instead of the verified digest")
    if not config.get("required"):
        warning("required is not true: images no policy validates "
                "are not forced through validation")

    attestors = spec.get("attestors") or []
    if not attestors:
        error("no attestors: there is no trusted signer to verify against")
    for attestor in attestors:
        cosign = attestor.get("cosign") or {}
        keyless = cosign.get("keyless") or {}
        identities = keyless.get("identities") or []
        if cosign and not identities and not cosign.get("key"):
            error("cosign attestor has neither keyless identities nor a key")
        for identity in identities:
            subject = identity.get("subject") or ""
            issuer = identity.get("issuer") or ""
            if "*" in subject:
                error(f"keyless subject {subject!r} contains a wildcard: "
                      "any workflow matching it can sign for you")
            if identity.get("subjectRegExp"):
                warning("subjectRegExp is set: anchor it with ^ and $ "
                        "and pin the repository and ref, or it matches "
                        "more signers than you intend")
            if not issuer.startswith("https://"):
                error(f"keyless issuer {issuer!r} is not an exact "
                      "https issuer URL")
            if identity.get("issuerRegExp"):
                warning("issuerRegExp is set: prefer the exact issuer")
        ctlog = cosign.get("ctlog") or {}
        if ctlog.get("insecureIgnoreTlog"):
            error("insecureIgnoreTlog is true: transparency log "
                  "verification is off (testing only)")
        if ctlog.get("insecureIgnoreSCT"):
            error("insecureIgnoreSCT is true: signed certificate "
                  "timestamp verification is off (testing only)")

    expressions = " ".join(v.get("expression") or ""
                           for v in (spec.get("validations") or []))
    if "verifyImageSignatures" not in expressions:
        error("no validation calls verifyImageSignatures")
    if "images.containers" not in expressions:
        warning("validations do not cover images.containers")
    for group in ("images.initContainers", "images.ephemeralContainers"):
        if group not in expressions:
            warning(f"validations do not cover {group}: those images "
                    "run unverified")

    return findings


def errors(findings):
    return [f for f in findings if f.level == "error"]


def parse_image(ref):
    """Split an image reference into (name, tag, digest)."""
    digest = None
    name_tag = ref
    if "@" in ref:
        name_tag, digest = ref.split("@", 1)
    name, tag = name_tag, None
    last = name_tag.rsplit("/", 1)[-1]
    if ":" in last:
        name, tag = name_tag.rsplit(":", 1)
    return name, tag, digest


def decide(policy, image_ref, signature):
    """Simulate admission for one container image.

    signature is None (unsigned) or a dict with subject, issuer and
    digest: the identity cosign verified and the digest it signed.
    """
    problems = errors(check_policy(policy))
    if problems:
        return Decision(False, [f"policy does not enforce: {p.message}"
                                for p in problems])

    spec = policy["spec"]
    globs = [m["glob"] for m in spec["matchImageReferences"] if m.get("glob")]
    name, tag, digest = parse_image(image_ref)
    if not any(fnmatch.fnmatch(image_ref, g) or fnmatch.fnmatch(name, g)
               for g in globs):
        return Decision(False, [f"{image_ref} matches no "
                                "matchImageReferences glob, and required "
                                "validation does not let it through"])

    if digest is None:
        return Decision(False, [f"{image_ref} has no digest: a tag is "
                                "mutable, so the verified image may not "
                                "be the image that runs"])
    if signature is None:
        return Decision(False, [f"{image_ref} is unsigned"])

    identities = []
    for attestor in spec.get("attestors") or []:
        keyless = (attestor.get("cosign") or {}).get("keyless") or {}
        identities.extend(keyless.get("identities") or [])

    if signature.get("digest") != digest:
        return Decision(False, ["signature covers a different digest "
                                "than the image being admitted"])
    for identity in identities:
        if (signature.get("subject") == identity.get("subject")
                and signature.get("issuer") == identity.get("issuer")):
            return Decision(True, [f"signed by {signature['subject']} "
                                   f"via {signature['issuer']}"])
    return Decision(False, [f"signer {signature.get('subject')!r} via "
                            f"{signature.get('issuer')!r} is not a "
                            "trusted identity"])


def good_policy():
    """The policy from the article, as a dict."""
    return {
        "apiVersion": "policies.kyverno.io/v1",
        "kind": "ImageValidatingPolicy",
        "metadata": {"name": "verify-signed-images"},
        "spec": {
            "validationActions": ["Deny"],
            "failurePolicy": "Fail",
            "matchConstraints": {"resourceRules": [{
                "apiGroups": [""], "apiVersions": ["v1"],
                "resources": ["pods"], "operations": ["CREATE", "UPDATE"],
            }]},
            "matchImageReferences": [{"glob": "ghcr.io/myorg/*"}],
            "validationConfigurations": {
                "mutateDigest": True, "verifyDigest": True, "required": True,
            },
            "attestors": [{"name": "github", "cosign": {
                "keyless": {"identities": [{
                    "subject": ("https://github.com/myorg/myrepo/"
                                ".github/workflows/release.yaml"
                                "@refs/heads/main"),
                    "issuer": "https://token.actions.githubusercontent.com",
                }]},
                "ctlog": {"url": "https://rekor.sigstore.dev"},
            }}],
            "validations": [
                {"expression": ("images.containers.map(image, "
                                "verifyImageSignatures(image, "
                                "[attestors.github])).all(e, e > 0)"),
                 "message": "image must be signed by the release workflow"},
                {"expression": ("images.initContainers.map(image, "
                                "verifyImageSignatures(image, "
                                "[attestors.github])).all(e, e > 0)"),
                 "message": "init image must be signed"},
                {"expression": ("images.ephemeralContainers.map(image, "
                                "verifyImageSignatures(image, "
                                "[attestors.github])).all(e, e > 0)"),
                 "message": "ephemeral image must be signed"},
            ],
        },
    }
