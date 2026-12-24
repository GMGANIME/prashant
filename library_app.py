import base64
import hmac
import html
import json
import os
import re
import secrets
import socket
import textwrap
import threading
import time
import webbrowser
from datetime import datetime
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import quote, unquote, urlparse

try:
    from http.server import ThreadingHTTPServer as BaseServer
except ImportError:
    BaseServer = HTTPServer

# ---------------- SETTINGS ----------------
IS_CLOUD = bool(os.environ.get("PORT") or os.environ.get("RENDER"))
HOST = "0.0.0.0" if IS_CLOUD else "127.0.0.1"
DEFAULT_PORT = int(os.environ.get("PORT", 8000))
ADMIN_USERNAME = "Neshu"              # Apna admin username yahan set karo
ADMIN_PASSWORD = "Neshu.."            # Apna admin password yahan set karo
GOOGLE_CLIENT_ID = ""                 # Live Google Sign-Up ke liye Google OAuth Client ID yahan daalo

try:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
except NameError:
    BASE_DIR = os.getcwd()

DATA_DIR = os.path.join(BASE_DIR, "library_data")
PDF_DIR = os.path.join(DATA_DIR, "pdfs")
COVER_DIR = os.path.join(DATA_DIR, "covers")
BOOKS_FILE = os.path.join(DATA_DIR, "books.json")
USERS_FILE = os.path.join(DATA_DIR, "users.json")
COMMENTS_FILE = os.path.join(DATA_DIR, "comments.json")
FEEDBACK_FILE = os.path.join(DATA_DIR, "feedback.json")

# Active sessions (server restart hone par reset honge)
ADMIN_SESSIONS = set()
USER_SESSIONS = {}  # token -> {"name": ..., "email": ...}

ALLOWED_IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


class ReusableServer(BaseServer):
    allow_reuse_address = True


def find_free_port(start_port=DEFAULT_PORT):
    for port in range(start_port, start_port + 25):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((HOST, port))
                return port
            except OSError:
                continue
    return 0


def now_str():
    return datetime.now().strftime("%Y-%m-%d %I:%M %p")


def load_json_list(filepath):
    if not os.path.exists(filepath):
        return []
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def save_json_list(filepath, items):
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(items, f, indent=2)


def validate_and_save_cover(orig_name, file_b64):
    ext = os.path.splitext(os.path.basename(orig_name or ""))[1].lower()
    if ext not in ALLOWED_IMAGE_TYPES:
        return None, "Cover image must be PNG, JPG, WEBP, or GIF."
    try:
        raw = base64.b64decode(file_b64)
    except Exception:
        return None, "Could not decode cover image."

    if len(raw) > 5 * 1024 * 1024:
        return None, "Cover image is too large (max 5 MB)."

    valid_magic = (
        raw.startswith(b"\x89PNG\r\n\x1a\n")
        or raw.startswith(b"\xff\xd8\xff")
        or raw.startswith((b"GIF87a", b"GIF89a"))
        or (raw.startswith(b"RIFF") and len(raw) >= 12 and raw[8:12] == b"WEBP")
    )
    if not valid_magic:
        return None, "Uploaded cover file is not a valid image."

    base_clean = re.sub(
        r"[^a-zA-Z0-9_-]", "_", os.path.splitext(os.path.basename(orig_name))[0]
    ) or "cover"
    filename = f"{base_clean}_{int(time.time())}{ext}"
    with open(os.path.join(COVER_DIR, filename), "wb") as f:
        f.write(raw)
    return filename, None


def validate_and_save_pdf(orig_name, file_b64):
    try:
        pdf_bytes = base64.b64decode(file_b64)
    except Exception:
        return None, "Could not decode PDF file."

    if not pdf_bytes.startswith(b"%PDF"):
        return None, "Uploaded file is not a valid PDF."

    base_clean = re.sub(
        r"[^a-zA-Z0-9_-]", "_", os.path.splitext(os.path.basename(orig_name or "book.pdf"))[0]
    ) or "book"
    filename = f"{base_clean}.pdf"
    save_path = os.path.join(PDF_DIR, filename)
    if os.path.exists(save_path):
        filename = f"{base_clean}_{int(time.time())}.pdf"
        save_path = os.path.join(PDF_DIR, filename)

    with open(save_path, "wb") as f:
        f.write(pdf_bytes)
    return filename, None


# ---------------- PURE PYTHON PDF GENERATOR ----------------
def pdf_escape(text):
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def create_pdf_file(filepath, title, author, subtitle, chapters):
    pages = []

    p1 = [
        ("F2", 22, 60, 660, title),
        ("F1", 13, 60, 628, subtitle),
        ("F1", 12, 60, 595, f"Original Author: {author}"),
        ("F1", 11, 60, 560, "License: Public Domain Classic - Free Digital Library Edition"),
        ("F2", 14, 60, 495, "Contents"),
    ]
    y = 465
    for idx, ch in enumerate(chapters, start=1):
        p1.append(("F1", 12, 75, y, f"{idx}. {ch['heading']}"))
        y -= 24
    pages.append(p1)

    current_page = []
    y = 730
    for idx, ch in enumerate(chapters, start=1):
        if y < 140:
            pages.append(current_page)
            current_page = []
            y = 730

        current_page.append(("F2", 15, 60, y, f"Part {idx}: {ch['heading']}"))
        y -= 28

        for paragraph in ch["paragraphs"]:
            wrapped = textwrap.wrap(paragraph, width=78)
            for line in wrapped:
                if y < 70:
                    pages.append(current_page)
                    current_page = []
                    y = 730
                current_page.append(("F1", 11, 60, y, line))
                y -= 17
            y -= 10
        y -= 14

    if current_page:
        pages.append(current_page)

    objects = []
    page_obj_nums = [5 + i * 2 + 1 for i in range(len(pages))]
    kids_str = " ".join(f"{n} 0 R" for n in page_obj_nums)

    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(
        f"<< /Type /Pages /Kids [ {kids_str} ] /Count {len(pages)} >>".encode("latin-1")
    )
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>")

    for i, items in enumerate(pages):
        content_obj_num = 5 + i * 2
        cmds = ["BT"]
        for font, size, x, y_pos, text in items:
            cmds.append(f"/{font} {size} Tf")
            cmds.append(f"1 0 0 1 {x} {y_pos} Tm")
            cmds.append(f"({pdf_escape(text)}) Tj")
        cmds.append("ET")
        stream_bytes = "\n".join(cmds).encode("latin-1", errors="replace")

        stream_obj = (
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("latin-1")
            + stream_bytes
            + b"\nendstream"
        )
        page_obj = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> "
            f"/Contents {content_obj_num} 0 R >>"
        ).encode("latin-1")

        objects.append(stream_obj)
        objects.append(page_obj)

    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for idx, obj_body in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf.extend(f"{idx} 0 obj\n".encode("latin-1"))
        pdf.extend(obj_body)
        pdf.extend(b"\nendobj\n")

    xref_offset = len(pdf)
    pdf.extend(f"xref\n0 {len(objects) + 1}\n".encode("latin-1"))
    pdf.extend(b"0000000000 65535 f \n")
    for off in offsets:
        pdf.extend(f"{off:010d} 00000 n \n".encode("latin-1"))

    pdf.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n"
        ).encode("latin-1")
    )

    with open(filepath, "wb") as f:
        f.write(pdf)


# ---------------- INITIALIZE LIBRARY ----------------
def init_library():
    os.makedirs(PDF_DIR, exist_ok=True)
    os.makedirs(COVER_DIR, exist_ok=True)

    for data_file in (USERS_FILE, COMMENTS_FILE, FEEDBACK_FILE):
        if not os.path.exists(data_file):
            save_json_list(data_file, [])

    if os.path.exists(BOOKS_FILE):
        return

    book1_file = "adventures_of_sherlock_holmes.pdf"
    create_pdf_file(
        os.path.join(PDF_DIR, book1_file),
        title="The Adventures of Sherlock Holmes",
        author="Arthur Conan Doyle (1892)",
        subtitle="Free Public Domain Reader's Edition",
        chapters=[
            {
                "heading": "Meet Sherlock Holmes and Dr. Watson",
                "paragraphs": [
                    "First published in 1892, The Adventures of Sherlock Holmes brings together twelve famous mystery stories set in Victorian London. The stories are told by Dr. John Watson, a loyal friend to consulting detective Sherlock Holmes.",
                    "Living at 221B Baker Street, Holmes relies on sharp observation, logic, and careful deduction to solve puzzles that leave local investigators baffled.",
                ],
            },
            {
                "heading": "Highlights from Baker Street",
                "paragraphs": [
                    "In 'A Scandal in Bohemia', Holmes meets one of his cleverest rivals, Irene Adler, who matches his wits step for step.",
                    "In 'The Red-Headed League', a pawnbroker is paid to copy out an encyclopedia for no clear reason until Holmes uncovers an elaborate plot hidden beneath the shop.",
                ],
            },
            {
                "heading": "Why Readers Still Love This Classic",
                "paragraphs": [
                    "Every case shows how small everyday details - such as mud on a shoe or a worn cuff - can reveal an entire story when examined carefully.",
                ],
            },
        ],
    )

    book2_file = "alice_in_wonderland.pdf"
    create_pdf_file(
        os.path.join(PDF_DIR, book2_file),
        title="Alice's Adventures in Wonderland",
        author="Lewis Carroll (1865)",
        subtitle="Free Public Domain Reader's Edition",
        chapters=[
            {
                "heading": "Down the Rabbit-Hole",
                "paragraphs": [
                    "Published in 1865, Alice's Adventures in Wonderland begins when young Alice spots a hurried White Rabbit checking a pocket watch. Driven by curiosity, she follows him down a rabbit-hole into a strange underground world.",
                    "In Wonderland, nothing obeys ordinary rules: mysterious bottles and cakes make Alice shrink and grow, and every doorway leads to a brand-new surprise.",
                ],
            },
            {
                "heading": "Unforgettable Characters",
                "paragraphs": [
                    "Along her journey, Alice meets the grinning Cheshire Cat, joins a never-ending tea party with the Hatter and the March Hare, and plays an absurd game of croquet hosted by the fiery Queen of Hearts.",
                ],
            },
            {
                "heading": "A Timeless Fantasy Classic",
                "paragraphs": [
                    "Celebrated for its imagination and playful humor, Lewis Carroll's story has inspired generations of readers, artists, and storytellers around the world.",
                ],
            },
        ],
    )

    default_books = [
        {
            "id": 1,
            "title": "The Adventures of Sherlock Holmes",
            "author": "Arthur Conan Doyle",
            "category": "Mystery Classic",
            "description": "A free public domain reader's edition introducing Sherlock Holmes, Dr. Watson, and the famous cases of 221B Baker Street.",
            "filename": book1_file,
            "cover": "",
        },
        {
            "id": 2,
            "title": "Alice's Adventures in Wonderland",
            "author": "Lewis Carroll",
            "category": "Fantasy Classic",
            "description": "Follow Alice down the rabbit-hole in this free public domain reader's edition packed with curiosity, riddles, and Wonderland characters.",
            "filename": book2_file,
            "cover": "",
        },
    ]
    save_json_list(BOOKS_FILE, default_books)


