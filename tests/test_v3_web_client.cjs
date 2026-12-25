const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const root = path.join(__dirname, '..');

function loadWorker({ fetchImpl = async () => { throw new Error('offline'); } } = {}) {
    const handlers = {}, deleted = [], accessed = [], preloaded = [];
    const cache = { match: async request => { accessed.push(request.url); return undefined; }, addAll: async assets => preloaded.push(...assets) };
    vm.runInNewContext(fs.readFileSync(path.join(root, 'web/static/sw.js'), 'utf8'), {
        URL, Response, fetch: fetchImpl,
        self: { location: { origin: 'https://airtrace.test' }, addEventListener: (name, fn) => { handlers[name] = fn; },
            skipWaiting: async () => {}, clients: { claim: async () => {} } },
        caches: { open: async () => cache, keys: async () => ['other-app-cache', 'airtrace-v3.3-cache-v1', 'airtrace-static-v3.6.1', 'airtrace-static-v3.6.2', 'airtrace-static-v3.6.3', 'airtrace-static-v3.6.4'], delete: async key => deleted.push(key) },
    });
    function event(url, options = {}) {
        let response;
        handlers.fetch({ request: { url, mode: 'navigate', method: 'GET', ...options }, respondWith: value => { response = value; } });
        return response;
    }
    return { handlers, deleted, accessed, preloaded, event };
}

test('SW never stores or replays private HTML and does not fall back to another page', async () => {
    const sw = loadWorker();
    for (const route of ['/city/moscow', '/running/spb', '/alerts/settings', '/custom?lat=42&lon=42']) {
        const response = await sw.event('https://airtrace.test' + route);
        assert.equal(response.status, 503);
        assert.match(await response.text(), /Свежие данные недоступны/);
        assert.equal(response.headers.get('Cache-Control'), 'no-store');
    }
    assert.deepEqual(sw.accessed, []);
    assert.equal(sw.event('https://airtrace.test/v3/ai/consult'), undefined);
    assert.equal(sw.event('https://airtrace.test/api/alerts/digest-preview'), undefined);
    assert.equal(sw.event('https://airtrace.test/alerts/settings', { method: 'POST' }), undefined);
    assert.equal(sw.event('https://other.invalid/static/style.css', { mode: 'cors' }), undefined);
    assert.equal(sw.event('https://airtrace.test/static/private', { mode: 'cors' }), undefined);
});

test('SW migrates only its own caches and precaches static assets, not dynamic pages', async () => {
    const sw = loadWorker();
    let completion;
    sw.handlers.install({ waitUntil: p => { completion = p; } });
    await completion;
    assert.ok(sw.preloaded.every(asset => asset.startsWith('/static/')));
    assert.ok(sw.preloaded.includes('/static/js/airtrace_v3.js?v=3.6.4'));
    sw.handlers.activate({ waitUntil: p => { completion = p; } });
    await completion;
    assert.deepEqual(sw.deleted, ['airtrace-v3.3-cache-v1', 'airtrace-static-v3.6.1', 'airtrace-static-v3.6.2', 'airtrace-static-v3.6.3']);
});

function element(attrs = {}) {
    const events = {};
    return {
        attrs, events, disabled: false, value: '', dataset: {}, textContent: '', innerHTML: '', className: '',
        classList: { add() {}, remove() {}, contains() { return false; } },
        addEventListener(name, fn) { events[name] = fn; },
        getAttribute(name) { return attrs[name] ?? null; },
        querySelectorAll() { return []; },
        querySelector() { return null; },
    };
}

function loadClient({ elements = {}, cards = [], values = {}, globals = {}, fetchImpl = async () => { throw new Error('Unexpected request'); } } = {}) {
    const storage = new Map(Object.entries(values));
    const document = { readyState: 'complete', getElementById: id => elements[id] || null, querySelectorAll: selector => selector === '.city-catalog-card' ? cards : [], addEventListener() {} };
    const window = { addEventListener() {} };
    vm.runInNewContext(fs.readFileSync(path.join(root, 'web/static/js/airtrace_v3.js'), 'utf8'), {
        document, window, navigator: { onLine: true }, console, setTimeout, clearTimeout, fetch: fetchImpl,
        localStorage: { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value) },
        ...globals,
    });
    return storage;
}

