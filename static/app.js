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
syncForm?.addEventListener("submit", () => {
  const button = syncForm.querySelector("button");
  button.disabled = true;
  button.textContent = "Enviando…";
});
