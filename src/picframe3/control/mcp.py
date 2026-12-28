"""The frame as an MCP server: an AI assistant as one more control surface.

The Model Context Protocol is JSON-RPC 2.0 over HTTP.  An assistant such as
Claude asks which *tools* there are, then calls them.  Here every tool is a thin
wrapper over something the frame already does for the web page: it submits the
same :class:`~picframe3.events.Command` to the bus, or calls the same function a
REST route calls.  Nothing an assistant does is new behaviour, and the checks
that apply to the web page -- ``http.allow_delete``, the path rules for
settings, the ``Host`` and ``Origin`` guard, the login if one is set -- apply
here unchanged, because this answers inside the same FastAPI app.

Deliberately small:

* **Stateless "Streamable HTTP", JSON answers only.**  No event stream, no
  sessions: the frame has nothing to tell an assistant that the assistant did
  not ask for, and a session is state a restart would lose anyway.
* **Hand-written, not the ``mcp`` package.**  The four methods an assistant
  needs (``initialize``, ``tools/list``, ``tools/call``, ``ping``) are a page of
  code.  The SDK would add several dependencies and a fast-moving API to an
  appliance whose update policy is to pin everything (see ``pyproject.toml``).
* **Off by default** (``mcp.enabled``), and the tools that are hard to take
  back are only listed with ``mcp.allow_destructive``.  Emptying the trash is
  never offered: it is the one thing nothing can undo.

Both switches are read on every request, so turning them on or off in the
settings takes effect without a restart.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..events import Action, Command

if TYPE_CHECKING:  # pragma: no cover
    from .http import HttpServer

_log = logging.getLogger(__name__)

#: Protocol revisions this server speaks, newest first.  They differ in
#: transport details this server does not use (batching, the event stream), so
#: the answer is the same whichever a client asks for.
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

#: The longest side of a picture handed to an assistant.  A 4K PNG of the
#: screen is several megabytes, and base64 in a JSON answer makes it a third
#: larger again; an assistant judges a photograph perfectly well at this size.
IMAGE_EDGE = 1280

#: How long a tool that changed something waits before reporting the state:
#: long enough for the command to have been taken off the bus and applied.
SETTLE_SECONDS = 0.3

#: Sections an assistant may not change.  ``mcp`` because a tool that could
#: switch on its own destructive tools would make the switch meaningless;
#: ``http`` because every setting in it is a lock on this very door (the
#: login, the names it answers to, whether Remove works over the network).
#: ``mail`` because pointing the mailbox at another server would hand that
#: server the stored password, and widening the sender list decides who may
#: put a picture on somebody's wall.  ``guest`` because it opens a page that
#: asks nobody for a password.
LOCKED_SECTIONS = frozenset({"mcp", "http", "mail", "guest"})

INSTRUCTIONS = (
    "picframe3 is a digital picture frame on a Raspberry Pi. Start with "
    "frame_status to see what is on screen and which filter is in force. "
    "current_picture returns the photograph itself; screenshot returns what the "
    "panel shows, mat and caption included. Library ids from search_library are "
    "what show_picture takes. Filters narrow which pictures the slideshow draws "
    "from; preview_filters counts a filter without applying it. Settings use "
    "dotted keys such as slideshow.interval; get_settings lists them. "
    "To tag the pictures (\"tag the new pictures on my frame\"), call "
    "tagging_status, then next_untagged_batch and save_tags in turn; the "
    "tags then work in the tag filter and in search_library, in every "
    "language they were named in."
)

#: What an assistant is told with every contact sheet, so tagging comes out
#: the same whatever the person happened to type.  ``{languages}`` and
#: ``{example}`` are filled in from the frame's settings.
TAGGING_RULES = (
    "Look at the numbered contact sheet. For every cell give 3 to 8 tags for "
    "what is plainly in the picture: the kind of place or scene (beach, "
    "mountains, city, garden, restaurant), notable things and animals (dog, "
    "boat, cake, flowers), the occasion when it is obvious (birthday, wedding, "
    "Christmas), season or weather when it stands out (snow, sunset), and "
    "people, portrait or group when there are people. Use concrete nouns; no "
    "judgements such as 'beautiful', no camera terms, no colours unless they "
    "are the subject. Never guess who a person is: name a person only when "
    "the user has told you who it is. Reuse tags from the vocabulary whenever "
    "one fits, spelled exactly as there; make a new tag only when none fits. "
    "Name every tag in each of these languages: {languages}, as an object "
    "such as {example}. Then call save_tags with the batch_id and one entry "
    "per cell; a cell with nothing recognisable gets an empty list. If a cell "
    "is too small to judge, look_closer shows it larger. Carry on with "
    "next_untagged_batch until untagged_after_this is 0, telling the user how "
    "far along it is now and then. Every sheet stays in this conversation, so "
    "after about ten sheets suggest that the user continues in a new chat by "
    "saying 'continue tagging my frame': the frame remembers where it stopped."
)

#: How "beach" is written, for the example in TAGGING_RULES.
_BEACH = {"en": "beach", "de": "Strand", "fr": "plage", "it": "spiaggia",
          "es": "playa", "pt": "praia", "nl": "strand", "sv": "strand",
          "da": "strand", "nb": "strand", "fi": "ranta", "pl": "pla\u017ca",
          "cs": "pl\u00e1\u017e", "tr": "plaj"}

# JSON-RPC error codes
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602


class ToolError(Exception):
    """A tool that could not do what it was asked.  Reported to the assistant
    as a tool result with ``isError``, which it can read and act on, rather
    than as a protocol error."""


@dataclass
class Tool:
    name: str
    title: str
    description: str
    run: Callable[[dict[str, Any]], Awaitable[Any]]
    properties: dict[str, Any] = field(default_factory=dict)
    required: list[str] = field(default_factory=list)
    read_only: bool = False
    destructive: bool = False

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": {"type": "object", "properties": self.properties,
                            "required": list(self.required),
                            "additionalProperties": False},
            "annotations": {
                "title": self.title,
                "readOnlyHint": self.read_only,
                "destructiveHint": self.destructive,
                "idempotentHint": self.read_only,
                # Everything happens on this frame and nowhere else.
                "openWorldHint": False,
            },
        }


def _int(args: dict, name: str, default: int, low: int, high: int) -> int:
    value = args.get(name, default)
    try:
        value = int(value)
    except (TypeError, ValueError):
        raise ToolError(f"{name} must be a whole number") from None
    return max(low, min(high, value))


def _jpeg(data: bytes, edge: int = IMAGE_EDGE, quality: int = 82) -> bytes:
    """Any image the frame produced, as a JPEG no larger than ``edge``."""
    from PIL import Image

    with Image.open(io.BytesIO(data)) as image:
        image = image.convert("RGB")
        image.thumbnail((edge, edge))
        out = io.BytesIO()
        image.save(out, "JPEG", quality=quality)
        return out.getvalue()


def _image(data: bytes, mime: str = "image/jpeg") -> dict[str, Any]:
    return {"type": "image", "data": base64.b64encode(data).decode("ascii"),
            "mimeType": mime}


def _text(value: Any) -> dict[str, Any]:
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, indent=1, default=str)
    return {"type": "text", "text": value}


class McpEndpoint:
    """``POST /mcp``.  Built by :class:`~picframe3.control.http.HttpServer`."""

    def __init__(self, server: HttpServer):
        self.server = server
        self.app = server.app
        self.tools: dict[str, Tool] = {t.name: t for t in self._tools()}

    # ------------------------------------------------------------------
    # Switches, read on every request
    # ------------------------------------------------------------------
    @property
    def config(self):
        return self.app.config.mcp

    def offered(self) -> list[Tool]:
        return [t for t in self.tools.values()
                if not t.destructive or self.config.allow_destructive]

    # ------------------------------------------------------------------
    # JSON-RPC
    # ------------------------------------------------------------------
    async def handle(self, message: Any) -> dict[str, Any] | None:
        """Answer one JSON-RPC message.  ``None`` for a notification."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _error(None, INVALID_REQUEST, "not a JSON-RPC 2.0 message")
        method = message.get("method")
        ident = message.get("id")
        if not isinstance(method, str):
            # A response to something we never asked: nothing to say.
            return None if "result" in message or "error" in message else \
                _error(ident, INVALID_REQUEST, "no method")
        if "id" not in message:
            return None              # notifications/initialized and the like
        params = message.get("params") or {}
        if not isinstance(params, dict):
            return _error(ident, INVALID_PARAMS, "params must be an object")
        try:
            if method == "initialize":
                result = self._initialize(params)
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": [t.describe() for t in self.offered()]}
            elif method == "tools/call":
                result = await self._call(params)
            else:
                return _error(ident, METHOD_NOT_FOUND, f"no method {method!r}")
        except _ParamsError as exc:
            return _error(ident, INVALID_PARAMS, str(exc))
        return {"jsonrpc": "2.0", "id": ident, "result": result}

    def _initialize(self, params: dict) -> dict[str, Any]:
        asked = str(params.get("protocolVersion") or "")
        version = asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "picframe3", "title": "picframe3",
                           "version": getattr(self.app, "version", "")
                           or _package_version()},
            "instructions": INSTRUCTIONS,
        }

    async def _call(self, params: dict) -> dict[str, Any]:
        name = params.get("name")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            raise _ParamsError("arguments must be an object")
        tool = self.tools.get(str(name))
        if tool is None:
            raise _ParamsError(f"no tool {name!r}")
        if tool.destructive and not self.config.allow_destructive:
            return _failure(f"{tool.name} is switched off on this frame "
                            "(mcp.allow_destructive). Its owner can do it from the "
                            "frame's web page instead.")
        unknown = set(args) - set(tool.properties)
        if unknown:
            raise _ParamsError(f"{tool.name} takes no {', '.join(sorted(unknown))}")
        missing = [r for r in tool.required if r not in args]
        if missing:
            raise _ParamsError(f"{tool.name} needs {', '.join(missing)}")
        try:
            out = await tool.run(args)
        except ToolError as exc:
            return _failure(str(exc))
        except Exception as exc:                            # a bug, not a refusal
            _log.exception("MCP tool %s failed", tool.name)
            return _failure(f"{tool.name} failed: {exc}")
        _log.info("MCP %s %s", tool.name, _brief(args))
        if isinstance(out, dict) and "content" in out:
            return out
        return {"content": [_text(out)], "isError": False}

    # ------------------------------------------------------------------
    # Helpers the tools share
    # ------------------------------------------------------------------
    def _submit(self, action: Action, payload: dict | None = None) -> None:
        command = Command(action, dict(payload or {}), source="mcp")
        try:
            self.server._vet(command)
        except Exception as exc:          # HTTPException from the shared vetting
            raise ToolError(getattr(exc, "detail", None) or str(exc)) from None
        if not self.app.bus.submit(command):
            raise ToolError("the frame is busy and dropped the command; try again")

    def _state(self) -> dict[str, Any]:
        return self.app.state().as_dict()

    async def _settle(self) -> dict[str, Any]:
        """The state after a command has had a moment to land."""
        await asyncio.sleep(SETTLE_SECONDS)
        return _status(self._state())

    # ------------------------------------------------------------------
    # The tools
    # ------------------------------------------------------------------
    def _tools(self) -> list[Tool]:
        from .http import _in_thread

        server, app = self.server, self.app

        # -- looking -------------------------------------------------------
        async def frame_status(args):
            return _status(self._state())

        async def current_picture(args):
            from ..media.preview import render_preview
            from .http import _too_many_pixels

            current = self._state().get("current") or {}
            path = current.get("path")
            if not path or not os.path.exists(path):
                raise ToolError("no picture is on the frame")
            facts = _picture(current)
            is_video = bool(current.get("is_video"))
            edge = _int(args, "size", 1024, 256, 2048)
            content = [_text(facts)]
            if not await _in_thread(_too_many_pixels, path, is_video):
                data = await _in_thread(render_preview, path, is_video, (edge, edge), 82)
                if data:
                    content.append(_image(data))
            return {"content": content, "isError": False}

        async def screenshot(args):
            try:
                data, _age = await server._screenshot()
            except TimeoutError:
                raise ToolError("the frame did not draw in time; try again in a moment") \
                    from None
            jpeg = await _in_thread(_jpeg, data)
            return {"content": [_image(jpeg)], "isError": False}

        async def search_library(args):
            limit = _int(args, "limit", 20, 1, 100)
            offset = _int(args, "offset", 0, 0, 1_000_000)
            records = await _in_thread(server._photos, str(args.get("query") or ""),
                                       limit, offset, bool(args.get("only_selected")),
                                       str(args.get("folder") or ""))
            summaries = await _in_thread(server._summaries, records)
            return [_photo(s) for s in summaries]

        async def library_overview(args):
            payload = await _in_thread(server._filters_payload)
            payload["library"] = await _in_thread(app.library.stats)
            payload["locations"] = payload.get("locations", [])[:50]
            return payload

        async def preview_filters(args):
            trial = app.playlist.filters.merged(_filter_patch(args))
            matching = await _in_thread(app.playlist.count_for, trial)
            return {"matching": matching, "filters": _filters(trial.as_dict())}

        async def removed_pictures(args):
            limit = _int(args, "limit", 30, 1, 500)
            rows = server._removed_rows(bool(args.get("include_restored")), False, limit)
            return [_removed(r) for r in rows]

        async def health(args):
            state = self._state()
            return {key: state.get(key) for key in
                    ("version", "uptime", "fps", "health", "network", "update",
                     "scanning", "restart_required", "unsaved_changes")}

        async def get_settings(args):
            from ..uischema import needs_restart, redact

            data = redact(app.config.as_dict())
            section = str(args.get("section") or "")
            if section:
                if section not in data:
                    raise ToolError(f"no section {section!r}; there are "
                                    + ", ".join(sorted(data)))
                data = {section: data[section]}
            for name, values in data.items():
                if isinstance(values, dict):
                    data[name] = {k: {"value": v,
                                      "takes_effect": "on restart"
                                      if needs_restart(f"{name}.{k}") else "at once"}
                                  for k, v in values.items()}
            return data

        # -- driving -------------------------------------------------------
        async def playback(args):
            action = {"next": Action.NEXT, "previous": Action.PREVIOUS,
                      "pause": Action.PAUSE, "resume": Action.RESUME}.get(
                          str(args.get("action")))
            if action is None:
                raise ToolError("action is one of next, previous, pause, resume")
            self._submit(action)
            return await self._settle()

        async def show_picture(args):
            try:
                file_id = int(args.get("id"))
            except (TypeError, ValueError):
                raise ToolError("id is a library id from search_library") from None
            record = await _in_thread(app.library.get, file_id)
            if record is None:
                raise ToolError(f"there is no picture {file_id} in the library")
            self._submit(Action.JUMP, {"id": file_id})
            return await self._settle()

        async def display(args):
            power = args.get("power")
            if power not in (None, "on", "off"):
                raise ToolError("power is on or off")
            if power is None and "brightness" not in args:
                raise ToolError("say power, brightness or both")
            if power:
                self._submit(Action.DISPLAY_ON if power == "on" else Action.DISPLAY_OFF)
            if "brightness" in args:
                level = _int(args, "brightness", 100, 0, 100)
                self._submit(Action.BRIGHTNESS, {"value": level / 100})
            return await self._settle()

        async def captions(args):
            mode = args.get("mode")
            if mode == "show":
                payload = {}
                if "seconds" in args:
                    payload["seconds"] = _int(args, "seconds", 10, 1, 3600)
                self._submit(Action.INFO_SHOW, payload)
            elif mode == "hide":
                self._submit(Action.INFO_HIDE)
            else:
                raise ToolError("mode is show or hide")
            return await self._settle()

        async def set_filters(args):
            patch = _filter_patch(args)
            if not patch:
                raise ToolError("nothing to change; pass reset to clear every filter")
            trial = app.playlist.filters.merged(patch)
            matching = await _in_thread(app.playlist.count_for, trial)
            self._submit(Action.SET_FILTERS, patch)
            out = await self._settle()
            out["matching"] = matching
            if not matching:
                out["note"] = ("nothing matches this filter, so the frame shows "
                               "'Nothing matches the filter' until it is changed")
            return out

        async def change_setting(args):
            from ..uischema import SECRETS, needs_restart

            key = str(args.get("key") or "")
            section, _, name = key.partition(".")
            values = app.config.as_dict().get(section)
            if not name or not isinstance(values, dict) or name not in values:
                raise ToolError(f"no setting {key!r}; get_settings lists them")
            if section in LOCKED_SECTIONS or key in SECRETS:
                raise ToolError(f"{key} can only be changed on the frame's own web page")
            value = args.get("value")
            self._submit(Action.SET_CONFIG, {"key": key, "value": value})
            await asyncio.sleep(SETTLE_SECONDS)       # let the setting land first
            now = app.config.as_dict()[section][name]
            saved = False
            if args.get("save"):
                # On the loop, as the REST route does: saving also writes the
                # playlist order into the index, whose connection is this
                # thread's.
                app.save_config()
                saved = True
            return {"key": key, "value": now, "saved": saved,
                    "takes_effect": "on restart" if needs_restart(key) else "at once",
                    "note": "" if saved else
                    "not saved: the frame forgets it on restart unless saved"}

        async def rescan(args):
            self._submit(Action.RESCAN)
            return {"ok": True, "note": "the library is being scanned in the background"}

        async def show_again(args):
            stored_as = os.path.basename(str(args.get("stored_as") or ""))
            if not stored_as or stored_as != args.get("stored_as"):
                raise ToolError("stored_as is a name from removed_pictures")
            result = await app._release_removed(stored_as, source="mcp")
            if not result.get("ok"):
                raise ToolError(result.get("error") or "cannot release it")
            return result

        async def restore_picture(args):
            stored_as = os.path.basename(str(args.get("stored_as") or ""))
            if not stored_as or stored_as != args.get("stored_as"):
                raise ToolError("stored_as is a name from removed_pictures")
            result = await app._restore_removed(stored_as)
            if not result.get("ok"):
                raise ToolError(result.get("error") or "cannot restore it")
            return result

        # -- hard to take back ---------------------------------------------
        async def remove_current_picture(args):
            current = self._state().get("current") or {}
            if not current.get("path"):
                raise ToolError("no picture is on the frame")
            self._submit(Action.DELETE)
            await asyncio.sleep(SETTLE_SECONDS)
            return {"removed": _picture(current),
                    "note": "moved to the deleted folder; restore_picture or the "
                            "frame's Removed tab can put it back"}

        def _save_first() -> bool:
            if app.state().unsaved_changes:
                app.save_config()
                return True
            return False

        async def restart(args):
            saved = _save_first()
            self._submit(Action.RESTART)
            return {"ok": True, "saved_settings_first": saved,
                    "note": "the frame is restarting; it answers again in about "
                            "half a minute"}

        async def shutdown(args):
            if not app.state().can_shutdown:
                raise ToolError("this frame has no systemd to ask for a power-off")
            saved = _save_first()
            self._submit(Action.SHUTDOWN)
            return {"ok": True, "saved_settings_first": saved,
                    "note": "the Pi is powering off; nothing brings it back until "
                            "its power is switched off and on again"}

        async def install_update(args):
            from ..updates import UpdateError

            update = self._state().get("update") or {}
            saved = _save_first()
            try:
                await _in_thread(app.updates.install)
            except UpdateError as exc:
                raise ToolError(str(exc)) from None
            return {"ok": True, "saved_settings_first": saved, "update": update,
                    "note": "the update runs on the frame and restarts it"}

        # -- tagging -------------------------------------------------------
        def languages() -> list[str]:
            return app.tag_languages()

        def vocabulary_lines(vocabulary: list[dict], langs: list[str]) -> list[str]:
            """``beach / Strand / plage (120)``: short enough to send the
            whole vocabulary with every sheet."""
            out = []
            for entry in vocabulary:
                names = entry.get("names") or {}
                ordered = [names[lang] for lang in langs if names.get(lang)]
                ordered += [n for lang, n in names.items()
                            if lang not in langs and n not in ordered]
                out.append(" / ".join(ordered) + f" ({entry.get('pictures', 0)})")
            return out

        def refresh_selection() -> None:
            # A tag filter in force may now select pictures it did not
            # before; the slideshow should draw from them without waiting for
            # the next filter change.
            filters = app.playlist.filters
            if app.config.mcp.use_ai_tags and (filters.tags or filters.tags_none):
                app.playlist.refresh()

        async def tagging_status(args):
            langs = languages()
            status = await _in_thread(app.ai_tags.status, langs, 300)
            status["vocabulary"] = vocabulary_lines(status["vocabulary"], langs)
            status["used_by_filter_and_search"] = bool(app.config.mcp.use_ai_tags)
            status["next"] = ("call next_untagged_batch" if status["untagged"]
                              else "every picture has been looked at")
            return status

        async def next_untagged_batch(args):
            from ..media.contact_sheet import contact_sheet, draw_cell
            from .http import _too_many_pixels

            size = _int(args, "size", 20, 1, 20)
            folder = str(args.get("folder") or "")
            drawn: dict[int, bytes] = {}

            def can_draw(record) -> bool:
                if _too_many_pixels(record.path, bool(record.is_video)):
                    return False
                data = draw_cell(record.path, bool(record.is_video))
                if data:
                    drawn[record.id] = data
                return data is not None

            batch, recognised = await _in_thread(app.ai_tags.next_batch, size,
                                                 folder, can_draw)
            left = await _in_thread(app.ai_tags.untagged_count, folder)
            if not batch.cells:
                return {"batch_id": None, "untagged": left,
                        "recognised_copies": recognised,
                        "note": "every picture" + (f" in {folder}" if folder else "")
                                + " has been looked at"}
            cells = sorted(batch.cells.values(), key=lambda c: c.number)
            sheet = await _in_thread(contact_sheet,
                                     [(c.number, drawn[c.record.id]) for c in cells])
            langs = languages()
            vocabulary = await _in_thread(app.ai_tags.vocabulary, langs, 300)
            example = "{" + ", ".join(
                f'"{lang}": "{_BEACH.get(lang, "...")}"' for lang in langs) + "}"
            info = {
                "batch_id": batch.id,
                "cells": [_cell(c) for c in cells],
                "languages": langs,
                "untagged_after_this": max(0, left - len(cells)),
                "recognised_copies": recognised,
                "vocabulary": vocabulary_lines(vocabulary, langs),
                "how_to_tag": TAGGING_RULES.format(languages=", ".join(langs),
                                                   example=example),
            }
            return {"content": [_text(info), _image(sheet)], "isError": False}

        async def look_closer(args):
            from ..media.preview import render_preview
            from .http import _too_many_pixels

            record = None
            if args.get("batch_id") is not None or args.get("cell") is not None:
                batch = app.ai_tags.batch(str(args.get("batch_id") or ""))
                if batch is None:
                    raise ToolError("that batch_id is unknown or more than a day "
                                    "old; next_untagged_batch gives a fresh sheet")
                cell = batch.cells.get(_int(args, "cell", 0, 0, 100))
                if cell is None:
                    raise ToolError(f"batch {batch.id} has cells "
                                    f"1 to {len(batch.cells)}")
                record = cell.record
            elif args.get("id") is not None:
                record = await _in_thread(app.library.get, _int(args, "id", 0, 0, 2**62))
            if record is None:
                raise ToolError("say batch_id and cell, or a library id")
            if await _in_thread(_too_many_pixels, record.path, bool(record.is_video)):
                raise ToolError("this picture is too large to open here")
            data = await _in_thread(render_preview, record.path, bool(record.is_video),
                                    (1024, 1024), 85)
            if not data:
                raise ToolError("no picture could be made of this file")
            return {"content": [_text(_cell_facts(record)), _image(data)],
                    "isError": False}

        def parse_tags(raw, where: str) -> list[dict[str, str]]:
            from ..library.ai_tags import TagProblem, clean_tags

            try:
                return clean_tags(raw)
            except TagProblem as exc:
                raise ToolError(f"{where}: {exc}. Nothing was saved.") from None

        def missing_languages(tags: list[dict[str, str]]) -> list[str]:
            langs = languages()
            return sorted({f"{next(iter(t.values()))} has no {lang}"
                           for t in tags for lang in langs if lang not in t})

        async def save_tags(args):
            batch = app.ai_tags.batch(str(args.get("batch_id") or ""))
            if batch is None:
                raise ToolError("that batch_id is unknown or more than a day old; "
                                "call next_untagged_batch for a fresh sheet")
            entries = args.get("cells")
            if not isinstance(entries, list) or not entries:
                raise ToolError("cells is a list of {cell, tags}, one per picture")
            parsed: dict[int, list[dict[str, str]]] = {}
            for entry in entries:
                if not isinstance(entry, dict):
                    raise ToolError("each entry in cells is {cell, tags}. Nothing "
                                    "was saved.")
                try:
                    number = int(entry.get("cell"))
                except (TypeError, ValueError):
                    raise ToolError("each entry needs its cell number. Nothing "
                                    "was saved.") from None
                if number not in batch.cells:
                    raise ToolError(f"batch {batch.id} has cells 1 to "
                                    f"{len(batch.cells)}, not {number}. Nothing "
                                    "was saved.")
                parsed[number] = parse_tags(entry.get("tags"), f"cell {number}")
            result = await _in_thread(app.ai_tags.save, batch, parsed)
            refresh_selection()
            left = await _in_thread(app.ai_tags.untagged_count)
            gaps = missing_languages([t for tags in parsed.values() for t in tags])
            out = {"batch_id": batch.id, **result, "untagged": left,
                   "next": "call next_untagged_batch" if left
                           else "every picture has been looked at"}
            if result["not_saved"]:
                out["note"] = ("the cells not saved stay untagged and come again in "
                               "a later batch")
            if gaps:
                out["missing_languages"] = gaps[:20]
            return out

        async def add_ai_tags(args):
            ids = args.get("ids")
            if not isinstance(ids, list) or not ids:
                raise ToolError("ids is a list of library ids, from search_library "
                                "or frame_status")
            tags = parse_tags(args.get("tags"), "tags")
            if not tags:
                raise ToolError("tags is a list of at least one tag")
            records = []
            for raw in ids[:500]:
                try:
                    record = await _in_thread(app.library.get, int(raw))
                except (TypeError, ValueError):
                    record = None
                if record is None:
                    raise ToolError(f"there is no picture {raw} in the library. "
                                    "Nothing was saved.")
                records.append(record)
            result = await _in_thread(app.ai_tags.add, records, tags)
            refresh_selection()
            gaps = missing_languages(tags)
            if gaps:
                result["missing_languages"] = gaps[:20]
            return result

        async def remove_ai_tag(args):
            name = str(args.get("tag") or "").strip()
            if not name:
                raise ToolError("tag is the name of an AI tag, in any of its languages")
            ids = args.get("ids")
            if ids is not None and (not isinstance(ids, list) or not ids):
                raise ToolError("ids is a list of library ids; leave it out to take "
                                "the tag off every picture")
            try:
                file_ids = [int(i) for i in ids] if ids else None
            except (TypeError, ValueError):
                raise ToolError("ids are whole numbers from search_library") from None
            result = await _in_thread(app.ai_tags.remove, name, file_ids)
            if not result["found"]:
                raise ToolError(f"there is no AI tag called {name!r}; "
                                "tagging_status lists them")
            refresh_selection()
            return result

        async def retag(args):
            ids = args.get("ids")
            folder = str(args.get("folder") or "")
            if not ids and not folder:
                raise ToolError("say which pictures: ids, or a folder")
            try:
                file_ids = [int(i) for i in ids] if ids else []
            except (TypeError, ValueError):
                raise ToolError("ids are whole numbers from search_library") from None
            if folder:
                clause, folder_params = await _in_thread(
                    app.library.folder_clause, folder, "folder")
                rows = await _in_thread(
                    app.library.query,
                    f"SELECT * FROM files WHERE hidden=0 AND {clause or '1'}",
                    tuple(folder_params))
                file_ids += [r.id for r in rows]
            count = await _in_thread(app.ai_tags.retag, file_ids)
            refresh_selection()
            return {"offered_again": count,
                    "note": "their AI tags are gone; next_untagged_batch offers them "
                            "again"}

        tag_object = {
            "type": "object",
            "description": "One tag, named in each tag language: "
                           '{"en": "beach", "de": "Strand"}.',
            "additionalProperties": {"type": "string"},
        }
        tag_list = {"type": "array", "items": tag_object, "maxItems": 12}

        filter_props = {
            "tags": {"type": "string",
                     "description": "Comma-separated tags, e.g. 'holiday, france'. "
                                    "Empty string clears the tag filter."},
            "match_all_tags": {"type": "boolean",
                               "description": "true: a picture needs every tag; "
                                              "false: any one of them."},
            "folder": {"type": "string",
                       "description": "Only this folder (a name from library_overview). "
                                      "Empty string clears it."},
            "place": {"type": "string",
                      "description": "Place name contains this text, e.g. 'Lisbon'. "
                                     "Empty string clears it."},
            "date_window": {"type": "string",
                            "enum": ["all", "today", "7d", "30d", "90d", "1y", "3y",
                                     "on_this_day"],
                            "description": "Rolling date window, re-evaluated every day."},
            "reset": {"type": "boolean",
                      "description": "Clear every filter first."},
        }
        stored_as = {"stored_as": {"type": "string",
                                   "description": "The stored_as name from removed_pictures."}}

        return [
            Tool("frame_status", "Frame status",
                 "What is on screen now (date, place, tags), whether the slideshow is "
                 "paused, the screen on/off and its brightness, captions, the filter "
                 "in force, how many pictures it selects and when the next change is.",
                 frame_status, read_only=True),
            Tool("current_picture", "Current picture",
                 "The photograph on the frame right now: its details and the picture "
                 "itself (not the screen, so it works while the screen is off).",
                 current_picture,
                 {"size": {"type": "integer", "minimum": 256, "maximum": 2048,
                           "description": "Longest side in pixels (default 1024)."}},
                 read_only=True),
            Tool("screenshot", "Screenshot",
                 "What the panel shows right now, mat, caption and clock included.",
                 screenshot, read_only=True),
            Tool("search_library", "Search the library",
                 "Find pictures by words in their name, title, caption, place or tags; "
                 "newest first. Returns library ids for show_picture.",
                 search_library,
                 {"query": {"type": "string", "description": "Search words; empty lists "
                                                            "the newest pictures."},
                  "folder": {"type": "string", "description": "Only this folder."},
                  "only_selected": {"type": "boolean",
                                    "description": "Only pictures the current filter "
                                                   "lets the slideshow show."},
                  "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                  "offset": {"type": "integer", "minimum": 0}},
                 read_only=True),
            Tool("library_overview", "Library overview",
                 "Counts, folders, tags and places in the library, with how many "
                 "pictures each has, and the filter in force.",
                 library_overview, read_only=True),
            Tool("preview_filters", "Preview a filter",
                 "How many pictures a filter would select, without applying it.",
                 preview_filters, dict(filter_props), read_only=True),
            Tool("removed_pictures", "Removed pictures",
                 "Pictures taken off the frame, newest first; any that have turned "
                 "up on disk again are listed first.",
                 removed_pictures,
                 {"limit": {"type": "integer", "minimum": 1, "maximum": 500},
                  "include_restored": {"type": "boolean"}},
                 read_only=True),
            Tool("health", "Health",
                 "The Pi itself: CPU temperature, load, memory, free space, power "
                 "supply warnings, the network link and its speed, uptime, version "
                 "and whether an update is available.",
                 health, read_only=True),
            Tool("get_settings", "Settings",
                 "The frame's settings (passwords masked), each with whether a change "
                 "takes effect at once or on restart.",
                 get_settings,
                 {"section": {"type": "string",
                              "description": "One section, e.g. slideshow, viewer, power."}},
                 read_only=True),
            Tool("playback", "Next, previous, pause, resume",
                 "Move the slideshow on or back, or pause and resume it. A paused "
                 "slideshow resumes its countdown where it stopped.",
                 playback,
                 {"action": {"type": "string",
                             "enum": ["next", "previous", "pause", "resume"]}},
                 ["action"]),
            Tool("show_picture", "Show a picture",
                 "Put one picture from the library on the frame now.",
                 show_picture,
                 {"id": {"type": "integer", "description": "Library id from search_library."}},
                 ["id"]),
            Tool("display", "Screen on, off and brightness",
                 "Switch the screen on or off (the slideshow pauses while it is off) "
                 "and/or set its brightness.",
                 display,
                 {"power": {"type": "string", "enum": ["on", "off"]},
                  "brightness": {"type": "integer", "minimum": 0, "maximum": 100,
                                 "description": "Percent."}}),
            Tool("captions", "Captions",
                 "Show the caption over the current picture, for a number of seconds "
                 "if given, or hide it.",
                 captions,
                 {"mode": {"type": "string", "enum": ["show", "hide"]},
                  "seconds": {"type": "integer", "minimum": 1, "maximum": 3600}},
                 ["mode"]),
            Tool("set_filters", "Filter the slideshow",
                 "Narrow which pictures the slideshow draws from. Only the fields "
                 "given change; the rest stay as they are.",
                 set_filters, dict(filter_props)),
            Tool("change_setting", "Change a setting",
                 "Change one setting by its dotted key, e.g. slideshow.interval = 90. "
                 "Web interface settings, MCP settings and passwords are left to the "
                 "frame's own page. Not saved to the config file unless save is true.",
                 change_setting,
                 {"key": {"type": "string"},
                  "value": {"description": "The new value, in the setting's own type."},
                  "save": {"type": "boolean",
                           "description": "Write it to the config file so it survives "
                                          "a restart."}},
                 ["key", "value"]),
            Tool("rescan", "Rescan the library",
                 "Look through the picture folders again now, for pictures added or "
                 "removed outside the frame.",
                 rescan),
            Tool("show_again", "Show a removed picture again",
                 "Let a removed picture back into the slideshow when its file is on "
                 "disk again (the frame otherwise keeps it out by its content).",
                 show_again, dict(stored_as), ["stored_as"]),
            Tool("restore_picture", "Restore a removed picture",
                 "Move a removed picture back to the folder it came from.",
                 restore_picture, dict(stored_as), ["stored_as"]),
            Tool("tagging_status", "Tagging status",
                 "How many pictures have AI tags and how many are still waiting, "
                 "the languages tags are named in, and the tags in use (reuse "
                 "them).",
                 tagging_status, read_only=True),
            Tool("next_untagged_batch", "Next pictures to tag",
                 "A contact sheet of up to 20 pictures nobody has tagged yet, "
                 "newest first, each with its number, plus the rules for tagging "
                 "them and the tags already in use. Answer with save_tags.",
                 next_untagged_batch,
                 {"size": {"type": "integer", "minimum": 1, "maximum": 20,
                           "description": "Pictures on the sheet (default 20)."},
                  "folder": {"type": "string",
                             "description": "Only pictures in this folder."}},
                 read_only=True),
            Tool("look_closer", "Look closer",
                 "One picture larger: a cell of a contact sheet, or a library id.",
                 look_closer,
                 {"batch_id": {"type": "string"},
                  "cell": {"type": "integer", "minimum": 1, "maximum": 20},
                  "id": {"type": "integer", "description": "Library id instead."}},
                 read_only=True),
            Tool("save_tags", "Save tags",
                 "Save the tags for a contact sheet's cells. Every cell saved counts "
                 "as tagged, an empty list included; cells left out come again "
                 "later. Tags live only in the frame's index, never in the files.",
                 save_tags,
                 {"batch_id": {"type": "string"},
                  "cells": {"type": "array", "maxItems": 20,
                            "items": {"type": "object",
                                      "properties": {
                                          "cell": {"type": "integer"},
                                          "tags": tag_list},
                                      "required": ["cell", "tags"]}}},
                 ["batch_id", "cells"]),
            Tool("add_ai_tags", "Add tags to pictures",
                 "Add tags to particular pictures, on top of the ones they have: "
                 "for instance the name of a person the user says is in them.",
                 add_ai_tags,
                 {"ids": {"type": "array", "items": {"type": "integer"},
                          "description": "Library ids."},
                  "tags": tag_list},
                 ["ids", "tags"]),
            Tool("remove_ai_tag", "Remove an AI tag",
                 "Take one AI tag off some pictures, or, without ids, off every "
                 "picture. The tags in the photo files are never touched.",
                 remove_ai_tag,
                 {"tag": {"type": "string", "description": "Its name, in any language."},
                  "ids": {"type": "array", "items": {"type": "integer"}}},
                 ["tag"]),
            Tool("retag", "Tag pictures again",
                 "Forget the AI tags of some pictures and offer them again in "
                 "next_untagged_batch.",
                 retag,
                 {"ids": {"type": "array", "items": {"type": "integer"}},
                  "folder": {"type": "string"}}),
            Tool("remove_current_picture", "Remove the picture on screen",
                 "Take the picture on screen out of the library: it is moved to the "
                 "deleted folder and can be restored.",
                 remove_current_picture, destructive=True),
            Tool("restart", "Restart the frame",
                 "Stop the frame cleanly and start it again, saving unsaved settings "
                 "first.",
                 restart, destructive=True),
            Tool("shutdown", "Shut the Pi down",
                 "Power the Raspberry Pi off. Nothing brings it back until its power "
                 "is switched off and on again.",
                 shutdown, destructive=True),
            Tool("install_update", "Install an update",
                 "Install the newest picframe3 from GitHub and restart the frame.",
                 install_update, destructive=True),
        ]


class _ParamsError(Exception):
    pass


def _error(ident: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}


def _failure(message: str) -> dict[str, Any]:
    return {"content": [_text(message)], "isError": True}


def _brief(args: dict) -> str:
    text = json.dumps(args, ensure_ascii=False, default=str)
    return text if len(text) <= 120 else text[:117] + "..."


def _package_version() -> str:
    from .. import __version__

    return __version__


# -- what an assistant is shown ------------------------------------------------
# The state document is written for the web page and Home Assistant and carries
# a great deal an assistant has no use for.  These keep the answers short.

def _picture(current: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "path", "basename", "folder", "is_video", "is_portrait",
            "taken_iso", "title", "caption", "location", "tags", "rating",
            "camera", "exposure", "width", "height", "paired_with", "shown_as")
    out = {k: current[k] for k in keys if current.get(k) not in (None, "", [])}
    if current.get("ai_tags"):
        out["ai_tags"] = [t.get("name") for t in current["ai_tags"]]
    return out


def _cell_facts(record) -> dict[str, Any]:
    """What helps to tag a picture that the picture itself does not show."""
    from datetime import datetime

    out: dict[str, Any] = {"id": record.id, "folder": record.folder}
    if record.taken_at:
        out["taken"] = datetime.fromtimestamp(record.taken_at).date().isoformat()
    if record.location:
        out["place"] = record.location
    if record.tags:
        out["own_tags"] = list(record.tags)
    if record.title:
        out["title"] = record.title
    if record.is_video:
        out["video"] = True
    return out


def _cell(cell) -> dict[str, Any]:
    return {"cell": cell.number, **_cell_facts(cell.record)}


def _photo(summary: dict[str, Any]) -> dict[str, Any]:
    from datetime import datetime

    out = {k: v for k, v in summary.items()
           if k not in ("mtime", "taken_at", "ai_tags") and v not in (None, "", [])}
    if summary.get("ai_tags"):
        out["ai_tags"] = [t.get("name") for t in summary["ai_tags"]]
    if summary.get("taken_at"):
        out["taken"] = datetime.fromtimestamp(summary["taken_at"]).date().isoformat()
    return out


def _filters(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "active": data.get("active"),
        "tags": data.get("tags") or [],
        "match_all_tags": data.get("tags_match_all"),
        "folder": data.get("subfolder") or "",
        "place": data.get("location_contains") or "",
        "date_window": data.get("date_window") or "all",
        "date_from": data.get("date_from_text") or "",
        "date_to": data.get("date_to_text") or "",
        "search": data.get("search") or "",
    }


def _filter_patch(args: dict[str, Any]) -> dict[str, Any]:
    """The tool's names, in the words :meth:`Filters.merged` understands."""
    patch: dict[str, Any] = {}
    if args.get("reset"):
        patch["reset"] = True
    if "tags" in args:
        patch["tags"] = str(args["tags"] or "")
    if "match_all_tags" in args:
        patch["tags_match_all"] = bool(args["match_all_tags"])
    if "folder" in args:
        patch["subfolder"] = str(args["folder"] or "")
    if "place" in args:
        patch["location_contains"] = str(args["place"] or "")
    if "date_window" in args:
        window = str(args["date_window"] or "all")
        patch["date_window"] = "" if window == "all" else window
    return patch


def _status(state: dict[str, Any]) -> dict[str, Any]:
    current = state.get("current") or {}
    display = state.get("display") or {}
    return {
        "on_screen": _picture(current) if current else None,
        "paused": state.get("paused"),
        "screen_on": state.get("display_on"),
        "brightness_percent": round(100 * float(state.get("brightness") or 0)),
        "captions_on": state.get("show_info"),
        "clock_on": state.get("show_clock"),
        "interval_seconds": state.get("interval"),
        "next_change_in_seconds": round(float(state.get("next_change_in") or 0), 1),
        "order": state.get("order"),
        "transition": state.get("transition"),
        "filters": _filters(state.get("filters") or {}),
        "pictures_selected": state.get("playlist_size"),
        "pictures_in_library": (state.get("library") or {}).get("files"),
        "scanning": state.get("scanning"),
        "removed": state.get("removed") or {},
        "screen": {k: display[k] for k in ("name", "width", "height", "rotate", "refresh_hz")
                   if display.get(k)},
        "unsaved_settings": state.get("unsaved_changes"),
        "restart_required_for": state.get("restart_required") or [],
        "version": state.get("version"),
    }


def _removed(row: dict[str, Any]) -> dict[str, Any]:
    drop = {"removed_at", "taken_at", "restored_at", "purged_at", "seen_at"}
    return {k: v for k, v in row.items()
            if k not in drop and v not in (None, "", [], 0, False)}
