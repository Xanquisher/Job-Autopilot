/**
 * Job Tracker v2 — Google Apps Script bound to the "Job Tracker v2" Google Sheet.
 *
 * The v2 pipeline (tools/jobs_v2/run.py) POSTs new jobs here. This script:
 *   - appends them to "All Jobs" (every job ever found) and to the tab for the day it was first found (e.g. "Sep 30"),
 *   - skips jobs already on a tab (hidden Key column),
 *   - keeps newest day tabs first, sorted by Fit Score,
 *   - syncs "My Status" / "Notes" edits between a day tab and "All Jobs",
 *   - lets tools/application_tracker.py set statuses from confirmation / interview / rejection emails.
 *
 * Setup: Extensions → Apps Script → paste this file → Deploy → New deployment → Web app
 *        (Execute as: Me, Who has access: Anyone) → copy the /exec URL.
 * The secret is NOT in this file (Dec 16 2026): Apps Script -> Project Settings -> Script Properties -> property
 * SHEET_V2_WEBHOOK_SECRET, value = SHEET_V2_WEBHOOK_SECRET from the .env. Pasting this file never changes it.
 */

const SECRET = PropertiesService.getScriptProperties().getProperty('SHEET_V2_WEBHOOK_SECRET') || '';   // never hard-code it here
const MAX_DAY_TABS = 45;
const HEADERS = [
  '#', 'Job Title', 'Company', 'My Status', 'Location', 'Salary', 'Job Type', 'Posted (ET)', 'Posted Ago', 'Apply Link', 'Resume',
  'Fit Score', 'Fit', 'Fit Reason', 'Work Mode', 'Level', 'Skills Mentioned', 'H1B Sponsor', 'Staffing / Contract Flag',
  'Source', 'Job Description', 'Notes', 'Found (ET)', 'Key',
];
const WIDTHS = [40, 300, 180, 105, 170, 150, 90, 130, 100, 75, 140, 70, 75, 260, 85, 130, 220, 110, 170, 150, 380, 180, 130, 60];
const PINNED_COLUMNS = 4;
const ROW_HEIGHT = 21;   // every data row the same height (one line); text is clipped, click a cell to read it  // #, Job Title, Company, My Status
// Layout before 2026-10-05 (My Status sat after Job Description); used by the one-time 'migrate' action
const OLD_HEADERS = [
  '#', 'Job Title', 'Company', 'Location', 'Salary', 'Job Type', 'Posted (ET)', 'Posted Ago', 'Apply Link',
  'Fit Score', 'Fit', 'Fit Reason', 'Work Mode', 'Level', 'Skills Mentioned', 'H1B Sponsor', 'Staffing / Contract Flag',
  'Source', 'Job Description', 'My Status', 'Notes', 'Found (ET)', 'Key',
];
const DATE_COLS = ['Posted (ET)', 'Found (ET)'];
const RESUME_FOLDER = 'Job Tracker v2 - Tailored Resumes';
// Row-independent formulas so they stay correct after sorting
const NUM_FORMULA = '=ROW()-1';
function colLetter(n) { let s = ''; while (n > 0) { const m = (n - 1) % 26; s = String.fromCharCode(65 + m) + s; n = (n - m - 1) / 26; } return s; }
const AGE_FORMULA = '=LET(p,INDEX(' + colLetter(HEADERS.indexOf('Posted (ET)') + 1) + ':' + colLetter(HEADERS.indexOf('Posted (ET)') + 1) + ',ROW()),IF(p="","",IF(NOW()-p<1/24,"< 1 hour ago",IF(NOW()-p<2,ROUND((NOW()-p)*24)&" hours ago",ROUND(NOW()-p)&" days ago"))))';
const COL = Object.fromEntries(HEADERS.map((h, i) => [h, i + 1]));
const STATUSES = ['To apply', 'Applied', 'Skipped', 'Interview', 'Rejected', 'Offer'];
// Jobs at employers with H-1B filings (DOL LCA data) or cap-exempt employers, newest posted first
const SPONSOR_TAB = 'H-1B Sponsors';
const SPONSOR_RE = /^(CAP-EXEMPT|Sponsors)/;
// High Pay tabs (Dec 12 2026): real rows like H-1B Sponsors. Stated pay > $45/hr or > $90K (top of range), posted in the last 21 days.
// Dec 16 2026: the plain 'High Pay' tab was removed; only Sponsor + High Pay is kept.
const PAY_TABS = [{ name: 'Sponsor + High Pay', sponsor: true }];
// Tabs pinned at the front, in this order; new day tabs always go right after them.
// Dec 20 2026 (the applicant): 'Cap Exempt' tab = real rows for H-1B cap-exempt employers (label starts with CAP-EXEMPT: universities,
// affiliated nonprofits, research orgs; see h1b.py cap_exempt) in networking / IT support / data center / infrastructure roles,
// posted in the last PAY_DAYS days. Same columns as the other tabs. Backfilled once by hand; kept filled by syncCapTab below.
const CAP_TAB = 'Cap Exempt';
const CAP_RE = /^CAP-EXEMPT/;
const CAP_ROLE = /network|\bnoc\b|wireless|telecom|voip|unified comm|it support|help ?desk|desktop|end[- ]user|technician|data ?cent(er|re)|infrastructure|system(s)? (admin|engineer|analyst|support|technician)|sysadmin|server|cloud|firewall|security (admin|engineer|analyst)|\bit (admin|specialist|analyst|engineer)|support (specialist|analyst|engineer)|computing|linux|windows/i;
const DC_TAB = 'Data Center';   // Dec 27 2026: data center technician jobs (run.py data center path) land here + All Jobs
const PINNED_TABS = ['All Jobs', SPONSOR_TAB, 'Sponsor + High Pay', CAP_TAB, DC_TAB];
const PAY_DAYS = 21;
// Port of pay.py top_pay/is_high, applied to the Salary cell
function payHigh(text) {
  const t = String(text || '');
  const AMT = /\$\s?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*([kK])?\b(?!\s*(?:m\b|mm\b|million|billion|b\b))/g;
  const HOUR = /per hour|\/\s?h(ou)?r|an hour|hourly|\bhr\b|per hr/i;
  const YEAR = /per year|\/\s?y(ea)?r|a year|annual|salary|base pay|base comp|pay range|compensation range|\bOTE\b|yearly/i;
  const NOISE = /bonus|stipend|equity|stock|rsu|revenue|funding|raised|budget|insurance|reimburse|tuition|relocation|signing|referral|401|match|allowance|per diem|per day|per week|per month|in assets|valuation/i;
  let a = 0, h = 0, m;
  while ((m = AMT.exec(t)) !== null) {
    let v = parseFloat(m[1].replace(/,/g, ''));
    if (m[2]) v *= 1000;
    const end = m.index + m[0].length;
    const after = t.slice(end, end + 45), before = t.slice(Math.max(0, m.index - 45), m.index);
    if (NOISE.test(after.slice(0, 14)) || NOISE.test(before.slice(-14))) continue;
    const near = before + after;
    let kind;
    if (HOUR.test(near)) kind = 'hour'; else if (YEAR.test(near) || v >= 20000) kind = 'year'; else continue;
    if (kind === 'hour' && !(v >= 8 && v <= 400)) continue;
    if (kind === 'year' && !(v >= 20000 && v <= 1500000)) continue;
    if (kind === 'year') a = Math.max(a, v); else h = Math.max(h, v);
  }
  return h > 45 || a > 90000;
}
function payWanted(r, sponsorOnly) {
  if (!payHigh(r[COL['Salary'] - 1])) return false;
  if (sponsorOnly && !SPONSOR_RE.test(String(r[COL['H1B Sponsor'] - 1]))) return false;
  const d = r[COL['Posted (ET)'] - 1] || r[COL['Found (ET)'] - 1];
  const t = d ? new Date(d).getTime() : NaN;
  return isNaN(t) || t >= Date.now() - PAY_DAYS * 86400000;
}
function capWanted(r) {
  if (!CAP_RE.test(String(r[COL['H1B Sponsor'] - 1])) || !CAP_ROLE.test(String(r[COL['Job Title'] - 1]))) return false;
  const d = r[COL['Posted (ET)'] - 1] || r[COL['Found (ET)'] - 1];
  const t = d ? new Date(d).getTime() : NaN;
  return isNaN(t) || t >= Date.now() - PAY_DAYS * 86400000;
}
/** Add the matching rows to the Cap Exempt tab if it exists (skips keys already there); newest first. */
function syncCapTab(ss, rows) {
  const sh = ss.getSheetByName(CAP_TAB);
  if (!sh) return 0;
  const added = appendNew(sh, rows.filter(capWanted)).length;
  sortBy(sh, COL['Posted (ET)'], false);
  return added;
}
/** Add the matching rows to each pay tab (skips keys already there) and keep it newest-first. */
function syncPayTabs(ss, rows) {
  PAY_TABS.forEach(t => {
    const sh = ss.getSheetByName(t.name);
    if (!sh) return;
    appendNew(sh, rows.filter(r => payWanted(r, t.sponsor)));
    sortBy(sh, COL['Posted (ET)'], false);
  });
}
const DAY_TAB_RE = /^[A-Z][a-z]{2} \d{1,2}$/;   // e.g. 'Oct 11'; only these are pruned

