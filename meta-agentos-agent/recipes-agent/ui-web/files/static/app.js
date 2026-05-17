/* AgentOS Web Control Plane — Frontend */

// ── State ────────────────────────────────────────────────
const state = {
    page: 'system',
    timers: [],
    chatSession: '',
    chatMessages: [],
};

// ── API helper ───────────────────────────────────────────
async function api(method, path, body) {
    const opts = { method };
    if (body !== undefined) {
        opts.headers = { 'Content-Type': 'application/json' };
        opts.body = JSON.stringify(body);
    }
    const r = await fetch(path, opts);
    return r.json();
}

// ── Utilities ────────────────────────────────────────────
function $(sel, el) { return (el || document).querySelector(sel); }
function $$(sel, el) { return (el || document).querySelectorAll(sel); }

function fmtUptime(s) {
    if (s < 60) return s + 's';
    if (s < 3600) return Math.floor(s / 60) + 'm';
    return Math.floor(s / 3600) + 'h ' + Math.floor((s % 3600) / 60) + 'm';
}

function fmtTime(ts) {
    if (!ts) return '-';
    const d = new Date(ts * 1000);
    return d.toLocaleTimeString();
}

function barClass(pct) {
    if (pct > 85) return 'bar-err';
    if (pct > 65) return 'bar-warn';
    return 'bar-ok';
}

function esc(s) {
    const d = document.createElement('div');
    d.textContent = s;
    return d.innerHTML;
}

// ── Router ───────────────────────────────────────────────
const pages = { system: renderSystem, chat: renderChat,
    approvals: renderApprovals, tasks: renderTasks, inference: renderInference,
    policies: renderPolicies, audit: renderAudit, update: renderUpdate };

function navigate(page) {
    state.timers.forEach(clearInterval);
    state.timers = [];
    state.page = page;
    $$('.tab').forEach(t => t.classList.toggle('active', t.dataset.page === page));
    const main = $('#main');
    main.innerHTML = '<div class="loading"><span class="spinner"></span> Loading...</div>';
    (pages[page] || renderSystem)(main);
}

// Tab click handlers
document.addEventListener('DOMContentLoaded', () => {
    $$('.tab').forEach(t => t.addEventListener('click', () => navigate(t.dataset.page)));
    navigate('system');
});

// ── System page ──────────────────────────────────────────
async function renderSystem(main) {
    main.innerHTML = '<div class="section-title">Metrics</div>' +
        '<div id="metrics" class="cards"></div>' +
        '<div class="section-title">Services</div>' +
        '<div id="health" class="health-grid"></div>';

    async function refresh() {
        try {
            const [health, sys] = await Promise.all([
                api('GET', '/api/health'),
                api('GET', '/api/system'),
            ]);
            renderMetrics($('#metrics'), sys);
            renderHealth($('#health'), health);
        } catch (e) {
            $('#metrics').innerHTML = '<div class="card">Error loading metrics</div>';
        }
    }

    await refresh();
    state.timers.push(setInterval(refresh, 10000));
}

