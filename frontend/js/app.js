'use strict';

const byId = (id) => document.getElementById(id);
const textInput = byId('claim-text');
const urlInput = byId('claim-url');
const accountDialog = byId('account-dialog');
const shareDialog = byId('share-dialog');
const verdictLabels = { REAL: 'Supported', FALSE: 'False', MISLEADING: 'Misleading', UNVERIFIED: 'Unverified' };
const stanceLabels = { SUPPORT: 'Supports claim', CONTRADICT: 'Contradicts claim', NEUTRAL: 'Provides context' };
const pageTitles = {
    verify: 'Verify & Samples',
    history: 'History',
    'how-to-use': 'How to Use',
    'how-it-works': 'How It Works'
};
const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' });
let mode = 'text';
let activePage = 'verify';
let report;
let token = sessionStorage.getItem('verifynews-token');
let user;
let accountMode;
let historyPage = 1;
let historyRequest = 0;
let historyItems = [];
const dayFormat = new Intl.DateTimeFormat(undefined, { weekday: 'long', month: 'short', day: 'numeric', year: 'numeric' });
const timeFormat = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' });
let noticeTimer;

function element(tag, value, className) {
    const node = document.createElement(tag);
    node.textContent = value;
    if (className) node.className = className;
    return node;
}

function message(id, value = '', showRetry = false) {
    const node = byId(id);
    if (!node) return;
    node.textContent = value;
    if (id === 'verify-error') {
        const wrap = byId('verify-error-wrap');
        const retryBtn = byId('verify-retry');
        if (wrap) wrap.hidden = !value;
        if (retryBtn) retryBtn.hidden = !value || !showRetry;
        return;
    }
    node.hidden = !value;
}

function notify(value) {
    clearTimeout(noticeTimer);
    message('notice', value);
    noticeTimer = setTimeout(() => message('notice'), 3200);
}

function setSession(accessToken, profile) {
    token = accessToken;
    user = profile;
    if (token) sessionStorage.setItem('verifynews-token', token);
    else sessionStorage.removeItem('verifynews-token');
    byId('account-button-label').textContent = user ? (user.full_name || 'Account') : 'Sign in';
    const guestNote = byId('workspace-guest-note');
    if (guestNote) guestNote.hidden = Boolean(user);
    if (activePage === 'history') renderHistoryPage();
}

function switchPage(pageId, updateHash = true) {
    if (!pageTitles[pageId]) pageId = 'verify';
    activePage = pageId;
    document.querySelectorAll('.workspace-page').forEach((section) => {
        section.hidden = section.id !== 'page-' + pageId;
    });
    document.querySelectorAll('.side-nav .nav-item[data-page]').forEach((btn) => {
        const isCurrent = btn.dataset.page === pageId;
        btn.classList.toggle('active', isCurrent);
        if (isCurrent) btn.setAttribute('aria-current', 'page');
        else btn.removeAttribute('aria-current');
    });
    byId('page-breadcrumb').textContent = pageTitles[pageId];
    if (updateHash && window.location.hash !== '#' + pageId) {
        history.replaceState(null, '', '#' + pageId);
    }
    if (pageId === 'history') renderHistoryPage();
    window.scrollTo({ top: 0, behavior: 'auto' });
}

function renderHistoryPage() {
    const authPrompt = byId('history-auth-prompt');
    const panel = byId('history-panel');
    if (!user) {
        authPrompt.hidden = false;
        panel.hidden = true;
        return;
    }
    authPrompt.hidden = true;
    panel.hidden = false;
    loadHistory(historyPage);
}

