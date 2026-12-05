"""Shared mutable runtime state. Single home for every global that
more than one module reads or writes, so the worker and the routes never
see different objects.

Split from backend/app.py (see SPLIT_PLAN.md). Behaviour identical to the
monolith: same routes, same order, same responses.
"""

from core import state
from collections import defaultdict, deque
import asyncio
import httpx
import threading


state._RATE_BUCKETS: dict = defaultdict(deque)

state._last_check = defaultdict(float)

state._check_locks = defaultdict(asyncio.Lock)

state._CHECKER_MEM_CACHE = {}

state._CHECKER_FILE_LOCK = threading.Lock()

state._firebase_worker_task = None

state._worker_lock = None

state._worker_is_leader = False

state._telegram_control_bot = None

state._SHARED_HTTP_CLIENT: httpx.AsyncClient | None = None

state._HOST_CIRCUIT_BREAKER: dict = {}

state._DELTA_STATE = {'seq': 0, 'last_poll_ts': 0.0, 'devices': {}, 'messages': {}, 'subscribers': set(), 'warming': False}

state._FLEET_CACHE = {'ts': 0.0, 'data': None}

# Numbers-only snapshots have messages=[] and must never be served to
# all-sms / latest-otp, so they get their own cache slot (same TTL).
state._FLEET_NUMBERS_CACHE = {'ts': 0.0, 'data': None}
