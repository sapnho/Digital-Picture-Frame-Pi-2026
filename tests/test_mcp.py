"""The MCP endpoint: an AI assistant as one more control surface.

What matters here is that it is *only* that -- the same commands on the same
bus, behind the same door, with the same refusals -- and that its two switches
mean what they say.
"""

from __future__ import annotations

import base64
import io

import pytest

pytest.importorskip("fastapi")

from picframe3.control import mcp as mcp_module  # noqa: E402
from picframe3.events import Action  # noqa: E402
from picframe3.library.playlist import Playlist  # noqa: E402
from picframe3.library.scanner import Scanner  # noqa: E402


@pytest.fixture(autouse=True)
def _no_settling(monkeypatch):
    monkeypatch.setattr(mcp_module, "SETTLE_SECONDS", 0)


@pytest.fixture
def frame(tmp_path, photo_dir):
    """A PicFrame with a library and no screen, MCP switched on."""
    from picframe3.app import PicFrame
    from picframe3.config import Config
    from picframe3.library.db import Library
    from picframe3.library.removed import RemovalLog

    config = Config()
    config.library.picture_folders = [str(photo_dir)]
    config.library.database = str(tmp_path / "library.db3")
    config.library.deleted_folder = str(tmp_path / "deleted")
    config.mcp.enabled = True
    app = PicFrame(config)
    app.library = Library(config.library.database)
    app.removals = RemovalLog(config.library.deleted_folder)
    app.scanner = Scanner(app.library, [str(photo_dir)])
    app.scanner.scan()
    app.playlist = Playlist(app.library)
    yield app
    app.library.close()


@pytest.fixture
def client(frame):
    from fastapi.testclient import TestClient

    from picframe3.control.http import HttpServer

    return TestClient(HttpServer(frame, frame.config.http).api,
                      raise_server_exceptions=False)


def rpc(client, method, params=None, ident=1, **kwargs):
    body = {"jsonrpc": "2.0", "id": ident, "method": method}
    if params is not None:
        body["params"] = params
    return client.post("/mcp", json=body, **kwargs)


def call(client, name, **arguments):
    response = rpc(client, "tools/call", {"name": name, "arguments": arguments})
    assert response.status_code == 200, response.text
    return response.json()["result"]


def commands(frame):
    return [(c.action, c.payload, c.source) for c in frame.bus.drain()]


# -- the protocol ------------------------------------------------------------

def test_it_introduces_itself(client):
    result = rpc(client, "initialize", {"protocolVersion": "2025-06-18",
                                        "capabilities": {},
                                        "clientInfo": {"name": "test"}}).json()["result"]
    assert result["protocolVersion"] == "2025-06-18"
    assert result["serverInfo"]["name"] == "picframe3"
    assert result["capabilities"] == {"tools": {"listChanged": False}}
    assert "frame_status" in result["instructions"]


def test_an_unknown_protocol_version_gets_the_newest(client):
    result = rpc(client, "initialize", {"protocolVersion": "1999-01-01"}).json()["result"]
    assert result["protocolVersion"] == mcp_module.PROTOCOL_VERSIONS[0]


def test_a_notification_is_accepted_without_an_answer(client):
    response = client.post("/mcp", json={"jsonrpc": "2.0",
                                         "method": "notifications/initialized"})
    assert response.status_code == 202
    assert response.content == b""


def test_ping(client):
    assert rpc(client, "ping").json() == {"jsonrpc": "2.0", "id": 1, "result": {}}