async function api(path, { method = 'GET', body, authenticated = true, timeoutMs } = {}) {
    const requestToken = authenticated ? token : null;
    const headers = { Accept: 'application/json' };
    if (requestToken) headers.Authorization = 'Bearer ' + requestToken;
    if (body) headers['Content-Type'] = 'application/json';
    const controller = new AbortController();
    const effectiveTimeout = timeoutMs ?? (path === '/verify' ? 65000 : 15000);
    const timer = setTimeout(() => controller.abort(), effectiveTimeout);
    let response;
    try {
        response = await fetch('/api/v1' + path, {
            method,
            headers,
            body: body && JSON.stringify(body),
            signal: controller.signal
        });
    } catch (error) {
        if (error.name === 'AbortError') {
            throw new Error('The request timed out. Please try again.');
        }
        throw new Error('Network error. Check your connection and try again.');
    } finally {
        clearTimeout(timer);
    }
    if (response.status === 204) return;
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
        if (response.status === 401 && requestToken && token === requestToken) setSession(null, null);
        const detail = Array.isArray(data.detail) ? data.detail[0]?.msg : data.detail;
        throw new Error(data.message || detail || 'Request failed. Please try again.');
    }
    return data;
}

function selectMode(value) {
    mode = value;
    const isText = mode === 'text';
    byId('mode-text').setAttribute('aria-pressed', isText);
    byId('mode-url').setAttribute('aria-pressed', !isText);
    byId('text-field').hidden = !isText;
    byId('url-field').hidden = isText;
    const helper = byId('mode-helper');
    if (helper) {
        helper.textContent = isText
            ? 'Checking claim text — paste a single headline or statement.'
            : 'Checking article URL — paste a public HTTP or HTTPS news link.';
    }
    message('verify-error');
    (isText ? textInput : urlInput).focus();
}

function updateCount() {
    const len = textInput.value.length;
    const trimmed = textInput.value.trim().length;
    byId('text-count').textContent = len.toLocaleString() + ' / ' + textInput.maxLength.toLocaleString() + ' characters';
    const meter = byId('signal-meter');
    const fill = byId('signal-fill');
    const label = byId('signal-label');
    if (!meter || !fill || !label) return;
    if (trimmed === 0) {
        meter.dataset.level = 'idle';
        fill.style.width = '0%';
        label.textContent = 'Paste a claim or headline';
    } else if (trimmed < 20) {
        meter.dataset.level = 'short';
        fill.style.width = '30%';
        label.textContent = 'Add a bit more context';
    } else if (trimmed < 90) {
        meter.dataset.level = 'good';
        fill.style.width = '68%';
        label.textContent = 'Clear headline ready';
    } else {
        meter.dataset.level = 'rich';
        fill.style.width = '100%';
        label.textContent = 'Detailed claim context';
    }
}

function publicWebUrl(value) {
    try {
        const url = new URL(value);
        if (['https:', 'http:'].includes(url.protocol) && !url.username && !url.password) return url.href;
    } catch {
        return null;
    }
    return null;
}

function formatDate(value) {
    if (!value) return '';
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? '' : dateFormat.format(date);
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
    REAL: 'icon-check-circle',
    SUPPORT: 'icon-check-circle',
    MISLEADING: 'icon-alert-triangle',
    NEUTRAL: 'icon-info-circle',
    FALSE: 'icon-x-circle',
    CONTRADICT: 'icon-x-circle',
    UNVERIFIED: 'icon-help-circle',
};

function badge(kind, label) {
    const node = element('span', '', 'badge has-icon');
    node.dataset.kind = kind;
    const symbolId = badgeIconMap[kind] || 'icon-help-circle';
    node.append(iconSvg(symbolId), document.createTextNode(label));
    return node;
}

