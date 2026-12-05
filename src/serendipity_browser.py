"""
Custom browser tool for serendipity agent with modified wait strategy.
"""

import asyncio
import logging
import os
import subprocess
from typing import Any, Dict

import nest_asyncio
import markdownify
import readabilipy.simple_json

from . import readability_timeout  # noqa: F401  (limits readabilipy's Node subprocess)
from playwright.async_api import Playwright, async_playwright
from strands import tool

from .trumba import append_calendars

logger = logging.getLogger(__name__)

# Limit for launching the browser, loading the page, and reading its content, not
# counting wait_seconds
BROWSER_TIMEOUT_SECONDS = 90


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


class SerendipityBrowser:
    """Custom browser tool with domcontentloaded wait strategy."""
    
    def __init__(self):
        self._playwright: Playwright | None = None
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        nest_asyncio.apply()
    
    @tool
    def browser_fetch(
        self,
        url: str,
        raw: bool = False,
        wait_seconds: int = 10
    ) -> Dict[str, Any]:
        """
        Fetch a URL using a browser with JavaScript support and optionally extract contents as markdown.
        
        This tool uses a real browser to handle JavaScript-heavy pages that don't work with regular fetch.
        
        Args:
            url: URL to fetch
            raw: Get actual HTML content without simplification to markdown (default: False)
            wait_seconds: Seconds to wait after page load for JavaScript to execute (default: 10)
        
        Returns:
            Dict with status and content
        """
        return self._execute_async(self._fetch(url, raw, wait_seconds))
    
    async def _fetch(self, url: str, raw: bool, wait_seconds: int) -> Dict[str, Any]:
        """Fetch URL with browser."""
        browser = None

        async def load_page() -> str:
            nonlocal browser
            # Start playwright if needed
            if not self._playwright:
                self._playwright = await async_playwright().start()
            
            # Get launch args from environment
            launch_args = os.getenv("PLAYWRIGHT_CHROMIUM_ARGS", "").split()
            
            # Launch browser
            browser = await self._playwright.chromium.launch(
                headless=os.getenv("STRANDS_BROWSER_HEADLESS", "false").lower() == "true",
                args=launch_args if launch_args else None
            )
            
            context = await browser.new_context()
            page = await context.new_page()
            
            # Navigate with domcontentloaded
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            
            # Wait for JavaScript
            await asyncio.sleep(wait_seconds)
            
            # Get HTML
            html = await page.content()

            # Close browser
            await browser.close()
            browser = None
            return html

        try:
            # A page or browser can hang outside goto's own timeout, which would stall the whole run
            html = await asyncio.wait_for(
                load_page(), timeout=BROWSER_TIMEOUT_SECONDS + wait_seconds
            )

            # Convert to markdown unless raw requested
            if raw:
                content = html
            else:
                content = append_calendars(html, extract_content_from_html(html))
            
            return {
                "status": "success",
                "content": [{"text": f"Contents of {url}:\n{content}"}]
            }
            
        except Exception as e:
            if isinstance(e, asyncio.TimeoutError):
                e = TimeoutError(f"the page took longer than {BROWSER_TIMEOUT_SECONDS + wait_seconds} seconds to load")
            logger.error(f"Browser fetch failed: {e}")
            if browser:
                try:
                    await asyncio.wait_for(browser.close(), timeout=15)
                except Exception:
                    pass
            return {
                "status": "error",
                "content": [{"text": f"Error: {str(e)}"}]
            }
    
    def _execute_async(self, coro) -> Any:
        """Execute async coroutine in event loop."""
        return self._loop.run_until_complete(coro)
    
    async def cleanup(self):
        """Cleanup playwright."""
        if self._playwright:
            try:
                await self._playwright.stop()
            except:
                pass
            self._playwright = None
    
    def __del__(self):
        """Cleanup on destruction."""
        try:
            self._execute_async(self.cleanup())
        except:
            pass
