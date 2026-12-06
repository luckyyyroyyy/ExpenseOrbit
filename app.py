from flask import Flask, render_template, request, redirect, url_for, flash, send_file, session, make_response, send_from_directory, jsonify, abort
import pytesseract
from PIL import Image as PILImage, ImageOps
import sys
from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate
from flask_wtf.csrf import CSRFProtect, CSRFError
from flask_caching import Cache
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_compress import Compress
import redis as redis_lib
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from urllib.parse import urlencode
from datetime import datetime, timedelta
from functools import wraps
from xml.sax.saxutils import escape as xml_escape
import requests
import jwt
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib import pagesizes
from reportlab.lib.units import inch
from reportlab.lib.styles import ParagraphStyle
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import calendar
import os
import re
import csv
import io
import secrets
import smtplib
import threading
from email.message import EmailMessage

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

IS_PRODUCTION = (
    os.environ.get("FLASK_ENV", "").lower() == "production"
    or os.environ.get("RENDER") is not None
    or os.environ.get("RAILWAY_ENVIRONMENT") is not None
)

secret_key = os.environ.get("SECRET_KEY")
if not secret_key:
    if IS_PRODUCTION:
        raise RuntimeError("SECRET_KEY environment variable must be set in production.")
    secret_key = "dev-only-insecure-key-change-me"

app.secret_key = secret_key
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = (
    os.environ.get("SESSION_COOKIE_SECURE", "").lower() == "true" or IS_PRODUCTION
)
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=30)
app.config['SESSION_REFRESH_EACH_REQUEST'] = True
app.config['MAX_CONTENT_LENGTH'] = 5 * 1024 * 1024  # 5 MB upload limit
app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 604800  # 7 days static asset caching

csrf = CSRFProtect(app)
Compress(app)

if sys.platform == 'win32':
    # Try multiple common paths for Tesseract OCR on Windows
    win_user = os.environ.get("USERNAME", "")
    possible_tesseract_paths = [
        r'C:\Program Files\Tesseract-OCR\tesseract.exe',
        r'C:\Program Files (x86)\Tesseract-OCR\tesseract.exe',
    ]
    if win_user:
        possible_tesseract_paths.extend([
            rf'C:\Users\{win_user}\AppData\Local\Tesseract-OCR\tesseract.exe',
            rf'C:\Users\{win_user}\AppData\Local\Programs\Tesseract-OCR\tesseract.exe',
        ])

    tesseract_found = False
    for path in possible_tesseract_paths:
        if os.path.exists(path):
            pytesseract.pytesseract.tesseract_cmd = path
            tesseract_found = True
            break

    if not tesseract_found:
        # Fallback to 'tesseract' command if it's in the system PATH
        import subprocess
        try:
            subprocess.run(['tesseract', '--version'], capture_output=True, check=True)
        except (subprocess.CalledProcessError, FileNotFoundError):
            pass

BASE_DIR = os.path.abspath(os.path.dirname(__file__))

def _extract_service_url(raw_val, schemes):
    """Strip surrounding quotes or CLI copy-paste prefixes (e.g. psql, redis-cli) from env URLs."""
    val = (raw_val or "").strip().strip('\'"').strip()
    if not val:
        return ""
    scheme_group = "|".join(re.escape(s) for s in schemes)
    match = re.search(rf'((?:{scheme_group})(?:\+[A-Za-z0-9_]+)?://\S+)', val, flags=re.IGNORECASE)
    if match:
        extracted = match.group(1).rstrip('\'"')
        if "--tls" in val.lower() and extracted.lower().startswith("redis://"):
            extracted = "rediss://" + extracted[len("redis://"):]
        return extracted
    return val

database_url = _extract_service_url(os.environ.get("DATABASE_URL", ""), ("postgresql", "postgres", "sqlite"))
if database_url:
    database_url = re.sub(
        r'^postgres(?:ql)?(?:\+[A-Za-z0-9_]+)?://',
        'postgresql+psycopg2://',
        database_url,
        count=1,
        flags=re.IGNORECASE,
    )

db_uri = database_url or ('sqlite:///' + os.path.join(BASE_DIR, 'expenses.db'))
app.config['SQLALCHEMY_DATABASE_URI'] = db_uri
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

engine_options = {
    'pool_pre_ping': True,
    'pool_recycle': 300,
}
if not db_uri.startswith('sqlite'):
    engine_options['pool_size'] = 5
    engine_options['max_overflow'] = 10
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = engine_options

raw_redis_url = _extract_service_url(os.environ.get("REDIS_URL", ""), ("rediss", "redis", "unix"))
REDIS_URL = raw_redis_url if raw_redis_url.startswith(("redis://", "rediss://", "unix://")) else ""
if raw_redis_url and not REDIS_URL:
    app.logger.warning("Ignoring invalid REDIS_URL scheme (expected redis://, rediss://, or unix://); falling back to SimpleCache.")

app.config['CACHE_DEFAULT_TIMEOUT'] = 300
if REDIS_URL:
    try:
        app.config['CACHE_TYPE'] = 'RedisCache'
        app.config['CACHE_REDIS_URL'] = REDIS_URL
        cache = Cache(app)
    except Exception:
        app.logger.exception("RedisCache initialization failed; falling back to SimpleCache.")
        REDIS_URL = ""
        app.config['CACHE_TYPE'] = 'SimpleCache'
        app.config.pop('CACHE_REDIS_URL', None)
        cache = Cache(app)
else:
    app.config['CACHE_TYPE'] = 'SimpleCache'
    cache = Cache(app)

limiter = Limiter(
    key_func=get_remote_address,
    app=app,
    storage_uri=REDIS_URL or "memory://",
    swallow_errors=True,
    strategy="fixed-window",
)

db = SQLAlchemy(app)
migrate = Migrate(app, db)

CURRENCY_MAP = {
    'INR': '₹',
    'USD': '$',
    'EUR': '€',
    'GBP': '£',
}

# ================= MODELS =================
class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100))
    email = db.Column(db.String(120), unique=True)
    password = db.Column(db.String(200), nullable=True)
    currency = db.Column(db.String(10), default='INR')
    sms_detector_enabled = db.Column(db.Boolean, default=False)
    sms_webhook_token = db.Column(db.String(64), unique=True, nullable=True)
    oauth_provider = db.Column(db.String(32), default='local')
    oauth_sub = db.Column(db.String(200), nullable=True)
    avatar_url = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    last_seen_at = db.Column(db.DateTime, nullable=True, index=True)

class PwaDevice(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    device_key = db.Column(db.String(64), unique=True, nullable=False, index=True)
    platform = db.Column(db.String(20), default='other', index=True)
    install_type = db.Column(db.String(20), default='standalone')
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True, index=True)
    installed_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    last_seen_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    launch_count = db.Column(db.Integer, default=1)

class UsageEvent(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    event_type = db.Column(db.String(40), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

class SmsEvent(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    raw_text = db.Column(db.Text)
    tx_type = db.Column(db.String(20))  # 'debit' or 'credit'
    amount = db.Column(db.Float)
    counterparty = db.Column(db.String(120))
    account_ref = db.Column(db.String(80))
    payment_mode = db.Column(db.String(50))
    category = db.Column(db.String(100))
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), index=True)

class Expense(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    amount = db.Column(db.Float)
    category = db.Column(db.String(100))
    note = db.Column(db.String(200))
    expense_date = db.Column(db.Date, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), index=True)

class Income(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    source = db.Column(db.String(100))
    amount = db.Column(db.Float)
    income_date = db.Column(db.Date, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), index=True)

class Budget(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    category = db.Column(db.String(100))
    monthly_limit = db.Column(db.Float)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), index=True)

class Subscription(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100))
    amount = db.Column(db.Float)
    category = db.Column(db.String(100))
    billing_day = db.Column(db.Integer)
    last_processed_date = db.Column(db.Date, nullable=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), index=True)

class Category(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100))
    type = db.Column(db.String(50)) # 'Expense' or 'Income'
    icon = db.Column(db.String(50), default="fa-tag")
    color = db.Column(db.String(20), default="#8b5cf6")
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), index=True)

class SavingsGoal(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100))
    target_amount = db.Column(db.Float)
    current_amount = db.Column(db.Float, default=0.0)
    deadline = db.Column(db.Date, nullable=True)
    color = db.Column(db.String(20), default="#10b981")
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), index=True)

class SupportTicket(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    category = db.Column(db.String(60))
    subject = db.Column(db.String(150))
    message = db.Column(db.Text)
    rating = db.Column(db.Integer, default=5)
    status = db.Column(db.String(30), default='Submitted')
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), index=True)

def _ensure_schema_columns():
    """Safely add newly introduced columns on pre-existing databases."""
    inspector = db.inspect(db.engine)
    if 'user' in inspector.get_table_names():
        columns = {col['name'] for col in inspector.get_columns('user')}
        user_table = db.engine.dialect.identifier_preparer.quote('user')
        changed = False
        if 'currency' not in columns:
            db.session.execute(db.text(f"ALTER TABLE {user_table} ADD COLUMN currency VARCHAR(10) DEFAULT 'INR'"))
            changed = True
        if 'sms_detector_enabled' not in columns:
            db.session.execute(db.text(f"ALTER TABLE {user_table} ADD COLUMN sms_detector_enabled BOOLEAN DEFAULT FALSE"))
            changed = True
        if 'sms_webhook_token' not in columns:
            db.session.execute(db.text(f"ALTER TABLE {user_table} ADD COLUMN sms_webhook_token VARCHAR(64)"))
            changed = True
        if 'oauth_provider' not in columns:
            db.session.execute(db.text(f"ALTER TABLE {user_table} ADD COLUMN oauth_provider VARCHAR(32) DEFAULT 'local'"))
            changed = True
        if 'oauth_sub' not in columns:
            db.session.execute(db.text(f"ALTER TABLE {user_table} ADD COLUMN oauth_sub VARCHAR(200)"))
            changed = True
        if 'avatar_url' not in columns:
            db.session.execute(db.text(f"ALTER TABLE {user_table} ADD COLUMN avatar_url VARCHAR(500)"))
            changed = True
        if 'created_at' not in columns:
            db.session.execute(db.text(f"ALTER TABLE {user_table} ADD COLUMN created_at TIMESTAMP"))
            changed = True
        if 'last_seen_at' not in columns:
            db.session.execute(db.text(f"ALTER TABLE {user_table} ADD COLUMN last_seen_at TIMESTAMP"))
            changed = True
        if changed:
            db.session.commit()

    tables = set(inspector.get_table_names())
    index_specs = [
        ('user', 'ix_user_created_at', 'created_at'),
        ('user', 'ix_user_last_seen_at', 'last_seen_at'),
        ('sms_event', 'ix_sms_event_created_at', 'created_at'),
        ('sms_event', 'ix_sms_event_user_id', 'user_id'),
        ('expense', 'ix_expense_expense_date', 'expense_date'),
        ('expense', 'ix_expense_user_id', 'user_id'),
        ('income', 'ix_income_income_date', 'income_date'),
        ('income', 'ix_income_user_id', 'user_id'),
        ('budget', 'ix_budget_user_id', 'user_id'),
        ('subscription', 'ix_subscription_user_id', 'user_id'),
        ('category', 'ix_category_user_id', 'user_id'),
        ('savings_goal', 'ix_savings_goal_user_id', 'user_id'),
        ('support_ticket', 'ix_support_ticket_user_id', 'user_id'),
        ('support_ticket', 'ix_support_ticket_created_at', 'created_at'),
        ('pwa_device', 'ix_pwa_device_installed_at', 'installed_at'),
        ('pwa_device', 'ix_pwa_device_last_seen_at', 'last_seen_at'),
        ('pwa_device', 'ix_pwa_device_platform', 'platform'),
        ('usage_event', 'ix_usage_event_type', 'event_type'),
        ('usage_event', 'ix_usage_event_created_at', 'created_at'),
    ]
    idx_changed = False
    for table_name, index_name, col_name in index_specs:
        if table_name in tables:
            target_table = db.engine.dialect.identifier_preparer.quote(table_name) if table_name == 'user' else table_name
            db.session.execute(db.text(f"CREATE INDEX IF NOT EXISTS {index_name} ON {target_table} ({col_name})"))
            idx_changed = True
    if idx_changed:
        db.session.commit()

with app.app_context():
    try:
        db.create_all()
        _ensure_schema_columns()
    except Exception:
        db.session.rollback()
        app.logger.exception("Startup schema initialization warning")

def get_user_currency():
    code = session.get('user_currency')
    if not code and 'user_id' in session:
        user = db.session.get(User, session['user_id'])
        code = (user.currency if user and user.currency else 'INR')
        session['user_currency'] = code
    code = code if code in CURRENCY_MAP else 'INR'
    return code, CURRENCY_MAP[code]

ADMIN_EMAILS = {
    email.strip().lower()
    for email in os.environ.get("ADMIN_EMAIL", "luckyyyroyyy@gmail.com").split(",")
    if email.strip()
}

def _current_owner_user():
    user_id = session.get('user_id')
    if not user_id:
        return None
    user = db.session.get(User, user_id)
    if not user or not user.email:
        return None
    return user if user.email.strip().lower() in ADMIN_EMAILS else None

def owner_required(f):
    @wraps(f)
    def wrap(*args, **kwargs):
        if _current_owner_user() is None:
            abort(404)
        return f(*args, **kwargs)
    return wrap

def log_usage_event(event_type, user_id=None):
    """Persist lightweight feature usage events without interrupting the caller."""
    try:
        db.session.add(UsageEvent(event_type=str(event_type)[:40], user_id=user_id))
        db.session.commit()
    except Exception:
        db.session.rollback()

@app.before_request
def _keep_session_persistent():
    if 'user_id' in session:
        if not session.permanent:
            session.permanent = True
        now_ts = int(datetime.utcnow().timestamp())
        if now_ts - int(session.get('_last_seen_ping', 0) or 0) >= 300:
            try:
                User.query.filter_by(id=session['user_id']).update({'last_seen_at': datetime.utcnow()})
                db.session.commit()
                session['_last_seen_ping'] = now_ts
            except Exception:
                db.session.rollback()

def _get_user_avatar():
    if 'user_id' not in session:
        return ''
    if 'user_avatar' not in session:
        user = db.session.get(User, session['user_id'])
        session['user_avatar'] = (user.avatar_url if user and user.avatar_url else '')
    return session.get('user_avatar', '')