function renderReport(data) {
    report = data;
    const verdict = byId('verdict');
    verdict.dataset.kind = data.verdict;
    verdict.classList.add('has-icon');
    verdict.replaceChildren(
        iconSvg(badgeIconMap[data.verdict] || 'icon-help-circle'),
        document.createTextNode(verdictLabels[data.verdict] || data.verdict)
    );
    byId('confidence').textContent = data.confidence + '% verification confidence';
    byId('report-claim').textContent = data.claim.primary_claim;
    message('entities', data.claim.entities?.length ? 'Mentioned: ' + data.claim.entities.join(', ') : '');
    byId('explanation').textContent = data.explanation || data.summary;
    const evidence = data.evidence_summary;
    byId('evidence-counts').replaceChildren(
        element('li', evidence.supporting + ' supporting'),
        element('li', evidence.contradicting + ' contradicting'),
        element('li', evidence.neutral + ' for context')
    );
    const scrapeStage = (data.pipeline_stages || []).find((s) => s.stage === 'online_content_scraping');
    const telemetryEl = byId('evidence-telemetry');
    if (telemetryEl) {
        const parts = [];
        if (scrapeStage && scrapeStage.details) {
            const d = scrapeStage.details;
            if (typeof d.raw_discovered === 'number') parts.push(d.raw_discovered + ' discovered');
            if (typeof d.unique_articles === 'number') parts.push(d.unique_articles + ' unique');
            if (typeof d.full_text_count === 'number') parts.push(d.full_text_count + ' full-text scraped');
            if (typeof d.snippet_only_count === 'number') parts.push(d.snippet_only_count + ' snippet-only');
            if (d.cache_hits > 0) parts.push(d.cache_hits + ' cached');
        }
        if (typeof data.processing_time_ms === 'number' && data.processing_time_ms > 0) {
            parts.push((data.processing_time_ms / 1000).toFixed(1) + 's total');
        }
        telemetryEl.textContent = parts.join(' · ');
        telemetryEl.hidden = parts.length === 0;
    }
    byId('limitations').hidden = !data.limitations?.length;
    byId('limitations').open = false;
    byId('limitations-list').replaceChildren(...(data.limitations || []).map((item) => element('li', item)));
    byId('source-count').textContent = data.sources.length + (data.sources.length === 1 ? ' source' : ' sources');
    if (data.sources.length) {
        byId('source-list').replaceChildren(...data.sources.map(renderSource));
    } else {
        const empty = element('div', '', 'empty-state');
        const tile = element('span', '', 'tile-icon slate');
        tile.append(iconSvg('icon-help-circle', 'icon'));
        empty.append(
            tile,
            element('h3', 'No matching sources found'),
            element('p', 'Live reporting did not return enough matching articles for this claim. Try rephrasing with key names, dates, or a shorter headline.')
        );
        byId('source-list').replaceChildren(empty);
    }
    const skeleton = byId('report-skeleton');
    if (skeleton) skeleton.hidden = true;
    byId('report').hidden = false;
    byId('report-heading').focus();
}

const tierLabels = {
    INSTITUTIONAL_OFFICIAL: 'Official / Institutional',
    WIRE_AND_PRIMARY_AGENCY: 'Wire / Primary Agency',
    ESTABLISHED_NEWS_ORGANIZATION: 'Established Newsroom',
    GENERAL_WEB_SOURCE: 'Web Publication',
};

function renderSource(source) {
    const card = element('article', '', 'card source');
    const qualityLabel = source.evidence_quality === 'FULL_TEXT' ? 'Full article' : 'Snippet only';
    const tierLabel = tierLabels[source.credibility_tier] || '';
    const attribution = [
        source.source_name || source.domain,
        tierLabel,
        formatDate(source.published_at),
        qualityLabel + (source.extraction_method ? ' (' + source.extraction_method + ')' : ''),
    ].filter(Boolean);
    card.append(
        badge(source.stance, stanceLabels[source.stance] || 'Provides context'),
        element('h3', source.title || 'Source article'),
        element('p', attribution.join(' · '), 'source-meta'),
        element('p', source.evidence_snippet, 'source-snippet')
    );
    const url = publicWebUrl(source.url);
    if (url) {
        const link = element('a', 'Read source ↗');
        link.href = url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        card.append(link);
    }
    return card;
}

