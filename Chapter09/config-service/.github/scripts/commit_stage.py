"""Run the vulnerability gate and publish its results to Discord."""

import json
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime
from enum import StrEnum
from functools import partial, reduce
from itertools import accumulate, chain, groupby, starmap
from operator import attrgetter, contains, itemgetter, methodcaller
from pathlib import Path
from types import MappingProxyType
from typing import Literal, NamedTuple
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen


SEVERITIES = MappingProxyType({"Critical": 0, "High": 1})
COLORS = MappingProxyType({"green": 3066993, "red": 15548997})
FIX_STATES = MappingProxyType({
    "not-fixed": "No fix yet",
    "wont-fix": "Vendor will not fix",
    "unknown": "Fix unknown",
})
DESCRIPTION_LIMIT = 3500
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
GRYPE_TABLE_HEADER = re.compile(r"^NAME\s+INSTALLED\s+FIXED.IN\s+TYPE\s+VULNERABILITY\s+SEVERITY\b")
DIAGNOSTIC = re.compile(
    r"##\[error\]|(?:^|\s)(?:error|fatal|failed|failure|denied|unauthorized|forbidden)\b"
    r"|\b\w+(?:Exception|Error)\b|\b(?:expected|actual|caused by):"
    r"|\bFAILED\b|^\* (?:What went wrong|Try):",
    re.IGNORECASE,
)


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
escape_markdown = partial(re.sub, r"([\\`*_~|\[\]<>])", r"\\\1")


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


JobResult = Literal["success", "failure", "cancelled", "skipped"]
PublicationStepResult = Literal["success", "failure", "cancelled", "skipped", ""]


class CommitStageEvidence(NamedTuple):
    """Branch verification and registry results for a single workflow attempt.

    An empty publication step result means GitHub supplied no step outcome.
    """

    targets_main: bool
    branch_verification: JobResult
    release_job: JobResult
    registry_login: PublicationStepResult = ""
    image_push: PublicationStepResult = ""


class CommitStageEvent(StrEnum):
    BRANCH_QUALITY_VERIFIED = "BRANCH_QUALITY_VERIFIED"
    BRANCH_VERIFICATION_FAILED = "BRANCH_VERIFICATION_FAILED"
    RELEASE_BLOCKED = "RELEASE_BLOCKED"
    RELEASE_PUBLICATION_FAILED = "RELEASE_PUBLICATION_FAILED"
    RELEASE_ARTIFACT_PUBLISHED = "RELEASE_ARTIFACT_PUBLISHED"


def decide_commit_stage_event(evidence: CommitStageEvidence) -> CommitStageEvent:
    """Report what happened to the branch or release candidate.

    >>> decide_commit_stage_event(CommitStageEvidence(False, "success", "skipped")).value
    'BRANCH_QUALITY_VERIFIED'
    >>> decide_commit_stage_event(CommitStageEvidence(False, "failure", "skipped")).value
    'BRANCH_VERIFICATION_FAILED'
    >>> decide_commit_stage_event(CommitStageEvidence(True, "success", "skipped")).value
    'RELEASE_BLOCKED'
    >>> decide_commit_stage_event(CommitStageEvidence(True, "success", "failure", image_push="skipped")).value
    'RELEASE_BLOCKED'
    >>> decide_commit_stage_event(CommitStageEvidence(True, "success", "failure", registry_login="failure")).value
    'RELEASE_PUBLICATION_FAILED'
    >>> decide_commit_stage_event(CommitStageEvidence(True, "success", "failure", image_push="failure")).value
    'RELEASE_PUBLICATION_FAILED'
    >>> decide_commit_stage_event(CommitStageEvidence(True, "success", "failure", image_push="success")).value
    'RELEASE_ARTIFACT_PUBLISHED'
    """
    if not evidence.targets_main:
        if evidence.branch_verification == "success" and evidence.release_job == "skipped":
            return CommitStageEvent.BRANCH_QUALITY_VERIFIED
        return CommitStageEvent.BRANCH_VERIFICATION_FAILED
    if evidence.image_push == "success":
        return CommitStageEvent.RELEASE_ARTIFACT_PUBLISHED
    if "failure" in (evidence.registry_login, evidence.image_push):
        return CommitStageEvent.RELEASE_PUBLICATION_FAILED
    return CommitStageEvent.RELEASE_BLOCKED


