# Movie Magic — Smart Movie Ticket Booking System

A full-stack, cloud-ready smart movie ticket booking platform built with **Python, Flask, Boto3, Amazon DynamoDB, Amazon SNS, AWS IAM (EC2 Instance Profiles), and Amazon EC2**, with a seamless persistent **Local Demo Mode** so it works out of the box without AWS credentials.

---

## 1. Project Overview

**Movie Magic** delivers a complete cinema booking experience for both moviegoers and multiplex administrators. Users can discover movies with live multi-filter search, inspect cast/ratings/reviews, choose showtimes across cities and formats (IMAX 3D, Dolby Atmos, 4DX, 2D), use the **Smart Best-Seat Finder** to pick optimal contiguous seats automatically, apply promo codes, receive digital QR e-tickets, and cancel bookings with automatic seat release and notification alerts.

## 2. Problem Statement

Traditional movie ticket booking workflows suffer from manual queues, unclear seat pricing tiers, accidental double bookings during peak releases, lack of intelligent seat recommendations, and delayed booking confirmations. Theatre operators also need a unified cloud dashboard to manage movies, screens, schedules, cancellations, occupancy insights, and customer notifications securely without hardcoding cloud credentials.

**Movie Magic** addresses these challenges with:
- Atomic seat reservation and optimistic locking (`ConditionExpression` in DynamoDB; thread-safe file locking in Local Demo Mode).
- Algorithmic seat recommendation prioritizing sightlines, acoustics, tier preference, and orphan-gap avoidance.
- Event-driven **Amazon SNS** alerts for confirmations, cancellations, user signups, and admin broadcasts.
- Least-privilege **AWS IAM Role / EC2 Instance Profile** authentication with zero hardcoded access keys.

## 3. Key Features

### Moviegoer Experience
- **Cinematic Discovery:** Rotating hero spotlight, "Now Showing" & "Coming Soon" catalogs, live search and filtering by language, genre, and format.
- **Movie Details & Reviews:** Synopsis, cast, director, formats, interactive trailer preview modal, audience reviews & live rating updates.
- **Interactive Smart Seat Map:** Color-coded VIP Recliner, Premium Lounge, and Standard Classic tiers, curved laser screen indicator, live booked/available state, and **Auto-Pick Best Seats** recommender.
- **Dynamic Checkout & Promos:** Transparent price breakdown with convenience fee, GST, simulated payment methods (UPI / Card / Wallet), and promo codes (`MAGIC10`, `FIRST50`, `WEEKEND20`).
- **Digital E-Ticket & Cancellation:** Printable ticket pass with deterministic offline SVG QR code, SNS MessageId receipt, and one-click cancellation releasing seats back to inventory.
- **Accounts & My Bookings:** Password-hashed sign up / sign in, booking history, and ticket management.

### Admin Control Room (`/admin`)
- Real-time KPI cards (Revenue, Confirmed Bookings, Active Movies, Avg. Occupancy %, SNS Alerts).
- Revenue-by-movie and city-occupancy analytics charts.
- Full CRUD for **Movies**, **Theatres**, and **Showtimes**.
- Bookings management with cancellation & refund simulation.
- **Amazon SNS Notification Log** viewer and manual broadcast publisher.
- AWS environment & table health panel.

## 4. Technology Stack

| Layer | Technology |
| --- | --- |
| Backend | Python 3.12, Flask 3.0, Gunicorn |
| AWS SDK | Boto3 1.35 (Default Credential Provider Chain) |
| Frontend | HTML5, CSS3 (Responsive Obsidian/Gold Cinema Theme), Vanilla JavaScript |
| Database (AWS Mode) | Amazon DynamoDB (7 tables) |
| Database (Local Demo) | Persistent JSON Store (`instance/demo_data.json`, atomic writes + thread locks) |
| Notifications | Amazon SNS (`sns:Publish`) + Local Simulation Audit Log |
| Hosting | Amazon EC2 (Linux / Ubuntu / Amazon Linux 2023) |
| Access Management | AWS IAM Roles & EC2 Instance Profiles (Least Privilege) |

## 5. Project Folder Structure

