"""Validate what is promised and require an independent finding for every term."""

import re

from .evidence import record, require


def text(value):
    return isinstance(value, str) and bool(value.strip())


def read_contract(task):
    data, _ = record(task / "contract.json")
    require(data.keys() == {"goal", "base", "acceptance", "constraints"} and text(data["goal"]),
            "contract needs exactly goal, base, acceptance and constraints")
    require(isinstance(data["base"], str) and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", data["base"]),
            "base must be a full Git commit ID")
    for name in ("acceptance", "constraints"):
        items = data[name]
        require(isinstance(items, dict) and all(text(k) and text(v) for k, v in items.items()),
                f"{name} must map nonempty IDs to nonempty requirements")
    require(data["acceptance"] and not data["acceptance"].keys() & data["constraints"].keys(),
            "acceptance must be nonempty and all contract IDs must be unique")
    return data


def review_status(spec, review, sha, checksum):
    require(review.keys() == {"candidate", "report_sha256", "verdict", "evidence"} and review["candidate"] == sha
            and review["report_sha256"] == checksum and review["verdict"] in ("pass", "fail"), "invalid or stale review")
    evidence = review["evidence"]
    require(isinstance(evidence, dict) and evidence.keys() == spec["acceptance"].keys() | spec["constraints"].keys()
            and all(text(v) for v in evidence.values()), "review evidence must cover every contract ID exactly once")
    return "passed" if review["verdict"] == "pass" else "failed"