function renderMetrics(el, sys) {
    const cpu = sys.cpu || {};
    const mem = sys.memory || {};
    const therm = sys.thermal || [];
    const disk = sys.disk || {};
    const net = sys.network || {};

    const cpuPct = cpu.cpu || 0;
    const memPct = mem.percent || 0;
    const maxTemp = therm.reduce((m, z) => Math.max(m, z.temp_c || 0), 0);
    const diskPct = disk.percent || 0;
    const netUp = net.network_up;

    el.innerHTML = `
        <div class="card">
            <div class="card-label">CPU</div>
            <div class="card-value">${cpuPct.toFixed(1)}%</div>
            <div class="bar"><div class="bar-fill ${barClass(cpuPct)}" style="width:${cpuPct}%"></div></div>
        </div>
        <div class="card">
            <div class="card-label">Memory</div>
            <div class="card-value">${memPct.toFixed(1)}%</div>
            <div class="card-detail">${mem.available_mb || 0} MB free</div>
            <div class="bar"><div class="bar-fill ${barClass(memPct)}" style="width:${memPct}%"></div></div>
        </div>
        <div class="card">
            <div class="card-label">Thermal</div>
            <div class="card-value">${maxTemp.toFixed(1)}&deg;C</div>
            <div class="bar"><div class="bar-fill ${barClass(maxTemp > 80 ? 90 : maxTemp > 60 ? 70 : 30)}" style="width:${Math.min(maxTemp, 100)}%"></div></div>
        </div>
        <div class="card">
            <div class="card-label">Disk</div>
            <div class="card-value">${diskPct.toFixed(1)}%</div>
            <div class="card-detail">${(disk.free_gb || 0).toFixed(1)} GB free</div>
            <div class="bar"><div class="bar-fill ${barClass(diskPct)}" style="width:${diskPct}%"></div></div>
        </div>
        <div class="card">
            <div class="card-label">Network</div>
            <div class="card-value" style="color:${netUp ? 'var(--ok)' : 'var(--err)'}">${netUp ? 'Up' : 'Down'}</div>
            <div class="card-detail">${Object.entries(net).filter(([k]) => k !== 'network_up').map(([k, v]) => esc(k) + ': ' + esc(String(v))).join('<br>')}</div>
        </div>
    `;
}

function renderHealth(el, health) {
    const items = Object.entries(health).map(([name, info]) => `
        <div class="health-item">
            <div class="health-dot ${esc(info.status)}"></div>
            <div class="health-name">${esc(name)}</div>
            <div class="health-uptime">${fmtUptime(info.uptime)}</div>
        </div>
    `).join('');
    el.innerHTML = items;
}

// ── Chat page ────────────────────────────────────────────
async function renderChat(main) {
    main.innerHTML = `
        <div class="chat-container">
            <div class="chat-header">
                <select id="session-sel"><option value="">New conversation</option></select>
                <button id="new-sess-btn" class="btn-sm btn-secondary">New</button>
            </div>
            <div id="chat-msgs" class="chat-messages"></div>
            <div class="chat-input-row">
                <input id="chat-in" type="text" placeholder="Type a message...">
                <button id="chat-send">Send</button>
            </div>
        </div>
    `;

    // Load sessions
    try {
        const sessions = await api('GET', '/api/sessions');
        const sel = $('#session-sel');
        if (Array.isArray(sessions)) {
            sessions.forEach(s => {
                const o = document.createElement('option');
                o.value = s.session_id;
                o.textContent = s.session_id + ' (' + s.message_count + ' msgs)';
                sel.appendChild(o);
            });
        }
        if (state.chatSession) sel.value = state.chatSession;
    } catch (e) {}

    // Session change
    $('#session-sel').addEventListener('change', async (e) => {
        state.chatSession = e.target.value;
        state.chatMessages = [];
        if (state.chatSession) {
            try {
                const sess = await api('GET', '/api/sessions/' + state.chatSession);
                if (sess && sess.messages) {
                    state.chatMessages = sess.messages;
                }
            } catch (e) {}
        }
        renderChatMessages();
    });

    // New session
    $('#new-sess-btn').addEventListener('click', async () => {
        const r = await api('POST', '/api/sessions');
        if (r.session_id) {
            state.chatSession = r.session_id;
            state.chatMessages = [];
            const sel = $('#session-sel');
            const o = document.createElement('option');
            o.value = r.session_id;
            o.textContent = r.session_id + ' (0 msgs)';
            sel.appendChild(o);
            sel.value = r.session_id;
            renderChatMessages();
        }
    });

    // Send
    async function send() {
        const input = $('#chat-in');
        const msg = input.value.trim();
        if (!msg) return;

        input.value = '';
        state.chatMessages.push({ role: 'user', content: msg });
        renderChatMessages();

        const btn = $('#chat-send');
        btn.disabled = true;
        btn.textContent = '...';

        try {
            const r = await api('POST', '/api/chat', {
                session_id: state.chatSession,
                message: msg,
            });
            if (r.error && !r.response) {
                state.chatMessages.push({ role: 'error', content: r.error });
            } else {
                if (!state.chatSession && r.session_id) {
                    state.chatSession = r.session_id;
                }
                state.chatMessages.push({
                    role: 'assistant',
                    content: r.response || '(empty response)',
                });
            }
        } catch (e) {
            state.chatMessages.push({ role: 'error', content: String(e) });
        }

        btn.disabled = false;
        btn.textContent = 'Send';
        renderChatMessages();
    }

    $('#chat-send').addEventListener('click', send);
    $('#chat-in').addEventListener('keydown', (e) => {
        if (e.key === 'Enter') send();
    });

    // Load existing session messages
    if (state.chatSession) {
        try {
            const sess = await api('GET', '/api/sessions/' + state.chatSession);
            if (sess && sess.messages) state.chatMessages = sess.messages;
        } catch (e) {}
    }
    renderChatMessages();
}

