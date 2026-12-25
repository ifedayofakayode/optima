# Optima
## A CV made for the job you want

Optima is a web app for job seekers. Upload a CV once, paste a job advert, answer up to five quick questions, and download a CV and cover letter written for that job. It never invents experience.

---

### 🚀 Live Demo

Coming soon at tryoptimanow.com.

---

### 🧠 How it works

1. **Upload a CV** (PDF, Word or pasted text). Works before signing in, and uses no AI.
2. **Paste the job advert.** Optima checks what matches and warns if the job only hires people who live somewhere else.
3. **Sign in** with Google or an emailed code, so the work is saved.
4. **Answer up to five questions** about things the job wants that the CV doesn't show: Yes, A little or No.
5. **Get the CV.** Tap any words to change them, download PDF or Word, and add a cover letter.

**Honesty checks** (`core/guard.py`): employers, titles, dates and schools are locked to the original CV. Invented numbers, blanks such as [X%], and tools the person said No to are caught. The AI gets one chance to correct itself, then the original line is used.

**Limits:** one free job per account, then passes (see `services/payments.py` and `services/db.py`). The AI model is set in `core/llm.py`.

**Privacy:** the database only lets people reach their own rows. They can delete one CV, everything, or their account from *My CVs*.

---

### 📦 Built With