function doPost(e) {
  const req = JSON.parse(e.postData.contents);
  if (!SECRET) return out({ ok: false, error: 'secret not set in Script Properties' });
  if (req.secret !== SECRET) return out({ ok: false, error: 'bad secret' });
  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const ss = SpreadsheetApp.getActiveSpreadsheet();
    if (ss.getSpreadsheetTimeZone() !== 'America/New_York') ss.setSpreadsheetTimeZone('America/New_York');
    ss.setRecalculationInterval(SpreadsheetApp.RecalculationInterval.HOUR);  // keeps "Posted Ago" current
    ensureResumeColumn(ss);
    if (req.rows) req.rows = req.rows.map(r => r.length === HEADERS.length - 1
      ? r.slice(0, COL['Resume'] - 1).concat([''], r.slice(COL['Resume'] - 1)) : r);
    if (req.action === 'ping') return out({ ok: true, url: ss.getUrl(), version: '2026-12-27 save-status' });
    if (req.action === 'save_status') return out(Object.assign({ ok: true }, saveStatus(req)));   // Dec 27 2026: status text file on Drive
    if (req.action === 'repair_tab') { const t = ss.getSheetByName(req.tab); if (!t) return out({ ok: false, error: 'no tab ' + req.tab }); ensureSheet(ss, req.tab, 0); sortBy(t, COL['Fit Score'], false); return out({ ok: true }); }
    if (req.action === 'migrate') return out({ ok: true, report: migrateLayout(ss) });
    if (req.action === 'normalize_rows') return out({ ok: true, report: normalizeRows(ss) });
    if (req.action === 'sort_all') { sortBy(ss.getSheetByName('All Jobs'), COL['Posted (ET)'], false); return out({ ok: true }); }
    if (req.action === 'dedupe_keys') return out({ ok: true, report: dedupeKeys(ss, !!req.dry_run) });
    if (req.action === 'save_resume') return out(Object.assign({ ok: true }, saveResume(ss, req)));
    if (req.action === 'h1b_sync') return out({ ok: true, report: h1bSync(ss, req.updates || {}) });
    if (req.action === 'set_status') {  // {key, status, note}: update every tab; never downgrades a status
      return out({ ok: true, updated: setStatus(ss, req.key, req.status, req.note, req.force, req.remove_note) });
    }
    if (req.action === 'set_description') {  // {key, description}: fill the Job Description cell on every tab, only when empty or short
      return out({ ok: true, updated: setDescription(ss, req.key, req.description) });
    }
    if (req.action === 'keys') {  // cheap: just the Key column of All Jobs
      const sh = ss.getSheetByName('All Jobs');
      return out({ ok: true, keys: sh ? Array.from(keysOf(sh)) : [] });
    }
    if (req.action === 'read') {  // {tab, limit}: displayed values, for verification and status tracking
      const sh = ss.getSheetByName(req.tab || 'All Jobs');
      if (!sh) return out({ ok: false, error: 'no tab ' + req.tab, tabs: ss.getSheets().map(x => x.getName()) });
      const n = Math.min(sh.getLastRow(), (req.limit || 500) + 1);
      return out({ ok: true, tabs: ss.getSheets().map(x => x.getName()),
                   rows: n ? sh.getRange(1, 1, n, HEADERS.length).getDisplayValues() : [] });
    }
    if (req.action === 'delete_keys') return out({ ok: true, deleted: deleteRows(ss, (r, keys) => keys.has(r[COL['Key'] - 1]), new Set(req.keys || [])) });
    if (req.action === 'delete_where') {  // {column, equals}: remove rows whose column equals a value (e.g. blank Company)
      const c = COL[req.column];
      if (!c) return out({ ok: false, error: 'unknown column ' + req.column });
      return out({ ok: true, deleted: deleteRows(ss, r => String(r[c - 1]) === String(req.equals ?? ''), null) });
    }
    // Unknown action or no target tab: refuse instead of creating a stray tab
    if (req.action) return out({ ok: false, error: 'unknown action ' + req.action + ' (old script version deployed?)' });
    if (!req.tab) return out({ ok: false, error: 'missing tab' });
    const VERSION = '2026-12-27 save-status';
    const all = ensureSheet(ss, 'All Jobs', 0);
    const day = ensureSheet(ss, req.tab, PINNED_TABS.filter(n => ss.getSheetByName(n)).length);   // new day tabs go right after the pinned tabs
    pinTabs(ss);
    const rows = req.rows || [];
    const addedAll = appendNew(all, rows);
    // Each job lives on exactly one day tab: the day it was first found
    const newSet = new Set(addedAll);
    const addedDay = appendNew(day, rows.filter(r => newSet.has(r[COL['Key'] - 1])));
    sortBy(day, COL['Fit Score'], false);
    sortBy(all, COL['Posted (ET)'], false);
    const sp = ss.getSheetByName(SPONSOR_TAB);
    if (sp) {
      appendNew(sp, rows.filter(r => newSet.has(r[COL['Key'] - 1]) && SPONSOR_RE.test(String(r[COL['H1B Sponsor'] - 1]))));
      sortBy(sp, COL['Posted (ET)'], false);
    }
    syncPayTabs(ss, rows.filter(r => newSet.has(r[COL['Key'] - 1])));
    syncCapTab(ss, rows.filter(r => newSet.has(r[COL['Key'] - 1])));
    pruneDayTabs(ss);
    return out({ ok: true, url: ss.getUrl(), dayTabGid: day.getSheetId(), addedAll: addedAll, addedDay: addedDay.length });
  } finally {
    lock.releaseLock();
  }
}

