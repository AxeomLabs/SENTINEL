/**
 * SENTINEL Dashboard
 * Real-time WebSocket-powered incident visualization
 * Bloomberg/POLARIS style, zero emojis, data-dense
 */

// ═══════════════════════════════════════════════════════
// STATE
// ═══════════════════════════════════════════════════════

const S = {
    ws: null,
    connected: false,
    incident: null,
    events: [],
    tools: [],
    metrics: [],
    reconnects: 0,
    autoScroll: true,
    elapsedTimer: null,
    metricsTimer: null,
    mode: 'AUTO',
    startTime: null,
};

// ═══════════════════════════════════════════════════════
// WEBSOCKET
// ═══════════════════════════════════════════════════════

function connect() {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    S.ws = new WebSocket(`${proto}//${location.host}/ws`);

    S.ws.onopen = () => {
        S.connected = true;
        S.reconnects = 0;
        setConn(true);
    };

    S.ws.onmessage = (e) => handleMsg(JSON.parse(e.data));

    S.ws.onclose = () => {
        S.connected = false;
        setConn(false);
        if (S.reconnects < 50) {
            setTimeout(connect, Math.min(1000 * Math.pow(1.5, S.reconnects++), 8000));
        }
    };

    S.ws.onerror = () => {};

    setInterval(() => {
        if (S.ws && S.ws.readyState === WebSocket.OPEN)
            S.ws.send(JSON.stringify({type:'ping'}));
    }, 25000);
}

function setConn(on) {
    const el = document.getElementById('conn-pill');
    const dot = document.getElementById('conn-dot');
    const txt = document.getElementById('conn-text');
    if (on) {
        el.className = 'conn-pill live';
        txt.textContent = 'Live';
    } else {
        el.className = 'conn-pill';
        txt.textContent = 'Reconnecting';
    }
}

// ═══════════════════════════════════════════════════════
// MESSAGE ROUTER
// ═══════════════════════════════════════════════════════

function handleMsg(d) {
    switch (d.type) {
        case 'initial_state': onInit(d); break;
        case 'incident_created': onIncidentCreated(d.incident); break;
        case 'incident_updated': onIncidentUpdated(d); break;
        case 'agent_event': onAgentEvent(d.event); break;
        case 'agent_reasoning': onReasoning(d); break;
        case 'hypotheses_update': showHypotheses(d.hypotheses || []); break;
        case 'replay_start': onReplayStart(d); break;
        case 'replay_complete': onReplayComplete(d); break;
        case 'pong': break;
    }
}

function onInit(d) {
    setText('stat-memory', d.memory_size || 0);
    setText('stat-total', d.stats?.total_incidents || 0);
    setText('stat-resolved', d.stats?.resolved_incidents || 0);
    const mttr = d.stats?.average_mttr_minutes;
    setText('stat-mttr', mttr > 0 ? mttr.toFixed(1) + 'm' : '--');
    S.mode = d.mode || 'AUTO';
    setText('mode-text', S.mode);

    if (d.incidents?.length > 0) {
        const latest = d.incidents[d.incidents.length - 1];
        if (latest.status !== 'resolved' && latest.status !== 'escalated') {
            onIncidentCreated(latest);
        }
    }
}

// ═══════════════════════════════════════════════════════
// INCIDENT LIFECYCLE
// ═══════════════════════════════════════════════════════

function onIncidentCreated(inc) {
    S.incident = inc;
    S.events = [];
    S.tools = [];
    S.metrics = [];
    S.startTime = Date.now();

    show('incident-card');
    const card = document.getElementById('incident-card');
    card.classList.add('active');

    updateIncidentCard(inc);
    resetAgents();
    clearLog();
    clearTools();
    hide('memory-match-card');
    hide('hypothesis-panel');
    hide('postmortem-panel');
    hide('confidence-panel');
    hide('blast-radius-panel');
    hide('mttr-panel');
    hide('thinking-panel');
    startTimer();
    startMetricsSim();

    const total = parseInt(getText('stat-total') || '0') + 1;
    setText('stat-total', total);

    toast('Incident triggered: ' + (inc.title || inc.id), 'blue');
}

