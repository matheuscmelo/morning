# Morning Tea - Architecture Summary

## Overview

Morning Tea is an AI-powered assistant that aggregates data from work tools (email, calendar, Slack, Jira) and delivers a personalized daily briefing via Telegram or WhatsApp.

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                              MORNING TEA                                    │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                              │
│   ┌──────────────┐     ┌──────────────┐     ┌──────────────┐                │
│   │   Telegram   │     │   WhatsApp   │     │   Webhooks   │                │
│   │     Bot      │     │   (Pro)      │     │  (Incoming)  │                │
│   └──────┬───────┘     └──────┬───────┘     └──────┬───────┘                │
│          │                    │                    │                        │
│          └────────────────────┼────────────────────┘                        │
│                               ▼                                              │
│   ┌─────────────────────────────────────────────────────────────────────┐   │
│   │                      FastAPI Backend                                 │   │
│   │  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐  ┌────────────┐  │   │
│   │  │   OAuth     │  │  Telegram   │  │  Webhooks   │  │   Health   │  │   │
│   │  │  Endpoints  │  │  Handler    │  │  Handler    │  │   Check    │  │   │
│   │  └─────────────┘  └─────────────┘  └─────────────┘  └────────────┘  │   │
│   └─────────────────────────────────────────────────────────────────────┘   │
│                               │                                              │
│          ┌────────────────────┼────────────────────┐                        │
│          ▼                    ▼                    ▼                        │
│   ┌─────────────┐     ┌─────────────────┐   ┌─────────────┐                │
│   │   Redis     │     │   PostgreSQL    │   │  AI Agent   │                │
│   │  - Queues   │     │   - Users       │   │  - Briefing │                │
│   │  - Rate Lim │     │   - Integrations│   │  - Chat     │                │
│   │  - Cooldown │     │   - Snapshots   │   │  - Rules    │                │
│   │  - Sessions │     │   - Rules       │   │             │                │
│   └─────────────┘     └─────────────────┘   └─────────────┘                │
│                               │                                              │
│   ┌─────────────────────────────────────────────────────────────────────┐   │
│   │                    Integration Layer                                 │   │
│   │  ┌─────────┐  ┌─────────┐  ┌─────────┐  ┌─────────┐                 │   │
│   │  │ Google  │  │ Google  │  │  Slack  │  │  Jira   │                 │   │
│   │  │Calendar │  │  Gmail  │  │         │  │         │                 │   │
│   │  └─────────┘  └─────────┘  └─────────┘  └─────────┘                 │   │
│   └─────────────────────────────────────────────────────────────────────┘   │
│                                                                              │
│   ┌─────────────────────────────────────────────────────────────────────┐   │
│   │                    Background Workers                                │   │
│   │  ┌──────────────────┐        ┌──────────────────┐                   │   │
│   │  │    Scheduler     │        │   Live Mode      │                   │   │
│   │  │  (Briefings)     │        │   (Alerts)       │                   │   │
│   │  └──────────────────┘        └──────────────────┘                   │   │
│   └─────────────────────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────────────────────┘
```

## Key Design Decisions

### 1. Telegram-First, No Web UI
- Primary interaction via Telegram bot commands and chat
- OAuth callbacks are the only web endpoints exposed to users
- Simplifies deployment and reduces attack surface
- WhatsApp as Pro-only secondary channel

### 2. Stateless AI Agent
- AI Agent receives all context per request (snapshot, rules, preferences)
- No conversation state stored in the agent
- Conversation history managed in Redis with TTL
- Enables horizontal scaling of AI calls

### 3. Structured Rules (Not Plain Text)
- User preferences extracted via LLM into structured JSON
- Rules stored with typed conditions and actions
- Applied deterministically during scoring (no LLM at runtime)
- Enables debugging, editing, and consistent behavior

### 4. Normalized Data Schema
- All integration data converted to `NormalizedItem` format
- Source-agnostic scoring and prioritization
- Single unified model for AI processing
- Simplifies rule application across sources

### 5. Redis for Transient State
- Job queues for briefings and live events
- Rate limiting per user/action
- Deduplication to prevent spam
- Cooldown timers between alerts
- Session state for chat context

## Data Models

| Model | Purpose |
|-------|---------|
| `User` | Core user entity with tier, delivery preferences, schedule |
| `Integration` | Connected service (Google, Slack, Jira) |
| `OAuthToken` | OAuth credentials (encrypted at rest in production) |
| `DailySnapshot` | Daily snapshot with raw data and generated briefing |
| `NormalizedItem` | Unified item from any source |
| `Rule` | User-defined customization rule (Pro) |
| `Preference` | Key-value preferences |
| `EventLog` | Audit log for debugging |

## System Flows

### Daily Briefing Flow
```
1. Scheduler checks for due briefings (every 60s)
2. For each user: fetch data from all active integrations
3. Normalize items to unified schema
4. Apply user rules (filter, boost, reduce priority)
5. Score and rank items
6. Send to AI Agent for summarization
7. Render as Telegram/WhatsApp message
8. Store snapshot for chat interactions
9. Schedule next briefing
```

### Chat Interaction Flow
```
1. User sends message via Telegram
2. Load today's snapshot (NO external API calls)
3. Load conversation history from Redis
4. Send to AI Agent with context
5. If user expresses preference → extract rule (Pro)
6. Return response
```

### Live Mode Flow (Pro)
```
1. Polling loop checks integrations every 5 minutes
2. Events also arrive via webhooks (real-time)
3. Events queued in Redis
4. Worker processes queue:
   - Check deduplication
   - Check cooldown
   - Check rate limit
   - Check quiet hours
   - Generate alert via AI
   - Send notification
