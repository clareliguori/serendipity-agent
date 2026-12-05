from cloud.website_coverage import (
    MISSING_HEADING,
    NO_PROBLEMS_TEXT,
    add_missing_to_report,
    configured_websites,
    missing_websites,
)

PARAMETERS = """# Serendipity Parameters

## Websites

- https://www.example.com/events (browser_required)
- https://calendar.example.org/list?start_date=2026-01-01&end_date=2026-04-01 (update the dates)
- https://example.net/classes/

## Interests

- https://not-a-website.example.com/ is mentioned here but is not a website entry
"""

QUEUE = """# URL Processing Queue

## Pending URLs

- [ ] https://example.net/classes/ (source: provided_website)

## Processing URLs

## Completed URLs

- [x] https://example.com/events (source: provided_website) (status: completed, browser_required)
- [x] https://calendar.example.org/list?start_date=2026-12-04&end_date=2027-04-04 (source: provided_website) (problem: blocked - CAPTCHA)
"""


def test_configured_websites_reads_only_the_websites_section():
    assert configured_websites(PARAMETERS) == [
        "https://www.example.com/events",
        "https://calendar.example.org/list?start_date=2026-01-01&end_date=2026-04-01",
        "https://example.net/classes/",
    ]


def test_completed_urls_match_despite_www_and_rewritten_query():
    assert missing_websites(PARAMETERS, QUEUE) == ["https://example.net/classes/"]


def test_every_website_is_missing_without_a_queue_file():
    assert missing_websites(PARAMETERS, None) == configured_websites(PARAMETERS)


def test_missing_websites_are_added_to_the_url_problems_section():
    report = f"# Report\n\n## Events\n\nStuff\n\n## URL Problems\n\n{NO_PROBLEMS_TEXT}\n"
    updated = add_missing_to_report(report, ["https://example.net/classes/"])
    assert NO_PROBLEMS_TEXT not in updated
    assert updated.count("## URL Problems") == 1
    assert updated.index("## URL Problems") < updated.index(MISSING_HEADING)
    assert "- https://example.net/classes/ - not_processed" in updated


def test_url_problems_section_is_created_when_the_report_lacks_one():
    updated = add_missing_to_report("# Report\n", ["https://example.net/classes/"])
    assert "## URL Problems" in updated and MISSING_HEADING in updated


def test_report_is_unchanged_when_nothing_is_missing():
    assert add_missing_to_report("# Report\n", []) == "# Report\n"
