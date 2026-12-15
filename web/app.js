// WebSocket connection
let ws = null;

// Session management
let sessionId = localStorage.getItem('meddata_session_id') || null;
let isProcessing = false;
let liveStepState = [];
let liveStatus = '';
let liveStartedAt = null;
let liveTimer = null;
let attachedFile = null;
// Sidebar state
let activePatientId = null;
let activeConversationId = null;
let patients = [];
let sidebarOpen = true;

// Insights panel state
let insightsOpen = false;
let patientPins = {};    // patient_id -> [{pin_id, citation}]
let patientReviews = {};  // patient_id -> {"agent|web_path": {"0": true, ...}}
let modalCitation = null; // citation currently shown in modal
let currentModalPin = null; // full pin object for modal (or null if not pinned)
let lastUserQuery = '';     // last query text for pin provenance
let patientTimeline = null; // {lanes, range} for the open case
let timelineCited = new Set(); // dates the latest answer's citations rest on
let lastAnswerCitations = [];  // citations of the answer rendered last

// DOM elements
const chatContainer = document.getElementById('chat-container');
const connectionStatus = document.getElementById('connection-status');
const connectionText = document.getElementById('connection-text');
const sendBtn = document.getElementById('send-btn');
const clearBtn = document.getElementById('clear-btn');
const exportAuditBtn = document.getElementById('export-audit-btn');
const messageInput = document.getElementById('message-input');
const attachBtn = document.getElementById('attach-btn');
const fileInput = document.getElementById('file-input');
const fileAttachment = document.getElementById('file-attachment');
const fileName = document.getElementById('file-name');
const fileRemove = document.getElementById('file-remove');
const citationPopup = document.getElementById('citation-popup');
const sidebarEl = document.getElementById('sidebar');
const sidebarContent = document.getElementById('sidebar-content');
const sidebarToggle = document.getElementById('sidebar-toggle');
const activePatientLabel = document.getElementById('active-patient-label');
const insightsPanel = document.getElementById('insights-panel');
const insightsContent = document.getElementById('insights-content');
const insightsToggle = document.getElementById('insights-toggle');
const modalPin = document.getElementById('modal-pin');
const modalAnnotationText = document.getElementById('modal-annotation-text');
const modalAnnotationTags = document.getElementById('modal-annotation-tags');
const modalFooter = document.getElementById('modal-footer');

// ─── Sidebar: Load Patients ─────────────────────────────────
function dicomRecord(citation) {
    const record = citation && citation.dicom;
    return record && typeof record === 'object' ? record : null;
}

function dicomPreviews(citation) {
    const record = dicomRecord(citation);
    return record && Array.isArray(record.previews) ? record.previews : [];
}

function dicomPreviewSrc(citation, preview) {
    const params = new URLSearchParams();
    params.set('web_path', (preview && preview.web_path) || citation.web_path);
    if (preview) {
        if (preview.slice_index != null) params.set('slice_index', String(preview.slice_index));
        if (preview.window) params.set('window', preview.window);
        if (preview.overlay) params.set('overlay', 'true');
        if (preview.roi) params.set('roi', preview.roi);
    }
    return APP_BASE + '/api/dicom/preview?' + params.toString();
}

function dicomCaption(preview) {
    if (!preview) return '';
    const parts = [];
    if (preview.slice_index != null) {
        const count = preview.n_slices != null ? ` of ${preview.n_slices}` : '';
        parts.push(`slice ${preview.slice_index}${count}`);
    }
    if (preview.window) parts.push(preview.window);
    if (preview.roi) parts.push(preview.roi);
    else if (preview.overlay) parts.push('overlay');
    return parts.join(' · ');
}

function dicomValue(value) {
    if (Array.isArray(value)) return value.map(item => dicomValue(item)).join(', ');
    if (value && typeof value === 'object') return JSON.stringify(value);
    return String(value);
}

const DICOM_META_LABELS = {
    Modality: 'Modality',
    SeriesDescription: 'Series',
    BodyPartExamined: 'Body part',
    StudyDescription: 'Study',
    ProtocolName: 'Protocol',
    series_kind: 'Kind',
    instance_count: 'Images',
    ImageType: 'Image type',
    roi_names: 'Structures',
    structure_set_label: 'Structure set',
    NumROIs: 'ROIs',
    RTPlanLabel: 'Plan',
    RTPlanName: 'Plan name',
    DoseType: 'Dose type',
    DoseUnits: 'Dose units',
    DoseSummationType: 'Dose sum',
    PatientID: 'Patient',
    StudyInstanceUID: 'Study UID',
    SeriesInstanceUID: 'Series UID',
    FrameOfReferenceUID: 'Frame of reference',
    ReferencedSeriesUID: 'Referenced series',
    child_series_ids: 'Child series',
    child_modalities: 'Child modalities',
    z_first_mm: 'Z first',
    z_last_mm: 'Z last',
    z_span_mm: 'Z span',
    z_superior_mm: 'Z superior',
    suggested_slice_index: 'Suggested slice',
    preferred_roi: 'Preferred structure',
};

const DICOM_CARD_KEYS = [
    'Modality',
    'SeriesDescription',
    'StudyDescription',
    'BodyPartExamined',
    'instance_count',
    'roi_names',
    'RTPlanLabel',
    'DoseType',
    'DoseUnits',
];

const DICOM_ID_KEYS = [
    'PatientID',
    'StudyInstanceUID',
    'SeriesInstanceUID',
    'FrameOfReferenceUID',
    'ReferencedSeriesUID',
    'child_series_ids',
    'child_modalities',
];

function dicomMetaPresent(metadata, key) {
    const value = metadata[key];
    if (value == null || value === '') return false;
    return !(Array.isArray(value) && value.length === 0);
}

function dicomCitedFields(citation, metadata) {
    if (!Array.isArray(citation.fields)) return [];
    return citation.fields.filter(key => typeof key === 'string' && dicomMetaPresent(metadata, key));
}

function renderDicomMetaRows(metadata, keys, cited) {
    const citedSet = new Set(cited);
    const idSet = new Set(DICOM_ID_KEYS);
    return `<dl class="dicom-meta">${keys.map(key => {
        const rowClass = citedSet.has(key) ? ' class="dicom-meta-cited"' : '';
        const valueClass = idSet.has(key) ? ' class="dicom-meta-id"' : '';
        return `<div${rowClass}>`
            + `<dt>${escapeHtml(DICOM_META_LABELS[key] || key)}</dt>`
            + `<dd${valueClass}>${escapeHtml(dicomValue(metadata[key]))}</dd></div>`;
    }).join('')}</dl>`;
}

function renderDicomMeta(citation, scope) {
    const metadata = dicomRecord(citation)?.metadata;
    if (!metadata) return '';
    const cited = dicomCitedFields(citation, metadata);
    if (scope === 'card') {
        const keys = cited.length
            ? cited
            : DICOM_CARD_KEYS.filter(key => dicomMetaPresent(metadata, key));
        return keys.length ? renderDicomMetaRows(metadata, keys, cited) : '';
    }
    const idSet = new Set(DICOM_ID_KEYS);
    const rest = Object.keys(metadata).filter(key =>
        !idSet.has(key) && dicomMetaPresent(metadata, key) && !DICOM_CARD_KEYS.includes(key)
    );
    const clinical = [
        ...DICOM_CARD_KEYS.filter(key => dicomMetaPresent(metadata, key)),
        ...rest,
    ];
    const ids = DICOM_ID_KEYS.filter(key => dicomMetaPresent(metadata, key));
    const clinicalHTML = clinical.length ? renderDicomMetaRows(metadata, clinical, cited) : '';
    const idHTML = ids.length
        ? `<div class="dicom-meta-group">Identifiers</div>${renderDicomMetaRows(metadata, ids, cited)}`
        : '';
    const body = clinicalHTML + idHTML;
    return body ? `<div class="dicom-meta-sheet">${body}</div>` : '';
}

// The user's own name for a patient goes before one the model found in the files.
function useGivenName(patient) {
    const row = openProjectPatient();
    if (row) patient.name = row.name;
    return patient;
}

async function loadPatients() {
    try {
        const res = await fetch(APP_BASE + '/api/patients');
        patients = await res.json();
        patients.forEach(useGivenName);
        renderPatientList();

        // Auto-expand the requested patient, or the first case returned by the server.
        const urlPatientId = new URLSearchParams(window.location.search).get('patient') || patients[0]?.id;
        const targetPatient = document.querySelector(`.sidebar-patient[data-patient-id="${urlPatientId}"]`)
            || document.querySelector('.sidebar-patient[data-patient-id]');
        if (targetPatient) {
            await togglePatient(targetPatient);
            const firstConvo = targetPatient.querySelector('.conversation-item');
            if (firstConvo) {
                await switchConversation(firstConvo.dataset.patientId, firstConvo.dataset.sessionId);
            } else {
                // Without one, a question would go out under the session of the
                // patient opened before, and its chat would belong to nobody.
                await createNewConversation(targetPatient.dataset.patientId);
            }
        }
    } catch (e) {
        console.error('Failed to load patients:', e);
        renderPatientList();  // the other patients can still be opened
    }
}

// ─── Patient Tooltip ────────────────────────────────────────
const patientTooltip = document.createElement('div');
patientTooltip.className = 'patient-tooltip';
document.body.appendChild(patientTooltip);
const patientDataMap = {};  // id -> full patient object
let patientTooltipShowTimer = null;
let patientTooltipHideTimer = null;

function formatShortDate(iso) {
    const d = new Date(iso + 'T00:00:00');
    const months = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
    const now = new Date();
    const month = months[d.getMonth()];
    const day = d.getDate();
    return d.getFullYear() === now.getFullYear() ? `${month} ${day}` : `${month} ${day}, ${d.getFullYear()}`;
}

function formatMessageTime(iso) {
    const d = new Date(iso);
    let h = d.getHours();
    const m = d.getMinutes().toString().padStart(2, '0');
    const ampm = h >= 12 ? 'PM' : 'AM';
    h = h % 12 || 12;
    return `${h}:${m} ${ampm}`;
}

function showPatientTooltip(headerEl, patient) {
    clearTimeout(patientTooltipHideTimer);
    patientTooltipShowTimer = setTimeout(() => {
        // Build content
        const conditionsHTML = patient.conditions.length
            ? patient.conditions.map(c => `<span class="patient-tooltip-chip">${escapeHtml(c)}</span>`).join('')
            : '<span class="patient-tooltip-none">None recorded</span>';
        const allergiesHTML = patient.allergies.length
            ? patient.allergies.map(a => `<span class="patient-tooltip-chip allergy">${escapeHtml(a)}</span>`).join('')
            : '<span class="patient-tooltip-none">No known allergies</span>';
        const modsHTML = patient.modalities.map(m => {
            const dateStr = m.date ? formatShortDate(m.date) : '';
            return `<span class="patient-tooltip-mod">${escapeHtml(m.label)}${dateStr ? `<span class="patient-tooltip-mod-date">${dateStr}</span>` : ''}</span>`;
        }).join('');

        patientTooltip.innerHTML = `
            <div class="patient-tooltip-header">
                <span class="patient-tooltip-name">${escapeHtml(patient.name)}</span>
                <span class="patient-tooltip-demo">${escapeHtml([patient.age, patient.sex, patient.blood_type].filter(Boolean).join(' · '))}</span>
            </div>
            <div class="patient-tooltip-section">
                <span class="patient-tooltip-label">Conditions</span>
                <div class="patient-tooltip-chips">${conditionsHTML}</div>
            </div>
            <div class="patient-tooltip-section">
                <span class="patient-tooltip-label">Allergies</span>
                <div class="patient-tooltip-chips">${allergiesHTML}</div>
            </div>
            ${modsHTML ? `<div class="patient-tooltip-section">
                <span class="patient-tooltip-label">Data</span>
                <div class="patient-tooltip-modalities">${modsHTML}</div>
            </div>` : ''}
        `;

        // Position to right of sidebar
        const rect = headerEl.getBoundingClientRect();
        const sidebarRect = sidebarEl.getBoundingClientRect();
        let top = rect.top;
        let left = sidebarRect.right + 8;

        // Ensure it doesn't overflow the bottom of the viewport
        patientTooltip.classList.add('visible');
        const tooltipHeight = patientTooltip.offsetHeight;
        if (top + tooltipHeight > window.innerHeight - 12) {
            top = window.innerHeight - tooltipHeight - 12;
        }
        if (top < 12) top = 12;

        patientTooltip.style.top = top + 'px';
        patientTooltip.style.left = left + 'px';
    }, 200);
}

function hidePatientTooltip() {
    clearTimeout(patientTooltipShowTimer);
    patientTooltipHideTimer = setTimeout(() => {
        patientTooltip.classList.remove('visible');
    }, 150);
}

