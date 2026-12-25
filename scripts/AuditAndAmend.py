"""Check staff forum posts and live spell files, then update the site.

--spells-only  Update live spell data and leave the forum writeups unchanged.
--publish      Commit and push when something changed, without asking.
"""

import configparser
import difflib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, quote_plus, unquote, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import compare_spells
import forum_writeup
from apply_spell_exclusions import main as apply_exclusions
from build_site_data import load_exclusions
from build_spreadsheet import OUT as WORKBOOK, SLOT_RE, cell_text, flatten, main as build_workbook, spell_details
from spell_changelog import CHANGELOG_PATH, STATUS_PATH, record_spell_changes
from spell_notes import (
    FORUM_LINE_CORRECTIONS,
    HEADING_RENAMES,
    apply_forum_spell_corrections,
    correct_forum_lines,
    ensure_writeup_links,
    load_spell_notes,
    renamed_spell_names,
)
from sync_word_effects import main as sync_word

RAIDS_PATH = ROOT / "data" / "raids.json"
WRITEUPS_PATH = ROOT / "Info" / "FoF_Raid_Writeups.txt"
POSTS_DIR = ROOT / "Info" / "Forum Posts"
LOG_DIR = ROOT / "Info" / "Audit Logs"
BACKUP_DIR = ROOT / "Info" / "Backups"
WORD_DOC = ROOT / "Info" / "FoF_Raid_Mechanics.docx"
GIT_AUTHOR = ["-c", "user.name=Neclub", "-c", "user.email=18217817+Neclub@users.noreply.github.com"]
MARKS = ["•", "◦", "■", "▪"]
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:131.0) Gecko/20100101 Firefox/131.0"
INLINE = {"a", "b", "strong", "em", "i", "u", "span", "img", "br", "font", "s"}
BLOCK = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr", "table", "blockquote", "pre", "section", "header", "article", "td", "th"}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
SEARCH = (
    "https://spells.eqresource.com/spellsearch.php?name={}"
    "&class=&level=1&range=greater&expac=&source=live&searchname=true&strict=true"
)

class Element:
    def __init__(self, tag, attrs):
        self.tag = tag
        self.attrs = {key.lower(): value for key, value in attrs}
        self.children = []

    def attr(self, name):
        return self.attrs.get(name, "")


class HtmlTree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Element("document", [])
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        self._add(tag, attrs, tag.lower() in VOID)

    def handle_startendtag(self, tag, attrs):
        self._add(tag, attrs, True)

    def _add(self, tag, attrs, void):
        node = Element(tag.lower(), attrs)
        self.stack[-1].children.append(node)
        if not void:
            self.stack.append(node)

    def handle_endtag(self, tag):
        tag = tag.lower()
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        if data:
            self.stack[-1].children.append(data)


def parse_html(html):
    parser = HtmlTree()
    parser.feed(html)
    parser.close()
    return parser.root


def element_children(node):
    return [child for child in node.children if isinstance(child, Element)]


def has_class(node, name):
    return name in node.attr("class").split()


def find_first(node, test):
    if isinstance(node, Element) and test(node):
        return node
    if isinstance(node, str):
        return None
    for child in node.children:
        found = find_first(child, test)
        if found is not None:
            return found
    return None


def inner_text(node, skip_lists=False):
    parts = []

    def walk(item):
        for child in item.children:
            if isinstance(child, str):
                parts.append(child)
                continue
            if child.tag in {"script", "style"} or spoiler_content(child):
                continue
            if skip_lists and child.tag in {"ul", "ol"}:
                continue
            if child.tag == "br":
                parts.append("\n")
                continue
            if child.tag in BLOCK:
                parts.append("\n")
            walk(child)
            if child.tag in BLOCK:
                parts.append("\n")

    walk(node)
    return "".join(parts)


def nested_lists(node):
    found = []
    for child in element_children(node):
        if child.tag == "li":
            continue
        if child.tag in {"ul", "ol"}:
            found.append(child)
        else:
            found.extend(nested_lists(child))
    return found


def walk_list(node, depth, lines):
    number = 1
    ordered = node.tag == "ol"
    for child in element_children(node):
        if child.tag != "li":
            continue
        text = inner_text(child, skip_lists=True)
        if not re.sub(r"\s+", "", text):
            for nested in nested_lists(child):
                walk_list(nested, depth, lines)
            continue
        if ordered and depth == 0:
            emit_lines(lines, text, -1, f"{number}. ")
        else:
            emit_lines(lines, text, depth)
        number += 1
        for nested in nested_lists(child):
            walk_list(nested, depth + 1, lines)


def emit_lines(lines, text, depth, prefix=""):
    first = True
    for raw in str(text or "").splitlines():
        line = raw.replace("\u200b", "").replace("\xa0", " ")
        line = re.sub(r"[ \t]+", " ", line).strip()
        if not line or line == "\ufffc":
            continue
        if first and prefix:
            lines.append(f"{prefix}{line}")
        elif depth >= 0 and not any(line.startswith(mark) for mark in MARKS):
            lines.append(f"{MARKS[min(depth, 2)]} {line}")
        else:
            lines.append(line)
        first = False


def join_labels(lines):
    labels = {"Raid Giver:", "Quest Giver:", "Requirements:", "Strategy:"}
    joined = []
    index = 0
    while index < len(lines):
        line = lines[index]
        nxt = lines[index + 1] if index + 1 < len(lines) else ""
        continuation = nxt and not any(nxt.startswith(mark) for mark in MARKS) and not nxt.endswith(":")
        if line in labels and continuation and not nxt.startswith("Stage "):
            joined.append(f"{line} {nxt}")
            index += 2
            continue
        joined.append(line)
        index += 1
    return joined


def join_breaks(lines):
    headings = {
        "Background",
        "Overview",
        "Mechanics",
        "Achievements",
        "Strategy",
        "Mechanic",
        "Effect",
        "Counter",
        "Spoiler",
    }

    def heading(line):
        return (
            line in headings
            or line.startswith("Stage ")
            or line.startswith("Key Mechanics")
            or line.startswith("Encounter ")
        )

    joined = []
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        while index < len(lines):
            nxt = lines[index]
            if any(nxt.startswith(mark) or line.startswith(mark) for mark in MARKS):
                break
            if line.endswith(":") or heading(line) or heading(nxt):
                break
            if nxt.startswith((".", ",", ";", ":", ")", "]")):
                line += nxt
                index += 1
                continue
            if nxt.startswith("("):
                line = f"{line} {nxt}"
                index += 1
                continue
            if (
                " " in line
                and " " not in nxt
                and len(nxt) <= 30
                and nxt[:1].isalpha()
                and not line.endswith((".", "!", "?"))
                and index + 1 < len(lines)
                and lines[index + 1].startswith((".", ",", ";", ":"))
            ):
                line = f"{line} {nxt}"
                index += 1
                continue
            break
        joined.append(line)
    return joined