async function verify(event) {
    event.preventDefault();
    const button = byId('verify-button');
    if (button.disabled) return;
    const input = mode === 'text' ? textInput : urlInput;
    const value = input.value.trim();
    const invalid = mode === 'text' ? !value : !publicWebUrl(value);
    if (invalid) {
        message('verify-error', mode === 'text' ? 'Enter a claim to verify.' : 'Enter a valid HTTP or HTTPS article URL.');
        input.focus();
        return;
    }
    message('verify-error');
    button.disabled = true;
    byId('verify-label').textContent = 'Checking…';
    byId('progress').hidden = false;
    const skeleton = byId('report-skeleton');
    if (skeleton) skeleton.hidden = false;
    byId('report').hidden = true;
    const stageNodes = [...document.querySelectorAll('#pipeline-steps li')];
    const stageMessages = [
        'Reading your claim…',
        'Searching live news reporting…',
        'Comparing supporting and conflicting sources…',
        'Writing your evidence summary…'
    ];
    let stage = 1;
    let elapsedSec = 0;
    const elapsedEl = byId('progress-elapsed');
    const statusTextEl = byId('progress-status-text');
    if (elapsedEl) elapsedEl.textContent = '0s';
    const setStage = (current) => {
        stageNodes.forEach((node) => {
            const s = Number(node.dataset.stage);
            node.classList.toggle('is-done', s < current);
            node.classList.toggle('is-active', s === current);
        });
        if (statusTextEl && stageMessages[current - 1]) {
            statusTextEl.textContent = stageMessages[current - 1];
        }
    };
    setStage(stage);
    const elapsedTimer = setInterval(() => {
        elapsedSec += 1;
        if (elapsedEl) elapsedEl.textContent = elapsedSec + 's';
        if (elapsedSec >= 18 && statusTextEl) {
            statusTextEl.textContent = 'Still checking live sources — this can take a moment…';
        }
    }, 1000);
    const stageTimer = setInterval(() => {
        if (stage < stageNodes.length) {
            stage += 1;
            setStage(stage);
        }
    }, 1800);
    try {
        renderReport(await api('/verify', { method: 'POST', body: { [mode]: value } }));
    } catch (error) {
        message('verify-error', error.message, true);
    } finally {
        clearInterval(stageTimer);
        clearInterval(elapsedTimer);
        button.disabled = false;
        byId('verify-label').textContent = 'Verify claim';
        byId('progress').hidden = true;
        if (skeleton) skeleton.hidden = true;
    }
}

function openAccount(value) {
    accountMode = value;
    const profile = value === 'profile';
    const register = value === 'register';
    const heading = profile ? 'Your account' : register ? 'Create account' : 'Sign in';
    const form = byId('account-form');
    form.reset();
    message('account-error');
    byId('account-heading').textContent = heading;
    byId('name-field').hidden = !profile && !register;
    byId('name').required = profile || register;
    byId('name').value = profile ? user.full_name : '';
    byId('email').readOnly = profile;
    byId('email').value = profile ? user.email : '';
    byId('password').required = !profile;
    byId('password').minLength = register ? 6 : 0;
    byId('password').autocomplete = register ? 'new-password' : 'current-password';
    byId('password-label').textContent = profile ? 'Current password (for password changes)' : 'Password';
    byId('new-password-field').hidden = !profile;
    byId('account-submit').textContent = profile ? 'Save changes' : heading;
    byId('account-switch').textContent = profile ? 'Sign out' : register ? 'Sign in' : 'Create account';
    if (!accountDialog.open) accountDialog.showModal();
}

async function submitAccount(event) {
    event.preventDefault();
    const button = byId('account-submit');
    if (button.disabled) return;
    message('account-error');
    button.disabled = true;
    byId('account-switch').disabled = true;
    try {
        const password = byId('password').value;
        const fullName = byId('name').value.trim();
        if (accountMode === 'profile') {
            const body = { full_name: fullName };
            const newPassword = byId('new-password').value;
            if (newPassword) {
                if (!password) throw new Error('Enter your current password to set a new password.');
                Object.assign(body, { current_password: password, new_password: newPassword });
            }
            setSession(token, await api('/auth/me', { method: 'PUT', body }));
            notify('Account updated.');
        } else {
            const body = { email: byId('email').value.trim(), password };
            if (accountMode === 'register') body.full_name = fullName;
            const data = await api('/auth/' + accountMode, { method: 'POST', body, authenticated: false });
            setSession(data.access_token, data.user);
            notify('Signed in.');
        }
        accountDialog.close();
    } catch (error) {
        message('account-error', error.message);
    } finally {
        button.disabled = false;
        byId('account-switch').disabled = false;
    }
}

