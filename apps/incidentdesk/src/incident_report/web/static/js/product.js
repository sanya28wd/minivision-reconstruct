"use strict";

const search = document.getElementById("case-search");
const filters = [...document.querySelectorAll("[data-case-filter]")];
let selectedFilter = "all";
function filterCases() {
  const query = search?.value.trim().toLowerCase() || "";
  const rows = [...document.querySelectorAll("[data-case-row]")];
  rows.forEach(row => {
    row.hidden = !row.dataset.search.includes(query) || (selectedFilter !== "all" && row.dataset.filter !== selectedFilter);
  });
  const empty = document.getElementById("no-case-matches");
  if (empty) empty.hidden = rows.some(row => !row.hidden);
}
search?.addEventListener("input", filterCases);
filters.forEach(button => button.addEventListener("click", () => {
  selectedFilter = button.dataset.caseFilter;
  filters.forEach(filter => {
    filter.classList.toggle("selected", filter === button);
    filter.setAttribute("aria-pressed", String(filter === button));
  });
  filterCases();
}));

const upload = document.querySelector("[data-upload-form]");
const fileInput = upload?.querySelector("input[type=file]");
const dropzone = document.getElementById("video-dropzone");
function showFile() {
  const label = document.getElementById("upload-file-label");
  const file = fileInput?.files[0];
  if (label) label.textContent = file ? `${file.name} · ${(file.size / (1024 * 1024)).toFixed(1)} MB` : "Drop your video here, or browse files";
}
fileInput?.addEventListener("change", showFile);
dropzone?.addEventListener("dragover", event => { event.preventDefault(); dropzone.classList.add("dragover"); });
dropzone?.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
dropzone?.addEventListener("drop", event => {
  event.preventDefault();
  dropzone.classList.remove("dragover");
  if (event.dataTransfer.files.length === 1) {
    fileInput.files = event.dataTransfer.files;
    showFile();
  }
});
upload?.addEventListener("submit", () => {
  const button = upload.querySelector("button[type=submit]");
  button.disabled = true;
  button.textContent = "Verifying footage…";
  document.getElementById("upload-progress").hidden = false;
});
