#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os, re, time, json, ssl, csv, threading
import email, imaplib, smtplib
from datetime import datetime
from email.message import EmailMessage
from email.header import decode_header
from email.utils import parseaddr, formatdate, make_msgid

import tkinter as tk
from tkinter import ttk, messagebox

# ============================================================
# CONFIG (ENV)
# ============================================================

# UPS mailbox (source)
UPS_IMAP_HOST = os.getenv("UPS_IMAP_HOST", "imap.gmail.com")
UPS_IMAP_PORT = int(os.getenv("UPS_IMAP_PORT", "993"))
UPS_IMAP_USER = os.getenv("UPS_IMAP_USER", "")
UPS_IMAP_PASS = os.getenv("UPS_IMAP_PASS", "")
UPS_IMAP_FOLDER = os.getenv("UPS_IMAP_FOLDER", "INBOX")

# OPS mailbox (destination + where we wait for manual reply)
OPS_IMAP_HOST = os.getenv("OPS_IMAP_HOST", "imap.gmail.com")
OPS_IMAP_PORT = int(os.getenv("OPS_IMAP_PORT", "993"))
OPS_IMAP_USER = os.getenv("OPS_IMAP_USER", "")
OPS_IMAP_PASS = os.getenv("OPS_IMAP_PASS", "")
OPS_IMAP_FOLDER = os.getenv("OPS_IMAP_FOLDER", "INBOX")

# SMTP (sent from OPS to forward + reply UPS)
SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "465"))  # 465 SSL or 587 STARTTLS
SMTP_USER = os.getenv("SMTP_USER", OPS_IMAP_USER)
SMTP_PASS = os.getenv("SMTP_PASS", OPS_IMAP_PASS)

FORWARD_TO = os.getenv("FORWARD_TO", OPS_IMAP_USER)

# Only accept the manual reply from this sender (your shipping team / you)
MANUAL_REPLY_FROM = os.getenv("MANUAL_REPLY_FROM", "valentinbriand9@gmail.com").strip().lower()

# How to detect UPS mails: From filter + keywords list (| separated)
UPS_FROM_FILTER = os.getenv("UPS_FROM_FILTER", "@ups").strip().lower()
# Example: "@ups.com" (strict) or "ups" (looser)

UPS_KEYWORDS = os.getenv(
    "UPS_KEYWORDS",
    "Entered into the UPS processing system|Please confirm if the package was actually shipped"
).split("|")
UPS_KEYWORDS = [k.strip().lower() for k in UPS_KEYWORDS if k.strip()]

POLL_SECONDS = int(os.getenv("POLL_SECONDS", "15"))
MARK_AS_SEEN = os.getenv("MARK_AS_SEEN", "true").lower() in ("1", "true", "yes", "y")

STATE_PATH = os.getenv("STATE_PATH", "state.json")
CSV_LOG_PATH = os.getenv("CSV_LOG_PATH", "workflow_log.csv")

BOOTSTRAP_SKIP_HISTORY = os.getenv("BOOTSTRAP_SKIP_HISTORY", "1").lower() in ("1", "true", "yes", "y")
USE_CERTIFI = os.getenv("USE_CERTIFI", "1").lower() in ("1", "true", "yes", "y")
INSECURE_SSL = os.getenv("INSECURE_SSL", "0").lower() in ("1", "true", "yes", "y")

# If your manual reply is usually a “reply” that quotes old content,
# the bot will extract plain text body and send it back. You can also add a prefix.
UPS_REPLY_PREFIX = os.getenv("UPS_REPLY_PREFIX", "").strip()


# ============================================================
# REGEX
# ============================================================
UPS_1Z_RE = re.compile(r"\b1Z[0-9A-Z]{16}\b")
GEN_TRACK_RE = re.compile(r"\b([A-Z0-9]{10,30})\b")


# ============================================================
# RUNTIME
# ============================================================
LOCK = threading.Lock()
STOP_EVENT = threading.Event()

RUNTIME = {
    "running": False,
    "started_at": None,
    "last_tick": None,
    "last_error": "",
    "forwarded": 0,
    "waiting": 0,
    "replied_ups": 0,
    "skipped_no_tracking": 0,
    "skipped_not_ups": 0,
}


