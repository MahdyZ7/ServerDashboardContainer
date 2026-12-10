# Dashboard (srcs/Backend)

Unified Flask application (`app.py`) serving the REST API and the web dashboard (vanilla HTML/CSS/JS + Chart.js). `api.py` is a legacy standalone entry point; the Compose stack runs `app.py`.

## Structure notes
- **`blueprints/dashboard.py`** - Dashboard page routes (5 tabs). Server Details has a per-machine detail section (memory events, open files, clock, pending reboot, mounts, GPUs, NFS mounts, disks, network with link state, services, software RAID, SMART disk health; the GPU and NFS tables appear only when the server has them, and GPU live columns only when a card reports figures); User Activity opens a user detail drawer (per-server usage, licenses, activity history) from a username
- **Server pages** - `/server/<name|host|ip>` (`templates/server/index.html`, `static/js/server.js`, `static/css/server.css`, rules in `utils/server_page.py`): one tab per server with free CPU/RAM, required mounts, VNC desktops, SSH logins and top users. Both page types share one navbar, `templates/partials/nav.html` (section tabs + a "Servers" menu, `static/js/servers-menu.js`); on server pages the tabs are links back to the dashboard sections and "Servers" is the active item. The menu sits outside the scrolling `.tabs-nav` so it is not clipped; its items use `.server-link`, not `.tab-button`, which `tabs.js` binds. Each server's port 80 redirects to its page (not KSRC7, which hosts the dashboard). Setup: `Docs/Project-Overview/SERVER_PAGES.md`
- `templates/dashboard/panels/overview.html` is a one-screen status board: fleet table (8/12 columns) beside a compact Needs attention list and an EDA license summary (4/12). The fleet's "Job needs" filters (instruction set, ECC, CUDA GPU, free RAM; saved in localStorage) re-rank it through the API; the hardware line under each server name (`hardwareLine`; the table stays at 6 columns), the Server Details spec rows (`hardwareRows`) and the server page lede all read the `hardware` profile (its `gpus` list, CUDA cards first, comes from `gpu_summary()`; graphics-only cards are listed in specs but never in the fleet line) from `hardware_profile()` in `utils/insights.py`
- `static/js/charts.js`: datasets use `colorKey` resolved to the theme-aware brand palette
- `static/js/api.js`: retry logic (3 attempts, exponential backoff, 10s timeout)

## KU Brand Guidelines
Source of truth: `DesginGuideLine/KU_Guidelines_2020_V7.pdf`. Follow it for all frontend work.
- Primary: `#0057B8` (KU Blue, Pantone 2935). Secondary: `#6F5091` purple, `#78D64B` green, `#F8485E` red, `#FF8F1C` orange, `#00A9CE` cyan, `#C5B9AC` warm gray; Cool Gray 2 `#D0D0CE` / Cool Gray 9 `#75787B`
- Body text K90 (`#3C3C3B`) on white
- Font: DIN Next (headlines Medium/Bold, sub-heads & body Regular, captions Light); Barlow is the free web fallback
- Brandmark: full colour on light, white on dark, min 180px wide, sits in a white segment (masthead is a 2-segment layout: white brand segment + KU Blue title segment)
- Square segments on a 12-column grid; section labels use a short 40px rule above the kicker
- Colours defined in `flask_config.py` and as CSS tokens in `main.css` `:root` (`dark-mode.css` only overrides tokens under `[data-theme="dark"]`)

## Conventions
- API responses are `{'success': bool, 'data': ..., 'message': str}`; add a matching method in `static/js/api.js` for each new endpoint
- The browser only talks to the API, never the DB directly
- User-facing operations show toast notifications on success/failure; every panel has empty/error states with retry buttons
- Exceptions logged with context via `logger.error(..., exc_info=True)`
- Validate API response structure before rendering; escape HTML via `escapeHtml()`; URL-encode server names with `encodeURIComponent()`