test('city cache does not hydrate stale, legacy, malformed, or injected measurements; measurement timestamp remains source timestamp', () => {
    const now = Date.now();
    const fresh = new Date(now - 10 * 60000).toISOString();
    const meta = element();
    meta.dataset = { cityKey: 'moscow', aqi: '42', category: 'Good', color: '#123456', measuredAt: fresh };
    const stale = element(); stale.dataset.cityKey = 'spb';
    const staleStatus = element(); staleStatus.innerHTML = 'original';
    stale.querySelector = () => staleStatus;
    const injected = element(); injected.dataset.cityKey = 'kazan';
    const injectedStatus = element(); injectedStatus.innerHTML = 'untouched';
    injected.querySelector = () => injectedStatus;
    const values = { airtrace_city_visits: JSON.stringify({
        spb: { aqi: 0, timestamp: now }, // Old caches lack actual measurement time.
        kazan: { aqi: '<img onerror=alert(1)>', measuredAt: now, color: '#abc' },
        sochi: { aqi: 0, measuredAt: now - 60 * 60000 },
    }) };
    const storage = loadClient({ elements: { 'city-meta': meta }, cards: [stale, injected], values });
    const saved = JSON.parse(storage.get('airtrace_city_visits'));
    assert.deepEqual(Object.keys(saved), ['moscow']);
    assert.equal(saved.moscow.measuredAt, Date.parse(fresh));
    assert.equal(staleStatus.innerHTML, 'original');
    assert.equal(injectedStatus.innerHTML, 'untouched');
});

test('AI consultation is single-flight, uses server quota and escapes model content', async () => {
    const elements = {};
    const ids = ['ai-advisor-container', 'ai-consult-form', 'ai-user-query', 'ai-submit-btn', 'ai-response-box', 'ai-response-text', 'ai-response-model', 'ai-response-meta', 'ai-loading-box', 'ai-quota-badge'];
    ids.forEach(id => { elements[id] = element(); });
    elements['ai-advisor-container'].attrs['data-city-key'] = 'moscow';
    const button = element({ 'data-question': 'Question' });
    elements['ai-advisor-container'].querySelectorAll = () => [button];
    let resolve, payload;
    let requestCount = 0;
    loadClient({ elements, fetchImpl: (url, init) => {
        requestCount++;
        assert.equal(url, '/v3/ai/consult');
        payload = JSON.parse(init.body);
        return new Promise(r => { resolve = r; });
    } });
    button.events.click(); button.events.click();
    elements['ai-consult-form'].events.submit({ preventDefault() {} });
    assert.equal(requestCount, 1);
    assert.equal(payload.force_refresh, false);
    assert.equal(button.disabled, true);
    resolve({ ok: true, json: async () => ({ city_key: 'moscow', verdict: '<img src=x onerror=alert(1)>', model: 'test', remaining_daily: 3 }) });
    await new Promise(r => setImmediate(r));
    assert.equal(button.disabled, false);
    assert.match(elements['ai-response-text'].innerHTML, /&lt;img/);
    assert.doesNotMatch(elements['ai-response-text'].innerHTML, /<img/);
    assert.equal(elements['ai-quota-badge'].textContent, 'Осталось в сервисе: 3');
    assert.equal(elements['ai-response-model'].textContent, 'Модель / правила: test');
    button.events.click();
    assert.equal(elements['ai-response-model'].textContent, 'Результат консультации');
    assert.equal(elements['ai-response-meta'].textContent, '');
    resolve({ok: false, status: 503});
    await new Promise(r => setImmediate(r));
    assert.equal(elements['ai-response-model'].textContent, 'Результат консультации');
    assert.match(elements['ai-response-text'].textContent, /недоступны/);
});