# ============================================================
# SSL context
# ============================================================
def build_ssl_context() -> ssl.SSLContext:
    if INSECURE_SSL:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    if USE_CERTIFI:
        try:
            import certifi
            return ssl.create_default_context(cafile=certifi.where())
        except Exception:
            return ssl.create_default_context()
    return ssl.create_default_context()

SSL_CONTEXT = build_ssl_context()


# ============================================================
# Robust MIME decoding (fix unknown-8bit)
# ============================================================
def normalize_charset(cs):
    if not cs:
        return "utf-8"
    cs = cs.strip().lower()
    if cs in ("unknown-8bit", "unknown", "x-unknown"):
        return "utf-8"
    return cs

def safe_decode_bytes(b: bytes, charset):
    cs = normalize_charset(charset)
    try:
        return b.decode(cs, errors="replace")
    except LookupError:
        return b.decode("utf-8", errors="replace")

def decode_mime_words(s: str) -> str:
    if not s:
        return ""
    parts = decode_header(s)
    out = []
    for text, enc in parts:
        if isinstance(text, bytes):
            out.append(safe_decode_bytes(text, enc))
        else:
            out.append(text)
    return "".join(out)

def get_text_body(msg: email.message.Message, max_chars=40000) -> str:
    chunks = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition") or "")
            if "attachment" in disp.lower():
                continue
            if ctype in ("text/plain", "text/html"):
                payload = part.get_payload(decode=True)
                if not payload:
                    continue
                text = safe_decode_bytes(payload, part.get_content_charset())
                chunks.append((ctype, text))
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            text = safe_decode_bytes(payload, msg.get_content_charset())
            chunks.append((msg.get_content_type(), text))

    plain = [c for t, c in chunks if t == "text/plain"]
    if plain:
        return "\n".join(plain)[:max_chars]

    html = [c for t, c in chunks if t == "text/html"]
    if html:
        text = "\n".join(html)
        text = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", text, flags=re.S | re.I)
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"\s+", " ", text)
        return text[:max_chars]

    return ""


# ============================================================
# CSV log
# ============================================================
CSV_HEADERS = ["ts", "event", "tracking", "details"]

def csv_log(event: str, tracking: str = "", details: str = ""):
    file_exists = os.path.exists(CSV_LOG_PATH)
    with open(CSV_LOG_PATH, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if not file_exists:
            w.writerow(CSV_HEADERS)
        w.writerow([datetime.now().strftime("%Y-%m-%d %H:%M:%S"), event, tracking, details])


# ============================================================
# state.json
# ============================================================
def load_state():
    if os.path.exists(STATE_PATH):
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as f:
                s = json.load(f)
                s.setdefault("ups_last_uid", 0)
                s.setdefault("ops_last_uid", 0)
                s.setdefault("items", {})
                return s
        except Exception:
            pass
    return {"ups_last_uid": 0, "ops_last_uid": 0, "items": {}}

def save_state(state):
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


# ============================================================
# IMAP / SMTP helpers
# ============================================================
def imap_connect(host, port, user, password, folder):
    imap = imaplib.IMAP4_SSL(host, port, ssl_context=SSL_CONTEXT)
    imap.login(user, password)
    st, _ = imap.select(folder)
    if st != "OK":
        raise RuntimeError(f"Cannot select {folder}")
    return imap

def imap_refresh(imap, folder):
    imap.noop()
    st, _ = imap.select(folder)
    if st != "OK":
        raise RuntimeError(f"Cannot re-select {folder}")

def imap_uid_search(imap, query: str):
    st, data = imap.uid("search", None, query)
    if st != "OK":
        return []
    return [u.decode("utf-8") for u in data[0].split()]

def imap_uid_fetch_rfc822(imap, uid: str):
    st, data = imap.uid("fetch", uid, "(RFC822)")
    if st != "OK" or not data or not data[0]:
        return None
    return email.message_from_bytes(data[0][1])

def imap_uid_mark_seen(imap, uid: str):
    imap.uid("store", uid, "+FLAGS", "(\\Seen)")

def smtp_send(msg: EmailMessage):
    if SMTP_PORT == 465:
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=SSL_CONTEXT) as s:
            s.login(SMTP_USER, SMTP_PASS)
            s.send_message(msg)
    else:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as s:
            s.ehlo()
            s.starttls(context=SSL_CONTEXT)
            s.ehlo()
            s.login(SMTP_USER, SMTP_PASS)
            s.send_message(msg)


