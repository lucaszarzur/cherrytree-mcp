#!/usr/bin/env python3
"""CherryTree MCP Server — read/write CherryTree .ctd (XML) files.

READS use lxml for proper XML querying (safe, no write-back).
WRITES edit the raw text, so nodes that are not touched keep their exact bytes.
Every write is backed up, verified node by node, and rolled back if anything
outside the target changed.
"""

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Optional

from lxml import etree
from mcp.server import MCPServer

CTD_FILE = os.environ.get("CHERRYTREE_FILE", "")
BACKUPS_TO_KEEP = 10
WIDGET_TAGS = ("codebox", "table", "encoded_png")

mcp = MCPServer(
    name="cherrytree",
    description="MCP server for CherryTree .ctd (XML) note-taking files. "
    "Supports reading, creating, updating, deleting, and searching nodes. "
    "Handles rich text, codeboxes, tables, images, anchors, and bookmarks.",
)


# ---------------------------------------------------------------------------
# READ helpers (lxml — safe for queries, never writes back)
# ---------------------------------------------------------------------------

def _get_tree() -> tuple[etree._ElementTree, etree._Element]:
    if not CTD_FILE:
        raise ValueError("CHERRYTREE_FILE env var not set.")
    parser = etree.XMLParser(remove_blank_text=False, strip_cdata=False)
    tree = etree.parse(CTD_FILE, parser)
    return tree, tree.getroot()


def _max_uid(root: etree._Element) -> int:
    return max(
        (int(n.get("unique_id", "0")) for n in root.iter("node")),
        default=0,
    )


def _find_by_id(root, uid):
    for n in root.iter("node"):
        if int(n.get("unique_id", "0")) == uid:
            return n
    return None


def _find_by_name(root, name):
    low = name.lower()
    return [n for n in root.iter("node") if low in _resolve_shared(root, n).get("name", "").lower()]


def _plain_text(node):
    return "".join(c.text or "" for c in node if c.tag == "rich_text")


def _content_length(node) -> int:
    """Length of a node's text buffer: every widget takes up one character."""
    return len(_plain_text(node)) + sum(1 for c in node if c.tag in WIDGET_TAGS)


def _master_id(node) -> int:
    """ID of the node that holds the content of a shared node (0 = not shared)."""
    return max(0, int(node.get("master_id") or 0))


def _resolve_shared(root, node):
    """A shared node has no name or content of its own: return the node that has them."""
    master = _find_by_id(root, _master_id(node)) if _master_id(node) else None
    return node if master is None else master


def _child_nodes(node):
    return [c for c in node if c.tag == "node"]


def _node_path(node, root):
    parent_map = {}
    for p in root.iter():
        for c in p:
            if c.tag == "node":
                parent_map[c] = p
    parts = [_resolve_shared(root, node).get("name", "")]
    cur = node
    while cur in parent_map and parent_map[cur].tag == "node":
        cur = parent_map[cur]
        parts.insert(0, _resolve_shared(root, cur).get("name", ""))
    return " / ".join(parts)


def _summary(node, root, path=False):
    src = _resolve_shared(root, node)
    text = _plain_text(src)
    d = {
        "id": int(node.get("unique_id", "0")),
        "name": src.get("name", ""),
        "children_count": len(_child_nodes(node)),
        "text_length": len(text),
        "tags": src.get("tags", ""),
        "is_bold": src.get("is_bold") == "1",
        "readonly": src.get("readonly") == "1",
        "icon_id": int(src.get("custom_icon_id", "0")),
        "foreground": src.get("foreground", ""),
        "ts_creation": int(src.get("ts_creation", "0")),
        "ts_lastsave": int(src.get("ts_lastsave", "0")),
    }
    if src is not node:
        d["shared_with"] = int(src.get("unique_id", "0"))
    if path:
        d["path"] = _node_path(node, root)
    return d


def _widgets_info(node):
    codeboxes, images, tables, anchors = [], [], [], []
    for c in node:
        if c.tag == "codebox":
            codeboxes.append({
                "char_offset": c.get("char_offset"),
                "syntax": c.get("syntax_highlighting", ""),
                "content": c.text or "",
                "width": c.get("frame_width"),
                "height": c.get("frame_height"),
            })
        elif c.tag == "encoded_png":
            anc = c.get("anchor")
            if anc:
                anchors.append({"char_offset": c.get("char_offset"), "name": anc})
            else:
                fn = c.get("filename", "")
                if fn == "__ct_special.tex":
                    images.append({"char_offset": c.get("char_offset"), "type": "latex", "content": c.text or ""})
                elif fn:
                    images.append({"char_offset": c.get("char_offset"), "type": "embedded_file", "filename": fn, "time": c.get("time", "0")})
                else:
                    images.append({"char_offset": c.get("char_offset"), "type": "image", "link": c.get("link", ""), "has_data": bool(c.text)})
        elif c.tag == "table":
            rows = []
            for r in c:
                if r.tag == "row":
                    rows.append([cell.text or "" for cell in r if cell.tag == "cell"])
            header = rows[-1] if rows else []
            data = rows[:-1] if rows else []
            tables.append({"char_offset": c.get("char_offset"), "header": header, "rows": data, "col_widths": c.get("col_widths", "")})
    return {k: v for k, v in {"codeboxes": codeboxes, "images": images, "tables": tables, "anchors": anchors}.items() if v}


