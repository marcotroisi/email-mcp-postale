#!/usr/bin/env python3
"""
Email MCP Server for Postale.io (IMAP/SMTP)
Supports multiple mailboxes, reading, searching, replying, drafting, and managing emails.
Designed for use with Claude Desktop / Cowork.
"""

import json
import os
import email
import smtplib
import ssl
import logging
from datetime import datetime, timedelta
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.header import decode_header
from pathlib import Path
from typing import Optional

from imap_tools import MailBox, AND, OR, NOT
from mcp.server.fastmcp import FastMCP

# --- Setup ---
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("email-mcp")

CONFIG_PATH = os.environ.get(
    "EMAIL_MCP_CONFIG",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
)

def load_config():
    with open(CONFIG_PATH, "r") as f:
        return json.load(f)

mcp = FastMCP("email-mcp", instructions="""
E-Mail MCP Server für NoscAi — verwaltet mehrere Postale.io Postfächer.
Kann E-Mails lesen, suchen, beantworten, Drafts erstellen, löschen und zwischen Ordnern verschieben.
Alle Accounts sind in der config.json konfiguriert.
""")

# --- Helper Functions ---

def get_account(account_name: Optional[str] = None):
    """Get account config by name or return first account."""
    config = load_config()
    if not account_name:
        return config["accounts"][0]
    for acc in config["accounts"]:
        if acc["name"].lower() == account_name.lower() or acc["email"].lower() == account_name.lower():
            return acc
    raise ValueError(f"Account '{account_name}' nicht gefunden. Verfügbar: {[a['name'] for a in config['accounts']]}")


def decode_header_value(value):
    """Decode email header values properly."""
    if value is None:
        return ""
    decoded_parts = decode_header(str(value))
    result = []
    for part, charset in decoded_parts:
        if isinstance(part, bytes):
            result.append(part.decode(charset or "utf-8", errors="replace"))
        else:
            result.append(str(part))
    return " ".join(result)


def format_email_summary(msg, include_body=False, max_body_length=500):
    """Format an email message into a readable summary."""
    result = {
        "uid": msg.uid,
        "from": msg.from_,
        "to": ", ".join(msg.to) if msg.to else "",
        "cc": ", ".join(msg.cc) if msg.cc else "",
        "subject": msg.subject or "(kein Betreff)",
        "date": msg.date.isoformat() if msg.date else "unbekannt",
        "flags": list(msg.flags),
        "seen": "\\Seen" in msg.flags,
        "size_kb": round(len(msg.text or msg.html or "") / 1024, 1),
        "has_attachments": len(msg.attachments) > 0,
        "attachment_names": [a.filename for a in msg.attachments] if msg.attachments else [],
    }
    if include_body:
        body = msg.text or ""
        if not body and msg.html:
            # Simple HTML stripping
            import re
            body = re.sub(r'<[^>]+>', '', msg.html)
            body = re.sub(r'\s+', ' ', body).strip()
        if len(body) > max_body_length:
            body = body[:max_body_length] + f"\n\n[... gekürzt, {len(msg.text or msg.html or '')} Zeichen gesamt]"
        result["body"] = body
    return result


# --- MCP Tools ---

@mcp.tool()
def list_accounts() -> str:
    """
    Zeigt alle konfigurierten E-Mail-Konten an.
    Gibt Name, E-Mail-Adresse und Server-Info zurück.
    """
    config = load_config()
    accounts = []
    for acc in config["accounts"]:
        accounts.append(f"• {acc['name']} — {acc['email']} ({acc['imap_host']})")
    return "Konfigurierte E-Mail-Konten:\n" + "\n".join(accounts)


@mcp.tool()
def list_folders(account: Optional[str] = None) -> str:
    """
    Zeigt alle Ordner/Mailboxen eines E-Mail-Kontos an.
    
    Args:
        account: Name oder E-Mail des Kontos (optional, Standard: erstes Konto)
    """
    acc = get_account(account)
    with MailBox(acc["imap_host"], acc["imap_port"]).login(acc["username"], acc["password"]) as mailbox:
        folders = []
        for f in mailbox.folder.list():
            folders.append(f"• {f.name} {'(Flags: ' + ', '.join(f.flags) + ')' if f.flags else ''}")
    return f"Ordner für {acc['email']}:\n" + "\n".join(folders)


