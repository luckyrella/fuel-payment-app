# ⛽ Fuel Payment System

A full-stack digital fuel payment solution for petrol pumps, built with Flask and real-time WebSocket communication. It connects **fuel station operators** with **vehicle owners** through a seamless digital payment flow.

## 🚀 Features

### Provider App (Fuel Station Side)
- **Admin Dashboard** — Manage operators, pumps, fuel prices & inventory
- **Operator Login** — Pump operators accept/reject fuel requests in real-time
- **Live Fuel Pricing** — Admin can update petrol/diesel prices from the dashboard
- **Fuel Inventory Tracking** — Monitor stock levels with low-stock alerts
- **Fuel Order Management** — Place and track fuel supply orders
- **CSV Export** — Download transaction reports
- **Real-time Notifications** — WebSocket-powered live updates

### Vehicle App (Customer Side)
- **Vehicle Registration** — Register with Indian RTO vehicle number (e.g., KA-01-AB-1234)
- **Digital Wallet** — Recharge wallet and pay for fuel digitally
- **Fuel Request** — Select pump, fuel type, and quantity → send request to operator
- **QR Code Receipts** — Get digital receipts with QR codes
- **Transaction History** — View past fuel purchases and recharges
- **PIN-based Security** — Secure transactions with a 4-digit PIN

### Security
- CSRF protection (Flask-WTF)
- Security headers (Flask-Talisman)
- Password hashing (Werkzeug)
- Rate limiting on login attempts
- Session management with HTTP-only cookies

## 🛠️ Tech Stack

| Layer | Technology |
|-------|-----------|
| Backend | Python, Flask, Flask-SocketIO |
| Database | SQLite |
| Frontend | HTML, CSS, JavaScript |
| Real-time | WebSockets (Socket.IO) |
| Security | Flask-WTF, Flask-Talisman, Werkzeug |
| Other | QR Code generation, Chart.js |

## 📁 Project Structure

```
fuel-payment-system/
├── provider_app.py        # Fuel station backend (port 5001)
├── vehicle_app.py         # Vehicle owner backend (port 5000)
├── config.py              # Database setup, fuel prices, configuration
├── utils.py               # Helper functions (QR, sanitization, etc.)
├── requirements.txt       # Python dependencies
├── .gitignore
├── static/
│   ├── style.css          # Shared styles
│   ├── script.js          # Client-side JavaScript
│   ├── chart.min.js       # Chart.js for analytics
│   └── socket.io.min.js   # Socket.IO client
└── templates/
    ├── provider/          # Fuel station UI templates
    │   ├── admin.html
    │   ├── admin_login.html
    │   ├── operator_login.html
    │   ├── station.html
    │   ├── layout.html
    │   └── ...
    └── vehicle/           # Vehicle owner UI templates
        ├── dashboard.html
        ├── login.html
        ├── register.html
        ├── recharge.html
        ├── history.html
        ├── receipt.html
        ├── layout.html
        └── ...
```

## ⚡ Quick Start

### 1. Clone the repo
```bash
git clone https://github.com/luckyrella/fuel-payment-app.git
cd fuel-payment-app
```

### 2. Create virtual environment
```bash
python -m venv venv
venv\Scripts\activate        # Windows
# source venv/bin/activate   # macOS/Linux
```

### 3. Install dependencies
```bash
pip install -r requirements.txt
```

### 4. Set up environment variables
Create a `.env` file in the project root:
```env
VEHICLE_SECRET_KEY=your_vehicle_secret_key
PROVIDER_SECRET_KEY=your_provider_secret_key
NOTIFY_SECRET=your_shared_notify_secret
FLASK_ENV=development
```

### 5. Run both apps

**Terminal 1 — Vehicle App (port 5000):**
```bash
python vehicle_app.py
```

**Terminal 2 — Provider App (port 5001):**
```bash
python provider_app.py
```

### 6. Open in browser
- 🚗 Vehicle App: [http://localhost:5000](http://localhost:5000)
- ⛽ Provider App: [http://localhost:5001](http://localhost:5001)

## 📸 How It Works

1. **Vehicle owner registers** with their vehicle number and creates a wallet
2. **Owner recharges wallet** with digital balance
3. **Owner sends a fuel request** → selects pump, fuel type, and amount
4. **Operator receives the request** in real-time via WebSocket
5. **Operator approves** → fuel is dispensed, wallet is debited
6. **Owner gets a QR receipt** with transaction details

## 📄 License

This project is open source and available under the [MIT License](LICENSE).

## 🤝 Contributing

Pull requests are welcome! For major changes, please open an issue first to discuss what you'd like to change.

---

**Built with ❤️ by [luckyrella](https://github.com/luckyrella)**