function onIncidentUpdated(d) {
    if (d.incident) {
        S.incident = d.incident;
        updateIncidentCard(d.incident);
    }

    const u = d.updates || {};

    if (u.status === 'resolved') {
        stopTimer();
        document.getElementById('incident-card').classList.remove('active');
        const card = document.getElementById('incident-card');
        card.style.borderColor = '#059669';
        toast('Incident resolved', 'green');
        // Show MTTR comparison
        if (d.incident?.mttr_minutes > 0) {
            showMTTRComparison(d.incident.mttr_minutes);
        }
    }

    if (u.status === 'escalated') {
        stopTimer();
        document.getElementById('incident-card').classList.remove('active');
        toast('Incident escalated to human', 'orange');
    }

    if (u.memory_findings) {
        const mf = u.memory_findings;
        if (mf.historical_matches?.length > 0) {
            showMatch(mf.historical_matches[0]);
        }
    }

    if (u.root_cause?.hypotheses) {
        showHypotheses(u.root_cause.hypotheses);
    }

    if (u.classification?.affected_services) {
        showBlastRadius(u.classification.affected_services, u.classification.blast_radius);
    }

    if (u.postmortem_markdown) {
        showPostmortem(u.postmortem_markdown);
    }

    if (u.complexity_score > 0) {
        document.getElementById('complexity-block').style.display = '';
        setText('incident-complexity', u.complexity_score.toFixed(1) + '/10');
    }
}

function updateIncidentCard(inc) {
    const sev = document.getElementById('incident-severity');
    sev.textContent = inc.severity || 'P2';
    sev.className = 'pill pill-' + sevColor(inc.severity);

    setText('incident-id', 'INC-' + (inc.id || '????'));
    setText('incident-title', inc.title || '--');

    const status = document.getElementById('incident-status');
    const st = (inc.status || 'investigating').toUpperCase().replace('_', ' ');
    status.textContent = st;
    status.className = 'pill pill-' + statusColor(inc.status);

    setText('incident-services', (inc.affected_services || []).join(', ') || '--');

    // Progress bar
    const stages = ['triggered','classifying','researching','analyzing','planning','executing','resolved'];
    const idx = stages.indexOf(inc.status);
    const pct = idx >= 0 ? Math.round((idx / (stages.length - 1)) * 100) : 10;
    document.getElementById('progress-bar').style.width = pct + '%';

    if (inc.mttr_minutes > 0) {
        setText('stat-mttr', inc.mttr_minutes.toFixed(1) + 'm');
    }
}

// ═══════════════════════════════════════════════════════
// AGENT EVENTS
// ═══════════════════════════════════════════════════════

function onAgentEvent(ev) {
    S.events.push(ev);
    updateAgent(ev.agent, ev.event_type);
    addLogEntry(ev);

    if (ev.event_type === 'tool_call') addToolEntry(ev);

    if (ev.payload?.historical_matches) {
        const m = ev.payload.historical_matches;
        if (m.length > 0 && m[0].similarity_score > 0.4) showMatch(m[0]);
    }

    if (ev.payload?.hypotheses) showHypotheses(ev.payload.hypotheses);

    // Detect Action Confidence Score in event messages
    const msg = ev.message || '';
    if (msg.startsWith('ACTION CONFIDENCE SCORE:')) {
        const match = msg.match(/ACTION CONFIDENCE SCORE:\s*(\d+)%/);
        if (match) {
            const pct = parseInt(match[1]);
            showConfidenceScore(pct / 100, S.incident);
        }
    }

    // Detect confidence decay
    if (msg.startsWith('CONFIDENCE DECAY DETECTED')) {
        toast('Confidence decay detected. Re-investigating...', 'orange');
    }
    if (msg.startsWith('RE-INVESTIGATION SUCCEEDED')) {
        toast('Re-investigation improved confidence', 'green');
    }
    if (msg.startsWith('CONFIDENCE BELOW 75%')) {
        toast('Auto-switching to APPROVAL mode', 'orange');
        setText('mode-text', 'APPROVAL');
        document.getElementById('mode-pill').className = 'mode-pill approval';
    }

    // Feed thinking panel from substantial decision messages
    feedThinkingFromEvent(ev);

    // Update replay progress if replaying
    if (ev._progress) {
        setText('replay-progress', ev._progress);
    }

    setText('event-count', S.events.length + ' events');
}

