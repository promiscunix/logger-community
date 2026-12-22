"""Local Markdown capture server. Requires Python 3.10+."""
import argparse
import fcntl
import grp
import hashlib
import ipaddress
import json
import os
import pwd
import re
import sqlite3
import stat
import tempfile
import threading
import webbrowser
from contextlib import closing, contextmanager
from uuid import UUID
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from logger_notes import Document, new_note, promote_note

WEB = Path(__file__).parent / "web"
ASSETS = {
    "index.html": "text/html; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
    "sw.js": "text/javascript; charset=utf-8",
    "manifest.webmanifest": "application/manifest+json",
    "icon-192.png": "image/png",
    "icon-512.png": "image/png",
    "assets/glass-emblem.png": "image/png",
    "assets/flat-emblem.svg": "image/svg+xml",
    "assets/fonts/Fredoka-Variable.ttf": "font/ttf",
    "assets/fonts/SpaceGrotesk-Variable.ttf": "font/ttf",
    "assets/fonts/JetBrainsMono-Variable.ttf": "font/ttf",
    "assets/fonts/Fredoka-OFL.txt": "text/plain; charset=utf-8",
    "assets/fonts/SpaceGrotesk-OFL.txt": "text/plain; charset=utf-8",
    "assets/fonts/JetBrainsMono-OFL.txt": "text/plain; charset=utf-8",
}
VALUE = re.compile(r"{{VALUE(?::[^}]+)?}}")
CREATED = re.compile(r'<%\s*tp\.file\.creation_date\("YYYY-MM-DD\[T\]HH:mm:ss"\)\s*%>')
write_lock = threading.Lock()


def locate(root, name):
    if not isinstance(name, str) or Path(name).is_absolute() or ".." in Path(name).parts:
        raise ValueError("Choose a path inside the vault.")
    supplied = root / name
    if any(part.is_symlink() for part in [supplied, *supplied.parents]):
        raise ValueError("Symlink paths are not supported. Choose the real folder or file.")
    path = supplied.resolve()
    if not path.is_relative_to(root) or any(p.startswith(".") for p in path.relative_to(root).parts):
        raise ValueError("Choose a visible path inside the vault.")
    return path


def selected_vault(server, name):
    """Selection never changes the configured vault or another client's destination."""
    if not isinstance(name, str) or not Path(name).is_absolute():
        raise ValueError("Enter an absolute folder path on the server.")
    supplied = Path(name)
    if ".." in supplied.parts or any(part.is_symlink() for part in [supplied, *supplied.parents]):
        raise ValueError("Choose a folder without symlinks or parent traversal.")
    path = supplied.resolve(strict=True)
    roots = getattr(server, "allow_roots", [])
    if not path.is_dir() or not (path == server.vault or
            any(path.is_relative_to(root) for root in roots) or
            (getattr(server, "local_chooser", False) and not roots)):
        raise ValueError("Choose a folder inside an allowed root.")
    return path


@contextmanager
def directory_fd(root, name=""):
    """Walk with O_NOFOLLOW and keep the selected directory pinned across writes."""
    directory = locate(root, name)
    descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in directory.parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        yield descriptor
    finally:
        os.close(descriptor)


