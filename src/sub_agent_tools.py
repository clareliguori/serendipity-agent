import logging
import os
import threading
import time

import boto3
from dotenv import load_dotenv
from mcp import StdioServerParameters, stdio_client
from strands.agent import Agent
from strands.models.bedrock import BedrockModel
from strands.tools import tool
from strands.tools.mcp import MCPClient
from strands.types.content import SystemContentBlock
from strands_tools import sleep

from . import url_queue
from .fetch_tool import fetch
from .serendipity_browser import SerendipityBrowser

load_dotenv()
logger = logging.getLogger(__name__)

# Create boto3 session with profile and region
boto_session = boto3.Session(
    region_name="us-west-2",
    # An empty SERENDIPITY_AWS_PROFILE uses the default credential chain (e.g. an ECS task role)
    profile_name=os.getenv("SERENDIPITY_AWS_PROFILE", "personal") or None
)

# Pause between URL processor runs, to stay under model and website rate limits
SECONDS_BETWEEN_URLS = 15
# A URL processor run that takes longer than this is abandoned and recorded as a
# problem, so one stuck page can't use up the whole run's time limit
URL_TIMEOUT_SECONDS = 10 * 60


def _read_script(name: str) -> str:
    path = os.path.join(os.path.dirname(__file__), "..", "agent_scripts", name)
    with open(path, "r") as f:
        return f.read()


def _model() -> BedrockModel:
    return BedrockModel(
        boto_session=boto_session,
        model_id="global.anthropic.claude-haiku-4-5-20251001-v1:0",
        temperature=0,
    )


# Queue tools. Agents change the URL queue only through these, so no agent can
# drop or overwrite another URL's entry. The URL processor's tools are created per
# URL by url_processor_tools.


@tool
def queue_website(url: str, notes: str = "") -> str:
    """Add a website from the parameters file to the URL queue.

    Args:
        url: The website URL, with any date query parameters already updated
        notes: The website's annotation text from the parameters file, copied in full
            (pagination notes, browser_required, rejection rules, etc.)
    """
    return url_queue.active().add(url, url_queue.PROVIDED, notes=notes)


@tool
def queue_search_result(url: str, query: str) -> str:
    """Add a URL found by web search to the URL queue. Duplicates and URLs past the
    search result limit are rejected, and the response says so.

    Args:
        url: The search result URL
        query: The search query that found it
    """
    return url_queue.active().add(url, url_queue.SEARCH, query=query)


def url_processor_tools(entry: url_queue.Entry) -> list:
    """Queue tools for one URL processor run, bound to the URL it is processing."""
    queue = url_queue.active()

    @tool
    def queue_discovered_url(url: str, notes: str = "") -> str:
        """Add a pagination or event detail URL found on the page being processed to the
        URL queue, for a later URL processor run. Do not fetch it yourself.

        Args:
            url: The discovered URL
            notes: Why it was queued, e.g. "page 2 of the events listing"
        """
        return queue.add(url, url_queue.DISCOVERED, notes=notes, from_url=entry.url)

    @tool
    def record_events(events_markdown: str) -> str:
        """Save relevant events found on the URL being processed. Call once with all of
        them, and only if there are any.

        Args:
            events_markdown: The events in markdown, one "### Event title" heading per event
                followed by its date, time, location, organizer, description, relevance, and source URL
        """
        return queue.record_events(entry, events_markdown)

    @tool
    def record_url_result(result: str, description: str = "", browser_required: bool = False) -> str:
        """Record the outcome for the URL being processed. Call exactly once, last.

        Args:
            result: "completed" if the page is a working events listing (even if no events
                matched), otherwise one problem type: fetch_failed, blocked, not_events_page,
                or no_event_details
            description: Required for a problem: a short description, e.g. "HTTP 404" or
                "Cloudflare challenge page"
            browser_required: True if browser_fetch was needed to get the page content
        """
        return queue.record_result(entry, result, description, browser_required)

    return [queue_discovered_url, record_events, record_url_result]


