#!/usr/bin/env python3
"""CherryTree MCP Server — read/write CherryTree .ctd (XML) files.

READS use lxml for proper XML querying (safe, no write-back).
WRITES use raw string manipulation to avoid \r normalization that
corrupts char_offsets in untouched nodes (lxml/ET strip \r on write).
"""

import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Optional

from lxml import etree
from mcp.server import MCPServer

CTD_FILE = os.environ.get("CHERRYTREE_FILE", "")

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
    return [n for n in root.iter("node") if low in n.get("name", "").lower()]


def _plain_text(node):
    return "".join(c.text or "" for c in node if c.tag == "rich_text")


def _child_nodes(node):
    return [c for c in node if c.tag == "node"]


def _node_path(node, root):
    parent_map = {}
    for p in root.iter():
        for c in p:
            if c.tag == "node":
                parent_map[c] = p
    parts = [node.get("name", "")]
    cur = node
    while cur in parent_map and parent_map[cur].tag == "node":
        cur = parent_map[cur]
        parts.insert(0, cur.get("name", ""))
    return " / ".join(parts)


def _summary(node, root, path=False):
    text = _plain_text(node)
    d = {
        "id": int(node.get("unique_id", "0")),
        "name": node.get("name", ""),
        "children_count": len(_child_nodes(node)),
        "text_length": len(text),
        "tags": node.get("tags", ""),
        "is_bold": node.get("is_bold") == "1",
        "readonly": node.get("readonly") == "1",
        "icon_id": int(node.get("custom_icon_id", "0")),
        "foreground": node.get("foreground", ""),
        "ts_creation": int(node.get("ts_creation", "0")),
        "ts_lastsave": int(node.get("ts_lastsave", "0")),
    }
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

def _file_mtime() -> float:
    return os.path.getmtime(CTD_FILE)


def _read_raw() -> str:
    with open(CTD_FILE, "r", encoding="utf-8") as f:
        return f.read()