@contextmanager
def note_stream(root, name, mode="rb"):
    note = locate(root, name)
    with directory_fd(root, note.parent.relative_to(root).as_posix()) as folder:
        flags = (os.O_RDWR | os.O_APPEND) if mode == "ab+" else os.O_RDWR if mode == "r+b" else os.O_RDONLY
        descriptor = os.open(note.name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        with os.fdopen(descriptor, mode) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Choose a regular file without hard links.")
            yield stream


def read_template(root, name):
    if Path(name).suffix.lower() != ".md":
        raise ValueError("Choose a Markdown template or None.")
    with note_stream(root, name) as stream:
        content = stream.read(1024 * 1024 + 1)
    if len(content) > 1024 * 1024:
        raise ValueError("Template must be under 1 MiB.")
    return content.decode("utf-8")


def note_title(root, name):
    try:
        with note_stream(root, name) as stream:
            lines = stream.read(16384).decode("utf-8-sig", errors="replace").splitlines()
    except (ValueError, OSError):
        return Path(name).stem
    metadata = bool(lines and lines[0].strip() == "---")
    preview = capture = ""
    for line in lines[1:] if metadata else lines:
        if metadata:
            if line.strip() in {"---", "..."}:
                metadata = False
            elif line.startswith(("title:", "capture:")):
                title = line.split(":", 1)[1].strip()
                if title.startswith('"') and title.endswith('"'):
                    try:
                        title = json.loads(title)
                    except ValueError:
                        title = title[1:-1]
                elif title.startswith("'") and title.endswith("'"):
                    title = title[1:-1].replace("''", "'")
                if title and title not in {"|", ">"}:
                    if line.startswith("title:"):
                        return title
                    capture = title
        elif re.match(r"^#{1,6} +\S", line):
            return line.lstrip("# ")
        elif not preview and line.strip():
            preview = line.strip()[:100]
    return capture or preview or Path(name).stem


def browse(root, name, include_titles=False, first_type=""):
    directory = locate(root, name)
    folders, notes = [], []
    with directory_fd(root, name) as descriptor:
        for child in Path(f"/proc/self/fd/{descriptor}").iterdir():
            if child.name.startswith(".") or child.is_symlink():
                continue
            if child.is_dir():
                folders.append(child.name)
            elif child.suffix.lower() == ".md" and child.is_file():
                if first_type:
                    try:
                        if str(note_detail(root, (directory / child.name).relative_to(root).as_posix())["type"]).lower() != first_type.lower():
                            continue
                    except (ValueError, OSError):
                        continue
                notes.append(child.name)
    result = {"folders": sorted(folders, key=str.casefold), "notes": sorted(notes, reverse=True)}
    if include_titles:
        result["titles"] = {name: note_title(root, (directory / name).relative_to(root).as_posix()) for name in notes}
    return result


DEFAULT_FILENAME = "{{DATE}}-{{TIME:HH_mm_ss_SSS}}"


def filename(formatting, now):
    if not isinstance(formatting, str) or len(formatting) > 160:
        raise ValueError("Enter a filename format under 160 characters.")
    def time_token(match):
        pattern = match[1]
        if not re.fullmatch(r"(?:HH|mm|ss|SSS|[_-])+", pattern):
            raise ValueError("Time supports HH, mm, ss, SSS, underscores and hyphens.")
        return re.sub(r"HH|mm|ss|SSS", lambda token: {
            "HH": f"{now.hour:02}", "mm": f"{now.minute:02}", "ss": f"{now.second:02}",
            "SSS": f"{now.microsecond // 1000:03}"}[token[0]], pattern)
    stem = re.sub(r"{{TIME:([^}]+)}}", time_token, formatting.replace("{{DATE}}", now.strftime("%Y-%m-%d")))
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,179}", stem) or stem.endswith((".", " ")) or ".." in stem:
        raise ValueError("Use safe filename literals (letters, digits, spaces, _, -, .), {{DATE}} or {{TIME:HH_mm_ss_SSS}}.")
    return stem


def capture_time(data, fallback):
    if data.get("version") != 2:
        return fallback
    value = data.get("capturedAt")
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}[+-]\d\d:\d\d", value):
        raise ValueError("Capture timestamp must include local time, milliseconds and UTC offset.")
    return datetime.fromisoformat(value)


def revision(content, info):
    identity = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_mode, info.st_size)
    return hashlib.sha256(content + repr(identity).encode()).hexdigest()


def raw_frontmatter(text):
    """Split physical lines without parsing or normalizing YAML or Unicode."""
    opening = re.match(r"\A\ufeff?---[ \t]*(?:\r\n|\n|$)", text)
    if not opening:
        return "", False, text, "", True
    closing = re.search(r"^(?:---|\.\.\.)[ \t]*(?:\r?\n|$)", text[opening.end():], re.M)
    if closing is None:
        return text[opening.end():], True, "", "", False
    start, end = opening.end() + closing.start(), opening.end() + closing.end()
    return text[opening.end():start], True, text[end:], text[:end], True


def ownership_read_only_reason(info):
    uid = os.geteuid()
    if uid == 0 or (info.st_uid == uid and info.st_gid in {os.getegid(), *os.getgroups()}):
        return ""
    return "This note is read-only: Logger cannot preserve its ownership. The writer must own the file and belong to its group."


