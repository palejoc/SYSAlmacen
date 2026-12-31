const photos = document.querySelector("#photos");
const previews = document.querySelector("#previews");
let previewUrls = [];

photos?.addEventListener("change", () => {
  previewUrls.forEach((url) => URL.revokeObjectURL(url));
  previewUrls = [];
  previews.replaceChildren();
  for (const file of Array.from(photos.files).slice(0, 8)) {
    const image = document.createElement("img");
    const url = URL.createObjectURL(file);
    previewUrls.push(url);
    image.src = url;
    image.alt = file.name;
    previews.append(image);
  }
});

const syncForm = document.querySelector(".sync-form");
let syncConfirmed = false;
syncForm?.addEventListener("submit", async (event) => {
  if (syncForm.querySelector('[name="send_stock"]:checked') && !syncConfirmed && window.Swal) {
    event.preventDefault();
    const choice = await Swal.fire({
      title: "¿Actualizar el stock de la tienda?",
      text: "WooCommerce recibirá la cantidad guardada en el almacén.",
      icon: "warning",
      showCancelButton: true,
      confirmButtonText: "Actualizar stock",
      cancelButtonText: "Cancelar",
    });
    if (choice.isConfirmed) {
      syncConfirmed = true;
      syncForm.requestSubmit();
    }
    return;
  }
  const button = syncForm.querySelector("button");
  button.disabled = true;
  button.textContent = "Enviando…";
});

const menu = document.querySelector("[data-menu]");
const sidebar = document.querySelector("#workspace-nav");
if (menu && sidebar) {
  function closeMenu(restoreFocus = false) {
    sidebar.classList.remove("open");
    menu.setAttribute("aria-expanded", "false");
    if (restoreFocus) menu.focus();
  }

  menu.addEventListener("click", () => {
    const open = sidebar.classList.toggle("open");
    menu.setAttribute("aria-expanded", String(open));
    if (open) (sidebar.querySelector('[aria-current="page"]') || sidebar.querySelector("a")).focus();
  });
  document.querySelector("[data-nav-shade]").addEventListener("click", () => closeMenu(true));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && sidebar.classList.contains("open")) closeMenu(true);
  });
  document.addEventListener("focusin", (event) => {
    if (event.target !== menu && !sidebar.contains(event.target)) closeMenu();
  });
  window.matchMedia("(max-width: 760px)").addEventListener("change", () => closeMenu());
}

const alertMessage = document.querySelector("[data-alert]");
if (alertMessage && window.Swal) {
  if (alertMessage.dataset.alert === "success") {
    alertMessage.hidden = true;
    Swal.fire({
      icon: "success",
      title: alertMessage.textContent.trim(),
      toast: true,
      position: "top-end",
      timer: 2800,
      showConfirmButton: false,
    });
  } else {
    Swal.fire({icon: "error", title: "Revisa el formulario o el envío", text: alertMessage.textContent.trim()});
  }
}

for (const section of document.querySelectorAll("[data-repeat]")) {
  const list = section.querySelector("[data-rows]");
  const add = section.querySelector("[data-add-row]");
  add.addEventListener("click", () => {
    if (list.children.length >= 20) return;
    list.append(section.querySelector("template").content.cloneNode(true));
    add.disabled = list.children.length >= 20;
    list.lastElementChild.querySelector("input").focus();
  });
  list.addEventListener("click", (event) => {
    const remove = event.target.closest("[data-remove-row]");
    if (!remove) return;
    remove.closest(".repeat-row").remove();
    add.disabled = false;
    add.focus();
  });
  add.disabled = list.children.length >= 20;
}

for (const confirmation of document.querySelectorAll("form[data-confirm]")) {
  confirmation.addEventListener("submit", async (event) => {
    if (confirmation.dataset.confirmed) return;
    event.preventDefault();
    const choice = window.Swal ? await Swal.fire({
      title: confirmation.dataset.confirm, icon: "warning", showCancelButton: true,
      confirmButtonText: "Eliminar", cancelButtonText: "Cancelar",
    }) : {isConfirmed: window.confirm(confirmation.dataset.confirm)};
    if (choice.isConfirmed) {
      confirmation.dataset.confirmed = "1";
      confirmation.requestSubmit(event.submitter);
    }
  });
}

