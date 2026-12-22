"""Small, deliberately limited, lossless Markdown property-block editing.

Not a YAML implementation: reject unsupported/ambiguous syntax before any write.
Templates are data; only the documented value/date tokens are substituted.
"""
import json
import re

VALUE = re.compile(r"{{VALUE(?::[^}]+)?}}")
CREATED = re.compile(r'<%\s*tp\.file\.creation_date\("YYYY-MM-DD\[T\]HH:mm:ss"\)\s*%>')


def scalar(text):
    text = text.strip()
    if not text:
        return None
    if CREATED.fullmatch(text) or VALUE.fullmatch(text):
        return text
    if text.startswith('"'):
        try:
            value = json.loads(text)
        except ValueError as error:
            raise ValueError("Unsupported quoted property; use a JSON-style double-quoted string.") from error
        if not isinstance(value, str):
            raise ValueError("Expected a property string.")
        return value
    if text.startswith("'"):
        if not re.fullmatch(r"'(?:[^']|'')*'", text):
            raise ValueError("Ambiguous single-quoted property.")
        return text[1:-1].replace("''", "'")
    if text.startswith("["):
        # Flat lists only, with unambiguous quoted or plain scalar entries.
        if not text.endswith("]"):
            raise ValueError("Unsupported property list.")
        inside = text[1:-1].strip()
        if not inside:
            return []
        tokens = re.findall(r'"(?:[^"\\]|\\.)*"|\'(?:[^\']|\'\')*\'|[^,]+', inside)
        if ",".join(tokens) != inside:
            raise ValueError("Ambiguous property list.")
        result = [scalar(token) for token in tokens]
        if any(isinstance(item, list) or item is None for item in result):
            raise ValueError("Only flat scalar lists are supported.")
        return result
    if (text[0] in "!&*|>{}@`%#-?:" or any(char in text for char in "[]{}\t") or
            ": " in text or " #" in text):
        raise ValueError("Unsupported YAML; use simple properties or edit this note in your editor.")
    if text.lower() in {"true", "false"}:
        return text.lower() == "true"
    if text.lower() in {"null", "~"}:
        return None
    return text


class Document:
    def __init__(self, text):
        self.fields = {}
        self.values = {}
        self.prefix = ""
        self.bom = "\ufeff" if text.startswith("\ufeff") else ""
        self.newline = "\r\n" if "\r\n" in text else "\n"
        self.body = text
        self.has_properties = False
        lines = text.splitlines(keepends=True)
        if not lines or lines[0].strip("\r\n\ufeff") != "---":
            return
        self.has_properties = True
        closing = next((i for i in range(1, len(lines)) if re.fullmatch(r"(?:---|\.\.\.)[ \t]*\r?\n?", lines[i])), None)
        if closing is None:
            raise ValueError("Unclosed property block; nothing was changed.")
        key = None
        sequence_allowed = False
        sequence_indent = None
        for line in lines[1:closing]:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                if key:
                    self.fields[key] += line
                else:
                    self.prefix += line
                continue
            match = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_-]*):(?:[ \t]*(.*))?\r?\n?", line)
            if match:
                key, value = match[1], match[2] or ""
                if key in self.fields:
                    raise ValueError("Duplicate property keys; nothing was changed.")
                self.fields[key] = line if line.endswith("\n") else line + self.newline
                self.values[key] = scalar(value)
                sequence_allowed = not value.strip()
                sequence_indent = None
            elif key and sequence_allowed and (item := re.fullmatch(r"( +)- +(.+?)\r?\n?", line)):
                if sequence_indent is not None and sequence_indent != len(item[1]):
                    raise ValueError("Nested or inconsistent property lists are unsupported.")
                sequence_indent = len(item[1])
                value = scalar(item[2])
                if isinstance(value, list) or value is None:
                    raise ValueError("Only flat scalar property lists are supported.")
                self.fields[key] += line
                if self.values[key] is None:
                    self.values[key] = []
                self.values[key].append(value)
            else:
                raise ValueError("Unsupported YAML structure; nothing was changed.")
        self.body = "".join(lines[closing + 1:])

    def set(self, key, value):
        # JSON escaping also protects YAML's additional Unicode line separators.
        self.fields[key] = key + ": " + json.dumps(value, ensure_ascii=True) + self.newline
        self.values[key] = value
        self.has_properties = True

    def type(self, value):
        self.fields["type"] = "type: " + value + self.newline
        self.values["type"] = value
        self.has_properties = True

    def render(self):
        if not self.has_properties:
            return self.body
        return self.bom + "---" + self.newline + self.prefix + "".join(self.fields.values()) + "---" + self.newline + self.body


