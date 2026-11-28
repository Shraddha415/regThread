/* The two forms that change something: the review list and the settings switches.
   The page works for reading without this script; saving needs it, because the access key goes in a header. */
(function () {
  "use strict";
  var status = document.getElementById("admin-status");
  var keyInput = document.getElementById("api-key");
  function say(text) { if (status) { status.textContent = text; } }
  function key() { return keyInput ? keyInput.value.trim() : ""; }
  function headers() { return { "Content-Type": "application/json", "X-API-Key": key() }; }
  function why(res) {
    if (res.status === 401) { return "That access key was not accepted."; }
    if (res.status === 400) { return "One of the values is not valid."; }
    return "It could not be saved (" + res.status + ").";
  }

  document.querySelectorAll("[data-feature]").forEach(function (box) {
    box.addEventListener("change", function () {
      if (!key()) { box.checked = !box.checked; say("Type the access key first."); return; }
      var want = box.checked;
      fetch("/api/v1/features/" + box.dataset.feature, {
        method: "PUT", headers: headers(), body: JSON.stringify({ enabled: want })
      }).then(function (res) {
        if (!res.ok) { box.checked = !want; say(why(res)); return; }
        box.nextElementSibling.textContent = want ? "On" : "Off";
        say("Saved. " + (want ? "Switched on." : "Switched off."));
      }).catch(function () { box.checked = !want; say("Could not reach the server."); });
    });
  });

  document.querySelectorAll("form[data-review]").forEach(function (form) {
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var result = form.querySelector("[data-result]");
      var reviewer = (document.getElementById("reviewer") || {}).value || "";
      if (!reviewer.trim() || !key()) { result.textContent = "Add your name and the access key at the top first."; return; }
      var fields = {};
      form.querySelectorAll("[data-initial]").forEach(function (el) {
        if (el.value === el.dataset.initial) { return; }
        if (el.name === "applies_to") {
          fields.applies_to = el.value.split(",").map(function (c) { return c.trim(); }).filter(Boolean);
        } else if (el.name === "effective_date") {
          fields.effective_date = el.value || null;
          if (el.value) { fields.effective_date_kind = "explicit"; }
        } else {
          fields[el.name] = el.value || null;
        }
      });
      fetch("/api/v1/events/" + form.dataset.review + "/review", {
        method: "POST", headers: headers(),
        body: JSON.stringify({ fields: fields, reviewer: reviewer.trim(), promote_to_gold: form.elements.promote_to_gold.checked })
      }).then(function (res) {
        if (!res.ok) { result.textContent = why(res); return; }
        result.textContent = "Saved as checked.";
        form.classList.add("is-done");
        form.querySelector("button[type=submit]").disabled = true;
      }).catch(function () { result.textContent = "Could not reach the server."; });
    });
  });
})();
