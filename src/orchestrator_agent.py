#!/usr/bin/env python3

import os
from datetime import date
from pathlib import Path

import boto3
from dotenv import load_dotenv
from mcp import StdioServerParameters, stdio_client
from strands.agent import Agent
from strands.models.bedrock import BedrockModel
from strands.tools.mcp import MCPClient
from strands.types.content import SystemContentBlock
from strands_tools import current_time, sleep

from . import url_queue
from .sub_agent_tools import process_pending_urls, queue_website, run_local_search_agent


def main(parameters_file_arg=None, results_file_arg=None):
    load_dotenv()
    
    # Create boto3 session with profile and region
    boto_session = boto3.Session(
        region_name="us-west-2",
        # An empty SERENDIPITY_AWS_PROFILE uses the default credential chain (e.g. an ECS task role)
        profile_name=os.getenv("SERENDIPITY_AWS_PROFILE", "personal") or None
    )

    parameters_file = parameters_file_arg or os.getenv("PARAMETERS_FILE")
    if not parameters_file:
        raise ValueError(
            "Parameters file must be provided via command line argument or PARAMETERS_FILE environment variable"
        )

    output_directory = os.path.expanduser(os.getenv("OUTPUT_DIRECTORY", "./results"))

    # Get absolute paths for MCP filesystem server allowed directories
    abs_output_dir = os.path.abspath(output_directory)
    abs_params_dir = os.path.abspath(os.path.dirname(parameters_file))
    abs_results_dir = abs_output_dir
    if results_file_arg:
        abs_results_dir = os.path.abspath(os.path.dirname(results_file_arg))

    # De-duplicate allowed directories
    allowed_dirs = list(
        dict.fromkeys([abs_output_dir, abs_params_dir, abs_results_dir])
    )

    # Create MCP filesystem client with allowed directories
    filesystem_mcp = MCPClient(
        lambda: stdio_client(
            StdioServerParameters(
                command="npx",
                args=["-y", "@modelcontextprotocol/server-filesystem"] + allowed_dirs,
            )
        )
    )

    # Absolute paths, because the filesystem MCP server only accepts paths inside its allowed directories
    results_file = os.path.abspath(results_file_arg or os.path.join(
        output_directory, f"serendipity-results-{date.today().isoformat()}.md"
    ))
    os.makedirs(os.path.dirname(results_file), exist_ok=True)
    events_file = os.path.join(abs_output_dir, "events-found.md")
    # Replaces any queue and events files left by a previous run
    queue = url_queue.start_run(
        Path(abs_output_dir, "url-queue.md"), Path(events_file), max_search_results=5
    )

    script_path = os.path.join(
        os.path.dirname(__file__), "..", "agent_scripts", "serendipity-main.script.md"
    )
    with open(script_path, "r") as f:
        script_content = f.read()

    bedrock_model = BedrockModel(
        model_id="global.anthropic.claude-haiku-4-5-20251001-v1:0",
        boto_session=boto_session,
        temperature=0,
    )

    # Use context manager for proper MCP lifecycle management
    with filesystem_mcp:
        tools = filesystem_mcp.list_tools_sync() + [
            current_time,
            sleep,
            queue_website,
            run_local_search_agent,
            process_pending_urls,
        ]

        agent = Agent(
            name="SerendipityOrchestrator",
            system_prompt=[
                SystemContentBlock(text=script_content),
                SystemContentBlock(cachePoint={"type": "default"}),
            ],
            model=bedrock_model,
            tools=tools,
        )

        initial_prompt = f"""Orchestrate the serendipity event finding process using sub-agents.

Parameters:
- **parameters_file**: {parameters_file}
- **events_file**: {events_file}
- **results_file**: {results_file}

Please coordinate the sub-agents to find and compile interesting events."""

        try:
            result = agent(initial_prompt)
            print(result)
        except KeyboardInterrupt:
            print("\nOperation cancelled by user")
            return

    # The URL Problems section comes from the queue, not the agent, so no URL can go missing from it
    with open(parameters_file, "r", encoding="utf-8") as f:
        problems = queue.problems_markdown(f.read())
    report = Path(results_file).read_text(encoding="utf-8") if os.path.exists(results_file) else ""
    if not report.strip():
        raise RuntimeError(f"The agent did not write the results file {results_file}")
    Path(results_file).write_text(f"{report.rstrip()}\n\n{problems}", encoding="utf-8")
    return results_file


if __name__ == "__main__":
    main()