def github_cli(*args):
    try:
        result = subprocess.run(
            ("gh", *args), capture_output=True, text=True, errors="replace", timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout if result.returncode == 0 else ""


def failed_job_details(env, clean, run_url, job_title, job_id):
    if not job_id or not job_id.isdecimal():
        return (f"**{job_title}** Failed.", f"[Workflow logs]({run_url})"), ()
    job_url = f"{run_url}/job/{job_id}"
    repo = env["GITHUB_REPOSITORY"]
    endpoint = f"repos/{repo}/actions/jobs/{job_id}"
    failed_steps = workflow_failed_steps(github_cli("api", endpoint))
    failed_windows = tuple(filter(None, map(step_window, failed_steps)))
    diagnostics = diagnostic_lines(clean, failed_windows, github_cli("api", f"{endpoint}/logs"))
    markdown = compose(clean, escape_markdown)
    steps = ("**Steps** " + ", ".join(map(compose(itemgetter("name"), markdown), failed_steps)),)
    return (
        f"**{job_title}** Failed.",
        *(steps if failed_steps else ()),
        *(() if diagnostics else ("Error detail unavailable. Open logs.",)),
        f"[Job logs]({job_url})",
    ), diagnostics


is_failed = compose(itemgetter("conclusion"), methodcaller("__eq__", "failure"))


def workflow_failed_steps(metadata):
    try:
        return compose(
            parse_json, methodcaller("get", "steps", ()), partial(filter, is_failed), tuple,
        )(metadata)
    except (ValueError, TypeError, KeyError, AttributeError):
        return ()


log_time = compose(datetime.fromisoformat, methodcaller("replace", microsecond=0))


def step_window(step):
    try:
        return tuple(map(log_time, itemgetter("started_at", "completed_at")(step)))
    except (KeyError, TypeError, ValueError):
        return None


class LogState(NamedTuple):
    in_gradle: bool = False
    in_table: bool = False
    diagnostic: str = ""


def parse_log_line(windows, previous, record):
    timestamp, _, raw_line = record.partition(" ")
    try:
        started = log_time(timestamp)
        in_window = not windows or any(first <= started <= last for first, last in windows)
    except (TypeError, ValueError):
        return previous._replace(diagnostic="")
    if not in_window:
        return LogState()
    line = strip_ansi(raw_line).strip()
    if GRYPE_TABLE_HEADER.match(line) or (
        previous.in_table and len(re.split(r"\s{2,}", line)) >= 6
    ):
        return LogState(previous.in_gradle, in_table=True)
    in_gradle = (previous.in_gradle or line.startswith("* What went wrong:")) and not line.startswith(
        ("* Try:", "* Exception is:", "* Get more help at")
    )
    diagnostic = line.removeprefix("##[error]").strip() if in_gradle or DIAGNOSTIC.search(line) else ""
    return LogState(in_gradle, diagnostic=diagnostic)


def diagnostic_lines(clean, windows, job_logs):
    return compose(
        str.splitlines,
        partial(accumulate, func=partial(parse_log_line, windows), initial=LogState()),
        partial(map, attrgetter("diagnostic")),
        partial(filter, bool),
        partial(map, clean),
        dict.fromkeys,
        tuple,
    )(job_logs)


def read_vulnerability_gate_result(root, scan_target, outputs):
    target_label = scan_target.capitalize()
    status = outputs.get("scan_status")
    if status == "scanner_error":
        return (), f"**{target_label} scan** Grype failed. Result unknown."
    if status == "report_error":
        return (), f"**{target_label} scan** Report invalid or missing. Result unverified."
    if status == "violated_unavailable":
        return (), f"**{target_label} scan** High/Critical gate failed. Findings unavailable."
    if status != "violated":
        return (), ""
    path = root / scan_target / "high-critical.json"
    try:
        findings = read_json(path)
        if len(findings) != int(outputs["findings_count"]):
            raise ValueError("Findings count mismatch.")
    except (OSError, ValueError, TypeError, KeyError):
        return (), f"**{target_label} scan** High/Critical gate failed. Findings artifact unavailable."
    return findings, f"**{target_label} scan** High/Critical gate failed."


def fix_label(state):
    return FIX_STATES.get(state, state)


def finding_line(finding):
    fixes = ", ".join(finding["fixes"]) or ", ".join(map(fix_label, finding["fix_states"]))
    return (
        f"{finding['severity']} | {finding['scope'].capitalize()} | "
        f"{finding['package']} {finding['version']} ({finding['type']}) | "
        f"{finding['advisory']} | Fix {fixes}"
    )


def size(text):
    return len(text.encode("utf-16-le")) // 2


def pages(lines, limit=DESCRIPTION_LIMIT):
    page = ""
    for line in lines:
        while size(line) > limit:
            if page:
                yield page
                page = ""
            chunk = line.encode("utf-16-le")[:limit * 2].decode("utf-16-le", errors="ignore")
            yield chunk
            line = line[len(chunk):]
        if page and size(page) + 1 + size(line) > limit:
            yield page
            page = ""
        page = f"{page}\n{line}" if page else line
    if page:
        yield page


def make_payload(title, description, color, event=None, user_id=None, run_url=None):
    embed = MappingProxyType({
        "title": title,
        "description": description,
        "color": COLORS[color],
        **({"author": MappingProxyType({"name": event})} if event else {}),
        **({"url": run_url} if run_url else {}),
    })
    return MappingProxyType({
        "username": "GitHub Actions Alert",
        "content": f"<@{user_id}>" if user_id else "",
        "allowed_mentions": MappingProxyType({"parse": (), "users": (user_id,) if user_id else ()}),
        "embeds": (embed,),
    })


class DiscordError(RuntimeError):
    def __init__(self, status):
        self.status = status
        super().__init__(f"Discord webhook rejected message (HTTP {status}).")


def require_confirmation(webhook):
    query = tuple((key, value) for key, value in parse_qsl(webhook.query) if key != "wait")
    return webhook._replace(query=urlencode((*query, ("wait", "true"))))


confirmed_url = compose(urlsplit, require_confirmation, urlunsplit)
encode_payload = compose(dump_json, str.encode)


def multipart_file(boundary, index, attachment):
    name, text = attachment
    return (
        f'--{boundary}\r\nContent-Disposition: form-data; name="files[{index}]"; '
        f'filename="{name}"\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n'.encode()
        + text.encode() + b"\r\n"
    )


def encode_request(payload, files, boundary):
    body = encode_payload(payload)
    if not files:
        return body, "application/json"
    parts = chain(
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="payload_json"\r\n'
            'Content-Type: application/json\r\n\r\n'.encode() + body + b"\r\n",
        ),
        starmap(partial(multipart_file, boundary), enumerate(files)),
        (f"--{boundary}--\r\n".encode(),),
    )
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def post_discord(url, payload, files=()):
    body, content_type = encode_request(payload, files, uuid.uuid4().hex if files else "")
    request = Request(confirmed_url(url), data=body, headers={"Content-Type": content_type})
    for attempt in range(4):
        try:
            with urlopen(request, timeout=15) as response:
                if not json.load(response).get("id"):
                    raise RuntimeError("Discord did not confirm message delivery.")
            return
        except HTTPError as error:
            if error.code != 429 or attempt == 3:
                raise DiscordError(error.code) from None
            retry_after = error.headers.get("Retry-After")
            if retry_after is None:
                retry_after = json.load(error).get("retry_after", 1)
            time.sleep(float(retry_after))
        except (OSError, ValueError):
            raise RuntimeError("Discord delivery could not be confirmed.") from None


