// The folder the page was served from, without its trailing slash: "" when the
// server was started on one folder, "/p/<patient>" when opened from the patient
// list. Every server path the page builds starts with "/" and is
// prefixed with this, so one page works in both places.
const APP_BASE = window.location.pathname.replace(/\/[^/]*$/, '');
