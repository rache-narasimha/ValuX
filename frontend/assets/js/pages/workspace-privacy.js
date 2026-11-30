"use strict";

if (new URLSearchParams(window.location.search).get("from") === "website") {
  const websiteLink = document.getElementById("workspace-policy-website");
  const signInLink = document.getElementById("workspace-policy-sign-in");
  const isLocalHost = ["localhost", "127.0.0.1", "[::1]"].includes(window.location.hostname)
    || /^(?:192\.168\.|10\.|172\.(?:1[6-9]|2\d|3[01])\.)/.test(window.location.hostname);
  const websiteUrl = isLocalHost ? new URL("/valux", window.location.origin) : new URL("https://valuxtech.com/");
  websiteLink.href = websiteUrl.href;
  const websiteSignIn = new URL(websiteUrl.href);
  websiteSignIn.hash = "workspace-sign-in";
  websiteLink.hidden = false;
  signInLink.href = websiteSignIn.href;
}
