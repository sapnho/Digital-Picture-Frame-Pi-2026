"""AI tags: what an assistant saw in a picture, kept apart from the owner's own.

An assistant such as Claude looks at the library through the frame's MCP
endpoint, a contact sheet of twenty pictures at a time, and says what is in
each one.  This module is where that ends up, and the rules it keeps:

* **A tag is a concept, not a word.**  It has a name per language -- ``en``
  beach, ``de`` Strand, ``fr`` plage -- and searching or filtering by any of
  them finds the same pictures.  A new tag joins an existing concept when one
  of its names is already the name *in the same language* of that concept:
  matching across languages would merge the German *Gift* (poison) with the
  English *gift*.

* **Keyed by content, not by path.**  Tags belong to the SHA-256 of the file
  (see :mod:`picframe3.library.digest`), so a picture that is renamed, moved
  or re-synced keeps them.  A file is hashed once, when it is first offered,
  and the link from file to content (``ai_files``) only counts while the
  file's mtime and size are what they were then.

* **Never in the photo files.**  Everything is in the frame's own index.  The
  picture folder is often synced both ways, and an edited keyword field would
  travel back to the computer the photographs came from.

* **Apart from the owner's tags.**  ``tags`` holds what is in the files;
  ``ai_*`` holds this.  The filter and the search may look at both, and the
  setting ``mcp.use_ai_tags`` says whether they do.
"""

from __future__ import annotations

import logging
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from .db import Library, Record, fts_query, like_escape
from .digest import file_digest

_log = logging.getLogger(__name__)

#: The most pictures on one contact sheet.  Twenty is four rows of five: each
#: cell is still about 300 pixels on a sheet an assistant reads at full size.
BATCH_MAX = 20

#: A tag name longer than this is a sentence, not a tag.
NAME_MAX = 60

#: More than this per picture and the tags stop telling pictures apart.
TAGS_PER_PICTURE = 12

#: How long a contact sheet's numbering is remembered.  A day covers an
#: assistant that is interrupted and comes back; nothing needs longer.
BATCH_SECONDS = 24 * 3600

#: Unsaved sheets remembered at once.  Each is a few hundred bytes.
BATCHES_KEPT = 64

#: ISO 639-1 or -2 codes, lower case: ``en``, ``de``, ``fr``, ``gsw``.
LANG = re.compile(r"^[a-z]{2,3}$")

#: A file's link to its content, only while the file is unchanged.
_LINKED = "af.file_id=f.id AND af.mtime=f.mtime AND af.size=f.size"

#: The pictures nobody has looked at yet, as a FROM ... WHERE tail.
_UNTAGGED = (
    "FROM files f "
    f"LEFT JOIN ai_files af ON {_LINKED} "
    "LEFT JOIN ai_tagged t ON t.digest=af.digest "
    "WHERE f.hidden=0 AND f.held=0 AND t.digest IS NULL"
)


def name_match(placeholders: str) -> str:
    """SQL true when picture ``f`` has an AI tag named any of the
    ``placeholders``, in any language.  For the playlist's filter."""
    return (
        "EXISTS (SELECT 1 FROM ai_files af "
        "JOIN ai_digest_tags adt ON adt.digest=af.digest "
        "JOIN ai_names an ON an.concept_id=adt.concept_id "
        f"WHERE {_LINKED} AND an.name IN ({placeholders}))"
    )


def search_clause(text: str) -> tuple[str, list[Any]]:
    """SQL true when every word of ``text`` is either in picture ``f``'s
    searchable text or the start of one of its AI tag names.

    Per word rather than for the whole text, so "Strand 2019" finds a picture
    whose path says 2019 and whose AI tags say beach.
    """
    clauses: list[str] = []
    params: list[Any] = []
    for word in str(text or "").split():
        prefix = f"{like_escape(word)}%"
        ai = ("EXISTS (SELECT 1 FROM ai_files af "
              "JOIN ai_digest_tags adt ON adt.digest=af.digest "
              "JOIN ai_names an ON an.concept_id=adt.concept_id "
              f"WHERE {_LINKED} AND an.name LIKE ? ESCAPE '\\')")
        term = fts_query(word)
        if term:
            clauses.append("(f.id IN (SELECT rowid FROM search WHERE search MATCH ?) "
                           f"OR {ai})")
            params.extend([term, prefix])
        else:
            clauses.append(ai)
            params.append(prefix)
    return " AND ".join(clauses), params