async function loadHistory(page) {
    const request = ++historyRequest;
    const list = byId('history-list');
    list.replaceChildren();
    byId('pagination').hidden = true;
    byId('clear-history').disabled = true;
    message('history-status', 'Loading history…');
    try {
        const params = { page };
        const verdictFilter = byId('history-filter').value;
        if (verdictFilter) params.verdict = verdictFilter;
        const query = new URLSearchParams(params);
        const data = await api('/history?' + query);
        if (request !== historyRequest || activePage !== 'history') return;
        if (page > Math.max(data.total_pages, 1)) {
            await loadHistory(Math.max(data.total_pages, 1));
            return;
        }
        historyPage = page;
        historyItems = data.items || [];
        const countEl = byId('history-count');
        if (countEl) countEl.textContent = (data.total ?? historyItems.length) + ' saved ' + ((data.total ?? historyItems.length) === 1 ? 'check' : 'checks');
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
    const query = (byId('history-search')?.value || '').trim().toLowerCase();
    const filtered = query
        ? historyItems.filter((item) => (item.primary_claim || '').toLowerCase().includes(query))
        : historyItems;
    message('history-status', filtered.length ? '' : (query ? 'No matching history entries found.' : 'No saved reports match this view.'));
    if (!filtered.length) {
        list.replaceChildren();
        return;
    }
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
    const timeEl = element('span', timeText, 'chrome-row-time');

    const dot = element('span', '', 'chrome-row-dot');
    dot.dataset.kind = item.verdict;

    const open = element('button', '', 'quiet chrome-row-link');
    open.append(element('span', item.primary_claim, 'chrome-row-title'));
    open.append(badge(item.verdict, verdictLabels[item.verdict] || item.verdict));
    open.addEventListener('click', async () => {
        open.disabled = true;
        try {
            const saved = await api('/history/' + item.id);
            switchPage('verify');
            renderReport(saved);
        } catch (error) {
            message('history-status', error.message);
        } finally {
            open.disabled = false;
        }
    });

    const remove = element('button', '✕', 'quiet danger chrome-row-delete');
    remove.title = 'Remove from history';
    remove.setAttribute('aria-label', 'Delete report for ' + item.primary_claim);
    remove.addEventListener('click', () => deleteHistory('/' + item.id, 'Delete this saved report?', remove));
    row.append(timeEl, dot, open, remove);
    return row;
}

async function deleteHistory(path, prompt, button) {
    if (!window.confirm(prompt)) return;
    button.disabled = true;
    try {
        await api('/history' + path, { method: 'DELETE' });
        if (activePage === 'history') await loadHistory(path ? historyPage : 1);
    } catch (error) {
        message('history-status', error.message);
        button.disabled = false;
    }
}

byId('history-search')?.addEventListener('input', renderHistoryList);
document.querySelectorAll('.chrome-rail-tab').forEach((tab) => {
    tab.addEventListener('click', () => {
        document.querySelectorAll('.chrome-rail-tab').forEach((t) => t.classList.toggle('is-active', t === tab));
        if (byId('history-filter')) byId('history-filter').value = tab.dataset.verdict || '';
        loadHistory(1);
    });
});
byId('history-filter')?.addEventListener('change', () => {
    const val = byId('history-filter').value;
    document.querySelectorAll('.chrome-rail-tab').forEach((t) => t.classList.toggle('is-active', (t.dataset.verdict || '') === val));
});
byId('mode-text').onclick = () => selectMode('text');
byId('mode-url').onclick = () => selectMode('url');
textInput.oninput = updateCount;
textInput.addEventListener('keydown', (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
        event.preventDefault();
        byId('verify-form').requestSubmit();
    }
});
byId('verify-form').onsubmit = verify;
byId('verify-retry')?.addEventListener('click', () => byId('verify-form').requestSubmit());
byId('clear').onclick = () => {
    const input = mode === 'text' ? textInput : urlInput;
    input.value = '';
    input.focus();
    updateCount();
    message('verify-error');
};
byId('paste').onclick = async () => {
    const input = mode === 'text' ? textInput : urlInput;
    try {
        const pasted = await navigator.clipboard.readText();
        if (pasted.length > input.maxLength) {
            message('verify-error', 'The pasted content exceeds the character limit.');
            return;
        }
        input.value = pasted;
        updateCount();
        message('verify-error');
    } catch {
        message('verify-error', 'Clipboard access is unavailable. Paste directly into the field.');
    } finally {
        input.focus();
    }
};