def record_user_login(name, email):
    users = load_json_list(USERS_FILE)
    timestamp = now_str()
    for user in users:
        if user.get("email", "").lower() == email.lower():
            user["name"] = name
            user["last_login"] = timestamp
            user["login_count"] = int(user.get("login_count", 1)) + 1
            save_json_list(USERS_FILE, users)
            return
    users.insert(
        0,
        {
            "name": name,
            "email": email,
            "first_login": timestamp,
            "last_login": timestamp,
            "login_count": 1,
        },
    )
    save_json_list(USERS_FILE, users)


# ---------------- SHARED CSS ----------------
COMMON_CSS = """
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: "Segoe UI", Arial, sans-serif;
    min-height: 100vh;
    color: #1f2937;
    background: linear-gradient(135deg, #cceeff 0%, #e5e9ff 50%, #ffd6e8 100%);
    background-attachment: fixed;
    line-height: 1.6;
  }
  header {
    background: rgba(255, 255, 255, 0.85);
    backdrop-filter: blur(10px);
    border-bottom: 1px solid rgba(255, 255, 255, 0.94);
    position: sticky;
    top: 0;
    z-index: 50;
  }
  nav {
    max-width: 1100px;
    margin: 0 auto;
    padding: 14px 20px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 12px;
  }
  .logo {
    font-size: 1.35rem;
    font-weight: 800;
    background: linear-gradient(90deg, #0284c7, #db2777);
    -webkit-background-clip: text;
    -webkit-text-fill-color: transparent;
    text-decoration: none;
  }
  .badge {
    font-size: 0.74rem;
    font-weight: 700;
    padding: 4px 10px;
    border-radius: 999px;
    display: inline-block;
  }
  .badge.free { background: #e0f2fe; color: #0369a1; }
  .badge.cat { background: #fce7f3; color: #be185d; }
  .badge.lock { background: #fff1f2; color: #be123c; }
  .btn-gradient {
    background: linear-gradient(90deg, #0284c7, #ec4899);
    color: #ffffff;
    border: none;
    padding: 10px 16px;
    border-radius: 10px;
    font-size: 0.9rem;
    font-weight: 700;
    cursor: pointer;
    text-decoration: none;
    display: inline-block;
    text-align: center;
  }
  .btn-gradient:hover { opacity: 0.92; }

  /* Download Button: Light Blue + Light Violet Combination */
  .btn-download {
    background: linear-gradient(90deg, #93c5fd 0%, #c4b5fd 100%);
    color: #1e1b4b;
    border: 1px solid #a5b4fc;
    padding: 10px 14px;
    border-radius: 10px;
    font-size: 0.9rem;
    font-weight: 700;
    cursor: pointer;
    text-decoration: none;
    display: inline-block;
    text-align: center;
    transition: transform 0.15s, filter 0.15s;
  }
  .btn-download:hover {
    filter: brightness(0.96);
    transform: translateY(-1px);
  }

  /* Read Button: Light Pink + Light Green Combination */
  .btn-read {
    background: linear-gradient(90deg, #fbcfe8 0%, #bbf7d0 100%);
    color: #1e293b;
    border: 1px solid #f9a8d4;
    padding: 10px 14px;
    border-radius: 10px;
    font-size: 0.9rem;
    font-weight: 700;
    cursor: pointer;
    text-decoration: none;
    display: inline-block;
    text-align: center;
    transition: transform 0.15s, filter 0.15s;
  }
  .btn-read:hover {
    filter: brightness(0.96);
    transform: translateY(-1px);
  }

  .btn-outline {
    background: #ffffff;
    color: #1e293b;
    border: 1px solid #cbd5e1;
    padding: 9px 16px;
    border-radius: 10px;
    font-size: 0.9rem;
    font-weight: 600;
    cursor: pointer;
    text-decoration: none;
    display: inline-block;
    text-align: center;
  }
  .btn-outline:hover { background: #f1f5f9; }
  footer {
    text-align: center;
    padding: 28px 16px;
    color: #475569;
    font-size: 0.9rem;
  }
"""


