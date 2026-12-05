"""
Simple fetch tool wrapping strands_tools.http_request.
"""

import logging
import subprocess
from strands import tool
import strands_tools.http_request as _http_request_module
from strands_tools.http_request import http_request
from strands_tools.http_request import extract_content_from_html as http_request_markdown
from .trumba import append_calendars
from typing import Dict, Any
import markdownify
import readabilipy.simple_json

from . import readability_timeout  # noqa: F401  (limits readabilipy's Node subprocess)

logger = logging.getLogger(__name__)

# http_request calls requests without a timeout, so a server that accepts the
# connection but never responds hangs the whole agent run. Give every session
# it creates a default (connect, read) timeout in seconds.
FETCH_TIMEOUT = (10, 30)
_original_create_session = _http_request_module.create_session


def _create_session_with_timeout(config):
    session = _original_create_session(config)
    original_request = session.request

    def request_with_timeout(*args, **kwargs):
        kwargs.setdefault("timeout", FETCH_TIMEOUT)
        return original_request(*args, **kwargs)

    session.request = request_with_timeout
    return session


_http_request_module.create_session = _create_session_with_timeout


def extract_content_from_html(html: str) -> str:
    """Extract and convert HTML content to Markdown format."""
    # Try readability first for article-style content
    try:
        ret = readabilipy.simple_json.simple_json_from_html_string(
            html, use_readability=True
        )
    except (subprocess.SubprocessError, OSError) as e:
        # Includes the time limit set in readability_timeout; fall back to plain conversion
        logger.warning("Readability failed, converting the full page instead: %s", e)
        ret = {"content": None}

    # If readability extracted content, use it
    if ret["content"]:
        content = markdownify.markdownify(
            ret["content"],
            heading_style=markdownify.ATX,
        )
        # Check if content is suspiciously short (< 1000 chars) - might have stripped important content
        if len(content) > 1000:
            return content
    
    # Fall back to converting full HTML without readability
    # This preserves event listings, tables, and other structured content
    content = markdownify.markdownify(
        html,
        heading_style=markdownify.ATX,
        # markdownify already drops <script> and <style> contents. Listing them in strip
        # would remove only their tags and keep their contents, e.g. megabytes of inline CSS.
        strip=['nav', 'footer', 'noscript', 'iframe']
    )
    return content


@tool
def fetch(url: str, convert_to_markdown: bool = True) -> Dict[str, Any]:
    """
    Fetch a URL and optionally convert to markdown.
    
    Args:
        url: URL to fetch
        convert_to_markdown: Convert HTML to markdown (default: True)
    
    Returns:
        Dict with status and content
    """
    # Call http_request tool with GET method and User-Agent header
    # http_request expects a ToolUse dict with input
    tool_use = {
        "input": {
            "method": "GET",
            "url": url,
            "headers": {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
            },
            # Get raw HTML so embedded calendars can be detected, then convert below
            "convert_to_markdown": False
        }
    }
    
    result = http_request(tool_use)
    
    # http_request returns a ToolResult with status and content
    # Extract the body from the content array
    if result.get("status") == "success":
        content_items = result.get("content", [])
        # Find the body content (it's in the item with "Body:" prefix)
        body = ""
        for item in content_items:
            text = item.get("text", "")
            if text.startswith("Body: "):
                body = text[6:]  # Remove "Body: " prefix
                break
        
        if convert_to_markdown:
            raw_html = body
            # Same conversion http_request does with convert_to_markdown=True
            if "<html" in body[:100].lower() or "<!doctype html" in body[:100].lower() or "<body" in body.lower():
                body = http_request_markdown(body)
            body = append_calendars(raw_html, body)
        
        return {
            "status": "success",
            "content": [{"text": f"Contents of {url}:\n{body}"}]
        }
    else:
        return result
