"""Run the vulnerability gate."""

import json
import os
import re
import subprocess
import sys
from functools import partial, reduce
from itertools import groupby
from operator import attrgetter, contains, itemgetter, methodcaller
from pathlib import Path
from types import MappingProxyType
from typing import Literal, NamedTuple


SEVERITIES = MappingProxyType({"Critical": 0, "High": 1})
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def apply(value, transform):
    return transform(value)


def compose(*transforms):
    """Compose transforms in data-flow order."""
    return partial(reduce, apply, transforms)


def freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({key: freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(map(freeze, value))
    return value


parse_json = compose(json.loads, freeze)
read_json = compose(methodcaller("read_text", encoding="utf-8"), parse_json)
dump_json = partial(json.dumps, default=dict)
strip_ansi = partial(ANSI.sub, "")


def printable(char):
    return char.isprintable() or char in "\n\t"


strip_controls = compose(partial(filter, printable), "".join)


def redactor(env):
    secrets = filter(None, map(env.get, ("GH_TOKEN", "DISCORD_WEBHOOK_URL")))
    return compose(
        str,
        strip_ansi,
        strip_controls,
        *(methodcaller("replace", secret, "[redacted]") for secret in secrets),
        partial(re.sub, r"https?://[^\s/@]+:[^\s/@]+@", "https://[redacted]@"),
        partial(re.sub, r"https?://[^\s<>]+\?[^\s<>]+", "[URL with query redacted]"),
        partial(
            re.sub,
            r"(?i)\b(authorization|password|passwd|secret|api[_-]?key|(?:access[_-]?)?token)"
            r"(\s*[:=]\s*)(?:bearer\s+|basic\s+)?[^\s,]+",
            r"\1\2[redacted]",
        ),
    )


def write_outputs(path, **outputs):
    with open(path, "a", encoding="utf-8") as output:
        for name, value in outputs.items():
            print(f"{name}={value}", file=output)


finding_severity = compose(itemgetter("vulnerability"), itemgetter("severity"), str.capitalize)
violates_vulnerability_policy = compose(finding_severity, partial(contains, SEVERITIES))


class PackageAdvisoryMatch(NamedTuple):
    """A Grype finding keyed by package identity, installed version, and advisory."""

    identity: tuple
    finding: MappingProxyType


def identify_package_advisory(scope, match):
    artifact, vulnerability = itemgetter("artifact", "vulnerability")(match)
    fix = vulnerability.get("fix") or MappingProxyType({})
    identity = (
        artifact.get("purl") or artifact["name"], artifact["version"],
        artifact["type"], vulnerability["id"], finding_severity(match),
    )
    return PackageAdvisoryMatch(identity, MappingProxyType({
        "scope": scope,
        "package": artifact["name"],
        "version": artifact["version"],
        "type": artifact["type"],
        "advisory": vulnerability["id"],
        "severity": finding_severity(match),
        "fixes": frozenset(fix.get("versions") or ()),
        "fix_states": frozenset((fix.get("state") or "unknown",)),
    }))


def merge_findings(left, right):
    return MappingProxyType({
        **left,
        "fixes": left["fixes"] | right["fixes"],
        "fix_states": left["fix_states"] | right["fix_states"],
    })


sorted_tuple = compose(sorted, tuple)


def serialize_finding(finding):
    return MappingProxyType({
        **finding,
        "fixes": sorted_tuple(finding["fixes"]),
        "fix_states": sorted_tuple(finding["fix_states"]),
    })


finding_identity = attrgetter("identity")
merge_group = compose(
    itemgetter(1),
    partial(map, attrgetter("finding")),
    partial(reduce, merge_findings),
    serialize_finding,
)


def blocking_findings_for(scope: Literal["source", "image"]):
    """Build a Grype-report reader for unique High and Critical findings.

    >>> blocking_findings_for("image")({"matches": ()})
    ()
    >>> medium = {"vulnerability": {"severity": "Medium"}}
    >>> blocking_findings_for("image")({"matches": (medium,)})
    ()
    >>> high = {
    ...     "artifact": {"name": "example", "version": "1.0", "type": "deb"},
    ...     "vulnerability": {"severity": "High", "id": "CVE-example"},
    ... }
    >>> tuple(map(itemgetter("advisory"), blocking_findings_for("image")({"matches": (high, high)})))
    ('CVE-example',)
    """
    return compose(
        itemgetter("matches"),
        partial(filter, violates_vulnerability_policy),
        partial(map, partial(identify_package_advisory, scope)),
        partial(sorted_tuple_by, finding_identity),
        partial(groupby, key=finding_identity),
        partial(map, merge_group),
        tuple,
    )


def sorted_tuple_by(key, values):
    return tuple(sorted(values, key=key))


def run_vulnerability_gate(env, scope, target):
    clean = redactor(env)
    emit = partial(write_outputs, env["GITHUB_OUTPUT"])
    report_dir = Path(env["RUNNER_TEMP"]) / f"commit-stage-{scope}"
    report_dir.mkdir()
    report = report_dir / "grype.json"
    sarif = report_dir / "grype.sarif"
    try:
        result = subprocess.run((
            env["GRYPE"], target, "-o", "table", "-o", f"json={report}",
            "-o", f"sarif={sarif}", "--fail-on", "high",
        ), check=False).returncode
    except OSError as error:
        print(f"::error::Grype could not start. {clean(error)}")
        result = 1

    findings = ()
    if result in (0, 2):
        # Grype writes reports even when the vulnerability threshold makes it exit 2.
        sarif_available = False
        try:
            if not read_json(sarif)["runs"]:
                raise ValueError("SARIF has no runs.")
        except (OSError, ValueError, TypeError, KeyError) as error:
            print(f"::error::SARIF report unavailable. {clean(error)}")
        else:
            emit(sarif=sarif)
            sarif_available = True

        try:
            findings = compose(read_json, blocking_findings_for(scope))(report)
            if bool(findings) != (result == 2):
                raise ValueError("JSON findings disagree with the Grype exit code.")
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            print(f"::error::Scan report unavailable. {clean(error)}")
            emit(status="violated_unavailable" if result == 2 else "report_error")
            return result or 1

        if result == 0 and not sarif_available:
            emit(status="report_error")
            return 1

    if result == 2:
        try:
            (report_dir / "high-critical.json").write_text(dump_json(findings), encoding="utf-8")
        except OSError as error:
            print(f"::error::Could not save findings. {clean(error)}")
            emit(status="violated_unavailable", findings_count=len(findings))
            return result
        emit(
            status="violated",
            findings_count=len(findings),
            findings_artifact=f"commit-stage-{scope}-{env['GITHUB_RUN_ATTEMPT']}",
        )
    else:
        emit(status="passed" if result == 0 else "scanner_error")
    return result


if __name__ == "__main__":
    env = MappingProxyType(dict(os.environ))
    if sys.argv[1] == "scan":
        sys.exit(run_vulnerability_gate(env, *sys.argv[2:]))
