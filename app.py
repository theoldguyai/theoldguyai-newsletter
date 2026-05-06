#!/usr/bin/env python3
"""
Subscriber signup API for AI Tools for Solopreneurs newsletter.
Serves landing page and handles form submissions to subscribers.csv.
Includes Stripe payment integration for Pro ($7/mo) and Founding Member ($5/mo) tiers.
"""
import csv
import json
import os
import subprocess
import sys
from datetime import datetime, date
from pathlib import Path

import requests
from dotenv import load_dotenv
import stripe
from flask import Flask, request, redirect, url_for, render_template

load_dotenv()

app = Flask(__name__, template_folder="templates")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

SUBSCRIBERS_CSV = os.environ.get(
    "SUBSCRIBERS_CSV",
    os.path.join(BASE_DIR, "..", "subscribers.csv"),
)
STRIPE_CONFIG_FILE = os.environ.get(
    "STRIPE_CONFIG_FILE",
    os.path.join(BASE_DIR, "stripe_config.json"),
)
TRANSACTION_LOG = os.environ.get(
    "TRANSACTION_LOG",
    os.path.join(BASE_DIR, "stripe_transactions.log"),
)
JENNIFER_TRACKER = os.environ.get("JENNIFER_TRACKER", "")

FIELDNAMES = ["name", "email", "tier", "joined_date", "last_sent_date", "last_sent_issue"]

# ── Stripe setup ───────────────────────────────────────────────────────────────

STRIPE_PUBLISHABLE_KEY = os.environ.get("STRIPE_PUBLISHABLE_KEY", "")
STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY", "")
stripe.api_key = STRIPE_SECRET_KEY
STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET", "")


def _load_stripe_config() -> dict:
    if os.path.exists(STRIPE_CONFIG_FILE):
        with open(STRIPE_CONFIG_FILE) as f:
            return json.load(f)
    return {}


def _save_stripe_config(config: dict) -> None:
    with open(STRIPE_CONFIG_FILE, "w") as f:
        json.dump(config, f, indent=2)


def get_price_id(tier: str) -> str:
    """Return cached Stripe price ID for a tier, creating product/price if missing."""
    config = _load_stripe_config()
    key = f"{tier}_price_id"
    if config.get(key):
        return config[key]

    tier_cfg = {
        "pro":      {"amount": 700,  "name": "AI Tools for Solopreneurs — Pro"},
        "founding": {"amount": 500,  "name": "AI Tools for Solopreneurs — Founding Member"},
    }
    info = tier_cfg[tier]
    product = stripe.Product.create(name=info["name"], metadata={"tier": tier})
    price = stripe.Price.create(
        product=product.id,
        unit_amount=info["amount"],
        currency="usd",
        recurring={"interval": "month"},
        metadata={"tier": tier},
    )
    config[key] = price.id
    config[f"{tier}_product_id"] = product.id
    _save_stripe_config(config)
    log_transaction(f"SETUP | Created {tier} price {price.id}")
    return price.id


# ── Beehiiv setup ─────────────────────────────────────────────────────────────

_API_KEYS_FILE = "/home/theoldguyai/scripts/api_key.txt"


def _load_api_keys() -> dict:
    keys: dict = {}
    if os.path.exists(_API_KEYS_FILE):
        with open(_API_KEYS_FILE) as f:
            for line in f:
                line = line.strip()
                if "=" in line and not line.startswith("#"):
                    k, _, v = line.partition("=")
                    keys[k.strip()] = v.strip()
    return keys


_API_KEYS = _load_api_keys()
BEEHIIV_API_KEY = _API_KEYS.get("BEEHIIV_API_KEY", "")
BEEHIIV_PUBLICATION_ID = _API_KEYS.get("BEEHIIV_PUBLICATION_ID", "")

_BEEHIIV_TIER_MAP = {"free": "free", "pro": "premium", "founding": "premium"}