// The open case among the project's patients, or on its own without a project.
function renderPatientList() {
    sidebarContent.innerHTML = '';

    if (!projectPatients) {
        patients.forEach(p => sidebarContent.appendChild(openPatientElement(p)));
        return;
    }

    projectPatients.forEach(row => {
        const isOpen = row.id === openProjectId && patients.length > 0;
        const element = isOpen ? openPatientElement(patients[0]) : closedPatientElement(row);
        if (isOpen) addEditButton(element.querySelector('.sidebar-patient-header'), row);
        sidebarContent.appendChild(element);
    });
}

function openPatientElement(p) {
    patientDataMap[p.id] = p;
    const div = document.createElement('div');
    div.className = 'sidebar-patient';
    div.dataset.patientId = p.id;
    div.dataset.patientName = p.name;

    div.innerHTML = `
        <div class="sidebar-patient-header">
            <span class="sidebar-patient-arrow">▶</span>
            <span class="sidebar-patient-name">${escapeHtml(p.name)}</span>
            <span class="sidebar-patient-meta">${escapeHtml(patientMeta(p))}</span>
        </div>
        <div class="sidebar-patient-body">
            <div class="conversation-list"></div>
            <button class="btn-new-conversation" data-patient-id="${p.id}">+ New</button>
        </div>
    `;

    // Tooltip hover handlers
    const header = div.querySelector('.sidebar-patient-header');
    header.addEventListener('mouseenter', () => showPatientTooltip(header, patientDataMap[p.id]));
    header.addEventListener('mouseleave', hidePatientTooltip);

    return div;
}

function patientMeta(p) {
    return [p.age, p.sex].filter(Boolean).join(', ');
}

// The server pushes the card again once the agent has read the files.
function updatePatient(p) {
    patients = patients.map(existing => existing.id === p.id ? p : existing);
    patientDataMap[p.id] = p;

    const div = document.querySelector(`.sidebar-patient[data-patient-id="${CSS.escape(p.id)}"]`);
    if (!div) return;

    div.dataset.patientName = p.name;
    div.querySelector('.sidebar-patient-name').textContent = p.name;
    div.querySelector('.sidebar-patient-meta').textContent = patientMeta(p);

    if (activePatientId === p.id) {
        activePatientLabel.textContent = `— ${p.name}`;
    }
}

// Keep tooltip open when hovering over it
patientTooltip.addEventListener('mouseenter', () => clearTimeout(patientTooltipHideTimer));
patientTooltip.addEventListener('mouseleave', hidePatientTooltip);

// ─── Sidebar: Toggle ────────────────────────────────────────
function toggleSidebar() {
    sidebarOpen = !sidebarOpen;
    sidebarEl.classList.toggle('collapsed', !sidebarOpen);
}

// ─── Insights Panel ─────────────────────────────────────────
function toggleInsights() {
    insightsOpen = !insightsOpen;
    insightsPanel.classList.toggle('collapsed', !insightsOpen);
}

async function fetchPins(patientId) {
    try {
        const res = await fetch(`${APP_BASE}/api/patients/${patientId}/pins`);
        patientPins[patientId] = await res.json();
    } catch (e) {
        console.error('Failed to fetch pins:', e);
        patientPins[patientId] = [];
    }
}

async function fetchReviews(patientId) {
    try {
        const res = await fetch(`${APP_BASE}/api/patients/${patientId}/reviews`);
        if (res.ok) patientReviews[patientId] = await res.json();
        else patientReviews[patientId] = {};
    } catch (e) {
        console.error('Failed to fetch reviews:', e);
        patientReviews[patientId] = {};
    }
}

async function addPin(patientId, pinData) {
    try {
        const body = { ...pinData };
        if (body.type === 'citation') body.query = lastUserQuery;
        await fetch(`${APP_BASE}/api/patients/${patientId}/pins`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });
        await fetchPins(patientId);
        renderInsightsPanel();
        highlightPinnedText();
    } catch (e) {
        console.error('Failed to add pin:', e);
    }
}

async function removePin(patientId, pinId) {
    try {
        await fetch(`${APP_BASE}/api/patients/${patientId}/pins/${pinId}`, { method: 'DELETE' });
        await fetchPins(patientId);
        renderInsightsPanel();
        highlightPinnedText();
    } catch (e) {
        console.error('Failed to remove pin:', e);
    }
}

function isPinned(patientId, citation) {
    return !!findPinId(patientId, citation);
}

function findPinId(patientId, citation) {
    const pins = patientPins[patientId] || [];
    const match = pins.find(p =>
        p.type !== 'text' && p.citation &&
        p.citation.agent === citation.agent && p.citation.web_path === citation.web_path
    );
    return match ? match.pin_id : null;
}

function isTextPinned(patientId, text) {
    return !!findTextPinId(patientId, text);
}

function findTextPinId(patientId, text) {
    const pins = patientPins[patientId] || [];
    const match = pins.find(p => p.type === 'text' && p.text === text);
    return match ? match.pin_id : null;
}

// Update citation badges in chat to reflect review status
function updateCitationBadgeStates() {
    if (!activePatientId) return;
    const reviews = patientReviews[activePatientId] || {};
    chatContainer.querySelectorAll('.citation').forEach(badge => {
        badge.classList.remove('citation-review-none', 'citation-review-partial', 'citation-review-complete', 'citation-has-conflict');
        try {
            const citation = JSON.parse(decodeURIComponent(badge.dataset.citation));
            const key = citation.agent + '|' + citation.web_path;
            const items = parseSummaryToChecklist(citation.summary);
            const total = items ? items.length : 0;
            const state = reviews[key] || {};
            const checked = items ? items.filter((_, i) => state[String(i)]).length : 0;

            if (total > 0) {
                if (checked === 0) {
                    badge.classList.add('citation-review-none');
                } else if (checked >= total) {
                    badge.classList.add('citation-review-complete');
                } else {
                    badge.classList.add('citation-review-partial');
                }
            }
            if (citationHasDiscrepancy(citation)) {
                badge.classList.add('citation-has-conflict');
            }
        } catch (e) { /* skip malformed */ }
    });
}

function buildPinPreview(citation) {
    const record = dicomRecord(citation);
    if (record) {
        const preview = dicomPreviews(citation).at(-1);
        if (preview) {
            return `<div class="pinned-card-preview"><img class="dicom-preview" src="${dicomPreviewSrc(citation, preview)}" alt=""></div>`;
        }
        const metadata = record.metadata || {};
        const modality = metadata.Modality || 'DICOM';
        const series = metadata.SeriesDescription || metadata.structure_set_label || '';
        if (!series) {
            return `<div class="pinned-card-preview"><span class="pinned-card-preview-label">${escapeHtml(String(modality))}</span></div>`;
        }
        return `<div class="pinned-card-preview pinned-dicom-meta">`
            + `<span class="pinned-dicom-modality">${escapeHtml(String(modality))}</span>`
            + `<span class="pinned-dicom-series">${escapeHtml(String(series))}</span>`
            + `</div>`;
    }
    const type = getCitationType(citation.file);
    if (type === 'image') {
        const isSvg = citation.file.endsWith('.svg');
        return `<div class="pinned-card-preview"><img src="${APP_BASE}${citation.web_path}" alt="" style="${isSvg ? 'background:#f8f5f0;object-fit:contain;' : ''}"></div>`;
    }
    const typeLabels = { video: 'Video', audio: 'Audio', csv: 'Table', text: 'Text' };
    const label = typeLabels[type] || 'Data';
    return `<div class="pinned-card-preview"><span class="pinned-card-preview-label">${label}</span></div>`;
}

function buildPinSummaryHTML(summary) {
    const items = parseSummaryToChecklist(summary);
    if (!items) return escapeHtml(summary);
    const maxShow = 2;
    const shown = items.slice(0, maxShow);
    const remaining = items.length - maxShow;
    return '<ul class="pin-summary-list">'
        + shown.map(s => `<li>${escapeHtml(s)}</li>`).join('')
        + (remaining > 0 ? `<li class="pin-summary-more">${remaining} more</li>` : '')
        + '</ul>';
}

