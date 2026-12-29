"""Show each bound firing, and one clean request passing."""

from bounds import (
    check_arguments,
    check_body,
    check_elicitation,
    check_result_size,
    safe_log_value,
)


def show(label: str, findings: list) -> None:
    if not findings:
        print(f"{label}: ok")
    for finding in findings:
        print(f"{label}: {finding.bound}: {finding.detail}")


def main() -> None:
    show("clean body", check_body(b'{"query": "invoice 42", "limit": 10}'))
    show("deep body", check_body(b"[" * 100 + b"1" + b"]" * 100))
    show("huge body", check_body(b"x" * 2_000_000))
    show("clean arguments", check_arguments({"query": "invoice 42", "limit": 10}))
    show("wide arguments", check_arguments({f"k{i}": i for i in range(200)}))
    show("long string", check_arguments({"query": "x" * 100_000}))
    show("elicitation at SDK cap", check_elicitation({"tags": ["a"] * 1000}))
    show("elicitation over cap", check_elicitation({"tags": ["a"] * 1001}))
    show("elicitation over form cap", check_elicitation({"tags": ["a"] * 13}, max_list=12))
    show("big result", check_result_size({"rows": ["x" * 1000] * 1000}))
    print("log:", safe_log_value({"api_key": "sk-live-example", "query": "x" * 5000})[:120], "...")


if __name__ == "__main__":
    main()
