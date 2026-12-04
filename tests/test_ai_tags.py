"""AI tags: what an assistant saw in a picture, kept apart from the owner's own.

The promises worth holding it to: a tag is one thing in every language; the
filter and the search find it by any of its names, and stop when told to;
tags belong to the picture's content, not its file name; nothing reaches the
photo files; and an assistant that sends something odd is told what was wrong
before anything is saved.
"""

from __future__ import annotations

import base64
import io
import os

import pytest

from picframe3.library.ai_tags import AiTags, TagProblem, clean_tag
from picframe3.library.playlist import Filters, Playlist
from picframe3.library.scanner import Scanner

BEACH = {"en": "beach", "de": "Strand", "fr": "plage"}
SNOW = {"en": "snow", "de": "Schnee", "fr": "neige"}


def _tag_first(store: AiTags, tags_by_cell: dict[int, list[dict]], size: int = 20):
    batch, _ = store.next_batch(size)
    store.save(batch, {n: tags_by_cell.get(n, []) for n in batch.cells})
    return batch


# -- the store ---------------------------------------------------------------

def test_a_tag_is_one_concept_in_every_language(library):
    store = AiTags(library)
    batch, _ = store.next_batch(2)
    store.save(batch, {1: [BEACH], 2: [{"de": "strand", "en": "seaside"}]})
    vocabulary = store.vocabulary(["de", "en"])
    assert len(vocabulary) == 1, "the second 'Strand' must join the first concept"
    assert vocabulary[0]["pictures"] == 2
    # A concept keeps the names it already had.
    assert vocabulary[0]["names"]["en"] == "beach"
    assert vocabulary[0]["name"] == "Strand"


def test_names_are_only_matched_within_their_own_language(library):
    """German *Gift* is poison; it must not become the English *gift*."""
    store = AiTags(library)
    batch, _ = store.next_batch(2)
    store.save(batch, {1: [{"en": "gift", "de": "Geschenk"}],
                       2: [{"en": "poison", "de": "Gift"}]})
    assert len(store.vocabulary(["en"])) == 2


def test_a_tag_without_a_language_is_explained():
    with pytest.raises(TagProblem, match="language"):
        clean_tag("beach")
    with pytest.raises(TagProblem, match="not a language code"):
        clean_tag({"english": "beach"})
    assert clean_tag({"DE-de": "  Strand  "}) == {"de": "Strand"}


def test_tagging_works_through_the_library_newest_first(library):
    store = AiTags(library)
    total = store.untagged_count()
    first, _ = store.next_batch(3)
    assert len(first.cells) == 3
    # Unsaved, the same pictures come again.
    again, _ = store.next_batch(3)
    assert [c.record.id for c in again.cells.values()] == \
        [c.record.id for c in first.cells.values()]
    store.save(first, {1: [BEACH], 2: [], 3: [SNOW]})
    assert store.untagged_count() == total - 3
    second, _ = store.next_batch(20)
    assert not {c.record.id for c in second.cells.values()} & \
        {c.record.id for c in first.cells.values()}


def test_a_cell_left_out_comes_again(library):
    store = AiTags(library)
    batch, _ = store.next_batch(2)
    result = store.save(batch, {1: [BEACH]})
    assert result["not_saved"] == [2]
    left_out = batch.cells[2].record.id
    nxt, _ = store.next_batch(20)
    assert left_out in {c.record.id for c in nxt.cells.values()}


def test_tags_belong_to_the_content_not_the_file_name(tmp_path, photo_dir, library):
    store = AiTags(library)
    batch, _ = store.next_batch(1)
    record = batch.cells[1].record
    store.save(batch, {1: [BEACH]})

    moved = os.path.join(os.path.dirname(record.path), "renamed.jpg")
    os.rename(record.path, moved)
    Scanner(library, [str(photo_dir)]).scan()
    new = library.by_path(moved)
    assert new is not None

    # The next tagging run recognises the content without offering it again.
    nxt, recognised = store.next_batch(20)
    assert recognised == 1
    assert new.id not in {c.record.id for c in nxt.cells.values()}
    assert [t["name"] for t in store.tags_for([new.id], ["en"])[new.id]] == ["beach"]