/** Delete matching data rows on every tab (bottom-up so row numbers stay valid). */
function deleteRows(ss, match, arg) {
  let n = 0;
  ss.getSheets().forEach(sh => {
    const last = sh.getLastRow();
    if (last < 2 || sh.getRange(1, COL['Key']).getValue() !== 'Key') return;
    const vals = sh.getRange(2, 1, last - 1, HEADERS.length).getValues();
    for (let i = vals.length - 1; i >= 0; i--) {
      if (vals[i][COL['Key'] - 1] && match(vals[i], arg)) { sh.deleteRow(i + 2); n++; }
    }
  });
  return n;
}

// Higher rank wins, so an automated "Applied" never overwrites "Interview" or "Offer".
const STATUS_RANK = { '': 0, 'To apply': 1, 'Skipped': 2, 'Applied': 3, 'Rejected': 4, 'Interview': 5, 'Offer': 6 };

// force: set the status even if lower (used to correct a misread email); remove_note: drop note lines containing it
function setDescription(ss, key, desc) {
  let n = 0;
  ss.getSheets().forEach(sh => {
    const last = sh.getLastRow();
    if (last < 2 || sh.getRange(1, COL['Key']).getValue() !== 'Key') return;
    const keys = sh.getRange(2, COL['Key'], last - 1, 1).getValues();
    for (let i = 0; i < keys.length; i++) {
      if (keys[i][0] !== key) continue;
      const cell = sh.getRange(i + 2, COL['Job Description']);
      if (String(cell.getValue() || '').length < 400) { cell.setValue(String(desc || '').slice(0, 3000)); n++; }
    }
  });
  return n;
}