def progression(data):
    stages = data.get("progression", [])
    if not isinstance(stages, list) or (stages and not 2 <= len(stages) <= 10) or any(
            not isinstance(stage, str) or not re.fullmatch(r"[A-Za-z][A-Za-z -]{0,39}", stage) for stage in stages):
        raise ValueError("Enter at least two progression names, separated by arrows.")
    if len(set(stage.lower() for stage in stages)) != len(stages):
        raise ValueError("Progression names must be distinct.")
    return stages


def title_value(data):
    title = data.get("title")
    if not isinstance(title, str) or not title.strip() or len(title.splitlines()) != 1 or any(ord(c) < 32 for c in title):
        raise ValueError("Enter a single-line note title.")
    return title.strip()


def render_template(text, value, now):
    doc = Document(text)
    for key, original in list(doc.values.items()):
        def replace(item):
            if isinstance(item, str):
                item = CREATED.sub(lambda _: now.isoformat(timespec="seconds"), item)
                return VALUE.sub(lambda _: value, item)
            return item
        changed = [replace(item) for item in original] if isinstance(original, list) else replace(original)
        if changed != original:
            doc.set(key, changed)
            if isinstance(original, str) and CREATED.fullmatch(original):
                doc.fields[key] = key + ": " + changed + doc.newline
    doc.body = CREATED.sub(lambda _: now.isoformat(timespec="seconds"), doc.body)
    doc.body = VALUE.sub(lambda _: value, doc.body)
    return doc


def new_note(text, data, now):
    regular = data["mode"] == "note"
    value = title_value(data) if regular else data["text"]
    doc = render_template(text, value, now)
    stages = progression(data)
    kind = stages[1 if regular else 0] if stages else doc.values.get("type")
    if kind:
        if not isinstance(kind, str) or not re.fullmatch(r"[A-Za-z][A-Za-z -]{0,39}", kind):
            raise ValueError("Unsupported note type.")
        doc.type(kind)
    if regular:
        doc.set("title", value)
        doc.set("aliases", [value])
        if not re.search(r"^#{1,6} +", doc.body, re.M):
            doc.body = "# " + value + "\n\n" + doc.body
        if data["text"].strip():
            doc.body = doc.body.rstrip() + "\n\n" + data["text"]
    elif stages or "capture" in doc.fields or str(kind).lower() == "lead":
        doc.set("capture", data["text"])
        if "dateCreated" not in doc.fields:
            doc.set("dateCreated", now.isoformat(timespec="seconds"))
        if not VALUE.search(Document(text).body):
            doc.body += ("\n" if doc.body.endswith("\n") else "\n\n" if doc.body else "") + data["text"]
    elif not VALUE.search(text):
        doc.body = doc.body.rstrip() + "\n\n" + data["text"]
    return doc.render()


def promote_note(original, template, data, now):
    if "bodyMode" in data and data["bodyMode"] != "replace":
        raise ValueError("Unsupported promotion body mode.")
    doc = Document(original)
    stages = progression(data)
    if not stages or str(doc.values.get("type", "")).lower() != stages[0].lower():
        raise ValueError("Only the first progression type can be promoted. Choose a current capture.")
    if not isinstance(doc.values.get("capture"), str):
        raise ValueError("This note has no supported capture property to preserve.")
    title = title_value(data)
    selected = render_template(template, title, now)
    for key, block in selected.fields.items():
        if key not in doc.fields:
            doc.fields[key] = block
            doc.values[key] = selected.values[key]
    doc.type(stages[1])
    doc.set("title", title)
    aliases = doc.values.get("aliases")
    if aliases is None:
        aliases = []
    if isinstance(aliases, str):
        aliases = [aliases]
    if not isinstance(aliases, list) or any(not isinstance(alias, str) for alias in aliases):
        raise ValueError("Aliases must be a string or a flat string list.")
    doc.set("aliases", list(dict.fromkeys([title, *aliases])))
    heading = selected.body.rstrip() or "# " + title
    if not re.search(r"^#{1,6} +", heading, re.M):
        heading = "# " + title + "\n\n" + heading
    addition = heading + ("\n\n" + data["text"] if data["text"].strip() else "") + "\n"
    # Unmarked older clients submitted additional text, not a replacement body.
    doc.body = addition + ("\n" + doc.body if doc.body and data.get("bodyMode") != "replace" else "")
    return doc.render()