def test_a_picture_edited_in_place_loses_its_old_tags(library):
    store = AiTags(library)
    batch, _ = store.next_batch(1)
    record = batch.cells[1].record
    store.save(batch, {1: [BEACH]})
    library.connect().execute("UPDATE files SET mtime=mtime+5 WHERE id=?", (record.id,))
    assert store.tags_for([record.id], ["en"]) == {}


def test_nothing_is_written_into_the_photo_files(library, photo_dir):
    before = {p: os.stat(p).st_mtime for p in
              (os.path.join(d, f) for d, _, fs in os.walk(photo_dir) for f in fs)}
    store = AiTags(library)
    _tag_first(store, {n: [BEACH] for n in range(1, 21)})
    after = {p: os.stat(p).st_mtime for p in before}
    assert before == after


def test_remove_retag_and_forget(library):
    store = AiTags(library)
    batch = _tag_first(store, {1: [BEACH, SNOW], 2: [BEACH]}, size=2)
    one, two = batch.cells[1].record.id, batch.cells[2].record.id

    assert store.remove("Schnee", [one])["removed_from"] == 1
    assert [t["name"] for t in store.tags_for([one], ["en"])[one]] == ["beach"]

    assert store.retag([two]) == 1
    assert two in {c.record.id for c in store.next_batch(20)[0].cells.values()}

    result = store.remove("plage")          # off every picture: the tag goes
    assert result["tag_deleted"] and result["removed_from"] == 1
    assert [v["names"] for v in store.vocabulary(["en"])] == [SNOW]
    store.forget_all()
    assert store.vocabulary(["en"]) == []
    assert store.untagged_count() == library.count()


# -- the filter and the search ------------------------------------------------

def test_the_tag_filter_finds_ai_tags_in_any_language(library):
    store = AiTags(library)
    _tag_first(store, {1: [BEACH], 2: [BEACH], 3: [SNOW]}, size=3)
    playlist = Playlist(library, persist=False)
    for word in ("beach", "Strand", "PLAGE"):
        assert playlist.count_for(Filters(tags_any=[word])) == 2, word
    assert playlist.count_for(Filters(tags_any=["Strand", "neige"])) == 3
    assert playlist.count_for(Filters(tags_all=["Strand", "neige"])) == 0
    assert playlist.count_for(Filters(tags_none=["beach"])) == library.count() - 2

    playlist.use_ai_tags = False
    assert playlist.count_for(Filters(tags_any=["Strand"])) == 0


def test_the_tag_filter_still_finds_the_files_own_tags(library):
    """A keyword in the file and an AI tag are two ways to the same filter."""
    store = AiTags(library)
    batch = _tag_first(store, {1: [BEACH]}, size=1)
    tagged = batch.cells[1].record.id
    own = library.query("SELECT * FROM files WHERE id<>? ORDER BY id LIMIT 1", (tagged,))[0]
    with library.transaction() as conn:
        conn.execute("INSERT INTO tags(name) VALUES ('Strand')")
        conn.execute("INSERT INTO file_tags(file_id, tag_id) "
                     "SELECT ?, id FROM tags WHERE name='Strand'", (own.id,))
    playlist = Playlist(library, persist=False)
    assert playlist.count_for(Filters(tags_any=["strand"])) == 2
    playlist.use_ai_tags = False
    assert playlist.count_for(Filters(tags_any=["strand"])) == 1


def test_the_search_finds_ai_tags_after_its_own_matches(library):
    store = AiTags(library)
    _tag_first(store, {1: [BEACH]}, size=1)
    assert library.search("Strand") == []
    found = library.search("Stra", ai=True)
    assert len(found) == 1
    assert library.search("plage beach", ai=True) == found


# -- the assistant's side ------------------------------------------------------

pytest.importorskip("fastapi")