@mcp.tool()
def get_unread_emails(
    account: Optional[str] = None,
    folder: str = "INBOX",
    limit: int = 30,
    include_body: bool = False,
    max_body_length: int = 500,
) -> str:
    """
    Holt ungelesene E-Mails aus einem Postfach.
    
    Args:
        account: Name oder E-Mail des Kontos (optional, Standard: erstes Konto)
        folder: Ordner (Standard: INBOX)
        limit: Maximale Anzahl E-Mails (Standard: 30)
        include_body: Ob der E-Mail-Body mit angezeigt werden soll
        max_body_length: Maximale Länge des Body-Texts (Standard: 500 Zeichen)
    """
    acc = get_account(account)
    with MailBox(acc["imap_host"], acc["imap_port"]).login(acc["username"], acc["password"], initial_folder=folder) as mailbox:
        messages = list(mailbox.fetch(AND(seen=False), limit=limit, reverse=True))
    
    if not messages:
        return f"Keine ungelesenen E-Mails in {acc['email']} / {folder}."
    
    results = []
    for msg in messages:
        results.append(format_email_summary(msg, include_body=include_body, max_body_length=max_body_length))
    
    return json.dumps({
        "account": acc["email"],
        "folder": folder,
        "unread_count": len(results),
        "emails": results
    }, ensure_ascii=False, indent=2, default=str)


@mcp.tool()
def get_recent_emails(
    account: Optional[str] = None,
    folder: str = "INBOX",
    limit: int = 20,
    days_back: int = 3,
    include_body: bool = False,
    max_body_length: int = 500,
) -> str:
    """
    Holt die neuesten E-Mails aus einem Postfach (gelesen und ungelesen).
    
    Args:
        account: Name oder E-Mail des Kontos
        folder: Ordner (Standard: INBOX)
        limit: Maximale Anzahl E-Mails (Standard: 20)
        days_back: Wie viele Tage zurückschauen (Standard: 3)
        include_body: Ob der E-Mail-Body mit angezeigt werden soll
        max_body_length: Maximale Länge des Body-Texts
    """
    acc = get_account(account)
    since_date = (datetime.now() - timedelta(days=days_back)).date()
    
    with MailBox(acc["imap_host"], acc["imap_port"]).login(acc["username"], acc["password"], initial_folder=folder) as mailbox:
        messages = list(mailbox.fetch(AND(date_gte=since_date), limit=limit, reverse=True))
    
    if not messages:
        return f"Keine E-Mails in den letzten {days_back} Tagen in {acc['email']} / {folder}."
    
    results = []
    for msg in messages:
        results.append(format_email_summary(msg, include_body=include_body, max_body_length=max_body_length))
    
    return json.dumps({
        "account": acc["email"],
        "folder": folder,
        "count": len(results),
        "since": str(since_date),
        "emails": results
    }, ensure_ascii=False, indent=2, default=str)


@mcp.tool()
def read_email(
    uid: str,
    account: Optional[str] = None,
    folder: str = "INBOX",
    mark_as_read: bool = False,
) -> str:
    """
    Liest eine einzelne E-Mail vollständig (inkl. Body und Attachments-Info).
    
    Args:
        uid: UID der E-Mail
        account: Name oder E-Mail des Kontos
        folder: Ordner
        mark_as_read: Ob die E-Mail als gelesen markiert werden soll
    """
    acc = get_account(account)
    with MailBox(acc["imap_host"], acc["imap_port"]).login(acc["username"], acc["password"], initial_folder=folder) as mailbox:
        messages = list(mailbox.fetch(AND(uid=uid), mark_seen=mark_as_read))
    
    if not messages:
        return f"E-Mail mit UID {uid} nicht gefunden in {folder}."
    
    msg = messages[0]
    result = format_email_summary(msg, include_body=True, max_body_length=10000)
    
    # Add full headers for context
    result["reply_to"] = msg.reply_to if hasattr(msg, 'reply_to') else msg.from_
    result["message_id"] = msg.headers.get("message-id", [""])[0] if msg.headers else ""
    result["in_reply_to"] = msg.headers.get("in-reply-to", [""])[0] if msg.headers else ""
    
    return json.dumps(result, ensure_ascii=False, indent=2, default=str)


