const passwordToggle = document.querySelector("[data-password-toggle]");
const passwordField = document.getElementById(passwordToggle.getAttribute("aria-controls"));

passwordToggle.hidden = false;
passwordToggle.parentElement.classList.add("has-toggle");
passwordToggle.addEventListener("click", () => {
  const reveal = passwordField.type === "password";
  passwordField.type = reveal ? "text" : "password";
  passwordToggle.textContent = reveal ? "Ocultar" : "Mostrar";
});

window.addEventListener("pagehide", () => {
  passwordField.type = "password";
  passwordToggle.textContent = "Mostrar";
});