def _resp(data):
    return json.dumps(data, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# WRITE helpers (raw string manipulation — preserves \r in untouched nodes)
# ---------------------------------------------------------------------------

def _read_raw() -> str:
    """Read the document as is: newline="" keeps every line ending untouched."""
    if not CTD_FILE:
        raise ValueError("CHERRYTREE_FILE env var not set.")
    with open(CTD_FILE, "r", encoding="utf-8", newline="") as f:
        return f.read()


def _backup(path: Path) -> Path:
    """Copy the document to .cherrytree-backups/ and drop the oldest copies."""
    bak_dir = path.parent / ".cherrytree-backups"
    bak_dir.mkdir(exist_ok=True)
    while True:
        now = time.time()
        ts = time.strftime("%Y%m%d_%H%M%S", time.localtime(now))
        bak_path = bak_dir / f"{path.stem}_{ts}_{int(now % 1 * 1_000_000):06d}{path.suffix}"
        if not bak_path.exists():
            break
    shutil.copy2(path, bak_path)

    # Match the timestamp too: "notes_*" alone would also match "notes_work_..."
    own = re.compile(rf"{re.escape(path.stem)}_\d{{8}}_\d{{6}}(_\d{{6}})?{re.escape(path.suffix)}")
    for old in sorted(p for p in bak_dir.iterdir() if own.fullmatch(p.name))[:-BACKUPS_TO_KEEP]:
        old.unlink(missing_ok=True)
    return bak_path


def _holds(path: Path, data: bytes) -> bool:
    """True if the file has exactly this content. CherryTree moves it away briefly while saving."""
    try:
        return path.read_bytes() == data
    except FileNotFoundError:
        return False


def _replace_file(path: Path, data: bytes, current: bytes) -> bool:
    """Write data atomically: a crash midway never leaves a truncated document.

    Returns False, writing nothing, if the file no longer holds `current`. That is
    checked last, after the slow part, so a save from CherryTree is not overwritten.
    """
    path = path.resolve()  # keep symlinks in place
    try:
        mode = path.stat().st_mode & 0o7777
    except FileNotFoundError:
        return False
    fd, tmp = tempfile.mkstemp(prefix=".cherrytree-mcp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if not _holds(path, current):
            Path(tmp).unlink()
            return False
        os.chmod(tmp, mode)
        os.replace(tmp, path)
        return True
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _node_fingerprints(root) -> dict[str, str]:
    """Hash each node on its own: attributes, parent and content, without its children."""
    out: dict[str, str] = {}
    for node in root.iter("node"):
        parent = node.getparent()
        h = hashlib.sha256(repr((sorted(node.attrib.items()), parent.get("unique_id"))).encode())
        for c in node:
            if c.tag != "node":
                h.update(etree.tostring(c, with_tail=False))
        uid = node.get("unique_id", "")
        out[uid] = out.get(uid, "") + h.hexdigest()
    return out


def _common_prefix_len(a: str, b: str) -> int:
    lo, hi = 0, min(len(a), len(b))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if a[lo:mid] == b[lo:mid]:
            lo = mid
        else:
            hi = mid - 1
    return lo


def _commit(message: str, old_raw: str, new_raw: str, expected: set[int]) -> str:
    """Back up, write, verify and report.

    expected: IDs of the only nodes allowed to change. If any other node differs
    afterwards, or the XML is invalid, the original is restored, unless another
    program has saved the file in the meantime: its version is never overwritten.
    """
    path = Path(CTD_FILE)
    old_bytes, new_bytes = old_raw.encode("utf-8"), new_raw.encode("utf-8")
    aborted = "ABORTED: the file was modified by another program during this operation. Nothing was written, please retry."
    if not _holds(path, old_bytes):
        return aborted
    try:
        bak_path = _backup(path)
    except FileNotFoundError:
        return aborted
    if not _replace_file(path, new_bytes, current=old_bytes):
        return aborted

    conflict = (
        "CONFLICT: the file on disk is not what was written, most likely because another program saved it "
        "right after this change. It was left as it is and this change may be missing: read the node again "
        f"before retrying. The version from before this change is in {bak_path.name}."
    )
    if not _holds(path, new_bytes):
        return conflict

    disk_bytes, bak_bytes = new_bytes, bak_path.read_bytes()
    problems = []
    lines = [f"[AUDIT] readback {len(disk_bytes):,} bytes: OK"]
    if bak_bytes != old_bytes:
        problems.append("the backup does not match the original document")
    lines.append(f"  size: {len(old_bytes):,} -> {len(new_bytes):,} bytes ({len(new_bytes) - len(old_bytes):+,})")

    start = _common_prefix_len(old_raw, new_raw)
    lines.append(f"  first change at character {start:,}")

    try:
        after = _node_fingerprints(etree.fromstring(disk_bytes))
        lines.append("  XML parse: OK")
    except etree.XMLSyntaxError as e:
        after = None
        lines.append(f"  XML parse: FAILED - {e}")
        problems.append("the result is not valid XML")

    if after is not None:
        before = _node_fingerprints(etree.fromstring(bak_bytes))
        added = sorted(after.keys() - before.keys(), key=int)
        removed = sorted(before.keys() - after.keys(), key=int)
        changed = sorted((u for u in before.keys() & after.keys() if before[u] != after[u]), key=int)
        lines.append(f"  nodes: {len(before):,} -> {len(after):,}")
        for label, uids in (("added", added), ("removed", removed), ("changed", changed)):
            if uids:
                more = f" and {len(uids) - 20} more" if len(uids) > 20 else ""
                lines.append(f"  {label}: {', '.join(uids[:20])}{more}")
        unexpected = [u for u in added + removed + changed if int(u) not in expected]
        if unexpected:
            lines.append(f"  untouched nodes: CHANGED ({', '.join(unexpected[:20])})")
            problems.append("nodes outside the target changed")
        else:
            intact = len(before.keys() & after.keys()) - len(changed)
            lines.append(f"  untouched nodes: {intact:,} verified, all identical")

    if problems:
        if not _replace_file(path, old_bytes, current=new_bytes):
            return conflict
        lines.append("  ROLLBACK: original document restored")
        return f"FAILED: {'; '.join(problems)}. No changes were kept.\n" + "\n".join(lines)
    lines.append(f"  backup: {bak_path.name}")
    return f"{message}\n" + "\n".join(lines)


def _xml_attr(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _lf(s: str) -> str:
    """XML parsers read \\r\\n as \\n, so convert first to keep offsets right."""
    return s.replace("\r\n", "\n").replace("\r", "\n")


def _xml_text(s: str) -> str:
    return _lf(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _find_node_span(raw: str, unique_id: int) -> Optional[tuple[int, int]]:
    """Return (start, end) of the full <node ...>...</node> block."""
    m = re.search(
        rf'<node\s+[^>]*?unique_id="{unique_id}"[^>]*?(/?)>',
        raw, re.DOTALL,
    )
    if not m:
        return None
    start = m.start()
    if m.group(1) == "/":
        return (start, m.end())

    depth = 1
    pos = m.end()
    open_re = re.compile(r"<node\s")
    close_tag = "</node>"
    while depth > 0:
        nxt_open = open_re.search(raw, pos)
        nxt_close = raw.find(close_tag, pos)
        if nxt_close == -1:
            return None
        if nxt_open and nxt_open.start() < nxt_close:
            tag_end = raw.find(">", nxt_open.start())
            if tag_end == -1:
                return None
            if raw[tag_end - 1] == "/":
                pos = tag_end + 1
            else:
                depth += 1
                pos = tag_end + 1
        else:
            depth -= 1
            if depth == 0:
                return (start, nxt_close + len(close_tag))
            pos = nxt_close + len(close_tag)
    return None


def _expand_self_closing_xml(node_xml: str) -> str:
    """If node_xml is a self-closing <node .../>, expand to <node ...>\n</node>."""
    m = re.match(r'(<node\s[^>]*?)/>\s*$', node_xml, re.DOTALL)
    if m:
        return m.group(1) + ">\n</node>"
    return node_xml


def _node_body_span(node_xml: str) -> tuple[int, int]:
    """(body_start, body_end) within node_xml — content area between
    opening tag and first child <node or closing </node>."""
    tag_end = node_xml.find(">")
    body_start = tag_end + 1
    child = re.search(r'<node\s+[^>]*?unique_id="\d+"', node_xml[body_start:])
    if child:
        body_end = body_start + child.start()
    else:
        close = node_xml.rfind("</node>")
        body_end = close if close >= 0 else len(node_xml)
    return (body_start, body_end)


def _content_edit_error(root, node_id: int) -> str | None:
    """Reason why a node's content cannot be edited, if any."""
    node = _find_by_id(root, node_id)
    if node is None:
        return f"Node {node_id} not found."
    if _master_id(node):
        return f"Node {node_id} is shared: its content lives in node {_master_id(node)}. Edit that node instead."
    if node.get("readonly") == "1":
        return f"Node {node_id} is read-only."
    return None


def _update_attr_in_tag(tag_str: str, attr_name: str, new_value: str) -> str:
    pat = re.compile(rf'(?<![\w-]){attr_name}="[^"]*"')
    repl = f'{attr_name}="{_xml_attr(new_value)}"'
    new_tag, found = pat.subn(lambda _: repl, tag_str, count=1)
    if not found:  # older documents may lack the attribute
        new_tag = re.sub(r"\s*/?>$", lambda m: f" {repl}{m.group(0).strip()}", tag_str)
    return new_tag


def _touch_ts(raw: str, unique_id: int) -> str:
    now = str(int(time.time()))
    pat = re.compile(
        rf'(<node\s+[^>]*?unique_id="{unique_id}"[^>]*?)ts_lastsave="[^"]*"',
        re.DOTALL,
    )
    return pat.sub(rf'\g<1>ts_lastsave="{now}"', raw, count=1)


def _update_bookmarks_raw(raw: str, node_id: int, action: str) -> str:
    bm = re.search(r'(<bookmarks\s+list=")([^"]*)(")', raw)
    if bm is None:
        if action == "add":
            ct_end = raw.find(">", raw.find("<cherrytree"))
            if ct_end >= 0:
                return raw[: ct_end + 1] + f'\n  <bookmarks list="{node_id}"/>' + raw[ct_end + 1 :]
        return raw
    ids = [x.strip() for x in bm.group(2).split(",") if x.strip()]
    sid = str(node_id)
    if action == "add":
        if sid in ids:
            return raw
        ids.append(sid)
    elif action == "remove":
        if sid not in ids:
            return raw
        ids.remove(sid)
    new_list = ",".join(ids)
    return raw[: bm.start(2)] + new_list + raw[bm.end(2) :]


def _build_node_xml(uid, name, body_xml, tags="", is_bold=False, foreground="", icon_id=0):
    now = str(int(time.time()))
    parts = [
        f'unique_id="{uid}"',
        'master_id="0"',
        f'name="{_xml_attr(name)}"',
        'prog_lang="custom-colors"',
        f'tags="{_xml_attr(tags)}"',
        'readonly="0"',
        'nosearch_me="0"',
        'nosearch_ch="0"',
        f'custom_icon_id="{icon_id}"',
        f'is_bold="{"1" if is_bold else "0"}"',
        f'foreground="{_xml_attr(foreground)}"',
        f'ts_creation="{now}"',
        f'ts_lastsave="{now}"',
    ]
    return f'<node {" ".join(parts)}>\n{body_xml}\n</node>'


def _build_codebox_xml(char_offset, code, syntax="sh"):
    h = max(40, min(685, 15 * (code.count("\n") + 1) + 25))
    parts = [
        f'char_offset="{char_offset}"',
        'justification="left"',
        'frame_width="700"',
        f'frame_height="{h}"',
        'width_in_pixels="1"',
        f'syntax_highlighting="{_xml_attr(syntax)}"',
        'highlight_brackets="1"',
        'show_line_numbers="0"',
    ]
    return f'<codebox {" ".join(parts)}>{_xml_text(code)}</codebox>'


def _expand_self_closing(raw: str, unique_id: int) -> str:
    """Convert a self-closing <node .../> to <node ...>\n</node> so children can be inserted."""
    m = re.search(
        rf'(<node\s+[^>]*?unique_id="{unique_id}"[^>]*?)/>', raw, re.DOTALL,
    )
    if m:
        raw = raw[: m.end() - 2] + ">\n</node>" + raw[m.end() :]
    return raw


def _insert_point(raw: str, parent_id: int) -> tuple[Optional[int], str]:
    """Where to insert a new child node in *raw*.  Returns (position, possibly-modified raw)."""
    if parent_id == 0:
        pos = raw.rfind("</cherrytree>")
        return (pos, raw) if pos >= 0 else (None, raw)
    span = _find_node_span(raw, parent_id)
    if span is None:
        return (None, raw)
    tag_end = raw.find("/>", span[0], span[1])
    if tag_end != -1 and tag_end + 2 == span[1]:
        raw = _expand_self_closing(raw, parent_id)
        span = _find_node_span(raw, parent_id)
        if span is None:
            return (None, raw)
    return (span[1] - len("</node>"), raw)


# ---------------------------------------------------------------------------
# MCP Tools — READ (lxml)
# ---------------------------------------------------------------------------

@mcp.tool()
def list_nodes(parent_id: int = 0, depth: int = 2, include_path: bool = False) -> str:
    """List nodes in the CherryTree tree.

    Args:
        parent_id: Parent node ID (0 = top-level).
        depth: Levels to descend.
        include_path: Include breadcrumb paths.
    """
    _, root = _get_tree()

    def _collect(par, d):
        if d > depth:
            return []
        out = []
        for c in _child_nodes(par):
            info = _summary(c, root, include_path)
            if d < depth:
                ch = _collect(c, d + 1)
                if ch:
                    info["children"] = ch
            out.append(info)
        return out

    parent = root if parent_id == 0 else _find_by_id(root, parent_id)
    if parent is None:
        return f"Node {parent_id} not found."
    return _resp(_collect(parent, 1))


@mcp.tool()
def read_node(node_id: int = 0, node_name: str = "", include_formatting: bool = False, include_widgets: bool = True) -> str:
    """Read content of a CherryTree node.

    Args:
        node_id: Node unique ID (preferred).
        node_name: Search by name (partial, case-insensitive).
        include_formatting: Return rich-text segment details.
        include_widgets: Return codebox/image/table/anchor details.
    """
    _, root = _get_tree()
    if node_id > 0:
        n = _find_by_id(root, node_id)
        nodes = [n] if n is not None else []
    elif node_name:
        nodes = _find_by_name(root, node_name)
    else:
        return "Provide node_id or node_name."
    if not nodes:
        return f"No node found (id={node_id}, name='{node_name}')."

    results = []
    for n in nodes[:10]:
        info = _summary(n, root, path=True)
        src = _resolve_shared(root, n)
        info["content"] = _plain_text(src)
        if include_formatting:
            segs = []
            for c in src:
                if c.tag == "rich_text":
                    seg = {"text": c.text or ""}
                    if c.attrib:
                        seg["formatting"] = dict(c.attrib)
                    segs.append(seg)
            info["rich_text_segments"] = segs
        if include_widgets:
            w = _widgets_info(src)
            if w:
                info["widgets"] = w
        children = _child_nodes(n)
        if children:
            info["children"] = [{"id": int(c.get("unique_id", "0")), "name": _resolve_shared(root, c).get("name", "")} for c in children]
        results.append(info)
    return _resp(results[0] if len(results) == 1 else results)


@mcp.tool()
def search_nodes(query: str, max_results: int = 20) -> str:
    """Full-text search across all nodes.

    Args:
        query: Search term (case-insensitive).
        max_results: Max results.
    """
    _, root = _get_tree()
    q = query.lower()
    results = []
    for node in root.iter("node"):
        name = node.get("name", "")
        content = _plain_text(node)
        tags = node.get("tags", "")
        cb_text = " ".join(c.text or "" for c in node if c.tag == "codebox")
        matched_in = []
        if q in name.lower(): matched_in.append("name")
        if q in content.lower(): matched_in.append("content")
        if q in tags.lower(): matched_in.append("tags")
        if q in cb_text.lower(): matched_in.append("codebox")
        if not matched_in:
            continue
        info = _summary(node, root, path=True)
        info["match_in"] = matched_in
        haystack = content if "content" in matched_in else cb_text
        idx = haystack.lower().find(q)
        if idx >= 0:
            s, e = max(0, idx - 60), min(len(haystack), idx + len(query) + 60)
            preview = haystack[s:e]
            if s > 0: preview = "..." + preview
            if e < len(haystack): preview += "..."
            info["preview"] = preview
        results.append(info)
        if len(results) >= max_results:
            break
    return _resp(results) if results else f"No results for '{query}'."


@mcp.tool()
def list_bookmarks() -> str:
    """List all bookmarked nodes."""
    _, root = _get_tree()
    bm = root.find("bookmarks")
    if bm is None or not bm.get("list", "").strip():
        return "No bookmarks."
    ids = [int(x.strip()) for x in bm.get("list", "").split(",") if x.strip()]
    results = []
    for bid in ids:
        n = _find_by_id(root, bid)
        results.append(_summary(n, root, path=True) if n is not None else {"id": bid, "error": "not found"})
    return _resp(results)


# ---------------------------------------------------------------------------
# MCP Tools — WRITE (raw string manipulation)
# ---------------------------------------------------------------------------

@mcp.tool()
def create_node(name: str, content: str = "", content_xml: str = "", parent_id: int = 0, tags: str = "", is_bold: bool = False, foreground: str = "", custom_icon_id: int = 0) -> str:
    """Create a new rich-text node.

    Args:
        name: Node title.
        content: Plain text body (ignored if content_xml is set).
        content_xml: Raw CherryTree XML body — supports full formatting:
            <rich_text> segments with attributes (weight="heavy", foreground="#RRRRGGGGBBBB",
            background, style="italic", underline="single", strikethrough="true",
            scale="h1"|"h2"|"h3"|"h4"|"h5"|"h6"|"small"|"sup"|"sub",
            family="monospace", justification="left"|"center"|"right"|"fill",
            link="webs URL"|"node UID"|"file BASE64"|"fold BASE64",
            indent="1"-"3"), <codebox> (char_offset, syntax_highlighting,
            frame_width, frame_height), <table> (char_offset, col_widths),
            <encoded_png> (char_offset, anchor for anchors, filename for
            embedded files). char_offset = position in concatenated plain text
            where widget is rendered; each widget occupies 1 char in the count.
        parent_id: Parent node ID (0 = top-level).
        tags: Space-separated tags.
        is_bold: Bold title.
        foreground: Title color hex (48-bit GTK: #RRRRGGGGBBBB).
        custom_icon_id: Icon ID.

    Returns:
        Confirmation message followed by an audit report:
        [AUDIT] readback, size, XML parse result, nodes added/removed/changed,
        and confirmation that every other node is identical.
        If verification fails, the original document is restored (ROLLBACK).
    """
    raw = _read_raw()
    _, root = _get_tree()
    uid = _max_uid(root) + 1

    body = content_xml if content_xml else f"<rich_text>{_xml_text(content)}</rich_text>"
    node_xml = _build_node_xml(uid, name, body, tags, is_bold, foreground, custom_icon_id)

    old_raw = raw
    pos, raw = _insert_point(raw, parent_id)
    if pos is None:
        return f"Parent node {parent_id} not found."
    raw = raw[:pos] + node_xml + "\n" + raw[pos:]
    dest = "root" if parent_id == 0 else f"node {parent_id}"
    return _commit(f"Created node '{name}' (ID {uid}) under {dest}.", old_raw, raw, {uid})


@mcp.tool()
def create_node_with_codebox(name: str, text_before: str = "", code: str = "", syntax: str = "sh", text_after: str = "", parent_id: int = 0, tags: str = "", content_xml: str = "") -> str:
    """Create a node with an embedded codebox.

    If content_xml is provided, it is used as the full body (text_before/code/text_after ignored).

    Args:
        name: Node title.
        text_before: Text before the codebox.
        code: Code content.
        syntax: Language (sh, python3, sql, java, etc.).
        text_after: Text after the codebox.
        parent_id: Parent node ID (0 = top-level).
        tags: Tags.
        content_xml: Raw CherryTree XML body (overrides other content params). See create_node docs.

    Returns:
        Confirmation message followed by an audit report.
        If verification fails, the original document is restored (ROLLBACK).
    """
    raw = _read_raw()
    _, root = _get_tree()
    uid = _max_uid(root) + 1

    if content_xml:
        body = content_xml
    else:
        rt1 = f"<rich_text>{_xml_text(text_before)}</rich_text>"
        cb = _build_codebox_xml(len(_lf(text_before)), code, syntax)
        rt2 = f"<rich_text>{_xml_text(text_after)}</rich_text>"
        body = f"{rt1}\n{cb}\n{rt2}"
    node_xml = _build_node_xml(uid, name, body, tags)

    old_raw = raw
    pos, raw = _insert_point(raw, parent_id)
    if pos is None:
        return f"Parent node {parent_id} not found."
    raw = raw[:pos] + node_xml + "\n" + raw[pos:]
    return _commit(f"Created node '{name}' (ID {uid}) with {syntax} codebox.", old_raw, raw, {uid})


@mcp.tool()
def update_node_content(node_id: int, content: str = "", content_xml: str = "", append: bool = False) -> str:
    """Update content of a node.

    WARNING: With append=False this REPLACES all body content (text, codeboxes, images, tables).
    Use append=True to safely add content at the end.

    Returns:
        Confirmation message followed by an audit report.
        If verification fails, the original document is restored (ROLLBACK).

    Args:
        node_id: Node ID.
        content: Plain text to set or append (ignored if content_xml is set).
        content_xml: Raw CherryTree XML body — supports full formatting.
            Accepts any combination of: <rich_text> segments with formatting
            attributes (weight="heavy" for bold, foreground="#RRRRGGGGBBBB",
            background, style="italic", underline="single", strikethrough="true",
            scale="h1"-"h6"|"small"|"sup"|"sub", family="monospace",
            justification, link="webs URL"|"node UID"|"file BASE64"|"fold BASE64",
            indent), <codebox> (char_offset, syntax_highlighting, frame_width,
            frame_height), <table> (char_offset, col_widths, with rows/cells),
            <encoded_png> (char_offset, anchor, filename, link).
            char_offset = position in concatenated plain text of all <rich_text>
            where the widget renders; each widget occupies exactly 1 char.
        append: True = append, False = replace.
    """
    raw = _read_raw()
    _, root = _get_tree()
    error = _content_edit_error(root, node_id)
    if error:
        return error
    span = _find_node_span(raw, node_id)
    if span is None:
        return f"Node {node_id} not found in raw."
    node_xml = raw[span[0] : span[1]]

    expanded = _expand_self_closing_xml(node_xml)
    if expanded != node_xml:
        node_xml = expanded

    bs, be = _node_body_span(node_xml)
    new_rt = content_xml if content_xml else f"<rich_text>{_xml_text(content)}</rich_text>"

    if append:
        new_node = node_xml[:be] + new_rt + "\n" + node_xml[be:]
    else:
        new_node = node_xml[:bs] + "\n" + new_rt + "\n" + node_xml[be:]

    old_raw = raw
    raw = raw[: span[0]] + new_node + raw[span[1] :]
    raw = _touch_ts(raw, node_id)

    verb = "Appended to" if append else "Replaced content of"
    return _commit(f"{verb} node {node_id}.", old_raw, raw, {node_id})


@mcp.tool()
def append_codebox_to_node(node_id: int, code: str = "", syntax: str = "sh", text_before: str = "\n", text_after: str = "\n", content_xml: str = "") -> str:
    """Append a codebox (or raw XML content) to an existing node.

    Args:
        node_id: Node ID.
        code: Code content (ignored if content_xml is set).
        syntax: Syntax language.
        text_before: Text before codebox (ignored if content_xml is set).
        text_after: Text after codebox (ignored if content_xml is set).
        content_xml: Raw CherryTree XML to append. See create_node docs for format.

    Returns:
        Confirmation message followed by an audit report.
        If verification fails, the original document is restored (ROLLBACK).
    """
    _, root = _get_tree()
    node = _find_by_id(root, node_id)
    error = _content_edit_error(root, node_id)
    if error:
        return error
    existing_len = _content_length(node)

    raw = _read_raw()
    old_raw = raw
    span = _find_node_span(raw, node_id)
    if span is None:
        return f"Node {node_id} not found in raw."
    node_xml = raw[span[0] : span[1]]

    expanded = _expand_self_closing_xml(node_xml)
    if expanded != node_xml:
        raw = raw[: span[0]] + expanded + raw[span[1] :]
        span = _find_node_span(raw, node_id)
        node_xml = expanded

    _, be = _node_body_span(node_xml)

    if content_xml:
        insert = content_xml + "\n"
        new_node = node_xml[:be] + insert + node_xml[be:]
        raw = raw[: span[0]] + new_node + raw[span[1] :]
        raw = _touch_ts(raw, node_id)
        return _commit(f"Appended raw XML to node {node_id}.", old_raw, raw, {node_id})

    offset = existing_len + len(_lf(text_before))
    rt1 = f"<rich_text>{_xml_text(text_before)}</rich_text>"
    cb = _build_codebox_xml(offset, code, syntax)
    rt2 = f"<rich_text>{_xml_text(text_after)}</rich_text>"
    insert = f"{rt1}\n{cb}\n{rt2}\n"

    new_node = node_xml[:be] + insert + node_xml[be:]
    raw = raw[: span[0]] + new_node + raw[span[1] :]
    raw = _touch_ts(raw, node_id)
    return _commit(f"Appended {syntax} codebox to node {node_id}.", old_raw, raw, {node_id})


@mcp.tool()
def update_node_properties(node_id: int, name: Optional[str] = None, tags: Optional[str] = None, is_bold: Optional[bool] = None, foreground: Optional[str] = None, custom_icon_id: Optional[int] = None, readonly: Optional[bool] = None) -> str:
    """Update node properties (name, tags, icon, etc.).

    Args:
        node_id: Node ID.
        name: New title.
        tags: New tags.
        is_bold: Bold title.
        foreground: Title color hex.
        custom_icon_id: Icon ID.
        readonly: Read-only flag.

    Returns:
        Confirmation message followed by an audit report.
        If verification fails, the original document is restored (ROLLBACK).
    """
    raw = _read_raw()
    _, root = _get_tree()
    node = _find_by_id(root, node_id)
    if node is not None and _master_id(node):
        return f"Node {node_id} is shared: its properties live in node {_master_id(node)}. Edit that node instead."
    span = _find_node_span(raw, node_id)
    if span is None:
        return f"Node {node_id} not found."
    node_xml = raw[span[0] : span[1]]
    tag_end = node_xml.find(">")
    tag_str = node_xml[: tag_end + 1]

    changes = []
    if name is not None:
        tag_str = _update_attr_in_tag(tag_str, "name", name)
        changes.append(f"name='{name}'")
    if tags is not None:
        tag_str = _update_attr_in_tag(tag_str, "tags", tags)
        changes.append(f"tags='{tags}'")
    if is_bold is not None:
        tag_str = _update_attr_in_tag(tag_str, "is_bold", "1" if is_bold else "0")
        changes.append(f"bold={is_bold}")
    if foreground is not None:
        tag_str = _update_attr_in_tag(tag_str, "foreground", foreground)
        changes.append(f"fg='{foreground}'")
    if custom_icon_id is not None:
        tag_str = _update_attr_in_tag(tag_str, "custom_icon_id", str(custom_icon_id))
        changes.append(f"icon={custom_icon_id}")
    if readonly is not None:
        tag_str = _update_attr_in_tag(tag_str, "readonly", "1" if readonly else "0")
        changes.append(f"readonly={readonly}")

    if not changes:
        return "No changes specified."

    tag_str = _update_attr_in_tag(tag_str, "ts_lastsave", str(int(time.time())))
    new_node = tag_str + node_xml[tag_end + 1 :]
    old_raw = raw
    raw = raw[: span[0]] + new_node + raw[span[1] :]
    return _commit(f"Updated node {node_id}: {', '.join(changes)}.", old_raw, raw, {node_id})


@mcp.tool()
def delete_node(node_id: int) -> str:
    """Delete a node and all its children.

    Args:
        node_id: Node ID.

    Returns:
        Confirmation message followed by an audit report.
        If verification fails, the original document is restored (ROLLBACK).
    """
    _, root = _get_tree()
    node = _find_by_id(root, node_id)
    if node is None:
        return f"Node {node_id} not found."
    name = _resolve_shared(root, node).get("name", "")
    doomed = {int(n.get("unique_id", "0")) for n in node.iter("node")}
    n_children = len(doomed) - 1
    orphans = [n.get("unique_id") for n in root.iter("node")
               if _master_id(n) in doomed and int(n.get("unique_id", "0")) not in doomed]
    if orphans:
        return (f"Node {node_id} was not deleted: it holds the content of shared node(s) "
                f"{', '.join(orphans)}. Delete those first.")

    raw = _read_raw()
    span = _find_node_span(raw, node_id)
    if span is None:
        return f"Node {node_id} not found."

    start = span[0]
    while start > 0 and raw[start - 1] in " \t":
        start -= 1
    if start > 0 and raw[start - 1] == "\n":
        start -= 1

    old_raw = raw
    raw = raw[:start] + raw[span[1] :]
    for uid in doomed:
        raw = _update_bookmarks_raw(raw, uid, "remove")

    msg = f"Deleted node '{name}' (ID {node_id})"
    if n_children:
        msg += f" and {n_children} child(ren)"
    return _commit(msg + ".", old_raw, raw, doomed)


@mcp.tool()
def move_node(node_id: int, new_parent_id: int = 0) -> str:
    """Move a node under a different parent.

    Args:
        node_id: Node to move.
        new_parent_id: Destination parent (0 = top-level).

    Returns:
        Confirmation message followed by an audit report.
        If verification fails, the original document is restored (ROLLBACK).
    """
    _, root = _get_tree()
    node = _find_by_id(root, node_id)
    if node is None:
        return f"Node {node_id} not found."
    node_name = _resolve_shared(root, node).get("name", "")

    if new_parent_id > 0:
        parent = _find_by_id(root, new_parent_id)
        if parent is None:
            return f"New parent {new_parent_id} not found."
        check = parent
        while check is not None and check.tag == "node":
            if int(check.get("unique_id", "0")) == node_id:
                return "Cannot move a node into itself or its descendants."
            check = check.getparent()

    raw = _read_raw()
    old_raw = raw
    span = _find_node_span(raw, node_id)
    if span is None:
        return f"Node {node_id} not found in raw."
    node_xml = raw[span[0] : span[1]]

    start = span[0]
    while start > 0 and raw[start - 1] in " \t":
        start -= 1
    if start > 0 and raw[start - 1] == "\n":
        start -= 1
    raw = raw[:start] + raw[span[1] :]

    pos, raw = _insert_point(raw, new_parent_id)
    if pos is None:
        return f"New parent {new_parent_id} not found after extraction."
    raw = raw[:pos] + "\n" + node_xml + "\n" + raw[pos:]
    raw = _touch_ts(raw, node_id)
    dest = "root" if new_parent_id == 0 else f"node {new_parent_id}"
    return _commit(f"Moved '{node_name}' (ID {node_id}) to {dest}.", old_raw, raw, {node_id})


@mcp.tool()
def add_bookmark(node_id: int) -> str:
    """Add a node to bookmarks.

    Args:
        node_id: Node ID.

    Returns:
        Confirmation message followed by an audit report.
        If verification fails, the original document is restored (ROLLBACK).
    """
    _, root = _get_tree()
    node = _find_by_id(root, node_id)
    if node is None:
        return f"Node {node_id} not found."
    bm = root.find("bookmarks")
    if bm is not None:
        ids = [x.strip() for x in bm.get("list", "").split(",") if x.strip()]
        if str(node_id) in ids:
            return f"Node {node_id} already bookmarked."

    raw = _read_raw()
    old_raw = raw
    raw = _update_bookmarks_raw(raw, node_id, "add")
    name = _resolve_shared(root, node).get("name", "")
    return _commit(f"Bookmarked '{name}' (ID {node_id}).", old_raw, raw, set())


@mcp.tool()
def remove_bookmark(node_id: int) -> str:
    """Remove a node from bookmarks.

    Args:
        node_id: Node ID.

    Returns:
        Confirmation message followed by an audit report.
        If verification fails, the original document is restored (ROLLBACK).
    """
    raw = _read_raw()
    bm = re.search(r'<bookmarks\s+list="([^"]*)"', raw)
    if bm is None:
        return "No bookmarks exist."
    ids = [x.strip() for x in bm.group(1).split(",") if x.strip()]
    if str(node_id) not in ids:
        return f"Node {node_id} is not bookmarked."

    old_raw = raw
    raw = _update_bookmarks_raw(raw, node_id, "remove")
    return _commit(f"Removed node {node_id} from bookmarks.", old_raw, raw, set())


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