# ============================================================
# Workflow logic
# ============================================================
def extract_tracking(text: str):
    if not text:
        return None
    m = UPS_1Z_RE.search(text)
    if m:
        return m.group(0)
    for c in GEN_TRACK_RE.findall(text):
        # avoid too-short tokens
        if len(c) >= 12 and any(ch.isdigit() for ch in c):
            return c
    return None

def is_ups_and_has_keywords(from_hdr: str, subject: str, body: str) -> bool:
    fh = (from_hdr or "").lower()
    if UPS_FROM_FILTER and UPS_FROM_FILTER not in fh:
        return False

    merged = f"{subject}\n{body}"
    t = re.sub(r"\s+", " ", (merged or "")).strip().lower()

    # Must match at least one keyword
    return any(k in t for k in UPS_KEYWORDS)

def forward_to_ops(original_msg, ups_uid: str) -> str:
    subject = decode_mime_words(original_msg.get("Subject", ""))
    from_hdr = decode_mime_words(original_msg.get("From", ""))
    _, from_addr = parseaddr(from_hdr)
    body = get_text_body(original_msg)

    fwd = EmailMessage()
    fwd["From"] = SMTP_USER
    fwd["To"] = FORWARD_TO
    fwd["Date"] = formatdate(localtime=True)
    fwd["Message-ID"] = make_msgid(domain=None)
    fwd["Subject"] = f"FWD: {subject}"

    fwd.set_content(
        "Forwarded message (auto)\n"
        f"UPS UID: {ups_uid}\n"
        f"Original From: {from_addr}\n"
        f"Original Subject: {subject}\n\n"
        "----- ORIGINAL BODY -----\n"
        f"{body}\n"
    )

    smtp_send(fwd)
    return fwd["Subject"]

def reply_to_ups_threaded(ups_to: str, ups_subject: str, ups_message_id: str, ups_references: str, manual_body: str):
    msg = EmailMessage()
    msg["From"] = SMTP_USER   # from OPS mailbox
    msg["To"] = ups_to
    msg["Subject"] = "Re: " + (ups_subject or "").strip()
    msg["Date"] = formatdate(localtime=True)

    if ups_message_id:
        msg["In-Reply-To"] = ups_message_id
        refs = (ups_references or "").strip()
        if refs:
            msg["References"] = refs if ups_message_id in refs else f"{refs} {ups_message_id}".strip()
        else:
            msg["References"] = ups_message_id

    out_body = (UPS_REPLY_PREFIX + "\n\n" if UPS_REPLY_PREFIX else "") + (manual_body or "")
    msg.set_content(out_body)
    smtp_send(msg)

def bootstrap_last_uid(imap):
    uids = imap_uid_search(imap, "ALL")
    return int(uids[-1]) if uids else 0


