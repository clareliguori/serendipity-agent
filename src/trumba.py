"""
Expand embedded Trumba calendars into event listings.

Many city and community sites (e.g. poulsbo.gov) embed a Trumba calendar with
a script that loads events after the page renders, so neither fetch nor
browser_fetch sees the events in the page content. Trumba publishes each
calendar as a public JSON feed, so when a page embeds one, fetch the feed for
the report's date range and render the events as compact markdown.
"""

import html
import logging
import re
from datetime import date

import markdownify
import requests

logger = logging.getLogger(__name__)

# Matches Trumba.addSpud({ webName: "cityofpoulsbo", ... }) in the page source
_WEB_NAME = re.compile(r"""Trumba\.addSpud\(\s*\{[^}]*?webName\s*:\s*["']([A-Za-z0-9_.-]+)["']""")
# Same as the date range the orchestrator script uses
MONTHS_AHEAD = 4
MAX_DESCRIPTION_CHARS = 300
FEED_TIMEOUT = (10, 30)


def find_calendars(page_html: str) -> list[str]:
    """Return the Trumba calendar names embedded in a page, in page order."""
    return list(dict.fromkeys(_WEB_NAME.findall(page_html)))


def _add_months(d: date, months: int) -> date:
    month = d.month - 1 + months
    year = d.year + month // 12
    month = month % 12 + 1
    # Clamp to the last valid day, e.g. Oct 31 + 4 months -> Feb 28
    for day in (d.day, 30, 29, 28):
        try:
            return date(year, month, day)
        except ValueError:
            continue
    raise ValueError(f"Cannot add {months} months to {d}")


def _text(value: object) -> str:
    """Convert a Trumba HTML fragment to single-line plain text."""
    if not isinstance(value, str) or not value:
        return ""
    text = markdownify.markdownify(value, strip=["a", "img"])
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _event_markdown(event: dict) -> str:
    lines = [f"### {_text(event.get('title')) or 'Untitled event'}"]
    when = _text(event.get("dateTimeFormatted")) or str(event.get("startDateTime", ""))
    lines.append(f"- When: {when}")
    if event.get("canceled"):
        lines.append("- Status: CANCELED")
    location = _text(event.get("location"))
    if location:
        lines.append(f"- Location: {location}")
    for field in event.get("customFields") or []:
        label, value = _text(field.get("label")), _text(field.get("value"))
        if label and value:
            lines.append(f"- {label}: {value}")
    description = _text(event.get("description"))
    if description:
        if len(description) > MAX_DESCRIPTION_CHARS:
            description = description[:MAX_DESCRIPTION_CHARS].rstrip() + "..."
        lines.append(f"- Description: {description}")
    link = event.get("permaLinkUrl")
    if isinstance(link, str) and link.startswith(("https://", "http://")):
        lines.append(f"- Link: {link}")
    return "\n".join(lines)


def calendar_markdown(web_name: str, start: date | None = None) -> str:
    """Fetch a Trumba calendar's events for the report window as markdown."""
    start = start or date.today()
    end = _add_months(start, MONTHS_AHEAD)
    url = f"https://www.trumba.com/calendars/{web_name}.json"
    response = requests.get(
        url,
        params={"startdate": start.strftime("%Y%m%d"), "enddate": end.strftime("%Y%m%d")},
        timeout=FEED_TIMEOUT,
    )
    response.raise_for_status()
    events = response.json()
    if not isinstance(events, list):
        raise TypeError(f"Unexpected Trumba feed format from {url}")
    header = (
        f"## Trumba calendar \"{web_name}\" ({len(events)} events, "
        f"{start.isoformat()} to {end.isoformat()})\n\n"
        "This page embeds a Trumba calendar that loads its events with JavaScript. "
        "These events come from the calendar's public feed."
    )
    return "\n\n".join([header] + [_event_markdown(e) for e in events if isinstance(e, dict)])


def append_calendars(page_html: str, content: str) -> str:
    """Append the events of any Trumba calendars embedded in page_html to content."""
    sections = []
    for web_name in find_calendars(page_html):
        try:
            sections.append(calendar_markdown(web_name))
        except (requests.RequestException, ValueError, TypeError) as e:
            logger.warning("Trumba feed for %s failed: %s", web_name, e)
            sections.append(f"## Trumba calendar \"{web_name}\"\n\nCould not load the calendar feed: {e}")
    return "\n\n".join([content] + sections) if sections else content
