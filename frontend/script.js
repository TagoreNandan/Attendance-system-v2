// All text from the server is shown with textContent, never innerHTML,
// so a transcript can never inject HTML into the page.

const POLL_EVERY_MS = 3000;
const POLL_FOR_AT_MOST_MS = 10 * 60 * 1000;
// Calls in these statuses are still running ("Listening": follow-up question)
const RUNNING_STATUSES = ["Calling", "Listening", "Processing"];
const LANGUAGE_NAMES = { en: "English", te: "Telugu", hi: "Hindi", auto: "Auto" };

let pollTimer = null;
let currentBatch = null; // { date, rolls: {roll: {status, language, reason}} }

const $ = (id) => document.getElementById(id);

document.addEventListener("DOMContentLoaded", async () => {
    $("dateInput").value = localDateString();

    $("loginForm").addEventListener("submit", (event) => { event.preventDefault(); login(); });
    $("logoutBtn").addEventListener("click", logout);
    $("startCallsBtn").addEventListener("click", startCalls);
    $("retryPendingBtn").addEventListener("click", retryPending);

    // Still logged in from before? (session cookie)
    const response = await fetch("/api/me");
    if (response.ok) showDashboard(await response.json());
});

function localDateString() {
    const now = new Date();
    now.setMinutes(now.getMinutes() - now.getTimezoneOffset());
    return now.toISOString().split("T")[0];
}

// Fetch wrapper: sends the session cookie and returns to login on 401
async function api(path, options = {}) {
    const response = await fetch(path, { credentials: "same-origin", ...options });
    if (response.status === 401) {
        showLogin();
        throw new Error("Please log in again.");
    }
    let data = null;
    try { data = await response.json(); } catch (e) { /* empty body */ }
    if (!response.ok) {
        throw new Error((data && data.detail) || `Request failed (${response.status})`);
    }
    return data;
}

function postJson(path, body) {
    return api(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
    });
}

// ---------------- LOGIN ----------------

async function login() {
    const email = $("emailInput").value.toLowerCase().trim();
    const password = $("passwordInput").value;
    $("loginError").classList.add("hidden");

    try {
        const response = await fetch("/api/login", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ email, password }),
        });
        const data = await response.json();
        if (!response.ok) {
            $("loginError").textContent = data.detail || "Invalid email or password.";
            $("loginError").classList.remove("hidden");
            return;
        }
        $("passwordInput").value = "";
        showDashboard(data);
    } catch (e) {
        $("loginError").textContent = "Network failure: could not reach the server.";
        $("loginError").classList.remove("hidden");
    }
}

async function logout() {
    stopPolling();
    try { await fetch("/api/logout", { method: "POST" }); } catch (e) { /* ignore */ }
    $("rolls").value = "";
    $("status").className = "status-box hidden";
    $("liveStatus").classList.add("hidden");
    showLogin();
}

function showDashboard(user) {
    $("facultyNameDisplay").textContent = user.name;
    $("subject").value = user.subject;
    $("loginView").classList.remove("active");
    $("loginView").style.display = "none";
    $("dashboardView").classList.remove("hidden");
    $("dashboardView").classList.add("active");
    fetchWorksheets();
}

function showLogin() {
    stopPolling();
    $("dashboardView").classList.remove("active");
    $("dashboardView").classList.add("hidden");
    $("loginView").style.display = "flex";
    $("loginView").classList.add("active");
}

// ---------------- START CALLS ----------------

async function startCalls() {
    const yearDropdown = $("className");
    const rolls = $("rolls").value.split(/[\s,]+/).filter((r) => r.trim() !== "");

    if (rolls.length === 0) {
        showStatus("Error: Please enter at least one roll number.", "error");
        return;
    }

    const btn = $("startCallsBtn");
    const btnText = btn.querySelector(".btn-text");
    btn.disabled = true;
    btnText.textContent = "Initiating...";
    $("callSpinner").classList.remove("hidden");
    $("status").classList.add("hidden");

    try {
        const data = await postJson("/start-calls", {
            department: $("department").value,
            section: $("section").value,
            year: yearDropdown.options[yearDropdown.selectedIndex].textContent.trim(),
            date: $("dateInput").value,
            rolls,
        });

        const failed = data.results.filter((r) => r.status !== "Calling");
        const lines = data.results.map((r) => `• ${r.roll}: ${r.status}`);
        showStatus("Transmission Results:\n" + lines.join("\n"), failed.length ? "error" : "success");

        startBatch(data.date, data.results);
        setTimeout(fetchWorksheets, 2500);
    } catch (e) {
        showStatus(`Error: ${e.message}`, "error");
    } finally {
        btn.disabled = false;
        btnText.textContent = "Initiate Calls";
        $("callSpinner").classList.add("hidden");
    }
}