function setStatus(ss, key, status, note, force, removeNote) {
  let n = 0;
  ss.getSheets().forEach(sh => {
    const last = sh.getLastRow();
    if (last < 2 || sh.getRange(1, COL['Key']).getValue() !== 'Key') return;
    const keys = sh.getRange(2, COL['Key'], last - 1, 1).getValues();
    for (let i = 0; i < keys.length; i++) {
      if (keys[i][0] !== key) continue;
      const row = i + 2;
      const cur = String(sh.getRange(row, COL['My Status']).getValue() || '');
      if (status && (force || (STATUS_RANK[status] || 0) > (STATUS_RANK[cur] || 0))) sh.getRange(row, COL['My Status']).setValue(status);
      if (removeNote) {
        const cell = sh.getRange(row, COL['Notes']);
        cell.setValue(String(cell.getValue() || '').split('\n').filter(l => l.indexOf(removeNote) === -1).join('\n'));
      }
      if (note) {
        const notesCell = sh.getRange(row, COL['Notes']);
        const existing = String(notesCell.getValue() || '');
        if (existing.indexOf(note) === -1) notesCell.setValue(existing ? existing + '\n' + note : note);
      }
      n++;
    }
  });
  return n;
}

/** One-time: convert tabs from OLD_HEADERS layout to HEADERS layout without losing any data. */
function migrateLayout(ss) {
  const report = [];
  ss.getSheets().forEach(sh => {
    const lastCol = sh.getLastColumn();
    if (lastCol < 1) return;
    const head = sh.getRange(1, 1, 1, lastCol).getValues()[0].map(String);
    if (head.join('|') === HEADERS.join('|')) { sh.setFrozenColumns(PINNED_COLUMNS); report.push(sh.getName() + ': already new'); return; }
    if (head.join('|') !== OLD_HEADERS.join('|')) { report.push(sh.getName() + ': skipped (unknown layout)'); return; }
    sh.setFrozenColumns(0);
    const from = OLD_HEADERS.indexOf('My Status') + 1;           // 20
    const to = HEADERS.indexOf('My Status') + 1;                  // 4
    sh.moveColumns(sh.getRange(1, from, sh.getMaxRows(), 1), to);
    const now = sh.getRange(1, 1, 1, HEADERS.length).getValues()[0].map(String);
    if (now.join('|') !== HEADERS.join('|')) { report.push(sh.getName() + ': MOVE CHECK FAILED ' + now.join(',')); return; }
    WIDTHS.forEach((w, i) => sh.setColumnWidth(i + 1, w));
    sh.setFrozenColumns(PINNED_COLUMNS);
    const last = sh.getLastRow();
    if (last >= 2) {
      sh.getRange(2, COL['Posted Ago'], last - 1, 1).setFormula(AGE_FORMULA);   // re-point at the moved Posted (ET)
      sh.getRange(2, COL['#'], last - 1, 1).setFormula(NUM_FORMULA);
    }
    const n = sh.getMaxRows();
    const score = sh.getRange(2, COL['Fit Score'], n - 1, 1);
    sh.setConditionalFormatRules([
      SpreadsheetApp.newConditionalFormatRule().whenNumberGreaterThanOrEqualTo(75).setBackground('#C6EFCE').setRanges([score]).build(),
      SpreadsheetApp.newConditionalFormatRule().whenNumberBetween(55, 74).setBackground('#FFEB9C').setRanges([score]).build(),
    ]);
    sh.getRange(2, COL['My Status'], n - 1, 1).setDataValidation(
      SpreadsheetApp.newDataValidation().requireValueInList(STATUSES, true).setAllowInvalid(true).build());
    sh.getRange(2, COL['Job Description'], n - 1, 1).setWrapStrategy(SpreadsheetApp.WrapStrategy.CLIP);
    report.push(sh.getName() + ': migrated ' + Math.max(0, last - 1) + ' rows');
  });
  return report;
}