@mcp.tool()
def search_emails(
    query: str,
    account: Optional[str] = None,
    folder: str = "INBOX",
    limit: int = 20,
    search_in: str = "all",
    include_body: bool = False,
) -> str:
    """
    Durchsucht E-Mails nach Stichwörtern.
    
    Args:
        query: Suchbegriff
        account: Name oder E-Mail des Kontos
        folder: Ordner (Standard: INBOX)
        limit: Maximale Anzahl Ergebnisse
        search_in: Wo suchen: 'subject', 'from', 'body', 'all' (Standard: all)
        include_body: Ob der Body mit angezeigt werden soll
    """
    acc = get_account(account)
    
    with MailBox(acc["imap_host"], acc["imap_port"]).login(acc["username"], acc["password"], initial_folder=folder) as mailbox:
        if search_in == "subject":
            criteria = AND(subject=query)
        elif search_in == "from":
            criteria = AND(from_=query)
        elif search_in == "body":
            criteria = AND(body=query)
        else:  # all
            criteria = OR(subject=query, from_=query, body=query)
        
        messages = list(mailbox.fetch(criteria, limit=limit, reverse=True))
    
    if not messages:
        return f"Keine Ergebnisse für '{query}' in {acc['email']} / {folder}."
    
    results = [format_email_summary(msg, include_body=include_body) for msg in messages]
    
    return json.dumps({
        "account": acc["email"],
        "query": query,
        "count": len(results),
        "emails": results
    }, ensure_ascii=False, indent=2, default=str)


@mcp.tool()
def send_email(
    to: str,
    subject: str,
    body: str,
    account: Optional[str] = None,
    cc: Optional[str] = None,
    bcc: Optional[str] = None,
    reply_to_uid: Optional[str] = None,
    reply_folder: str = "INBOX",
    is_html: bool = False,
) -> str:
    """
    Sendet eine E-Mail über SMTP.
    
    Args:
        to: Empfänger (kommagetrennt für mehrere)
        subject: Betreff
        body: Nachrichtentext
        account: Name oder E-Mail des Kontos
        cc: CC-Empfänger (kommagetrennt)
        bcc: BCC-Empfänger (kommagetrennt)
        reply_to_uid: UID einer E-Mail, auf die geantwortet wird (setzt In-Reply-To Header)
        reply_folder: Ordner der Original-E-Mail (für reply_to_uid)
        is_html: Ob der Body HTML ist
    """
    acc = get_account(account)
    
    msg = MIMEMultipart()
    msg["From"] = f"{acc.get('name', '')} <{acc['email']}>"
    msg["To"] = to
    msg["Subject"] = subject
    if cc:
        msg["Cc"] = cc
    
    # Handle reply threading
    if reply_to_uid:
        with MailBox(acc["imap_host"], acc["imap_port"]).login(acc["username"], acc["password"], initial_folder=reply_folder) as mailbox:
            originals = list(mailbox.fetch(AND(uid=reply_to_uid)))
            if originals:
                orig = originals[0]
                orig_msg_id = orig.headers.get("message-id", [""])[0] if orig.headers else ""
                if orig_msg_id:
                    msg["In-Reply-To"] = orig_msg_id
                    msg["References"] = orig_msg_id
    
    content_type = "html" if is_html else "plain"
    msg.attach(MIMEText(body, content_type, "utf-8"))
    
    # Send via SMTP
    context = ssl.create_default_context()
    with smtplib.SMTP_SSL(acc["smtp_host"], acc["smtp_port"], context=context) as server:
        server.login(acc["username"], acc["password"])
        recipients = [r.strip() for r in to.split(",")]
        if cc:
            recipients += [r.strip() for r in cc.split(",")]
        if bcc:
            recipients += [r.strip() for r in bcc.split(",")]
        server.sendmail(acc["email"], recipients, msg.as_string())
    
    return json.dumps({
        "status": "sent",
        "from": acc["email"],
        "to": to,
        "subject": subject,
        "cc": cc or "",
        "timestamp": datetime.now().isoformat()
    }, ensure_ascii=False)


