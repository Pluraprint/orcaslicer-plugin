// The launcher: asks the plugin to sign the tab in, then hands the tab to the station pages.
// Every message to the plugin carries this page's nonce, which only this page knows.
(function () {
  "use strict";

  var nonce = document.documentElement.getAttribute("data-nonce") || "";
  var TITLES = {
    waiting: "Waiting for Pluraprint Desktop…",
    unavailable: "Pluraprint isn't connected",
    opening: "Opening Pluraprint…",
    failed: "Couldn't open Pluraprint",
  };

  function byId(id) {
    return document.getElementById(id);
  }

  function post(type) {
    if (window.orca && typeof window.orca.postMessage === "function") {
      window.orca.postMessage({ type: type, nonce: nonce });
    }
  }

  function showStatus(status, message) {
    byId("title").textContent = TITLES[status] || TITLES.opening;
    byId("text").textContent = message || "";
    byId("progress").hidden = status !== "opening" && status !== "waiting";
    byId("retry").hidden = status !== "failed";
  }

  function isInstanceLink(url) {
    try {
      var parsed = new URL(url);
      return parsed.protocol === "https:" || parsed.protocol === "http:";
    } catch (error) {
      return false;
    }
  }

  function onMessage(message) {
    if (!message || typeof message !== "object") return;
    if (message.type === "status") {
      showStatus(message.status, message.message);
    } else if (message.type === "navigate" && message.nonce === nonce && isInstanceLink(message.url)) {
      // Replace, so Back never returns to a spent sign-in link.
      window.location.replace(message.url);
    }
  }

  function connect(attempt) {
    if (window.orca && typeof window.orca.onMessage === "function") {
      window.orca.onMessage(onMessage);
      post("ready");
      return;
    }
    if (attempt < 200) {
      window.setTimeout(function () {
        connect(attempt + 1);
      }, 25);
    }
  }

  byId("retry").addEventListener("click", function () {
    showStatus("opening");
    post("retry");
  });

  connect(0);
})();