def writable_note(note, info):
    return not ownership_read_only_reason(info) and bool(info.st_mode & 0o222) and os.access(note, os.W_OK) and os.access(note.parent, os.W_OK | os.X_OK)


def note_detail(root, name, view=False):
    note = locate(root, name)
    if note.suffix.lower() != ".md":
        raise ValueError("Choose a Markdown note.")
    with note_stream(root, name) as stream:
        content, info = stream.read() if view else stream.read(1024 * 1024 + 1), os.fstat(stream.fileno())
    if not view and len(content) > 1024 * 1024:
        raise ValueError("Note must be under 1 MiB for promotion.")
    text = content.decode("utf-8")
    try:
        doc = Document(text)
    except ValueError:
        if not view:
            raise
        doc = None
    result = {"capture": doc.values.get("capture", "") if doc else None,
              "type": doc.values.get("type", "") if doc else "",
              "revision": revision(content, info), "body": doc.body if doc else text}
    if view:
        yaml, has_yaml, body, _, closed = raw_frontmatter(text)
        result.update(path=name, properties=doc.values if doc else {}, fallback=doc is None,
                      promotionSupported=doc is not None and len(content) <= 1024 * 1024,
                      yaml=yaml, hasYaml=has_yaml, body=body,
                      readOnlyReason=ownership_read_only_reason(info),
                      editable=closed and len(content) <= 1024 * 1024 and writable_note(note, info))
        # An absent capture is not a promotable empty-string capture.
        result["capture"] = doc.values.get("capture") if doc else None
    return result


class EditConflict(ValueError):
    pass


def edit_note(root, data):
    note = locate(root, data.get("note"))
    expected = data.get("revision")
    yaml, has_yaml, body = data.get("yaml"), data.get("hasYaml"), data.get("body")
    if note.suffix.lower() != ".md" or not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("Choose an existing Markdown note and its current revision.")
    if not isinstance(yaml, str) or not isinstance(body, str) or type(has_yaml) is not bool:
        raise ValueError("Supply YAML and body strings and a hasYaml boolean.")
    if (not has_yaml and yaml) or "\x00" in yaml + body or re.search(r"^(?:---|\.\.\.)[ \t]*\r?$", yaml, re.M):
        raise ValueError("YAML must exclude fences; note text cannot contain NUL.")
    with write_lock, directory_fd(root, note.parent.relative_to(root).as_posix()) as folder, note_stream(root, data["note"], "r+b") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        content = stream.read(1024 * 1024 + 1)
        info = os.fstat(stream.fileno())
        if expected != revision(content, info):
            raise EditConflict("This note changed. Reopen it before saving; your edit has not been applied.")
        text = content.decode("utf-8")
        old_yaml, old_has_yaml, _, header, closed = raw_frontmatter(text)
        ownership_reason = ownership_read_only_reason(info)
        if ownership_reason:
            raise PermissionError(ownership_reason)
        if not writable_note(note, info):
            raise PermissionError("This note or its folder is not writable.")
        if not closed or len(content) > 1024 * 1024:
            raise ValueError("This note is read-only: unclosed frontmatter or size over 1 MiB.")
        if has_yaml and old_has_yaml and yaml == old_yaml:
            # Preserve BOM, fence spelling, comments and even an EOF fence.
            rendered = header
            if body and not header.endswith("\n"):
                rendered += "\r\n" if "\r\n" in header else "\n"
            rendered += body
        elif has_yaml:
            newline = "\r\n" if "\r\n" in text else "\n"
            bom = "\ufeff" if text.startswith("\ufeff") else ""
            rendered = bom + "---" + newline + yaml + (newline if yaml and not yaml.endswith("\n") else "") + "---" + newline + body
        else:
            rendered = body
        encoded = rendered.encode("utf-8")
        if len(encoded) > 1024 * 1024 or raw_frontmatter(rendered)[1] != has_yaml:
            raise ValueError("Note must be under 1 MiB and match its frontmatter selection.")
        descriptor, temporary = tempfile.mkstemp(dir=f"/proc/self/fd/{folder}", prefix=".edit-")
        try:
            with os.fdopen(descriptor, "wb") as tmp:
                tmp.write(encoded)
                tmp.flush()
                os.fchown(tmp.fileno(), info.st_uid, info.st_gid)
                os.fchmod(tmp.fileno(), stat.S_IMODE(info.st_mode))
                os.fsync(tmp.fileno())
            with directory_fd(root, note.parent.relative_to(root).as_posix()) as current:
                before, after = os.fstat(folder), os.fstat(current)
                if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
                    raise EditConflict("The note folder changed. Reopen it.")
            with note_stream(root, data["note"]) as current:
                if revision(current.read(1024 * 1024 + 1), os.fstat(current.fileno())) != expected:
                    raise EditConflict("This note changed while saving. Reopen it.")
            os.replace(Path(temporary).name, note.name, src_dir_fd=folder, dst_dir_fd=folder)
            os.fsync(folder)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return note_detail(root, data["note"], view=True)


