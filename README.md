# Newsletter Signup — Setup & Run Guide

Subscriber landing page for **AI Tools for Solopreneurs**.  
Back to the Future dark theme. Flask backend. Default port **8090**.

---

## Prerequisites

Python 3.8+ required.

```bash
pip install -r requirements.txt
```

---

## Local Development

Copy the example env file and fill in your keys:

```bash
cp .env.example .env
# edit .env with your Stripe keys
```

Start the server:

```bash
python signup/app.py
# or from inside signup/
python app.py
```

Open your browser: **http://localhost:8090**

---

## Environment Variables

All secrets are read from environment variables. No keys are hardcoded.

| Variable | Required | Description |
|---|---|---|
| `STRIPE_SECRET_KEY` | Yes | Stripe secret key (`sk_test_...` or `sk_live_...`) |
| `STRIPE_PUBLISHABLE_KEY` | Yes | Stripe publishable key (`pk_test_...` or `pk_live_...`) |
| `STRIPE_WEBHOOK_SECRET` | Prod | Webhook signing secret from Stripe Dashboard (`whsec_...`) |
| `PORT` | Railway | Port to bind (Railway sets this automatically) |
| `SUBSCRIBERS_CSV` | No | Path to subscribers CSV (default: `../subscribers.csv`) |
| `TRANSACTION_LOG` | No | Path for transaction log (default: `./stripe_transactions.log`) |
| `JENNIFER_TRACKER` | No | Path to jennifer_tracker.py — skipped if unset |

Create a `.env` file for local dev (never commit it):

```bash
STRIPE_SECRET_KEY=sk_test_...
STRIPE_PUBLISHABLE_KEY=pk_test_...
STRIPE_WEBHOOK_SECRET=whsec_...
```

---

## Railway Deployment

### 1. Push to GitHub

```bash
git init
git add .
git commit -m "Initial commit"
git remote add origin https://github.com/YOUR_USER/newsletter-signup.git
git push -u origin main
```

### 2. Create Railway Project

1. Go to [railway.app](https://railway.app) and create a new project
2. Select **Deploy from GitHub repo** and connect your repository
3. Railway auto-detects `Procfile` and `requirements.txt`

### 3. Set Environment Variables

In the Railway dashboard → your service → **Variables**, add:

```
STRIPE_SECRET_KEY=sk_live_...
STRIPE_PUBLISHABLE_KEY=pk_live_...
STRIPE_WEBHOOK_SECRET=whsec_...
```

Railway injects `PORT` automatically — do not set it manually.

### 4. Register the Stripe Webhook

1. In the [Stripe Dashboard](https://dashboard.stripe.com/webhooks), add endpoint:  
   `https://YOUR-APP.up.railway.app/stripe-webhook`
2. Subscribe to events: `checkout.session.completed`, `invoice.payment_succeeded`, `customer.subscription.deleted`
3. Copy the signing secret → set it as `STRIPE_WEBHOOK_SECRET` in Railway

### 5. Deploy

Railway deploys automatically on every push to `main`. To trigger manually:

```bash
git push origin main
```

---

## Routes

| Route | Method | Description |
|---|---|---|
| `/` | GET | Landing page with signup form |
| `/signup` | POST | Validates and adds subscriber to subscribers.csv |
| `/checkout/<tier>` | GET/POST | Initiates Stripe Checkout for `pro` or `founding` tier |
| `/payment-success` | GET | Post-payment confirmation page |
| `/payment-cancel` | GET | Payment cancelled page |
| `/thankyou` | GET | Free-tier signup confirmation |
| `/stripe-webhook` | POST | Stripe webhook receiver |

---

## Tier Options

| Tier | Price | Notes |
|---|---|---|
| free | $0/mo | Weekly roundup, Top News, Tool Spotlight |
| pro | $7/mo | Full newsletter + tutorials + early access |
| founding | $5/mo | Locked-in founding member rate |

---

## File Structure

```
signup/
  app.py              Flask application
  requirements.txt    Python dependencies
  Procfile            Railway/Heroku process declaration
  railway.json        Railway build & deploy config
  .gitignore          Excludes secrets and local data files
  stripe_config.json  Cached Stripe price IDs (created on first run)
  README.md           This file
  templates/
    index.html        Landing page
    thankyou.html     Free signup confirmation
    payment_success.html  Post-payment confirmation
    payment_cancel.html   Payment cancelled page

../                   (newsletter root)
  subscribers.csv     Shared subscriber list
```

---

## Production Notes

- The dev server (`python app.py`) is fine for Railway's single-dyno setup. For higher traffic, swap the Procfile to use Gunicorn: `web: gunicorn -w 2 app:app`
- `subscribers.csv` lives on Railway's ephemeral filesystem — redeploys reset it. For persistence, set `SUBSCRIBERS_CSV` to a path on a mounted volume or migrate to a database.
- `JENNIFER_TRACKER` is a local-only tool. Leave it unset on Railway — revenue calls are silently skipped.
