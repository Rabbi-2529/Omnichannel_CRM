"""Email: the company's own mailbox. IMAP is read every minute; replies go out by SMTP.

- Only mail that arrives after the channel is connected is imported (the old mailbox is left alone),
  and the mailbox is never changed (messages are read with BODY.PEEK, so they stay unread there).
- Replies thread with Message-ID / In-Reply-To / References, so the customer's mail program shows
  one conversation, and their answer lands in the same inbox conversation.
- HTML is cleaned with nh3 (no scripts, styles, forms or event handlers) before it is stored.
"""

from __future__ import annotations

import contextlib
import email
import email.policy
import imaplib
import re
import smtplib
import ssl
from email.utils import getaddresses, make_msgid, parseaddr, parsedate_to_datetime

import nh3
from django.core.mail import EmailMultiAlternatives, get_connection
from django.utils.html import escape, linebreaks
from django.utils.translation import gettext as _

from .base import ChannelAdapter, InboundAttachment, InboundMessage, SendError, SendResult, kind_for_mime

MAX_ATTACHMENT_BYTES = 15 * 1024 * 1024
BATCH = 50
TIMEOUT = 30

SAFE_TAGS = {
    "a", "abbr", "b", "blockquote", "br", "caption", "code", "col", "colgroup", "div", "em", "font",
    "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "img", "li", "ol", "p", "pre", "q", "s", "small",
    "span", "strike", "strong", "sub", "sup", "table", "tbody", "td", "tfoot", "th", "thead", "tr",
    "u", "ul",
}  # fmt: skip
SAFE_ATTRIBUTES = {
    "a": {"href", "title"},
    "img": {"src", "alt", "width", "height"},
    "td": {"colspan", "rowspan", "align", "valign"},
    "th": {"colspan", "rowspan", "align", "valign"},
    "table": {"width", "cellpadding", "cellspacing", "border"},
    "font": {"color"},
    "*": {"dir", "lang"},
}


def clean_html(html: str) -> str:
    if not html:
        return ""
    return nh3.clean(
        html,
        tags=SAFE_TAGS,
        attributes=SAFE_ATTRIBUTES,
        url_schemes={"http", "https", "mailto", "cid"},
        link_rel="noopener noreferrer nofollow",
        strip_comments=True,
    )


_QUOTE_HEADER = re.compile(
    r"^(On .{5,200}wrote:|-----\s*Original Message\s*-----|From: .+|________________________________)\s*$",
    re.IGNORECASE,
)


def strip_quoted(text: str) -> str:
    """The new part of a reply: everything before "On ... wrote:" or the quoted ("> ") lines."""
    lines = (text or "").replace("\r\n", "\n").split("\n")
    kept = []
    for line in lines:
        if _QUOTE_HEADER.match(line.strip()):
            break
        if line.startswith(">"):
            break
        kept.append(line)
    result = "\n".join(kept).strip()
    return result or (text or "").strip()