@pytest.fixture
def frame(tmp_path, photo_dir):
    from picframe3.app import PicFrame
    from picframe3.config import Config
    from picframe3.control import mcp as mcp_module
    from picframe3.library.db import Library
    from picframe3.library.removed import RemovalLog

    mcp_module.SETTLE_SECONDS = 0
    config = Config()
    config.library.picture_folders = [str(photo_dir)]
    config.library.database = str(tmp_path / "library.db3")
    config.library.deleted_folder = str(tmp_path / "deleted")
    config.mcp.enabled = True
    config.mcp.tag_languages = "de, en"
    app = PicFrame(config)
    app.library = Library(config.library.database)
    app.removals = RemovalLog(config.library.deleted_folder)
    Scanner(app.library, [str(photo_dir)]).scan()
    app.playlist = Playlist(app.library)
    yield app
    app.library.close()


@pytest.fixture
def client(frame):
    from fastapi.testclient import TestClient

    from picframe3.control.http import HttpServer

    return TestClient(HttpServer(frame, frame.config.http).api,
                      raise_server_exceptions=False)


def call(client, name, **arguments):
    response = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                         "params": {"name": name, "arguments": arguments}})
    assert response.status_code == 200, response.text
    return response.json()["result"]


def data(result):
    import json

    assert not result["isError"], result["content"][0]["text"]
    return json.loads(result["content"][0]["text"])


def test_the_tagging_tools_are_offered(client):
    names = {t["name"] for t in client.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    ).json()["result"]["tools"]}
    assert {"tagging_status", "next_untagged_batch", "look_closer", "save_tags",
            "add_ai_tags", "remove_ai_tag", "retag"} <= names


def test_a_whole_round_of_tagging(client, frame):
    from PIL import Image

    status = data(call(client, "tagging_status"))
    assert status["untagged"] == frame.library.count() and status["languages"] == ["de", "en"]

    result = call(client, "next_untagged_batch", size=3)
    sheet = data(result)
    assert [c["cell"] for c in sheet["cells"]] == [1, 2, 3]
    assert "de, en" in sheet["how_to_tag"] and '"de": "Strand"' in sheet["how_to_tag"]
    image = result["content"][1]
    assert image["type"] == "image" and image["mimeType"] == "image/jpeg"
    with Image.open(io.BytesIO(base64.b64decode(image["data"]))) as picture:
        assert picture.width == 3 * 312 + 2 * 2

    saved = data(call(client, "save_tags", batch_id=sheet["batch_id"], cells=[
        {"cell": 1, "tags": [{"de": "Strand", "en": "beach"}]},
        {"cell": 2, "tags": [{"en": "snow"}]},
        {"cell": 3, "tags": []},
    ]))
    assert saved["saved"] == 3 and saved["new_tags"] == 2
    assert saved["untagged"] == status["untagged"] - 3
    assert saved["missing_languages"] == ["snow has no de"]

    again = data(call(client, "tagging_status"))
    assert again["tagged"] == 3
    assert "Strand / beach (1)" in again["vocabulary"]

    found = data(call(client, "search_library", query="Strand"))
    assert [p["id"] for p in found] == [sheet["cells"][0]["id"]]
    assert found[0]["ai_tags"] == ["Strand"]


def test_a_bad_answer_saves_nothing(client, frame):
    sheet = data(call(client, "next_untagged_batch", size=2))
    bad = call(client, "save_tags", batch_id=sheet["batch_id"], cells=[
        {"cell": 1, "tags": [{"en": "beach"}]},
        {"cell": 2, "tags": ["snow"]},
    ])
    assert bad["isError"] and "cell 2" in bad["content"][0]["text"]
    assert frame.ai_tags.untagged_count() == frame.library.count()

    wrong_cell = call(client, "save_tags", batch_id=sheet["batch_id"],
                      cells=[{"cell": 9, "tags": []}])
    assert wrong_cell["isError"] and "1 to 2" in wrong_cell["content"][0]["text"]

    stale = call(client, "save_tags", batch_id="BNOPE", cells=[{"cell": 1, "tags": []}])
    assert stale["isError"] and "next_untagged_batch" in stale["content"][0]["text"]


