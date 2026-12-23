"""
Movie Magic: Smart Movie Ticket Booking System
Single-file Flask backend supporting:
  - AWS Mode: Amazon DynamoDB (CRUD) + Amazon SNS (Notifications) via IAM Instance Profile / Boto3 default chain
  - Local Demo Mode: Persistent JSON storage (instance/demo_data.json) + simulated SNS notification log
Security: Never hardcodes AWS access keys or secret keys. Uses environment variables only for non-secret config.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
import secrets
import threading
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import wraps
from pathlib import Path
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
from flask import (
    Flask,
    abort,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


# ---------------------------------------------------------------------------
# 1. CONFIGURATION & LOGGING
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"
INSTANCE_DIR.mkdir(parents=True, exist_ok=True)
LOCAL_DB_PATH = INSTANCE_DIR / "demo_data.json"

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("moviemagic")

APP_MODE_CONFIG = os.environ.get("APP_MODE", "auto").strip().lower()
AWS_REGION = os.environ.get("AWS_REGION", os.environ.get("AWS_DEFAULT_REGION", "ap-south-1")).strip()
SNS_TOPIC_ARN = os.environ.get("SNS_TOPIC_ARN", "").strip()

TABLES = {
    "movies": os.environ.get("DYNAMODB_MOVIES_TABLE", "moviemagic-movies").strip(),
    "theatres": os.environ.get("DYNAMODB_THEATRES_TABLE", "moviemagic-theatres").strip(),
    "shows": os.environ.get("DYNAMODB_SHOWS_TABLE", "moviemagic-shows").strip(),
    "bookings": os.environ.get("DYNAMODB_BOOKINGS_TABLE", "moviemagic-bookings").strip(),
    "users": os.environ.get("DYNAMODB_USERS_TABLE", "moviemagic-users").strip(),
    "reviews": os.environ.get("DYNAMODB_REVIEWS_TABLE", "moviemagic-reviews").strip(),
    "notifications": os.environ.get("DYNAMODB_NOTIFICATIONS_TABLE", "moviemagic-notifications").strip(),
}

CONVENIENCE_FEE_PER_TICKET = 28.0
TAX_RATE = 0.18  # 18% GST on convenience fee + 0% extra complexity for clarity
PROMO_CODES: dict[str, dict[str, Any]] = {
    "MAGIC10": {"type": "percent", "value": 10, "min_amount": 300, "max_discount": 200, "label": "10% off up to ₹200"},
    "FIRST50": {"type": "flat", "value": 50, "min_amount": 250, "max_discount": 50, "label": "₹50 flat off first booking"},
    "WEEKEND20": {"type": "percent", "value": 20, "min_amount": 600, "max_discount": 300, "label": "20% off orders ₹600+"},
}

app = Flask(__name__, template_folder="templates", static_folder="static")
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["JSON_SORT_KEYS"] = False


# ---------------------------------------------------------------------------
# 2. HELPERS (DATES, DECIMAL CONVERSION, VALIDATION, QR MATRIX)
# ---------------------------------------------------------------------------

def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def today_local() -> datetime:
    # Use IST-like offset for consistent show dates with user display
    return datetime.now()


def to_decimal(obj: Any) -> Any:
    """Convert floats recursively to Decimal for DynamoDB writes."""
    if isinstance(obj, float):
        return Decimal(str(round(obj, 2)))
    if isinstance(obj, dict):
        return {k: to_decimal(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [to_decimal(v) for v in obj]
    return obj


def from_decimal(obj: Any) -> Any:
    """Convert DynamoDB Decimals back to int/float for JSON serialization."""
    if isinstance(obj, Decimal):
        if obj % 1 == 0:
            return int(obj)
        return float(obj)
    if isinstance(obj, set):
        return list(obj)
    if isinstance(obj, dict):
        return {k: from_decimal(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [from_decimal(v) for v in obj]
    return obj


def row_label(index: int) -> str:
    return chr(ord("A") + index)


def seat_tier_for_row(row_idx: int, total_rows: int) -> str:
    """Assign VIP (back rows), Premium (middle), Standard (front)."""
    if total_rows <= 4:
        return "vip" if row_idx == total_rows - 1 else "standard"
    if row_idx >= total_rows - 2:
        return "vip"
    if row_idx >= max(2, total_rows // 3):
        return "premium"
    return "standard"


def parse_seat_id(seat_id: str) -> tuple[int, int] | None:
    match = re.fullmatch(r"([A-Z])(\d{1,2})", seat_id.strip().upper())
    if not match:
        return None
    r_idx = ord(match.group(1)) - ord("A")
    c_idx = int(match.group(2)) - 1
    if r_idx < 0 or c_idx < 0:
        return None
    return r_idx, c_idx


def is_valid_email(email: str) -> bool:
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", (email or "").strip()))


def is_valid_phone(phone: str) -> bool:
    digits = re.sub(r"\D", "", phone or "")
    return 7 <= len(digits) <= 15


def generate_booking_code() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "MM-" + "".join(secrets.choice(alphabet) for _ in range(6))


def compute_pricing(subtotal: float, seat_count: int, promo_code: str = "") -> dict[str, Any]:
    subtotal = round(float(subtotal), 2)
    promo_applied = ""
    promo_label = ""
    discount = 0.0
    code = (promo_code or "").strip().upper()
    if code and code in PROMO_CODES:
        rule = PROMO_CODES[code]
        if subtotal >= rule["min_amount"]:
            if rule["type"] == "percent":
                discount = min(subtotal * rule["value"] / 100.0, rule["max_discount"])
            else:
                discount = min(float(rule["value"]), subtotal)
            discount = round(discount, 2)
            promo_applied = code
            promo_label = rule["label"]
    convenience_fee = round(CONVENIENCE_FEE_PER_TICKET * seat_count, 2)
    tax = round(convenience_fee * TAX_RATE, 2)
    total = round(max(0.0, subtotal - discount + convenience_fee + tax), 2)
    return {
        "subtotal": subtotal,
        "discount": discount,
        "promo_code": promo_applied,
        "promo_label": promo_label,
        "convenience_fee": convenience_fee,
        "tax": tax,
        "total_amount": total,
    }


def recommend_best_seats(
    rows: int,
    cols: int,
    booked_seats: set[str],
    count: int = 2,
    preference: str = "center",
    pricing: dict[str, float] | None = None,
) -> dict[str, Any]:
    """
    Smart seat recommendation engine:
    Finds the highest-scoring contiguous block of `count` seats that respects
    row sightlines, center offset, user tier preference, and penalizes leaving
    single-seat orphan gaps on either side.
    """
    count = max(1, min(int(count), min(8, cols)))
    pricing = pricing or {"vip": 520, "premium": 340, "standard": 220}
    candidates: list[dict[str, Any]] = []
    center_col = (cols - 1) / 2.0
    ideal_row = rows * 0.62  # Golden acoustic & viewing zone

    for r in range(rows):
        tier = seat_tier_for_row(r, rows)
        r_char = row_label(r)
        for start in range(cols - count + 1):
            block = [f"{r_char}{c + 1}" for c in range(start, start + count)]
            if any(s in booked_seats for s in block):
                continue

            # Center proximity score (0..100)
            block_center = start + (count - 1) / 2.0
            center_dist = abs(block_center - center_col) / max(1.0, center_col)
            center_score = (1.0 - center_dist) * 45.0

            # Sightline row score
            row_dist = abs(r - ideal_row) / max(1.0, rows)
            row_score = (1.0 - row_dist) * 35.0

            # Tier preference bonus
            pref_score = 0.0
            if preference == "vip":
                pref_score = 32.0 if tier == "vip" else (12.0 if tier == "premium" else 0.0)
            elif preference == "value":
                pref_score = 32.0 if tier == "standard" else (14.0 if tier == "premium" else 2.0)
            else:  # center / best view
                pref_score = 22.0 if tier == "premium" else (14.0 if tier == "vip" else 8.0)

            # Orphan gap penalty (avoid leaving a lone empty seat beside booked/edge)
            orphan_penalty = 0.0
            if start > 0:
                left_seat = f"{r_char}{start}"
                left_blocked = (start == 1) or (f"{r_char}{start - 1}" in booked_seats)
                if left_seat not in booked_seats and left_blocked:
                    orphan_penalty += 14.0
            if start + count < cols:
                right_seat = f"{r_char}{start + count + 1}"
                right_blocked = (start + count == cols - 1) or (f"{r_char}{start + count + 2}" in booked_seats)
                if right_seat not in booked_seats and right_blocked:
                    orphan_penalty += 14.0

            total_score = round(center_score + row_score + pref_score - orphan_penalty, 2)
            unit_price = float(pricing.get(tier, 250))
            candidates.append(
                {
                    "seats": block,
                    "row": r_char,
                    "tier": tier,
                    "score": total_score,
                    "unit_price": unit_price,
                    "total_price": round(unit_price * count, 2),
                    "reason": (
                        "Best sightline & center acoustic zone"
                        if preference == "center"
                        else ("Plush back-row recliner experience" if preference == "vip" else "Lowest price with clear view")
                    ),
                }
            )

    if not candidates:
        return {"seats": [], "tier": None, "score": 0, "reason": "No contiguous seats available for this group size."}

    candidates.sort(key=lambda x: x["score"], reverse=True)
    return candidates[0]


def generate_ticket_qr_svg(code: str, size: int = 132) -> str:
    """
    Generate a clean deterministic QR-style SVG matrix from the booking reference
    (zero external image/API dependencies so e-tickets render offline and in print).
    """
    grid = 21
    cell = size / grid
    digest = hashlib.sha256(f"MOVIEMAGIC::{code}".encode("utf-8")).digest()
    bits = "".join(f"{b:08b}" for b in digest)

    def in_finder(r: int, c: int) -> tuple[bool, bool]:
        for fr, fc in ((0, 0), (0, grid - 7), (grid - 7, 0)):
            if fr <= r < fr + 7 and fc <= c < fc + 7:
                lr, lc = r - fr, c - fc
                border = lr in (0, 6) or lc in (0, 6)
                center = 2 <= lr <= 4 and 2 <= lc <= 4
                return True, (border or center)
        return False, False

    rects = []
    bit_idx = 0
    for r in range(grid):
        for c in range(grid):
            is_f, fill_f = in_finder(r, c)
            if is_f:
                filled = fill_f
            elif r == 6 or c == 6:
                filled = (r + c) % 2 == 0
            elif (r < 8 and c < 8) or (r < 8 and c >= grid - 8) or (r >= grid - 8 and c < 8):
                filled = False
            else:
                filled = bits[bit_idx % len(bits)] == "1"
                bit_idx += 1
            if filled:
                rects.append(
                    f'<rect x="{c * cell:.2f}" y="{r * cell:.2f}" width="{cell + 0.15:.2f}" height="{cell + 0.15:.2f}" rx="0.6" fill="#0B0D14"/>'
                )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
        f'width="{size}" height="{size}" role="img" aria-label="Ticket QR code for {code}">'
        f'<rect width="{size}" height="{size}" rx="8" fill="#FFFFFF"/>'
        f'{"".join(rects)}</svg>'
    )


# ---------------------------------------------------------------------------
# 3. REALISTIC MOVIE MAGIC SEED DATA
# ---------------------------------------------------------------------------

def build_seed_data() -> dict[str, list[dict[str, Any]]]:
    base_dt = today_local()
    now_iso = utc_now_iso()

    movies = [
        {
            "movie_id": "mov-orbit-zero",
            "title": "Orbit Zero",
            "tagline": "When the tether snaps, gravity becomes a memory.",
            "genre": ["Sci-Fi", "Thriller"],
            "language": "English",
            "duration_mins": 148,
            "certification": "UA 13+",
            "rating": 9.1,
            "votes": 14820,
            "status": "now_showing",
            "release_date": (base_dt - timedelta(days=9)).strftime("%Y-%m-%d"),
            "poster_url": "/static/images/orbit-zero.jpg",
            "banner_url": "/static/images/hero-cinema.jpg",
            "director": "Elena Vance",
            "cast": ["Rohan Mehta", "Clara Lindholm", "Marcus Hale", "Tessa Okonkwo"],
            "synopsis": (
                "A salvage engineer aboard humanity's last sunlit orbital ring uncovers a cascading structural failure "
                "hidden for years. With ninety minutes before atmospheric re-entry, she must orchestrate an impossible "
                "spacewalk across a fractured horizon to bring the crew home."
            ),
            "formats": ["IMAX 3D", "Dolby Atmos", "2D"],
            "trailer_note": "Official Theatrical Trailer — 2m 34s · Shot for IMAX",
            "created_at": now_iso,
        },
        {
            "movie_id": "mov-velvet-rain",
            "title": "Velvet Rain",
            "tagline": "Every streetlamp hides a confession.",
            "genre": ["Mystery", "Crime", "Noir"],
            "language": "English",
            "duration_mins": 129,
            "certification": "A",
            "rating": 8.7,
            "votes": 9410,
            "status": "now_showing",
            "release_date": (base_dt - timedelta(days=14)).strftime("%Y-%m-%d"),
            "poster_url": "/static/images/velvet-rain.jpg",
            "banner_url": "/static/images/hero-cinema.jpg",
            "director": "Vikram Rao",
            "cast": ["Kabir Nair", "Sofia Moreau", "Daniel Cho", "Maya Iyer"],
            "synopsis": (
                "When a renowned jazz archivist vanishes during the city's fiercest midnight downpour, a weary detective "
                "follows a trail of crimson vinyl sleeves and coded tram tickets through a neon-drenched underworld "
                "where memory itself can be bought."
            ),
            "formats": ["Dolby Atmos", "2D"],
            "trailer_note": "Official Noir Teaser — 2m 08s · 35mm Restoration Grade",
            "created_at": now_iso,
        },
        {
            "movie_id": "mov-ember-crown",
            "title": "Ember Crown",
            "tagline": "Rise from ash. Reclaim the sky.",
            "genre": ["Fantasy", "Adventure", "Action"],
            "language": "Hindi",
            "duration_mins": 156,
            "certification": "UA 13+",
            "rating": 8.9,
            "votes": 21350,
            "status": "now_showing",
            "release_date": (base_dt - timedelta(days=5)).strftime("%Y-%m-%d"),
            "poster_url": "/static/images/ember-crown.jpg",
            "banner_url": "/static/images/hero-cinema.jpg",
            "director": "Aarav Kulkarni",
            "cast": ["Devika Sharma", "Siddharth Menon", "Zoya Kapoor", "Karan Bedi"],
            "synopsis": (
                "Above the shrouded mountain citadels, the ancient fire-keepers awaken after a century of silence. "
                "A young cartographer discovers the forgotten ember seal that can unite four warring sky kingdoms "
                "before the winter eclipse consumes the realm."
            ),
            "formats": ["IMAX", "3D", "Dolby Atmos", "2D"],
            "trailer_note": "Epic Fantasy Trailer — 3m 02s · Atmos Master",
            "created_at": now_iso,
        },
        {
            "movie_id": "mov-monsoon-letters",
            "title": "Monsoon Letters",
            "tagline": "Some journeys begin the moment the train departs.",
            "genre": ["Romance", "Drama"],
            "language": "Tamil",
            "duration_mins": 134,
            "certification": "U",
            "rating": 9.3,
            "votes": 17640,
            "status": "now_showing",
            "release_date": (base_dt - timedelta(days=11)).strftime("%Y-%m-%d"),
            "poster_url": "/static/images/monsoon-letters.svg",
            "banner_url": "/static/images/hero-cinema.jpg",
            "director": "Ananya Krishnan",
            "cast": ["Arjun Sundaram", "Meera Raghavan", "Prakash Rajeev", "Neha Joseph"],
            "synopsis": (
                "Every July for seven years, two strangers exchange handwritten letters left inside a brass-lit station "
                "reading room during the coastal monsoon. A missed night express finally puts them on the same platform "
                "— with only one hour before dawn."
            ),
            "formats": ["2D", "Dolby Atmos"],
            "trailer_note": "Musical First Look — 2m 21s",
            "created_at": now_iso,
        },
        {
            "movie_id": "mov-apex-thunder",
            "title": "Apex Thunder",
            "tagline": "Brakes are for yesterday.",
            "genre": ["Action", "Sports"],
            "language": "English",
            "duration_mins": 138,
            "certification": "UA 13+",
            "rating": 8.5,
            "votes": 11280,
            "status": "now_showing",
            "release_date": (base_dt - timedelta(days=3)).strftime("%Y-%m-%d"),
            "poster_url": "/static/images/apex-thunder.jpg",
            "banner_url": "/static/images/hero-cinema.jpg",
            "director": "Lucas Brandt",
            "cast": ["Liam Carter", "Priya Desai", "Kenji Takahashi", "Mateo Silva"],
            "synopsis": (
                "A disgraced aerodynamics prodigy teams up with a fearless street-circuit driver to build an electric "
                "endurance prototype in ninety days. Under torrential floodlights along the coast, one midnight lap "
                "decides who owns the future of speed."
            ),
            "formats": ["IMAX", "4DX", "Dolby Atmos", "2D"],
            "trailer_note": "High-Octane Trailer — 2m 15s · Recorded Live on Track",
            "created_at": now_iso,
        },
        {
            "movie_id": "mov-clockwork-garden",
            "title": "Clockwork Garden",
            "tagline": "Where brass gears bloom into wonder.",
            "genre": ["Animation", "Family", "Adventure"],
            "language": "English",
            "duration_mins": 106,
            "certification": "U",
            "rating": 9.0,
            "votes": 5240,
            "status": "coming_soon",
            "release_date": (base_dt + timedelta(days=12)).strftime("%Y-%m-%d"),
            "poster_url": "/static/images/clockwork-garden.jpg",
            "banner_url": "/static/images/hero-cinema.jpg",
            "director": "Hana Sato",
            "cast": ["Maya Lin", "Oliver Brooks", "Nila Rao", "Samir Patel"],
            "synopsis": (
                "High above the clouds drifts a glowing botanical greenhouse powered by singing brass gears. "
                "When its lantern fireflies begin to dim, a curious red fox and an apprentice tinkerer race across "
                "the sky islands to restore the garden's golden spring."
            ),
            "formats": ["3D", "2D"],
            "trailer_note": "Animated Sneak Peek — 1m 52s",
            "created_at": now_iso,
        },
    ]

    theatres = [
        {
            "theatre_id": "th-lumiere-blr",
            "name": "Lumière Grand IMAX",
            "city": "Bengaluru",
            "address": "Level 4, Orion Sky District, MG Road, Bengaluru",
            "amenities": ["IMAX Laser", "Dolby Atmos", "VIP Recliners", "Gourmet Café", "Valet Parking"],
            "rating": 4.9,
            "screens": [
                {"screen_id": "scr-1", "name": "Audi 1 · IMAX", "format": "IMAX 3D", "rows": 8, "cols": 12},
                {"screen_id": "scr-2", "name": "Audi 2 · Atmos", "format": "Dolby Atmos", "rows": 7, "cols": 10},
            ],
            "created_at": now_iso,
        },
        {
            "theatre_id": "th-velvet-blr",
            "name": "Velvet Dome Multiplex",
            "city": "Bengaluru",
            "address": "Indiranagar 100 Feet Road, Bengaluru",
            "amenities": ["Dolby Atmos", "4DX Motion", "Couple Loungers", "Craft Popcorn Bar"],
            "rating": 4.7,
            "screens": [
                {"screen_id": "scr-3", "name": "Screen A · 4DX", "format": "4DX", "rows": 7, "cols": 10},
                {"screen_id": "scr-4", "name": "Screen B · Luxe", "format": "2D", "rows": 6, "cols": 10},
            ],
            "created_at": now_iso,
        },
        {
            "theatre_id": "th-royal-mum",
            "name": "Royal Harbour Cinemas",
            "city": "Mumbai",
            "address": "Bandra West Promenade, Mumbai",
            "amenities": ["IMAX", "Dolby Atmos", "Gold Lounge", "Wheelchair Access", "EV Charging"],
            "rating": 4.8,
            "screens": [
                {"screen_id": "scr-5", "name": "Grand Hall 1", "format": "IMAX", "rows": 8, "cols": 12},
                {"screen_id": "scr-6", "name": "Boutique 2", "format": "2D", "rows": 6, "cols": 10},
            ],
            "created_at": now_iso,
        },
        {
            "theatre_id": "th-coromandel-che",
            "name": "Coromandel Cineplex",
            "city": "Chennai",
            "address": "Phoenix Boulevard, Velachery, Chennai",
            "amenities": ["Dolby Atmos", "RGB Laser 4K", "Artisanal Café", "Express Kiosks"],
            "rating": 4.8,
            "screens": [
                {"screen_id": "scr-7", "name": "Laser Audi 1", "format": "Dolby Atmos", "rows": 8, "cols": 10},
                {"screen_id": "scr-8", "name": "Classic Audi 2", "format": "2D", "rows": 6, "cols": 10},
            ],
            "created_at": now_iso,
        },
    ]

    # Deterministic realistic pre-booked seats helper
    def sample_booked(seed_key: str, rows: int, cols: int, ratio: float) -> list[str]:
        rng = random.Random(seed_key)
        all_seats = [f"{row_label(r)}{c + 1}" for r in range(rows) for c in range(cols)]
        k = int(len(all_seats) * ratio)
        return sorted(rng.sample(all_seats, min(k, len(all_seats))))

    shows: list[dict[str, Any]] = []
    time_slots = [
        ("10:30 AM", {"vip": 420, "premium": 280, "standard": 180}),
        ("02:15 PM", {"vip": 490, "premium": 320, "standard": 210}),
        ("06:45 PM", {"vip": 560, "premium": 360, "standard": 240}),
        ("09:50 PM", {"vip": 540, "premium": 340, "standard": 220}),
    ]
    active_movies = [m for m in movies if m["status"] == "now_showing"]

    # Generate 5 days of curated schedules across all theatres
    for day_offset in range(5):
        d_str = (base_dt + timedelta(days=day_offset)).strftime("%Y-%m-%d")
        for t_idx, th in enumerate(theatres):
            for s_idx, scr in enumerate(th["screens"]):
                # Assign 2 movies per screen per day for crisp variety
                m1 = active_movies[(t_idx + s_idx + day_offset) % len(active_movies)]
                m2 = active_movies[(t_idx + s_idx + day_offset + 2) % len(active_movies)]
                for slot_idx, (t_str, base_price) in enumerate(time_slots):
                    if (s_idx + slot_idx) % 2 == 1 and day_offset >= 3:
                        continue
                    mov = m1 if slot_idx < 2 else m2
                    fmt = scr["format"] if scr["format"] in mov["formats"] else mov["formats"][0]
                    price_bump = 80 if "IMAX" in fmt else (50 if "4DX" in fmt else (25 if "Atmos" in fmt else 0))
                    pricing = {k: v + price_bump for k, v in base_price.items()}
                    show_id = f"sh-{d_str.replace('-', '')}-{t_idx}{s_idx}-{slot_idx}"
                    occupancy = 0.18 + ((day_offset == 0) * 0.25) + ((slot_idx == 2) * 0.20)
                    booked = sample_booked(show_id, scr["rows"], scr["cols"], min(0.72, occupancy))
                    shows.append(
                        {
                            "show_id": show_id,
                            "movie_id": mov["movie_id"],
                            "theatre_id": th["theatre_id"],
                            "screen_id": scr["screen_id"],
                            "screen_name": scr["name"],
                            "show_date": d_str,
                            "show_time": t_str,
                            "format": fmt,
                            "language": mov["language"],
                            "pricing": pricing,
                            "rows": scr["rows"],
                            "cols": scr["cols"],
                            "booked_seats": booked,
                            "status": "active",
                            "created_at": now_iso,
                        }
                    )

    users = [
        {
            "user_id": "usr-admin-01",
            "name": "Movie Magic Admin",
            "email": "admin@moviemagic.local",
            "phone": "+91 98000 00001",
            "password_hash": generate_password_hash("Admin@123"),
            "role": "admin",
            "city": "Bengaluru",
            "created_at": now_iso,
        },
        {
            "user_id": "usr-demo-01",
            "name": "Alex Rivera",
            "email": "alex@moviemagic.local",
            "phone": "+91 98765 43210",
            "password_hash": generate_password_hash("User@123"),
            "role": "customer",
            "city": "Bengaluru",
            "created_at": now_iso,
        },
    ]

    # Pre-seed 2 bookings tied to actual first shows so My Bookings & Admin look alive immediately
    first_show = shows[0]
    second_show = shows[2]
    b1_seats = ["E5", "E6"]
    b2_seats = ["D4", "D5", "D6"]
    for s in b1_seats:
        if s not in first_show["booked_seats"]:
            first_show["booked_seats"].append(s)
    for s in b2_seats:
        if s not in second_show["booked_seats"]:
            second_show["booked_seats"].append(s)
    first_show["booked_seats"].sort()
    second_show["booked_seats"].sort()

    m_map = {m["movie_id"]: m for m in movies}
    t_map = {t["theatre_id"]: t for t in theatres}

    p1 = compute_pricing(first_show["pricing"]["premium"] * 2, 2, "MAGIC10")
    p2 = compute_pricing(second_show["pricing"]["premium"] * 3, 3, "")

    bookings = [
        {
            "booking_id": "bkg-seed-1001",
            "booking_code": "MM-ORBT42",
            "user_id": "usr-demo-01",
            "customer_name": "Alex Rivera",
            "customer_email": "alex@moviemagic.local",
            "customer_phone": "+91 98765 43210",
            "show_id": first_show["show_id"],
            "movie_id": first_show["movie_id"],
            "movie_title": m_map[first_show["movie_id"]]["title"],
            "poster_url": m_map[first_show["movie_id"]]["poster_url"],
            "theatre_name": t_map[first_show["theatre_id"]]["name"],
            "city": t_map[first_show["theatre_id"]]["city"],
            "screen_name": first_show["screen_name"],
            "show_date": first_show["show_date"],
            "show_time": first_show["show_time"],
            "format": first_show["format"],
            "seats": b1_seats,
            "seat_tiers": {s: "premium" for s in b1_seats},
            **p1,
            "payment_method": "UPI",
            "status": "confirmed",
            "sns_message_id": "local-sns-seed-1001",
            "created_at": now_iso,
            "updated_at": now_iso,
        },
        {
            "booking_id": "bkg-seed-1002",
            "booking_code": "MM-VELV88",
            "user_id": "usr-demo-01",
            "customer_name": "Alex Rivera",
            "customer_email": "alex@moviemagic.local",
            "customer_phone": "+91 98765 43210",
            "show_id": second_show["show_id"],
            "movie_id": second_show["movie_id"],
            "movie_title": m_map[second_show["movie_id"]]["title"],
            "poster_url": m_map[second_show["movie_id"]]["poster_url"],
            "theatre_name": t_map[second_show["theatre_id"]]["name"],
            "city": t_map[second_show["theatre_id"]]["city"],
            "screen_name": second_show["screen_name"],
            "show_date": second_show["show_date"],
            "show_time": second_show["show_time"],
            "format": second_show["format"],
            "seats": b2_seats,
            "seat_tiers": {s: "premium" for s in b2_seats},
            **p2,
            "payment_method": "Card",
            "status": "confirmed",
            "sns_message_id": "local-sns-seed-1002",
            "created_at": now_iso,
            "updated_at": now_iso,
        },
    ]

    reviews = [
        {
            "movie_id": "mov-orbit-zero",
            "review_id": "rev-101",
            "user_id": "usr-demo-01",
            "user_name": "Alex Rivera",
            "rating": 5,
            "comment": "Jaw-dropping IMAX scale and sound design. The tether sequence genuinely left the whole hall silent.",
            "created_at": now_iso,
        },
        {
            "movie_id": "mov-orbit-zero",
            "review_id": "rev-102",
            "user_id": "usr-guest-2",
            "user_name": "Divya Nair",
            "rating": 5,
            "comment": "Smart seat suggestion put us dead-center in Row E. Unforgettable theatrical experience!",
            "created_at": now_iso,
        },
        {
            "movie_id": "mov-velvet-rain",
            "review_id": "rev-201",
            "user_id": "usr-guest-3",
            "user_name": "Raghav Menon",
            "rating": 4,
            "comment": "Lush cinematography and a haunting jazz score. Slow burn noir done right.",
            "created_at": now_iso,
        },
        {
            "movie_id": "mov-monsoon-letters",
            "review_id": "rev-301",
            "user_id": "usr-guest-4",
            "user_name": "Sneha Iyer",
            "rating": 5,
            "comment": "Warm, poetic, and quietly devastating. Every frame looks like a painted memory.",
            "created_at": now_iso,
        },
    ]

    notifications = [
        {
            "notification_id": "ntf-seed-01",
            "event_type": "BOOKING_CONFIRMED",
            "subject": "Movie Magic Booking Confirmed — MM-ORBT42",
            "message": f"Hi Alex Rivera, your tickets for {bookings[0]['movie_title']} ({', '.join(b1_seats)}) at {bookings[0]['theatre_name']} are confirmed. Total: ₹{bookings[0]['total_amount']:.2f}.",
            "recipient": "alex@moviemagic.local",
            "delivery_mode": "local_simulated",
            "message_id": "local-sns-seed-1001",
            "status": "simulated",
            "created_at": now_iso,
        },
        {
            "notification_id": "ntf-seed-02",
            "event_type": "BOOKING_CONFIRMED",
            "subject": "Movie Magic Booking Confirmed — MM-VELV88",
            "message": f"Hi Alex Rivera, your tickets for {bookings[1]['movie_title']} ({', '.join(b2_seats)}) at {bookings[1]['theatre_name']} are confirmed. Total: ₹{bookings[1]['total_amount']:.2f}.",
            "recipient": "alex@moviemagic.local",
            "delivery_mode": "local_simulated",
            "message_id": "local-sns-seed-1002",
            "status": "simulated",
            "created_at": now_iso,
        },
    ]

    return {
        "movies": movies,
        "theatres": theatres,
        "shows": shows,
        "bookings": bookings,
        "users": users,
        "reviews": reviews,
        "notifications": notifications,
    }


# ---------------------------------------------------------------------------
# 4. STORAGE BACKENDS (LOCAL JSON DEMO MODE & AMAZON DYNAMODB AWS MODE)
# ---------------------------------------------------------------------------

class LocalJSONStore:
    """Thread-safe persistent JSON database stored in instance/demo_data.json."""

    mode = "local"

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._ensure_initialized()

    def _ensure_initialized(self) -> None:
        with self._lock:
            if not self.path.exists():
                self._write_unsafe(build_seed_data())
                logger.info("Initialized local demo database at %s", self.path)

    def _read_unsafe(self) -> dict[str, list[dict[str, Any]]]:
        try:
            with self.path.open("r", encoding="utf-8") as f:
                data = json.load(f)
            for key in TABLES:
                data.setdefault(key, [])
            return data
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Rebuilding corrupt local DB (%s)", exc)
            data = build_seed_data()
            self._write_unsafe(data)
            return data

    def _write_unsafe(self, data: dict[str, list[dict[str, Any]]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(".tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, self.path)

    def reset_seed(self) -> None:
        with self._lock:
            self._write_unsafe(build_seed_data())

    # Generic CRUD helpers
    def list_all(self, collection: str) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._read_unsafe().get(collection, []))

    def get_by_key(self, collection: str, key_name: str, key_value: str) -> dict[str, Any] | None:
        with self._lock:
            for item in self._read_unsafe().get(collection, []):
                if item.get(key_name) == key_value:
                    return dict(item)
        return None

    def put(self, collection: str, key_name: str, item: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = self._read_unsafe()
            items = data.setdefault(collection, [])
            idx = next((i for i, x in enumerate(items) if x.get(key_name) == item.get(key_name)), None)
            if idx is not None:
                items[idx] = item
            else:
                items.append(item)
            self._write_unsafe(data)
            return dict(item)

    def delete(self, collection: str, key_name: str, key_value: str) -> bool:
        with self._lock:
            data = self._read_unsafe()
            items = data.get(collection, [])
            new_items = [x for x in items if x.get(key_name) != key_value]
            if len(new_items) == len(items):
                return False
            data[collection] = new_items
            self._write_unsafe(data)
            return True

    def list_reviews(self, movie_id: str) -> list[dict[str, Any]]:
        with self._lock:
            revs = [r for r in self._read_unsafe().get("reviews", []) if r.get("movie_id") == movie_id]
            revs.sort(key=lambda r: r.get("created_at", ""), reverse=True)
            return revs

    def reserve_seats_and_create_booking(self, show_id: str, seats: list[str], booking: dict[str, Any]) -> tuple[bool, str]:
        with self._lock:
            data = self._read_unsafe()
            shows = data.get("shows", [])
            show = next((s for s in shows if s.get("show_id") == show_id), None)
            if not show:
                return False, "Show not found."
            if show.get("status") != "active":
                return False, "This show has been cancelled."
            booked = set(show.get("booked_seats", []))
            conflict = [s for s in seats if s in booked]
            if conflict:
                return False, f"Seat(s) already booked: {', '.join(conflict)}. Please select different seats."
            show["booked_seats"] = sorted(booked.union(seats))
            data.setdefault("bookings", []).append(booking)
            self._write_unsafe(data)
            return True, ""

    def cancel_booking_and_release_seats(self, booking_id: str) -> tuple[bool, dict[str, Any] | None, str]:
        with self._lock:
            data = self._read_unsafe()
            booking = next((b for b in data.get("bookings", []) if b.get("booking_id") == booking_id), None)
            if not booking:
                return False, None, "Booking not found."
            if booking.get("status") == "cancelled":
                return False, booking, "Booking is already cancelled."
            booking["status"] = "cancelled"
            booking["updated_at"] = utc_now_iso()
            show = next((s for s in data.get("shows", []) if s.get("show_id") == booking.get("show_id")), None)
            if show:
                remaining = set(show.get("booked_seats", [])) - set(booking.get("seats", []))
                show["booked_seats"] = sorted(remaining)
            self._write_unsafe(data)
            return True, dict(booking), ""


class DynamoDBStore:
    """
    Production AWS DynamoDB store using Boto3 default credential provider chain
    (IAM Role / EC2 Instance Profile). Never uses hardcoded credentials.
    """

    mode = "aws"

    def __init__(self, region: str, table_names: dict[str, str]) -> None:
        self.region = region
        self.table_names = table_names
        self.resource = boto3.resource("dynamodb", region_name=region)
        self.client = boto3.client("dynamodb", region_name=region)
        self._tables = {k: self.resource.Table(v) for k, v in table_names.items()}
        self._lock = threading.RLock()

    def verify_connection(self) -> None:
        """Check table reachability via DescribeTable on movies table."""
        self.client.describe_table(TableName=self.table_names["movies"])

    def reset_seed(self) -> None:
        seed = build_seed_data()
        for col, items in seed.items():
            table = self._tables[col]
            with table.batch_writer() as batch:
                for item in items:
                    batch.put_item(Item=to_decimal(item))

    def list_all(self, collection: str) -> list[dict[str, Any]]:
        table = self._tables[collection]
        items: list[dict[str, Any]] = []
        resp = table.scan()
        items.extend(resp.get("Items", []))
        while "LastEvaluatedKey" in resp:
            resp = table.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
            items.extend(resp.get("Items", []))
        return [from_decimal(x) for x in items]

    def get_by_key(self, collection: str, key_name: str, key_value: str) -> dict[str, Any] | None:
        resp = self._tables[collection].get_item(Key={key_name: key_value})
        item = resp.get("Item")
        return from_decimal(item) if item else None

    def put(self, collection: str, key_name: str, item: dict[str, Any]) -> dict[str, Any]:
        self._tables[collection].put_item(Item=to_decimal(item))
        return dict(item)

    def delete(self, collection: str, key_name: str, key_value: str) -> bool:
        existing = self.get_by_key(collection, key_name, key_value)
        if not existing:
            return False
        self._tables[collection].delete_item(Key={key_name: key_value})
        return True

    def list_reviews(self, movie_id: str) -> list[dict[str, Any]]:
        from boto3.dynamodb.conditions import Key

        resp = self._tables["reviews"].query(KeyConditionExpression=Key("movie_id").eq(movie_id))
        revs = [from_decimal(r) for r in resp.get("Items", [])]
        revs.sort(key=lambda r: r.get("created_at", ""), reverse=True)
        return revs

    def reserve_seats_and_create_booking(self, show_id: str, seats: list[str], booking: dict[str, Any]) -> tuple[bool, str]:
        with self._lock:
            show = self.get_by_key("shows", "show_id", show_id)
            if not show:
                return False, "Show not found."
            if show.get("status") != "active":
                return False, "This show has been cancelled."
            booked = set(show.get("booked_seats", []))
            conflict = [s for s in seats if s in booked]
            if conflict:
                return False, f"Seat(s) already booked: {', '.join(conflict)}."
            updated_seats = sorted(booked.union(seats))
            show_table = self._tables["shows"]
            # Optimistic concurrency guard ensuring booked_seats hasn't changed mid-flight
            try:
                old_list = list(show.get("booked_seats", []))
                show_table.update_item(
                    Key={"show_id": show_id},
                    UpdateExpression="SET booked_seats = :new_seats",
                    ConditionExpression="attribute_exists(show_id) AND booked_seats = :old_seats",
                    ExpressionAttributeValues={":new_seats": updated_seats, ":old_seats": old_list},
                )
            except ClientError as exc:
                if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                    return False, "Seats changed moments ago. Please refresh the seat map and try again."
                raise
            self.put("bookings", "booking_id", booking)
            return True, ""

    def cancel_booking_and_release_seats(self, booking_id: str) -> tuple[bool, dict[str, Any] | None, str]:
        booking = self.get_by_key("bookings", "booking_id", booking_id)
        if not booking:
            return False, None, "Booking not found."
        if booking.get("status") == "cancelled":
            return False, booking, "Booking is already cancelled."
        booking["status"] = "cancelled"
        booking["updated_at"] = utc_now_iso()
        self.put("bookings", "booking_id", booking)
        show = self.get_by_key("shows", "show_id", booking["show_id"])
        if show:
            remaining = sorted(set(show.get("booked_seats", [])) - set(booking.get("seats", [])))
            self._tables["shows"].update_item(
                Key={"show_id": booking["show_id"]},
                UpdateExpression="SET booked_seats = :seats",
                ExpressionAttributeValues={":seats": remaining},
            )
        return True, booking, ""


class SNSNotificationService:
    """Publishes notifications via Amazon SNS in AWS mode, or simulates & logs locally."""

    def __init__(self, store: LocalJSONStore | DynamoDBStore, region: str, topic_arn: str) -> None:
        self.store = store
        self.region = region
        self.topic_arn = topic_arn
        self._sns_client = None
        if store.mode == "aws" and topic_arn:
            self._sns_client = boto3.client("sns", region_name=region)

    def publish(self, event_type: str, subject: str, message: str, recipient: str = "") -> dict[str, Any]:
        now = utc_now_iso()
        notif_id = f"ntf-{uuid.uuid4().hex[:10]}"
        delivery_mode = "local_simulated"
        status = "simulated"
        msg_id = f"local-sns-{uuid.uuid4().hex[:8]}"

        if self._sns_client and self.topic_arn:
            try:
                resp = self._sns_client.publish(
                    TopicArn=self.topic_arn,
                    Subject=subject[:98],
                    Message=message,
                    MessageAttributes={
                        "event_type": {"DataType": "String", "StringValue": event_type},
                        "recipient": {"DataType": "String", "StringValue": recipient or "all"},
                    },
                )
                msg_id = resp.get("MessageId", msg_id)
                delivery_mode = "aws_sns"
                status = "delivered"
            except (ClientError, BotoCoreError, NoCredentialsError) as exc:
                logger.error("SNS publish failed (%s); recording failure log", exc)
                delivery_mode = "aws_sns"
                status = f"failed: {str(exc)[:80]}"

        record = {
            "notification_id": notif_id,
            "event_type": event_type,
            "subject": subject,
            "message": message,
            "recipient": recipient or "all-subscribers",
            "delivery_mode": delivery_mode,
            "message_id": msg_id,
            "status": status,
            "created_at": now,
        }
        try:
            self.store.put("notifications", "notification_id", record)
        except Exception as exc:
            logger.warning("Could not persist notification audit record: %s", exc)
        logger.info("[%s] SNS %s -> %s (%s)", delivery_mode.upper(), event_type, recipient, msg_id)
        return record


def initialize_backend() -> tuple[LocalJSONStore | DynamoDBStore, SNSNotificationService, str]:
    """Select AWS DynamoDB+SNS or Local Demo JSON store cleanly based on APP_MODE."""
    reason = ""
    if APP_MODE_CONFIG in ("aws", "auto"):
        try:
            ddb = DynamoDBStore(AWS_REGION, TABLES)
            ddb.verify_connection()
            logger.info("Connected to Amazon DynamoDB in %s (AWS mode)", AWS_REGION)
            return ddb, SNSNotificationService(ddb, AWS_REGION, SNS_TOPIC_ARN), "Connected to Amazon DynamoDB"
        except (NoCredentialsError, ClientError, BotoCoreError) as exc:
            reason = f"AWS unavailable ({type(exc).__name__}); using persistent Local Demo Mode."
            if APP_MODE_CONFIG == "aws":
                logger.error("APP_MODE=aws requested, but DynamoDB connection failed: %s", exc)
                raise RuntimeError(f"APP_MODE=aws failed to connect to DynamoDB: {exc}") from exc
            logger.warning(reason)
    else:
        reason = "APP_MODE=local configured; using persistent Local Demo Mode."

    local_store = LocalJSONStore(LOCAL_DB_PATH)
    return local_store, SNSNotificationService(local_store, AWS_REGION, SNS_TOPIC_ARN), reason


store, notifier, MODE_REASON = initialize_backend()


# ---------------------------------------------------------------------------
# 5. AUTH HELPERS & MIDDLEWARE
# ---------------------------------------------------------------------------

def get_current_user() -> dict[str, Any] | None:
    uid = session.get("user_id")
    if not uid:
        return None
    user = store.get_by_key("users", "user_id", uid)
    if not user:
        session.clear()
        return None
    return user


def sanitize_user(user: dict[str, Any]) -> dict[str, Any]:
    return {
        "user_id": user["user_id"],
        "name": user["name"],
        "email": user["email"],
        "phone": user.get("phone", ""),
        "role": user.get("role", "customer"),
        "city": user.get("city", "Bengaluru"),
        "created_at": user.get("created_at", ""),
    }


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not get_current_user():
            if request.path.startswith("/api/"):
                return jsonify({"error": "Authentication required. Please sign in."}), 401
            return redirect(url_for("login_page", next=request.path))
        return fn(*args, **kwargs)
    return wrapper


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if not user:
            if request.path.startswith("/api/"):
                return jsonify({"error": "Admin sign-in required."}), 401
            return redirect(url_for("login_page", next=request.path))
        if user.get("role") != "admin":
            if request.path.startswith("/api/"):
                return jsonify({"error": "Admin privileges required."}), 403
            abort(403)
        return fn(*args, **kwargs)
    return wrapper


@app.before_request
def attach_user():
    g.user = get_current_user()


@app.context_processor
def inject_globals():
    cities = sorted({t.get("city", "Bengaluru") for t in store.list_all("theatres")})
    return {
        "current_user": sanitize_user(g.user) if g.user else None,
        "app_mode": store.mode,
        "aws_region": AWS_REGION,
        "available_cities": cities,
        "promo_codes": PROMO_CODES,
    }


# ---------------------------------------------------------------------------
# 6. ENRICHMENT HELPERS
# ---------------------------------------------------------------------------

def enrich_show(show: dict[str, Any], movie_map: dict[str, Any] | None = None, theatre_map: dict[str, Any] | None = None) -> dict[str, Any]:
    s = dict(show)
    total_seats = int(s.get("rows", 8)) * int(s.get("cols", 10))
    booked_count = len(s.get("booked_seats", []))
    available_count = max(0, total_seats - booked_count)
    occupancy_pct = round((booked_count / total_seats) * 100, 1) if total_seats else 0.0
    s["total_seats"] = total_seats
    s["booked_count"] = booked_count
    s["available_count"] = available_count
    s["occupancy_pct"] = occupancy_pct
    if s.get("status") != "active":
        s["availability_label"] = "Cancelled"
    elif available_count == 0:
        s["availability_label"] = "Sold Out"
    elif occupancy_pct >= 65:
        s["availability_label"] = "Filling Fast"
    else:
        s["availability_label"] = "Available"

    if movie_map and s.get("movie_id") in movie_map:
        m = movie_map[s["movie_id"]]
        s["movie_title"] = m["title"]
        s["poster_url"] = m.get("poster_url", "")
        s["duration_mins"] = m.get("duration_mins", 120)
        s["certification"] = m.get("certification", "UA")
    if theatre_map and s.get("theatre_id") in theatre_map:
        t = theatre_map[s["theatre_id"]]
        s["theatre_name"] = t["name"]
        s["city"] = t["city"]
        s["theatre_address"] = t.get("address", "")
    return s


# ---------------------------------------------------------------------------
# 7. PAGE ROUTES (HTML TEMPLATES)
# ---------------------------------------------------------------------------

@app.route("/")
def index_page():
    movies = store.list_all("movies")
    movies.sort(key=lambda m: (m.get("status") != "now_showing", -float(m.get("rating", 0))))
    now_showing = [m for m in movies if m.get("status") == "now_showing"]
    coming_soon = [m for m in movies if m.get("status") == "coming_soon"]
    theatres = store.list_all("theatres")
    return render_template(
        "index.html",
        movies=movies,
        now_showing=now_showing,
        coming_soon=coming_soon,
        theatres=theatres,
        spotlight_movies=now_showing[:4],
    )


@app.route("/movies/<movie_id>")
def movie_detail_page(movie_id: str):
    movie = store.get_by_key("movies", "movie_id", movie_id)
    if not movie:
        abort(404)
    reviews = store.list_reviews(movie_id)
    base_dt = today_local()
    dates = [
        {
            "iso": (base_dt + timedelta(days=i)).strftime("%Y-%m-%d"),
            "day": "Today" if i == 0 else ("Tomorrow" if i == 1 else (base_dt + timedelta(days=i)).strftime("%a")),
            "label": (base_dt + timedelta(days=i)).strftime("%d %b"),
        }
        for i in range(5)
    ]
    return render_template("movie_detail.html", movie=movie, reviews=reviews, dates=dates)


@app.route("/book/<show_id>")
def book_show_page(show_id: str):
    show = store.get_by_key("shows", "show_id", show_id)
    if not show:
        abort(404)
    movie = store.get_by_key("movies", "movie_id", show["movie_id"])
    theatre = store.get_by_key("theatres", "theatre_id", show["theatre_id"])
    enriched = enrich_show(
        show,
        {movie["movie_id"]: movie} if movie else None,
        {theatre["theatre_id"]: theatre} if theatre else None,
    )
    return render_template("booking.html", show=enriched, movie=movie, theatre=theatre)


@app.route("/tickets/<booking_id>")
def ticket_page(booking_id: str):
    booking = store.get_by_key("bookings", "booking_id", booking_id)
    if not booking:
        abort(404)
    qr_svg = generate_ticket_qr_svg(booking["booking_code"], size=144)
    return render_template("ticket.html", booking=booking, qr_svg=qr_svg)


@app.route("/theatres")
def theatres_page():
    theatres = store.list_all("theatres")
    shows = store.list_all("shows")
    counts: dict[str, int] = {}
    for sh in shows:
        if sh.get("status") == "active":
            counts[sh["theatre_id"]] = counts.get(sh["theatre_id"], 0) + 1
    for th in theatres:
        th["active_show_count"] = counts.get(th["theatre_id"], 0)
    return render_template("theatres.html", theatres=theatres)


@app.route("/my-bookings")
@login_required
def my_bookings_page():
    all_bookings = store.list_all("bookings")
    mine = [b for b in all_bookings if b.get("user_id") == g.user["user_id"] or b.get("customer_email", "").lower() == g.user["email"].lower()]
    mine.sort(key=lambda b: b.get("created_at", ""), reverse=True)
    return render_template("my_bookings.html", bookings=mine)


@app.route("/login")
def login_page():
    if g.user:
        return redirect(url_for("index_page"))
    return render_template("auth.html", mode="login", next_url=request.args.get("next", "/"))


@app.route("/register")
def register_page():
    if g.user:
        return redirect(url_for("index_page"))
    return render_template("auth.html", mode="register", next_url=request.args.get("next", "/"))


@app.route("/logout")
def logout_page():
    session.clear()
    return redirect(url_for("index_page"))


@app.route("/admin")
@admin_required
def admin_page():
    return render_template(
        "admin.html",
        tables=TABLES,
        sns_topic_configured=bool(SNS_TOPIC_ARN),
        sns_topic_arn=SNS_TOPIC_ARN or "Not configured (local simulation active)",
        mode_reason=MODE_REASON,
    )


# ---------------------------------------------------------------------------
# 8. REST API ENDPOINTS
# ---------------------------------------------------------------------------

@app.route("/api/health")
def api_health():
    return jsonify(
        {
            "status": "ok",
            "app": "Movie Magic: Smart Movie Ticket Booking System",
            "mode": store.mode,
            "mode_reason": MODE_REASON,
            "aws_region": AWS_REGION,
            "tables": TABLES,
            "sns_topic_configured": bool(SNS_TOPIC_ARN),
            "counts": {
                "movies": len(store.list_all("movies")),
                "theatres": len(store.list_all("theatres")),
                "shows": len(store.list_all("shows")),
                "bookings": len(store.list_all("bookings")),
            },
            "timestamp": utc_now_iso(),
        }
    )


# --- Auth API ---

@app.route("/api/auth/register", methods=["POST"])
def api_register():
    payload = request.get_json(silent=True) or {}
    name = (payload.get("name") or "").strip()
    email = (payload.get("email") or "").strip().lower()
    phone = (payload.get("phone") or "").strip()
    password = payload.get("password") or ""
    city = (payload.get("city") or "Bengaluru").strip()

    if len(name) < 2:
        return jsonify({"error": "Please enter your full name."}), 400
    if not is_valid_email(email):
        return jsonify({"error": "Please enter a valid email address."}), 400
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters long."}), 400
    if phone and not is_valid_phone(phone):
        return jsonify({"error": "Please enter a valid phone number."}), 400

    existing = next((u for u in store.list_all("users") if u.get("email", "").lower() == email), None)
    if existing:
        return jsonify({"error": "An account with this email already exists."}), 409

    user = {
        "user_id": f"usr-{uuid.uuid4().hex[:10]}",
        "name": name,
        "email": email,
        "phone": phone,
        "password_hash": generate_password_hash(password),
        "role": "customer",
        "city": city,
        "created_at": utc_now_iso(),
    }
    store.put("users", "user_id", user)
    session["user_id"] = user["user_id"]

    notifier.publish(
        event_type="USER_REGISTERED",
        subject=f"Welcome to Movie Magic, {name}!",
        message=f"Your Movie Magic account ({email}) is ready. Use code FIRST50 for ₹50 off your first ticket booking.",
        recipient=email,
    )
    return jsonify({"user": sanitize_user(user), "message": "Account created successfully!"}), 201


@app.route("/api/auth/login", methods=["POST"])
def api_login():
    payload = request.get_json(silent=True) or {}
    email = (payload.get("email") or "").strip().lower()
    password = payload.get("password") or ""

    if not email or not password:
        return jsonify({"error": "Email and password are required."}), 400

    user = next((u for u in store.list_all("users") if u.get("email", "").lower() == email), None)
    if not user or not check_password_hash(user.get("password_hash", ""), password):
        return jsonify({"error": "Invalid email or password."}), 401

    session["user_id"] = user["user_id"]
    return jsonify({"user": sanitize_user(user), "message": f"Welcome back, {user['name']}!"})


@app.route("/api/auth/logout", methods=["POST"])
def api_logout():
    session.clear()
    return jsonify({"message": "Signed out successfully."})


@app.route("/api/auth/me")
def api_me():
    if not g.user:
        return jsonify({"user": None})
    return jsonify({"user": sanitize_user(g.user)})


# --- Movies API ---

@app.route("/api/movies", methods=["GET"])
def api_list_movies():
    movies = store.list_all("movies")
    q = (request.args.get("q") or "").strip().lower()
    genre = (request.args.get("genre") or "").strip().lower()
    language = (request.args.get("language") or "").strip().lower()
    fmt = (request.args.get("format") or "").strip().lower()
    status = (request.args.get("status") or "").strip().lower()

    filtered = []
    for m in movies:
        if status and m.get("status", "").lower() != status:
            continue
        if language and language != "all" and m.get("language", "").lower() != language:
            continue
        if genre and genre != "all" and not any(genre == g_val.lower() for g_val in m.get("genre", [])):
            continue
        if fmt and fmt != "all" and not any(fmt in f_val.lower() for f_val in m.get("formats", [])):
            continue
        if q:
            haystack = " ".join(
                [
                    m.get("title", ""),
                    m.get("tagline", ""),
                    m.get("director", ""),
                    " ".join(m.get("cast", [])),
                    " ".join(m.get("genre", [])),
                    m.get("language", ""),
                ]
            ).lower()
            if q not in haystack:
                continue
        filtered.append(m)

    filtered.sort(key=lambda x: (x.get("status") != "now_showing", -float(x.get("rating", 0))))
    return jsonify({"movies": filtered, "count": len(filtered)})


@app.route("/api/movies/<movie_id>", methods=["GET"])
def api_get_movie(movie_id: str):
    movie = store.get_by_key("movies", "movie_id", movie_id)
    if not movie:
        return jsonify({"error": "Movie not found."}), 404
    return jsonify({"movie": movie, "reviews": store.list_reviews(movie_id)})


@app.route("/api/movies", methods=["POST"])
@admin_required
def api_create_movie():
    payload = request.get_json(silent=True) or {}
    title = (payload.get("title") or "").strip()
    if len(title) < 2:
        return jsonify({"error": "Movie title is required."}), 400
    try:
        duration_mins = int(payload.get("duration_mins") or 120)
        rating = float(payload.get("rating") or 8.0)
    except ValueError:
        return jsonify({"error": "Duration and rating must be numeric."}), 400

    genres = payload.get("genre") or ["Drama"]
    if isinstance(genres, str):
        genres = [x.strip() for x in genres.split(",") if x.strip()]
    formats = payload.get("formats") or ["2D"]
    if isinstance(formats, str):
        formats = [x.strip() for x in formats.split(",") if x.strip()]
    cast = payload.get("cast") or []
    if isinstance(cast, str):
        cast = [x.strip() for x in cast.split(",") if x.strip()]

    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:24]
    movie_id = f"mov-{slug}-{uuid.uuid4().hex[:4]}"
    movie = {
        "movie_id": movie_id,
        "title": title,
        "tagline": (payload.get("tagline") or "Now in theatres near you.").strip(),
        "genre": genres,
        "language": (payload.get("language") or "English").strip(),
        "duration_mins": max(30, min(300, duration_mins)),
        "certification": (payload.get("certification") or "UA 13+").strip(),
        "rating": round(max(1.0, min(10.0, rating)), 1),
        "votes": int(payload.get("votes") or 1),
        "status": payload.get("status") if payload.get("status") in ("now_showing", "coming_soon") else "now_showing",
        "release_date": (payload.get("release_date") or today_local().strftime("%Y-%m-%d")).strip(),
        "poster_url": (payload.get("poster_url") or "/static/images/orbit-zero.jpg").strip(),
        "banner_url": (payload.get("banner_url") or "/static/images/hero-cinema.jpg").strip(),
        "director": (payload.get("director") or "TBA").strip(),
        "cast": cast,
        "synopsis": (payload.get("synopsis") or "A cinematic experience exclusively on Movie Magic.").strip(),
        "formats": formats,
        "trailer_note": (payload.get("trailer_note") or "Official Theatrical Trailer").strip(),
        "created_at": utc_now_iso(),
    }
    store.put("movies", "movie_id", movie)
    return jsonify({"movie": movie, "message": f"Added '{title}' successfully."}), 201


@app.route("/api/movies/<movie_id>", methods=["PUT"])
@admin_required
def api_update_movie(movie_id: str):
    existing = store.get_by_key("movies", "movie_id", movie_id)
    if not existing:
        return jsonify({"error": "Movie not found."}), 404
    payload = request.get_json(silent=True) or {}
    for field in ("title", "tagline", "language", "certification", "status", "release_date", "poster_url", "director", "synopsis"):
        if field in payload and payload[field] is not None:
            existing[field] = str(payload[field]).strip()
    if "duration_mins" in payload:
        existing["duration_mins"] = max(30, min(300, int(payload["duration_mins"])))
    if "rating" in payload:
        existing["rating"] = round(max(1.0, min(10.0, float(payload["rating"]))), 1)
    for list_field in ("genre", "formats", "cast"):
        if list_field in payload:
            val = payload[list_field]
            existing[list_field] = [x.strip() for x in val.split(",") if x.strip()] if isinstance(val, str) else list(val)
    store.put("movies", "movie_id", existing)
    return jsonify({"movie": existing, "message": "Movie updated."})


@app.route("/api/movies/<movie_id>", methods=["DELETE"])
@admin_required
def api_delete_movie(movie_id: str):
    if not store.delete("movies", "movie_id", movie_id):
        return jsonify({"error": "Movie not found."}), 404
    # Remove orphaned shows for cleanliness
    for sh in store.list_all("shows"):
        if sh.get("movie_id") == movie_id:
            store.delete("shows", "show_id", sh["show_id"])
    return jsonify({"message": "Movie and its scheduled shows removed."})


# --- Reviews API ---

@app.route("/api/movies/<movie_id>/reviews", methods=["GET"])
def api_list_reviews(movie_id: str):
    return jsonify({"reviews": store.list_reviews(movie_id)})


@app.route("/api/movies/<movie_id>/reviews", methods=["POST"])
def api_create_review(movie_id: str):
    movie = store.get_by_key("movies", "movie_id", movie_id)
    if not movie:
        return jsonify({"error": "Movie not found."}), 404
    payload = request.get_json(silent=True) or {}
    comment = (payload.get("comment") or "").strip()
    user_name = (g.user["name"] if g.user else (payload.get("user_name") or "").strip())
    if len(user_name) < 2:
        return jsonify({"error": "Please provide your name."}), 400
    if len(comment) < 5:
        return jsonify({"error": "Review comment must be at least 5 characters."}), 400
    try:
        rating = int(payload.get("rating", 5))
    except ValueError:
        return jsonify({"error": "Rating must be between 1 and 5."}), 400
    rating = max(1, min(5, rating))

    review = {
        "movie_id": movie_id,
        "review_id": f"rev-{uuid.uuid4().hex[:8]}",
        "user_id": g.user["user_id"] if g.user else "guest",
        "user_name": user_name,
        "rating": rating,
        "comment": comment,
        "created_at": utc_now_iso(),
    }
    store.put("reviews", "review_id", review)
    # Increment vote count & gently recalculate aggregate rating
    votes = int(movie.get("votes", 100))
    old_score = float(movie.get("rating", 8.5))
    new_score = round(((old_score * votes) + (rating * 2.0)) / (votes + 1), 1)
    movie["votes"] = votes + 1
    movie["rating"] = new_score
    store.put("movies", "movie_id", movie)

    return jsonify({"review": review, "movie_rating": new_score, "votes": movie["votes"], "message": "Thanks for reviewing!"}), 201


# --- Theatres API ---

@app.route("/api/theatres", methods=["GET"])
def api_list_theatres():
    theatres = store.list_all("theatres")
    city = (request.args.get("city") or "").strip().lower()
    if city and city != "all":
        theatres = [t for t in theatres if t.get("city", "").lower() == city]
    return jsonify({"theatres": theatres, "count": len(theatres)})


@app.route("/api/theatres", methods=["POST"])
@admin_required
def api_create_theatre():
    payload = request.get_json(silent=True) or {}
    name = (payload.get("name") or "").strip()
    city = (payload.get("city") or "").strip()
    address = (payload.get("address") or "").strip()
    if len(name) < 2 or len(city) < 2:
        return jsonify({"error": "Theatre name and city are required."}), 400
    amenities = payload.get("amenities") or ["Dolby Atmos", "VIP Recliners"]
    if isinstance(amenities, str):
        amenities = [x.strip() for x in amenities.split(",") if x.strip()]
    screen_count = max(1, min(8, int(payload.get("screen_count") or 2)))
    screens = [
        {
            "screen_id": f"scr-{uuid.uuid4().hex[:5]}",
            "name": f"Audi {i + 1}",
            "format": "IMAX" if i == 0 and "IMAX" in " ".join(amenities) else "Dolby Atmos",
            "rows": 7,
            "cols": 10,
        }
        for i in range(screen_count)
    ]
    theatre = {
        "theatre_id": f"th-{uuid.uuid4().hex[:8]}",
        "name": name,
        "city": city,
        "address": address or f"City Center, {city}",
        "amenities": amenities,
        "rating": round(float(payload.get("rating") or 4.6), 1),
        "screens": screens,
        "created_at": utc_now_iso(),
    }
    store.put("theatres", "theatre_id", theatre)
    return jsonify({"theatre": theatre, "message": f"Theatre '{name}' created."}), 201


@app.route("/api/theatres/<theatre_id>", methods=["DELETE"])
@admin_required
def api_delete_theatre(theatre_id: str):
    if not store.delete("theatres", "theatre_id", theatre_id):
        return jsonify({"error": "Theatre not found."}), 404
    for sh in store.list_all("shows"):
        if sh.get("theatre_id") == theatre_id:
            store.delete("shows", "show_id", sh["show_id"])
    return jsonify({"message": "Theatre deleted."})


# --- Shows API ---

@app.route("/api/shows", methods=["GET"])
def api_list_shows():
    movie_id = (request.args.get("movie_id") or "").strip()
    theatre_id = (request.args.get("theatre_id") or "").strip()
    show_date = (request.args.get("date") or "").strip()
    city = (request.args.get("city") or "").strip().lower()
    fmt = (request.args.get("format") or "").strip().lower()

    movies = {m["movie_id"]: m for m in store.list_all("movies")}
    theatres = {t["theatre_id"]: t for t in store.list_all("theatres")}

    shows = []
    for sh in store.list_all("shows"):
        if movie_id and sh.get("movie_id") != movie_id:
            continue
        if theatre_id and sh.get("theatre_id") != theatre_id:
            continue
        if show_date and sh.get("show_date") != show_date:
            continue
        if fmt and fmt != "all" and fmt not in sh.get("format", "").lower():
            continue
        th = theatres.get(sh.get("theatre_id"))
        if city and city != "all" and (not th or th.get("city", "").lower() != city):
            continue
        shows.append(enrich_show(sh, movies, theatres))

    shows.sort(key=lambda s: (s.get("show_date", ""), s.get("show_time", "")))
    return jsonify({"shows": shows, "count": len(shows)})


@app.route("/api/shows/<show_id>", methods=["GET"])
def api_get_show(show_id: str):
    sh = store.get_by_key("shows", "show_id", show_id)
    if not sh:
        return jsonify({"error": "Show not found."}), 404
    movie = store.get_by_key("movies", "movie_id", sh["movie_id"])
    theatre = store.get_by_key("theatres", "theatre_id", sh["theatre_id"])
    enriched = enrich_show(
        sh,
        {movie["movie_id"]: movie} if movie else None,
        {theatre["theatre_id"]: theatre} if theatre else None,
    )
    # Build explicit seat map metadata for frontend rendering
    rows, cols = int(sh["rows"]), int(sh["cols"])
    booked_set = set(sh.get("booked_seats", []))
    seat_grid = []
    for r in range(rows):
        r_char = row_label(r)
        tier = seat_tier_for_row(r, rows)
        price = float(sh["pricing"].get(tier, 250))
        row_seats = []
        for c in range(cols):
            sid = f"{r_char}{c + 1}"
            row_seats.append(
                {
                    "seat_id": sid,
                    "row": r_char,
                    "col": c + 1,
                    "tier": tier,
                    "price": price,
                    "status": "booked" if sid in booked_set else "available",
                }
            )
        seat_grid.append({"row": r_char, "tier": tier, "price": price, "seats": row_seats})

    return jsonify({"show": enriched, "seat_grid": seat_grid, "movie": movie, "theatre": theatre})


@app.route("/api/shows/<show_id>/recommend-seats", methods=["GET"])
def api_recommend_seats(show_id: str):
    sh = store.get_by_key("shows", "show_id", show_id)
    if not sh:
        return jsonify({"error": "Show not found."}), 404
    try:
        count = int(request.args.get("count", 2))
    except ValueError:
        count = 2
    preference = (request.args.get("preference") or "center").strip().lower()
    if preference not in ("center", "vip", "value"):
        preference = "center"
    rec = recommend_best_seats(
        int(sh["rows"]),
        int(sh["cols"]),
        set(sh.get("booked_seats", [])),
        count=count,
        preference=preference,
        pricing=sh.get("pricing"),
    )
    return jsonify(rec)


@app.route("/api/shows", methods=["POST"])
@admin_required
def api_create_show():
    payload = request.get_json(silent=True) or {}
    movie_id = (payload.get("movie_id") or "").strip()
    theatre_id = (payload.get("theatre_id") or "").strip()
    movie = store.get_by_key("movies", "movie_id", movie_id)
    theatre = store.get_by_key("theatres", "theatre_id", theatre_id)
    if not movie or not theatre:
        return jsonify({"error": "Valid movie and theatre are required."}), 400
    show_date = (payload.get("show_date") or today_local().strftime("%Y-%m-%d")).strip()
    show_time = (payload.get("show_time") or "07:00 PM").strip()
    scr = theatre["screens"][0] if theatre.get("screens") else {"screen_id": "scr-1", "name": "Audi 1", "rows": 7, "cols": 10}
    try:
        vip = float(payload.get("price_vip") or 520)
        premium = float(payload.get("price_premium") or 340)
        standard = float(payload.get("price_standard") or 220)
    except ValueError:
        return jsonify({"error": "Ticket prices must be numeric."}), 400

    show = {
        "show_id": f"sh-{uuid.uuid4().hex[:8]}",
        "movie_id": movie_id,
        "theatre_id": theatre_id,
        "screen_id": scr["screen_id"],
        "screen_name": (payload.get("screen_name") or scr["name"]).strip(),
        "show_date": show_date,
        "show_time": show_time,
        "format": (payload.get("format") or movie["formats"][0]).strip(),
        "language": movie.get("language", "English"),
        "pricing": {"vip": vip, "premium": premium, "standard": standard},
        "rows": int(payload.get("rows") or scr.get("rows", 7)),
        "cols": int(payload.get("cols") or scr.get("cols", 10)),
        "booked_seats": [],
        "status": "active",
        "created_at": utc_now_iso(),
    }
    store.put("shows", "show_id", show)
    return jsonify({"show": enrich_show(show, {movie_id: movie}, {theatre_id: theatre}), "message": "Show scheduled."}), 201


@app.route("/api/shows/<show_id>", methods=["DELETE"])
@admin_required
def api_delete_show(show_id: str):
    sh = store.get_by_key("shows", "show_id", show_id)
    if not sh:
        return jsonify({"error": "Show not found."}), 404
    store.delete("shows", "show_id", show_id)
    notifier.publish(
        event_type="SHOW_CANCELLED",
        subject=f"Show Cancelled — {show_id}",
        message=f"Show {show_id} on {sh.get('show_date')} at {sh.get('show_time')} has been removed by admin.",
        recipient="affected-customers",
    )
    return jsonify({"message": "Show removed."})


# --- Promo Code API ---

@app.route("/api/promo/validate", methods=["POST"])
def api_validate_promo():
    payload = request.get_json(silent=True) or {}
    code = (payload.get("code") or "").strip().upper()
    subtotal = float(payload.get("subtotal") or 0)
    seat_count = max(1, int(payload.get("seat_count") or 1))
    if not code or code not in PROMO_CODES:
        return jsonify({"valid": False, "error": "Invalid promo code. Try MAGIC10, FIRST50, or WEEKEND20."}), 400
    rule = PROMO_CODES[code]
    if subtotal < rule["min_amount"]:
        return jsonify({"valid": False, "error": f"{code} requires a minimum ticket subtotal of ₹{rule['min_amount']}."}), 400
    return jsonify({"valid": True, **compute_pricing(subtotal, seat_count, code)})


# --- Bookings API ---

@app.route("/api/bookings", methods=["GET"])
def api_list_bookings():
    if not g.user:
        return jsonify({"error": "Sign in to view bookings."}), 401
    all_bookings = store.list_all("bookings")
    if g.user.get("role") == "admin" and request.args.get("scope") == "all":
        result = all_bookings
    else:
        result = [
            b
            for b in all_bookings
            if b.get("user_id") == g.user["user_id"] or b.get("customer_email", "").lower() == g.user["email"].lower()
        ]
    result.sort(key=lambda b: b.get("created_at", ""), reverse=True)
    return jsonify({"bookings": result, "count": len(result)})


@app.route("/api/bookings/<booking_id>", methods=["GET"])
def api_get_booking(booking_id: str):
    booking = store.get_by_key("bookings", "booking_id", booking_id)
    if not booking:
        return jsonify({"error": "Booking not found."}), 404
    return jsonify({"booking": booking})


@app.route("/api/bookings", methods=["POST"])
def api_create_booking():
    payload = request.get_json(silent=True) or {}
    show_id = (payload.get("show_id") or "").strip()
    raw_seats = payload.get("seats") or []
    customer_name = (payload.get("customer_name") or (g.user["name"] if g.user else "")).strip()
    customer_email = (payload.get("customer_email") or (g.user["email"] if g.user else "")).strip().lower()
    customer_phone = (payload.get("customer_phone") or (g.user.get("phone", "") if g.user else "")).strip()
    promo_code = (payload.get("promo_code") or "").strip().upper()
    payment_method = (payload.get("payment_method") or "UPI").strip()

    if not show_id:
        return jsonify({"error": "Show ID is required."}), 400
    if not isinstance(raw_seats, list) or not raw_seats:
        return jsonify({"error": "Please select at least one seat."}), 400
    if len(raw_seats) > 8:
        return jsonify({"error": "You can book at most 8 seats per transaction."}), 400
    if len(customer_name) < 2:
        return jsonify({"error": "Please enter the attendee's full name."}), 400
    if not is_valid_email(customer_email):
        return jsonify({"error": "Please enter a valid email address for your e-ticket."}), 400
    if customer_phone and not is_valid_phone(customer_phone):
        return jsonify({"error": "Please enter a valid mobile number."}), 400

    show = store.get_by_key("shows", "show_id", show_id)
    if not show:
        return jsonify({"error": "Selected show could not be found."}), 404
    rows, cols = int(show["rows"]), int(show["cols"])

    seats = sorted({str(s).strip().upper() for s in raw_seats})
    seat_tiers: dict[str, str] = {}
    subtotal = 0.0
    for sid in seats:
        parsed = parse_seat_id(sid)
        if not parsed or parsed[0] >= rows or parsed[1] >= cols:
            return jsonify({"error": f"Invalid seat code: {sid}"}), 400
        tier = seat_tier_for_row(parsed[0], rows)
        seat_tiers[sid] = tier
        subtotal += float(show["pricing"].get(tier, 250))

    price_info = compute_pricing(subtotal, len(seats), promo_code)
    movie = store.get_by_key("movies", "movie_id", show["movie_id"]) or {"title": "Unknown Movie", "poster_url": ""}
    theatre = store.get_by_key("theatres", "theatre_id", show["theatre_id"]) or {"name": "Movie Magic", "city": ""}

    booking_id = f"bkg-{uuid.uuid4().hex[:10]}"
    booking_code = generate_booking_code()
    now_iso = utc_now_iso()

    booking = {
        "booking_id": booking_id,
        "booking_code": booking_code,
        "user_id": g.user["user_id"] if g.user else "guest",
        "customer_name": customer_name,
        "customer_email": customer_email,
        "customer_phone": customer_phone,
        "show_id": show_id,
        "movie_id": show["movie_id"],
        "movie_title": movie["title"],
        "poster_url": movie.get("poster_url", ""),
        "theatre_name": theatre["name"],
        "city": theatre.get("city", ""),
        "screen_name": show["screen_name"],
        "show_date": show["show_date"],
        "show_time": show["show_time"],
        "format": show["format"],
        "seats": seats,
        "seat_tiers": seat_tiers,
        **price_info,
        "payment_method": payment_method,
        "status": "confirmed",
        "sns_message_id": "",
        "created_at": now_iso,
        "updated_at": now_iso,
    }

    ok, err = store.reserve_seats_and_create_booking(show_id, seats, booking)
    if not ok:
        return jsonify({"error": err}), 409

    # Trigger Amazon SNS (real in AWS mode, simulated locally in Local Demo mode)
    notif = notifier.publish(
        event_type="BOOKING_CONFIRMED",
        subject=f"Movie Magic Booking Confirmed — {booking_code}",
        message=(
            f"Hi {customer_name},\n"
            f"Your tickets for {movie['title']} ({show['format']}) are confirmed!\n"
            f"Theatre: {theatre['name']}, {theatre.get('city', '')} · {show['screen_name']}\n"
            f"Date & Time: {show['show_date']} at {show['show_time']}\n"
            f"Seats: {', '.join(seats)}\n"
            f"Total Paid: ₹{price_info['total_amount']:.2f} ({payment_method})\n"
            f"Booking Ref: {booking_code}"
        ),
        recipient=customer_email,
    )
    booking["sns_message_id"] = notif["message_id"]
    booking["sns_delivery_mode"] = notif["delivery_mode"]
    store.put("bookings", "booking_id", booking)

    return jsonify(
        {
            "booking": booking,
            "notification": notif,
            "ticket_url": url_for("ticket_page", booking_id=booking_id),
            "message": f"Booking confirmed! Ref: {booking_code}",
        }
    ), 201


@app.route("/api/bookings/<booking_id>/cancel", methods=["POST"])
def api_cancel_booking(booking_id: str):
    existing = store.get_by_key("bookings", "booking_id", booking_id)
    if not existing:
        return jsonify({"error": "Booking not found."}), 404
    # Allow owner or admin to cancel; also allow direct ticket-page cancel by matching email if guest
    payload = request.get_json(silent=True) or {}
    if g.user:
        is_owner = (
            existing.get("user_id") == g.user["user_id"]
            or existing.get("customer_email", "").lower() == g.user["email"].lower()
            or g.user.get("role") == "admin"
        )
        if not is_owner:
            return jsonify({"error": "Not authorized to cancel this booking."}), 403
    else:
        email_check = (payload.get("email") or "").strip().lower()
        if email_check and email_check != existing.get("customer_email", "").lower():
            return jsonify({"error": "Email does not match booking record."}), 403

    ok, booking, err = store.cancel_booking_and_release_seats(booking_id)
    if not ok:
        return jsonify({"error": err}), 400

    notif = notifier.publish(
        event_type="BOOKING_CANCELLED",
        subject=f"Movie Magic Booking Cancelled — {booking['booking_code']}",
        message=(
            f"Hi {booking['customer_name']}, booking {booking['booking_code']} for {booking['movie_title']} "
            f"on {booking['show_date']} ({', '.join(booking['seats'])}) has been cancelled. "
            f"Seats have been released and ₹{booking['total_amount']:.2f} refund is initiated."
        ),
        recipient=booking["customer_email"],
    )
    return jsonify({"booking": booking, "notification": notif, "message": "Booking cancelled and seats released."})


# --- Admin API ---

@app.route("/api/admin/stats")
@admin_required
def api_admin_stats():
    movies = store.list_all("movies")
    theatres = store.list_all("theatres")
    shows = store.list_all("shows")
    bookings = store.list_all("bookings")
    notifications = store.list_all("notifications")

    confirmed = [b for b in bookings if b.get("status") == "confirmed"]
    cancelled = [b for b in bookings if b.get("status") == "cancelled"]
    total_revenue = round(sum(float(b.get("total_amount", 0)) for b in confirmed), 2)

    total_capacity = sum(int(s.get("rows", 7)) * int(s.get("cols", 10)) for s in shows)
    total_booked = sum(len(s.get("booked_seats", [])) for s in shows)
    avg_occupancy = round((total_booked / total_capacity) * 100, 1) if total_capacity else 0.0

    # Revenue breakdown by movie
    rev_by_movie: dict[str, float] = {}
    tickets_by_movie: dict[str, int] = {}
    for b in confirmed:
        title = b.get("movie_title", "Unknown")
        rev_by_movie[title] = round(rev_by_movie.get(title, 0.0) + float(b.get("total_amount", 0)), 2)
        tickets_by_movie[title] = tickets_by_movie.get(title, 0) + len(b.get("seats", []))

    movie_chart = [
        {"title": k, "revenue": v, "tickets": tickets_by_movie.get(k, 0)}
        for k, v in sorted(rev_by_movie.items(), key=lambda x: x[1], reverse=True)
    ]

    # City occupancy
    city_occ: dict[str, list[float]] = {}
    t_map = {t["theatre_id"]: t for t in theatres}
    for s in shows:
        th = t_map.get(s.get("theatre_id"))
        city = th["city"] if th else "Other"
        cap = int(s.get("rows", 7)) * int(s.get("cols", 10))
        occ = (len(s.get("booked_seats", [])) / cap) * 100 if cap else 0
        city_occ.setdefault(city, []).append(occ)
    city_chart = [
        {"city": c, "avg_occupancy": round(sum(vals) / len(vals), 1)}
        for c, vals in sorted(city_occ.items())
    ]

    return jsonify(
        {
            "mode": store.mode,
            "aws_region": AWS_REGION,
            "kpis": {
                "total_revenue": total_revenue,
                "confirmed_bookings": len(confirmed),
                "cancelled_bookings": len(cancelled),
                "active_movies": len([m for m in movies if m.get("status") == "now_showing"]),
                "total_theatres": len(theatres),
                "active_shows": len([s for s in shows if s.get("status") == "active"]),
                "avg_occupancy": avg_occupancy,
                "notifications_sent": len(notifications),
            },
            "revenue_by_movie": movie_chart,
            "occupancy_by_city": city_chart,
        }
    )


@app.route("/api/admin/notifications")
@admin_required
def api_admin_notifications():
    items = store.list_all("notifications")
    items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return jsonify({"notifications": items, "count": len(items)})


@app.route("/api/admin/notifications/broadcast", methods=["POST"])
@admin_required
def api_admin_broadcast():
    payload = request.get_json(silent=True) or {}
    subject = (payload.get("subject") or "Movie Magic Flash Offer").strip()
    message = (payload.get("message") or "").strip()
    recipient = (payload.get("recipient") or "all-subscribers").strip()
    if len(message) < 5:
        return jsonify({"error": "Broadcast message must be at least 5 characters."}), 400
    notif = notifier.publish(
        event_type="ADMIN_BROADCAST",
        subject=subject,
        message=message,
        recipient=recipient,
    )
    return jsonify({"notification": notif, "message": "Notification dispatched!"}), 201


@app.route("/api/admin/reset-demo", methods=["POST"])
@admin_required
def api_reset_demo():
    if store.mode != "local":
        return jsonify({"error": "Demo reset is only allowed in local demo mode."}), 400
    store.reset_seed()
    return jsonify({"message": "Local demo database restored to fresh seed state."})


# ---------------------------------------------------------------------------
# 9. ERROR HANDLERS
# ---------------------------------------------------------------------------

@app.errorhandler(404)
def handle_404(_err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Resource not found."}), 404
    return render_template("error.html", code=404, title="Reel Not Found", message="We couldn't find that page in our screening room."), 404


@app.errorhandler(403)
def handle_403(_err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Access denied."}), 403
    return render_template("error.html", code=403, title="VIP Access Only", message="You need administrator privileges to enter the control room."), 403


@app.errorhandler(500)
def handle_500(err):
    logger.exception("Unhandled server error: %s", err)
    if request.path.startswith("/api/"):
        return jsonify({"error": "An internal server error occurred."}), 500
    return render_template("error.html", code=500, title="Projector Hiccup", message="Something unexpected happened on our end. Please try again shortly."), 500


# ---------------------------------------------------------------------------
# 10. ENTRYPOINT
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    debug = os.environ.get("FLASK_DEBUG", "false").lower() == "true"
    logger.info("Starting Movie Magic on http://127.0.0.1:%d [mode=%s]", port, store.mode)
    app.run(host="0.0.0.0", port=port, debug=debug)
