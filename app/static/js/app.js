// Shared behaviour: JSON forms, confirmed actions, uploads and small page helpers.
"use strict";

const csrfToken = document.querySelector('meta[name="csrf-token"]').content;

/** Call the JSON API. Throws an Error whose message can be shown to the owner. */
async function api(url, { method = "POST", json, body, signal } = {}) {
  const headers = { "X-CSRF-Token": csrfToken };
  if (json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(json);
  }
  let response;
  try {
    response = await fetch(url, { method, headers, body, signal, credentials: "same-origin" });
  } catch (cause) {
    if (cause.name === "AbortError") throw cause;
    throw new Error("The server could not be reached. Check that it is running.");
  }
  if (response.ok) return response;
  const isForm = Boolean(document.querySelector("[data-auth-page]"));
  if (response.status === 401 && !isForm) {
    window.location.assign("/login");
  }
  const payload = await response.json().catch(() => ({}));
  const error = new Error(
    payload.error?.message ?? payload.message ?? `The request failed (HTTP ${response.status}).`,
  );
  error.details = payload.error ?? {};
  throw error;
}

function showNotice(element, text, kind) {
  if (!element) return;
  element.textContent = text;
  element.className = `notice notice-${kind}`;
  element.hidden = !text;
}

/** Promise-based confirmation using the page's <dialog>. */
function confirmAction(message, label) {
  const dialog = document.getElementById("confirm-dialog");
  dialog.querySelector("[data-confirm-text]").textContent = message;
  dialog.querySelector("[data-confirm-ok]").textContent = label || "Confirm";
  dialog.returnValue = "";
  dialog.showModal();
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "ok"), { once: true });
  });
}

function goTo(next) {
  if (next === "reload") window.location.reload();
  else if (next) window.location.assign(next);
}

function formValues(form) {
  const values = {};
  for (const field of form.elements) {
    if (!field.name || field.disabled) continue;
    values[field.name] = field.type === "number" ? field.valueAsNumber : field.value;
  }
  return values;
}

// <form data-api="/api/..." data-method="PATCH" data-next="/somewhere">
document.addEventListener("submit", async (event) => {
  const form = event.target;
  if (!form.dataset.api) return;
  event.preventDefault();
  const notice = form.querySelector("[data-notice]");
  const button = form.querySelector('[type="submit"]');
  showNotice(notice, "", "ok");
  for (const field of form.elements) field.removeAttribute("aria-invalid");
  button.disabled = true;
  try {
    const response = await api(form.dataset.api, {
      method: form.dataset.method || "POST",
      json: formValues(form),
    });
    const result = await response.json().catch(() => ({}));
    if (form.dataset.next) {
      goTo(form.dataset.next.replace("{id}", encodeURIComponent(result.id ?? "")));
      return;
    }
    showNotice(notice, form.dataset.success || result.message || "Saved.", "ok");
    if (form.hasAttribute("data-reset")) form.reset();
  } catch (error) {
    showNotice(notice, error.message, "error");
    let first = null;
    for (const name of Object.keys(error.details?.fields ?? {})) {
      const field = form.elements.namedItem(name);
      if (field instanceof HTMLElement) {
        field.setAttribute("aria-invalid", "true");
        first ??= field;
      }
    }
    first?.focus();
  }
  button.disabled = false;
});

// <button data-action="/api/..." data-method="DELETE" data-confirm="..." data-next="reload">
document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-action]");
  if (!button) return;
  if (button.dataset.confirm) {
    const confirmed = await confirmAction(button.dataset.confirm, button.dataset.confirmLabel);
    if (!confirmed) return;
  }
  const notice = document.getElementById(button.dataset.noticeTarget || "page-notice");
  const label = [...button.childNodes]; // may contain an icon
  button.disabled = true;
  if (button.dataset.busyLabel) button.textContent = button.dataset.busyLabel;
  try {
    const response = await api(button.dataset.action, {
      method: button.dataset.method || "POST",
      json: button.dataset.body ? JSON.parse(button.dataset.body) : undefined,
    });
    const result = response.status === 204 ? {} : await response.json();
    if (button.dataset.next) {
      goTo(button.dataset.next);
      return;
    }
    showNotice(notice, result.message || "Done.", result.status === "failed" ? "error" : "ok");
    refreshLibrary();
  } catch (error) {
    showNotice(notice, error.message, "error");
    refreshLibrary();
  }
  button.replaceChildren(...label);
  button.disabled = false;
});