def spoiler_content(node):
    classes = node.attr("class").lower()
    return "spoiler-content" in classes or "spoilercontent" in classes


def walk_post(node, lines):
    for child in node.children:
        if isinstance(child, str):
            emit_lines(lines, child, -1)
            continue
        if child.tag in {"script", "style", "br"} or spoiler_content(child):
            continue
        if child.tag == "table":
            summary = summary_table(child)
            if summary:
                lines.extend(summary)
                continue
        if child.tag in {"ul", "ol"}:
            walk_list(child, 0, lines)
            continue
        children = element_children(child)
        lists = [item for item in children if item.tag in {"ul", "ol"}]
        only_inline = all(item.tag in INLINE for item in children)
        if not lists and (only_inline or not children):
            emit_lines(lines, inner_text(child), -1)
            continue
        walk_post(child, lines)


def summary_table(table):
    rows = []

    def add_row(row):
        cells = []
        for cell in element_children(row):
            if cell.tag in {"td", "th"}:
                cells.append(re.sub(r"\s+", " ", inner_text(cell)).strip())
        if any(cells):
            rows.append(cells)

    for child in element_children(table):
        if child.tag == "tr":
            add_row(child)
        elif child.tag in {"thead", "tbody", "tfoot"}:
            for row in element_children(child):
                if row.tag == "tr":
                    add_row(row)
    if not rows or rows[0][:2] != ["Mechanic", "Effect"]:
        return None
    lines = ["Mechanic", "Effect"]
    for row in rows[1:]:
        if len(row) >= 2 and row[0] and row[1]:
            lines.extend((row[0], row[1]))
    return lines


def post_body(tree, post):
    article = None
    if post:
        article = find_first(
            tree,
            lambda node: node.tag == "article" and (
                node.attr("id") == f"js-post-{post}" or node.attr("data-content") == f"post-{post}"
            ),
        )
    if article is None:
        article = find_first(tree, lambda node: node.tag == "article" and has_class(node, "message"))
    scope = article or tree
    return find_first(scope, lambda node: has_class(node, "bbWrapper") or has_class(node, "message-body"))


def slice_post_html(html, post):
    start = 0
    if post:
        marker = re.search(
            rf'(?:id="js-post-{re.escape(post)}"|data-content="post-{re.escape(post)}")',
            html,
        )
        if marker:
            start = marker.start()
    match = re.search(r'<div\b[^>]*class="[^"]*\bbbWrapper\b[^"]*"[^>]*>', html[start:], re.I)
    if not match:
        return ""
    open_at = start + match.start()
    depth = 0
    for token in re.finditer(r"<(/?)div\b[^>]*>", html[open_at:], re.I):
        depth += -1 if token.group(1) else 1
        if depth == 0:
            return html[open_at:open_at + token.end()]
    return html[open_at:]


def post_text(html, post):
    fragment = slice_post_html(html, post)
    if not fragment:
        body = post_body(parse_html(html), post)
        if body is None:
            return ""
        lines = []
        walk_post(body, lines)
        return "\n".join(join_breaks(join_labels(lines)))
    body = find_first(parse_html(fragment), lambda node: has_class(node, "bbWrapper"))
    if body is None:
        return ""
    lines = []
    walk_post(body, lines)
    return "\n".join(join_breaks(join_labels(lines)))


class SignInRequired(Exception):
    pass


def thread_id(url):
    match = re.search(r"\.(\d+)(?:/|#|\?|$)", url)
    return match.group(1) if match else ""


def post_id(url):
    match = re.search(r"post-(\d+)", url)
    return match.group(1) if match else ""


def spell_page(spell_id):
    return f"https://spells.eqresource.com/spells.php?id={spell_id}&source=live"


def point_spell_links_live(data):
    """Record a change when a saved spell link is not the live EQResource page."""
    changes = []
    for name, entry in spell_entries(data):
        url = spell_page(entry["id"])
        current = entry.get("url") or ""
        if current == url:
            continue
        entry["url"] = url
        changes.append((name, entry["id"], "Link", current, url))
    return changes


def normalize(lines):
    cleaned = []
    for line in lines:
        line = forum_writeup.clean_text(line)
        line = re.sub(r"\s+", " ", line).strip()
        if line:
            cleaned.append(line)
    return cleaned


def line_changes(old, new):
    changes = []
    for line in difflib.ndiff(old, new):
        if line.startswith("- ") or line.startswith("+ "):
            changes.append(line)
    return changes


def bullet_dict(bullet):
    return {
        "text": bullet.text,
        "spell": bullet.link_name or "",
        "children": [bullet_dict(child) for child in bullet.children],
    }


def block_dict(item):
    return {
        "kind": item.kind,
        "title": item.title,
        "spellNames": list(item.links),
        "prose": list(item.prose),
        "bullets": [bullet_dict(bullet) for bullet in item.bullets],
    }


def grouped_details(details):
    groups = {}
    for row in details or []:
        groups.setdefault(row["label"], []).append(row["value"])
    return groups


def icon_from_html(html):
    match = re.search(r"""src=["'](spellicons/[^"']+)["']""", html, re.I)
    if not match:
        return ""
    return "https://spells.eqresource.com/" + quote(match.group(1), safe="/")


def page_fields(html):
    text = flatten(html)
    slots = [cell_text(value) for value in SLOT_RE.findall(text)]
    details = spell_details(text)
    return slots, details


def spell_blocked(html):
    low = html.lower()
    premium = "premium members" in low or "only available to premium" in low
    login = "log in" in low or "sign in" in low or "must be logged" in low
    if not premium and not login:
        return False
    slots, details = page_fields(html)
    return not slots and not details


def forum_blocked(html):
    if "bbWrapper" in html or "message-body" in html:
        return False
    low = html.lower()
    return "log in" in low or "sign in" in low or "must be logged" in low


def load_raids():
    return json.loads(RAIDS_PATH.read_text(encoding="utf-8"))


def raid_index(data):
    found = {}
    for tier in data["tiers"]:
        for raid in tier["raids"]:
            found[thread_id(raid["forum"])] = raid
    return found


def writeup_targets(data):
    by_thread = raid_index(data)
    targets = []
    seen = set()
    for raw in WRITEUPS_PATH.read_text(encoding="utf-8").splitlines():
        url = raw.strip()
        if not url or url.startswith("#"):
            continue
        key = thread_id(url)
        raid = by_thread.get(key)
        if not raid or raid["id"] in seen:
            continue
        seen.add(raid["id"])
        targets.append({"raid": raid, "url": url, "post": post_id(url)})
    return targets


def baseline_lines(raid_id):
    path = POSTS_DIR / f"{raid_id}.txt"
    if path.exists():
        return normalize(path.read_text(encoding="utf-8").splitlines()), True
    source_name = forum_writeup.SOURCE_FILES.get(raid_id)
    source = forum_writeup.TEMP / source_name if source_name else None
    if source and source.exists():
        return normalize(forum_writeup.post_lines(source)), False
    return None, False