function reportText() {
    return [
        'Verify With Me — ' + verdictLabels[report.verdict] + ' (' + report.confidence + '% verification confidence)',
        report.claim.primary_claim, report.explanation || report.summary,
        ...(report.limitations || []),
        ...report.sources.map((source) => [source.title, publicWebUrl(source.url)].filter(Boolean).join(' — '))
    ].filter(Boolean).join('\n\n');
}

function openShareDialog(text) {
    byId('manual-copy').value = text;
    byId('share-device').hidden = typeof navigator.share !== 'function';
    message('share-status');
    if (!shareDialog.open) shareDialog.showModal();
}

async function copyReport(text) {
    try {
        await navigator.clipboard.writeText(text);
        if (shareDialog.open) {
            message('share-status', 'Report copied.');
        } else {
            notify('Report copied.');
        }
    } catch {
        openShareDialog(text);
        message('share-status', 'Clipboard access is unavailable. Copy the selected text manually.');
        const field = byId('manual-copy');
        field.focus();
        field.select();
    }
}

byId('copy-report').onclick = () => report && copyReport(reportText());
byId('share-report').onclick = () => report && openShareDialog(reportText());
byId('share-copy').onclick = () => copyReport(byId('manual-copy').value);
byId('share-device').onclick = async () => {
    try {
        await navigator.share({ title: 'Verify With Me report', text: byId('manual-copy').value });
    } catch (error) {
        if (error.name !== 'AbortError') message('share-status', 'Device sharing is unavailable. Use Copy text to share this report.');
    }
};
byId('print-report').onclick = () => window.print();

document.querySelectorAll('.example').forEach((button) => {
    button.onclick = () => {
        selectMode('text');
        const raw = button.querySelector('[data-claim]')?.textContent || '';
        textInput.value = raw.replace(/\s+/g, ' ').trim();
        updateCount();
        textInput.focus();
    };
});

document.querySelectorAll('.side-nav .nav-item[data-page]').forEach((button) => {
    button.onclick = () => {
        switchPage(button.dataset.page);
        closeMobileSidebar();
    };
});

document.querySelectorAll('[data-goto-page]').forEach((button) => {
    button.onclick = () => switchPage(button.dataset.gotoPage);
});

const mobileMenuToggle = byId('mobile-menu-toggle');
const workspaceSidebar = byId('workspace-sidebar');
const sidebarBackdrop = byId('sidebar-backdrop');

function closeMobileSidebar() {
    if (!workspaceSidebar) return;
    workspaceSidebar.classList.remove('is-mobile-open');
    sidebarBackdrop?.classList.remove('is-open');
    mobileMenuToggle?.setAttribute('aria-expanded', 'false');
}

if (mobileMenuToggle && workspaceSidebar) {
    mobileMenuToggle.addEventListener('click', () => {
        const isOpen = workspaceSidebar.classList.toggle('is-mobile-open');
        sidebarBackdrop?.classList.toggle('is-open', isOpen);
        mobileMenuToggle.setAttribute('aria-expanded', String(isOpen));
    });
    sidebarBackdrop?.addEventListener('click', closeMobileSidebar);
    document.addEventListener('keydown', (event) => {
        if (event.key === 'Escape' && workspaceSidebar.classList.contains('is-mobile-open')) {
            closeMobileSidebar();
            mobileMenuToggle.focus();
        }
    });
}

