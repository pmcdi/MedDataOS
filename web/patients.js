// The patients of the project in the sidebar: listing, adding, renaming, removing
// and opening them. The list comes from the gateway. Started on one folder
// (serve <folder>) there is no gateway, and the sidebar shows that one case.

// Where the gateway is: this page's own folder, without the open patient's part.
const PROJECT_BASE = APP_BASE.replace(/\/p\/[^/]*$/, '');
const openProjectId = APP_BASE === PROJECT_BASE ? null : decodeURIComponent(APP_BASE.split('/').pop());
const PARALLEL_UPLOADS = 4;

let projectPatients = null;  // [{id, name, status, folder}], or null without a gateway
let projectIsLocal = false;  // only this machine can reach the page, so paths are allowed
let openingId = null;        // the patient whose server is being started
let chosenFiles = [];        // files of the folder picked in the add dialog
let uploadRunning = false;
let uploadCancelled = false;
let nameWasTyped = false;    // the user typed a name, so the folder no longer fills it in
let editedPatient = null;    // the patient shown in the edit dialog

const byId = (id) => document.getElementById(id);
const addDialog = byId('add-patient-dialog');
const editDialog = byId('edit-patient-dialog');

// ─── The list ───────────────────────────────────────────────
async function loadProjectPatients() {
    try {
        const response = await fetch(`${PROJECT_BASE}/patients.json`);
        if (!response.ok) return;
        const answer = await response.json();
        projectPatients = answer.patients;
        projectIsLocal = answer.local;
    } catch (error) {
        console.error('Failed to load the patient list:', error);
    }
}

function openProjectPatient() {
    return (projectPatients || []).find(row => row.id === openProjectId);
}

// Draw the list again after a change, leaving the open patient's chats as they were.
async function refreshProjectPatients() {
    await loadProjectPatients();
    const wasExpanded = !!sidebarContent.querySelector('.sidebar-patient.expanded');
    renderPatientList();

    const openElement = sidebarContent.querySelector('.sidebar-patient[data-patient-id]');
    if (wasExpanded && openElement) await togglePatient(openElement);
    if (!openProjectId) showNoPatientOpen();
}

// A patient on the list whose case is not the one this page shows.
function closedPatientElement(row) {
    const element = document.createElement('div');
    element.className = 'sidebar-patient';
    element.dataset.projectId = row.id;

    const header = document.createElement('div');
    header.className = 'sidebar-patient-header';

    const link = document.createElement('a');
    link.className = 'sidebar-patient-link';
    link.href = `${PROJECT_BASE}/p/${encodeURIComponent(row.id)}/`;
    link.title = row.folder || row.name;
    link.innerHTML = `
        <span class="sidebar-patient-arrow">▶</span>
        <span class="sidebar-patient-name">${escapeHtml(row.name)}</span>
        <span class="sidebar-patient-meta"></span>`;

    const note = row.status === 'open' ? '' : row.status;
    link.querySelector('.sidebar-patient-meta').textContent = openingId === row.id ? 'opening…' : note;
    link.addEventListener('click', (event) => {
        // A new tab or window is the browser's to open.
        if (event.ctrlKey || event.metaKey || event.shiftKey) return;
        event.preventDefault();
        openPatient(row);
    });

    header.append(link);
    addEditButton(header, row);
    element.append(header);
    return element;
}

function addEditButton(header, row) {
    if (!projectIsLocal || !row) return;
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn-edit-patient';
    button.textContent = '⋯';
    button.title = 'Rename or remove';
    button.setAttribute('aria-label', `Rename or remove ${row.name}`);
    button.addEventListener('click', (event) => {
        event.stopPropagation();  // the header would expand or collapse
        showEditDialog(row);
    });
    header.append(button);
}

function sayInSidebar(text, isError = false) {
    byId('sidebar-message').textContent = text;
    byId('sidebar-message').classList.toggle('error', isError);
}

// The main area when MedDataOS is running with no patient open.
function showNoPatientOpen() {
    document.body.classList.add('no-patient');
    const anyone = projectPatients.length > 0;
    chatContainer.innerHTML = `
        <div class="empty-state">
            <div class="empty-state-icon">⚕</div>
            <div class="empty-state-text">${anyone ? 'Choose a patient on the left' : 'No patients yet'}</div>
            ${anyone ? '' : '<button type="button" class="btn-dialog primary">Add a patient</button>'}
        </div>`;
    chatContainer.querySelector('button')?.addEventListener('click', showAddDialog);
}