function escapeHtml(text) {
  return text.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;").replaceAll("'", "&#39;");
}

async function showHtml(container, text, csrf) {
  const version = String(Number(container.dataset.version || 0) + 1);
  container.dataset.version = version;
  const target = container.querySelector("[data-preview-content]");
  try {
    const payload = new URLSearchParams({csrf, html: text});
    const response = await fetch(container.dataset.previewUrl, {method: "POST", body: payload});
    if (!response.ok || response.redirected) throw new Error();
    const result = await response.json();
    if (container.dataset.version === version) target.innerHTML = result.html;
  } catch {
    if (container.dataset.version === version) target.textContent = "No se pudo cargar la vista previa.";
  }
}

const templateEditor = document.querySelector("[data-template-editor]");
if (templateEditor) {
  const detail = templateEditor.elements.detail;
  const preview = templateEditor.querySelector("[data-template-preview]");
  const html = templateEditor.elements.html;
  function updateTemplatePreview() {
    preview.hidden = false;
    if (html.checked) showHtml(preview, detail.value, templateEditor.elements.csrf.value);
    else {
      preview.dataset.version = String(Number(preview.dataset.version || 0) + 1);
      preview.querySelector("[data-preview-content]").textContent = detail.value;
    }
  }
  templateEditor.querySelector("[data-show-template-preview]").addEventListener("click", updateTemplatePreview);
  for (const control of templateEditor.querySelectorAll("[data-insert-media]")) {
    control.addEventListener("click", async () => {
      if (!window.Swal) return;
      const kind = control.dataset.insertMedia;
      const names = {link: "Enlace", image: "Imagen", video: "Video"};
      const response = await Swal.fire({
        title: names[kind], input: "url", inputLabel: "URL HTTPS",
        inputPlaceholder: "https://…", showCancelButton: true,
        confirmButtonText: "Insertar", cancelButtonText: "Cancelar",
        inputValidator: (value) => {
          try {
            if (new URL(value).protocol === "https:") return;
          } catch {}
          return "Ingresa una URL HTTPS válida.";
        },
      });
      if (!response.isConfirmed) return;
      const url = escapeHtml(new URL(response.value).href);
      let markup = `<a href="${url}">${names[kind]}</a>`;
      if (kind === "image") markup = `<img src="${url}" alt="Imagen del producto">`;
      if (kind === "video" && /\.(mp4|webm|ogv)$/i.test(new URL(response.value).pathname)) {
        markup = `<video src="${url}" controls></video>`;
      }
      if (!html.checked) {
        detail.value = escapeHtml(detail.value).replaceAll("\n", "<br>\n");
        detail.setSelectionRange(detail.value.length, detail.value.length);
      }
      html.checked = true;
      detail.setRangeText(`\n${markup}\n`, detail.selectionStart, detail.selectionEnd, "end");
      detail.focus();
      updateTemplatePreview();
    });
  }
}

const movement = document.querySelector("[data-movement]");
if (movement) {
  const current = Number(movement.dataset.stock);
  const kind = movement.elements.kind;
  const quantity = movement.elements.quantity;
  const label = movement.querySelector("[data-quantity-label]");
  const result = movement.querySelector("[data-count-result]");
  function calculateStock() {
    const count = kind.value === "count";
    label.textContent = count ? "Unidades contadas" : "Cantidad";
    quantity.min = count ? 0 : 1;
    const units = quantity.valueAsNumber;
    if (!Number.isInteger(units)) {
      result.textContent = "";
      return;
    }
    const total = count ? units : current + (kind.value === "sale" ? -units : units);
    const difference = total - current;
    result.textContent = `Stock resultante ${total} (${difference > 0 ? "+" : ""}${difference})`;
  }
  movement.addEventListener("input", calculateStock);
  calculateStock();
}