function showStatus(message, type) {
    const statusBox = $("status");
    statusBox.textContent = message;
    statusBox.className = `status-box ${type}`;
}

// ---------------- LIVE CALL STATUS ----------------

function startBatch(date, results) {
    currentBatch = { date, rolls: {} };
    results.forEach((r) => {
        currentBatch.rolls[r.roll] = { status: r.status, language: r.language || "", reason: "" };
    });
    renderLiveStatus();

    const calling = results.some((r) => r.status === "Calling");
    if (calling) startPolling();
    else $("liveStatus").classList.add("hidden");
}

function startPolling() {
    // Only ever one interval
    if (pollTimer !== null) clearInterval(pollTimer);
    $("liveStatus").classList.remove("hidden");
    const startedAt = Date.now();
    $("liveStatusNote").textContent = "Updating every 3 seconds…";

    pollTimer = setInterval(async () => {
        if (Date.now() - startedAt > POLL_FOR_AT_MOST_MS) {
            stopPolling();
            showStatus("Stopped following the calls after 10 minutes. Check the transcripts for results.", "error");
            return;
        }
        try {
            const data = await api(`/results?date=${encodeURIComponent(currentBatch.date)}`);
            Object.keys(currentBatch.rolls).forEach((roll) => {
                const row = currentBatch.rolls[roll];
                if (RUNNING_STATUSES.includes(row.status)) {
                    if (data[roll]) Object.assign(row, data[roll]);
                }
            });
            renderLiveStatus();
            if (allCallsFinished()) {
                stopPolling();
                showStatus("All calls finished:\n" + Object.entries(currentBatch.rolls)
                    .map(([roll, row]) => `• ${roll}: ${row.status}${row.reason ? " – " + row.reason : ""}`)
                    .join("\n"), "success");
                fetchWorksheets();
            }
        } catch (e) {
            stopPolling();
            showStatus(`Error: ${e.message}`, "error");
        }
    }, POLL_EVERY_MS);
}

function stopPolling() {
    if (pollTimer !== null) {
        clearInterval(pollTimer);
        pollTimer = null;
    }
    // The table is only shown while calls are running
    $("liveStatus").classList.add("hidden");
}

function allCallsFinished() {
    return Object.values(currentBatch.rolls).every(
        (row) => !RUNNING_STATUSES.includes(row.status)
    );
}

function renderLiveStatus() {
    const tbody = $("liveStatusBody");
    tbody.replaceChildren();
    Object.entries(currentBatch.rolls).forEach(([roll, row]) => {
        const tr = document.createElement("tr");
        if (row.needs_review) tr.classList.add("needs-review");
        if (row.status === "Check answer") tr.classList.add("check-answer");
        addCell(tr, roll, "strong");
        addCell(tr, row.status);
        addCell(tr, LANGUAGE_NAMES[row.language] || row.language || "—");
        addReasonCell(tr, row.reason);
        tbody.appendChild(tr);
    });
    $("liveStatus").classList.remove("hidden");
}

// ---------------- TRANSCRIPT VIEWER ----------------

async function updatePendingButton() {
    try {
        const data = await api("/api/pending-count");
        $("retryPendingBtn").classList.toggle("hidden", !data.pending);
        $("retryPendingBtn").textContent = `Retry unsaved rows (${data.pending})`;
    } catch (e) {
        $("retryPendingBtn").classList.add("hidden");
    }
}

async function fetchWorksheets() {
    updatePendingButton();
    const listEl = $("sheetList");
    try {
        const sheets = await api("/api/worksheets");
        listEl.replaceChildren();

        if (!sheets || sheets.length === 0) {
            listEl.appendChild(textItem("No sheets found."));
            return;
        }

        // Newest first (titles start with YYYY-MM-DD)
        sheets.sort((a, b) => b.title.localeCompare(a.title));
        sheets.forEach((sheet) => {
            const li = document.createElement("li");
            li.textContent = sheet.title;
            li.addEventListener("click", () => loadSheetData(sheet.title, li));
            listEl.appendChild(li);
        });
    } catch (e) {
        listEl.replaceChildren(textItem(`Failed to load sheets: ${e.message}`));
    }
}

