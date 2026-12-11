// Renders the view model the plugin posts ({ type: "state" }) twice, as the full layout and as
// the compact bar (CSS shows one by the panel's size), and posts intents back: ready, refresh,
// handoff, send, clearPerson, dismiss and retrySync; in User mode also signIn (with the address
// typed), cancelSignIn, openApproval, signOut, sendToPrint and openJob. Text is always set with
// textContent; nothing from the plugin is parsed as HTML, and the page never sees a token.
(function () {
  "use strict";

  var REFRESH_MS = 2000;
  // Blockers the account section explains itself.
  var ACCOUNT_BLOCKERS = { address_needed: true, not_signed_in: true, signing_in: true };
  // The person chose "Use another address" while signed out.
  var changingAddress = false;
  var ICONS = {
    ok: "M3.5 8.5l3 3 6-7",
    critical: "M8 4.5v4.5M8 11.5v.01",
    warning: "M8 4.5v4.5M8 11.5v.01",
  };

  function byId(id) {
    return document.getElementById(id);
  }

  function post(type, extra) {
    if (window.orca && typeof window.orca.postMessage === "function") {
      var message = { type: type };
      if (extra) {
        Object.keys(extra).forEach(function (key) {
          message[key] = extra[key];
        });
      }
      window.orca.postMessage(message);
    }
  }

  function element(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function icon(tone) {
    var path = ICONS[tone];
    if (!path) return null;
    var ns = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("class", "status-icon");
    svg.setAttribute("aria-hidden", "true");
    var shape = document.createElementNS(ns, "path");
    shape.setAttribute("d", path);
    shape.setAttribute("fill", "none");
    shape.setAttribute("stroke", tone === "ok" ? "var(--ok)" : "var(--critical)");
    shape.setAttribute("stroke-width", "1.8");
    shape.setAttribute("stroke-linecap", "round");
    shape.setAttribute("stroke-linejoin", "round");
    svg.appendChild(shape);
    return svg;
  }

  function setTone(node, base, tone) {
    node.className = base + (tone ? " tone-" + tone : "");
  }

  function renderHeader(header) {
    var parts = [header.station, header.site].filter(Boolean);
    byId("where").textContent = parts.join(" · ") || header.instance || "";
    byId("where").title = header.instance || "";
  }

  function renderNotice(notice) {
    var node = byId("notice");
    node.hidden = !notice;
    if (!notice) return;
    setTone(node, "notice", notice.tone);
    node.textContent = notice.text;
  }

  function renderPerson(person) {
    var section = byId("person");
    section.hidden = !person;
    if (!person) return;
    section.classList.toggle("anonymous", !person.identified);
    byId("avatar").textContent = person.identified ? person.name.trim().charAt(0).toUpperCase() : "?";
    byId("person-name").textContent = person.identified ? person.name : "Nobody identified";
    byId("person-hint").textContent = person.identified
      ? "Sending as this person"
      : person.required
        ? "This station asks you to identify in Pluraprint Desktop when you send."
        : "Send now, and identify at the station when you prepare the job.";
    byId("clear-person").hidden = !person.identified;
  }

  function valueNode(row, slot) {
    var value = element("div", "value" + (row.tone === "critical" ? " critical" : ""));
    var mark = icon(row.tone === "critical" ? "critical" : null);
    if (slot !== undefined) value.appendChild(element("span", "slot", String(slot)));
    if (row.swatch) {
      var swatch = element("span", "swatch");
      swatch.style.background = row.swatch;
      swatch.title = row.swatch;
      value.appendChild(swatch);
    }
    var name = element("span", "value-name", row.name);
    name.title = row.name;
    value.appendChild(name);
    if (mark) value.appendChild(mark);
    return value;
  }

  function renderJob(job) {
    var section = byId("job");
    section.hidden = !job;
    if (!job) return;
    var rows = byId("rows");
    rows.replaceChildren();
    [job.printer, job.process].forEach(function (row) {
      rows.appendChild(element("dt", null, row.label));
      var dd = element("dd");
      dd.appendChild(valueNode(row));
      if (row.detail) dd.appendChild(element("div", "detail", row.detail));
      rows.appendChild(dd);
    });
    if (job.filaments.length) {
      rows.appendChild(element("dt", null, job.filaments.length > 1 ? "Filaments" : "Filament"));
      var dd = element("dd");
      job.filaments.forEach(function (row) {
        dd.appendChild(valueNode(row, job.filaments.length > 1 ? row.slot : undefined));
      });
      rows.appendChild(dd);
    }
    var matching = byId("matching");
    matching.hidden = !job.matching;
    if (job.matching) {
      setTone(matching, "matching", job.matching.tone);
      matching.textContent = job.matching.text;
    }
  }

  function renderBlockers(blockers, notice) {
    // A notice already explains a blocker that stops everything, and the account section
    // explains signing in.
    var shown = (notice ? blockers.slice(1) : blockers).filter(function (blocker) {
      return !ACCOUNT_BLOCKERS[blocker.code];
    });
    var section = byId("blockers");
    section.hidden = shown.length === 0;
    var list = byId("blocker-list");
    list.replaceChildren();
    shown.forEach(function (blocker) {
      list.appendChild(element("li", null, blocker.message));
    });
  }

  function renderSend(send, blockers) {
    var button = byId("send");
    var busy = send.phase === "identifying" || send.phase === "exporting" || send.phase === "uploading" || send.phase === "slicing";
    button.disabled = !send.enabled;
    button.setAttribute("aria-busy", busy ? "true" : "false");
    byId("send-label").textContent = send.label;

    var progress = byId("progress");
    progress.hidden = !busy;
    progress.classList.toggle("indeterminate", busy && send.progress === null);
    byId("progress-bar").style.width = send.progress === null ? "" : Math.round(send.progress * 100) + "%";

    var status = byId("send-status");
    var text = send.message || "";
    if (!text && send.phase === "uploading" && send.progress !== null) {
      text = "Uploading " + Math.round(send.progress * 100) + "%";
    }
    if (!text && !send.enabled && !busy && blockers.length) text = blockers[0].message;
    status.textContent = text;
    status.className = "send-status" + (send.phase === "failed" ? " critical" : "");

    var result = byId("result");
    result.hidden = !send.result;
    if (send.result) {
      byId("result-title").textContent = send.result.title;
      var facts = byId("facts");
      facts.replaceChildren();
      send.result.facts.forEach(function (fact) {
        facts.appendChild(element("dt", null, fact.label));
        facts.appendChild(element("dd", null, fact.value));
      });
      var hint = byId("result-hint");
      hint.textContent = send.result.hint || "";
      hint.hidden = !send.result.hint;
    }
  }

  // -- User mode: the account ----------------------------------------------------------------

  function showOnly(ids, shown) {
    ids.forEach(function (id) {
      byId(id).hidden = id !== shown;
    });
  }

  function setInput(id, value) {
    var input = byId(id);
    if (document.activeElement !== input && !input.value) input.value = value || "";
  }

  function renderAccount(account) {
    var section = byId("account");
    section.hidden = !account;
    if (!account) return;
    if (account.status === "signedIn" || account.status === "starting") changingAddress = false;
    var status = account.status === "signedOut" && changingAddress ? "address" : account.status;
    var panels = {
      address: "address-form",
      signedOut: "signed-out",
      starting: "starting",
      approving: "approving",
      signedIn: "signed-in",
    };
    showOnly(["address-form", "signed-out", "starting", "approving", "signed-in"], panels[status]);
    setInput("address", account.host);
    byId("address-cancel").hidden = !(changingAddress && account.origin);
    byId("signed-out-host").textContent = account.host || "";
    byId("code").textContent = account.code || "";
    if (account.person) {
      byId("account-avatar").textContent = account.person.initial;
      byId("account-name").textContent = account.person.name;
      byId("account-name").title = account.person.email || account.person.name;
      byId("account-host").textContent = "Signed in to " + (account.host || "Pluraprint");
    }
    var message = byId("account-message");
    message.hidden = !account.message;
    if (account.message) {
      setTone(message, "account-message", account.message.tone);
      message.textContent = account.message.text;
    }
  }

  // -- User mode: the sent job ---------------------------------------------------------------

  function renderJobCard(card) {
    var section = byId("job-card");
    section.hidden = !card;
    if (!card) return;
    setTone(section, "job-card", card.tone);
    byId("job-card-number").textContent = "Job " + card.number;
    byId("job-card-title").textContent = card.title;
    byId("job-card-title").title = card.title;
    byId("job-card-headline").textContent = card.headline;

    var materials = byId("job-card-materials");
    materials.replaceChildren();
    materials.hidden = card.materials.length === 0;
    card.materials.forEach(function (material) {
      var item = element("li", "material");
      var swatch = element("span", "swatch" + (material.color ? "" : " unknown"));
      if (material.color) swatch.style.background = material.color;
      swatch.setAttribute("aria-hidden", "true");
      item.appendChild(swatch);
      var name = element("span", "material-name", material.name);
      name.title = card.materials.length > 1 ? "Slot " + material.slot + ": " + material.name : material.name;
      item.appendChild(name);
      materials.appendChild(item);
    });

    var facts = byId("job-card-facts");
    facts.replaceChildren();
    card.facts.forEach(function (fact) {
      facts.appendChild(element("dt", null, fact.label));
      facts.appendChild(element("dd", null, fact.value));
    });

    var steps = byId("job-card-steps");
    steps.replaceChildren();
    steps.hidden = card.steps.length === 0;
    card.steps.forEach(function (step) {
      var item = element("li", "step step-" + step.state);
      if (step.state === "current") item.setAttribute("aria-current", "step");
      item.appendChild(element("span", "step-dot"));
      var text = element("div", "step-text");
      var label = element("span", "step-label", step.label);
      text.appendChild(label);
      text.appendChild(element("span", "visually-hidden", ", " + step.stateLabel));
      if (step.detail) text.appendChild(element("span", "step-detail", step.detail));
      item.appendChild(text);
      steps.appendChild(item);
    });

    var message = byId("job-card-message");
    message.textContent = card.message || "";
    message.hidden = !card.message;
    var error = byId("job-card-error");
    error.textContent = card.error || "";
    error.hidden = !card.error;

    var action = card.action;
    var button = byId("job-action");
    var station = byId("job-station");
    button.hidden = !action || action.kind === "station";
    station.hidden = !action || action.kind !== "station";
    if (action && action.kind === "station") station.textContent = action.label;
    if (action && action.kind !== "station") {
      button.textContent = action.label;
      button.disabled = !action.enabled;
      button.setAttribute("aria-busy", action.busy ? "true" : "false");
      button.dataset.kind = action.kind;
    }
  }

  function jobAction(button) {
    post(button.dataset.kind === "open" ? "openJob" : "sendToPrint");
  }

  function renderFooter(state) {
    var sync = byId("sync");
    sync.textContent = state.sync.text || "";
    sync.className = "sync" + (state.sync.tone === "warning" ? " warning" : "");
    byId("retry-sync").hidden = state.sync.tone !== "warning";
    byId("version").textContent = "v" + state.version;
  }

  function renderEditing(editing) {
    var node = byId("editing");
    node.hidden = !editing;
    if (editing) node.textContent = editing.text;
  }

  // -- The compact bar ----------------------------------------------------------------------

  function chip(label, text, critical, swatches) {
    var node = element("li", "chip" + (critical ? " critical" : ""));
    node.title = label + ": " + text;
    node.appendChild(element("span", "visually-hidden", label + ": "));
    (swatches || []).forEach(function (color) {
      var swatch = element("span", "swatch");
      swatch.style.background = color;
      swatch.setAttribute("aria-hidden", "true");
      node.appendChild(swatch);
    });
    node.appendChild(element("span", "chip-name", text));
    var mark = icon(critical ? "critical" : null);
    if (mark) node.appendChild(mark);
    return node;
  }

  function renderBarPerson(person) {
    var node = byId("bar-person");
    node.hidden = !person;
    if (!person) return;
    node.classList.toggle("anonymous", !person.identified);
    var name = byId("bar-person-name");
    name.textContent = person.identified ? person.name : "Not identified";
    name.title = person.identified
      ? "Sending as " + person.name
      : person.required
        ? "This station asks you to identify in Pluraprint Desktop when you send."
        : "Send now, and identify at the station when you prepare the job.";
    byId("bar-clear-person").hidden = !person.identified;
  }

  function renderBarJob(job) {
    var chips = byId("bar-chips");
    chips.hidden = !job;
    chips.replaceChildren();
    if (!job) return;
    chips.appendChild(chip("Printer", job.printer.name, job.printer.tone === "critical"));
    chips.appendChild(chip("Process", job.process.name, job.process.tone === "critical"));
    if (job.filaments.length) {
      var names = job.filaments.map(function (row) {
        return row.name;
      });
      var text = names[0] + (names.length > 1 ? " +" + (names.length - 1) : "");
      var critical = job.filaments.some(function (row) {
        return row.tone === "critical";
      });
      var swatches = job.filaments
        .map(function (row) {
          return row.swatch;
        })
        .filter(Boolean);
      var node = chip(names.length > 1 ? "Filaments" : "Filament", text, critical, swatches);
      node.title = (names.length > 1 ? "Filaments: " : "Filament: ") + names.join(", ");
      chips.appendChild(node);
    }
  }

  function renderBarAccount(state) {
    var account = state.account;
    var status = account ? account.status : null;
    if (status === "signedOut" && changingAddress) status = "address";
    byId("bar-address-form").hidden = status !== "address";
    byId("bar-approving").hidden = status !== "approving" && status !== "starting";
    byId("bar-signed-out").hidden = status !== "signedOut";
    if (account) {
      setInput("bar-address", account.host);
      byId("bar-code").textContent = account.code || "…";
    }
    // Who is signed in, where a kiosk shows who is identified.
    if (status === "signedIn" && account.person) {
      var node = byId("bar-person");
      node.hidden = false;
      node.classList.remove("anonymous");
      byId("bar-person-name").textContent = account.person.name;
      byId("bar-person-name").title = "Signed in to " + (account.host || "Pluraprint");
      byId("bar-clear-person").hidden = true;
    }
  }

  function renderBarSend(state) {
    var send = state.send;
    var busy = send.phase === "identifying" || send.phase === "exporting" || send.phase === "uploading" || send.phase === "slicing";
    var result = send.result;
    var card = state.jobCard;
    var signedOut = state.account && state.account.status !== "signedIn";

    var line = byId("bar-line");
    var summary = card
      ? { tone: card.tone, text: card.line }
      : result
        ? { tone: "ok", text: result.line }
        : state.summary;
    line.textContent = summary ? summary.text : "";
    line.title = summary ? summary.text : "";
    setTone(line, "bar-line", summary ? summary.tone : null);

    var button = byId("bar-send");
    button.disabled = !send.enabled;
    button.setAttribute("aria-busy", busy ? "true" : "false");
    byId("bar-send-label").textContent = send.label;
    var progress = byId("bar-progress");
    progress.hidden = !busy;
    progress.classList.toggle("indeterminate", busy && send.progress === null);
    byId("bar-progress-bar").style.width =
      send.progress === null ? "" : Math.round(send.progress * 100) + "%";
    button.hidden = Boolean(signedOut || card);
    byId("bar-dismiss").hidden = !result && !card;

    var action = card && card.action && card.action.kind !== "station" ? card.action : null;
    var jobButton = byId("bar-job-action");
    jobButton.hidden = !action;
    if (action) {
      jobButton.textContent = action.label;
      jobButton.disabled = !action.enabled;
      jobButton.dataset.kind = action.kind;
    }
  }

  function renderBar(state) {
    renderBarPerson(state.person);
    renderBarAccount(state);
    renderBarJob(state.job);
    renderBarSend(state);
  }

  function render(state) {
    renderBar(state);
    renderHeader(state.header);
    renderNotice(state.notice);
    renderAccount(state.account);
    renderPerson(state.person);
    renderJob(state.job);
    renderBlockers(state.blockers, state.notice);
    byId("send-section").hidden = Boolean(state.account && state.account.status !== "signedIn");
    renderSend(state.send, state.blockers);
    renderJobCard(state.jobCard);
    renderEditing(state.editing);
    renderFooter(state);
  }

  function onMessage(message) {
    if (!message) return;
    if (message.type === "state") render(message);
    // Both ask for a call back on Orca's UI thread, which serves the page's messages.
    else if (message.type === "refresh" || message.type === "handoff") post(message.type);
  }

  function connect(attempt) {
    if (window.orca && typeof window.orca.onMessage === "function") {
      window.orca.onMessage(onMessage);
      post("ready");
      // Orca sends no event when a filament slot after the first changes, so check often.
      window.setInterval(function () {
        if (!document.hidden) post("refresh");
      }, REFRESH_MS);
      return;
    }
    if (attempt < 200) {
      window.setTimeout(function () {
        connect(attempt + 1);
      }, 25);
    }
  }

  [
    ["send", "send"],
    ["bar-send", "send"],
    ["clear-person", "clearPerson"],
    ["bar-clear-person", "clearPerson"],
    ["dismiss", "dismiss"],
    ["bar-dismiss", "dismiss"],
  ].forEach(function (pair) {
    byId(pair[0]).addEventListener("click", function () {
      post(pair[1]);
    });
  });
  byId("retry-sync").addEventListener("click", function () {
    post("retrySync");
  });

  // User mode.
  function signInWith(inputId) {
    return function (event) {
      event.preventDefault();
      var address = byId(inputId).value.trim();
      post("signIn", address ? { address: address } : null);
    };
  }
  byId("address-form").addEventListener("submit", signInWith("address"));
  byId("bar-address-form").addEventListener("submit", signInWith("bar-address"));
  byId("change-address").addEventListener("click", function () {
    changingAddress = true;
    byId("address-form").hidden = false;
    byId("signed-out").hidden = true;
    byId("address-cancel").hidden = false;
    byId("address").select();
    byId("address").focus();
  });
  byId("address-cancel").addEventListener("click", function () {
    changingAddress = false;
    byId("address-form").hidden = true;
    byId("signed-out").hidden = false;
    byId("sign-in").focus();
  });
  [
    ["sign-in", "signIn"],
    ["bar-sign-in", "signIn"],
    ["cancel-sign-in", "cancelSignIn"],
    ["bar-cancel-sign-in", "cancelSignIn"],
    ["open-approval", "openApproval"],
    ["sign-out", "signOut"],
    ["job-dismiss", "dismiss"],
  ].forEach(function (pair) {
    byId(pair[0]).addEventListener("click", function () {
      post(pair[1]);
    });
  });
  ["job-action", "bar-job-action"].forEach(function (id) {
    byId(id).addEventListener("click", function () {
      jobAction(byId(id));
    });
  });

  connect(0);
})();