function renderInsightsPanel() {
    const pins = (activePatientId && patientPins[activePatientId]) || [];
    if (pins.length === 0) {
        insightsContent.innerHTML = '<div class="empty-state"><div class="empty-state-icon">&#x1F4CC;</div><div class="empty-state-text">No pinned citations</div></div>';
        return;
    }
    insightsContent.innerHTML = '';
    pins.forEach(p => {
        const card = document.createElement('div');
        card.className = 'pinned-card';
        card.dataset.pinId = p.pin_id;

        if (p.type === 'text') {
            card.dataset.pinType = 'text';
            card.dataset.text = p.text;
            card.dataset.source = p.source || '';
            const maxLen = 120;
            const truncated = p.text.length > maxLen
                ? escapeHtml(p.text.slice(0, maxLen)) + '<span class="pinned-text-more">\u2026more</span>'
                : escapeHtml(p.text);
            card.innerHTML = `
                <div class="pinned-card-agent">Pinned Text</div>
                <div class="pinned-card-summary">${truncated}</div>
                ${p.source ? `<span class="pinned-card-source" data-session-id="${escapeHtml(p.source)}" title="Go to source">View in chat &#x2192;</span>` : ''}
                <button class="btn-unpin" title="Unpin">&times;</button>
            `;
        } else {
            card.dataset.pinType = 'citation';
            card.dataset.citation = JSON.stringify(p.citation);
            card.dataset.source = p.source || '';
            const agentLabel = citationLabel(agentCardLabels, p.citation.agent, p.citation);
            const previewHTML = buildPinPreview(p.citation);
            const annotationText = p.annotations && p.annotations.text ? p.annotations.text : '';
            const annotationTags = p.annotations && p.annotations.tags && p.annotations.tags.length > 0 ? p.annotations.tags : [];
            const reviewKey = p.citation.agent + '|' + p.citation.web_path;
            const reviews = patientReviews[activePatientId] || {};
            const items = parseSummaryToChecklist(p.citation.summary);
            let progressHTML = '';
            if (items) {
                const state = reviews[reviewKey] || {};
                const checked = items.filter((_, i) => state[String(i)]).length;
                const total = items.length;
                const pct = Math.round((checked / total) * 100);
                const cls = checked === 0 ? 'review-none' : checked >= total ? 'review-complete' : 'review-partial';
                progressHTML = `<div class="pinned-card-progress ${cls}">
                    <div class="progress-track"><div class="progress-fill" style="width:${pct}%"></div></div>
                    <span class="progress-label">${checked}/${total}</span>
                </div>`;
            }
            card.innerHTML = `
                <div class="pinned-card-agent">${escapeHtml(agentLabel)}</div>
                ${previewHTML}
                <div class="pinned-card-summary">${buildPinSummaryHTML(p.citation.summary)}</div>
                ${annotationText ? `<div class="pinned-card-annotation">${escapeHtml(annotationText.slice(0, 60))}${annotationText.length > 60 ? '…' : ''}</div>` : ''}
                ${annotationTags.length > 0 ? `<div class="pinned-card-tags">${annotationTags.map(t => `<span class="pinned-card-tag">${escapeHtml(t)}</span>`).join('')}</div>` : ''}
                ${progressHTML}
                ${p.source ? `<span class="pinned-card-source" data-session-id="${escapeHtml(p.source)}" title="Go to source">View in chat &#x2192;</span>` : ''}
                <button class="btn-unpin" title="Unpin">&times;</button>
            `;
        }
        insightsContent.appendChild(card);
    });
}

// Insights panel event delegation
insightsContent.addEventListener('click', (e) => {
    // Unpin button
    const unpinBtn = e.target.closest('.btn-unpin');
    if (unpinBtn) {
        e.stopPropagation();
        const card = unpinBtn.closest('.pinned-card');
        if (card && activePatientId) {
            removePin(activePatientId, card.dataset.pinId);
        }
        return;
    }

    // Source link click → navigate to conversation
    const sourceLink = e.target.closest('.pinned-card-source');
    if (sourceLink) {
        e.stopPropagation();
        const sid = sourceLink.dataset.sessionId;
        const card = sourceLink.closest('.pinned-card');
        const text = card ? card.dataset.text : '';
        if (sid && activePatientId) {
            switchConversation(activePatientId, sid).then(() => {
                if (text) scrollToTextInChat(text);
                else if (card && card.dataset.pinType === 'citation') {
                    try { scrollToCitationInChat(JSON.parse(card.dataset.citation)); } catch (e) {}
                }
            });
        }
        return;
    }

    // Preview click → open citation modal
    const preview = e.target.closest('.pinned-card-preview');
    if (preview) {
        e.stopPropagation();
        const card = preview.closest('.pinned-card');
        if (card && card.dataset.pinType === 'citation') {
            const citation = JSON.parse(card.dataset.citation);
            const pinId = card.dataset.pinId;
            const pin = (patientPins[activePatientId] || []).find(p => p.pin_id === pinId) || null;
            openCitationModal(citation, pin);
        }
        return;
    }

    // Card click → navigate to source conversation
    const card = e.target.closest('.pinned-card');
    if (card) {
        const sid = card.dataset.source;
        if (card.dataset.pinType === 'text') {
            const text = card.dataset.text;
            if (sid && activePatientId) {
                switchConversation(activePatientId, sid).then(() => {
                    scrollToTextInChat(text);
                });
            }
        } else if (card.dataset.pinType === 'citation') {
            if (sid && activePatientId) {
                switchConversation(activePatientId, sid).then(() => {
                    try { scrollToCitationInChat(JSON.parse(card.dataset.citation)); } catch (e) {}
                });
            }
        }
    }
});

insightsToggle.addEventListener('click', toggleInsights);

// ─── Sidebar: Expand / Collapse Patient ─────────────────────
async function togglePatient(patientEl) {
    const wasExpanded = patientEl.classList.contains('expanded');

    if (wasExpanded) {
        patientEl.classList.remove('expanded');
    } else {
        patientEl.classList.add('expanded');
        // Load conversations for this patient
        const pid = patientEl.dataset.patientId;
        await loadConversations(pid, patientEl);
    }
}

async function loadConversations(patientId, patientEl) {
    try {
        const res = await fetch(`${APP_BASE}/api/patients/${patientId}/conversations`);
        const convos = await res.json();
        const listEl = patientEl.querySelector('.conversation-list');
        listEl.innerHTML = '';
        convos.forEach(c => {
            const item = document.createElement('div');
            item.className = 'conversation-item';
            if (c.session_id === activeConversationId) {
                item.classList.add('active');
            }
            item.dataset.sessionId = c.session_id;
            item.dataset.patientId = patientId;
            item.textContent = c.preview || 'New conversation';
            listEl.appendChild(item);
        });
    } catch (e) {
        console.error('Failed to load conversations:', e);
    }
}

// ─── Sidebar: Switch Conversation ───────────────────────────
async function switchConversation(patientId, sid) {
    const changingPatient = activePatientId !== patientId;
    activePatientId = patientId;
    activeConversationId = sid;
    sessionId = sid;
    localStorage.setItem('meddata_session_id', sid);

    // Update active patient label with name
    const patientEl = document.querySelector(`.sidebar-patient[data-patient-id="${patientId}"]`);
    const patientName = patientEl ? patientEl.dataset.patientName : patientId;
    activePatientLabel.textContent = `— ${patientName}`;

    // Highlight active conversation in sidebar
    document.querySelectorAll('.conversation-item').forEach(el => {
        el.classList.toggle('active', el.dataset.sessionId === sid);
    });

    // Only re-fetch pins when switching to a different patient;
    // within the same patient the local cache is authoritative and
    // a fresh fetch would race with any in-flight PATCH requests.
    if (changingPatient) {
        await Promise.all([fetchPins(patientId), fetchReviews(patientId)]);
    }
    if (changingPatient || !patientTimeline) loadTimeline(patientId);
    renderInsightsPanel();

    // Clear chat and load history
    chatContainer.innerHTML = '';
    let waiting = false;
    let live = null;
    try {
        const res = await fetch(`${APP_BASE}/api/session/${sid}`);
        const data = await res.json();
        if (data.status === 'success' && data.history) {
            data.history.forEach(msg => {
                addChatMessage(msg.role, msg.content, msg.timestamp, msg.steps, msg.duration_ms, msg.uncited);
            });
            waiting = !!data.processing;
            live = data;
        }
    } catch (e) {
        console.error('Failed to load session:', e);
    }
    setProcessing(waiting);
    if (waiting && live) renderLiveSteps(live.steps || [], live.activity, live.elapsed_ms);
    highlightPinnedText();
    updateCitationBadgeStates();
    markTimeline(lastAnswerCitations);
}

// ─── Patient timeline ───────────────────────────────────────
const timelineStrip = document.getElementById('timeline-strip');

async function loadTimeline(patientId) {
    patientTimeline = null;
    try {
        const res = await fetch(`${APP_BASE}/api/patients/${encodeURIComponent(patientId)}/timeline`);
        if (res.ok) patientTimeline = await res.json();
    } catch (e) {
        console.error('Failed to load timeline:', e);
    }
    renderTimeline();
}

function renderTimeline() {
    if (!timelineStrip) return;
    const html = MedEvidence.timelineHTML(patientTimeline, timelineCited);
    timelineStrip.hidden = !html;
    if (!html) return;
    const open = timelineStrip.dataset.closed !== 'true';
    timelineStrip.innerHTML = `<details class="tl"${open ? ' open' : ''}>`
        + `<summary><span class="tl-title">Timeline</span><span class="tl-range">${escapeHtml(patientTimeline.range[0])} to ${escapeHtml(patientTimeline.range[1])}</span>`
        + `<span class="tl-legend">${timelineCited.size ? '<span class="tl-mark tl-mark-cited"></span> cited in the latest answer' : ''}</span></summary>${html}</details>`;
    timelineStrip.querySelector('details').addEventListener('toggle', (e) => {
        timelineStrip.dataset.closed = e.target.open ? 'false' : 'true';
    });
}

// Mark the dates the latest answer's citations rest on.
function markTimeline(citations) {
    timelineCited = MedEvidence.citedDates(citations || []);
    renderTimeline();
}

// A mark opens its file: a note as text, a table at that row.
if (timelineStrip) {
    timelineStrip.addEventListener('click', (e) => {
        const mark = e.target.closest('.tl-mark');
        if (!mark || !mark.dataset.path) return;
        const path = mark.dataset.path;
        const file = decodeURIComponent(path.split('/').pop());
        const type = getCitationType(file);
        if (type !== 'csv' && type !== 'text') return;
        const citation = { id: 'timeline', kind: 'file', file, web_path: path, summary: mark.title };
        if (type === 'csv' && mark.dataset.row != null) citation.cells = [{ row: Number(mark.dataset.row) }];
        openCitationModal(citation);
    });
}

// ─── Sidebar: Create New Conversation ───────────────────────
async function createNewConversation(patientId) {
    try {
        const res = await fetch(`${APP_BASE}/api/patients/${patientId}/conversations`, { method: 'POST' });
        const data = await res.json();
        // Refresh conversation list
        const patientEl = document.querySelector(`.sidebar-patient[data-patient-id="${patientId}"]`);
        if (patientEl) {
            await loadConversations(patientId, patientEl);
        }
        // Switch to new conversation
        await switchConversation(patientId, data.session_id);
    } catch (e) {
        console.error('Failed to create conversation:', e);
    }
}

// ─── Sidebar: Refresh active patient's conversation list ────
async function refreshSidebarConversations() {
    if (!activePatientId) return;
    const patientEl = document.querySelector(`.sidebar-patient[data-patient-id="${activePatientId}"]`);
    if (patientEl) {
        await loadConversations(activePatientId, patientEl);
    }
}

// ─── Sidebar: Event Delegation ──────────────────────────────
sidebarContent.addEventListener('click', async (e) => {
    // New conversation button
    const newBtn = e.target.closest('.btn-new-conversation');
    if (newBtn) {
        await createNewConversation(newBtn.dataset.patientId);
        return;
    }

    // Conversation item click
    const convoItem = e.target.closest('.conversation-item');
    if (convoItem) {
        await switchConversation(convoItem.dataset.patientId, convoItem.dataset.sessionId);
        return;
    }

    // Patient header click (expand/collapse)
    const header = e.target.closest('.sidebar-patient-header');
    if (header) {
        const patientEl = header.closest('.sidebar-patient');
        // Only the open case has chats to show; the others are links (patients.js).
        if (patientEl.dataset.patientId) await togglePatient(patientEl);
    }
});

sidebarToggle.addEventListener('click', toggleSidebar);

// Connect to WebSocket
function connectWebSocket() {
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const wsUrl = `${protocol}//${window.location.host}${APP_BASE}/ws`;

    ws = new WebSocket(wsUrl);

    ws.onopen = () => {
        console.log('WebSocket connected');
        updateConnectionStatus(true);
        updateSendButton();
        resyncSession();
    };

    ws.onmessage = (event) => {
        const data = JSON.parse(event.data);
        handleWebSocketMessage(data);
    };

    ws.onclose = () => {
        console.log('WebSocket disconnected');
        updateConnectionStatus(false);
        updateSendButton();
        // Attempt to reconnect after 3 seconds
        setTimeout(connectWebSocket, 3000);
    };

    ws.onerror = (error) => {
        console.error('WebSocket error:', error);
    };
}

// Handle WebSocket messages
function handleWebSocketMessage(data) {
    // Skip initial connection messages
    if (data.type === 'system' && data.message === 'Connected to MedDataOS') {
        return;
    }

    if (data.type === 'patient' && data.patient) {
        useGivenName(data.patient);
        updatePatient(data.patient);
        return;
    }

    // Handle assistant messages - show as chat bubble only
    if (data.type === 'assistant') {
        if (data.session_id && data.session_id !== sessionId) {
            return;
        }
        // Already shown by resyncSession.
        if (!isProcessing) {
            return;
        }

        const steps = Array.isArray(data.steps) ? data.steps : [];
        setProcessing(false);
        addChatMessage('assistant', data.message, data.timestamp || new Date().toISOString(), steps, data.duration_ms, data.uncited);
        updateCitationBadgeStates();
        markTimeline(lastAnswerCitations);
        // Refresh sidebar to update conversation preview
        refreshSidebarConversations();
        return;
    }

    // Skip user messages - already shown as chat bubble when sent
    if (data.type === 'user') {
        return;
    }

    if (data.type === 'step') {
        if (!data.session_id || data.session_id !== sessionId || !isProcessing) return;
        upsertLiveStep(data);
        return;
    }

    if (data.type === 'status') {
        if (!data.session_id || data.session_id !== sessionId || !isProcessing) return;
        setLiveStatus(data.label, data.elapsed_ms);
    }
}

// Update connection status UI
function updateConnectionStatus(connected) {
    if (connected) {
        connectionStatus.className = 'status connected';
        connectionText.textContent = 'Connected';
    } else {
        connectionStatus.className = 'status disconnected';
        connectionText.textContent = 'Disconnected';
    }
}

// Update send button state
function updateSendButton() {
    const isConnected = ws && ws.readyState === WebSocket.OPEN;
    const hasMessage = messageInput.value.trim().length > 0;
    sendBtn.disabled = !isConnected || isProcessing || !hasMessage;
    attachBtn.disabled = !isConnected || isProcessing;
    if (exportAuditBtn) {
        exportAuditBtn.disabled = !sessionId;
    }
}

async function exportSessionAudit() {
    if (!sessionId || !exportAuditBtn) return;

    exportAuditBtn.disabled = true;

    try {
        const res = await fetch(`${APP_BASE}/api/session/${encodeURIComponent(sessionId)}/audit`);
        const data = await res.json();

        if (!res.ok || data.status !== 'success') {
            throw new Error(data.message || 'Could not load audit');
        }

        const stamp = new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-');
        const patient = activePatientId || 'patient';
        const payload = {
            exported_at: new Date().toISOString(),
            patient_id: activePatientId,
            session_id: sessionId,
            runs: data.runs || [],
        };
        const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
        const link = document.createElement('a');
        link.href = URL.createObjectURL(blob);
        link.download = `audit-${patient}-${sessionId.slice(0, 8)}-${stamp}.json`;
        link.click();
        URL.revokeObjectURL(link.href);
    } catch (error) {
        console.error('Audit export failed:', error);
        window.alert(error.message || 'Audit export failed');
    } finally {
        updateSendButton();
    }
}

// Handle file selection
function handleFileSelect(event) {
    const file = event.target.files[0];
    if (!file) return;

    // Validate file type
    const fileNameLower = file.name.toLowerCase();
    if (!fileNameLower.endsWith('.csv') && !fileNameLower.endsWith('.xlsx')) {
        alert('Only CSV and Excel (.csv, .xlsx) files are allowed');
        fileInput.value = '';
        return;
    }

    attachedFile = file;
    fileName.textContent = file.name;
    fileAttachment.style.display = 'flex';
}

// Remove attached file
function removeFile() {
    attachedFile = null;
    fileInput.value = '';
    fileAttachment.style.display = 'none';
    fileName.textContent = '';
}

// Citation kind (from the answer schema) → agent id, for a citation that names no agent
const kindAgents = { imaging: 'imaging', note: 'clinical_notes', table: 'structured' };

function citationLabel(labels, agent, citation) {
    if (citation && citation.kind === 'derived') {
        return labels === agentCardLabels ? 'Derived result' : 'Derived';
    }
    if (!agent) {
        if (citation && dicomPreviews(citation).length) return 'Imaging';
        if (citation && dicomRecord(citation)?.metadata) return 'DICOM';
        if (citation && dicomRecord(citation)) return 'Imaging';
        agent = citation && kindAgents[citation.kind];
        if (!agent) return 'Source';
    }
    return labels[agent] || String(agent).replace(/_/g, ' ');
}

function derivedResultText(citation) {
    const result = citation && citation.result;
    if (!result || result.value == null || result.value === '') return '';
    const value = String(result.value);
    return result.unit ? `${value} ${result.unit}` : value;
}

function derivedInputText(item) {
    if (!item || typeof item !== 'object') return '';
    const token = item.cite ? String(item.cite) : '';
    const label = item.label ? String(item.label) : '';
    const detail = item.detail ? String(item.detail) : '';
    const head = [token, label].filter(Boolean).join(' ');
    return detail ? `${head} — ${detail}` : head;
}

function renderDerivedBlock(citation, compact) {
    if (!citation || citation.kind !== 'derived') return '';
    const parts = [];
    const resultText = derivedResultText(citation);
    if (resultText) {
        parts.push(`<div class="derived-result${compact ? ' derived-result-compact' : ''}">${escapeHtml(resultText)}</div>`);
    }
    if (Array.isArray(citation.inputs) && citation.inputs.length) {
        parts.push(
            `<ul class="derived-inputs">${citation.inputs.map(item => `<li>${escapeHtml(derivedInputText(item))}</li>`).join('')}</ul>`
        );
    }
    if (citation.method) {
        parts.push(`<div class="derived-method">${escapeHtml(citation.method)}</div>`);
    }
    if (!compact && citation.detail) {
        parts.push(`<div class="derived-detail">${escapeHtml(citation.detail)}</div>`);
    }
    return parts.length ? `<div class="derived-block">${parts.join('')}</div>` : '';
}

// Agent ID → short display label for citation badges
const agentBadgeLabels = {
    'clinical_notes': 'Notes',
    'imaging':        'Imaging',
    'structured':     'Table',
};

// Agent ID → full display name for citation card header
const agentCardLabels = {
    'clinical_notes': 'Findings from Clinical Notes',
    'imaging':        'Findings from Imaging',
    'structured':     'Findings from Tables',
};

// Agent-specific checklist section headers
const agentFindingsLabel = {
    'clinical_notes': 'Clinical Summary',
    'imaging':        'Imaging Findings',
    'structured':     'Table Findings',
};

// Extract data date for a citation from active patient's data_dates
function getCitationDate(citation) {
    if (!activePatientId || !citation.web_path) return '';
    const patient = patientDataMap[activePatientId];
    if (!patient || !patient.data_dates) return '';
    // web_path like "/multimodal-data/ecg/P0001.svg" → extract "ecg"
    const parts = citation.web_path.split('/');
    const modalityDir = parts.length >= 3 ? parts[2] : '';
    const date = patient.data_dates[modalityDir];
    if (date) return formatShortDate(date);
    const dated = (citation.evidence || []).find(item => item.note_date);
    return dated ? formatShortDate(dated.note_date) : '';
}

// A documented discrepancy between notes
function citationHasDiscrepancy(citation) {
    return notesConflictsToShow(citation).length > 0;
}

// Replace [cite:X] tokens with hoverable <sup> badges
function renderWithCitations(html, citations) {
    const citationMap = {};
    citations.forEach(c => { citationMap[c.id] = c; });

    return html.replace(/\[cite:([^\]]+)\]/g, (match, id) => {
        const citation = citationMap[id];
        if (!citation) return match;
        return citationBadge(citation, id);
    });
}

// One hoverable badge. Its class says what the citation rests on and whether
// that was checked, so an unverified read does not look like a verified one.
function citationBadge(citation, id) {
    const data = encodeURIComponent(JSON.stringify(citation));
    const label = citationLabel(agentBadgeLabels, citation.agent, citation);
    const dateStr = getCitationDate(citation);
    const token = String(citation.cite || citation.id || id || '');
    const basis = MedEvidence.basisInfo(citation);
    const title = basis ? ` title="${escapeHtml(basis.text)}"` : '';
    return `<span class="citation-group"><sup class="citation${MedEvidence.basisClass(citation)}" data-citation="${data}"${title}>${escapeHtml(label)}<span class="citation-token">${escapeHtml(token)}</span></sup>${dateStr ? `<span class="citation-date">${dateStr}</span>` : ''}</span>`;
}

// A real suffix such as .txt. A DICOM folder like "Neck 2.0 CE" has dots but no suffix.
function citationSuffix(file) {
    const name = String(file || '').split('/').pop();
    const dot = name.lastIndexOf('.');
    if (dot <= 0 || dot < name.length - 6) return '';
    return name.slice(dot + 1).toLowerCase();
}

// Derive modality type from file extension. Unknown paths are not text files.
function getCitationType(file) {
    return {
        png: 'image', jpg: 'image', jpeg: 'image', svg: 'image',
        csv: 'csv', txt: 'text', md: 'text', json: 'text',
        mp4: 'video', wav: 'audio',
    }[citationSuffix(file)] || '';
}

// Convert plain text to reflowed HTML paragraphs (collapse hard line-wraps)
function plainTextToHTML(text) {
    return text
        .split(/\n\s*\n/)                          // split on blank lines → paragraphs
        .map(p => p.replace(/\s*\n\s*/g, ' ').trim()) // collapse single newlines
        .filter(Boolean)
        .map(p => `<p>${escapeHtml(p)}</p>`)
        .join('');
}

// ── Clinical notes evidence (verified quotes + documented discrepancies) ──
function hasNotesEvidence(citation) {
    return Array.isArray(citation.evidence) && citation.evidence.length > 0;
}

function evidenceSourceLabel(ev) {
    const date = ev.note_date ? ` \u00B7 ${ev.note_date}` : '';
    const ocr = ev.derived === 'ocr' ? ' \u00B7 OCR' : '';
    return `${ev.label || ev.note_id}${date}${ocr}`;
}

function groupEvidenceByClaim(evidence) {
    const groups = [];
    const byN = {};
    evidence.forEach(ev => {
        const key = ev.n ?? groups.length + 1;
        if (!byN[key]) {
            byN[key] = { n: key, claim: ev.claim, entailment: ev.entailment, items: [] };
            groups.push(byN[key]);
        }
        byN[key].items.push(ev);
    });
    return groups;
}

function renderEvidenceQuote(ev) {
    const url = ev.span_url ? ` data-span-url="${escapeHtml(ev.span_url)}"` : '';
    return `<div class="evidence-quote"${url}>`
        + `<mark>${escapeHtml(ev.quote || '')}</mark>`
        + `<span class="evidence-source">${escapeHtml(evidenceSourceLabel(ev))}</span>`
        + `</div>`;
}

function renderEvidenceCompact(evidence, maxQuotes = 3) {
    const shown = evidence.slice(0, maxQuotes);
    const more = evidence.length - shown.length;
    return `<div class="card-text card-evidence">`
        + shown.map(renderEvidenceQuote).join('')
        + (more > 0 ? `<div class="evidence-more">+${more} more quote${more > 1 ? 's' : ''} \u2014 click to review</div>` : '')
        + `</div>`;
}

function renderEvidenceFull(evidence) {
    return groupEvidenceByClaim(evidence).map(group => {
        const partial = group.entailment === 'partial'
            ? '<span class="evidence-partial">partially verified</span>' : '';
        return `<div class="evidence-claim">`
            + `<div class="evidence-claim-text"><span class="evidence-n">[${escapeHtml(String(group.n))}]</span> ${escapeHtml(group.claim || '')}${partial}</div>`
            + group.items.map(renderEvidenceQuote).join('')
            + `</div>`;
    }).join('');
}

function notesConflictsToShow(citation) {
    return (citation.conflicts || []).filter(c => c.severity !== 'info');
}

function renderNotesConflicts(conflicts, compact = false) {
    if (!conflicts.length) return '';
    const items = conflicts.map(c => {
        const attr = (c.attribute || '').split('.').pop().replace(/_/g, ' ');
        const values = (c.values || []).map(v => {
            const url = v.span_url ? ` data-span-url="${escapeHtml(v.span_url)}"` : '';
            return `<span class="notes-conflict-value"${url}>${escapeHtml(String(v.value ?? ''))}`
                + ` <span class="evidence-source">${escapeHtml(v.note_label || '')}</span></span>`;
        }).join('<span class="notes-conflict-vs">vs</span>');
        const rationale = compact ? '' : `<div class="notes-conflict-rationale">${escapeHtml(c.rationale || '')}</div>`;
        return `<div class="notes-conflict notes-conflict-${escapeHtml(c.severity || 'medium')}">`
            + `<div class="notes-conflict-head">\u26A0 ${escapeHtml(attr)}</div>`
            + `<div class="notes-conflict-values">${values}</div>${rationale}</div>`;
    }).join('');
    return `<div class="notes-conflicts"><div class="notes-conflicts-title">Documented discrepancies</div>${items}</div>`;
}

async function loadNoteSpan(url, container) {
    container.innerHTML = '<div class="modal-loading">Loading\u2026</div>';
    try {
        const res = await fetch(APP_BASE + url);
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || res.statusText);
        const { start, end } = data.highlight;
        const text = data.text;
        const meta = [data.label, data.note_date, data.note_type, data.derived === 'ocr' ? `OCR page ${(data.page_index ?? 0) + 1}` : null]
            .filter(Boolean).map(escapeHtml).join(' \u00B7 ');
        container.innerHTML = `<div class="note-viewer-meta">${meta}</div>`
            + `<div class="note-viewer-text">${data.truncated_before ? '\u2026' : ''}`
            + escapeHtml(text.slice(0, start))
            + `<mark class="note-highlight">${escapeHtml(text.slice(start, end))}</mark>`
            + escapeHtml(text.slice(end))
            + `${data.truncated_after ? '\u2026' : ''}</div>`;
        container.querySelector('.note-highlight')?.scrollIntoView({ block: 'center' });
    } catch (err) {
        container.innerHTML = `<div class="modal-text" style="color: var(--critical);">Could not load source span: ${escapeHtml(String(err.message || err))}</div>`;
    }
}

function renderNotesModalBody(citation, focusSpanUrl = null) {
    const conflicts = notesConflictsToShow(citation);
    modalBody.innerHTML = `<div class="notes-modal">`
        + `<div class="notes-evidence-pane">${renderNotesConflicts(conflicts)}${renderEvidenceFull(citation.evidence)}</div>`
        + `<div class="note-viewer"></div>`
        + `</div>`;
    const viewer = modalBody.querySelector('.note-viewer');
    const select = el => {
        modalBody.querySelectorAll('[data-span-url].active').forEach(x => x.classList.remove('active'));
        el.classList.add('active');
        loadNoteSpan(el.dataset.spanUrl, viewer);
    };
    modalBody.querySelectorAll('[data-span-url]').forEach(el => {
        el.addEventListener('click', () => select(el));
    });
    const spans = [...modalBody.querySelectorAll('[data-span-url]')];
    const initial = (focusSpanUrl && spans.find(el => el.dataset.spanUrl === focusSpanUrl))
        || modalBody.querySelector('.evidence-quote[data-span-url]');
    if (initial) select(initial);
}

// Parse CSV text into an HTML table (first maxRows rows, first maxCols columns)
function csvToHTML(csv, maxRows = 100, maxCols = 5) {
    const lines = csv.trim().split('\n').filter(l => l.trim());
    const allHeaders = lines[0].split(',').map(h => h.trim().replace(/^"|"$/g, ''));
    const headers = allHeaders.slice(0, maxCols);
    const truncated = allHeaders.length > maxCols;

    let html = '<div class="card-table-wrap"><table class="card-table"><thead><tr>';
    headers.forEach(h => html += `<th>${escapeHtml(h)}</th>`);
    if (truncated) html += `<th class="dim">+${allHeaders.length - maxCols}</th>`;
    html += '</tr></thead><tbody>';

    lines.slice(1, maxRows + 1).forEach(line => {
        const cells = line.split(',').map(c => c.trim().replace(/^"|"$/g, ''));
        html += '<tr>';
        cells.slice(0, maxCols).forEach(cell => html += `<td>${escapeHtml(cell)}</td>`);
        if (truncated) html += '<td class="dim">…</td>';
        html += '</tr>';
    });
    html += '</tbody></table></div>';
    return html;
}

// Position popup near anchor, flip up if near bottom of screen
function positionPopup(anchor) {
    const rect = anchor.getBoundingClientRect();
    const h = citationPopup.offsetHeight;
    const top = (window.innerHeight - rect.bottom > h + 12)
        ? rect.bottom + 8
        : rect.top - h - 8;
    citationPopup.style.left = `${Math.min(rect.left, window.innerWidth - 360)}px`;
    citationPopup.style.top = `${Math.max(8, top)}px`;
}

let hideTimeout = null;

async function showCitationPopup(anchor, citation) {
    clearTimeout(hideTimeout);
    citationPopup._citation = citation;

    const type = dicomRecord(citation) ? 'dicom' : getCitationType(citation.file);
    const agentLabel = citationLabel(agentCardLabels, citation.agent, citation);
    const dicomPreview = type === 'dicom' ? dicomPreviews(citation).at(-1) : null;
    const dicomMetaOnly = type === 'dicom' && !dicomPreview && dicomRecord(citation)?.metadata;

    // Build initial content (immediate for media, loading state for text/csv)
    let contentHTML = '';
    let contentClass = 'card-content';
    if (dicomMetaOnly) {
        contentHTML = renderDicomMeta(citation, 'card');
        contentClass = 'card-content card-content-meta';
    } else if (type === 'dicom' && dicomPreview) {
        contentHTML = `<img class="card-image dicom-preview" src="${dicomPreviewSrc(citation, dicomPreview)}" alt="${escapeHtml(agentLabel)}">`;
    } else if (type === 'image') {
        const isSvg = citation.file.endsWith('.svg');
        contentHTML = `<img class="card-image${isSvg ? ' card-image-svg' : ''}" src="${APP_BASE}${citation.web_path}" alt="${escapeHtml(agentLabel)}">`;
    } else if (type === 'video') {
        contentHTML = `<video class="card-video" src="${APP_BASE}${citation.web_path}" controls></video>`;
    } else if (type === 'audio') {
        contentHTML = `<div class="card-audio-wrap"><audio class="card-audio" src="${APP_BASE}${citation.web_path}" controls></audio></div>`;
    } else if (MedEvidence.seriesOf(citation)) {
        // The series the server recorded for this call, with the cited points marked.
        contentHTML = MedEvidence.seriesBlock(citation, [], true);
        contentClass = 'card-content card-content-evidence';
    } else if (MedEvidence.scoreOf(citation)) {
        contentHTML = MedEvidence.scoreBlock(citation, true);
        contentClass = 'card-content card-content-evidence';
    } else if (hasNotesEvidence(citation)) {
        contentHTML = renderEvidenceCompact(citation.evidence);
    } else if (type === 'text' || type === 'csv') {
        contentHTML = `<div class="card-loading">Loading…</div>`;
    }

    const pinBtnHTML = activePatientId
        ? `<button class="btn-pin-card${isPinned(activePatientId, citation) ? ' pinned' : ''}" data-citation="${encodeURIComponent(JSON.stringify(citation))}" title="Pin citation">&#x1F4CC;</button>`
        : '';

    // Build summary as bullet list or fallback to plain text
    let summaryHTML = '';
    const summaryItems = parseSummaryToChecklist(citation.summary);
    if (summaryItems) {
        const maxShow = 3;
        const shown = summaryItems.slice(0, maxShow);
        const remaining = summaryItems.length - maxShow;
        summaryHTML = '<ul class="card-summary-list">'
            + shown.map(s => `<li>${escapeHtml(s)}</li>`).join('')
            + (remaining > 0 ? `<li class="card-summary-more">${remaining} more — click to review</li>` : '')
            + '</ul>';
    } else {
        summaryHTML = escapeHtml(citation.summary);
    }

    const dicomHTML = type === 'dicom' && dicomPreview
        ? `<div class="dicom-caption">${escapeHtml(dicomCaption(dicomPreview))}</div>`
        : '';
    // A score shows its own result and inputs, so the derived block would repeat them.
    const derivedHTML = MedEvidence.scoreOf(citation) ? '' : renderDerivedBlock(citation, true);

    citationPopup.innerHTML = `
        <div class="card-header">
            <span class="card-agent">${escapeHtml(agentLabel)}</span>
            ${MedEvidence.basisChip(citation)}
            ${pinBtnHTML}
        </div>
        ${contentHTML ? `<div class="${contentClass}" id="card-content-inner">${contentHTML}</div>` : '<div id="card-content-inner"></div>'}
        ${dicomHTML}
        ${derivedHTML}
        ${MedEvidence.cellsLine(citation)}
        <div class="card-summary">${summaryHTML}</div>
        ${renderNotesConflicts(notesConflictsToShow(citation), true)}
    `;

    citationPopup.style.display = 'block';
    positionPopup(anchor);

    // A table is parsed by the server and shown around its cited rows.
    if (type === 'csv' && !MedEvidence.seriesOf(citation) && !MedEvidence.scoreOf(citation)) {
        const inner = document.getElementById('card-content-inner');
        if (inner) {
            await MedEvidence.loadTable(citation, inner, 8);
            if (citationPopup._citation === citation) positionPopup(anchor);
        }
        return;
    }

    // Fetch and render text-based content
    if (type === 'text' && !hasNotesEvidence(citation)) {
        try {
            const response = await fetch(APP_BASE + citation.web_path + '?t=' + Date.now());
            const text = await response.text();
            const inner = document.getElementById('card-content-inner');
            if (inner) {
                inner.innerHTML = !response.ok
                    ? `<div class="card-text card-error">Could not load this file.</div>`
                    : `<div class="card-text">${plainTextToHTML(text.slice(0, 600))}${text.length > 600 ? '<p>…</p>' : ''}</div>`;
                positionPopup(anchor);
            }
        } catch {
            const inner = document.getElementById('card-content-inner');
            if (inner) inner.innerHTML = `<div class="card-text card-error">Could not load content.</div>`;
        }
    }
}

// Add chat message to UI
function showTypingIndicator() {
    removeTypingIndicator();
    const indicator = document.createElement('div');
    indicator.className = 'chat-message assistant typing-indicator';
    indicator.id = 'typing-indicator';
    liveStepState = [];
    liveStatus = '';
    liveStartedAt = Date.now();
    indicator.innerHTML = `
        <div class="message-header">MedDataOS</div>
        <div class="message-bubble step-live">
            <div class="step-progress"><span></span></div>
            <div class="step-head">
                <span class="step-spinner"></span>
                <span class="step-activity" id="live-activity">Thinking</span>
                <span class="step-elapsed" id="live-elapsed">0s</span>
            </div>
            <div class="step-summary" id="live-summary"></div>
            <ol class="step-list" id="live-steps"></ol>
        </div>
    `;
    chatContainer.appendChild(indicator);
    clearInterval(liveTimer);
    liveTimer = setInterval(tickLiveElapsed, 1000);
    scrollToBottom();
}

function removeTypingIndicator() {
    const indicator = document.getElementById('typing-indicator');
    if (indicator) indicator.remove();
    clearInterval(liveTimer);
    liveTimer = null;
}

function formatDuration(ms) {
    if (typeof ms !== 'number' || !isFinite(ms) || ms < 0) return '';
    if (ms < 1000) return `${(ms / 1000).toFixed(1)}s`;
    const seconds = Math.round(ms / 1000);
    if (seconds < 60) return `${seconds}s`;
    const minutes = Math.floor(seconds / 60);
    return `${minutes}m ${String(seconds % 60).padStart(2, '0')}s`;
}

function syncLiveClock(elapsedMs) {
    if (typeof elapsedMs === 'number' && isFinite(elapsedMs)) {
        liveStartedAt = Date.now() - elapsedMs;
        tickLiveElapsed();
    }
}

function tickLiveElapsed() {
    const el = document.getElementById('live-elapsed');
    if (!el || liveStartedAt === null) return;
    const ms = Date.now() - liveStartedAt;
    el.textContent = ms < 1000 ? '0s' : formatDuration(ms);
}

function setProcessing(value) {
    isProcessing = value;
    if (value) showTypingIndicator(); else removeTypingIndicator();
    updateSendButton();
}

// The socket can miss an answer (reconnect, server restart), so ask the server
// whether the open conversation is still waiting.
async function resyncSession() {
    if (!isProcessing || !sessionId) return;
    const sid = sessionId;

    try {
        const res = await fetch(`${APP_BASE}/api/session/${sid}`);
        const data = await res.json();
        if (sid !== sessionId || !isProcessing) return;

        if (data.status !== 'success') {
            setProcessing(false);
            return;
        }
        if (data.processing) {
            renderLiveSteps(data.steps || [], data.activity, data.elapsed_ms);
            return;
        }

        const answer = data.history[data.history.length - 1];
        removeTypingIndicator();
        if (answer && answer.role === 'assistant') {
            addChatMessage('assistant', answer.content, answer.timestamp, answer.steps, answer.duration_ms, answer.uncited);
            updateCitationBadgeStates();
        }
        setProcessing(false);
        refreshSidebarConversations();
    } catch (e) {
        console.error('Failed to check session:', e);
    }
}

function renderAssistantContent(rawContent) {
    let responseText = rawContent;
    let citations = [];
    let discrepancies = [];
    const cut = rawContent.search(/\n\s*\{/);
    const candidates = [rawContent];
    if (cut !== -1) candidates.push(rawContent.slice(cut).trim());

    for (const candidate of candidates) {
        try {
            const parsed = JSON.parse(candidate);
            if (parsed.response && parsed.citations) {
                responseText = parsed.response;
                citations = parsed.citations;
                discrepancies = Array.isArray(parsed.discrepancies) ? parsed.discrepancies : [];
                break;
            }
            if (!parsed.citations) {
                const text = parsed.message || parsed.response || parsed.text;
                if (typeof text === 'string' && text.trim()) {
                    responseText = text;
                    break;
                }
            }
        } catch (e) {
            if (cut !== -1) responseText = rawContent.slice(0, cut).trim();
        }
    }

    const rawHtml = marked.parse(responseText);
    const safeHtml = DOMPurify.sanitize(rawHtml);
    const withWarnings = safeHtml.replace(/⚠️\s*(<strong>.*?<\/strong>)/g, '<span class="warning-group">⚠️\u00A0$1</span>');
    lastAnswerCitations = citations;
    if (!citations.length) return withWarnings;
    // Where sources disagree, shown under the answer with a badge for each value.
    return renderWithCitations(withWarnings, citations)
        + MedEvidence.discrepanciesHTML(discrepancies, citations, citationBadge);
}

function stepStatus(step) {
    return ['started', 'done', 'error'].includes(step.status) ? step.status : 'started';
}

function stepSummary(steps, live) {
    const files = steps.filter(step => (
        step.kind === 'tool' && (step.cite || step.name === 'fetch' || step.name === 'describe')
    )).length;
    const tools = steps.filter(step => step.kind === 'tool').length;
    const consults = [...new Set(
        steps.filter(step => isSubagentStep(step) && step.name).map(step => step.name)
    )];
    const parts = [];

    if (files === 1) parts.push('1 file read');
    else if (files > 1) parts.push(`${files} files read`);
    else if (!live && tools === 1) parts.push('1 tool call');
    else if (!live && tools > 1) parts.push(`${tools} tool calls`);

    if (consults.length) {
        const noun = consults.length === 1 ? 'subagent' : 'subagents';
        parts.push(`ran the ${consults.join(', ')} ${noun}`);
    }

    return parts.join(' · ');
}

function workedLabel(steps, durationMs) {
    const time = formatDuration(durationMs);
    const detail = stepSummary(steps, false);
    const verb = detail ? 'Worked' : 'Thought';
    const head = time ? `${verb} for ${time}` : verb;
    return detail ? `${head} · ${detail}` : head;
}

// Subagent runs; chats saved before subagents were named still say "consult".
function isSubagentStep(step) {
    return step.kind === 'subagent' || step.kind === 'consult';
}

function stepKind(step) {
    if (step.kind === 'agent') return 'Think';
    if (isSubagentStep(step)) return 'Subagent';
    return {
        discover: 'Discover',
        fetch: 'Read',
        describe: 'Describe',
        links: 'Links',
        assert_link: 'Link',
        dicom_tree: 'DICOM',
        dicom_groups: 'Series',
    }[step.name] || 'Tool';
}

function stepTarget(step) {
    if (step.kind === 'agent') return step.label || '';
    if (isSubagentStep(step)) return step.name || '';

    const prefixes = {
        discover: 'Discovering the case',
        describe: 'Describing ',
        fetch: 'Reading ',
        links: 'Listing links',
        assert_link: 'Checking a link',
        dicom_tree: 'Reading the DICOM tree',
        dicom_groups: 'Grouping DICOM series',
    };
    let label = String(step.label || '');
    const prefix = prefixes[step.name];

    if (prefix && label.startsWith(prefix)) label = label.slice(prefix.length);
    label = label.replace(/\.(txt|csv|tsv|xlsx|json|dcm|pdf)$/i, '').trim();
    if (!label && step.name === 'discover') return 'Case';
    return label;
}

function stepCite(step) {
    const token = step.cite ? String(step.cite) : '';
    const type = {
        imaging: 'Imaging',
        note: 'Note',
        table: 'Table',
        file: 'File',
        derived: 'Derived',
    }[step.cite_kind] || '';

    const sources = Array.isArray(step.sources) && step.sources.length
        ? ` from ${step.sources.join(', ')}`
        : '';

    if (token && type) return `${token} · ${type}${sources}`;
    return token || type;
}

function stepTime(step) {
    return stepStatus(step) === 'started' || !(step.duration_ms >= 100)
        ? ''
        : formatDuration(step.duration_ms);
}

function stepRow(step, showKind) {
    const kind = isSubagentStep(step) ? 'subagent' : 'tool';
    // What the call did, or why it failed: the view and ROI read, what exec
    // printed, the image looked at.
    const note = step.detail
        ? `<span class="step-note">${escapeHtml(String(step.detail))}</span>`
        : '';
    return `<li class="step step-${stepStatus(step)} step-${kind}" data-step-id="${escapeHtml(String(step.step_id || ''))}">
        <span class="step-mark"></span>
        <span class="step-kind">${showKind ? escapeHtml(stepKind(step)) : ''}</span>
        <span class="step-label">${escapeHtml(stepTarget(step))}</span>
        <span class="step-cite">${escapeHtml(stepCite(step))}</span>
        <span class="step-time">${escapeHtml(stepTime(step))}</span>
        ${note}
    </li>`;
}

// Rows with the kind shown only where it changes, so runs of reads read as one.
function flatRows(steps) {
    let previous = '';
    return steps.map(step => {
        const kind = stepKind(step);
        const showKind = kind !== previous;
        previous = kind;
        return stepRow(step, showKind);
    }).join('');
}

// Split steps into the router's own and those each subagent run made, by the
// run's step id. Chats saved before steps named their run fall back to the
// subagent's name.
function groupSteps(steps) {
    const runs = steps.filter(isSubagentStep);
    const runIds = new Set(runs.map(run => String(run.step_id)));
    const firstRunByName = new Map();
    runs.forEach(run => {
        if (!firstRunByName.has(run.name)) firstRunByName.set(run.name, String(run.step_id));
    });

    const top = [];
    const children = new Map();
    steps.forEach(step => {
        let parent = step.parent && runIds.has(String(step.parent)) ? String(step.parent) : '';
        if (!parent && step.by && !isSubagentStep(step)) parent = firstRunByName.get(step.by) || '';

        if (!parent) {
            top.push(step);
            return;
        }
        if (!children.has(parent)) children.set(parent, []);
        children.get(parent).push(step);
    });
    return { top, children };
}

function plural(count, word) {
    return `${count} ${word}${count === 1 ? '' : 's'}`;
}

// "4 reads · 2 runs · 3 images · 1 failed · 3 findings" for a run's header.
function runCounts(run, children) {
    const count = test => children.filter(test).length;
    const reads = count(step => step.name === 'fetch' || step.name === 'describe');
    const execs = count(step => step.name === 'exec');
    const images = count(step => step.name === 'view_image');
    const failed = count(step => stepStatus(step) === 'error');
    const parts = [];
    if (reads) parts.push(plural(reads, 'read'));
    if (execs) parts.push(plural(execs, 'run'));
    if (images) parts.push(plural(images, 'image'));
    if (failed) parts.push(`${failed} failed`);
    if (run.findings) parts.push(plural(run.findings, 'finding'));
    return parts.join(' · ');
}

function subagentGroup(run, children) {
    const id = String(run.step_id || '');
    const status = stepStatus(run);
    // Open while it runs, and afterwards when the reader opened it.
    const open = status === 'started' || openRuns.has(id) ? ' open' : '';
    const reply = String(run.reply || '')
        .replace(/\[cite:[^\]]+\]/g, '')
        .replace(/\s+([.,;])/g, '$1');
    const line = (label, value, cls = '') => value
        ? `<div class="run-line ${cls}"><span class="run-label">${label}</span><span class="run-text">${escapeHtml(String(value))}</span></div>`
        : '';
    const list = (label, items, cls) => Array.isArray(items) && items.length
        ? line(label, items.join('; '), cls)
        : '';
    const steps = children.length
        ? `<ol class="step-list run-steps">${flatRows(children)}</ol>`
        : '';

    return `<li class="step-group" data-step-id="${escapeHtml(id)}">
        <details${open}>
            <summary class="step step-${status} step-subagent">
                <span class="step-mark"></span>
                <span class="step-kind">Subagent</span>
                <span class="step-label">${escapeHtml(run.name || '')}</span>
                <span class="step-cite">${escapeHtml(runCounts(run, children))}</span>
                <span class="step-time">${escapeHtml(stepTime(run))}</span>
            </summary>
            <div class="run-body">
                ${line('Task', run.question)}
                ${line('With', run.context, 'run-context')}
                ${steps}
                ${line(status === 'error' ? 'Failed' : 'Replied', reply, status === 'error' ? 'run-failed' : '')}
                ${list('Needs', run.needs, 'run-needs')}
                ${list('Not documented', run.abstentions, 'run-abstain')}
            </div>
        </details>
    </li>`;
}

// The router's steps in order, each subagent run as a group holding its own.
function stepRows(steps) {
    const { top, children } = groupSteps(steps);
    let previous = '';
    return top.map(step => {
        if (isSubagentStep(step)) {
            previous = '';
            return subagentGroup(step, children.get(String(step.step_id)) || []);
        }
        const kind = stepKind(step);
        const showKind = kind !== previous;
        previous = kind;
        return stepRow(step, showKind);
    }).join('');
}

// Subagent groups the reader opened, kept open while the live list repaints.
const openRuns = new Set();
document.addEventListener('toggle', (e) => {
    const group = e.target.parentElement;
    if (!group || !group.classList || !group.classList.contains('step-group')) return;
    if (e.target.open) openRuns.add(group.dataset.stepId);
    else openRuns.delete(group.dataset.stepId);
}, true);

function renderStepTrace(steps, durationMs) {
    const label = escapeHtml(workedLabel(steps, durationMs));
    if (!steps.length) return `<div class="step-trace step-trace-plain">${label}</div>`;
    return `<details class="step-trace">
        <summary>${label}</summary>
        <ol class="step-list">${stepRows(steps)}</ol>
    </details>`;
}

function liveActivity() {
    const running = [...liveStepState].reverse().find(step => stepStatus(step) === 'started');
    if (running && running.label) return running.label;
    return liveStatus || 'Thinking';
}

function paintLiveSteps() {
    const activity = document.getElementById('live-activity');
    const summary = document.getElementById('live-summary');
    const list = document.getElementById('live-steps');
    if (!list) return;
    if (activity) activity.textContent = liveActivity();
    if (summary) summary.textContent = stepSummary(liveStepState, true);
    const shown = new Set([...list.children].map(item => item.dataset.stepId));
    list.innerHTML = stepRows(liveStepState);
    [...list.children].forEach(item => {
        if (!shown.has(item.dataset.stepId)) item.classList.add('step-new');
    });
    list.scrollTop = list.scrollHeight;
    tickLiveElapsed();
    scrollToBottom();
}

function renderLiveSteps(steps, status, elapsedMs) {
    if (!document.getElementById('typing-indicator')) showTypingIndicator();
    liveStepState = steps.map(step => ({ ...step }));
    if (typeof status === 'string') liveStatus = status;
    syncLiveClock(elapsedMs);
    paintLiveSteps();
}

function upsertLiveStep(step) {
    if (!step.step_id) return;
    if (!document.getElementById('typing-indicator')) showTypingIndicator();
    syncLiveClock(step.elapsed_ms);
    const existing = liveStepState.find(item => item.step_id === step.step_id);
    if (existing && stepStatus(step) === 'started' && stepStatus(existing) !== 'started') return;
    if (existing) Object.assign(existing, step);
    else liveStepState.push(step);
    paintLiveSteps();
}

function setLiveStatus(label, elapsedMs) {
    if (!document.getElementById('typing-indicator')) showTypingIndicator();
    liveStatus = typeof label === 'string' ? label : '';
    syncLiveClock(elapsedMs);
    paintLiveSteps();
}

// `uncited` is set by the server on an answer that read nothing from the case.
function addChatMessage(role, content, timestamp, steps, durationMs, uncited = false) {
    const messageDiv = document.createElement('div');
    messageDiv.className = `chat-message ${role}`;
    const label = role === 'user' ? 'You' : 'MedDataOS';

    // Render markdown for assistant messages, plain text for user messages
    let messageContent;
    if (role === 'assistant') {
        messageContent = renderAssistantContent(content);
    } else {
        // User messages stay as plain text
        messageContent = escapeHtml(content);
    }

    const stepList = Array.isArray(steps) ? steps : [];
    const trace = role === 'assistant' && (stepList.length || durationMs >= 1000)
        ? renderStepTrace(stepList, durationMs)
        : '';
    const timeStr = timestamp ? formatMessageTime(timestamp) : '';
    const uncitedNote = role === 'assistant' && uncited
        ? '<div class="message-uncited">Not from this patient\u2019s files: no file was read for this answer.</div>'
        : '';
    messageDiv.innerHTML = `
        <div class="message-header">${escapeHtml(label)}</div>
        <div class="message-bubble">
            ${trace}
            <div class="message-content">${messageContent}</div>
            ${uncitedNote}
        </div>
        ${timeStr ? `<span class="message-time">${timeStr}</span>` : ''}
    `;

    chatContainer.appendChild(messageDiv);
    scrollToBottom();
}

// Scroll to bottom of chat
function scrollToBottom() {
    chatContainer.scrollTop = chatContainer.scrollHeight;
}

// Escape HTML to prevent XSS
function escapeHtml(text) {
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
}

// Format ISO date string for display
function formatDate(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    return d.toLocaleString('en-US', {
        month: 'short', day: 'numeric', year: 'numeric',
        hour: '2-digit', minute: '2-digit',
    });
}

// Debounce utility
function debounce(fn, ms) {
    let t;
    return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}

async function patchReview(patientId, key, checklist_state) {
    try {
        await fetch(`${APP_BASE}/api/patients/${patientId}/reviews`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ key, checklist_state }),
        });
        patientReviews[patientId] = patientReviews[patientId] || {};
        patientReviews[patientId][key] = checklist_state;
    } catch (e) {
        console.error('Failed to patch review:', e);
    }
}

