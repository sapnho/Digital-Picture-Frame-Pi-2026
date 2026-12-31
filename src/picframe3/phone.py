"""Getting the picture on the wall onto somebody's phone (issue #36).

With ``viewer.pause_qr`` on, a paused frame shows a QR code.  It opens a small
page from the frame with the picture on it, so that nobody needs an app, an
account or the settings page: scan, press and hold, save.

A page rather than the bare file, because a photograph alone in a browser does
not say how to keep it, because a phone that cannot draw HEIC needs a button
instead, and because two portraits side by side fit on one page and so need
only one code.

**The page asks for no password, even when the rest of the web interface
does.**  Whoever scans the code is looking at the picture already.  What keeps
the rest of the library shut is the link: a random word instead of the
picture's number, good for the pictures on the frame at that moment and for an
hour after they have gone (:class:`SaveLinks`).  Numbers can be counted
through; words cannot.

And the other way round (issue #38): the code to print and put beside the
frame, which opens the page where a guest adds a photograph.  That page is in
:mod:`picframe3.control.guest`; the code, its address and the card are here.
"""

from __future__ import annotations

import html
import ipaddress
import os
import secrets
import socket
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from typing import Any

#: Where the page lives.  Short on purpose: every character makes the code
#: denser, and a dense code is harder to scan from across the room.
PAGE_PATH = "/save"

#: Where guests add a photograph.
GUEST_PATH = "/add"

#: How long a link still works once its picture has left the frame, or the
#: slideshow has gone on: time to walk off, sit down and save it.
LINK_SECONDS = 3600.0

#: How many links a running frame remembers.
KEEP_LINKS = 500


def lan_address(host: str = "") -> str:
    """The address a phone on the same network reaches this frame at.

    An address rather than ``frame.local``, which not every phone resolves.
    Empty when there is none: no network, or a web interface that listens on
    the frame itself only.
    """
    text = str(host or "").strip().strip("[]")
    if text in ("", "0.0.0.0", "::"):
        # Connecting a UDP socket sends nothing; it only makes the kernel pick
        # the interface, and with it the address, that leads off this machine.
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect(("192.0.2.1", 9))
                text = probe.getsockname()[0]
        except OSError:
            return ""
    if text.lower() == "localhost":
        return ""
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return text                                   # a name somebody chose
    if address.is_loopback or address.is_unspecified:
        return ""
    return f"[{text}]" if address.version == 6 else text


