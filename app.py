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


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8090))
    app.run(host="0.0.0.0", port=port, debug=False)