// ─── Opening ────────────────────────────────────────────────
// Asking for a patient's page starts their server. It answers 503 until the folder
// has been read, so the page stays here and moves only once there is a case to show.
async function openPatient(row) {
    if (openingId === row.id) return;
    openingId = row.id;
    sayInSidebar('');
    renderOpening();
    const url = `${PROJECT_BASE}/p/${encodeURIComponent(row.id)}/`;

    while (openingId === row.id) {
        let response;
        try {
            response = await fetch(url);
        } catch {
            stopOpening('MedDataOS is not answering.');
            return;
        }

        // Another patient was clicked meanwhile.
        if (openingId !== row.id) return;

        if (response.ok) {
            window.location.href = url;
            return;
        }

        if (response.status !== 503) {
            const notice = new DOMParser().parseFromString(await response.text(), 'text/html');
            const parts = [...notice.querySelectorAll('h1, p')].slice(0, 2);
            stopOpening(parts.map(part => part.textContent).join('. ') || 'Could not open this patient.');
            return;
        }

        await new Promise(resolve => setTimeout(resolve, 500));
    }
}

function renderOpening() {
    sidebarContent.querySelectorAll('[data-project-id]').forEach(element => {
        const meta = element.querySelector('.sidebar-patient-meta');
        if (element.dataset.projectId === openingId) meta.textContent = 'opening…';
        else if (meta.textContent === 'opening…') meta.textContent = '';
    });
}

function stopOpening(problem = '') {
    openingId = null;
    renderOpening();
    sayInSidebar(problem, true);
}

// The browser may bring this page back as it was left, in the middle of opening.
window.addEventListener('pageshow', (event) => {
    if (event.persisted && projectPatients) {
        stopOpening();
        refreshProjectPatients();
    }
});

// ─── Requests ───────────────────────────────────────────────
async function askProject(method, path, body) {
    const response = await fetch(`${PROJECT_BASE}/${path}`, { method, body });
    const answer = await response.json().catch(() => ({}));
    if (!response.ok) {
        const error = new Error(answer.error || `The server answered ${response.status}`);
        error.answer = answer;
        throw error;
    }
    return answer;
}

function sayInDialog(dialog, text, isError = false) {
    const message = dialog.querySelector('.dialog-message');
    message.textContent = text;
    message.classList.toggle('error', isError);
}

// ─── Adding ─────────────────────────────────────────────────
function showAddDialog() {
    byId('add-patient-form').reset();
    chosenFiles = [];
    nameWasTyped = false;
    byId('add-path-row').hidden = !projectIsLocal;
    byId('add-shared-note').hidden = projectIsLocal;
    sayInDialog(addDialog, '');
    showChosenFolder();
    offerEarlier(false);
    addDialog.showModal();
}

function offerEarlier(on) {
    byId('add-earlier').hidden = !on;
    byId('add-submit').hidden = on;
}

// The chosen folder's name and files, each path without that name. Hidden files
// (.DS_Store) are left out.
function chosenFolder() {
    const entries = [];
    let folder = '';

    for (const file of chosenFiles) {
        const parts = file.webkitRelativePath.split('/');
        folder = parts.shift();
        if (!parts.some(part => part.startsWith('.'))) entries.push({ path: parts.join('/'), file });
    }
    const size = entries.reduce((sum, entry) => sum + entry.file.size, 0);
    return { folder, entries, size };
}

function showChosenFolder() {
    const { folder, entries, size } = chosenFolder();
    const summary = `${folder}: ${entries.length} files, ${(size / 1024 ** 2).toFixed(1)} MB`;
    byId('add-chosen').textContent = chosenFiles.length ? summary : '';

    if (!nameWasTyped) {
        const typedFolder = byId('add-path').value.trim().replace(/\/+$/, '').split('/').pop();
        byId('add-name').value = chosenFiles.length ? folder : typedFolder;
    }
}

function setUploadRunning(on) {
    uploadRunning = on;
    uploadCancelled = false;
    for (const id of ['add-path', 'add-choose', 'add-name', 'add-submit']) byId(id).disabled = on;
    byId('add-progress').hidden = !on;
}

async function uploadFolder(folder, entries, name, onSent) {
    const query = new URLSearchParams({ name: folder });
    if (name) query.set('shown', name);
    const { upload } = await askProject('PUT', `uploads?${query}`);
    const queue = [...entries];
    let failure = null;

    const worker = async () => {
        while (queue.length && !failure) {
            if (uploadCancelled) { failure = new Error('Cancelled'); return; }
            const { path, file } = queue.shift();
            try {
                await askProject('PUT', `uploads/${upload}/file?path=${encodeURIComponent(path)}`, file);
                onSent(file.size);
            } catch (error) { failure = error; }
        }
    };

    await Promise.all(Array.from({ length: PARALLEL_UPLOADS }, worker));

    try {
        if (failure) throw failure;
        return (await askProject('PUT', `uploads/${upload}/finish?files=${entries.length}`)).added;
    } catch (error) {
        await askProject('DELETE', `uploads/${upload}`).catch(() => {});
        throw error;
    }
}

