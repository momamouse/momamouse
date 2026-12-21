// simple-datatables setup for the ping history and search results tables.
// Don't set scrollY: it moves the header into a separate table that doesn't scroll sideways with the body.
document.addEventListener('DOMContentLoaded', function () {
  const tableElement = document.getElementById("search-table");
  if (tableElement && typeof simpleDatatables !== 'undefined') {
    const dataTable = new simpleDatatables.DataTable(tableElement, {
      searchable: true,
      sortable: true,
      perPage: 10,
      paging: true
    });
  }
  // Silently skip if table element doesn't exist (normal on pages without search results)
});
