"""Telegram Bot API and SMTP adapters with explicit delivery outcomes."""

import http.client
import json
import re
import smtplib
from dataclasses import dataclass
from email.message import EmailMessage
from urllib.parse import urlsplit

from .ticket_store import EMAIL, secret_id


@dataclass(frozen=True)
class Delivery:
    state: str
    reason: str
    message_id: int | None = None
    delay: int = 0


class Telegram:
    def __init__(self, base, token, timeout=16):
        endpoint = urlsplit(base)
        if not re.fullmatch(r"[A-Za-z0-9:_-]{1,160}", token):
            raise ValueError("Set a valid TELEGRAM_BOT_TOKEN.")
        if (not endpoint.hostname or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment
                or endpoint.path not in {"", "/"} or endpoint.scheme not in {"http", "https"}
                or (endpoint.scheme == "http" and endpoint.hostname not in {"127.0.0.1", "localhost", "::1", "host.docker.internal"})):
            raise ValueError("Use HTTPS or a local simulator API address.")
        self.endpoint, self.token, self.timeout = endpoint, token, timeout
        self.namespace = secret_id(f"{base.rstrip('/')}/{token}")

    def post(self, method, payload):
        kind = http.client.HTTPSConnection if self.endpoint.scheme == "https" else http.client.HTTPConnection
        conn = kind(self.endpoint.hostname, self.endpoint.port, timeout=self.timeout)
        try:
            conn.request("POST", f"/bot{self.token}/{method}", json.dumps(payload).encode(),
                         {"Content-Type": "application/json", "Connection": "close"})
            response = conn.getresponse()
            if response.status >= 500:
                raise OSError("Telegram gateway unavailable.")
            body = response.read(1_048_577)
            if len(body) > 1_048_576:
                raise ValueError("Telegram payload exceeds its limit.")
            envelope = json.loads(body)
            if not isinstance(envelope, dict):
                raise ValueError("Unexpected Telegram payload.")
            return response.status, envelope
        finally:
            conn.close()

    def updates(self, offset, wait=8):
        status, response = self.post("getUpdates", {"offset": offset, "limit": 30, "timeout": wait, "allowed_updates": ["message"]})
        if status != 200 or response.get("ok") is not True or not isinstance(response.get("result"), list):
            raise OSError("Telegram polling was rejected.")
        return response["result"]

    def send(self, chat, body):
        try:
            status, response = self.post("sendMessage", {"chat_id": int(chat), "text": body})
        except (OSError, http.client.HTTPException, ValueError, TypeError):
            return Delivery("uncertain", "telegram_delivery_unknown")
        if status == 200 and response.get("ok") is True:
            result = response.get("result")
            if isinstance(result, dict) and type(result.get("message_id")) is int:
                return Delivery("sent", "telegram_confirmed", result["message_id"])
        if response.get("ok") is False and response.get("error_code") == 429 and status in {200, 429}:
            parameters = response.get("parameters") or {}
            delay = parameters.get("retry_after", 5) if isinstance(parameters, dict) else 5
            if type(delay) is not int or delay > 3600:
                return Delivery("failed", "telegram_retry_interval_invalid")
            return Delivery("retry", "telegram_rate_limited", delay=max(2, delay))
        if response.get("ok") is False and response.get("error_code") in {400, 401, 403, 404}:
            return Delivery("failed", "telegram_rejected")
        return Delivery("uncertain", "telegram_delivery_unknown")


class Mailer:
    def __init__(self, host, port, sender, public_url, timeout=12):
        endpoint = urlsplit(public_url)
        if (not EMAIL.fullmatch(sender) or not endpoint.hostname or endpoint.username or endpoint.password
                or endpoint.query or endpoint.fragment or endpoint.scheme not in {"http", "https"}):
            raise ValueError("Configure a valid SMTP sender and staff link.")
        self.host, self.port, self.sender, self.public_url, self.timeout = host, port, sender, public_url.rstrip("/"), timeout

    def send(self, ticket, recipients):
        recipients = list(dict.fromkeys(recipients))
        if not recipients or any(not EMAIL.fullmatch(recipient) for recipient in recipients):
            return Delivery("failed", "staff_email_invalid")
        message = EmailMessage()
        message["From"] = self.sender
        message["To"] = ", ".join(recipients)
        message["Subject"] = "Freight Desk review reminder"
        message["Message-ID"] = f"<review-{ticket.lower()}@freight.local>"
        message.set_content(f"A reply is waiting for staff review.\n\n{self.public_url}/tickets/{ticket}\n")
        client = None
        data_started = False
        try:
            client = smtplib.SMTP(self.host, self.port, timeout=self.timeout)
            client.ehlo_or_helo_if_needed()
            code = client.mail(self.sender)[0]
            if code != 250:
                return self.rejected(code)
            for address in recipients:
                code = client.rcpt(address)[0]
                if code not in {250, 251}:
                    return self.rejected(code)
            data_started = True
            code = client.data(message.as_bytes())[0]
            return Delivery("sent", "smtp_confirmed") if code == 250 else self.rejected(code)
        except smtplib.SMTPResponseException as error:
            return self.rejected(error.smtp_code)
        except (OSError, smtplib.SMTPException):
            return Delivery("uncertain", "smtp_delivery_unknown") if data_started else Delivery("retry", "smtp_unavailable", delay=30)
        finally:
            if client:
                client.close()

    @staticmethod
    def rejected(code):
        if 400 <= code < 500:
            return Delivery("retry", "smtp_deferred", delay=30)
        return Delivery("failed", "smtp_rejected")
