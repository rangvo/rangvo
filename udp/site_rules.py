"""Websites whose documents the app deliberately doesn't take (Phase 37) – with the reason shown to the user.

Scribd: documents are shared only with Scribd's paying subscribers, and only when the uploader allowed downloads.
The "Scribd downloader" tools rebuild a document from the page pictures of its reader – that gets round the
paywall, so the app doesn't do it (owner's rule: no piracy). A subscriber who presses Scribd's own Download button
in the browser still gets the file through the extension – that link is a different address and isn't refused."""
from __future__ import annotations

import re

_SCRIBD = re.compile(r"^https?://(?:[\w-]+\.)?(?:scribd\.com|everand\.com)/(?:[a-z]{2}(?:-[a-z]{2})?/)?"
                     r"(?:document|doc|book|audiobook|presentation|read|listen|embeds|series|article|podcast-show|"
                     r"podcast|sheet-music|magazine|mag)/", re.I)

SCRIBD_MESSAGE = ("Scribd documents can only be downloaded by Scribd subscribers – and only when the uploader allows "
                  "it – through Scribd's own Download button. The app doesn't copy documents out of Scribd's reader "
                  "(that would get round their paywall). If you subscribe: open the document in your browser and "
                  "press Download – the extension hands the file to the app. Many documents on Scribd are also "
                  "published for free elsewhere: search for the title in Find Files.")


def closed_reason(url: str) -> str:
    """Why the app won't take this link ("" = no reason)."""
    if _SCRIBD.match((url or "").strip()):
        return SCRIBD_MESSAGE
    return ""