def save_post(raid_id, lines):
    POSTS_DIR.mkdir(parents=True, exist_ok=True)
    (POSTS_DIR / f"{raid_id}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


class Session:
    def __init__(self, cookies):
        self.cookies = cookies

    def get(self, url):
        parts = urlparse(url)
        request = urllib.request.Request(url, headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-US,en;q=0.9",
            "Cookie": cookie_header(self.cookies, parts.hostname or "", parts.path or "/", parts.scheme == "https"),
        })
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read()
                charset = response.headers.get_content_charset() or "utf-8"
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            charset = exc.headers.get_content_charset() or "utf-8"
        return raw.decode(charset, errors="replace")


def has_stage(lines):
    return any(line.startswith("Stage ") or line == "The Echoes" for line in lines)


def is_writeup(lines):
    """True only for the staff mechanic writeup, not a reply that quotes Stage."""
    if not has_stage(lines):
        return False
    head = "\n".join(lines[:60])
    return "Raid Giver:" in head or "Quest Giver:" in head or "Requirements:" in head


def thread_page(url):
    return re.sub(r"/page-\d+(?=/|$)", "", url.split("#")[0])


def post_lines_from(html, post):
    lines = normalize(post_text(html, post).splitlines())
    if lines and lines[0] == "#1":
        lines = lines[1:]
    return lines


def fetch_post_lines(session, url, post):
    """Read the linked writeup post, or the opening post of the thread."""
    html = session.get(url)
    if forum_blocked(html):
        raise SignInRequired("EverQuest forums")
    if post:
        linked = post_lines_from(html, post)
        if is_writeup(linked):
            return linked, html
    root = thread_page(url)
    if root != url.split("#")[0]:
        html = session.get(root)
        if forum_blocked(html):
            raise SignInRequired("EverQuest forums")
    return post_lines_from(html, ""), html


def thread_page_count(html):
    pages = [int(value) for value in re.findall(r"/page-(\d+)", html)]
    return max(pages) if pages else 1


def staff_articles(html):
    """Return (post_id, plain text) for staff posts on a thread page."""
    found = []
    for match in re.finditer(r'<article\b[^>]*\bid="js-post-(\d+)"[^>]*>', html, re.I):
        post = match.group(1)
        start = match.start()
        nxt = re.search(r'<article\b[^>]*\bid="js-post-\d+"', html[match.end():], re.I)
        end = match.end() + nxt.start() if nxt else len(html)
        chunk = html[start:end]
        if "userBanner--staff" not in chunk[:5000]:
            continue
        fragment = slice_post_html(html, post)
        if not fragment:
            continue
        body = find_first(parse_html(fragment), lambda node: has_class(node, "bbWrapper"))
        if body is None:
            continue
        lines = []
        walk_post(body, lines)
        text = "\n".join(join_breaks(join_labels(lines)))
        found.append((post, text))
    return found


def staff_reply_notes(session, url, writeup_post, writeup_lines):
    """Collect later staff replies that mention mechanic or spell corrections."""
    root = thread_page(url)
    html = session.get(root)
    if forum_blocked(html):
        raise SignInRequired("EverQuest forums")
    notes = []
    writeup_fold = "\n".join(writeup_lines).casefold()
    interesting = re.compile(
        r"(?i)\b(spell|stage|changed|fix(?:ed)?|renamed|instead|should be|typo|"
        r"cooldown|mechanic|added|removed|updated|now\b|damage)\b|\b\d{5}\b"
    )
    max_page = thread_page_count(html)
    pages = [root] + [f"{root.rstrip('/')}/page-{page}" for page in range(2, max_page + 1)]
    for page_url in pages:
        page_html = html if page_url == root else session.get(page_url)
        if page_url != root and forum_blocked(page_html):
            raise SignInRequired("EverQuest forums")
        for post, text in staff_articles(page_html):
            if writeup_post and post == writeup_post:
                continue
            if not writeup_post and is_writeup(normalize(text.splitlines())):
                continue
            compact = re.sub(r"\s+", " ", text).strip()
            if len(compact) < 20 or not interesting.search(compact):
                continue
            if compact.casefold() in writeup_fold:
                continue
            notes.append(f"staff post-{post}: {compact[:220]}")
    return notes


SPELL_RENAME_RE = re.compile(
    r"(?i)Spell\s*ID:\s*(\d+)\s*Spell\s*Name:\s*(.+?)\s+"
    r"(?:Think that'?s supposed to be|should be|renamed to)\s+"
    r"([A-Za-z][A-Za-z0-9' \-]{0,80}?[A-Za-z0-9])"
    r"(?=\s*(?:Click to expand|\.\.\.|Yeah\b|,|$))"
)


def apply_staff_spell_renames(data, notes, bundle, log, label):
    """Rename a site spell when a staff reply and the live files agree on the new name."""
    if not notes or bundle is None:
        return []
    changed = []
    name_index = bundle.get("index") or {}
    for note in notes:
        cleaned = re.sub(r"\s*Click to expand\.+", " ", note)
        match = SPELL_RENAME_RE.search(cleaned)
        if not match:
            continue
        spell_id, old_name, new_name = match.group(1), match.group(2).strip(), match.group(3).strip()
        old_name = re.sub(r"\s+", " ", old_name)
        new_name = re.sub(r"\s+", " ", new_name)
        bucket = name_index.get(new_name.casefold())
        if not bucket or spell_id not in bucket.get("ids", []):
            log.append(
                f"  {label}: staff rename {old_name} -> {new_name} ({spell_id}) skipped; "
                "live files do not have that id under the new name."
            )
            continue
        if old_name in data["spells"] and new_name not in data["spells"]:
            data["spells"][new_name] = data["spells"].pop(old_name)
            for entry in data["spells"][new_name]:
                if entry.get("id") == spell_id:
                    entry["url"] = spell_page(spell_id)
            changed.append((old_name, new_name, spell_id))
            log.append(f"  {label}: renamed spell {old_name} -> {new_name} ({spell_id}) from staff reply.")
        elif new_name in data["spells"]:
            log.append(f"  {label}: staff rename {old_name} -> {new_name} ({spell_id}) already on the site.")
    return changed


def block_title_key(raid_id, title):
    """Match forum and site headings that are renames of the same mechanic."""
    title = (title or "").strip()
    renamed = HEADING_RENAMES.get((raid_id, title))
    if renamed:
        return renamed.casefold()
    for (other_id, old), new in HEADING_RENAMES.items():
        if other_id == raid_id and title == new:
            return new.casefold()
    for old, new in (FORUM_LINE_CORRECTIONS.get(raid_id) or {}).items():
        if title in {old, new}:
            return new.casefold()
    return title.casefold()