function renderChatMessages() {
    const el = $('#chat-msgs');
    if (!el) return;
    el.innerHTML = state.chatMessages.map(m => {
        const cls = m.role === 'user' ? 'msg-user' : m.role === 'assistant' ? 'msg-assistant' : 'msg-error';
        return `<div class="msg ${cls}">${esc(m.content)}</div>`;
    }).join('');
    el.scrollTop = el.scrollHeight;
}

// ── Approvals page ───────────────────────────────────────
async function renderApprovals(main) {
    main.innerHTML = `
        <div class="section-title">Pending Approvals</div>
        <div id="approval-list"></div>
    `;

    async function refresh() {
        try {
            const approvals = await api('GET', '/api/approvals');
            renderApprovalList($('#approval-list'),
                Array.isArray(approvals) ? approvals : []);
        } catch (e) {
            $('#approval-list').innerHTML =
                '<div class="loading">Error loading approvals</div>';
        }
    }

    await refresh();
    state.timers.push(setInterval(refresh, 5000));
}

function renderApprovalList(el, approvals) {
    if (!approvals.length) {
        el.innerHTML = '<div class="loading">No pending approvals</div>';
        return;
    }

    el.innerHTML = approvals.map(req => `
        <div class="approval-card">
            <div class="approval-head">
                <div>
                    <div class="route-label">${esc(req.principal || '-')}</div>
                    <div class="route-value">${esc(req.capability || '-')}</div>
                    <div class="card-detail">
                        Rule: ${esc(req.rule_name || '-')} |
                        Requested: ${fmtTime(req.created_at)}
                    </div>
                </div>
                <div class="approval-actions">
                    <button class="btn-sm btn-ok" data-action="approve"
                        data-id="${esc(req.request_id)}">Approve</button>
                    <button class="btn-sm btn-danger" data-action="deny"
                        data-id="${esc(req.request_id)}">Deny</button>
                </div>
            </div>
            <div class="card-detail">${esc(req.prompt_text || '')}</div>
            <pre class="approval-detail">${esc(JSON.stringify(req.action || {}, null, 2))}</pre>
        </div>
    `).join('');

    el.querySelectorAll('[data-action]').forEach(btn => {
        btn.addEventListener('click', async () => {
            const action = btn.dataset.action;
            const id = btn.dataset.id;
            if (action === 'approve') {
                await api('POST', `/api/approvals/${id}/approve`);
            } else {
                await api('POST', `/api/approvals/${id}/deny`, {
                    reason: 'denied in web UI',
                });
            }
            const approvals = await api('GET', '/api/approvals');
            renderApprovalList(el, Array.isArray(approvals) ? approvals : []);
        });
    });
}