def test_protocol_errors_are_json_rpc_errors(client):
    assert rpc(client, "resources/list").json()["error"]["code"] == -32601
    bad = client.post("/mcp", content=b"{not json", headers={"content-type":
                                                            "application/json"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == -32700
    assert client.post("/mcp", json={"id": 1}).json()["error"]["code"] == -32600
    unknown = rpc(client, "tools/call", {"name": "make_coffee"}).json()
    assert unknown["error"]["code"] == -32602


def test_a_batch_from_an_older_client_is_answered(client):
    answers = client.post("/mcp", json=[
        {"jsonrpc": "2.0", "id": 1, "method": "ping"},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
    ]).json()
    assert [a["id"] for a in answers] == [1, 2]


def test_there_is_no_event_stream(client):
    assert client.get("/mcp").status_code == 405
    assert client.delete("/mcp").status_code == 405


def test_an_argument_the_tool_does_not_take_is_refused(client):
    answer = rpc(client, "tools/call", {"name": "playback",
                                        "arguments": {"action": "next", "rm": "-rf"}})
    assert answer.json()["error"]["code"] == -32602


def test_a_missing_argument_is_refused(client):
    answer = rpc(client, "tools/call", {"name": "show_picture", "arguments": {}})
    assert "needs id" in answer.json()["error"]["message"]


# -- the switches ------------------------------------------------------------

def test_off_by_default():
    from picframe3.config import Config

    config = Config()
    assert config.mcp.enabled is False
    assert config.mcp.allow_destructive is False


def test_switched_off_it_is_not_there(client, frame):
    frame.config.mcp.enabled = False
    assert rpc(client, "ping").status_code == 404
    assert client.get("/mcp").status_code == 404
    frame.config.mcp.enabled = True                  # and back, without a restart
    assert rpc(client, "ping").status_code == 200


def tool_names(client):
    return {t["name"] for t in rpc(client, "tools/list").json()["result"]["tools"]}


def test_destructive_tools_are_not_listed_until_allowed(client, frame):
    hard = {"remove_current_picture", "restart", "shutdown", "install_update"}
    assert not hard & tool_names(client)
    frame.config.mcp.allow_destructive = True
    assert hard <= tool_names(client)


def test_a_destructive_tool_called_anyway_is_refused(client, frame):
    result = call(client, "restart")
    assert result["isError"]
    assert "mcp.allow_destructive" in result["content"][0]["text"]
    assert commands(frame) == []


def test_emptying_the_trash_is_never_offered(client, frame):
    frame.config.mcp.allow_destructive = True
    names = tool_names(client)
    assert not {n for n in names if "purge" in n or "empty" in n or "trash" in n}


def test_every_tool_says_what_it_is(client, frame):
    frame.config.mcp.allow_destructive = True
    tools = rpc(client, "tools/list").json()["result"]["tools"]
    for tool in tools:
        assert tool["description"], tool["name"]
        assert tool["inputSchema"]["type"] == "object"
        hints = tool["annotations"]
        assert hints["openWorldHint"] is False
        assert not (hints["readOnlyHint"] and hints["destructiveHint"]), tool["name"]
    destructive = {t["name"] for t in tools if t["annotations"]["destructiveHint"]}
    assert destructive == {"remove_current_picture", "restart", "shutdown",
                           "install_update"}


# -- the same door as the web page -------------------------------------------

def test_a_foreign_web_page_cannot_reach_it(client):
    """The Origin guard covers /mcp: a page on the internet cannot drive the
    frame through the owner's browser by posting JSON-RPC at it."""
    response = rpc(client, "ping", headers={"Origin": "https://evil.example"})
    assert response.status_code == 403


def test_a_foreign_host_name_is_refused(client):
    response = rpc(client, "ping", headers={"Host": "frame.evil.example"})
    assert response.status_code in (400, 403, 421)


def test_the_login_covers_it(frame):
    from fastapi.testclient import TestClient

    from picframe3.control.http import HttpServer

    frame.config.http.auth_user = "wolfgang"
    frame.config.http.auth_password = "secret"
    client = TestClient(HttpServer(frame, frame.config.http).api)
    assert rpc(client, "ping").status_code == 401
    assert rpc(client, "ping", auth=("wolfgang", "secret")).status_code == 200


def test_remove_obeys_allow_delete(client, frame):
    frame.config.mcp.allow_destructive = True
    frame.config.http.allow_delete = False
    frame.current = [frame.library.query("SELECT * FROM files LIMIT 1")[0]]
    result = call(client, "remove_current_picture")
    assert result["isError"]
    assert "allow_delete" in result["content"][0]["text"]
    assert commands(frame) == []


# -- looking -----------------------------------------------------------------

def test_frame_status(client, frame):
    result = call(client, "frame_status")
    assert not result["isError"]
    import json

    status = json.loads(result["content"][0]["text"])
    assert {"paused", "screen_on", "filters", "pictures_selected"} <= set(status)


def test_current_picture_returns_the_photograph(client, frame):
    from PIL import Image

    frame.current = [frame.library.query(
        "SELECT * FROM files WHERE is_video=0 LIMIT 1")[0]]
    result = call(client, "current_picture", size=256)
    assert not result["isError"]
    kinds = [c["type"] for c in result["content"]]
    assert kinds == ["text", "image"]
    image = result["content"][1]
    assert image["mimeType"] == "image/jpeg"
    with Image.open(io.BytesIO(base64.b64decode(image["data"]))) as picture:
        assert max(picture.size) <= 256


def test_current_picture_with_nothing_on_screen(client):
    result = call(client, "current_picture")
    assert result["isError"]


def test_a_screenshot_is_shrunk_to_a_sensible_size(client, frame):
    from PIL import Image

    big = Image.new("RGB", (3840, 2160), (40, 90, 160))
    buffer = io.BytesIO()
    big.save(buffer, "PNG")

    async def screenshot():
        return buffer.getvalue()

    frame.screenshot = screenshot
    result = call(client, "screenshot")
    assert not result["isError"], result
    image = result["content"][0]
    assert image["mimeType"] == "image/jpeg"
    with Image.open(io.BytesIO(base64.b64decode(image["data"]))) as picture:
        assert max(picture.size) == mcp_module.IMAGE_EDGE


def test_search_library_returns_ids_show_picture_takes(client, frame):
    import json

    found = json.loads(call(client, "search_library", limit=5)["content"][0]["text"])
    assert found and all("id" in p for p in found)
    call(client, "show_picture", id=found[0]["id"])
    assert commands(frame) == [(Action.JUMP, {"id": found[0]["id"]}, "mcp")]


def test_show_picture_refuses_an_id_that_is_not_there(client, frame):
    result = call(client, "show_picture", id=999999)
    assert result["isError"]
    assert commands(frame) == []


def test_library_overview_and_preview(client):
    import json

    overview = json.loads(call(client, "library_overview")["content"][0]["text"])
    assert overview["library"]["files"] > 0
    assert "tags" in overview and "folders" in overview
    preview = json.loads(call(client, "preview_filters", place="nowhere-at-all")
                         ["content"][0]["text"])
    assert preview["matching"] == 0
    assert preview["filters"]["place"] == "nowhere-at-all"


def test_settings_are_masked_and_say_when_they_apply(client, frame):
    import json

    frame.config.mqtt.password = "hunter2"
    data = json.loads(call(client, "get_settings")["content"][0]["text"])
    assert "hunter2" not in json.dumps(data)
    assert data["slideshow"]["interval"]["takes_effect"] == "at once"
    assert data["mqtt"]["host"]["takes_effect"] == "on restart"
    one = json.loads(call(client, "get_settings", section="power")["content"][0]["text"])
    assert list(one) == ["power"]


# -- driving -----------------------------------------------------------------

@pytest.mark.parametrize("action, expected", [
    ("next", Action.NEXT), ("previous", Action.PREVIOUS),
    ("pause", Action.PAUSE), ("resume", Action.RESUME),
])
def test_playback_goes_onto_the_bus(client, frame, action, expected):
    assert not call(client, "playback", action=action)["isError"]
    assert commands(frame) == [(expected, {}, "mcp")]


def test_display(client, frame):
    call(client, "display", power="off")
    assert commands(frame) == [(Action.DISPLAY_OFF, {}, "mcp")]
    call(client, "display", power="on", brightness=40)
    assert commands(frame) == [(Action.DISPLAY_ON, {}, "mcp"),
                               (Action.BRIGHTNESS, {"value": 0.4}, "mcp")]
    assert call(client, "display")["isError"]


def test_captions(client, frame):
    call(client, "captions", mode="show", seconds=20)
    call(client, "captions", mode="hide")
    assert commands(frame) == [(Action.INFO_SHOW, {"seconds": 20}, "mcp"),
                               (Action.INFO_HIDE, {}, "mcp")]


def test_set_filters_speaks_the_playlists_language(client, frame):
    call(client, "set_filters", tags="holiday, france", match_all_tags=True,
         date_window="30d", place="Lisbon")
    [(action, payload, _)] = commands(frame)
    assert action is Action.SET_FILTERS
    assert payload == {"tags": "holiday, france", "tags_match_all": True,
                       "date_window": "30d", "location_contains": "Lisbon"}
    call(client, "set_filters", date_window="all", reset=True)
    [(_, payload, _)] = commands(frame)
    assert payload == {"reset": True, "date_window": ""}


def test_change_setting(client, frame):
    import json

    result = json.loads(call(client, "change_setting", key="slideshow.interval",
                             value=90)["content"][0]["text"])
    assert commands(frame) == [(Action.SET_CONFIG,
                                {"key": "slideshow.interval", "value": 90}, "mcp")]
    assert result["takes_effect"] == "at once"
    assert result["saved"] is False


@pytest.mark.parametrize("key", ["mcp.allow_destructive", "mcp.enabled",
                                 "http.allow_delete", "http.auth_user",
                                 "mqtt.password"])
def test_change_setting_leaves_the_locks_alone(client, frame, key):
    result = call(client, "change_setting", key=key, value=True)
    assert result["isError"]
    assert commands(frame) == []


def test_change_setting_obeys_the_path_rules(client, frame):
    result = call(client, "change_setting", key="library.picture_folders",
                  value=["/etc"])
    assert result["isError"]
    assert commands(frame) == []


def test_change_setting_needs_a_real_key(client, frame):
    assert call(client, "change_setting", key="slideshow.nonsense", value=1)["isError"]
    assert call(client, "change_setting", key="interval", value=1)["isError"]


def test_restore_refuses_a_path(client, frame):
    result = call(client, "restore_picture", stored_as="../../etc/passwd")
    assert result["isError"]


def test_destructive_tools_when_allowed(client, frame):
    frame.config.mcp.allow_destructive = True
    frame.current = [frame.library.query("SELECT * FROM files LIMIT 1")[0]]
    assert not call(client, "remove_current_picture")["isError"]
    assert not call(client, "restart")["isError"]
    assert [a for a, _, _ in commands(frame)] == [Action.DELETE, Action.RESTART]