def merge_bullets(old_bullets, new_bullets):
    """Keep spell links on bullets whose text is unchanged."""
    old_by_text = {}
    for bullet in old_bullets or []:
        key = (bullet.get("text") or "").strip()
        if key and key not in old_by_text:
            old_by_text[key] = bullet
    merged = []
    for new in new_bullets or []:
        key = (new.get("text") or "").strip()
        old = old_by_text.get(key)
        if not old:
            merged.append(new)
            continue
        item = {
            "text": new.get("text") or "",
            "spell": (new.get("spell") or "").strip() or (old.get("spell") or ""),
            "children": merge_bullets(old.get("children") or [], new.get("children") or []),
        }
        merged.append(item)
    return merged


def merge_block(raid_id, old_block, new_block):
    """Update forum text while keeping manual spellNames that are not the heading."""
    title = (new_block.get("title") or "").strip()
    old_names = old_block.get("spellNames") or []
    new_names = list(new_block.get("spellNames") or [])
    merged_names = list(dict.fromkeys(new_names))
    for name in old_names:
        if name != title and name not in merged_names:
            merged_names.append(name)
    return {
        "kind": new_block.get("kind") or old_block.get("kind") or "mechanic",
        "title": new_block.get("title") or "",
        "spellNames": merged_names,
        "prose": list(new_block.get("prose") or []),
        "bullets": merge_bullets(old_block.get("bullets") or [], new_block.get("bullets") or []),
    }


def merge_stages(raid_id, old_stages, new_stages):
    old_by_title = {}
    for stage in old_stages or []:
        key = (stage.get("title") or "").strip().casefold()
        if key and key not in old_by_title:
            old_by_title[key] = stage
    merged = []
    for new_stage in new_stages or []:
        stage_key = (new_stage.get("title") or "").strip().casefold()
        old_stage = old_by_title.get(stage_key) or {}
        old_blocks = {}
        for block in old_stage.get("blocks") or []:
            key = block_title_key(raid_id, block.get("title"))
            if key and key not in old_blocks:
                old_blocks[key] = block
        blocks = []
        for new_block in new_stage.get("blocks") or []:
            old_block = old_blocks.get(block_title_key(raid_id, new_block.get("title")))
            if old_block:
                blocks.append(merge_block(raid_id, old_block, new_block))
            else:
                blocks.append(new_block)
        merged.append({"title": new_stage.get("title") or "", "blocks": blocks})
    return merged


def apply_writeup(raid, parsed):
    if not parsed["title"] or not parsed["stages"]:
        return False
    raid["title"] = parsed["title"]
    raid["giver"] = parsed["giver"]
    raid["requirements"] = parsed["requirements"]
    new_stages = [
        {"title": title, "blocks": [block_dict(item) for item in items]}
        for title, items in parsed["stages"]
    ]
    raid["stages"] = merge_stages(raid.get("id"), raid.get("stages") or [], new_stages)
    raid["summary"] = [
        {"name": name, "effect": effect}
        for name, effect in parsed["summary"]
        if not name.startswith("Stage ")
    ]
    return True


def added_writeup_names(previous, live):
    """Spell names that appear in the new post and were not in the saved copy."""
    try:
        old_parsed = forum_writeup.parse_lines(previous)
        new_parsed = forum_writeup.parse_lines(live)
    except Exception:
        return []
    if not old_parsed.get("stages"):
        return []
    old = set(old_parsed.get("names") or [])
    new = set(new_parsed.get("names") or [])
    return sorted(new - old, key=len, reverse=True)


def audit_forums(session, data, log):
    changed_names = []
    forum_changes = 0
    staff_notes = []
    log.append("Forum posts")
    try:
        targets = writeup_targets(data)
    except OSError as exc:
        log.append(f"  Could not read the writeup list: {exc}")
        return changed_names, forum_changes, staff_notes
    signed_out = False
    console(f"Checking {len(targets)} forum posts...")
    for index, target in enumerate(targets, start=1):
        raid = target["raid"]
        label = raid.get("short") or raid["id"]
        if signed_out:
            break
        console(f"Forum {index}/{len(targets)}: {label}")
        try:
            live, _html = fetch_post_lines(session, target["url"], target["post"])
            live = correct_forum_lines(raid["id"], live)
        except SignInRequired:
            message = "  EverQuest forums need a Firefox login. Sign in with Firefox, choose to stay logged in, and run AuditAndAmend again. No forum posts were changed."
            log.append(message)
            console(message.strip())
            signed_out = True
            break
        except Exception as exc:
            log.append(f"  {label}: could not be read ({exc})")
            continue
        if len(live) < 5 or not is_writeup(live):
            log.append(f"  {label}: the post text was incomplete, so the site was left unchanged.")
            continue
        previous, _had_snapshot = baseline_lines(raid["id"])
        if previous is None:
            save_post(raid["id"], live)
            log.append(f"  {label}: saved a baseline. The site was not changed because there was no earlier copy.")
        else:
            changes = line_changes(previous, live)
            if not changes:
                save_post(raid["id"], live)
                log.append(f"  {label}: no change")
            else:
                parsed = forum_writeup.parse_lines(live, target["url"])
                if not apply_writeup(raid, parsed):
                    log.append(f"  {label}: the new post did not parse into a writeup, so the site was left unchanged.")
                    for line in changes:
                        log.append(f"    {line}")
                    continue
                save_post(raid["id"], live)
                forum_changes += 1
                log.append(f"  {label}: updated")
                for line in changes:
                    log.append(f"    {line}")
                changed_names.extend(added_writeup_names(previous, live))
        try:
            notes = staff_reply_notes(session, target["url"], target["post"], live)
        except SignInRequired:
            message = "  EverQuest forums need a Firefox login. Sign in with Firefox, choose to stay logged in, and run AuditAndAmend again. Staff replies were not scanned."
            log.append(message)
            console(message.strip())
            signed_out = True
            break
        except Exception as exc:
            log.append(f"  {label}: staff replies could not be read ({exc})")
            notes = []
        if notes:
            staff_notes.append((label, notes))
            log.append(f"  {label}: {len(notes)} later staff replies mention mechanic or spell changes")
            for note in notes:
                log.append(f"    {note}")
    if not targets:
        log.append("  No forum posts were listed.")
    return changed_names, forum_changes, staff_notes


def spell_entries(data):
    entries = []
    for name, matches in data["spells"].items():
        for match in matches:
            entries.append((name, match))
    return entries