// ── Tasks page ───────────────────────────────────────────
async function renderTasks(main) {
    main.innerHTML = `
        <div class="section-title">Create Task</div>
        <div class="form-row" style="margin-bottom:20px">
            <div class="form-group"><label>Name</label><input id="task-name" placeholder="my-task"></div>
            <div class="form-group"><label>Type</label>
                <select id="task-type">
                    <option value="oneshot">oneshot</option>
                    <option value="scheduled">scheduled</option>
                    <option value="agent">agent</option>
                </select>
            </div>
            <div class="form-group" style="flex:2"><label>Config (JSON)</label>
                <input id="task-config" placeholder='{"prompt":"..."}'></div>
            <button id="task-create" class="btn-sm">Create</button>
        </div>
        <div class="section-title">Tasks</div>
        <div id="task-list"></div>
    `;

    $('#task-create').addEventListener('click', async () => {
        const name = $('#task-name').value.trim();
        const type = $('#task-type').value;
        let config = {};
        try { config = JSON.parse($('#task-config').value || '{}'); } catch (e) {}
        if (!name) return;
        await api('POST', '/api/tasks', { name, type, config });
        refreshTasks();
    });

    async function refreshTasks() {
        try {
            const tasks = await api('GET', '/api/tasks');
            renderTaskList($('#task-list'), Array.isArray(tasks) ? tasks : []);
        } catch (e) {
            $('#task-list').innerHTML = '<div class="loading">Error loading tasks</div>';
        }
    }

    await refreshTasks();
    state.timers.push(setInterval(refreshTasks, 10000));
}

function renderTaskList(el, tasks) {
    if (!tasks.length) {
        el.innerHTML = '<div class="loading">No tasks</div>';
        return;
    }
    el.innerHTML = `<table>
        <thead><tr><th>Name</th><th>Type</th><th>State</th><th>Created</th><th>Actions</th></tr></thead>
        <tbody>${tasks.map(t => `<tr>
            <td>${esc(t.name)}</td>
            <td>${esc(t.type)}</td>
            <td><span class="badge badge-${esc(t.state)}">${esc(t.state)}</span></td>
            <td>${fmtTime(t.created_at)}</td>
            <td>${taskActions(t)}</td>
        </tr>`).join('')}</tbody>
    </table>`;

    // Wire action buttons
    el.querySelectorAll('[data-action]').forEach(btn => {
        btn.addEventListener('click', async () => {
            await api('POST', `/api/tasks/${btn.dataset.id}/${btn.dataset.action}`);
            // Re-render
            const tasks = await api('GET', '/api/tasks');
            renderTaskList(el, Array.isArray(tasks) ? tasks : []);
        });
    });
}

function taskActions(t) {
    const btns = [];
    if (t.state === 'running' || t.state === 'pending') {
        btns.push(`<button class="btn-sm btn-danger" data-action="cancel" data-id="${esc(t.task_id)}">Cancel</button>`);
    }
    if (t.state === 'running') {
        btns.push(`<button class="btn-sm btn-secondary" data-action="pause" data-id="${esc(t.task_id)}">Pause</button>`);
    }
    if (t.state === 'paused') {
        btns.push(`<button class="btn-sm" data-action="resume" data-id="${esc(t.task_id)}">Resume</button>`);
    }
    return btns.join(' ') || '-';
}

// ── Inference page ───────────────────────────────────────
async function renderInference(main) {
    main.innerHTML = '<div id="inf-content"></div>';

    async function refresh() {
        try {
            const data = await api('GET', '/api/inference');
            renderInferenceContent($('#inf-content'), data);
        } catch (e) {
            $('#inf-content').innerHTML = '<div class="loading">Error loading inference data</div>';
        }
    }

    await refresh();
    state.timers.push(setInterval(refresh, 10000));
}

