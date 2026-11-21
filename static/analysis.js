const intake = document.querySelector('.intake');
if (intake) {
  const library = intake.elements.boq;
  const sample = document.querySelector('.sample-action');
  const refresh = () => {
    const scope = intake.elements.scope.value;
    for (const option of library.options) {
      option.hidden = option.disabled = scope === 'india' && option.dataset.domestic === 'no';
    }
    if (library.selectedOptions[0]?.disabled) library.value = '';
    for (const panel of intake.querySelectorAll('[data-source]')) {
      panel.hidden = panel.dataset.source !== intake.elements.source.value;
      for (const field of panel.querySelectorAll('select,input')) {
        field.disabled = panel.hidden;
        if (field.type !== 'checkbox') field.required = !panel.hidden;
      }
    }
    if (sample) {
      const option = Array.from(library.options).find(item => item.value === sample.value);
      sample.disabled = Boolean(option?.disabled);
    }
  };
  sample?.addEventListener('click', () => {
    intake.elements.source.value = 'library';
    library.value = sample.value;
    refresh();
  });
  intake.addEventListener('change', refresh);
  refresh();
}

const panels = [...document.querySelectorAll('[data-panel]')];
if (panels.length) {
  const links = [...document.querySelectorAll('.report-nav a')];
  const headerLinks = [...document.querySelectorAll('.site-head nav a[href^="#"]')];
  const review = document.querySelector('.review-form');
  let cashView = review.action.endsWith(review.dataset.cashUrl);
  const showPanel = () => {
    const requested = location.hash.slice(1);
    const id = panels.some(p => p.id === requested) ? requested : document.querySelector('main').dataset.default;
    for (const panel of panels) panel.hidden = panel.id !== id;
    if (id !== 'review') cashView = id === 'cash-flow';
    review.action = cashView ? review.dataset.cashUrl : review.dataset.scheduleUrl;
    const nextBoq = document.querySelector('.report-head .secondary-action');
    const destination = new URL(nextBoq.href);
    destination.pathname = new URL(review.action).pathname;
    nextBoq.href = destination;
    document.title = links.find(link => link.hash === '#' + id).textContent + ' · BuildFlow';
    for (const link of [...links, ...headerLinks]) {
      const active = headerLinks.includes(link) ? (cashView ? 'cash-flow' : 'schedule') : id;
      if (link.hash === '#' + active) {
        link.setAttribute('aria-current', 'location');
      } else {
        link.removeAttribute('aria-current');
      }
    }
  };
  showPanel();
  window.addEventListener('hashchange', showPanel);

  const filter = document.querySelector('#review-filter');
  const rows = [...document.querySelectorAll('tr[data-flags]')];
  const filterRows = () => {
    let visible = 0;
    for (const row of rows) {
      row.hidden = filter.value !== 'all' && !row.dataset.flags.split(' ').includes(filter.value);
      if (!row.hidden) visible++;
    }
    document.querySelector('#visible-count').textContent = visible + ' of ' + rows.length + ' rows';
  };
  filter.closest('.review-filter').hidden = false;
  filter.addEventListener('change', filterRows);
  filterRows();
}

const editor = document.querySelector('.review-form');
if (editor) {
  editor.addEventListener('click', async event => {
    const button = event.target.closest('.ask-gemini');
    if (!button) return;
    const cell = button.closest('td');
    const status = cell.querySelector('.suggestion');
    const stage = cell.querySelector('.stage-suggestion');
    stage.hidden = true;
    button.disabled = true;
    status.textContent = 'Requesting a package suggestion…';
    try {
      const response = await fetch('/api/residential/package-suggestion', {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({...JSON.parse(button.dataset.row), clarification: cell.querySelector('textarea').value.trim()})
      });
      const answer = await response.json();
      if (!response.ok) throw Error(answer.error);
      cell.querySelector('.scope-clarification').hidden = answer.package !== 'REVIEW';
      button.textContent = answer.package === 'REVIEW' ? 'Ask with clarification' : 'Ask Gemini';
      status.textContent = answer.package === 'REVIEW' ? [answer.reason, answer.question].join(' ') :
        answer.package + ' · “' + answer.quote + '”';
      stage.hidden = answer.package === 'REVIEW';
      stage.onclick = () => {
        cell.querySelector('input[list]').value = answer.package;
        stage.hidden = true;
        status.textContent += ' · Staged for review';
      };
    } catch (error) {
      status.textContent = error.message || 'Suggestion unavailable.';
    } finally {
      button.disabled = false;
    }
  });

  document.querySelector('#preview-decisions').addEventListener('click', async event => {
    if (!editor.reportValidity()) return;
    const status = document.querySelector('#date-changes');
    const button = event.currentTarget;
    button.disabled = true;
    status.textContent = 'Computing working-day offsets…';
    try {
      const data = new FormData(editor);
      data.set('intent', 'preview');
      const response = await fetch(editor.action, {method: 'POST', body: data});
      const preview = await response.json();
      if (!response.ok) throw Error(preview.error);
      const original = new Map(JSON.parse(document.querySelector('#current-dates').textContent));
      const changes = [];
      for (const name of new Set([...original.keys(), ...Object.keys(preview.dates)])) {
        const before = original.get(name)?.join('–') ?? 'undated or absent';
        const after = preview.dates[name]?.join('–') ?? 'undated or absent';
        if (before !== after) changes.push(name + ' · ' + before + ' → ' + after);
      }
      status.textContent = changes.length ? changes.join('\n') : 'No working-day offsets change.';
    } catch (error) {
      status.textContent = error.message || 'Preview unavailable.';
    } finally {
      button.disabled = false;
    }
  });
}
