# Free APIs Guide
## CodeSage — Every API Used Is Free
**Version:** 1.0

---

## Summary

CodeSage is designed to cost **exactly $0.00** to run. Every external API used has a free tier that covers all development and demo usage.

| Service | Free Tier | Limit | Get Key |
|---|---|---|---|
| Gemini 2.0 Flash | 1,000,000 tokens/day | 15 RPM | aistudio.google.com |
| GitHub API (unauth) | 60 requests/hour | — | No key needed |
| GitHub API (auth) | 5,000 requests/hour | — | github.com/settings/tokens |
| Redis | Free (Docker or cloud) | — | Local or upstash.io |
| PostgreSQL | Free (Docker or cloud) | — | Local or Supabase |

---

## 1. Gemini 2.0 Flash (Primary LLM)

**Why Gemini 2.0 Flash:**
- Free via Google AI Studio: 1,000,000 tokens/day
- 15 requests/minute on free tier
- 1,000,000 token context window (can handle massive repos)
- Native function calling (tool use) — required for the agent
- No credit card required

**Getting the API key (90 seconds):**
1. Go to `https://aistudio.google.com/apikey`
2. Sign in with Google account
3. Click "Create API key"
4. Select "Create API key in new project" (or existing project)
5. Copy the key → paste into `.env` as `GEMINI_API_KEY=...`

**Free tier math for our use case:**
- Average session: ~15,000 tokens (12 tool calls × ~1000 tokens context each + answer)
- Daily budget: 1,000,000 tokens
- Sessions per day (free): ~66 full research sessions
- For demo purposes: effectively unlimited

**SDK installation:**
```bash
pip install google-generativeai
```

**Minimal usage test:**
```python
import google.generativeai as genai
genai.configure(api_key="YOUR_KEY_HERE")
model = genai.GenerativeModel("gemini-2.0-flash")
response = model.generate_content("Hello")
print(response.text)
```

---

## 2. GitHub API

**Two modes:**

### Unauthenticated (no key needed)
- Limit: 60 requests/hour per IP
- Sufficient for: cloning repos, fetching metadata for 1–5 repos per hour
- How to use: just don't set `GITHUB_TOKEN` in `.env`

### Authenticated with Personal Access Token (recommended)
- Limit: 5,000 requests/hour
- Free: GitHub accounts are free, PAT generation is free
- No special scopes needed for public repos

**Getting a GitHub token (60 seconds):**
1. Go to `https://github.com/settings/tokens`
2. Click "Generate new token" → "Generate new token (classic)"
3. Name: "CodeSage dev"
4. Expiration: 30 days (or no expiration for local dev)
5. Scopes: **none required** for public repos (check nothing)
6. Click "Generate token"
7. Copy → paste into `.env` as `GITHUB_TOKEN=ghp_...`

**SDK installation:**
```bash
pip install PyGithub gitpython
```

**Minimal usage test:**
```python
import github
g = github.Github("YOUR_TOKEN")  # or github.Github() for unauth
repo = g.get_repo("tiangolo/fastapi")
print(repo.language, repo.stargazers_count)
```

---

## 3. Redis (Celery Broker + Result Backend)

**Option A: Docker (local, recommended for dev)**
```bash
docker run -d -p 6379:6379 redis:alpine
```
Cost: $0. No account needed.

**Option B: Upstash Redis (free cloud)**
- Free tier: 10,000 commands/day, 256MB
- URL: `https://upstash.com`
- Sign up → Create database → Copy Redis URL
- Set in `.env`: `REDIS_URL=redis://default:password@...upstash.io:6379`

For local development, Docker is simpler. For deployment, Upstash free tier is sufficient.

---

## 4. PostgreSQL

**Option A: Docker (local, recommended for dev)**
```bash
docker run -d \
  -e POSTGRES_DB=codesage \
  -e POSTGRES_USER=codesage \
  -e POSTGRES_PASSWORD=codesage \
  -p 5432:5432 \
  postgres:16-alpine
```
Cost: $0.

