# Serendipity Agent

AI agent that finds events, classes, workshops that you might find interesting based on your hobbies and interests.

## Features

- Scans specified websites for events, classes, and workshops
- Performs web searches using Brave API for local events
- Filters results based on your interests and related activities
- Handles pagination and date filtering (configurable date range)
- Reads events from embedded Trumba calendars through Trumba's public JSON feed, since those calendars load their events with JavaScript
- Generates curated markdown reports with event details
- Modular architecture prevents context overflow issues

## Architecture

The serendipity agent uses a modular sub-agent architecture to prevent context overflow:

- **Main Orchestrator** (`serendipity_agent.py`) - Coordinates the overall process
- **Local Search Sub-Agent** - Handles Brave API searches and adds search results to the URL queue
- **URL Processor Sub-Agent** - Processes one URL from the queue and records its events and outcome

The URL queue and the discovered events are managed in code (`src/url_queue.py`). Agents change them only through tools that each touch one URL, so no agent can drop or overwrite another URL's entry. Code also writes two markdown files to the output directory after every change, for inspecting a run:

- **Queue file** (`url-queue.md`): every URL to scan, with its source and outcome
- **Events file** (`events-found.md`): the events discovered so far

### Main orchestrator

This agent manages the overall workflow while delegating intensive operations to specialized agents.

The main orchestrator will generally follow these steps:

1. Extract websites, interests, and local area from the parameters file. Determine the date range.
2. Add each configured website to the queue, updating date query parameters where its notes ask for it.
3. Run the local search sub-agent to add search results to the queue.
4. Call a tool that runs the URL processor sub-agent on each queued URL, one at a time, until the queue is empty. This loop runs in code.
5. Generate a final markdown report describing the discovered events.

After the orchestrator finishes, code appends a "URL Problems" section to the report, built from the queue. It lists every URL that failed, was blocked, wasn't an events page, had no extractable event details, or ended without a recorded result, and any configured website that was never added to the queue.

### Local search sub-agent

This agent performs targeted web searches for local events and adds relevant URLs to the queue.
It focuses on finding specific upcoming events with dates rather than general venues.

The local search agent will generally follow these steps:

1. Generate targeted search queries for each interest described in the parameters.
2. Perform web searches using Brave and collect relevant URLs.
3. Add the most relevant URLs to the queue. The queue rejects duplicates and enforces the search result limit.

### URL processor sub-agent

This agent processes a given URL and extracts event content.

The URL processor agent will generally follow these steps:

1. Fetch the contents of the URL, using a browser if the URL or another page on its site needed one.
2. Extract event details and dates from the content.
3. Determine if the found events match provided interests, date range, and local area.
4. Record relevant events, and queue any pagination or event detail links it found.
5. Record the URL's outcome: completed, or the problem it hit. If it records no outcome, code records one for it.

## Setup

### 1. Create Virtual Environment (Recommended)

```bash
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate
```

### 2. Install Dependencies

```bash
pip install -r requirements.txt
playwright install chromium
```

### 3. Configure AWS Credentials

The agent uses Amazon Bedrock with Claude Haiku 4.5 (global cross-region inference). Configure AWS credentials:

```bash
aws configure --profile personal
```

Or set environment variables:

```bash
export AWS_ACCESS_KEY_ID=your_access_key
export AWS_SECRET_ACCESS_KEY=your_secret_key
export AWS_DEFAULT_REGION=us-west-2
```

**Note:** Ensure you have access to the `global.anthropic.claude-haiku-4-5-20251001-v1:0` model in Amazon Bedrock.

### 4. Configure Parameters

Copy and edit the environment file:

```bash
cp .env.template .env
```

Edit `.env` file:

```bash
BRAVE_API_KEY=your_brave_api_key_here
PARAMETERS_FILE=./serendipity-parameters.md
OUTPUT_DIRECTORY=./results
```

**Note:** The agent uses the `personal` AWS CLI profile by default. Set `SERENDIPITY_AWS_PROFILE` to use another profile, or to an empty string to use the default credential chain.

**Note:** If running in Docker, WSL, or other environments that require `--no-sandbox`, uncomment this line in `.env`:
```bash
PLAYWRIGHT_CHROMIUM_ARGS=--no-sandbox
```

Copy and edit the example parameters file:

```bash
cp serendipity-parameters-example.md serendipity-parameters.md
```

Edit `serendipity-parameters.md`:

```markdown
# Serendipity Parameters

## Websites

- https://your-community-center.com/events
- https://local-library.org/calendar

## Interests

- photography
- cooking
- hiking

## Local Area

Your City, State
```

## Usage