@tool
def run_local_search_agent(
    interests: str, local_area: str, start_date: str, end_date: str, max_urls_from_local_search: int = 5
) -> str:
    """Run the local search sub-agent to find events and add search result URLs to the queue."""
    queue = url_queue.active()
    queue.max_search_results = max_urls_from_local_search

    brave_mcp = MCPClient(
        lambda: stdio_client(
            StdioServerParameters(
                command="npx",
                args=["-y", "@brave/brave-search-mcp-server"],
                env={"BRAVE_API_KEY": os.getenv("BRAVE_API_KEY") or ""},
            )
        )
    )

    with brave_mcp:
        queued = "\n".join(f"- {e.url}" for e in queue.entries.values()) or "(none)"
        agent = Agent(
            name="LocalSearchAgent",
            system_prompt=_read_script("local-search.script.md"),
            model=_model(),
            tools=brave_mcp.list_tools_sync() + [queue_search_result],
        )

        prompt = f"""Search for local events and add the most relevant URLs to the queue.

Parameters:
- **interests**: {interests}
- **local_area**: {local_area}
- **start_date**: {start_date}
- **end_date**: {end_date}
- **max_urls_from_local_search**: {max_urls_from_local_search}

URLs already in the queue:
{queued}

Please execute the local search process and return only the count of URLs added."""

        try:
            agent(prompt)
        except Exception as e:
            logger.exception("Local search agent failed")
            return f"Error in local search agent: {e!s}"
    added = sum(1 for e in queue.entries.values() if e.source == url_queue.SEARCH)
    return f"{added} search result URL(s) in the queue"


def _process_url(entry: url_queue.Entry, browser_required: bool, interests: str,
                 local_area: str, start_date: str, end_date: str) -> None:
    browser = SerendipityBrowser()
    agent = Agent(
        name="URLProcessorAgent",
        system_prompt=[
            SystemContentBlock(text=_read_script("url-processor.script.md")),
            SystemContentBlock(cachePoint={"type": "default"}),
        ],
        model=_model(),
        tools=[sleep, browser.browser_fetch, fetch, *url_processor_tools(entry)],
    )

    prompt = f"""Process the provided URL and extract events.

Parameters:
- **url**: {entry.url}
- **url_notes**: {entry.notes or "(none)"}
- **browser_required**: {str(browser_required).lower()}
- **interests**: {interests}
- **local_area**: {local_area}
- **start_date**: {start_date}
- **end_date**: {end_date}

Please execute the URL processing and return only a summary count of events found."""
    agent(prompt)


@tool
def process_pending_urls(interests: str, local_area: str, start_date: str, end_date: str) -> str:
    """Process every pending URL in the queue with the URL processor sub-agent, one at a
    time, including URLs discovered along the way. Returns summary counts."""
    queue = url_queue.active()
    first = True
    while (entry := queue.next_pending()) is not None:
        if not first:
            time.sleep(SECONDS_BETWEEN_URLS)
        first = False
        browser_required = queue.needs_browser(entry)
        queue.start(entry)
        errors: list[str] = []

        def run(entry=entry, browser_required=browser_required, errors=errors):
            try:
                _process_url(entry, browser_required, interests, local_area, start_date, end_date)
            except Exception as e:
                logger.exception("URL processor failed for %s", entry.url)
                errors.append(f"{type(e).__name__}: {e}")

        # A daemon thread, because a stuck processor can't be interrupted. It is
        # abandoned on timeout, and the process exits without waiting for it.
        worker = threading.Thread(target=run, name=f"url-processor-{entry.url}", daemon=True)
        worker.start()
        worker.join(URL_TIMEOUT_SECONDS)
        if worker.is_alive():
            logger.error("URL processor timed out for %s", entry.url)
            queue.finish(entry, error=f"the URL processor did not finish within {URL_TIMEOUT_SECONDS // 60} minutes")
        else:
            queue.finish(entry, error=errors[0] if errors else None)
    c = queue.counts()
    return f"Processed {c['completed'] + c['problems']} URL(s): {c['completed']} completed, {c['problems']} with problems, {c['events']} event(s) recorded"