test('map renders a previously measured city and the rest of the catalog without helper shadowing', () => {
    const data = element();
    data.textContent = JSON.stringify([
        { key: 'moscow', name: 'Москва', lat: 55, lon: 37, is_major: true },
        { key: 'spb', name: 'Санкт-Петербург', lat: 59, lon: 30, is_major: true },
    ]);
    const markers = [];
    const layer = { addTo() { return this; }, clearLayers() { markers.length = 0; }, addLayer(marker) { markers.push(marker); } };
    const L = {
        map() { return {}; },
        tileLayer() { return { addTo() {} }; },
        layerGroup() { return layer; },
        divIcon(options) { return options; },
        marker(coords, options) { return { coords, options, bindPopup(html) { this.popup = html; }, on() {} }; },
    };
    loadClient({
        elements: { 'airtrace-russia-map': element(), 'cities-map-data': data },
        values: {
            airtrace_catalog_view: 'map',
            airtrace_city_visits: JSON.stringify({moscow: {aqi: 42, category: 'Good', color: '#123456', measuredAt: Date.now()}}),
        },
        globals: { L },
    });
    assert.equal(markers.length, 2);
    assert.match(markers[0].options.icon.html, /42/);
    assert.match(markers[0].popup, /сохранённый замер/);
    assert.match(markers[1].popup, /Требует замера/);
});


test('forecast graph uses real hour positions and does not connect missing hours', () => {
    const chart = element(); chart.clientWidth = 700;
    const base = Date.parse('2026-01-01T10:00:00Z');
    const dataset = [0, 1, 4].map((h, i) => ({timestamp: new Date(base + h * 3600000).toISOString(), aqi: [10, 0, 20][i], time: String(h)}));
    loadClient({
        elements: {'forecast-chart-container': chart, 'forecast-svg': element(), 'chart-tooltip': element(), 'hover-line': element()},
        globals: {window: {addEventListener() {}, FORECAST_DATA: dataset}},
    });
    // The full x span is 640px. +1 hour is 1/4 of +4 hours, not the midpoint.
    assert.match(chart.innerHTML, /<circle cx="40"/);
    assert.match(chart.innerHTML, /<circle cx="200"/);
    assert.match(chart.innerHTML, /<circle cx="680"/);
    assert.match(chart.innerHTML, /<path d="M 40 [\d.]+ L 200 [\d.]+ M 680 [\d.]+" fill="none"/);
});

test('history graph preserves zero AQI minima and averages', () => {
    const chart = element(); chart.clientWidth = 700;
    loadClient({
        elements: {'trends-chart-container': chart},
        globals: {window: {addEventListener() {}, TRENDS_DATA: [{aqi_min: 0, aqi_avg: 0, aqi_max: 20, aqi: 10, label: 'Day 1'}, {aqi_min: 10, aqi_avg: 15, aqi_max: 20, aqi: 15, label: 'Day 2'}]}},
    });
    assert.match(chart.innerHTML, /<line x1="40" y1="165" x2="40" y2="137"/);
    assert.match(chart.innerHTML, /<circle cx="40" cy="165"/);
});

test('dismissed PWA prompt disables dead install button until a new event arrives', async () => {
    const install = element(), classes = new Set(['hidden']), events = {};
    install.classList = {add: x => classes.add(x), remove: x => classes.delete(x)};
    let promptCount = 0;
    loadClient({elements: {'pwa-install-btn': install}, globals: {window: {addEventListener(name, fn) {events[name] = fn;}}}});
    const prompt = {preventDefault() {}, async prompt() {promptCount++;}, userChoice: Promise.resolve({outcome: 'dismissed'})};
    events.beforeinstallprompt(prompt);
    assert.equal(classes.has('hidden'), false);
    await install.events.click();
    assert.equal(classes.has('hidden'), true);
    await install.events.click();
    assert.equal(promptCount, 1);
    events.beforeinstallprompt(prompt);
    assert.equal(classes.has('hidden'), false);
});