def test_look_closer_shows_one_cell_large(client):
    sheet = data(call(client, "next_untagged_batch", size=2))
    result = call(client, "look_closer", batch_id=sheet["batch_id"], cell=2)
    assert not result["isError"]
    assert result["content"][1]["type"] == "image"


def test_a_person_can_be_added_by_name(client, frame):
    some = frame.library.query("SELECT * FROM files ORDER BY id LIMIT 2")
    out = data(call(client, "add_ai_tags", ids=[r.id for r in some],
                    tags=[{"de": "Tanja", "en": "Tanja"}]))
    assert out["tagged"] == [r.id for r in some]
    assert frame.playlist.count_for(Filters(tags_any=["tanja"])) == 2
    # Adding is not looking: those pictures still wait for their own tags.
    assert frame.ai_tags.untagged_count() == frame.library.count()


def test_saving_tags_updates_a_filter_in_force(client, frame):
    frame.playlist.set_filters(Filters(tags_any=["Strand"]))
    assert frame.playlist.size == 0
    sheet = data(call(client, "next_untagged_batch", size=2))
    call(client, "save_tags", batch_id=sheet["batch_id"],
         cells=[{"cell": 1, "tags": [BEACH]}, {"cell": 2, "tags": [BEACH]}])
    assert frame.playlist.size == 2


def test_the_page_shows_ai_tags_and_can_take_them_off(client, frame):
    sheet = data(call(client, "next_untagged_batch", size=1))
    call(client, "save_tags", batch_id=sheet["batch_id"],
         cells=[{"cell": 1, "tags": [BEACH]}])
    picture = sheet["cells"][0]["id"]

    rows = client.get("/api/library/photos", params={"q": "plage"}).json()
    assert [r["id"] for r in rows] == [picture]
    assert rows[0]["ai_tags"][0]["name"] == "Strand"
    tag = rows[0]["ai_tags"][0]["id"]

    options = client.get("/api/filters").json()["tags"]
    assert {"name": "Strand", "count": 1, "ai": True} in options

    assert client.post("/api/ai-tags/remove", json={"id": picture, "tag": tag}
                       ).json()["removed"] == 1
    assert client.get("/api/library/photos", params={"q": "plage"}).json() == []

    assert client.get("/api/ai-tags").json()["tagged"] == 1
    assert client.post("/api/ai-tags/forget").json()["pictures"] == 1
    assert client.get("/api/ai-tags").json()["tagged"] == 0


def test_switching_ai_tags_off_hides_them_from_filter_and_page(client, frame):
    sheet = data(call(client, "next_untagged_batch", size=1))
    call(client, "save_tags", batch_id=sheet["batch_id"],
         cells=[{"cell": 1, "tags": [BEACH]}])
    frame._apply_setting("mcp.use_ai_tags", False)
    assert frame.playlist.use_ai_tags is False
    assert frame.playlist.count_for(Filters(tags_any=["Strand"])) == 0
    assert client.get("/api/library/photos", params={"q": "Strand"}).json() == []


def test_the_tag_languages_follow_the_caption_language(frame):
    frame.config.mcp.tag_languages = ""
    frame.config.viewer.locale = "fr_FR.UTF-8"
    assert frame.tag_languages() == ["fr", "en"]
    frame.config.viewer.locale = ""
    assert frame.tag_languages() == ["en"]
    frame.config.mcp.tag_languages = "de_DE; it, de"
    assert frame.tag_languages() == ["de", "it"]


def test_the_picture_on_screen_carries_its_ai_tags(client, frame):
    sheet = data(call(client, "next_untagged_batch", size=1))
    call(client, "save_tags", batch_id=sheet["batch_id"],
         cells=[{"cell": 1, "tags": [BEACH]}])
    record = frame.library.get(sheet["cells"][0]["id"])
    payload = frame._current_payload(record)
    assert payload["ai_tags"] == [{"id": payload["ai_tags"][0]["id"], "name": "Strand"}]