/**
 * updates = {key: [h1bLabel, fitScore]}: set H1B Sponsor + Fit Score on every tab, then make sure the
 * sponsor tab holds every All Jobs row whose label shows H-1B filings (newest posted first).
 */
function h1bSync(ss, updates) {
  const report = [];
  ss.getSheets().forEach(sh => {
    const last = sh.getLastRow();
    if (last < 2 || sh.getRange(1, COL['Key']).getValue() !== 'Key') return;
    const keys = sh.getRange(2, COL['Key'], last - 1, 1).getValues();
    const h1b = sh.getRange(2, COL['H1B Sponsor'], last - 1, 1);
    const fit = sh.getRange(2, COL['Fit Score'], last - 1, 1);
    const hv = h1b.getValues(), fv = fit.getValues();
    let n = 0;
    keys.forEach((k, i) => {
      const u = updates[k[0]];
      if (!u) return;
      hv[i][0] = u[0];
      if (u[1] !== null && u[1] !== '') fv[i][0] = u[1];
      n++;
    });
    if (n) { h1b.setValues(hv); fit.setValues(fv); }
    report.push(sh.getName() + ': ' + n);
  });
  const all = ss.getSheetByName('All Jobs');
  const sp = ensureSheet(ss, SPONSOR_TAB, 1);
  const last = all.getLastRow();
  if (last >= 2) {
    const range = all.getRange(2, 1, last - 1, HEADERS.length);
    const vals = range.getValues(), forms = range.getFormulas();
    const rows = vals.map((r, i) => r.map((v, j) => forms[i][j] || v))   // keep =HYPERLINK apply links
      .filter(r => SPONSOR_RE.test(String(r[COL['H1B Sponsor'] - 1])));
    report.push(SPONSOR_TAB + ': ' + appendNew(sp, rows).length + ' added of ' + rows.length + ' qualifying');
  }
  sortBy(sp, COL['Posted (ET)'], false);
  if (last >= 2) {
    const range = all.getRange(2, 1, last - 1, HEADERS.length);
    const vals = range.getValues(), forms = range.getFormulas();
    const rows = vals.map((r, i) => r.map((v, j) => forms[i][j] || v));
    PAY_TABS.forEach(t => {
      const sh = ss.getSheetByName(t.name);
      if (!sh) return;
      const before = keysOf(sh).size;
      appendNew(sh, rows.filter(r => payWanted(r, t.sponsor)));
      sortBy(sh, COL['Posted (ET)'], false);
      report.push(t.name + ': ' + (keysOf(sh).size - before) + ' added');
    });
    report.push(CAP_TAB + ': ' + syncCapTab(ss, rows) + ' added');
  }
  return report;
}