def update_spell(name, entry, html):
    slots, details = page_fields(html)
    if not slots and not details:
        return None
    changes = []
    old_groups = grouped_details(entry.get("details") or [])
    new_groups = grouped_details(details)
    if details:
        labels = list(dict.fromkeys([*old_groups, *new_groups]))
        detail_changes = []
        for label in labels:
            old_values = old_groups.get(label, [])
            new_values = new_groups.get(label, [])
            if old_values == new_values:
                continue
            detail_changes.append((label, " | ".join(old_values), " | ".join(new_values)))
        if detail_changes:
            entry["details"] = details
            changes.extend(detail_changes)
    if slots and slots != (entry.get("slots") or []):
        old_slots = " | ".join(entry.get("slots") or [])
        entry["slots"] = slots
        changes.append(("Slots", old_slots, " | ".join(slots)))
        if entry.get("effect") != slots[0]:
            changes.append(("Effect", entry.get("effect") or "", slots[0]))
            entry["effect"] = slots[0]
    icon = icon_from_html(html)
    if icon and unquote(icon) != unquote(entry.get("icon") or ""):
        changes.append(("Icon", entry.get("icon") or "", icon))
        entry["icon"] = icon
    return [(name, entry["id"], label, old, new) for label, old, new in changes]


def search_spell_ids(session, name):
    html = session.get(SEARCH.format(quote_plus(name)))
    if spell_blocked(html):
        raise SignInRequired("EQResource")
    wanted = name.casefold()
    found = []
    for attrs, inner in re.findall(r"<a\b([^>]*)>(.*?)</a>", html, re.I | re.S):
        href_match = re.search(r"""href\s*=\s*["']([^"']+)["']""", attrs, re.I)
        if not href_match or "spells.php?id=" not in href_match.group(1):
            continue
        href = unquote(href_match.group(1))
        spell_match = re.search(r"id=(\d+)", href)
        if not spell_match:
            continue
        label = re.sub(r"<[^>]+>", "", inner)
        label = re.sub(r"\s+", " ", label).strip()
        if label.casefold() == wanted:
            found.append((spell_match.group(1), href))
    ids = []
    for spell_id, _href in found:
        if spell_id not in ids:
            ids.append(spell_id)
    return ids


def add_spell(data, name, spell_id, html):
    slots, details = page_fields(html)
    if not slots and not details:
        return False
    match = {
        "id": str(spell_id),
        "icon": icon_from_html(html),
        "effect": slots[0] if slots else "",
        "url": spell_page(spell_id),
        "slots": slots,
        "details": details,
    }
    data["spells"].setdefault(name, [])
    if any(item["id"] == match["id"] for item in data["spells"][name]):
        return False
    data["spells"][name].append(match)
    return True


def load_live_bundle(log):
    """Download the live client spell files and return the tables the compare uses."""
    folder = compare_spells.DOWNLOADS / "live"
    try:
        compare_spells.download_server("live", folder)
    except Exception as exc:
        if (folder / "spells_us.txt").is_file():
            log.append(f"  Could not refresh the live spell files ({exc}). Using the last download.")
        else:
            log.append(f"  Could not download the live spell files ({exc}).")
            return None
    spells = compare_spells.load_spells(folder / "spells_us.txt")
    if not spells:
        log.append("  The live spell file had no spells.")
        return None
    strings = compare_spells.load_strings(folder / "spells_us_str.txt")
    text = compare_spells.load_dbstr(folder / "dbstr_us.txt")
    descriptions = text.get(6) or None
    stacking = compare_spells.load_stacking(folder / "SpellStackingGroups.txt", text.get(40, {}))
    names = {spell_id: spell["name"] for spell_id, spell in spells.items()}
    return {
        "spells": spells,
        "strings": strings,
        "descriptions": descriptions,
        "categories": text.get(5, {}),
        "lines": text.get(27, {}),
        "stacking": stacking,
        "names": names,
        "index": index_spell_names(spells),
    }


def index_spell_names(spells):
    found = {}
    for spell in spells.values():
        key = spell["name"].strip().casefold()
        if not key:
            continue
        bucket = found.setdefault(key, {"name": spell["name"].strip(), "ids": []})
        spell_id = str(spell["id"])
        if spell_id not in bucket["ids"]:
            bucket["ids"].append(spell_id)
    for bucket in found.values():
        bucket["ids"].sort(key=int)
    return found


def near_spell_names(name, name_index, limit=5):
    folded = name.strip().casefold()
    hits = []
    seen = set()

    def add(key):
        if key in seen or key == folded:
            return
        bucket = name_index.get(key)
        if not bucket:
            return
        seen.add(key)
        hits.append(bucket)

    for key in name_index:
        if key.startswith(folded + " ") or folded.startswith(key + " "):
            add(key)
    for key in difflib.get_close_matches(folded, name_index.keys(), n=limit, cutoff=0.86):
        add(key)
    hits.sort(key=lambda bucket: (len(bucket["name"]), bucket["name"].casefold()))
    return hits[:limit], len(hits)


def spell_file_diffs(name, entry, bundle):
    spell_id = int(entry["id"])
    spell = bundle["spells"].get(spell_id)
    if spell is None:
        return None
    return compare_spells.field_diffs(
        name,
        entry,
        spell,
        bundle["strings"].get(spell_id, {}),
        bundle["descriptions"],
        bundle["names"],
        bundle["categories"],
        bundle["lines"],
        bundle["stacking"].get(spell_id, []),
    )


def needs_spell_page(diffs):
    return any(label in {"Icon", "Slots"} for label, _old, _new in diffs)


def apply_file_diffs(entry, diffs):
    """Write scalar spell-file values over the site. Slot text and icons stay on the page."""
    details = list(entry.get("details") or [])
    changes = []
    for label, old, new in diffs:
        if label in {"Name", "Icon", "Slots"}:
            continue
        if label != "Restriction" and not str(new).strip() and str(old).strip():
            continue
        if label == "Restriction":
            details = [row for row in details if row.get("label") != "Restriction"]
            for value in [part.strip() for part in str(new).split(" | ") if part.strip()]:
                details.append({"label": "Restriction", "value": value})
        else:
            replaced = False
            updated = []
            for row in details:
                if row.get("label") != label:
                    updated.append(row)
                    continue
                if not replaced:
                    updated.append({"label": label, "value": new})
                    replaced = True
            if not replaced:
                updated.append({"label": label, "value": new})
            details = updated
        changes.append((label, old, new))
    if changes:
        entry["details"] = details
    return changes


def record_file_diffs(name, entry, diffs, changes):
    for label, old, new in apply_file_diffs(entry, diffs):
        changes.append((name, entry["id"], label, old, new))


def refresh_spell_page(session, name, entry):
    html = session.get(spell_page(entry["id"]))
    if spell_blocked(html):
        raise SignInRequired("EQResource")
    entry["url"] = spell_page(entry["id"])
    return update_spell(name, entry, html)


