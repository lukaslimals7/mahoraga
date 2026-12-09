"""Mahoraga gateways — platform adapters that plug the agent into the outside world.

Today: email (IMAP receive + SMTP reply). Telegram/Discord/etc. follow the same
``run()`` / ``stop()`` shape.
"""
from .email_gateway import EmailConfig, EmailGateway, InboundEmail

__all__ = ["EmailConfig", "EmailGateway", "InboundEmail"]