@app.context_processor
def inject_globals():
    code, symbol = get_user_currency()
    return {
        'currency_code': code,
        'currency_symbol': symbol,
        'currencies': CURRENCY_MAP,
        'active_endpoint': request.endpoint or '',
        'user_avatar': _get_user_avatar(),
        'is_owner_admin': bool(_current_owner_user()),
    }

def invalidate_user_cache(user_id):
    """Clear cached per-user aggregations after financial mutations."""
    if not user_id:
        return
    try:
        cache.delete(f"report_6m:{user_id}")
    except Exception:
        app.logger.warning("Failed to invalidate cache for user %s", user_id)

# ================= SEED DEFAULTS =================
def seed_default_categories(user_id):
    if session.get('categories_seeded_for') == user_id:
        return
    if Category.query.filter_by(user_id=user_id).count() == 0:
        default_expenses = [
            ("Food", "fa-utensils", "#f59e0b"),
            ("Transport", "fa-bus", "#38bdf8"),
            ("Entertainment", "fa-film", "#ec4899"),
            ("Shopping", "fa-bag-shopping", "#8b5cf6"),
            ("Utilities", "fa-bolt", "#eab308"),
            ("Healthcare", "fa-notes-medical", "#ef4444"),
            ("Other", "fa-tag", "#94a3b8")
        ]
        default_incomes = [
            ("Salary", "fa-building-columns", "#10b981"),
            ("Freelance", "fa-laptop-code", "#3b82f6"),
            ("Other Income", "fa-wallet", "#64748b")
        ]
        
        for name, icon, color in default_expenses:
            db.session.add(Category(name=name, type="Expense", icon=icon, color=color, user_id=user_id))
        
        for name, icon, color in default_incomes:
            db.session.add(Category(name=name, type="Income", icon=icon, color=color, user_id=user_id))
            
        db.session.commit()
    session['categories_seeded_for'] = user_id

# ================= DATE PARSER =================
def parse_date(date_str):
    if not date_str:
        return datetime.today().date()
    date_str = str(date_str).strip()
    for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%m/%d/%Y', '%d/%m/%Y', '%Y/%m/%d', '%d-%b-%Y', '%d %b %Y', '%d-%B-%Y', '%d %B %Y', '%d/%b/%Y', '%b %d, %Y', '%B %d, %Y'):
        try:
            return datetime.strptime(date_str, fmt).date()
        except ValueError:
            continue
    return datetime.today().date()

def parse_month_param(selected_month):
    today = datetime.today()
    if selected_month:
        try:
            parts = selected_month.strip().split('-')
            if len(parts) == 2:
                year, month = int(parts[0]), int(parts[1])
                if 1900 <= year <= 2100 and 1 <= month <= 12:
                    return year, month, f"{year}-{str(month).zfill(2)}"
        except (ValueError, TypeError):
            pass
    return today.year, today.month, f"{today.year}-{str(today.month).zfill(2)}"

# ================= AUTO-CATEGORIZATION =================
def get_category_by_merchant(note):
    mapping = {
        r'uber|lyft|taxi|bus|train|metro': 'Transport',
        r'mcdonalds|burger king|starbucks|restaurant|cafe|grocery|walmart|kroger': 'Food',
        r'netflix|hulu|spotify|steam|playstation|xbox': 'Entertainment',
        r'amazon|ebay|target|shop': 'Shopping',
        r'electric|water|gas|internet|verizon|at&t': 'Utilities',
        r'hospital|pharmacy|doctor|clinic': 'Healthcare'
    }
    for pattern, category in mapping.items():
        if re.search(pattern, note, re.IGNORECASE):
            return category
    return "Other"

# ============== LOGIN REQUIRED ==============
def login_required(f):
    @wraps(f)
    def wrap(*args, **kwargs):
        if 'user_id' not in session:
            if request.path.startswith('/api/') or request.path == '/scan_receipt' or request.is_json:
                return jsonify({"success": False, "error": "Authentication required", "message": "Session expired. Please log in again."}), 401
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return wrap

# ================= REGISTER =================
@app.route('/register', methods=['GET','POST'])
@limiter.limit("20 per minute", methods=["POST"])
def register():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip().lower()
        password_raw = request.form.get('password', '')

        if not name or not email or not password_raw:
            flash("All fields are required.", "danger")
            return redirect(url_for('register'))
            
        if len(password_raw) < 6:
            flash("Password must be at least 6 characters long.", "warning")
            return redirect(url_for('register'))

        password = generate_password_hash(password_raw)

        if User.query.filter_by(email=email).first():
            flash("Email already exists", "danger")
            return redirect(url_for('register'))

        now_utc = datetime.utcnow()
        user = User(name=name, email=email, password=password, created_at=now_utc, last_seen_at=now_utc)
        db.session.add(user)
        db.session.commit()
        
        seed_default_categories(user.id)

        flash("Account created. Login now.", "success")
        return redirect(url_for('login'))

    return render_template('register.html')

# ================= LOGIN =================
@app.route('/login', methods=['GET','POST'])
@limiter.limit("30 per minute", methods=["POST"])
def login():
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        
        if not email or not password:
            flash("Please enter both email and password.", "warning")
            return redirect(url_for('login'))

        user = User.query.filter_by(email=email).first()

        if user and not user.password:
            flash("This account was created with Google. Please continue with Google.", "info")
            return redirect(url_for('login'))

        if user and user.password and check_password_hash(user.password, password):
            now_utc = datetime.utcnow()
            user.last_seen_at = now_utc
            if not user.created_at:
                user.created_at = now_utc
            db.session.commit()
            session.permanent = True
            session['user_id'] = user.id
            session['user_name'] = user.name
            session['user_currency'] = user.currency or 'INR'
            session['user_avatar'] = user.avatar_url or ''
            session['_last_seen_ping'] = int(now_utc.timestamp())
            seed_default_categories(user.id)
            return redirect(url_for('index'))

        flash("Invalid email or password.", "danger")

    return render_template('login.html')

# ================= GOOGLE OAUTH 2.0 / OIDC =================
def _oauth_serializer():
    return URLSafeTimedSerializer(app.secret_key, salt='eo-oauth-state')

def _make_oauth_state(provider, nonce):
    return _oauth_serializer().dumps({'p': provider, 'n': nonce, 'r': secrets.token_urlsafe(12)})

def _verify_oauth_state(state_token, expected_provider):
    try:
        payload = _oauth_serializer().loads(state_token, max_age=600)
        if payload.get('p') != expected_provider:
            return None
        return payload
    except (BadSignature, SignatureExpired, Exception):
        return None

def _complete_oauth_login(provider, subject_id, email, full_name, avatar_url=None):
    normalized_email = (email or '').strip().lower()
    if not normalized_email:
        flash("Your provider did not share an email address.", "danger")
        return redirect(url_for('login'))

    clean_avatar = None
    if isinstance(avatar_url, str) and avatar_url.strip().startswith('https://'):
        clean_avatar = avatar_url.strip()[:500]

    now_utc = datetime.utcnow()
    user = User.query.filter_by(oauth_provider=provider, oauth_sub=subject_id).first()
    if user:
        changed = False
        if clean_avatar and user.avatar_url != clean_avatar:
            user.avatar_url = clean_avatar
            changed = True
        if full_name and not user.name:
            user.name = full_name.strip()[:100]
            changed = True
        user.last_seen_at = now_utc
        if not user.created_at:
            user.created_at = now_utc
        db.session.commit()
    else:
        user = User.query.filter_by(email=normalized_email).first()
        if user:
            user.oauth_provider = provider
            user.oauth_sub = subject_id
            if not user.name and full_name:
                user.name = full_name.strip()[:100]
            if clean_avatar:
                user.avatar_url = clean_avatar
            user.last_seen_at = now_utc
            if not user.created_at:
                user.created_at = now_utc
            db.session.commit()
        else:
            display_name = (full_name or normalized_email.split('@')[0]).strip()[:100]
            user = User(
                name=display_name,
                email=normalized_email,
                password=None,
                oauth_provider=provider,
                oauth_sub=subject_id,
                avatar_url=clean_avatar,
                created_at=now_utc,
                last_seen_at=now_utc,
            )
            db.session.add(user)
            db.session.commit()

    seed_default_categories(user.id)
    session.permanent = True
    session['user_id'] = user.id
    session['user_name'] = user.name
    session['user_currency'] = user.currency or 'INR'
    session['user_avatar'] = user.avatar_url or ''
    session['_last_seen_ping'] = int(now_utc.timestamp())
    flash(f"Signed in with {provider.title()} as {user.name}.", "success")
    return redirect(url_for('index'))

@app.route('/auth/google')
@limiter.limit("20 per minute")
def auth_google():
    client_id = os.environ.get('GOOGLE_CLIENT_ID', '').strip()
    client_secret = os.environ.get('GOOGLE_CLIENT_SECRET', '').strip()
    if not client_id or not client_secret:
        flash("Google Sign-In is not configured on this server yet. Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to enable it.", "warning")
        return redirect(request.referrer or url_for('login'))

    nonce = secrets.token_urlsafe(24)
    state = _make_oauth_state('google', nonce)
    session['oauth_google_nonce'] = nonce

    params = urlencode({
        'client_id': client_id,
        'redirect_uri': url_for('auth_google_callback', _external=True),
        'response_type': 'code',
        'scope': 'openid email profile',
        'state': state,
        'nonce': nonce,
        'prompt': 'select_account',
    })
    return redirect(f"https://accounts.google.com/o/oauth2/v2/auth?{params}")

@app.route('/auth/google/callback')
@limiter.limit("20 per minute")
def auth_google_callback():
    if request.args.get('error'):
        flash("Google sign-in was cancelled or denied.", "warning")
        return redirect(url_for('login'))

    state = request.args.get('state', '')
    code = request.args.get('code', '')
    state_payload = _verify_oauth_state(state, 'google')
    if not state_payload or not code:
        flash("Invalid or expired Google sign-in session. Please try again.", "danger")
        return redirect(url_for('login'))

    client_id = os.environ.get('GOOGLE_CLIENT_ID', '').strip()
    client_secret = os.environ.get('GOOGLE_CLIENT_SECRET', '').strip()
    if not client_id or not client_secret:
        flash("Google Sign-In is not configured.", "warning")
        return redirect(url_for('login'))

    try:
        token_res = requests.post(
            "https://oauth2.googleapis.com/token",
            data={
                'code': code,
                'client_id': client_id,
                'client_secret': client_secret,
                'redirect_uri': url_for('auth_google_callback', _external=True),
                'grant_type': 'authorization_code',
            },
            timeout=10,
        )
        token_data = token_res.json()
        id_token_str = token_data.get('id_token')
        if not token_res.ok or not id_token_str:
            flash("Could not verify Google login token.", "danger")
            return redirect(url_for('login'))

        jwks_client = jwt.PyJWKClient("https://www.googleapis.com/oauth2/v3/certs")
        signing_key = jwks_client.get_signing_key_from_jwt(id_token_str)
        claims = jwt.decode(
            id_token_str,
            signing_key.key,
            algorithms=["RS256"],
            audience=client_id,
            issuer=["https://accounts.google.com", "accounts.google.com"],
        )
        expected_nonce = session.pop('oauth_google_nonce', None) or state_payload.get('n')
        if claims.get('nonce') != expected_nonce:
            flash("Google token nonce mismatch.", "danger")
            return redirect(url_for('login'))
        if not claims.get('email_verified', False):
            flash("Please verify your Google email address before signing in.", "warning")
            return redirect(url_for('login'))

        return _complete_oauth_login(
            'google',
            claims.get('sub'),
            claims.get('email'),
            claims.get('name') or claims.get('given_name'),
            avatar_url=claims.get('picture'),
        )
    except Exception:
        app.logger.exception("Google OAuth callback error")
        flash("Google sign-in failed. Please try again.", "danger")
        return redirect(url_for('login'))

# ================= LOGOUT =================
@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))

# ================= LANDING PAGE =================
@app.route('/')
def landing():
    if 'user_id' in session:
        return redirect(url_for('index'))
    return render_template('landing.html')

