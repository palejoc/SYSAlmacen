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
menu?.addEventListener("click", () => {
  menu.setAttribute("aria-expanded", String(sidebar.classList.toggle("open")));
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && sidebar?.classList.contains("open")) {
    sidebar.classList.remove("open");
    menu.setAttribute("aria-expanded", "false");
    menu.focus();
  }
});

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

const form = document.querySelector("[data-product-form]");
if (form) {
  const template = form.querySelector("[data-template-select]");
  const manual = form.querySelector("[data-template-manual]");
  const preview = form.querySelector("[data-template-preview]");
  const promotion = form.elements.promo_enabled;
  const tiers = form.querySelector("[data-promo-fields]");

  function updateDescription() {
    manual.hidden = Boolean(template.value);
    preview.hidden = !template.value;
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
    const text = template.selectedOptions[0]?.dataset.body || "";
    preview.querySelector("p").textContent = text.replace(/\{([a-z][a-z0-9_]{0,29})\}/g, (_, key) => {
      return Object.hasOwn(variables, key) ? variables[key] : "";
    }).trim();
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
      for (const option of latest.querySelectorAll("[data-template-select] option")) {
        if (option.value && !Array.from(template.options).some((current) => current.value === option.value)) {
          option.selected = false;
          option.defaultSelected = false;
          template.append(option);
          preview.before(latest.querySelector(`[data-template-fields="${option.value}"]`));
        }
      }
      updateDescription();
      if (window.Swal) Swal.fire({icon: "success", title: "Opciones actualizadas", timer: 1600, showConfirmButton: false, toast: true, position: "top-end"});
    } catch {
      if (window.Swal) Swal.fire({icon: "error", title: "No se pudieron actualizar las opciones", text: "Comprueba que tu sesión sigue activa."});
    } finally {
      refresh.disabled = false;
    }
  });
}