/** One-time per tab: insert the Resume column right after Apply Link (keeps all data and formulas). */
function ensureResumeColumn(ss) {
  const props = PropertiesService.getScriptProperties();
  if (props.getProperty('layout') === 'resume-v1') return;
  ss.getSheets().forEach(sh => {
    const lastCol = sh.getLastColumn();
    if (lastCol < 1) return;
    const head = sh.getRange(1, 1, 1, lastCol).getValues()[0].map(String);
    if (head.indexOf('Key') === -1 || head.indexOf('Resume') !== -1) return;
    const apply = head.indexOf('Apply Link') + 1;
    if (!apply) return;
    sh.insertColumnAfter(apply);
    sh.getRange(1, apply).copyFormatToRange(sh, apply + 1, apply + 1, 1, 1);
    sh.getRange(1, apply + 1).setValue('Resume');
    sh.setColumnWidth(apply + 1, WIDTHS[COL['Resume'] - 1]);
  });
  props.setProperty('layout', 'resume-v1');
}

function resumeFolder() {
  const it = DriveApp.getFoldersByName(RESUME_FOLDER);
  return it.hasNext() ? it.next() : DriveApp.createFolder(RESUME_FOLDER);
}

/** Run once from the Apps Script editor (select it, click Run) to grant Google Drive access. */
function authorizeDrive() { resumeFolder(); }