# ================= DASHBOARD =================
@app.route('/dashboard')
@login_required
def index():
    user_id = session['user_id']
    seed_default_categories(user_id)

        

    # Get selected month from URL (default = current month)
    today = datetime.today()
    year, month, selected_month = parse_month_param(request.args.get('month'))

    # ================= AUTO-PROCESS SUBSCRIPTIONS =================
    subscriptions = Subscription.query.filter_by(user_id=user_id).all()
    _, last_day_of_current_month = calendar.monthrange(today.year, today.month)
    
    new_expenses_added = False
    for sub in subscriptions:
        effective_billing_day = min(max(1, sub.billing_day), last_day_of_current_month)
        # Check if the billing day has arrived for the current month
        if today.day >= effective_billing_day:
            # Check if it was already processed *this* month and year
            already_processed_this_month = False
            if sub.last_processed_date:
                if sub.last_processed_date.year == today.year and sub.last_processed_date.month == today.month:
                    already_processed_this_month = True
            
            if not already_processed_this_month:
                # Create the auto-expense
                expense_date = datetime(today.year, today.month, effective_billing_day).date()
                new_expense = Expense(
                    amount=sub.amount,
                    category=sub.category,
                    note=f"Auto-Sub: {sub.name}",
                    expense_date=expense_date,
                    user_id=user_id
                )
                db.session.add(new_expense)
                
                # Update subscription processing date
                sub.last_processed_date = today.date()
                new_expenses_added = True

    if new_expenses_added:
        db.session.commit()
        flash("Logged upcoming automatic subscriptions.", "info")

    # Filter expenses by selected month
    expenses = Expense.query.filter(
        Expense.user_id == user_id,
        db.extract('year', Expense.expense_date) == year,
        db.extract('month', Expense.expense_date) == month
    ).order_by(Expense.expense_date.desc()).all()

    incomes = Income.query.filter(
        Income.user_id == user_id,
        db.extract('year', Income.income_date) == year,
        db.extract('month', Income.income_date) == month
    ).all()

    total_expense = sum(e.amount for e in expenses)
    total_income = sum(i.amount for i in incomes)
    savings = total_income - total_expense

    # Financial score
    score = 100
    if total_income > 0:
        ratio = total_expense / total_income
        score = max(0, 100 - int(ratio * 100))

    # ================= BUDGET =================
    budget_data = []

    budgets = Budget.query.filter_by(user_id=user_id).all()

    for budget in budgets:
        if budget.category == "Overall":
            spent = total_expense
        else:
            spent = sum(e.amount for e in expenses if e.category == budget.category)
            
        percentage = 0
        if budget.monthly_limit > 0:
            percentage = round((spent / budget.monthly_limit) * 100, 1)

        if percentage >= 90:
            status = "danger"
        elif percentage >= 70:
            status = "warning"
        else:
            status = "safe"

        budget_data.append({
            "category": budget.category,
            "limit": budget.monthly_limit,
            "spent": spent,
            "percentage": percentage,
            "status": status
        })
        
    # Sort budget_data so 'Overall' is first
    budget_data.sort(key=lambda x: 0 if x['category'] == 'Overall' else 1)

    # ================= READABLE MONTH =================
    from calendar import month_name
    readable_month = f"{month_name[month]} {year}"

    # ================= SMART INSIGHTS =================
    insights = []

    # 1. Savings ratio check
    if total_income > 0:
        saving_ratio = (savings / total_income) * 100
    else:
        saving_ratio = 0

    if saving_ratio < 20:
        insights.append({
            "type": "warning",
            "message": "Your savings are below 20% of income. Try reducing non-essential expenses."
        })
    else:
        insights.append({
            "type": "good",
            "message": "Great! You're maintaining healthy savings."
        })

    # 2. Budget risk check
    if budget_data:
        overall_b = next((b for b in budget_data if b["category"] == "Overall"), None)
        if overall_b:
            if overall_b["percentage"] >= 90:
                insights.append({
                    "type": "danger",
                    "message": "⚠ You are about to exceed your Overall monthly budget!"
                })
            elif overall_b["percentage"] >= 70:
                insights.append({
                    "type": "warning",
                    "message": "You're close to your Overall monthly budget limit."
                })
        
        for b in budget_data:
            if b["category"] != "Overall" and b["percentage"] >= 90:
                insights.append({
                    "type": "warning",
                    "message": f"⚠ You are about to exceed your budget for {b['category']}!"
                })

    # 3. Expense vs Income check
    if total_expense > total_income:
        insights.append({
            "type": "danger",
            "message": "You are spending more than you earn this month."
        })

    # 4. Month-over-Month Comparison
    if month == 1:
        prev_month = 12
        prev_year = year - 1
    else:
        prev_month = month - 1
        prev_year = year

    prev_total_expense = db.session.query(db.func.sum(Expense.amount)).filter(
        Expense.user_id == user_id,
        db.extract('year', Expense.expense_date) == prev_year,
        db.extract('month', Expense.expense_date) == prev_month
    ).scalar() or 0

    prev_total_income = db.session.query(db.func.sum(Income.amount)).filter(
        Income.user_id == user_id,
        db.extract('year', Income.income_date) == prev_year,
        db.extract('month', Income.income_date) == prev_month
    ).scalar() or 0

    expense_delta_pct = round(((total_expense - prev_total_expense) / prev_total_expense) * 100, 1) if prev_total_expense > 0 else None
    income_delta_pct = round(((total_income - prev_total_income) / prev_total_income) * 100, 1) if prev_total_income > 0 else None
    
    if prev_total_expense > 0:
        diff = total_expense - prev_total_expense
        diff_pct = (diff / prev_total_expense) * 100
        if diff_pct > 0:
            insights.append({
                "type": "warning",
                "message": f"📊 You've spent {abs(diff_pct):.1f}% more this month compared to last month."
            })
        else:
            insights.append({
                "type": "good",
                "message": f"📉 Great job! You've spent {abs(diff_pct):.1f}% less this month compared to last month."
            })

    # ================= FORECASTING (PREDICTIVE AI) =================
    _, days_in_month = calendar.monthrange(year, month)
    forecast_days = list(range(1, days_in_month + 1))
    
    daily_totals = {d: 0.0 for d in forecast_days}
    for e in expenses:
        if e.expense_date.year == year and e.expense_date.month == month:
            d = e.expense_date.day
            daily_totals[d] += e.amount
            
    actual_cumulative = []
    projected_cumulative = []
    
    running_total = 0.0
    current_day = today.day if (today.year == year and today.month == month) else days_in_month
    
    for d in forecast_days:
        running_total += daily_totals[d]
        if d <= current_day:
            actual_cumulative.append(running_total)
            projected_cumulative.append(None)
        else:
            actual_cumulative.append(None)
            
    # Link the projection to the last known point
    if current_day > 0 and current_day < days_in_month:
        projected_cumulative[current_day - 1] = actual_cumulative[current_day - 1]
    
    daily_rate = actual_cumulative[current_day - 1] / current_day if current_day > 0 else 0
    projected_total = daily_rate * days_in_month
    
    for d in forecast_days:
        if d > current_day:
            project_val = daily_rate * d
            projected_cumulative.append(round(project_val, 2))

    _, currency_symbol = get_user_currency()
    if current_day < days_in_month:
        insights.insert(0, {
            "type": "info",
            "message": f"AI Forecast: At your current daily pace, projected month-end spend is {currency_symbol}{projected_total:,.2f}."
        })

    # ================= CHART DATA PREPARATION =================
    # 1. Bar Chart Data (Income vs Expense)
    bar_labels = ['Income', 'Expense']
    bar_values = [total_income, total_expense]

    # 2. Pie Chart Data (Category Distribution)
    category_totals = {}
    for e in expenses:
        category_totals[e.category] = category_totals.get(e.category, 0) + e.amount

    pie_labels = list(category_totals.keys()) if category_totals else ['No Expenses']
    pie_values = list(category_totals.values()) if category_totals else [1]
    # ================= GAMIFICATION (STREAKS & BADGES) =================
    date_rows = db.session.query(Expense.expense_date).filter(
        Expense.user_id == user_id,
        Expense.expense_date.isnot(None)
    ).distinct().order_by(Expense.expense_date.desc()).all()
    unique_dates = [d[0].date() if hasattr(d[0], 'date') else d[0] for d in date_rows]
    
    streak = 0
    if unique_dates:
        most_recent = unique_dates[0]
            
        if most_recent == today.date() or most_recent == (today.date() - timedelta(days=1)):
            streak = 1
            current_check = most_recent
            for i in range(1, len(unique_dates)):
                if unique_dates[i] == current_check - timedelta(days=1):
                    streak += 1
                    current_check = unique_dates[i]
                else:
                    break

    badges = []
    
    # 1. Budget Master Badge
    if budget_data:
        overall_b = next((b for b in budget_data if b["category"] == "Overall"), None)
        if overall_b and overall_b["percentage"] < 70 and total_expense > 0:
            badges.append({
                "name": "Budget Master",
                "icon": "fa-crown",
                "color": "#f59e0b",
                "desc": "Kept spending well under limits"
            })
            
    # 2. Savings Star Badge
    if saving_ratio >= 20:
        badges.append({
            "name": "Savings Star",
            "icon": "fa-star",
            "color": "#38bdf8",
            "desc": "Saved over 20% of income"
        })
        
    # 3. Streak Legend Badge
    if streak >= 3:
        badges.append({
            "name": f"{streak}-Day Streak",
            "icon": "fa-fire",
            "color": "#ef4444",
            "desc": "Logged expenses consistently"
        })

    # Recent combined transactions (top 8 for the selected month)
    recent_transactions = []
    for e in expenses:
        recent_transactions.append({
            "id": e.id,
            "kind": "expense",
            "date": e.expense_date,
            "category": e.category,
            "note": e.note or "Expense",
            "amount": e.amount
        })
    for inc in incomes:
        recent_transactions.append({
            "id": inc.id,
            "kind": "income",
            "date": inc.income_date,
            "category": inc.source,
            "note": "Income",
            "amount": inc.amount
        })
    recent_transactions.sort(key=lambda x: (x["date"], x["id"]), reverse=True)
    recent_transactions = recent_transactions[:8]
        
    return render_template(
        'dashboard.html',
        expenses=expenses,
        incomes=incomes,
        recent_transactions=recent_transactions,
        total_income=total_income,
        total_expense=total_expense,
        savings=savings,
        score=score,
        expense_delta_pct=expense_delta_pct,
        income_delta_pct=income_delta_pct,
        budget_data=budget_data,
        selected_month=selected_month,
        readable_month=readable_month,
        insights=insights,
        bar_labels=bar_labels,
        bar_values=bar_values,
        pie_labels=pie_labels,
        pie_values=pie_values,
        forecast_days=forecast_days,
        actual_cumulative=actual_cumulative,
        projected_cumulative=projected_cumulative,
        streak=streak,
        badges=badges
    )

# ================= SMART SMS PARSER =================
def parse_sms(sms_text):
    text = re.sub(r'\s+', ' ', (sms_text or "")).strip()
    if not text:
        return {
            "tx_type": "debit", "amount": 0.0, "merchant": "Unknown",
            "counterparty": "Unknown", "account_ref": "Bank/UPI",
            "category": "Others", "payment_mode": "Unknown"
        }

    text_lower = text.lower()

    # Ignore OTPs and failed/declined transaction alerts that lack an actual debit/credit confirmation
    is_non_settlement = bool(
        re.search(r'\b(otp|one\s*time\s*password|verification\s*code|do\s+not\s+share|declined|failed|unsuccessful)\b', text_lower)
        and not re.search(r'\b(debited|credited|deducted|withdrawn|deposited)\b', text_lower)
    )
    if is_non_settlement:
        return {
            "tx_type": "debit", "amount": 0.0, "merchant": "Unknown",
            "counterparty": "Unknown", "account_ref": "Bank/UPI",
            "category": "Others", "payment_mode": "Unknown"
        }

    # Strip balance / credit-limit clauses before extracting transaction amount
    amt_search_text = re.sub(
        r'(?:avl\.?\s*bal(?:ance)?|available\s+bal(?:ance)?|clear\s+bal(?:ance)?|tot(?:al)?\s*bal(?:ance)?|bal(?:ance)?|limit)\s*(?:is|of|:|=)?\s*(?:Rs\.?|INR|₹|\$|€|£)?\s*[\d,]+(?:\.\d+)?',
        ' ',
        text,
        flags=re.IGNORECASE,
    )

    amount = 0.0
    amount_match = re.search(r'(?:Rs\.?|INR|₹|\$|€|£)\s*([\d,]+(?:\.\d+)?)', amt_search_text, re.IGNORECASE)
    if not amount_match:
        amount_match = re.search(
            r'\b(?:debited|credited|spent|paid|sent|received|withdrawn|deposited|transferred)\s+(?:by|for|of|with)?\s*([\d,]+(?:\.\d+)?)',
            amt_search_text,
            re.IGNORECASE,
        )
    if amount_match:
        try:
            amount = float(amount_match.group(1).replace(',', ''))
        except ValueError:
            amount = 0.0

    debit_match = re.search(r'\b(debited|spent|paid|withdrawn|charged|sent|deducted|dr)\b', text_lower)
    credit_match = re.search(r'\b(credited|received|deposited|refund|refunded|cashback|reversed|cr)\b', text_lower)
    # Handle formats like "Acct XX123 debited for Rs 890; UBER INDIA credited." -> debit
    is_credit = bool(
        credit_match
        and (not debit_match or (';' in text and credit_match.start() < debit_match.start()))
    )
    tx_type = "credit" if is_credit else "debit"

    account_match = re.search(r'((?:A/C|Acct|Ac|Account|Card)\s*(?:no\.?\s*)?[X*\dx]{2,14})', text, re.IGNORECASE)
    account_ref = account_match.group(1).strip() if account_match else "Bank/UPI"

    merchant = "Unknown"
    if tx_type == "credit":
        credit_party = re.search(
            r'(?:from|by)\s+([A-Za-z0-9][A-Za-z0-9\s&._/@-]{1,60}?)(?=\s+(?:on|via|to|into|ref(?:no)?|upi|avl|bal)\b|[;(]|\.(?=\s|$)|$)',
            text,
            re.IGNORECASE,
        )
        if credit_party:
            merchant = credit_party.group(1).strip(' .,-:;')
        elif re.search(r'\bsalary\b', text_lower):
            merchant = "Salary"
        elif re.search(r'\brefund\b', text_lower):
            merchant = "Merchant Refund"
    else:
        icici_party = re.search(r';\s*([A-Za-z0-9][A-Za-z0-9\s&._/@-]{1,60}?)\s+credited\b', text, re.IGNORECASE)
        if icici_party:
            merchant = icici_party.group(1).strip(' .,-:;')
        else:
            merchant_match = re.search(
                r'(?:trf\s+to|paid\s+to|sent\s+to|to|at|towards)\s+(?:VPA\s+|UPI\s+ID\s+)?([A-Za-z0-9][A-Za-z0-9\s&._/@-]{1,60}?)(?=\s+(?:on|via|from|ref(?:no)?|upi|avl|bal|not|if|call)\b|[;(]|\.(?=\s|$)|$)',
                text,
                re.IGNORECASE,
            )
            if merchant_match:
                merchant = merchant_match.group(1).strip(' .,-:;')
                merchant = re.sub(r'^(?:VPA|UPI(?:\s+ID)?)\s+', '', merchant, flags=re.IGNORECASE).strip()

    payment_mode = "Unknown"
    if re.search(r'\b(upi|gpay|phonepe|paytm|bhim|vpa)\b', text_lower):
        payment_mode = "UPI"
    elif re.search(r'\b(card|pos|atm)\b', text_lower):
        payment_mode = "Card"
    elif re.search(r'\b(netbanking|neft|imps|rtgs|ach)\b', text_lower):
        payment_mode = "NetBanking"

    merchant_lower = merchant.lower()
    if tx_type == "credit":
        if "salary" in text_lower or "payroll" in text_lower:
            category = "Salary"
        elif any(k in text_lower for k in ("freelance", "upwork", "fiverr", "client")):
            category = "Freelance"
        elif any(k in text_lower for k in ("refund", "cashback", "reversal")):
            category = "Refund"
        else:
            category = "Other Income"
    else:
        category = "Others"
        if any(m in merchant_lower for m in ['swiggy', 'zomato', 'mcdonalds', 'kfc', 'starbucks', 'dominos', 'pizza', 'cafe', 'restaurant', 'biryani']):
            category = "Food"
        elif any(m in merchant_lower for m in ['uber', 'ola', 'rapido', 'irctc', 'makemytrip', 'redbus', 'metro', 'petrol', 'fuel', 'shell', 'hpcl', 'bpcl']):
            category = "Travel"
        elif any(m in merchant_lower for m in ['amazon', 'flipkart', 'myntra', 'ajio', 'blinkit', 'zepto', 'instamart', 'nykaa']):
            category = "Shopping"
        elif any(m in merchant_lower for m in ['netflix', 'spotify', 'hotstar', 'prime', 'bookmyshow', 'pvr', 'inox']):
            category = "Entertainment"
        elif any(m in merchant_lower for m in ['jio', 'airtel', 'vodafone', 'bescom', 'electricity', 'broadband', 'recharge']):
            category = "Bills"
        elif any(m in merchant_lower for m in ['apollo', 'pharmacy', 'pharmeasy', '1mg', 'hospital', 'clinic']):
            category = "Healthcare"

    return {
        "tx_type": tx_type,
        "amount": amount,
        "merchant": merchant,
        "counterparty": merchant,
        "account_ref": account_ref,
        "category": category,
        "payment_mode": payment_mode
    }

