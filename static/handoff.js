const form = document.getElementById('handoffForm');
const body = document.getElementById('activityRows');
const issuesBox = document.getElementById('issues');
const errorBox = document.getElementById('error');
let baseline = null;
let scheduleDocument = null;
let proposedDurations = null;
const scheduleBox = document.getElementById('scheduleResult');
const calculateButton = document.getElementById('calculateSchedule');
const downloadScheduleButton = document.getElementById('downloadSchedule');
const now = new Date();
document.getElementById('scheduleStart').value = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;

function showError(message) {
  errorBox.textContent = message;
  errorBox.hidden = !message;
}

function field(value) {
  const input = document.createElement('input');
  input.value = value == null ? '' : String(value);
  return input;
}

function cell(row, child) {
  const td = document.createElement('td');
  if (typeof child === 'string') td.textContent = child;
  else td.append(child);
  row.append(td);
  return td;
}

function render(handoff) {
  if (!baseline) baseline = handoff;
  scheduleDocument = null;
  proposedDurations = null;
  scheduleBox.hidden = true;
  calculateButton.disabled = handoff.status !== 'ready';
  document.getElementById('resultPanel').hidden = false;
  document.getElementById('summary').textContent = `${handoff.activities.length} source items · ${handoff.project_type} · rules ${handoff.rule_version}`;
  const status = document.getElementById('status');
  status.textContent = handoff.status === 'ready' ? 'Ready to export' : `${handoff.issues.length} review issue${handoff.issues.length === 1 ? '' : 's'}`;
  status.className = `status ${handoff.status}`;
  document.getElementById('jsonExport').disabled = handoff.status !== 'ready';
  document.getElementById('csvExport').disabled = handoff.status !== 'ready';
  document.getElementById('teammateExport').disabled = handoff.status !== 'ready' || handoff.project_type !== 'RWH';
  issuesBox.replaceChildren();
  for (const [id, values] of [['activityClasses', handoff.allowed_classes], ['activityLocations', handoff.allowed_locations]]) {
    const list = document.getElementById(id);
    list.replaceChildren();
    for (const value of values) {
      const option = document.createElement('option');
      option.value = value;
      list.append(option);
    }
  }
  for (const issue of handoff.issues) {
    const p = document.createElement('p');
    p.textContent = `${issue.activity_id || 'BOQ'} · ${issue.message}`;
    issuesBox.append(p);
  }
  body.replaceChildren();
  for (const activity of handoff.activities) {
    const row = document.createElement('tr');
    row.dataset.id = activity.activity_id;
    cell(row, `${activity.activity_id} · ${activity.boq_item_id}\n${activity.source.sheet}:${activity.source.row}`);
    cell(row, activity.original_description);
    for (const key of ['normalized_description', 'activity_class', 'location', 'quantity', 'unit', 'rate', 'amount']) {
      const input = field(activity[key]);
      input.dataset.key = key;
      if (key === 'activity_class') input.setAttribute('list', 'activityClasses');
      if (key === 'location') input.setAttribute('list', 'activityLocations');
      input.setAttribute('aria-label', `${activity.activity_id} ${key.replaceAll('_', ' ')}`);
      if (['quantity', 'rate', 'amount'].includes(key)) { input.type = 'number'; input.step = 'any'; input.min = '0'; }
      cell(row, input);
    }
    const predecessors = field(activity.predecessors.join(', '));
    predecessors.dataset.key = 'predecessors';
    predecessors.setAttribute('aria-label', `${activity.activity_id} predecessors`);
    cell(row, predecessors);
    body.append(row);
  }
}

function renderSchedule(schedule) {
  scheduleDocument = schedule;
  if (!proposedDurations) proposedDurations = new Map(schedule.activities.map(row => [row.activity_id, row.duration_days]));
  scheduleBox.hidden = false;
  downloadScheduleButton.disabled = false;
  document.getElementById('scheduleSummary').textContent = `${schedule.duration_working_days} working days · ${schedule.start_date} to ${schedule.finish_date} · ${schedule.activities.filter(row => row.schedulable).length} scheduled activities`;
  const rows = document.getElementById('scheduleRows');
  rows.replaceChildren();
  for (const activity of schedule.activities) {
    if (!activity.schedulable) continue;
    const row = document.createElement('tr');
    if (activity.critical) row.classList.add('critical');
    row.dataset.id = activity.activity_id;
    cell(row, `${activity.activity_id} · ${activity.boq_item_id}`);
    cell(row, activity.normalized_description);
    cell(row, activity.predecessors.join(', ') || '—');
    cell(row, `${activity.quantity} ${activity.unit}`);
    cell(row, String(activity.productivity_per_day));
    const duration = field(activity.duration_days);
    duration.type = 'number';
    duration.min = '1';
    duration.step = '1';
    duration.dataset.duration = activity.activity_id;
    duration.setAttribute('aria-label', `${activity.activity_id} duration in working days`);
    cell(row, duration);
    cell(row, activity.start_date);
    cell(row, activity.finish_date);
    cell(row, String(activity.total_float_days));
    cell(row, activity.critical ? 'Yes' : 'No');
    rows.append(row);
  }
}

