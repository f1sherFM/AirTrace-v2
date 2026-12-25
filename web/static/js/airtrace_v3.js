/**
 * AirTrace v3 Client Enhancements
 * - Instant City Search & Autocomplete
 * - LocalStorage Favorites System
 * - Pure SVG Interactive Forecast Timeline Chart
 * - Pure SVG History / Trends Chart
 */

(function () {
    'use strict';

    /**
     * Helper to escape HTML characters to prevent XSS vulnerabilities.
     */
    function validAqi(value) {
        return Number.isInteger(value) && value >= 0 && value <= 500;
    }

    function safeColor(value, fallback = '#38bdf8') {
        return typeof value === 'string' && /^#[0-9a-f]{6}$/i.test(value) ? value : fallback;
    }

    function escapeHtml(str) {
        if (str === null || str === undefined) return '';
        return String(str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#039;');
    }

    // -------------------------------------------------------------
    // 1. Instant City Search & Autocomplete
    // -------------------------------------------------------------
    function initCitySearch() {
        const input = document.getElementById('global-city-search');
        const resultsBox = document.getElementById('city-search-results');
        if (!input || !resultsBox) return;

        let debounceTimer = null;
        let activeIndex = -1;
        let searchGeneration = 0;

        async function fetchSearchResults(query) {
            const generation = ++searchGeneration;
            if (!query || query.trim().length === 0) {
                resultsBox.classList.add('hidden');
                resultsBox.innerHTML = '';
                return;
            }

            try {
                const res = await fetch('/v3/cities?q=' + encodeURIComponent(query.trim()) + '&limit=8');
                if (!res.ok) return;
                const data = await res.json();
                if (generation === searchGeneration && input.value.trim() === query.trim()) {
                    renderResults(data.cities || []);
                }
            } catch (err) {
                console.error('City search failed', err);
            }
        }

        function renderResults(cities) {
            if (!cities || cities.length === 0) {
                resultsBox.innerHTML = '<div class="p-3 text-sm text-white/60 text-center">Город не найден. Нажмите "Свои координаты".</div>';
                resultsBox.classList.remove('hidden');
                return;
            }

            let html = '<div class="py-1">';
            cities.forEach((city, idx) => {
                const escapedName = escapeHtml(city.name);
                const escapedKey = encodeURIComponent(city.key || '');
                const regionStr = city.region ? `<span class="text-xs text-white/50 block">${escapeHtml(city.region)}</span>` : '';
                const majorBadge = city.is_major ? '<span class="text-[10px] bg-teal-500/20 text-teal-300 px-1.5 py-0.5 rounded ml-2">Крупный</span>' : '';
                html += `
                    <a href="/city/${escapedKey}" 
                       data-index="${idx}"
                       class="search-result-item block px-4 py-2.5 hover:bg-white/15 transition-colors border-b border-white/5 last:border-0 flex items-center justify-between">
                        <div>
                            <div class="font-medium text-sm text-white flex items-center">${escapedName} ${majorBadge}</div>
                            ${regionStr}
                        </div>
                        <i data-lucide="arrow-right" class="w-4 h-4 text-white/40"></i>
                    </a>
                `;
            });
            html += '</div>';

            resultsBox.innerHTML = html;
            resultsBox.classList.remove('hidden');
            if (window.lucide) window.lucide.createIcons();
            activeIndex = -1;
        }

        input.addEventListener('input', function (e) {
            clearTimeout(debounceTimer);
            searchGeneration++;
            resultsBox.classList.add('hidden');
            debounceTimer = setTimeout(() => fetchSearchResults(e.target.value), 180);
        });

        input.addEventListener('focus', function () {
            if (input.value.trim().length > 0) {
                fetchSearchResults(input.value);
            }
        });

        // Keyboard navigation
        input.addEventListener('keydown', function (e) {
            const items = resultsBox.querySelectorAll('.search-result-item');
            if (items.length === 0 || resultsBox.classList.contains('hidden')) return;

            if (e.key === 'ArrowDown') {
                e.preventDefault();
                activeIndex = (activeIndex + 1) % items.length;
                updateActiveItem(items);
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                activeIndex = (activeIndex - 1 + items.length) % items.length;
                updateActiveItem(items);
            } else if (e.key === 'Enter') {
                if (activeIndex >= 0 && items[activeIndex]) {
                    e.preventDefault();
                    items[activeIndex].click();
                }
            } else if (e.key === 'Escape') {
                searchGeneration++;
                resultsBox.classList.add('hidden');
            }
        });

        function updateActiveItem(items) {
            items.forEach((item, idx) => {
                if (idx === activeIndex) {
                    item.classList.add('bg-white/20');
                    item.scrollIntoView({ block: 'nearest' });
                } else {
                    item.classList.remove('bg-white/20');
                }
            });
        }

        // Close on click outside
        document.addEventListener('click', function (e) {
            if (!input.contains(e.target) && !resultsBox.contains(e.target)) {
                searchGeneration++;
                resultsBox.classList.add('hidden');
            }
        });
    }

    // -------------------------------------------------------------
    // 2. Favorites System (localStorage)
    // -------------------------------------------------------------
    const FAVORITES_KEY = 'airtrace_v3_favorites';

    function getFavorites() {
        try {
            const raw = localStorage.getItem(FAVORITES_KEY);
            if (raw === null) return [{ key: 'moscow', name: 'Москва' }, { key: 'spb', name: 'Санкт-Петербург' }];
            const saved = JSON.parse(raw);
            return Array.isArray(saved) ? saved.filter(f => f && typeof f.key === 'string' && typeof f.name === 'string') : [];
        } catch {
            return [];
        }
    }

    function saveFavorites(favs) {
        try {
            localStorage.setItem(FAVORITES_KEY, JSON.stringify(favs));
        } catch (e) {
            console.error('Failed to save favorites', e);
        }
    }

    function renderFavoritesBar() {
        const bar = document.getElementById('favorites-bar');
        if (!bar) return;

        const favs = getFavorites();
        if (favs.length === 0) {
            bar.innerHTML = '<span class="text-xs text-white/40 italic">Добавляйте города в избранное звездочкой ⭐</span>';
            return;
        }

        let html = '<div class="flex items-center gap-2 flex-wrap">';
        html += '<span class="text-xs text-white/60 mr-1 flex items-center gap-1"><i data-lucide="star" class="w-3.5 h-3.5 text-amber-300"></i> Избранное:</span>';
        
        favs.forEach(f => {
            const escapedKey = encodeURIComponent(f.key || '');
            const escapedName = escapeHtml(f.name || f.key);
            html += `
                <div class="inline-flex items-center gap-1 bg-white/10 hover:bg-white/20 border border-white/15 rounded-lg px-2.5 py-1 text-xs text-white transition-colors">
                    <a href="/city/${escapedKey}" class="hover:underline">${escapedName}</a>
                    <button type="button" class="remove-fav-btn text-white/40 hover:text-rose-300 ml-1" data-key="${escapeHtml(f.key)}" title="Удалить">✕</button>
                </div>
            `;
        });
        html += '</div>';

        bar.innerHTML = html;
        if (window.lucide) window.lucide.createIcons();

        // Bind remove buttons
        bar.querySelectorAll('.remove-fav-btn').forEach(btn => {
            btn.addEventListener('click', function (e) {
                e.stopPropagation();
                const key = this.getAttribute('data-key');
                const updated = getFavorites().filter(item => item.key !== key);
                saveFavorites(updated);
                renderFavoritesBar();
                updateCityFavoriteBtn();
                syncAllCardStars();
            });
        });
    }

    function updateStarVisual(btn, isFav) {
        if (isFav) {
            btn.innerHTML = '<i data-lucide="star" class="w-4 h-4 fill-amber-300 text-amber-300"></i>';
            btn.setAttribute('title', 'Удалить из избранного');
        } else {
            btn.innerHTML = '<i data-lucide="star" class="w-4 h-4 text-white/30 hover:text-amber-300"></i>';
            btn.setAttribute('title', 'Добавить в избранное');
        }
        if (window.lucide) window.lucide.createIcons();
    }

    function syncAllCardStars() {
        const favs = getFavorites();
        document.querySelectorAll('.card-fav-star').forEach(btn => {
            const key = btn.getAttribute('data-city-key');
            const isFav = favs.some(f => f.key === key);
            updateStarVisual(btn, isFav);
        });
    }

    function initCardFavoriteButtons() {
        const favs = getFavorites();
        document.querySelectorAll('.card-fav-star').forEach(btn => {
            const key = btn.getAttribute('data-city-key');
            const isFav = favs.some(f => f.key === key);
            updateStarVisual(btn, isFav);

            btn.onclick = function (e) {
                e.preventDefault();
                e.stopPropagation();
                const name = btn.getAttribute('data-city-name');
                let currentFavs = getFavorites();
                const exists = currentFavs.some(f => f.key === key);
                if (exists) {
                    currentFavs = currentFavs.filter(f => f.key !== key);
                } else {
                    currentFavs.push({ key, name });
                }
                saveFavorites(currentFavs);
                updateStarVisual(btn, !exists);
                renderFavoritesBar();
                updateCityFavoriteBtn();
                syncAllCardStars();
            };
        });
    }

    function updateCityFavoriteBtn() {
        const favBtn = document.getElementById('city-fav-toggle-btn');
        if (!favBtn) return;

        const currentKey = favBtn.getAttribute('data-city-key');
        const currentName = favBtn.getAttribute('data-city-name');
        if (!currentKey) return;

        const favs = getFavorites();
        const isFav = favs.some(f => f.key === currentKey);

        if (isFav) {
            favBtn.innerHTML = '<i data-lucide="star" class="w-4 h-4 fill-amber-300 text-amber-300"></i><span>В избранном</span>';
            favBtn.classList.add('bg-amber-500/20', 'border-amber-400/40');
        } else {
            favBtn.innerHTML = '<i data-lucide="star" class="w-4 h-4 text-white/70"></i><span>В избранное</span>';
            favBtn.classList.remove('bg-amber-500/20', 'border-amber-400/40');
        }
        if (window.lucide) window.lucide.createIcons();
    }

    function initFavoriteButton() {
        const favBtn = document.getElementById('city-fav-toggle-btn');
        if (!favBtn) return;

        favBtn.addEventListener('click', function () {
            const currentKey = favBtn.getAttribute('data-city-key');
            const currentName = favBtn.getAttribute('data-city-name');
            if (!currentKey) return;

            let favs = getFavorites();
            const exists = favs.some(f => f.key === currentKey);

            if (exists) {
                favs = favs.filter(f => f.key !== currentKey);
            } else {
                favs.push({ key: currentKey, name: currentName });
            }
            saveFavorites(favs);
            updateCityFavoriteBtn();
            renderFavoritesBar();
        });

        updateCityFavoriteBtn();
    }

    // -------------------------------------------------------------
    // 3. Pure SVG Interactive Forecast Timeline Chart
    // -------------------------------------------------------------
    function renderForecastChart() {
        const container = document.getElementById('forecast-chart-container');
        if (!container) return;
        const data = (Array.isArray(window.FORECAST_DATA) ? window.FORECAST_DATA : [])
            .filter(d => d && validAqi(d.aqi) && Number.isFinite(Date.parse(d.timestamp)))
            .map(d => ({ ...d, epoch: Date.parse(d.timestamp) }))
            .sort((a, b) => a.epoch - b.epoch);
        if (!data.length) {
            container.textContent = 'Проверенный прогноз недоступен';
            return;
        }

        const width = container.clientWidth || 700;
        const height = 220;
        const padLeft = 40;
        const padRight = 20;
        const padTop = 30;
        const padBottom = 35;
        const chartW = width - padLeft - padRight;
        const chartH = height - padTop - padBottom;

        const aqiValues = data.map(d => d.aqi || 0);
        const maxVal = Math.max(160, Math.ceil(Math.max(...aqiValues) / 50) * 50);

        const firstEpoch = data[0].epoch;
        const lastEpoch = data[data.length - 1].epoch;
        const span = Math.max(lastEpoch - firstEpoch, 3600000);
        function getX(epoch) {
            return padLeft + ((epoch - firstEpoch) / span) * chartW;
        }

        function getY(val) {
            return padTop + (1 - (val / maxVal)) * chartH;
        }

        function getAqiColor(val) {
            if (val <= 50) return '#10B981';
            if (val <= 100) return '#F59E0B';
            if (val <= 150) return '#F97316';
            if (val <= 200) return '#EF4444';
            return '#8B5CF6';
        }

        // A missing/unverified hour creates a real gap, not an interpolated curve.
        const points = data.map(d => ({
            x: getX(d.epoch), y: getY(d.aqi), aqi: d.aqi,
            time: d.time, epoch: d.epoch, pm25: d.pm25, cat: d.category
        }));
        const segments = [];
        points.forEach(point => {
            const previous = segments.at(-1)?.at(-1);
            if (!previous || point.epoch - previous.epoch !== 3600000) {
                segments.push([point]);
            } else {
                segments.at(-1).push(point);
            }
        });
        const segmentPath = segment => segment.map((point, index) =>
            `${index ? 'L' : 'M'} ${point.x} ${point.y}`).join(' ');
        const pathD = segments.map(segmentPath).join(' ');
        const areaD = segments.filter(segment => segment.length > 1).map(segment =>
            `${segmentPath(segment)} L ${segment.at(-1).x} ${height - padBottom} L ${segment[0].x} ${height - padBottom} Z`).join(' ');

        // Safety Threshold Lines
        const thresholds = [
            { val: 50, label: '50 Хорошо', color: 'rgba(16, 185, 129, 0.35)' },
            { val: 100, label: '100 Умеренно', color: 'rgba(245, 158, 11, 0.35)' },
            { val: 150, label: '150 Вредно', color: 'rgba(249, 115, 22, 0.35)' }
        ];

        let thresholdLines = '';
        thresholds.forEach(t => {
            if (t.val <= maxVal) {
                const y = getY(t.val);
                thresholdLines += `
                    <line x1="${padLeft}" y1="${y}" x2="${width - padRight}" y2="${y}" stroke="${t.color}" stroke-dasharray="4 4" stroke-width="1" />
                    <text x="${padLeft + 4}" y="${y - 4}" fill="rgba(255,255,255,0.4)" font-size="9">${t.label}</text>
                `;
            }
        });

        // X Axis Time Labels (every 4-6 points)
        const step = Math.max(1, Math.floor(data.length / 6));
        let xLabels = '';
        for (let i = 0; i < data.length; i += step) {
            const pt = points[i];
            xLabels += `
                <text x="${pt.x}" y="${height - 12}" fill="rgba(255,255,255,0.6)" font-size="11" text-anchor="middle">${escapeHtml(pt.time)}</text>
                <line x1="${pt.x}" y1="${height - padBottom}" x2="${pt.x}" y2="${height - padBottom + 4}" stroke="rgba(255,255,255,0.2)" />
            `;
        }

        // SVG string
        const svg = `
            <svg viewBox="0 0 ${width} ${height}" class="w-full h-auto overflow-visible select-none" id="forecast-svg">
                <defs>
                    <linearGradient id="forecastAreaGrad" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="0%" stop-color="#38BDF8" stop-opacity="0.35" />
                        <stop offset="100%" stop-color="#38BDF8" stop-opacity="0.0" />
                    </linearGradient>
                </defs>
                ${thresholdLines}
                <path d="${areaD}" fill="url(#forecastAreaGrad)" />
                <path d="${pathD}" fill="none" stroke="#38BDF8" stroke-width="3" stroke-linecap="round" />
                ${points.map((p, idx) => `
                    <circle cx="${p.x}" cy="${p.y}" r="4" fill="${getAqiColor(p.aqi)}" stroke="#0f172a" stroke-width="2" class="cursor-pointer hover:r-6 transition-all" data-idx="${idx}" />
                `).join('')}
                ${xLabels}
                <!-- Hover guide line -->
                <line id="hover-line" x1="0" y1="${padTop}" x2="0" y2="${height - padBottom}" stroke="rgba(255,255,255,0.5)" stroke-width="1" stroke-dasharray="3 3" style="display:none;" />
            </svg>
            <div id="chart-tooltip" class="absolute hidden bg-slate-900/95 border border-white/20 backdrop-blur-md rounded-xl p-3 text-xs pointer-events-none shadow-2xl z-50"></div>
        `;

        container.innerHTML = svg;

        // Tooltip interactivity
        const svgElem = document.getElementById('forecast-svg');
        const tooltip = document.getElementById('chart-tooltip');
        const hoverLine = document.getElementById('hover-line');

        svgElem.addEventListener('mousemove', function (e) {
            const rect = svgElem.getBoundingClientRect();
            const mouseX = ((e.clientX - rect.left) / rect.width) * width;

            // Find closest point
            let closest = null;
            let minDist = Infinity;
            points.forEach(pt => {
                const dist = Math.abs(pt.x - mouseX);
                if (dist < minDist) {
                    minDist = dist;
                    closest = pt;
                }
            });

            if (closest && minDist < Math.max(12, (chartW / span) * 1800000)) {
                hoverLine.setAttribute('x1', closest.x);
                hoverLine.setAttribute('x2', closest.x);
                hoverLine.style.display = 'block';

                tooltip.innerHTML = `
                    <div class="font-semibold text-white mb-1">${escapeHtml(closest.time)}</div>
                    <div class="flex items-center gap-2 mb-1">
                        <span class="w-2.5 h-2.5 rounded-full" style="background:${getAqiColor(closest.aqi)}"></span>
                        <span class="text-sm font-bold text-white">AQI ${closest.aqi}</span>
                        <span class="text-white/70">(${escapeHtml(closest.cat)})</span>
                    </div>
                    <div class="text-white/60">PM2.5: ${Number.isFinite(closest.pm25) ? closest.pm25 + ' мкг/м³' : '--'}</div>
                `;

                const toolX = (closest.x / width) * rect.width;
                const toolY = (closest.y / height) * rect.height;
                tooltip.style.left = `${Math.min(rect.width - 140, Math.max(10, toolX - 60))}px`;
                tooltip.style.top = `${Math.max(10, toolY - 70)}px`;
                tooltip.classList.remove('hidden');
            } else {
                hoverLine.style.display = 'none';
                tooltip.classList.add('hidden');
            }
        });

        svgElem.addEventListener('mouseleave', function () {
            hoverLine.style.display = 'none';
            tooltip.classList.add('hidden');
        });
    }

    // -------------------------------------------------------------
    // 4. Pure SVG Trends / History Chart
    // -------------------------------------------------------------
    function renderTrendsChart() {
        const container = document.getElementById('trends-chart-container');
        if (!container || !window.TRENDS_DATA || window.TRENDS_DATA.length < 2) return;

        const data = window.TRENDS_DATA;
        const width = container.clientWidth || 700;
        const height = 200;
        const padLeft = 40;
        const padRight = 20;
        const padTop = 25;
        const padBottom = 35;
        const chartW = width - padLeft - padRight;
        const chartH = height - padTop - padBottom;

        const maxAqi = Math.max(100, Math.ceil(Math.max(...data.map(d => d.aqi_max ?? d.aqi ?? 50)) / 25) * 25);

        function getX(idx) { return padLeft + (idx / (data.length - 1)) * chartW; }
        function getY(val) { return padTop + (1 - (val / maxAqi)) * chartH; }

        let avgPoints = data.map((d, i) => ({ x: getX(i), y: getY(d.aqi_avg ?? d.aqi), val: d.aqi_avg ?? d.aqi, label: d.label }));
        let pathD = `M ${avgPoints[0].x} ${avgPoints[0].y}`;
        for (let i = 1; i < avgPoints.length; i++) {
            const prev = avgPoints[i - 1];
            const curr = avgPoints[i];
            const midX = (prev.x + curr.x) / 2;
            pathD += ` C ${midX} ${prev.y}, ${midX} ${curr.y}, ${curr.x} ${curr.y}`;
        }

        let bars = '';
        data.forEach((d, i) => {
            const x = getX(i);
            const yMin = getY(d.aqi_min ?? d.aqi);
            const yMax = getY(d.aqi_max ?? d.aqi);
            bars += `
                <line x1="${x}" y1="${yMin}" x2="${x}" y2="${yMax}" stroke="rgba(56, 189, 248, 0.4)" stroke-width="4" stroke-linecap="round" />
                <circle cx="${x}" cy="${getY(d.aqi_avg ?? d.aqi)}" r="4.5" fill="#38BDF8" />
                <text x="${x}" y="${height - 12}" fill="rgba(255,255,255,0.6)" font-size="10" text-anchor="middle">${escapeHtml(d.label)}</text>
            `;
        });

        container.innerHTML = `
            <svg viewBox="0 0 ${width} ${height}" class="w-full h-auto overflow-visible select-none">
                <line x1="${padLeft}" y1="${getY(50)}" x2="${width - padRight}" y2="${getY(50)}" stroke="rgba(16, 185, 129, 0.3)" stroke-dasharray="4 4" />
                <line x1="${padLeft}" y1="${getY(100)}" x2="${width - padRight}" y2="${getY(100)}" stroke="rgba(245, 158, 11, 0.3)" stroke-dasharray="4 4" />
                <path d="${pathD}" fill="none" stroke="#38BDF8" stroke-width="2.5" />
                ${bars}
            </svg>
        `;
    }

    // -------------------------------------------------------------
    // 5. Client-side Visited Cities Storage & Catalog Card Hydration
    // -------------------------------------------------------------
    const VISIT_MAX_AGE_MS = 30 * 60 * 1000;
    const VISIT_KEY = 'airtrace_city_visits';

    function getVerifiedVisits(now = Date.now()) {
        try {
            const saved = JSON.parse(localStorage.getItem(VISIT_KEY) || '{}');
            if (!saved || typeof saved !== 'object' || Array.isArray(saved)) return {};
            const entries = Object.entries(saved).filter(([key, item]) =>
                /^[a-z0-9_-]+$/.test(key) && item && validAqi(item.aqi) &&
                Number.isFinite(item.measuredAt) && item.measuredAt <= now + 5 * 60 * 1000 &&
                now - item.measuredAt <= VISIT_MAX_AGE_MS);
            return Object.fromEntries(entries.sort((a, b) => b[1].measuredAt - a[1].measuredAt).slice(0, 50));
        } catch {
            return {};
        }
    }

    function saveCurrentCityVisit() {
        const meta = document.getElementById('city-meta');
        if (!meta) return;
        const key = meta.dataset.cityKey;
        if (!key || !/^[a-z0-9_-]+$/.test(key)) return;
        const aqi = Number(meta.dataset.aqi);
        const measuredAt = Date.parse(meta.dataset.measuredAt);
        const now = Date.now();
        if (!validAqi(aqi) || !Number.isFinite(measuredAt) || measuredAt > now + 5 * 60 * 1000 || now - measuredAt > VISIT_MAX_AGE_MS) return;
        const visits = getVerifiedVisits(now);
        visits[key] = {
            aqi,
            category: meta.dataset.category || '',
            color: safeColor(meta.dataset.color),
            measuredAt
        };
        try {
            const trimmed = Object.fromEntries(Object.entries(visits).sort((a, b) => b[1].measuredAt - a[1].measuredAt).slice(0, 50));
            localStorage.setItem(VISIT_KEY, JSON.stringify(trimmed));
        } catch (e) {
            console.error('Failed to save city visit', e);
        }
    }

    function hydrateCatalogCardsFromLocalStorage() {
        const cards = document.querySelectorAll('.city-catalog-card');
        if (!cards || cards.length === 0) return;

        const visits = getVerifiedVisits();

        cards.forEach(function (card) {
            const key = card.dataset.cityKey;
            const visit = visits[key];
            if (visit && visit.aqi !== undefined) {
                const statusSlot = card.querySelector('.city-status-slot');
                const aqiSlot = card.querySelector('.city-aqi-badge-slot');
                const escapedColor = safeColor(visit.color);
                const escapedCategory = escapeHtml(visit.category || '');
                const escapedTime = escapeHtml(new Date(visit.measuredAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }));
                const safeAqi = visit.aqi;

                if (statusSlot) {
                    statusSlot.innerHTML = `
                        <span class="text-[11px] px-2 py-0.5 rounded-md font-medium flex items-center gap-1.5 w-fit shadow-sm" style="background-color: ${escapedColor}25; border: 1px solid ${escapedColor}55; color: #ffffff;">
                            <span class="w-1.5 h-1.5 rounded-full" style="background-color: ${escapedColor}"></span>
                            <span>AQI ${safeAqi} • ${escapedCategory} (сохранённый замер ${escapedTime})</span>
                        </span>
                    `;
                }

                if (aqiSlot) {
                    const existingBtn = aqiSlot.querySelector('.card-fav-star');
                    const btnHtml = existingBtn ? existingBtn.outerHTML : '';
                    aqiSlot.innerHTML = `
                        <span class="text-xl font-black tracking-tight" style="color: ${escapedColor}">${safeAqi}</span>
                        ${btnHtml}
                        <i data-lucide="arrow-up-right" class="w-4 h-4 opacity-70 group-hover:opacity-100 group-hover:translate-x-0.5 group-hover:-translate-y-0.5 transition-all text-teal-300"></i>
                    `;
                }
            }
        });

        initCardFavoriteButtons();

        if (window.lucide) {
            window.lucide.createIcons();
        }
    }

    // -------------------------------------------------------------
    // 6. Interactive Air Quality Map (AirTrace v3.1 Feature)
    // -------------------------------------------------------------
    let leafletMapInstance = null;
    let mapMarkerLayer = null;

    function initInteractiveMap() {
        const mapContainer = document.getElementById('airtrace-russia-map');
        const dataScript = document.getElementById('cities-map-data');
        if (!mapContainer || !dataScript) return;

        let cities = [];
        try {
            cities = JSON.parse(dataScript.textContent);
        } catch (e) {
            console.error('Failed to parse cities map data', e);
            return;
        }

        const gridBtn = document.getElementById('catalog-view-grid-btn');
        const mapBtn = document.getElementById('catalog-view-map-btn');
        const gridWrapper = document.getElementById('catalog-grid-wrapper');
        const mapWrapper = document.getElementById('catalog-map-wrapper');
        const resetBoundsBtn = document.getElementById('map-reset-bounds-btn');
        const filterChips = document.querySelectorAll('.map-filter-chip');

        function setViewMode(mode) {
            if (mode === 'map') {
                if (gridWrapper) gridWrapper.classList.add('hidden');
                if (mapWrapper) mapWrapper.classList.remove('hidden');
                if (mapBtn) {
                    mapBtn.classList.add('bg-white/20', 'text-white', 'shadow-sm');
                    mapBtn.classList.remove('text-white/70');
                    mapBtn.setAttribute('aria-selected', 'true');
                }
                if (gridBtn) {
                    gridBtn.classList.remove('bg-white/20', 'text-white', 'shadow-sm');
                    gridBtn.classList.add('text-white/70');
                    gridBtn.setAttribute('aria-selected', 'false');
                }
                try {
                    localStorage.setItem('airtrace_catalog_view', 'map');
                } catch (e) {
                    // Safe degradation if localStorage is full or restricted
                }

                if (!leafletMapInstance) {
                    setupMap();
                } else {
                    setTimeout(() => {
                        leafletMapInstance.invalidateSize();
                    }, 120);
                }
            } else {
                if (mapWrapper) mapWrapper.classList.add('hidden');
                if (gridWrapper) gridWrapper.classList.remove('hidden');
                if (gridBtn) {
                    gridBtn.classList.add('bg-white/20', 'text-white', 'shadow-sm');
                    gridBtn.classList.remove('text-white/70');
                    gridBtn.setAttribute('aria-selected', 'true');
                }
                if (mapBtn) {
                    mapBtn.classList.remove('bg-white/20', 'text-white', 'shadow-sm');
                    mapBtn.classList.add('text-white/70');
                    mapBtn.setAttribute('aria-selected', 'false');
                }
                try {
                    localStorage.setItem('airtrace_catalog_view', 'grid');
                } catch (e) {
                    // Safe degradation
                }
            }
        }

        if (gridBtn && mapBtn) {
            gridBtn.addEventListener('click', () => setViewMode('grid'));
            mapBtn.addEventListener('click', () => setViewMode('map'));
        }

        // Restore saved view preference safely
        try {
            const savedView = localStorage.getItem('airtrace_catalog_view');
            if (savedView === 'map') {
                setViewMode('map');
            }
        } catch (e) {}

        function setupMap() {
            if (typeof L === 'undefined') {
                mapContainer.innerHTML = '<div class="p-8 text-center text-sm text-white/60">Загрузка картографического движка...</div>';
                return;
            }

            mapContainer.innerHTML = '';

            leafletMapInstance = L.map('airtrace-russia-map', {
                center: [61.5, 90.0],
                zoom: 3,
                minZoom: 2,
                maxZoom: 14,
                zoomControl: true,
                attributionControl: true
            });

            L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
                maxZoom: 18,
                attribution: '&copy; OpenStreetMap contributors'
            }).addTo(leafletMapInstance);

            mapMarkerLayer = L.layerGroup().addTo(leafletMapInstance);

            renderMapMarkers('all');

            if (resetBoundsBtn) {
                resetBoundsBtn.addEventListener('click', () => {
                    if (leafletMapInstance) {
                        leafletMapInstance.setView([61.5, 90.0], 3);
                    }
                });
            }

            filterChips.forEach(chip => {
                chip.addEventListener('click', function () {
                    filterChips.forEach(c => {
                        c.classList.remove('active', 'bg-teal-500/30', 'text-teal-200', 'border-teal-400/40');
                        c.classList.add('bg-white/10', 'text-white/80', 'border-white/10');
                    });
                    this.classList.add('active', 'bg-teal-500/30', 'text-teal-200', 'border-teal-400/40');
                    this.classList.remove('bg-white/10', 'text-white/80', 'border-white/10');
                    const filter = this.getAttribute('data-filter') || 'all';
                    renderMapMarkers(filter);
                });
            });
        }

        function renderMapMarkers(filter) {
            if (!mapMarkerLayer || !leafletMapInstance) return;
            mapMarkerLayer.clearLayers();

            const favs = getFavorites();
            const visits = getVerifiedVisits();

            cities.forEach(city => {
                const isFav = favs.some(f => f.key === city.key);
                const visit = visits[city.key];

                if (filter === 'major' && !city.is_major) return;
                if (filter === 'favorites' && !isFav) return;
                if (filter === 'attention') {
                    const hasHighAqi = visit && visit.aqi > 50;
                    if (!hasHighAqi) return;
                }

                let color = '#38bdf8';
                let displayAqi = '•';
                let hasRealReading = false;
                let category = 'Требует замера';

                if (visit && visit.aqi !== undefined) {
                    hasRealReading = true;
                    const rawColor = visit.color || (visit.aqi <= 50 ? '#10b981' : visit.aqi <= 100 ? '#f59e0b' : visit.aqi <= 150 ? '#f97316' : '#ef4444');
                    color = safeColor(rawColor);
                    displayAqi = String(visit.aqi);
                    category = visit.category || 'Замер выполнен';
                }

                const markerColor = safeColor(color);
                const markerSize = hasRealReading ? 32 : (city.is_major ? 26 : 20);
                const pulseRing = city.is_major ? `<div class="pulse-ring" style="border: 2px solid ${markerColor};"></div>` : '';

                const iconHtml = `
                    <div class="map-marker-pin relative flex items-center justify-center cursor-pointer select-none" style="width: ${markerSize}px; height: ${markerSize}px;">
                        ${pulseRing}
                        <div class="w-full h-full rounded-full flex items-center justify-center font-black shadow-lg text-white text-[11px] border border-white/30" style="background-color: ${markerColor};">
                            ${displayAqi}
                        </div>
                    </div>
                `;

                const customIcon = L.divIcon({
                    html: iconHtml,
                    className: 'custom-city-marker',
                    iconSize: [markerSize, markerSize],
                    iconAnchor: [markerSize / 2, markerSize / 2],
                    popupAnchor: [0, -markerSize / 2]
                });

                const escapedName = escapeHtml(city.name);
                const escapedRegion = escapeHtml(city.region || '');
                const escapedKey = encodeURIComponent(city.key);
                const escapedCategory = escapeHtml(category);

                const statusBadge = hasRealReading
                    ? `<span class="text-xs px-2 py-0.5 rounded-full font-bold" style="background-color: ${markerColor}25; color: ${markerColor}; border: 1px solid ${markerColor}55;">AQI ${displayAqi} • ${escapedCategory} (сохранённый замер ${escapeHtml(new Date(visit.measuredAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }))})</span>`
                    : `<span class="text-[11px] px-2 py-0.5 rounded-full bg-white/10 text-white/60 border border-white/10">Требует замера</span>`;

                const popupContent = `
                    <div class="p-4 space-y-2.5 min-w-[220px]">
                        <div class="flex items-start justify-between gap-2">
                            <div>
                                <div class="font-bold text-base text-white flex items-center gap-1.5">
                                    <span>${escapedName}</span>
                                    ${city.is_major ? '<span class="text-[9px] bg-teal-500/20 text-teal-300 px-1 py-0.2 rounded font-semibold">Крупный</span>' : ''}
                                </div>
                                <div class="text-xs text-white/60">${escapedRegion}</div>
                            </div>
                        </div>

                        <div class="pt-1">
                            ${statusBadge}
                        </div>

                        <div class="pt-2 border-t border-white/10 flex items-center justify-between gap-2">
                            <a href="/city/${escapedKey}" class="text-xs font-semibold text-teal-300 hover:text-teal-200 hover:underline flex items-center gap-1">
                                <span>Открыть прогноз</span>
                                <span>→</span>
                            </a>
                            <button type="button" class="map-popup-fav-btn p-1 rounded hover:bg-white/10 text-xs text-white/50 hover:text-amber-300" data-key="${escapedKey}" data-name="${escapedName}" title="В избранное">
                                <i data-lucide="star" class="w-3.5 h-3.5 ${isFav ? 'fill-amber-300 text-amber-300' : ''}"></i>
                            </button>
                        </div>
                    </div>
                `;

                const marker = L.marker([city.lat, city.lon], { icon: customIcon });
                marker.bindPopup(popupContent);
                marker.on('popupopen', () => {
                    if (window.lucide) window.lucide.createIcons();
                    const popupEl = marker.getPopup().getElement();
                    if (popupEl) {
                        const btn = popupEl.querySelector('.map-popup-fav-btn');
                        if (btn) {
                            btn.onclick = function (e) {
                                e.stopPropagation();
                                const currentFavs = getFavorites();
                                const exists = currentFavs.some(f => f.key === city.key);
                                let updated;
                                if (exists) {
                                    updated = currentFavs.filter(f => f.key !== city.key);
                                } else {
                                    updated = [...currentFavs, { key: city.key, name: city.name }];
                                }
                                saveFavorites(updated);
                                renderFavoritesBar();
                                syncAllCardStars();
                                renderMapMarkers(filter);
                            };
                        }
                    }
                });

                mapMarkerLayer.addLayer(marker);
            });
        }
    }

    // -------------------------------------------------------------
    // 7. Multi-City Comparison & Multiline Chart (AirTrace v3.2 Feature)
    // -------------------------------------------------------------
    function renderCompareChart() {
        const chartContainer = document.getElementById('compare-multiline-chart');
        const forecastScript = document.getElementById('compare-forecast-data');
        if (!chartContainer || !forecastScript) return;
        let seriesData = [];
        try {
            const rawText = forecastScript.textContent ? forecastScript.textContent.trim() : '';
            if (rawText) {
                seriesData = JSON.parse(rawText);
            }
        } catch (e) {
            console.error('Failed to parse compare forecast data', e);
            seriesData = [];
        }

        if (!seriesData || seriesData.length === 0) {
            chartContainer.innerHTML = '<div class="p-6 text-center text-xs opacity-60">Данные прогноза формируются</div>';
            return;
        }

        const maxLenSeries = seriesData.reduce((prev, curr) => {
            const prevLen = (prev && prev.points) ? prev.points.length : 0;
            const currLen = (curr && curr.points) ? curr.points.length : 0;
            return currLen > prevLen ? curr : prev;
        }, seriesData[0]);

        if (!maxLenSeries || !maxLenSeries.points || maxLenSeries.points.length === 0) {
            chartContainer.innerHTML = '<div class="p-6 text-center text-xs opacity-60">Данные прогноза формируются</div>';
            return;
        }

        const width = 900;
        const height = 280;
        const padLeft = 45;
        const padRight = 20;
        const padTop = 30;
        const padBottom = 40;

        let maxAqi = 100;
        seriesData.forEach(s => {
            if (s.points) {
                s.points.forEach(p => {
                    if (p.aqi > maxAqi) maxAqi = p.aqi;
                });
            }
        });
        maxAqi = Math.ceil((maxAqi + 15) / 50) * 50;

        const timestampLabels = new Map();
        seriesData.forEach(s => (s.points || []).forEach(p => {
            const time = Date.parse(p.timestamp);
            if (Number.isFinite(time)) timestampLabels.set(time, p.time || '');
        }));
        const timestamps = [...timestampLabels.keys()].sort((a, b) => a - b);
        if (!timestamps.length) {
            chartContainer.textContent = 'Проверенный прогноз недоступен';
            return;
        }
        const firstTimestamp = timestamps[0];
        const lastTimestamp = timestamps[timestamps.length - 1];
        const getX = (timestamp) => padLeft + ((timestamp - firstTimestamp) / Math.max(lastTimestamp - firstTimestamp, 1)) * (width - padLeft - padRight);
        const getY = (val) => padTop + (height - padTop - padBottom) * (1 - (val / maxAqi));

        let svgHtml = `
            <svg viewBox="0 0 ${width} ${height}" class="w-full h-auto overflow-visible select-none font-sans">
                <!-- Grid Lines -->
                <line x1="${padLeft}" y1="${getY(50)}" x2="${width - padRight}" y2="${getY(50)}" stroke="rgba(16, 185, 129, 0.25)" stroke-dasharray="4 4" />
                <text x="${padLeft - 6}" y="${getY(50) + 4}" font-size="10" fill="#10b981" opacity="0.8" text-anchor="end">50</text>

                <line x1="${padLeft}" y1="${getY(100)}" x2="${width - padRight}" y2="${getY(100)}" stroke="rgba(245, 158, 11, 0.25)" stroke-dasharray="4 4" />
                <text x="${padLeft - 6}" y="${getY(100) + 4}" font-size="10" fill="#f59e0b" opacity="0.8" text-anchor="end">100</text>
        `;

        if (maxAqi >= 150) {
            svgHtml += `
                <line x1="${padLeft}" y1="${getY(150)}" x2="${width - padRight}" y2="${getY(150)}" stroke="rgba(239, 68, 68, 0.25)" stroke-dasharray="4 4" />
                <text x="${padLeft - 6}" y="${getY(150) + 4}" font-size="10" fill="#ef4444" opacity="0.8" text-anchor="end">150</text>
            `;
        }

        // Draw Series Lines and Dots
        seriesData.forEach(s => {
            if (!s.points || s.points.length === 0) return;
            let pathD = '';
            let priorTimestamp = null;
            s.points.forEach(p => {
                const timestamp = Date.parse(p.timestamp);
                if (!Number.isFinite(timestamp) || !validAqi(p.aqi)) return;
                const x = getX(timestamp);
                const y = getY(p.aqi);
                const connected = priorTimestamp !== null && timestamp - priorTimestamp === 3600000;
                pathD += ` ${connected ? 'L' : 'M'} ${x} ${y}`;
                priorTimestamp = timestamp;
            });

            svgHtml += `
                <path d="${pathD}" fill="none" stroke="${safeColor(s.color)}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" opacity="0.9" />
            `;

            // Draw points
            s.points.forEach((p, i) => {
                if (i % 3 === 0 || i === s.points.length - 1) {
                    const timestamp = Date.parse(p.timestamp);
                    if (!Number.isFinite(timestamp) || !validAqi(p.aqi)) return;
                    const x = getX(timestamp);
                    const y = getY(p.aqi);
                    svgHtml += `
                        <circle cx="${x}" cy="${y}" r="3.5" fill="${safeColor(s.color)}" stroke="#0b1220" stroke-width="1.5" />
                    `;
                }
            });
        });

        // X-axis Time Labels
        timestamps.forEach((timestamp, i) => {
            if (i % 3 === 0 || i === timestamps.length - 1) {
                const x = getX(timestamp);
                const timeLabel = escapeHtml(timestampLabels.get(timestamp));
                svgHtml += `
                    <text x="${x}" y="${height - 12}" font-size="10" fill="rgba(255,255,255,0.5)" text-anchor="middle">${timeLabel}</text>
                `;
            }
        });

        svgHtml += `</svg>`;
        chartContainer.innerHTML = svgHtml;
    }

    function initComparePage() {
        const allCitiesScript = document.getElementById('compare-all-cities-data');
        const searchInput = document.getElementById('compare-search-input');
        const autocompleteBox = document.getElementById('compare-autocomplete-box');
        const hiddenCitiesInput = document.getElementById('compare-cities-hidden');
        const removeButtons = document.querySelectorAll('.remove-compare-city-btn');

        // Handle city removal
        removeButtons.forEach(btn => {
            btn.addEventListener('click', function () {
                const keyToRemove = this.getAttribute('data-key');
                const currentStr = hiddenCitiesInput ? hiddenCitiesInput.value : '';
                const updatedList = currentStr.split(',').map(s => s.trim()).filter(s => s && s !== keyToRemove);
                if (updatedList.length > 0) {
                    window.location.href = '/compare?cities=' + encodeURIComponent(updatedList.join(','));
                }
            });
        });

        // City Search Autocomplete for adding to compare
        if (searchInput && autocompleteBox && allCitiesScript) {
            let allCities = [];
            try {
                allCities = JSON.parse(allCitiesScript.textContent);
            } catch (e) {}

            searchInput.addEventListener('input', function (e) {
                const q = e.target.value.trim().toLowerCase();
                if (!q) {
                    autocompleteBox.classList.add('hidden');
                    autocompleteBox.innerHTML = '';
                    return;
                }

                const currentCities = hiddenCitiesInput ? hiddenCitiesInput.value.split(',').map(s => s.trim().toLowerCase()) : [];
                const matches = allCities.filter(c => {
                    if (currentCities.includes(c.key.toLowerCase())) return false;
                    const name = c.name.toLowerCase();
                    const key = c.key.toLowerCase();
                    return name.includes(q) || key.includes(q);
                }).slice(0, 6);

                if (matches.length === 0) {
                    autocompleteBox.innerHTML = '<div class="p-3 text-xs text-white/60 text-center">Город не найден или уже добавлен</div>';
                    autocompleteBox.classList.remove('hidden');
                    return;
                }

                let html = '<div class="py-1">';
                matches.forEach(c => {
                    const escapedName = escapeHtml(c.name);
                    const escapedRegion = escapeHtml(c.region || '');
                    html += `
                        <button type="button" class="compare-suggest-item w-full text-left px-4 py-2 hover:bg-white/15 focus:bg-white/20 focus:outline-none cursor-pointer flex items-center justify-between transition-colors border-b border-white/5 last:border-0" data-key="${escapeHtml(c.key)}">
                            <div>
                                <span class="text-xs font-semibold text-white block">${escapedName}</span>
                                <span class="text-[10px] text-white/50 block">${escapedRegion}</span>
                            </div>
                            <span class="text-[10px] text-teal-300 font-bold">+ Добавить</span>
                        </button>
                    `;
                });
                html += '</div>';

                autocompleteBox.innerHTML = html;
                autocompleteBox.classList.remove('hidden');

                autocompleteBox.querySelectorAll('.compare-suggest-item').forEach(item => {
                    item.addEventListener('click', function () {
                        const newKey = this.getAttribute('data-key');
                        const nextList = [...currentCities, newKey].slice(0, 4);
                        window.location.href = '/compare?cities=' + encodeURIComponent(nextList.join(','));
                    });
                });
            });

            document.addEventListener('click', function (e) {
                if (!searchInput.contains(e.target) && !autocompleteBox.contains(e.target)) {
                    autocompleteBox.classList.add('hidden');
                }
            });
        }

        renderCompareChart();
    }

    // -------------------------------------------------------------
    // 8. PWA Service Worker & Network Resilience (AirTrace v3.3 Feature)
    // -------------------------------------------------------------
    function showToast(msg, duration = 3000) {
        const toast = document.getElementById('share-toast');
        const textEl = document.getElementById('share-toast-msg');
        if (!toast || !textEl) return;
        textEl.textContent = msg;
        toast.classList.remove('hidden');
        clearTimeout(toast._timer);
        toast._timer = setTimeout(() => {
            toast.classList.add('hidden');
        }, duration);
    }

    function initPWA() {
        if ('serviceWorker' in navigator) {
            window.addEventListener('load', () => {
                navigator.serviceWorker.register('/sw.js').then((reg) => {
                    reg.onupdatefound = () => {
                        const installingWorker = reg.installing;
                        if (installingWorker) {
                            installingWorker.onstatechange = () => {
                                if (installingWorker.state === 'installed' && navigator.serviceWorker.controller) {
                                    showToast('Доступна новая версия AirTrace');
                                }
                            };
                        }
                    };
                }).catch((err) => {
                    console.warn('SW registration skipped', err);
                });
            });
        }

        let deferredInstallPrompt = null;
        const installBtn = document.getElementById('pwa-install-btn');

        window.addEventListener('beforeinstallprompt', (e) => {
            e.preventDefault();
            deferredInstallPrompt = e;
            if (installBtn) {
                installBtn.classList.remove('hidden');
            }
        });

        if (installBtn) {
            installBtn.addEventListener('click', async () => {
                if (!deferredInstallPrompt) return;
                const prompt = deferredInstallPrompt;
                deferredInstallPrompt = null;
                installBtn.classList.add('hidden');
                try {
                    await prompt.prompt();
                    const choice = await prompt.userChoice;
                    if (choice.outcome === 'accepted') {
                        showToast('Приложение AirTrace установлено!');
                    }
                } catch (error) {
                    console.warn('PWA install prompt unavailable', error);
                }
            });
        }

        window.addEventListener('appinstalled', () => {
            deferredInstallPrompt = null;
            if (installBtn) installBtn.classList.add('hidden');
            showToast('AirTrace готов к работе на вашем устройстве!');
        });

        const offlineToast = document.getElementById('offline-toast');
        function updateOnlineStatus() {
            if (!offlineToast) return;
            if (!navigator.onLine) {
                offlineToast.classList.remove('hidden');
            } else {
                offlineToast.classList.add('hidden');
            }
        }
        window.addEventListener('offline', updateOnlineStatus);
        window.addEventListener('online', () => {
            updateOnlineStatus();
            showToast('Связь восстановлена');
        });
        updateOnlineStatus();
    }

    // -------------------------------------------------------------
    // 9. Web Share API & Story Card Generator (AirTrace v3.3 Feature)
    // -------------------------------------------------------------
    function roundRect(ctx, x, y, width, height, radius) {
        ctx.beginPath();
        ctx.moveTo(x + radius, y);
        ctx.lineTo(x + width - radius, y);
        ctx.quadraticCurveTo(x + width, y, x + width, y + radius);
        ctx.lineTo(x + width, y + height - radius);
        ctx.quadraticCurveTo(x + width, y + height, x + width - radius, y + height);
        ctx.lineTo(x + radius, y + height);
        ctx.quadraticCurveTo(x, y + height, x, y + height - radius);
        ctx.lineTo(x, y + radius);
        ctx.quadraticCurveTo(x, y, x + radius, y);
        ctx.closePath();
    }

    function generateAndDownloadSocialCard(data) {
        const canvas = document.createElement('canvas');
        canvas.width = 1080;
        canvas.height = 1080;
        const ctx = canvas.getContext('2d');
        if (!ctx) return;

        // Background Gradient
        const bgGrad = ctx.createRadialGradient(200, 200, 50, 540, 540, 750);
        bgGrad.addColorStop(0, '#0f766e');
        bgGrad.addColorStop(0.5, '#0f172a');
        bgGrad.addColorStop(1, '#090d16');
        ctx.fillStyle = bgGrad;
        ctx.fillRect(0, 0, 1080, 1080);

        // Glassmorphism Main Card
        ctx.fillStyle = 'rgba(255, 255, 255, 0.08)';
        ctx.strokeStyle = 'rgba(255, 255, 255, 0.2)';
        ctx.lineWidth = 3;
        roundRect(ctx, 90, 90, 900, 900, 48);
        ctx.fill();
        ctx.stroke();

        // Logo & Brand Header
        ctx.fillStyle = '#2dd4bf';
        ctx.font = 'bold 36px "IBM Plex Sans", -apple-system, sans-serif';
        ctx.fillText('AirTrace RU v3.3', 150, 180);

        ctx.fillStyle = 'rgba(255, 255, 255, 0.6)';
        ctx.font = '24px "IBM Plex Sans", -apple-system, sans-serif';
        const dateStr = new Date().toLocaleDateString('ru-RU', { day: 'numeric', month: 'long', year: 'numeric' });
        ctx.fillText(dateStr, 150, 220);

        // City Name
        ctx.fillStyle = '#ffffff';
        ctx.font = 'bold 64px "IBM Plex Sans", -apple-system, sans-serif';
        ctx.fillText(data.cityName, 150, 340);

        // Large AQI Number
        ctx.fillStyle = data.color || '#10b981';
        ctx.font = 'bold 170px "IBM Plex Sans", -apple-system, sans-serif';
        ctx.fillText(data.aqi, 150, 520);

        // AQI Category
        ctx.font = 'bold 40px "IBM Plex Sans", -apple-system, sans-serif';
        ctx.fillText(data.category, 150, 600);

        // Details
        let yPos = 690;
        if (data.pm25) {
            ctx.fillStyle = 'rgba(255, 255, 255, 0.8)';
            ctx.font = '28px "IBM Plex Sans", -apple-system, sans-serif';
            ctx.fillText(`Концентрация PM2.5: ${data.pm25} мкг/м³`, 150, yPos);
            yPos += 45;
        }

        if (data.nmu && data.nmu !== 'none') {
            const isConfirmedNmu = data.nmu === 'high' || data.nmu === 'alert' || data.nmu === 'active';
            ctx.fillStyle = isConfirmedNmu ? '#ef4444' : '#f59e0b';
            ctx.font = 'bold 26px "IBM Plex Sans", -apple-system, sans-serif';
            const nmuText = isConfirmedNmu
                ? '⚠️ Действует режим НМУ («Чёрное небо»)'
                : `ℹ️ Риск НМУ: ${data.nmu}`;
            ctx.fillText(nmuText, 150, yPos);
            yPos += 45;
        }

        // Footer note
        ctx.fillStyle = 'rgba(255, 255, 255, 0.4)';
        ctx.font = '22px "IBM Plex Sans", -apple-system, sans-serif';
        ctx.fillText('airtrace.ru • Мониторинг атмосферного воздуха России', 150, 910);

        // Download PNG
        const dataUrl = canvas.toDataURL('image/png');
        const link = document.createElement('a');
        link.download = `airtrace_${encodeURIComponent(data.cityName)}_${data.aqi}.png`;
        link.href = dataUrl;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        showToast('Карточка для соцсетей сохранена!');
    }

    function initShareFeatures() {
        const shareBtn = document.getElementById('city-share-btn');
        const downloadCardBtn = document.getElementById('city-download-card-btn');

        if (shareBtn) {
            shareBtn.addEventListener('click', async function () {
                const cityName = this.getAttribute('data-city-name') || 'Город';
                const aqi = this.getAttribute('data-aqi') || '0';
                const category = this.getAttribute('data-category') || '';
                const shareText = `💨 Воздух в г. ${cityName}: AQI ${aqi} • ${category}. Подробный прогноз на AirTrace:`;
                const shareUrl = window.location.href;

                if (navigator.share) {
                    try {
                        await navigator.share({
                            title: `AirTrace — Качество воздуха в г. ${cityName}`,
                            text: shareText,
                            url: shareUrl
                        });
                        return;
                    } catch (err) {
                        if (err.name !== 'AbortError') {
                            console.warn('Share API failed, fallback to clipboard', err);
                        } else {
                            return;
                        }
                    }
                }

                try {
                    await navigator.clipboard.writeText(shareText + ' ' + shareUrl);
                    showToast('Ссылка и замер скопированы в буфер обмена!');
                } catch {
                    showToast('Скопируйте адрес из адресной строки');
                }
            });
        }

        if (downloadCardBtn) {
            downloadCardBtn.addEventListener('click', function () {
                const cityName = this.getAttribute('data-city-name') || 'Город';
                const aqi = this.getAttribute('data-aqi') || '0';
                const category = this.getAttribute('data-category') || 'Хорошо';
                const color = this.getAttribute('data-color') || '#10b981';
                const pm25 = this.getAttribute('data-pm25');
                const nmu = this.getAttribute('data-nmu');

                generateAndDownloadSocialCard({
                    cityName,
                    aqi,
                    category,
                    color,
                    pm25,
                    nmu
                });
            });
        }
    }

    // Unified initialization on DOM ready
    function init() {
        initCitySearch();
        renderFavoritesBar();
        initFavoriteButton();
        renderForecastChart();
        renderTrendsChart();
        saveCurrentCityVisit();
        hydrateCatalogCardsFromLocalStorage();
        initCardFavoriteButtons();
        initInteractiveMap();
        initComparePage();
        initPWA();
        initShareFeatures();
        initAiAdvisor();
    }

    // -------------------------------------------------------------
    // 12. AirTrace AI Advisor (v3.6 Feature)
    // -------------------------------------------------------------
    function initAiAdvisor() {
        const container = document.getElementById('ai-advisor-container');
        if (!container) return;

        const cityKey = container.getAttribute('data-city-key') || 'moscow';
        const form = document.getElementById('ai-consult-form');
        const input = document.getElementById('ai-user-query');
        const submitBtn = document.getElementById('ai-submit-btn');
        const responseBox = document.getElementById('ai-response-box');
        const responseText = document.getElementById('ai-response-text');
        const responseModel = document.getElementById('ai-response-model');
        const responseMeta = document.getElementById('ai-response-meta');
        const loadingBox = document.getElementById('ai-loading-box');
        const quotaBadge = document.getElementById('ai-quota-badge');
        const presetBtns = container.querySelectorAll('.ai-preset-btn');

        let pendingConsult = false;

        function updateQuotaDisplay(remaining) {
            if (!quotaBadge) return;
            quotaBadge.textContent = Number.isInteger(remaining) && remaining >= 0 ?
                `Осталось в сервисе: ${remaining}` : 'Проверяется сервером';
        }

        function renderMarkdown(rawText) {
            if (!rawText) return '';
            const escaped = escapeHtml(rawText);
            const lines = escaped.split('\n');
            let result = '';
            let inList = false;

            for (let line of lines) {
                line = line.trim();
                if (!line) {
                    if (inList) {
                        result += '</ul>';
                        inList = false;
                    }
                    continue;
                }

                line = line.replace(/\*\*(.*?)\*\*/g, '<strong class="font-bold text-white">$1</strong>');

                if (line.startsWith('### ')) {
                    if (inList) { result += '</ul>'; inList = false; }
                    result += '<h4 class="font-bold text-emerald-300 text-sm mt-3 mb-1.5 flex items-center gap-1.5">' + line.slice(4) + '</h4>';
                } else if (line.startsWith('## ')) {
                    if (inList) { result += '</ul>'; inList = false; }
                    result += '<h3 class="font-bold text-white text-base mt-3 mb-1.5">' + line.slice(3) + '</h3>';
                } else if (line.startsWith('* ') || line.startsWith('- ')) {
                    if (!inList) {
                        result += '<ul class="space-y-1 my-1.5">';
                        inList = true;
                    }
                    result += '<li class="flex items-start gap-1.5"><span class="text-emerald-400">•</span><span>' + line.slice(2) + '</span></li>';
                } else {
                    if (inList) {
                        result += '</ul>';
                        inList = false;
                    }
                    result += '<p class="leading-relaxed">' + line + '</p>';
                }
            }
            if (inList) result += '</ul>';
            return result;
        }

        async function triggerAiConsult(questionText) {
            if (pendingConsult) return;
            // Do not attribute an error or the next request to a previous model.
            if (responseModel) responseModel.textContent = 'Результат консультации';
            if (responseMeta) responseMeta.textContent = '';
            if (questionText && questionText.length > 1000) {
                if (responseBox && responseText) {
                    responseText.textContent = 'Вопрос должен содержать не более 1000 символов.';
                    responseBox.classList.remove('hidden');
                }
                return;
            }
            pendingConsult = true;
            presetBtns.forEach(btn => { btn.disabled = true; });
            if (loadingBox) loadingBox.classList.remove('hidden');
            if (responseBox) responseBox.classList.add('hidden');
            if (submitBtn) submitBtn.disabled = true;

            try {
                const res = await fetch('/v3/ai/consult', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        city_key: cityKey,
                        question: questionText || null,
                        force_refresh: false
                    })
                });

                if (!res.ok) {
                    if (res.status === 429) updateQuotaDisplay(0);
                    const message = res.status === 429 ? 'Лимит сервиса исчерпан. Попробуйте позже.' :
                        res.status === 503 ? 'Проверенные данные или сервис сейчас недоступны.' :
                        'Не удалось получить консультацию. Проверьте вопрос и повторите позже.';
                    if (responseBox && responseText) {
                        responseText.textContent = message;
                        responseBox.classList.remove('hidden');
                    }
                    return;
                }

                const data = await res.json();
                updateQuotaDisplay(data.remaining_daily);

                if (responseBox && responseText) {
                    if (data.city_key !== cityKey) throw new Error('City mismatch');
                    responseText.innerHTML = renderMarkdown(data.verdict || '');
                    if (responseModel) responseModel.textContent = data.model ? `Модель / правила: ${data.model}` : 'Результат консультации';
                    if (responseMeta) {
                        const cacheTag = data.cached ? ' [кэш]' : '';
                        responseMeta.textContent = (data.generated_at || '') + cacheTag;
                    }
                    responseBox.classList.remove('hidden');
                }
            } catch (err) {
                console.error('AI consultation error', err);
                if (responseBox && responseText) {
                    responseText.innerHTML = '<div class="text-rose-300">Не удалось получить ответ от нейросети. Попробуйте снова чуть позже.</div>';
                    responseBox.classList.remove('hidden');
                }
            } finally {
                pendingConsult = false;
                presetBtns.forEach(btn => { btn.disabled = false; });
                if (loadingBox) loadingBox.classList.add('hidden');
                if (submitBtn) submitBtn.disabled = false;
                if (window.lucide && typeof window.lucide.createIcons === 'function') {
                    window.lucide.createIcons();
                }
            }
        }

        presetBtns.forEach(btn => {
            btn.addEventListener('click', () => {
                const q = btn.getAttribute('data-question') || '';
                if (input) input.value = q;
                triggerAiConsult(q);
            });
        });

        if (form) {
            form.addEventListener('submit', (e) => {
                e.preventDefault();
                const q = input ? input.value.trim() : '';
                triggerAiConsult(q);
            });
        }

        updateQuotaDisplay(null);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }

    // Re-render charts on window resize without re-registering event listeners
    let resizeTimer = null;
    window.addEventListener('resize', function () {
        clearTimeout(resizeTimer);
        resizeTimer = setTimeout(() => {
            renderForecastChart();
            renderTrendsChart();
            renderCompareChart();
        }, 200);
    });
})();