// ═══════════════════════════════════════════════════════
// AGENT GRAPH
// ═══════════════════════════════════════════════════════

function resetAgents() {
    document.querySelectorAll('.agent-row').forEach(n => {
        n.className = 'agent-row';
        n.querySelector('.agent-status').textContent = 'idle';
    });
}

function updateAgent(name, type) {
    const node = document.getElementById('node-' + name);
    if (!node) return;
    const st = node.querySelector('.agent-status');

    switch (type) {
        case 'agent_start':
            node.className = 'agent-row active';
            st.textContent = 'running';
            break;
        case 'agent_complete':
            node.className = 'agent-row complete';
            st.textContent = 'done';
            break;
        case 'agent_error':
            node.className = 'agent-row error';
            st.textContent = 'error';
            break;
        case 'tool_call':
            if (!node.classList.contains('complete')) {
                node.className = 'agent-row active';
                st.textContent = 'tool call';
            }
            break;
        case 'decision':
            if (!node.classList.contains('complete')) {
                node.className = 'agent-row active';
                st.textContent = 'reasoning';
            }
            break;
        case 'rejection':
            node.className = 'agent-row error';
            st.textContent = 'REJECTED';
            toast('Risk agent rejected remediation plan', 'red');
            setTimeout(() => {
                if (node.classList.contains('error') && st.textContent === 'REJECTED') {
                    node.className = 'agent-row active';
                    st.textContent = 'retrying';
                }
            }, 2500);
            break;
    }
}

// ═══════════════════════════════════════════════════════
// EVENT LOG
// ═══════════════════════════════════════════════════════

function clearLog() {
    document.getElementById('event-log').innerHTML = '';
    setText('event-count', '0 events');
    S.events = [];
}

function addLogEntry(ev) {
    const log = document.getElementById('event-log');
    const ph = log.querySelector('.event-placeholder');
    if (ph) ph.remove();

    const row = document.createElement('div');
    row.className = 'event-entry';
    row.setAttribute('data-type', ev.event_type || '');

    const time = new Date(ev.timestamp).toLocaleTimeString('en-US', {
        hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit'
    });

    const labels = {
        orchestrator: 'ORCH',
        classifier: 'CLASSIFY',
        memory_research: 'MEMORY',
        root_cause: 'ROOT_CAUSE',
        remediation: 'REMEDIATE',
        verification: 'VERIFY',
    };

    // Strip emojis from message
    const msg = stripEmoji(ev.message || '');

    row.innerHTML = `
        <span class="ev-time">${time}</span>
        <span class="ev-agent">${labels[ev.agent] || ev.agent}</span>
        <span class="ev-msg">${esc(msg)}</span>
    `;

    log.appendChild(row);
    if (S.autoScroll) log.scrollTop = log.scrollHeight;
}

// ═══════════════════════════════════════════════════════
// TOOL CALLS
// ═══════════════════════════════════════════════════════

function clearTools() {
    const ledger = document.getElementById('tool-ledger');
    ledger.innerHTML = '<div class="tool-placeholder">Awaiting tool calls</div>';
    setText('tool-count', '0');
    S.tools = [];
}

function addToolEntry(ev) {
    const ledger = document.getElementById('tool-ledger');
    const ph = ledger.querySelector('.tool-placeholder');
    if (ph) ph.remove();

    S.tools.push(ev);
    setText('tool-count', S.tools.length);

    const row = document.createElement('div');
    row.className = 'tool-row';

    const name = ev.tool_name || 'unknown';
    const detail = stripEmoji(ev.message || '').substring(0, 60);

    row.innerHTML = `
        <span class="tool-name">${name}</span>
        <span class="tool-detail">${esc(detail)}</span>
        <span class="tool-ok">OK</span>
    `;

    ledger.appendChild(row);
    ledger.scrollTop = ledger.scrollHeight;
}

// ═══════════════════════════════════════════════════════
// HISTORICAL MATCH
// ═══════════════════════════════════════════════════════

function showMatch(m) {
    show('memory-match-card');
    setText('match-id', m.incident_id || '--');
    const pct = Math.round((m.similarity_score || 0) * 100);
    setText('match-similarity', pct + '%');
    document.getElementById('match-bar').style.width = pct + '%';
    setText('match-date', m.date || '--');
    setText('match-resolution', m.resolution || '--');
    toast('Historical match found: ' + pct + '% similarity', 'green');
}