def promote(root, data, now):
    note = locate(root, data.get("note"))
    if note.suffix.lower() != ".md" or not isinstance(data.get("text"), str):
        raise ValueError("Choose a Markdown capture and enter its developed body.")
    template_name = data.get("template", "")
    template = locate(root, template_name) if template_name else None
    if template and (template.suffix.lower() != ".md" or not template.is_file()):
        raise ValueError("Choose a Markdown template or None.")
    with write_lock, directory_fd(root, note.parent.relative_to(root).as_posix()) as folder, note_stream(root, data["note"], "r+b") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        content = stream.read(1024 * 1024 + 1)
        info = os.fstat(stream.fileno())
        if len(content) > 1024 * 1024 or data.get("revision") != revision(content, info):
            raise ValueError("This capture changed. Reopen it before promoting; your edit has not been applied.")
        rendered = promote_note(content.decode("utf-8"), read_template(root, template_name) if template else "", data, now)
        descriptor, temporary = tempfile.mkstemp(dir=f"/proc/self/fd/{folder}", prefix=".promote-")
        try:
            with os.fdopen(descriptor, "wb") as tmp:
                tmp.write(rendered.encode("utf-8"))
                tmp.flush()
                os.fchown(tmp.fileno(), info.st_uid, info.st_gid)
                os.fchmod(tmp.fileno(), stat.S_IMODE(info.st_mode))
                os.fsync(tmp.fileno())
            if note_detail(root, data["note"])["revision"] != data["revision"]:
                raise ValueError("This capture changed while promoting. Reopen it.")
            os.replace(Path(temporary).name, note.name, src_dir_fd=folder, dst_dir_fd=folder)
            os.fsync(folder)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return note.relative_to(root).as_posix()


