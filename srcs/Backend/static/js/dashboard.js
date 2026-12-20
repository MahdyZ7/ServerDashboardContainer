/**
 * Dashboard Main JavaScript
 * Handles data loading and rendering for all dashboard sections
 * Features: circular progress rings, animated number transitions, skeleton loading
 */

(function() {
    'use strict';

    let refreshInterval = null;
    let countdownInterval = null;
    let lastUpdatedTime = null;
    let nextRefreshTime = null;
    let analyticsControlsBound = false;

    /**
     * Initialize dashboard
     */
    function initializeDashboard() {
        setupAutoRefresh();
        setupRefreshButton();
        setupExportDropdown();
        bindUserTableControls();
        loadInitialData();
    }

    /**
     * Setup automatic refresh with countdown
     */
    function setupAutoRefresh() {
        const interval = DASHBOARD_CONFIG.refreshInterval;

        if (refreshInterval) clearInterval(refreshInterval);
        if (countdownInterval) clearInterval(countdownInterval);

        nextRefreshTime = Date.now() + interval;

        refreshInterval = setInterval(() => {
            refreshActiveTab();
            nextRefreshTime = Date.now() + interval;
        }, interval);

        countdownInterval = setInterval(updateCountdown, 1000);
    }

    /**
     * Update countdown display
     */
    function updateCountdown() {
        const el = document.getElementById('refresh-countdown');
        if (!el || !nextRefreshTime) return;

        const remaining = Math.max(0, nextRefreshTime - Date.now());
        const minutes = Math.floor(remaining / 60000);
        const seconds = Math.floor((remaining % 60000) / 1000);
        el.textContent = `Next refresh in ${minutes}:${String(seconds).padStart(2, '0')}`;
    }

    /**
     * Setup manual refresh button
     */
    function setupRefreshButton() {
        const refreshBtn = document.getElementById('refresh-button');
        if (refreshBtn) {
            refreshBtn.addEventListener('click', () => {
                refreshBtn.classList.add('spinning');
                refreshActiveTab().finally(() => {
                    setTimeout(() => refreshBtn.classList.remove('spinning'), 500);
                    nextRefreshTime = Date.now() + DASHBOARD_CONFIG.refreshInterval;
                });
            });
        }
    }

    /**
     * Setup export dropdown
     */
    function setupExportDropdown() {
        const exportBtn = document.getElementById('export-button');
        const exportMenu = document.getElementById('export-menu');
        if (!exportBtn || !exportMenu) return;

        exportBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            exportMenu.classList.toggle('show');
        });

        document.addEventListener('click', () => {
            exportMenu.classList.remove('show');
        });
    }

    /**
     * Load initial data based on active tab
     */
    function loadInitialData() {
        const activePanel = document.querySelector('.tab-panel.active');
        if (activePanel) {
            const tabId = activePanel.id.replace('-panel', '');
            loadTabData(tabId);
        }
    }

    /**
     * Refresh active tab
     */
    async function refreshActiveTab() {
        const activePanel = document.querySelector('.tab-panel.active');
        if (activePanel) {
            const tabId = activePanel.id.replace('-panel', '');
            await loadTabData(tabId);
        }
    }

    /**
     * Load data for specific tab
     */
    async function loadTabData(tabId) {
        try {
            switch (tabId) {
                case 'overview':
                    await loadServerGrid();
                    break;
                case 'servers':
                    await Promise.all([loadSystemOverview(), loadEnhancedServerCards()]);
                    break;
                case 'users':
                    await loadUserActivity();
                    break;
                case 'analytics':
                    await loadPerformanceAnalytics();
                    break;
                case 'network':
                    await loadNetworkMonitor();
                    break;
            }
            updateLastRefreshTime();
        } catch (error) {
            console.error('Error loading tab data:', error);
            Toast.error('Failed to load dashboard data');
        }
    }

    /**
     * Update last refresh time
     */
    function updateLastRefreshTime() {
        lastUpdatedTime = new Date();
        const element = document.getElementById('last-updated-time');
        if (element) {
            element.textContent = `Last updated: ${formatTimestamp(lastUpdatedTime)}`;
        }
    }

    function formatTimestamp(date) {
        return date.toLocaleString('en-US', {
            month: 'short', day: 'numeric',
            hour: '2-digit', minute: '2-digit', second: '2-digit',
            hour12: false
        });
    }

    // Expose tab loaders globally
    window.loadServerGrid = loadServerGrid;
    window.loadSystemOverview = loadSystemOverview;
    window.loadEnhancedServerCards = loadEnhancedServerCards;
    window.loadUserActivity = loadUserActivity;
    window.loadPerformanceAnalytics = loadPerformanceAnalytics;
    window.loadNetworkMonitor = loadNetworkMonitor;

    /**
     * Map a utilisation percentage to a status tone (CSS custom property)
     */
    function getPercentageColor(value) {
        if (value > 90) return 'var(--ku-danger)';
        if (value > 70) return 'var(--ku-warning)';
        return 'var(--ku-primary)';
    }

    /**
     * Split a percentage into figure + unit markup: 42<small>%</small>
     */
    function pctFigure(value, digits = 0) {
        return `${value.toFixed(digits)}<small>%</small>`;
    }

    /**
     * Build a plain-English summary of fleet health for the overview lede
     */
    // Lede combines connectivity (from latest metrics) with the attention queue
    const ledeState = { total: null, reporting: null, issues: null };

    function renderOverviewLede(rows) {
        ledeState.total = rows.length;
        ledeState.reporting = rows.filter(r => r.status !== 'offline').length;
        updateLede();
    }
    function updateLede() {
        const lede = document.getElementById('overview-lede');
        if (!lede || ledeState.total === null) return;

        const { total, reporting, issues } = ledeState;
        const parts = [reporting === total
            ? `All <strong>${total}</strong> servers reporting`
            : `<strong>${reporting} of ${total}</strong> servers reporting`];
        if (issues) {
            if (issues.critical) parts.push(`<strong class="lede-crit">${issues.critical} critical</strong>`);
            if (issues.warning) parts.push(`<strong class="lede-warn">${issues.warning} ${issues.warning === 1 ? 'warning' : 'warnings'}</strong>`);
            if (!issues.critical && !issues.warning) parts.push('nothing needs attention');
        }
        lede.innerHTML = parts.join(' · ');
    }
    /**
     * Overview: fleet table, attention list and license summary
     */
    async function loadServerGrid() {
        const body = document.getElementById('fleet-body');
        if (!body) return;
        loadAttention();
        loadOverviewLicenses();
        bindFleetFilters();
        await loadFleet();
    }

    /**
     * Fleet table only (the job-requirement filters reload just this)
     */
    async function loadFleet() {
        const body = document.getElementById('fleet-body');
        if (!body) return;
        const requirements = readFleetFilters();
        try {
            const response = await API.getFleet(requirements);
            if (!response.success) throw new Error(response.error || 'Bad response');
            const rows = response.data || [];
            renderOverviewLede(rows);  // filters reorder rows, never drop them
            window.ServersMenu?.mark(rows.map(r => ({ server_name: r.server_name, online: r.status !== 'offline' })));
            body.innerHTML = rows.length ? rows.map(renderFleetRow).join('') : `
                <tr><td colspan="${FLEET_COLUMNS}" class="table-empty">No server data yet.</td></tr>`;
        } catch (error) {
            console.error('Error loading fleet:', error);
            body.innerHTML = `<tr><td colspan="${FLEET_COLUMNS}" class="table-empty">
                Failed to load server data.
                <button class="btn btn-secondary" onclick="loadServerGrid()"><i class="fas fa-sync-alt" aria-hidden="true"></i> Retry</button>
            </td></tr>`;
            Toast.error('Failed to load server metrics');
        }
    }

    const FLEET_COLUMNS = 6;
    const FLEET_FILTER_KEY = 'fleetJobRequirements';

    /** Job requirements from the filter form, e.g. { min_isa: '3', ecc: true } */
    function readFleetFilters() {
        const form = document.getElementById('fleet-filters');
        if (!form) return {};
        const req = {};
        if (form.min_isa.value) req.min_isa = form.min_isa.value;
        if (form.ecc.checked) req.ecc = true;
        if (form.gpu?.checked) req.gpu = true;
        const ram = parseFloat(form.min_free_ram_gb.value);
        if (ram > 0) req.min_free_ram_gb = ram;
        form.querySelector('.fleet-filters-clear').hidden = !Object.keys(req).length;
        return req;
    }

    function bindFleetFilters() {
        const form = document.getElementById('fleet-filters');
        if (!form || form.dataset.bound) return;
        form.dataset.bound = '1';
        try {
            const saved = JSON.parse(localStorage.getItem(FLEET_FILTER_KEY) || '{}');
            form.min_isa.value = saved.min_isa || '';
            form.ecc.checked = !!saved.ecc;
            if (form.gpu) form.gpu.checked = !!saved.gpu;
            form.min_free_ram_gb.value = saved.min_free_ram_gb || '';
        } catch (e) { /* ignore a corrupt saved filter */ }
        let timer;
        const apply = () => {
            clearTimeout(timer);
            timer = setTimeout(() => {
                localStorage.setItem(FLEET_FILTER_KEY, JSON.stringify(readFleetFilters()));
                loadFleet();
            }, 250);
        };
        form.addEventListener('change', apply);
        form.addEventListener('input', e => { if (e.target.name === 'min_free_ram_gb') apply(); });
        form.addEventListener('reset', () => setTimeout(apply));
        form.addEventListener('submit', e => { e.preventDefault(); apply(); });
    }

    /**
     * One short line under the server name: "4.0 GHz · v4 · ECC"; the CPU model,
     * extensions and memory modules are in its tooltip
     */
    function hardwareLine(hw) {
        if (!hw) return '';
        const ghz = hw.cpu_max_ghz || hw.cpu_base_ghz;
        const ecc = { yes: 'ECC', no: 'no ECC' }[hw.ecc] || (hw.virtual_machine ? 'VM' : null);
        const parts = [ghz ? `${ghz.toFixed(1)} GHz` : null, hw.isa_level ? `v${hw.isa_level}` : null, ecc].filter(Boolean);
        const gpu = gpuToken(hw);
        if (!parts.length && !gpu) return '';
        const memory = hw.mem_type ? `${hw.mem_type}${hw.mem_speed_mts ? `-${hw.mem_speed_mts}` : ''}` : null;
        const title = [hw.cpu_model_full, hw.isa_name, hw.cpu_extensions?.length ? `Extensions: ${hw.cpu_extensions.join(', ')}` : null,
            memory ? `Memory: ${memory}${hw.dimms_populated ? `, ${hw.dimms_populated} of ${hw.dimm_slots ?? '?'} slots used` : ''}` : null,
            ...(hw.gpus || []).map(g => `GPU: ${g.name} (${g.verdict})`)]
            .filter(Boolean).join('\n');
        const text = escapeHtml(parts.join(' · '));
        // The GPU gets its own line so the server column stays narrow
        const gpuHtml = gpu ? `<span class="fleet-hw-gpu${gpu.warn ? ' is-warn' : ''}">${escapeHtml(gpu.text)}</span>` : '';
        return `<span class="fleet-hw${hw.ecc === 'no' ? ' is-warn' : ''}" title="${escapeHtml(title)}">${text}${gpuHtml}</span>`;
    }

    /**
     * GPU token for the hardware line: the CUDA GPUs ("2× RTX A4000"), or a warning for an
     * NVIDIA card CUDA cannot use. Graphics-only cards (server VGA, old AMD FirePro) add nothing.
     */
    function gpuToken(hw) {
        const gpus = hw?.gpus || [];
        const cuda = gpus.filter(g => g.cuda);
        if (cuda.length) {
            const names = [...new Set(cuda.map(g => g.short_name))];
            const label = names.length === 1 ? `${cuda.length > 1 ? `${cuda.length}× ` : ''}NVIDIA ${names[0]}` : `${cuda.length} NVIDIA GPUs`;
            const lost = gpus.some(g => g.status === 'not_responding');
            return { text: lost ? `${label} · one lost` : label, warn: lost };
        }
        if (gpus.some(g => g.status === 'not_responding')) return { text: 'GPU not responding', warn: true };
        if (gpus.some(g => g.vendor === 'NVIDIA')) return { text: 'NVIDIA GPU · no driver', warn: true };
        return null;
    }

    /**
     * Capacity cell: a bar filled to the share in use, then free / total.
     * Bars are all the same length; the label carries the server's size.
     */
    function capacityCell(free, total, unit) {
        if (free == null || !total) return '<span class="cell-muted">—</span>';
        const used = Math.min(100, Math.max(0, (total - free) / total * 100));
        const fmt = v => unit ? Math.round(v) : Math.round(v * 10) / 10;
        return `<div class="fleet-cap" title="${used.toFixed(0)}% in use">
            <span class="fleet-cap-track"><i style="width:${used}%;background:${getPercentageColor(used)}"></i></span>
            <span class="fleet-cap-label"><strong>${fmt(free)}</strong><small> / ${Math.round(total)}${unit ? ` ${unit}` : ''} free</small></span>
        </div>`;
    }

    function ageText(minutes) {
        if (minutes == null) return 'never reported';
        if (minutes < 120) return `${minutes} min ago`;
        if (minutes < 48 * 60) return `${Math.round(minutes / 60)} h ago`;
        return `${Math.round(minutes / 1440)} days ago`;
    }

    const MOUNT_MARK = {
        mounted: ['fa-check', 'is-ok', 'mounted'],
        missing: ['fa-xmark', 'is-crit', 'not mounted'],
        unresponsive: ['fa-triangle-exclamation', 'is-warn', 'not responding'],
    };

    function renderFleetRow(r) {
        const name = escapeHtml(r.server_name);
        const link = `<a class="server-page-link" href="/server/${encodeURIComponent(r.server_name)}">${name}</a>`;
        if (r.status === 'offline') {
            return `<tr class="fleet-row is-offline">
                <td class="fleet-server"><span class="status-dot status-offline" aria-hidden="true"></span>${link}</td>
                <td colspan="${FLEET_COLUMNS - 1}" class="cell-muted">Not reporting${r.last_error ? ` — ${escapeHtml(r.last_error)}` : ''} · ${r.minutes_since_update == null ? 'never reported' : `last data ${ageText(r.minutes_since_update)}`}</td>
            </tr>`;
        }
        const dot = r.status === 'warning' ? 'status-warning' : '';
        const star = r.best_for ? `<span class="best-star" title="Best place for a new job">★</span>` : '';
        const unmet = r.unmet && r.unmet.length
            ? `<span class="fleet-unmet">${escapeHtml(r.unmet.join(' · '))}</span>` : '';
        const lab = !r.detail_collected ? '<span class="cell-muted" title="Checked from the next collection">—</span>'
            : r.mounts.length ? r.mounts.map(m => {
                const [icon, tone, label] = MOUNT_MARK[m.state] || ['fa-question', 'is-warn', m.state];
                return `<i class="fas ${icon} mount-mark ${tone}" title="${escapeHtml(m.name)}: ${escapeHtml(label)}"></i><span class="visually-hidden">${escapeHtml(m.name)} ${escapeHtml(label)}</span>`;
            }).join(' ') : '<span class="cell-muted">—</span>';
        const disk = r.disk_percentage != null ? Math.round(parseFloat(r.disk_percentage)) : null;
        const diskTone = disk > 90 ? 'is-crit' : disk > 70 ? 'is-warn' : '';
        const count = (n, inUse, kind, word) =>
            `<span title="${inUse} ${word}"><strong>${n}</strong> ${kind}</span>`;
        const sessions = !r.detail_collected ? '<span class="cell-muted">—</span>'
            : count(r.vnc, r.vnc_in_use, 'VNC', 'with a viewer connected') + count(r.ssh, r.ssh_in_use, 'SSH', 'active in the last 30 min');
        return `<tr class="fleet-row${unmet ? ' is-unmet' : ''}">
            <td class="fleet-server"><span class="status-dot ${dot}" aria-hidden="true"></span>${link}${star}${hardwareLine(r.hardware)}${unmet}</td>
            <td>${capacityCell(r.free_cores, r.virtual_cpus, '')}</td>
            <td>${capacityCell(r.free_ram_gb, r.ram_total_gb, 'GB')}</td>
            <td class="cell-numeric">${disk != null ? `<span class="fleet-disk ${diskTone}">${disk}%</span>` : '—'}</td>
            <td class="fleet-sessions">${sessions}</td>
            <td class="col-center">${lab}</td>
        </tr>`;
    }
    /**
     * Needs attention: critical and warning items as one-line entries (detail on
     * expand); beyond ATTENTION_VISIBLE, and all info items, behind toggles
     */
    const ATTENTION_VISIBLE = 5;

    async function loadAttention() {
        const list = document.getElementById('attention-list');
        const counts = document.getElementById('attention-counts');
        if (!list) return;

        try {
            const response = await API.getAttentionItems();
            if (!response.success) throw new Error(response.error || 'Bad response');
            const items = response.data || [];

            const tally = { critical: 0, warning: 0, info: 0 };
            items.forEach(i => { tally[i.severity] = (tally[i.severity] || 0) + 1; });
            ledeState.issues = tally;
            updateLede();
            if (counts) {
                counts.innerHTML = ['critical', 'warning', 'info']
                    .filter(k => tally[k])
                    .map(k => `<span class="count-chip sev-${k}">${tally[k]} ${k}</span>`)
                    .join('');
            }

            if (items.length === 0) {
                list.innerHTML = `<p class="attention-clear"><strong>Nothing needs attention.</strong>
                    Every reporting server is within its thresholds.</p>`;
                return;
            }

            const item = i => `
                <li class="attention-line sev-${escapeHtml(i.severity)}">
                    <details>
                        <summary>
                            <span class="sev-dot" aria-hidden="true"></span>
                            <span class="attention-line-title">${escapeHtml(i.title)}</span>
                            <span class="visually-hidden">(${escapeHtml(i.severity)})</span>
                        </summary>
                        <p class="attention-detail">${escapeHtml(i.detail)}</p>
                        <p class="attention-action"><span>Next step</span>${escapeHtml(i.action)}</p>
                    </details>
                </li>`;
            const urgent = items.filter(i => i.severity !== 'info');
            const info = items.filter(i => i.severity === 'info');
            const shown = urgent.slice(0, ATTENTION_VISIBLE);
            const more = urgent.slice(ATTENTION_VISIBLE);
            const group = (label, rows) => rows.length ? `
                <details class="attention-more">
                    <summary>${label}</summary>
                    <ol class="attention-lines">${rows.map(item).join('')}</ol>
                </details>` : '';

            list.innerHTML = `
                ${shown.length ? `<ol class="attention-lines">${shown.map(item).join('')}</ol>` : ''}
                ${group(`${more.length} more`, more)}
                ${group(`${info.length} info item${info.length === 1 ? '' : 's'}`, info)}`;
        } catch (error) {
            console.error('Error loading attention items:', error);
            list.innerHTML = `<p class="attention-clear">Could not load the attention queue.
                <button class="btn btn-secondary" onclick="loadServerGrid()">Retry</button></p>`;
        }
    }

    /**
     * EDA licenses: per vendor, whether the license is valid (server answering,
     * features not expired, next expiry), then seats in use and the features
     * closest to their limit
     */
    const LICENSE_FEATURES_SHOWN = 2;

    function formatDay(iso) {
        if (!iso) return '—';
        const [y, m, d] = iso.slice(0, 10).split('-').map(Number);
        return new Date(y, m - 1, d).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
    }

    function plural(n, word) {
        return `${n} ${word}${n === 1 ? '' : 's'}`;
    }

    // [tone, verdict, explanation] for one vendor
    function licenseVerdict(v) {
        if (v.status === 'failed') return ['crit', 'Server not answering', 'Last query failed; showing the last good data'];
        if (v.daemon_status && v.daemon_status !== 'UP') return ['crit', 'Daemon down', `Vendor daemon reports ${v.daemon_status}`];
        if (v.stale) return ['warn', 'Out of date', `No update for ${v.minutes_since_query} min`];
        const x = v.validity;
        if (!x) return ['muted', 'Server up', 'Expiry dates are read from the next collection'];
        const days = x.days_left === 0 ? 'today' : `in ${plural(x.days_left, 'day')}`;
        const nextNote = x.next_expiry && x.next_expiry !== x.valid_until
            ? `${plural(x.next_expiry_features, 'feature')} end ${formatDay(x.next_expiry)} (${x.days_left} d)` : '';
        const until = x.permanent ? 'No expiry date' : `Valid until ${formatDay(x.valid_until)}`;
        switch (x.state) {
            case 'expired':
                return ['crit', 'Expired', `All ${x.features} features expired`];
            case 'partly_expired':
                return ['warn', `${x.expired} expired`, `${plural(x.expired, 'feature')} of ${x.features} expired · ${until}`];
            case 'expiring':
                return ['warn', `Expires ${days}`, x.next_expiry_features === x.features
                    ? `All ${x.features} features end ${formatDay(x.next_expiry)}`
                    : `${plural(x.next_expiry_features, 'feature')} end ${formatDay(x.next_expiry)} · ${until}`];
            default:
                return ['ok', 'Valid', [until, nextNote].filter(Boolean).join(' · ')];
        }
    }

    async function loadOverviewLicenses() {
        const el = document.getElementById('overview-licenses');
        if (!el) return;
        try {
            const response = await API.getLicenseSummary();
            if (!response.success) throw new Error(response.error || 'Bad response');
            const { vendors, features } = response.data;
            if (!vendors.length) {
                el.innerHTML = '<p class="cell-muted">License collection is not configured.</p>';
                return;
            }
            el.innerHTML = vendors.map(v => {
                const name = v.vendor === 'all' ? 'License query' : v.vendor.charAt(0).toUpperCase() + v.vendor.slice(1);
                const [tone, verdict, note] = licenseVerdict(v);
                const own = features.filter(f => f.vendor === v.vendor);
                const holders = [...new Set(own.flatMap(f => f.holders.map(h => h.username)))];
                // Busiest relative to the pool, so a nearly exhausted feature surfaces first
                const busiest = own.slice().sort((a, b) => (b.in_use / (b.issued || Infinity)) - (a.in_use / (a.issued || Infinity)))
                    .slice(0, LICENSE_FEATURES_SHOWN);
                const rows = busiest.map(f => {
                    const pct = f.issued ? Math.min(100, f.in_use / f.issued * 100) : 0;
                    return `<li class="license-line ${pct >= 90 ? 'is-near' : ''}">
                        <span class="license-feature" title="${escapeHtml(f.feature)}">${escapeHtml(f.feature)}</span>
                        <span class="fleet-bar-track"><i style="width:${pct}%;background:${getPercentageColor(pct)}"></i></span>
                        <span class="license-count">${f.in_use}/${f.issued ?? '?'}</span>
                    </li>`;
                }).join('');
                const use = own.length
                    ? `${v.licenses_in_use ?? 0} seats in use across ${plural(own.length, 'feature')}${holders.length ? ` · ${holders.slice(0, 3).map(escapeHtml).join(', ')}${holders.length > 3 ? ` +${holders.length - 3}` : ''}` : ''}`
                    : 'No licenses checked out';
                return `<div class="license-vendor is-${tone}">
                    <p class="license-vendor-head">
                        <span class="license-vendor-name">${escapeHtml(name)}</span>
                        <span class="license-verdict" title="${escapeHtml(v.error || '')}">${escapeHtml(verdict)}</span>
                    </p>
                    <p class="license-vendor-validity">${escapeHtml(note)}</p>
                    <p class="license-vendor-use">${use}<span class="license-vendor-state"> · updated ${v.minutes_since_query} min ago</span></p>
                    ${rows ? `<ul class="license-lines">${rows}</ul>` : ''}
                </div>`;
            }).join('');
        } catch (error) {
            console.error('Error loading license overview:', error);
            el.innerHTML = '<p class="cell-muted">Could not load license usage.</p>';
        }
    }
    /**
     * "Look up your usage" — one user's footprint across servers
     */
    let footprintBound = false;

    function setupFootprintLookup(users) {
        const form = document.getElementById('footprint-form');
        const input = document.getElementById('footprint-username');
        const datalist = document.getElementById('footprint-usernames');
        if (!form || !input) return;

        if (datalist) {
            const names = [...new Set(users.map(u => u.username).filter(Boolean))].sort();
            datalist.innerHTML = names.map(n => `<option value="${escapeHtml(n)}"></option>`).join('');
        }

        if (footprintBound) return;
        footprintBound = true;

        form.addEventListener('submit', (e) => {
            e.preventDefault();
            const name = input.value.trim();
            if (name) lookupFootprint(name);
        });

        // Deep link: /?tab=users&user=alice
        const initial = new URLSearchParams(window.location.search).get('user');
        if (initial) {
            input.value = initial;
            lookupFootprint(initial);
        }
    }

    async function lookupFootprint(username) {
        const result = document.getElementById('footprint-result');
        if (!result) return;
        result.innerHTML = '<div class="spinner" style="margin: 1rem 0;"></div>';

        const url = new URL(window.location);
        url.searchParams.set('user', username);
        window.history.replaceState({}, '', url);

        let response;
        try {
            response = await API.getUserFootprint(username);
        } catch (error) {
            // A 404 surfaces here as an HTTP error after retries
            result.innerHTML = `
                <p class="footprint-empty">No records found for <strong>${escapeHtml(username)}</strong>.
                Check the spelling, or the account may not have run anything on a monitored server.</p>`;
            return;
        }

        const d = response.data;
        const rows = d.servers.map(s => `
            <tr>
                <td class="cell-server">${escapeHtml(s.server_name)}</td>
                <td class="cell-numeric">${(s.disk ?? 0).toFixed(1)} GB</td>
                <td class="cell-numeric">${s.process_count ?? 0}</td>
                <td class="cell-truncate" title="${escapeHtml(s.top_process || '')}">${escapeHtml(s.top_process || '—')}</td>
                <td class="cell-numeric">${(s.mem ?? 0).toFixed(1)}%</td>
                <td class="cell-muted">${formatUserTimestamp(s.last_login)}</td>
                <td class="cell-muted">${formatUserTimestamp(s.timestamp)}</td>
            </tr>`).join('');

        result.innerHTML = `
            <div class="footprint-card">
                <div class="footprint-summary">
                    <div class="fig"><span class="fig-value">${escapeHtml(d.username)}</span><span class="fig-label">${escapeHtml(d.full_name || 'Account')}</span></div>
                    <div class="fig"><span class="fig-value">${d.servers.length}</span><span class="fig-label">Servers used</span></div>
                    <div class="fig"><span class="fig-value">${d.total_disk_gb}<small> GB</small></span><span class="fig-label">Disk across servers</span></div>
                    <div class="fig"><span class="fig-value">${d.total_processes}</span><span class="fig-label">Processes</span></div>
                </div>
                <div class="table-wrapper">
                    <table class="data-table">
                        <thead><tr>
                            <th scope="col">Server</th>
                            <th scope="col" class="col-numeric">Disk</th>
                            <th scope="col" class="col-numeric">Procs</th>
                            <th scope="col">Top process</th>
                            <th scope="col" class="col-numeric">Memory</th>
                            <th scope="col">Last login</th>
                            <th scope="col">Recorded</th>
                        </tr></thead>
                        <tbody>${rows}</tbody>
                    </table>
                </div>
                <p class="action-note">Disk is measured once a day; "Recorded" is when this account was last observed on that server.</p>
                ${d.licenses && d.licenses.length ? `
                <div class="table-wrapper">
                    <table class="data-table">
                        <thead><tr>
                            <th scope="col">License held</th>
                            <th scope="col">Vendor</th>
                            <th scope="col">From</th>
                            <th scope="col">Held for</th>
                        </tr></thead>
                        <tbody>${d.licenses.map(l => `
                            <tr>
                                <td><strong>${escapeHtml(l.feature)}</strong></td>
                                <td>${escapeHtml(l.vendor)}</td>
                                <td class="cell-server">${escapeHtml(l.server_name || l.client_host || '—')}${l.display ? ` <span class="cell-muted">${escapeHtml(l.display)}</span>` : ''}</td>
                                <td class="cell-muted">${escapeHtml(l.held || l.start_raw || '—')}</td>
                            </tr>`).join('')}
                        </tbody>
                    </table>
                </div>
                <p class="action-note">Exit tools you are not using to release their licenses for others.</p>` : ''}
            </div>`;
    }


    /**
     * Format bytes into human-readable string (KB, MB, GB, TB)
     */
    function formatBytes(bytes) {
        if (!bytes || bytes === 0) return '0 B';
        const b = parseInt(bytes);
        if (b < 1024) return b + ' B';
        if (b < 1048576) return (b / 1024).toFixed(1) + ' KB';
        if (b < 1073741824) return (b / 1048576).toFixed(1) + ' MB';
        if (b < 1099511627776) return (b / 1073741824).toFixed(2) + ' GB';
        return (b / 1099511627776).toFixed(2) + ' TB';
    }

    function formatLimit(v) {
        if (v == null) return '?';
        return v < 0 ? 'unlimited' : Number(v).toLocaleString();
    }

    // Below this many open files EDA tools (place & route, large simulations) tend to fail
    const NOFILE_RECOMMENDED = 65536;

    /**
     * CPU model and clocks, instruction set, memory modules and software rows
     * for a spec sheet; rows with nothing known are left out
     */
    function hardwareRows(hw, infoRow) {
        if (!hw) return '';
        const rows = [];
        if (hw.cpu_model) {
            const clocks = [hw.cpu_base_ghz ? `base ${hw.cpu_base_ghz.toFixed(2)}` : null,
                            hw.cpu_max_ghz ? `max ${hw.cpu_max_ghz.toFixed(2)} GHz` : (hw.cpu_base_ghz ? 'GHz' : null)]
                .filter(Boolean).join(' / ');
            const l3 = hw.l3_cache_mb ? ` · ${hw.l3_cache_mb} MB L3` : '';
            rows.push(infoRow('CPU model', `<span title="${escapeHtml(hw.cpu_model_full || '')}">${escapeHtml(hw.cpu_model)}</span>
                <span class="cell-subline">${escapeHtml(clocks)}${l3}${hw.virtual_machine ? ' · virtual machine' : ''}</span>`));
        }
        if (hw.isa_name) {
            const ext = hw.cpu_extensions.length ? hw.cpu_extensions.join(', ') : 'no AVX';
            rows.push(infoRow('Instruction set', `${escapeHtml(hw.isa_name)}<span class="cell-subline">${escapeHtml(ext)}</span>`));
        }
        const ecc = { yes: 'ECC', no: '<span class="text-warn">no ECC</span>' }[hw.ecc]
            || (hw.virtual_machine ? 'ECC decided by the host' : 'ECC unknown');
        if (hw.mem_type || hw.ecc) {
            const speed = hw.mem_speed_mts ? ` ${hw.mem_speed_mts} MT/s` : '';
            const rated = hw.mem_rated_mts && hw.mem_rated_mts !== hw.mem_speed_mts ? ` (rated ${hw.mem_rated_mts})` : '';
            const slots = hw.dimms_populated ? `${hw.dimms_populated} of ${hw.dimm_slots ?? '?'} slots used` : '';
            rows.push(infoRow('Memory modules', `${escapeHtml(hw.mem_type || '')}${speed}${rated}${hw.mem_type ? ' · ' : ''}${ecc}
                ${slots ? `<span class="cell-subline">${slots}</span>` : ''}`));
        }
        (hw.gpus || []).forEach((g, i, all) => {
            const label = all.length > 1 ? `${g.cuda ? 'GPU' : 'Graphics'} ${i + 1}` : (g.cuda ? 'GPU' : 'Graphics');
            rows.push(infoRow(label, gpuSpec(g, hw.gpu_driver_version)));
        });
        if (hw.glibc_version || hw.kernel_release) {
            rows.push(infoRow('Kernel / glibc', `glibc ${escapeHtml(hw.glibc_version || '?')}
                <span class="cell-subline">${escapeHtml(hw.kernel_release || '')}</span>`));
        }
        if (hw.nofile_soft != null) {
            const low = hw.nofile_soft >= 0 && hw.nofile_soft < NOFILE_RECOMMENDED;
            rows.push(infoRow('Login limits', `<span class="${low ? 'text-warn' : ''}"
                title="${low ? `Below ${NOFILE_RECOMMENDED.toLocaleString()} open files; large EDA runs may fail. Raise nofile in /etc/security/limits.d` : 'ulimit -n / -u of an SSH login'}">
                ${formatLimit(hw.nofile_soft)} open files</span>
                <span class="cell-subline">hard ${formatLimit(hw.nofile_hard)} · ${formatLimit(hw.nproc_soft)} processes</span>`));
        }
        return rows.join('');
    }

    // GPU states CUDA cannot use although it could: worth a warning tone, unlike plain graphics cards
    const GPU_WARN = new Set(['not_responding', 'no_driver', 'nouveau', 'other_driver']);

    /** PCI address without the usual 0000: domain, as lspci prints it */
    const shortSlot = slot => (slot || '?').replace(/^0000:/, '');

    /** One GPU for a spec sheet: name, then what it can do (CUDA, memory) or why not */
    function gpuSpec(g, driverVersion) {
        const extra = [g.memory_total_gb ? `${g.memory_total_gb} GB` : null,
                       g.cuda && driverVersion ? `driver ${driverVersion}` : null].filter(Boolean);
        const verdict = escapeHtml(g.verdict) + (extra.length ? ` · ${escapeHtml(extra.join(' · '))}` : '');
        return `<span title="${escapeHtml(`PCI ${shortSlot(g.slot)}${g.driver ? `, ${g.driver} driver` : ', no driver'}`)}">${escapeHtml(g.name)}</span>
            <span class="cell-subline">${GPU_WARN.has(g.status) ? `<span class="text-warn">${verdict}</span>` : verdict}</span>`;
    }

    /**
     * Render a server specification sheet (Servers tab)
     */
    function renderDetailedServerCard(server, index = 0) {
        const cpuLoad = parseFloat(server.cpu_load_5min || 0);
        const cpuUsage = server.cpu_usage_percent != null ? parseFloat(server.cpu_usage_percent) : null;
        const ramUsage = parseFloat(server.ram_percentage || 0);
        const diskUsage = parseFloat(server.disk_percentage || 0);
        const swapPerc = parseFloat(server.swap_percentage || 0);
        const swapUsedMb = parseInt(server.swap_used_mb || 0);
        const swapTotalMb = parseInt(server.swap_total_mb || 0);

        const cpuPct = cpuUsage !== null ? cpuUsage : Math.min(cpuLoad * 10, 100);
        const cpuFigure = cpuUsage !== null ? pctFigure(cpuUsage, 1) : cpuLoad.toFixed(2);
        const cpuLabel = cpuUsage !== null ? 'CPU' : 'CPU load';

        const status = getServerStatus(server);
        const performance = getPerformanceRating(cpuPct, ramUsage, diskUsage);

        function fig(label, valueHtml, pct) {
            const p = Math.min(100, Math.max(0, pct));
            return `
                <div class="fig">
                    <span class="fig-value">${valueHtml}</span>
                    <div class="fig-bar"><i style="width:${p}%;background:${getPercentageColor(p)}"></i></div>
                    <span class="fig-label">${label}</span>
                </div>`;
        }

        function infoRow(label, value) {
            return `
                <div class="server-info-row">
                    <span class="server-info-label">${label}</span>
                    <span class="server-info-value">${value}</span>
                </div>`;
        }

        return `
            <article class="server-card ${status.class}" style="--i:${index}">
                <header class="server-card-header">
                    <div>
                        <p class="kicker">Server ${String(index + 1).padStart(2, '0')}</p>
                        <h3><a class="server-page-link" href="/server/${encodeURIComponent(server.server_name)}">${escapeHtml(server.server_name)}</a></h3>
                    </div>
                    <span class="status-badge ${status.class}">
                        <span class="status-dot"></span>
                        ${status.label}
                    </span>
                </header>

                <div class="server-figures">
                    ${fig(cpuLabel, cpuFigure, cpuPct)}
                    ${fig('Memory', pctFigure(ramUsage), ramUsage)}
                    ${fig('Disk', pctFigure(diskUsage), diskUsage)}
                    ${swapPerc > 0 ? fig('Swap', pctFigure(swapPerc), swapPerc) : ''}
                </div>

                <div class="server-info">
                    ${server.ip_address || server.host ? infoRow('Address', [server.ip_address, server.host].filter(Boolean).map(escapeHtml).join(' · ')) : ''}
                    ${infoRow('Operating system', escapeHtml(server.operating_system || 'N/A'))}
                    ${infoRow('Last boot', escapeHtml(server.last_boot || 'N/A'))}
                    ${infoRow('CPUs', `${server.physical_cpus || '?'} physical / ${server.virtual_cpus || '?'} virtual`)}
                    ${hardwareRows(server.hardware, infoRow)}
                    ${infoRow('Memory', `${escapeHtml(server.ram_used || '?')} of ${escapeHtml(server.ram_total || '?')}`)}
                    ${swapTotalMb > 0 ? infoRow('Swap', `${swapUsedMb} MB of ${swapTotalMb} MB`) : ''}
                    ${infoRow('Disk', `${escapeHtml(server.disk_used || '?')} of ${escapeHtml(server.disk_total || '?')}`)}
                    ${server.net_rx_bytes ? infoRow('Network (cumulative)', `↓ ${formatBytes(server.net_rx_bytes)} &nbsp; ↑ ${formatBytes(server.net_tx_bytes)}`) : ''}
                </div>

                <div class="server-metrics-grid">
                    <div class="metric-item"><span class="metric-label">Connections</span><span class="metric-value">${server.tcp_connections || 0}</span></div>
                    <div class="metric-item"><span class="metric-label">Users</span><span class="metric-value">${server.logged_users || 0}</span></div>
                    <div class="metric-item"><span class="metric-label">SSH</span><span class="metric-value">${server.active_ssh_users || 0}</span></div>
                    <div class="metric-item"><span class="metric-label">VNC</span><span class="metric-value">${server.active_vnc_users || 0}</span></div>
                </div>

                <footer class="server-card-footer">
                    <span>Performance rating</span>
                    <span class="performance-badge ${performance.class}">${performance.rating}</span>
                </footer>
                <button type="button" class="btn btn-secondary btn-block machine-detail-link"
                        data-machine="${escapeHtml(server.server_name)}">
                    Mounts, disks, network &amp; services
                </button>
            </article>
        `;
    }

    /**
     * Get server status based on metrics and timestamp
     */
    function getServerStatus(server) {
        const now = new Date();
        const timestamp = new Date(server.timestamp);
        const minutesSinceUpdate = (now - timestamp) / 1000 / 60;

        const ram = parseFloat(server.ram_percentage || 0);
        const disk = parseFloat(server.disk_percentage || 0);
        const cpuLoad = parseFloat(server.cpu_load_5min || 0);
        const cpuUsage = server.cpu_usage_percent != null ? parseFloat(server.cpu_usage_percent) : null;
        const swapPerc = parseFloat(server.swap_percentage || 0);

        // Use actual CPU utilization if available, otherwise fall back to load heuristic
        const cpuHigh = cpuUsage !== null ? cpuUsage > 85 : cpuLoad > 5;

        // Same window as STALE_AFTER_MINUTES in utils/insights.py: two collection runs
        if (minutesSinceUpdate > 30) {
            return { label: 'Offline', class: 'status-offline', icon: 'fa-times-circle' };
        } else if (ram > 90 || disk > 90 || cpuHigh || swapPerc > 90) {
            return { label: 'Warning', class: 'status-warning', icon: 'fa-exclamation-triangle' };
        } else {
            return { label: 'Online', class: 'status-online', icon: 'fa-check-circle' };
        }
    }

    /**
     * Get performance rating
     */
    function getPerformanceRating(cpu, ram, disk) {
        // All inputs are percentages; weights sum to 1 so the score stays 0–100
        const score = (cpu * 0.4) + (ram * 0.4) + (disk * 0.2);

        if (score < 40) {
            return { rating: 'Excellent', class: 'perf-excellent', icon: 'fa-check-circle' };
        } else if (score < 60) {
            return { rating: 'Good', class: 'perf-good', icon: 'fa-thumbs-up' };
        } else if (score < 80) {
            return { rating: 'Fair', class: 'perf-fair', icon: 'fa-exclamation-triangle' };
        } else {
            return { rating: 'Poor', class: 'perf-poor', icon: 'fa-exclamation-circle' };
        }
    }

    /**
     * Load system overview with trend arrows
     */
    async function loadSystemOverview() {
        const container = document.getElementById('system-overview');
        if (!container) return;

        try {
            const response = await API.getSystemOverview();

            if (!response.success) {
                throw new Error('Failed to load system overview');
            }

            const data = response.data;
            const trends = data.trends || {};

            function trendArrow(trend) {
                if (trend === 'up') return '<span class="stat-trend trend-up" title="Rising"><i class="fas fa-arrow-up"></i></span>';
                if (trend === 'down') return '<span class="stat-trend trend-down" title="Falling"><i class="fas fa-arrow-down"></i></span>';
                return '';
            }

            function stat(label, valueHtml, tone = '') {
                return { label, valueHtml, tone };
            }

            const cpuStat = data.avg_cpu_usage != null
                ? stat('Avg CPU usage', `${data.avg_cpu_usage.toFixed(1)}<small>%</small> ${trendArrow(trends.cpu)}`)
                : stat('Avg CPU load', `${(data.avg_cpu_load || 0).toFixed(2)} ${trendArrow(trends.cpu)}`);

            const stats = [
                stat('Servers', `${data.total_servers || 0} ${trendArrow(trends.servers)}`),
                stat('Online', `${data.online_servers || 0}`, 'tone-ok'),
                stat('Warning', `${data.warning_servers || 0}`, data.warning_servers ? 'tone-warn' : 'tone-idle'),
                stat('Offline', `${data.offline_servers || 0}`, data.offline_servers ? 'tone-crit' : 'tone-idle'),
                cpuStat,
                stat('Avg memory', `${(data.avg_ram_usage || 0).toFixed(1)}<small>%</small> ${trendArrow(trends.ram)}`),
                data.avg_swap_usage > 0 ? stat('Avg swap', `${data.avg_swap_usage.toFixed(1)}<small>%</small>`) : null,
                stat('Active users', `${data.total_active_users || 0}`),
                stat('Uptime', `${(data.uptime_percentage || 0).toFixed(1)}<small>%</small>`),
                data.total_net_rx_bytes ? stat('Total RX', formatBytes(data.total_net_rx_bytes)) : null,
                data.total_net_rx_bytes ? stat('Total TX', formatBytes(data.total_net_tx_bytes)) : null
            ].filter(Boolean);

            container.innerHTML = stats.map((s, i) => `
                <div class="overview-stat ${s.tone}" style="--i:${i}">
                    <div class="stat-value">${s.valueHtml}</div>
                    <div class="stat-label">${s.label}</div>
                </div>`).join('');

        } catch (error) {
            console.error('Error loading system overview:', error);
            container.innerHTML = `
                <div class="empty-state" style="grid-column: 1/-1;">
                    <i class="fas fa-exclamation-triangle fa-2x"></i>
                    <p>Failed to load system overview</p>
                    <button class="btn btn-secondary" onclick="loadSystemOverview()">
                        <i class="fas fa-sync-alt"></i> Retry
                    </button>
                </div>
            `;
        }
    }

    /**
     * Load enhanced server cards
     */
    /**
     * Machine detail (Server Details 02.2): health, mounts, disks and network
     * for one server, from its latest collection run.
     */
    let machineMetrics = {};
    let machineDetailBound = false;

    function setupMachineDetail(servers) {
        const select = document.getElementById('machine-select');
        if (!select) return;
        machineMetrics = Object.fromEntries(servers.map(s => [s.server_name, s]));
        const current = select.value;
        select.innerHTML = servers.map(s =>
            `<option value="${escapeHtml(s.server_name)}">${escapeHtml(s.server_name)}</option>`).join('');
        if (current && machineMetrics[current]) select.value = current;

        if (!machineDetailBound) {
            machineDetailBound = true;
            select.addEventListener('change', () => loadMachineDetail(select.value));
            document.getElementById('enhanced-server-cards')?.addEventListener('click', event => {
                const btn = event.target.closest('.machine-detail-link');
                if (!btn) return;
                select.value = btn.dataset.machine;
                loadMachineDetail(btn.dataset.machine);
                document.getElementById('machine-detail-heading')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
            });
        }
        if (select.value) loadMachineDetail(select.value);
    }

    function rate(bps) {
        return bps == null ? '—' : `${formatBytes(bps)}/s`;
    }

    function usageBar(pct, label) {
        const p = Math.min(100, Math.max(0, pct || 0));
        const tone = p >= 95 ? 'danger' : p >= 85 ? 'warning' : 'good';
        return `<div class="cell-bar">
            <div class="bar-track"><div class="bar-fill ${tone}" style="width:${p}%"></div></div>
            <span class="bar-label">${label}</span>
        </div>`;
    }

    /** Link state under the interface name: "up · 10 Gb/s", "down", "in bond0", flaps */
    function linkLine(n) {
        const parts = [];
        if (n.operstate && n.operstate !== 'up' && n.operstate !== 'unknown') {
            // A spare port without a cable is normal; bond members that lose link are flagged below
            parts.push(n.operstate === 'down' ? 'no link' : escapeHtml(n.operstate));
        } else if (n.speed_mbps) {
            const speed = n.speed_mbps >= 1000 ? `${+(n.speed_mbps / 1000).toFixed(1)} Gb/s` : `${n.speed_mbps} Mb/s`;
            const half = n.duplex === 'half';
            parts.push(half ? `<span class="text-warn" title="Half duplex: usually a failed autonegotiation">${speed} half duplex</span>` : speed);
        }
        if (n.master) {
            const down = n.mii_status && n.mii_status !== 'up';
            parts.push(down ? `<span class="text-warn">in ${escapeHtml(n.master)}, link ${escapeHtml(n.mii_status)}</span>` : `in ${escapeHtml(n.master)}`);
        }
        const flaps = (n.carrier_changes_delta || 0) + (n.link_failures_delta || 0);
        if (flaps) parts.push(`<span class="text-warn" title="Link went down and up since the previous collection">dropped ${flaps}×</span>`);
        return parts.length ? `<span class="cell-subline">${parts.join(' · ')}</span>` : '';
    }

    /** One NFS mount: call rate, throughput, wait per call and resent calls since the previous run */
    function nfsRow(f) {
        const ms = v => v == null ? null : `${v < 10 ? v.toFixed(1) : Math.round(v)} ms`;
        const slow = (f.read_ms ?? 0) >= 100 || (f.write_ms ?? 0) >= 100 || (f.getattr_ms ?? 0) >= 50;
        const wait = [['read', f.read_ms], ['write', f.write_ms], ['lookup', f.getattr_ms]]
            .filter(([, v]) => v != null).map(([k, v]) => `${k} ${ms(v)}`);
        const resent = (f.retrans_delta || 0) + (f.timeouts_delta || 0);
        return `<tr>
            <td><strong>${escapeHtml(f.mount_point)}</strong>
                <span class="cell-subline" title="${escapeHtml(f.source || '')}">${escapeHtml(f.source || '')}</span></td>
            <td class="cell-numeric">${f.ops_per_sec != null ? f.ops_per_sec.toFixed(1) : '—'}</td>
            <td class="cell-numeric">${rate(f.read_bps)}</td>
            <td class="cell-numeric">${rate(f.write_bps)}</td>
            <td class="cell-numeric${slow ? ' text-warn' : ''}" title="Average time from sending a call to its answer">${wait.length ? wait.join('<br>') : f.ops_per_sec != null ? '<span class="cell-muted">idle</span>' : '—'}</td>
            <td class="cell-numeric${f.timeouts_delta ? ' text-warn' : ''}"${f.timeouts_delta ? ` title="${f.timeouts_delta} timed out"` : ''}>${f.retrans_delta == null ? '—' : resent}</td>
        </tr>`;
    }

    /**
     * GPU table: live figures for CUDA GPUs; graphics-only cards and NVIDIA cards
     * without a driver get one muted line saying what they can and cannot do.
     * Nothing at all on a server without any GPU.
     */
    function gpuTable(rows, m, table) {
        if (!rows?.length) return '';
        const pct = v => v == null ? '<span class="cell-muted">—</span>' : usageBar(v, `${v}%`);
        // Live columns only when some GPU has live figures; otherwise one line per card
        const live = rows.some(g => g.summary?.cuda && g.smi_state === 'ok');
        const body = rows.map(g => {
            const s = g.summary || {};
            const name = `<strong>${escapeHtml(s.name || g.name || g.slot)}</strong>`;
            if (!s.cuda || g.smi_state !== 'ok') {
                const tone = GPU_WARN.has(s.status) ? 'text-warn' : 'cell-muted';
                return `<tr>
                    <td class="cell-gpu">${name}<span class="cell-subline">${escapeHtml(shortSlot(g.slot))}${g.driver ? ` · ${escapeHtml(g.driver)} driver` : ''}</span></td>
                    <td${live ? ' colspan="5"' : ''}><span class="${tone}">${escapeHtml(s.verdict || '')}</span></td></tr>`;
            }
            const mem = g.memory_total_mb
                ? usageBar(g.memory_used_mb / g.memory_total_mb * 100,
                    `${(g.memory_used_mb / 1024).toFixed(1)} / ${(g.memory_total_mb / 1024).toFixed(0)} GB`)
                : '<span class="cell-muted">—</span>';
            const holders = {};
            (g.processes || []).forEach(p => {
                const u = p.username || `pid ${p.pid}`;
                holders[u] = (holders[u] || 0) + (p.used_memory_mb || 0);
            });
            const who = Object.entries(holders).sort((a, b) => b[1] - a[1])
                .map(([u, mb]) => `${escapeHtml(u)} ${(mb / 1024).toFixed(1)} GB`).join(', ');
            const hot = g.temperature_c >= 85;
            const power = g.power_w != null ? `${Math.round(g.power_w)}${g.power_limit_w ? ` / ${Math.round(g.power_limit_w)}` : ''} W` : '—';
            return `<tr>
                <td class="cell-gpu">${name}<span class="cell-subline">${escapeHtml(s.verdict || '')}</span>
                    ${who ? `<span class="cell-subline" title="Processes using this GPU">Used by ${who}</span>` : ''}</td>
                <td>${pct(g.util_percent)}</td>
                <td>${mem}</td>
                <td class="cell-numeric${hot ? ' text-warn' : ''}">${g.temperature_c != null ? `${g.temperature_c} °C` : '—'}</td>
                <td class="cell-numeric">${power}</td>
                <td class="cell-numeric">${g.ecc_uncorrected ? `<span class="text-warn">${g.ecc_uncorrected} ECC errors</span>` : escapeHtml(g.pstate || '—')}</td>
            </tr>`;
        }).join('');
        const caption = rows.some(g => g.summary?.cuda) ? 'GPUs' : 'Graphics';
        const driver = m.gpu_driver_version ? ` · NVIDIA driver ${escapeHtml(m.gpu_driver_version)}` : '';
        const head = live
            ? [['Device'], ['Busy'], ['Memory'], ['Temp', 'col-numeric'], ['Power', 'col-numeric'], ['State', 'col-numeric']]
            : [['Device'], ['GPU computing']];
        return table(`${caption}${driver}`, head, body, '');
    }

    function fmtAgo(iso) {
        const t = Date.parse(iso);
        if (!t) return '';
        const h = (Date.now() - t) / 3.6e6;
        return h < 1 ? `${Math.max(1, Math.round(h * 60))} min ago` : h < 48 ? `${Math.round(h)} h ago` : `${Math.round(h / 24)} days ago`;
    }

    /** Memory events, open files, clock and pending updates as label / value lines */
    function machineFacts(m) {
        const lines = [];
        const badge = (tone, text) => `<span class="status-badge ${tone}"><span class="status-dot"></span>${text}</span>`;
        // Memory: swapping now and the last out-of-memory kill
        const mem = [];
        if (m.swap_in_pps != null || m.swap_out_pps != null) {
            const total = (m.swap_in_pps || 0) + (m.swap_out_pps || 0);
            mem.push(total >= 1
                ? `<span class="${total >= 256 ? 'text-warn' : ''}">Swapping ${Math.round(m.swap_in_pps || 0)} pages/s in, ${Math.round(m.swap_out_pps || 0)} out</span>`
                : 'Not swapping');
        }
        if (m.oom_last_at) {
            const who = [m.oom_last_process, m.oom_last_user ? `of ${m.oom_last_user}` : null].filter(Boolean).join(' ');
            const recent = Date.now() - Date.parse(m.oom_last_at) < 24 * 3.6e6;
            mem.push(`<span class="${recent ? 'text-warn' : ''}" title="${escapeHtml(formatUserTimestamp(m.oom_last_at))}">Out of memory killed ${escapeHtml(who || 'a process')} ${fmtAgo(m.oom_last_at)}</span>`);
        } else if (m.oom_kills > 0) {
            mem.push(`${m.oom_kills} out-of-memory kill${m.oom_kills > 1 ? 's' : ''} since boot`);
        } else if (m.oom_kills === 0) {
            mem.push(mem.length ? 'no out-of-memory kills since boot' : 'No out-of-memory kills since boot');
        }
        if (mem.length) lines.push(['Memory', mem.join(' · ')]);

        if (m.file_handles_used != null && m.file_handles_max) {
            const used = Number(m.file_handles_used), max = Number(m.file_handles_max);
            const pct = used / max * 100;
            // Newer kernels report LONG_MAX: no system-wide limit, only the per-login one
            lines.push(['Open files', max > 1e15
                ? `${used.toLocaleString()} system-wide, no system limit`
                : `<span class="${pct >= 80 ? 'text-warn' : ''}">${used.toLocaleString()} of ${max.toLocaleString()} system-wide (${pct < 1 ? '<1' : Math.round(pct)}%)</span>`]);
        }

        if (m.time_sync) {
            const off = m.time_offset_ms == null ? null : Number(m.time_offset_ms);
            const offText = off == null ? '' : `, ${Math.abs(off) < 1 ? 'within 1 ms' : `${off > 0 ? '+' : '−'}${Math.abs(off) < 1000 ? `${Math.round(Math.abs(off))} ms` : `${(Math.abs(off) / 1000).toFixed(1)} s`}`}`;
            const tool = { chrony: 'chrony', ntp: 'ntpd' }[m.time_sync];
            lines.push(['Clock', tool
                ? (m.time_synced === false ? badge('status-warning', `${tool} not synchronised${escapeHtml(offText)}`) : `Synchronised by ${tool}${escapeHtml(offText)}`)
                : badge('status-warning', 'No time sync service running')]);
        }

        if (m.reboot_required) {
            lines.push(['Updates', `Reboot pending: ${escapeHtml(m.reboot_reason || 'updates installed since boot')}`]);
        }
        return lines.map(([label, html]) => `<span class="fig-label">${label}</span><div>${html}</div>`).join('');
    }

    const MEDIA_LABEL = { nvme: 'NVMe SSD', ssd: 'SSD', hdd: 'HDD', mixed: 'SSD + HDD', network: 'network', virtual: 'virtual disk' };

    async function loadMachineDetail(serverName) {
        const body = document.getElementById('machine-detail-body');
        const stamp = document.getElementById('machine-collected');
        if (!body || !serverName) return;
        body.innerHTML = '<div class="spinner" style="margin: 1rem 0;"></div>';

        let fs, io, net, svc, smart, raid, nfs, gpus;
        try {
            [fs, io, net, svc, smart, raid, nfs, gpus] = await Promise.all(
                ['filesystems', 'disk-io', 'network', 'services', 'disk-health', 'raid', 'nfs', 'gpus']
                    .map(detail => API.getServerDetail(serverName, detail)));
        } catch (error) {
            console.error('Error loading machine detail:', error);
            body.innerHTML = `<div class="empty-state"><p>Failed to load details for ${escapeHtml(serverName)}.</p>
                <button class="btn btn-secondary" onclick="loadMachineDetail('${escapeHtml(serverName).replace(/'/g, "\\'")}')">
                <i class="fas fa-sync-alt"></i> Retry</button></div>`;
            return;
        }
        const m = machineMetrics[serverName] || {};
        if (stamp) stamp.textContent = fs.collected_at ? `Collected ${formatUserTimestamp(fs.collected_at)}` : '';

        const psi = ['psi_cpu_some_avg60', 'psi_memory_full_avg60', 'psi_io_full_avg60'];
        const pressure = psi.every(k => m[k] == null)
            ? '<span class="cell-muted">Not available (kernel without PSI, or booted without psi=1)</span>'
            : `CPU ${m.psi_cpu_some_avg60 ?? '—'}% · memory ${m.psi_memory_full_avg60 ?? '—'}% · I/O ${m.psi_io_full_avg60 ?? '—'}% of the last minute stalled`;

        const services = svc.data.length ? svc.data.map(s => {
            const tone = s.state === 'active' ? '' : s.state === 'missing' ? 'status-offline' : 'status-warning';
            const note = s.monitored ? '' : ' (unit)';
            return `<span class="status-badge ${tone}"><span class="status-dot"></span>${escapeHtml(s.service)}${note}: ${escapeHtml(s.state)}</span>`;
        }).join('') : '<span class="cell-muted">No service data yet.</span>';

        const fsRows = fs.data.map(f => {
            const inode = f.inode_percent != null ? `${f.inode_percent.toFixed(0)}%` : '—';
            // Rows from before state was collected have none: treat them as mounted
            const problem = { unresponsive: 'not responding', error: 'unreadable' }[f.state];
            const usage = problem
                ? `<span class="status-badge status-warning"><span class="status-dot"></span>${problem}</span>`
                : usageBar(f.use_percent, f.use_percent != null ? `${f.use_percent.toFixed(0)}%` : '—');
            return `<tr>
                <td><strong>${escapeHtml(f.mount_point)}</strong>
                    <span class="cell-subline" title="${escapeHtml(f.source || '')}">${escapeHtml(f.source || '')}${f.read_only ? ' · read-only' : ''}</span></td>
                <td>${escapeHtml(f.fstype || '—')}${f.media ? `<span class="cell-subline" title="Storage under this filesystem">${escapeHtml(MEDIA_LABEL[f.media] || f.media)}</span>` : ''}</td>
                <td>${usage}</td>
                <td class="cell-numeric">${f.avail_bytes != null ? formatBytes(f.avail_bytes) : '—'}</td>
                <td class="cell-numeric">${f.size_bytes != null ? formatBytes(f.size_bytes) : '—'}</td>
                <td class="cell-numeric">${inode}</td>
            </tr>`;
        }).join('');

        // Devices that have never done any I/O since boot are hidden
        const active = io.data.filter(d => (d.reads || 0) + (d.writes || 0) > 0)
            .sort((a, b) => (b.util_percent ?? -1) - (a.util_percent ?? -1));
        const idle = io.data.length - active.length;
        const ioRows = active.map(d => `<tr>
                <td><strong>${escapeHtml(d.name || d.device)}</strong>
                    ${d.name && d.name !== d.device ? `<span class="cell-subline">${escapeHtml(d.device)}</span>` : ''}</td>
                <td class="cell-numeric">${rate(d.read_bps)}</td>
                <td class="cell-numeric">${rate(d.write_bps)}</td>
                <td class="cell-numeric">${d.read_iops != null ? (d.read_iops + d.write_iops).toFixed(1) : '—'}</td>
                <td>${d.util_percent != null ? usageBar(d.util_percent, `${d.util_percent.toFixed(0)}%`) : '<span class="cell-muted">—</span>'}</td>
                <td class="cell-numeric">${d.await_ms != null ? `${d.await_ms.toFixed(1)} ms` : '—'}</td>
            </tr>`).join('');

        const netRows = net.data.map(n => {
            const problems = (n.rx_errors_delta || 0) + (n.tx_errors_delta || 0);
            const drops = (n.rx_dropped_delta || 0) + (n.tx_dropped_delta || 0);
            return `<tr>
                <td><strong>${escapeHtml(n.interface)}</strong>${linkLine(n)}</td>
                <td class="cell-numeric">${rate(n.rx_bps)}</td>
                <td class="cell-numeric">${rate(n.tx_bps)}</td>
                <td class="cell-numeric ${problems ? 'text-warn' : ''}">${n.rx_errors_delta == null ? '—' : problems}</td>
                <td class="cell-numeric">${n.rx_dropped_delta == null ? '—' : drops}</td>
            </tr>`;
        }).join('');

        // SMART summary from the hourly root job; red = failing now, amber = wear or early signs
        const smartTone = d => {
            if (d.health === 'failed' || (d.exit_status & 24) || d.pending > 0 || d.offline_uncorrectable > 0
                || d.media_errors > 0) return ['status-offline', 'failing'];
            if (d.reallocated > 0 || d.reported_uncorrect > 0 || (d.exit_status & 128)
                || d.percentage_used >= 80) return ['status-warning', 'worn'];
            return { passed: ['', 'healthy'], standby: ['', 'asleep'], unsupported: ['', 'no SMART'] }[d.health]
                || ['', escapeHtml(d.health || 'unknown')];
        };
        const smartRows = smart.data.map(d => {
            const [tone, label] = smartTone(d);
            const errors = [['reallocated', d.reallocated], ['unreadable', d.pending], ['media errors', d.media_errors]]
                .filter(([, n]) => n > 0).map(([t, n]) => `${n} ${t}`).join(', ');
            return `<tr>
                <td><strong>${escapeHtml(d.device)}</strong>
                    <span class="cell-subline" title="${escapeHtml(d.serial || '')}">${escapeHtml(d.model || '')}${d.capacity_bytes ? ` · ${formatBytes(d.capacity_bytes)}` : ''}</span></td>
                <td><span class="status-badge ${tone}"><span class="status-dot"></span>${label}</span>
                    ${errors ? `<span class="cell-subline">${errors}</span>` : ''}</td>
                <td class="cell-numeric">${d.power_on_hours != null ? `${(d.power_on_hours / 8766).toFixed(1)} y` : '—'}</td>
                <td class="cell-numeric">${d.percentage_used != null ? `${d.percentage_used}%` : '—'}</td>
                <td class="cell-numeric">${d.temperature_c != null ? `${d.temperature_c} °C` : '—'}</td>
            </tr>`;
        }).join('');
        const raidLine = raid.data.map(r => {
            const missing = r.degraded || 0;
            const tone = missing || r.failed ? 'status-offline' : '';
            const state = missing ? `${r.raid_disks - missing} of ${r.raid_disks} disks`
                : r.failed ? `${r.failed} failed` : r.sync_action && r.sync_action !== 'idle'
                ? `${escapeHtml(r.sync_action)} ${r.sync_percent ?? ''}%` : 'healthy';
            return `<span class="status-badge ${tone}"><span class="status-dot"></span>${escapeHtml(r.array_name)} ${escapeHtml(r.level || '')}: ${state}</span>`;
        }).join('');

        const table = (caption, head, rows, empty) => `
            <div class="table-wrapper">
                <table class="data-table data-table--compact">
                    <caption class="machine-caption">${caption}</caption>
                    <thead><tr>${head.map(([h, cls]) => `<th scope="col"${cls ? ` class="${cls}"` : ''}>${h}</th>`).join('')}</tr></thead>
                    <tbody>${rows || `<tr><td colspan="${head.length}" class="table-empty">${empty}</td></tr>`}</tbody>
                </table>
            </div>`;

        body.innerHTML = `
            <div class="machine-health">
                <div class="fig"><span class="fig-value">${m.procs_running ?? '—'}</span><span class="fig-label">Running tasks</span></div>
                <div class="fig"><span class="fig-value">${m.procs_blocked ?? '—'}</span><span class="fig-label">Waiting on I/O</span></div>
                <div class="fig"><span class="fig-value">${m.procs_zombie ?? '—'}</span><span class="fig-label">Zombie processes</span></div>
                <div class="machine-health-wide">
                    <span class="fig-label">Services</span>
                    <div class="machine-services">${services}</div>
                    <span class="fig-label">Pressure stalls</span>
                    <div>${pressure}</div>
                    ${raidLine ? `<span class="fig-label">Software RAID</span><div class="machine-services">${raidLine}</div>` : ''}
                    ${machineFacts(m)}
                </div>
            </div>
            ${table('Filesystems', [['Mount'], ['Type'], ['Used'], ['Free', 'col-numeric'], ['Size', 'col-numeric'], ['Inodes', 'col-numeric']],
                    fsRows, 'No filesystem data yet.')}
            ${gpuTable(gpus.data, m, table)}
            ${nfs.data.length ? table('NFS mounts', [['Mount'], ['Calls/s', 'col-numeric'], ['Read', 'col-numeric'], ['Write', 'col-numeric'],
                    ['Wait per call', 'col-numeric'], ['Resent', 'col-numeric']], nfs.data.map(nfsRow).join(''), '') : ''}
            <div class="machine-grid">
                ${table('Disks', [['Device'], ['Read', 'col-numeric'], ['Write', 'col-numeric'], ['IOPS', 'col-numeric'], ['Busy'], ['Wait', 'col-numeric']],
                        ioRows, 'No disk data yet.')}
                ${table('Network', [['Interface'], ['In', 'col-numeric'], ['Out', 'col-numeric'], ['Errors', 'col-numeric'], ['Drops', 'col-numeric']],
                        netRows, 'No network data yet.')}
            </div>
            ${table('Disk health (SMART)', [['Disk'], ['Health'], ['Powered on', 'col-numeric'], ['Wear', 'col-numeric'], ['Temp', 'col-numeric']],
                    smartRows, 'Not collected: the disk-health job is not installed on this server (virtual machines have no SMART).')}
            <p class="action-note">Disk and network rates are averages since the previous collection (normally 15 minutes); errors and drops are counts in that interval.
            ${idle ? `${idle} device${idle > 1 ? 's' : ''} with no I/O since boot hidden.` : ''}</p>`;
    }

    window.loadMachineDetail = loadMachineDetail;

    async function loadEnhancedServerCards() {
        const container = document.getElementById('enhanced-server-cards');
        if (!container) return;

        try {
            const response = await API.getLatestMetrics();
            if (!response.success || !response.data) return;

            // Use detailed cards for server details tab
            container.innerHTML = response.data.map((server, i) => renderDetailedServerCard(server, i)).join('');
            setupMachineDetail(response.data);
        } catch (error) {
            console.error('Error loading enhanced server cards:', error);
            container.innerHTML = `
                <div class="empty-state" style="grid-column: 1/-1;">
                    <i class="fas fa-server fa-2x"></i>
                    <p>Failed to load server cards</p>
                    <button class="btn btn-secondary" onclick="loadEnhancedServerCards()">
                        <i class="fas fa-sync-alt"></i> Retry
                    </button>
                </div>
            `;
        }
    }

    /**
     * Load user activity table
     */
    async function loadUserActivity() {
        const tableBody = document.getElementById('users-table-body');
        const serverFilter = document.getElementById('server-filter');

        if (!tableBody) return;

        try {
            const response = await API.getTopUsers();

            if (!response.success || !response.data) {
                tableBody.innerHTML = '<tr><td colspan="9" class="text-center">No user data available</td></tr>';
                return;
            }

            const users = response.data;

            if (serverFilter && serverFilter.children.length === 1) {
                const servers = [...new Set(users.map(u => u.server_name))];
                servers.forEach(server => {
                    const option = document.createElement('option');
                    option.value = server;
                    option.textContent = server;
                    serverFilter.appendChild(option);
                });
            }

            setupUserTableFilters(users);  // filters, sorts and renders
            setupFootprintLookup(users);
            loadLicenses();

            // Set initial result count
            const countEl = document.getElementById('users-result-count');
            if (countEl) countEl.textContent = `${users.length} user${users.length !== 1 ? 's' : ''}`;

        } catch (error) {
            console.error('Error loading user activity:', error);
            if (tableBody) {
                tableBody.innerHTML = `<tr><td colspan="9" class="text-center">
                    <div class="empty-state">
                        <i class="fas fa-exclamation-triangle fa-2x"></i>
                        <p>Failed to load user data</p>
                        <button class="btn btn-secondary" onclick="loadUserActivity()">
                            <i class="fas fa-sync-alt"></i> Retry
                        </button>
                    </div>
                </td></tr>`;
            }
            Toast.error('Failed to load user activity');
        }
    }

    /**
     * EDA license pools: per-vendor query status and features in use with holders
     */
    async function loadLicenses() {
        const vendorsEl = document.getElementById('license-vendors');
        const body = document.getElementById('licenses-table-body');
        if (!vendorsEl || !body) return;

        try {
            const response = await API.getLicenseSummary();
            const { vendors, features } = response.data;

            vendorsEl.innerHTML = vendors.length ? vendors.map(v => {
                const tone = v.status === 'failed' || v.stale ? 'status-offline'
                    : v.status === 'partial' ? 'status-warning' : 'status-online';
                const name = v.vendor === 'all' ? 'License query' : v.vendor.charAt(0).toUpperCase() + v.vendor.slice(1);
                const state = v.status === 'failed' ? 'query failed — last good data shown'
                    : v.stale ? `no update for ${v.minutes_since_query} min`
                    : v.status === 'partial' ? 'incomplete' : 'up to date';
                return `<span class="status-badge ${tone}" title="${escapeHtml(v.error || '')}">
                    <span class="status-dot"></span>${escapeHtml(name)}: ${escapeHtml(state)}</span>`;
            }).join('') : '<p class="cell-muted">License collection is not configured.</p>';

            if (!features.length) {
                body.innerHTML = '<tr><td colspan="4" class="table-empty">No licenses checked out right now.</td></tr>';
                return;
            }
            body.innerHTML = features.map(f => {
                const pct = f.issued ? Math.min(100, f.in_use / f.issued * 100) : 0;
                const tone = pct >= 100 ? 'danger' : pct >= 80 ? 'warning' : 'good';
                // One line per person and machine; extra seats shown as ×N
                const grouped = new Map();
                f.holders.forEach(h => {
                    const key = `${h.username}|${h.server_name || h.client_host || ''}`;
                    const g = grouped.get(key) || { ...h, seats: 0 };
                    g.seats += h.licenses || 1;
                    grouped.set(key, g);
                });
                const holders = [...grouped.values()].map(h =>
                    `${escapeHtml(h.username)}${h.seats > 1 ? ` ×${h.seats}` : ''}${h.server_name || h.client_host ? ` <span class="cell-muted">on ${escapeHtml(h.server_name || h.client_host)}</span>` : ''}${h.held ? ` <span class="cell-muted">· ${escapeHtml(h.held)}</span>` : ''}`
                ).join('<br>');
                return `
                    <tr>
                        <td><strong>${escapeHtml(f.feature)}</strong></td>
                        <td>${escapeHtml(f.vendor)}</td>
                        <td><div class="cell-bar">
                            <div class="bar-track"><div class="bar-fill ${tone}" style="width:${pct}%"></div></div>
                            <span class="bar-label">${f.in_use} / ${f.issued ?? '?'}</span>
                        </div></td>
                        <td class="license-holders">${holders || '—'}</td>
                    </tr>`;
            }).join('');
        } catch (error) {
            console.error('Error loading licenses:', error);
            body.innerHTML = `<tr><td colspan="4" class="table-empty">
                Failed to load license usage.
                <button class="btn btn-secondary" onclick="loadLicenses()"><i class="fas fa-sync-alt"></i> Retry</button>
            </td></tr>`;
        }
    }

    window.loadLicenses = loadLicenses;

    /**
     * Licenses grouped under a vendor subheading; one line per feature (and
     * client host), seats summed, longest hold shown.
     */
    function renderLicenseGroups(licenses) {
        // Grouped under a vendor subheading; one line per feature (and client
        // host), seats summed, longest hold shown
        const byVendor = new Map();
        (licenses || []).forEach(l => {
            if (!byVendor.has(l.vendor)) byVendor.set(l.vendor, new Map());
            const features = byVendor.get(l.vendor);
            const key = `${l.feature}|${l.client_host}`;
            const g = features.get(key);
            if (!g) { features.set(key, { ...l, licenses: l.licenses || 1 }); return; }
            g.licenses += l.licenses || 1;
            if ((l.held_minutes || 0) > (g.held_minutes || 0)) {
                Object.assign(g, { held: l.held, held_minutes: l.held_minutes, start_raw: l.start_raw });
            }
        });
        return [...byVendor.entries()]
            .sort(([a], [b]) => a.localeCompare(b))
            .map(([vendor, features]) => `
                <div class="license-group">
                    <span class="license-vendor">${escapeHtml(vendor)}</span>
                    ${[...features.values()].map(l => {
                        const seats = l.licenses > 1 ? ` ×${l.licenses}` : '';
                        const from = l.server_name ? '' : ` <span class="cell-muted">from ${escapeHtml(l.client_host || '?')}</span>`;
                        const held = escapeHtml(l.held || l.start_raw || '—');
                        return `<span class="license-chip" title="Checked out ${escapeHtml(l.start_raw || 'at an unknown time')}">`
                            + `${escapeHtml(l.feature)}${seats}${from} <span class="cell-muted">· ${held}</span></span>`;
                    }).join('')}
                </div>`).join('') || '<span class="cell-muted">—</span>';
    }

    function renderUsersTable(users) {
        const tableBody = document.getElementById('users-table-body');
        if (!tableBody) return;

        if (users.length === 0) {
            tableBody.innerHTML = `<tr><td colspan="9" class="table-empty">
                <i class="fas fa-users-slash"></i>No users found</td></tr>`;
            return;
        }

        tableBody.innerHTML = users.map(user => {
            // cpu is percent of one CPU (400 = four cores); the bar caps at one core
            const cpuRaw = Math.max(0, parseFloat(user.cpu || 0));
            const cpuVal = Math.min(100, cpuRaw);
            const cpuLabel = cpuRaw >= 100 ? `${(cpuRaw / 100).toFixed(1)} cores` : `${cpuRaw.toFixed(1)}%`;
            const memVal = Math.min(100, Math.max(0, parseFloat(user.mem || 0)));
            const cpuClass = cpuVal > 90 ? 'danger' : cpuVal > 70 ? 'warning' : 'good';
            const memClass = memVal > 90 ? 'danger' : memVal > 70 ? 'warning' : 'good';
            // Licenses held from this server: feature, extra seats, how long
            const licenses = renderLicenseGroups(user.licenses);

            // Inline mini-bar for CPU
            const cpuBar = `<div class="cell-bar">
                <div class="bar-track"><div class="bar-fill ${cpuClass}" style="width:${cpuVal}%"></div></div>
                <span class="bar-label">${cpuLabel}</span>
            </div>`;

            // Inline mini-bar for Memory
            const memBar = `<div class="cell-bar">
                <div class="bar-track"><div class="bar-fill ${memClass}" style="width:${memVal}%"></div></div>
                <span class="bar-label">${memVal.toFixed(1)}%</span>
            </div>`;

            return `
                <tr>
                    <td class="cell-server">${escapeHtml(user.server_name || 'N/A')}</td>
                    <td class="cell-user">
                        <button type="button" class="user-link" data-user="${escapeHtml(user.username || '')}"
                                aria-label="Show detail for ${escapeHtml(user.username || '')}">${escapeHtml(user.username || 'N/A')}</button>
                        ${user.full_name && user.full_name !== 'N/A' ? `<span class="cell-subline" title="${escapeHtml(user.full_name)}">${escapeHtml(user.full_name)}</span>` : ''}
                    </td>
                    <td>${cpuBar}</td>
                    <td>${memBar}</td>
                    <td class="cell-numeric">${user.disk == null ? '—' : `${parseFloat(user.disk).toFixed(1)} GB`}</td>
                    <td class="cell-numeric">${user.process_count || 0}</td>
                    <td class="cell-truncate" title="${escapeHtml(user.top_process || '')}">${escapeHtml(user.top_process || '—')}</td>
                    <td class="cell-licenses">${licenses}</td>
                    <td class="cell-muted cell-date" title="${escapeHtml(formatUserTimestamp(user.last_login))}">${formatUserDate(user.last_login)}</td>
                </tr>
            `;
        }).join('');
    }

    let userFiltersBound = false;
    let allUsersCache = [];
    let usersLoaded = false;

    // Users table sort state; any column header toggles it
    const userSort = { key: 'cpu', dir: 'desc' };

    /** Value used to sort a row by `key`; null/empty always sorts last. */
    function userSortValue(user, key, type) {
        if (key === 'licenses') {
            const lic = user.licenses || [];
            if (!lic.length) return null;
            // Seats held, then the longest hold breaks ties
            const longest = Math.max(0, ...lic.map(l => l.held_minutes || 0));
            return lic.reduce((n, l) => n + (l.licenses || 1), 0) * 1e7 + longest;
        }
        const value = user[key];
        if (value === null || value === undefined || value === '') return null;
        if (type === 'number') {
            const n = parseFloat(value);
            return Number.isNaN(n) ? null : n;
        }
        return String(value).toLowerCase();
    }

    function sortUsers(users) {
        const header = document.querySelector(`#users-table .th-sort[data-sort="${userSort.key}"]`);
        const type = header ? header.dataset.type : 'number';
        const sign = userSort.dir === 'asc' ? 1 : -1;
        return [...users].sort((a, b) => {
            const av = userSortValue(a, userSort.key, type);
            const bv = userSortValue(b, userSort.key, type);
            if (av === null && bv === null) return 0;
            if (av === null) return 1;
            if (bv === null) return -1;
            const cmp = type === 'number' ? av - bv : av.localeCompare(bv);
            return sign * cmp;
        });
    }

    function updateSortHeaders() {
        document.querySelectorAll('#users-table .th-sort').forEach(btn => {
            const active = btn.dataset.sort === userSort.key;
            btn.closest('th').setAttribute('aria-sort',
                active ? (userSort.dir === 'asc' ? 'ascending' : 'descending') : 'none');
        });
    }

    function applyUserFilters() {
        const searchBox = document.getElementById('user-search');
        const serverFilter = document.getElementById('server-filter');
        const allUsers = allUsersCache;
        let filteredUsers = allUsers;

        if (serverFilter && serverFilter.value) {
            filteredUsers = filteredUsers.filter(u => u.server_name === serverFilter.value);
        }

        if (searchBox && searchBox.value) {
            const search = searchBox.value.toLowerCase();
            filteredUsers = filteredUsers.filter(u =>
                (u.username || '').toLowerCase().includes(search) ||
                (u.full_name || '').toLowerCase().includes(search) ||
                (u.server_name || '').toLowerCase().includes(search) ||
                (u.licenses || []).some(l => l.feature.toLowerCase().includes(search))
            );
        }

        updateSortHeaders();
        if (!usersLoaded) return;  // sort choice is kept and applied once data arrives
        renderUsersTable(sortUsers(filteredUsers));

        // Update result count
        const countEl = document.getElementById('users-result-count');
        if (countEl) {
            const total = allUsers.length;
            const shown = filteredUsers.length;
            countEl.textContent = shown === total
                ? `${total} user${total !== 1 ? 's' : ''}`
                : `${shown} of ${total} users`;
        }
    }

    /** Bind search, server filter and sortable headers once, at page load. */
    function bindUserTableControls() {
        if (userFiltersBound) return;
        userFiltersBound = true;
        document.getElementById('users-table-body')?.addEventListener('click', event => {
            const link = event.target.closest('.user-link');
            if (link) openUserDetail(link.dataset.user, link);
        });
        document.getElementById('user-drawer-close')?.addEventListener('click', closeUserDetail);
        document.getElementById('user-drawer-backdrop')?.addEventListener('click', closeUserDetail);
        document.addEventListener('keydown', event => {
            if (event.key === 'Escape' && !document.getElementById('user-drawer')?.hidden) closeUserDetail();
        });
        document.getElementById('user-search')?.addEventListener('input', applyUserFilters);
        document.getElementById('server-filter')?.addEventListener('change', applyUserFilters);
        document.querySelectorAll('#users-table .th-sort').forEach(btn => {
            btn.addEventListener('click', () => {
                if (userSort.key === btn.dataset.sort) {
                    userSort.dir = userSort.dir === 'asc' ? 'desc' : 'asc';
                } else {
                    // Text columns start A→Z, numbers start largest first
                    userSort.key = btn.dataset.sort;
                    userSort.dir = btn.dataset.type === 'text' ? 'asc' : 'desc';
                }
                applyUserFilters();
            });
        });
    }

    /**
     * User detail drawer: one account across all servers, its licenses and
     * its recorded activity over time.
     */
    let drawerTrigger = null;
    let drawerUser = null;
    const HISTORY_RANGES = [[24, '24 h'], [24 * 7, '7 days'], [24 * 30, '30 days']];
    const SERIES_COLORS = ['blue', 'purple', 'cyan', 'green', 'orange', 'red'];

    function closeUserDetail() {
        const drawer = document.getElementById('user-drawer');
        if (!drawer || drawer.hidden) return;
        drawer.hidden = true;
        document.getElementById('user-drawer-backdrop').hidden = true;
        document.body.classList.remove('drawer-open');
        ChartManager.destroyChart('user-history-chart');
        drawerUser = null;
        drawerTrigger?.focus();
    }

    function openUserDetail(username, trigger) {
        const drawer = document.getElementById('user-drawer');
        if (!drawer || !username) return;
        // Tab panels animate with transforms, which would trap position: fixed
        // inside the panel; host the drawer on <body> instead
        if (drawer.parentElement !== document.body) {
            document.body.append(document.getElementById('user-drawer-backdrop'), drawer);
        }
        drawerTrigger = trigger || null;
        drawerUser = username;

        const rows = allUsersCache.filter(u => (u.username || '').toLowerCase() === username.toLowerCase());
        const fullName = rows.map(r => r.full_name).find(n => n && n !== 'N/A');
        document.getElementById('user-drawer-title').textContent = username;
        document.getElementById('user-drawer-sub').textContent = fullName || '';

        const sum = key => rows.reduce((n, r) => n + (parseFloat(r[key]) || 0), 0);
        const cores = sum('cpu') / 100;
        const rssGb = sum('rss_kb') / 1048576;
        const disk = rows.some(r => r.disk != null) ? sum('disk') : null;
        const licenses = rows.flatMap(r => r.licenses || [])
            // a checkout from an unmonitored host is attached to every row; count it once
            .filter((l, i, all) => all.findIndex(x => x.feature === l.feature && x.client_host === l.client_host
                && x.start_at === l.start_at && x.vendor === l.vendor) === i);
        const seats = licenses.reduce((n, l) => n + (l.licenses || 1), 0);

        const serverRows = [...rows].sort((a, b) => (b.cpu || 0) - (a.cpu || 0)).map(r => {
            const c = parseFloat(r.cpu || 0);
            return `<tr>
                <td class="cell-server">${escapeHtml(r.server_name)}</td>
                <td class="cell-numeric">${c >= 100 ? `${(c / 100).toFixed(1)} cores` : `${c.toFixed(1)}%`}</td>
                <td class="cell-numeric">${r.rss_kb != null ? formatBytes(r.rss_kb * 1024) : '—'}</td>
                <td class="cell-numeric">${r.disk == null ? '—' : `${parseFloat(r.disk).toFixed(1)} GB`}</td>
                <td class="cell-numeric">${r.process_count || 0}</td>
                <td class="cell-truncate" title="${escapeHtml(r.top_process || '')}">${escapeHtml(r.top_process || '—')}</td>
                <td class="cell-muted cell-date" title="${escapeHtml(formatUserTimestamp(r.last_login))}">${formatUserDate(r.last_login)}</td>
            </tr>`;
        }).join('');

        document.getElementById('user-drawer-body').innerHTML = `
            <div class="drawer-figures">
                <div class="fig"><span class="fig-value">${cores.toFixed(1)}</span><span class="fig-label">CPU cores now</span></div>
                <div class="fig"><span class="fig-value">${rssGb.toFixed(1)}<small> GB</small></span><span class="fig-label">Memory (RSS)</span></div>
                <div class="fig"><span class="fig-value">${disk == null ? '—' : disk.toFixed(1)}${disk == null ? '' : '<small> GB</small>'}</span><span class="fig-label">Disk</span></div>
                <div class="fig"><span class="fig-value">${seats}</span><span class="fig-label">Licenses held</span></div>
            </div>

            <h4 class="drawer-section">On each server</h4>
            <div class="table-wrapper">
                <table class="data-table data-table--compact">
                    <thead><tr>
                        <th scope="col">Server</th><th scope="col" class="col-numeric">CPU</th>
                        <th scope="col" class="col-numeric">Memory</th><th scope="col" class="col-numeric">Disk</th>
                        <th scope="col" class="col-numeric">Procs</th><th scope="col">Top process</th><th scope="col">Last login</th>
                    </tr></thead>
                    <tbody>${serverRows || '<tr><td colspan="7" class="table-empty">No current records.</td></tr>'}</tbody>
                </table>
            </div>

            <h4 class="drawer-section">Licenses held</h4>
            <div class="drawer-licenses">${renderLicenseGroups(licenses)}</div>

            <h4 class="drawer-section">Activity history</h4>
            <div class="history-ranges" role="group" aria-label="History range">
                ${HISTORY_RANGES.map(([h, label], i) => `<button type="button" class="btn btn-secondary btn-sm" data-hours="${h}" aria-pressed="${i === 0}">${label}</button>`).join('')}
            </div>
            <div class="chart-wrapper drawer-chart"><canvas id="user-history-chart" aria-label="CPU cores used over time per server"></canvas></div>
            <p class="action-note" id="user-history-note"></p>
            <div id="user-history-procs"></div>`;

        document.querySelectorAll('#user-drawer .history-ranges button').forEach(btn => {
            btn.addEventListener('click', () => {
                document.querySelectorAll('#user-drawer .history-ranges button')
                    .forEach(b => b.setAttribute('aria-pressed', String(b === btn)));
                loadUserHistory(username, parseInt(btn.dataset.hours, 10));
            });
        });

        drawer.hidden = false;
        document.getElementById('user-drawer-backdrop').hidden = false;
        document.body.classList.add('drawer-open');
        document.getElementById('user-drawer-close').focus();
        loadUserHistory(username, HISTORY_RANGES[0][0]);
    }

    async function loadUserHistory(username, hours) {
        const note = document.getElementById('user-history-note');
        const procs = document.getElementById('user-history-procs');
        let response;
        try {
            response = await API.getUserHistory(username, hours);
        } catch (error) {
            if (note) note.textContent = 'Failed to load activity history.';
            return;
        }
        if (drawerUser !== username) return;  // drawer closed or switched meanwhile
        const rows = response.data.slice().reverse();  // oldest first

        if (!rows.length) {
            ChartManager.destroyChart('user-history-chart');
            note.textContent = 'No recorded activity in this period: the account stayed below 5% of a core, 1 GB of memory and 1 MB/s of I/O.';
            procs.innerHTML = '';
            return;
        }

        // One series per server; x positions are the collection times
        const times = [...new Set(rows.map(r => r.timestamp))];
        const servers = [...new Set(rows.map(r => r.server_name))];
        const byKey = new Map(rows.map(r => [`${r.server_name}|${r.timestamp}`, r]));
        const labels = times.map(t => {
            const d = new Date(t);
            return hours <= 24
                ? d.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit' })
                : d.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
        });
        ChartManager.createLineChart('user-history-chart', {
            labels,
            datasets: servers.map((server, i) => ({
                label: server,
                data: times.map(t => {
                    const r = byKey.get(`${server}|${t}`);
                    return r ? +(r.cpu / 100).toFixed(2) : null;
                }),
                colorKey: SERIES_COLORS[i % SERIES_COLORS.length],
                fill: servers.length === 1,
                spanGaps: false,
                pointRadius: 2,
            })),
        }, {
            scales: { y: { beginAtZero: true, title: { display: true, text: 'CPU cores' } } },
            plugins: { tooltip: { callbacks: { label: ctx => `${ctx.dataset.label}: ${ctx.parsed.y} cores` } } },
        });

        note.textContent = `${rows.length} active sample${rows.length > 1 ? 's' : ''}. Gaps mean the account was idle `
            + '(below 5% of a core, 1 GB of memory and 1 MB/s of I/O) or the server was not reachable.';

        // Which programs kept the account busy
        const counts = new Map();
        rows.forEach(r => { if (r.top_process) counts.set(r.top_process, (counts.get(r.top_process) || 0) + 1); });
        const top = [...counts.entries()].sort((a, b) => b[1] - a[1]).slice(0, 6);
        procs.innerHTML = top.length ? `
            <h4 class="drawer-section">Busiest programs in this period</h4>
            <ul class="history-procs">${top.map(([name, n]) =>
                `<li><span>${escapeHtml(name)}</span><span class="cell-muted">${n} sample${n > 1 ? 's' : ''}</span></li>`).join('')}
            </ul>` : '';
    }

    function setupUserTableFilters(users) {
        allUsersCache = users;
        usersLoaded = true;
        bindUserTableControls();
        applyUserFilters();
    }

    /** Date only ("Oct 1, 2026"); the full timestamp goes in the cell's title. */
    function formatUserDate(timestamp) {
        if (!timestamp) return '—';
        const date = new Date(timestamp);
        if (isNaN(date)) return '—';
        return date.toLocaleDateString('en-US', { year: 'numeric', month: 'short', day: 'numeric' });
    }

    function formatUserTimestamp(timestamp) {
        if (!timestamp) return 'N/A';
        try {
            const date = new Date(timestamp);
            if (isNaN(date)) return 'N/A';
            // Logins are recorded as dates only; a midnight time carries no information
            const dateOnly = date.getHours() === 0 && date.getMinutes() === 0;
            return date.toLocaleString('en-US', dateOnly
                ? { year: 'numeric', month: 'short', day: 'numeric' }
                : { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
        } catch {
            return 'N/A';
        }
    }

    /**
     * Load performance analytics charts
     */
    async function loadPerformanceAnalytics() {
        const serverSelect = document.getElementById('analytics-server');
        const timeRange = document.getElementById('time-range');

        if (!serverSelect) return;

        try {
            const serversResponse = await API.getServerList();
            if (serversResponse.success && serversResponse.data) {
                if (serverSelect.children.length === 0) {
                    serversResponse.data.forEach(server => {
                        const option = document.createElement('option');
                        option.value = server;
                        option.textContent = server;
                        serverSelect.appendChild(option);
                    });
                }

                if (serversResponse.data.length > 0) {
                    const hours = parseInt(timeRange?.value || '24');
                    await loadServerCharts(serverSelect.value || serversResponse.data[0], hours);
                }
            }

            if (!analyticsControlsBound) {
                analyticsControlsBound = true;

                serverSelect.addEventListener('change', async () => {
                    const hours = parseInt(timeRange?.value || '24');
                    await loadServerCharts(serverSelect.value, hours);
                });

                if (timeRange) {
                    timeRange.addEventListener('change', async () => {
                        await loadServerCharts(serverSelect.value, parseInt(timeRange.value));
                    });
                }

                const refreshBtn = document.getElementById('refresh-charts');
                if (refreshBtn) {
                    refreshBtn.addEventListener('click', async () => {
                        const hours = parseInt(timeRange?.value || '24');
                        await loadServerCharts(serverSelect.value, hours);
                        Toast.success('Charts refreshed');
                    });
                }
            }

        } catch (error) {
            console.error('Error loading performance analytics:', error);
            Toast.error('Failed to load analytics');
        }
    }

    /**
     * Show or clear a "no data" placeholder over a chart canvas
     */
    function setChartEmpty(canvasId, message) {
        const canvas = document.getElementById(canvasId);
        if (!canvas) return;
        const wrapper = canvas.parentElement;
        let note = wrapper.querySelector('.chart-empty');
        if (message) {
            if (window.ChartManager) ChartManager.destroyChart(canvasId);
            if (!note) {
                note = document.createElement('div');
                note.className = 'chart-empty';
                wrapper.appendChild(note);
            }
            note.textContent = message;
        } else if (note) {
            note.remove();
        }
    }

    /**
     * Load charts for specific server
     */
    async function loadServerCharts(serverName, hours) {
        if (!serverName || !window.ChartManager) return;

        try {
            const response = await API.getHistoricalMetrics(serverName, hours);

            if (!response.success || !response.data || response.data.length === 0) {
                Toast.warning('No historical data available');
                return;
            }

            const data = response.data;
            const labels = data.map(d => {
                const date = new Date(d.timestamp);
                return date.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: '2-digit' });
            });

            // Use actual CPU utilization if available, else fall back to load
            const hasCpuUsage = data.some(d => d.cpu_usage_percent != null);
            ChartManager.createLineChart('cpu-chart', {
                labels,
                datasets: hasCpuUsage ? [
                    {
                        label: 'CPU Utilization %',
                        data: data.map(d => d.cpu_usage_percent != null ? parseFloat(d.cpu_usage_percent) : null),
                        colorKey: 'blue',
                        tension: 0.4, fill: true
                    },
                    {
                        label: 'CPU Load (5min)',
                        data: data.map(d => parseFloat(d.cpu_load_5min || 0)),
                        colorKey: 'grayLight',
                        tension: 0.4, fill: false, borderDash: [4, 4]
                    }
                ] : [{
                    label: 'CPU Load (5min)',
                    data: data.map(d => parseFloat(d.cpu_load_5min || 0)),
                    colorKey: 'blue',
                    tension: 0.4, fill: true
                }]
            }, hasCpuUsage ? { scales: { y: { min: 0, max: 100, title: { display: true, text: 'CPU %' } } } } : {});

            ChartManager.createLineChart('memory-chart', {
                labels,
                datasets: [{
                    label: 'RAM Usage %',
                    data: data.map(d => parseFloat(d.ram_percentage || 0)),
                    colorKey: 'purple',
                    tension: 0.4, fill: true
                }]
            }, { scales: { y: { min: 0, max: 100 } } });

            ChartManager.createLineChart('disk-chart', {
                labels,
                datasets: [{
                    label: 'Disk Usage %',
                    data: data.map(d => parseFloat(d.disk_percentage || 0)),
                    colorKey: 'green',
                    tension: 0.4, fill: true
                }]
            }, { scales: { y: { min: 0, max: 100 } } });

            ChartManager.createLineChart('connections-chart', {
                labels,
                datasets: [{
                    label: 'TCP Connections',
                    data: data.map(d => parseInt(d.tcp_connections || 0)),
                    colorKey: 'orange',
                    tension: 0.4, fill: true
                }]
            }, { scales: { y: { ticks: { precision: 0 } } } });

            // Network throughput chart (bytes → MB for readability)
            const hasNetData = data.some(d => d.net_rx_bytes || d.net_tx_bytes);
            setChartEmpty('network-throughput-chart', hasNetData ? null : 'No network counters reported in this window');
            if (hasNetData && document.getElementById('network-throughput-chart')) {
                ChartManager.createLineChart('network-throughput-chart', {
                    labels,
                    datasets: [
                        {
                            label: 'RX (cumulative MB)',
                            data: data.map(d => ((parseInt(d.net_rx_bytes) || 0) / 1048576).toFixed(2)),
                            colorKey: 'cyan',
                            tension: 0.4, fill: true
                        },
                        {
                            label: 'TX (cumulative MB)',
                            data: data.map(d => ((parseInt(d.net_tx_bytes) || 0) / 1048576).toFixed(2)),
                            colorKey: 'green',
                            tension: 0.4, fill: true
                        }
                    ]
                }, { scales: { y: { title: { display: true, text: 'Megabytes' } } } });
            }

            // Swap usage chart
            const hasSwapData = data.some(d => d.swap_percentage > 0);
            setChartEmpty('swap-chart', hasSwapData ? null : 'No swap in use during this window');
            if (hasSwapData && document.getElementById('swap-chart')) {
                ChartManager.createLineChart('swap-chart', {
                    labels,
                    datasets: [{
                        label: 'Swap Usage %',
                        data: data.map(d => parseFloat(d.swap_percentage || 0)),
                        colorKey: 'red',
                        tension: 0.4, fill: true
                    }]
                }, { scales: { y: { min: 0, max: 100, title: { display: true, text: '%' } } } });
            }

            ChartManager.createLineChart('users-chart', {
                labels,
                datasets: [{
                    label: 'Logged Users',
                    data: data.map(d => parseInt(d.logged_users || 0)),
                    colorKey: 'cyan',
                    tension: 0.4, fill: true
                }]
            }, { scales: { y: { ticks: { precision: 0 } } } });

            ChartManager.createLineChart('combined-chart', {
                labels,
                datasets: [
                    {
                        label: 'CPU Load (5min)',
                        data: data.map(d => parseFloat(d.cpu_load_5min || 0) * 10),
                        colorKey: 'blue',
                        yAxisID: 'y', tension: 0.4, fill: true
                    },
                    {
                        label: 'RAM %',
                        data: data.map(d => parseFloat(d.ram_percentage || 0)),
                        colorKey: 'purple',
                        yAxisID: 'y1', tension: 0.4, fill: true
                    },
                    {
                        label: 'Disk %',
                        data: data.map(d => parseFloat(d.disk_percentage || 0)),
                        colorKey: 'green',
                        yAxisID: 'y1', tension: 0.4, fill: true
                    }
                ]
            }, {
                scales: {
                    y: { type: 'linear', position: 'left', title: { display: true, text: 'CPU Load (x10)' } },
                    y1: { type: 'linear', position: 'right', title: { display: true, text: 'Percentage' }, min: 0, max: 100, grid: { drawOnChartArea: false } }
                }
            });

        } catch (error) {
            console.error('Error loading server charts:', error);
            Toast.error('Failed to load charts');
        }
    }

    /**
     * Load network monitor with connections chart
     */
    async function loadNetworkMonitor() {
        const overviewContainer = document.getElementById('network-overview');
        const connectionsContainer = document.getElementById('server-connections');

        if (!overviewContainer) return;

        try {
            const metricsResponse = await API.getLatestMetrics();

            if (!metricsResponse.success || !metricsResponse.data || metricsResponse.data.length === 0) return;

            const servers = metricsResponse.data;

            const totalConnections = servers.reduce((sum, s) => sum + (parseInt(s.tcp_connections) || 0), 0);
            const avgConnections = totalConnections / servers.length;
            const maxConnections = Math.max(...servers.map(s => parseInt(s.tcp_connections) || 0));
            const activeServers = servers.filter(s => (parseInt(s.tcp_connections) || 0) > 0).length;

            const netStats = [
                ['Total connections', totalConnections],
                ['Avg per server', avgConnections.toFixed(1)],
                ['Peak on one server', maxConnections],
                ['Servers with traffic', `${activeServers}<small>/${servers.length}</small>`]
            ];
            overviewContainer.innerHTML = netStats.map(([label, value], i) => `
                <div class="overview-stat" style="--i:${i}">
                    <div class="stat-value">${value}</div>
                    <div class="stat-label">${label}</div>
                </div>`).join('');

            // Connections bar chart — one brand colour; the busiest server is emphasised
            if (window.ChartManager) {
                const counts = servers.map(s => parseInt(s.tcp_connections) || 0);
                ChartManager.createBarChart('network-activity-chart', {
                    labels: servers.map(s => s.server_name),
                    datasets: [{
                        label: 'TCP connections',
                        data: counts,
                        colorKeys: counts.map(c => (c === maxConnections && c > 0) ? 'blue' : 'blueSoft'),
                        borderRadius: 0,
                        borderSkipped: false,
                        maxBarThickness: 56
                    }]
                }, { plugins: { legend: { display: false } } });
            }

            if (connectionsContainer) {
                const hasNet = servers.some(s => s.net_rx_bytes || s.net_tx_bytes);
                connectionsContainer.innerHTML = `
                    <div class="table-wrapper">
                        <table class="data-table">
                            <thead>
                                <tr>
                                    <th scope="col">Server</th>
                                    <th scope="col" style="min-width:200px">TCP connections</th>
                                    <th scope="col" class="col-numeric">Users</th>
                                    ${hasNet ? '<th scope="col" class="col-numeric">RX (cumulative)</th><th scope="col" class="col-numeric">TX (cumulative)</th>' : ''}
                                </tr>
                            </thead>
                            <tbody>
                                ${servers.map(server => {
                                    const c = parseInt(server.tcp_connections) || 0;
                                    const share = maxConnections > 0 ? (c / maxConnections) * 100 : 0;
                                    return `
                                    <tr>
                                        <td class="cell-server">${escapeHtml(server.server_name)}</td>
                                        <td>
                                            <div class="cell-bar">
                                                <div class="bar-track"><div class="bar-fill good" style="width:${share}%"></div></div>
                                                <span class="bar-label">${c}</span>
                                            </div>
                                        </td>
                                        <td class="cell-numeric">${server.logged_users || 0}</td>
                                        ${hasNet ? `<td class="cell-numeric">${formatBytes(server.net_rx_bytes)}</td><td class="cell-numeric">${formatBytes(server.net_tx_bytes)}</td>` : ''}
                                    </tr>`;
                                }).join('')}
                            </tbody>
                        </table>
                    </div>`;
            }

        } catch (error) {
            console.error('Error loading network monitor:', error);
            Toast.error('Failed to load network data');
        }
    }

    /**
     * Escape HTML to prevent XSS
     */
    function escapeHtml(text) {
        if (!text) return '';
        const map = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;' };
        return String(text).replace(/[&<>"']/g, m => map[m]);
    }

    // Initialize on DOM load
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initializeDashboard);
    } else {
        initializeDashboard();
    }
})();