const debouncedPatchReview = debounce((patientId, key, state) => {
    patchReview(patientId, key, state);
}, 500);

// Split summary text into checklist items; returns null if < 2 items
function parseSummaryToChecklist(text) {
    const parts = text.split(/\.\s+|\n+/)
        .map(s => s.replace(/\.$/, '').trim())
        .filter(s => s.length >= 20);
    if (parts.length < 2) return null;
    return parts.slice(0, 8);
}

// Build checklist UL element from items + saved state
function renderModalChecklist(items, checklist_state) {
    const ul = document.createElement('ul');
    ul.className = 'findings-checklist';
    items.forEach((item, i) => {
        const li = document.createElement('li');
        const checked = checklist_state[String(i)] || false;
        if (checked) li.classList.add('checked');
        li.innerHTML = `
            <input type="checkbox" id="chk-${i}"${checked ? ' checked' : ''}>
            <label for="chk-${i}">${escapeHtml(item)}</label>
        `;
        ul.appendChild(li);
    });
    return ul;
}

// PATCH a pin's annotations or checklist_state; updates local cache
async function patchPin(patientId, pinId, data) {
    try {
        await fetch(`${APP_BASE}/api/patients/${patientId}/pins/${pinId}`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data),
        });
        // Update local cache directly
        const pins = patientPins[patientId] || [];
        const pin = pins.find(p => p.pin_id === pinId);
        if (pin) {
            if (data.annotations !== undefined) pin.annotations = data.annotations;
        }
    } catch (e) {
        console.error('Failed to patch pin:', e);
    }
}

