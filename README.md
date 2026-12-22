<div align="center">

# 🍒 CherryTree MCP Server

### Your CherryTree notes, now with an AI assistant.

Ask in plain language. Get real CherryTree nodes back,<br>
with headings, colors, codeboxes, tables and links.

[![CherryTree](https://img.shields.io/badge/tested_with-CherryTree_1.7.4-B5122B?style=flat-square)](https://www.giuspen.net/cherrytree/)
[![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/MCP-server-6E56CF?style=flat-square)](https://modelcontextprotocol.io/)
[![License](https://img.shields.io/badge/license-MIT-3DA639?style=flat-square)](LICENSE)
[![Tools](https://img.shields.io/badge/tools-13-2EA44F?style=flat-square)](#-all-13-tools)

[Why](#-why-i-built-this) •
[Install](#-install-in-one-command) •
[What you can ask](#-what-you-can-ask) •
[Tools](#-all-13-tools) •
[Formatting](#-real-cherrytree-formatting) •
[Safety](#-your-notes-are-safe) •
[FAQ](#-faq)

<a href="docs/demo.mp4"><img src="docs/demo.gif" alt="Demo: a question is answered from the notes, a prompt becomes a formatted CherryTree node, then nodes are created, renamed, edited, moved, deleted and bookmarked" width="860"></a>

<b>▶ <a href="docs/demo.mp4">Watch the full demo with sound (1 min 43 s)</a></b><br>
<sub>Real captures of CherryTree 1.7.4, with waiting time cut.</sub>

</div>

---

## 💡 Why I built this

I have been using CherryTree for more than 6 years. My main document has **over 5,500 nodes** and more than 6 million characters of real work and personal notes, in a single 49 MB `.ctd` file.

I use it every day, and at that size, writing, searching, editing and keeping everything organized by hand was becoming almost impossible. My AI assistant could help, but it couldn't see any of it, so I kept copying and pasting in both directions.

I didn't want to leave CherryTree, so I connected the two. Today I use this server on that same document.

## ✨ What it does

The server speaks the [Model Context Protocol](https://modelcontextprotocol.io/), so Claude Code and other MCP clients can work directly on your `.ctd` file.

| | |
|---|---|
| 🔎 **Find anything** | Search titles, text, tags and code across the whole tree |
| 🌳 **Manage the tree** | Create nodes and subnodes, rename, move, bookmark and delete them |
| 🎨 **Write with style** | Headings, bold, colors, highlights, links, codeboxes and tables |
| ⚡ **See it live** | CherryTree can reload the document by itself after each change |
| 🔒 **Stay safe** | Every write is backed up, checked node by node, and undone if anything else changed |

## 🚀 Install in one command

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) and a CherryTree document saved as `.ctd`. For Claude Code:

```bash
claude mcp add cherrytree -s user \
  -e CHERRYTREE_FILE="/absolute/path/to/notes.ctd" \
  -- uvx --from git+https://github.com/lucaszarzur/cherrytree-mcp cherrytree-mcp
```

Restart Claude Code and ask: *"What's in my CherryTree notes?"*

<details>
<summary><b>Other MCP clients (JSON configuration)</b></summary>

<br>

For clients that use the common `mcpServers` format:

```json
{
  "mcpServers": {
    "cherrytree": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/lucaszarzur/cherrytree-mcp", "cherrytree-mcp"],
      "env": { "CHERRYTREE_FILE": "/absolute/path/to/notes.ctd" }
    }
  }
}
```

</details>

<details>
<summary><b>Install from a local clone</b></summary>

<br>

```bash
git clone https://github.com/lucaszarzur/cherrytree-mcp.git
cd cherrytree-mcp
python3 -m venv .venv
.venv/bin/pip install -e .

claude mcp add cherrytree -s user \
  -e CHERRYTREE_FILE="/absolute/path/to/notes.ctd" \
  -- "$PWD/.venv/bin/cherrytree-mcp"
```

</details>

### ⚡ Turn on live updates

In CherryTree, open **Preferences → Miscellaneous** and enable **Reload After External Update to CT\* File**. CherryTree checks the file every 5 seconds and reloads it when the assistant changes something.

> [!TIP]
> Save your work in CherryTree before asking for changes. If it has unsaved edits when the file changes, it asks whether to save them, and saving would overwrite what the assistant wrote.

## 💬 What you can ask

| You say | What happens |
|---|---|
| *"Find my notes about restic"* | Searches titles, text, tags and codeboxes |
| *"Write a restore runbook under Backups"* | Creates a formatted subnode with code and a table |
| *"Add a step to check the result"* | Appends to the node and keeps the rest of it |
| *"Summarize everything under Projects"* | Reads the branch and answers in the chat |
| *"Rename Garden to Garden lights and make it green"* | Updates the title and color |
| *"Move Travel under Personal and delete Recipes"* | Reorganizes the tree |
| *"Bookmark the runbook"* | Adds it to your CherryTree bookmarks |

## 🧰 All 13 tools

**📖 Read**

| Tool | What it does |
|---|---|
| `list_nodes` | Shows the node tree, with the depth you choose |
| `read_node` | Reads text, formatting, codeboxes, tables, anchors and image details |
| `search_nodes` | Searches titles, text, tags and codeboxes, ignoring case |
| `list_bookmarks` | Lists bookmarked nodes |

**✏️ Create and edit**

| Tool | What it does |
|---|---|
| `create_node` | Creates a node, or a subnode when given a parent, as plain or rich text |
| `create_node_with_codebox` | Creates a node or subnode with a codebox inside |
| `update_node_content` | Replaces the content of a node, or appends to it |
| `append_codebox_to_node` | Adds a codebox or rich content to the end of a node |
| `update_node_properties` | Changes title, tags, icon, color, bold and read-only |

**🗂️ Organize**

| Tool | What it does |
|---|---|
| `move_node` | Moves a node, with its subnodes, under another parent |
| `delete_node` | Deletes a node **and all its subnodes** |
| `add_bookmark` | Bookmarks a node |
| `remove_bookmark` | Removes a bookmark |

> [!WARNING]
> `update_node_content` replaces the whole node by default, including images and tables. With `append=True` it adds to the end instead.

## 🎨 Real CherryTree formatting

The assistant writes native CherryTree content, so everything stays editable in the app:

<div align="center">
<img src="docs/screenshot.png" alt="A node written through the server, open in CherryTree 1.7.4" width="860">
</div>

Text styles, codeboxes, tables, anchors and links all go through one parameter, `content_xml`, which uses CherryTree's own XML. You don't have to write it, the assistant does:

```xml
<rich_text scale="h1" foreground="#1a1a5f5fb4b4">Restore from backup</rich_text>
<rich_text>

Use this when a disk fails. </rich_text>
<rich_text weight="heavy" foreground="#c0c01c1c2828">Test it once a month.</rich_text>
```

<details>
<summary><b>📋 Supported <code>&lt;rich_text&gt;</code> attributes</b></summary>

<br>

| Attribute | Values | Effect |
|---|---|---|
| `weight` | `heavy` | Bold |
| `style` | `italic` | Italic |
| `underline` | `single` | Underline |
| `strikethrough` | `true` | Strikethrough |
| `foreground` | `#RRRRGGGGBBBB` (48-bit GTK) | Text color |
| `background` | `#RRRRGGGGBBBB` (48-bit GTK) | Highlight color |
| `scale` | `h1` to `h6`, `small`, `sup`, `sub` | Headings and text size |
| `family` | `monospace` | Monospaced text |
| `justification` | `left`, `center`, `right`, `fill` | Alignment |
| `indent` | `1` to `3` | Indentation level |
| `link` | `webs URL`, `node UID`, `file BASE64`, `fold BASE64` | Web, node, file or folder link |

</details>

<details>
<summary><b>🧩 Widgets: codeboxes, tables and anchors</b></summary>

<br>

Widgets are placed inline by `char_offset`: their position in the concatenated text of all `<rich_text>` segments. Each widget takes up exactly one character in that count.

```xml
<codebox char_offset="42" justification="left" frame_width="700"
         frame_height="200" width_in_pixels="1"
         syntax_highlighting="python3" highlight_brackets="1"
         show_line_numbers="0">print("hello")</codebox>

<!-- The header row goes last -->
<table char_offset="100" col_min="40" col_max="400"
       col_widths="200,200" is_light="0">
  <row><cell>value 1</cell><cell>value 2</cell></row>
  <row><cell>header 1</cell><cell>header 2</cell></row>
</table>

<encoded_png char_offset="50" anchor="anchor_name"/>
```

</details>

## 🔒 Your notes are safe

Letting an AI edit years of notes should not require faith. Every write goes through the same steps:

```mermaid
flowchart LR
    A[Request] --> B[Back up]
    B --> C[Write]
    C --> D[Compare every node<br>with the backup]
    D --> E{Only the target<br>changed?}
    E -- Yes --> F[Report]
    E -- No --> G[Restore the original]
    G --> F
```

The assistant gets a report like this one after each change:

```text
Created node 'Restore runbook' (ID 7) under node 3.
[AUDIT] readback 3,081 bytes: OK
  size: 1,898 -> 3,081 bytes (+1,183)
  first change at character 1,033
  XML parse: OK
  nodes: 6 -> 7
  added: 7
  untouched nodes: 6 verified, all identical
  backup: homelab_20261222_023049_405070.ctd
```

- **Automatic undo.** If the result is not valid XML, or any other node changed, the original document is restored.
- **No half-written files.** The new version replaces the old one in a single step.
- **Your saves win.** If CherryTree saves the file during an operation, the assistant's change is dropped or reported as a conflict, and your version is kept. There is no merge and no shared file lock, so avoid saving at the exact moment the assistant is writing.
- **Read-only nodes are respected.** Their content can't be edited until you unlock them.
- **Untouched nodes keep their exact bytes.** The file is edited in place, not regenerated.

### Backups

The last 10 versions are kept next to your document, in `.cherrytree-backups/`. To go back, close CherryTree and copy one over:

```bash
cp ".cherrytree-backups/notes_20261222_023049_405070.ctd" "notes.ctd"
```

## ❓ FAQ

<details>
<summary><b>Does it work with <code>.ctb</code>, multi-file or password-protected documents?</b></summary>

<br>

Not today. It works with single-file XML documents (`.ctd`). You can convert a document in CherryTree with **File → Save As**.

</details>

<details>
<summary><b>Do my notes leave my computer?</b></summary>

<br>

The server runs locally and makes no network requests. The notes your assistant reads become part of its conversation, so they are sent to the AI provider you use, unless the model runs locally.

</details>

<details>
<summary><b>Can I keep CherryTree open?</b></summary>

<br>

Yes. Turn on [live updates](#-turn-on-live-updates) and save your edits before asking for changes. CherryTree and this server both write the whole file, so two edits made at the same time are not merged, even in different nodes.

</details>

<details>
<summary><b>Is it fast with large documents?</b></summary>

<br>

In our test, creating a node in a 44 MB document took 0.75 seconds, including the backup and the check of all 1,099 existing nodes.

</details>

<details>
<summary><b>What about shared nodes?</b></summary>

<br>

They can be read normally. To edit one, the server points the assistant to the original node. It also refuses to delete a node whose content is still shared elsewhere.

</details>

<details>
<summary><b>Which versions were tested?</b></summary>

<br>

CherryTree 1.7.4 on Linux: live reload after each kind of write, plus opening, saving and comparing a document created by the server.

</details>

## 🛠️ Development

```bash
git clone https://github.com/lucaszarzur/cherrytree-mcp.git
cd cherrytree-mcp
uv run pytest
```

Tests run on temporary documents and never touch your notes. Bug reports and pull requests are welcome.

## 📄 License

[MIT](LICENSE). CherryTree itself, including the icons and screens shown in the demo, belongs to its authors and is licensed under the GPL-3.0-or-later. Demo music: ["Espelhar" by fupi](https://opengameart.org/content/espelhar-loud-melodic-edm), CC0.

---

<div align="center">
<sub>An independent community project, not affiliated with CherryTree.<br>
<a href="https://github.com/giuspen/cherrytree">CherryTree</a> is written by <a href="https://github.com/giuspen">Giuseppe Penone</a> and <a href="https://github.com/txe">Evgenii Gurianov</a>.</sub>
</div>
