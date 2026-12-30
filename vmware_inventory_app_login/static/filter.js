const search = document.querySelector("#filter");
if (search) {
  const rows = document.querySelectorAll("tbody tr");
  search.addEventListener("input", () => {
    const term = search.value.trim().toLocaleLowerCase();
    for (const row of rows) {
      row.hidden = !row.textContent.toLocaleLowerCase().includes(term);
    }
  });
}