def sync_to_beehiiv(name: str, email: str, tier: str) -> bool:
    """Add or update a subscriber in Beehiiv. Returns True on success."""
    if not BEEHIIV_API_KEY or not BEEHIIV_PUBLICATION_ID:
        log_transaction("BEEHIIV_SKIP | API key or publication ID not configured")
        return False

    beehiiv_tier = _BEEHIIV_TIER_MAP.get(tier, "free")
    url = f"https://api.beehiiv.com/v2/publications/{BEEHIIV_PUBLICATION_ID}/subscriptions"
    try:
        resp = requests.post(
            url,
            json={
                "email": email,
                "tier": beehiiv_tier,
                "reactivate_existing": True,
                "send_welcome_email": False,
                "utm_source": "signup_form",
            },
            headers={
                "Authorization": f"Bearer {BEEHIIV_API_KEY}",
                "Content-Type": "application/json",
            },
            timeout=10,
        )
        if resp.status_code in (200, 201):
            log_transaction(f"BEEHIIV_SYNC | {tier} -> {beehiiv_tier} | {email} | ok")
            return True
        log_transaction(
            f"BEEHIIV_ERROR | {email} | HTTP {resp.status_code} | {resp.text[:300]}"
        )
        return False
    except Exception as e:
        log_transaction(f"BEEHIIV_ERROR | {email} | {e}")
        return False


# ── Transaction logging ────────────────────────────────────────────────────────