function renderInferenceContent(el, data) {
    const rp = data.route_preview || {};
    const st = data.stats || {};

    const routeClass = rp.would_route_to === 'cloud' ? 'route-cloud' : 'route-local';
    const reasons = (rp.reason_codes || []).map(r =>
        `<span class="reason-code">${esc(r)}</span>`).join('');

    const metrics = rp.current_metrics || {};

    el.innerHTML = `
        <div class="section-title">Route Preview</div>
        <div class="route-card">
            <div class="route-label">Current routing decision</div>
            <div class="route-value ${routeClass}">${esc(rp.would_route_to || 'unknown')}</div>
            <div class="reason-codes">${reasons}</div>
            <div class="card-detail" style="margin-top:12px">
                Cloud configured: ${rp.cloud_configured ? 'Yes' : 'No'} |
                Local model: ${rp.local_model_available ? 'Yes' : 'No'} |
                Circuit breaker: ${esc(rp.circuit_breaker || 'unknown')}
            </div>
            <div class="card-detail">
                CPU: ${(metrics.cpu_percent || 0).toFixed(1)}% |
                Thermal: ${(metrics.thermal_max_c || 0).toFixed(1)}&deg;C |
                RAM: ${metrics.available_ram_mb || 0} MB |
                Battery: ${metrics.battery_percent || 0}%
            </div>
        </div>

        <div class="section-title">Stats</div>
        <div class="cards">
            <div class="card">
                <div class="card-label">Total Requests</div>
                <div class="card-value">${st.total_requests || 0}</div>
            </div>
            <div class="card">
                <div class="card-label">Local Routes</div>
                <div class="card-value">${st.local_routes || 0}</div>
            </div>
            <div class="card">
                <div class="card-label">Cloud Routes</div>
                <div class="card-value">${st.cloud_routes || 0}</div>
            </div>
            <div class="card">
                <div class="card-label">Failures</div>
                <div class="card-value">${st.failures || 0}</div>
            </div>
            <div class="card">
                <div class="card-label">Cloud Tokens</div>
                <div class="card-value">${st.cloud_tokens_used || 0}</div>
            </div>
            <div class="card">
                <div class="card-label">Circuit Breaker</div>
                <div class="card-value" style="color:${st.circuit_breaker === 'open' ? 'var(--err)' : 'var(--ok)'}">${esc(st.circuit_breaker || 'closed')}</div>
            </div>
        </div>
    `;
}

// ── Policies page ────────────────────────────────────────
async function renderPolicies(main) {
    main.innerHTML = `
        <div class="section-title">Policy Rules <button id="pol-reload" class="btn-sm btn-secondary" style="margin-left:8px">Reload</button></div>
        <div id="pol-rules"></div>

        <div class="section-title">Dry-Run Evaluator</div>
        <div class="form-row" style="margin-bottom:12px">
            <div class="form-group"><label>Principal</label><input id="pol-principal" placeholder="agent:default"></div>
            <div class="form-group"><label>Capability</label><input id="pol-capability" placeholder="network.egress"></div>
            <div class="form-group"><label>Metadata (JSON)</label>
                <input id="pol-metadata" placeholder='{"purpose":"test"}'>
            </div>
            <button id="pol-eval" class="btn-sm">Evaluate</button>
        </div>
        <div id="pol-result"></div>
    `;

    // Load rules
    async function loadRules() {
        try {
            const rules = await api('GET', '/api/policies');
            renderPolicyRules($('#pol-rules'), Array.isArray(rules) ? rules : []);
        } catch (e) {
            $('#pol-rules').innerHTML = '<div class="loading">Error loading policies</div>';
        }
    }

    await loadRules();

    $('#pol-reload').addEventListener('click', async () => {
        await api('POST', '/api/policies/reload');
        await loadRules();
    });

    $('#pol-eval').addEventListener('click', async () => {
        const principal = $('#pol-principal').value.trim();
        const capability = $('#pol-capability').value.trim();
        let metadata = {};
        try { metadata = JSON.parse($('#pol-metadata').value || '{}'); } catch (e) {}

        const result = await api('POST', '/api/policies/evaluate', {
            principal, capability, metadata,
        });

        const resultEl = $('#pol-result');
        const color = result.action === 'allow' ? 'var(--ok)' :
            result.action === 'deny' ? 'var(--err)' : 'var(--warn)';
        resultEl.innerHTML = `
            <div class="route-card">
                <div class="route-label">Result</div>
                <div class="route-value" style="color:${color}">${esc(result.action || 'unknown')}</div>
                <div class="card-detail">Rule: ${esc(result.rule_name || 'none')} | Reason: ${esc(result.reason || '-')}</div>
            </div>
        `;
    });
}

