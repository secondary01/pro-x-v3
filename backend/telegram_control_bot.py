"""Backward-compatible import path for the Telegram control bot."""
try:
    from . import telegram_control as _control
except ImportError:
    import telegram_control as _control

globals().update({name: value for name, value in vars(_control).items() if not name.startswith("__")})