class SaveLinks:
    """The words in the codes, and the pictures each of them opens.

    Kept in memory only, so a restart ends them all.  A word stands for files
    and not for ids: ids are handed out again after a reindex, and a link
    without a password must never come to mean another picture.

    The frame asks for words from its own loop and the web server looks them
    up from another thread, hence the lock.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        #: word -> (paths, when it stops working), the longest unused first.
        self._links: OrderedDict[str, tuple[tuple[str, ...], float]] = OrderedDict()

    def word(self, paths: Sequence[str]) -> str:
        """The word for these pictures, good for another hour from now.

        The same one for as long as it lasts, so that the code on the screen
        does not change under the camera that is reading it.
        """
        wanted = tuple(paths)
        now = self._clock()
        with self._lock:
            for old in [w for w, (_, until) in self._links.items() if until <= now]:
                del self._links[old]
            word = next((w for w, (held, _) in self._links.items() if held == wanted), "")
            # 72 bits: far beyond guessing in an hour, and short enough that
            # the code does not get denser.
            word = word or secrets.token_urlsafe(9)
            self._links[word] = (wanted, now + LINK_SECONDS)
            self._links.move_to_end(word)
            while len(self._links) > KEEP_LINKS:
                self._links.popitem(last=False)
        return word

    def paths(self, word: str) -> tuple[str, ...]:
        """What a word opens; nothing if it has run out or never was one."""
        with self._lock:
            paths, until = self._links.get(word, ((), 0.0))
            return paths if self._clock() < until else ()


def page_url(http_config: Any, word: str) -> str:
    """The link in the code, or "" when no phone could follow it."""
    if not http_config.enabled or not word:
        return ""
    address = lan_address(http_config.host)
    if not address:
        return ""
    return f"http://{address}:{http_config.port}{PAGE_PATH}/{word}"


_STYLE = """
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body { margin: 0; padding: 16px; background: #14151a; color: #f2f2f5;
  font: 17px/1.45 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
main { max-width: 900px; margin: 0 auto; }
figure { margin: 0 0 36px; }
img, video { display: block; width: 100%; height: auto; border-radius: 12px;
  background: #000; -webkit-touch-callout: default; }
figcaption { padding: 14px 2px 0; text-align: center; }
p { margin: 0 0 14px; }
.other { display: none; }
.cannot-show .hold { display: none; }
.cannot-show .other { display: block; }
a { display: inline-block; padding: 12px 22px; border-radius: 999px;
  background: #4f56d3; color: #fff; font-weight: 600; text-decoration: none; }
"""

_VIDEO_HINT = ("Download the video to save it. On an iPhone it goes to the "
               "Files app: open it there, tap Share, then Save Video.")
_OTHER_HINT = ("This browser cannot show the original, only a small preview. "
               "Download the original to save it.")


def _figure(base: str, record: Any) -> str:
    name = html.escape(os.path.basename(record.path), quote=True)
    button = f'<a href="{base}/file?download=1">Download original</a>'
    if record.is_video:
        return (f'<figure><video controls playsinline preload="metadata" '
                f'src="{base}/file"></video>'
                f"<figcaption><p>{_VIDEO_HINT}</p>{button}</figcaption></figure>")
    # Chrome cannot draw HEIC, and no phone draws every TIFF.  The thumbnail is
    # a JPEG, so it stands in -- and the words change, because pressing and
    # holding would then save the small one.
    fallback = (f"this.onerror=null;this.src='{base}/thumb';"
                "this.closest('figure').className='cannot-show'")
    return (f'<figure><img src="{base}/file" alt="{name}" '
            f'onerror="{fallback}">'
            '<figcaption><p class="hold">Press and hold the picture to save it.</p>'
            f'<p class="other">{_OTHER_HINT}</p>{button}</figcaption></figure>')


def page(word: str, records: Mapping[int, Any]) -> str:
    """The page behind the code, or a sentence saying the link has run out.

    ``records`` are the pictures by their place in the link, 1 or 2: of a pair
    the other one keeps its address when one has been removed.
    """
    base = f"{PAGE_PATH}/{html.escape(word, quote=True)}"
    body = "".join(_figure(f"{base}/{n}", r) for n, r in records.items()) or (
        "<p>This link no longer works. "
        "Pause the frame on the picture again and scan the new code.</p>")
    title = "Save this picture" if len(records) < 2 else "Save these pictures"
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<meta name="robots" content="noindex">'
            f"<title>{title}</title><style>{_STYLE}</style></head>"
            f"<body><main>{body}</main></body></html>")


# -- the code beside the frame --------------------------------------------------

def guest_info(config: Any) -> dict[str, Any]:
    """The guests' page as its owner sees it: where it is, and its code.

    The code holds the address in numbers, like the one on a paused frame,
    because not every phone finds ``frame.local``.  A printed card outlives an
    address, though, so the name goes underneath it to be typed.
    """
    http = config.http
    address = lan_address(http.host) if http.enabled else ""
    url = f"http://{address}:{http.port}{GUEST_PATH}" if address else ""
    name = socket.gethostname().split(".")[0].lower()
    listens_everywhere = str(http.host or "").strip() in ("", "0.0.0.0", "::")
    typed = (f"http://{name}.local:{http.port}{GUEST_PATH}"
             if url and name and name != "localhost" and listens_everywhere else "")
    return {"enabled": bool(config.guest.enabled), "url": url, "name_url": typed,
            "qr": qr_svg(url) if url else "",
            "password": bool(http.auth_user)}


def qr_svg(text: str) -> str:
    """The code as an SVG to put into a page, or "" without segno."""
    try:
        import segno
    except ImportError:
        return ""
    # Medium correction rather than low: a printed card gets a fingerprint or
    # a crease, which a code on a screen does not.
    return segno.make(text, micro=False, error="m").svg_inline(
        scale=8, border=4, dark="#000", light="#fff", omitsize=True)


_CARD_STYLE = """
@page { margin: 15mm; }
* { box-sizing: border-box; }
body { margin: 0; padding: 32px 16px; background: #eceef6; color: #1d2433;
  font: 17px/1.45 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  text-align: center; }
.card { width: 100mm; max-width: 100%; margin: 0 auto; padding: 9mm 8mm 8mm;
  background: #fff; border: 1px solid #ccd2e3; border-radius: 6mm; }
h1 { margin: 0 0 1mm; font-size: 25px; line-height: 1.2; }
.card svg { display: block; width: 68mm; max-width: 100%; margin: 0 auto; }
.card p { margin: 0 0 4mm; }
.small { font-size: 13px; color: #667089; }
.card .small { margin: 0; overflow-wrap: anywhere; }
button { margin: 0 0 24px; padding: 12px 26px; border: 0; border-radius: 999px;
  background: #4f46e5; color: #fff; font: inherit; font-weight: 600; }
.note { max-width: 30em; margin: 24px auto 0; }
@media print {
  body { padding: 0; background: none; }
  button, .note { display: none; }
}
"""


def _html(title: str, style: str, body: str) -> str:
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<meta name="robots" content="noindex">'
            f"<title>{title}</title><style>{style}</style></head>"
            f"<body>{body}</body></html>")


def guest_card(config: Any) -> str:
    """A card to print and put beside the frame."""
    info = guest_info(config)
    if not info["qr"]:
        return _html("Card for guests", _CARD_STYLE,
                     "<p>There is no code to print: the frame has no address on "
                     "the network that a phone could reach.</p>")
    typed = html.escape(info["name_url"] or info["url"])
    return _html(
        "Card for guests", _CARD_STYLE,
        '<button type="button" onclick="print()">Print</button>'
        '<div class="card"><h1>Add your photo</h1>'
        "<p>and see it on this frame</p>"
        f'{info["qr"]}'
        "<p>Scan the code with your phone\u2019s camera and choose a photo.</p>"
        f'<p class="small">Your phone has to be on our Wi-Fi.<br>Or type: {typed}</p></div>'
        '<p class="note small">The code stops working if your router gives the frame '
        "a new address. Print the card again then, or let the router always give "
        "the frame the same address.</p>")


def guest_page_off() -> str:
    """What a guest reads while the page is switched off."""
    return _html("Add your photo", _STYLE,
                 "<main><p>Adding photos is switched off on this frame.</p></main>")