@mcp.tool()
def save_draft(
    to: str,
    subject: str,
    body: str,
    account: Optional[str] = None,
    cc: Optional[str] = None,
    reply_to_uid: Optional[str] = None,
    reply_folder: str = "INBOX",
    is_html: bool = False,
) -> str:
    """
    Speichert einen E-Mail-Entwurf im Drafts-Ordner (sichtbar in Spark).
    
    Args:
        to: Empfänger
        subject: Betreff
        body: Nachrichtentext
        account: Name oder E-Mail des Kontos
        cc: CC-Empfänger
        reply_to_uid: UID einer E-Mail, auf die geantwortet wird
        reply_folder: Ordner der Original-E-Mail
        is_html: Ob der Body HTML ist
    """
    acc = get_account(account)
    
    msg = MIMEMultipart()
    msg["From"] = f"{acc.get('name', '')} <{acc['email']}>"
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = datetime.now().strftime("%a, %d %b %Y %H:%M:%S %z")
    if cc:
        msg["Cc"] = cc
    
    if reply_to_uid:
        with MailBox(acc["imap_host"], acc["imap_port"]).login(acc["username"], acc["password"], initial_folder=reply_folder) as mailbox:
            originals = list(mailbox.fetch(AND(uid=reply_to_uid)))
            if originals:
                orig = originals[0]
                orig_msg_id = orig.headers.get("message-id", [""])[0] if orig.headers else ""
                if orig_msg_id:
                    msg["In-Reply-To"] = orig_msg_id
                    msg["References"] = orig_msg_id
    
    content_type = "html" if is_html else "plain"
    msg.attach(MIMEText(body, content_type, "utf-8"))
    
    # Save to Drafts folder via IMAP
    with MailBox(acc["imap_host"], acc["imap_port"]).login(acc["username"], acc["password"]) as mailbox:
        # Try common draft folder names
        draft_folders = ["Drafts", "INBOX.Drafts", "Draft", "Entwürfe", "INBOX.Drafts"]
        saved_to = None
        for df in draft_folders:
            try:
                mailbox.folder.set(df)
                mailbox.append(msg.as_bytes(), df, dt=datetime.now())
                saved_to = df
                break
            except Exception:
                continue
        
        if not saved_to:
            # Fallback: append to INBOX with Draft flag
            mailbox.append(msg.as_bytes(), "INBOX", dt=datetime.now())
            saved_to = "INBOX (Fallback)"
    
    return json.dumps({
        "status": "draft_saved",
        "folder": saved_to,
        "from": acc["email"],
        "to": to,
        "subject": subject,
    }, ensure_ascii=False)


@mcp.tool()
def move_email(
    uid: str,
    destination: str,
    account: Optional[str] = None,
    source_folder: str = "INBOX",
) -> str:
    """
    Verschiebt eine E-Mail in einen anderen Ordner (z.B. Trash, Archive).
    
    Args:
        uid: UID der E-Mail
        destination: Zielordner (z.B. 'Trash', 'Archive', 'Junk')
        account: Name oder E-Mail des Kontos
        source_folder: Quellordner (Standard: INBOX)
    """
    acc = get_account(account)
    with MailBox(acc["imap_host"], acc["imap_port"]).login(acc["username"], acc["password"], initial_folder=source_folder) as mailbox:
        mailbox.move(uid, destination)
    
    return json.dumps({
        "status": "moved",
        "uid": uid,
        "from_folder": source_folder,
        "to_folder": destination,
        "account": acc["email"]
    }, ensure_ascii=False)


@mcp.tool()
def delete_email(
    uid: str,
    account: Optional[str] = None,
    folder: str = "INBOX",
) -> str:
    """
    Verschiebt eine E-Mail in den Papierkorb.
    
    Args:
        uid: UID der E-Mail
        account: Name oder E-Mail des Kontos
        folder: Quellordner
    """
    acc = get_account(account)
    with MailBox(acc["imap_host"], acc["imap_port"]).login(acc["username"], acc["password"], initial_folder=folder) as mailbox:
        # Try common trash folder names
        trash_folders = ["Trash", "INBOX.Trash", "Deleted Messages", "Deleted", "Papierkorb"]
        moved = False
        for tf in trash_folders:
            try:
                mailbox.move(uid, tf)
                moved = True
                return json.dumps({"status": "deleted", "uid": uid, "moved_to": tf, "account": acc["email"]}, ensure_ascii=False)
            except Exception:
                continue
        
        if not moved:
            # Fallback: set Deleted flag
            mailbox.flag(uid, ["\\Deleted"], True)
            mailbox.expunge()
            return json.dumps({"status": "deleted_expunged", "uid": uid, "account": acc["email"]}, ensure_ascii=False)


@mcp.tool()
def mark_as_read(
    uids: str,
    account: Optional[str] = None,
    folder: str = "INBOX",
) -> str:
    """
    Markiert E-Mails als gelesen.
    
    Args:
        uids: Kommagetrennte UIDs der E-Mails
        account: Name oder E-Mail des Kontos
        folder: Ordner
    """
    acc = get_account(account)
    uid_list = [u.strip() for u in uids.split(",")]
    
    with MailBox(acc["imap_host"], acc["imap_port"]).login(acc["username"], acc["password"], initial_folder=folder) as mailbox:
        mailbox.flag(uid_list, ["\\Seen"], True)
    
    return json.dumps({
        "status": "marked_as_read",
        "uids": uid_list,
        "account": acc["email"]
    }, ensure_ascii=False)