def record_sms_transaction(user, sms_text):
    parsed = parse_sms(sms_text)
    if parsed["amount"] <= 0:
        return False, "Could not detect a valid transaction amount from the SMS.", None

    today_date = datetime.today().date()
    if parsed["tx_type"] == "credit":
        source_label = parsed["counterparty"] if parsed["counterparty"] != "Unknown" else parsed["category"]
        entry = Income(
            source=source_label,
            amount=parsed["amount"],
            income_date=today_date,
            user_id=user.id
        )
    else:
        note = f"SMS Debit ({parsed['account_ref']}) to {parsed['counterparty']} via {parsed['payment_mode']}"
        entry = Expense(
            amount=parsed["amount"],
            category=parsed["category"],
            note=note,
            expense_date=today_date,
            user_id=user.id
        )

    sms_log = SmsEvent(
        raw_text=sms_text[:1000],
        tx_type=parsed["tx_type"],
        amount=parsed["amount"],
        counterparty=parsed["counterparty"],
        account_ref=parsed["account_ref"],
        payment_mode=parsed["payment_mode"],
        category=parsed["category"],
        user_id=user.id
    )
    db.session.add(entry)
    db.session.add(sms_log)
    db.session.commit()
    invalidate_user_cache(user.id)
    return True, parsed, sms_log

# ================= ADD AUTO EXPENSE =================
@app.route('/add_auto_expense', methods=['GET', 'POST'])
@login_required
def add_auto_expense():
    if request.method == 'POST':
        sms_text = request.form.get('sms_text', '').strip()
        if not sms_text:
            flash("Please paste a transaction SMS.", "warning")
            return redirect(url_for('add_auto_expense'))

        user = db.session.get(User, session['user_id'])
        ok, result, _ = record_sms_transaction(user, sms_text)
        if ok:
            log_usage_event('sms_import', user.id)
            _, currency_symbol = get_user_currency()
            direction = "Credited from" if result["tx_type"] == "credit" else "Debited to"
            flash(f"SMS logged ({result['tx_type'].upper()}): {currency_symbol}{result['amount']:,.2f} {direction} {result['counterparty']}", "success")
        else:
            flash("Could not detect an amount from the SMS. Please try again or add manually.", "warning")
            
        return redirect(url_for('index'))
        
    return render_template('add_auto_expense.html')

# ================= ADD EXPENSE (API for Offline Sync) =================
@app.route('/api/add', methods=['POST'])
@login_required
def api_add_expense():
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"success": False, "message": "No data provided"}), 400
        
    try:
        amount = float(data.get('amount', 0))
        category = str(data.get('category', '')).strip()
        if amount <= 0 or not category:
            return jsonify({"success": False, "message": "Valid positive amount and category are required."}), 400
            
        expense = Expense(
            amount=amount,
            category=category,
            note=str(data.get('note', '')).strip(),
            expense_date=parse_date(data.get('date', '')),
            user_id=session['user_id']
        )
        db.session.add(expense)
        db.session.commit()
        invalidate_user_cache(session['user_id'])
        return jsonify({"success": True, "message": "Expense synced successfully!"})
    except (ValueError, TypeError):
        return jsonify({"success": False, "message": "Invalid expense payload."}), 400

# ================= NATURAL-LANGUAGE QUICK ADD (Ctrl+K) =================
def parse_quick_command(raw_text, user_id):
    text = (raw_text or "").strip()
    if not text:
        return None

    amount_match = re.search(r'(?:^|\s)[+\-₹$€£]?\s*([\d,]+(?:\.\d{1,2})?)', text)
    if not amount_match:
        return None

    try:
        amount = float(amount_match.group(1).replace(',', ''))
    except ValueError:
        return None

    if amount <= 0:
        return None

    lower = text.lower()
    entry_date = datetime.today().date()
    if re.search(r'\byesterday\b', lower):
        entry_date = entry_date - timedelta(days=1)

    is_income = bool(text.strip().startswith('+') or re.search(r'\b(income|salary|freelance|bonus|dividend|refund|received)\b', lower))
    kind = 'income' if is_income else 'expense'

    user_cats = Category.query.filter_by(user_id=user_id, type='Income' if is_income else 'Expense').all()
    matched_cat = None
    for cat in user_cats:
        if re.search(rf'\b{re.escape(cat.name.lower())}\b', lower):
            matched_cat = cat.name
            break

    cleaned = text
    cleaned = re.sub(r'[+\-₹$€£]?\s*[\d,]+(?:\.\d{1,2})?', '', cleaned, count=1)
    cleaned = re.sub(r'\b(today|yesterday|income|expense)\b', '', cleaned, flags=re.IGNORECASE)
    note = re.sub(r'\s+', ' ', cleaned).strip(" -–,")

    if not matched_cat:
        if is_income:
            matched_cat = 'Salary' if 'salary' in lower else ('Freelance' if 'freelance' in lower else 'Other Income')
        else:
            inferred = get_category_by_merchant(text)
            if inferred == 'Other':
                sms_cat = parse_sms(text).get('category', 'Other')
                inferred = 'Transport' if sms_cat == 'Travel' else ('Utilities' if sms_cat == 'Bills' else ('Other' if sms_cat == 'Others' else sms_cat))
            matched_cat = inferred

    return {
        "kind": kind,
        "amount": amount,
        "category": matched_cat,
        "note": note or matched_cat,
        "date": entry_date
    }

@app.route('/api/quick_add', methods=['POST'])
@limiter.limit("60 per minute")
@login_required
def api_quick_add():
    data = request.get_json(silent=True) or {}
    parsed = parse_quick_command(data.get('text', ''), session['user_id'])
    if not parsed:
        return jsonify({
            "success": False,
            "message": "Try e.g. '450 Swiggy food today' or '25000 Salary income'."
        }), 400

    if parsed['kind'] == 'income':
        item = Income(
            source=parsed['category'],
            amount=parsed['amount'],
            income_date=parsed['date'],
            user_id=session['user_id']
        )
    else:
        item = Expense(
            amount=parsed['amount'],
            category=parsed['category'],
            note=parsed['note'],
            expense_date=parsed['date'],
            user_id=session['user_id']
        )

    db.session.add(item)
    db.session.commit()
    invalidate_user_cache(session['user_id'])
    _, symbol = get_user_currency()
    return jsonify({
        "success": True,
        "kind": parsed['kind'],
        "amount": parsed['amount'],
        "category": parsed['category'],
        "note": parsed['note'],
        "date": parsed['date'].strftime('%Y-%m-%d'),
        "message": f"Added {parsed['kind']}: {symbol}{parsed['amount']:,.2f} ({parsed['category']})"
    })

