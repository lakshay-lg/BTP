const filters = document.querySelector('.filters');
if (filters) {
  const search = document.getElementById('search');
  const phase = document.getElementById('phase');
  const empty = document.getElementById('no-match');
  const count = document.getElementById('row-count');
  const tasks = [...document.querySelectorAll('.task')].map(element => ({
    element, label: element.querySelector('.task-name').textContent.toLowerCase()
  }));
  function filterRows() {
    const query = search.value.trim().toLowerCase();
    let visible = 0;
    for (const {element, label} of tasks) {
      element.hidden = !label.includes(query) || Boolean(phase.value && element.dataset.phase !== phase.value);
      if (!element.hidden) visible++;
    }
    count.textContent = visible === tasks.length ? visible + ' source rows' : visible + ' of ' + tasks.length + ' source rows';
    empty.hidden = visible !== 0;
  }
  filters.hidden = false;
  search.addEventListener('input', filterRows);
  phase.addEventListener('change', filterRows);
  empty.querySelector('button').addEventListener('click', () => {
    search.value = phase.value = '';
    filterRows();
    search.focus();
  });
}