def audit_spell_pages(session, pending, log, changes):
    """Read every spell page. Used when the live spell files are unavailable."""
    signed_out = False
    console(f"Checking {len(pending)} spells...")
    for index, (name, entry) in enumerate(pending, start=1):
        if signed_out:
            break
        console(f"Spell {index}/{len(pending)}: {name} ({entry['id']})")
        try:
            found = refresh_spell_page(session, name, entry)
        except SignInRequired:
            message = "  EQResource spell data needs a Firefox login. Sign in with Firefox, choose to stay logged in, and run AuditAndAmend again. Remaining spells were left unchanged."
            log.append(message)
            console(message.strip())
            signed_out = True
            break
        except Exception as exc:
            log.append(f"  {name} {entry['id']}: could not be read ({exc})")
            continue
        if found is None:
            log.append(f"  {name} {entry['id']}: the spell page had no details, so it was left unchanged.")
            continue
        changes.extend(found)
    return signed_out


def audit_spells_from_files(session, pending, bundle, log, changes):
    """Update scalars from the spell files and open a page only when slots or the icon differ."""
    page_ids = []
    missing = 0
    for name, entry in pending:
        diffs = spell_file_diffs(name, entry, bundle)
        if diffs is None:
            missing += 1
            log.append(f"  {name} {entry['id']}: not in the live spell files, so it was left unchanged.")
            continue
        if needs_spell_page(diffs):
            page_ids.append((name, entry, diffs))
            continue
        record_file_diffs(name, entry, diffs, changes)
    console(
        f"Spell files compared. Reading {len(page_ids)} changed spell pages"
        + (f", {missing} missing from the live files." if missing else ".")
    )
    signed_out = False
    for index, (name, entry, diffs) in enumerate(page_ids, start=1):
        if signed_out:
            record_file_diffs(name, entry, diffs, changes)
            continue
        console(f"Spell page {index}/{len(page_ids)}: {name} ({entry['id']})")
        try:
            found = refresh_spell_page(session, name, entry)
        except SignInRequired:
            message = "  EQResource spell data needs a Firefox login. Sign in with Firefox, choose to stay logged in, and run AuditAndAmend again. Remaining spell pages were not read. Values from the spell files were still applied."
            log.append(message)
            console(message.strip())
            signed_out = True
            record_file_diffs(name, entry, diffs, changes)
            continue
        except Exception as exc:
            log.append(f"  {name} {entry['id']}: could not be read ({exc})")
            record_file_diffs(name, entry, diffs, changes)
            continue
        if found is None:
            log.append(f"  {name} {entry['id']}: the spell page had no details, so the page was left unchanged.")
            record_file_diffs(name, entry, diffs, changes)
            continue
        changes.extend(found)
        fresh = spell_file_diffs(name, entry, bundle) or []
        record_file_diffs(name, entry, fresh, changes)
    return signed_out


def lookup_spell_name(name, name_index, skip_ids, seen, existing_ids):
    """Classify a writeup name against the live spell-file index."""
    bucket = name_index.get(name.strip().casefold())
    if not bucket:
        return "missing", []
    live_ids = bucket.get("ids") or []
    if not live_ids:
        return "missing", []
    if len(live_ids) > 4:
        return "ambiguous", live_ids
    needed = [
        spell_id
        for spell_id in live_ids
        if spell_id not in skip_ids and spell_id not in seen and spell_id not in existing_ids
    ]
    if not needed:
        return "present", []
    return "exact", needed


def log_unmatched_name(log, name, name_index):
    near, total = near_spell_names(name, name_index)
    if not near:
        log.append(f"  {name}: no exact live spell with this name")
        return
    shown = [f"{bucket['name']} ({', '.join(bucket['ids'])})" for bucket in near]
    extra = f" and {total - len(shown)} more" if total > len(shown) else ""
    log.append(f"  {name}: no exact live spell. Closest: {'; '.join(shown)}{extra}")


def audit_spells(session, data, extra_names, log, staff_notes=None):
    log.append("")
    log.append("Spells")
    skip_ids, skip_names = load_exclusions()
    changes = point_spell_links_live(data)
    seen = {match["id"] for _name, match in spell_entries(data)}
    pending = [
        (name, entry)
        for name, entry in spell_entries(data)
        if entry["id"] not in skip_ids
        and name not in skip_names
        and (entry.get("effect") or "") != "Place Holder"
    ]
    console("Downloading live spell files...")
    bundle = load_live_bundle(log)
    if bundle is None:
        log.append("  Spell pages will be checked directly.")
        signed_out = audit_spell_pages(session, pending, log, changes)
    else:
        signed_out = audit_spells_from_files(session, pending, bundle, log, changes)
    for label, notes in staff_notes or []:
        for old_name, new_name, spell_id in apply_staff_spell_renames(data, notes, bundle, log, label):
            changes.append((new_name, spell_id, "Name", old_name, new_name))
    note_spells = load_spell_notes()
    extra_names = renamed_spell_names(extra_names)
    changes.extend(apply_forum_spell_corrections(data))
    if not signed_out:
        # Note files name an ID directly. New writeup names are resolved in the spell files.
        pending_names = list(dict.fromkeys([*extra_names, *note_spells]))
        for name in pending_names:
            if name in skip_names:
                continue
            known_ids = [spell_id for spell_id in note_spells.get(name) or [] if spell_id not in skip_ids]
            existing_ids = {match["id"] for match in data["spells"].get(name) or []}
            needed = [spell_id for spell_id in known_ids if spell_id not in existing_ids and spell_id not in seen]
            if name in data["spells"] and not needed:
                if ensure_writeup_links(data, name):
                    changes.append((name, ",".join(known_ids) or "", "Writeup", "", "linked from note file"))
                continue
            if not needed:
                if name in data["spells"]:
                    continue
                if bundle is None:
                    try:
                        console(f"Searching EQResource for {name}...")
                        needed = search_spell_ids(session, name)
                    except SignInRequired:
                        log.append("  EQResource spell data needs a Firefox login. Sign in with Firefox, choose to stay logged in, and run AuditAndAmend again. New spell names were not added.")
                        break
                    except Exception as exc:
                        log.append(f"  {name}: search failed ({exc})")
                        continue
                    needed = [spell_id for spell_id in needed if spell_id not in skip_ids and spell_id not in seen]
                else:
                    status, found_ids = lookup_spell_name(name, bundle["index"], skip_ids, seen, existing_ids)
                    if status == "ambiguous":
                        log.append(f"  {name}: {len(found_ids)} live spells share this exact name, so none were added.")
                        continue
                    if status == "present":
                        log.append(f"  {name}: already on the site")
                        continue
                    if status != "exact":
                        log_unmatched_name(log, name, bundle["index"])
                        continue
                    needed = found_ids
            if not needed:
                if name not in data["spells"]:
                    log.append(f"  {name}: no live spell page was found")
                continue
            source = "note file" if known_ids else "updated writeup"
            for spell_id in needed:
                try:
                    html = session.get(spell_page(spell_id))
                except Exception as exc:
                    log.append(f"  {name} {spell_id}: could not be read ({exc})")
                    continue
                if spell_blocked(html):
                    log.append("  EQResource spell data needs a Firefox login. Sign in with Firefox, choose to stay logged in, and run AuditAndAmend again. New spell names were not added.")
                    signed_out = True
                    break
                if add_spell(data, name, spell_id, html):
                    seen.add(spell_id)
                    changes.append((name, spell_id, "Spell", "", f"added from the {source}"))
                    if bundle is not None:
                        added = next(item for item in data["spells"][name] if item["id"] == spell_id)
                        fresh = spell_file_diffs(name, added, bundle) or []
                        record_file_diffs(name, added, fresh, changes)
            ensure_writeup_links(data, name)
            if signed_out:
                break
    if not changes:
        log.append("  No spell changes")
    else:
        for name, spell_id, label, old, new in changes:
            log.append(f"  {name} {spell_id} {label}")
            if old:
                log.append(f"    - {old}")
            if new:
                log.append(f"    + {new}")
    return changes


