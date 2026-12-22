'use strict';

const byId = (id) => document.getElementById(id);
const verdictLabels = {
    REAL: 'Supported',
    FALSE: 'Contradicted',
    MISLEADING: 'Mixed or misleading',
    UNVERIFIED: 'Not enough reporting'
};
const dayFormat = new Intl.DateTimeFormat(undefined, { weekday: 'long', month: 'short', day: 'numeric', year: 'numeric' });
const timeFormat = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' });

let token = sessionStorage.getItem('verifynews-token');
let historyPage = 1;
let historyRequest = 0;
let historyItems = [];

function element(tag, text, className) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
}

function message(id, text = '') {
    const node = byId(id);
    if (!node) return;
    node.textContent = text;
    node.hidden = !text;
}

function iconSvg(symbolId, className = 'icon badge-icon') {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', className);
    svg.setAttribute('aria-hidden', 'true');
    const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', '#' + symbolId);
    svg.appendChild(use);
    return svg;
}

const badgeIconMap = {
    REAL: 'icon-check',
    MISLEADING: 'icon-alert',
    FALSE: 'icon-x',
    UNVERIFIED: 'icon-help',
};

function badge(kind, label) {
    const node = element('span', '', 'badge has-icon');
    node.dataset.kind = kind;
    node.append(iconSvg(badgeIconMap[kind] || 'icon-help'), document.createTextNode(label));
    return node;
}

function askConfirm({ title = 'Confirm deletion', message: promptText, acceptLabel = 'Delete' }) {
    const dialog = byId('confirm-dialog');
    if (!dialog || typeof dialog.showModal !== 'function') {
        return Promise.resolve(window.confirm(promptText));
    }
    byId('confirm-heading').textContent = title;
    byId('confirm-message').textContent = promptText;
    const acceptBtn = byId('confirm-accept');
    const cancelBtn = byId('confirm-cancel');
    const closeBtn = byId('confirm-close');
    acceptBtn.textContent = acceptLabel;

    return new Promise((resolve) => {
        let settled = false;
        const finish = (value) => {
            if (settled) return;
            settled = true;
            acceptBtn.removeEventListener('click', onAccept);
            cancelBtn.removeEventListener('click', onCancel);
            closeBtn.removeEventListener('click', onCancel);
            dialog.removeEventListener('cancel', onCancel);
            if (dialog.open) dialog.close();
            resolve(value);
        };
        const onAccept = () => finish(true);
        const onCancel = () => finish(false);
        acceptBtn.addEventListener('click', onAccept);
        cancelBtn.addEventListener('click', onCancel);
        closeBtn.addEventListener('click', onCancel);
        dialog.addEventListener('cancel', onCancel);
        dialog.showModal();
        cancelBtn.focus();
    });
}

async function api(path, { method = 'GET' } = {}) {
    const headers = { Accept: 'application/json' };
    if (token) headers.Authorization = 'Bearer ' + token;
    const response = await fetch('/api/v1' + path, { method, headers });
    if (response.status === 204) return;
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
        if (response.status === 401) {
            token = null;
            sessionStorage.removeItem('verifynews-token');
            showAuthPrompt();
        }
        const detail = Array.isArray(data.detail) ? data.detail[0]?.msg : data.detail;
        throw new Error(data.message || detail || 'Request failed. Please try again.');
    }
    return data;
}

function showAuthPrompt() {
    byId('history-auth-prompt').hidden = false;
    byId('history-panel').hidden = true;
    byId('clear-history').disabled = true;
}

function formatDayHeading(value) {
    if (!value) return 'Earlier';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return 'Earlier';
    const now = new Date();
    const sameDay = (a, b) => a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
    const yesterday = new Date(now);
    yesterday.setDate(now.getDate() - 1);
    const label = dayFormat.format(date);
    if (sameDay(date, now)) return 'Today — ' + label;
    if (sameDay(date, yesterday)) return 'Yesterday — ' + label;
    return label;
}