# ============================================================
# Worker thread
# ============================================================
def worker_loop(ui_callback=None):
    with LOCK:
        RUNTIME["running"] = True
        RUNTIME["started_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        RUNTIME["last_error"] = ""

    csv_log("START", details="worker started")
    state = load_state()
    ups = ops = None

    while not STOP_EVENT.is_set():
        try:
            # connect
            if ups is None:
                ups = imap_connect(UPS_IMAP_HOST, UPS_IMAP_PORT, UPS_IMAP_USER, UPS_IMAP_PASS, UPS_IMAP_FOLDER)
                if state["ups_last_uid"] == 0 and BOOTSTRAP_SKIP_HISTORY:
                    state["ups_last_uid"] = bootstrap_last_uid(ups)
                    save_state(state)

            if ops is None:
                ops = imap_connect(OPS_IMAP_HOST, OPS_IMAP_PORT, OPS_IMAP_USER, OPS_IMAP_PASS, OPS_IMAP_FOLDER)
                if state["ops_last_uid"] == 0 and BOOTSTRAP_SKIP_HISTORY:
                    state["ops_last_uid"] = bootstrap_last_uid(ops)
                    save_state(state)

            imap_refresh(ups, UPS_IMAP_FOLDER)
            imap_refresh(ops, OPS_IMAP_FOLDER)
            state = load_state()

            # ------------------------------------------------------------
            # STEP 1: UPS mailbox -> forward if UPS+keywords
            # ------------------------------------------------------------
            new_ups = imap_uid_search(ups, f"UID {state['ups_last_uid'] + 1}:*")
            for uid in new_ups:
                msg = imap_uid_fetch_rfc822(ups, uid)
                state["ups_last_uid"] = max(state["ups_last_uid"], int(uid))
                if not msg:
                    continue

                subject = decode_mime_words(msg.get("Subject", ""))
                from_hdr = decode_mime_words(msg.get("From", ""))

                body = get_text_body(msg)
                body_norm = re.sub(r"\s+", " ", (body or "")).strip()

                if not is_ups_and_has_keywords(from_hdr, subject, body_norm):
                    with LOCK:
                        RUNTIME["skipped_not_ups"] += 1
                    continue

                # Try tracking (required for matching manual reply reliably)
                tracking = extract_tracking(body_norm) or extract_tracking(subject)
                if not tracking:
                    # still forward (as requested), but cannot auto-match later unless user includes UID key
                    fwd_subject = forward_to_ops(msg, uid)
                    csv_log("FORWARDED_NO_TRACKING", details=f"uid={uid} subj={subject}")
                    with LOCK:
                        RUNTIME["forwarded"] += 1
                        RUNTIME["skipped_no_tracking"] += 1
                    if MARK_AS_SEEN:
                        imap_uid_mark_seen(ups, uid)
                    continue

                # Dedup: if tracking already tracked, skip forwarding again
                if tracking in state["items"] and state["items"][tracking].get("status") in (
                    "forwarded_waiting_manual", "manual_reply_captured", "replied_to_ups"
                ):
                    continue

                _, ups_from = parseaddr(from_hdr)
                ups_from = (ups_from or "").strip()

                fwd_subject = forward_to_ops(msg, uid)

                state["items"][tracking] = {
                    "status": "forwarded_waiting_manual",
                    "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "ups_uid": uid,
                    "ups_message_id": (msg.get("Message-ID") or "").strip(),
                    "ups_from": ups_from,
                    "ups_subject": subject,
                    "ups_references": (msg.get("References") or "").strip(),
                    "ops_forward_subject": fwd_subject,
                    "manual_reply_uid": "",
                    "manual_reply_at": "",
                    "manual_reply_from": "",
                    "manual_reply_subject": "",
                    "manual_reply_snippet": "",
                    "ups_reply_sent_at": "",
                }
                save_state(state)

                csv_log("FORWARDED_TO_OPS", tracking=tracking, details=f"to={FORWARD_TO}")
                with LOCK:
                    RUNTIME["forwarded"] += 1

                if MARK_AS_SEEN:
                    imap_uid_mark_seen(ups, uid)

            save_state(state)

            # ------------------------------------------------------------
            # STEP 2: OPS mailbox -> capture manual reply (from MANUAL_REPLY_FROM)
            # ------------------------------------------------------------
            # Scan window to avoid missing mails already seen
            window = imap_uid_search(ops, f"UID {max(1, state['ops_last_uid'] - 1200)}:*")

            waiting = {t: it for t, it in state["items"].items() if it.get("status") == "forwarded_waiting_manual"}

            for uid in window:
                msg = imap_uid_fetch_rfc822(ops, uid)
                if not msg:
                    continue

                from_hdr = decode_mime_words(msg.get("From", ""))
                _, from_addr = parseaddr(from_hdr)
                from_addr_l = (from_addr or "").strip().lower()

                if MANUAL_REPLY_FROM not in (from_addr_l or from_hdr.lower()):
                    continue

                subject = decode_mime_words(msg.get("Subject", ""))
                body = get_text_body(msg)
                body_norm = re.sub(r"\s+", " ", (body or "")).strip()

                tr = extract_tracking(body_norm) or extract_tracking(subject)
                if not tr or tr not in waiting:
                    continue

                it = state["items"][tr]
                if it.get("manual_reply_uid"):
                    continue

                it["status"] = "manual_reply_captured"
                it["manual_reply_uid"] = uid
                it["manual_reply_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                it["manual_reply_from"] = from_hdr
                it["manual_reply_subject"] = subject
                it["manual_reply_snippet"] = body_norm[:4000]  # keep enough content

                save_state(state)
                csv_log("MANUAL_REPLY_CAPTURED", tracking=tr, details=f"uid={uid}")

                if MARK_AS_SEEN:
                    imap_uid_mark_seen(ops, uid)

            save_state(state)

            # ------------------------------------------------------------
            # STEP 3: Send reply to UPS using the manual reply content
            # ------------------------------------------------------------
            to_send = {t: it for t, it in state["items"].items() if it.get("status") == "manual_reply_captured"}

            for tracking, it in to_send.items():
                reply_to_ups_threaded(
                    ups_to=it["ups_from"],
                    ups_subject=it["ups_subject"],
                    ups_message_id=it["ups_message_id"],
                    ups_references=it["ups_references"],
                    manual_body=it.get("manual_reply_snippet", ""),
                )
                it["status"] = "replied_to_ups"
                it["ups_reply_sent_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                save_state(state)

                csv_log("REPLIED_TO_UPS_FROM_MANUAL", tracking=tracking, details="sent")
                with LOCK:
                    RUNTIME["replied_ups"] += 1

            # update counters
            with LOCK:
                RUNTIME["waiting"] = sum(1 for _t, _it in state["items"].items() if _it.get("status") == "forwarded_waiting_manual")
                RUNTIME["last_tick"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                RUNTIME["last_error"] = ""

            if ui_callback:
                ui_callback()

            time.sleep(POLL_SECONDS)

        except Exception as e:
            with LOCK:
                RUNTIME["last_error"] = f"{type(e).__name__}: {e}"
            csv_log("ERROR", details=f"{type(e).__name__}: {e}")

            try:
                if ups: ups.logout()
            except Exception:
                pass
            try:
                if ops: ops.logout()
            except Exception:
                pass
            ups = ops = None
            time.sleep(5)

    with LOCK:
        RUNTIME["running"] = False
    csv_log("STOP", details="worker stopped")


# ============================================================
# UI
# ============================================================
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("UPS → Forward (keywords) → Wait reply → Reply UPS (Local)")
        self.geometry("1400x680")
        self.worker_thread = None

        top = ttk.Frame(self, padding=12)
        top.pack(fill="x")
        ttk.Button(top, text="Start", command=self.start_worker).pack(side="left", padx=6)
        ttk.Button(top, text="Stop", command=self.stop_worker).pack(side="left", padx=6)
        ttk.Button(top, text="Refresh", command=self.refresh_ui).pack(side="left", padx=6)
        ttk.Button(top, text="Show paths", command=self.show_paths).pack(side="left", padx=6)

        stats = ttk.Frame(self, padding=(12, 0, 12, 12))
        stats.pack(fill="x")

        self.vars = {k: tk.StringVar() for k in ["running","started","tick","forwarded","waiting","replied","skip_nt","skip_ntr","error"]}
        self._stat_row(stats, "Running:", self.vars["running"], 0)
        self._stat_row(stats, "Started:", self.vars["started"], 1)
        self._stat_row(stats, "Last tick:", self.vars["tick"], 2)
        self._stat_row(stats, "Forwarded:", self.vars["forwarded"], 3)
        self._stat_row(stats, "Waiting:", self.vars["waiting"], 4)
        self._stat_row(stats, "Replied UPS:", self.vars["replied"], 5)
        self._stat_row(stats, "Skipped (not UPS):", self.vars["skip_nt"], 6)
        self._stat_row(stats, "Forwarded (no tracking):", self.vars["skip_ntr"], 7)
        self._stat_row(stats, "Last error:", self.vars["error"], 8)

        mid = ttk.Frame(self, padding=(12, 0, 12, 12))
        mid.pack(fill="both", expand=True)

        ttk.Label(mid, text="Latest tracked items (state.json)", font=("Helvetica", 12, "bold")).pack(anchor="w")

        cols = (
            "tracking","status","created_at",
            "ups_from","ups_subject",
            "ops_forward_subject",
            "manual_reply_at","manual_reply_from","manual_reply_subject",
            "ups_reply_sent_at"
        )
        self.tree = ttk.Treeview(mid, columns=cols, show="headings", height=16)
        widths = {
            "tracking": 160, "status": 190, "created_at": 140,
            "ups_from": 240, "ups_subject": 260,
            "ops_forward_subject": 260,
            "manual_reply_at": 140, "manual_reply_from": 240, "manual_reply_subject": 260,
            "ups_reply_sent_at": 140
        }
        for c in cols:
            self.tree.heading(c, text=c)
            self.tree.column(c, width=widths.get(c, 140), anchor="w")
        self.tree.pack(fill="both", expand=True, pady=(8, 0))

        self.after(900, self.refresh_ui)

    def _stat_row(self, parent, label, var, row):
        f = ttk.Frame(parent)
        f.grid(row=row, column=0, sticky="w", pady=2)
        ttk.Label(f, text=label, width=24).pack(side="left")
        ttk.Label(f, textvariable=var).pack(side="left")

    def show_paths(self):
        messagebox.showinfo("Paths", f"STATE_PATH: {STATE_PATH}\nCSV_LOG_PATH: {CSV_LOG_PATH}")

    def start_worker(self):
        if not UPS_IMAP_USER or not UPS_IMAP_PASS:
            messagebox.showerror("Missing config", "Set UPS_IMAP_USER / UPS_IMAP_PASS (Gmail App Password).")
            return
        if not OPS_IMAP_USER or not OPS_IMAP_PASS:
            messagebox.showerror("Missing config", "Set OPS_IMAP_USER / OPS_IMAP_PASS (Gmail App Password).")
            return
        if self.worker_thread and self.worker_thread.is_alive():
            return
        STOP_EVENT.clear()
        self.worker_thread = threading.Thread(target=worker_loop, args=(self.safe_refresh_from_worker,), daemon=True)
        self.worker_thread.start()
        self.refresh_ui()

    def stop_worker(self):
        STOP_EVENT.set()
        self.refresh_ui()

    def safe_refresh_from_worker(self):
        self.after(0, self.refresh_ui)

    def refresh_ui(self):
        st = load_state()
        with LOCK:
            self.vars["running"].set(str(RUNTIME["running"]))
            self.vars["started"].set(RUNTIME["started_at"] or "-")
            self.vars["tick"].set(RUNTIME["last_tick"] or "-")
            self.vars["forwarded"].set(str(RUNTIME["forwarded"]))
            self.vars["waiting"].set(str(RUNTIME.get("waiting", 0)))
            self.vars["replied"].set(str(RUNTIME["replied_ups"]))
            self.vars["skip_nt"].set(str(RUNTIME["skipped_not_ups"]))
            self.vars["skip_ntr"].set(str(RUNTIME["skipped_no_tracking"]))
            self.vars["error"].set(RUNTIME["last_error"] or "-")

        items = []
        for tracking, it in st.get("items", {}).items():
            row = dict(it)
            row["tracking"] = tracking
            items.append(row)
        items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
        items = items[:100]

        for i in self.tree.get_children():
            self.tree.delete(i)

        for it in items:
            self.tree.insert("", "end", values=(
                it.get("tracking",""),
                it.get("status",""),
                it.get("created_at",""),
                it.get("ups_from",""),
                (it.get("ups_subject","") or "")[:120],
                (it.get("ops_forward_subject","") or "")[:120],
                it.get("manual_reply_at",""),
                (it.get("manual_reply_from","") or "")[:120],
                (it.get("manual_reply_subject","") or "")[:120],
                it.get("ups_reply_sent_at",""),
            ))


if __name__ == "__main__":
    App().mainloop()
