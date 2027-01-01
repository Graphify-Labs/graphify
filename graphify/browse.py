"""Browse indexed members without reading paths from the host filesystem."""
from collections import Counter

from graphify.security import sanitize_label


def browse_members(members, path="", offset=0, limit=100):
    """List one level at a time. Match complete path components only."""
    prefix = path.replace(chr(92), "/").rstrip("/")
    if prefix == ".":
        prefix = ""
    folders = Counter()
    files = Counter()
    symbols = []
    for node_id, data in members:
        source = str(data.get("source_file") or "").replace(chr(92), "/")
        if source.startswith("/"):
            source = "/" + source.lstrip("/")
        if not source:
            source = "(no source)"
        if source == prefix:
            location = str(data.get("source_location") or "")
            label = str(data.get("label") or node_id)
            symbols.append((location, label, str(node_id)))
            continue
        if prefix and not source.startswith(prefix + "/"):
            continue
        tail = source[len(prefix) + 1:] if prefix else source
        if tail.startswith("/"):
            tail = tail[1:]
            name, sep, _ = tail.partition("/")
            name = "/" + name
        else:
            name, sep, _ = tail.partition("/")
        if sep:
            folders[prefix + "/" + name if prefix else name] += 1
        else:
            files[source] += 1

    entries = [f"dir   {name}/ ({count} nodes)" for name, count in sorted(folders.items())]
    entries.extend(f"file  {name} ({count} nodes)" for name, count in sorted(files.items()))
    entries.extend(f"node  {loc} {label} [{nid}]" for loc, label, nid in sorted(symbols))
    total = len(entries)
    page = entries[offset:offset + limit]
    lines = [f"{sanitize_label(prefix or '.')} | {total} entries | offset {offset}"]
    lines.extend(sanitize_label(line) for line in page)
    if offset + len(page) < total:
        lines.append(f"Next offset: {offset + len(page)}")
    return lines