# ---------------- 1. USER LIBRARY TEMPLATE ----------------
USER_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Free Digital Library</title>
  __GOOGLE_SCRIPT__
  <style>
    __COMMON_CSS__
    .nav-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
    .btn-google {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      background: #ffffff;
      color: #374151;
      border: 1px solid #d1d5db;
      padding: 8px 16px;
      border-radius: 999px;
      font-size: 0.9rem;
      font-weight: 600;
      cursor: pointer;
      box-shadow: 0 2px 6px rgba(0, 0, 0, 0.06);
    }
    .btn-google:hover { box-shadow: 0 4px 10px rgba(0, 0, 0, 0.12); }
    .user-pill {
      display: inline-flex;
      align-items: center;
      gap: 10px;
      background: #ffffff;
      padding: 6px 14px;
      border-radius: 999px;
      font-size: 0.88rem;
      font-weight: 600;
      border: 1px solid #fbcfe8;
      color: #0369a1;
    }
    .user-pill a {
      color: #db2777;
      font-weight: 700;
      text-decoration: none;
    }
    .hero {
      max-width: 820px;
      margin: 40px auto 24px;
      padding: 0 20px;
      text-align: center;
    }
    .hero h1 { font-size: 2.3rem; color: #0f172a; margin-bottom: 10px; }
    .hero p { font-size: 1.05rem; color: #475569; margin-bottom: 18px; }
    .auth-notice {
      display: inline-block;
      background: rgba(255, 255, 255, 0.9);
      border: 1px solid #f9a8d4;
      color: #9d174d;
      padding: 8px 18px;
      border-radius: 999px;
      font-size: 0.9rem;
      font-weight: 700;
      margin-bottom: 20px;
    }
    .search-box { max-width: 480px; margin: 0 auto; }
    .search-box input {
      width: 100%;
      padding: 12px 18px;
      border-radius: 999px;
      border: 2px solid rgba(255, 255, 255, 0.95);
      background: rgba(255, 255, 255, 0.9);
      font-size: 0.98rem;
      outline: none;
      box-shadow: 0 4px 14px rgba(14, 165, 233, 0.12);
    }
    .search-box input:focus { border-color: #f472b6; }
    main { max-width: 1100px; margin: 24px auto 40px; padding: 0 20px; }
    .section-title { font-size: 1.4rem; color: #1e293b; margin-bottom: 18px; }
    .book-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
      gap: 22px;
    }
    .empty-state {
      background: rgba(255, 255, 255, 0.88);
      border-radius: 16px;
      padding: 36px 20px;
      text-align: center;
      color: #475569;
    }
    .book-card {
      background: rgba(255, 255, 255, 0.9);
      border: 1px solid rgba(255, 255, 255, 0.96);
      border-radius: 16px;
      overflow: hidden;
      display: flex;
      flex-direction: column;
      box-shadow: 0 8px 24px rgba(15, 23, 42, 0.06);
      transition: transform 0.2s;
    }
    .book-card:hover { transform: translateY(-4px); }
    .cover-wrap {
      width: 100%;
      height: 195px;
      background: linear-gradient(135deg, #bae6fd 0%, #ddd6fe 50%, #fbcfe8 100%);
      display: flex;
      align-items: center;
      justify-content: center;
      overflow: hidden;
      border-bottom: 1px solid #f1f5f9;
    }
    .cover-wrap img {
      width: 100%;
      height: 100%;
      object-fit: cover;
      display: block;
    }
    .cover-placeholder {
      text-align: center;
      padding: 18px;
      color: #1e293b;
    }
    .cover-placeholder .cover-title {
      font-size: 1.05rem;
      font-weight: 800;
      margin-bottom: 4px;
    }
    .cover-placeholder .cover-author {
      font-size: 0.84rem;
      color: #475569;
    }
    .book-body {
      padding: 20px;
      display: flex;
      flex-direction: column;
      flex-grow: 1;
    }
    .badge-row { display: flex; gap: 8px; margin-bottom: 10px; flex-wrap: wrap; }
    .book-card h3 { font-size: 1.2rem; color: #0f172a; margin-bottom: 4px; }
    .author { font-size: 0.88rem; color: #64748b; margin-bottom: 10px; }
    .desc { font-size: 0.94rem; color: #334155; margin-bottom: 16px; flex-grow: 1; }
    .card-actions { display: flex; gap: 10px; flex-wrap: wrap; }
    .card-actions a, .card-actions button { flex: 1; }
    .btn-comment {
      margin-top: 10px;
      width: 100%;
      background: #f8fafc;
      color: #334155;
      border: 1px solid #cbd5e1;
      padding: 8px 12px;
      border-radius: 10px;
      font-size: 0.86rem;
      font-weight: 600;
      cursor: pointer;
    }
    .btn-comment:hover {
      background: #eef2ff;
      color: #3730a3;
      border-color: #c7d2fe;
    }

    /* Website Feedback Section */
    .feedback-section {
      max-width: 1100px;
      margin: 40px auto 30px;
      padding: 0 20px;
    }
    .feedback-card {
      background: rgba(255, 255, 255, 0.9);
      border: 1px solid rgba(255, 255, 255, 0.96);
      border-radius: 18px;
      padding: 26px;
      box-shadow: 0 8px 24px rgba(15, 23, 42, 0.06);
      max-width: 680px;
      margin: 0 auto;
    }
    .feedback-card h2 { font-size: 1.35rem; color: #0f172a; margin-bottom: 6px; }
    .feedback-card p.sub { font-size: 0.9rem; color: #64748b; margin-bottom: 16px; }
    .feedback-card form { display: flex; flex-direction: column; gap: 12px; }
    .feedback-card select, .feedback-card textarea {
      width: 100%;
      padding: 10px 12px;
      border: 1px solid #cbd5e1;
      border-radius: 10px;
      font-family: inherit;
      font-size: 0.95rem;
      background: #ffffff;
    }

    /* Modals */
    .modal-backdrop {
      display: none;
      position: fixed;
      inset: 0;
      background: rgba(15, 23, 42, 0.5);
      align-items: center;
      justify-content: center;
      z-index: 100;
      padding: 16px;
    }
    .modal-backdrop.open { display: flex; }
    .modal {
      background: #ffffff;
      border-radius: 18px;
      padding: 24px;
      width: 100%;
      max-width: 430px;
      box-shadow: 0 20px 40px rgba(0, 0, 0, 0.2);
    }
    .tab-bar {
      display: flex;
      gap: 6px;
      background: #f1f5f9;
      padding: 5px;
      border-radius: 12px;
      margin-bottom: 18px;
    }
    .tab-btn {
      flex: 1;
      border: none;
      background: transparent;
      padding: 9px 10px;
      border-radius: 8px;
      font-size: 0.9rem;
      font-weight: 700;
      color: #475569;
      cursor: pointer;
    }
    .tab-btn.active {
      background: #ffffff;
      color: #0284c7;
      box-shadow: 0 2px 6px rgba(15, 23, 42, 0.08);
    }
    .tab-panel { display: none; }
    .tab-panel.active { display: block; }
    .modal h2 { margin-bottom: 6px; color: #0f172a; font-size: 1.28rem; }
    .modal p.sub { font-size: 0.88rem; color: #64748b; margin-bottom: 15px; }
    .modal form { display: flex; flex-direction: column; gap: 11px; }
    .modal input, .modal textarea {
      width: 100%;
      padding: 10px 12px;
      border: 1px solid #cbd5e1;
      border-radius: 8px;
      font-family: inherit;
      font-size: 0.95rem;
    }
    .modal-buttons { display: flex; gap: 10px; margin-top: 6px; }
    .modal-buttons button { flex: 1; }
    .status-msg {
      font-size: 0.88rem;
      font-weight: 600;
      color: #0369a1;
      min-height: 20px;
    }
  </style>
</head>
<body>

  <header>
    <nav>
      <a href="/" class="logo">Free Digital Library</a>
      <div class="nav-actions">
        __NAV_AUTH_HTML__
      </div>
    </nav>
  </header>

  <section class="hero">
    <h1>Explore Free Classic Books</h1>
    <p>Read online or download free public domain e-books in PDF format.</p>
    __AUTH_NOTICE_HTML__
    <div class="search-box">
      <input type="text" id="searchInput" placeholder="Search books by title, author, or category..." />
    </div>
  </section>

  <main>
    <h2 class="section-title">Available Free Books (__BOOK_COUNT__)</h2>
    <div class="book-grid" id="bookGrid">
      __BOOKS_HTML__
    </div>
  </main>

  <!-- Website Feedback Section (Sent Privately to Admin) -->
  <section class="feedback-section">
    <div class="feedback-card">
      <h2>Website Feedback</h2>
      <p class="sub">Share your suggestions or experience with the library admin. Your feedback is private and visible only to the admin.</p>
      <form id="feedbackForm">
        <select id="fbRating" required>
          <option value="5">5 Stars - Excellent</option>
          <option value="4">4 Stars - Very Good</option>
          <option value="3">3 Stars - Good</option>
          <option value="2">2 Stars - Needs Improvement</option>
          <option value="1">1 Star - Poor</option>
        </select>
        <textarea id="fbMessage" rows="3" placeholder="Write your feedback about the website..." required></textarea>
        <button type="submit" class="btn-gradient">Send Feedback to Admin</button>
        <div class="status-msg" id="feedbackStatus"></div>
      </form>
    </div>
  </section>

  <footer>
    &copy; 2026 Free Digital Library &bull; Built with Pure Python
  </footer>

  <!-- Unified User Sign Up + Admin Login Modal -->
  <div class="modal-backdrop" id="authModal">
    <div class="modal">
      <div class="tab-bar">
        <button type="button" class="tab-btn active" id="tabUserBtn" onclick="switchTab('user')">User Sign Up</button>
        <button type="button" class="tab-btn" id="tabAdminBtn" onclick="switchTab('admin')">Admin Login</button>
      </div>

      <div class="tab-panel active" id="panelUser">
        <h2>Sign up with Google</h2>
        <p class="sub" id="googleModalSub">__GOOGLE_SUBTEXT__</p>
        <div id="realGoogleBtn"></div>
        <form id="demoGoogleForm" style="__DEMO_FORM_STYLE__">
          <input type="text" id="gName" placeholder="Your Full Name" required />
          <input type="email" id="gEmail" placeholder="yourname@gmail.com" required />
          <div class="modal-buttons">
            <button type="submit" class="btn-gradient">Continue with Google</button>
            <button type="button" class="btn-outline" onclick="closeModal('authModal')">Cancel</button>
          </div>
          <div class="status-msg" id="googleStatus"></div>
        </form>
      </div>

      <div class="tab-panel" id="panelAdmin">
        <h2>Admin Login</h2>
        <p class="sub">Sign in with library owner credentials to manage books, comments, feedback, and user logins.</p>
        <form id="adminLoginForm">
          <input type="text" id="adminUser" placeholder="Admin Username" required />
          <input type="password" id="adminPass" placeholder="Admin Password" required />
          <div class="modal-buttons">
            <button type="submit" class="btn-gradient">Open Admin Dashboard</button>
            <button type="button" class="btn-outline" onclick="closeModal('authModal')">Cancel</button>
          </div>
          <div class="status-msg" id="adminStatus"></div>
        </form>
      </div>
    </div>
  </div>

  <!-- Book Comment Modal (Sent Privately to Admin) -->
  <div class="modal-backdrop" id="commentModal">
    <div class="modal">
      <h2>Book Comment</h2>
      <p class="sub" id="commentModalSub">Leave a private comment for the admin about this book.</p>
      <form id="commentForm">
        <input type="hidden" id="commentBookId" />
        <textarea id="commentText" rows="4" placeholder="Write your comment about this book..." required></textarea>
        <div class="modal-buttons">
          <button type="submit" class="btn-gradient">Submit Comment</button>
          <button type="button" class="btn-outline" onclick="closeModal('commentModal')">Cancel</button>
        </div>
        <div class="status-msg" id="commentStatus"></div>
      </form>
    </div>
  </div>

  <script>
    const GOOGLE_CLIENT_ID = "__GOOGLE_CLIENT_ID__";
    const AUTH_REQUIRED_FLAG = "__AUTH_REQUIRED_FLAG__";
    const OPEN_ADMIN_TAB = "__OPEN_ADMIN_TAB__";
    const IS_USER_LOGGED_IN = __IS_USER_LOGGED_IN__;

    function switchTab(tab) {
      const isUser = tab === "user";
      document.getElementById("tabUserBtn").classList.toggle("active", isUser);
      document.getElementById("tabAdminBtn").classList.toggle("active", !isUser);
      document.getElementById("panelUser").classList.toggle("active", isUser);
      document.getElementById("panelAdmin").classList.toggle("active", !isUser);
    }

    function openAuthModal(tab, customMessage) {
      switchTab(tab || "user");
      if (customMessage) {
        document.getElementById("googleModalSub").textContent = customMessage;
      }
      document.getElementById("googleStatus").textContent = "";
      document.getElementById("adminStatus").textContent = "";
      document.getElementById("authModal").classList.add("open");
    }

    function closeModal(id) {
      document.getElementById(id).classList.remove("open");
    }

    const googleBtn = document.getElementById("googleSignUpBtn");
    if (googleBtn) {
      googleBtn.addEventListener("click", () => openAuthModal("user"));
    }

    // Locked download / read buttons prompt Google Sign-Up
    document.querySelectorAll(".btn-locked-action").forEach((btn) => {
      btn.addEventListener("click", () => {
        openAuthModal("user", "Please sign up with Google first to read or download any PDF book.");
      });
    });

    // Book Comment buttons
    document.querySelectorAll(".btn-comment").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!IS_USER_LOGGED_IN) {
          openAuthModal("user", "Please sign up with Google first to leave a book comment.");
          return;
        }
        const bookId = btn.getAttribute("data-id");
        const bookTitle = btn.getAttribute("data-title");
        document.getElementById("commentBookId").value = bookId;
        document.getElementById("commentModalSub").textContent =
          'Write a comment for "' + bookTitle + '" (visible only to admin).';
        document.getElementById("commentText").value = "";
        document.getElementById("commentStatus").textContent = "";
        document.getElementById("commentModal").classList.add("open");
      });
    });

    // Submit Book Comment
    document.getElementById("commentForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const status = document.getElementById("commentStatus");
      status.style.color = "#0369a1";
      status.textContent = "Sending comment...";

      try {
        const res = await fetch("/api/comment", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify({
            book_id: Number(document.getElementById("commentBookId").value),
            comment: document.getElementById("commentText").value.trim()
          })
        });
        const data = await res.json();
        if (res.ok) {
          status.style.color = "#15803d";
          status.textContent = "Comment submitted to admin!";
          setTimeout(() => closeModal("commentModal"), 850);
        } else {
          status.style.color = "#e11d48";
          status.textContent = data.error || "Could not submit comment.";
        }
      } catch (err) {
        status.style.color = "#e11d48";
        status.textContent = "Connection error. Please try again.";
      }
    });

    // Submit Website Feedback
    document.getElementById("feedbackForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!IS_USER_LOGGED_IN) {
        openAuthModal("user", "Please sign up with Google first to submit website feedback.");
        return;
      }
      const status = document.getElementById("feedbackStatus");
      status.style.color = "#0369a1";
      status.textContent = "Sending feedback...";

      try {
        const res = await fetch("/api/feedback", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify({
            rating: Number(document.getElementById("fbRating").value),
            message: document.getElementById("fbMessage").value.trim()
          })
        });
        const data = await res.json();
        if (res.ok) {
          status.style.color = "#15803d";
          status.textContent = "Thank you! Your feedback was sent privately to the admin.";
          document.getElementById("fbMessage").value = "";
        } else {
          status.style.color = "#e11d48";
          status.textContent = data.error || "Could not submit feedback.";
        }
      } catch (err) {
        status.style.color = "#e11d48";
        status.textContent = "Connection error. Please try again.";
      }
    });

    // User Google Sign Up Submit
    document.getElementById("demoGoogleForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const status = document.getElementById("googleStatus");
      status.style.color = "#0369a1";
      status.textContent = "Signing you in...";

      try {
        const res = await fetch("/api/user/google-login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify({
            name: document.getElementById("gName").value.trim(),
            email: document.getElementById("gEmail").value.trim()
          })
        });
        const data = await res.json();
        if (res.ok) {
          window.location.replace("/");
        } else {
          status.style.color = "#e11d48";
          status.textContent = data.error || "Sign up failed.";
        }
      } catch (err) {
        status.style.color = "#e11d48";
        status.textContent = "Connection error. Please try again.";
      }
    });

    // Admin Login Submit
    document.getElementById("adminLoginForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const status = document.getElementById("adminStatus");
      status.style.color = "#0369a1";
      status.textContent = "Checking admin credentials...";

      try {
        const res = await fetch("/api/admin/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify({
            username: document.getElementById("adminUser").value.trim(),
            password: document.getElementById("adminPass").value
          })
        });
        const data = await res.json();
        if (res.ok) {
          window.location.replace("/admin");
        } else {
          status.style.color = "#e11d48";
          status.textContent = data.error || "Invalid username or password.";
        }
      } catch (err) {
        status.style.color = "#e11d48";
        status.textContent = "Connection error. Please try again.";
      }
    });

    window.addEventListener("load", () => {
      if (OPEN_ADMIN_TAB === "1") {
        openAuthModal("admin");
      } else if (AUTH_REQUIRED_FLAG === "1") {
        openAuthModal("user", "Google Sign-Up is required before you can open or download a book.");
      }

      if (GOOGLE_CLIENT_ID && window.google && window.google.accounts) {
        google.accounts.id.initialize({
          client_id: GOOGLE_CLIENT_ID,
          callback: async (response) => {
            const res = await fetch("/api/user/google-login", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              credentials: "same-origin",
              body: JSON.stringify({ credential: response.credential })
            });
            if (res.ok) {
              window.location.replace("/");
            }
          }
        });
        google.accounts.id.renderButton(
          document.getElementById("realGoogleBtn"),
          { theme: "outline", size: "large", text: "signup_with" }
        );
      }
    });

    document.getElementById("searchInput").addEventListener("input", (e) => {
      const q = e.target.value.toLowerCase();
      document.querySelectorAll(".book-card").forEach((card) => {
        card.style.display = card.textContent.toLowerCase().includes(q) ? "flex" : "none";
      });
    });
  </script>