const debouncedPatchAnnotations = debounce((patientId, pinId, annotations) => {
    patchPin(patientId, pinId, { annotations });
}, 500);

// Clear chat
function clearChat() {
    chatContainer.innerHTML = '';
    // Clear session and start fresh
    sessionId = null;
    activeConversationId = null;
    activePatientId = null;
    activePatientLabel.textContent = '';
    localStorage.removeItem('meddata_session_id');
    setProcessing(false);
    // Clear attached file
    removeFile();
    // Remove active highlight from sidebar
    document.querySelectorAll('.conversation-item.active').forEach(el => {
        el.classList.remove('active');
    });
    // Clear insights panel
    renderInsightsPanel();
}

// Send message
async function sendMessage() {
    const message = messageInput.value.trim();

    if (!message) {
        return;
    }

    // Capture query for provenance before clearing input
    lastUserQuery = message;

    // Disable input while processing
    isProcessing = true;
    updateSendButton();
    messageInput.disabled = true;
    attachBtn.disabled = true;

    // Build display message
    let displayMessage = message;
    if (attachedFile) {
        displayMessage += `\n\n📎 Attached: ${attachedFile.name}`;
    }

    // Add user message to chat immediately
    addChatMessage('user', displayMessage, new Date().toISOString());

    // Show loading indicator
    showTypingIndicator();

    // Clear input
    messageInput.value = '';

    try {
        // Prepare request body
        const formData = new FormData();
        formData.append('message', message);
        if (sessionId) {
            formData.append('session_id', sessionId);
        }
        if (activePatientId) {
            formData.append('patient_id', activePatientId);
        }
        if (attachedFile) {
            formData.append('file', attachedFile);
        }

        const response = await fetch(APP_BASE + '/api/chat', {
            method: 'POST',
            body: formData
        });

        const result = await response.json();

        if (result.status === 'processing') {
            // Store session ID
            if (result.session_id) {
                sessionId = result.session_id;
                activeConversationId = result.session_id;
                localStorage.setItem('meddata_session_id', sessionId);
            }
            // Clear attached file after successful send
            removeFile();
            // Refresh sidebar to show conversation preview
            refreshSidebarConversations();
            // Response will come via WebSocket
        } else if (result.status === 'error') {
            removeTypingIndicator();
            alert(result.message || 'Failed to send message');
            isProcessing = false;
            updateSendButton();
        }
    } catch (error) {
        removeTypingIndicator();
        console.error('Error sending message:', error);
        alert('Failed to communicate with server');
        isProcessing = false;
        updateSendButton();
    } finally {
        messageInput.disabled = false;
        messageInput.focus();
    }
}