const form = document.querySelector("[data-product-form]");
if (form) {
  const template = form.querySelector("[data-template-select]");
  const manual = form.querySelector("[data-template-manual]");
  const preview = form.querySelector("[data-template-preview]");
  const promotion = form.elements.promo_enabled;
  const tiers = form.querySelector("[data-promo-fields]");
  let previewTimer;

  function updateDescription() {
    manual.hidden = Boolean(template.value);
    const isHtml = template.value ? template.selectedOptions[0]?.dataset.html === "1" : form.elements.description_html.checked;
    preview.hidden = !template.value && !isHtml;
    const previewContent = preview.querySelector("[data-preview-content]");
    clearTimeout(previewTimer);
    preview.dataset.version = String(Number(preview.dataset.version || 0) + 1);
    const variables = {
      producto: form.elements.name.value.trim(),
      sku: form.dataset.sku || "Se genera al guardar",
      talla: form.elements.size.value.trim(),
      color: form.elements.color.value.trim(),
      categoria: Array.from(form.querySelectorAll('[name="categories"]:checked'))
        .map((category) => category.dataset.name).sort((a, b) => a.localeCompare(b)).join(", "),
      precio: form.elements.price.value ? `${form.dataset.currency} ${form.elements.price.value}` : "",
    };
    for (const group of form.querySelectorAll("[data-template-fields]")) {
      group.hidden = group.dataset.templateFields !== template.value;
      for (const input of group.querySelectorAll("input")) {
        input.disabled = group.hidden;
        if (!group.hidden) variables[input.name.slice(9)] = input.value.trim();
      }
    }
    const text = template.value ? (template.selectedOptions[0]?.dataset.body || "") : form.elements.description.value;
    const filled = template.value ? text.replace(/\{([a-z][a-z0-9_]{0,29})\}/g, (_, key) => {
      const value = Object.hasOwn(variables, key) ? variables[key] : "";
      return isHtml ? escapeHtml(value) : value;
    }).trim() : text;
    if (isHtml) {
      previewTimer = setTimeout(() => showHtml(preview, filled, form.elements.csrf.value), 300);
    } else {
      previewContent.textContent = filled;
    }
  }

  promotion.addEventListener("change", () => { tiers.hidden = !promotion.checked; });
  form.addEventListener("input", updateDescription);
  updateDescription();

  const refresh = form.querySelector("[data-refresh-catalog]");
  refresh.addEventListener("click", async () => {
    refresh.disabled = true;
    try {
      const response = await fetch(location.pathname, {cache: "no-store"});
      if (!response.ok || response.redirected) throw new Error();
      const latest = new DOMParser().parseFromString(await response.text(), "text/html");
      for (const group of form.querySelectorAll("[data-term-list]")) {
        const list = latest.querySelector(`[data-term-list="${group.dataset.termList}"]`);
        const values = new Set(Array.from(group.querySelectorAll("input"), (input) => input.value));
        for (const label of list.querySelectorAll("label")) {
          const input = label.querySelector("input");
          if (!values.has(input.value)) {
            input.checked = false;
            group.append(label);
          }
        }
      }
      for (const label of latest.querySelectorAll("[data-attribute-id]")) {
        if (!form.querySelector(`[data-attribute-id="${label.dataset.attributeId}"]`)) {
          form.querySelector("[data-attribute-link]").before(label);
        }
      }
      const selection = template.value;
      const updatedOptions = new Set();
      for (const option of latest.querySelectorAll("[data-template-select] option")) {
        if (!option.value) continue;
        const key = option.value;
        updatedOptions.add(key);
        const selector = `[data-template-fields="${key}"]`;
        const previous = form.querySelector(selector);
        const updated = latest.querySelector(selector);
        for (const input of updated.querySelectorAll("input")) {
          const draft = previous?.querySelector(`[name="${input.name}"]`);
          if (draft) input.value = draft.value;
        }
        previous?.remove();
        Array.from(template.options).find((current) => current.value === key)?.remove();
        option.defaultSelected = false;
        template.append(option);
        preview.before(updated);
      }
      for (const option of Array.from(template.options)) {
        if (!option.value || updatedOptions.has(option.value)) continue;
        form.querySelector(`[data-template-fields="${option.value}"]`)?.remove();
        option.remove();
      }
      template.value = updatedOptions.has(selection) ? selection : "";
      updateDescription();
      if (window.Swal) Swal.fire({icon: "success", title: "Opciones actualizadas", timer: 1600, showConfirmButton: false, toast: true, position: "top-end"});
    } catch {
      if (window.Swal) Swal.fire({icon: "error", title: "No se pudieron actualizar las opciones", text: "Comprueba que tu sesión sigue activa."});
    } finally {
      refresh.disabled = false;
    }
  });
}