# ================= UNIFIED TRANSACTIONS LEDGER =================
@app.route('/transactions')
@login_required
def transactions():
    user_id = session['user_id']
    q = request.args.get('q', '').strip().lower()
    tx_type = request.args.get('type', 'all').lower()
    category_filter = request.args.get('category', '').strip()
    month_param = request.args.get('month', 'all').strip()
    try:
        page = max(1, int(request.args.get('page', 1)))
    except ValueError:
        page = 1

    per_page = 15
    exp_query = Expense.query.filter_by(user_id=user_id)
    inc_query = Income.query.filter_by(user_id=user_id)

    if month_param and month_param != 'all':
        try:
            parts = month_param.split('-')
            if len(parts) == 2:
                y, m = int(parts[0]), int(parts[1])
                if 1900 <= y <= 2100 and 1 <= m <= 12:
                    exp_query = exp_query.filter(
                        db.extract('year', Expense.expense_date) == y,
                        db.extract('month', Expense.expense_date) == m
                    )
                    inc_query = inc_query.filter(
                        db.extract('year', Income.income_date) == y,
                        db.extract('month', Income.income_date) == m
                    )
        except (ValueError, TypeError):
            month_param = 'all'

    items = []
    if tx_type in ('all', 'expense'):
        for e in exp_query.all():
            if category_filter and e.category != category_filter:
                continue
            if q and q not in (e.category or '').lower() and q not in (e.note or '').lower():
                continue
            items.append({
                "id": e.id,
                "kind": "expense",
                "date": e.expense_date,
                "category": e.category,
                "note": e.note or "—",
                "amount": e.amount
            })

    if tx_type in ('all', 'income'):
        for inc in inc_query.all():
            if category_filter and inc.source != category_filter:
                continue
            if q and q not in (inc.source or '').lower() and q not in 'income':
                continue
            items.append({
                "id": inc.id,
                "kind": "income",
                "date": inc.income_date,
                "category": inc.source,
                "note": "Income credit",
                "amount": inc.amount
            })

    items.sort(key=lambda x: (x["date"], x["id"]), reverse=True)

    filtered_income = sum(i["amount"] for i in items if i["kind"] == "income")
    filtered_expense = sum(i["amount"] for i in items if i["kind"] == "expense")
    filtered_net = filtered_income - filtered_expense

    total_count = len(items)
    total_pages = max(1, (total_count + per_page - 1) // per_page)
    page = min(page, total_pages)
    start = (page - 1) * per_page
    paginated_items = items[start:start + per_page]

    all_categories = sorted({
        c.name for c in Category.query.filter_by(user_id=user_id).all()
    })

    context = dict(
        transactions=paginated_items,
        total_count=total_count,
        filtered_income=filtered_income,
        filtered_expense=filtered_expense,
        filtered_net=filtered_net,
        q=request.args.get('q', ''),
        tx_type=tx_type,
        category_filter=category_filter,
        month_param=month_param,
        page=page,
        total_pages=total_pages,
        all_categories=all_categories,
    )

    if request.headers.get('HX-Request') == 'true' and request.headers.get('HX-Boosted') != 'true':
        return render_template('partials/transactions_table.html', **context)

    return render_template('transactions.html', **context)

# ================= ADD EXPENSE =================
@app.route('/add', methods=['GET','POST'])
@login_required
def add_expense():
    if request.method == 'POST':
        amount_raw = request.form.get('amount', '')
        category = request.form.get('category', '')
        note = request.form.get('note', '')
        date_raw = request.form.get('date', '')
        
        if not amount_raw or not category or not date_raw:
            flash("Amount, Category, and Date are required.", "warning")
            return redirect(url_for('add_expense'))
            
        try:
            amount = float(amount_raw)
            if amount <= 0:
                raise ValueError
        except ValueError:
            flash("Please enter a valid positive amount.", "danger")
            return redirect(url_for('add_expense'))

        expense = Expense(
            amount=amount,
            category=category,
            note=note,
            expense_date=parse_date(date_raw),
            user_id=session['user_id']
        )
        db.session.add(expense)
        db.session.commit()
        invalidate_user_cache(session['user_id'])
        flash("Expense added successfully!", "success")
        return redirect(url_for('index'))

    categories = Category.query.filter_by(user_id=session['user_id'], type='Expense').all()
    return render_template('add_expense.html', categories=categories)

# ================= EDIT EXPENSE =================
@app.route('/edit/<int:id>', methods=['GET','POST'])
@login_required
def edit_expense(id):
    expense = Expense.query.filter_by(id=id, user_id=session['user_id']).first_or_404()

    if request.method == 'POST':
        amount_raw = request.form.get('amount', '')
        category = request.form.get('category', '')
        note = request.form.get('note', '')
        date_raw = request.form.get('date', '')
        
        if not amount_raw or not category or not date_raw:
            flash("Amount, Category, and Date are required.", "warning")
            return redirect(url_for('edit_expense', id=id))
            
        try:
            amount = float(amount_raw)
            if amount <= 0:
                raise ValueError
        except ValueError:
            flash("Please enter a valid positive amount.", "danger")
            return redirect(url_for('edit_expense', id=id))
            
        expense.amount = amount
        expense.category = category
        expense.note = note
        expense.expense_date = parse_date(date_raw)
        db.session.commit()
        invalidate_user_cache(session['user_id'])
        flash("Expense updated successfully", "success")
        return redirect(url_for('index'))

    categories = Category.query.filter_by(user_id=session['user_id'], type='Expense').all()
    return render_template('edit_expense.html', expense=expense, categories=categories)

# ================= ADD INCOME =================
@app.route('/add_income', methods=['GET','POST'])
@login_required
def add_income():
    if request.method == 'POST':
        source = request.form.get('source', '')
        amount_raw = request.form.get('amount', '')
        date_raw = request.form.get('date', '')
        
        if not source or not amount_raw or not date_raw:
            flash("Source, Amount, and Date are required.", "warning")
            return redirect(url_for('add_income'))
            
        try:
            amount = float(amount_raw)
            if amount <= 0:
                raise ValueError
        except ValueError:
            flash("Please enter a valid positive amount.", "danger")
            return redirect(url_for('add_income'))
            
        income = Income(
            source=source,
            amount=amount,
            income_date=parse_date(date_raw),
            user_id=session['user_id']
        )
        db.session.add(income)
        db.session.commit()
        invalidate_user_cache(session['user_id'])
        flash("Income added successfully", "success")
        return redirect(url_for('index'))

    categories = Category.query.filter_by(user_id=session['user_id'], type='Income').all()    
    return render_template('add_income.html', categories=categories)

# ================= EDIT & DELETE INCOME =================
@app.route('/edit_income/<int:id>', methods=['GET', 'POST'])
@login_required
def edit_income(id):
    income = Income.query.filter_by(id=id, user_id=session['user_id']).first_or_404()

    if request.method == 'POST':
        source = request.form.get('source', '').strip()
        amount_raw = request.form.get('amount', '')
        date_raw = request.form.get('date', '')

        if not source or not amount_raw or not date_raw:
            flash("Source, Amount, and Date are required.", "warning")
            return redirect(url_for('edit_income', id=id))

        try:
            amount = float(amount_raw)
            if amount <= 0:
                raise ValueError
        except ValueError:
            flash("Please enter a valid positive amount.", "danger")
            return redirect(url_for('edit_income', id=id))

        income.source = source
        income.amount = amount
        income.income_date = parse_date(date_raw)
        db.session.commit()
        invalidate_user_cache(session['user_id'])
        flash("Income updated successfully", "success")
        return redirect(url_for('transactions'))

    categories = Category.query.filter_by(user_id=session['user_id'], type='Income').all()
    return render_template('edit_income.html', income=income, categories=categories)

@app.route('/delete_income/<int:id>', methods=['POST'])
@login_required
def delete_income(id):
    income = Income.query.filter_by(id=id, user_id=session['user_id']).first_or_404()
    db.session.delete(income)
    db.session.commit()
    invalidate_user_cache(session['user_id'])
    flash("Income deleted successfully", "success")
    return redirect(request.referrer or url_for('transactions'))

# ================= SET BUDGET =================
@app.route('/set_budget', methods=['GET','POST'])
@login_required
def set_budget():
    if request.method == 'POST':
        limit_raw = request.form.get('budget', '')
        category = request.form.get('category', 'Overall')
        
        if not limit_raw:
            flash("Budget amount is required.", "warning")
            return redirect(url_for('set_budget'))
            
        try:
            limit = float(limit_raw)
            if limit < 0:
                raise ValueError
        except ValueError:
            flash("Please enter a valid positive budget amount.", "danger")
            return redirect(url_for('set_budget'))

        existing_budget = Budget.query.filter_by(
            user_id=session['user_id'],
            category=category
        ).first()

        if existing_budget:
            existing_budget.monthly_limit = limit
        else:
            new_budget = Budget(
                category=category,
                monthly_limit=limit,
                user_id=session['user_id']
            )
            db.session.add(new_budget)

        db.session.commit()
        flash("Budget saved successfully", "success")
        return redirect(url_for('index'))

    categories = Category.query.filter_by(user_id=session['user_id'], type='Expense').all()
    return render_template('set_budget.html', categories=categories)

# ================= DELETE EXPENSE =================
@app.route('/delete/<int:id>', methods=['POST'])
@login_required
def delete_expense(id):
    expense = Expense.query.filter_by(id=id, user_id=session['user_id']).first_or_404()
    db.session.delete(expense)
    db.session.commit()
    invalidate_user_cache(session['user_id'])
    flash("Expense deleted successfully", "success")
    return redirect(url_for('index'))

# ================= EXPORT TO CSV =================
@app.route('/export/csv')
@login_required
def export_csv():
    user_id = session['user_id']
    year, month, _ = parse_month_param(request.args.get('month'))

    expenses = Expense.query.filter(
        Expense.user_id == user_id,
        db.extract('year', Expense.expense_date) == year,
        db.extract('month', Expense.expense_date) == month
    ).order_by(Expense.expense_date).all()

    incomes = Income.query.filter(
        Income.user_id == user_id,
        db.extract('year', Income.income_date) == year,
        db.extract('month', Income.income_date) == month
    ).all()

    output = io.StringIO()
    writer = csv.writer(output)
    
    # Write Headers
    writer.writerow(['Type', 'Date', 'Category/Source', 'Amount (Rs)', 'Note'])
    
    # Write Incomes
    for i in incomes:
        writer.writerow(['Income', i.income_date.strftime('%Y-%m-%d'), i.source, i.amount, ''])
        
    # Write Expenses
    for e in expenses:
        writer.writerow(['Expense', e.expense_date.strftime('%Y-%m-%d'), e.category, e.amount, e.note])

    response = make_response(output.getvalue())
    response.headers["Content-Disposition"] = f"attachment; filename=ExpenseOrbit_{year}_{month}.csv"
    response.headers["Content-type"] = "text/csv"
    log_usage_event('csv_export', user_id)

    return response

# ================= REPORT PAGE VIEWER =================
@app.route('/report_page')
@login_required
def report_page():
    user_id = session['user_id']
    cache_key = f"report_6m:{user_id}"
    cached_report = None
    try:
        cached_report = cache.get(cache_key)
    except Exception:
        app.logger.warning("Cache read failed for %s", cache_key)

    if cached_report is not None:
        return render_template('report.html', **cached_report)

    # Lifetime totals
    total_lifetime_income = db.session.query(db.func.sum(Income.amount)).filter_by(user_id=user_id).scalar() or 0
    total_lifetime_expense = db.session.query(db.func.sum(Expense.amount)).filter_by(user_id=user_id).scalar() or 0
    total_balance = total_lifetime_income - total_lifetime_expense
    
    # Monthly aggregations for charts (last 6 months)
    from dateutil.relativedelta import relativedelta
    
    months_labels = []
    income_data = []
    expense_data = []
    savings_data = []
    
    today = datetime.today()
    for i in range(5, -1, -1):
        target_date = today - relativedelta(months=i)
        year, month = target_date.year, target_date.month
        month_name = calendar.month_abbr[month]
        months_labels.append(f"{month_name} {year}")
        
        m_inc = db.session.query(db.func.sum(Income.amount)).filter(
            Income.user_id == user_id,
            db.extract('year', Income.income_date) == year,
            db.extract('month', Income.income_date) == month
        ).scalar() or 0
        
        m_exp = db.session.query(db.func.sum(Expense.amount)).filter(
            Expense.user_id == user_id,
            db.extract('year', Expense.expense_date) == year,
            db.extract('month', Expense.expense_date) == month
        ).scalar() or 0
        
        income_data.append(m_inc)
        expense_data.append(m_exp)
        savings_data.append(m_inc - m_exp)

    report_payload = {
        'total_lifetime_income': total_lifetime_income,
        'total_lifetime_expense': total_lifetime_expense,
        'total_balance': total_balance,
        'months_labels': months_labels,
        'income_data': income_data,
        'expense_data': expense_data,
        'savings_data': savings_data,
    }
    try:
        cache.set(cache_key, report_payload, timeout=300)
    except Exception:
        app.logger.warning("Cache write failed for %s", cache_key)

    return render_template('report.html', **report_payload)

# ================= ADVANCED PDF REPORT =================
@app.route('/report')
@login_required
def download_report():
    user_id = session['user_id']

    today = datetime.today()
    year, month, _ = parse_month_param(request.args.get('month'))

    expenses = Expense.query.filter(
        Expense.user_id == user_id,
        db.extract('year', Expense.expense_date) == year,
        db.extract('month', Expense.expense_date) == month
    ).order_by(Expense.expense_date).all()

    incomes = Income.query.filter(
        Income.user_id == user_id,
        db.extract('year', Income.income_date) == year,
        db.extract('month', Income.income_date) == month
    ).all()

    total_expense = sum(e.amount for e in expenses)
    total_income = sum(i.amount for i in incomes)
    savings = total_income - total_expense

    # ================= FINANCIAL HEALTH SCORE =================
    if total_income > 0:
        savings_ratio = (savings / total_income) * 100
        if savings_ratio >= 30:
            score = "Excellent"
        elif savings_ratio >= 15:
            score = "Good"
        elif savings_ratio >= 5:
            score = "Average"
        else:
            score = "Poor"
    else:
        score = "No Income Data"

    # ================= CREATE CHARTS IN MEMORY =================
    pie_buf = io.BytesIO()
    line_buf = io.BytesIO() if expenses else None

    try:
        # 1️⃣ Pie Chart (Category Breakdown)
        category_totals = {}
        for e in expenses:
            category_totals[e.category] = category_totals.get(e.category, 0) + e.amount

        plt.figure(figsize=(4, 4))
        colors_list = ['#8b5cf6', '#ec4899', '#10b981', '#0ea5e9', '#f59e0b']
        if category_totals:
            plt.pie(category_totals.values(), labels=category_totals.keys(), autopct='%1.1f%%', colors=colors_list, wedgeprops={'edgecolor': 'white', 'linewidth': 1.5})
        else:
            plt.pie([1], labels=['No Expenses'], colors=['#f1f5f9'])

        plt.title("Expense Distribution", fontsize=14, color="#1e293b", pad=15)
        plt.savefig(pie_buf, format='png', bbox_inches='tight', transparent=True)
        plt.close()
        pie_buf.seek(0)

        # 2️⃣ Line Chart (Expense Trend)
        if expenses:
            dates = [e.expense_date.strftime('%d %b') for e in expenses]
            amounts = [e.amount for e in expenses]

            plt.figure(figsize=(5.5, 3))
            ax = plt.gca()
            ax.spines['top'].set_visible(False)
            ax.spines['right'].set_visible(False)
            ax.spines['left'].set_color('#cbd5e1')
            ax.spines['bottom'].set_color('#cbd5e1')
            ax.tick_params(colors='#475569')

            plt.plot(dates, amounts, marker='o', linestyle='-', color='#8b5cf6', linewidth=2.5, markersize=6)
            plt.fill_between(dates, amounts, color='#8b5cf6', alpha=0.1)
            plt.grid(color='#f1f5f9', linestyle='--', linewidth=1, axis='y')
            plt.title("Expense Trend", fontsize=14, color="#1e293b", pad=10)
            plt.xticks(rotation=45)
            plt.tight_layout()
            plt.savefig(line_buf, format='png', transparent=True)
            plt.close()
            line_buf.seek(0)
    finally:
        plt.close('all')

    # ================= PREMIUM INVOICE PDF CREATION IN MEMORY =================
    pdf_buf = io.BytesIO()

    user = User.query.get(user_id)
    user_name = user.name if user else "Customer"

    doc = SimpleDocTemplate(pdf_buf, pagesize=pagesizes.A4, rightMargin=25, leftMargin=25, topMargin=20, bottomMargin=20)
    elements = []
    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(name='TitleStyle', parent=styles['Heading1'], textColor=colors.whitesmoke, fontSize=28, spaceAfter=0)
    subtitle_style = ParagraphStyle(name='SubtitleStyle', parent=styles['Normal'], textColor=colors.whitesmoke, fontSize=12)
    heading_style = ParagraphStyle(name='HeadingStyle', parent=styles['Heading2'], textColor=colors.HexColor("#1e293b"), fontSize=14, spaceAfter=6)
    normal_style = ParagraphStyle(name='NormalStyle', parent=styles['Normal'], textColor=colors.HexColor("#334155"), fontSize=10)
    right_align_style = ParagraphStyle(name='RightAlign', parent=normal_style, alignment=2)

    # 1. HEADER BANNER
    header_data = [
        [
            Paragraph("<b>ExpenseOrbit</b>", title_style),
            Paragraph("<b>FINANCIAL REPORT</b>", ParagraphStyle(name='RightTitle', parent=title_style, alignment=2, fontSize=20))
        ],
        [
            Paragraph("Advanced Expense Tracking & Insights", subtitle_style),
            ""
        ]
    ]
    header_table = Table(header_data, colWidths=[4.2*inch, 3*inch])
    header_table.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,-1), colors.HexColor("#4f46e5")),
        ('VALIGN', (0,0), (-1,-1), 'MIDDLE'),
        ('TOPPADDING', (0,0), (-1,-1), 10),
        ('BOTTOMPADDING', (0,0), (-1,-1), 10),
        ('LEFTPADDING', (0,0), (-1,-1), 20),
        ('RIGHTPADDING', (0,0), (-1,-1), 20),
    ]))
    elements.append(header_table)
    elements.append(Spacer(1, 15))

    # 2. ACCOUNT INFO & REPORT DETAILS
    info_data = [
        [
            Paragraph("<b>PREPARED FOR:</b>", normal_style),
            Paragraph(f"<b>REPORT NO:</b> EO-{year}{str(month).zfill(2)}-001", right_align_style)
        ],
        [
            Paragraph(xml_escape(user_name.upper()), ParagraphStyle(name='UserName', parent=normal_style, fontSize=12, textColor=colors.HexColor("#0f172a"))),
            Paragraph(f"<b>DATE GENERATED:</b> {today.strftime('%b %d, %Y')}", right_align_style)
        ],
        [
            Paragraph("ExpenseOrbit User Account", normal_style),
            Paragraph(f"<b>BILLING PERIOD:</b> {month}-{year}", right_align_style)
        ]
    ]
    info_table = Table(info_data, colWidths=[3.6*inch, 3.6*inch])
    info_table.setStyle(TableStyle([
        ('VALIGN', (0,0), (-1,-1), 'TOP'),
        ('BOTTOMPADDING', (0,0), (-1,-1), 2),
    ]))
    elements.append(info_table)
    elements.append(Spacer(1, 10))

    elements.append(Table([['']], colWidths=[7.5*inch], rowHeights=[1], style=[('LINEBELOW', (0,0), (-1,-1), 1, colors.HexColor("#e2e8f0"))]))
    elements.append(Spacer(1, 10))

    # 3. FINANCIAL SUMMARY
    elements.append(Paragraph("<b>ACCOUNT SUMMARY</b>", heading_style))
    elements.append(Spacer(1, 10))

    currency_code, _ = get_user_currency()
    summary_data = [
        ["TOTAL INCOME", "TOTAL EXPENSES", "NET SAVINGS", "HEALTH SCORE"],
        [f"{currency_code} {total_income:,.2f}", f"{currency_code} {total_expense:,.2f}", f"{currency_code} {savings:,.2f}", f"{score}"]
    ]

    summary_table = Table(summary_data, colWidths=[1.8*inch]*4)
    summary_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#f8fafc")),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.HexColor("#64748b")),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 9),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('FONTNAME', (0, 1), (-1, 1), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 1), (-1, 1), 14),
        ('TEXTCOLOR', (0, 1), (0, 1), colors.HexColor("#10b981")),
        ('TEXTCOLOR', (1, 1), (1, 1), colors.HexColor("#ef4444")),
        ('TEXTCOLOR', (2, 1), (2, 1), colors.HexColor("#0f172a")),
        ('TEXTCOLOR', (3, 1), (3, 1), colors.HexColor("#3b82f6")),
        ('TOPPADDING', (0, 0), (-1, -1), 8),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
        ('LINEBELOW', (0,0), (-1,-1), 1, colors.HexColor("#e2e8f0")),
        ('LINEABOVE', (0,0), (-1,-1), 1, colors.HexColor("#e2e8f0")),
        ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor("#f1f5f9"))
    ]))
    elements.append(summary_table)
    elements.append(Spacer(1, 15))

    # 4. DETAILED LEDGER
    elements.append(Paragraph("<b>TRANSACTION DETAILS</b>", heading_style))
    elements.append(Spacer(1, 10))

    ledger_data = [["DATE", "CATEGORY", "DESCRIPTION", "AMOUNT"]]
    for e in expenses:
        ledger_data.append([
            e.expense_date.strftime("%d %b %Y"),
            e.category.upper(),
            e.note if e.note else "-",
            f"{currency_code} {e.amount:,.2f}"
        ])

    if not expenses:
        ledger_data.append(["-", "-", "No transactions found for this period.", "-"])

    ledger_table = Table(ledger_data, colWidths=[1.2*inch, 1.8*inch, 2.7*inch, 1.5*inch])
    ledger_style = [
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#1e293b")),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
        ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
        ('ALIGN', (3, 0), (3, -1), 'RIGHT'),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 10),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 6),
        ('TOPPADDING', (0, 0), (-1, 0), 6),
        ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
        ('FONTSIZE', (0, 1), (-1, -1), 9),
        ('TEXTCOLOR', (0, 1), (-1, -1), colors.HexColor("#334155")),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LINEBELOW', (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
    ]

    for i in range(1, len(ledger_data)):
        if i % 2 == 0:
            ledger_style.append(('BACKGROUND', (0, i), (-1, i), colors.HexColor("#f8fafc")))

    ledger_table.setStyle(TableStyle(ledger_style))
    elements.append(ledger_table)
    elements.append(Spacer(1, 15))

    # 5. CHARTS
    elements.append(Paragraph("<b>FINANCIAL CHARTS</b>", heading_style))
    elements.append(Spacer(1, 10))

    chart_cells = [Image(pie_buf, width=2.6 * inch, height=2.6 * inch)]
    if line_buf is not None:
        chart_cells.append(Image(line_buf, width=3.4 * inch, height=2.1 * inch))

    chart_table = Table([chart_cells])
    chart_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER')
    ]))
    elements.append(chart_table)

    # 6. FOOTER
    elements.append(Spacer(1, 15))
    footer_text = "Thank you for using ExpenseOrbit. This is a computer-generated report and requires no signature."
    elements.append(Paragraph(footer_text, ParagraphStyle(name='Footer', parent=normal_style, alignment=1, textColor=colors.HexColor("#94a3b8"), fontSize=8)))

    doc.build(elements)
    pdf_buf.seek(0)
    log_usage_event('pdf_report', user_id)

    return send_file(
        pdf_buf,
        mimetype='application/pdf',
        as_attachment=True,
        download_name=f"ExpenseOrbit_Report_{year}_{str(month).zfill(2)}.pdf"
    )