function textItem(text) {
    const li = document.createElement("li");
    li.className = "loading-text";
    li.textContent = text;
    return li;
}

async function loadSheetData(title, listItemElement) {
    document.querySelectorAll(".sheet-list li").forEach((li) => li.classList.remove("active-sheet"));
    if (listItemElement) listItemElement.classList.add("active-sheet");

    const placeholder = $("tablePlaceholder");
    const table = $("transcriptTable");
    const spinner = $("tableSpinner");
    const tbody = $("transcriptBody");

    placeholder.classList.add("hidden");
    table.classList.add("hidden");
    spinner.classList.remove("hidden");
    tbody.replaceChildren();

    try {
        const data = await api(`/api/worksheets/${encodeURIComponent(title)}`);
        spinner.classList.add("hidden");

        if (!data || data.length === 0) {
            placeholder.textContent = "No records found in this transcript.";
            placeholder.classList.remove("hidden");
            return;
        }

        data.forEach((row) => {
            const tr = document.createElement("tr");
            if (String(row.needs_review).toUpperCase() === "TRUE") tr.classList.add("needs-review");
            // Short or low-confidence answer: may be a network announcement
            if (row.call_status === "CHECK_ANSWER") tr.classList.add("check-answer");
            addCell(tr, row.time || "—");
            addCell(tr, row.roll || "N/A", "strong");
            addCell(tr, LANGUAGE_NAMES[row.language] || row.language || "—");
            addReasonCell(tr, row.reason);
            addCell(tr, row.call_status || "—");
            // Old sheets only have "transcript"
            addCell(tr, row.original_transcript || row.transcript || "—", "small", "multilingual");
            addEnglishCell(tr, row);
            tbody.appendChild(tr);
        });
        table.classList.remove("hidden");
    } catch (e) {
        spinner.classList.add("hidden");
        placeholder.textContent = `Error loading transcript data: ${e.message}`;
        placeholder.classList.remove("hidden");
    }
}

function addCell(tr, text, wrapperTag, className) {
    const td = document.createElement("td");
    const target = wrapperTag ? document.createElement(wrapperTag) : td;
    target.textContent = text;
    if (className) td.classList.add(className);
    if (wrapperTag) td.appendChild(target);
    tr.appendChild(td);
}

function addReasonCell(tr, reason) {
    const td = document.createElement("td");
    const span = document.createElement("span");
    span.className = getColorForReason(reason);
    span.textContent = reason || "Pending";
    td.appendChild(span);
    tr.appendChild(td);
}

// "English" shows what the parent meant. The word-for-word translation and
// the possibly misheard words are hidden under "literal" until expanded.
function addEnglishCell(tr, row) {
    const meaning = row.english_meaning || row.english_text || (row.language === "en" ? row.transcript : "") || "—";
    const literal = row.english_literal && row.english_literal !== meaning ? row.english_literal : "";
    const misheard = row.likely_misheard || "";
    const td = document.createElement("td");
    const text = document.createElement("small");
    text.textContent = meaning;
    td.appendChild(text);

    if (literal || misheard) {
        if (literal) td.title = `Literal translation: ${literal}`;
        const details = document.createElement("details");
        details.className = "literal";
        const summary = document.createElement("summary");
        summary.textContent = "literal";
        details.appendChild(summary);
        if (literal) details.appendChild(detailLine(literal));
        if (misheard) details.appendChild(detailLine(`Misheard: ${misheard}`));
        td.appendChild(details);
    }
    tr.appendChild(td);
}

// One line inside the "literal" section, in the row's normal small text
function detailLine(content) {
    const line = document.createElement("small");
    line.className = "detail-line";
    line.textContent = content;
    return line;
}

function getColorForReason(reason) {
    if (!reason) return "status-text pending";
    const r = reason.toString().toUpperCase();
    if (r.includes("PARENT_UNAWARE")) return "status-text unaware";
    if (r.includes("SICK")) return "status-text sick";
    if (r.includes("TRAVEL")) return "status-text travel";
    if (r.includes("FUNCTION")) return "status-text fn";
    return "status-text pending";
}

async function retryPending() {
    try {
        const result = await postJson("/api/retry-pending", {});
        showStatus(`Saved ${result.saved} queued row(s); ${result.still_pending} still waiting.`,
            result.still_pending ? "error" : "success");
        if (result.saved) fetchWorksheets();
    } catch (e) {
        showStatus(`Error: ${e.message}`, "error");
    }
}