@mcp.tool()
def mark_as_unread(
    uids: str,
    account: Optional[str] = None,
    folder: str = "INBOX",
) -> str:
    """
    Markiert E-Mails als ungelesen.
    
    Args:
        uids: Kommagetrennte UIDs der E-Mails
        account: Name oder E-Mail des Kontos
        folder: Ordner
    """
    acc = get_account(account)
    uid_list = [u.strip() for u in uids.split(",")]
    
    with MailBox(acc["imap_host"], acc["imap_port"]).login(acc["username"], acc["password"], initial_folder=folder) as mailbox:
        mailbox.flag(uid_list, ["\\Seen"], False)
    
    return json.dumps({
        "status": "marked_as_unread",
        "uids": uid_list,
        "account": acc["email"]
    }, ensure_ascii=False)


@mcp.tool()
def batch_delete_emails(
    uids: str,
    account: Optional[str] = None,
    folder: str = "INBOX",
) -> str:
    """
    Löscht mehrere E-Mails auf einmal (verschiebt in Papierkorb).
    
    Args:
        uids: Kommagetrennte UIDs der E-Mails
        account: Name oder E-Mail des Kontos
        folder: Quellordner
    """
    acc = get_account(account)
    uid_list = [u.strip() for u in uids.split(",")]
    
    with MailBox(acc["imap_host"], acc["imap_port"]).login(acc["username"], acc["password"], initial_folder=folder) as mailbox:
        trash_folders = ["Trash", "INBOX.Trash", "Deleted Messages", "Deleted", "Papierkorb"]
        for tf in trash_folders:
            try:
                mailbox.move(uid_list, tf)
                return json.dumps({
                    "status": "batch_deleted",
                    "count": len(uid_list),
                    "moved_to": tf,
                    "account": acc["email"]
                }, ensure_ascii=False)
            except Exception:
                continue
        
        # Fallback
        mailbox.flag(uid_list, ["\\Deleted"], True)
        mailbox.expunge()
        return json.dumps({
            "status": "batch_deleted_expunged",
            "count": len(uid_list),
            "account": acc["email"]
        }, ensure_ascii=False)


@mcp.tool()
def get_mailbox_stats(account: Optional[str] = None) -> str:
    """
    Zeigt Statistiken für ein Postfach: Ungelesene pro Ordner, Gesamtzahl.
    
    Args:
        account: Name oder E-Mail des Kontos
    """
    acc = get_account(account)
    stats = {"account": acc["email"], "folders": {}}
    
    with MailBox(acc["imap_host"], acc["imap_port"]).login(acc["username"], acc["password"]) as mailbox:
        for f in mailbox.folder.list():
            try:
                status = mailbox.folder.status(f.name)
                stats["folders"][f.name] = {
                    "total": status.get("MESSAGES", 0),
                    "unseen": status.get("UNSEEN", 0),
                    "recent": status.get("RECENT", 0),
                }
            except Exception:
                stats["folders"][f.name] = {"error": "Zugriff nicht möglich"}
    
    return json.dumps(stats, ensure_ascii=False, indent=2)


@mcp.tool()
def get_all_unread_summary() -> str:
    """
    Holt eine Zusammenfassung aller ungelesenen E-Mails über ALLE konfigurierten Konten.
    Perfekt für den täglichen Morgen-Briefing.
    """
    config = load_config()
    summary = []
    
    for acc in config["accounts"]:
        try:
            with MailBox(acc["imap_host"], acc["imap_port"]).login(acc["username"], acc["password"]) as mailbox:
                messages = list(mailbox.fetch(AND(seen=False), limit=50, reverse=True))
                
                account_summary = {
                    "account": acc["email"],
                    "name": acc["name"],
                    "unread_count": len(messages),
                    "emails": [format_email_summary(msg, include_body=True, max_body_length=300) for msg in messages]
                }
                summary.append(account_summary)
        except Exception as e:
            summary.append({
                "account": acc["email"],
                "name": acc["name"],
                "error": str(e)
            })
    
    return json.dumps(summary, ensure_ascii=False, indent=2, default=str)


# --- Run ---
if __name__ == "__main__":
    mcp.run(transport="stdio")