def log_transaction(message: str) -> None:
    log_dir = os.path.dirname(os.path.abspath(TRANSACTION_LOG))
    os.makedirs(log_dir, exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(TRANSACTION_LOG, "a") as f:
        f.write(f"{ts} | {message}\n")


# ── Jennifer tracker integration ───────────────────────────────────────────────

def record_jennifer_revenue(amount_cents: int, tier: str, email: str, notes: str = "") -> None:
    if not JENNIFER_TRACKER:
        return
    amount = amount_cents / 100.0
    note = f"Stripe {tier} | {email}" + (f" | {notes}" if notes else "")
    try:
        subprocess.run(
            [sys.executable, JENNIFER_TRACKER, "add-revenue",
             str(amount), "newsletter", "stripe", note],
            check=True, capture_output=True, text=True,
        )
        _update_newsletter_mrr()
    except Exception as e:
        log_transaction(f"ERROR | jennifer add-revenue: {e}")


def _update_newsletter_mrr() -> None:
    if not JENNIFER_TRACKER or not os.path.exists(SUBSCRIBERS_CSV):
        return
    pro_count = founding_count = 0
    try:
        with open(SUBSCRIBERS_CSV, newline="") as f:
            for row in csv.DictReader(f):
                if row.get("tier") == "pro":
                    pro_count += 1
                elif row.get("tier") == "founding":
                    founding_count += 1
        mrr = pro_count * 7.0 + founding_count * 5.0
        if mrr >= 0:
            subprocess.run(
                [sys.executable, JENNIFER_TRACKER, "update-mrr", "Newsletter", str(mrr)],
                check=True, capture_output=True, text=True,
            )
    except Exception as e:
        log_transaction(f"ERROR | jennifer update-mrr: {e}")


# ── Subscriber CSV helpers ─────────────────────────────────────────────────────

def email_exists(email: str) -> bool:
    if not os.path.exists(SUBSCRIBERS_CSV):
        return False
    with open(SUBSCRIBERS_CSV, newline="") as f:
        return any(row["email"].strip().lower() == email for row in csv.DictReader(f))


def add_subscriber(name: str, email: str, tier: str) -> None:
    today = date.today().isoformat()
    with open(SUBSCRIBERS_CSV, "a", newline="") as f:
        csv.writer(f).writerow([name, email, tier, today, "", ""])


def update_subscriber_tier(email: str, new_tier: str) -> bool:
    if not os.path.exists(SUBSCRIBERS_CSV):
        return False
    rows = []
    updated = False
    with open(SUBSCRIBERS_CSV, newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        for row in reader:
            if row["email"].strip().lower() == email.lower():
                row["tier"] = new_tier
                updated = True
            rows.append(row)
    if updated:
        with open(SUBSCRIBERS_CSV, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
    return updated


def upsert_subscriber(name: str, email: str, tier: str) -> str:
    """Add new subscriber or upgrade existing tier. Returns 'new' or 'upgraded'."""
    if email_exists(email):
        update_subscriber_tier(email, tier)
        return "upgraded"
    add_subscriber(name, email, tier)
    return "new"


# ── Routes ─────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html", stripe_publishable_key=STRIPE_PUBLISHABLE_KEY)


@app.route("/signup", methods=["POST"])
def signup():
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    tier = request.form.get("tier", "free").strip()

    if not name or not email or "@" not in email:
        return redirect("/")

    if tier not in ("free", "pro", "founding"):
        tier = "free"

    already_subscribed = email_exists(email)
    if not already_subscribed:
        add_subscriber(name, email, tier)
    sync_to_beehiiv(name, email, tier)

    first_name = name.split()[0]
    return redirect(url_for("thankyou", name=first_name, existing="1" if already_subscribed else "0"))


@app.route("/checkout/<tier>", methods=["GET", "POST"])
def checkout(tier):
    if tier not in ("pro", "founding"):
        return redirect("/")

    name = (request.form.get("name") or request.args.get("name", "")).strip()
    email = (request.form.get("email") or request.args.get("email", "")).strip().lower()

    try:
        price_id = get_price_id(tier)
    except Exception as e:
        log_transaction(f"ERROR | get_price_id({tier}): {e}")
        return "Payment setup error — please try again.", 500

    metadata = {"tier": tier, "name": name, "subscriber_email": email}
    session_kwargs = {
        "payment_method_types": ["card"],
        "line_items": [{"price": price_id, "quantity": 1}],
        "mode": "subscription",
        "success_url": url_for("payment_success", _external=True) + "?session_id={CHECKOUT_SESSION_ID}",
        "cancel_url": url_for("payment_cancel", _external=True),
        "metadata": metadata,
        "subscription_data": {"metadata": metadata},
    }
    if email:
        session_kwargs["customer_email"] = email

    try:
        cs = stripe.checkout.Session.create(**session_kwargs)
        log_transaction(f"CHECKOUT_INITIATED | {tier} | {email or 'unknown'} | {cs.id}")
        return redirect(cs.url, code=303)
    except stripe.error.StripeError as e:
        log_transaction(f"ERROR | checkout/{tier} stripe: {e}")
        return f"Payment error: {e.user_message}", 500


@app.route("/payment-success")
def payment_success():
    session_id = request.args.get("session_id", "")
    customer_name = "there"
    tier = ""
    try:
        if session_id:
            cs = stripe.checkout.Session.retrieve(session_id)
            meta = cs.metadata or {}
            tier = meta.get("tier", "")
            raw_name = meta.get("name", "").strip()
            customer_name = raw_name.split()[0] if raw_name else "there"
    except Exception:
        pass
    return render_template("payment_success.html", name=customer_name, tier=tier)


@app.route("/payment-cancel")
def payment_cancel():
    return render_template("payment_cancel.html")


@app.route("/thankyou")
def thankyou():
    name = request.args.get("name", "there")
    existing = request.args.get("existing", "0") == "1"
    return render_template("thankyou.html", name=name, existing=existing)


# ── Stripe webhook ─────────────────────────────────────────────────────────────

@app.route("/stripe-webhook", methods=["POST"])
def stripe_webhook():
    payload = request.data
    sig_header = request.headers.get("Stripe-Signature", "")

    if STRIPE_WEBHOOK_SECRET:
        try:
            event = stripe.Webhook.construct_event(payload, sig_header, STRIPE_WEBHOOK_SECRET)
        except stripe.error.SignatureVerificationError:
            log_transaction("ERROR | Webhook signature verification failed")
            return "Bad signature", 400
    else:
        try:
            event = json.loads(payload)
        except json.JSONDecodeError:
            return "Bad payload", 400

    event_type = event.get("type", "")
    obj = event.get("data", {}).get("object", {})

    if event_type == "checkout.session.completed":
        _on_checkout_completed(obj)
    elif event_type == "invoice.payment_succeeded":
        _on_invoice_paid(obj)
    elif event_type == "customer.subscription.deleted":
        _on_subscription_cancelled(obj)

    return "", 200


def _on_checkout_completed(session: dict) -> None:
    meta = session.get("metadata") or {}
    tier = meta.get("tier", "")
    name = meta.get("name", "")
    email = session.get("customer_email") or meta.get("subscriber_email", "")
    amount = session.get("amount_total", 0)
    sid = session.get("id", "")

    if not email or not tier:
        log_transaction(f"WEBHOOK_INCOMPLETE | checkout.session.completed | {sid}")
        return

    status = upsert_subscriber(name, email, tier)
    log_transaction(f"PAYMENT_SUCCESS | {tier} | {email} | ${amount/100:.2f} | {sid} | subscriber={status}")
    sync_to_beehiiv(name, email, tier)
    record_jennifer_revenue(amount, tier, email, f"session={sid}")


def _on_invoice_paid(invoice: dict) -> None:
    email = invoice.get("customer_email", "")
    amount = invoice.get("amount_paid", 0)
    inv_id = invoice.get("id", "")
    billing_reason = invoice.get("billing_reason", "")

    if billing_reason == "subscription_cycle" and email:
        tier = "pro"
        sub_id = invoice.get("subscription", "")
        if sub_id:
            try:
                sub = stripe.Subscription.retrieve(sub_id)
                tier = (sub.metadata or {}).get("tier", "pro")
            except Exception:
                pass
        log_transaction(f"RENEWAL | {tier} | {email} | ${amount/100:.2f} | {inv_id}")
        record_jennifer_revenue(amount, tier, email, f"invoice={inv_id} renewal")


def _on_subscription_cancelled(subscription: dict) -> None:
    customer_id = subscription.get("customer", "")
    sub_id = subscription.get("id", "")
    meta = subscription.get("metadata") or {}
    tier = meta.get("tier", "unknown")
    log_transaction(f"SUBSCRIPTION_CANCELLED | {tier} | customer={customer_id} | {sub_id}")
    try:
        customer = stripe.Customer.retrieve(customer_id)
        email = customer.get("email", "")
        if email:
            update_subscriber_tier(email, "free")
            log_transaction(f"TIER_DOWNGRADED | {email} | {tier} -> free")
    except Exception as e:
        log_transaction(f"ERROR | subscription cancel handler: {e}")


# ── eBay OAuth Callback ────────────────────────────────────────────────────────

@app.route("/ebay/callback", methods=["GET"])
def ebay_callback():
    """Receives eBay OAuth authorization code and AUTO-EXCHANGES it for tokens."""
    import base64, urllib.parse, json as _json
    code = request.args.get("code", "")
    expires_in = request.args.get("expires_in", "299")
    full_url = request.url
    log_transaction(f"EBAY_CALLBACK | code={code[:40]}... | expires_in={expires_in}")

    if not code:
        return "<html><body><h2>No code received</h2></body></html>", 400

    # --- AUTO-EXCHANGE: swap code for tokens immediately on the server ---
    CLIENT_ID     = os.environ.get("EBAY_PROD_APP_ID", "")
    CLIENT_SECRET = os.environ.get("EBAY_PROD_CERT_ID", "")
    RUNAME        = os.environ.get("EBAY_PROD_RUNAME", "")
    API_KEY_FILE  = "/home/theoldguyai/scripts/api_key.txt"

    exchange_result = "⏳ Exchanging..."
    try:
        import requests as _req, re as _re
        creds = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
        decoded_code = urllib.parse.unquote(code)
        resp = _req.post(
            "https://api.ebay.com/identity/v1/oauth2/token",
            headers={"Authorization": f"Basic {creds}", "Content-Type": "application/x-www-form-urlencoded"},
            data={"grant_type": "authorization_code", "code": decoded_code, "redirect_uri": RUNAME},
            timeout=15
        )
        data = resp.json()
        if "access_token" in data:
            token   = data["access_token"]
            refresh = data.get("refresh_token", "")
            refresh_days = data.get("refresh_token_expires_in", 0) // 86400
            # Save to api_key.txt
            with open(API_KEY_FILE) as f:
                kc = f.read()
            kc = _re.sub(r'^EBAY_PROD_USER_TOKEN=.*$', f'EBAY_PROD_USER_TOKEN={token}', kc, flags=_re.MULTILINE)
            if 'EBAY_PROD_REFRESH_TOKEN=' in kc:
                kc = _re.sub(r'^EBAY_PROD_REFRESH_TOKEN=.*$', f'EBAY_PROD_REFRESH_TOKEN={refresh}', kc, flags=_re.MULTILINE)
            else:
                kc += f'\nEBAY_PROD_REFRESH_TOKEN={refresh}\n'
            with open(API_KEY_FILE, "w") as f:
                f.write(kc)
            log_transaction(f"EBAY_TOKEN_SAVED | access={len(token)}chars | refresh_valid={refresh_days}days")
            exchange_result = f"✅ SUCCESS! Tokens saved automatically.<br>Access token: {len(token)} chars (2h)<br>Refresh token: valid {refresh_days} days — auto-renews forever!"
        else:
            exchange_result = f"❌ Exchange failed: {data}"
    except Exception as e:
        exchange_result = f"❌ Error: {e}"

    return f"""
    <html><head><meta name="viewport" content="width=device-width,initial-scale=1"></head>
    <body style="font-family:monospace;padding:20px;background:#0a0a0a;color:#00ff00;">
    <h2 style="color:#ffcc00;">✅ eBay OAuth Code Received!</h2>
    <p><b>Code:</b> {code[:50]}...</p>
    <hr/>
    <h3 style="color:#00ffcc;">Auto-Exchange Result:</h3>
    <p style="font-size:16px;">{exchange_result}</p>
    <hr/>
    <p style="color:#888;">You can close this page. The pipeline is ready.</p>
    </body></html>
    """, 200


@app.route("/ebay/account-deletion", methods=["GET", "POST"])
def ebay_account_deletion():
    """eBay Marketplace Account Deletion notification endpoint (compliance)."""
    return "", 200


@app.route("/privacy", methods=["GET"])
def privacy():
    """Privacy policy page (required for eBay developer app registration)."""
    return """<!DOCTYPE html>
<html><head><title>Privacy Policy — OVDV</title>
<style>body{font-family:sans-serif;max-width:800px;margin:40px auto;padding:0 20px;color:#333;}
h1{color:#1a1a2e;}h2{color:#444;margin-top:30px;}p{line-height:1.7;}</style>
</head><body>
<h1>Privacy Policy</h1>
<p><strong>Overhill Valley Digital Ventures (OVDV)</strong> — Last updated: May 2026</p>

<h2>What We Collect</h2>
<p>We collect only the information necessary to process orders and provide our services. This includes order details, shipping addresses, and contact information provided during checkout. We do not collect or store eBay buyer personal data beyond what is required to fulfill a transaction.</p>

<h2>How We Use Your Information</h2>
<p>Information collected is used solely to fulfill orders, communicate shipping status, and comply with legal obligations. We do not sell, rent, or share your personal information with third parties except as required to fulfill your order (e.g., shipping carriers).</p>

<h2>eBay Data</h2>
<p>We do not persist eBay user data. Order information is used only for fulfillment and is not retained beyond the period required for transaction completion.</p>

<h2>Data Security</h2>
<p>We use industry-standard security measures to protect your information. All data transmissions are encrypted via HTTPS.</p>

<h2>Contact</h2>
<p>Questions about this policy? Email us at <a href="mailto:theoldguyai@gmail.com">theoldguyai@gmail.com</a></p>
</body></html>""", 200


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8090))
    app.run(host="0.0.0.0", port=port, debug=False)