// Citation hover — event delegation on chat container
chatContainer.addEventListener('mouseover', (e) => {
    const target = e.target.closest('.citation');
    if (!target) return;
    const citation = JSON.parse(decodeURIComponent(target.dataset.citation));
    showCitationPopup(target, citation);
});

chatContainer.addEventListener('mouseout', (e) => {
    if (!e.target.closest('.citation')) return;
    hideTimeout = setTimeout(() => { citationPopup.style.display = 'none'; }, 150);
});

// Keep card open when mouse moves onto it (needed for audio/video interaction)
citationPopup.addEventListener('mouseenter', () => clearTimeout(hideTimeout));
citationPopup.addEventListener('mouseleave', () => { citationPopup.style.display = 'none'; });

// Pin button on hover card
citationPopup.addEventListener('click', async (e) => {
    const pinBtn = e.target.closest('.btn-pin-card');
    if (!pinBtn) {
        const citation = citationPopup._citation;
        if (citation && hasNotesEvidence(citation)) {
            const span = e.target.closest('[data-span-url]');
            citationPopup.style.display = 'none';
            clearTimeout(hideTimeout);
            openCitationModal(citation, null, span ? span.dataset.spanUrl : null);
        }
        return;
    }
    if (!activePatientId) return;
    e.stopPropagation();
    const citation = JSON.parse(decodeURIComponent(pinBtn.dataset.citation));
    const existingPinId = findPinId(activePatientId, citation);
    if (existingPinId) {
        await removePin(activePatientId, existingPinId);
        pinBtn.classList.remove('pinned');
    } else {
        await addPin(activePatientId, { type: 'citation', citation, source: getActiveSessionId() });
        pinBtn.classList.add('pinned');
    }
});