function renderHistoryList() {
    const list = byId('history-list');
    const query = (byId('history-search').value || '').trim().toLowerCase();
    const verdictFilter = byId('history-filter').value;
    const filtered = query
        ? historyItems.filter((item) => (item.primary_claim || '').toLowerCase().includes(query))
        : historyItems;

    if (!filtered.length) {
        message('history-status', '');
        const empty = element('div', '', 'empty-state');
        const tile = element('span', '', 'tile-icon slate');
        tile.append(iconSvg(query || verdictFilter ? 'icon-search' : 'icon-all', 'icon'));
        if (query || verdictFilter) {
            empty.append(
                tile,
                element('h3', 'No matching history entries'),
                element('p', 'Try a different search term or reset your active verdict filter.')
            );
            const resetBtn = element('button', 'Reset filters', 'outline compact');
            resetBtn.type = 'button';
            resetBtn.addEventListener('click', () => {
                byId('history-search').value = '';
                byId('history-filter').value = '';
                document.querySelectorAll('.chrome-rail-tab').forEach((t) => t.classList.toggle('is-active', !t.dataset.verdict));
                loadHistory(1);
            });
            empty.append(resetBtn);
        } else {
            empty.append(
                tile,
                element('h3', 'No saved checks yet'),
                element('p', 'Claims you verify while signed in will appear here so you can revisit and share them.')
            );
            const cta = element('a', 'Open workspace', 'primary compact');
            cta.href = '/app';
            empty.append(cta);
        }
        list.replaceChildren(empty);
        return;
    }
    message('history-status', '');

    const groups = new Map();
    for (const item of filtered) {
        const day = formatDayHeading(item.created_at);
        if (!groups.has(day)) groups.set(day, []);
        groups.get(day).push(item);
    }

    const cards = [];
    for (const [day, items] of groups) {
        const card = element('section', '', 'history-day-group');
        card.append(element('h2', day, 'history-day-heading'));
        const ul = element('ul', '', 'chrome-history-rows');
        ul.append(...items.map(renderHistoryItem));
        card.append(ul);
        cards.push(card);
    }
    list.replaceChildren(...cards);
}

function renderHistoryItem(item) {
    const row = element('li', '', 'chrome-history-row');
    const parsed = item.created_at ? new Date(item.created_at) : null;
    const timeText = parsed && !Number.isNaN(parsed.getTime()) ? timeFormat.format(parsed) : '';
    row.append(element('span', timeText, 'chrome-row-time'));

    const dot = element('span', '', 'chrome-row-dot');
    dot.dataset.kind = item.verdict;
    row.append(dot);

    const open = element('button', '', 'quiet chrome-row-link');
    open.append(element('span', item.primary_claim, 'chrome-row-title'));
    open.append(badge(item.verdict, verdictLabels[item.verdict] || item.verdict));
    open.addEventListener('click', () => {
        sessionStorage.setItem('verifynews-open-report', String(item.id));
        window.location.href = '/app';
    });

    const remove = element('button', '✕', 'quiet danger chrome-row-delete');
    remove.title = 'Remove from history';
    remove.setAttribute('aria-label', 'Delete report for ' + item.primary_claim);
    remove.addEventListener('click', () => deleteHistory('/' + item.id, 'Delete this saved report?', remove));

    row.append(open, remove);
    return row;
}

async function loadHistory(page) {
    const request = ++historyRequest;
    const list = byId('history-list');
    const skeletonWrap = element('div', '', 'card report-skeleton');
    skeletonWrap.setAttribute('aria-hidden', 'true');
    for (let i = 0; i < 3; i += 1) {
        skeletonWrap.append(element('div', '', 'skeleton-block'));
        skeletonWrap.lastChild.style.height = i === 0 ? '18px' : '42px';
        skeletonWrap.lastChild.style.width = i === 0 ? '35%' : '100%';
    }
    list.replaceChildren(skeletonWrap);
    byId('pagination').hidden = true;
    byId('clear-history').disabled = true;
    message('history-status', 'Loading history…');
    try {
        const params = { page };
        const verdictFilter = byId('history-filter').value;
        if (verdictFilter) params.verdict = verdictFilter;
        const data = await api('/history?' + new URLSearchParams(params));
        if (request !== historyRequest) return;
        if (page > Math.max(data.total_pages, 1)) {
            await loadHistory(Math.max(data.total_pages, 1));
            return;
        }
        historyPage = page;
        historyItems = data.items || [];
        const total = data.total ?? historyItems.length;
        byId('history-count').textContent = total + ' saved ' + (total === 1 ? 'check' : 'checks');
        renderHistoryList();
        byId('pagination').hidden = data.total_pages <= 1;
        byId('previous-page').disabled = page <= 1;
        byId('next-page').disabled = page >= data.total_pages;
        byId('history-page').textContent = 'Page ' + page + ' of ' + data.total_pages;
        byId('clear-history').disabled = data.total === 0 && !byId('history-filter').value;
    } catch (error) {
        if (request === historyRequest) message('history-status', error.message);
    }
}