</body>
</html>
"""


# ---------------- 2. ADMIN DASHBOARD TEMPLATE (OWNER ONLY) ----------------
ADMIN_DASHBOARD_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Admin Dashboard - Free Digital Library</title>
  <style>
    __COMMON_CSS__
    .nav-right { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
    .admin-tag {
      background: #fce7f3;
      color: #be185d;
      font-size: 0.8rem;
      font-weight: 700;
      padding: 5px 12px;
      border-radius: 999px;
    }
    .dash-wrap {
      max-width: 1100px;
      margin: 26px auto 60px;
      padding: 0 20px;
    }
    .dash-tabs {
      display: flex;
      gap: 10px;
      flex-wrap: wrap;
      margin-bottom: 22px;
    }
    .dash-tab {
      background: rgba(255, 255, 255, 0.85);
      border: 1px solid #cbd5e1;
      color: #334155;
      padding: 10px 18px;
      border-radius: 999px;
      font-size: 0.92rem;
      font-weight: 700;
      cursor: pointer;
    }
    .dash-tab.active {
      background: linear-gradient(90deg, #0284c7, #ec4899);
      color: #ffffff;
      border-color: transparent;
    }
    .dash-section { display: none; }
    .dash-section.active { display: block; }
    .books-layout {
      display: grid;
      grid-template-columns: 360px 1fr;
      gap: 24px;
      align-items: start;
    }
    @media (max-width: 850px) {
      .books-layout { grid-template-columns: 1fr; }
    }
    .panel {
      background: rgba(255, 255, 255, 0.92);
      border: 1px solid rgba(255, 255, 255, 0.98);
      border-radius: 16px;
      padding: 24px;
      box-shadow: 0 8px 24px rgba(15, 23, 42, 0.06);
    }
    .panel h2 { font-size: 1.28rem; color: #0f172a; margin-bottom: 6px; }
    .panel p.sub { font-size: 0.88rem; color: #64748b; margin-bottom: 16px; }
    form { display: flex; flex-direction: column; gap: 10px; }
    label.field-label {
      font-size: 0.82rem;
      font-weight: 700;
      color: #475569;
      margin-top: 2px;
    }
    input, textarea {
      width: 100%;
      padding: 10px 12px;
      border: 1px solid #cbd5e1;
      border-radius: 8px;
      font-family: inherit;
      font-size: 0.94rem;
    }
    .status-msg {
      font-size: 0.88rem;
      font-weight: 600;
      color: #0369a1;
      min-height: 20px;
    }
    .item-list { display: flex; flex-direction: column; gap: 14px; }
    .admin-row {
      background: #ffffff;
      border: 1px solid #e2e8f0;
      border-radius: 12px;
      padding: 16px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 14px;
      flex-wrap: wrap;
    }
    .row-left { display: flex; align-items: center; gap: 14px; flex: 1; min-width: 220px; }
    .thumb {
      width: 56px;
      height: 74px;
      border-radius: 8px;
      object-fit: cover;
      background: linear-gradient(135deg, #bae6fd, #fbcfe8);
      flex-shrink: 0;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 0.7rem;
      font-weight: 700;
      color: #475569;
      text-align: center;
      padding: 4px;
    }
    .row-info h3 { font-size: 1.05rem; color: #0f172a; margin-bottom: 2px; }
    .row-info p { font-size: 0.86rem; color: #64748b; }
    .row-meta { font-size: 0.8rem; color: #94a3b8; margin-top: 4px; }
    .row-message { font-size: 0.94rem; color: #1e293b; margin-top: 6px; }
    .row-actions { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
    .btn-edit {
      background: #e0f2fe;
      color: #0369a1;
      border: 1px solid #bae6fd;
      padding: 8px 14px;
      border-radius: 8px;
      font-size: 0.86rem;
      font-weight: 700;
      cursor: pointer;
    }
    .btn-edit:hover { background: #bae6fd; }
    .btn-delete {
      background: #e11d48;
      color: #ffffff;
      border: none;
      padding: 8px 14px;
      border-radius: 8px;
      font-size: 0.86rem;
      font-weight: 700;
      cursor: pointer;
    }
    .btn-delete:hover { background: #be123c; }
    .empty-msg { color: #64748b; font-size: 0.95rem; padding: 14px 0; }

    /* User Table */
    .table-wrap { overflow-x: auto; }
    table { width: 100%; border-collapse: collapse; background: #ffffff; border-radius: 12px; overflow: hidden; }
    th, td { padding: 12px 14px; text-align: left; border-bottom: 1px solid #e2e8f0; font-size: 0.9rem; }
    th { background: #f8fafc; color: #334155; font-weight: 700; }

    /* Edit Modal */
    .modal-backdrop {
      display: none;
      position: fixed;
      inset: 0;
      background: rgba(15, 23, 42, 0.5);
      align-items: center;
      justify-content: center;
      z-index: 100;
      padding: 16px;
    }
    .modal-backdrop.open { display: flex; }
    .modal {
      background: #ffffff;
      border-radius: 16px;
      padding: 24px;
      width: 100%;
      max-width: 460px;
      max-height: 92vh;
      overflow-y: auto;
      box-shadow: 0 20px 40px rgba(0, 0, 0, 0.22);
    }
    .modal h2 { font-size: 1.28rem; color: #0f172a; margin-bottom: 6px; }
    .modal-buttons { display: flex; gap: 10px; margin-top: 8px; }
    .modal-buttons button { flex: 1; }
  </style>
</head>
<body>
  <header>
    <nav>
      <a href="/admin" class="logo">Library Admin Dashboard</a>
      <div class="nav-right">
        <span class="admin-tag">Owner Only</span>
        <a href="/" class="btn-outline">User Library</a>
        <a href="/admin/logout" class="btn-gradient">Logout</a>
      </div>
    </nav>
  </header>

  <div class="dash-wrap">
    <div class="dash-tabs">
      <button type="button" class="dash-tab active" onclick="showSection('books', this)">Manage Books (__BOOK_COUNT__)</button>
      <button type="button" class="dash-tab" onclick="showSection('users', this)">User Logins (__USER_COUNT__)</button>
      <button type="button" class="dash-tab" onclick="showSection('comments', this)">Book Comments (__COMMENT_COUNT__)</button>
      <button type="button" class="dash-tab" onclick="showSection('feedback', this)">Website Feedback (__FEEDBACK_COUNT__)</button>
    </div>

    <!-- Section 1: Add, Edit, Cover Photo & Remove Books -->
    <section class="dash-section active" id="sec-books">
      <div class="books-layout">
        <div class="panel">
          <h2>Add New Free Book</h2>
          <p class="sub">Only admin can upload PDFs and book cover photos.</p>
          <form id="uploadForm">
            <input type="text" id="bookTitle" placeholder="Book Title" required />
            <input type="text" id="bookAuthor" placeholder="Author Name" required />
            <input type="text" id="bookCategory" placeholder="Category (e.g., Classic, Notes)" required />
            <textarea id="bookDesc" rows="3" placeholder="Short description of the book..." required></textarea>
            <label class="field-label" for="bookCover">Book Cover Photo (Optional - PNG/JPG/WEBP)</label>
            <input type="file" id="bookCover" accept="image/png,image/jpeg,image/webp,image/gif" />
            <label class="field-label" for="bookFile">Book PDF File (Required)</label>
            <input type="file" id="bookFile" accept="application/pdf,.pdf" required />
            <button type="submit" class="btn-gradient">+ Upload Free Book</button>
            <div class="status-msg" id="uploadStatus"></div>
          </form>
        </div>

        <div class="panel">
          <h2>Library Books (__BOOK_COUNT__)</h2>
          <p class="sub">Edit details, update cover photo, preview PDF, or remove any book.</p>
          <div class="item-list">
            __ADMIN_BOOKS_HTML__
          </div>
        </div>
      </div>
    </section>

    <!-- Section 2: User Login Information (Admin Only) -->
    <section class="dash-section" id="sec-users">
      <div class="panel">
        <h2>User Login Information (__USER_COUNT__)</h2>
        <p class="sub">Records of users who signed up with Google (visible only to admin).</p>
        __ADMIN_USERS_HTML__
      </div>
    </section>

    <!-- Section 3: Book Comments (Admin Only) -->
    <section class="dash-section" id="sec-comments">
      <div class="panel">
        <h2>Book Comments (__COMMENT_COUNT__)</h2>
        <p class="sub">Private book comments submitted by signed-in users (visible only to admin).</p>
        <div class="item-list">
          __ADMIN_COMMENTS_HTML__
        </div>
      </div>
    </section>

    <!-- Section 4: Website Feedback (Admin Only) -->
    <section class="dash-section" id="sec-feedback">
      <div class="panel">
        <h2>Website Feedback (__FEEDBACK_COUNT__)</h2>
        <p class="sub">Private website ratings and feedback submitted by users (visible only to admin).</p>
        <div class="item-list">
          __ADMIN_FEEDBACK_HTML__
        </div>
      </div>
    </section>
  </div>

  <!-- Edit Book Modal (Admin Only) -->
  <div class="modal-backdrop" id="editModal">
    <div class="modal">
      <h2>Edit Book</h2>
      <p class="sub">Update book details, cover photo, or PDF file.</p>
      <form id="editForm">
        <input type="hidden" id="editBookId" />
        <label class="field-label" for="editTitle">Book Title</label>
        <input type="text" id="editTitle" required />
        <label class="field-label" for="editAuthor">Author Name</label>
        <input type="text" id="editAuthor" required />
        <label class="field-label" for="editCategory">Category</label>
        <input type="text" id="editCategory" required />
        <label class="field-label" for="editDesc">Description</label>
        <textarea id="editDesc" rows="3" required></textarea>
        <label class="field-label" for="editCover">New Cover Photo (Optional)</label>
        <input type="file" id="editCover" accept="image/png,image/jpeg,image/webp,image/gif" />
        <label class="field-label" for="editPdf">Replace PDF File (Optional)</label>
        <input type="file" id="editPdf" accept="application/pdf,.pdf" />
        <div class="modal-buttons">
          <button type="submit" class="btn-gradient">Save Changes</button>
          <button type="button" class="btn-outline" onclick="closeEditModal()">Cancel</button>
        </div>
        <div class="status-msg" id="editStatus"></div>
      </form>
    </div>
  </div>

  <footer>
    &copy; 2026 Free Digital Library &bull; Admin Dashboard
  </footer>

  <script>
    const ADMIN_BOOKS = __ADMIN_BOOKS_JSON__;

    function showSection(name, btn) {
      document.querySelectorAll(".dash-section").forEach((s) => s.classList.remove("active"));
      document.querySelectorAll(".dash-tab").forEach((t) => t.classList.remove("active"));
      document.getElementById("sec-" + name).classList.add("active");
      btn.classList.add("active");
    }

    function readFileAsBase64(file) {
      return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result.split(",")[1]);
        reader.onerror = () => reject(new Error("Could not read file."));
        reader.readAsDataURL(file);
      });
    }

    function openEditModal(bookId) {
      const book = ADMIN_BOOKS.find((b) => Number(b.id) === Number(bookId));
      if (!book) return;
      document.getElementById("editBookId").value = book.id;
      document.getElementById("editTitle").value = book.title || "";
      document.getElementById("editAuthor").value = book.author || "";
      document.getElementById("editCategory").value = book.category || "";
      document.getElementById("editDesc").value = book.description || "";
      document.getElementById("editCover").value = "";
      document.getElementById("editPdf").value = "";
      document.getElementById("editStatus").textContent = "";
      document.getElementById("editModal").classList.add("open");
    }

    function closeEditModal() {
      document.getElementById("editModal").classList.remove("open");
    }

    // Upload Book + Optional Cover Photo
    document.getElementById("uploadForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const status = document.getElementById("uploadStatus");
      const pdfFile = document.getElementById("bookFile").files[0];
      const coverFile = document.getElementById("bookCover").files[0];

      if (!pdfFile || !pdfFile.name.toLowerCase().endsWith(".pdf")) {
        status.style.color = "#e11d48";
        status.textContent = "Please select a valid PDF file.";
        return;
      }

      status.style.color = "#0369a1";
      status.textContent = "Uploading book...";

      try {
        const payload = {
          title: document.getElementById("bookTitle").value.trim(),
          author: document.getElementById("bookAuthor").value.trim(),
          category: document.getElementById("bookCategory").value.trim(),
          description: document.getElementById("bookDesc").value.trim(),
          filename: pdfFile.name,
          file_base64: await readFileAsBase64(pdfFile)
        };
        if (coverFile) {
          payload.cover_filename = coverFile.name;
          payload.cover_base64 = await readFileAsBase64(coverFile);
        }

        const res = await fetch("/api/upload", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify(payload)
        });
        const data = await res.json();
        if (res.ok) {
          status.textContent = "Book uploaded! Refreshing...";
          setTimeout(() => window.location.reload(), 500);
        } else {
          status.style.color = "#e11d48";
          status.textContent = data.error || "Upload failed.";
        }
      } catch (err) {
        status.style.color = "#e11d48";
        status.textContent = "Server error while uploading.";
      }
    });

    // Save Edited Book
    document.getElementById("editForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const status = document.getElementById("editStatus");
      const coverFile = document.getElementById("editCover").files[0];
      const pdfFile = document.getElementById("editPdf").files[0];

      status.style.color = "#0369a1";
      status.textContent = "Saving changes...";

      try {
        const payload = {
          id: Number(document.getElementById("editBookId").value),
          title: document.getElementById("editTitle").value.trim(),
          author: document.getElementById("editAuthor").value.trim(),
          category: document.getElementById("editCategory").value.trim(),
          description: document.getElementById("editDesc").value.trim()
        };
        if (coverFile) {
          payload.cover_filename = coverFile.name;
          payload.cover_base64 = await readFileAsBase64(coverFile);
        }
        if (pdfFile) {
          if (!pdfFile.name.toLowerCase().endsWith(".pdf")) {
            status.style.color = "#e11d48";
            status.textContent = "Replacement file must be a PDF.";
            return;
          }
          payload.filename = pdfFile.name;
          payload.file_base64 = await readFileAsBase64(pdfFile);
        }

        const res = await fetch("/api/edit", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify(payload)
        });
        const data = await res.json();
        if (res.ok) {
          status.style.color = "#15803d";
          status.textContent = "Book updated! Refreshing...";
          setTimeout(() => window.location.reload(), 500);
        } else {
          status.style.color = "#e11d48";
          status.textContent = data.error || "Could not update book.";
        }
      } catch (err) {
        status.style.color = "#e11d48";
        status.textContent = "Server error while updating book.";
      }
    });

    // Delete Book
    async function deleteBook(bookId, title) {
      if (!confirm('Remove "' + title + '" from the library?')) return;
      const res = await fetch("/api/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ id: Number(bookId) })
      });
      if (res.ok) window.location.reload();
      else alert("Could not remove book.");
    }

    // Delete Comment
    async function deleteComment(commentId) {
      if (!confirm("Delete this comment?")) return;
      const res = await fetch("/api/admin/delete-comment", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ id: Number(commentId) })
      });
      if (res.ok) window.location.reload();
    }

    // Delete Feedback
    async function deleteFeedback(feedbackId) {
      if (!confirm("Delete this feedback?")) return;
      const res = await fetch("/api/admin/delete-feedback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ id: Number(feedbackId) })
      });
      if (res.ok) window.location.reload();
    }
  </script>
</body>
</html>
"""