class CommitStageJob(NamedTuple):
    """A GitHub Actions job and the evidence it produced for this commit."""

    scan_target: Literal["source", "image"]
    title: str
    result: JobResult
    outputs: MappingProxyType


class CommitStageJobSummary(NamedTuple):
    """Lines for the alert, blocking findings, and job diagnostics."""

    summary: tuple
    findings: tuple
    diagnostics: tuple


class CommitStageAlert(NamedTuple):
    """A Commit Stage event and its Discord presentation."""

    event: CommitStageEvent
    title: str
    color: str
    run_url: str
    run: str
    user_id: str | None


class DiscordAlertContent(NamedTuple):
    """Alert text, attachments, and numbered follow-ups for long reports."""

    summary: tuple
    files: tuple = ()
    overflow: tuple = ()
    diagnostic_fallback: tuple = ()


def describe_commit_stage_event(env, event, verification_job, release_job):
    if event == CommitStageEvent.RELEASE_ARTIFACT_PUBLISHED:
        digest = release_job.outputs.get("digest")
        return (
            f"**Image** `{env['REGISTRY']}/{env['IMAGE_NAME']}:{env['VERSION']}`",
            *((f"**Digest** `{digest}`",) if digest else ()),
        )
    if event == CommitStageEvent.BRANCH_QUALITY_VERIFIED:
        return ("Build, tests, source scan, and manifest checks passed. Publish runs on main.",)
    if event == CommitStageEvent.RELEASE_PUBLICATION_FAILED:
        return ("Image passed checks. Registry publication could not be confirmed.",)
    if event == CommitStageEvent.RELEASE_BLOCKED:
        publish_skipped = release_job.result == "skipped" or release_job.outputs.get("push_outcome") == "skipped"
        publish_expected = verification_job.result == "success" and release_job.result in ("skipped", "success")
        return (
            "Publish step did not run." if publish_skipped else "Workflow did not confirm publication.",
            *(("Required publish step returned no success status.",) if publish_expected else ()),
        )
    if "failure" not in (verification_job.result, release_job.result):
        return ("Required workflow jobs returned unexpected results.",)
    return ()


