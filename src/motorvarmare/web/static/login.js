// The login page. All text is set with textContent, never as HTML.
(function () {
  "use strict";

  var ERROR_TEXT = {
    401: "Wrong password",
    429: "Too many attempts – wait a minute",
  };
  var GENERIC_ERROR = "Something went wrong – try again";

  var root = document.getElementById("login");

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  var form = el("form", "login-box");
  form.appendChild(el("h1", "", "Engine heaters · admin"));
  var input = el("input");
  input.type = "password";
  input.placeholder = "Password";
  input.required = true;
  input.autofocus = true;
  input.setAttribute("autocomplete", "current-password");
  input.setAttribute("aria-label", "Password");
  form.appendChild(input);
  var button = el("button", "btn", "Log in");
  button.type = "submit";
  form.appendChild(button);
  var error = el("div", "err");
  error.setAttribute("role", "alert");
  error.hidden = true;
  form.appendChild(error);
  root.appendChild(form);

  function showError(text) {
    error.textContent = text;
    error.hidden = false;
  }

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    error.hidden = true;
    button.disabled = true;
    fetch("/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: input.value }),
    })
      .then(function (resp) { return resp.status; }, function () { return 0; })
      .then(function (status) {
        if (status === 200) {
          window.location.href = "/admin";
          return;
        }
        showError(ERROR_TEXT[status] || GENERIC_ERROR);
        button.disabled = false;
        input.select();
      });
  });
})();