```

## Redis Key Patterns

| Pattern | Purpose | TTL |
|---------|---------|-----|
| `queue:briefing:{user_id}` | Briefing job queue | - |
| `queue:live:{user_id}` | Live mode event queue | 24h |
| `rate:{user_id}:{action}` | Rate limiting counter | 60s |
| `dedup:{user_id}:{hash}` | Deduplication | 1h |
| `cooldown:{user_id}:{type}` | Alert cooldown | 30m |
| `session:{chat_id}` | Chat session state | 1h |
| `oauth_state:{state}` | OAuth flow state | 10m |

## API Endpoints

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/` | GET | Landing page / API info |
| `/health` | GET | Basic health check |
| `/health/detailed` | GET | Health with dependency status |
| `/api/v1/oauth/google/authorize` | GET | Start Google OAuth |
| `/api/v1/oauth/google/callback` | GET | Google OAuth callback |
| `/api/v1/oauth/slack/authorize` | GET | Start Slack OAuth |
| `/api/v1/oauth/slack/callback` | GET | Slack OAuth callback |
| `/api/v1/oauth/jira/authorize` | GET | Start Jira OAuth |
| `/api/v1/oauth/jira/callback` | GET | Jira OAuth callback |
| `/api/v1/telegram/webhook` | POST | Telegram bot webhook |
| `/api/v1/webhooks/whatsapp` | GET/POST | WhatsApp webhook |
| `/api/v1/webhooks/slack/events` | POST | Slack events API |
| `/api/v1/webhooks/jira` | POST | Jira webhooks |
| `/api/v1/webhooks/google/calendar` | POST | Google Calendar push |

## Pricing Logic

| Feature | Free | Pro ($6.99/mo) |
|---------|------|----------------|
| Integrations | 2 | Unlimited |
| Daily Briefing | ✅ | ✅ |
| Chat | ✅ | ✅ |
| Custom Rules | ❌ | ✅ |
| Live Mode | ❌ | ✅ |
| WhatsApp | ❌ | ✅ |

## Example Outputs

### Daily Briefing (Telegram)
```
*Good morning! Here's your briefing for January 21* ☕

📋 You have 3 meetings and 5 action items today.

🔴 *Priority Items*
  🔴 [PROJ-123] Fix production bug
      _Critical priority, due in 2 hours_
  🟠 Respond to Sarah's email
      _Re: Q1 Budget Review_

📅 *Today's Meetings*
  🟡 10:00 - Team Standup (15 min)
  🟠 14:00 - Client Review (1 hour)
      _With: client@acme.com_
  🟡 16:00 - 1:1 with Manager

⚠️ *Alerts:*
  • Calendar conflict at 14:00
  • 2 overdue Jira tickets

📅 3 meetings | ✅ 5 action items

_Focus on the production bug first. You've got this!_
```

### Live Mode Alert
```
🚨 Meeting in 10 minutes!

📅 Client Review with client@acme.com
📍 Conference Room A / Zoom link attached

💡 Open the meeting doc now to prepare
```

## Trade-offs

1. **No Real-time Updates in Chat**
   - Chat uses daily snapshot, not live data
   - Simpler, cheaper, faster responses
   - Users can request `/briefing` for fresh data

2. **Polling vs Pure Webhooks for Live Mode**
   - Hybrid approach: webhooks where available + polling fallback
   - More reliable, handles webhook failures
   - Slightly higher API usage

3. **Single LLM Provider**
   - Provider-agnostic interface allows switching
   - No multi-provider fallback (would add complexity)
   - Can extend later if needed

4. **No Token Encryption in MVP**
   - OAuth tokens stored as-is
   - Production should add encryption layer
   - Marked in code for future implementation

## MVP vs V1 Roadmap

### MVP (Current)
- [x] Telegram bot with onboarding
- [x] Google Calendar/Gmail integration
- [x] Slack integration
- [x] Jira integration
- [x] Daily briefing generation
- [x] Chat interaction
- [x] Rule extraction (Pro)
- [x] Live Mode (Pro)
- [x] Feature flags

### V1 Additions
- [ ] Stripe/Paddle payment integration
- [ ] Token encryption at rest
- [ ] Briefing history and trends
- [ ] Multiple workspace support (Slack)
- [ ] Microsoft 365 integration
- [ ] Notion integration
- [ ] Push notification optimization
- [ ] User analytics dashboard (admin)

## Running Locally

```bash
# Start dependencies
docker-compose up -d db redis

# Install Python dependencies
pip install -r requirements.txt

# Copy environment file
cp .env.example .env
# Edit .env with your credentials

# Run migrations
alembic upgrade head

# Start API server
uvicorn app.main:app --reload

# In another terminal, start worker
python -m app.worker
```

## Deployment (Cloud Run)

```bash
# Build and push
docker build -t gcr.io/PROJECT/morning-tea .
docker push gcr.io/PROJECT/morning-tea

# Deploy API
gcloud run deploy morning-tea-api \
  --image gcr.io/PROJECT/morning-tea \
  --platform managed \
  --allow-unauthenticated

# Deploy Worker (separate service)
gcloud run deploy morning-tea-worker \
  --image gcr.io/PROJECT/morning-tea \
  --command "python,-m,app.worker" \
  --platform managed \
  --no-cpu-throttling
```

## Security Notes

1. **OAuth State Validation**: All OAuth flows use cryptographic state tokens
2. **Webhook Verification**: Telegram, Slack, and WhatsApp webhooks should be verified
3. **Rate Limiting**: Applied per-user for all operations
4. **No Direct Data Access**: Users can only access their own data via chat
5. **Token Refresh**: Automatic token refresh before expiration
