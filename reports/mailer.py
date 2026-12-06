"""Gmail gönderimi: SMTP (smtp.gmail.com:587, STARTTLS) + Gmail UYGULAMA ŞİFRESİ.

Ana Gmail parolası İSTENMEZ ve kullanılmaz; Google hesabında 2 adımlı doğrulama açıkken oluşturulan 16 haneli
uygulama şifresi kullanılır.  Şifre yalnızca sunucu tarafında, Binance anahtarlarıyla aynı şifreli depoda
(Windows DPAPI veya AES-256-GCM) tutulur; arayüze ve API yanıtına yalnızca maskeli döner, loglanmaz.
Ortam değişkeni MEMOBOT_GMAIL_APP_PASSWORD de kullanılabilir.
"""
from __future__ import annotations

import re
import smtplib
import ssl
from email.message import EmailMessage

SECRET_NAME = "MEMOBOT_GMAIL_APP_PASSWORD"
HOST, PORT = "smtp.gmail.com", 587
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class MailError(Exception):
    """stage: LOGIN (nothing was sent -> safe to retry) or SEND (the server may have accepted the message ->
    UNCERTAIN, never retried automatically, so the same report is not sent twice)."""
    def __init__(self, msg, stage="LOGIN"):
        super().__init__(msg)
        self.stage = stage


def mask_email(a: str | None) -> str | None:
    if not a or "@" not in a:
        return None
    u, d = a.split("@", 1)
    return (u[:2] + "…" if len(u) > 2 else u[:1] + "…") + "@" + d


def subject_for(day: str) -> str:
    return f"Memobot Günlük Strateji Raporu | {day}"


def _clean_err(e: Exception) -> str:
    s = f"{type(e).__name__}: {e}"
    s = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<EMAIL>", s)
    return s[:300]


class Mailer:
    def __init__(self, keys, smtp_factory=None, timeout=30):
        self.keys = keys                      # newshub.keys.ProviderKeys (encrypted store) or None
        self.smtp_factory = smtp_factory or (lambda: smtplib.SMTP(HOST, PORT, timeout=timeout))

    def password(self):
        if self.keys is None:
            return None
        v = self.keys.load(SECRET_NAME)
        return v or None

    def info(self) -> dict:
        if self.keys is None:
            return {"stored": False, "masked": None, "source": None, "persistent_available": False}
        i = self.keys.info(SECRET_NAME)
        return {k: i.get(k) for k in ("stored", "masked", "source", "saved_at_ms", "persistent_available", "persistent_reason")}

    def _login(self, sender):
        pw = self.password()
        if not sender or not EMAIL_RE.match(sender):
            raise MailError("gönderen Gmail adresi ayarlı değil")
        if not pw:
            raise MailError("uygulama şifresi kayıtlı değil")
        s = self.smtp_factory()
        try:
            s.ehlo()
            s.starttls(context=ssl.create_default_context())
            s.ehlo()
            s.login(sender, pw.replace(" ", ""))
        except smtplib.SMTPAuthenticationError as e:
            try:
                s.quit()
            except Exception:                         # noqa: BLE001
                pass
            raise MailError("Gmail girişi reddedildi (uygulama şifresi / 2 adımlı doğrulama kontrol edin) "
                            f"[{getattr(e, 'smtp_code', '')}]") from None
        except Exception as e:                        # noqa: BLE001
            try:
                s.close()
            except Exception:                         # noqa: BLE001
                pass
            raise MailError("SMTP bağlantısı kurulamadı: " + _clean_err(e)) from None
        return s

    def test(self, sender) -> dict:
        s = self._login(sender)
        try:
            s.noop()
        finally:
            try:
                s.quit()
            except Exception:                         # noqa: BLE001
                pass
        return {"ok": True}

    def send(self, sender, recipient, subject, body_md, attachments=()) -> dict:
        if not recipient or not EMAIL_RE.match(recipient):
            raise MailError("alıcı adresi ayarlı değil")
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = sender, recipient, subject
        m["X-Memobot-Report"] = subject.rsplit("|", 1)[-1].strip()
        m.set_content(body_md, subtype="plain", charset="utf-8")
        for name, data, mime in attachments:
            main, sub = mime.split("/", 1)
            m.add_attachment(data.encode("utf-8") if isinstance(data, str) else data, maintype=main, subtype=sub, filename=name)
        s = self._login(sender)
        try:
            refused = s.send_message(m)
        except Exception as e:                        # noqa: BLE001
            raise MailError("gönderim hatası: " + _clean_err(e), stage="SEND") from None
        finally:
            try:
                s.quit()
            except Exception:                         # noqa: BLE001
                pass
        if refused:
            raise MailError("alıcı reddedildi", stage="REFUSED")
        return {"ok": True}