// ─── Citation Detail Modal ──────────────────────────────────
const citationBackdrop = document.getElementById('citation-backdrop');
const citationModal = document.getElementById('citation-modal');
const modalAgent = document.getElementById('modal-agent');
const modalBody = document.getElementById('modal-body');
const modalSummary = document.getElementById('modal-summary');
const modalClose = document.getElementById('modal-close');

// Build modal table from CSV (larger version — all columns)
function csvToModalHTML(csv, maxRows = 200) {
    const lines = csv.trim().split('\n').filter(l => l.trim());
    const headers = lines[0].split(',').map(h => h.trim().replace(/^"|"$/g, ''));

    let html = '<div class="modal-table-wrap"><table><thead><tr>';
    headers.forEach(h => html += `<th>${escapeHtml(h)}</th>`);
    html += '</tr></thead><tbody>';

    lines.slice(1, maxRows + 1).forEach(line => {
        const cells = line.split(',').map(c => c.trim().replace(/^"|"$/g, ''));
        html += '<tr>';
        cells.forEach(cell => html += `<td>${escapeHtml(cell)}</td>`);
        html += '</tr>';
    });
    html += '</tbody></table></div>';
    return html;
}

async function openCitationModal(citation, pin = null, focusSpanUrl = null) {
    modalCitation = citation;

    // Look up pin if not provided
    if (!pin && activePatientId) {
        const pins = patientPins[activePatientId] || [];
        pin = pins.find(p =>
            p.type !== 'text' && p.citation &&
            p.citation.agent === citation.agent && p.citation.web_path === citation.web_path
        ) || null;
    }
    currentModalPin = pin;

    const type = dicomRecord(citation) ? 'dicom' : getCitationType(citation.file);
    const agentLabel = citationLabel(agentCardLabels, citation.agent, citation);

    modalAgent.innerHTML = escapeHtml(agentLabel) + MedEvidence.basisChip(citation);

    if (activePatientId) {
        modalPin.style.display = '';
        modalPin.classList.toggle('pinned', isPinned(activePatientId, citation));
    } else {
        modalPin.style.display = 'none';
    }

    modalAnnotationTags.parentElement.style.display = '';

    // ── Footer: when the source data is from ───────────────
    const citDate = getCitationDate(citation);
    modalFooter.innerHTML = citDate ? `<div>Source data: ${citDate}</div>` : '';

    // ── Annotations ─────────────────────────────────────────
    const annotations = pin ? (pin.annotations || { text: '', tags: [] }) : { text: '', tags: [] };
    modalAnnotationText.value = annotations.text || '';
    modalAnnotationText.style.height = 'auto';
    setTimeout(() => {
        modalAnnotationText.style.height = modalAnnotationText.scrollHeight + 'px';
    }, 0);
    renderAnnotationTags(annotations.tags || []);

    // ── Build body content ───────────────────────────────────
    let contentHTML = '';
    const onTable = type === 'csv' && MedEvidence.isTable(citation);
    if (onTable) {
        // What the server recorded for the call: the score's inputs or the
        // series, then the table itself with the cited cells marked.
        const markers = MedEvidence.chartMarkers(patientTimeline);
        contentHTML = '<div class="evidence-pane">'
            + (MedEvidence.scoreOf(citation)
                ? MedEvidence.scoreBlock(citation, false)
                : (citation.kind === 'derived' ? renderDerivedBlock(citation, false) : ''))
            + MedEvidence.seriesBlock(citation, markers, false)
            + MedEvidence.cellsLine(citation)
            + '<div class="evidence-table-host" id="evidence-table-host"><div class="modal-loading">Loading\u2026</div></div>'
            + '</div>';
    } else if (citation.kind === 'derived') {
        contentHTML = renderDerivedBlock(citation, false);
    } else if (type === 'dicom') {
        const figures = dicomPreviews(citation).map((preview, index, all) => {
            const main = index === all.length - 1 ? ' dicom-preview-main' : '';
            return `<figure class="dicom-figure${main}"><img class="dicom-preview" src="${dicomPreviewSrc(citation, preview)}" alt="${escapeHtml(agentLabel)}"><figcaption>${escapeHtml(dicomCaption(preview))}</figcaption></figure>`;
        }).join('');
        contentHTML = figures + renderDicomMeta(citation, 'dialog');
    } else if (type === 'image') {
        const isSvg = citation.file.endsWith('.svg');
        contentHTML = `<img src="${APP_BASE}${citation.web_path}" alt="${escapeHtml(agentLabel)}"${isSvg ? ' class="modal-image-svg"' : ''}>`;
    } else if (type === 'video') {
        contentHTML = `<video src="${APP_BASE}${citation.web_path}" controls autoplay></video>`;
    } else if (type === 'audio') {
        contentHTML = `<div class="modal-audio-wrap"><div class="audio-label">Heart sound recording</div><audio src="${APP_BASE}${citation.web_path}" controls></audio></div>`;
    } else if (type === 'text' || type === 'csv') {
        contentHTML = '<div class="modal-loading">Loading\u2026</div>';
    }
    modalBody.innerHTML = contentHTML;

    // ── Summary or Checklist ────────────────────────
    const checklistItems = citation.kind === 'derived' ? null : parseSummaryToChecklist(citation.summary);
    if (checklistItems) {
        const reviewKey = citation.agent + '|' + citation.web_path;
        const checklist_state = (patientReviews[activePatientId] || {})[reviewKey] || {};
        modalSummary.innerHTML = '';
        modalSummary.style.padding = '0';
        // Section header
        const headerLabel = agentFindingsLabel[citation.agent] || 'Findings';
        const header = document.createElement('div');
        header.className = 'findings-header';
        header.innerHTML = `<span class="findings-header-label">${escapeHtml(headerLabel)}</span><span class="findings-header-hint">verify each</span>`;
        modalSummary.appendChild(header);
        const ul = renderModalChecklist(checklistItems, checklist_state);
        modalSummary.appendChild(ul);
        // Checkbox change handlers — persist to pin if pinned, visual-only otherwise
        ul.querySelectorAll('input[type="checkbox"]').forEach((cb, i) => {
            cb.addEventListener('change', async () => {
                const li = cb.closest('li');
                li.classList.toggle('checked', cb.checked);
                if (!activePatientId) return;
                const rKey = citation.agent + '|' + citation.web_path;
                const current = (patientReviews[activePatientId] || {})[rKey] || {};
                current[String(i)] = cb.checked;
                patientReviews[activePatientId] = patientReviews[activePatientId] || {};
                patientReviews[activePatientId][rKey] = current;
                debouncedPatchReview(activePatientId, rKey, { ...current });
                updateCitationBadgeStates();
                renderInsightsPanel();
            });
        });
    } else {
        modalSummary.style.padding = '';
        modalSummary.textContent = citation.summary;
    }

    // Show modal
    citationBackdrop.classList.add('open');
    citationModal.classList.add('open');

    // Fetch text-based content
    if (onTable) {
        const host = document.getElementById('evidence-table-host');
        if (host) MedEvidence.loadTable(MedEvidence.withScoreRows(citation), host);
    } else if (citation.kind === 'derived') {
        // Method/result already rendered in the body; no file load.
    } else if (hasNotesEvidence(citation)) {
        renderNotesModalBody(citation, focusSpanUrl);
    } else if (type === 'csv' || type === 'text') {
        try {
            const response = await fetch(APP_BASE + citation.web_path + '?t=' + Date.now());
            const text = await response.text();
            modalBody.innerHTML = !response.ok
                ? '<div class="modal-text" style="color: var(--critical);">Could not load this file.</div>'
                : type === 'csv'
                ? csvToModalHTML(text)
                : `<div class="modal-text">${plainTextToHTML(text)}</div>`;
        } catch {
            modalBody.innerHTML = '<div class="modal-text" style="color: var(--critical);">Could not load content.</div>';
        }
    }
}

// Pin the current modal citation if not already pinned; returns true on success
async function ensurePinned() {
    if (currentModalPin) return true;
    if (!activePatientId || !modalCitation) return false;
    await addPin(activePatientId, { type: 'citation', citation: modalCitation, source: getActiveSessionId() });
    const pins = patientPins[activePatientId] || [];
    currentModalPin = pins.find(p =>
        p.type !== 'text' && p.citation &&
        p.citation.agent === modalCitation.agent && p.citation.web_path === modalCitation.web_path
    ) || null;
    if (currentModalPin) modalPin.classList.add('pinned');
    return !!currentModalPin;
}

// Render predefined tag chips with active state
function renderAnnotationTags(activeTags) {
    const predefinedTags = ['#follow-up', '#critical', '#reviewed', '#discuss', '#normal'];
    modalAnnotationTags.innerHTML = '';
    predefinedTags.forEach(tag => {
        const btn = document.createElement('button');
        btn.className = 'annotation-tag' + (activeTags.includes(tag) ? ' active' : '');
        btn.textContent = tag;
        btn.addEventListener('click', async () => {
            if (!activePatientId) return;
            if (!currentModalPin && !(await ensurePinned())) return;
            const ann = currentModalPin.annotations = currentModalPin.annotations || { text: '', tags: [] };
            const tags = ann.tags || [];
            const idx = tags.indexOf(tag);
            if (idx === -1) tags.push(tag); else tags.splice(idx, 1);
            ann.tags = tags;
            renderAnnotationTags(tags);
            renderInsightsPanel();
            patchPin(activePatientId, currentModalPin.pin_id, { annotations: { ...ann } });
        });
        modalAnnotationTags.appendChild(btn);
    });
}

