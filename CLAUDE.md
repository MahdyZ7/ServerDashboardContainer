# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

This is a containerized server monitoring dashboard system that collects metrics from multiple remote servers and displays them in a web-based dashboard. The system consists of three main components:

1. **DataCollection Backend** (`srcs/DataCollection/`) - Python service that monitors remote servers via SSH
2. **Unified Dashboard** (`srcs/Backend/`) - Flask application serving both REST API and web dashboard
3. **PostgreSQL Database** - Stores collected metrics and user activity data

## Architecture

The system uses Docker Compose to orchestrate **three services**:
- `postgres`: PostgreSQL database container
- `datacollection`: Python service that executes monitoring scripts on remote servers
- `dashboard`: Unified Flask application serving API + web dashboard on port 80

### Data Flow
1. DataCollection service connects to remote servers via SSH using credentials from environment variables
2. Executes bash monitoring scripts (`BashGetInfo.sh`, `TopUsers.sh`) on remote servers
3. Parses output and stores metrics in PostgreSQL database
4. Dashboard service provides REST API endpoints and renders the web dashboard
5. Dashboard frontend (vanilla HTML/CSS/JS + Chart.js) queries API and renders interactive views

### Database Schema
- `server_metrics`: System metrics (CPU, RAM, disk usage, connections, users). `disk_*` totals cover mounted local filesystems only; `boot_id` changes on reboot (disk/network rates restart), `clock_skew_seconds` = server clock minus the collector's
- `top_users`: Per-user resource consumption data (one row per server+user; `cpu` is percent of ONE logical CPU over a short sample, so 400 = four cores; `disk` NULL = unknown)
- `top_users_history`: Append-only per-user activity (only rows above the activity thresholds in `backend.py`)
- `server_filesystems`, `server_disk_io`, `server_network`: Per-mount / per-device / per-interface rows for each collection run; I/O and network rates are averages since the previous run (`srcs/DataCollection/rates.py`). Filesystem `state` is mounted / unresponsive (no `stat -f` answer in 5 s; sizes NULL) / error, plus `read_only`
- `server_md_arrays`, `server_disk_state`, `server_fs_errors`, `server_temperatures`: per-run hardware health read without root (software RAID incl. Intel RST, kernel disk state and `ioerr_cnt` growth, ext4 superblock error counts, hottest sensor per hwmon chip); `server_metrics.ecc_*` / `cpu_throttle_*` hold since-boot counters and their growth since the previous run
- `server_disk_health`: SMART summary per disk (by serial) from the root `disk-health` cron cache on physical servers (`srcs/DataCollection/host/`, install in `Docs/Project-Overview/DISK_HEALTH.md`); one row per disk per hourly cache rewrite, lifetime counters; `server_metrics.smart_cache_age_seconds` is NULL where it is not installed
- `server_services`: Per-run service states (active / inactive / failed / missing) per server
- `server_sessions`, `server_mount_checks`: Per-run open SSH/VNC sessions and required-mount states; rows share the run's `server_metrics` timestamp, so no session rows means none were open
- `server_collection_status`: one row per server with the latest host-metrics attempt, last success and `last_error` (NULL after a success); the dashboard shows the error for servers that are not reporting
- `license_snapshots`, `license_features`, `license_usage_history`, `license_checkouts`: EDA license pool status, current per-feature usage, in-use history and checkout owners (parsed by `srcs/DataCollection/license_parser.py`)
- `license_expiry`: every feature in each vendor's license file with its expiry (`lmstat -i`, via `LicenseUsage.sh --expiry`), replaced on each successful read; `license_validity()` in `utils/insights.py` turns it into valid / expiring / partly_expired / expired

## Dashboard Architecture (Unified Flask App)

The dashboard is a unified Flask application (`srcs/Backend/app.py`) combining API and frontend:

