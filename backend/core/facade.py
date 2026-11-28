"""Backend facade passed to TelegramControlBot.

The monolith passed ``sys.modules[__name__]`` (the whole app module) to the
bot, and the bot reads attributes off it (db_conn, audit_event, services,
check_number, CheckRequest, _fernet, ...). After the split those attributes
live in different modules, so this facade searches the bound modules in
order and returns the first match. No behaviour change: the same function
objects are returned.
"""

from __future__ import annotations


class _BackendFacade:
    def __init__(self):
        object.__setattr__(self, "_modules", [])

    def bind(self, modules):
        object.__setattr__(self, "_modules", list(modules))

    def __getattr__(self, name):
        for mod in object.__getattribute__(self, "_modules"):
            try:
                return getattr(mod, name)
            except AttributeError:
                continue
        raise AttributeError(f"backend facade has no attribute {name!r}")


backend = _BackendFacade()
