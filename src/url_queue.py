"""
URL queue and event store for one serendipity run, managed in code.

The agents used to track URLs by editing a shared markdown queue file, and
their free-form edits sometimes dropped URLs or overwrote each other's
results. Now agents change the queue only through tools that each touch one
entry, every queued URL is guaranteed to end with a recorded result, and the
markdown file is a read-only view rewritten after every change.
"""

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

PROVIDED = "provided_website"
SEARCH = "brave_search"
DISCOVERED = "discovered"

COMPLETED = "completed"
# Problem types recorded by the URL processor
PROBLEM_TYPES = {
    "fetch_failed": "the request failed (HTTP error, timeout, DNS or connection error)",
    "blocked": "a bot blocker, CAPTCHA, or access-denied page instead of the real content",
    "not_events_page": "not an events, classes, or calendar listing",
    "no_event_details": "an events listing whose event titles or dates could not be extracted",
}
# Problem types recorded by code
NO_RESULT = "no_result_recorded"
PROCESSING_FAILED = "processing_failed"
NOT_QUEUED = "not_queued"

_BROWSER_NOTE = re.compile(r"browser[ _]required", re.IGNORECASE)
_URL = re.compile(r"https?://[^\s)>\]]+")
_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*$")


def queue_key(url: str) -> str:
    """Identity for de-duplicating queue entries: ignores scheme, "www.", and a trailing slash."""
    parsed = urlparse(url.strip())
    host = parsed.netloc.lower().removeprefix("www.")
    key = f"{host}{parsed.path.rstrip('/')}"
    return f"{key}?{parsed.query}" if parsed.query else key


def website_key(url: str) -> str:
    """Identity for matching a configured website to its queue entry. Ignores the
    query string too, because the orchestrator rewrites date parameters."""
    return queue_key(url).split("?", 1)[0]


def _host(url: str) -> str:
    return urlparse(url).netloc.lower().removeprefix("www.")


def configured_websites(parameters: str) -> list[str]:
    """URLs listed under the parameters file's "Websites" heading."""
    urls, inside = [], False
    for line in parameters.splitlines():
        heading = _HEADING.match(line)
        if heading:
            inside = heading.group(1).strip().lower() == "websites"
            continue
        match = _URL.search(line) if inside else None
        if match:
            urls.append(match.group(0).rstrip(".,;"))
    return list(dict.fromkeys(urls))


@dataclass
class Entry:
    url: str
    source: str
    notes: str = ""
    from_url: str = ""
    query: str = ""
    status: str = "pending"  # pending, processing, completed, problem
    problem_type: str = ""
    description: str = ""
    browser_required: bool = False
    events_found: int = 0

    def line(self) -> str:
        mark = " " if self.status in ("pending", "processing") else "x"
        parts = [f"- [{mark}] {self.url}", f"(source: {self.source})"]
        if self.from_url:
            parts.append(f"(from: {self.from_url})")
        if self.query:
            parts.append(f'(query: "{self.query}")')
        if self.notes:
            parts.append(f"({self.notes})")
        if self.status == COMPLETED:
            status = "completed, browser_required" if self.browser_required else "completed"
            parts.append(f"(status: {status}, events: {self.events_found})")
        elif self.status == "problem":
            parts.append(f"(problem: {self.problem_type} - {self.description})")
        return " ".join(parts)