def console(text):
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
        print(text.encode(encoding, errors="replace").decode(encoding, errors="replace"), flush=True)


def write_log(lines):
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M")
    path = LOG_DIR / f"AuditAndAmend-{stamp}.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def backup_site():
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
    dest = BACKUP_DIR / stamp
    dest.mkdir(parents=True)
    shutil.copy2(RAIDS_PATH, dest / "raids.json")
    if CHANGELOG_PATH.is_file():
        shutil.copy2(CHANGELOG_PATH, dest / CHANGELOG_PATH.name)
    if STATUS_PATH.is_file():
        shutil.copy2(STATUS_PATH, dest / STATUS_PATH.name)
    if WORKBOOK.is_file():
        shutil.copy2(WORKBOOK, dest / WORKBOOK.name)
    if WORD_DOC.is_file():
        shutil.copy2(WORD_DOC, dest / WORD_DOC.name)
    if POSTS_DIR.is_dir():
        shutil.copytree(POSTS_DIR, dest / "Forum Posts")
    return dest


def backups():
    if not BACKUP_DIR.is_dir():
        return []
    return sorted((path for path in BACKUP_DIR.iterdir() if (path / "raids.json").is_file()), reverse=True)


def restore_backup(folder):
    shutil.copy2(folder / "raids.json", RAIDS_PATH)
    saved_changelog = folder / CHANGELOG_PATH.name
    if saved_changelog.is_file():
        shutil.copy2(saved_changelog, CHANGELOG_PATH)
    saved_status = folder / STATUS_PATH.name
    if saved_status.is_file():
        shutil.copy2(saved_status, STATUS_PATH)
    saved_book = folder / WORKBOOK.name
    if saved_book.is_file():
        WORKBOOK.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(saved_book, WORKBOOK)
    saved_word = folder / WORD_DOC.name
    if saved_word.is_file():
        WORD_DOC.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(saved_word, WORD_DOC)
    saved_posts = folder / "Forum Posts"
    if saved_posts.is_dir():
        if POSTS_DIR.exists():
            shutil.rmtree(POSTS_DIR)
        shutil.copytree(saved_posts, POSTS_DIR)


def ask_yes(prompt):
    console(prompt)
    try:
        answer = input().strip().lower()
    except EOFError:
        return False
    return answer in {"y", "yes"}


def git(*args, identity=False):
    command = ["git", *GIT_AUTHOR] if identity else ["git"]
    command.extend(args)
    return subprocess.run(command, cwd=ROOT, capture_output=True, text=True)


def publish():
    branch = git("branch", "--show-current")
    name = branch.stdout.strip()
    if branch.returncode != 0 or name != "main":
        console("This folder is not on the main branch, so the site was not published.")
        if branch.stderr.strip():
            console(branch.stderr.strip())
        return 1
    added = git(
        "add",
        "--",
        "data/raids.json",
        "data/changelog.json",
        "data/spell_status.json",
        "Info/FoF_Raid_Spells.xlsx",
        "Info/FoF_Raid_Mechanics.docx",
        "Info/NonFoF_RaidSpells.txt",
        "Info/Forum Posts",
        "Info/Chronicles of War.txt",
        "Info/Scorn, Queen of Thorns.txt",
        "Info/SirenSisters_Missingspells.txt",
        "Info/Moruuk and Sorshkah.txt",
        "Info/Fractured Vazaelle.txt",
        "Info/Taurlton, the Doorman.txt",
        "js/app.js",
        "scripts/AuditAndAmend.py",
        "scripts/sync_word_effects.py",
        "scripts/apply_spell_exclusions.py",
        "scripts/spell_notes.py",
        "scripts/spell_changelog.py",
        "scripts/build_spreadsheet.py",
        "css/site.css",
        "index.html",
    )
    if added.returncode != 0:
        console(added.stderr.strip() or "The site files could not be prepared for publishing.")
        return 1
    if git("diff", "--cached", "--quiet").returncode == 0:
        console("There is nothing new to publish.")
        return 0
    committed = git(
        "commit",
        "-m",
        "Update the site from the latest forum posts and live spell pages.",
        identity=True,
    )
    if committed.returncode != 0:
        console(committed.stderr.strip() or committed.stdout.strip() or "The changes could not be committed.")
        return 1
    console("Publishing to GitHub...")
    pushed = git("push", "origin", "HEAD")
    if pushed.returncode != 0:
        console(pushed.stderr.strip() or pushed.stdout.strip() or "GitHub did not accept the update.")
        console("The commit is saved on this computer, but it was not published.")
        return 1
    console("Published to GitHub.")
    return 0


def audit(session, spells_only=False, publish_changes=False):
    started = datetime.now().strftime("%Y-%m-%d %H:%M")
    log = [f"AuditAndAmend {started}", ""]
    console("Backing up the current site...")
    backup = backup_site()
    data = load_raids()
    if spells_only:
        log.append("Forum posts")
        log.append("  Skipped. This run updates live spell data only.")
        names, forum_changes, staff_notes = [], 0, []
    else:
        names, forum_changes, staff_notes = audit_forums(session, data, log)
    spell_changes = audit_spells(session, data, names, log, staff_notes)
    recorded = record_spell_changes(spell_changes)
    changed = bool(forum_changes or spell_changes)
    log.append("")
    if changed:
        RAIDS_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        console("Applying spell exclusions...")
        apply_exclusions()
        console("Rebuilding the spreadsheet...")
        build_workbook()
        console("Updating the Word writeup...")
        sync_word()
        log.append("Updated the webpage data, spreadsheet, and Word writeup.")
        if recorded:
            log.append("Recorded the spell-data changes in the changelog.")
        if not publish_changes:
            log.append(f"Backup: {backup}")
            log.append("Run RestoreBackup.bat to put the site back to this backup.")
    else:
        shutil.rmtree(backup, ignore_errors=True)
        log.append("No changes. The webpage and spreadsheet were left as they were.")
        log.append("Updated the last-checked date.")
    path = write_log(log)
    console("")
    console("\n".join(log))
    console(f"\nLog: {path}")
    if publish_changes or (changed and ask_yes("Publish these changes to GitHub? (Y/N) ")):
        return publish()
    if changed:
        console("The changes are saved on this computer. They were not published.")
        console(f"Backup: {backup}")
        console("Run RestoreBackup.bat to put the site back.")
    return 0