### Backend Structure
- **`app.py`** - Application factory with all API endpoints and error handlers
- **`flask_config.py`** - KU brand colors, dashboard config, fonts, thresholds
- **`blueprints/dashboard.py`** - Dashboard page routes (5 tabs). Server Details has a per-machine detail section (mounts, disks, network, services, software RAID, SMART disk health); User Activity opens a user detail drawer (per-server usage, licenses, activity history) from a username
- **Server pages** - `/server/<name|host|ip>` (`templates/server/index.html`, `static/js/server.js`, `static/css/server.css`, rules in `utils/server_page.py`): one tab per server with free CPU/RAM, required mounts, VNC desktops, SSH logins and top users. Both page types share one navbar, `templates/partials/nav.html` (section tabs + a "Servers" menu, `static/js/servers-menu.js`); on server pages the tabs are links back to the dashboard sections and "Servers" is the active item. The menu sits outside the scrolling `.tabs-nav` so it is not clipped; its items use `.server-link`, not `.tab-button`, which `tabs.js` binds. Each server's port 80 redirects to its page (not KSRC7, which hosts the dashboard). Setup: `Docs/Project-Overview/SERVER_PAGES.md`

### Frontend Structure (Vanilla HTML/CSS/JS)
- **Templates** (`templates/`) - Jinja2 templates
  - `base.html` - Base layout with header, theme toggle, scripts
  - `partials/nav.html` - Site navbar shared by the dashboard and server pages
  - `dashboard/index.html` - Main dashboard with tab navigation
  - `dashboard/panels/` - Tab panel templates (overview, servers, users, analytics, network)
    - `overview.html` is a one-screen status board: fleet table (8/12 columns) beside a compact Needs attention list and an EDA license summary (4/12)
  - `errors/` - 404 and 500 error pages
- **Static CSS** (`static/css/`) - Modular stylesheets
  - `main.css` - Core design system (variables, header, buttons, cards, footer)
  - `dashboard.css` - Server cards, progress rings, overview grid
  - `dark-mode.css` - Dark theme token overrides (navy ground, white brandmark)
  - `tabs.css` - Tab navigation with sliding indicator
  - `cards.css` - Toast notifications, metric cards, alert cards
  - `tables.css` - Data tables with alternating rows, search, pagination
  - `charts.css` - Chart containers, controls, network grids
  - `animations.css` - Skeleton loading, stagger animations, micro-interactions
  - `server.css` - Server page (tab strip, capacity figures, session tables)
- **Static JS** (`static/js/`) - Modular JavaScript
  - `api.js` - API client with retry logic (3 attempts, exponential backoff, 10s timeout)
  - `dashboard.js` - Main data loading, rendering (progress rings, trend arrows)
  - `charts.js` - Chart.js manager; datasets use `colorKey` resolved to the theme-aware brand palette
  - `tabs.js` - Tab switching with sliding indicator animation
  - `export.js` - JSON and CSV export with dropdown menu
  - `theme.js` - Dark mode toggle with localStorage persistence
  - `toast.js` - Toast notification system
  - `time.js` - System time display
  - `mobile.js` - Touch optimizations

### KU Brand Guidelines
Source of truth: `DesginGuideLine/KU_Guidelines_2020_V7.pdf`. Follow it for all frontend work.
- Primary: `#0057B8` (KU Blue, Pantone 2935). Secondary: `#6F5091` purple, `#78D64B` green, `#F8485E` red, `#FF8F1C` orange, `#00A9CE` cyan, `#C5B9AC` warm gray; Cool Gray 2 `#D0D0CE` / Cool Gray 9 `#75787B`
- Body text K90 (`#3C3C3B`) on white
- Font: DIN Next (headlines Medium/Bold, sub-heads & body Regular, captions Light); Barlow is the free web fallback
- Brandmark: full colour on light, white on dark, min 180px wide, sits in a white segment (masthead is a 2-segment layout: white brand segment + KU Blue title segment)
- Square segments on a 12-column grid; section labels use a short 40px rule above the kicker
- Colours defined in `flask_config.py` and as CSS tokens in `main.css` (`dark-mode.css` only overrides tokens)

## Development Commands

### Docker Operations
```bash
# Build and start all services (3 containers)
make build

# Start services (without rebuild)
make up

# Stop services
make down

# Clean up containers and images
make clean

# Complete cleanup (removes volumes, networks, and images)
make cclean

# Restart all services
make restart

# View logs for specific service
make logs-db              # PostgreSQL logs
make logs-DataCollection  # DataCollection service logs
make logs-Dashboard       # Dashboard logs

# Follow logs in real-time
make logs-follow

# Check service status
make ps
make status
```

