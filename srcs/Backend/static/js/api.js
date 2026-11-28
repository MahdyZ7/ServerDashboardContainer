/**
 * API Client
 * Handles all API communication with retry logic, timeout, and exponential backoff
 */

(function() {
    'use strict';

    const API_BASE = DASHBOARD_CONFIG.apiBaseUrl || '/api';
    const MAX_RETRIES = 3;
    const BASE_DELAY = 500;
    const FETCH_TIMEOUT = 10000;

    /** "?min_isa=3&ecc=1" from placement requirements; empty values are left out */
    function requirementQuery(req) {
        const params = new URLSearchParams();
        Object.entries(req || {}).forEach(([k, v]) => {
            if (v === true) params.set(k, '1');
            else if (v) params.set(k, String(v));
        });
        const q = params.toString();
        return q ? `?${q}` : '';
    }

    /**
     * Fetch with timeout
     */
    function fetchWithTimeout(url, options, timeout = FETCH_TIMEOUT) {
        const controller = new AbortController();
        const id = setTimeout(() => controller.abort(), timeout);

        return fetch(url, {
            ...options,
            signal: controller.signal
        }).finally(() => clearTimeout(id));
    }

    /**
     * Fetch with retry logic and exponential backoff
     */
    async function fetchWithRetry(url, options = {}, retries = MAX_RETRIES) {
        try {
            const response = await fetchWithTimeout(url, {
                ...options,
                headers: {
                    'Content-Type': 'application/json',
                    ...options.headers
                }
            });

            if (!response.ok) {
                const httpError = new Error(`HTTP error! status: ${response.status}`);
                httpError.status = response.status;
                throw httpError;
            }

            return await response.json();

        } catch (error) {
            // Client errors (e.g. 404 unknown user) will not succeed on retry
            if (error.status && error.status < 500) throw error;
            if (retries > 0) {
                const attempt = MAX_RETRIES - retries + 1;
                const delay = BASE_DELAY * Math.pow(2, attempt - 1);
                console.warn(`Retry ${attempt}/${MAX_RETRIES} in ${delay}ms...`);
                await sleep(delay);
                return fetchWithRetry(url, options, retries - 1);
            } else {
                throw error;
            }
        }
    }

    function sleep(ms) {
        return new Promise(resolve => setTimeout(resolve, ms));
    }

    const API = {
        async getLatestMetrics() {
            return fetchWithRetry(`${API_BASE}/servers/metrics/latest`);
        },

        async getHistoricalMetrics(serverName, hours = 24) {
            return fetchWithRetry(`${API_BASE}/servers/${encodeURIComponent(serverName)}/metrics/historical/${hours}`);
        },

        async getServerStatus(serverName) {
            return fetchWithRetry(`${API_BASE}/servers/${encodeURIComponent(serverName)}/status`);
        },

        async getServerList() {
            return fetchWithRetry(`${API_BASE}/servers/list`);
        },

        async getTopUsers() {
            return fetchWithRetry(`${API_BASE}/users/top`);
        },

        async getTopUsersByServer(serverName) {
            return fetchWithRetry(`${API_BASE}/users/top/${encodeURIComponent(serverName)}`);
        },

        async getSystemOverview() {
            return fetchWithRetry(`${API_BASE}/system/overview`);
        },

        async getAttentionItems() {
            return fetchWithRetry(`${API_BASE}/insights/attention`);
        },

        // Overview table: servers ranked by free capacity with sessions and mounts.
        // requirements: { min_isa: 1-4, ecc: true, min_free_ram_gb: number } (all optional)
        async getFleet(requirements = {}) {
            return fetchWithRetry(`${API_BASE}/overview/fleet${requirementQuery(requirements)}`);
        },

        async getPlacement(requirements = {}) {
            return fetchWithRetry(`${API_BASE}/insights/placement${requirementQuery(requirements)}`);
        },

        async getUserFootprint(username) {
            return fetchWithRetry(`${API_BASE}/users/${encodeURIComponent(username)}/footprint`);
        },

        async getServerHealth(serverName) {
            return fetchWithRetry(`${API_BASE}/health/${encodeURIComponent(serverName)}`);
        },

        // detail: 'filesystems' | 'disk-io' | 'network' | 'services' | 'raid' | 'disk-health' ... (latest collection run)
        async getServerDetail(serverName, detail) {
            return fetchWithRetry(`${API_BASE}/servers/${encodeURIComponent(serverName)}/${encodeURIComponent(detail)}`);
        },

        // One server's page: capacity, required mounts, SSH/VNC sessions, top users
        async getServerSummary(serverName) {
            return fetchWithRetry(`${API_BASE}/servers/${encodeURIComponent(serverName)}/summary`);
        },

        async getLicenseSummary() {
            return fetchWithRetry(`${API_BASE}/licenses/summary`);
        },

        async getLicenseHistory(feature, hours = 24) {
            return fetchWithRetry(`${API_BASE}/licenses/history/${encodeURIComponent(feature)}?hours=${encodeURIComponent(hours)}`);
        },

        async getUserHistory(username, hours = 24) {
            return fetchWithRetry(`${API_BASE}/users/${encodeURIComponent(username)}/history/${encodeURIComponent(hours)}`);
        }
    };

    window.API = API;
})();
