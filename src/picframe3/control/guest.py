"""The page where guests add a photograph and see it go up (issue #38).

A visitor stands in front of the frame with a phone.  They scan the printed
code, choose a photograph, and a moment later it is on the wall; if the owner
allows it they can also pause the slideshow while everybody looks.  That is all
this page does.  It does not list the library, it does not say what is on the
frame, and it has no settings.

**It asks for no password, even when the rest of the web interface does.**
That is the point of it: a printed code that then wants the owner's password is
no use to a guest.  So everything it can do is written out here, under one
address of its own (``/add``), and it is off until ``guest.enabled`` is on.
The Host and Origin checks in :mod:`picframe3.control.http` apply to it like to
everything else.

**A guest can only bring up what a guest has just sent.**  The frame answers an
upload with a ticket, a random word that stands for that one file, and "show
it" takes a ticket and never a picture's number.  Numbers can be counted
through; tickets cannot, so nobody can page through the library from here.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
from collections import OrderedDict
from typing import Any

from .. import intake, phone
from .. import upload as upload_module
from ..events import Action, Command

try:
    from fastapi import HTTPException, Query, Request, Response
    from fastapi.responses import FileResponse, RedirectResponse
except ImportError:  # pragma: no cover - optional dependency
    pass

_log = logging.getLogger(__name__)

PAGE = phone.GUEST_PATH
UPLOAD_PATH = PAGE + "/photo"

PAGE_ROOT = os.path.join(os.path.dirname(os.path.dirname(__file__)), "web_guest")

#: The files the page is made of: address -> name.
ASSETS = {PAGE: "index.html", PAGE + "/guest.js": "guest.js", PAGE + "/guest.css": "guest.css"}

#: The same address as people type it: with a slash at the end, or with the
#: capital a phone puts in front.  Without these the answer was a bare
#: ``{"detail":"Not Found"}``, which looks like a broken frame (issue #38).
TYPED = ("/add/", "/Add", "/Add/", "/ADD", "/ADD/")

#: How long a guest's pause lasts.  A guest who pauses and goes home must not
#: leave the owner's frame on one picture for a week.
PAUSE_SECONDS = 600

#: The buttons, and nothing else: (action, payload).
BUTTONS: dict[str, tuple[Action, dict[str, Any]]] = {
    "previous": (Action.PREVIOUS, {}),
    "next": (Action.NEXT, {}),
    "pause": (Action.PAUSE, {"seconds": PAUSE_SECONDS}),
    "resume": (Action.RESUME, {}),
}

#: How many tickets a running frame remembers.
KEEP_TICKETS = 2000


class Guests:
    """What guests have sent since the frame started, and how to show it."""

    def __init__(self, frame: Any) -> None:
        self.frame = frame
        self._tickets: OrderedDict[str, str] = OrderedDict()
        #: Two at a time, and not the owner's two: a phone that has wandered
        #: out of the Wi-Fi in the middle of a video must not hold up the
        #: pictures somebody is adding from the Library tab.
        self.slots = asyncio.Semaphore(2)

    @property
    def enabled(self) -> bool:
        return bool(self.frame.config.guest.enabled)

    def ticket(self, path: str) -> str:
        word = secrets.token_urlsafe(12)
        self._tickets[word] = path
        while len(self._tickets) > KEEP_TICKETS:
            self._tickets.popitem(last=False)
        return word

    async def show(self, ticket: str) -> None:
        """Put the picture behind a ticket on the wall.

        The watcher finds a new file within a few seconds of the folder going
        quiet, and while a guest is still sending the rest it is not quiet.  So
        the file is indexed here if nobody has been to see it yet: the guest is
        standing there waiting.
        """
        path = self._tickets.get(ticket)
        if path is None:
            raise HTTPException(404, "The frame has been restarted since. "
                                     "Please add the photo again.")
        if self.frame.library is None:
            raise HTTPException(503, "The frame is still starting. Try again in a moment.")
        loop = asyncio.get_running_loop()
        record, reason, indexed = await loop.run_in_executor(None, self._find, path)
        if indexed:
            # What the watcher would have said; it finds nothing new now.
            self.frame._library_changed()
        if record is None:
            raise HTTPException(409, f"The frame cannot show this one: {reason}.")
        self.frame.bus.submit(Command(Action.JUMP, {"id": record.id}, source="guest"))

    def _find(self, path: str) -> tuple[Any, str, bool]:
        """(record or None, why not, was it indexed just now).  On a thread."""
        library = self.frame.library
        record = library.by_path(path)
        indexed = False
        if record is None and self.frame.scanner is not None:
            result = self.frame.scanner.rescan_paths([path])
            record = library.by_path(path)
            indexed = record is not None
            if path in result.reasons:
                return None, result.reasons[path], indexed
        if record is None or not os.path.exists(record.path):
            return None, "it is no longer on the frame", indexed
        if record.held:
            return None, "it was removed from this frame before", indexed
        if record.hidden:
            return None, "it cannot be opened", indexed
        return record, "", indexed


def add_routes(api: Any, server: Any) -> None:
    """Everything a guest can reach.  No login on any of it, on purpose."""
    frame = server.app
    guests = Guests(frame)

    def on_or_404() -> None:
        if not guests.enabled:
            raise HTTPException(404, "The page for guests is switched off on this frame.")

    def asset(address: str, name: str) -> None:
        @api.get(address, include_in_schema=False)
        async def serve():
            if not guests.enabled:
                return Response(phone.guest_page_off(), status_code=404,
                                media_type="text/html; charset=utf-8",
                                headers={"Cache-Control": "no-store"})
            # Checked with the frame each time, as the main page's files are.
            return FileResponse(os.path.join(PAGE_ROOT, name),
                                headers={"Cache-Control": "no-cache"})

    for address, name in ASSETS.items():
        asset(address, name)

    async def typed():
        # Temporary, so that no browser remembers it; and on to the page even
        # while that is off, because the page says so in words.
        return RedirectResponse(PAGE, status_code=307,
                                headers={"Cache-Control": "no-store"})

    for address in TYPED:
        api.get(address, include_in_schema=False)(typed)

    @api.get(PAGE + "/status")
    async def guest_status():
        """What the page needs to know, and nothing about the pictures."""
        on_or_404()
        info = upload_module.status(frame.config)
        return {
            "ready": not info["error"],
            "controls": bool(frame.config.guest.allow_controls),
            "paused": bool(frame.paused),
            "pause_left": frame.pause_left,
            "display_on": bool(frame.display_on),
            "max_file_mb": info["max_file_mb"],
            "videos": info["videos"],
            "extensions": info["extensions"],
        }

    @api.put(UPLOAD_PATH)
    async def guest_upload(request: Request, name: str = Query(..., max_length=400)):
        """One picture as the request body.  A guest does not choose a folder."""
        on_or_404()
        async with guests.slots:
            try:
                done, path = await upload_module.take(
                    frame, request, name, recent=server._uploaded, guest=True)
            except upload_module.UploadError as exc:
                # The owner's page says what is wrong inside the file; to a
                # guest that is noise.
                raise HTTPException(exc.status, "The frame cannot show this file."
                                    if exc.status == 415 else exc.message) from None
        return {"status": done["status"], "name": done["name"],
                "ticket": guests.ticket(intake.library_path(frame.config, path))}

    @api.post(PAGE + "/show/{ticket}")
    async def guest_show(ticket: str):
        on_or_404()
        await guests.show(ticket)
        return {"ok": True}

    @api.post(PAGE + "/control/{button}")
    async def guest_control(button: str):
        on_or_404()
        if button not in BUTTONS:
            raise HTTPException(404, "no such button")
        if not frame.config.guest.allow_controls:
            raise HTTPException(403, "Guests cannot control the slideshow on this frame.")
        action, payload = BUTTONS[button]
        frame.bus.submit(Command(action, dict(payload), source="guest"))
        return {"ok": True}