async function addChosenFolder(name) {
    const { folder, entries, size } = chosenFolder();
    if (!entries.length) throw new Error('No files found in that folder.');

    const progress = byId('add-progress');
    progress.max = size || 1;
    progress.value = 0;
    setUploadRunning(true);
    sayInDialog(addDialog, `Copying ${folder}…`);

    try {
        return await uploadFolder(folder, entries, name, (sent) => { progress.value += sent; });
    } finally {
        setUploadRunning(false);
    }
}

async function addByPath(name, restore) {
    const query = new URLSearchParams({ path: byId('add-path').value });
    if (name) query.set('name', name);
    if (restore !== undefined) query.set('restore', restore);
    return (await askProject('PUT', `patients?${query}`)).added;
}

async function submitAdd(restore) {
    if (uploadRunning) return;
    const name = byId('add-name').value.trim();

    if (!chosenFiles.length && !byId('add-path').value.trim()) {
        sayInDialog(addDialog, projectIsLocal ? 'Give a folder, or choose one.' : 'Choose a folder.', true);
        return;
    }

    offerEarlier(false);
    sayInDialog(addDialog, '');

    try {
        const added = chosenFiles.length
            ? await addChosenFolder(name)
            : await addByPath(name, restore);
        await refreshProjectPatients();
        sayInSidebar(`Added ${added.name}.`);
        addDialog.close();
    } catch (error) {
        const { earlier, suggestion } = error.answer || {};
        if (suggestion) byId('add-name').value = suggestion;
        if (earlier) {
            if (!nameWasTyped) byId('add-name').value = earlier;
            offerEarlier(true);
        }
        sayInDialog(addDialog, error.message + (suggestion ? '. Change the name, or add with the one suggested.' : ''), !earlier);
    }
}

byId('add-patient-btn').addEventListener('click', showAddDialog);
byId('add-patient-form').addEventListener('submit', (event) => { event.preventDefault(); submitAdd(); });
byId('add-restore').addEventListener('click', () => submitAdd(true));
byId('add-fresh').addEventListener('click', () => submitAdd(false));
byId('add-choose').addEventListener('click', () => byId('add-folder').click());
byId('add-name').addEventListener('input', () => { nameWasTyped = byId('add-name').value !== ''; });

byId('add-path').addEventListener('input', () => {
    // A typed path and a chosen folder are two answers to one question; the latest counts.
    chosenFiles = [];
    offerEarlier(false);
    showChosenFolder();
});
byId('add-folder').addEventListener('change', (event) => {
    chosenFiles = [...event.target.files];
    event.target.value = '';  // so choosing the same folder again still counts as a change
    byId('add-path').value = '';
    offerEarlier(false);
    sayInDialog(addDialog, '');
    showChosenFolder();
});

// While files are being copied, Cancel stops the copy and leaves the dialog open.
byId('add-cancel').addEventListener('click', () => {
    if (uploadRunning) uploadCancelled = true;
    else addDialog.close();
});
addDialog.addEventListener('cancel', (event) => { if (uploadRunning) event.preventDefault(); });
window.addEventListener('beforeunload', (event) => { if (uploadRunning) event.preventDefault(); });

// ─── Renaming and removing ──────────────────────────────────
function showEditDialog(row) {
    editedPatient = row;
    byId('edit-name').value = row.name;
    byId('edit-folder').textContent = row.folder;
    sayInDialog(editDialog, '');
    editDialog.showModal();
    byId('edit-name').select();
}

byId('edit-patient-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const row = editedPatient;
    const query = new URLSearchParams({ name: byId('edit-name').value });

    try {
        await askProject('PATCH', `patients/${encodeURIComponent(row.id)}?${query}`);
        await refreshProjectPatients();
        if (row.id === openProjectId) patients.forEach(patient => updatePatient(useGivenName(patient)));
        editDialog.close();
    } catch (error) {
        if (error.answer?.suggestion) byId('edit-name').value = error.answer.suggestion;
        sayInDialog(editDialog, error.message, true);
    }
});

byId('edit-remove').addEventListener('click', async () => {
    const row = editedPatient;

    try {
        await askProject('DELETE', `patients/${encodeURIComponent(row.id)}`);
        if (row.id === openProjectId) {
            window.location.href = `${PROJECT_BASE}/`;
            return;
        }
        await refreshProjectPatients();
        sayInSidebar(`Removed ${row.name}. Files and chats were kept.`);
        editDialog.close();
    } catch (error) { sayInDialog(editDialog, error.message, true); }
});
byId('edit-cancel').addEventListener('click', () => editDialog.close());
