# Margin Mate

The profit & inventory tracker for online resellers — *every sale, every cent, every margin.*

A local dashboard that connects to your inbox via IMAP, auto-detects order emails, tracks inventory with FIFO costing, and shows your true margins after fees, postage, and cost of goods — from sourcing through to tax time. Your data stays on your machine. Pick from three built-in themes (Money & Ink, Daylight, Midnight) in Settings → Appearance.

## Features

- Automatically scans emails from **Target, Kmart, BigW, Amazon, Shopify**
- Detects order confirmed, shipped, and cancelled/refunded emails
- Extracts order numbers, item names, tracking numbers, and carrier links
- Inventory management — track stock, record sales, calculate revenue & profit

## Setup

### 1. Requirements

- Python 3.10+
- Gmail account with IMAP enabled

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Configure

Copy the example config and fill in your details:

```bash
cp config.example.json config.json
```

Edit `config.json` with your Gmail address and an [app password](https://myaccount.google.com/apppasswords).

> **Note:** You must enable 2-factor authentication on your Google account before you can generate an app password.

### 4. Run

```bash
python app.py
```

Or on Windows, double-click `start.bat`.

Open [http://localhost:5000](http://localhost:5000) in your browser.

## Config

| Field | Description |
|-------|-------------|
| `imap.username` | Your Gmail address |
| `imap.password` | Gmail app password (not your account password) |
| `imap.scan_days_back` | How many days of emails to scan on first run |
| `imap.check_interval_seconds` | How often to auto-check emails (default: 300s) |

## Supported Carriers

Australia Post, StarTrack, GoPeople, Couriers Please, DHL, FedEx, UPS, Amazon Logistics, Sendle, Aramex/Fastway, TNT, Toll, Hunter Express

## Notes

- `config.json` and `orders.db` are gitignored — your credentials and order data stay local
- Emails are never stored, only the extracted order data