```bash
# Use default parameters file and auto-generated results filename
python serendipity_agent.py

# Use custom parameters file
python serendipity_agent.py my-custom-parameters.md

# Use custom parameters file and custom results filename
python serendipity_agent.py my-custom-parameters.md results/my-results.md
```

## Running on a schedule in AWS

The `infra/` directory has a CDK app that runs each report on its own schedule as an ECS Fargate task and emails the results through Amazon SES.

- EventBridge Scheduler starts one Fargate task per report. Cron can't express "every N weeks", so the schedule fires weekly and the container exits early on off weeks.
- The container (`Dockerfile`, entrypoint `cloud/run_report.py`) downloads the report's parameters file from S3, runs the agent with Chromium in headed mode on a virtual display (some sites block headless Chromium), and emails the report as HTML with no attachments. If the run fails or exceeds 90 minutes, it sends a failure email instead, which includes the URL queue so you can see which URL it was processing.
- The Brave API key is stored in Secrets Manager and injected into the container as `BRAVE_API_KEY`.
- Tasks run in the default VPC's public subnets with a public IP and a security group with no inbound rules, which avoids the cost of a NAT gateway.
- Each report's task role can read only that report's parameters file, invoke the Claude Haiku 4.5 model, and send email from the configured SES identity.

Each report ends with the "URL Problems" section described in [Architecture](#architecture), so you know which websites in your parameters file need updating.

### Deploy

Account details (account ID, bucket, email address) live in `infra/config.json`, which is gitignored. Start from the example:

```bash
cd infra
cp config.example.json config.json   # then edit
npm install
AWS_PROFILE=personal npx cdk bootstrap   # once per account/region
AWS_PROFILE=personal npx cdk deploy
```

In `config.json`, `parametersPrefix` is the S3 key prefix of the folder that holds the parameters files. Each report's `schedule.startDate` must fall on its `dayOfWeek`. Stagger report times so that concurrent runs don't hit Brave Search API rate limits.

After the first deploy:

1. Click the verification link SES emails to `emailAddress`. Until then, sends fail. An SES account in sandbox mode can still send to its own verified address.
2. Add the three CNAME records from the `DkimRecord1` to `DkimRecord3` stack outputs to the DNS for your email address's domain. SES then signs the emails with DKIM as your domain. Without them, Gmail warns that a message sent from your own address may be impersonating you. Adding a DMARC record (`TXT _dmarc` with `v=DMARC1; p=none;`) is also recommended.
3. Store the Brave API key in the secret named by the `BraveApiKeySecretArn` stack output:

   ```bash
   aws --profile personal secretsmanager put-secret-value \
     --secret-id <BraveApiKeySecretArn> --secret-string "$BRAVE_API_KEY"
   ```

### Run a report now

Set `FORCE_RUN=true` to skip the every-N-weeks check. Use the `ClusterName`, `SubnetIds`, and `SecurityGroupId` stack outputs:

```bash
aws --profile personal ecs run-task \
  --cluster <ClusterName> --task-definition serendipity-BI --launch-type FARGATE \
  --network-configuration 'awsvpcConfiguration={subnets=[<SubnetIds>],securityGroups=[<SecurityGroupId>],assignPublicIp=ENABLED}' \
  --overrides '{"containerOverrides":[{"name":"agent","environment":[{"name":"FORCE_RUN","value":"true"}]}]}'
```

Logs are in the CloudWatch log group named by the `LogGroupName` stack output, with one stream prefix per report.

### Test the infrastructure

```bash
cd infra
npm run lint && npm run build && npm test
```

Run the Python unit tests:

```bash
pip install pytest
python -m pytest tests
```

## File Structure

- `serendipity_agent.py` - Main entry point
- `src/orchestrator_agent.py` - Main orchestrator implementation
- `src/sub_agent_tools.py` - Sub-agent tool wrappers
- `src/url_queue.py` - URL queue and event store shared by the agents
- `src/trumba.py` - Expands embedded Trumba calendars into event listings
- `agent_scripts/serendipity-main.script.md` - Main orchestrator script
- `agent_scripts/local-search.script.md` - Local search sub-agent script
- `agent_scripts/url-processor.script.md` - URL processor sub-agent script
- `cloud/run_report.py` - Container entrypoint for scheduled runs in AWS
- `cloud/entrypoint.sh` - Starts a virtual display so Chromium can run headed in the container
- `Dockerfile` - Container image for scheduled runs in AWS
- `infra/` - CDK app that deploys the scheduled runs

## Output

Results are saved as `serendipity-results-yyyy-mm-dd.md` with:

- Summary of events found by interest category
- Events organized chronologically
- Event details including title, date, location, description, and relevance

## Requirements

- Python 3.10+
- AWS account with Amazon Bedrock access
- Brave Search API key