function renderPolicyRules(el, rules) {
    if (!rules.length) {
        el.innerHTML = '<div class="loading">No rules loaded</div>';
        return;
    }
    el.innerHTML = `<table>
        <thead><tr><th>Name</th><th>Match</th><th>Action</th></tr></thead>
        <tbody>${rules.map(r => `<tr>
            <td>${esc(r.name || '-')}</td>
            <td>${esc(JSON.stringify(r.match || {}))}</td>
            <td><span class="badge badge-${r.action === 'allow' ? 'completed' : r.action === 'deny' ? 'failed' : 'pending'}">${esc(r.action)}</span></td>
        </tr>`).join('')}</tbody>
    </table>`;
}

// ── Audit page ───────────────────────────────────────────
async function renderAudit(main) {
    main.innerHTML = `
        <div class="section-title">Audit Log</div>
        <div class="form-row" style="margin-bottom:12px">
            <div class="form-group"><label>Event Type</label><input id="aud-type" placeholder="all"></div>
            <div class="form-group"><label>Principal</label><input id="aud-principal" placeholder="all"></div>
            <div class="form-group"><label>Limit</label><input id="aud-limit" type="number" value="50"></div>
            <button id="aud-search" class="btn-sm">Search</button>
        </div>
        <div id="aud-results"></div>
    `;

    async function search() {
        const type = $('#aud-type').value.trim();
        const principal = $('#aud-principal').value.trim();
        const limit = $('#aud-limit').value || '50';

        let url = '/api/audit?limit=' + encodeURIComponent(limit);
        if (type) url += '&type=' + encodeURIComponent(type);
        if (principal) url += '&principal=' + encodeURIComponent(principal);

        try {
            const events = await api('GET', url);
            renderAuditResults($('#aud-results'), Array.isArray(events) ? events : []);
        } catch (e) {
            $('#aud-results').innerHTML = '<div class="loading">Error loading audit log</div>';
        }
    }

    $('#aud-search').addEventListener('click', search);
    await search();
}

function renderAuditResults(el, events) {
    if (!events.length) {
        el.innerHTML = '<div class="loading">No audit events</div>';
        return;
    }
    el.innerHTML = `<table>
        <thead><tr><th>Time</th><th>Event</th><th>Source</th><th>Principal</th><th>Detail</th></tr></thead>
        <tbody>${events.map((e, i) => {
            const detail = Object.entries(e)
                .filter(([k]) => !['event', 'source', 'principal', 'timestamp', 'timestamp_iso'].includes(k))
                .map(([k, v]) => esc(k) + ': ' + esc(typeof v === 'object' ? JSON.stringify(v) : String(v)))
                .join(', ');
            return `<tr>
                <td style="white-space:nowrap">${esc(e.timestamp_iso || fmtTime(e.timestamp))}</td>
                <td>${esc(e.event || '-')}</td>
                <td>${esc(e.source || '-')}</td>
                <td>${esc(e.principal || '-')}</td>
                <td><button class="audit-toggle" onclick="this.nextElementSibling.style.display=this.nextElementSibling.style.display==='none'?'block':'none'">show</button><div class="audit-detail" style="display:none">${esc(detail)}</div></td>
            </tr>`;
        }).join('')}</tbody>
    </table>`;
}