def save(root, data, now):
    if data.get("mode") == "promote":
        return promote(root, data, capture_time(data, now))
    body = data.get("text")
    configured = data.get("version") == 2
    now = capture_time(data, now)
    regular = data.get("mode") == "note"
    if not isinstance(body, str) or (not regular and not body.strip()):
        raise ValueError("Write something first.")
    folder = locate(root, data.get("folder", "") if configured else "Notes" if regular else data.get("folder"))
    if not folder.is_dir():
        raise ValueError("Choose an existing destination folder.")
    with write_lock:
        if data.get("mode") == "append":
            note = locate(root, data.get("note"))
            if note.parent != folder or note.suffix.lower() != ".md" or not note.is_file():
                raise ValueError("Choose an existing Markdown note in the destination folder.")
            with note_stream(root, data["note"], "ab+") as f:
                length = f.seek(0, os.SEEK_END)
                f.seek(max(0, length - 2))
                ending = f.read()
                separator = b"" if not length or ending == b"\n\n" else (b"\n" if ending.endswith(b"\n") else b"\n\n")
                f.write(separator + (body + "\n").encode())
                f.flush()
                os.fsync(f.fileno())
            return note.relative_to(root).as_posix()
        if not regular and data.get("mode") != "new":
            raise ValueError("Choose a capture mode.")
        template_name = data.get("template", "") if configured else "Templates/Reg_Note_Template.md" if regular else data.get("template")
        if configured and not template_name:
            rendered = "# {{VALUE}}\n" if regular else "{{VALUE}}\n"
        else:
            template = locate(root, template_name)
            if template.suffix.lower() != ".md" or not template.is_file():
                raise ValueError("Choose an existing Markdown template.")
            rendered = CREATED.sub(lambda _: now.isoformat(timespec="seconds"), read_template(root, template_name))
        if configured:
            rendered = new_note(rendered, data, now)
        elif regular:
            title = data.get("title")
            if not isinstance(title, str) or not title.strip() or len(title.splitlines()) != 1:
                raise ValueError("Enter a single-line note title.")
            title = title.strip()
            rendered = re.sub(r'"{{VALUE}}"|{{VALUE}}', lambda m: json.dumps(title, ensure_ascii=False)
                              if m[0].startswith('"') else title, rendered)
            if body.strip():
                rendered = rendered.rstrip() + "\n\n" + body
        elif VALUE.search(rendered):
            rendered = VALUE.sub(lambda _: body, rendered)
        else:
            rendered = rendered.rstrip() + "\n\n" + body
        stem = filename(data.get("filename", DEFAULT_FILENAME), now) if configured else f"{now:%Y-%m-%d-%H}_{now.minute}_{now.second}"
        # Publish the complete note exclusively, including when two captures share a second.
        with directory_fd(root, folder.relative_to(root).as_posix()) as descriptor, tempfile.NamedTemporaryFile(
                dir=f"/proc/self/fd/{descriptor}", prefix=".capture-", mode="w", encoding="utf-8") as tmp:
            tmp.write(rendered if rendered.endswith("\n") else rendered + "\n")
            tmp.flush()
            os.fsync(tmp.fileno())
            counter = 1
            while True:
                suffix = "" if counter == 1 else f"-{counter}"
                note = folder / f"{stem}{suffix}.md"
                try:
                    os.link(Path(tmp.name).name, note.name, src_dir_fd=descriptor, dst_dir_fd=descriptor, follow_symlinks=False)
                    os.fsync(descriptor)
                    return note.relative_to(root).as_posix()
                except FileExistsError:
                    counter += 1


# A reservation survives a lost response or a server restart. An interrupted
# filesystem write needs human review before another submission is safe.
receipt_lock = threading.Lock()


@contextmanager
def trusted_receipt_parent(path):
    """SQLite resolves paths itself: every ancestor must prevent substitution."""
    descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
            info = os.fstat(descriptor)
            # A singleton personal group is not a shared-writer boundary.
            group_shared = False
            if info.st_mode & 0o020:
                user = pwd.getpwuid(os.geteuid()).pw_name
                group_shared = (info.st_gid != os.getegid() or
                                any("acl" in name.lower() for name in os.listxattr(descriptor)) or
                                any(member != user for member in grp.getgrgid(info.st_gid).gr_mem) or
                                any(entry.pw_uid != os.geteuid() and entry.pw_gid == info.st_gid
                                    for entry in pwd.getpwall()))
            if info.st_uid not in {0, os.geteuid()} or info.st_mode & 0o002 or group_shared:
                raise ValueError("Receipt storage requires a private app-owned location.")
        yield descriptor
    finally:
        os.close(descriptor)


