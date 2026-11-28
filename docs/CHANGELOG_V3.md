# PRO X V3 — Complete Changelog

## Dashboard (`dashboard_v3.html`) — 3103 lines · 172KB

### 20 Views
| View | Description |
|------|-------------|
| **Overview** | Live stat tiles, 24h bar chart, verdict donut, top services, live event stream |
| **Device Grid** | Card grid with SIM info, forward status, battery, quick-action buttons |
| **Inventory** | Full sortable table: alias, phone, SIM0/1, model, network, tag, note, status |
| **Verified Numbers** | PING-confirmed numbers with SIM slot, carrier, verified_by, force-sync |
| **SMS Feed** | Full message bodies from `/api/all-sms` — OTP/bank/card tagged, device phone, 30s auto-refresh |
| **OTP Extractor** | Live Watch SSE (auto-copies on arrival), copy-all, latest OTP highlight box, filter by phone |
| **Bank & Cards** | Bank/card SMS separated, type-tab switch, full body display |
| **Send SMS** | Compose with device + SIM select, session send history |
| **Call Forwarding** | Single device + bulk parallel, SIM selector, deactivate per row, command history |
| **Call Log** | Per-device, type filter, duration, stats tiles |
| **Number Checker** | Single + bulk, telecom HLR lookup, recheck EMPTY queue, copy ACTIVE, print results |
| **Matrix Check** | Numbers × Services grid, inline SVG matrix table, click number for intelligence |
| **All Numbers** | Filter, verified-only toggle, click any number for intelligence report, CSV export |
| **Fresh Numbers** | Per-service scan, online-only toggle, per-row check button |
| **Analytics** | 48h bar chart, top services, verdict donut + extended metrics, SMS analytics, fwd stats, DB table counts |
| **Audit Log** | Filterable monospace feed, limit selector |
| **Scheduler** | Queue call-forward commands at future datetimes, stagger support, cancel, run-due |
| **Firebase** | Add/remove accounts, poll-status detail panel, broadcast to all accounts |
| **Telegram** | Bot status, provider filter toggles + save, device watches |
| **Settings** | System info, API key manager, DB optimize, extended health check, import/export, check state per service, keyboard shortcuts |

### Key UI Features
- **SSE Metrics Stream** — live topbar updates every 5s without page reload
- **OTP Live Watch** — `EventSource` stream, codes auto-copy to clipboard on arrival
- **Number Intelligence Modal** — telecom HLR, all check history, SMS mentions, device owners
- **Alias + Note + Tag Editor** — inside device modal, persisted to DB
- **Keyboard Shortcuts** — `/ d s p c m f a n b o g` + `?` for help, `Enter` on 10-digit number opens intel
- **Global Search** — 10-digit → intelligence, text → SMS feed filter
- **15 Function Overrides** — monkey-patching to extend base functions non-destructively
- **Nav State Persistence** — collapsed/open + last view saved via `/api/v3/dashboard/config`
- **Copy ACTIVE Numbers** — streams NDJSON, extracts numbers, copies to clipboard
- **Print Check Results** — opens formatted print window
- **Copy All OTPs** — bulk copy from current filtered OTP list
- **Auto SMS Refresh** — every 30s when SMS/OTP/Bank view active
- **Snapshot Import** — drag/drop JSON to restore aliases, notes, tags

---

## Backend (`app.py`) — 5911 lines · 141 routes · 50 V3-namespaced

### New V3 Routes (50 total)

#### Call Forwarding (4)
| Route | Method | Description |
|-------|--------|-------------|
| `/api/v3/call-forward/status` | GET | Live fetch + cache merge across all accounts |
| `/api/v3/call-forward/command` | POST | Write to Firebase + log to `call_forward_log` |
| `/api/v3/call-forward/bulk` | POST | Parallel dispatch to ≤50 devices via `asyncio.gather` |
| `/api/v3/call-forward/history` | GET | Full log with action/number/sim/status |

