# 🪐 ExpenseOrbit

> A modern, AI-powered Personal Finance Management System built with Flask, Python, SQLite, and Chart.js — featuring receipt scanning, predictive analytics, gamification, full offline sync capabilities, and a premium glassmorphism UI.

**BCA Final Year Project** | Built by **Lucky Roy**

---

## ✨ Key Features

### 💰 Core Financial Tracking
- **Income & Expense Management** — Log, edit, and delete daily transactions with custom categories.
- **Category-Specific Budgets** — Set multiple customized spending limits (e.g., Food, Travel) with real-time dynamic progress bars.
- **Recurring Subscriptions** — Automatically track and auto-log fixed monthly costs (Netflix, Rent, etc.) on their billing days.
- **Financial Health Score** — Dynamic score out of 100 based on your savings-to-income ratio.

### 🤖 AI & Smart Features
- **AI Receipt Scanner (OCR)** — Upload a photo of any receipt and the system automatically extracts the amount, date, and merchant name using Tesseract OCR.
- **Predictive Cash Flow Forecasting** — A mathematical model analyzes your daily spending patterns and projects your total expenditure by month-end.
- **Month-over-Month Comparisons** — Smart engine automatically calculates percentage changes in your spending compared to the previous calendar month.
- **Smart Insights Engine** — Automated financial advice based on savings ratios, budget utilization, and spending patterns.

### 🏆 Gamification & Retention
- **Dynamic Streaks** — The system analyzes your expense dates to calculate your consecutive daily logging streak (e.g., "🔥 3 Day Streak").
- **Unlockable Badges** — Users can unlock achievements such as "Budget Master" (spending <70%), "Savings Star" (saving >20%), and "Streak Legend".

### 📊 Data Visualization & Export
- **Income vs Expense Bar Chart** — Side-by-side comparison powered by Chart.js.
- **Expense Distribution Doughnut Chart** — Category-wise breakdown with dynamic golden-angle colors.
- **Export to CSV** — Download raw financial data spreadsheets instantly.
- **PDF Report Generation** — One-click downloadable corporate invoice-style monthly reports using ReportLab.

### 📱 Advanced Progressive Web App (PWA)
- **Full Offline Sync** — Client-side `IndexedDB` acts as a secure waiting room for expenses when the device loses internet connection.
- **Background Synchronization** — Automatically detects when network is restored and seamlessly POSTs offline expenses to the backend.
- **Aggressive Service Worker Caching** — Enables instantaneous page loads and UI availability without an internet connection.

### 🎯 Savings Goals & Profiles
- **Funding Pots** — Create custom savings goals with target amounts, deadlines, and inline "Add Funds" functionality.
- **Account Settings** — Dedicated interface for securely updating user names, emails, and passwords via `werkzeug` hashing.

---

## 🎨 Design System: "Midnight Aurora"

| Element | Specification |
|---|---|
| **Font** | Plus Jakarta Sans (Google Fonts) |
| **Background** | True black `#05050A` with subtle aurora mesh gradient |
| **Cards** | Frosted glass with `backdrop-filter: blur(24px)` |
| **Buttons** | Pill-shaped (`border-radius: 50px`) with gradient fills |
| **Animations** | `fadeInUp`, aurora drift, smooth hover elevations |

---

## 🛠️ Tech Stack

| Layer | Technology |
|---|---|
| **Backend** | Python 3, Flask |
| **Database** | SQLite, Flask-SQLAlchemy |
| **Frontend** | HTML5, CSS3, Jinja2, JavaScript |
| **Offline Mode** | Service Workers, IndexedDB (`window.navigator.onLine`) |
| **Charts** | Chart.js |
| **AI/OCR** | Tesseract, pytesseract, Pillow |
| **PDF** | ReportLab, Matplotlib |

---

## 📂 Project Structure

```text
ExpenseOrbit/
│
├── app.py                      # Main Flask application (routes, models, caching, OAuth, APIs)
├── requirements.txt            # Python dependencies
├── Dockerfile                  # Production Gunicorn container build
├── .env.example                # Environment variables template
├── .dockerignore               # Docker build exclusions
├── .gitignore                  # Git exclusions
├── README.md                   # Project documentation
│
├── static/                     # Frontend & PWA assets
│   ├── logo.png                # Brand mark
│   ├── favicon.png             # App icon & PWA shortcut icon
│   ├── style.css               # Design system & responsive styles
│   ├── offline.js              # IndexedDB and background sync logic
│   ├── manifest.json           # PWA manifest
│   └── sw.js                   # Service Worker (offline caching)
│
├── templates/                  # Jinja2 HTML templates
│   ├── base.html               # Global layout, navigation, Quick-Add modal
│   ├── landing.html            # Public overview page
│   ├── login.html / register.html
│   ├── dashboard.html          # Main dashboard, charts, streaks & insights
│   ├── transactions.html       # Unified ledger (+ partials/transactions_table.html)
│   ├── report.html             # Analytics, PDF & CSV export
│   └── ...                     # Expense, income, budgets, goals, SMS & settings views
│
└── tests/                      # Automated test scripts
    └── test_parser.py          # SMS parser unit tests
```

---

## ⚙️ Installation & Setup

### Prerequisites
- Python 3.8+
- pip (Python package manager)
- Tesseract OCR (for receipt scanning feature)

### Step 1 — Clone the repository

```bash
git clone https://github.com/luckyyyroyyy/ExpenseOrbit.git
cd Expense-orbit
```

### Step 2 — Install Python dependencies

```bash
pip install -r requirements.txt
```

### Step 3 — Install Tesseract OCR (optional)

Download and install from: [Tesseract Windows Installer](https://github.com/UB-Mannheim/tesseract/wiki)

### Step 4 — Run the application

```bash
python app.py
```

Open your browser and navigate to: **http://127.0.0.1:5000**

---

## 🎯 Academic Purpose

This project is developed as a **BCA Final Year Project** to demonstrate proficiency in:

- Full-Stack Web Development with Flask & Python
- Relational Database Modeling (SQLAlchemy ORM)
- Progressive Web App Architecture & Offline Synchronization (IndexedDB)
- User Authentication, Gamification, and Retention Engineering
- JavaScript-driven Data Visualization (Chart.js)
- Artificial Intelligence Integration (OCR, Predictive Analytics)

---

## 👨‍💻 Authors

**Lucky Roy**
BCA Final Year Students
