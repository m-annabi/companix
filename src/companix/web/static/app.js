// companix : petits confort d'usage. Tout fonctionne aussi sans JavaScript (formulaires classiques).
(function () {
  "use strict";

  // --- Dépôt d'un lot par glisser-déposer ---------------------------------------------------
  document.querySelectorAll("[data-dropzone]").forEach(function (form) {
    var input = form.querySelector('input[type="file"]');
    var hint = form.querySelector("[data-dropzone-hint]");
    var button = form.querySelector("button");
    ["dragenter", "dragover"].forEach(function (name) {
      form.addEventListener(name, function (event) {
        event.preventDefault();
        form.classList.add("is-over");
      });
    });
    ["dragleave", "drop"].forEach(function (name) {
      form.addEventListener(name, function () {
        form.classList.remove("is-over");
      });
    });
    form.addEventListener("drop", function (event) {
      event.preventDefault();
      if (event.dataTransfer && event.dataTransfer.files.length) {
        input.files = event.dataTransfer.files;
        input.dispatchEvent(new Event("change"));
      }
    });
    input.addEventListener("change", function () {
      if (input.files.length && hint) {
        var file = input.files[0];
        hint.textContent = file.name + " (" + (file.size / 1048576).toFixed(1) + " Mo)";
      }
    });
    form.addEventListener("submit", function () {
      if (button) {
        button.disabled = true;
        button.textContent = "Envoi en cours…";
      }
    });
  });

  // --- Copie dans le presse-papiers (IBAN, référence) -----------------------------------------
  document.querySelectorAll("[data-copy]").forEach(function (button) {
    button.addEventListener("click", function () {
      var value = button.getAttribute("data-copy");
      var done = function () {
        var label = button.textContent;
        button.textContent = "Copié";
        setTimeout(function () {
          button.textContent = label;
        }, 1500);
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(value).then(done);
      } else {
        var field = document.createElement("textarea");
        field.value = value;
        document.body.appendChild(field);
        field.select();
        document.execCommand("copy");
        field.remove();
        done();
      }
    });
  });

  // --- Suivi d'un traitement en cours -----------------------------------------------------------
  document.querySelectorAll("[data-poll]").forEach(function (node) {
    var url = node.getAttribute("data-poll");
    var text = node.querySelector("[data-poll-text]");
    var bar = node.querySelector("progress");
    var reload = node.hasAttribute("data-poll-reload");
    var pending = node.getAttribute("data-poll-pending");
    var isLetter = node.hasAttribute("data-poll-letter");
    var stages = { pages: "lecture des pages", decoupage: "découpage" };

    function tick() {
      fetch(url, { headers: { Accept: "application/json" }, credentials: "same-origin" })
        .then(function (response) {
          if (!response.ok) throw new Error(String(response.status));
          return response.json();
        })
        .then(function (data) {
          if (isLetter) {
            if (data.analyse_statut !== "en_attente") return location.reload();
          } else if (pending !== null) {
            if (String(data.analyses_en_attente) !== pending) return location.reload();
          } else {
            var working = data.statut === "en_file" || data.statut === "en_cours";
            if (bar) {
              bar.max = data.pages || 1;
              bar.value = data.pages_lues || 0;
            }
            if (text && working) {
              text.textContent =
                data.statut === "en_file"
                  ? "En attente de son tour."
                  : data.pages_lues + " page" + (data.pages_lues > 1 ? "s" : "") + " sur " + data.pages +
                    (stages[data.etape] ? ", " + stages[data.etape] + "." : ".");
            }
            if (!working) {
              if (reload) return location.reload();
              if (text) text.textContent = data.statut === "erreur" ? "Arrêté sur une erreur." : "Terminé.";
              return;
            }
          }
          setTimeout(tick, 2500);
        })
        .catch(function () {
          setTimeout(tick, 6000);
        });
    }
    setTimeout(tick, 1500);
  });

  // --- Éditeur de découpage : regrouper visuellement les pages entre deux coups de ciseaux -------
  document.querySelectorAll("[data-cut-editor]").forEach(function (form) {
    var counter = form.querySelector("[data-cut-count]");
    function regroup() {
      var group = 0;
      var first = true;
      form.querySelectorAll(".strip > *").forEach(function (node) {
        if (node.classList.contains("cut")) {
          if (node.querySelector("input").checked) group += 1;
        } else if (node.hasAttribute("data-page")) {
          node.classList.toggle("alt", group % 2 === 1);
          first = false;
        }
      });
      if (counter && !first) {
        counter.textContent = group + 1 + " courrier" + (group ? "s" : "") + " avec ce découpage";
      }
    }
    form.addEventListener("change", regroup);
    regroup();
  });
})();