```text
movie project/
├── app.py                   # Single-file Flask backend (routes, APIs, DynamoDB, SNS, Local mode)
├── requirements.txt         # Python dependencies
├── README.md                # Full setup & AWS deployment documentation
├── .env.example             # Non-secret environment variable template
├── .gitignore               # Git ignore rules
├── aws/
│   ├── iam-policy.json      # Least-privilege IAM policy for EC2 Instance Profile
│   └── deploy-ec2.sh        # Automated EC2 bootstrap script (venv + gunicorn + systemd)
├── templates/
│   ├── base.html            # Shared navbar, mode badge, footer
│   ├── index.html           # Homepage with spotlight hero & live filters
│   ├── movie_detail.html    # Movie info, showtimes & reviews
│   ├── booking.html         # Interactive seat map, Smart Picker & checkout
│   ├── ticket.html          # Printable QR e-ticket confirmation
│   ├── theatres.html        # Partner multiplexes showcase
│   ├── my_bookings.html     # User booking history & cancellation
│   ├── auth.html            # Login & registration forms
│   ├── admin.html           # Full CRUD & AWS/SNS admin console
│   └── error.html           # Branded 403 / 404 / 500 error pages
├── static/
│   ├── css/style.css        # Responsive design system
│   ├── js/script.js         # API client, filters, seat map, charts & modals
│   └── images/              # Bespoke movie posters & hero auditorium artwork
└── instance/
    └── demo_data.json       # Auto-generated persistent local demo database
```

## 6. Application Architecture

```text
[Browser / Mobile]
        │  HTTP / JSON REST API
        ▼
[Amazon EC2 — Nginx (optional) + Gunicorn + Flask (app.py)]
        │  IAM Instance Profile (Zero hardcoded AWS keys)
        ├──► [Amazon DynamoDB]  (movies, theatres, shows, bookings, users, reviews, notifications)
        └──► [Amazon SNS]       (BOOKING_CONFIRMED, BOOKING_CANCELLED, USER_REGISTERED, ADMIN_BROADCAST)

When AWS credentials/tables are unreachable and APP_MODE=auto (or APP_MODE=local):
        ├──► [LocalJSONStore]   (instance/demo_data.json — persisted across restarts)
        └──► [Simulated SNS]    (logged locally + visible in Admin Console)
```

## 7. DynamoDB Table Design

Create these 7 tables in your AWS region (default `ap-south-1`, billing mode `PAY_PER_REQUEST` recommended):

| Logical Table | Env Variable | Default Table Name | Partition Key (PK) | Sort Key (SK) |
| --- | --- | --- | --- | --- |
| Movies | `DYNAMODB_MOVIES_TABLE` | `moviemagic-movies` | `movie_id` (`S`) | — |
| Theatres | `DYNAMODB_THEATRES_TABLE` | `moviemagic-theatres` | `theatre_id` (`S`) | — |
| Shows | `DYNAMODB_SHOWS_TABLE` | `moviemagic-shows` | `show_id` (`S`) | — |
| Bookings | `DYNAMODB_BOOKINGS_TABLE` | `moviemagic-bookings` | `booking_id` (`S`) | — |
| Users | `DYNAMODB_USERS_TABLE` | `moviemagic-users` | `user_id` (`S`) | — |
| Reviews | `DYNAMODB_REVIEWS_TABLE` | `moviemagic-reviews` | `movie_id` (`S`) | `review_id` (`S`) |
| Notifications | `DYNAMODB_NOTIFICATIONS_TABLE` | `moviemagic-notifications` | `notification_id` (`S`) | — |

### AWS CLI Table Creation Commands

```bash
export REGION=ap-south-1

aws dynamodb create-table --region $REGION --table-name moviemagic-movies \
  --attribute-definitions AttributeName=movie_id,AttributeType=S \
  --key-schema AttributeName=movie_id,KeyType=HASH --billing-mode PAY_PER_REQUEST

aws dynamodb create-table --region $REGION --table-name moviemagic-theatres \
  --attribute-definitions AttributeName=theatre_id,AttributeType=S \
  --key-schema AttributeName=theatre_id,KeyType=HASH --billing-mode PAY_PER_REQUEST

aws dynamodb create-table --region $REGION --table-name moviemagic-shows \
  --attribute-definitions AttributeName=show_id,AttributeType=S \
  --key-schema AttributeName=show_id,KeyType=HASH --billing-mode PAY_PER_REQUEST

aws dynamodb create-table --region $REGION --table-name moviemagic-bookings \
  --attribute-definitions AttributeName=booking_id,AttributeType=S \
  --key-schema AttributeName=booking_id,KeyType=HASH --billing-mode PAY_PER_REQUEST

aws dynamodb create-table --region $REGION --table-name moviemagic-users \
  --attribute-definitions AttributeName=user_id,AttributeType=S \
  --key-schema AttributeName=user_id,KeyType=HASH --billing-mode PAY_PER_REQUEST

aws dynamodb create-table --region $REGION --table-name moviemagic-reviews \
  --attribute-definitions AttributeName=movie_id,AttributeType=S AttributeName=review_id,AttributeType=S \
  --key-schema AttributeName=movie_id,KeyType=HASH AttributeName=review_id,KeyType=RANGE --billing-mode PAY_PER_REQUEST

aws dynamodb create-table --region $REGION --table-name moviemagic-notifications \
  --attribute-definitions AttributeName=notification_id,AttributeType=S \
  --key-schema AttributeName=notification_id,KeyType=HASH --billing-mode PAY_PER_REQUEST
```