#### Devices (8)
| Route | Method | Description |
|-------|--------|-------------|
| `/api/v3/devices/online` | GET | Enriched: SIM, forward status, carrier, alias — one shot |
| `/api/v3/devices/sim-info` | GET | Live Firebase + `sim_info_cache` fallback |
| `/api/v3/devices/call-log` | GET | Firebase fetch + local cache + per-call stats |
| `/api/v3/devices/track-event` | POST | Arbitrary rate-tracking event per device |
| `/api/v3/devices/rate` | GET | Event rate by type over configurable hour window |
| `/api/v3/devices/tags` | GET / PUT | Tag manager — list all, set per device |
| `/api/v3/devices/batch-command` | POST | Any command to multiple devices; immediate or staggered schedule |
| `/api/v3/devices/sms-analytics` | GET | Per-device: total/OTP/bank/card counts + top senders |
| `/api/v3/devices/verified-sync` | POST | Force re-fetch verified numbers from all Firebase accounts |

#### SMS Pipeline (5)
| Route | Method | Description |
|-------|--------|-------------|
| `/api/v3/sms/store` | POST | Store full SMS body with auto OTP extraction |
| `/api/v3/sms/bodies` | GET | Query stored bodies: device/OTP-only/text search |
| `/api/v3/sms/bodies/{id}` | DELETE | Delete one stored SMS |
| `/api/v3/sms/search` | GET | Full-text search across fleet snapshot: q/sender/otp_only/bank_only/card_only/online_only |
| `/api/v3/otp/watch` | GET | SSE stream — fires on every new OTP arrival (device/sender/number filters) |

#### Analytics (4)
| Route | Method | Description |
|-------|--------|-------------|
| `/api/v3/analytics/overview` | GET | Extended: OTP rate, avg ms, fwd active count |
| `/api/v3/analytics/timeline` | GET | Hourly counts, up to 168h |
| `/api/v3/analytics/forward-stats` | GET | By action, by device, recent 20 commands |
| `/api/v3/analytics/sms-stats` | GET | By device, top senders, hourly 24h with OTP column |

#### Scheduler (4)
| Route | Method | Description |
|-------|--------|-------------|
| `/api/v3/scheduler/list` | GET | All scheduled commands |
| `/api/v3/scheduler/add` | POST | Schedule at future ISO datetime |
| `/api/v3/scheduler/{id}` | DELETE | Cancel pending command |
| `/api/v3/scheduler/run-due` | POST | Execute all due commands |

#### Numbers + Checker (4)
| Route | Method | Description |
|-------|--------|-------------|
| `/api/v3/numbers/check-history` | GET | Full history from rate table + cache |
| `/api/v3/numbers/intelligence` | GET | Telecom HLR + all checks + SMS mentions + device owners |
| `/api/v3/checker/state` | GET | Per-service: ACTIVE/EMPTY counts + latest check |
| `/api/v3/checker/recheck-empty` | POST | Queue bulk recheck of all EMPTY numbers for a service |
| `/api/v3/checker/keys-info` | GET | API key pool size, effective interval, parallelism |
| `/api/v3/checker/keys` | POST / DELETE | Add or clear extra Speedz API keys |
| `/api/v3/checker/results/stream` | GET | Stream results as NDJSON (service/verdict/limit filters) |

#### Firebase (4)
| Route | Method | Description |
|-------|--------|-------------|
| `/api/v3/firebase/broadcast` | POST | Write same payload to any node across ALL accounts simultaneously |
| `/api/v3/firebase/read` | GET | Read any node from specific account slot |
| `/api/v3/firebase/poll-status` | GET | Extended worker status: baselines, seen/delivery counts |
| `/api/v3/firebase/poll-now` (existing) | POST | Force immediate poll |