def _write_raw(old_raw: str, new_raw: str, target_uid: str | None = None) -> str:
    """Write new_raw to disk with backup + byte-by-byte audit + node identification."""
    path = Path(CTD_FILE)
    bak_dir = path.parent / ".cherrytree-backups"
    bak_dir.mkdir(exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    bak_path = bak_dir / f"{path.stem}_{ts}{path.suffix}"
    shutil.copy2(path, bak_path)
    old_backups = sorted(bak_dir.glob(f"{path.stem}_*{path.suffix}"))
    for old_bak in old_backups[:-10]:
        old_bak.unlink()
    with open(path, "w", encoding="utf-8") as f:
        f.write(new_raw)

    lines = []

    # 1. Read both from disk — fully independent verification
    with open(bak_path, "r", encoding="utf-8") as f:
        bak = f.read()
    with open(path, "r", encoding="utf-8") as f:
        disk = f.read()

    readback_ok = disk == new_raw
    lines.append(f"[AUDIT] readback {len(disk):,} bytes: {'OK' if readback_ok else 'MISMATCH!'}")
    if not readback_ok:
        return "\n".join(lines)

    delta = len(disk) - len(bak)
    lines.append(f"  delta: {delta:+d} bytes ({len(bak):,} -> {len(disk):,})")

    # 2. Fast byte-by-byte: find change boundaries (single pass, O(N))
    min_len = min(len(bak), len(disk))
    first_diff = 0
    while first_diff < min_len and bak[first_diff] == disk[first_diff]:
        first_diff += 1

    if first_diff == min_len and len(bak) == len(disk):
        lines.append("  no differences (identical files)")
        return "\n".join(lines)

    oi, ni = len(bak) - 1, len(disk) - 1
    while oi >= first_diff and ni >= first_diff and bak[oi] == disk[ni]:
        oi -= 1
        ni -= 1
    bak_end, disk_end = oi + 1, ni + 1

    prefix_ok = bak[:first_diff] == disk[:first_diff]
    suffix_ok = bak[bak_end:] == disk[disk_end:]

    lines.append(f"  change region: bak[{first_diff:,}:{bak_end:,}] -> disk[{first_diff:,}:{disk_end:,}]")
    lines.append(f"  prefix ({first_diff:,} bytes): {'OK' if prefix_ok else 'CORRUPTED!'}")
    lines.append(f"  suffix ({len(bak) - bak_end:,} bytes): {'OK' if suffix_ok else 'CORRUPTED!'}")

    # 3. Node-level verification (fast: only checks target node span)
    total_nodes_bak = len(re.findall(r'<node\s', bak))
    total_nodes_disk = len(re.findall(r'<node\s', disk))
    nodes_delta = total_nodes_disk - total_nodes_bak
    lines.append(f"  nodes: {total_nodes_bak} (backup) -> {total_nodes_disk} (disco) [{nodes_delta:+d}]")

    if target_uid:
        bak_span = _find_node_span(bak, target_uid)
        disk_span = _find_node_span(disk, target_uid)
        target_name = ""
        if disk_span:
            nm = re.search(r'name="([^"]*)"', disk[disk_span[0]:disk_span[0]+500])
            target_name = nm.group(1) if nm else ""
        elif bak_span:
            nm = re.search(r'name="([^"]*)"', bak[bak_span[0]:bak_span[0]+500])
            target_name = nm.group(1) if nm else ""

        if nodes_delta > 0 and not bak_span and disk_span:
            lines.append(f"  node adicionado: {target_uid} \"{target_name}\" (alvo)")
        elif nodes_delta < 0 and bak_span and not disk_span:
            lines.append(f"  node removido: {target_uid} \"{target_name}\" (alvo)")
        elif bak_span and disk_span:
            lines.append(f"  node alterado: {target_uid} \"{target_name}\" (alvo)")

        change_inside_target = False
        if bak_span and first_diff >= bak_span[0] and first_diff <= bak_span[1]:
            change_inside_target = True
        if disk_span and first_diff >= disk_span[0] and first_diff <= disk_span[1]:
            change_inside_target = True
        if not bak_span and disk_span:
            change_inside_target = True
        if bak_span and not disk_span:
            change_inside_target = True

        if not change_inside_target:
            lines.append(f"  WARNING: mudanca em offset {first_diff:,} esta fora do node alvo {target_uid}")
    else:
        lines.append("  mudanca fora de nodes (bookmarks/root)")

    if not prefix_ok or not suffix_ok:
        lines.append("  INTEGRITY FAILURE: bytes fora da regiao alvo diferem!")
    else:
        lines.append("  integridade: OK")

    # 4. XML validation + rollback on failure
    try:
        etree.fromstring(disk.encode("utf-8"))
        lines.append("  XML parse: OK")
    except etree.XMLSyntaxError as e:
        lines.append(f"  XML parse: FAILED — {e}")
        shutil.copy2(bak_path, path)
        lines.append("  ROLLBACK: backup restaurado automaticamente")

    return "\n".join(lines)


def _xml_attr(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _xml_text(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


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


def _verify_node_content(node_id: int, expected_fragment: str) -> str | None:
    """Post-write verification: confirm content landed in the correct node."""
    try:
        _, root = _get_tree()
        node = _find_by_id(root, node_id)
        if node is None:
            return f"POST-WRITE WARNING: node {node_id} not found in parsed tree"
        node_text = _plain_text(node)
        snippet = re.sub(r'<[^>]+>', '', expected_fragment)[:80]
        if snippet and snippet not in node_text:
            parent = None
            for p in root.iter("node"):
                for c in p:
                    if c.tag == "node" and int(c.get("unique_id", "0")) == node_id:
                        parent = p
                        break
            parent_info = ""
            if parent is not None:
                parent_text = _plain_text(parent)
                if snippet in parent_text:
                    parent_info = (f" Content found in PARENT node {parent.get('unique_id')} "
                                   f"(\"{parent.get('name', '')}\") instead!")
            return (f"POST-WRITE WARNING: content not found inside node {node_id} "
                    f"after write.{parent_info}")
    except Exception:
        pass
    return None


def _update_attr_in_tag(tag_str: str, attr_name: str, new_value: str) -> str:
    pat = re.compile(rf'{attr_name}="[^"]*"')
    repl = f'{attr_name}="{_xml_attr(new_value)}"'
    return pat.sub(lambda _: repl, tag_str, count=1)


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
        nodes = [n] if n else []
    elif node_name:
        nodes = _find_by_name(root, node_name)
    else:
        return "Provide node_id or node_name."
    if not nodes:
        return f"No node found (id={node_id}, name='{node_name}')."

    results = []
    for n in nodes[:10]:
        info = _summary(n, root, path=True)
        info["content"] = _plain_text(n)
        if include_formatting:
            segs = []
            for c in n:
                if c.tag == "rich_text":
                    seg = {"text": c.text or ""}
                    if c.attrib:
                        seg["formatting"] = dict(c.attrib)
                    segs.append(seg)
            info["rich_text_segments"] = segs
        if include_widgets:
            w = _widgets_info(n)
            if w:
                info["widgets"] = w
        children = _child_nodes(n)
        if children:
            info["children"] = [{"id": int(c.get("unique_id", "0")), "name": c.get("name", "")} for c in children]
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
        results.append(_summary(n, root, path=True) if n else {"id": bid, "error": "not found"})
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
        Confirmation message followed by byte-by-byte audit report:
        [AUDIT] readback, delta, change region, prefix/suffix integrity,
        node count, target node identification, XML parse result.
        On XML parse failure, backup is restored automatically (ROLLBACK).
    """
    raw = _read_raw()
    _, root = _get_tree()
    uid = _max_uid(root) + 1

    body = content_xml if content_xml else f"<rich_text>{_xml_text(content)}</rich_text>"
    node_xml = _build_node_xml(uid, name, body, tags, is_bold, foreground, custom_icon_id)

    pos, raw = _insert_point(raw, parent_id)
    if pos is None:
        return f"Parent node {parent_id} not found."
    raw = raw[:pos] + node_xml + "\n" + raw[pos:]
    audit = _write_raw(raw, raw, str(uid))
    dest = "root" if parent_id == 0 else f"node {parent_id}"
    return f"Created node '{name}' (ID {uid}) under {dest}.\n{audit}"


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
        Confirmation message followed by byte-by-byte audit report.
        On XML parse failure, backup is restored automatically (ROLLBACK).
    """
    raw = _read_raw()
    _, root = _get_tree()
    uid = _max_uid(root) + 1

    if content_xml:
        body = content_xml
    else:
        rt1 = f"<rich_text>{_xml_text(text_before)}</rich_text>"
        cb = _build_codebox_xml(len(text_before), code, syntax)
        rt2 = f"<rich_text>{_xml_text(text_after)}</rich_text>"
        body = f"{rt1}\n{cb}\n{rt2}"
    node_xml = _build_node_xml(uid, name, body, tags)

    pos, raw = _insert_point(raw, parent_id)
    if pos is None:
        return f"Parent node {parent_id} not found."
    raw = raw[:pos] + node_xml + "\n" + raw[pos:]
    audit = _write_raw(raw, raw, str(uid))
    return f"Created node '{name}' (ID {uid}) with {syntax} codebox.\n{audit}"


@mcp.tool()
def update_node_content(node_id: int, content: str = "", content_xml: str = "", append: bool = False) -> str:
    """Update content of a node.

    WARNING: With append=False this REPLACES all body content (text, codeboxes, images, tables).
    Use append=True to safely add content at the end.

    Returns:
        Confirmation message followed by byte-by-byte audit report.
        On XML parse failure, backup is restored automatically (ROLLBACK).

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
    mtime_before = _file_mtime()
    raw = _read_raw()

    if _file_mtime() != mtime_before:
        raw = _read_raw()
        mtime_before = _file_mtime()

    span = _find_node_span(raw, node_id)
    if span is None:
        return f"Node {node_id} not found."
    node_xml = raw[span[0] : span[1]]

    if 'readonly="1"' in node_xml[: node_xml.find(">")]:
        return f"Node {node_id} is read-only."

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

    if _file_mtime() != mtime_before:
        return (f"ABORTED: file was modified externally (likely CherryTree auto-save) "
                f"between read and write for node {node_id}. Please retry.")

    audit = _write_raw(old_raw, raw, str(node_id))

    verify = _verify_node_content(node_id, new_rt)
    if verify:
        audit += f"\n  {verify}"

    return f"{'Appended to' if append else 'Replaced content of'} node {node_id}.\n{audit}"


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
        Confirmation message followed by byte-by-byte audit report.
        On XML parse failure, backup is restored automatically (ROLLBACK).
    """
    _, root = _get_tree()
    node = _find_by_id(root, node_id)
    if node is None:
        return f"Node {node_id} not found."
    if node.get("readonly") == "1":
        return f"Node {node_id} is read-only."
    existing_len = len(_plain_text(node))

    raw = _read_raw()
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
        old_raw = raw
        raw = raw[: span[0]] + new_node + raw[span[1] :]
        raw = _touch_ts(raw, node_id)
        audit = _write_raw(old_raw, raw, str(node_id))
        return f"Appended raw XML to node {node_id}.\n{audit}"

    offset = existing_len + len(text_before)
    rt1 = f"<rich_text>{_xml_text(text_before)}</rich_text>"
    cb = _build_codebox_xml(offset, code, syntax)
    rt2 = f"<rich_text>{_xml_text(text_after)}</rich_text>"
    insert = f"{rt1}\n{cb}\n{rt2}\n"

    new_node = node_xml[:be] + insert + node_xml[be:]
    old_raw = raw
    raw = raw[: span[0]] + new_node + raw[span[1] :]
    raw = _touch_ts(raw, node_id)
    audit = _write_raw(old_raw, raw, str(node_id))
    return f"Appended {syntax} codebox to node {node_id}.\n{audit}"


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
        Confirmation message followed by byte-by-byte audit report.
        On XML parse failure, backup is restored automatically (ROLLBACK).
    """
    raw = _read_raw()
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
    audit = _write_raw(old_raw, raw, str(node_id))
    return f"Updated node {node_id}: {', '.join(changes)}.\n{audit}"


@mcp.tool()
def delete_node(node_id: int) -> str:
    """Delete a node and all its children.

    Args:
        node_id: Node ID.

    Returns:
        Confirmation message followed by byte-by-byte audit report.
        On XML parse failure, backup is restored automatically (ROLLBACK).
    """
    _, root = _get_tree()
    node = _find_by_id(root, node_id)
    name = node.get("name", "") if node is not None else ""
    n_children = (len(list(node.iter("node"))) - 1) if node is not None else 0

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
    raw = _update_bookmarks_raw(raw, node_id, "remove")
    audit = _write_raw(old_raw, raw, str(node_id))

    msg = f"Deleted node '{name}' (ID {node_id})"
    if n_children:
        msg += f" and {n_children} child(ren)"
    return msg + f".\n{audit}"


@mcp.tool()
def move_node(node_id: int, new_parent_id: int = 0) -> str:
    """Move a node under a different parent.

    Args:
        node_id: Node to move.
        new_parent_id: Destination parent (0 = top-level).

    Returns:
        Confirmation message followed by byte-by-byte audit report.
        On XML parse failure, backup is restored automatically (ROLLBACK).
    """
    _, root = _get_tree()
    node = _find_by_id(root, node_id)
    if node is None:
        return f"Node {node_id} not found."
    node_name = node.get("name", "")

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
    audit = _write_raw(old_raw, raw, str(node_id))

    dest = "root" if new_parent_id == 0 else f"node {new_parent_id}"
    return f"Moved '{node_name}' (ID {node_id}) to {dest}.\n{audit}"


@mcp.tool()
def add_bookmark(node_id: int) -> str:
    """Add a node to bookmarks.

    Args:
        node_id: Node ID.

    Returns:
        Confirmation message followed by byte-by-byte audit report.
        On XML parse failure, backup is restored automatically (ROLLBACK).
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
    audit = _write_raw(old_raw, raw)
    return f"Bookmarked '{node.get('name')}' (ID {node_id}).\n{audit}"


@mcp.tool()
def remove_bookmark(node_id: int) -> str:
    """Remove a node from bookmarks.

    Args:
        node_id: Node ID.

    Returns:
        Confirmation message followed by byte-by-byte audit report.
        On XML parse failure, backup is restored automatically (ROLLBACK).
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
    audit = _write_raw(old_raw, raw)
    return f"Removed node {node_id} from bookmarks.\n{audit}"


if __name__ == "__main__":
    mcp.run()