def display_name(names: dict[str, str], languages: list[str]) -> str:
    """The name to show: the first configured language that has one, then
    English, then whatever there is."""
    for lang in (*languages, "en"):
        if names.get(lang):
            return names[lang]
    return next(iter(names.values()), "")


class TagProblem(ValueError):
    """Something an assistant sent that cannot be saved, in words it can act on."""


def clean_tag(raw: Any) -> dict[str, str]:
    """One tag as ``{language: name}``, or :class:`TagProblem`."""
    if isinstance(raw, str):
        raise TagProblem(
            f"{raw!r} has no language; give each tag as an object such as "
            '{"en": "beach", "de": "Strand"}')
    if not isinstance(raw, dict) or not raw:
        raise TagProblem("each tag is an object of language codes to names, "
                         'such as {"en": "beach", "de": "Strand"}')
    out: dict[str, str] = {}
    for lang, name in raw.items():
        code = str(lang or "").strip().lower().replace("_", "-").split("-")[0]
        if not LANG.match(code):
            raise TagProblem(f"{lang!r} is not a language code; use two letters "
                             "such as en, de, fr")
        text = " ".join(str(name or "").split())
        if not text:
            continue
        if len(text) > NAME_MAX:
            raise TagProblem(f"{text[:30]!r}... is too long for a tag "
                             f"(at most {NAME_MAX} characters)")
        out[code] = text
    if not out:
        raise TagProblem("a tag needs at least one name")
    return out


