document.addEventListener("DOMContentLoaded", () => {
  const year = document.getElementById("id_year");
  if (!year) return;
  year.addEventListener("change", () => {
    const selected = Number(year.value);
    if (!Number.isInteger(selected) || selected < 1900 || selected > 9998) return;
    for (const id of ["id_date_from", "id_date_to"]) {
      const input = document.getElementById(id);
      if (!input || !input.value) continue;
      const [, month, day] = input.value.split("-").map(Number);
      const lastDay = new Date(selected, month, 0).getDate();
      input.value = `${selected}-${String(month).padStart(2, "0")}-${String(Math.min(day, lastDay)).padStart(2, "0")}`;
    }
  });
});