# ---------------- PAGE RENDERERS ----------------
GOOGLE_BTN_HTML = """
<button class="btn-google" id="googleSignUpBtn" type="button">
  <svg width="18" height="18" viewBox="0 0 48 48" aria-hidden="true">
    <path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"/>
    <path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"/>
    <path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"/>
    <path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"/>
  </svg>
  Sign up with Google
</button>
"""


def render_user_page(current_user=None, is_admin_logged_in=False, auth_required=False, open_admin_tab=False):
    books = load_json_list(BOOKS_FILE)
    is_logged_in = current_user is not None

    nav_parts = []
    if is_admin_logged_in:
        nav_parts.append('<a href="/admin" class="btn-outline">Admin Dashboard</a>')

    if is_logged_in:
        safe_name = html.escape(current_user["name"], quote=True)
        nav_parts.append(
            f'<div class="user-pill">'
            f'<span>Hi, {safe_name}</span>'
            f'<a href="/user/logout">Sign out</a>'
            f'</div>'
        )
        auth_notice_html = ""
    else:
        nav_parts.append(GOOGLE_BTN_HTML)
        auth_notice_html = (
            '<div class="auth-notice">'
            'Sign up with Google is necessary for read, download, or comment on books.'
            '</div>'
        )

    if not books:
        books_markup = (
            '<div class="empty-state">'
            '<h3>No books available right now</h3>'
            '<p>Please check back soon for new free books.</p>'
            '</div>'
        )
    else:
        cards = []
        for book in books:
            book_id = int(book.get("id", 0))
            title = html.escape(book.get("title", "Untitled"), quote=True)
            author = html.escape(book.get("author", "Unknown"), quote=True)
            category = html.escape(book.get("category", "Classic"), quote=True)
            desc = html.escape(book.get("description", ""), quote=True)
            url_filename = quote(book.get("filename", ""))
            cover_name = book.get("cover", "")

            if cover_name and os.path.isfile(os.path.join(COVER_DIR, os.path.basename(cover_name))):
                cover_html = f'<img src="/covers/{quote(os.path.basename(cover_name))}" alt="{title} cover" />'
            else:
                cover_html = (
                    f'<div class="cover-placeholder">'
                    f'<div class="cover-title">{title}</div>'
                    f'<div class="cover-author">{author}</div>'
                    f'</div>'
                )

            if is_logged_in:
                status_badge = '<span class="badge free">FREE PDF</span>'
                actions_html = f"""
                <div class="card-actions">
                  <a class="btn-download" href="/download/{url_filename}">Download PDF</a>
                  <a class="btn-read" href="/preview/{url_filename}" target="_blank">Read Online</a>
                </div>
                """
            else:
                status_badge = '<span class="badge lock">SIGN UP REQUIRED</span>'
                actions_html = """
                <div class="card-actions">
                  <button type="button" class="btn-download btn-locked-action">Download PDF</button>
                  <button type="button" class="btn-read btn-locked-action">Read Online</button>
                </div>
                """

            cards.append(f"""
            <article class="book-card">
              <div class="cover-wrap">{cover_html}</div>
              <div class="book-body">
                <div class="badge-row">
                  {status_badge}
                  <span class="badge cat">{category}</span>
                </div>
                <h3>{title}</h3>
                <p class="author">By {author}</p>
                <p class="desc">{desc}</p>
                {actions_html}
                <button type="button" class="btn-comment" data-id="{book_id}" data-title="{title}">
                  Leave a Comment for Admin
                </button>
              </div>
            </article>
            """)
        books_markup = "\n".join(cards)

    google_script = (
        '<script src="https://accounts.google.com/gsi/client" async defer></script>'
        if GOOGLE_CLIENT_ID
        else ""
    )
    google_subtext = (
        "Sign in securely with your Google account to unlock all free books."
        if GOOGLE_CLIENT_ID
        else "Demo Mode: Enter your name and Gmail to sign up and unlock all free books."
    )
    demo_form_style = "display:none;" if GOOGLE_CLIENT_ID else ""

    page = USER_TEMPLATE
    page = page.replace("__COMMON_CSS__", COMMON_CSS)
    page = page.replace("__GOOGLE_SCRIPT__", google_script)
    page = page.replace("__NAV_AUTH_HTML__", "\n".join(nav_parts))
    page = page.replace("__AUTH_NOTICE_HTML__", auth_notice_html)
    page = page.replace("__BOOK_COUNT__", str(len(books)))
    page = page.replace("__BOOKS_HTML__", books_markup)
    page = page.replace("__GOOGLE_SUBTEXT__", google_subtext)
    page = page.replace("__DEMO_FORM_STYLE__", demo_form_style)
    page = page.replace("__GOOGLE_CLIENT_ID__", html.escape(GOOGLE_CLIENT_ID, quote=True))
    page = page.replace("__AUTH_REQUIRED_FLAG__", "1" if (auth_required and not is_logged_in) else "0")
    page = page.replace("__OPEN_ADMIN_TAB__", "1" if (open_admin_tab and not is_admin_logged_in) else "0")
    page = page.replace("__IS_USER_LOGGED_IN__", "true" if is_logged_in else "false")
    return page