// ── Update page ─────────────────────────────────────────
async function renderUpdate(main) {
    main.innerHTML = `
        <div class="section-title">Slot Status <span style="opacity:0.5;font-size:0.8em">(build 2)</span></div>
        <div id="update-slots" class="cards"></div>
        <div class="section-title">Current Status</div>
        <div id="update-status" class="cards"></div>
        <div class="section-title">Install Bundle</div>
        <div class="form-row">
            <input id="update-source" type="text" placeholder="/tmp/bundle.raucb" style="flex:1">
            <button id="update-install-btn">Install</button>
        </div>
        <div style="margin-top:1rem">
            <button id="update-mark-good-btn" class="btn-ok">Mark Good</button>
        </div>
    `;

    async function refresh() {
        await Promise.all([refreshUpdateStatus(), refreshUpdateSlots()]);
    }

    async function refreshUpdateStatus() {
        try {
            const s = await api('GET', '/api/update/status');
            const el = $('#update-status');
            if (s.error) {
                el.innerHTML = `<div class="card"><div class="card-label">Error</div><div class="card-value">${esc(s.error)}</div></div>`;
                return;
            }
            el.innerHTML = `
                <div class="card"><div class="card-label">BOOTED SLOT</div><div class="card-value">${esc(s.booted_slot || 'unknown')}</div></div>
                <div class="card"><div class="card-label">OPERATION</div><div class="card-value">${esc(s.operation || 'idle')}</div></div>
                ${s.installing ? `<div class="card"><div class="card-label">PROGRESS</div><div class="card-value">${s.progress || 0}%</div><div class="bar"><div class="bar-fill bar-ok" style="width:${s.progress || 0}%"></div></div><div class="card-sub">${esc(s.progress_message || '')}</div></div>` : ''}
                ${s.last_error ? `<div class="card"><div class="card-label">LAST ERROR</div><div class="card-value" style="color:var(--err)">${esc(s.last_error)}</div></div>` : ''}
            `;
        } catch (e) {
            $('#update-status').innerHTML = `<div class="card"><div class="card-label">Error</div><div class="card-value">${esc(String(e))}</div></div>`;
        }
    }

    async function refreshUpdateSlots() {
        try {
            const slots = await api('GET', '/api/update/slots');
            const el = $('#update-slots');
            if (slots.error) {
                el.innerHTML = `<div class="card"><div class="card-label">Error</div><div class="card-value">${esc(slots.error)}</div></div>`;
                return;
            }
            if (!Array.isArray(slots)) {
                el.innerHTML = '<div class="card"><div class="card-label">No slot data</div></div>';
                return;
            }
            el.innerHTML = slots.map(s => {
                const bootStatus = s['boot-status'] || s.state || '';
                const isBooted = s.booted === 'true' || s.booted === '1';
                const dot = isBooted ? '<span style="color:var(--ok)">&#9679;</span>' : '<span style="color:var(--muted)">&#9675;</span>';
                return `<div class="card">
                    <div class="card-label">${dot} ${esc(s.name || 'unknown')}</div>
                    <div class="card-value">${esc(bootStatus)}</div>
                    <div class="card-sub">
                        ${s.installed ? 'Installed: ' + esc(s['installed.timestamp'] || s.installed || '') + '<br>' : ''}
                        ${s.sha256 ? 'SHA256: ' + esc(s.sha256.substring(0, 16)) + '...' : ''}
                    </div>
                </div>`;
            }).join('');
        } catch (e) {
            $('#update-slots').innerHTML = `<div class="card"><div class="card-label">Error</div><div class="card-value">${esc(String(e))}</div></div>`;
        }
    }

    // Install button
    $('#update-install-btn').addEventListener('click', async () => {
        const source = $('#update-source').value.trim();
        if (!source) return;
        const btn = $('#update-install-btn');
        btn.disabled = true;
        btn.textContent = 'Installing...';
        try {
            const r = await api('POST', '/api/update/install', { source });
            if (r.error) alert('Install error: ' + r.error);
        } catch (e) {
            alert('Install failed: ' + e);
        }
        btn.disabled = false;
        btn.textContent = 'Install';
        refresh();
    });

    // Mark good button
    $('#update-mark-good-btn').addEventListener('click', async () => {
        const btn = $('#update-mark-good-btn');
        btn.disabled = true;
        try {
            const r = await api('POST', '/api/update/mark-good');
            if (r.error) alert('Mark good error: ' + r.error);
        } catch (e) {
            alert('Mark good failed: ' + e);
        }
        btn.disabled = false;
        refresh();
    });

    await refresh();
    state.timers.push(setInterval(refresh, 5000));
}