function refreshLibrary() {
  const library = document.getElementById("library");
  if (library && window.htmx) window.htmx.trigger(library, "refresh");
}

function setUpUpload() {
  const zone = document.getElementById("upload-zone");
  if (!zone) return;
  const input = zone.querySelector('input[type="file"]');
  const results = document.getElementById("upload-results");
  const maxBytes = Number(zone.dataset.maxMb) * 1024 * 1024;

  async function uploadAll(files) {
    input.disabled = true;
    results.replaceChildren();
    // One at a time: the server indexes sequentially anyway.
    for (const file of files) {
      const line = document.createElement("li");
      line.className = "notice";
      line.textContent = `Uploading ${file.name}…`;
      results.append(line);
      try {
        if (file.size > maxBytes) {
          throw new Error(`The file is larger than ${zone.dataset.maxMb} MB.`);
        }
        const body = new FormData();
        body.append("file", file);
        await api("/api/knowledge/upload", { body });
        line.className = "notice notice-ok";
        line.textContent = `${file.name}: uploaded. Indexing has started.`;
      } catch (error) {
        line.className = "notice notice-error";
        line.textContent = `${file.name}: ${error.message}`;
      }
      refreshLibrary();
    }
    input.value = "";
    input.disabled = false;
  }

  input.addEventListener("change", () => uploadAll([...input.files]));
  zone.addEventListener("dragover", (event) => {
    event.preventDefault();
    zone.classList.add("border-primary-text", "bg-primary/10");
  });
  const leave = () => zone.classList.remove("border-primary-text", "bg-primary/10");
  zone.addEventListener("dragleave", leave);
  zone.addEventListener("drop", (event) => {
    event.preventDefault();
    leave();
    if (!input.disabled) uploadAll([...event.dataTransfer.files]);
  });
}

function setUpLogoForm() {
  const form = document.getElementById("logo-form");
  if (!form) return;
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const notice = form.querySelector("[data-notice]");
    const button = form.querySelector('[type="submit"]');
    const file = form.querySelector("#logo").files[0];
    showNotice(notice, "", "ok");
    if (!file) {
      showNotice(notice, "Choose an image to upload.", "error");
      return;
    }
    button.disabled = true;
    try {
      const body = new FormData();
      body.append("file", file);
      await api("/api/settings/logo", { body });
      window.location.reload();
    } catch (error) {
      showNotice(notice, error.message, "error");
      button.disabled = false;
    }
  });
}

function localizeTimes(root) {
  for (const element of root.querySelectorAll("time[datetime]")) {
    if (element.title) continue; // already converted
    const date = new Date(element.dateTime);
    if (Number.isNaN(date.valueOf())) continue;
    element.title = element.textContent;
    element.textContent = date.toLocaleString(undefined, {
      dateStyle: "medium",
      timeStyle: "short",
    });
  }
}

// Library: selecting several items. The table is replaced every two seconds while something is
// being indexed, so the selection lives here and is applied again after each update.
const selected = new Set();

function renderSelection() {
  const bar = document.getElementById("bulk-bar");
  if (!bar) return;
  const boxes = [...document.querySelectorAll("[data-select]")];
  const visible = new Set(boxes.map((box) => box.value));
  for (const id of selected) if (!visible.has(id)) selected.delete(id);
  for (const box of boxes) box.checked = selected.has(box.value);
  const all = document.querySelector("[data-select-all]");
  if (all) {
    all.checked = boxes.length > 0 && selected.size === boxes.length;
    all.indeterminate = selected.size > 0 && !all.checked;
  }
  bar.querySelector("[data-bulk-count]").textContent = String(selected.size);
  bar.hidden = selected.size === 0;
}

document.addEventListener("change", (event) => {
  const box = event.target;
  if (box.matches("[data-select]")) {
    if (box.checked) selected.add(box.value);
    else selected.delete(box.value);
  } else if (box.matches("[data-select-all]")) {
    for (const other of document.querySelectorAll("[data-select]")) {
      if (box.checked) selected.add(other.value);
      else selected.delete(other.value);
    }
  } else {
    return;
  }
  renderSelection();
});

