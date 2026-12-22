"""Every test runs on a throwaway document in a temporary folder."""

import importlib
import json
import re

import pytest

DOC = (
    '<?xml version="1.0" encoding="UTF-8"?>\n<cherrytree>\n  <bookmarks list="2,3"/>\n'
    '  <node unique_id="1" master_id="0" name="Alpha" tags="" readonly="0" ts_lastsave="1">\n'
    "    <rich_text>one\r\ntwo\rthree</rich_text>\n"
    '    <node unique_id="2" master_id="0" name="Beta" tags="" readonly="0" ts_lastsave="1">\n'
    "      <rich_text>beta text</rich_text>\n"
    '      <node unique_id="3" master_id="0" name="Gamma" tags="" readonly="0" ts_lastsave="1"/>\n'
    "    </node>\n  </node>\n"
    '  <node unique_id="4" master_id="0" name="Locked" tags="" readonly="1" ts_lastsave="1">\n'
    "    <rich_text>locked</rich_text>\n  </node>\n"
    '  <node unique_id="5" master_id="1"/>\n</cherrytree>\n'
).encode()


@pytest.fixture
def ct(tmp_path, monkeypatch):
    doc = tmp_path / "notes.ctd"
    doc.write_bytes(DOC)
    monkeypatch.setenv("CHERRYTREE_FILE", str(doc))
    import server

    server = importlib.reload(server)
    server.doc = doc
    server.backups = lambda: sorted((tmp_path / ".cherrytree-backups").glob("*"))
    return server


def test_every_write_reports_success(ct):
    results = [
        ct.create_node(name='Quotes " & <tags>', content="a < b & c", parent_id=3),
        ct.create_node_with_codebox(name="Code", text_before="x\r\n", code="print(1)", syntax="python3"),
        ct.update_node_content(2, content="new"),
        ct.update_node_content(2, content=" more", append=True),
        ct.append_codebox_to_node(2, code="ls"),
        ct.update_node_properties(2, name="Beta 2", tags="a b", is_bold=True, foreground="#ff0000"),
        ct.move_node(3, 0),
        ct.add_bookmark(1),
        ct.remove_bookmark(1),
        ct.delete_node(3),
    ]
    for r in results:
        assert "all identical" in r and "FAILED" not in r, r
    assert json.loads(ct.read_node(2))["name"] == "Beta 2"


def test_line_endings_of_other_nodes_survive(ct):
    ct.create_node(name="New", content="x")
    assert b"one\r\ntwo\rthree" in ct.doc.read_bytes()


def test_invalid_xml_is_rolled_back(ct):
    r = ct.update_node_content(2, content_xml="<rich_text>broken")
    assert r.startswith("FAILED") and "ROLLBACK" in r
    assert ct.doc.read_bytes() == DOC


def test_change_outside_the_target_is_rolled_back(ct):
    smuggled = '<rich_text>x</rich_text><node unique_id="99" name="Smuggled"/>'
    r = ct.update_node_content(2, content_xml=smuggled)
    assert r.startswith("FAILED") and "99" in r
    assert ct.doc.read_bytes() == DOC


def test_external_change_aborts_the_write(ct):
    stale = ct._read_raw()
    ct.doc.write_bytes(DOC + b"\n")
    assert ct._commit("x", stale, stale + " ", set()).startswith("ABORTED")
    assert ct.doc.read_bytes() == DOC + b"\n"


@pytest.mark.parametrize("moment", ["during the backup", "after the backup", "while CherryTree has the file moved away"])
def test_save_before_the_write_wins(ct, monkeypatch, moment):
    saved = DOC.replace(b"one", b"edited by the user")
    backup = ct._backup

    def interrupted(path):
        if moment == "during the backup":
            path.write_bytes(saved)
        result = backup(path)
        if moment == "after the backup":
            path.write_bytes(saved)
        elif moment != "during the backup":
            path.unlink()
        return result

    monkeypatch.setattr(ct, "_backup", interrupted)
    assert ct.update_node_content(2, content="x").startswith("ABORTED")
    if "moved" in moment:
        assert not ct.doc.exists()
    else:
        assert ct.doc.read_bytes() == saved
    assert not list(ct.doc.parent.glob(".cherrytree-mcp-*"))


@pytest.mark.parametrize("new, nth", [
    ({"content": "x"}, 1),
    ({"content_xml": "<rich_text>broken"}, 1),
    ({"content_xml": "<rich_text>broken"}, 2),
])
def test_save_after_the_write_is_never_rolled_back(ct, monkeypatch, new, nth):
    saved = DOC.replace(b"one", b"edited by the user")
    replace, calls = ct._replace_file, []

    def interrupted(path, data, current):
        calls.append(data)
        if len(calls) == 2 == nth:  # just before the rollback
            path.write_bytes(saved)
        result = replace(path, data, current)
        if len(calls) == 1 == nth:  # just after the write
            path.write_bytes(saved)
        return result

    monkeypatch.setattr(ct, "_replace_file", interrupted)
    assert ct.update_node_content(2, **new).startswith("CONFLICT")
    assert ct.doc.read_bytes() == saved
    assert ct.backups()[-1].read_bytes() == DOC


def test_offsets_count_existing_widgets(ct):
    ct.update_node_content(2, content="abc")
    ct.append_codebox_to_node(2, code="1", text_before="\n", text_after="\n")
    ct.append_codebox_to_node(2, code="2", text_before="\n", text_after="\n")
    boxes = json.loads(ct.read_node(2))["widgets"]["codeboxes"]
    # "abc\n" [box] "\n" "\n" [box]
    assert [b["char_offset"] for b in boxes] == ["4", "7"]


def test_shared_nodes(ct):
    shared = json.loads(ct.read_node(5))
    assert shared["name"] == "Alpha" and shared["shared_with"] == 1 and "one" in shared["content"]
    assert "node 1" in ct.update_node_content(5, content="x")
    assert "node 1" in ct.update_node_properties(5, name="x")
    assert "not deleted" in ct.delete_node(1)
    assert ct.doc.read_bytes() == DOC


def test_read_only_node_is_refused(ct):
    assert "read-only" in ct.update_node_content(4, content="x")
    assert "read-only" in ct.append_codebox_to_node(4, code="x")


def test_delete_cleans_bookmarks_of_the_whole_branch(ct):
    ct.delete_node(2)
    assert ct.list_bookmarks() == "No bookmarks."


def test_backups_are_unique_rotated_and_per_document(ct):
    ct.create_node(name="first")
    other = ct.backups()[0].with_name("notes_work_20200101_000000.ctd")
    other.write_bytes(b"other document")
    for i in range(14):
        ct.create_node(name=str(i))
    own = [b for b in ct.backups() if re.match(r"notes_\d{8}_", b.name)]
    assert len(own) == ct.BACKUPS_TO_KEEP and other.exists()


def test_missing_attribute_is_added(ct):
    assert "all identical" in ct.update_node_properties(3, is_bold=True)
    assert json.loads(ct.read_node(3))["is_bold"] is True


def test_symlink_and_permissions_are_kept(ct, tmp_path):
    ct.doc.chmod(0o640)
    link = tmp_path / "link.ctd"
    link.symlink_to(ct.doc)
    ct.CTD_FILE = str(link)
    ct.create_node(name="via link")
    assert link.is_symlink() and ct.doc.stat().st_mode & 0o777 == 0o640
    assert b"via link" in ct.doc.read_bytes()


def test_empty_nodes_are_found(ct):
    assert json.loads(ct.read_node(3))["name"] == "Gamma"
    assert [b["name"] for b in json.loads(ct.list_bookmarks())] == ["Beta", "Gamma"]
