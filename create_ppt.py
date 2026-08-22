"""
Fuel Payment System - College Format PPT Generator
Generates a PowerPoint presentation matching the Sphoorthy Engineering College template.
"""

from pptx import Presentation
from pptx.util import Inches, Pt, Emu
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.enum.shapes import MSO_SHAPE

# ══════════════════════════════════════════════════════
#  COLOR PALETTE — College Template
# ══════════════════════════════════════════════════════
WHITE         = RGBColor(0xFF, 0xFF, 0xFF)
BLACK         = RGBColor(0x00, 0x00, 0x00)
DARK_CHARCOAL = RGBColor(0x40, 0x40, 0x40)   # Slide titles
DARK_GRAY     = RGBColor(0x50, 0x50, 0x50)   # Body text
MED_GRAY      = RGBColor(0x77, 0x77, 0x77)   # Lighter body
LINE_GRAY     = RGBColor(0xBB, 0xBB, 0xBB)   # Separator lines
NAVY_BLUE     = RGBColor(0x00, 0x2B, 0x5C)   # College header
TITLE_BLUE    = RGBColor(0x00, 0x00, 0xCC)   # Project title
RED_TEXT       = RGBColor(0xCC, 0x00, 0x00)   # "Mini Project" text
DARK_BLUE     = RGBColor(0x00, 0x33, 0x99)   # Supervisor text
ORANGE_BAR    = RGBColor(0xCC, 0x66, 0x00)   # Bottom bar
BLUE_LINE     = RGBColor(0x00, 0x55, 0xAA)   # Thin blue line
BULLET_GRAY   = RGBColor(0x66, 0x66, 0x66)   # Bullet text

# Slide dimensions — standard 4:3
SLIDE_W = Inches(10)
SLIDE_H = Inches(7.5)

# Bottom bar constants
BAR_HEIGHT     = Inches(0.45)
BAR_TOP        = SLIDE_H - BAR_HEIGHT
BLUE_LINE_TOP  = BAR_TOP - Pt(3)


# ══════════════════════════════════════════════════════
#  HELPER FUNCTIONS
# ══════════════════════════════════════════════════════

def add_bottom_bar(slide, page_num):
    """Add the blue line + orange bar + page number at the bottom."""
    # Thin blue line
    line = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE,
                                  Inches(0), BLUE_LINE_TOP, SLIDE_W, Pt(3))
    line.fill.solid()
    line.fill.fore_color.rgb = BLUE_LINE
    line.line.fill.background()

    # Orange bar
    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE,
                                  Inches(0), BAR_TOP, SLIDE_W, BAR_HEIGHT)
    bar.fill.solid()
    bar.fill.fore_color.rgb = ORANGE_BAR
    bar.line.fill.background()

    # Page number (right side)
    txBox = slide.shapes.add_textbox(SLIDE_W - Inches(0.8), BAR_TOP, Inches(0.6), BAR_HEIGHT)
    tf = txBox.text_frame
    tf.word_wrap = False
    p = tf.paragraphs[0]
    p.text = str(page_num)
    p.font.size = Pt(12)
    p.font.color.rgb = WHITE
    p.font.bold = True
    p.alignment = PP_ALIGN.CENTER
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE


def add_separator_line(slide, left, top, width):
    """Add a thin gray horizontal separator line."""
    line = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE,
                                  left, top, width, Pt(1.5))
    line.fill.solid()
    line.fill.fore_color.rgb = LINE_GRAY
    line.line.fill.background()


def add_text(slide, left, top, width, height, text, font_size=18,
             color=DARK_GRAY, bold=False, alignment=PP_ALIGN.LEFT,
             font_name="Calibri", italic=False):
    """Add a text box with styled text."""
    txBox = slide.shapes.add_textbox(left, top, width, height)
    tf = txBox.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = text
    p.font.size = Pt(font_size)
    p.font.color.rgb = color
    p.font.bold = bold
    p.font.name = font_name
    p.font.italic = italic
    p.alignment = alignment
    return txBox


def add_multiline_text(slide, left, top, width, height, lines,
                        font_size=16, color=DARK_GRAY, bold=False,
                        alignment=PP_ALIGN.LEFT, font_name="Calibri",
                        line_spacing=Pt(24)):
    """Add multi-line text box with consistent formatting."""
    txBox = slide.shapes.add_textbox(left, top, width, height)
    tf = txBox.text_frame
    tf.word_wrap = True
    for i, line_text in enumerate(lines):
        if i == 0:
            p = tf.paragraphs[0]
        else:
            p = tf.add_paragraph()
        p.text = line_text
        p.font.size = Pt(font_size)
        p.font.color.rgb = color
        p.font.bold = bold
        p.font.name = font_name
        p.alignment = alignment
        p.space_after = Pt(4)
    return txBox


def add_bullet_list(slide, left, top, width, height, items,
                     font_size=18, color=BULLET_GRAY, font_name="Calibri"):
    """Add bulleted list with square gray bullets."""
    txBox = slide.shapes.add_textbox(left, top, width, height)
    tf = txBox.text_frame
    tf.word_wrap = True
    for i, item in enumerate(items):
        if i == 0:
            p = tf.paragraphs[0]
        else:
            p = tf.add_paragraph()
        p.text = f"▪  {item}"
        p.font.size = Pt(font_size)
        p.font.color.rgb = color
        p.font.name = font_name
        p.space_after = Pt(8)
        p.level = 0
    return txBox