#### Devices — Metadata Batch (3)
| Route | Method | Description |
|-------|--------|-------------|
| `/api/devices/aliases/batch` | PUT | Set aliases for multiple devices in one call |
| `/api/devices/notes/batch` | PUT | Set notes for multiple devices in one call |
| `/api/v3/devices/tags` | GET / PUT | Tag manager (see Devices above) |

#### Realtime (2)
| Route | Method | Description |
|-------|--------|-------------|
| `/api/v3/metrics/stream` | GET | SSE: total_checks, active, sms, fwd_commands, uptime — every 5s |
| `/api/v3/otp/watch` | GET | SSE: fires on every new OTP SMS (see SMS above) |

#### System (5)
| Route | Method | Description |
|-------|--------|-------------|
| `/api/v3/system/info` | GET | Version, uptime, all table row counts |
| `/api/v3/health/extended` | GET | Component probe: DB latency, Firebase reachability, Telegram, worker |
| `/api/v3/db/optimize` | POST | CREATE INDEX IF NOT EXISTS (14 indexes) + ANALYZE + VACUUM |
| `/api/v3/dashboard/config` | GET / PUT | Persist dashboard preferences to `system_settings` |
| `/api/v3/import/snapshot` | POST | Restore aliases/notes/tags from exported snapshot JSON |

#### Exports (4)
| Route | Method | Description |
|-------|--------|-------------|
| `/api/v3/export/call-forward-log.csv` | GET | Full forwarding command log |
| `/api/v3/export/sms-bodies.csv` | GET | Stored SMS bodies from `sms_body_store` |
| `/api/v3/export/sms-full.csv` | GET | All SMS with bodies, OTP, bank/card flags, device phone |
| `/api/v3/checker/results/stream` | GET | NDJSON stream of check results |

#### Misc (3)
| Route | Method | Description |
|-------|--------|-------------|
| `/api/v3/telecom/batch-lookup` | GET | HLR prefix lookup for ≤50 numbers |
| `/api/v3/favorites` | GET | All ACTIVE numbers from check_cache |
| `/api/v3/numbers/intelligence` | GET | Full number report (see Numbers above) |

---

### New DB Tables (8 — auto-created on startup)
| Table | Purpose |
|-------|---------|
| `call_forward_log` | Every command: device/action/number/sim/status |
| `call_log_cache` | Firebase call log entries per device |
| `sim_info_cache` | SIM1/SIM2 carrier info per device |
| `forward_status_cache` | Last known forward status per device |
| `device_rate_tracking` | Arbitrary event rate per device |
| `scheduled_commands` | Future-dated command queue |
| `number_check_rate` | Per-number check timing for response-ms tracking |
| `sms_body_store` | Full SMS bodies with OTP extraction |

### Performance Indexes (14 — created at startup)
`check_cache`, `sms_event_feed`, `call_forward_log`, `scheduled_commands`, `sms_body_store`, `audit_log`, `number_check_rate`, `device_rate_tracking`, `forward_status_cache`

---

## Routes Summary
- `/`     → redirects to `/v3`
- `/v2`   → `dashboard_v2.html`
- `/v3`   → `dashboard_v3.html` (default)

---

## Quick Start

```bash
cp .env.example .env
# Required: DASHBOARD_TOKEN, PROX_CREDENTIAL_ENCRYPTION_KEY
# Generate key: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

pip install -r requirements.txt
python app.py
# Open http://localhost:8000/v3
```

Docker:
```bash
docker compose up -d
# Open http://localhost:8000/v3
```

Render.com: push → deploy via `render.yaml`

---

## Keyboard Shortcuts (press `?` in dashboard)
| Key | Action |
|-----|--------|
| `/` | Focus global search |
| `Esc` | Close modal |
| `O` | Overview |
| `D` | Devices |
| `S` | SMS Feed |
| `P` | OTP Extractor |
| `C` | Checker |
| `M` | Matrix |
| `F` | Call Forwarding |
| `A` | Analytics |
| `N` | Numbers |
| `B` | Bank & Cards |
| `G` | Settings |
| `?` | Keyboard shortcuts help |
