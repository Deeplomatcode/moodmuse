# MoodMuse

Type a short mood or scene and get an original poem with a matching AI-generated image. Every night, MoodMuse also invents a mood of its own and adds it to a public Dream Journal.

Built for the AWS Builder Center Weekend Creative Challenge (August 2026).

- **Live app:** https://main.d3by0u4ajkuhk0.amplifyapp.com
- **Build story:** [ARTICLE.md](ARTICLE.md)

## Architecture

```
Browser (AWS Amplify Hosting, HTTPS)
   │
   ├── POST /generate ─┐
   └── GET  /journal ──┤
                       ▼
             API Gateway HTTP API
                       │
   ┌───────────────────┴───────────────────┐
   ▼                                       ▼
moodmuse-generate                     moodmuse-journal
 ├─ Nova Micro → poem                  └─ reads S3 journal/, returns
 └─ Stability control-sketch → image      1-hour presigned image URLs

EventBridge Scheduler (nightly, 03:00 UTC)
   ▼
moodmuse-dreamer
 ├─ reads past moods from S3 journal/
 ├─ asks Nova Micro for a new one, and stops before paying for an image
 │  if it can't find an unused mood
 └─ writes the poem and image to S3 journal/
```

The three Lambda functions run Python 3.12 in `us-east-1`, each with its own IAM role. The journal role can only read.

`/generate` returns its image as base64 and stores nothing. Dream Journal images are stored in S3, and the journal keeps the newest 30 entries.

## Run it locally

No AWS account or packages are needed. `MOCK_MODE` is on by default and returns sample data.

1. In `frontend/index.html`, set `API_URL` to `http://localhost:8000/generate`. Don't commit this change.
2. Start the server:

   ```bash
   python3 lambda/local_server.py
   ```

3. Open `frontend/index.html` in a browser.

The local server only covers `/generate`, so the Dream Journal stays hidden.

## Deploy

You need the AWS CLI signed in to the target account, plus `zip`. Run everything from the repository root. The scripts fill in your account ID, and each can be run again safely.

| Step | Command | What it does |
|---|---|---|
| 1 | `./deploy-stage1.sh` | Deploys `moodmuse-generate` and its role |
| 2 | `./deploy-stage2.sh` | Creates the HTTP API, the `/generate` routes and a throttle |
| 3 | `./deploy-stage4.sh` | Creates the S3 bucket that holds the journal, plus a basic HTTP copy of the site |
| 4 | `./deploy-dreamer.sh` | Deploys `moodmuse-dreamer` |
| 5 | `./deploy-journal.sh` | Deploys `moodmuse-journal` |

Some steps are manual:

- **After step 1:** set `MOCK_MODE=false` on `moodmuse-generate`, or it returns sample data.
- **After step 2:** put the printed URL in `API_URL` in `frontend/index.html`.
- **After step 4:** create a nightly EventBridge schedule for `moodmuse-dreamer`. Its role uses `iam/scheduler-trust-policy.json` and `iam/scheduler-invoke-policy.json`; replace `__ACCOUNT_ID__` in the second file first.
- **After step 5:** add `GET /journal` and `OPTIONS /journal` routes to the HTTP API, and allow it to invoke `moodmuse-journal`.
- **Hosting:** connect the repository to AWS Amplify Hosting and serve `frontend/`. Amplify redeploys on every push to `main`.

Don't turn on CORS in API Gateway. The Lambda functions already send those headers, and browsers reject duplicates.

## Costs

Bedrock is the main cost. These were the prices at build time (August 2026), so check current pricing.

- **Poem:** about $0.0001 each
- **Image:** about $0.07 each, so the nightly dream costs about $2 a month

`/generate` is public and has no sign-in. The throttle slows abuse but doesn't cap spending, so set an AWS Budgets alert too.

## Key decisions

| Decision | Why |
|---|---|
| Stability control-sketch for images | Nova Canvas was blocked for new accounts and Titan Image Generator was retired. A plain grey seed image with a low `control_strength` lets the text prompt lead. |
| Marketplace permissions in IAM | Stability models on Bedrock need an AWS Marketplace subscription. |
| Any-region ARN for the Stability model | The `us.` inference profile can route requests to other US regions. |
| 29-second Lambda timeout | API Gateway HTTP APIs stop waiting at 30 seconds. |
| 512×512 seed image | The output matches the seed's size, which keeps responses small and fast. |
| Plain JavaScript, no framework | There is no build step. |

## Files

```
frontend/index.html        The whole interface
lambda/handler.py          POST /generate
lambda/journal.py          GET /journal
lambda/dreamer.py          Nightly dream agent
lambda/moodmuse_core.py    Shared Bedrock calls
lambda/local_server.py     Local development server
lambda/test_event.json     Sample event for the Lambda console
iam/                       Role and permission policies
deploy-*.sh                Deployment scripts
.kiro/specs/               Original specs, kept as a historical record
```
