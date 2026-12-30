"""Deliver a frozen daily report through the user's existing SMTP mailbox."""

import os
import smtplib
import ssl
import stat
from datetime import UTC, datetime
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError


class Mailbox(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    host: str = Field(pattern=r"^[a-zA-Z0-9.-]+$", min_length=1)
    port: int = Field(default=465, ge=1, le=65535)
    username: str = Field(min_length=1)
    password: SecretStr = Field(min_length=1)
    sender: str
    recipient: str


def load_mailbox(path: Path) -> Mailbox:
    try:
        with path.open("rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("Email configuration must be an owner-only regular file (chmod 600).")
            box = Mailbox.model_validate_json(stream.read())
    except (OSError, ValidationError):
        raise ValueError("Cannot read email configuration. Check the file and required fields.") from None
    for value in (box.sender, box.recipient):
        try:
            if not value.isascii() or any(ord(c) < 33 or ord(c) == 127 for c in value):
                raise ValueError
            address = Address(addr_spec=value)
            if not address.domain or not address.username or address.addr_spec != value:
                raise ValueError
        except (ValueError, IndexError, HeaderParseError):
            raise ValueError("Configure one plain email address each for sender and recipient.") from None
    return box


def deliver_email(db, snapshot, config: Path, *, retry: bool) -> dict:
    run_id = snapshot["run_id"]
    previous = db.execute("SELECT status FROM email_deliveries WHERE run_id=?", (run_id,)).fetchone()
    if previous:
        if previous["status"] == "accepted":
            return {"status": "already_accepted"}
        if not retry:
            return {"status": "uncertain" if previous["status"] == "sending" else previous["status"]}

    box = load_mailbox(config)
    message = EmailMessage()
    message["From"] = box.sender
    message["To"] = box.recipient
    message["Subject"] = f"CareerPilot daily report | {snapshot['day']} ({snapshot['zone']})"
    message["Date"] = format_datetime(datetime.now(UTC))
    message["Message-ID"] = f"<{run_id}@careerpilot.invalid>"
    message.set_content(snapshot["markdown_body"], cte="quoted-printable")
    message.add_attachment(snapshot["json_body"].encode(), maintype="application", subtype="json",
                           filename=f"daily-{snapshot['day']}.json")

    with db:
        db.execute("""INSERT INTO email_deliveries(run_id,status,attempts,updated_at) VALUES (?,'sending',1,?)
                   ON CONFLICT(run_id) DO UPDATE SET status='sending', attempts=email_deliveries.attempts+1,
                   updated_at=excluded.updated_at""", (run_id, datetime.now(UTC).isoformat()))
    status = "failed"
    try:
        smtp = smtplib.SMTP_SSL(box.host, box.port, timeout=20, context=ssl.create_default_context())
        try:
            smtp.login(box.username, box.password.get_secret_value())
            # A dropped connection from here can hide an accepted DATA response.
            status = "uncertain"
            refused = smtp.send_message(message, from_addr=box.sender, to_addrs=[box.recipient])
            status = "failed" if refused else "accepted"
        finally:
            smtp.close()
    except (smtplib.SMTPResponseException, smtplib.SMTPRecipientsRefused, smtplib.SMTPNotSupportedError):
        status = "failed"
    except (OSError, UnicodeError):
        # Provider errors can include addresses or credentials. Persist only the outcome.
        pass
    with db:
        db.execute("UPDATE email_deliveries SET status=?,updated_at=? WHERE run_id=?",
                   (status, datetime.now(UTC).isoformat(), run_id))
    return {"status": status}