def render_admin_dashboard():
    books = load_json_list(BOOKS_FILE)
    users = load_json_list(USERS_FILE)
    comments = load_json_list(COMMENTS_FILE)
    feedbacks = load_json_list(FEEDBACK_FILE)

    # 1. Books List
    if not books:
        books_html = '<p class="empty-msg">No books in the library yet. Use the form on the left to add one.</p>'
    else:
        rows = []
        for book in books:
            book_id = int(book.get("id", 0))
            title = html.escape(book.get("title", "Untitled"), quote=True)
            author = html.escape(book.get("author", "Unknown"), quote=True)
            category = html.escape(book.get("category", "Classic"), quote=True)
            url_filename = quote(book.get("filename", ""))
            cover_name = book.get("cover", "")

            if cover_name and os.path.isfile(os.path.join(COVER_DIR, os.path.basename(cover_name))):
                thumb_html = f'<img class="thumb" src="/covers/{quote(os.path.basename(cover_name))}" alt="Cover" />'
            else:
                thumb_html = '<div class="thumb">No Cover</div>'

            safe_js_title = json.dumps(book.get("title", "Untitled")).replace('"', "&quot;")
            rows.append(f"""
            <div class="admin-row">
              <div class="row-left">
                {thumb_html}
                <div class="row-info">
                  <span class="badge cat">{category}</span>
                  <h3>{title}</h3>
                  <p>By {author}</p>
                </div>
              </div>
              <div class="row-actions">
                <a class="btn-outline" href="/admin/preview/{url_filename}" target="_blank">View PDF</a>
                <button type="button" class="btn-edit" onclick="openEditModal({book_id})">Edit</button>
                <button type="button" class="btn-delete" onclick="deleteBook({book_id}, {safe_js_title})">Remove</button>
              </div>
            </div>
            """)
        books_html = "\n".join(rows)

    # 2. User Logins Table (Admin Only)
    if not users:
        users_html = '<p class="empty-msg">No users have signed up yet.</p>'
    else:
        u_rows = []
        for u in users:
            u_rows.append(
                f"<tr>"
                f"<td><strong>{html.escape(str(u.get('name', '')))}</strong></td>"
                f"<td>{html.escape(str(u.get('email', '')))}</td>"
                f"<td>{int(u.get('login_count', 1))}</td>"
                f"<td>{html.escape(str(u.get('last_login', '')))}</td>"
                f"</tr>"
            )
        users_html = (
            '<div class="table-wrap"><table>'
            '<thead><tr><th>Name</th><th>Email</th><th>Logins</th><th>Last Login</th></tr></thead>'
            f'<tbody>{"".join(u_rows)}</tbody>'
            '</table></div>'
        )

    # 3. Book Comments List (Admin Only)
    if not comments:
        comments_html = '<p class="empty-msg">No book comments submitted yet.</p>'
    else:
        c_rows = []
        for c in comments:
            cid = int(c.get("id", 0))
            c_rows.append(f"""
            <div class="admin-row">
              <div class="row-info">
                <span class="badge free">{html.escape(str(c.get("book_title", "Book")))}</span>
                <p class="row-message">{html.escape(str(c.get("comment", "")))}</p>
                <p class="row-meta">
                  By {html.escape(str(c.get("user_name", "")))} ({html.escape(str(c.get("user_email", "")))})
                  &bull; {html.escape(str(c.get("created_at", "")))}
                </p>
              </div>
              <div class="row-actions">
                <button type="button" class="btn-delete" onclick="deleteComment({cid})">Delete</button>
              </div>
            </div>
            """)
        comments_html = "\n".join(c_rows)

    # 4. Website Feedback List (Admin Only)
    if not feedbacks:
        feedback_html = '<p class="empty-msg">No website feedback submitted yet.</p>'
    else:
        f_rows = []
        for fb in feedbacks:
            fid = int(fb.get("id", 0))
            rating = int(fb.get("rating", 5))
            f_rows.append(f"""
            <div class="admin-row">
              <div class="row-info">
                <span class="badge cat">Rating: {rating} / 5</span>
                <p class="row-message">{html.escape(str(fb.get("message", "")))}</p>
                <p class="row-meta">
                  By {html.escape(str(fb.get("user_name", "")))} ({html.escape(str(fb.get("user_email", "")))})
                  &bull; {html.escape(str(fb.get("created_at", "")))}
                </p>
              </div>
              <div class="row-actions">
                <button type="button" class="btn-delete" onclick="deleteFeedback({fid})">Delete</button>
              </div>
            </div>
            """)
        feedback_html = "\n".join(f_rows)

    safe_books_json = (
        json.dumps(books)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )

    page = ADMIN_DASHBOARD_TEMPLATE
    page = page.replace("__COMMON_CSS__", COMMON_CSS)
    page = page.replace("__BOOK_COUNT__", str(len(books)))
    page = page.replace("__USER_COUNT__", str(len(users)))
    page = page.replace("__COMMENT_COUNT__", str(len(comments)))
    page = page.replace("__FEEDBACK_COUNT__", str(len(feedbacks)))
    page = page.replace("__ADMIN_BOOKS_HTML__", books_html)
    page = page.replace("__ADMIN_USERS_HTML__", users_html)
    page = page.replace("__ADMIN_COMMENTS_HTML__", comments_html)
    page = page.replace("__ADMIN_FEEDBACK_HTML__", feedback_html)
    page = page.replace("__ADMIN_BOOKS_JSON__", safe_books_json)
    return page