function closeCitationModal() {
    citationBackdrop.classList.remove('open');
    citationModal.classList.remove('open');
    // Stop any playing media
    modalBody.querySelectorAll('video, audio').forEach(el => { el.pause(); el.src = ''; });
    modalBody.innerHTML = '';
    currentModalPin = null;
}

// Click citation → open modal
chatContainer.addEventListener('click', (e) => {
    const target = e.target.closest('.citation');
    if (!target) return;
    e.preventDefault();
    // Hide hover card
    citationPopup.style.display = 'none';
    clearTimeout(hideTimeout);
    const citation = JSON.parse(decodeURIComponent(target.dataset.citation));
    openCitationModal(citation);
});

modalClose.addEventListener('click', closeCitationModal);
citationBackdrop.addEventListener('click', closeCitationModal);

// Modal pin button (citation pins only — text pins navigate directly)
modalPin.addEventListener('click', async () => {
    if (!activePatientId || !modalCitation) return;
    const existingPinId = findPinId(activePatientId, modalCitation);
    if (existingPinId) {
        await removePin(activePatientId, existingPinId);
        modalPin.classList.remove('pinned');
    } else {
        await addPin(activePatientId, { type: 'citation', citation: modalCitation, source: getActiveSessionId() });
        modalPin.classList.add('pinned');
    }
});

document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && lightboxEl) {
        closeLightbox();
        return;
    }
    if (e.key === 'Escape' && citationModal.classList.contains('open')) {
        closeCitationModal();
    }
});

// Image lightbox
let lightboxEl = null;
function openLightbox(src) {
    if (lightboxEl) lightboxEl.remove();
    lightboxEl = document.createElement('div');
    lightboxEl.className = 'image-lightbox';
    lightboxEl.innerHTML = `<img src="${src}" alt="">`;
    lightboxEl.addEventListener('click', closeLightbox);
    document.body.appendChild(lightboxEl);
    requestAnimationFrame(() => lightboxEl.classList.add('open'));
}
function closeLightbox() {
    if (!lightboxEl) return;
    lightboxEl.classList.remove('open');
    lightboxEl.addEventListener('transitionend', () => { lightboxEl.remove(); lightboxEl = null; }, { once: true });
}
modalBody.addEventListener('click', (e) => {
    if (e.target.tagName === 'IMG') {
        openLightbox(e.target.src);
    }
});


// Annotation textarea: auto-grow + debounced save (auto-pins if needed)
modalAnnotationText.addEventListener('input', async () => {
    modalAnnotationText.style.height = 'auto';
    modalAnnotationText.style.height = modalAnnotationText.scrollHeight + 'px';
    if (!activePatientId) return;
    if (!currentModalPin && !(await ensurePinned())) return;
    currentModalPin.annotations = currentModalPin.annotations || { text: '', tags: [] };
    currentModalPin.annotations.text = modalAnnotationText.value;
    debouncedPatchAnnotations(activePatientId, currentModalPin.pin_id,
        { ...currentModalPin.annotations });
});

// ─── Pinned Text Highlighting ────────────────────────────────
function clearPinnedHighlights() {
    chatContainer.querySelectorAll('mark.pinned-highlight').forEach(mark => {
        const parent = mark.parentNode;
        parent.replaceChild(document.createTextNode(mark.textContent), mark);
        parent.normalize();
    });
}

function highlightPinnedText() {
    clearPinnedHighlights();
    if (!activePatientId) return;
    const pins = patientPins[activePatientId] || [];
    const textPins = pins.filter(p => p.type === 'text').map(p => p.text);
    if (textPins.length === 0) return;

    const bubbles = chatContainer.querySelectorAll('.chat-message.assistant .message-content');
    bubbles.forEach(bubble => {
        textPins.forEach(pinText => {
            highlightTextInNode(bubble, pinText);
        });
    });
}

function highlightTextInNode(root, searchText) {
    // Collect text nodes, skipping those inside citation badges and date spans
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
        acceptNode(node) {
            const el = node.parentElement;
            if (el && (el.closest('.citation') || el.closest('.citation-date'))) return NodeFilter.FILTER_REJECT;
            return NodeFilter.FILTER_ACCEPT;
        }
    });
    const textNodes = [];
    while (walker.nextNode()) textNodes.push(walker.currentNode);
    if (textNodes.length === 0) return;

    // Build combined string and map each char to its text node + offset
    let combined = '';
    const charMap = []; // charMap[i] = { node, offset }
    for (const node of textNodes) {
        for (let j = 0; j < node.textContent.length; j++) {
            charMap.push({ node, offset: j });
            combined += node.textContent[j];
        }
    }

    // Find all occurrences in the combined string
    const matches = [];
    let searchFrom = 0;
    while (true) {
        const idx = combined.indexOf(searchText, searchFrom);
        if (idx === -1) break;
        matches.push(idx);
        searchFrom = idx + 1;
    }

    // Create highlights in reverse order to preserve offsets
    for (let i = matches.length - 1; i >= 0; i--) {
        try {
            const startIdx = matches[i];
            const endIdx = startIdx + searchText.length - 1;
            const startInfo = charMap[startIdx];
            const endInfo = charMap[endIdx];

            // If the match spans a single text node, wrap simply
            if (startInfo.node === endInfo.node) {
                const range = document.createRange();
                range.setStart(startInfo.node, startInfo.offset);
                range.setEnd(endInfo.node, endInfo.offset + 1);
                const mark = document.createElement('mark');
                mark.className = 'pinned-highlight';
                range.surroundContents(mark);
            } else {
                // Multi-node span: wrap each text node segment individually
                const segments = [];
                let curNode = null;
                let segStart = 0;
                for (let c = startIdx; c <= endIdx; c++) {
                    if (charMap[c].node !== curNode) {
                        if (curNode) segments.push({ node: curNode, start: segStart, end: charMap[c - 1].offset + 1 });
                        curNode = charMap[c].node;
                        segStart = charMap[c].offset;
                    }
                }
                if (curNode) segments.push({ node: curNode, start: segStart, end: charMap[endIdx].offset + 1 });

                // Wrap segments in reverse to preserve earlier offsets
                for (let s = segments.length - 1; s >= 0; s--) {
                    const seg = segments[s];
                    const range = document.createRange();
                    range.setStart(seg.node, seg.start);
                    range.setEnd(seg.node, seg.end);
                    const mark = document.createElement('mark');
                    mark.className = 'pinned-highlight';
                    range.surroundContents(mark);
                }
            }
        } catch (e) { /* skip if wrapping fails at element boundary */ }
    }
}

function scrollToTextInChat(text) {
    if (!text) return;
    // Find the first mark whose text starts the pinned text, then collect
    // all sibling marks in the same parent that together form the full highlight
    // (marks may be separated by citation <sup> or date <span> elements).
    const marks = chatContainer.querySelectorAll('mark.pinned-highlight');
    for (const mark of marks) {
        if (mark.textContent === text || text.startsWith(mark.textContent)) {
            mark.scrollIntoView({ behavior: 'smooth', block: 'center' });
            // Collect all marks in the same parent that belong to this highlight
            const parent = mark.parentNode;
            const allMarks = [];
            let found = false;
            for (const child of parent.childNodes) {
                if (child === mark) found = true;
                if (found && child.nodeType === Node.ELEMENT_NODE &&
                    child.tagName === 'MARK' && child.classList.contains('pinned-highlight')) {
                    allMarks.push(child);
                }
            }
            if (allMarks.length === 0) allMarks.push(mark);
            allMarks.forEach(m => {
                m.style.transition = 'background 0.3s';
                m.style.background = 'rgba(166, 120, 48, 0.35)';
                setTimeout(() => { m.style.background = ''; }, 1200);
            });
            return;
        }
    }
    // Fallback: search text nodes directly
    const bubbles = chatContainer.querySelectorAll('.chat-message.assistant .message-content');
    for (const bubble of bubbles) {
        if (bubble.textContent.includes(text)) {
            bubble.closest('.chat-message').scrollIntoView({ behavior: 'smooth', block: 'center' });
            return;
        }
    }
}

function scrollToCitationInChat(citation) {
    if (!citation) return;
    const badges = chatContainer.querySelectorAll('sup.citation');
    for (const badge of badges) {
        try {
            const c = JSON.parse(decodeURIComponent(badge.dataset.citation));
            if (c.agent === citation.agent && c.web_path === citation.web_path) {
                badge.scrollIntoView({ behavior: 'smooth', block: 'center' });
                badge.style.transition = 'background 0.3s';
                badge.style.background = 'rgba(166, 120, 48, 0.35)';
                setTimeout(() => { badge.style.background = ''; }, 1200);
                return;
            }
        } catch (e) { /* skip malformed */ }
    }
}

// ─── Text Selection Pin Button ──────────────────────────────
const textSelectPin = document.createElement('button');
textSelectPin.className = 'text-select-pin';
textSelectPin.innerHTML = '&#x1F4CC;<span class="text-select-pin-label">Pin</span>';
document.body.appendChild(textSelectPin);

function getActiveSessionId() {
    return activeConversationId || sessionId || '';
}

function hideTextSelectPin() {
    textSelectPin.style.display = 'none';
}

// Extract selected text, skipping citation badge and date elements
function getCleanSelectionText(sel) {
    if (!sel.rangeCount) return '';
    const range = sel.getRangeAt(0);
    const frag = range.cloneContents();
    // Remove citation badges and date spans from the clone
    frag.querySelectorAll('.citation, .citation-date').forEach(el => el.remove());
    return (frag.textContent || '').trim();
}

chatContainer.addEventListener('mouseup', (e) => {
    // Ignore if clicking on citation badges or the pin button itself
    if (e.target.closest('.citation, .text-select-pin, .step-trace, .step-list')) return;
    if (!activePatientId) return;

    const sel = window.getSelection();
    const text = getCleanSelectionText(sel);
    if (!text) { hideTextSelectPin(); return; }

    // Check if selection is inside an assistant message bubble
    if (!sel.anchorNode) { hideTextSelectPin(); return; }
    const bubble = sel.anchorNode.nodeType === Node.TEXT_NODE
        ? sel.anchorNode.parentElement.closest('.chat-message.assistant .message-bubble')
        : sel.anchorNode.closest('.chat-message.assistant .message-bubble');
    if (!bubble) { hideTextSelectPin(); return; }

    // Position above selection
    const range = sel.getRangeAt(0);
    const rect = range.getBoundingClientRect();
    textSelectPin.style.display = 'block';
    const btnW = textSelectPin.offsetWidth;
    let left = rect.left + (rect.width / 2) - (btnW / 2);
    left = Math.max(8, Math.min(left, window.innerWidth - btnW - 8));
    let top = rect.top - 36;
    if (top < 8) top = rect.bottom + 8;
    textSelectPin.style.left = `${left}px`;
    textSelectPin.style.top = `${top}px`;
});

textSelectPin.addEventListener('mousedown', async (e) => {
    e.preventDefault();
    e.stopPropagation();
    const sel = window.getSelection();
    const text = getCleanSelectionText(sel);
    if (!text || !activePatientId) return;

    const sourceSessionId = getActiveSessionId();
    hideTextSelectPin();
    await addPin(activePatientId, { type: 'text', text, source: sourceSessionId });
    sel.removeAllRanges();
});

document.addEventListener('mousedown', (e) => {
    if (e.target.closest('.text-select-pin')) return;
    hideTextSelectPin();
});

// Event listeners
sendBtn.addEventListener('click', sendMessage);
clearBtn.addEventListener('click', clearChat);
if (exportAuditBtn) {
    exportAuditBtn.addEventListener('click', exportSessionAudit);
}
attachBtn.addEventListener('click', () => fileInput.click());
fileInput.addEventListener('change', handleFileSelect);
fileRemove.addEventListener('click', removeFile);

// Update send button when typing
messageInput.addEventListener('input', updateSendButton);

// Allow Enter key to send (with Shift+Enter for new line)
messageInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        if (!sendBtn.disabled) {
            sendMessage();
        }
    }
});

// Initialize
async function startPage() {
    await loadProjectPatients();
    document.getElementById('add-patient-btn').hidden = !projectPatients;

    // Nobody is open yet, so there is no case server to talk to.
    if (projectPatients && !openProjectId) {
        renderPatientList();
        showNoPatientOpen();
        return;
    }

    connectWebSocket();
    loadPatients();
    setInterval(resyncSession, 5000);
}

startPage();