def firefox_profile():
    root = Path(os.environ.get("APPDATA", "")) / "Mozilla" / "Firefox"
    ini_path = root / "profiles.ini"
    if not ini_path.is_file():
        return None
    parser = configparser.RawConfigParser()
    parser.optionxform = str
    parser.read(ini_path, encoding="utf-8")

    def resolve(path, relative):
        folder = Path(path)
        if relative and not folder.is_absolute():
            folder = root / folder
        return folder if (folder / "cookies.sqlite").is_file() else None

    for section in parser.sections():
        if section.startswith("Install") and parser.has_option(section, "Default"):
            found = resolve(parser.get(section, "Default"), True)
            if found:
                return found
    for section in parser.sections():
        if not parser.has_option(section, "Path"):
            continue
        if parser.has_option(section, "Default") and parser.get(section, "Default") == "1":
            relative = parser.get(section, "IsRelative", fallback="1") == "1"
            found = resolve(parser.get(section, "Path"), relative)
            if found:
                return found
    for section in parser.sections():
        if parser.has_option(section, "Path") and parser.get(section, "Name", fallback="") == "default-release":
            relative = parser.get(section, "IsRelative", fallback="1") == "1"
            found = resolve(parser.get(section, "Path"), relative)
            if found:
                return found
    return None


def load_cookies(profile):
    try:
        return cookie_rows(profile, copied=True)
    except (OSError, sqlite3.OperationalError):
        return cookie_rows(profile, copied=False)


def cookie_rows(profile, copied):
    temp = None
    if copied:
        temp = Path(tempfile.mkdtemp(prefix="fof-cookies-"))
        try:
            for name in ("cookies.sqlite", "cookies.sqlite-wal", "cookies.sqlite-shm"):
                source = profile / name
                if source.is_file():
                    shutil.copy2(source, temp / name)
            if not (temp / "cookies.sqlite").is_file():
                raise FileNotFoundError(profile / "cookies.sqlite")
            database = sqlite3.connect(temp / "cookies.sqlite")
        except Exception:
            shutil.rmtree(temp, ignore_errors=True)
            raise
    else:
        database = sqlite3.connect(f"{(profile / 'cookies.sqlite').as_uri()}?mode=ro&nolock=1", uri=True)
    try:
        columns = {row[1] for row in database.execute("PRAGMA table_info(moz_cookies)")}
        needed = {"host", "name", "value", "path", "expiry", "isSecure"}
        if not needed.issubset(columns):
            raise sqlite3.OperationalError("Firefox cookie table is missing columns")
        accessed = "lastAccessed" if "lastAccessed" in columns else "expiry"
        rows = database.execute(
            f"""
            SELECT host, name, value, path, expiry, isSecure, {accessed}
            FROM moz_cookies
            WHERE host LIKE '%everquest.com' OR host LIKE '%eqresource.com'
            """
        )
        cookies = []
        now = time.time()
        for host, name, value, path, expiry, secure, last_accessed in rows:
            if expiry and expiry < now:
                continue
            if not name:
                continue
            cookies.append({
                "host": host or "",
                "name": name,
                "value": value or "",
                "path": path or "/",
                "secure": bool(secure),
                "accessed": last_accessed or 0,
            })
    finally:
        database.close()
        if temp is not None:
            shutil.rmtree(temp, ignore_errors=True)
    cookies.sort(key=lambda cookie: cookie["accessed"], reverse=True)
    return cookies


def cookie_matches(cookie, host, path, secure):
    if cookie["secure"] and not secure:
        return False
    cookie_host = cookie["host"].lower()
    host = host.lower()
    if cookie_host.startswith("."):
        base = cookie_host[1:]
        if host != base and not host.endswith("." + base):
            return False
    elif cookie_host != host:
        return False
    cookie_path = cookie["path"] or "/"
    if cookie_path != "/" and path != cookie_path and not path.startswith(cookie_path.rstrip("/") + "/"):
        return False
    return True


def cookie_header(cookies, host, path, secure):
    chosen = {}
    for cookie in cookies:
        if not cookie_matches(cookie, host, path, secure):
            continue
        if cookie["name"] not in chosen:
            chosen[cookie["name"]] = cookie["value"]
    return "; ".join(f"{name}={value}" for name, value in chosen.items())


def stop(lines):
    for line in lines:
        console(line)
    path = write_log([
        f"AuditAndAmend {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "",
        *lines,
        "",
        "No changes. The webpage and spreadsheet were left as they were.",
    ])
    console(f"Log: {path}")
    return 1


def restore_main():
    found = backups()
    if not found:
        console("There are no backups to restore.")
        return 1
    console("Backups, newest first:")
    for index, path in enumerate(found, start=1):
        console(f"  {index}. {path.name}")
    console("Restore which backup? [1]")
    try:
        answer = input().strip()
    except EOFError:
        answer = ""
    if not answer:
        choice = 1
    elif answer.isdigit():
        choice = int(answer)
    else:
        choice = 0
    if not 1 <= choice <= len(found):
        console("That backup was not restored.")
        return 1
    folder = found[choice - 1]
    try:
        restore_backup(folder)
    except PermissionError:
        console("A site file is open in another program. Close it, then run RestoreBackup again.")
        return 1
    console(f"Restored the site from {folder.name}.")
    if ask_yes("Publish the restored site to GitHub? (Y/N) "):
        return publish()
    console("The restored site is on this computer. It was not published.")
    return 0


def main():
    if "--restore" in sys.argv:
        return restore_main()
    spells_only = "--spells-only" in sys.argv
    publish_changes = "--publish" in sys.argv
    profile = firefox_profile()
    cookies = []
    if not profile:
        if not spells_only:
            return stop([
                "Firefox does not have a saved login to read.",
                "Sign in with Firefox and choose to stay logged in, then run AuditAndAmend again.",
            ])
    else:
        try:
            cookies = load_cookies(profile)
        except sqlite3.OperationalError:
            if not spells_only:
                return stop([
                    "Firefox's saved login could not be read.",
                    "Close Firefox, then run AuditAndAmend again.",
                ])
            console("Firefox's saved login could not be read. Live spell files will still be checked.")
    if not spells_only:
        forum_login = any("everquest.com" in cookie["host"] for cookie in cookies)
        spell_login = any("eqresource.com" in cookie["host"] for cookie in cookies)
        if not forum_login and not spell_login:
            return stop([
                "Firefox has no saved login for the EverQuest forums or EQResource.",
                "Sign in with Firefox and choose to stay logged in, then run AuditAndAmend again.",
            ])
    try:
        return audit(Session(cookies), spells_only=spells_only, publish_changes=publish_changes)
    except Exception as exc:
        console(f"AuditAndAmend failed: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