def summarize_commit_stage_job(env, clean, run_url, job):
    root = Path(env["RUNNER_TEMP"]) / "discord-findings"
    findings, scan_detail = read_vulnerability_gate_result(root, job.scan_target, job.outputs)
    details, errors = (
        failed_job_details(env, clean, run_url, job.title, job.outputs.get("job_id"))
        if job.result == "failure" else ((), ())
    )
    return CommitStageJobSummary(
        ((scan_detail,) if scan_detail else ()) + (("", *details) if details else ()),
        findings,
        (job.title, *errors, "") if errors else (),
    )


def with_diagnostics(markdown, diagnostics, content):
    if not diagnostics:
        return content
    error_pages = compose(
        partial(map, markdown), partial(pages, limit=650), tuple,
    )(diagnostics)
    summary = (*content.summary, "", "**Error detail**", error_pages[0])
    if len(error_pages) == 1:
        return content._replace(summary=summary)
    return content._replace(
        summary=(*summary, "Full diagnostic attached."),
        files=(*content.files, ("diagnostics.txt", "\n".join(diagnostics))),
        diagnostic_fallback=(("Error detail", error_pages[1:]),),
    )


def finding_sort_key(entry):
    return (
        SEVERITIES[entry["severity"]], entry["scope"],
        entry["package"], entry["version"], entry["advisory"],
    )


is_critical = compose(itemgetter("severity"), methodcaller("__eq__", "Critical"))


def with_findings(clean, findings, content):
    if not findings:
        return content
    critical = sum(map(is_critical, findings))
    heading = f"**Findings received** {critical} Critical, {len(findings) - critical} High"
    rows = compose(
        partial(sorted_tuple_by, finding_sort_key),
        partial(map, compose(finding_line, clean)), tuple,
    )(findings)
    formatted = tuple(map(escape_markdown, rows))
    summary = (*content.summary, "", heading)
    if size("\n".join(summary + formatted)) <= DESCRIPTION_LIMIT:
        return content._replace(summary=summary + formatted)
    finding_pages = tuple(pages(formatted))
    return content._replace(
        summary=(*summary, f"Full list attached. {len(finding_pages)} detail message(s) follow."),
        files=(*content.files, ("high-critical.txt", "\n".join(rows) + "\n")),
        overflow=(*content.overflow, ("High/Critical findings", finding_pages)),
    )


ALERT_PRESENTATION = MappingProxyType({
    CommitStageEvent.BRANCH_QUALITY_VERIFIED: ("Branch checks passed", "green"),
    CommitStageEvent.BRANCH_VERIFICATION_FAILED: ("Branch verification failed", "red"),
    CommitStageEvent.RELEASE_ARTIFACT_PUBLISHED: ("Image published", "green"),
    CommitStageEvent.RELEASE_BLOCKED: ("Release blocked", "red"),
    CommitStageEvent.RELEASE_PUBLICATION_FAILED: ("Image publication failed", "red"),
})


