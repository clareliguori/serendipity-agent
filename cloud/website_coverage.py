"""
Find configured websites with no result in the URL queue.

The agent manages its URL queue file itself, and sub-agent edits sometimes
drop URLs from it entirely. A dropped URL never reaches "Completed URLs", so
the agent's own URL Problems section can't report it. This compares the
parameters file's Websites list with the queue file directly.
"""

import re
from urllib.parse import urlparse

_URL = re.compile(r"https?://[^\s)>\]]+")
_SECTION = re.compile(r"^#{1,6}\s+(.+?)\s*$")

MISSING_HEADING = "### Websites from parameters missing from the URL queue results"
NO_PROBLEMS_TEXT = "All URLs were processed successfully."


def _section_lines(markdown: str, title: str) -> list[str]:
    """Lines under the heading whose text is `title` (case-insensitive), up to the next heading."""
    lines, inside = [], False
    for line in markdown.splitlines():
        heading = _SECTION.match(line)
        if heading:
            inside = heading.group(1).strip().lower() == title.lower()
            continue
        if inside:
            lines.append(line)
    return lines


def _first_url(line: str) -> str | None:
    match = _URL.search(line)
    return match.group(0).rstrip(".,;") if match else None


def url_key(url: str) -> str:
    """Host and path, ignoring scheme, "www.", query, and trailing slash.

    The orchestrator rewrites date query parameters before queueing a URL,
    so the query string can't be used to match a configured website."""
    parsed = urlparse(url)
    host = parsed.netloc.lower().removeprefix("www.")
    return f"{host}{parsed.path.rstrip('/')}"


def configured_websites(parameters: str) -> list[str]:
    urls = (_first_url(line) for line in _section_lines(parameters, "Websites"))
    return list(dict.fromkeys(u for u in urls if u))


def completed_keys(queue: str) -> set[str]:
    urls = (_first_url(line) for line in _section_lines(queue, "Completed URLs"))
    return {url_key(u) for u in urls if u}


def missing_websites(parameters: str, queue: str | None) -> list[str]:
    """Configured websites with no entry in the queue's Completed URLs section."""
    done = completed_keys(queue) if queue else set()
    return [u for u in configured_websites(parameters) if url_key(u) not in done]


def add_missing_to_report(report: str, missing: list[str]) -> str:
    """Append the missing websites to the report's URL Problems section."""
    if not missing:
        return report
    section = "\n".join(
        [MISSING_HEADING, ""] + [f"- {u} - not_processed: no result was recorded for this website, so it may have been skipped or its result lost" for u in missing]
    )
    report = report.replace(NO_PROBLEMS_TEXT, "").rstrip()
    if not re.search(r"^##\s+URL Problems\s*$", report, re.MULTILINE | re.IGNORECASE):
        report += "\n\n## URL Problems"
    return f"{report}\n\n{section}\n"