// ═══════════════════════════════════════════════════════
// HYPOTHESES
// ═══════════════════════════════════════════════════════

function showHypotheses(hyps) {
    show('hypothesis-panel');
    const list = document.getElementById('hypothesis-list');
    list.innerHTML = '';

    const colors = ['var(--accent-blue)', 'var(--accent-purple)', 'var(--accent-cyan)'];

    hyps.slice(0, 4).forEach((h, i) => {
        const prob = Math.round((h.probability || 0) * 100);
        const c = colors[i] || colors[0];
        const el = document.createElement('div');
        el.className = 'hyp-item';
        el.innerHTML = `
            <span class="hyp-rank" style="color:${c}">#${h.rank || i + 1}</span>
            <div class="hyp-body">
                <div class="hyp-desc">${esc(h.description)}</div>
                <div class="hyp-bar-track">
                    <div class="hyp-bar-fill" style="width:${prob}%;background:${c}"></div>
                </div>
            </div>
            <span class="hyp-prob" style="color:${c}">${prob}%</span>
        `;
        list.appendChild(el);
    });
}

// ═══════════════════════════════════════════════════════
// POSTMORTEM
// ═══════════════════════════════════════════════════════

function showPostmortem(md) {
    show('postmortem-panel');
    document.getElementById('postmortem-content').textContent = md;
    toast('Postmortem report generated', 'green');
}

// -- ACTION CONFIDENCE SCORE --

function showConfidenceScore(composite, incident) {
    show('confidence-panel');

    const pct = Math.round(composite * 100);
    const el = document.getElementById('confidence-value');
    el.textContent = pct + '%';
    el.className = 'confidence-value ' + (pct >= 75 ? 'high' : pct >= 50 ? 'medium' : 'low');

    // Try to extract individual scores from incident data
    const rcConf = incident?.root_cause?.confidence || 0.3;
    const memConf = incident?.memory_findings?.best_match_confidence || 0;
    const clsConf = incident?.classification?.confidence || 0.3;

    document.getElementById('conf-bar-rc').style.width = Math.round(rcConf * 100) + '%';
    document.getElementById('conf-val-rc').textContent = Math.round(rcConf * 100) + '%';

    document.getElementById('conf-bar-mem').style.width = Math.round(memConf * 100) + '%';
    document.getElementById('conf-val-mem').textContent = Math.round(memConf * 100) + '%';

    document.getElementById('conf-bar-cls').style.width = Math.round(clsConf * 100) + '%';
    document.getElementById('conf-val-cls').textContent = Math.round(clsConf * 100) + '%';

    if (pct < 75) {
        toast('Action confidence below 75%. APPROVAL mode active.', 'orange');
    }
}

// -- BLAST RADIUS --

function showBlastRadius(affectedServices, blastRadiusText) {
    show('blast-radius-panel');
    const grid = document.getElementById('blast-radius-services');
    grid.innerHTML = '';

    // Known service topology for demo
    const topology = {
        'auth-service': ['payment-service', 'user-service', 'api-gateway'],
        'payment-service': ['order-service', 'notification-service'],
        'api-gateway': ['auth-service', 'product-service', 'cart-service'],
        'order-service': ['inventory-service', 'payment-service'],
        'user-service': ['auth-service', 'notification-service'],
        'logging-service': ['api-gateway', 'auth-service'],
    };

    const affected = new Set((affectedServices || []).map(s => s.toLowerCase()));
    const atRisk = new Set();

    // Find downstream services at risk
    affected.forEach(svc => {
        const downstream = topology[svc] || [];
        downstream.forEach(ds => {
            if (!affected.has(ds)) atRisk.add(ds);
        });
    });

    // Render affected (red)
    affected.forEach(svc => {
        const node = document.createElement('div');
        node.className = 'blast-node affected';
        node.innerHTML = '<span class="blast-dot"></span>' + svc;
        grid.appendChild(node);
    });

    // Render at-risk (orange)
    atRisk.forEach(svc => {
        const node = document.createElement('div');
        node.className = 'blast-node at-risk';
        node.innerHTML = '<span class="blast-dot"></span>' + svc;
        grid.appendChild(node);
    });
}