def prepare_commit_stage_alert(env):
    verification_job = CommitStageJob(
        "source", "Build and Test",
        env["BRANCH_VERIFICATION_RESULT"], parse_json(env["BRANCH_VERIFICATION_OUTPUTS"]),
    )
    release_job = CommitStageJob(
        "image", "Package and Publish",
        env["RELEASE_JOB_RESULT"], parse_json(env["RELEASE_JOB_OUTPUTS"]),
    )
    evidence = CommitStageEvidence(
        env["GITHUB_REF"] == "refs/heads/main",
        verification_job.result,
        release_job.result,
        release_job.outputs.get("login_outcome", ""),
        release_job.outputs.get("push_outcome", ""),
    )
    event = decide_commit_stage_event(evidence)
    title, color = (
        ("Image published. Follow-up failed.", "red")
        if event == CommitStageEvent.RELEASE_ARTIFACT_PUBLISHED and evidence.release_job != "success"
        else ALERT_PRESENTATION[event]
    )
    run_url = f"{env['GITHUB_SERVER_URL']}/{env['GITHUB_REPOSITORY']}/actions/runs/{env['GITHUB_RUN_ID']}"
    attempt = env["GITHUB_RUN_ATTEMPT"]
    run = f"[Run {env['GITHUB_RUN_ID']}, attempt {attempt}]({run_url}/attempts/{attempt})"
    user_id = env.get("DISCORD_USER_ID", "")
    recipient = user_id if color == "red" and user_id.isdecimal() else None
    return (
        CommitStageAlert(event, f"Config Service · {title}", color, run_url, run, recipient),
        verification_job,
        release_job,
    )


def values_from_jobs(field, details):
    return compose(partial(map, attrgetter(field)), chain.from_iterable, tuple)(details)


def build_discord_alert_content(env, alert, verification_job, release_job):
    clean = redactor(env)
    markdown = compose(clean, escape_markdown)
    branch = markdown(env["GITHUB_REF_NAME"])
    job_summaries = tuple(map(
        partial(summarize_commit_stage_job, env, clean, alert.run_url),
        (verification_job, release_job),
    ))
    summary = (
        f"**Branch** {branch}  •  **Commit** `{env['GITHUB_SHA'][:12]}`  •  {alert.run}",
        "",
        *describe_commit_stage_event(env, alert.event, verification_job, release_job),
        *values_from_jobs("summary", job_summaries),
    )
    return compose(
        partial(with_diagnostics, markdown, values_from_jobs("diagnostics", job_summaries)),
        partial(with_findings, clean, values_from_jobs("findings", job_summaries)),
    )(DiscordAlertContent(summary))


attachment_fallback = compose(
    methodcaller("replace", "Full diagnostic attached.", "Full diagnostic follows."),
    methodcaller("replace", "Full list attached. ", ""),
)


def send_main(send, notice, content, description):
    payload = partial(
        make_payload, notice.title, color=notice.color, event=notice.event,
        user_id=notice.user_id, run_url=notice.run_url,
    )
    try:
        send(payload(description), content.files)
        return content.overflow
    except DiscordError as error:
        if not content.files or error.status not in (400, 413):
            raise
    send(compose(attachment_fallback, payload)(description))
    return content.overflow + content.diagnostic_fallback


def detail_payloads(notice, sections):
    for section, messages in sections:
        for index, message in enumerate(messages, 1):
            title = f"Config Service · {section} · {index}/{len(messages)}"
            yield make_payload(title, f"{notice.run}\n\n{message}", notice.color)


def send_commit_stage_alert(env):
    webhook = env.get("DISCORD_WEBHOOK_URL")
    if not webhook:
        raise RuntimeError("DISCORD_WEBHOOK_URL is missing.")

    alert, verification_job, release_job = prepare_commit_stage_alert(env)
    content = build_discord_alert_content(env, alert, verification_job, release_job)
    summary_pages = tuple(pages(content.summary))
    send = partial(post_discord, webhook)
    overflow = send_main(send, alert, content, summary_pages[0])
    sections = ((("Summary", summary_pages[1:]),) if len(summary_pages) > 1 else ()) + overflow
    for index, payload in enumerate(detail_payloads(alert, sections)):
        try:
            send(payload)
        except RuntimeError as error:
            raise RuntimeError(f"Discord summary sent. Sent {index} detail message(s). {error}") from None


if __name__ == "__main__":
    env = MappingProxyType(dict(os.environ))
    if sys.argv[1] == "scan":
        sys.exit(run_vulnerability_gate(env, *sys.argv[2:]))
    try:
        send_commit_stage_alert(env)
    except RuntimeError as error:
        print(f"::error::{error}", file=sys.stderr)
        sys.exit(1)