byId('account-button').onclick = () => openAccount(user ? 'profile' : 'login');
byId('account-form').onsubmit = submitAccount;
byId('account-switch').onclick = () => {
    if (accountMode === 'profile') {
        setSession(null, null);
        accountDialog.close();
        notify('Signed out.');
    } else {
        openAccount(accountMode === 'login' ? 'register' : 'login');
    }
};

byId('history-filter')?.addEventListener('change', () => loadHistory(1));
byId('previous-page')?.addEventListener('click', () => loadHistory(historyPage - 1));
byId('next-page')?.addEventListener('click', () => loadHistory(historyPage + 1));
byId('clear-history')?.addEventListener('click', () => deleteHistory('', 'Delete all your saved reports?', byId('clear-history')));

const sidebarToggle = byId('sidebar-toggle');
const sidebarResizer = byId('sidebar-resizer');
const savedSidebarWidth = Number(localStorage.getItem('verify-sidebar-width'));
if (savedSidebarWidth >= 170 && savedSidebarWidth <= 380) {
    document.documentElement.style.setProperty('--rail-width', savedSidebarWidth + 'px');
}
if (sidebarToggle) {
    if (localStorage.getItem('verify-sidebar-collapsed') === '1') {
        document.body.classList.add('sidebar-collapsed');
        sidebarToggle.setAttribute('aria-expanded', 'false');
    }
    sidebarToggle.addEventListener('click', () => {
        const collapsed = document.body.classList.toggle('sidebar-collapsed');
        sidebarToggle.setAttribute('aria-expanded', String(!collapsed));
        localStorage.setItem('verify-sidebar-collapsed', collapsed ? '1' : '0');
    });
}
if (sidebarResizer) {
    sidebarResizer.addEventListener('pointerdown', (event) => {
        if (window.innerWidth <= 850) return;
        event.preventDefault();
        document.body.classList.add('is-resizing');
        const onMove = (e) => {
            if (e.clientX < 115) {
                document.body.classList.add('sidebar-collapsed');
                sidebarToggle?.setAttribute('aria-expanded', 'false');
                localStorage.setItem('verify-sidebar-collapsed', '1');
                return;
            }
            document.body.classList.remove('sidebar-collapsed');
            sidebarToggle?.setAttribute('aria-expanded', 'true');
            localStorage.setItem('verify-sidebar-collapsed', '0');
            const width = Math.min(380, Math.max(170, Math.round(e.clientX)));
            document.documentElement.style.setProperty('--rail-width', width + 'px');
            localStorage.setItem('verify-sidebar-width', String(width));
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
document.querySelectorAll('[data-close]').forEach((button) => {
    button.onclick = () => byId(button.dataset.close).close();
});
accountDialog.addEventListener('cancel', (event) => {
    if (byId('account-submit').disabled) event.preventDefault();
});
accountDialog.addEventListener('close', () => byId('account-form').reset());
document.querySelector('[data-close="account-dialog"]').addEventListener('click', (event) => {
    if (byId('account-submit').disabled) event.stopImmediatePropagation();
}, true);

window.addEventListener('hashchange', () => {
    const hash = window.location.hash.replace('#', '');
    if (hash === 'history') {
        window.location.href = '/history';
        return;
    }
    if (pageTitles[hash]) switchPage(hash, false);
});

const initialHash = window.location.hash.replace('#', '');
if (initialHash === 'history') {
    window.location.replace('/history');
} else if (pageTitles[initialHash]) {
    switchPage(initialHash, false);
}

const openReportId = sessionStorage.getItem('verifynews-open-report');
if (openReportId && token) {
    sessionStorage.removeItem('verifynews-open-report');
    api('/history/' + openReportId).then((saved) => {
        switchPage('verify', false);
        renderReport(saved);
    }).catch(() => {});
}

if (token) {
    const savedToken = token;
    api('/auth/me').then((profile) => {
        if (token === savedToken) setSession(savedToken, profile);
    }).catch(() => {});
}