// ═══════════════════════════════════════════════════════
// METRICS CHART
// ═══════════════════════════════════════════════════════

function drawChart() {
    const canvas = document.getElementById('metrics-chart');
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    canvas.width = rect.width * dpr;
    canvas.height = rect.height * dpr;
    ctx.scale(dpr, dpr);
    const w = rect.width, h = rect.height;
    const pad = { t: 8, r: 8, b: 18, l: 36 };
    const cw = w - pad.l - pad.r, ch = h - pad.t - pad.b;

    ctx.clearRect(0, 0, w, h);

    const data = S.metrics;
    if (data.length < 2) {
        ctx.fillStyle = '#9ca3af';
        ctx.font = '11px Inter';
        ctx.textAlign = 'center';
        ctx.fillText('Waiting for data...', w / 2, h / 2);
        return;
    }

    const maxVal = Math.max(...data.map(d => d.rate), 50) * 1.1;

    // Grid
    ctx.strokeStyle = '#f0f0f0';
    ctx.lineWidth = 1;
    for (let i = 0; i <= 4; i++) {
        const y = pad.t + (ch / 4) * i;
        ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
        ctx.fillStyle = '#9ca3af';
        ctx.font = '9px JetBrains Mono';
        ctx.textAlign = 'right';
        ctx.fillText(Math.round(maxVal - (maxVal / 4) * i), pad.l - 4, y + 3);
    }

    // Line
    ctx.beginPath();
    ctx.strokeStyle = '#2563eb';
    ctx.lineWidth = 2;
    ctx.lineJoin = 'round';
    data.forEach((d, i) => {
        const x = pad.l + (i / (data.length - 1)) * cw;
        const y = pad.t + ch - (d.rate / maxVal) * ch;
        i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
    });
    ctx.stroke();

    // Fill
    const last = data[data.length - 1];
    const lastX = pad.l + cw;
    const lastY = pad.t + ch - (last.rate / maxVal) * ch;
    ctx.lineTo(lastX, pad.t + ch);
    ctx.lineTo(pad.l, pad.t + ch);
    ctx.closePath();
    const grad = ctx.createLinearGradient(0, pad.t, 0, pad.t + ch);
    grad.addColorStop(0, 'rgba(37,99,235,0.12)');
    grad.addColorStop(1, 'rgba(37,99,235,0)');
    ctx.fillStyle = grad;
    ctx.fill();

    // Current dot
    ctx.beginPath();
    ctx.arc(lastX, lastY, 4, 0, Math.PI * 2);
    ctx.fillStyle = last.rate > 50 ? '#dc2626' : '#059669';
    ctx.fill();

    // Value
    ctx.fillStyle = last.rate > 50 ? '#dc2626' : '#059669';
    ctx.font = 'bold 10px JetBrains Mono';
    ctx.textAlign = 'right';
    ctx.fillText(Math.round(last.rate) + '/min', lastX - 8, lastY - 8);

    // Threshold
    const thY = pad.t + ch - (50 / maxVal) * ch;
    ctx.beginPath();
    ctx.setLineDash([3, 3]);
    ctx.strokeStyle = 'rgba(220,38,38,0.25)';
    ctx.lineWidth = 1;
    ctx.moveTo(pad.l, thY);
    ctx.lineTo(w - pad.r, thY);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = 'rgba(220,38,38,0.35)';
    ctx.font = '8px JetBrains Mono';
    ctx.textAlign = 'left';
    ctx.fillText('threshold', pad.l + 2, thY - 3);

    // Update live rate
    const rateEl = document.getElementById('current-error-rate');
    rateEl.textContent = Math.round(last.rate) + ' /min';
    rateEl.className = 'mono live-rate ' + (last.rate > 50 ? 'high' : 'low');
}

// ═══════════════════════════════════════════════════════
// TIMER
// ═══════════════════════════════════════════════════════