function durationOverrides() {
  if (!proposedDurations) return [];
  const reviewer = document.getElementById('reviewer').value.trim();
  const changes = [];
  for (const input of document.querySelectorAll('[data-duration]')) {
    const value = Number(input.value);
    if (!Number.isInteger(value) || value <= 0) throw new Error('Durations must be positive whole working days.');
    if (value !== proposedDurations.get(input.dataset.duration)) {
      changes.push({activity_id: input.dataset.duration, duration_days: value, reviewer});
    }
  }
  if (changes.length && !reviewer) throw new Error('Enter a reviewer name for duration changes.');
  return changes;
}

function decisions() {
  if (!baseline) return [];
  const reviewer = document.getElementById('reviewer').value.trim();
  const changes = [];
  for (const row of body.rows) {
    const original = baseline.activities.find(item => item.activity_id === row.dataset.id);
    const decision = {activity_id: row.dataset.id, reviewer};
    for (const input of row.querySelectorAll('input[data-key]')) {
      const key = input.dataset.key;
      const value = key === 'predecessors' ? input.value.split(',').map(part => part.trim()).filter(Boolean)
        : ['quantity', 'rate', 'amount'].includes(key) ? (input.value === '' ? null : Number(input.value)) : input.value.trim();
      if (key === 'predecessors' ? JSON.stringify(value) !== JSON.stringify(original[key]) : value !== original[key]) decision[key] = value;
    }
    if (Object.keys(decision).length > 2) changes.push(decision);
  }
  if (changes.length && !reviewer) throw new Error('Enter a reviewer name before rechecking changes.');
  return changes;
}

async function requestHandoff(path, includeDecisions = true) {
  const payload = new FormData(form);
  payload.set('decisions', JSON.stringify(includeDecisions ? decisions() : []));
  if (includeDecisions && baseline) payload.set('source_sha256', baseline.source_sha256);
  const response = await fetch(path, {method: 'POST', body: payload});
  if (!response.ok) {
    const data = await response.json();
    throw new Error(data.error || 'Could not process the BOQ');
  }
  return response;
}

form.addEventListener('submit', async event => {
  event.preventDefault();
  showError('');
  baseline = null;
  try { render(await (await requestHandoff('/api/handoff/preview', false)).json()); }
  catch (error) { showError(error.message); }
});

document.getElementById('recheck').addEventListener('click', async () => {
  showError('');
  try { render(await (await requestHandoff('/api/handoff/preview')).json()); }
  catch (error) { showError(error.message); }
});

calculateButton.addEventListener('click', async () => {
  showError('');
  try {
    const start = document.getElementById('scheduleStart').value;
    if (!start) throw new Error('Choose a schedule start date.');
    const payload = new FormData(form);
    payload.set('decisions', JSON.stringify(decisions()));
    payload.set('source_sha256', baseline.source_sha256);
    payload.set('start_date', start);
    payload.set('workweek_days', document.getElementById('scheduleWorkweek').value);
    payload.set('duration_overrides', JSON.stringify(durationOverrides()));
    const response = await fetch('/api/handoff/schedule', {method: 'POST', body: payload});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Could not calculate the schedule');
    renderSchedule(data);
  } catch (error) { showError(error.message); }
});

downloadScheduleButton.addEventListener('click', () => {
  if (!scheduleDocument) return;
  const blob = new Blob([`${JSON.stringify(scheduleDocument, null, 2)}\n`], {type: 'application/json'});
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = `buildflow-${scheduleDocument.project_type.toLowerCase()}-schedule.json`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
});

document.getElementById('scheduleRows').addEventListener('input', () => { downloadScheduleButton.disabled = true; });
for (const id of ['scheduleStart', 'scheduleWorkweek']) {
  document.getElementById(id).addEventListener('change', () => { downloadScheduleButton.disabled = true; });
}

for (const format of ['json', 'csv', 'teammate']) {
  document.getElementById(`${format}Export`).addEventListener('click', async () => {
    showError('');
    try {
      const response = await requestHandoff(`/api/handoff/export.${format === 'teammate' ? 'teammate.json' : format}`);
      const blob = await response.blob();
      const link = document.createElement('a');
      link.href = URL.createObjectURL(blob);
      link.download = format === 'teammate' ? `buildflow-${baseline.project_type.toLowerCase()}-teammate.json`
        : `buildflow-${baseline.project_type.toLowerCase()}-activities.${format}`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    } catch (error) { showError(error.message); }
  });
}

body.addEventListener('input', () => {
  document.getElementById('jsonExport').disabled = true;
  document.getElementById('csvExport').disabled = true;
  document.getElementById('teammateExport').disabled = true;
  calculateButton.disabled = true;
  scheduleBox.hidden = true;
  scheduleDocument = null;
  proposedDurations = null;
  document.getElementById('status').textContent = 'Changes need recheck';
});

for (const id of ['projectType', 'boqFile']) {
  document.getElementById(id).addEventListener('change', () => {
    baseline = null;
    document.getElementById('resultPanel').hidden = true;
    scheduleDocument = null;
    proposedDurations = null;
    showError('');
  });
}