# ================= SUBSCRIPTIONS =================
@app.route('/subscriptions')
@login_required
def subscriptions():
    user_id = session['user_id']
    subs = Subscription.query.filter_by(user_id=user_id).all()
    # Calculate total monthly fixed costs
    total_fixed = sum(s.amount for s in subs)
    return render_template('subscriptions.html', subscriptions=subs, total_fixed=total_fixed)

@app.route('/add_subscription', methods=['GET', 'POST'])
@login_required
def add_subscription():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        category = request.form.get('category', '').strip()
        amount_raw = request.form.get('amount', '')
        billing_day_raw = request.form.get('billing_day', '')

        if not name or not category:
            flash("Subscription name and category are required.", "warning")
            return redirect(url_for('add_subscription'))

        try:
            amount = float(amount_raw)
            billing_day = int(billing_day_raw)
            if amount <= 0 or not (1 <= billing_day <= 31):
                raise ValueError
        except (ValueError, TypeError):
            flash("Enter a valid positive amount and a billing day between 1 and 31.", "danger")
            return redirect(url_for('add_subscription'))

        sub = Subscription(
            name=name,
            amount=amount,
            category=category,
            billing_day=billing_day,
            user_id=session['user_id']
        )
        db.session.add(sub)
        db.session.commit()
        flash("Subscription added successfully", "success")
        return redirect(url_for('subscriptions'))
        
    categories = Category.query.filter_by(user_id=session['user_id'], type='Expense').all()
    return render_template('add_subscription.html', categories=categories)

@app.route('/delete_subscription/<int:id>', methods=['POST'])
@login_required
def delete_subscription(id):
    sub = Subscription.query.get_or_404(id)
    if sub.user_id != session['user_id']:
        flash("Unauthorized", "danger")
        return redirect(url_for('subscriptions'))
        
    db.session.delete(sub)
    db.session.commit()
    flash("Subscription cancelled", "success")
    return redirect(url_for('subscriptions'))

# ================= CATEGORIES ROUTES =================
@app.route('/categories')
@login_required
def view_categories():
    user_id = session['user_id']
    user_categories = Category.query.filter_by(user_id=user_id).all()
    return render_template('categories.html', categories=user_categories)

@app.route('/add_category', methods=['POST'])
@login_required
def add_category():
    name = request.form.get('name', '').strip()
    cat_type = request.form.get('type', '').strip()
    icon = request.form.get('icon', 'fa-tag').strip() or 'fa-tag'
    color = request.form.get('color', '#8b5cf6').strip() or '#8b5cf6'

    if not name or cat_type not in ('Expense', 'Income'):
        flash("Valid category name and type are required.", "danger")
        return redirect(url_for('view_categories'))
    
    new_cat = Category(name=name, type=cat_type, icon=icon, color=color, user_id=session['user_id'])
    db.session.add(new_cat)
    db.session.commit()
    flash(f"{name} category added!", "success")
    return redirect(url_for('view_categories'))

@app.route('/delete_category/<int:id>', methods=['POST'])
@login_required
def delete_category(id):
    cat = Category.query.get_or_404(id)
    if cat.user_id != session['user_id']:
        return redirect(url_for('view_categories'))
    
    db.session.delete(cat)
    db.session.commit()
    flash("Category deleted.", "info")
    return redirect(url_for('view_categories'))

# ================= AUTO EXPENSES ROUTES =================

# ================= SAVINGS GOALS =================
@app.route('/goals')
@login_required
def goals():
    user_id = session['user_id']
    user_goals = SavingsGoal.query.filter_by(user_id=user_id).all()
    # Adding a dynamic progress percentage to each goal before sending to template
    for goal in user_goals:
        if goal.target_amount > 0:
            pct = (goal.current_amount / goal.target_amount) * 100
            goal.progress_pct = min(100, round(pct, 1))
        else:
            goal.progress_pct = 0
            
    return render_template('goals.html', goals=user_goals)

@app.route('/add_goal', methods=['POST'])
@login_required
def add_goal():
    name = request.form.get('name', '').strip()
    target_raw = request.form.get('target_amount', '')
    color = request.form.get('color', '#10b981').strip() or '#10b981'
    deadline_str = request.form.get('deadline', '').strip()

    if not name:
        flash("Goal name is required.", "warning")
        return redirect(url_for('goals'))

    try:
        target = float(target_raw)
        if target <= 0:
            raise ValueError
    except (ValueError, TypeError):
        flash("Please enter a valid positive target amount.", "danger")
        return redirect(url_for('goals'))
    
    deadline = parse_date(deadline_str) if deadline_str else None
    
    new_goal = SavingsGoal(name=name, target_amount=target, color=color, deadline=deadline, user_id=session['user_id'])
    db.session.add(new_goal)
    db.session.commit()
    flash(f"Goal '{name}' created successfully!", "success")
    return redirect(url_for('goals'))

@app.route('/fund_goal/<int:id>', methods=['POST'])
@login_required
def fund_goal(id):
    goal = SavingsGoal.query.get_or_404(id)
    if goal.user_id != session['user_id']:
        return redirect(url_for('goals'))
    
    try:
        deposit = float(request.form.get('amount', ''))
        if deposit <= 0:
            raise ValueError
    except (ValueError, TypeError):
        flash("Please enter a valid positive amount to add.", "danger")
        return redirect(url_for('goals'))

    goal.current_amount += deposit
    
    db.session.commit()
    _, symbol = get_user_currency()
    flash(f"Added {symbol}{deposit:,.2f} to {goal.name}!", "success")
    return redirect(url_for('goals'))

@app.route('/delete_goal/<int:id>', methods=['POST'])
@login_required
def delete_goal(id):
    goal = SavingsGoal.query.get_or_404(id)
    if goal.user_id != session['user_id']:
        return redirect(url_for('goals'))
    
    db.session.delete(goal)
    db.session.commit()
    flash("Goal deleted.", "info")
    return redirect(url_for('goals'))

# ================= RECEIPT SCANNING (OCR) =================
def _extract_receipt_date(text):
    """Strictly extract a plausible receipt date without silently defaulting to today."""
    if not text:
        return None
    date_candidates = re.findall(
        r'(\d{4}[./\-]\d{1,2}[./\-]\d{1,2}|\d{1,2}[./\-\s]+[A-Za-z]{3,9}[./\-\s,]+\d{2,4}|\d{1,2}[./\-]\d{1,2}[./\-]\d{2,4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{2,4})',
        text,
    )
    formats = (
        '%Y-%m-%d', '%Y/%m/%d', '%Y.%m.%d',
        '%d-%m-%Y', '%d/%m/%Y', '%d.%m.%Y',
        '%d-%m-%y', '%d/%m/%y', '%d.%m.%y',
        '%m/%d/%Y', '%m-%d-%Y', '%m/%d/%y', '%m-%d-%y',
        '%d %b %Y', '%d-%b-%Y', '%d/%b/%Y', '%d %b %y', '%d-%b-%y',
        '%d %B %Y', '%d-%B-%Y', '%d %B %y', '%d-%B-%y',
        '%b %d, %Y', '%b %d %Y', '%B %d, %Y', '%B %d %Y',
    )
    max_year = datetime.today().year + 1
    for raw in date_candidates:
        cleaned = re.sub(r'\s+', ' ', raw.strip().rstrip(',.'))
        for fmt in formats:
            try:
                dt = datetime.strptime(cleaned, fmt).date()
                if 2015 <= dt.year <= max_year:
                    return dt.strftime('%Y-%m-%d')
            except ValueError:
                continue
    return None

def parse_receipt_text(text):
    """Extract merchant, total amount, date, and category from OCR receipt text."""
    raw_lines = [re.sub(r'\s+', ' ', ln).strip() for ln in (text or '').splitlines() if ln.strip()]
    joined_lower = (text or '').lower()

    def _clean_numeric_line(ln):
        # Remove thousands commas like 1,370.25 and OCR spaces around decimal point like "450 . 00"
        s = re.sub(r'(?<=\d),(?=\d{3}\b)', '', ln)
        s = re.sub(r'(\d)\s*\.\s*(\d{2})\b', r'\1.\2', s)
        return s

    # 1. Amount extraction (scan bottom-up so Grand Total / Net Payable wins over Sub Total / Tax)
    amount = None
    skip_total_re = re.compile(
        r'\b(sub\s*-?\s*total|total\s+items?|total\s+qty|qty|quantity|cgst|sgst|igst|vat|gst|tax|discount|savings?|saved|change|cash\s+tendered|balance|round\s*off)\b',
        re.IGNORECASE,
    )
    strong_total_re = re.compile(
        r'\b(grand\s*total|net\s*total|total\s*payable|amount\s*payable|bill\s*amount|net\s*amount|total\s*amount|total\s*due|you\s*paid|paid\s*amount|total)\b',
        re.IGNORECASE,
    )

    for ln in reversed(raw_lines):
        if skip_total_re.search(ln) and not re.search(r'\b(grand\s*total|net\s*payable|total\s*payable)\b', ln, re.IGNORECASE):
            continue
        if strong_total_re.search(ln):
            cleaned_ln = _clean_numeric_line(ln)
            nums = re.findall(r'(?:Rs\.?|INR|₹|\$|€|£)?\s*(\d+(?:\.\d{1,2})?)', cleaned_ln, re.IGNORECASE)
            candidates = []
            for n in nums:
                try:
                    val = float(n)
                    # Ignore 4-digit year-like integers (e.g. 2025/2026) when lacking decimals
                    if 0 < val < 1000000 and not ('.' not in n and 1900 <= val <= 2100):
                        candidates.append(val)
                except ValueError:
                    continue
            if candidates:
                amount = candidates[-1]
                break

    if amount is None:
        noise_line_re = re.compile(r'\b(gstin|cin|fssai|tel|mob|phone|ph|invoice|inv|bill\s*no|pin|zip|order\s*id)\b', re.IGNORECASE)
        fallback_prices = []
        for ln in raw_lines:
            if noise_line_re.search(ln):
                continue
            cleaned_ln = _clean_numeric_line(ln)
            for p in re.findall(r'\b\d+\.\d{2}\b', cleaned_ln):
                try:
                    val = float(p)
                    if 0 < val < 500000:
                        fallback_prices.append(val)
                except ValueError:
                    continue
        if fallback_prices:
            amount = max(fallback_prices)

    # 2. Strict Date extraction
    date_str = _extract_receipt_date(text)

    # 3. Merchant extraction (skip invoice headers, phone/GST/date boilerplate)
    merchant = "Unknown Vendor"
    header_noise_re = re.compile(
        r'\b(tax\s+invoice|retail\s+invoice|bill\s+of\s+supply|cash\s+memo|receipt|welcome|thank\s*you|gstin|fssai|cin|tel|phone|mob|date|time|bill\s*no|inv(?:oice)?\s*no|cashier|table|qty|item|description|price|amount|www\.|http)\b',
        re.IGNORECASE,
    )
    for ln in raw_lines[:8]:
        if header_noise_re.search(ln):
            continue
        cleaned_m = re.sub(r'[^A-Za-z0-9\s&\'.-]', ' ', ln)
        cleaned_m = re.sub(r'\s+', ' ', cleaned_m).strip(' .,-')
        alpha_count = sum(1 for c in cleaned_m if c.isalpha())
        if alpha_count >= 3 and len(cleaned_m) >= 3:
            merchant = cleaned_m[:60]
            break

    # 4. Category inference from merchant + receipt items
    combined = f"{merchant.lower()} {joined_lower}"
    category = ""
    if any(k in combined for k in ('swiggy', 'zomato', 'mcdonalds', 'kfc', 'starbucks', 'dominos', 'pizza', 'burger', 'coffee', 'latte', 'tea', 'cafe', 'restaurant', 'bakery', 'biryani', 'dosa', 'food')):
        category = "Food"
    elif any(k in combined for k in ('uber', 'ola', 'rapido', 'irctc', 'makemytrip', 'redbus', 'transport', 'taxi', 'railway', 'metro', 'petrol', 'diesel', 'fuel', 'parking', 'shell')):
        category = "Transport"
    elif any(k in combined for k in ('amazon', 'flipkart', 'myntra', 'ajio', 'blinkit', 'zepto', 'instamart', 'dmart', 'reliance', 'store', 'shop', 'freshmart', 'superstore', 'grocery', 'market', 'mart')):
        category = "Shopping"
    elif any(k in combined for k in ('apollo', 'pharmacy', 'medplus', 'pharmeasy', '1mg', 'clinic', 'hospital', 'medical')):
        category = "Healthcare"
    elif any(k in combined for k in ('netflix', 'spotify', 'hotstar', 'prime', 'pvr', 'inox', 'cinema', 'movie', 'bookmyshow')):
        category = "Entertainment"
    elif any(k in combined for k in ('electricity', 'broadband', 'wifi', 'jio', 'airtel', 'vodafone', 'bescom', 'recharge')):
        category = "Utilities"

    return {
        "amount": amount,
        "date": date_str,
        "merchant": merchant,
        "category": category,
        "note": f"Scanned receipt from {merchant}" if merchant != "Unknown Vendor" else "Scanned receipt",
    }