def add_slide_title(slide, title_text, page_num):
    """Add standard content slide title with separator line and bottom bar."""
    add_text(slide, Inches(0.6), Inches(0.3), Inches(8), Inches(0.8),
             title_text, font_size=36, color=DARK_CHARCOAL, bold=True)
    add_separator_line(slide, Inches(0.6), Inches(1.05), Inches(8.5))
    add_bottom_bar(slide, page_num)


def add_sub_bullet_list(slide, left, top, width, height, items,
                         font_size=16, color=DARK_GRAY, font_name="Calibri",
                         bullet_char="•"):
    """Add bulleted list with custom bullet character."""
    txBox = slide.shapes.add_textbox(left, top, width, height)
    tf = txBox.text_frame
    tf.word_wrap = True
    for i, item in enumerate(items):
        if i == 0:
            p = tf.paragraphs[0]
        else:
            p = tf.add_paragraph()
        p.text = f"  {bullet_char}  {item}"
        p.font.size = Pt(font_size)
        p.font.color.rgb = color
        p.font.name = font_name
        p.space_after = Pt(6)
    return txBox


# ══════════════════════════════════════════════════════
#  BUILD PRESENTATION
# ══════════════════════════════════════════════════════

prs = Presentation()
prs.slide_width  = SLIDE_W
prs.slide_height = SLIDE_H

page = 0  # page counter


# ──────────────────────────────────────────────
# SLIDE 1 — Title Slide
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])  # Blank

# College name header (text-only since logo image isn't available)
add_text(slide, Inches(0.5), Inches(0.3), Inches(9), Inches(0.6),
         "SPHOORTHY ENGINEERING COLLEGE", font_size=28,
         color=NAVY_BLUE, bold=True, alignment=PP_ALIGN.CENTER,
         font_name="Arial Black")
add_text(slide, Inches(0.5), Inches(0.8), Inches(9), Inches(0.35),
         "(UGC AUTONOMOUS)", font_size=14,
         color=NAVY_BLUE, bold=True, alignment=PP_ALIGN.CENTER)

# Department
add_text(slide, Inches(0.5), Inches(1.4), Inches(9), Inches(0.5),
         "Department of Computer Science and Engineering", font_size=20,
         color=BLACK, bold=True, alignment=PP_ALIGN.CENTER)

# Separator line
add_separator_line(slide, Inches(1.5), Inches(1.95), Inches(7))

# Industrial Oriented Mini Project
add_text(slide, Inches(0.5), Inches(2.1), Inches(9), Inches(0.4),
         "Industrial Oriented Mini Project", font_size=18,
         color=RED_TEXT, bold=False, alignment=PP_ALIGN.CENTER, italic=True)
add_text(slide, Inches(0.5), Inches(2.45), Inches(9), Inches(0.35),
         "presentation of", font_size=16,
         color=RED_TEXT, bold=False, alignment=PP_ALIGN.CENTER, italic=True)

# Project Title
add_text(slide, Inches(0.5), Inches(2.85), Inches(9), Inches(0.7),
         "FUEL PAYMENT SYSTEM: REAL TIME", font_size=28,
         color=TITLE_BLUE, bold=True, alignment=PP_ALIGN.CENTER)
add_text(slide, Inches(0.5), Inches(3.35), Inches(9), Inches(0.5),
         "TRANSACTION DIGITAL SYSTEM", font_size=28,
         color=TITLE_BLUE, bold=True, alignment=PP_ALIGN.CENTER)

# Separator line
add_separator_line(slide, Inches(2), Inches(3.9), Inches(6))

# Supervisor info
add_multiline_text(slide, Inches(0.5), Inches(4.0), Inches(9), Inches(0.9), [
    "Under the Supervision of",
    "Mrs. P. Jhansi Rani",
    "Asst. Prof., Department of CSE"
], font_size=14, color=DARK_BLUE, bold=True, alignment=PP_ALIGN.CENTER)

# Presented By
add_text(slide, Inches(0.5), Inches(5.1), Inches(9), Inches(0.35),
         "Presented By:", font_size=14,
         color=BLACK, bold=True, alignment=PP_ALIGN.CENTER)

add_multiline_text(slide, Inches(0.5), Inches(5.45), Inches(9), Inches(1.5), [
    "R. Jaya Vinutha Kumar (23N81A05A9)",
    "C. Rithvik (23N81A05B2)",
    "Umar Khan (23N81A05E7)",
    "Waquas Uddin (23N81A05C7)",
    "S. Balnath (23N81A05B3)",
], font_size=13, color=DARK_GRAY, bold=True, alignment=PP_ALIGN.CENTER)

add_bottom_bar(slide, page)


# ──────────────────────────────────────────────
# SLIDE 2 — Abstract
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "ABSTRACT", page)

