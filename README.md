# InsightDeck

AI-powered business analytics: load your sales data, see KPIs and trends, ask questions in plain English and
export a PDF report. Built with FastAPI, Streamlit, Pandas, Plotly and SQLite, with accounts
in Supabase and payments through Razorpay.

- [Setup](#setup)
- [Accounts and payments](#accounts-and-payments)
- [Architecture](#architecture)
- [Add your own data](#add-your-own-data)
- [Using the app](#using-the-app)
- [API](#api)
- [Deploy](#deploy)
- [Limits](#limits)
- [Files and tests](#files-and-tests)

## Setup
You need a free Supabase project before anyone can sign in. Do [Accounts and payments](#accounts-and-payments)
step 1 first, then start the app.

### Without Docker (no coding needed)
1. Install Python 3.11, 3.12 or 3.13 from https://www.python.org/downloads/. On Windows, tick **Add Python to PATH**.
2. Unzip this folder.
3. Windows: double-click `run.bat`. Mac/Linux: open a terminal in the folder and run `sh run.sh`.
4. The first run downloads libraries and takes a few minutes. Then open http://localhost:8501.

To stop, press Ctrl+C in the terminal window or close it.

### With Docker
Install Docker Desktop, open a terminal in the folder and run `docker compose up --build`. Then open
http://localhost:8501. Stop with Ctrl+C. Your data stays in Docker volumes; `docker compose down -v` deletes it.

### Settings file
Copy `.env.example` to `.env`, fill in what you need and restart. Clear the example values you do not use.

| Setting | What it does |
|---|---|
| `SUPABASE_URL`, `SUPABASE_ANON_KEY` | Sign-in. Required |
| `SUPABASE_SERVICE_ROLE_KEY` | Lets the backend change subscriptions. Required, and must stay secret |
| `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` | Payments |
| `RAZORPAY_WEBHOOK_SECRET` | Proves that a webhook really comes from Razorpay |
| `APP_URL` | Address people open, such as `http://localhost:8501` |
| `START_BACKEND` | `true` on Streamlit Community Cloud only |
| `ANTHROPIC_API_KEY` | Turns on Claude for paid plans. Anthropic bills API use to you |
| `ALLOW_ENV_DATABASES` | `true` offers the two databases below to **every** user who signs up |
| `DATABASE_URL` | PostgreSQL address |
| `MYSQL_URL` | MySQL address |
| `POSTGRES_PASSWORD` | Password for the PostgreSQL that comes with Docker Compose |

## Accounts and payments
### 1. Supabase (required)
1. Create a free project at https://supabase.com.
2. Open **SQL Editor**, paste all of `supabase/schema.sql` and press **Run**. This makes the `subscriptions`,
   `payments` and `team_members` tables. Users can read only their own subscription and cannot change it.
3. From **Project Settings > API Keys**, copy the project URL, the anon (publishable) key and the service role
   (secret) key into `.env`.
4. Under **Authentication > URL Configuration**, set the **Site URL** to your `APP_URL`, and add the same address to
   the redirect URLs.
5. Leave **Confirm email** on under **Authentication > Sign In / Providers**. Supabase's built-in email sender allows
   only a few messages an hour, so set up your own SMTP server before real users sign up.

### 2. Google sign-in (optional)
1. In Google Cloud Console, create an OAuth client of type **Web application**. As the authorised redirect URI, use
   the callback address that Supabase shows (`https://xxx.supabase.co/auth/v1/callback`).
2. In Supabase, open **Authentication > Sign In / Providers > Google**, turn it on and paste the client ID and secret.

Open the app at exactly the address in `APP_URL`. With `127.0.0.1` instead of `localhost`, Google sign-in fails.

### 3. Razorpay (optional)
1. In the Razorpay Dashboard, stay in **Test Mode** and create API keys. Put them in `.env`.
2. Turn on automatic capture under the payment capture settings. An uncaptured payment does not activate a plan.
3. Pay with one of Razorpay's test cards or test UPI IDs. After paying, press **I have paid** in the app: the backend
   asks Razorpay about the order and turns the plan on. This works without a webhook.
4. Add the webhook too. It covers people who close the page before pressing the button. Razorpay needs a public
   address, so run only the webhook route there, never the whole backend:
   ```
   uvicorn backend.payment:public_app --host 0.0.0.0 --port 8001
   ```
   In Razorpay, add `https://your-address/api/webhook` with the events `payment.captured` and `order.paid`, and use
   the same secret as `RAZORPAY_WEBHOOK_SECRET`. On Render this can be a second web service from the same repository,
   with the Docker command `sh -c "uvicorn backend.payment:public_app --host 0.0.0.0 --port $PORT"`. It needs the
   `SUPABASE_` settings and `RAZORPAY_WEBHOOK_SECRET`.

### Plans
| Plan | Price | Includes |
|---|---|---|
| Free | 7-day trial | 3 uploads, all charts and reports, no AI. Sample data does not count as an upload |
| Pro | 499 INR a month | Unlimited uploads and AI |
| Team | 1,999 INR a month | Everything in Pro for 5 people, counting the owner |

- A payment covers one month. **Plans do not renew by themselves**, because Razorpay Orders are single payments.
  Automatic monthly charges would need Razorpay Subscriptions.
- **Cancel** marks the plan as ending. Access stays until the expiry date and nothing is refunded.
- Renewing early adds a month to the time left. Changing plan starts a new month and drops the days left.
- A team owner adds teammates by email in **Settings**. They get access once they sign up with that address and
  confirm it. The app sends them no email.
- When a plan or trial ends, people can still sign in and open Settings, but cannot load data or use AI.

## Architecture
```
        Browser
           |
           |  port 8501 (the only public part)
           v
+------------------------+          +---------------------------+
|  Frontend (Streamlit)  |   HTTP   |  Backend (FastAPI)        |
|  landing page, login,  | -------> |  port 8000: keep private  |
|  dashboard, chat,      |  + the   |                           |
|  reports, settings     |  user's  |  accounts.py  plan limits |
+------------------------+  token   |  payment.py   Razorpay    |
           |                        |  data.py      load, clean |
           v                        |  analysis.py  KPIs        |
     Supabase Auth                  |  analytics.py 8 tools     |
   (email or Google)                |  finance.py   6 tools     |
                                    |  nlq.py       questions   |
                                    |  export.py    PDF, CSV    |
                                    |  llm.py       Claude      |
                                    +---------------------------+
                                      |        |        |      |
                                      v        v        v      v
                                   SQLite  Supabase  Razorpay  Claude API,
                                   (loaded (plans,             PostgreSQL,
                                    data)   seats)             MySQL (optional)
```
`run.py` and Render run both parts in one place. Docker Compose runs them as two containers from one image.

## Add your own data
Pick a **Data source** in the sidebar:

| Source | What to do |
|---|---|
| Upload | Choose a `.csv`, `.xlsx` or `.xls` file up to 50 MB and press **Load file** |
| PostgreSQL, MySQL | Press **Connect**, pick a table and press **Load table** |
| Sample | **Load sales with customers** fills every tab; **Load sample sales** has no customer column |

**File layout.** Use one header row, then one row per sale. Only the columns you want to analyse are needed:

| date | customer_id | order_id | product | channel | region | quantity | revenue |
|---|---|---|---|---|---|---|---|
| 2025-01-05 | C001 | A100 | Pen | Online | North | 2 | 40 |

- Other column names work too. Correct a wrong guess under **Columns used by the analytics tabs**.
- Currency symbols, commas and % signs in numbers are fine.
- 05/03/2025 is read as 5 March unless the column shows month-first order.

**Databases.** Put the address in `.env` (see `.env.example`) and set `ALLOW_ENV_DATABASES=true`, or tick **Enter details by hand**; that password
is not saved. Use a read-only database user. Up to 200,000 rows of one table are copied into the app. Only
tables in the default schema are listed.

**PostgreSQL in Docker (optional).** In `.env`, set
`DATABASE_URL=postgresql://insightdeck:insightdeck@postgres:5432/insightdeck`, then run
`docker compose --profile postgres up --build`. It starts empty. To load a SQL file, run this in the Mac/Linux
terminal or the Windows Command Prompt:
```
docker compose exec -T postgres psql -U insightdeck < your_file.sql
```
From inside Docker, a database on your own computer is at `host.docker.internal`, not `localhost`
(Docker Desktop).

## Using the app
### Pages
- **Dashboard**: KPIs, charts, insights, the analytics tabs and the financial tabs below.
- **AI Chat**: ask questions in plain English.
- **Reports**: **Generate PDF Report** makes one page with all KPIs, the top 3 insights and your first
  dashboard chart. There is also a full PDF, a CSV export and a share link.
- **Settings**: subscription and team seats, theme, Claude API key (kept for that session only) and password.
- **About**: version and tech stack.

The **Data health** dot in the top bar is green when data is loaded, yellow below 10 rows and red without data.

### Analytics tabs
All tabs follow the sidebar filters.

| Tab | What it shows | Columns needed |
|---|---|---|
| KPI Cards | Revenue, orders, average order value, month-on-month growth, top product | revenue (others optional) |
| Trend | Monthly revenue, 3-month moving average, change from last year | date, revenue |
| RFM | Recency, frequency and spend scored 1 to 5, with segments | customer, date, revenue |
| Cohorts | % of each month's new customers who order again | customer, date |
| Funnel | Stages for each channel | channel, plus stage columns (visits, carts, orders) or customer |
| Forecast | Straight-line forecast for 3 months with a 95% band | date, revenue, 6 complete months |
| Anomalies | Months or days with a z-score above 2 or below -2, in red | date, revenue |
| Correlation | Links between number columns | 2 number columns |

- Without an order ID column, each row counts as one order.
- Without stage columns, the funnel shows customers with 1, 2, 3 and 5 or more orders in each channel.
- `sales_customers.csv` is `sales.csv` with made-up customer and order IDs.

### Financial tabs
These also follow the sidebar filters. Correct a wrong guess under **Columns used by the financial tabs**.

| Tab | What it shows | Columns needed |
|---|---|---|
| P&L | Revenue, COGS, gross profit, operating expenses, net profit, monthly or cumulative | date, revenue, and COGS or profit |
| Cash Flow | Inflow, outflow, net and ending balance | date, inflow, outflow. Otherwise estimated from revenue and profit |
| Break-even | Units and revenue needed to cover all costs | None: you type the costs and price |
| Budget vs Actual | Variance as a waterfall | budget, actual |
| Scenarios | Revenue for 6 months; Optimistic is 20% above Base, Pessimistic 20% below | date, revenue |
| DCF Valuation | 5 years of profit in today's money, plus the value after year 5 | date, revenue, profit (or COGS and operating expenses) |

- If your file has only revenue and profit, the P&L shows total costs instead of guessing how they split.
- In Scenarios, Base starts from the average of the last 3 complete months and changes by the rate you choose.
- The DCF uses net profit in place of free cash flow. It is a rough guide, not a valuation to rely on.

### Things to try asking
- Show monthly revenue by region
- Top 3 products by profit
- Average discount by channel as a pie chart
- Total revenue in North in 2025

### Claude AI (optional)
Without an API key, or on the free plan, insights and questions use built-in calculations and word matching.

The model is `claude-haiku-5-5`. Pandas does the maths; the AI only places references to those results in
its sentence, and the code rejects typed numbers. `verify_answer()` then works out each number again from
the raw rows and compares. After two failed drafts, a code-written answer is shown. The dashboard's
**Write AI summary** is checked the same way. Badges:
- **Verified**: every number in the AI's answer matched.
- **Mismatch**: the AI's drafts failed the check, so the code's answer is shown.
- **AI unavailable**: the AI service did not answer, so the code's answer is shown.
- **Calculated without AI**: no API key is set.

The check covers numbers and the group they belong to. It cannot prove the AI understood your question or
that words such as "rose" are right, so read the calculation under **How this was checked**.

With a key, the app sends Anthropic your question, the calculated results for it, column names, up to 20 sample
values per category column, and (for summaries) totals, top groups and key months. It does not send the full table.

## API
Try every route at http://127.0.0.1:8000/docs while the app is running on your computer.

Every route needs the header `Authorization: Bearer <Supabase access token>`, except `/health`, `/api/health` and
`/api/webhook`.

**For other programs.** These use the data you loaded most recently, unless you give a `dataset_id`.

| Method | Route | Send | Returns |
|---|---|---|---|
| GET | `/api/health` | | Whether the app is running, and which databases and AI are set up |
| GET | `/api/kpis` | `?dataset_id=` (optional) | KPI cards |
| GET | `/api/insights` | `?dataset_id=` (optional) | Plain-English findings |
| POST | `/api/ask` | `{"question": "...", "dataset_id": "..."}` (ID optional) | Answer, chart rows and how it was checked |

**Subscriptions and payments.**

| Method | Route | Send | Returns |
|---|---|---|---|
| GET | `/api/subscription` | | Plan, expiry date, uploads left and team members |
| POST | `/api/create-order` | `{"plan": "pro"}` or `"team"` | Razorpay `order_id`, amount in paise and public key ID |
| POST | `/api/confirm-order` | `{"order_id": "..."}` | Whether Razorpay says it is paid. If so, the plan is on |
| POST | `/api/webhook` | Razorpay sends this, signed | What was done |
| POST | `/api/cancel-subscription` | | The plan, marked as ending |
| POST | `/api/team`, `/api/team/remove` | `{"email": "..."}` | Team members |

**Used by the app's own screens.** A *view* is `{"filters": {...}, "charts": [...]}`; both parts are optional.

| Method | Route | Send | Returns |
|---|---|---|---|
| POST | `/upload` | A file, as form field `file` | Dataset details, including its `id` |
| GET | `/db/{kind}/tables` | `postgresql` or `mysql` as `kind` | Tables in the database set in `.env` |
| POST | `/db/{kind}/load` | `{"table": "..."}` | Dataset details |
| POST | `/db/tables`, `/db/load` | Connection details typed by hand | Tables, or dataset details |
| GET | `/datasets/{id}` | | Dataset details |
| POST | `/datasets/{id}/dashboard` | View | KPIs, insights and chart rows |
| POST | `/datasets/{id}/analytics` | View, plus `columns` | Results for the eight analytics tabs |
| POST | `/datasets/{id}/finance` | View, plus `columns` and `inputs` | Results for the six financial tabs |
| POST | `/datasets/{id}/summary` | View | AI summary (needs an API key) |
| POST | `/datasets/{id}/ask` | View, plus `question` | Answer, chart rows and how it was checked |
| POST | `/datasets/{id}/report` | View, plus `columns` | One-page PDF |
| POST | `/datasets/{id}/pdf` | View | Full PDF |
| POST | `/datasets/{id}/csv` | View | Filtered rows as CSV |
| POST | `/datasets/{id}/share` | View | Share token |
| GET | `/share/{token}` | | The shared dataset and view |
| GET | `/health` | | Whether the backend is running |

Errors come back as `{"detail": "reason"}`: 400 for a problem with the request, 401 when not signed in, 402 when the
plan does not include it, 404 for unknown data, 413 for a file that is too large, 422 for missing or wrong fields and
503 when Supabase or Razorpay does not answer.

## Deploy
### Streamlit Community Cloud
It runs only `frontend/app.py`, so the app starts the backend itself, inside the same private container.

1. Do [Accounts and payments](#accounts-and-payments) step 1.
2. Put this folder in a GitHub repository. `.gitignore` keeps `.env`, secrets and data out of it.
3. At https://share.streamlit.io choose **Create app** and pick the repository and branch. Set the main file path to
   `frontend/app.py`, and choose the app's address.
4. Under **Advanced settings**, choose Python 3.13 and paste your settings as **Secrets**:
   ```toml
   START_BACKEND = "true"
   APP_URL = "https://your-app.streamlit.app"
   SUPABASE_URL = "https://xxx.supabase.co"
   SUPABASE_ANON_KEY = "..."
   SUPABASE_SERVICE_ROLE_KEY = "..."
   RAZORPAY_KEY_ID = "rzp_test_..."
   RAZORPAY_KEY_SECRET = "..."
   ANTHROPIC_API_KEY = ""
   ```
   Keep them at the top level, without a `[section]`, so that the backend can read them too.
5. Press **Deploy**. Then add `https://your-app.streamlit.app` in Supabase under **URL Configuration**, as the site URL
   and as a redirect URL.
6. Sign up, load the sample data, and make one test payment before switching to live Razorpay keys.

To update, push to GitHub. After changing secrets, reboot the app from its menu.

Know before you rely on it:
- **Loaded data and share links are lost when the app restarts or goes to sleep**, and everyone signs in again.
  Accounts, plans and payments are safe in Supabase.
- Razorpay cannot reach the backend here, so plans turn on through **I have paid**. To add the webhook, run
  `backend.payment:public_app` on another host (see [Razorpay](#3-razorpay-optional)).

### Render.com
Render builds the `Dockerfile` using the settings in `render.yaml`. Only the sign-in page is public; the backend
stays inside the container.

**First time**
1. Put this folder in a GitHub, GitLab or Bitbucket repository. `.gitignore` keeps `.env`, users and data out of it.
2. At https://dashboard.render.com choose **New > Blueprint** and connect the repository.
3. Render asks for the Supabase and Razorpay keys. See [Accounts and payments](#accounts-and-payments).
4. Press **Deploy Blueprint**. Then add the service's address in Supabase under **URL Configuration**.
5. To use Claude or a database, add `ANTHROPIC_API_KEY`, `DATABASE_URL` or `MYSQL_URL` on the service's
   **Environment** page.

**Each update.** Commit, push, then run the script (on Windows, in Git Bash). It deploys that commit and waits
until it is live:
```
RENDER_API_KEY=... RENDER_SERVICE_ID=srv-... sh deploy.sh
```
Run `sh deploy.sh` without the two settings to see where to find them.

**Free or paid.** `render.yaml` uses the free plan:
- It sleeps after 15 minutes without visitors and takes about a minute to wake.
- **Loaded data and share links are lost when it sleeps or restarts.** Accounts and plans are safe in Supabase.
- It has 512 MB of memory. The app uses about 350 MB before large files are loaded, so big files may crash it.

To keep data, choose a paid plan and uncomment the disk in `render.yaml`. Render bills for both.

### Your own server
Run `docker compose up -d --build`. The app listens only on that machine, so put a web server with HTTPS (such as
Caddy or nginx, with WebSocket support) in front of port 8501. Set `APP_URL` to the public address
in `.env`. Never expose port 8000.

## Limits
- Keep port 8000 private. Without the Supabase settings, the backend does not check who is calling. With them, any
  signed-in user who knows a dataset's random ID can open it; share links rely on this.
- There is no "forgot password" page yet. An owner can send a reset or set a password in the Supabase dashboard.
- **Enter details by hand** lets any user try to connect to a database from your server, including addresses inside
  its network. Keep private databases off that network or protected by a password.
- A refund in Razorpay does not end the plan. Change the row in the `subscriptions` table by hand.
- The theme applies to everyone using the app.
- A share link stores a snapshot of the data and opens only where the app is running, after signing in. Without
  Docker, delete `insightdeck.db` to remove all stored data and links.
- A last month ending before the 25th is treated as incomplete in trends.

## Files and tests
| Path | What it does |
|---|---|
| `backend/main.py` | API routes |
| `backend/data.py` | Loading, cleaning, databases, storage, filters |
| `backend/analysis.py` | KPIs, trends, anomalies, chart data, answer double-check |
| `backend/analytics.py` | The eight analytics tools |
| `backend/finance.py` | The six financial tools |
| `backend/accounts.py` | Sign-in checks, plan limits and team seats |
| `backend/payment.py` | Razorpay orders and webhook |
| `supabase/schema.sql` | Tables, access rules and functions to run in Supabase |
| `backend/nlq.py` | Plain-English questions |
| `backend/llm.py` | Optional Claude calls |
| `backend/export.py` | PDF reports and CSV |
| `frontend/app.py` | Sidebar, top bar and page navigation |
| `frontend/landing.py`, `frontend/auth.py` | Landing page, sign-up and sign-in |
| `frontend/billing.py` | Subscription section and checkout |
| `frontend/views/` | Dashboard, AI Chat, Reports, Settings, About |
| `frontend/analytics_tabs.py`, `frontend/finance_tabs.py` | Draw the analytics and financial tabs |
| `run.py` | Starts both parts |
| `Dockerfile`, `docker-entrypoint.sh`, `docker-compose.yml` | Docker setup |
| `render.yaml`, `deploy.sh` | Render.com setup and deploy script |
| `tests/` | Automated checks: `pip install pytest`, then `python -m pytest` |