def import_legacy_receipts(folder, private, db):
    name = ".logger-receipts.sqlite3"
    try:
        descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except FileNotFoundError:
        return
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Legacy receipts must be a regular file without links.")
        fcntl.lockf(source, fcntl.LOCK_SH | fcntl.LOCK_NB)
        def check_sidecars():
            for suffix in ("-journal", "-wal", "-shm"):
                try:
                    os.stat(name + suffix, dir_fd=folder, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                raise ValueError("Legacy receipt sidecars require recovery before saving.")
        check_sidecars()
        with tempfile.NamedTemporaryFile(dir=f"/proc/self/fd/{private}", prefix="legacy-") as snapshot:
            while chunk := source.read(1024 * 1024):
                snapshot.write(chunk)
            snapshot.flush()
            check_sidecars()
            with closing(sqlite3.connect(f"file:{snapshot.name}?mode=ro&immutable=1", uri=True)) as old:
                columns = {row[1] for row in old.execute("PRAGMA table_info(receipts)")}
                if columns:
                    fingerprint = "fingerprint" if "fingerprint" in columns else "NULL"
                    with db:
                        db.executemany("INSERT OR IGNORE INTO receipts VALUES (?, ?, ?)",
                                       old.execute(f"SELECT id, path, {fingerprint} FROM receipts"))


@contextmanager
def receipt_database(root):
    # Keep retry identity stable when vault or ancestor permissions change.
    parent = Path.home()
    name = hashlib.sha256(str(root.resolve(strict=True)).encode()).hexdigest() + ".sqlite3"
    with trusted_receipt_parent(parent) as owner, directory_fd(root) as folder:
        try:
            os.mkdir(".logger-receipts", 0o700, dir_fd=owner)
        except FileExistsError:
            pass
        private = os.open(".logger-receipts", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=owner)
        try:
            info = os.fstat(private)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise ValueError("Receipt directory must be app-owned with mode 0700.")
            for suffix in ("", "-journal", "-wal", "-shm"):
                try:
                    info = os.stat(name + suffix, dir_fd=private, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                        info.st_uid != os.geteuid() or info.st_mode & 0o022):
                    raise ValueError("Receipt files must be app-owned regular files without links.")
            descriptor = os.open(name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=private)
            os.close(descriptor)
            with closing(sqlite3.connect(f"/proc/self/fd/{private}/{name}")) as db:
                db.execute("CREATE TABLE IF NOT EXISTS receipts (id TEXT PRIMARY KEY, path TEXT, fingerprint TEXT)")
                import_legacy_receipts(folder, private, db)
                yield db
        finally:
            os.close(private)


def capture(root, data, now):
    if "id" not in data:
        return save(root, data, now)
    capture_id = str(UUID(str(data["id"])))
    fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    with receipt_lock, receipt_database(root) as db:
        db.execute("CREATE TABLE IF NOT EXISTS receipts (id TEXT PRIMARY KEY, path TEXT)")
        if "fingerprint" not in {column[1] for column in db.execute("PRAGMA table_info(receipts)")}:
            db.execute("ALTER TABLE receipts ADD COLUMN fingerprint TEXT")
        with db:
            reserved = db.execute("INSERT OR IGNORE INTO receipts (id, path, fingerprint) VALUES (?, NULL, ?)", (capture_id, fingerprint))
        if not reserved.rowcount:
            path, previous = db.execute("SELECT path, fingerprint FROM receipts WHERE id = ?", (capture_id,)).fetchone()
            if previous and previous != fingerprint:
                raise ValueError("This request ID already belongs to a different capture. Recover it before retrying.")
            if path is None:
                raise ValueError("Save interrupted. Check your vault before resubmitting this capture.")
            return path
        try:
            path = save(root, data, now)
        except ValueError:
            with db:
                db.execute("DELETE FROM receipts WHERE id = ?", (capture_id,))
            raise
        with db:
            db.execute("UPDATE receipts SET path = ? WHERE id = ?", (path, capture_id))
        return path


def edit_origin(value):
    """Accept an exact serialized HTTPS origin, never a URL or pattern."""
    try:
        if not re.fullmatch(r"https://(?:[a-z0-9.-]+|\[[0-9a-f:]+\])(?::[0-9]{1,5})?", value):
            raise ValueError
        parsed = urlsplit(value)
        host = parsed.hostname
        if ":" in host:
            ipaddress.IPv6Address(host)
        elif not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.split(".")):
            raise ValueError
        if len(host) > 253 or (parsed.port is not None and not 0 < parsed.port < 65536):
            raise ValueError
    except (ValueError, TypeError):
        raise argparse.ArgumentTypeError("Use an exact HTTPS origin without credentials, path, query, fragment or wildcard.") from None
    return value