/** {key, name, pdf, docx (base64), match_before, match_after, prep[], missing[]}: save to Drive, link on every tab. */
function saveResume(ss, req) {
  const folder = resumeFolder();
  const pdf = folder.createFile(Utilities.newBlob(Utilities.base64Decode(req.pdf), 'application/pdf', req.name + '.pdf'));
  const docx = req.docx ? folder.createFile(Utilities.newBlob(Utilities.base64Decode(req.docx),
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document', req.name + '.docx')) : null;
  const label = req.match_after + '% match';
  const text = label + ' · PDF' + (docx ? ' · DOCX' : '');
  const b = SpreadsheetApp.newRichTextValue().setText(text)
    .setLinkUrl(0, label.length, pdf.getUrl())
    .setLinkUrl(label.length + 3, label.length + 6, pdf.getUrl());
  if (docx) b.setLinkUrl(label.length + 9, text.length, docx.getUrl());
  const rich = b.build();
  const note = 'Tailored resume. ATS keyword match: ' + req.match_before + '% (base) -> ' + req.match_after + '%' +
    ((req.prep || []).length ? '\nAdded from the job description (prep these before an interview): ' + req.prep.join(', ') : '') +
    ((req.missing || []).length ? '\nStill not on the resume: ' + req.missing.join(', ') : '');
  let n = 0;
  ss.getSheets().forEach(sh => {
    const last = sh.getLastRow();
    if (last < 2 || sh.getRange(1, COL['Key']).getValue() !== 'Key') return;
    const keys = sh.getRange(2, COL['Key'], last - 1, 1).getValues();
    keys.forEach((k, i) => {
      if (k[0] !== req.key) return;
      sh.getRange(i + 2, COL['Resume']).setRichTextValue(rich).setNote(note);
      n++;
    });
  });
  return { pdf_url: pdf.getUrl(), docx_url: docx ? docx.getUrl() : '', updated: n };
}

/** Dec 27 2026. {name, text}: plain-text status file at the Drive root (tools/apply_agent/system_status.py posts it every
 *  2 hours). Created once, then overwritten in place so the link never changes. Nothing else is touched. */
function saveStatus(req) {
  const name = String(req.name || 'Job System Status').slice(0, 80);
  const text = String(req.text || '').slice(0, 200000);
  const it = DriveApp.getRootFolder().getFilesByName(name);
  let f = null;
  while (it.hasNext()) { const c = it.next(); if (c.getMimeType() === MimeType.PLAIN_TEXT && !c.isTrashed()) { f = c; break; } }
  if (f) f.setContent(text); else f = DriveApp.getRootFolder().createFile(name, text, MimeType.PLAIN_TEXT);
  return { url: f.getUrl(), bytes: text.length };
}

/** Remove repeated Key rows on every tab (keeps the first; its status = highest of the copies; notes merged). */
function dedupeKeys(ss, dryRun) {
  const report = [];
  ss.getSheets().forEach(sh => {
    const last = sh.getLastRow();
    if (last < 2 || sh.getRange(1, COL['Key']).getValue() !== 'Key') return;
    const vals = sh.getRange(2, 1, last - 1, HEADERS.length).getValues();
    const first = {}, drop = [];
    vals.forEach((r, i) => {
      const k = r[COL['Key'] - 1];
      if (!k) return;
      if (first[k] === undefined) { first[k] = i; return; }
      drop.push(i);
      const keep = vals[first[k]];
      const st = String(r[COL['My Status'] - 1] || ''), kst = String(keep[COL['My Status'] - 1] || '');
      if ((STATUS_RANK[st] || 0) > (STATUS_RANK[kst] || 0)) keep[COL['My Status'] - 1] = st;
      const note = String(r[COL['Notes'] - 1] || ''), kn = String(keep[COL['Notes'] - 1] || '');
      if (note && kn.indexOf(note) === -1) keep[COL['Notes'] - 1] = kn ? kn + '\n' + note : note;
    });
    if (!drop.length) return;
    report.push(sh.getName() + ': ' + drop.length);
    if (dryRun) return;
    Object.values(first).forEach(i => {
      sh.getRange(i + 2, COL['My Status']).setValue(vals[i][COL['My Status'] - 1]);
      sh.getRange(i + 2, COL['Notes']).setValue(vals[i][COL['Notes'] - 1]);
    });
    drop.sort((a, b) => b - a).forEach(i => sh.deleteRow(i + 2));
  });
  return report;
}

/** Every data row on every tab: clip text and force the standard row height. */
function normalizeRows(ss) {
  const report = [];
  ss.getSheets().forEach(sh => {
    const last = sh.getLastRow();
    if (last < 2 || sh.getRange(1, COL['Key']).getValue() !== 'Key') return;
    sh.getRange(2, 1, last - 1, HEADERS.length).setWrapStrategy(SpreadsheetApp.WrapStrategy.CLIP);
    sh.setRowHeightsForced(2, last - 1, ROW_HEIGHT);
    report.push(sh.getName() + ': ' + (last - 1) + ' rows');
  });
  return report;
}

function out(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

/** Put the pinned tabs back at the front in order (a new day tab can never push Sponsor + High Pay out of place). */
function pinTabs(ss) {
  let pos = 0;
  PINNED_TABS.forEach(n => {
    const sh = ss.getSheetByName(n);
    if (!sh) return;
    if (sh.getIndex() !== pos + 1) { ss.setActiveSheet(sh); ss.moveActiveSheet(pos + 1); }
    pos++;
  });
}

function ensureSheet(ss, name, index) {
  let sh = ss.getSheetByName(name);
  if (sh) {
    // A tab that exists without the header row (e.g. created empty beforehand) gets repaired instead of reused as is
    if (String(sh.getRange(1, 1).getValue()) !== HEADERS[0]) { sh.insertRowBefore(1); styleSheet(sh); }
    return sh;
  }
  sh = ss.insertSheet(name, index);
  styleSheet(sh);
  return sh;
}

/** Header row + formatting of a tab (row 1 must be free for the header). */
function styleSheet(sh) {
  if (sh.getFilter() != null) sh.getFilter().remove();
  sh.getRange(1, 1, 1, HEADERS.length).setValues([HEADERS])
    .setFontWeight('bold').setFontColor('#FFFFFF').setBackground('#1F3864').setWrap(true).setVerticalAlignment('middle');
  sh.setFrozenRows(1);
  sh.setFrozenColumns(PINNED_COLUMNS);
  DATE_COLS.forEach(h => sh.getRange(2, COL[h], sh.getMaxRows() - 1, 1).setNumberFormat('mmm d, h:mm am/pm'));
  sh.getRange(2, COL['#'], sh.getMaxRows() - 1, 1).setHorizontalAlignment('center');
  WIDTHS.forEach((w, i) => sh.setColumnWidth(i + 1, w));
  sh.hideColumns(COL['Key']);
  const n = sh.getMaxRows();
  sh.getRange(2, COL['Job Description'], n - 1, 1).setWrapStrategy(SpreadsheetApp.WrapStrategy.CLIP);
  sh.getRange(2, COL['My Status'], n - 1, 1).setDataValidation(
    SpreadsheetApp.newDataValidation().requireValueInList(STATUSES, true).setAllowInvalid(true).build());
  const score = sh.getRange(2, COL['Fit Score'], n - 1, 1);
  sh.setConditionalFormatRules([
    SpreadsheetApp.newConditionalFormatRule().whenNumberGreaterThanOrEqualTo(75).setBackground('#C6EFCE').setRanges([score]).build(),
    SpreadsheetApp.newConditionalFormatRule().whenNumberBetween(55, 74).setBackground('#FFEB9C').setRanges([score]).build(),
  ]);
  sh.getRange(1, 1, n, HEADERS.length).createFilter();
}

function keysOf(sh) {
  const last = sh.getLastRow();
  if (last < 2) return new Set();
  return new Set(sh.getRange(2, COL['Key'], last - 1, 1).getValues().map(r => r[0]));
}

/** Append rows whose Key isn't already on the sheet; returns the added keys. */
function appendNew(sh, rows) {
  const have = keysOf(sh);
  const fresh = rows.filter(r => { const k = r[COL['Key'] - 1]; if (have.has(k)) return false; have.add(k); return true; }).map(r => {
    const row = r.slice();
    DATE_COLS.forEach(h => { const i = COL[h] - 1; row[i] = row[i] ? new Date(row[i]) : ''; });
    row[COL['#'] - 1] = NUM_FORMULA;
    row[COL['Posted Ago'] - 1] = AGE_FORMULA;
    return row;
  });
  if (!fresh.length) return [];
  const start = sh.getLastRow() + 1;
  if (start + fresh.length > sh.getMaxRows()) sh.insertRowsAfter(sh.getMaxRows(), fresh.length + 100);
  sh.getRange(start, 1, fresh.length, HEADERS.length).setValues(fresh);
  sh.getRange(start, 1, fresh.length, HEADERS.length).setVerticalAlignment('top');
  DATE_COLS.forEach(h => sh.getRange(start, COL[h], fresh.length, 1).setNumberFormat('mmm d, h:mm am/pm'));
  sh.getRange(start, 1, fresh.length, HEADERS.length).setWrapStrategy(SpreadsheetApp.WrapStrategy.CLIP);
  sh.setRowHeightsForced(start, fresh.length, ROW_HEIGHT);
  sh.getRange(start, COL['Job Description'], fresh.length, 1).setWrapStrategy(SpreadsheetApp.WrapStrategy.CLIP);
  sh.getRange(start, COL['My Status'], fresh.length, 1).setDataValidation(
    SpreadsheetApp.newDataValidation().requireValueInList(STATUSES, true).setAllowInvalid(true).build());
  return fresh.map(r => r[COL['Key'] - 1]);
}

function sortBy(sh, col, asc) {
  const last = sh.getLastRow();
  if (last > 2) sh.getRange(2, 1, last - 1, HEADERS.length).sort({ column: col, ascending: asc });
}

function pruneDayTabs(ss) {
  const days = ss.getSheets().filter(s => DAY_TAB_RE.test(s.getName()));
  days.slice(MAX_DAY_TABS).forEach(s => ss.deleteSheet(s));  // newest are inserted at index 1
}

/** Simple trigger: keep My Status / Notes in sync between a day tab and All Jobs. */
function onEdit(e) {
  const sh = e.range.getSheet();
  const col = e.range.getColumn();
  if (e.range.getNumColumns() > 1 || e.range.getRow() < 2) return;
  if (col !== COL['My Status'] && col !== COL['Notes']) return;
  const key = sh.getRange(e.range.getRow(), COL['Key']).getValue();
  if (!key) return;
  const value = e.range.getValue();
  const ss = e.source;
  ss.getSheets().forEach(other => {
    if (other.getSheetId() === sh.getSheetId()) return;
    const last = other.getLastRow();
    if (last < 2) return;
    const keys = other.getRange(2, COL['Key'], last - 1, 1).getValues();
    for (let i = 0; i < keys.length; i++) {
      if (keys[i][0] === key) other.getRange(i + 2, col).setValue(value);
    }
  });
}