@app.route('/scan_receipt', methods=['POST'])
@limiter.limit("20 per minute")
@login_required
def scan_receipt():
    if 'receipt' not in request.files:
        return jsonify({"error": "No file uploaded"}), 400
        
    file = request.files['receipt']
    if file.filename == '':
        return jsonify({"error": "Empty filename"}), 400
        
    try:
        with PILImage.open(file.stream) as image:
            img = ImageOps.exif_transpose(image)
            if img.mode != 'L':
                img = img.convert('L')
            img.thumbnail((1400, 1400), PILImage.Resampling.LANCZOS)
            img = ImageOps.autocontrast(img, cutoff=1)
            text = pytesseract.image_to_string(img, config='--psm 6')

        parsed = parse_receipt_text(text)
        log_usage_event('receipt_scan', session.get('user_id'))
        return jsonify({
            "success": True,
            **parsed,
        })
        
    except Exception as e:
        error_msg = str(e)
        app.logger.exception("OCR error while scanning receipt")
        detailed_message = "Unable to process receipt image. Please upload a clear JPG or PNG image."
        tesseract_link = "https://github.com/UB-Mannheim/tesseract/wiki"
        is_missing = "tesseract is not installed" in error_msg.lower() or "no such file" in error_msg.lower()

        if is_missing:
            detailed_message = "Tesseract OCR was not found on the server. Please install it to use the AI Receipt Scanner."
        elif "unidentified image" in error_msg.lower():
            detailed_message = "Invalid image format. Please ensure you are uploading a standard image file (JPG, PNG)."

        return jsonify({
            "error": True,
            "message": detailed_message,
            "install_url": tesseract_link if is_missing else None,
            "is_missing": is_missing
        }), 500

# ================= SERVICE WORKER =================
@app.route('/sw.js')
def sw():
    response = make_response(send_from_directory('static', 'sw.js'))
    response.headers['Content-Type'] = 'application/javascript'
    response.headers['Service-Worker-Allowed'] = '/'
    response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    return response

# ================= LIVE SMS DETECTOR =================
def _ensure_sms_token(user):
    if not user.sms_webhook_token:
        user.sms_webhook_token = secrets.token_urlsafe(24)
        db.session.commit()
    return user.sms_webhook_token

@app.route('/sms_detector')
@login_required
def sms_detector():
    user = db.session.get(User, session['user_id'])
    token = _ensure_sms_token(user)
    tx_filter = request.args.get('filter', 'all').lower()

    query = SmsEvent.query.filter_by(user_id=user.id)
    if tx_filter in ('debit', 'credit'):
        query = query.filter_by(tx_type=tx_filter)
    events = query.order_by(SmsEvent.created_at.desc(), SmsEvent.id.desc()).all()

    all_events = SmsEvent.query.filter_by(user_id=user.id).all()
    total_debited = sum(e.amount for e in all_events if e.tx_type == 'debit')
    total_credited = sum(e.amount for e in all_events if e.tx_type == 'credit')

    webhook_url = url_for('api_sms_ingest', _external=True)
    return render_template(
        'sms_detector.html',
        user=user,
        detector_enabled=bool(user.sms_detector_enabled),
        webhook_token=token,
        webhook_url=webhook_url,
        events=events,
        tx_filter=tx_filter,
        total_debited=total_debited,
        total_credited=total_credited,
    )

def _is_installed_mobile_app_request(data=None):
    """Allow enabling/running Live SMS Detector only from installed Android or iOS apps."""
    ua = request.headers.get('User-Agent', '') or ''
    is_mobile_os = bool(re.search(r'Android|iPhone|iPad|iPod|ExpenseOrbitApp', ua, re.IGNORECASE))
    payload = data if isinstance(data, dict) else {}
    is_installed = bool(payload.get('installed_app')) or request.headers.get('X-ExpenseOrbit-Installed') == '1'
    return is_mobile_os and is_installed

@app.route('/api/sms/toggle', methods=['POST'])
@login_required
def api_sms_toggle():
    user = db.session.get(User, session['user_id'])
    data = request.get_json(silent=True) or {}
    if 'enabled' in data:
        target_state = bool(data['enabled'])
    else:
        target_state = not bool(user.sms_detector_enabled)

    if target_state and not _is_installed_mobile_app_request(data):
        return jsonify({
            "success": False,
            "requires_app": True,
            "enabled": bool(user.sms_detector_enabled),
            "message": "Install the ExpenseOrbit app on Android or iOS to use this feature."
        }), 403

    user.sms_detector_enabled = target_state
    if user.sms_detector_enabled and not user.sms_webhook_token:
        user.sms_webhook_token = secrets.token_urlsafe(24)

    db.session.commit()
    return jsonify({
        "success": True,
        "enabled": bool(user.sms_detector_enabled),
        "token": user.sms_webhook_token,
        "message": "Live SMS Detector is now ON." if user.sms_detector_enabled else "Live SMS Detector has been stopped."
    })

@app.route('/api/sms/regenerate_token', methods=['POST'])
@login_required
def api_sms_regenerate_token():
    user = db.session.get(User, session['user_id'])
    user.sms_webhook_token = secrets.token_urlsafe(24)
    db.session.commit()
    flash("SMS Webhook token regenerated. Update your phone forwarder with the new token.", "info")
    return redirect(request.referrer or url_for('sms_detector'))

@app.route('/api/sms/simulate', methods=['POST'])
@login_required
def api_sms_simulate():
    user = db.session.get(User, session['user_id'])
    data = request.get_json(silent=True) or {}

    if not _is_installed_mobile_app_request(data):
        return jsonify({
            "success": False,
            "requires_app": True,
            "message": "Install the ExpenseOrbit app on Android or iOS to use this feature."
        }), 403

    if not user.sms_detector_enabled:
        return jsonify({
            "success": False,
            "status": "stopped",
            "message": "SMS Detector is turned OFF. Turn it ON in Settings to process live SMS."
        }), 403
    sms_text = str(data.get('sms_text', '')).strip()
    if not sms_text:
        return jsonify({"success": False, "message": "SMS text is required."}), 400

    ok, result, event = record_sms_transaction(user, sms_text)
    if not ok:
        return jsonify({"success": False, "message": result}), 400

    _, symbol = get_user_currency()
    return jsonify({
        "success": True,
        "tx_type": result["tx_type"],
        "amount": result["amount"],
        "counterparty": result["counterparty"],
        "account_ref": result["account_ref"],
        "category": result["category"],
        "payment_mode": result["payment_mode"],
        "message": f"Detected {result['tx_type'].upper()}: {symbol}{result['amount']:,.2f} ({result['counterparty']})"
    })

@app.route('/api/sms/ingest', methods=['POST'])
@limiter.limit("60 per minute")
@csrf.exempt
def api_sms_ingest():
    data = request.get_json(silent=True) or {}
    token = (
        request.headers.get('X-SMS-Token')
        or data.get('token')
        or request.form.get('token')
        or request.args.get('token')
        or ''
    ).strip()
    if not token:
        return jsonify({"success": False, "message": "Missing X-SMS-Token."}), 401

    user = User.query.filter_by(sms_webhook_token=token).first()
    if not user:
        return jsonify({"success": False, "message": "Invalid SMS webhook token."}), 401

    if not user.sms_detector_enabled:
        return jsonify({
            "success": False,
            "status": "stopped",
            "message": "SMS Detector is turned OFF in Settings."
        }), 403

    sms_text = str(
        data.get('sms_text')
        or data.get('message')
        or data.get('text')
        or data.get('body')
        or request.form.get('sms_text')
        or request.form.get('message')
        or request.form.get('text')
        or request.form.get('body')
        or (request.get_data(as_text=True) if not data and not request.form else '')
        or ''
    ).strip()

    if not sms_text:
        return jsonify({"success": False, "message": "No SMS text provided."}), 400

    ok, result, _ = record_sms_transaction(user, sms_text)
    if not ok:
        return jsonify({"success": False, "message": result}), 400

    return jsonify({
        "success": True,
        "status": "logged",
        "tx_type": result["tx_type"],
        "amount": result["amount"],
        "counterparty": result["counterparty"],
        "account_ref": result["account_ref"],
        "category": result["category"],
        "payment_mode": result["payment_mode"]
    }), 200

# ================= SETTINGS =================
@app.route('/settings', methods=['GET', 'POST'])
@login_required
def settings():
    user = User.query.get(session['user_id'])
    token = _ensure_sms_token(user)
    webhook_url = url_for('api_sms_ingest', _external=True)
    
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip().lower()
        currency = request.form.get('currency', 'INR').strip().upper()
        password_raw = request.form.get('password', '')
        
        if not name or not email:
            flash("Name and email are required.", "warning")
            return redirect(url_for('settings'))

        if currency not in CURRENCY_MAP:
            currency = 'INR'

        existing_user = User.query.filter(User.email == email, User.id != user.id).first()
        if existing_user:
            flash("That email address is already registered to another account.", "danger")
            return redirect(url_for('settings'))
            
        user.name = name
        user.email = email
        user.currency = currency
        
        if password_raw:
            if len(password_raw) < 6:
                flash("Password must be at least 6 characters long.", "warning")
                return redirect(url_for('settings'))
            user.password = generate_password_hash(password_raw)
            
        db.session.commit()
        session['user_name'] = user.name
        session['user_currency'] = user.currency
        flash("Profile updated successfully!", "success")
        return redirect(url_for('settings'))
        
    return render_template('settings.html', user=user, webhook_token=token, webhook_url=webhook_url)

# ================= HELP & FEEDBACK =================
def _send_support_email(payload):
    """Send support ticket & rating notification via Resend HTTPS API or SMTP."""
    recipient = os.environ.get("SUPPORT_EMAIL", "luckyyyroyyy@gmail.com").strip() or "luckyyyroyyy@gmail.com"
    stars = "★" * payload["rating"] + "☆" * (5 - payload["rating"])
    email_subject = f"[ExpenseOrbit Support] {payload['rating']}/5 ({stars}) — {payload['category']}: {payload['subject']}"
    email_body = (
        f"New Help & Feedback submission on ExpenseOrbit\n"
        f"{'=' * 50}\n"
        f"Ticket ID : #{payload['ticket_id']}\n"
        f"From      : {payload['user_name']} <{payload['user_email']}>\n"
        f"Rating    : {payload['rating']}/5 ({stars})\n"
        f"Category  : {payload['category']}\n"
        f"Subject   : {payload['subject']}\n"
        f"Submitted : {payload['created_at']} UTC\n"
        f"{'=' * 50}\n\n"
        f"{payload['message']}\n"
    )

    resend_key = os.environ.get("RESEND_API_KEY", "").strip()
    if resend_key:
        from_addr = os.environ.get("RESEND_FROM", "ExpenseOrbit Support <onboarding@resend.dev>").strip()
        try:
            res = requests.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {resend_key}", "Content-Type": "application/json"},
                json={
                    "from": from_addr,
                    "to": [recipient],
                    "reply_to": payload["user_email"],
                    "subject": email_subject,
                    "text": email_body,
                },
                timeout=10,
            )
            if not res.ok:
                app.logger.warning("Resend email failed (%s): %s", res.status_code, res.text)
            return res.ok
        except Exception:
            app.logger.exception("Resend support email error")

    smtp_user = os.environ.get("SMTP_USER", "").strip()
    smtp_pass = os.environ.get("SMTP_PASS", "").strip()
    if smtp_user and smtp_pass:
        smtp_host = os.environ.get("SMTP_HOST", "smtp.gmail.com").strip() or "smtp.gmail.com"
        try:
            smtp_port = int(os.environ.get("SMTP_PORT", "587"))
        except ValueError:
            smtp_port = 587

        msg = EmailMessage()
        msg["Subject"] = email_subject
        msg["From"] = smtp_user
        msg["To"] = recipient
        if payload["user_email"]:
            msg["Reply-To"] = payload["user_email"]
        msg.set_content(email_body)

        try:
            if smtp_port == 465:
                with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=10) as server:
                    server.login(smtp_user, smtp_pass)
                    server.send_message(msg)
            else:
                with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
                    server.ehlo()
                    server.starttls()
                    server.ehlo()
                    server.login(smtp_user, smtp_pass)
                    server.send_message(msg)
            return True
        except Exception:
            app.logger.exception("SMTP support email error")
            return False

    # Option C (Default zero-config): FormSubmit AJAX endpoint (https://formsubmit.co)
    if os.environ.get("FORMSUBMIT_ENABLED", "true").lower() != "false":
        target = os.environ.get("FORMSUBMIT_TARGET", recipient).strip() or recipient
        site_origin = (payload.get("site_origin") or "https://expenseorbit.onrender.com").rstrip("/")
        if not site_origin.startswith("https://"):
            site_origin = "https://expenseorbit.onrender.com"
        try:
            fs_res = requests.post(
                f"https://formsubmit.co/ajax/{target}",
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "Origin": site_origin,
                    "Referer": f"{site_origin}/help",
                    "User-Agent": "Mozilla/5.0 (ExpenseOrbit Support Forwarder)",
                },
                json={
                    "name": payload["user_name"],
                    "email": payload["user_email"] or recipient,
                    "rating": f"{payload['rating']}/5 ({stars})",
                    "category": payload["category"],
                    "subject": payload["subject"],
                    "ticket_id": f"#{payload['ticket_id']}",
                    "message": payload["message"],
                    "_subject": email_subject,
                    "_replyto": payload["user_email"] or recipient,
                    "_template": "table",
                    "_captcha": "false",
                },
                timeout=10,
            )
            if not fs_res.ok:
                app.logger.warning("FormSubmit failed (%s): %s", fs_res.status_code, fs_res.text)
            return fs_res.ok
        except Exception:
            app.logger.exception("FormSubmit support email error")
            return False

    app.logger.info("Support ticket #%s saved for %s", payload["ticket_id"], recipient)
    return False