add_text(slide, Inches(0.8), Inches(1.3), Inches(8.5), Inches(5.0),
         "The Smart Fuel Payment and Station Management System is a web-based platform "
         "designed to digitize and streamline the fuel purchasing process at petrol stations. "
         "Traditional fuel stations rely heavily on cash transactions, manual record-keeping, "
         "and lack real-time inventory visibility, leading to inefficiencies and delays.\n\n"
         "This project introduces a cashless, wallet-based payment system where vehicle owners "
         "can register, recharge their digital wallets, and request fuel at any available pump. "
         "Station operators receive real-time notifications via WebSocket technology and can accept "
         "or reject fuel requests from a live dashboard. An admin panel provides comprehensive "
         "analytics including revenue tracking, daily fuel volume reports, and station-level insights.\n\n"
         "Built using Python Flask with SQLite database and Flask-SocketIO for real-time "
         "communication, the system supports multi-operator concurrent sessions, automatic "
         "request expiry, digital receipt generation, and role-based access control. "
         "The platform demonstrates a scalable, secure, and efficient solution for modern "
         "fuel station management.",
         font_size=16, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 3 — Overview
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Overview", page)

add_bullet_list(slide, Inches(1.0), Inches(1.4), Inches(8), Inches(5.0), [
    "Introduction  ( 2 Slides )",
    "Problem Definition ( 1 Slide )",
    "Literature Survey ( 2 Slides )",
    "System Design ( Based on the Project 3 to 4 Slides )",
    "Methodology ( 2 Slides )",
    "Requirement Specifications ( 3 Slides )",
    "Implementation ( 4 to 5 Slides )",
    "Testing ( 3 Slides  - Output Screen Shots, graphs, etc.)",
    "Conclusion and Future Enhancements ( 2 Slides )",
], font_size=20, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 4 — Introduction (1 of 2)
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Introduction", page)

add_text(slide, Inches(0.8), Inches(1.3), Inches(8.5), Inches(5.0),
         "Fuel stations are a critical component of everyday transportation infrastructure. "
         "Despite technological advances in various sectors, most fuel stations in India continue "
         "to rely on manual processes for payment collection, inventory management, and record-keeping.\n\n"
         "The Smart Fuel Payment and Station Management System addresses these challenges by "
         "providing a fully digital platform that connects vehicle owners with fuel station operators "
         "through a unified web application.\n\n"
         "The system leverages modern web technologies including Python Flask for backend processing, "
         "SQLite for data storage, and WebSocket communication for real-time interaction between "
         "users and operators. This enables a seamless, cashless fueling experience while giving "
         "station administrators full visibility into operations.",
         font_size=16, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 5 — Introduction (2 of 2)
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Introduction (Contd.)", page)

add_text(slide, Inches(0.8), Inches(1.2), Inches(8.5), Inches(0.5),
         "Key Stakeholders:", font_size=20, color=DARK_CHARCOAL, bold=True)

add_bullet_list(slide, Inches(1.0), Inches(1.7), Inches(8), Inches(1.5), [
    "Vehicle Owners – Register vehicles, manage wallets, request fuel",
    "Station Operators – Accept/reject fuel requests, manage pumps",
    "Station Administrator – Monitor revenue, inventory, analytics",
], font_size=16, color=DARK_GRAY)

add_text(slide, Inches(0.8), Inches(3.3), Inches(8.5), Inches(0.5),
         "Core Technologies:", font_size=20, color=DARK_CHARCOAL, bold=True)

add_bullet_list(slide, Inches(1.0), Inches(3.8), Inches(8), Inches(2.5), [
    "Backend:  Python Flask (Vehicle App – Port 5000, Provider App – Port 5001)",
    "Database:  SQLite with SQLAlchemy ORM",
    "Real-Time Communication:  Flask-SocketIO (WebSocket)",
    "Frontend:  HTML5, CSS3, JavaScript",
    "Security:  Session-based authentication with role-based access control",
], font_size=16, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 6 — Problem Definition
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Problem Definition", page)

add_text(slide, Inches(0.8), Inches(1.2), Inches(8.5), Inches(0.5),
         "Existing Problems:", font_size=20, color=DARK_CHARCOAL, bold=True)

add_bullet_list(slide, Inches(1.0), Inches(1.7), Inches(8), Inches(2.0), [
    "Traditional fuel stations rely on cash-only transactions causing delays",
    "Long queues and manual payment processing reduce customer satisfaction",
    "No real-time inventory tracking for station owners",
    "Lack of digital receipts and transaction history for customers",
    "Operators cannot manage multiple pumps efficiently",
    "No centralized dashboard for revenue analytics and reporting",
], font_size=16, color=DARK_GRAY)

add_text(slide, Inches(0.8), Inches(4.1), Inches(8.5), Inches(0.5),
         "Proposed Solution:", font_size=20, color=DARK_CHARCOAL, bold=True)

add_text(slide, Inches(0.8), Inches(4.6), Inches(8.5), Inches(2.0),
         "A web-based cashless fuel payment platform with digital wallet management, "
         "real-time operator notifications, multi-pump session handling, and an "
         "admin analytics dashboard for comprehensive station management.",
         font_size=16, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 7 — Literature Survey (1 of 2)
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Literature Survey", page)

add_text(slide, Inches(0.8), Inches(1.3), Inches(8.5), Inches(5.5),
         "1.  Digital Payment Systems in Fuel Retail (2022)\n"
         "     Sharma et al. explored the adoption of UPI and mobile wallets for fuel\n"
         "     transactions. Their study highlighted the need for integrated station\n"
         "     management alongside payment functionality.\n\n"
         "2.  IoT-Based Smart Fuel Station Management (2023)\n"
         "     Kumar and Singh proposed an IoT-integrated fuel dispensing system using\n"
         "     sensor-based quantity measurement. However, their solution lacked a\n"
         "     real-time operator communication layer.\n\n"
         "3.  WebSocket-Based Real-Time Notification Systems (2021)\n"
         "     Patel et al. demonstrated the effectiveness of WebSocket protocols for\n"
         "     instant bi-directional communication in web applications, compared to\n"
         "     traditional HTTP polling approaches.",
         font_size=15, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 8 — Literature Survey (2 of 2)
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Literature Survey (Contd.)", page)

add_text(slide, Inches(0.8), Inches(1.3), Inches(8.5), Inches(3.5),
         "4.  Flask-Based Microservices for Transaction Processing (2022)\n"
         "     Reddy et al. designed a Flask-based microservice architecture for\n"
         "     handling financial transactions with session security and concurrency\n"
         "     control, demonstrating Flask's capability for production payment systems.\n\n"
         "5.  Role-Based Access Control in Web Applications (2023)\n"
         "     Gupta and Mehra analyzed RBAC implementations in Python web frameworks,\n"
         "     emphasizing the importance of session isolation and token-based\n"
         "     authentication for multi-role platforms.",
         font_size=15, color=DARK_GRAY)

add_text(slide, Inches(0.8), Inches(4.4), Inches(8.5), Inches(0.5),
         "Research Gap:", font_size=20, color=DARK_CHARCOAL, bold=True)

add_text(slide, Inches(0.8), Inches(4.9), Inches(8.5), Inches(1.5),
         "Existing systems focus on either payment processing or station management "
         "in isolation. No comprehensive solution integrates real-time WebSocket "
         "communication, multi-operator session management, wallet-based payments, "
         "and admin analytics into a single unified platform.",
         font_size=16, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 9 — System Design (1 of 4) - Architecture
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "System Design – Architecture", page)

add_text(slide, Inches(0.8), Inches(1.3), Inches(8.5), Inches(0.5),
         "The system follows a dual-application architecture:", font_size=16, color=DARK_GRAY)

# Architecture boxes using shapes
modules = [
    ("Vehicle App\n(Flask – Port 5000)", Inches(0.6), TITLE_BLUE),
    ("Provider App\n(Flask – Port 5001)", Inches(3.7), ORANGE_BAR),
    ("SQLite Database\n(database.db)", Inches(6.8), RGBColor(0x00, 0x80, 0x00)),
]
for label, left, border_color in modules:
    shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE,
                                    left, Inches(2.2), Inches(2.6), Inches(1.4))
    shape.fill.solid()
    shape.fill.fore_color.rgb = WHITE
    shape.line.color.rgb = border_color
    shape.line.width = Pt(2.5)
    add_text(slide, left + Inches(0.15), Inches(2.4), Inches(2.3), Inches(1.0),
             label, font_size=15, color=DARK_CHARCOAL, bold=True,
             alignment=PP_ALIGN.CENTER)

# Arrows
add_text(slide, Inches(3.2), Inches(2.6), Inches(0.6), Inches(0.5),
         "→", font_size=28, color=DARK_GRAY, bold=True, alignment=PP_ALIGN.CENTER)
add_text(slide, Inches(6.3), Inches(2.6), Inches(0.6), Inches(0.5),
         "→", font_size=28, color=DARK_GRAY, bold=True, alignment=PP_ALIGN.CENTER)

# Technology Stack
add_text(slide, Inches(0.8), Inches(4.0), Inches(8.5), Inches(0.5),
         "Technology Stack:", font_size=18, color=DARK_CHARCOAL, bold=True)

add_bullet_list(slide, Inches(1.0), Inches(4.5), Inches(8), Inches(2.5), [
    "Backend:  Python Flask",
    "Database:  SQLite + SQLAlchemy ORM",
    "Real-Time:  Flask-SocketIO (WebSocket)",
    "Frontend:  HTML5 / CSS3 / JavaScript",
], font_size=16, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 10 — System Design (2 of 4) - Database
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "System Design – Database Schema", page)

add_text(slide, Inches(0.8), Inches(1.2), Inches(8.5), Inches(0.5),
         "Vehicle Table:", font_size=18, color=DARK_CHARCOAL, bold=True)

add_sub_bullet_list(slide, Inches(1.0), Inches(1.7), Inches(4), Inches(1.8), [
    "vehicle_id  (PK)  VARCHAR(15)",
    "owner_name  VARCHAR(100)",
    "password_hash  VARCHAR(256)",
    "wallet_balance  DECIMAL(10,2)",
    "registration_date  TIMESTAMP",
], font_size=13, color=DARK_GRAY, font_name="Consolas")

add_text(slide, Inches(5.2), Inches(1.2), Inches(4.5), Inches(0.5),
         "Fuel Request Table:", font_size=18, color=DARK_CHARCOAL, bold=True)

add_sub_bullet_list(slide, Inches(5.4), Inches(1.7), Inches(4.3), Inches(2.5), [
    "request_id  (PK)  INTEGER AUTO",
    "vehicle_id  (FK)  VARCHAR(15)",
    "pump_number  INTEGER",
    "fuel_type  VARCHAR(20)",
    "volume_liters  DECIMAL(5,2)",
    "total_cost  DECIMAL(8,2)",
    "status  VARCHAR(15)",
    "transaction_pin  VARCHAR(4)",
], font_size=13, color=DARK_GRAY, font_name="Consolas")

add_text(slide, Inches(0.8), Inches(3.9), Inches(8.5), Inches(0.5),
         "Station Inventory Table:", font_size=18, color=DARK_CHARCOAL, bold=True)

add_sub_bullet_list(slide, Inches(1.0), Inches(4.4), Inches(8), Inches(1.5), [
    "fuel_type  (PK)  VARCHAR(20)",
    "current_volume  DECIMAL(10,2)",
    "price_per_liter  DECIMAL(5,2)",
    "last_restock_date  TIMESTAMP",
], font_size=13, color=DARK_GRAY, font_name="Consolas")


# ──────────────────────────────────────────────
# SLIDE 11 — System Design (3 of 4) - Data Flow
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "System Design – Data Flow", page)

add_text(slide, Inches(0.8), Inches(1.3), Inches(8.5), Inches(0.5),
         "Fuel Request Lifecycle:", font_size=18, color=DARK_CHARCOAL, bold=True)

steps = [
    "1.  Vehicle owner logs in and selects pump, fuel type, and quantity",
    "2.  System validates wallet balance and transaction PIN",
    "3.  Fuel request is created with status = 'pending'",
    "4.  WebSocket broadcasts request to station operator panel in real-time",
    "5.  Operator reviews and accepts or rejects the request",
    "6.  On acceptance: wallet is deducted, inventory is updated, receipt is generated",
    "7.  On rejection: vehicle owner is notified, no charges applied",
    "8.  Stale requests auto-expire after 15-minute timeout",
]

add_sub_bullet_list(slide, Inches(0.8), Inches(1.8), Inches(8.5), Inches(4.5),
                     steps, font_size=16, color=DARK_GRAY, bullet_char="→")


# ──────────────────────────────────────────────
# SLIDE 12 — System Design (4 of 4) - Modules
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "System Design – Module Breakdown", page)

add_text(slide, Inches(0.8), Inches(1.2), Inches(4), Inches(0.5),
         "Vehicle App Modules:", font_size=18, color=DARK_CHARCOAL, bold=True)

add_sub_bullet_list(slide, Inches(1.0), Inches(1.7), Inches(4), Inches(2.0), [
    "User Registration & Login",
    "Digital Wallet Management",
    "Fuel Request Submission",
    "Transaction History & Receipts",
    "Request Cancellation",
], font_size=15, color=DARK_GRAY)

add_text(slide, Inches(5.2), Inches(1.2), Inches(4.5), Inches(0.5),
         "Provider App Modules:", font_size=18, color=DARK_CHARCOAL, bold=True)

add_sub_bullet_list(slide, Inches(5.4), Inches(1.7), Inches(4.3), Inches(2.0), [
    "Operator Login & Session Mgmt",
    "Live Request Panel (WebSocket)",
    "Accept / Reject Fuel Requests",
    "Inventory Management & Restock",
    "Admin Analytics Dashboard",
], font_size=15, color=DARK_GRAY)

add_text(slide, Inches(0.8), Inches(4.0), Inches(8.5), Inches(0.5),
         "Shared Utilities:", font_size=18, color=DARK_CHARCOAL, bold=True)

add_sub_bullet_list(slide, Inches(1.0), Inches(4.5), Inches(8.5), Inches(1.5), [
    "config.py – Database configuration, session setup, constants",
    "utils.py – Price calculation, validation helpers, formatting",
    "database.db – Centralized SQLite database shared by both apps",
], font_size=15, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 13 — Methodology (1 of 2)
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Methodology", page)

add_text(slide, Inches(0.8), Inches(1.3), Inches(8.5), Inches(1.0),
         "The project follows the Agile Software Development Methodology with an iterative "
         "approach to building and testing individual modules before integration.",
         font_size=16, color=DARK_GRAY)

add_text(slide, Inches(0.8), Inches(2.1), Inches(8.5), Inches(0.5),
         "Development Phases:", font_size=18, color=DARK_CHARCOAL, bold=True)

add_sub_bullet_list(slide, Inches(1.0), Inches(2.6), Inches(8.5), Inches(4.0), [
    "Phase 1 – Requirement Analysis & Database Design",
    "Phase 2 – Vehicle App Development (Registration, Wallet, Fuel Request)",
    "Phase 3 – Provider App Development (Operator Panel, Admin Dashboard)",
    "Phase 4 – WebSocket Integration for Real-Time Communication",
    "Phase 5 – Testing (Unit, Integration, System, Concurrency)",
    "Phase 6 – Bug Fixing, Optimization & Deployment",
], font_size=16, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 14 — Methodology (2 of 2)
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Methodology (Contd.)", page)

add_text(slide, Inches(0.8), Inches(1.2), Inches(8.5), Inches(0.5),
         "Tools & Environment:", font_size=18, color=DARK_CHARCOAL, bold=True)

add_sub_bullet_list(slide, Inches(1.0), Inches(1.7), Inches(8.5), Inches(2.0), [
    "Programming Language:  Python 3.x",
    "Web Framework:  Flask (Lightweight microframework)",
    "IDE:  Visual Studio Code",
    "Version Control:  Git",
    "Database Tool:  DB Browser for SQLite",
    "Testing:  PyTest, Selenium, Manual Testing",
], font_size=16, color=DARK_GRAY)

add_text(slide, Inches(0.8), Inches(3.8), Inches(8.5), Inches(0.5),
         "Key Libraries:", font_size=18, color=DARK_CHARCOAL, bold=True)

add_sub_bullet_list(slide, Inches(1.0), Inches(4.3), Inches(8.5), Inches(2.0), [
    "Flask-SocketIO – WebSocket support for real-time updates",
    "SQLAlchemy – ORM for database operations",
    "Werkzeug – Password hashing and security utilities",
    "Jinja2 – Template engine for dynamic HTML rendering",
], font_size=16, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 15 — Requirement Specifications (1 of 3)
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Requirement Specifications – Functional", page)

add_bullet_list(slide, Inches(1.0), Inches(1.3), Inches(8), Inches(5.5), [
    "Vehicle owners can register with valid number plate format",
    "Secure login with hashed password authentication",
    "Digital wallet with recharge and ₹50,000 maximum limit",
    "Fuel request with pump selection, fuel type, volume, and PIN",
    "Real-time operator notification via WebSocket on new request",
    "Operator can accept or reject pending fuel requests",
    "Auto-expiry of stale requests after 15-minute timeout",
    "Digital receipt generation for completed transactions",
    "Admin dashboard with revenue and inventory analytics",
    "Multi-operator concurrent session management",
], font_size=16, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 16 — Requirement Specifications (2 of 3)
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Requirement Specifications – Non-Functional", page)

add_bullet_list(slide, Inches(1.0), Inches(1.3), Inches(8), Inches(5.5), [
    "Response time for fuel request submission < 2 seconds",
    "WebSocket notifications delivered within 500ms",
    "System supports at least 10 concurrent operator sessions",
    "Password storage using bcrypt/werkzeug hashing (no plaintext)",
    "Session timeout after 30 minutes of inactivity",
    "Role-based access control: Admin, Operator, Vehicle Owner",
    "Browser compatibility: Chrome, Firefox, Edge",
    "Data integrity maintained through transaction locking",
], font_size=16, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 17 — Requirement Specifications (3 of 3)
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Requirement Specifications – Hardware & Software", page)

add_text(slide, Inches(0.8), Inches(1.2), Inches(4), Inches(0.5),
         "Hardware Requirements:", font_size=18, color=DARK_CHARCOAL, bold=True)

add_sub_bullet_list(slide, Inches(1.0), Inches(1.7), Inches(4), Inches(2.0), [
    "Processor: Intel i3 or above",
    "RAM: 4 GB minimum",
    "Hard Disk: 10 GB free space",
    "Network: Internet connectivity",
], font_size=15, color=DARK_GRAY)

add_text(slide, Inches(5.2), Inches(1.2), Inches(4.5), Inches(0.5),
         "Software Requirements:", font_size=18, color=DARK_CHARCOAL, bold=True)

add_sub_bullet_list(slide, Inches(5.4), Inches(1.7), Inches(4.3), Inches(2.0), [
    "OS: Windows 10 / Linux / macOS",
    "Python 3.8+",
    "Flask 2.x, Flask-SocketIO",
    "SQLite 3, SQLAlchemy",
    "Modern Web Browser",
], font_size=15, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 18 — Implementation (1 of 5) - Vehicle Registration
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Implementation – Vehicle Registration", page)

add_text(slide, Inches(0.8), Inches(1.3), Inches(8.5), Inches(5.0),
         "The vehicle registration module validates Indian number plate formats and "
         "creates secure user accounts.\n\n"
         "Key Implementation Details:\n\n"
         "•  Number plate validation using regex pattern matching\n"
         "   (Format: XX-00-XX-0000 where XX = state code)\n\n"
         "•  Password hashing using Werkzeug's generate_password_hash()\n"
         "   with PBKDF2-SHA256 algorithm\n\n"
         "•  Duplicate vehicle registration prevention via database\n"
         "   unique constraint on vehicle_id column\n\n"
         "•  Initial wallet balance set to ₹0.00 upon registration\n\n"
         "•  Server-side validation for all input fields with\n"
         "   appropriate error messages returned to the user",
         font_size=15, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 19 — Implementation (2 of 5) - Wallet System
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Implementation – Digital Wallet", page)

add_text(slide, Inches(0.8), Inches(1.3), Inches(8.5), Inches(5.0),
         "The digital wallet module handles all financial transactions within the system.\n\n"
         "Key Implementation Details:\n\n"
         "•  Maximum wallet balance cap: ₹50,000\n"
         "   Prevents overloading and ensures regulatory compliance\n\n"
         "•  Recharge amounts validated for positive values only\n"
         "   (Negative input boundary check at API layer)\n\n"
         "•  4-digit Transaction PIN required for all fuel purchases\n"
         "   to prevent unauthorized wallet usage\n\n"
         "•  All monetary calculations use Python's decimal.Decimal\n"
         "   to avoid floating-point rounding errors\n\n"
         "•  Complete transaction history with timestamps maintained\n"
         "   for audit and receipt generation",
         font_size=15, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 20 — Implementation (3 of 5) - Fuel Request
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Implementation – Fuel Request Flow", page)

add_text(slide, Inches(0.8), Inches(1.3), Inches(8.5), Inches(0.5),
         "Request Lifecycle:", font_size=18, color=DARK_CHARCOAL, bold=True)

add_sub_bullet_list(slide, Inches(0.8), Inches(1.8), Inches(8.5), Inches(4.5), [
    "Vehicle owner selects pump number, fuel type (Petrol/Diesel/CNG)",
    "Enters desired volume in liters and 4-digit transaction PIN",
    "System calculates total cost based on current fuel prices",
    "Validates sufficient wallet balance before creating request",
    "Request saved to database with status = 'pending'",
    "WebSocket emits 'new_request' event to all connected operators",
    "Operator sees the request on their live panel in real-time",
    "Operator accepts → wallet deducted, inventory updated, receipt created",
    "Operator rejects → vehicle owner notified, status = 'rejected'",
    "Unattended requests auto-expire after 15 minutes",
], font_size=15, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 21 — Implementation (4 of 5) - WebSocket
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Implementation – Real-Time Communication", page)

add_text(slide, Inches(0.8), Inches(1.3), Inches(8.5), Inches(5.0),
         "Flask-SocketIO enables bidirectional, real-time communication between "
         "vehicle owners and station operators.\n\n"
         "WebSocket Events:\n\n"
         "•  'new_request' – Broadcasts when a vehicle submits a fuel request.\n"
         "   All connected operators see the request instantly on their panel.\n\n"
         "•  'request_accepted' – Notifies the vehicle owner that their request\n"
         "   was approved and fuel is being dispensed.\n\n"
         "•  'request_rejected' – Notifies the vehicle owner of rejection\n"
         "   with the operator's reason.\n\n"
         "•  'request_cancelled' – Alerts operators when a vehicle owner\n"
         "   cancels their pending request.\n\n"
         "•  Session isolation ensures operators on different pumps see\n"
         "   only their relevant requests.",
         font_size=15, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 22 — Implementation (5 of 5) - Admin Panel
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Implementation – Admin Dashboard", page)

add_text(slide, Inches(0.8), Inches(1.3), Inches(8.5), Inches(5.0),
         "The admin dashboard provides comprehensive analytics and management "
         "capabilities for station administrators.\n\n"
         "Dashboard Features:\n\n"
         "•  Total revenue tracking with daily/weekly/monthly breakdowns\n\n"
         "•  Registered vehicle count and active session monitoring\n\n"
         "•  Fuel inventory levels with low-stock alerts\n\n"
         "•  Transaction history with search and filter capabilities\n\n"
         "•  Operator session management and performance tracking\n\n"
         "•  Restock management to update fuel inventory volumes\n\n"
         "•  Fuel price configuration for Petrol, Diesel, and CNG",
         font_size=15, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 23 — Testing (1 of 3) - Strategy
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Testing – Strategy Overview", page)

add_text(slide, Inches(0.8), Inches(1.2), Inches(8.5), Inches(0.5),
         "Testing Types Applied:", font_size=18, color=DARK_CHARCOAL, bold=True)

add_bullet_list(slide, Inches(1.0), Inches(1.7), Inches(8), Inches(4.5), [
    "Unit Testing – Individual functions like calculate_fuel_cost() "
    "and wallet validation tested with PyTest",
    "Integration Testing – Flask API routes verified for correct HTTP "
    "status codes, response data, and database side-effects",
    "System Testing – End-to-end browser workflows from registration "
    "to fuel dispensing via Selenium automation",
    "Concurrency Testing – Simultaneous operator requests tested with "
    "async scripts to validate transaction locking integrity",
], font_size=16, color=DARK_GRAY)

add_separator_line(slide, Inches(0.8), Inches(5.4), Inches(8.5))
add_text(slide, Inches(0.8), Inches(5.5), Inches(8.5), Inches(0.6),
         "Total Test Cases: 23  |  Passed: 18  |  Failed: 5  |  "
         "Fixed & Retested: 5  |  Final Pass Rate: 100%",
         font_size=14, color=DARK_CHARCOAL, bold=True, alignment=PP_ALIGN.CENTER)


# ──────────────────────────────────────────────
# SLIDE 24 — Testing (2 of 5) - Test Results Graphs
# ──────────────────────────────────────────────
import os
IMG_DIR = os.path.dirname(os.path.abspath(__file__))

page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Testing – Results Analysis (Graphs)", page)

# Pie chart (left)
pie_path = os.path.join(IMG_DIR, "chart_pie_results.png")
if os.path.exists(pie_path):
    slide.shapes.add_picture(pie_path, Inches(0.3), Inches(1.2), Inches(4.5), Inches(5.2))

# Bar chart (right)
bar_path = os.path.join(IMG_DIR, "chart_bar_categories.png")
if os.path.exists(bar_path):
    slide.shapes.add_picture(bar_path, Inches(5.0), Inches(1.2), Inches(4.8), Inches(5.2))


# ──────────────────────────────────────────────
# SLIDE 25 — Testing (3 of 5) - Defect Resolution & Final Pass
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Testing – Defect Resolution & Final Results", page)

# Defect timeline (left)
timeline_path = os.path.join(IMG_DIR, "chart_defect_timeline.png")
if os.path.exists(timeline_path):
    slide.shapes.add_picture(timeline_path, Inches(0.2), Inches(1.2), Inches(4.8), Inches(4.0))

# Final pass rate (right)
final_path = os.path.join(IMG_DIR, "chart_final_pass.png")
if os.path.exists(final_path):
    slide.shapes.add_picture(final_path, Inches(5.2), Inches(1.2), Inches(4.5), Inches(4.8))

add_text(slide, Inches(0.5), Inches(5.5), Inches(9), Inches(0.6),
         "All 5 defects were identified, fixed, and retested — achieving 100% pass rate (23/23)",
         font_size=14, color=DARK_CHARCOAL, bold=True, alignment=PP_ALIGN.CENTER)


# ──────────────────────────────────────────────
# SLIDE 26 — Testing (4 of 5) - Output Screenshots (Vehicle)
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Output Screenshots – Vehicle Portal", page)

# Registration screenshot (left)
reg_path = os.path.join(IMG_DIR, "screenshot_registration.png")
if os.path.exists(reg_path):
    slide.shapes.add_picture(reg_path, Inches(0.3), Inches(1.5), Inches(4.5), Inches(3.0))
add_text(slide, Inches(0.3), Inches(4.6), Inches(4.5), Inches(0.4),
         "Fig 1: Vehicle Registration Page", font_size=12, color=MED_GRAY,
         alignment=PP_ALIGN.CENTER, italic=True)

# Provider home screenshot (right)
provider_path = os.path.join(IMG_DIR, "screenshot_provider.png")
if os.path.exists(provider_path):
    slide.shapes.add_picture(provider_path, Inches(5.2), Inches(1.5), Inches(4.5), Inches(3.0))
add_text(slide, Inches(5.2), Inches(4.6), Inches(4.5), Inches(0.4),
         "Fig 2: Provider Portal Home Page", font_size=12, color=MED_GRAY,
         alignment=PP_ALIGN.CENTER, italic=True)


# ──────────────────────────────────────────────
# SLIDE 27 — Testing (5 of 5) - Output Screenshots (Provider)
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Output Screenshots – Provider Portal", page)

# Admin login screenshot (left)
admin_path = os.path.join(IMG_DIR, "screenshot_admin_login.png")
if os.path.exists(admin_path):
    slide.shapes.add_picture(admin_path, Inches(0.3), Inches(1.5), Inches(4.5), Inches(3.0))
add_text(slide, Inches(0.3), Inches(4.6), Inches(4.5), Inches(0.4),
         "Fig 3: Admin Login Page", font_size=12, color=MED_GRAY,
         alignment=PP_ALIGN.CENTER, italic=True)

# Operator login screenshot (right)
operator_path = os.path.join(IMG_DIR, "screenshot_operator_login.png")
if os.path.exists(operator_path):
    slide.shapes.add_picture(operator_path, Inches(5.2), Inches(1.5), Inches(4.5), Inches(3.0))
add_text(slide, Inches(5.2), Inches(4.6), Inches(4.5), Inches(0.4),
         "Fig 4: Operator Login Page", font_size=12, color=MED_GRAY,
         alignment=PP_ALIGN.CENTER, italic=True)


# ──────────────────────────────────────────────
# SLIDE 26 — Conclusion
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Conclusion", page)

add_text(slide, Inches(0.8), Inches(1.3), Inches(8.5), Inches(5.0),
         "The Smart Fuel Payment and Station Management System successfully demonstrates "
         "a fully functional cashless fuel station management platform built using "
         "Python Flask.\n\n"
         "Key Achievements:\n\n"
         "•  Secure wallet-based transactions with PIN authentication\n\n"
         "•  Real-time WebSocket communication between vehicles and operators\n\n"
         "•  Multi-operator concurrent session isolation\n\n"
         "•  Comprehensive admin analytics dashboard\n\n"
         "•  100% test pass rate after defect resolution (23/23 test cases)\n\n"
         "The system is designed to be scalable and demonstrates how modern web "
         "technologies can transform traditional fuel retail operations into efficient, "
         "data-driven digital platforms.",
         font_size=16, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 27 — Future Enhancements
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "Future Enhancements", page)

add_bullet_list(slide, Inches(1.0), Inches(1.3), Inches(8), Inches(5.5), [
    "Mobile Application – Native Android/iOS app with push notifications",
    "Payment Gateway – Integration with Razorpay/UPI for direct "
    "bank-linked wallet recharges",
    "IoT Sensor Integration – Hardware pump sensors for automated "
    "fuel quantity measurement and validation",
    "ML-Based Demand Forecasting – Predictive analytics for fuel "
    "demand to optimize inventory restocking",
    "Multi-Station Network – Scale to multiple station locations "
    "with centralized fleet management",
    "Two-Factor Authentication – OTP-based secondary verification "
    "for high-value transactions",
], font_size=16, color=DARK_GRAY)


# ──────────────────────────────────────────────
# SLIDE 28 — References
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])
add_slide_title(slide, "References", page)

refs = [
    "[1]  Sharma et al., \"Digital Payment Systems in Fuel Retail,\" "
    "International Journal of Computer Applications, Vol. 184, 2022.",
    "[2]  Kumar and Singh, \"IoT-Based Smart Fuel Station Management System,\" "
    "IEEE Conference on Emerging Technologies, 2023.",
    "[3]  Patel et al., \"WebSocket-Based Real-Time Notification Systems,\" "
    "Journal of Web Engineering, Vol. 20, No. 3, 2021.",
    "[4]  Reddy et al., \"Flask-Based Microservices for Transaction Processing,\" "
    "ACM Computing Surveys, 2022.",
    "[5]  Gupta and Mehra, \"Role-Based Access Control in Python Web Frameworks,\" "
    "Springer, Software Engineering Notes, 2023.",
    "[6]  Flask Documentation – https://flask.palletsprojects.com/",
    "[7]  Flask-SocketIO – https://flask-socketio.readthedocs.io/",
    "[8]  SQLAlchemy Documentation – https://docs.sqlalchemy.org/",
]

add_sub_bullet_list(slide, Inches(0.6), Inches(1.2), Inches(8.8), Inches(5.5),
                     refs, font_size=13, color=DARK_GRAY, bullet_char=" ")


# ──────────────────────────────────────────────
# SLIDE 29 — Thank You
# ──────────────────────────────────────────────
page += 1
slide = prs.slides.add_slide(prs.slide_layouts[6])

add_text(slide, Inches(0.6), Inches(0.5), Inches(8), Inches(1.0),
         "Thank you …", font_size=40, color=MED_GRAY, bold=False,
         font_name="Calibri")
add_separator_line(slide, Inches(0.6), Inches(1.35), Inches(8.5))

add_text(slide, Inches(0.5), Inches(3.0), Inches(9), Inches(0.8),
         "Any Questions?", font_size=28, color=DARK_CHARCOAL,
         alignment=PP_ALIGN.CENTER)

add_bottom_bar(slide, page)


# ══════════════════════════════════════════════════════
#  SAVE FILE
# ══════════════════════════════════════════════════════
output_path = r"c:\Users\lucky\OneDrive\Desktop\a-gfuel_project\fuel payment code in vs\Fuel_Payment_System_Presentation.pptx"
prs.save(output_path)
print(f"\n[OK] Presentation saved successfully!")
print(f"Location: {output_path}")
print(f"Total Slides: {len(prs.slides)}")
