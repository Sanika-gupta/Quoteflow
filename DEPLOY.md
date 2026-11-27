# Deploy QuoteFlow (about 20 minutes)

## 1. Push to GitHub
Create an empty **public or private** repo on GitHub named `quoteflow` (no README). Then in this folder:
```bash
git init
git add .
git commit -m "QuoteFlow: proposal-to-payment app driven by Claude via MCP"
git branch -M main
git remote add origin https://github.com/Sanika-gupta/Quoteflow.git
git push -u origin main
```

## 2. Supabase database
1. supabase.com → **New project**. Region: **Mumbai (ap-south-1)**.
   Database password: letters and numbers only (no `@ : / #`), so it can go into a URL as-is. Save it.
2. When the project is ready, click **Connect** at the top.
3. Choose the **Session pooler** connection string (port **5432**, host ends in `pooler.supabase.com`).
   Do NOT use the "Direct connection" string: it is IPv6-only and Render can't reach it.
4. Copy the URI and replace `[YOUR-PASSWORD]` with your password. This is your `DATABASE_URL`.
   QuoteFlow creates its tables by itself on first start.

## 3. Render web service
1. render.com → **New → Web Service** → connect your GitHub → pick the `quoteflow` repo.
2. Settings:
   - Runtime: **Python 3**, Instance type: **Free**
   - Build command: `pip install -r requirements.txt`
   - Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips "*"`
3. **Environment variables** (Add from .env or one by one):
   | Key | Value |
   |---|---|
   | `DATABASE_URL` | the Supabase session pooler URI from step 2 |
   | `SECRET_KEY` | any long random string (40+ characters) |
   | `COOKIE_SECURE` | `1` |
   | `DEMO_EMAIL` | `demo@quoteflow.app` |
   | `DEMO_PASSWORD` | a test password for the evaluators |
   | `DEMO_MCP_TOKEN` | `qf_` followed by 40+ random letters/numbers (the evaluators' connector key) |
   | `DEMO_UPI_ID` | a UPI ID to show on demo invoices |
   Add `PUBLIC_BASE_URL` = `https://<your-service>.onrender.com` after the first deploy shows your URL.
4. **Create Web Service**. When the log says "Application startup complete", open `https://<your-service>.onrender.com/healthz` → `{"ok":true}`.

## 4. Connect Claude (the real test)
1. Open the app once (free hosting sleeps after 15 min idle; first load takes ~1 minute).
2. claude.ai → **Customize → Connectors → + Add → Add custom connector**. Name: QuoteFlow.
3. URL: `https://<your-service>.onrender.com/mcp` → Continue → Authentication: **No sign in** →
   Request headers: name `Authorization`, value `Bearer <DEMO_MCP_TOKEN>` → **Add**.
   (Alternative: use URL `https://<your-service>.onrender.com/mcp/<DEMO_MCP_TOKEN>` and no header.)
4. New chat: *"Use QuoteFlow to make a proposal for Acme Corp's website redesign with Basic, Standard and
   Premium packages from ₹40,000 to ₹1,20,000."* → log in as the demo user → the draft is on the dashboard.

## What to send Volopay
- Live app: `https://<your-service>.onrender.com` (login: DEMO_EMAIL / DEMO_PASSWORD; "first load can take a minute")
- MCP link: `https://<your-service>.onrender.com/mcp/<DEMO_MCP_TOKEN>` + the 4 steps above
  (or they can sign up and create their own key on the "Connect Claude" page).