function startTimer() {
    stopTimer();
    S.startTime = Date.now();
    S.elapsedTimer = setInterval(() => {
        const s = Math.floor((Date.now() - S.startTime) / 1000);
        setText('incident-elapsed', Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'));
    }, 1000);
}

function stopTimer() {
    if (S.elapsedTimer) { clearInterval(S.elapsedTimer); S.elapsedTimer = null; }
}

// ═══════════════════════════════════════════════════════
// METRICS SIMULATION
// ═══════════════════════════════════════════════════════

function startMetricsSim() {
    if (S.metricsTimer) clearInterval(S.metricsTimer);
    S.metrics = [];

    // Baseline
    for (let i = 0; i < 5; i++) {
        S.metrics.push({ rate: 2 + Math.random() * 4 });
    }
    // Spike
    for (let i = 0; i < 5; i++) {
        S.metrics.push({ rate: 5 + ((i + 1) / 5) * 340 });
    }
    drawChart();

    let recovering = false;
    S.metricsTimer = setInterval(() => {
        const lastRate = S.metrics[S.metrics.length - 1]?.rate || 340;

        if (S.incident?.status === 'resolved' || lastRate < 3) {
            S.metrics.push({ rate: Math.max(0, 1 + Math.random() * 2) });
            drawChart();
            clearInterval(S.metricsTimer);
            return;
        }

        const hasVerify = S.events.some(e =>
            e.agent === 'verification' && e.event_type === 'tool_call'
        );
        if (hasVerify && !recovering) recovering = true;

        if (recovering) {
            S.metrics.push({ rate: Math.max(0, lastRate * 0.45 - Math.random() * 15) });
        } else {
            S.metrics.push({ rate: 280 + Math.random() * 80 });
        }

        if (S.metrics.length > 30) S.metrics = S.metrics.slice(-30);
        drawChart();
    }, 3000);
}

// ═══════════════════════════════════════════════════════
// CHAOS BUTTON
// ═══════════════════════════════════════════════════════

async function triggerChaos() {
    const btn = document.getElementById('chaos-btn');
    btn.classList.add('loading');
    btn.disabled = true;

    try {
        const r = await fetch('/api/chaos', { method: 'POST' });
        const d = await r.json();
        console.log('[SENTINEL] Chaos:', d);
    } catch (e) {
        console.error('[SENTINEL] Chaos failed:', e);
        toast('Failed to trigger incident', 'red');
    }

    setTimeout(() => { btn.classList.remove('loading'); btn.disabled = false; }, 3000);
}

// ═══════════════════════════════════════════════════════
// MODE TOGGLE
// ═══════════════════════════════════════════════════════

async function toggleMode() {
    S.mode = S.mode === 'AUTO' ? 'APPROVAL' : 'AUTO';
    setText('mode-text', S.mode);
    const pill = document.getElementById('mode-pill');
    pill.className = S.mode === 'AUTO' ? 'mode-pill' : 'mode-pill approval';
    toast('Mode: ' + S.mode, 'blue');
}

function toggleAutoScroll() {
    S.autoScroll = !S.autoScroll;
    document.getElementById('autoscroll-btn')?.classList.toggle('active', S.autoScroll);
}

// ═══════════════════════════════════════════════════════
// TOASTS
// ═══════════════════════════════════════════════════════

function toast(msg, color = 'blue') {
    const c = document.getElementById('toast-container');
    const t = document.createElement('div');
    t.className = 'toast';
    t.innerHTML = `<span class="toast-dot ${color}"></span>${esc(msg)}`;
    c.appendChild(t);
    setTimeout(() => { t.classList.add('toast-exit'); setTimeout(() => t.remove(), 200); }, 3500);
}

// ═══════════════════════════════════════════════════════
// UTILITIES
// ═══════════════════════════════════════════════════════

function esc(s) { const d = document.createElement('div'); d.textContent = s || ''; return d.innerHTML; }
function setText(id, v) { const e = document.getElementById(id); if (e) e.textContent = v; }
function getText(id) { return document.getElementById(id)?.textContent || ''; }
function show(id) { document.getElementById(id)?.classList.remove('hidden'); }
function hide(id) { document.getElementById(id)?.classList.add('hidden'); }
function sevColor(s) { return {P1:'red',P2:'orange',P3:'blue',P4:'green'}[(s||'').toUpperCase()] || 'blue'; }
function statusColor(s) {
    const m = { triggered:'red', investigating:'blue', classifying:'blue', researching:'purple',
                analyzing:'purple', planning:'orange', executing:'orange', resolved:'green', escalated:'red' };
    return m[s] || 'blue';
}
function stripEmoji(str) {
    return (str || '').replace(/[\u{1F600}-\u{1F64F}\u{1F300}-\u{1F5FF}\u{1F680}-\u{1F6FF}\u{1F1E0}-\u{1F1FF}\u{2702}-\u{27B0}\u{24C2}-\u{1F251}\u{1F900}-\u{1F9FF}\u{1FA00}-\u{1FA6F}\u{1FA70}-\u{1FAFF}\u{2600}-\u{26FF}\u{2700}-\u{27BF}\u{FE00}-\u{FE0F}\u{1F000}-\u{1F02F}\u{1F0A0}-\u{1F0FF}\u200D\uFE0F]/gu, '').replace(/\s{2,}/g, ' ').trim();
}

// ═══════════════════════════════════════════════════════
// MTTR vs HUMAN COMPARISON
// ═══════════════════════════════════════════════════════

function showMTTRComparison(mttrMinutes) {
    show('mttr-panel');
    const industryAvg = 41; // minutes — Atlassian State of Incidents 2023
    const costPerMinute = 100; // dollars — IBM Cost of a Data Breach average
    const saved = industryAvg - mttrMinutes;
    const costSaved = saved * costPerMinute;

    setText('mttr-sentinel', mttrMinutes.toFixed(1) + ' min');
    setText('mttr-saved', saved.toFixed(1) + ' min');
    setText('mttr-cost', '$' + Math.round(costSaved).toLocaleString());
}

// ═══════════════════════════════════════════════════════
// TYPEWRITER REASONING
// ═══════════════════════════════════════════════════════

let _typewriterTimer = null;

function onReasoning(d) {
    showThinking(d.agent || 'unknown', d.reasoning_text || '');
}

function showThinking(agent, text) {
    show('thinking-panel');
    const labels = {
        orchestrator: 'ORCH', classifier: 'CLASSIFY', memory_research: 'MEMORY',
        root_cause: 'ROOT CAUSE', remediation: 'REMEDIATE', verification: 'VERIFY',
    };
    setText('thinking-agent', labels[agent] || agent);

    const el = document.getElementById('thinking-content');
    el.textContent = '';
    el.classList.add('typing');

    if (_typewriterTimer) clearInterval(_typewriterTimer);

    let i = 0;
    _typewriterTimer = setInterval(() => {
        if (i < text.length) {
            el.textContent += text[i];
            el.scrollTop = el.scrollHeight;
            i++;
        } else {
            clearInterval(_typewriterTimer);
            _typewriterTimer = null;
            el.classList.remove('typing');
        }
    }, 12);
}

// Feed the thinking panel from decision events that contain reasoning text
function feedThinkingFromEvent(ev) {
    const msg = ev.message || '';
    // Only show substantial reasoning (not short status messages)
    if (ev.event_type === 'decision' && msg.length > 60) {
        showThinking(ev.agent, msg);
    }
}

// ═══════════════════════════════════════════════════════
// REPLAY
// ═══════════════════════════════════════════════════════

function onReplayStart(d) {
    clearLog();
    clearTools();
    hide('postmortem-panel');
    hide('mttr-panel');
    if (d.incident) {
        onIncidentCreated(d.incident);
    }
    // Show replay bar
    const log = document.getElementById('event-log');
    const bar = document.createElement('div');
    bar.className = 'replay-bar';
    bar.id = 'replay-bar';
    bar.innerHTML = '<span class="replay-label">REPLAY MODE</span><span class="replay-progress" id="replay-progress">0/' + d.total_events + '</span>';
    log.prepend(bar);
    toast('Replaying incident ' + (d.incident_id || ''), 'blue');
}

function onReplayComplete(d) {
    const bar = document.getElementById('replay-bar');
    if (bar) bar.remove();
    toast('Replay complete', 'green');
}

async function replayIncident(incidentId) {
    try {
        await fetch('/api/incidents/' + incidentId + '/replay', { method: 'POST' });
    } catch (e) {
        toast('Replay failed', 'red');
    }
}

// ═══════════════════════════════════════════════════════
// INIT
// ═══════════════════════════════════════════════════════

document.addEventListener('DOMContentLoaded', () => {
    connect();
    drawChart();
    window.addEventListener('resize', drawChart);
});