- [Python 3](https://www.python.org/)
- [FastAPI](https://fastapi.tiangolo.com/) — web server and API, with a plain HTML, CSS and JavaScript front end
- [OpenAI API](https://platform.openai.com/) — resume and job description analysis, resume parsing, and content generation
- [Supabase](https://supabase.com/) — user authentication and database
- [Pydantic](https://docs.pydantic.dev/) — validation of the AI's structured output
- [PyMuPDF](https://pymupdf.readthedocs.io/) — text extraction from PDF resumes
- [python-docx](https://python-docx.readthedocs.io/) — Word document processing and DOCX text extraction
- [ReportLab](https://reportlab.com/) — PDF generation with selectable text
- [python-dotenv](https://pypi.org/project/python-dotenv/) — secure API key management
- [Sentry SDK](https://sentry.io/) — production error monitoring
- [pytest](https://docs.pytest.org/) — unit testing framework

---

### 🖥️ Run Locally

1. **Clone this repo**
```
   git clone https://github.com/ifedayofakayode/optima.git
   cd optima
```
2. **Install dependencies**
```
   python -m pip install -r requirements.txt
```
3. **Set up your API keys**

   Create a `.env` file in the project folder (use `.env.example` as a template):
```
   OPENAI_API_KEY=your_openai_api_key_here
   SUPABASE_URL=https://your-project-id.supabase.co
   SUPABASE_ANON_KEY=your_supabase_anon_key_here
   OPENAI_MODEL=gpt-4o-mini  # Optional: defaults to gpt-4o-mini if not set
```

   **To get Supabase credentials:**
   - Go to [supabase.com](https://supabase.com) and create a free account
   - Create a new project
   - Go to Settings → API
   - Copy "Project URL" (ensure it doesn't include `/rest/v1` at the end)
   - Copy "anon public" key

   **Set up database tables:**
   - In your Supabase project, go to SQL Editor
   - Run the SQL commands to create the `analyses` and `usage` tables (see Database Setup section below)

   When deployed on Render, add the same keys under **Environment** instead, and set `ENV=production` and `APP_URL` to the live address.
4. **Run the app**
```
   python -m uvicorn app.main:app --reload
```
   Then open http://localhost:8000

   On Render, the start command is `uvicorn app.main:app --host 0.0.0.0 --port $PORT`.

**Optional: Run tests**
```
   python -m pytest
```

**Note:** The project includes a GitHub Actions workflow that automatically runs tests on push and pull requests to ensure code quality.

---

### 🗄️ Database Setup

After setting up your Supabase project, you need to create the required tables. Run this SQL in your Supabase SQL Editor:

```sql
-- Create the usage table (tracks monthly usage)
CREATE TABLE public.usage (
    id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
    user_id UUID REFERENCES auth.users(id) ON DELETE CASCADE,
    kind TEXT DEFAULT 'analysis',
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- If you already have a usage table without the 'kind' column, run this migration:
ALTER TABLE public.usage ADD COLUMN kind TEXT DEFAULT 'analysis';
UPDATE public.usage SET kind = 'analysis' WHERE kind IS NULL;

-- Create the analyses table (stores analysis results)
CREATE TABLE public.analyses (
    id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
    user_id UUID REFERENCES auth.users(id) ON DELETE CASCADE,
    job_label TEXT,
    overall_score INTEGER NOT NULL,
    result JSONB NOT NULL,
    flags JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Enable Row Level Security
ALTER TABLE public.usage ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.analyses ENABLE ROW LEVEL SECURITY;

-- Create policies for usage table
CREATE POLICY "Users can view their own usage"
    ON public.usage FOR SELECT
    USING (auth.uid() = user_id);

CREATE POLICY "Users can insert their own usage"
    ON public.usage FOR INSERT
    WITH CHECK (auth.uid() = user_id);

-- Create policies for analyses table
CREATE POLICY "Users can view their own analyses"
    ON public.analyses FOR SELECT
    USING (auth.uid() = user_id);

CREATE POLICY "Users can insert their own analyses"
    ON public.analyses FOR INSERT
    WITH CHECK (auth.uid() = user_id);

CREATE POLICY "Users can delete their own analyses"
    ON public.analyses FOR DELETE
    USING (auth.uid() = user_id);
```

---

### � Database Migrations

Database changes are SQL files in the `migrations/` folder. Run each new one once in the Supabase SQL Editor, in number order.

---

### 💳 Payments Setup (Paystack)

Optima sells time-limited Premium plans. Visitors in African countries pay in Naira via **Paystack**; everyone else pays in USD via **Polar.sh** (which handles international sales tax as merchant of record).

| Plan | Africa (Paystack) | International (Polar) | Duration |
|------|-------------------|-----------------------|----------|
| Weekly | ₦1,500 | $5 | 7 days |
| Monthly | ₦4,500 | $12 | 30 days |
| Quarterly | ₦9,900 | $24 | 90 days |

The 7-day pass covers 20 jobs and the 30-day pass 50. The 90-day plan is off sale. Unused jobs carry over if someone buys another pass before theirs ends.

**1. Database** — run [`migrations/001_secure_payments.sql`](migrations/001_secure_payments.sql) in your Supabase SQL Editor (after the tables above). The last step prints four checks that should all say `OK`.

Customers can read their own payments but can't write to them. Only the server, using `SUPABASE_SERVICE_ROLE_KEY`, can record a payment or start a plan.

**2. Environment variables** — add to `.env`:

```
PAYSTACK_SECRET_KEY=sk_test_...        # from Paystack Dashboard → Developers → API configuration
PAYSTACK_WEBHOOK_SECRET=whsec_...      # same page → Webhook signing secret (recommended)
SUPABASE_SERVICE_ROLE_KEY=...          # Supabase Dashboard → Settings → API → service_role key
```

**3. Paystack webhook** — in the Paystack Dashboard go to **Settings → Webhooks** and add:

```
https://your-domain.com/api/payments/webhook
```

Paystack will POST `charge.success` events there; the endpoint verifies the `x-paystack-signature` header before activating plans. The browser redirect (`/payment/callback`) re-verifies each payment with Paystack as a fallback, so plans activate even if webhooks are delayed.

**4. Testing** — use Paystack test keys and test cards (e.g. `4084084084084081`, any future expiry, CVV `408`, PIN `0000`).

**5. Polar.sh (international payments)** — for non-African visitors:

- Create an account at [polar.sh](https://polar.sh), then create three **one-time payment** products: 7 Days ($5), 30 Days ($12), 90 Days ($24). Copy each product ID.
- Create an **Organization Access Token** (Developers → tokens) with scopes: `checkouts:read`, `checkouts:write`, `orders:read`.
- Add a webhook endpoint `https://your-domain.com/api/payments/polar-webhook` and subscribe to `checkout.updated` and `order.paid` events. Copy the webhook signing secret.
- Add to `.env`: `POLAR_ACCESS_TOKEN`, `POLAR_WEBHOOK_SECRET`, and `POLAR_PRODUCT_WEEKLY` / `POLAR_PRODUCT_MONTHLY` / `POLAR_PRODUCT_QUARTERLY` (the product IDs).

People choose naira or dollars themselves. Their location (from ipapi.co) only decides which is shown first. Dollars appear once all the Polar settings are in place.

---

### �📂 Project Structure

```
optima/
├── app/                   # The web app
│   ├── main.py            # Starts the FastAPI app and connects the routes
│   ├── config.py          # Settings read from environment variables
│   ├── deps.py            # Sign-in session handling
│   ├── ai.py              # OpenAI client
│   ├── routers/           # Web routes: auth, cvs (the main path), payments
│   └── static/            # The pages people see (HTML, CSS, JavaScript)
├── benchmark.py          # Performance benchmarking tools
├── core/
│   ├── __init__.py
│   ├── pdf_reader.py      # PDF & DOCX text extraction, layout inspection, and scanned-PDF detection
│   ├── prompts.py         # All AI prompt text, including security rules, resume parsing, and generation prompts
│   ├── llm.py             # OpenAI calls, validation and retry with logging (analysis, parsing, generation)
│   ├── schemas.py         # Pydantic models for analysis, resumes, cover letters, and confirmation data
│   ├── scoring.py         # Weighted overall score, score labels, and readiness scoring
│   ├── safety.py          # Prompt injection cleaning and detection (regex optimized)
│   ├── rules.py           # Rule-based checks for remote application readiness
│   ├── rewriter.py        # AI-powered bullet rewriter with number invention detection
│   ├── confirmation.py    # Gap confirmation flow logic and item extraction
│   ├── guard.py           # Checks AI writing against the original CV and answers
│   ├── changes.py         # The "What we changed" list
│   ├── exporter.py        # DOCX and PDF export with ATS-friendly formatting
│   └── fonts/             # Font with Yoruba, Igbo and Hausa letters
├── services/
│   ├── __init__.py
│   ├── db.py              # How many jobs each person has left
│   ├── store.py           # Saves and loads CVs and jobs
│   ├── geo.py             # Works out the visitor's region for pricing
│   └── payments.py        # Paystack and Polar payments
├── migrations/            # Database changes to run in Supabase
├── tests/
│   ├── test_rules.py      # Unit tests for rule-based checks
│   ├── test_rewriter.py   # Unit tests for bullet rewriter
│   ├── test_exporter.py   # Names, blanks and missing content in downloads
│   ├── test_jobs_api.py   # The whole path, from CV to download
│   ├── test_guard.py      # Invented facts are caught
│   ├── test_payments.py   # Each payment starts one plan
│   └── test_read_docx.py  # Word tables, headers and text boxes
├── requirements.txt       # Dependencies with version pins
├── .env.example           # API key template (safe to commit)
├── .gitignore             # Keeps .env out of GitHub
└── README.md              # Project documentation
```

The `core/` folder contains the app's logic and doesn't depend on the web interface. The `services/` folder handles the database and payments.

---

### 🗺️ Roadmap

Next: terms, refund and contact pages, error alerts, ending a pass when it is refunded, and opening job links.

---

### 👤 Author
Ifedayo Steven Fakayode

Connect on [LinkedIn](https://www.linkedin.com/in/ifedayofakayode/)