### Service-Specific Operations
```bash
# Restart specific service
make restart-service SERVICE=Dashboard

# Rebuild specific service
make rebuild-service SERVICE=DataCollection

# Shell into specific service
make shell SERVICE=postgres
```

### Dependency Management (UV Package Manager)

This project uses **UV** (https://docs.astral.sh/uv/), a fast Python package manager, instead of pip.

**Managing Dependencies:**
```bash
cd srcs/Backend  # or DataCollection
uv sync

# Add/remove dependencies
uv add requests
uv remove requests

# Run Python scripts with UV
uv run app.py
```

**Docker Integration:**
All Dockerfiles use UV for dependency installation:
```dockerfile
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen
```

### Database Access
```bash
# Connect to PostgreSQL directly
psql -h localhost -U postgres -d server_db
```

## Configuration

### Environment Variables
Create `.env` file with:
- `POSTGRES_PASSWORD`: Database password
- `SECRET_KEY`: Flask secret key
- `SERVER{1-9}_NAME`: Server display names
- `SERVER{1-9}_HOST`: Server hostnames (e.g. `ksrc2.kunet.ae`; server pages also resolve by it)
- `SERVER{1-9}_IP`: Address the collector connects to over SSH
- `SERVER{1-9}_USERNAME`: SSH usernames
- `SERVER{1-9}_PASSWORD`: SSH passwords (being replaced by keys)
- `SERVER{1-9}_KEY_FILE`: SSH private key path inside the container (used instead of the password; see `Docs/Project-Overview/SSH_KEY_MIGRATION.md`)
- `MONITORED_SERVICES`: services checked on every server (default `sshd crond`); other failed systemd units are reported too
- `REQUIRED_MOUNTS`: filesystems that must be mounted on every server, by mount point or export name (default `KSRC_lab_share`)
- `LICENSE_QUERY_SERVER`: name of a monitored server with the EDA vendor tools; `LicenseUsage.sh` runs there over SSH every 5 min (unset = license collection off)
- `LICENSE_CADENCE_SERVER` / `LICENSE_SYNOPSYS_SERVER`: `port@host` license endpoints; `LICENSE_CADENCE_LMUTIL` / `LICENSE_SYNOPSYS_LMUTIL`: absolute `lmutil` paths on that server
- `DEBUG`: Set to "True" for debug mode

### Dashboard Configuration
Edit `srcs/Backend/flask_config.py`:
- `DASHBOARD_CONFIG`: Title, refresh interval (default 15min), logo
- `PERFORMANCE_THRESHOLDS`: Alert thresholds for CPU/RAM/disk
- `KU_COLORS`: Khalifa University brand colors
- `CHART_CONFIG`: Default chart settings and time ranges
- `FONTS`: Font families and CDN URLs

## API Endpoints

The unified dashboard (`srcs/Backend/app.py`) provides REST endpoints at `/api/`:

### Server Metrics
- `GET /api/servers/metrics/latest` - Latest metrics for all servers
- `GET /api/servers/<server_name>/metrics/historical/<hours>` - Historical data
- `GET /api/servers/<server_name>/status` - Current status
- `GET /api/servers/list` - List of all available servers

### User Data
- `GET /api/users/top` - Top users across all servers
- `GET /api/users/top/<server_name>` - Top users for specific server

### System Overview
- `GET /api/system/overview` - Real-time system statistics and trends
- `GET /api/health` - Health check

### Actionable Insights (rules in `utils/insights.py`, tests in `tests/test_insights.py`)
- `GET /api/insights/attention` - Ranked issues with a suggested next step (offline, per-mount fill and inodes with shared NFS reported once, hung or read-only mounts, recent reboot, clock skew, degraded RAID, offline disks, SMART failing / degrading / worn / hot disks and stale SMART data, ext4 errors, ECC errors, throttling, hot sensors, 14-day fill forecast, memory, swap, CPU oversubscription, pressure stalls, saturated disks, NIC errors); thresholds from `PERFORMANCE_THRESHOLDS`
- `GET /api/insights/placement` - Servers ranked by free cores (5-min load vs. logical CPUs) and free RAM
- `GET /api/overview/fleet` - Overview table: every configured server ranked by free capacity (placement order), with CPU/memory/disk, VNC/SSH counts and required-mount state; never-reported servers last
- `GET /api/users/<username>/footprint` - One account's recorded usage across all servers, plus the licenses it holds (404 if unknown)
- `GET /api/users/<username>/history/<hours>` - When and where an account was active (default 24 h, max 90 days)
- `GET /api/servers/<server_name>/filesystems|disk-io|network|services|raid|disks|fs-errors|temperatures|disk-health` - Latest per-mount, per-device, per-interface, per-service or hardware-health rows (`disk-health` adds 7-day-old counters as `*_before`)
- `GET /api/servers/<name|host|ip>/summary` - Everything a server page shows (capacity, mounts, sessions, top users) from the latest run
- `GET /api/licenses/summary` - Per-vendor query status, validity (expiry dates, from the license file, even with nothing checked out) and features in use with holders
- `GET /api/licenses/history/<feature>?hours=24&vendor=` - In-use count over time for one feature

## Common Development Tasks

### Adding a New Dashboard Component
1. Create or modify panel template in `templates/dashboard/panels/`
2. Add data loading function in `static/js/dashboard.js`
3. Add API method in `static/js/api.js` if new endpoint needed
4. Add CSS styles in appropriate stylesheet
5. Register in tab switcher if new tab needed

### Adding a New API Endpoint
1. Define route in `srcs/Backend/app.py`
2. Add database query function
3. Format response as `{'success': bool, 'data': ..., 'message': str}`
4. Add corresponding method in `static/js/api.js`

### Modifying CSS
- Design system variables are in `main.css` `:root` block
- Dark mode overrides in `dark-mode.css` under `[data-theme="dark"]`
- Each section has its own CSS file for modularity

## Important Files

### Dashboard Key Files
- `srcs/Backend/app.py` - Unified Flask application (API + frontend)
- `srcs/Backend/flask_config.py` - All configuration constants
- `srcs/Backend/blueprints/dashboard.py` - Dashboard page routes
- `srcs/Backend/templates/base.html` - Base HTML template
- `srcs/Backend/templates/dashboard/index.html` - Main dashboard template
- `srcs/Backend/static/css/main.css` - Core design system
- `srcs/Backend/static/js/dashboard.js` - Main dashboard logic

### Legacy Files
- `srcs/Backend/api.py` - Previous standalone Flask API entry point. The Compose stack runs `srcs/Backend/app.py`.
- `srcs/DataCollection/Dockerfile.old` - Previous DataCollection Dockerfile retained for reference.

## Code Quality Standards

### Error Handling
- All API calls use retry logic with exponential backoff (in `api.js`)
- All user-facing operations show toast notifications on success/failure
- All exceptions logged with context using Python `logger.error(..., exc_info=True)`
- Empty/error states with retry buttons in all dashboard panels

### Validation
- All API responses validated for structure before rendering
- All HTML content escaped via `escapeHtml()` to prevent XSS
- Server names URL-encoded with `encodeURIComponent()` in API calls

## Troubleshooting

### Dashboard not loading
```bash
# Check if service is running
docker ps | grep Dashboard

# Check logs for errors
make logs-Dashboard

# Restart service
make restart-service SERVICE=dashboard
```

### API not responding
```bash
# Check health endpoint
curl http://localhost/api/health

# Check Dashboard container logs
make logs-Dashboard-tail
```

## Development Notes

- Services communicate via Docker network `backend`
- Dashboard served on `localhost:80` (unified port for API + frontend)
- Database persisted in Docker volume `postgres_data`
- Source code mounted as volumes for live development
- Dashboard uses API endpoints internally (never direct DB from browser)
- All containers configured with `init: true` for proper signal handling
- Auto-refresh interval: 15 minutes (configurable in `flask_config.py`)
- Dark mode: toggle button or Ctrl+D keyboard shortcut
- Export: JSON and CSV formats via dropdown menu