async function deleteHistory(path, prompt, button) {
    const isAll = path === '';
    const confirmed = await askConfirm({
        title: isAll ? 'Clear all history?' : 'Delete saved report?',
        message: prompt,
        acceptLabel: isAll ? 'Clear all history' : 'Delete report'
    });
    if (!confirmed) return;
    button.disabled = true;
    try {
        await api('/history' + path, { method: 'DELETE' });
        await loadHistory(path ? historyPage : 1);
    } catch (error) {
        message('history-status', error.message);
        button.disabled = false;
    }
}

function initRailToggle() {
    const toggle = byId('history-rail-toggle');
    const resizer = byId('history-rail-resizer');
    const savedWidth = Number(localStorage.getItem('verify-history-rail-width'));
    if (savedWidth >= 170 && savedWidth <= 380) {
        document.documentElement.style.setProperty('--history-rail-width', savedWidth + 'px');
    }
    const saved = localStorage.getItem('verify-history-rail-collapsed') === '1';
    if (saved) {
        document.body.classList.add('history-rail-collapsed');
        toggle.setAttribute('aria-expanded', 'false');
    }
    toggle.addEventListener('click', () => {
        const collapsed = document.body.classList.toggle('history-rail-collapsed');
        toggle.setAttribute('aria-expanded', String(!collapsed));
        localStorage.setItem('verify-history-rail-collapsed', collapsed ? '1' : '0');
    });
    if (resizer) {
        resizer.addEventListener('pointerdown', (event) => {
            if (window.innerWidth <= 780) return;
            event.preventDefault();
            document.body.classList.add('is-resizing');
            const onMove = (e) => {
                if (e.clientX < 115) {
                    document.body.classList.add('history-rail-collapsed');
                    toggle.setAttribute('aria-expanded', 'false');
                    localStorage.setItem('verify-history-rail-collapsed', '1');
                    return;
                }
                document.body.classList.remove('history-rail-collapsed');
                toggle.setAttribute('aria-expanded', 'true');
                localStorage.setItem('verify-history-rail-collapsed', '0');
                const width = Math.min(380, Math.max(170, Math.round(e.clientX)));
                document.documentElement.style.setProperty('--history-rail-width', width + 'px');
                localStorage.setItem('verify-history-rail-width', String(width));
            };
            const onUp = () => {
                document.body.classList.remove('is-resizing');
                window.removeEventListener('pointermove', onMove);
                window.removeEventListener('pointerup', onUp);
            };
            window.addEventListener('pointermove', onMove);
            window.addEventListener('pointerup', onUp);
        });
    }
}

byId('history-search').addEventListener('input', renderHistoryList);
byId('history-filter').addEventListener('change', () => {
    const val = byId('history-filter').value;
    document.querySelectorAll('.chrome-rail-tab').forEach((t) => t.classList.toggle('is-active', (t.dataset.verdict || '') === val));
    loadHistory(1);
});
const mobileFilterToggle = byId('history-mobile-toggle');
const historyRail = byId('history-rail');
const historyBackdrop = byId('history-backdrop');

function closeMobileRail() {
    if (!historyRail) return;
    historyRail.classList.remove('is-mobile-open');
    historyBackdrop?.classList.remove('is-open');
    mobileFilterToggle?.setAttribute('aria-expanded', 'false');
}

if (mobileFilterToggle && historyRail) {
    mobileFilterToggle.addEventListener('click', () => {
        const isOpen = historyRail.classList.toggle('is-mobile-open');
        historyBackdrop?.classList.toggle('is-open', isOpen);
        mobileFilterToggle.setAttribute('aria-expanded', String(isOpen));
    });
    historyBackdrop?.addEventListener('click', closeMobileRail);
    document.addEventListener('keydown', (event) => {
        if (event.key === 'Escape' && historyRail.classList.contains('is-mobile-open')) {
            closeMobileRail();
            mobileFilterToggle.focus();
        }
    });
}

document.querySelectorAll('.chrome-rail-tab').forEach((tab) => {
    tab.addEventListener('click', () => {
        document.querySelectorAll('.chrome-rail-tab').forEach((t) => t.classList.toggle('is-active', t === tab));
        byId('history-filter').value = tab.dataset.verdict || '';
        closeMobileRail();
        loadHistory(1);
    });
});
byId('previous-page').addEventListener('click', () => loadHistory(historyPage - 1));
byId('next-page').addEventListener('click', () => loadHistory(historyPage + 1));
byId('clear-history').addEventListener('click', () => deleteHistory('', 'This permanently deletes every saved verification report in your account. This action cannot be undone.', byId('clear-history')));

initRailToggle();

if (!token) {
    showAuthPrompt();
} else {
    byId('history-auth-prompt').hidden = true;
    byId('history-panel').hidden = false;
    loadHistory(1);
}
