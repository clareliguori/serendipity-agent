import pytest

from src import url_queue
from src.url_queue import DISCOVERED, PROVIDED, SEARCH, UrlQueue, configured_websites

PARAMETERS = """# Serendipity Parameters

## Websites

- https://www.example.com/events (browser_required)
- https://calendar.example.org/list?start_date=2026-01-01 (update the dates)
- https://example.net/never-queued/

## Interests

- https://not-a-website.example.com/ is mentioned here but is not a website entry
"""


@pytest.fixture
def queue(tmp_path):
    return UrlQueue(tmp_path / "url-queue.md", tmp_path / "events.md", max_search_results=2)


def process(queue: UrlQueue, record=None, error=None):
    entry = queue.next_pending()
    assert entry is not None
    queue.start(entry)
    if record:
        record(queue, entry)
    queue.finish(entry, error=error)
    return entry


def test_configured_websites_reads_only_the_websites_section():
    assert configured_websites(PARAMETERS) == [
        "https://www.example.com/events",
        "https://calendar.example.org/list?start_date=2026-01-01",
        "https://example.net/never-queued/",
    ]


def test_duplicates_are_rejected_ignoring_scheme_www_and_trailing_slash(queue):
    assert queue.add("https://www.example.com/events/", PROVIDED).startswith("Added")
    assert "already in the queue" in queue.add("http://example.com/events", SEARCH)
    # A different query is a different page, e.g. pagination
    assert queue.add("https://example.com/events?page=2", DISCOVERED).startswith("Added")


def test_search_results_are_capped(queue):
    queue.add("https://a.example.com/", SEARCH, query="q")
    queue.add("https://b.example.com/", SEARCH, query="q")
    assert "limit" in queue.add("https://c.example.com/", SEARCH, query="q")
    # The cap applies only to search results
    assert queue.add("https://d.example.com/", PROVIDED).startswith("Added")


def test_every_processed_url_ends_with_a_result(queue):
    queue.add("https://a.example.com/", PROVIDED)
    queue.add("https://b.example.com/", PROVIDED)
    queue.add("https://c.example.com/", PROVIDED)
    process(queue, lambda q, e: q.record_result(e, "completed"))
    silent = process(queue)  # the processor never recorded a result
    failed = process(queue, error="RuntimeError: boom")
    assert queue.next_pending() is None
    assert (silent.status, silent.problem_type) == ("problem", url_queue.NO_RESULT)
    assert (failed.status, failed.problem_type) == ("problem", url_queue.PROCESSING_FAILED)


def test_invalid_results_are_rejected(queue):
    queue.add("https://a.example.com/", PROVIDED)
    entry = queue.next_pending()
    queue.start(entry)
    assert "must be one of" in queue.record_result(entry, "broken")
    assert "describe the problem" in queue.record_result(entry, "blocked")
    assert queue.record_result(entry, "blocked", "Cloudflare challenge").startswith("Recorded")


def test_an_abandoned_processor_cannot_record_after_its_url_ended(queue):
    queue.add("https://a.example.com/", PROVIDED)
    entry = process(queue, error="the URL processor did not finish within 10 minutes")
    assert "already ended" in queue.record_result(entry, "completed")
    assert "already ended" in queue.record_events(entry, "### Late event")
    assert entry.problem_type == url_queue.PROCESSING_FAILED


def test_discovered_urls_record_where_they_came_from(queue, monkeypatch):
    monkeypatch.setattr(url_queue, "_active", queue)
    from src.sub_agent_tools import url_processor_tools

    queue.add("https://example.com/events", PROVIDED)
    entry = queue.next_pending()
    queue.start(entry)
    queue_discovered_url = url_processor_tools(entry)[0]
    queue_discovered_url(url="https://example.com/events?page=2", notes="page 2")
    discovered = queue.entries["example.com/events?page=2"]
    assert (discovered.source, discovered.from_url) == (DISCOVERED, "https://example.com/events")


def test_browser_requirement_comes_from_notes_or_the_same_site(queue):
    queue.add("https://example.com/events", PROVIDED, notes="browser_required")
    queue.add("https://other.example.org/a", PROVIDED)
    queue.add("https://other.example.org/b", DISCOVERED)
    assert queue.needs_browser(queue.entries["example.com/events"])
    assert not queue.needs_browser(queue.entries["other.example.org/b"])
    queue.entries["other.example.org/a"].browser_required = True
    assert queue.needs_browser(queue.entries["other.example.org/b"])


def test_events_are_appended_and_counted(queue):
    queue.add("https://a.example.com/", PROVIDED)
    process(queue, lambda q, e: (q.record_events(e, "### One\n- Date: x\n\n### Two\n- Date: y"), q.record_result(e, "completed")))
    assert queue.counts() == {"completed": 1, "problems": 0, "events": 2}
    assert "### Two" in queue.events_file.read_text()


def test_queue_file_reflects_every_change(queue):
    queue.add("https://a.example.com/", PROVIDED)
    assert "- [ ] https://a.example.com/" in queue.queue_file.read_text()
    process(queue, lambda q, e: q.record_result(e, "fetch_failed", "HTTP 404"))
    text = queue.queue_file.read_text()
    assert "- [x] https://a.example.com/ (source: provided_website) (problem: fetch_failed - HTTP 404)" in text


def test_problems_section_groups_by_source_and_includes_unqueued_websites(queue):
    # Date parameters were rewritten before queueing, and this one was blocked
    queue.add("https://calendar.example.org/list?start_date=2026-12-04", PROVIDED)
    queue.add("https://www.example.com/events", PROVIDED)
    queue.add("https://search.example.com/", SEARCH, query="q")
    process(queue, lambda q, e: q.record_result(e, "blocked", "CAPTCHA"))
    process(queue, lambda q, e: q.record_result(e, "completed"))
    # The search result is left pending, as if the run ended early

    section = queue.problems_markdown(PARAMETERS)
    assert section.startswith("## URL Problems")
    assert "https://calendar.example.org/list?start_date=2026-12-04 - blocked: CAPTCHA" in section
    assert "https://example.net/never-queued/ - not_queued" in section
    assert "https://www.example.com/events" not in section
    assert "### Search results\n\n- https://search.example.com/ - not_processed" in section
    assert section.index("### Websites from parameters") < section.index("### Search results")


def test_problems_section_says_so_when_there_are_none(queue):
    assert "All URLs were processed successfully." in queue.problems_markdown("# No websites\n")


def test_a_stuck_url_processor_is_abandoned_and_the_next_url_runs(queue, monkeypatch):
    import threading

    from src import sub_agent_tools

    monkeypatch.setattr(url_queue, "_active", queue)
    monkeypatch.setattr(sub_agent_tools, "URL_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(sub_agent_tools, "SECONDS_BETWEEN_URLS", 0)
    release = threading.Event()

    def fake_process(entry, *_args):
        if "stuck" in entry.url:
            release.wait(5)  # stuck until after it is abandoned
            queue.record_result(entry, "completed")
        else:
            queue.record_result(entry, "completed")

    monkeypatch.setattr(sub_agent_tools, "_process_url", fake_process)
    queue.add("https://stuck.example.com/", PROVIDED)
    queue.add("https://fine.example.com/", PROVIDED)

    summary = sub_agent_tools.process_pending_urls._tool_func("i", "a", "s", "e")
    release.set()
    stuck = queue.entries["stuck.example.com"]
    assert (stuck.status, stuck.problem_type) == ("problem", url_queue.PROCESSING_FAILED)
    assert "did not finish within" in stuck.description
    assert queue.entries["fine.example.com"].status == "completed"
    assert "1 completed, 1 with problems" in summary