@app.route('/help', methods=['GET', 'POST'])
@limiter.limit("20 per minute", methods=["POST"])
@login_required
def help_center():
    user_id = session['user_id']
    support_email = os.environ.get("SUPPORT_EMAIL", "luckyyyroyyy@gmail.com").strip() or "luckyyyroyyy@gmail.com"
    formsubmit_target = os.environ.get("FORMSUBMIT_TARGET", support_email).strip() or support_email
    server_mail_configured = bool(
        os.environ.get("RESEND_API_KEY", "").strip()
        or (os.environ.get("SMTP_USER", "").strip() and os.environ.get("SMTP_PASS", "").strip())
    )

    if request.method == 'POST':
        data = request.get_json(silent=True) if request.is_json else None
        src = data if isinstance(data, dict) else request.form
        category = str(src.get('category', 'Bug / Issue')).strip()[:60] or 'Bug / Issue'
        subject = str(src.get('subject', '')).strip()[:150]
        message = str(src.get('message', '')).strip()[:3000]
        try:
            rating = int(src.get('rating', 5))
        except (ValueError, TypeError):
            rating = 5
        rating = max(1, min(5, rating))

        if not subject or not message:
            if request.is_json:
                return jsonify({"success": False, "message": "Please provide both a subject and details so we can help."}), 400
            flash("Please provide both a subject and details so we can help.", "warning")
            return redirect(url_for('help_center'))

        ticket = SupportTicket(
            category=category,
            subject=subject,
            message=message,
            rating=rating,
            status='Submitted',
            user_id=user_id,
        )
        db.session.add(ticket)
        db.session.commit()

        user = db.session.get(User, user_id)
        mail_payload = {
            "ticket_id": ticket.id,
            "user_name": (user.name if user else session.get('user_name', 'User')) or 'User',
            "user_email": (user.email if user else '') or '',
            "rating": rating,
            "category": category,
            "subject": subject,
            "message": message,
            "created_at": ticket.created_at.strftime('%Y-%m-%d %H:%M'),
            "site_origin": request.url_root.rstrip('/'),
        }
        if server_mail_configured:
            threading.Thread(target=_send_support_email, args=(mail_payload,), daemon=True).start()

        if request.is_json:
            return jsonify({
                "success": True,
                "ticket_id": ticket.id,
                "server_mailed": server_mail_configured,
                "message": f"Thanks! Your {rating}-star feedback and support message were saved."
            })

        flash(f"Thanks! Your {rating}-star feedback and support message were sent.", "success")
        return redirect(url_for('help_center'))

    if request.args.get('sent') == '1':
        flash("Thanks! Your feedback and rating were sent to support.", "success")

    user = db.session.get(User, user_id)
    tickets = SupportTicket.query.filter_by(user_id=user_id).order_by(
        SupportTicket.created_at.desc(), SupportTicket.id.desc()
    ).all()
    return render_template(
        'help.html',
        tickets=tickets,
        formsubmit_target=formsubmit_target,
        server_mail_configured=server_mail_configured,
        user_name=(user.name if user else session.get('user_name', 'User')) or 'User',
        user_email=(user.email if user else '') or '',
    )

@app.route('/api/app/state', methods=['POST'])
@limiter.limit("30 per minute")
@login_required
def api_app_state():
    """Quietly record PWA install & standalone launch state for installed-client metrics."""
    data = request.get_json(silent=True) or {}
    raw_key = str(data.get('device_key', '')).strip()
    clean_key = re.sub(r'[^A-Za-z0-9_-]', '', raw_key)[:64]
    if len(clean_key) < 8:
        return jsonify({"ok": False}), 400

    platform = str(data.get('platform', 'other')).strip().lower()
    if platform not in {'android', 'ios', 'desktop', 'other'}:
        platform = 'other'

    event = str(data.get('event', 'standalone')).strip().lower()
    if event not in {'install', 'standalone'}:
        event = 'standalone'

    now_utc = datetime.utcnow()
    user_id = session.get('user_id')
    try:
        device = PwaDevice.query.filter_by(device_key=clean_key).first()
        if device:
            device.last_seen_at = now_utc
            device.platform = platform
            if user_id:
                device.user_id = user_id
            if event == 'install':
                device.install_type = 'appinstalled'
            else:
                device.launch_count = (device.launch_count or 0) + 1
        else:
            device = PwaDevice(
                device_key=clean_key,
                platform=platform,
                install_type='appinstalled' if event == 'install' else 'standalone',
                user_id=user_id,
                installed_at=now_utc,
                last_seen_at=now_utc,
                launch_count=1,
            )
            db.session.add(device)
        db.session.commit()
    except Exception:
        db.session.rollback()
        return jsonify({"ok": False}), 500

    return jsonify({"ok": True})

@app.route('/admin')
@owner_required
def admin_console():
    now_utc = datetime.utcnow()
    t_24h = now_utc - timedelta(hours=24)
    t_7d = now_utc - timedelta(days=7)
    t_30d = now_utc - timedelta(days=30)

    total_users = User.query.count()
    users_24h = User.query.filter(User.created_at >= t_24h).count()
    users_7d = User.query.filter(User.created_at >= t_7d).count()
    dau = User.query.filter(User.last_seen_at >= t_24h).count()
    wau = User.query.filter(User.last_seen_at >= t_7d).count()
    mau = User.query.filter(User.last_seen_at >= t_30d).count()
    google_users = User.query.filter_by(oauth_provider='google').count()
    email_users = max(0, total_users - google_users)
    sms_enabled_users = User.query.filter_by(sms_detector_enabled=True).count()

    total_installs = PwaDevice.query.count()
    installs_7d = PwaDevice.query.filter(PwaDevice.installed_at >= t_7d).count()
    total_launches = int(db.session.query(db.func.coalesce(db.func.sum(PwaDevice.launch_count), 0)).scalar() or 0)

    platform_rows = db.session.query(PwaDevice.platform, db.func.count(PwaDevice.id)).group_by(PwaDevice.platform).all()
    platform_counts = {'android': 0, 'ios': 0, 'desktop': 0, 'other': 0}
    for plat, cnt in platform_rows:
        key = plat if plat in platform_counts else 'other'
        platform_counts[key] += int(cnt or 0)

    usage_rows = db.session.query(UsageEvent.event_type, db.func.count(UsageEvent.id)).group_by(UsageEvent.event_type).all()
    usage_counts = {ev: int(cnt or 0) for ev, cnt in usage_rows}

    total_expenses = Expense.query.count()
    total_incomes = Income.query.count()
    total_budgets = Budget.query.count()
    total_subscriptions = Subscription.query.count()
    total_goals = SavingsGoal.query.count()
    total_sms_events = SmsEvent.query.count()
    total_tickets = SupportTicket.query.count()
    avg_rating = db.session.query(db.func.avg(SupportTicket.rating)).scalar()
    avg_rating_str = f"{float(avg_rating):.2f}" if avg_rating is not None else "—"

    # 14-day daily trend (signups & PWA installs)
    days_window = 14
    start_date = (now_utc - timedelta(days=days_window - 1)).date()
    start_dt = datetime.combine(start_date, datetime.min.time())
    day_keys = [(start_date + timedelta(days=i)) for i in range(days_window)]
    signups_by_day = {d: 0 for d in day_keys}
    installs_by_day = {d: 0 for d in day_keys}

    for (dt_val,) in db.session.query(User.created_at).filter(User.created_at >= start_dt).all():
        if dt_val:
            d = dt_val.date()
            if d in signups_by_day:
                signups_by_day[d] += 1

    for (dt_val,) in db.session.query(PwaDevice.installed_at).filter(PwaDevice.installed_at >= start_dt).all():
        if dt_val:
            d = dt_val.date()
            if d in installs_by_day:
                installs_by_day[d] += 1

    trend_labels = [d.strftime('%b %d') for d in day_keys]
    trend_signups = [signups_by_day[d] for d in day_keys]
    trend_installs = [installs_by_day[d] for d in day_keys]

    recent_users = User.query.order_by(
        db.func.coalesce(User.last_seen_at, User.created_at).desc(),
        User.id.desc()
    ).limit(25).all()
    user_ids = [u.id for u in recent_users]
    exp_count_map = {}
    if user_ids:
        for uid, cnt in db.session.query(Expense.user_id, db.func.count(Expense.id)).filter(
            Expense.user_id.in_(user_ids)
        ).group_by(Expense.user_id).all():
            exp_count_map[uid] = int(cnt or 0)

    recent_devices = PwaDevice.query.order_by(PwaDevice.last_seen_at.desc(), PwaDevice.id.desc()).limit(20).all()
    recent_tickets = SupportTicket.query.order_by(SupportTicket.created_at.desc(), SupportTicket.id.desc()).limit(20).all()

    lookup_ids = {d.user_id for d in recent_devices if d.user_id} | {t.user_id for t in recent_tickets if t.user_id}
    user_map = {}
    if lookup_ids:
        for u in User.query.filter(User.id.in_(lookup_ids)).all():
            user_map[u.id] = u

    return render_template(
        'admin.html',
        now_utc=now_utc,
        metrics={
            'total_users': total_users,
            'users_24h': users_24h,
            'users_7d': users_7d,
            'dau': dau,
            'wau': wau,
            'mau': mau,
            'google_users': google_users,
            'email_users': email_users,
            'sms_enabled_users': sms_enabled_users,
            'total_installs': total_installs,
            'installs_7d': installs_7d,
            'total_launches': total_launches,
            'platform_counts': platform_counts,
            'total_expenses': total_expenses,
            'total_incomes': total_incomes,
            'total_budgets': total_budgets,
            'total_subscriptions': total_subscriptions,
            'total_goals': total_goals,
            'total_sms_events': total_sms_events,
            'receipt_scans': usage_counts.get('receipt_scan', 0),
            'sms_imports': usage_counts.get('sms_import', 0),
            'csv_exports': usage_counts.get('csv_export', 0),
            'pdf_reports': usage_counts.get('pdf_report', 0),
            'total_tickets': total_tickets,
            'avg_rating_str': avg_rating_str,
        },
        trend_labels=trend_labels,
        trend_signups=trend_signups,
        trend_installs=trend_installs,
        recent_users=recent_users,
        exp_count_map=exp_count_map,
        recent_devices=recent_devices,
        recent_tickets=recent_tickets,
        user_map=user_map,
    )

# ================= HEALTH CHECK & ERROR HANDLERS =================
@app.route('/health')
def health():
    cache_backend = "memory"
    if REDIS_URL:
        try:
            redis_lib.from_url(REDIS_URL, socket_connect_timeout=2).ping()
            cache_backend = "redis"
        except Exception:
            app.logger.warning("Redis ping failed in /health")
            cache_backend = "degraded"

    try:
        db.session.execute(db.text('SELECT 1'))
        return jsonify({"status": "ok", "database": "ok", "cache": cache_backend}), 200
    except Exception:
        app.logger.exception("Health check failed")
        return jsonify({"status": "error", "database": "error", "cache": cache_backend}), 500

@app.errorhandler(CSRFError)
def handle_csrf_error(e):
    if request.path.startswith('/api/') or request.path == '/scan_receipt' or request.is_json:
        return jsonify({"success": False, "error": True, "message": "CSRF validation failed. Please refresh the page."}), 400
    flash("Your session form expired. Please try again.", "warning")
    return redirect(request.referrer or url_for('index'))

@app.errorhandler(413)
def handle_file_too_large(e):
    if request.path.startswith('/api/') or request.path == '/scan_receipt':
        return jsonify({"error": True, "message": "Uploaded file exceeds the 5 MB limit."}), 413
    flash("Uploaded file is too large (max 5 MB).", "danger")
    return redirect(request.referrer or url_for('index'))

@app.errorhandler(429)
def handle_rate_limit(e):
    if request.path.startswith('/api/') or request.path == '/scan_receipt' or request.is_json:
        return jsonify({
            "success": False,
            "error": True,
            "message": "Rate limit exceeded. Please slow down and try again shortly."
        }), 429
    flash("Too many requests. Please wait a moment and try again.", "warning")
    if request.path == '/register':
        return make_response(render_template('register.html'), 429)
    if request.path == '/login':
        return make_response(render_template('login.html'), 429)
    return make_response("Too many requests. Please slow down and try again shortly.", 429)

# ================= RUN =================
if __name__ == '__main__':
    debug_mode = os.environ.get("FLASK_DEBUG", "false").lower() == "true"
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=debug_mode)