# ---------------- PYTHON HTTP SERVER ----------------
class LibraryHandler(BaseHTTPRequestHandler):
    def send_no_cache_headers(self):
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")

    def get_cookie(self, name):
        cookie_header = self.headers.get("Cookie", "")
        if not cookie_header:
            return None
        cookie = SimpleCookie()
        try:
            cookie.load(cookie_header)
        except Exception:
            return None
        if name in cookie:
            return cookie[name].value
        return None

    def is_admin(self):
        token = self.get_cookie("admin_session")
        return bool(token and token in ADMIN_SESSIONS)

    def get_current_user(self):
        token = self.get_cookie("user_session")
        if token and token in USER_SESSIONS:
            return USER_SESSIONS[token]
        return None

    def send_html(self, html_text, status_code=200):
        body = html_text.encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_no_cache_headers()
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, status_code, payload, extra_headers=None):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_no_cache_headers()
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def serve_pdf(self, raw_name, is_download):
        safe_name = os.path.basename(raw_name)
        file_path = os.path.join(PDF_DIR, safe_name)

        if os.path.isfile(file_path) and safe_name.lower().endswith(".pdf"):
            with open(file_path, "rb") as f:
                pdf_data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            disposition = "attachment" if is_download else "inline"
            self.send_header(
                "Content-Disposition", f'{disposition}; filename="{safe_name}"'
            )
            self.send_header("Content-Length", str(len(pdf_data)))
            self.send_no_cache_headers()
            self.end_headers()
            self.wfile.write(pdf_data)
        else:
            self.send_error(404, "PDF book not found")

    def read_json_body(self, max_bytes=32 * 1024 * 1024):
        try:
            content_length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            return None, (400, "Invalid Content-Length.")
        if content_length <= 0:
            return None, (400, "Empty request body.")
        if content_length > max_bytes:
            return None, (413, "Upload payload is too large.")
        try:
            raw = self.rfile.read(content_length)
            return json.loads(raw.decode("utf-8")), None
        except Exception:
            return None, (400, "Invalid JSON data.")

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_no_cache_headers()
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)

        # User Library Homepage
        if path in ("/", "/index.html", "/home"):
            auth_required = "auth=required" in parsed.query
            open_admin_tab = "login=admin" in parsed.query
            self.send_html(
                render_user_page(
                    current_user=self.get_current_user(),
                    is_admin_logged_in=self.is_admin(),
                    auth_required=auth_required,
                    open_admin_tab=open_admin_tab,
                )
            )
            return

        # Book Cover Images
        if path.startswith("/covers/"):
            safe_name = os.path.basename(path.split("/", 2)[2])
            ext = os.path.splitext(safe_name)[1].lower()
            file_path = os.path.join(COVER_DIR, safe_name)
            if ext in ALLOWED_IMAGE_TYPES and os.path.isfile(file_path):
                with open(file_path, "rb") as f:
                    img_bytes = f.read()
                self.send_response(200)
                self.send_header("Content-Type", ALLOWED_IMAGE_TYPES[ext])
                self.send_header("Content-Length", str(len(img_bytes)))
                self.end_headers()
                self.wfile.write(img_bytes)
            else:
                self.send_error(404, "Cover image not found")
            return

        # User Logout
        if path == "/user/logout":
            token = self.get_cookie("user_session")
            if token in USER_SESSIONS:
                USER_SESSIONS.pop(token, None)
            self.send_response(302)
            self.send_header(
                "Set-Cookie",
                "user_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax",
            )
            self.send_no_cache_headers()
            self.send_header("Location", "/")
            self.end_headers()
            return

        # Admin Dashboard (Owner Only)
        if path in ("/admin", "/admin/"):
            if self.is_admin():
                self.send_html(render_admin_dashboard())
            else:
                self.send_response(302)
                self.send_no_cache_headers()
                self.send_header("Location", "/?login=admin")
                self.end_headers()
            return

        # Admin Logout
        if path == "/admin/logout":
            token = self.get_cookie("admin_session")
            if token in ADMIN_SESSIONS:
                ADMIN_SESSIONS.discard(token)
            self.send_response(302)
            self.send_header(
                "Set-Cookie",
                "admin_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax",
            )
            self.send_no_cache_headers()
            self.send_header("Location", "/")
            self.end_headers()
            return

        # Admin-Only PDF Preview
        if path.startswith("/admin/preview/"):
            if not self.is_admin():
                self.send_response(302)
                self.send_no_cache_headers()
                self.send_header("Location", "/?login=admin")
                self.end_headers()
                return
            raw_name = path.split("/", 3)[3]
            self.serve_pdf(raw_name, is_download=False)
            return

        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return

        # STRICTLY PROTECTED User PDF Download / Read Online (Google Sign-Up Required)
        if path.startswith("/download/") or path.startswith("/preview/"):
            if not self.get_current_user():
                self.send_response(302)
                self.send_no_cache_headers()
                self.send_header("Location", "/?auth=required")
                self.end_headers()
                return
            is_download = path.startswith("/download/")
            raw_name = path.split("/", 2)[2]
            self.serve_pdf(raw_name, is_download=is_download)
            return

        self.send_error(404, "Page not found")

    def do_POST(self):
        path = urlparse(self.path).path

        # User Google Sign-Up API (Saves login info for Admin)
        if path == "/api/user/google-login":
            data, err = self.read_json_body(max_bytes=1024 * 32)
            if err:
                self.send_json(err[0], {"error": err[1]})
                return

            name = ""
            email = ""
            if GOOGLE_CLIENT_ID and data.get("credential"):
                try:
                    parts = str(data["credential"]).split(".")
                    if len(parts) != 3:
                        raise ValueError("Invalid token")
                    payload_b64 = parts[1] + "=" * (-len(parts[1]) % 4)
                    payload = json.loads(base64.urlsafe_b64decode(payload_b64).decode("utf-8"))
                    name = str(payload.get("name", "")).strip()
                    email = str(payload.get("email", "")).strip()
                except Exception:
                    self.send_json(400, {"error": "Invalid Google credential."})
                    return
            else:
                name = str(data.get("name", "")).strip()
                email = str(data.get("email", "")).strip()

            if not name or "@" not in email or "." not in email.split("@")[-1]:
                self.send_json(400, {"error": "Please enter a valid name and email address."})
                return

            record_user_login(name, email)
            token = secrets.token_hex(32)
            USER_SESSIONS[token] = {"name": name, "email": email}
            cookie_val = f"user_session={token}; Path=/; HttpOnly; SameSite=Lax"
            self.send_json(200, {"status": "ok"}, extra_headers=[("Set-Cookie", cookie_val)])
            return

        # User Book Comment API (Stored privately for Admin only)
        if path == "/api/comment":
            user = self.get_current_user()
            if not user:
                self.send_json(401, {"error": "Please sign up with Google first."})
                return

            data, err = self.read_json_body(max_bytes=1024 * 32)
            if err:
                self.send_json(err[0], {"error": err[1]})
                return

            book_id = data.get("book_id")
            comment_text = str(data.get("comment", "")).strip()
            if not comment_text:
                self.send_json(400, {"error": "Please write a comment before submitting."})
                return

            books = load_json_list(BOOKS_FILE)
            matched = next((b for b in books if b.get("id") == book_id), None)
            if not matched:
                self.send_json(404, {"error": "Book not found."})
                return

            comments = load_json_list(COMMENTS_FILE)
            next_id = max((int(c.get("id", 0)) for c in comments), default=0) + 1
            comments.insert(
                0,
                {
                    "id": next_id,
                    "book_id": book_id,
                    "book_title": matched.get("title", "Untitled"),
                    "user_name": user["name"],
                    "user_email": user["email"],
                    "comment": comment_text,
                    "created_at": now_str(),
                },
            )
            save_json_list(COMMENTS_FILE, comments)
            self.send_json(200, {"status": "ok"})
            return

        # User Website Feedback API (Stored privately for Admin only)
        if path == "/api/feedback":
            user = self.get_current_user()
            if not user:
                self.send_json(401, {"error": "Please sign up with Google first."})
                return

            data, err = self.read_json_body(max_bytes=1024 * 32)
            if err:
                self.send_json(err[0], {"error": err[1]})
                return

            try:
                rating = max(1, min(5, int(data.get("rating", 5))))
            except (TypeError, ValueError):
                rating = 5

            message = str(data.get("message", "")).strip()
            if not message:
                self.send_json(400, {"error": "Please write your feedback message."})
                return

            feedbacks = load_json_list(FEEDBACK_FILE)
            next_id = max((int(f.get("id", 0)) for f in feedbacks), default=0) + 1
            feedbacks.insert(
                0,
                {
                    "id": next_id,
                    "user_name": user["name"],
                    "user_email": user["email"],
                    "rating": rating,
                    "message": message,
                    "created_at": now_str(),
                },
            )
            save_json_list(FEEDBACK_FILE, feedbacks)
            self.send_json(200, {"status": "ok"})
            return

        # Admin Login API
        if path == "/api/admin/login":
            data, err = self.read_json_body(max_bytes=1024 * 16)
            if err:
                self.send_json(err[0], {"error": err[1]})
                return

            username = str(data.get("username", ""))
            password = str(data.get("password", ""))
            valid_user = hmac.compare_digest(username, ADMIN_USERNAME)
            valid_pass = hmac.compare_digest(password, ADMIN_PASSWORD)

            if not (valid_user and valid_pass):
                self.send_json(401, {"error": "Invalid username or password."})
                return

            token = secrets.token_hex(32)
            ADMIN_SESSIONS.add(token)
            cookie_val = f"admin_session={token}; Path=/; HttpOnly; SameSite=Lax"
            self.send_json(200, {"status": "ok"}, extra_headers=[("Set-Cookie", cookie_val)])
            return

        # Admin-Only Upload Book + Optional Cover Photo
        if path == "/api/upload":
            if not self.is_admin():
                self.send_json(401, {"error": "Admin login required."})
                return

            data, err = self.read_json_body()
            if err:
                self.send_json(err[0], {"error": err[1]})
                return

            title = str(data.get("title", "")).strip()
            author = str(data.get("author", "")).strip()
            category = str(data.get("category", "General")).strip()
            description = str(data.get("description", "")).strip()
            orig_name = str(data.get("filename", "book.pdf"))
            file_b64 = str(data.get("file_base64", ""))

            if not (title and author and description and file_b64):
                self.send_json(400, {"error": "Please fill in all required fields."})
                return

            cover_filename = ""
            if data.get("cover_base64"):
                cover_filename, cover_err = validate_and_save_cover(
                    data.get("cover_filename", ""), data.get("cover_base64", "")
                )
                if cover_err:
                    self.send_json(400, {"error": cover_err})
                    return

            pdf_filename, pdf_err = validate_and_save_pdf(orig_name, file_b64)
            if pdf_err:
                self.send_json(400, {"error": pdf_err})
                return

            books = load_json_list(BOOKS_FILE)
            next_id = max((int(b.get("id", 0)) for b in books), default=0) + 1
            books.insert(
                0,
                {
                    "id": next_id,
                    "title": title,
                    "author": author,
                    "category": category,
                    "description": description,
                    "filename": pdf_filename,
                    "cover": cover_filename,
                },
            )
            save_json_list(BOOKS_FILE, books)
            self.send_json(200, {"status": "ok"})
            return

        # Admin-Only Edit Book (Title, Author, Category, Description, Cover, PDF)
        if path == "/api/edit":
            if not self.is_admin():
                self.send_json(401, {"error": "Admin login required."})
                return

            data, err = self.read_json_body()
            if err:
                self.send_json(err[0], {"error": err[1]})
                return

            target_id = data.get("id")
            title = str(data.get("title", "")).strip()
            author = str(data.get("author", "")).strip()
            category = str(data.get("category", "General")).strip()
            description = str(data.get("description", "")).strip()

            if not (title and author and description):
                self.send_json(400, {"error": "Title, author, and description are required."})
                return

            books = load_json_list(BOOKS_FILE)
            target_book = next((b for b in books if b.get("id") == target_id), None)
            if not target_book:
                self.send_json(404, {"error": "Book not found."})
                return

            if data.get("cover_base64"):
                new_cover, cover_err = validate_and_save_cover(
                    data.get("cover_filename", ""), data.get("cover_base64", "")
                )
                if cover_err:
                    self.send_json(400, {"error": cover_err})
                    return
                old_cover = os.path.basename(target_book.get("cover", ""))
                target_book["cover"] = new_cover
                if old_cover and not any(b.get("cover") == old_cover for b in books):
                    old_path = os.path.join(COVER_DIR, old_cover)
                    if os.path.isfile(old_path):
                        try:
                            os.remove(old_path)
                        except OSError:
                            pass

            if data.get("file_base64"):
                new_pdf, pdf_err = validate_and_save_pdf(
                    data.get("filename", "book.pdf"), data.get("file_base64", "")
                )
                if pdf_err:
                    self.send_json(400, {"error": pdf_err})
                    return
                old_pdf = os.path.basename(target_book.get("filename", ""))
                target_book["filename"] = new_pdf
                if old_pdf and not any(b.get("filename") == old_pdf for b in books):
                    old_path = os.path.join(PDF_DIR, old_pdf)
                    if os.path.isfile(old_path):
                        try:
                            os.remove(old_path)
                        except OSError:
                            pass

            target_book["title"] = title
            target_book["author"] = author
            target_book["category"] = category
            target_book["description"] = description
            save_json_list(BOOKS_FILE, books)
            self.send_json(200, {"status": "ok"})
            return

        # Admin-Only Delete Book
        if path == "/api/delete":
            if not self.is_admin():
                self.send_json(401, {"error": "Admin login required."})
                return

            data, err = self.read_json_body(max_bytes=1024 * 16)
            if err:
                self.send_json(err[0], {"error": err[1]})
                return

            target_id = data.get("id")
            books = load_json_list(BOOKS_FILE)
            target_book = None
            remaining = []

            for book in books:
                if book.get("id") == target_id and target_book is None:
                    target_book = book
                else:
                    remaining.append(book)

            if target_book is None:
                self.send_json(404, {"error": "Book not found."})
                return

            save_json_list(BOOKS_FILE, remaining)

            pdf_name = os.path.basename(target_book.get("filename", ""))
            if pdf_name and not any(b.get("filename") == pdf_name for b in remaining):
                p = os.path.join(PDF_DIR, pdf_name)
                if os.path.isfile(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass

            cover_name = os.path.basename(target_book.get("cover", ""))
            if cover_name and not any(b.get("cover") == cover_name for b in remaining):
                c = os.path.join(COVER_DIR, cover_name)
                if os.path.isfile(c):
                    try:
                        os.remove(c)
                    except OSError:
                        pass

            self.send_json(200, {"status": "ok"})
            return

        # Admin-Only Delete Comment
        if path == "/api/admin/delete-comment":
            if not self.is_admin():
                self.send_json(401, {"error": "Admin login required."})
                return
            data, err = self.read_json_body(max_bytes=1024 * 16)
            if err:
                self.send_json(err[0], {"error": err[1]})
                return
            cid = data.get("id")
            comments = [c for c in load_json_list(COMMENTS_FILE) if c.get("id") != cid]
            save_json_list(COMMENTS_FILE, comments)
            self.send_json(200, {"status": "ok"})
            return

        # Admin-Only Delete Feedback
        if path == "/api/admin/delete-feedback":
            if not self.is_admin():
                self.send_json(401, {"error": "Admin login required."})
                return
            data, err = self.read_json_body(max_bytes=1024 * 16)
            if err:
                self.send_json(err[0], {"error": err[1]})
                return
            fid = data.get("id")
            feedbacks = [f for f in load_json_list(FEEDBACK_FILE) if f.get("id") != fid]
            save_json_list(FEEDBACK_FILE, feedbacks)
            self.send_json(200, {"status": "ok"})
            return

        self.send_error(404, "Not found")


if __name__ == "__main__":
    init_library()
    port = DEFAULT_PORT if IS_CLOUD else find_free_port(DEFAULT_PORT)
    server = ReusableServer((HOST, port), LibraryHandler)
    free_book_library_port = server.server_address[1]
    user_url = (
        f"http://{HOST}:{free_book_library_port}/"
        if IS_CLOUD
        else f"http://localhost:{free_book_library_port}/"
    )

    print("=" * 58)
    print(f"Free Digital Library URL : {user_url}")
    print(f"Admin Username           : {ADMIN_USERNAME}")
    print(f"Admin Password           : {ADMIN_PASSWORD}")
    print("Admin login is inside the 'Sign up with Google' popup.")
    print("Press Ctrl + C to stop the server.")
    print("=" * 58)

    if not IS_CLOUD:
        threading.Timer(1.0, lambda: webbrowser.open(user_url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")
        server.server_close()
