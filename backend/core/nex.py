"""NexChecker import (graceful fallback: checker degrades, app stays up).

Split from backend/app.py (see SPLIT_PLAN.md).
"""

try:
    from nexchecker import (
        check_all as _nex_check_all,
    )
    from nexchecker import execute_check as _nex_execute_check
    from nexchecker import list_platforms as _nex_list_platforms
    from nexchecker import resolve_platform as _nex_resolve_platform
    _NEX_AVAILABLE = True
except Exception as _nex_exc:  # pragma: no cover - checker degrades, app stays up
    _NEX_AVAILABLE = False
    _nex_check_all = _nex_execute_check = _nex_list_platforms = _nex_resolve_platform = None
    _nex_import_error = str(_nex_exc)
