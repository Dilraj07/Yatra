import smtplib
import ssl
from email.message import EmailMessage
from urllib.parse import urlencode

from app.core.config import settings


def send_group_invitation(recipient: str, group: str, inviter: str, code: str) -> None:
    query = urlencode({"invite": code})
    link = f"{settings.chat_invite_base_url.rstrip('/')}/?{query}"
    message = EmailMessage()
    message["Subject"] = "You're invited to a Yatra group"
    message["From"] = settings.smtp_from
    message["To"] = recipient
    message.set_content(
        f"{inviter} invited you to join {group} on Yatra.\n\n"
        f"Open {link}\n\n"
        "Sign in or create a Yatra account with this email address, then select Join Group.\n"
        f"You can also enter this code in Yatra: {code}\n"
    )

    context = ssl.create_default_context()
    if settings.smtp_security == "ssl":
        connection = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=10, context=context)
    else:
        connection = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10)
    with connection as smtp:
        if settings.smtp_security == "starttls":
            smtp.starttls(context=context)
        if settings.smtp_username:
            smtp.login(settings.smtp_username, settings.smtp_password)
        smtp.send_message(message)