## 8. IAM Role & Permission Requirements

1. Create an IAM Policy named `MovieMagicLeastPrivilegePolicy` using [`aws/iam-policy.json`](aws/iam-policy.json) (replace `ACCOUNT_ID` and region if different).
2. Create an IAM Role named `MovieMagicEC2Role` with trusted entity **AWS service → EC2**.
3. Attach `MovieMagicLeastPrivilegePolicy` to `MovieMagicEC2Role`.
4. Attach `MovieMagicEC2Role` to your EC2 instance as an **Instance Profile**.
5. **Security Rule:** Do NOT store `AWS_ACCESS_KEY_ID` or `AWS_SECRET_ACCESS_KEY` anywhere in code, `.env`, or frontend files. Boto3 retrieves short-lived rotated credentials from EC2 Instance Metadata Service (IMDSv2) automatically.

## 9. Amazon SNS Topic Configuration

```bash
aws sns create-topic --region ap-south-1 --name moviemagic-notifications
# Copy the returned TopicArn into SNS_TOPIC_ARN in your environment.

# Optional: subscribe an email endpoint for testing
aws sns subscribe --region ap-south-1 \
  --topic-arn arn:aws:sns:ap-south-1:ACCOUNT_ID:moviemagic-notifications \
  --protocol email \
  --notification-endpoint your-email@example.com
```
Confirm the subscription link sent to your inbox.

## 10. Local Installation & Running

```bash
# 1. Create and activate virtual environment
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# Linux / macOS:
source .venv/bin/activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Start application (Local Demo Mode activates automatically if AWS isn't configured)
python app.py
```

Open **http://127.0.0.1:5000** in your browser.

### Default Demo Accounts (Local Mode)
- **Customer:** `alex@moviemagic.local` / `User@123`
- **Admin Console:** `admin@moviemagic.local` / `Admin@123`

## 11. Environment Variable Configuration

Copy `.env.example` to `.env` for custom non-secret configuration:

| Variable | Default | Description |
| --- | --- | --- |
| `APP_MODE` | `auto` | `auto` (AWS with local fallback), `local`, or `aws` |
| `SECRET_KEY` | auto-generated | Flask session signing secret |
| `PORT` | `5000` | Server listening port |
| `AWS_REGION` | `ap-south-1` | Target AWS region |
| `DYNAMODB_*_TABLE` | `moviemagic-*` | DynamoDB table names |
| `SNS_TOPIC_ARN` | *(empty)* | Amazon SNS Topic ARN for live publishing |

## 12. AWS EC2 Deployment Steps

1. Launch an **Amazon Linux 2023** or **Ubuntu 22.04/24.04** `t3.micro` / `t3.small` instance.
2. Security Group inbound rules: SSH (`22` from your IP), HTTP (`80`), and optionally `5000` for direct testing.
3. Attach the **`MovieMagicEC2Role`** IAM Instance Profile to the EC2 instance.
4. Copy project files to `/opt/moviemagic`, configure `.env` with `APP_MODE=aws`, `AWS_REGION`, table names, `SNS_TOPIC_ARN`, and a random `SECRET_KEY`.
5. Run `bash aws/deploy-ec2.sh` to install Python packages, verify Gunicorn, and configure a systemd service.
6. Verify deployment via `curl http://localhost:5000/api/health` and confirm `"mode": "aws"`.

## 13. Testing Instructions

Run smoke tests against the running server:
- Homepage (`GET /`) and all pages (`/theatres`, `/login`, `/register`, `/movies/mov-orbit-zero`).
- API health check (`GET /api/health`).
- Movie filtering (`GET /api/movies?genre=Sci-Fi&format=IMAX`).
- Showtimes (`GET /api/shows?movie_id=mov-orbit-zero`).
- Smart seat recommendation (`GET /api/shows/<show_id>/recommend-seats?count=2&preference=center`).
- End-to-end booking creation (`POST /api/bookings`), promo validation (`POST /api/promo/validate`), e-ticket rendering (`/tickets/<booking_id>`), and cancellation (`POST /api/bookings/<booking_id>/cancel`).
- Admin dashboard authentication & CRUD operations (movies, theatres, shows, SNS broadcast).
- Restart verification confirming `instance/demo_data.json` preserves records.