def clean_tags(raw: Any) -> list[dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise TagProblem("tags is a list of tag objects")
    tags = [clean_tag(t) for t in raw]
    if len(tags) > TAGS_PER_PICTURE:
        raise TagProblem(f"at most {TAGS_PER_PICTURE} tags per picture")
    return tags


@dataclass
class Cell:
    number: int
    record: Record
    digest: str


@dataclass
class Batch:
    id: str
    created: float
    cells: dict[int, Cell] = field(default_factory=dict)


class AiTags:
    """The AI tag store, on top of the frame's :class:`Library`.

    Thread-safe the way the library is: every method opens the calling
    thread's own connection.  The open contact sheets are kept in memory --
    a restart forgets them, which costs an assistant one more
    ``next_untagged_batch``.
    """

    def __init__(self, library: Library):
        self.library = library
        self._batches: dict[str, Batch] = {}
        self._lock = threading.Lock()
        #: Bumped on every change, so a caller can cache what it read.
        self.generation = 0

    # ------------------------------------------------------------------
    # Content links
    # ------------------------------------------------------------------
    def _linked_digest(self, file_id: int) -> str | None:
        row = self.library.connect().execute(
            f"SELECT af.digest FROM ai_files af JOIN files f ON {_LINKED} "
            "WHERE af.file_id=?", (file_id,)).fetchone()
        return row[0] if row else None

    def digest_for(self, record: Record) -> str | None:
        """The content hash of a picture, hashing it if it has none yet."""
        digest = self._linked_digest(record.id)
        if digest:
            return digest
        digest = file_digest(record.path)
        if not digest:
            return None
        with self.library.transaction() as conn:
            conn.execute(
                "INSERT INTO ai_files(file_id, digest, mtime, size) VALUES (?,?,?,?) "
                "ON CONFLICT(file_id) DO UPDATE SET digest=excluded.digest, "
                "mtime=excluded.mtime, size=excluded.size",
                (record.id, digest, record.mtime, record.size))
        return digest

    def _is_looked_at(self, digest: str) -> bool:
        return self.library.connect().execute(
            "SELECT 1 FROM ai_tagged WHERE digest=?", (digest,)).fetchone() is not None

    # ------------------------------------------------------------------
    # Counting
    # ------------------------------------------------------------------
    def untagged_count(self, folder: str = "") -> int:
        sql, params = f"SELECT COUNT(*) {_UNTAGGED}", []
        if folder:
            clause, folder_params = self.library.folder_clause(folder)
            if clause:
                sql += f" AND {clause}"
                params.extend(folder_params)
        return int(self.library.connect().execute(sql, params).fetchone()[0])

    def status(self, languages: list[str], vocabulary_limit: int = 400) -> dict[str, Any]:
        conn = self.library.connect()
        total = int(conn.execute(
            "SELECT COUNT(*) FROM files WHERE hidden=0 AND held=0").fetchone()[0])
        untagged = self.untagged_count()
        unreadable = int(conn.execute(
            f"SELECT COUNT(*) FROM files f JOIN ai_files af ON {_LINKED} "
            "JOIN ai_tagged t ON t.digest=af.digest "
            "WHERE f.hidden=0 AND f.held=0 AND t.status='unreadable'").fetchone()[0])
        return {
            "pictures": total,
            "tagged": total - untagged - unreadable,
            "untagged": untagged,
            "unreadable": unreadable,
            "tags": int(conn.execute("SELECT COUNT(*) FROM ai_concepts").fetchone()[0]),
            "languages": list(languages),
            "vocabulary": self.vocabulary(languages, vocabulary_limit),
        }

    def vocabulary(self, languages: list[str], limit: int = 400) -> list[dict[str, Any]]:
        """The tags in use, most used first: what an assistant should reuse."""
        conn = self.library.connect()
        rows = conn.execute(
            "SELECT c.id, COUNT(adt.digest) AS n FROM ai_concepts c "
            "LEFT JOIN ai_digest_tags adt ON adt.concept_id=c.id "
            "GROUP BY c.id ORDER BY n DESC, c.id LIMIT ?", (int(limit),)).fetchall()
        names = self._names([r["id"] for r in rows])
        return [{"id": r["id"], "names": names.get(r["id"], {}),
                 "name": display_name(names.get(r["id"], {}), languages),
                 "pictures": r["n"]} for r in rows]

    def _names(self, concept_ids: list[int]) -> dict[int, dict[str, str]]:
        out: dict[int, dict[str, str]] = {}
        if not concept_ids:
            return out
        conn = self.library.connect()
        for start in range(0, len(concept_ids), 500):
            chunk = concept_ids[start:start + 500]
            for row in conn.execute(
                    "SELECT concept_id, lang, name FROM ai_names WHERE concept_id IN "
                    f"({','.join('?' * len(chunk))}) ORDER BY lang", chunk):
                out.setdefault(row[0], {})[row[1]] = row[2]
        return out

    # ------------------------------------------------------------------
    # Reading one picture's tags
    # ------------------------------------------------------------------
    def tags_for(self, file_ids: list[int], languages: list[str]
                 ) -> dict[int, list[dict[str, Any]]]:
        """AI tags per picture: ``[{"id", "name", "names"}]``, ``name`` in the
        first configured language that has one."""
        out: dict[int, list[dict[str, Any]]] = {}
        ids = [int(i) for i in file_ids if i is not None]
        if not ids:
            return out
        conn = self.library.connect()
        pairs: list[tuple[int, int]] = []
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            pairs.extend(conn.execute(
                f"SELECT af.file_id, adt.concept_id FROM ai_files af "
                f"JOIN files f ON {_LINKED} "
                "JOIN ai_digest_tags adt ON adt.digest=af.digest "
                f"WHERE af.file_id IN ({','.join('?' * len(chunk))}) "
                "ORDER BY adt.concept_id", chunk).fetchall())
        names = self._names(sorted({c for _f, c in pairs}))
        for file_id, concept in pairs:
            n = names.get(concept, {})
            out.setdefault(file_id, []).append(
                {"id": concept, "name": display_name(n, languages), "names": n})
        return out

    def names_for(self, file_ids: list[int]) -> dict[int, list[str]]:
        """Every AI tag name of each picture, all languages: for matching text."""
        found = self.tags_for(file_ids, [])
        return {fid: [name for tag in tags for name in tag["names"].values()]
                for fid, tags in found.items()}

    # ------------------------------------------------------------------
    # Contact sheets
    # ------------------------------------------------------------------
    def next_batch(self, size: int = BATCH_MAX, folder: str = "",
                   can_draw=None) -> tuple[Batch, int]:
        """The next pictures nobody has looked at, newest first.

        Returns the batch and how many pictures were recognised on the way --
        copies of content that was already tagged, which are linked to their
        tags without being offered again.  ``can_draw(record)`` says whether a
        thumbnail can be made; one that cannot is set aside as unreadable.
        """
        size = max(1, min(BATCH_MAX, int(size)))
        cells: list[Cell] = []
        in_batch: set[str] = set()
        recognised = 0
        passed_over = 0                 # left in the untagged set, read past
        examined = 0
        conn = self.library.connect()
        sql = f"SELECT f.* {_UNTAGGED}"
        params: list[Any] = []
        if folder:
            clause, folder_params = self.library.folder_clause(folder)
            if clause:
                sql += f" AND {clause}"
                params.extend(folder_params)
        sql += " ORDER BY COALESCE(f.taken_at, f.mtime) DESC, f.id LIMIT 50 OFFSET ?"
        while len(cells) < size and examined < size * 10:
            rows = conn.execute(sql, (*params, len(cells) + passed_over)).fetchall()
            if not rows:
                break
            for row in rows:
                examined += 1
                record = Record.from_row(row)
                digest = self.digest_for(record)
                if not digest:
                    passed_over += 1            # cannot read the file now
                elif self._is_looked_at(digest):
                    recognised += 1             # a copy of something tagged
                elif digest in in_batch:
                    passed_over += 1            # a duplicate on this sheet
                elif can_draw is not None and not can_draw(record):
                    self._mark(digest, "unreadable")
                else:
                    cells.append(Cell(len(cells) + 1, record, digest))
                    in_batch.add(digest)
                if len(cells) >= size or examined >= size * 10:
                    break
        batch = Batch(id=self._new_id(), created=time.time(),
                      cells={c.number: c for c in cells})
        if cells:
            self._remember(batch)
        if recognised:
            self.generation += 1
        return batch, recognised

    def _new_id(self) -> str:
        return "B" + secrets.token_hex(3).upper()

    def _remember(self, batch: Batch) -> None:
        with self._lock:
            now = time.time()
            for key in [k for k, b in self._batches.items()
                        if now - b.created > BATCH_SECONDS]:
                del self._batches[key]
            while len(self._batches) >= BATCHES_KEPT:
                oldest = min(self._batches.values(), key=lambda b: b.created)
                del self._batches[oldest.id]
            self._batches[batch.id] = batch

    def batch(self, batch_id: str) -> Batch | None:
        with self._lock:
            batch = self._batches.get(str(batch_id or "").strip().upper())
        if batch is None or time.time() - batch.created > BATCH_SECONDS:
            return None
        return batch

    def _mark(self, digest: str, status: str) -> None:
        with self.library.transaction() as conn:
            conn.execute(
                "INSERT INTO ai_tagged(digest, tagged_at, status) VALUES (?,?,?) "
                "ON CONFLICT(digest) DO UPDATE SET tagged_at=excluded.tagged_at, "
                "status=excluded.status", (digest, time.time(), status))
        self.generation += 1

    # ------------------------------------------------------------------
    # Writing
    # ------------------------------------------------------------------
    def _concept(self, conn, names: dict[str, str]) -> tuple[int, bool]:
        """The concept these names belong to, made if there is none."""
        concept = None
        for lang, name in names.items():
            row = conn.execute("SELECT concept_id FROM ai_names WHERE lang=? AND name=?",
                               (lang, name)).fetchone()
            if row:
                concept = row[0]
                break
        created = concept is None
        if created:
            concept = conn.execute("INSERT INTO ai_concepts(created_at) VALUES (?)",
                                   (time.time(),)).lastrowid
        for lang, name in names.items():
            # A concept keeps the names it has: the first word for a thing in
            # a language is the one the owner has been filtering by since.
            conn.execute("INSERT OR IGNORE INTO ai_names(concept_id, lang, name) "
                         "VALUES (?,?,?)", (concept, lang, name))
        return int(concept), created

    def _set(self, conn, digest: str, tags: list[dict[str, str]], *,
             replace: bool) -> int:
        if replace:
            conn.execute("DELETE FROM ai_digest_tags WHERE digest=?", (digest,))
        made = 0
        for names in tags:
            concept, created = self._concept(conn, names)
            made += int(created)
            conn.execute("INSERT OR IGNORE INTO ai_digest_tags(digest, concept_id) "
                         "VALUES (?,?)", (digest, concept))
        return made

    def save(self, batch: Batch, cells: dict[int, list[dict[str, str]]]) -> dict[str, Any]:
        """Tags for some or all of a sheet's cells.  Each cell saved is marked
        as looked at, an empty list included; a cell left out stays untagged."""
        made = 0
        now = time.time()
        with self.library.transaction() as conn:
            for number, tags in cells.items():
                cell = batch.cells[number]
                made += self._set(conn, cell.digest, tags, replace=True)
                conn.execute(
                    "INSERT INTO ai_tagged(digest, tagged_at, status) VALUES (?,?,'tagged') "
                    "ON CONFLICT(digest) DO UPDATE SET tagged_at=excluded.tagged_at, "
                    "status='tagged'", (cell.digest, now))
        left = sorted(set(batch.cells) - set(cells))
        if not left:
            with self._lock:
                self._batches.pop(batch.id, None)
        self.generation += 1
        return {"saved": len(cells), "new_tags": made, "not_saved": left}

    def add(self, records: list[Record], tags: list[dict[str, str]]) -> dict[str, Any]:
        """Tags for particular pictures, on top of what they have.  Does not
        mark them as looked at: nobody has said what *else* is in them."""
        made, done, unreadable = 0, [], []
        for record in records:
            digest = self.digest_for(record)
            if not digest:
                unreadable.append(record.id)
                continue
            with self.library.transaction() as conn:
                made += self._set(conn, digest, tags, replace=False)
            done.append(record.id)
        self.generation += 1
        return {"tagged": done, "new_tags": made, "could_not_read": unreadable}

    def find(self, name: str) -> list[int]:
        """Concepts with this name in any language, case ignored."""
        return [r[0] for r in self.library.connect().execute(
            "SELECT DISTINCT concept_id FROM ai_names WHERE name=?",
            (" ".join(str(name or "").split()),))]

    def remove(self, name: str, file_ids: list[int] | None = None) -> dict[str, Any]:
        """Take one tag off some pictures, or out of the library altogether."""
        concepts = self.find(name)
        if not concepts:
            return {"removed_from": 0, "tag_deleted": False, "found": False}
        marks = ",".join("?" * len(concepts))
        with self.library.transaction() as conn:
            if file_ids:
                digests = [d for d in (self._linked_digest(i) for i in file_ids) if d]
                count = 0
                for digest in digests:
                    count += conn.execute(
                        f"DELETE FROM ai_digest_tags WHERE digest=? AND concept_id IN ({marks})",
                        (digest, *concepts)).rowcount
                deleted = False
            else:
                count = conn.execute(
                    f"SELECT COUNT(*) FROM ai_digest_tags WHERE concept_id IN ({marks})",
                    concepts).fetchone()[0]
                conn.execute(f"DELETE FROM ai_concepts WHERE id IN ({marks})", concepts)
                deleted = True
        self.generation += 1
        return {"removed_from": int(count), "tag_deleted": deleted, "found": True}

    def remove_concept(self, concept: int, file_ids: list[int]) -> int:
        """Take one tag, by its id, off these pictures."""
        digests = [d for d in (self._linked_digest(i) for i in file_ids) if d]
        count = 0
        with self.library.transaction() as conn:
            for digest in digests:
                count += conn.execute(
                    "DELETE FROM ai_digest_tags WHERE digest=? AND concept_id=?",
                    (digest, int(concept))).rowcount
        self.generation += 1
        return count

    def retag(self, file_ids: list[int]) -> int:
        """Forget what was said about these pictures and offer them again."""
        digests = [d for d in (self._linked_digest(i) for i in file_ids) if d]
        with self.library.transaction() as conn:
            for digest in digests:
                conn.execute("DELETE FROM ai_digest_tags WHERE digest=?", (digest,))
                conn.execute("DELETE FROM ai_tagged WHERE digest=?", (digest,))
        self.generation += 1
        return len(digests)

    def forget_all(self) -> int:
        """Every AI tag, gone.  The owner's own tags are not touched."""
        with self.library.transaction() as conn:
            pictures = conn.execute("SELECT COUNT(*) FROM ai_tagged").fetchone()[0]
            for table in ("ai_digest_tags", "ai_names", "ai_concepts",
                          "ai_tagged", "ai_files"):
                conn.execute(f"DELETE FROM {table}")       # noqa: S608 - fixed names
        with self._lock:
            self._batches.clear()
        self.generation += 1
        return int(pictures)