class Handler(BaseHTTPRequestHandler):
    def parse_request(self):
        if not super().parse_request():
            return False
        authority = self.headers.get("Host", "")
        try:
            parsed = urlsplit("http://" + authority)
            host = parsed.hostname or ""
            valid = (parsed.netloc == authority and parsed.username is None and parsed.password is None and
                     not parsed.path and not parsed.query and not parsed.fragment and
                     (parsed.port is None or 0 < parsed.port < 65536))
        except ValueError:
            valid = False
            host = ""
        if len(self.headers.get_all("Host", [])) != 1 or not valid or (host not in {"localhost", "127.0.0.1", "::1"}
                and "https://" + authority not in getattr(self.server, "proxy_origins", ())):
            self.reply(403, {"error": "Use localhost or a configured HTTPS address."})
            return False
        return True

    def local_selection(self):
        authority = self.headers.get("Host", "")
        parsed = urlsplit("http://" + authority)
        try:
            peer = ipaddress.ip_address(self.client_address[0]).is_loopback
        except (ValueError, AttributeError):
            peer = False
        return (peer and parsed.hostname in {"localhost", "127.0.0.1", "::1"} and
                (parsed.port or 80) == self.server.server_port and
                not any(key.lower() in {"forwarded", "via"} or key.lower().startswith("x-forwarded-") for key in self.headers) and
                self.headers.get("Origin", "http://" + authority) == "http://" + authority and
                (self.command != "POST" or self.headers.get("Origin") == "http://" + authority) and
                self.headers.get("Sec-Fetch-Site", "same-origin") in {"same-origin", "none"} and
                self.headers.get("X-Capture") == "1")

    def root_for(self, name=None):
        if name is None or name == str(self.server.vault):
            return self.server.vault
        if not self.local_selection():
            raise PermissionError("Folder selection is available only through direct localhost.")
        return selected_vault(self.server, name)

    def reply(self, status, content, kind="application/json"):
        if kind == "application/json":
            content = json.dumps(content).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        target = urlsplit(self.path)
        query = parse_qs(target.query, keep_blank_values=True)
        if target.path == "/api/context":
            local = self.local_selection()
            self.reply(200, {"vault": str(self.server.vault), "chooser": local and bool(
                getattr(self.server, "allow_roots", []) or getattr(self.server, "local_chooser", False))})
            return
        if target.path == "/api/roots":
            if not self.local_selection():
                self.reply(403, {"error": "Folder selection requires direct same-origin localhost."})
                return
            try:
                roots = getattr(self.server, "allow_roots", [])
                name = query.get("path", [""])[0]
                if not name:
                    self.reply(200, {"roots": [str(root) for root in roots] or
                        (["/"] if getattr(self.server, "local_chooser", False) else [str(self.server.vault)])})
                else:
                    path = selected_vault(self.server, name)
                    with directory_fd(path) as descriptor:
                        folders = sorted(child.name for child in Path(f"/proc/self/fd/{descriptor}").iterdir()
                            if not child.name.startswith(".") and not child.is_symlink() and child.is_dir())
                    self.reply(200, {"path": str(path), "folders": folders})
            except (ValueError, OSError) as e:
                self.reply(400, {"error": str(e)})
            return
        if target.path == "/api/browse":
            try:
                folder = query.get("folder", [""])[0]
                self.reply(200, browse(self.root_for(query.get("vault", [None])[0]), folder,
                    query.get("titles") == ["1"], query.get("type", [""])[0]))
            except PermissionError as e:
                self.reply(403, {"error": str(e)})
            except (ValueError, OSError) as e:
                self.reply(400, {"error": str(e)})
            return
        if target.path == "/api/note":
            try:
                self.reply(200, note_detail(self.root_for(query.get("vault", [None])[0]), query.get("note", [""])[0],
                    view=query.get("view") == ["1"]))
            except PermissionError as e:
                self.reply(403, {"error": str(e)})
            except (ValueError, OSError) as e:
                self.reply(400, {"error": str(e)})
            return
        name = target.path[1:] or "index.html"
        asset = (WEB / name).resolve()
        if name not in ASSETS or not asset.is_relative_to(WEB.resolve()) or not asset.is_file():
            self.reply(404, {"error": "Page missing."})
            return
        self.reply(200, asset.read_bytes(), ASSETS[name])

    def do_POST(self):
        if self.path not in {"/api/capture", "/api/vault", "/api/edit"}:
            self.reply(404, {"error": "Unknown endpoint."})
            return
        if self.path == "/api/edit" and (any(len(self.headers.get_all(key, [])) != 1 for key in
                ("Origin", "X-Capture", "Content-Type", "Content-Length")) or
                len(self.headers.get_all("Sec-Fetch-Site", [])) > 1 or
                self.headers.get_all("Transfer-Encoding", [])):
            self.reply(403, {"error": "Editing requires unambiguous request headers."})
            return
        if self.headers.get("X-Capture") != "1" or self.headers.get_content_type() != "application/json":
            self.reply(403, {"error": "Use the capture form."})
            return
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 1024 * 1024:
                raise ValueError("Capture must be under 1 MiB.")
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("Invalid capture.")
            if self.path == "/api/edit":
                authority = self.headers.get("Host", "")
                scheme = "https://" if "https://" + authority in getattr(self.server, "proxy_origins", ()) else "http://"
                configured_origin = (self.headers.get("Origin") in getattr(self.server, "edit_origins", []) and
                                     data.get("vault") == str(self.server.vault))
                if ((self.headers.get("Origin") != scheme + authority and not configured_origin) or
                        self.headers.get("Sec-Fetch-Site", "same-origin") not in {"same-origin", "none"}):
                    raise PermissionError("Editing requires a same-origin request.")
                if not isinstance(data.get("vault"), str) or not Path(data["vault"]).is_absolute():
                    raise ValueError("This edit has no bound vault. Reopen the note.")
                self.reply(200, edit_note(self.root_for(data["vault"]), data))
                return
            if self.path == "/api/vault":
                if not self.local_selection() or self.headers.get("Origin") != "http://" + self.headers.get("Host", ""):
                    raise PermissionError("Folder selection requires direct same-origin localhost.")
                self.reply(200, {"vault": str(selected_vault(self.server, data.get("path")))})
                return
            if data.get("version") == 2 and (not isinstance(data.get("vault"), str) or not Path(data["vault"]).is_absolute()):
                raise ValueError("This capture has no bound vault. Reconnect and recover it before retrying.")
            binding = self.headers.get("X-Logger-Vault")
            if not data.get("vault") and binding and unquote(binding) != str(self.server.vault):
                raise ValueError("The configured vault changed. Restore the original vault before syncing this older capture.")
            path = capture(self.root_for(data.get("vault")), data, datetime.now())
            self.reply(200, {"path": path})
        except EditConflict as e:
            self.reply(409, {"error": str(e)})
        except PermissionError as e:
            self.reply(403, {"error": str(e)})
        except sqlite3.Error as e:
            self.reply(503, {"error": str(e)})
        except (ValueError, OSError) as e:
            self.reply(400, {"error": str(e)})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault", type=Path, help="Existing notes folder. Omit to prompt and open a browser.")
    parser.add_argument("--open", action="store_true", help="Open the local URL in your default browser.")
    parser.add_argument("--proxy-origin", type=edit_origin, action="append", default=[],
                        help="Accept an exact HTTPS origin for a proxy that preserves Host (repeatable).")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--local-chooser", action="store_true", help="Allow arbitrary folder selection through direct localhost only.")
    parser.add_argument("--allow-root", type=Path, action="append", default=[], help="Restrict the local chooser to this root (repeatable).")
    parser.add_argument("--edit-origin", type=edit_origin, action="append", default=[], help="Allow this exact HTTPS origin to edit the configured vault (repeatable).")
    args = parser.parse_args()
    if args.vault is None:
        try:
            folder = input("Existing notes folder (path): ").strip()
        except (KeyboardInterrupt, EOFError):
            parser.error("Provide an existing notes folder with --vault.")
        if not folder:
            parser.error("A notes folder is required.")
        args.vault = Path(folder)
        args.open = True
    try:
        vault = args.vault.expanduser().resolve()
    except (OSError, RuntimeError) as error:
        parser.error(str(error))
    if not vault.is_dir():
        parser.error(f"Vault directory missing: {vault}")
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.vault = vault
    server.proxy_origins = args.proxy_origin
    server.edit_origins = args.edit_origin
    server.allow_roots = [root.expanduser().resolve(strict=True) for root in args.allow_root]
    if not all(root.is_dir() for root in server.allow_roots):
        parser.error("Every allowed root must be an existing directory.")
    server.local_chooser = args.local_chooser
    url = f"http://127.0.0.1:{server.server_port}"
    print(f"Logger at {url} using {vault}", flush=True)
    with server:
        if args.open:
            threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