async function runBulk(kind) {
  const ids = [...selected];
  const items = ids.length === 1 ? "1 item" : `${ids.length} items`;
  if (kind === "delete") {
    const confirmed = await confirmAction(
      `Delete ${items}? Their text, vectors and stored files are removed. Excerpts quoted in past chats stay until you delete those chats.`,
      "Delete",
    );
    if (!confirmed) return;
  }
  const buttons = document.querySelectorAll("#bulk-bar button");
  for (const button of buttons) button.disabled = true;
  const problems = [];
  for (const id of ids) {
    try {
      if (kind === "delete") await api(`/api/knowledge/${id}`, { method: "DELETE" });
      else await api(`/api/knowledge/${id}/reindex`);
      selected.delete(id);
    } catch (error) {
      problems.push(error.message); // stays selected, so it can be tried again
    }
  }
  for (const button of buttons) button.disabled = false;
  const done = ids.length - problems.length;
  const summary = `${done} of ${items} ${kind === "delete" ? "deleted" : "queued for indexing"}.`;
  const reasons = [...new Set(problems)].join(" ");
  showNotice(
    document.getElementById("page-notice"),
    `${summary} ${reasons}`.trim(),
    problems.length ? "error" : "ok",
  );
  renderSelection();
  refreshLibrary();
}

function setSidebar(open) {
  const sidebar = document.getElementById("sidebar");
  sidebar.classList.toggle("max-lg:invisible", !open);
  sidebar.classList.toggle("max-lg:-translate-x-full", !open);
  document.getElementById("sidebar-backdrop").hidden = !open;
  if (open) sidebar.querySelector("nav a").focus();
  else document.querySelector('[data-sidebar="open"]').focus();
}

function primaryHex() {
  const colour = getComputedStyle(document.documentElement).getPropertyValue("--primary").trim();
  const canvas = document.createElement("canvas");
  canvas.width = 1;
  canvas.height = 1;
  const context = canvas.getContext("2d");
  if (!context || !colour) return "#7c3aed";
  context.fillStyle = colour;
  context.fillRect(0, 0, 1, 1);
  const [red, green, blue] = context.getImageData(0, 0, 1, 1).data;
  return `#${[red, green, blue].map((value) => value.toString(16).padStart(2, "0")).join("")}`;
}

function renderAppearance() {
  for (const button of document.querySelectorAll("[data-appearance]")) {
    const current = document.documentElement.dataset[button.dataset.appearance];
    button.setAttribute("aria-pressed", String(current === button.dataset.value));
  }
  const picker = document.getElementById("accent-picker");
  const hex = document.getElementById("accent-hex");
  if (picker && hex) {
    picker.value = primaryHex();
    hex.textContent = picker.value;
  }
}

document.addEventListener("click", (event) => {
  const target = event.target;
  for (const menu of document.querySelectorAll("[data-menu][open]")) {
    if (!menu.contains(target)) menu.open = false;
  }
  const bulk = target.closest("[data-bulk]");
  if (bulk?.dataset.bulk === "clear") {
    selected.clear();
    renderSelection();
  } else if (bulk) {
    runBulk(bulk.dataset.bulk);
  }
  const sidebar = target.closest("[data-sidebar]");
  if (sidebar) setSidebar(sidebar.dataset.sidebar === "open");
  const opener = target.closest("[data-open-dialog]");
  if (opener) document.getElementById(opener.dataset.openDialog).showModal();
  target.closest("[data-close-dialog]")?.closest("dialog").close();
  if (target.closest("[data-toggle-mode]")) {
    const dark = document.documentElement.dataset.mode === "dark";
    appearance.set("mode", dark ? "light" : "dark");
    renderAppearance();
  }
  const choice = target.closest("[data-appearance]");
  if (choice) {
    appearance.set(choice.dataset.appearance, choice.dataset.value);
    renderAppearance();
  }
});

document.addEventListener("input", (event) => {
  if (event.target.id !== "accent-picker") return;
  appearance.set("accent", event.target.value);
  renderAppearance();
});

document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  for (const menu of document.querySelectorAll("[data-menu][open]")) {
    menu.open = false;
    menu.querySelector("summary").focus();
  }
  const backdrop = document.getElementById("sidebar-backdrop");
  if (backdrop && !backdrop.hidden) setSidebar(false);
});

document.addEventListener("htmx:afterSwap", () => {
  localizeTimes(document);
  renderSelection();
});
setUpUpload();
setUpLogoForm();
localizeTimes(document);
renderAppearance();
if (new URLSearchParams(window.location.search).get("add") === "files") {
  document.getElementById("upload-dialog")?.showModal();
}