**Option B: SQLite (zero-setup alternative)**
Change `settings.py`:
```python
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
    }
}
```
SQLite works perfectly for demo purposes. For the video walkthrough, either works.

**Option C: Supabase (free cloud PostgreSQL)**
- Free tier: 500MB database, no credit card
- URL: `https://supabase.com`
- Create project → Settings → Database → Connection string
- Set in `.env` as `DATABASE_URL=postgresql://...`

---

## 5. docker-compose.yml (Complete Dev Setup)

```yaml
# docker-compose.yml
version: '3.9'

services:
  postgres:
    image: postgres:16-alpine
    environment:
      POSTGRES_DB: codesage
      POSTGRES_USER: codesage
      POSTGRES_PASSWORD: codesage
    ports:
      - "5432:5432"
    volumes:
      - postgres_data:/var/lib/postgresql/data

  redis:
    image: redis:alpine
    ports:
      - "6379:6379"

volumes:
  postgres_data:
```

Start everything:
```bash
docker-compose up -d
```

Stop:
```bash
docker-compose down
```

---

## 6. .env.example (Complete Reference)

```bash
# Django
DJANGO_SECRET_KEY=generate-with-python-c-import-secrets-print-secrets.token_hex-32
DEBUG=True

# Database (choose one)
# Option A: Docker PostgreSQL
DB_NAME=codesage
DB_USER=codesage
DB_PASSWORD=codesage
DB_HOST=localhost
DB_PORT=5432

# Option B: SQLite (comment out Option A, uncomment this)
# USE_SQLITE=True

# Redis (Celery broker)
REDIS_URL=redis://localhost:6379/0

# LLM (FREE - get at aistudio.google.com/apikey)
GEMINI_API_KEY=your-gemini-api-key-here

# GitHub (OPTIONAL but recommended - get at github.com/settings/tokens)
# Without this: 60 req/hr unauthenticated limit
# With this: 5000 req/hr limit (no scopes needed for public repos)
GITHUB_TOKEN=ghp_your_token_here

# Agent configuration
REPO_CLONE_DIR=/tmp/codesage_repos
MAX_AGENT_STEPS=25
TOKEN_BUDGET=80000
```

---

## 7. Cost Projection

**For development and demo (this task):**

| Item | Cost |
|---|---|
| Gemini 2.0 Flash API calls | $0.00 (free tier) |
| GitHub API calls | $0.00 (free tier) |
| Redis (Docker) | $0.00 |
| PostgreSQL (Docker) | $0.00 |
| **Total** | **$0.00** |

**For production (hypothetical):**

If this went to production at 1000 sessions/day:
- Gemini 2.0 Flash: ~$0.015/MTok input → ~$0.15/day at 15k tokens/session
- Alternatively: switch to Gemini 1.5 Flash at free tier up to ~66 sessions/day
- Redis: $0/month (Upstash free) or $7/month (Redis Cloud entry)
- PostgreSQL: $0/month (Supabase free) or $25/month (managed)

The architecture uses free APIs but is designed to swap LLM providers easily.

---

## 8. Verification Checklist

Before starting implementation, verify all services work:

```bash
# 1. Gemini
python -c "
import google.generativeai as genai
genai.configure(api_key='YOUR_GEMINI_KEY')
model = genai.GenerativeModel('gemini-2.0-flash')
print(model.generate_content('Reply with: ok').text)
"
# Expected: "ok"

# 2. GitHub
python -c "
import github
g = github.Github('YOUR_GITHUB_TOKEN')
r = g.get_repo('tiangolo/fastapi')
print(r.name, r.language)
"
# Expected: "fastapi Python"

# 3. Redis
redis-cli ping
# Expected: PONG

# 4. PostgreSQL
python -c "
import psycopg2
conn = psycopg2.connect(dbname='codesage', user='codesage', password='codesage', host='localhost')
print('PostgreSQL connected')
conn.close()
"
# Expected: "PostgreSQL connected"
```