class UrlQueue:
    def __init__(self, queue_file: Path, events_file: Path, max_search_results: int = 5):
        self.queue_file = queue_file
        self.events_file = events_file
        self.max_search_results = max_search_results
        self.entries: dict[str, Entry] = {}
        self.queue_file.parent.mkdir(parents=True, exist_ok=True)
        self.events_file.write_text("# Events Found\n", encoding="utf-8")
        self._save()

    # Adding URLs

    def add(self, url: str, source: str, notes: str = "", from_url: str = "", query: str = "") -> str:
        url = url.strip()
        if not re.match(r"^https?://", url):
            return f"Not added: {url} is not an http(s) URL"
        key = queue_key(url)
        if key in self.entries:
            return f"Not added: {url} is already in the queue"
        if source == SEARCH:
            count = sum(1 for e in self.entries.values() if e.source == SEARCH)
            if count >= self.max_search_results:
                return f"Not added: the limit of {self.max_search_results} search result URLs was reached"
        self.entries[key] = Entry(url=url, source=source, notes=notes.strip(), from_url=from_url, query=query)
        self._save()
        return f"Added {url}"

    # Processing

    def next_pending(self) -> Entry | None:
        return next((e for e in self.entries.values() if e.status == "pending"), None)

    def needs_browser(self, entry: Entry) -> bool:
        """True if the URL's notes ask for a browser, or another URL on the same site needed one."""
        if _BROWSER_NOTE.search(entry.notes):
            return True
        host = _host(entry.url)
        return any(e.browser_required and _host(e.url) == host for e in self.entries.values())

    def start(self, entry: Entry) -> None:
        entry.status = "processing"
        self._save()

    @staticmethod
    def _ended(entry: Entry) -> str | None:
        # A processor abandoned after a timeout can still call its tools later
        if entry.status != "processing":
            return f"Not recorded: processing of {entry.url} already ended"
        return None

    def record_events(self, entry: Entry, events_markdown: str) -> str:
        if ended := self._ended(entry):
            return ended
        count = len(re.findall(r"^#{2,4}\s+\S", events_markdown, re.MULTILINE)) or 1
        entry.events_found += count
        with self.events_file.open("a", encoding="utf-8") as f:
            f.write(f"\n<!-- Events from {entry.url} -->\n\n{events_markdown.strip()}\n")
        return f"Recorded {count} event(s) from {entry.url}"

    def record_result(self, entry: Entry, result: str, description: str = "", browser_required: bool = False) -> str:
        if ended := self._ended(entry):
            return ended
        if result != COMPLETED and result not in PROBLEM_TYPES:
            allowed = ", ".join([COMPLETED, *PROBLEM_TYPES])
            return f"Not recorded: result must be one of {allowed}"
        if result != COMPLETED and not description.strip():
            return "Not recorded: describe the problem in description"
        self._finish(entry, result, description, browser_required)
        return f"Recorded result {result} for {entry.url}"

    def finish(self, entry: Entry, error: str | None = None) -> None:
        """Called by code after the URL processor returns or times out. Records a
        problem if the processor failed or ended without recording a result."""
        if entry.status != "processing":
            return
        if error:
            self._finish(entry, PROCESSING_FAILED, error)
        else:
            self._finish(entry, NO_RESULT, "the URL processor finished without recording a result")

    def _finish(self, entry: Entry, result: str, description: str, browser_required: bool = False) -> None:
        entry.browser_required = entry.browser_required or browser_required
        if result == COMPLETED:
            entry.status, entry.problem_type, entry.description = COMPLETED, "", ""
        else:
            entry.status, entry.problem_type, entry.description = "problem", result, description.strip()
        self._save()

    # Reporting

    def counts(self) -> dict[str, int]:
        entries = list(self.entries.values())
        return {
            "completed": sum(e.status == COMPLETED for e in entries),
            "problems": sum(e.status == "problem" for e in entries),
            "events": sum(e.events_found for e in entries),
        }

    def problems_markdown(self, parameters: str) -> str:
        """The report's URL Problems section, including configured websites that were never queued."""
        queued = {website_key(e.url) for e in self.entries.values()}
        not_queued = [u for u in configured_websites(parameters) if website_key(u) not in queued]

        def lines(source: str) -> list[str]:
            out = []
            for e in self.entries.values():
                if e.source != source or e.status == COMPLETED:
                    continue
                kind = e.problem_type or "not_processed"
                detail = e.description or "the run ended before this URL was processed"
                origin = f" (from {e.from_url})" if e.from_url else ""
                out.append(f"- {e.url}{origin} - {kind}: {detail}")
            return out

        provided = lines(PROVIDED) + [
            f"- {u} - {NOT_QUEUED}: this website was never added to the URL queue" for u in not_queued
        ]
        groups = [
            ("Websites from parameters", provided),
            ("Pages linked from those websites", lines(DISCOVERED)),
            ("Search results", lines(SEARCH)),
        ]
        parts = ["## URL Problems"]
        for title, items in groups:
            if items:
                parts += [f"### {title}", "\n".join(items)]
        if len(parts) == 1:
            parts.append("All URLs were processed successfully.")
        return "\n\n".join(parts) + "\n"

    def _save(self) -> None:
        sections = {"Pending URLs": [], "Processing URLs": [], "Completed URLs": []}
        for e in self.entries.values():
            name = {"pending": "Pending URLs", "processing": "Processing URLs"}.get(e.status, "Completed URLs")
            sections[name].append(e.line())
        text = "# URL Processing Queue\n\n" + "\n\n".join(
            f"## {name}" + ("\n\n" + "\n".join(lines) if lines else "") for name, lines in sections.items()
        )
        self.queue_file.write_text(text.rstrip() + "\n", encoding="utf-8")


# The queue for the run in progress. Agent tools are module-level functions,
# so they reach the run's queue through this.
_active: UrlQueue | None = None


def start_run(queue_file: Path, events_file: Path, max_search_results: int) -> UrlQueue:
    global _active
    _active = UrlQueue(queue_file, events_file, max_search_results)
    return _active


def active() -> UrlQueue:
    if _active is None:
        raise RuntimeError("No serendipity run is in progress")
    return _active
