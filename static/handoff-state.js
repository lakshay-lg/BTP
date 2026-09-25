(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.BuildFlowHandoffState = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  const supportedProjects = new Set(['STP', 'MEP', 'RWH']);

  function canScheduleHandoff(handoff) {
    return Boolean(handoff && handoff.status === 'ready' && supportedProjects.has(handoff.project_type));
  }

  return {canScheduleHandoff};
});