def html_to_text(html: str) -> str:
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", html or "")
    text = nh3.clean(text, tags=set())
    import html as html_lib

    text = html_lib.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def parse_email(raw: bytes, *, mailbox: str = "") -> InboundMessage | None:
    """One raw RFC 822 message -> InboundMessage (None for mail we sent ourselves)."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    name, address = parseaddr(str(msg.get("Reply-To") or msg.get("From") or ""))
    from_name, from_address = parseaddr(str(msg.get("From") or ""))
    address = (address or from_address or "").strip().lower()
    if not address or (mailbox and address == mailbox.lower()):
        return None
    text_part = msg.get_body(preferencelist=("plain",))
    html_part = msg.get_body(preferencelist=("html",))
    text = text_part.get_content() if text_part is not None else ""
    html = html_part.get_content() if html_part is not None else ""
    if not text and html:
        text = html_to_text(html)
    attachments = []
    for part in msg.iter_attachments():
        try:
            content = part.get_content()
        except (LookupError, ValueError):
            continue
        if isinstance(content, str):
            content = content.encode()
        if not isinstance(content, bytes) or len(content) > MAX_ATTACHMENT_BYTES:
            continue
        mime = part.get_content_type()
        attachments.append(
            InboundAttachment(
                kind=kind_for_mime(mime),
                mime_type=mime,
                name=part.get_filename() or "attachment",
                content=content,
            )
        )
    refs = []
    for header in ("In-Reply-To", "References"):
        refs += re.findall(r"<[^>]+>", str(msg.get(header) or ""))
    try:
        sent = parsedate_to_datetime(str(msg.get("Date"))) if msg.get("Date") else None
    except (TypeError, ValueError):
        sent = None
    to = [
        addr.lower()
        for _n, addr in getaddresses([str(msg.get("To") or ""), str(msg.get("Cc") or "")])
        if addr
    ]
    return InboundMessage(
        identity_type="email",
        external_user_id=address,
        name=(name or from_name or "").strip(),
        email=address,
        provider_message_id=str(msg.get("Message-ID") or "").strip(),
        kind="email",
        body=strip_quoted(text)[:20000],
        html=clean_html(html)[:200000],
        subject=str(msg.get("Subject") or "").strip()[:255],
        attachments=attachments,
        timestamp=sent,
        thread_refs=list(dict.fromkeys(refs)),
        payload={
            "email": {
                "to": to[:20],
                "auto": str(msg.get("Auto-Submitted") or "no").lower() != "no"
                or str(msg.get("Precedence") or "").lower() in ("bulk", "junk", "list"),
            }
        },
    )


class EmailAdapter(ChannelAdapter):
    type = "email"
    label = "Email"
    can_start = True
    max_attachment_mb = 15

    @property
    def mailbox(self) -> str:
        return self.channel.credential("from_email") or self.channel.external_id

    # --- IMAP -------------------------------------------------------------------------------
    def _imap(self):
        creds = self.channel.credentials or {}
        host, port = creds.get("imap_host", ""), int(creds.get("imap_port") or 993)
        security = creds.get("imap_security", "ssl")
        if security == "ssl":
            client = imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=TIMEOUT)
        else:
            client = imaplib.IMAP4(host, port, timeout=TIMEOUT)
            if security == "starttls":
                client.starttls(ssl_context=ssl.create_default_context())
        client.login(creds.get("imap_username", ""), creds.get("imap_password", ""))
        return client

    def fetch_new(self) -> tuple[list[InboundMessage], dict]:
        """New mail since the last check. Returns the messages and the new read position."""
        state = dict(self.channel.setting("imap_state") or {})
        folder = self.channel.setting("folder") or "INBOX"
        client = self._imap()
        try:
            status, _data = client.select(f'"{folder}"', readonly=True)
            if status != "OK":
                raise OSError(f"Cannot open the folder {folder}")
            validity = (client.response("UIDVALIDITY")[1] or [b""])[0]
            validity = validity.decode() if isinstance(validity, bytes) else str(validity or "")
            status, data = client.uid("search", None, "ALL")
            uids = [int(x) for x in (data[0] or b"").split()] if status == "OK" else []
            newest = max(uids) if uids else 0
            if state.get("validity") != validity or "last_uid" not in state:
                # First check (or the server renumbered the folder): start from now.
                return [], {"validity": validity, "last_uid": newest}
            last = int(state["last_uid"])
            todo = sorted(uid for uid in uids if uid > last)[:BATCH]
            messages = []
            for uid in todo:
                status, parts = client.uid("fetch", str(uid), "(BODY.PEEK[])")
                raw = next((p[1] for p in parts or [] if isinstance(p, tuple)), None)
                if status != "OK" or not raw:
                    continue
                parsed = parse_email(raw, mailbox=self.mailbox)
                if parsed is None:
                    continue
                if not parsed.provider_message_id:
                    parsed.provider_message_id = f"imap:{validity}:{uid}"
                messages.append(parsed)
            return messages, {"validity": validity, "last_uid": max(todo) if todo else last}
        finally:
            with contextlib.suppress(OSError, imaplib.IMAP4.error):
                client.logout()

    # --- SMTP -------------------------------------------------------------------------------
    def _smtp(self):
        creds = self.channel.credentials or {}
        security = creds.get("smtp_security", "starttls")
        return get_connection(
            "django.core.mail.backends.smtp.EmailBackend",
            host=creds.get("smtp_host", ""),
            port=int(creds.get("smtp_port") or 587),
            username=creds.get("smtp_username", ""),
            password=creds.get("smtp_password", ""),
            use_tls=security == "starttls",
            use_ssl=security == "ssl",
            timeout=TIMEOUT,
        )

    def send(self, message) -> SendResult:
        conversation = message.conversation
        to = conversation.identity.external_id if conversation.identity else conversation.contact.email
        if not to:
            raise SendError(_("This contact has no email address."))
        domain = self.mailbox.rsplit("@", 1)[-1] or "localhost"
        message_id = make_msgid(domain=domain)
        refs = self._thread_refs(conversation)
        headers = {"Message-ID": message_id}
        if refs:
            headers["In-Reply-To"] = refs[-1]
            headers["References"] = " ".join(refs[-10:])
        subject = conversation.subject or _("Message from %(name)s") % {"name": self.from_name()}
        if refs and not subject.lower().startswith("re:"):
            subject = "Re: " + subject
        body = message.body
        signature = (self.channel.setting("signature") or "").replace(
            "{agent}", message.sender_user.full_name if message.sender_user else ""
        )
        signature = signature.strip()
        if signature.startswith("--"):  # the company typed the usual "-- " line itself
            signature = signature[2:].lstrip(" \r\n")
        if signature:
            body = f"{body}\n\n-- \n{signature}"
        mail = EmailMultiAlternatives(
            subject=subject,
            body=body,
            from_email=f"{self.from_name()} <{self.mailbox}>",
            to=[to],
            headers=headers,
            connection=self._smtp(),
        )
        mail.attach_alternative(
            f'<div style="font-family:Arial,sans-serif;font-size:14px">{linebreaks(escape(body))}</div>',
            "text/html",
        )
        for attachment in message.attachments.all():
            if attachment.file:
                with attachment.file.open("rb") as handle:
                    mail.attach(attachment.original_name, handle.read(), attachment.mime_type or None)
        try:
            mail.send()
        except (
            smtplib.SMTPAuthenticationError,
            smtplib.SMTPRecipientsRefused,
            smtplib.SMTPSenderRefused,
        ) as exc:
            raise SendError(_("The mail server refused the email: %(error)s") % {"error": exc}) from exc
        except (OSError, smtplib.SMTPException) as exc:
            raise SendError(_("The mail server could not be reached."), retry=True) from exc
        return SendResult(provider_message_id=message_id, payload={"email": {"subject": subject, "to": [to]}})

    def send_plain(
        self, to: str, subject: str, text: str, html: str, *, headers: dict | None = None, connection=None
    ) -> str:
        """A new email (not a reply), e.g. one recipient of a campaign. Returns its Message-ID."""
        domain = self.mailbox.rsplit("@", 1)[-1] or "localhost"
        message_id = make_msgid(domain=domain)
        mail = EmailMultiAlternatives(
            subject=subject,
            body=text,
            from_email=f"{self.from_name()} <{self.mailbox}>",
            to=[to],
            headers={"Message-ID": message_id, **(headers or {})},
            connection=connection or self._smtp(),
        )
        mail.attach_alternative(html, "text/html")
        try:
            mail.send()
        except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused) as exc:
            raise SendError(_("The mail server refused the email: %(error)s") % {"error": exc}) from exc
        except smtplib.SMTPAuthenticationError as exc:
            raise SendError(
                _("The mail server refused the login: %(error)s") % {"error": exc}, code="auth"
            ) from exc
        except (OSError, smtplib.SMTPException) as exc:
            raise SendError(_("The mail server could not be reached."), retry=True) from exc
        return message_id

    def smtp_connection(self):
        return self._smtp()

    def _thread_refs(self, conversation) -> list[str]:
        ids = (
            conversation.messages.exclude(provider_message_id="")
            .exclude(kind="note")
            .order_by("id")
            .values_list("provider_message_id", flat=True)
        )
        return [i for i in ids if i.startswith("<")]

    def from_name(self) -> str:
        return self.channel.setting("from_name") or self.channel.company.name

    def test_connection(self) -> tuple[bool, str]:
        try:
            client = self._imap()
            client.logout()
        except (OSError, imaplib.IMAP4.error) as exc:
            return False, _("Could not read the mailbox (IMAP): %(error)s") % {"error": str(exc)[:200]}
        try:
            connection = self._smtp()
            connection.open()
            connection.close()
        except (OSError, smtplib.SMTPException) as exc:
            return False, _("Could not log in to send (SMTP): %(error)s") % {"error": str(exc)[:200]}
        return True, _("Connected. New mail will appear in the inbox within a minute.")
