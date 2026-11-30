"""Session transcript export for the clickable transcript link (issue #8).

At checkpoint finalize the ending session's conversation is exported as a
readable HTML page plus a canonical Markdown file inside the checkpoint
dir; the successor session echoes the HTML's ``file://`` URL as one
``Transcript:`` line in its navigator panel.

This module is strictly best-effort: an export failure must never break
finalize, validation, or resume (P9-D7). Stdlib only, English strings.
"""

from __future__ import annotations

import base64
import html
import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from cc_continuity import atomic, paths


class Block(NamedTuple):
    """One conversation turn.

    ``images`` holds embeddable ``data:`` URIs for pasted attachments
    (issue #55); empty means no embeddable image (a plain text chip may
    still stand). The renderers also accept plain 3-tuples.
    """

    role: str
    text: str
    ts: str | None
    images: tuple[str, ...] = ()

_REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
_MULTI_NL = re.compile(r"\n{3,}")
_LIST_RE = re.compile(r"^\s*([-*]|\d+\.)\s+")
_SEP_ROW_RE = re.compile(r"^[\s:|-]+$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?[\s:|-]+\|[\s:|-]*$")

#: Protocol plumbing dropped outright (issue #54): slash-command XML,
#: task notifications, skill base-directory lines (plus the pre-existing
#: local-command/caveat noise). "Stop hook feedback:" is checked
#: separately - only CONTINUITY-bearing injections are dropped.
_NOISE_PREFIXES = ("<local-command", "Caveat:", "<command-name>",
                   "<command-message>", "<command-args>",
                   "<task-notification>", "Base directory for this skill:")
#: Image metadata lines from pasted attachments (issue #54); they fold
#: into a single chip so the image trace survives without the bulk.
_IMAGE_PREFIXES = ("[Image: source:", "[Image: original")
_IMAGE_CHIP = "\U0001f5bc image"
#: Dark filled photo glyph for chips whose image could not be embedded
#: (issue #64): it replaces the old emoji+"image" text trace with a solid
#: icon that is obvious at a glance. The pulse comes from _CHIP_PULSE_JS.
_IMG_ICON = ('<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 4h16'
             'a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V6a2 2 0 0 1'
             '2-2zm0 2v9.6l4.3-4.3 4.2 4.2L16 9l4 4V6H4zm11 2.5A1.5 1.5 0 '
             '1 1 13.5 9 1.5 1.5 0 0 1 15 8.5z" fill="#1b1f24"/></svg>')
#: Embeddable image bounds (issue #55): whitelisted media types and a
#: per-image base64 cap. Anything outside keeps a plain (non-clickable)
#: chip so the single-file export stays sane.
_IMG_MEDIA = ("image/png", "image/jpeg", "image/gif", "image/webp")
_MAX_IMG_B64 = 4_000_000
#: Path-only records (issue #56): extension -> media type for reading a
#: pasted image whose file is still sitting under ``.claude/image-cache``
#: (the directory is pruned later, so only the export can catch it).
_IMG_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
             ".gif": "image/gif", ".webp": "image/webp"}


def md_inline(s: str) -> str:
    """Inline markdown on escaped text: code spans, bold, italic."""
    s = html.escape(s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<i>\1</i>", s)
    return s


def _is_table_start(lines: list[str], i: int) -> bool:
    return ("|" in lines[i] and i + 1 < len(lines)
            and _TABLE_SEP_RE.match(lines[i + 1] or "x"))


def _image_uri(block: dict) -> str:
    """Data URI for an embeddable base64 image block (empty if not).

    Only whitelisted media types, ``source.type == "base64"`` and data
    within ``_MAX_IMG_B64`` embed (issue #55).
    """
    src = block.get("source")
    if not isinstance(src, dict) or src.get("type") != "base64":
        return ""
    media = src.get("media_type")
    data = src.get("data")
    if media not in _IMG_MEDIA or not isinstance(data, str) or not data:
        return ""
    if len(data) > _MAX_IMG_B64:
        return ""
    return f"data:{media};base64,{data}"


def _image_from_path(path: str) -> str:
    """Data URI for a pasted image whose file is still on disk (issue #56).

    Some records keep only the ``[Image: source: <path>]`` text line and
    no base64 block; the bytes live under ``.claude/image-cache`` until
    pruned, so the export (which runs at rotation time, minutes after the
    paste) reads them best-effort. Non-whitelisted extensions, anything
    unreadable, and data past ``_MAX_IMG_B64`` return an empty string so
    the chip stays plain.
    """
    p = Path(path)
    try:
        media = _IMG_MIME.get(p.suffix.lower())
        if media is None or not p.is_file():
            return ""
        data = base64.b64encode(p.read_bytes()).decode("ascii")
    except OSError:
        return ""
    if not data or len(data) > _MAX_IMG_B64:
        return ""
    return f"data:{media};base64,{data}"


def md_to_html(md: str) -> str:
    """Block-level markdown subset to an HTML fragment.

    Fenced code to <pre>, ``#``..``######`` to h2..h6 (h1 maps to h2),
    pipe tables (first row <th>), ``-``/``*``/``1.`` lists, consecutive
    plain lines joined into one <p>. Unrecognized input is escaped text,
    never live HTML.
    """
    out: list[str] = []
    lines = md.splitlines()
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.strip().startswith("```"):
            code = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            i += 1
            out.append("<pre>" + html.escape("\n".join(code)) + "</pre>")
            continue
        if ln.startswith("#"):
            lvl = min(len(ln) - len(ln.lstrip("#")) + 1, 6)
            out.append(f"<h{lvl}>" + md_inline(ln.lstrip("#").strip()) + f"</h{lvl}>")
            i += 1
            continue
        if _is_table_start(lines, i):
            rows: list[list[str]] = []
            while i < len(lines) and "|" in lines[i]:
                if not _SEP_ROW_RE.match(lines[i].strip().strip("|")):
                    rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            tbl = ["<table>"]
            for n, r in enumerate(rows):
                tag = "th" if n == 0 else "td"
                tbl.append("<tr>" + "".join(f"<{tag}>{md_inline(c)}</{tag}>" for c in r) + "</tr>")
            out.append("".join(tbl) + "</table>")
            continue
        if _LIST_RE.match(ln):
            ordered = bool(re.match(r"^\s*\d+\.", ln))
            items = []
            while i < len(lines) and _LIST_RE.match(lines[i]):
                items.append("<li>" + md_inline(_LIST_RE.sub("", lines[i]).strip()) + "</li>")
                i += 1
            tag = "ol" if ordered else "ul"
            out.append(f"<{tag}>" + "".join(items) + f"</{tag}>")
            continue
        if ln.strip():
            para = []
            while (i < len(lines) and lines[i].strip()
                   and not lines[i].startswith("#")
                   and not lines[i].strip().startswith("```")
                   and not _is_table_start(lines, i) and not _LIST_RE.match(lines[i])):
                para.append(lines[i].strip())
                i += 1
            out.append("<p>" + md_inline(" ".join(para)) + "</p>")
            continue
        i += 1
    return "\n".join(out)


def parse_conversation(lines: list[str]) -> list[Block]:
    """Text turns of user/assistant records in order, noise removed.

    Unparseable JSONL lines are skipped silently; tool-use payloads,
    system/summary records, ``<system-reminder>`` spans, and protocol
    plumbing (slash-command XML, task notifications, Continuity Stop-hook
    feedback, skill base-directory lines, ``No response requested.``)
    never reach the output (issue #54). The CONTINUITY RESUME blob and
    CC's "Continue from where you left off." prompt collapse to one-line
    anchors; image metadata lines fold into a ``🖼 image`` chip (runs of
    chips collapse to one, their galleries merge; a chip-only record that
    embeds nothing right behind a block with a gallery folds into it
    instead of opening a dead chip, issue #59). Embeddable base64
    image blocks attach to the block as ``data:`` URIs for the lightbox
    (issue #55); records that only carry the ``[Image: source: <path>]``
    line read the file from disk when it is still present (issue #56).
    Runs of 3+ newlines in assistant text collapse to exactly two.
    """
    out: list[Block] = []
    for raw in lines:
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(rec, dict) or rec.get("type") not in ("user", "assistant"):
            continue
        content = (rec.get("message") or {}).get("content")
        imgs: list[str] = []
        if isinstance(content, str):
            parts = [content]
        elif isinstance(content, list):
            parts = [b.get("text", "") for b in content
                     if isinstance(b, dict) and b.get("type") == "text"]
            for b in content:
                if isinstance(b, dict) and b.get("type") == "image":
                    uri = _image_uri(b)
                    if uri:
                        imgs.append(uri)
        else:
            continue
        text = "\n".join(t for t in parts if t and t.strip())
        if not text and not imgs:
            continue
        if text:
            text = _REMINDER_RE.sub("", text).strip()
        had_image = False
        if text:
            if text.startswith(_NOISE_PREFIXES):
                # Issue #117: CC's skill-invocation sibling carries the
                # pasted base64 image beside the noise line; the text
                # drops but the collected imgs must survive into the
                # chip path below instead of vanishing with the noise.
                text = ""
            else:
                # Real records are "Stop hook feedback:\nCONTINUITY ...";
                # only these injections drop, other hook feedback survives
                # (issue #54).
                if text[:120].replace("\n", " ").startswith(
                        "Stop hook feedback: CONTINUITY"):
                    continue
                if (rec["type"] == "assistant"
                        and text.startswith("No response requested.")):
                    continue
                # Image metadata lines become a chip; human text in a mixed
                # record survives without them (issue #54).
                kept = []
                src_paths: list[str] = []
                for ln in text.split("\n"):
                    if ln.startswith(_IMAGE_PREFIXES):
                        had_image = True
                        # Path-only records (issue #56): collect the disk
                        # path unless a base64 block already embeds this
                        # record.
                        if not imgs and ln.startswith("[Image: source:"):
                            p = ln.split("source:", 1)[1].strip()
                            if p.endswith("]"):
                                p = p[:-1].strip()
                            if p:
                                src_paths.append(p)
                    else:
                        kept.append(ln)
                text = "\n".join(kept).strip()
                for p in src_paths:
                    uri = _image_from_path(p)
                    if uri:
                        imgs.append(uri)
        if not text:
            if not had_image and not imgs:
                continue
            if not imgs and out and out[-1].images:
                # CC writes one paste as two records (base64 + a path-only
                # sibling). If the cache was pruned before the export the
                # sibling can embed nothing; opening a dead chip right
                # next to the live gallery is worse than folding it in
                # (issue #59).
                continue
            rec_ts = rec.get("timestamp")
            if (imgs and out and out[-1].images
                    and isinstance(rec_ts, str)
                    and out[-1].ts == rec_ts
                    and len(out[-1].images) == len(imgs)):
                # While the image cache is on disk, CC's isMeta sibling of
                # a paste embeds the very same images the base64 record
                # already showed. Same timestamp plus equal image count
                # marks the same paste, not a second one (issue #72).
                continue
            text = _IMAGE_CHIP
            if out and out[-1].text == _IMAGE_CHIP:
                # Fold the run: merge the galleries into one chip.
                if imgs:
                    out[-1] = out[-1]._replace(
                        images=out[-1].images + tuple(imgs))
                continue
        if text.startswith("CONTINUITY RESUME cp-"):
            m = re.search(r"cp-(\d{3})", text)
            tag = f"cp-{m.group(1)} " if m else ""
            text = f"↻ CONTINUITY RESUME {tag}· handoff.md"
        elif text.startswith("Continue from where you left off."):
            text = "↻ CC resume"
        if rec["type"] == "assistant":
            text = _MULTI_NL.sub("\n\n", text)
        ts = rec.get("timestamp")
        out.append(Block(rec["type"], text,
                         ts if isinstance(ts, str) else None, tuple(imgs)))
    return out


#: Approved v5 visual design (user-approved 2026-11-06), ported from the
#: throwaway spike; light vars + explicit dark theme + auto via
#: prefers-color-scheme. ASCII only.
_CSS = """
:root{--bg:#fff;--fg:#1b1f24;--muted:#5b6672;--hdr:#f6f8fa;--line:#d8dee4;--user:#cde7d6;--userbg:#dcefe2;--userfg:#166f31;--asst:#eef2fb;--asstfg:#2f5fa8;--mark:#fff1a8;--code:#f0f2f5;--pre-bg:#0d1117;--pre-fg:#e6edf3;--acc0:#2f5fa8;--acc1:#1a7f37;--acc2:#9a6700;--acc3:#8250df;--accbg0:#eaf1fb;--accbg1:#e9f6ec;--accbg2:#faf3e0;--accbg3:#f4eefc}
[data-theme=dark]{--bg:#0d1117;--fg:#d5dde6;--muted:#8b949e;--hdr:#161b22;--line:#30363d;--user:#2a4d36;--userbg:#1e3a29;--userfg:#7ce09a;--asst:#151d2b;--asstfg:#8db3f5;--mark:#8a6d1a;--code:#1f2530;--pre-bg:#010409;--pre-fg:#e6edf3;--acc0:#79c0ff;--acc1:#56d364;--acc2:#e3b341;--acc3:#d2a8ff;--accbg0:#10233a;--accbg1:#0e2a18;--accbg2:#2b2410;--accbg3:#241633}
@media(prefers-color-scheme:dark){html[data-theme=auto]{--bg:#0d1117;--fg:#d5dde6;--muted:#8b949e;--hdr:#161b22;--line:#30363d;--user:#2a4d36;--userbg:#1e3a29;--userfg:#7ce09a;--asst:#151d2b;--asstfg:#8db3f5;--mark:#8a6d1a;--code:#1f2530;--pre-bg:#010409;--pre-fg:#e6edf3;--acc0:#79c0ff;--acc1:#56d364;--acc2:#e3b341;--acc3:#d2a8ff;--accbg0:#10233a;--accbg1:#0e2a18;--accbg2:#2b2410;--accbg3:#241633}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15.5px/1.6 -apple-system,system-ui,"Segoe UI",Roboto,sans-serif}
header{position:sticky;top:0;background:var(--hdr);border-bottom:1px solid var(--line);padding:10px 22px;z-index:9;box-shadow:0 1px 4px rgba(0,0,0,.06)}
.hd{font-size:13px;color:var(--muted);display:grid;overflow:hidden;max-height:600px;transition:max-height .18s ease,opacity .18s ease;grid-template-columns:max-content 1fr max-content 1fr;gap:6px 14px;align-items:center}
.hd .k{font-weight:600;color:var(--fg)}
.hd .v{color:var(--fg);font-weight:600;padding-left:2px}
.row2{display:flex;gap:12px;align-items:center;margin-top:6px;grid-column:1/3;flex-wrap:wrap}
.qbox{width:360px;max-width:100%;padding:7px 12px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--fg);font-size:14px}
label{font-size:13px;color:var(--fg);font-weight:600;white-space:nowrap}
button{padding:6px 12px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--fg);cursor:pointer;font-size:13px}
button:hover{border-color:var(--muted)}
select{padding:6px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--fg);font-size:13px;max-width:340px}
select:disabled{opacity:.55}
#stats{font-size:12px;color:var(--muted);min-width:140px}
header .hdmini{display:none;align-items:center;gap:10px;font-size:13px}
header.mini .hd{max-height:0;opacity:0;overflow:hidden;pointer-events:none}
header.mini .hdmini{display:flex}
body.split header.mini .hdmini{width:calc(50% - 36px)}
#panelsbtn,#panelbtn{position:absolute;left:50%;transform:translateX(-50%)}
#panelsbtn,#panelbtn{color:#d1242f}
[data-theme=dark] #panelsbtn,[data-theme=dark] #panelbtn{color:#ff7b72}
main.split{max-width:none;display:flex;gap:28px;zoom:.75;padding-bottom:10px}
main.split .panewrap{flex:1 1 50%;min-width:0;position:relative;display:flex}
main.split .panewrap .pane{flex:1 1 auto;min-width:0;overflow-y:auto}
.pagebadge{position:absolute;top:8px;right:12px;z-index:6;pointer-events:none;opacity:0;transition:opacity .4s ease;background:var(--hdr);color:var(--fg);border:1px solid var(--line);border-radius:8px;padding:3px 12px;font-size:20px;font-weight:700;box-shadow:0 1px 4px rgba(0,0,0,.18)}
main:not(.split) .pagebadge{display:none}
main.merge .sesshd{margin:30px 0 8px;padding:8px 12px;border-left:4px solid var(--line);background:var(--bg);color:var(--fg);font-size:1.05em;width:auto;display:flex;align-items:baseline;cursor:pointer}
main.merge section.c0 .sesshd{border-left-color:var(--acc0);border-top:3px solid var(--acc0)}
main.merge section.c1 .sesshd{border-left-color:var(--acc1);border-top:3px solid var(--acc1)}
main.merge section.c2 .sesshd{border-left-color:var(--acc2);border-top:3px solid var(--acc2)}
main.merge section.c3 .sesshd{border-left-color:var(--acc3);border-top:3px solid var(--acc3)}
main.merge .sesshd{margin-bottom:2px}main.merge section.collapsed .ccin{display:none}main.merge .ccchev{width:6px;height:6px;border-right:2px solid var(--line);border-bottom:2px solid var(--line);transform:rotate(45deg);margin-right:8px;flex:none;transition:transform .15s ease}main.merge section.collapsed .ccchev{transform:rotate(-45deg)}main.merge .ccblk{margin-left:auto;font-weight:400;font-size:.75em;color:var(--muted)}
main.merge.split .sesshd{position:sticky;top:0;z-index:5;margin:0}main.merge.split .ccin>.block:last-of-type{margin-bottom:0}main.merge .ccin{border-left:3px solid transparent;padding-left:10px;margin-left:2px}
main.merge section.c0 .ccin{border-left-color:var(--acc0)}
main.merge section.c1 .ccin{border-left-color:var(--acc1)}
main.merge section.c2 .ccin{border-left-color:var(--acc2)}
main.merge section.c3 .ccin{border-left-color:var(--acc3)}
main.merge .ccph{min-height:24px;color:#8a8a8a;font-style:italic}
main{max-width:1160px;margin:0 auto;padding:10px 28px 80px}
section.block{padding:6px 14px 12px;margin:10px 0;border-radius:10px}
section.block.user{background:var(--userbg)}
section.block.asst{margin-left:46px;border-bottom:1px solid var(--line)}
h2{padding:3px 10px;border-radius:6px;font-size:13px;letter-spacing:.02em;margin:6px 0 8px;width:max-content;display:inline-flex;align-items:baseline;gap:8px}
h2.user{background:var(--user);color:var(--userfg)}
h2.asst{background:var(--asst);color:var(--asstfg)}
.ts{font-weight:normal;color:var(--muted);font-size:12px}
.ts:empty{display:none}
p{margin:.45em 0}
pre{background:var(--pre-bg);color:var(--pre-fg);padding:12px 14px;border-radius:8px;overflow-x:auto;font-size:13px;line-height:1.5}
code{background:var(--code);padding:1px 5px;border-radius:4px;font-size:.92em}
pre code{background:none;padding:0}
ul,ol{margin:.45em 0;padding-left:1.5em}li{margin:.15em 0}
table{border-collapse:collapse;margin:10px 0}th,td{border:1px solid var(--line);padding:5px 10px}th{background:var(--hdr)}
mark{background:var(--mark);color:inherit;border-radius:2px;padding:0 1px}
.block.hidden{display:none}
.chipbtn{cursor:pointer;border:0;background:none;font:inherit;color:inherit;padding:0;margin:2px 8px 2px 2px;position:relative;display:inline-flex;vertical-align:middle}
.chipbtn img.chipimg{width:76px;height:auto;border-radius:7px;border:1px solid var(--line);display:block}
.chipbtn.imgicon{width:76px;height:54px;align-items:center;justify-content:center;background:#e6edf3;border:1px solid #b1bac4;border-radius:7px}
.chipbtn.imgicon svg{width:26px;height:26px;display:block}
.imgbadge{position:absolute;top:-7px;left:-7px;min-width:18px;height:18px;padding:0 3px;border-radius:9px;background:#1b1f24;color:#fff;font-size:11px;font-weight:700;display:flex;align-items:center;justify-content:center;border:2px solid var(--bg);box-shadow:0 1px 3px rgba(0,0,0,.4)}
.lb{position:fixed;inset:0;background:rgba(0,0,0,.85);z-index:60;display:flex;align-items:center;justify-content:center}
.lb[hidden]{display:none}
.lbb{display:flex;flex-direction:column;align-items:center;gap:10px;max-width:92vw}
.lbb img{max-width:92vw;max-height:80vh;border-radius:8px;background:#fff}
.lbn{display:flex;gap:10px;align-items:center}
.lbn[hidden]{display:none}
.lbn button,.lbx{background:#222b;border:1px solid #555;color:#fff;border-radius:6px;padding:4px 12px;font-size:15px;cursor:pointer}
.lbn span{color:#fff;font-size:14px}
.lbx{position:fixed;top:14px;right:18px}
#lbnote{color:#fff;font-size:15px;max-width:60ch;text-align:center;background:#222b;border:1px solid #555;border-radius:8px;padding:14px 18px;margin:0}
"""

#: In-page search (case-insensitive ``<mark>`` hits, optional block filter
#: that works in both checked and unchecked modes: every run unmarks and
#: clears ``hidden`` first) + theme cycle auto->light->dark in localStorage.
#: Ported verbatim from the approved v5 spike. ASCII only.
_JS = r"""
const esc=s=>s.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
let timer;const q=document.getElementById('q'),f=document.getElementById('f'),
st=document.getElementById('stats');
function unmark(b){b.querySelectorAll('mark').forEach(m=>m.replaceWith(...m.childNodes));b.normalize();}
function markBlock(b,re){let hits=0;const w=document.createTreeWalker(b,NodeFilter.SHOW_TEXT),nodes=[];
while(w.nextNode())nodes.push(w.currentNode);for(const t of nodes){const v=t.nodeValue;if(!v)continue;
let m,last=0,frag=null;re.lastIndex=0;while((m=re.exec(v))){if(!frag)frag=document.createDocumentFragment();
frag.append(v.slice(last,m.index));const mk=document.createElement('mark');mk.textContent=m[0];
frag.append(mk);last=m.index+m[0].length;hits++;}if(frag){frag.append(v.slice(last));t.replaceWith(frag);}}
return hits;}
function run(){const word=q.value.trim(),filter=f.checked;let tot=0,shown=0;
var am=activeMain();
if(word.length>=2&&am.classList.contains('merge'))am.querySelectorAll('.ccph:not([data-load])').forEach(ccPh);
const blocks=[].slice.call(am.querySelectorAll('.block'));
for(const b of blocks){unmark(b);b.classList.remove('hidden');
if(word.length<2)continue;
const re=new RegExp(esc(word),'gi');const h=markBlock(b,re);tot+=h;
if(filter){if(h)shown++;else b.classList.add('hidden');}}
st.textContent=word.length<2?'':(tot?`${tot} marks / ${filter?shown:blocks.length} blocks`:'no results');}
q.addEventListener('input',()=>{clearTimeout(timer);timer=setTimeout(run,150);});
f.addEventListener('change',run);
const bt=document.getElementById('t'),root=document.documentElement;
const modes=['auto','light','dark'];let i=+(localStorage.getItem('th')||0);
root.dataset.theme=modes[i];bt.textContent='theme: '+modes[i];
bt.onclick=()=>{i=(i+1)%3;root.dataset.theme=modes[i];localStorage.setItem('th',i);bt.textContent='theme: '+modes[i];};
var hdEl=document.querySelector('header'),pb=document.getElementById('panelbtn'),ps=document.getElementById('panelsbtn');
function hcGet(){try{return localStorage.getItem('hc')==='1'}catch(e){return false}}
function hcSet(v){hdEl.classList.toggle('mini',v);try{localStorage.setItem('hc',v?'1':'0')}catch(e){}fitPanes();}
if(hcGet())hdEl.classList.add('mini');
ps.onclick=function(){hcSet(!hdEl.classList.contains('mini'))};
pb.onclick=function(){hcSet(false)};
hdEl.addEventListener('transitionend',function(e){if(e.target.classList&&e.target.classList.contains('hd'))fitPanes();});
var mn=document.querySelector('main'),sp=document.getElementById('sp');
function spGet(){try{return localStorage.getItem('sp')!=='0'}catch(e){return true}}
var spOn=spGet();sp.checked=spOn;mn.classList.toggle('split',spOn);document.body.classList.toggle('split',spOn);
sp.onchange=function(){spOn=sp.checked;mn.classList.toggle('split',sp.checked);document.body.classList.toggle('split',sp.checked);try{localStorage.setItem('sp',sp.checked?'1':'0')}catch(e){}fitPanes();};
var panes=[].slice.call(mn.querySelectorAll('.pane'));
function activeMain(){var mm=document.querySelector('main.merge');return mm||mn;}
function fitPanes(){var am=activeMain(),ps=[].slice.call(am.querySelectorAll('.pane'));if(!spOn){for(var k=0;k<ps.length;k++)ps[k].style.height='';return;}
var cs=getComputedStyle(am),pt=parseFloat(cs.paddingTop)||0,pb=parseFloat(cs.paddingBottom)||0;
var hh=hdEl.offsetHeight||0,h=Math.max(200,(window.innerHeight-hh)/0.75-(pt+pb));
for(var k=0;k<ps.length;k++)ps[k].style.height=h+'px';}
function visH(pn){var r=pn.getBoundingClientRect();var sc=r.height/(pn.clientHeight||1)||1;
var t0=Math.max(r.top,0),b0=Math.min(r.bottom,window.innerHeight||1e9);return Math.max(160,(b0-t0)/(sc||1));}
function panePages(pn){return Math.max(1,Math.ceil(pn.scrollHeight/visH(pn)));}
function wireBadge(pn,k,list){var t;pn.addEventListener('scroll',function(){var ch=visH(pn),all=0,off=0,mine=1;
for(var j=0;j<list.length;j++){var v=panePages(list[j]);all+=v;if(j<k){off+=v;}else if(j===k)mine=v;}
var cur=Math.min(mine,Math.floor((pn.scrollTop+ch/2)/ch)+1);
if(pn.scrollTop+ch>=pn.scrollHeight-2)cur=mine;
var g=Math.min(all,Math.max(1,cur+off));
if(!pn._pb){pn._pb=document.createElement('div');pn._pb.className='pagebadge';pn.parentElement.appendChild(pn._pb);}
var b=pn._pb;b.textContent=g+'/'+all;b.style.opacity='1';clearTimeout(t);
t=setTimeout(function(){b.style.opacity='0'},1000);},{passive:true});}
for(var k=0;k<panes.length;k++)wireBadge(panes[k],k,panes);
window.addEventListener('resize',fitPanes);
fitPanes();
"""


#: Manual month names for switcher labels: ``strftime("%b")`` follows the
#: machine locale and could emit a non-English month (hygiene requires
#: ASCII/English template strings).
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_STEM_DT_RE = re.compile(r"_(\d{4})-(\d{2})-(\d{2})-(\d{2})(\d{2})$")

#: Switcher client script: populate the ``#s`` select from the manifest
#: global (newest first, first ten plus the current page when it falls
#: outside), switch by navigating the SAME viewer template over file://
#: (XHR is blocked there; the loaded page re-runs search/theme itself).
_SWITCH_JS = r"""
(function(){var sel=document.getElementById('s');if(!sel)return;
var all=(window.CC_SESSIONS||[]),cur=sel.getAttribute('data-cur')||'',up=sel.getAttribute('data-up')||'';
function find(a,h){for(var i=0;i<a.length;i++){if(a[i].href===h)return a[i];}return null;}
var top=all.slice(0,10);
if(cur&&!find(top,cur)){top.push(find(all,cur)||{href:cur,label:'(current session)'});}
for(var k=0;k<top.length;k++){var o=document.createElement('option');
o.value=top[k].href;o.textContent=top[k].label;sel.appendChild(o);}
if(cur)sel.value=cur;
sel.disabled=all.length<2;
var lbl=document.getElementById('slbl');
if(lbl)lbl.textContent=all.length>1?'Sessions':'Session';
sel.onchange=function(){if(this.value)location.href=up+this.value;};})();
"""

#: Lightbox shell for the image chips (issue #55): one fixed overlay,
#: reused by every chip button. Injected only when images are embedded.
#: Why an image chip has no embeddable image (issue #66): shown by the
#: lightbox overlay when the dark icon chip is clicked. One fixed English
#: string; the icon chip carries it in data-note. ASCII only.
_IMG_NOTE = ("This image could not be embedded in the export. Its source "
             "file may have been removed from disk, exceeded the 4 MB "
             "embed cap, or uses an unsupported format.")
_LIGHTBOX = ('<div id="lb" class="lb" hidden>'
             '<button id="lbx" class="lbx">close</button>'
             '<div class="lbb"><img id="lbi" alt="">'
             '<p id="lbnote" hidden></p>'
             '<div class="lbn"><button id="lbp">&#8249; prev</button>'
             '<span id="lbc"></span>'
             '<button id="lbn">next &#8250;</button></div></div></div>')

#: Chip click opens the matching ``.lbg`` gallery in the overlay; prev/
#: next cycle with an ``i / n`` counter; close button, backdrop click or
#: Escape dismiss. ASCII only.
_LIGHTBOX_JS = r"""
(function(){var lb=document.getElementById('lb');if(!lb)return;
var img=document.getElementById('lbi'),ctr=document.getElementById('lbc'),g=null,n=0;
var note=document.getElementById('lbnote'),row=document.querySelector('.lbn');
function hide(){lb.hidden=true;g=null;if(note)note.hidden=true;img.hidden=false;if(row)row.hidden=false;}
function show(){if(!g)return;var a=g.querySelectorAll('img');if(!a.length){hide();return;}
n=(n+a.length)%a.length;img.src=a[n].getAttribute('src');
ctr.textContent=(n+1)+' / '+a.length;
if(row)row.hidden=a.length<2;}
document.addEventListener('click',function(e){var t=e.target;
var b=t.closest?t.closest('.chipbtn'):null;
if(b){var gid=b.getAttribute('data-g');
if(gid){g=document.getElementById(gid);if(!g)return;
n=parseInt(b.getAttribute('data-i')||'0',10)||0;
if(note)note.hidden=true;img.hidden=false;if(row)row.hidden=false;
lb.hidden=false;show();return;}
var nt=b.getAttribute('data-note');if(nt){g=null;img.hidden=true;
if(note){note.textContent=nt;note.hidden=false;}
if(row)row.hidden=true;lb.hidden=false;return;}
return;}
if(t.id==='lbp'){n--;show();return;}
if(t.id==='lbn'){n++;show();return;}
if(t.id==='lbx'||t===lb){hide();}});
document.addEventListener('keydown',function(e){if(lb.hidden)return;
if(e.key==='Escape'){hide();}
else if(e.key==='ArrowLeft'){n--;show();}
else if(e.key==='ArrowRight'){n++;show();}});})();
"""

#: Continuous pulse for every image chip (issue #64): a JS timer keeps the
#: thumbnails blinking even when the OS "reduce motion" setting suppresses
#: CSS keyframe animations. The phase lives in the closure so all chips
#: pulse in sync. Injected whenever the export contains at least one chip.
#: ASCII only.
_CHIP_PULSE_JS = r"""
(function(){var els=document.querySelectorAll('.chipbtn');if(!els.length)return;
var ph=0;setInterval(function(){ph+=0.11;var s=0.5+0.5*Math.sin(ph);
var o=(0.32+0.68*s).toFixed(3),sc=(0.94+0.06*s).toFixed(3);
for(var i=0;i<els.length;i++){els[i].style.opacity=o;
els[i].style.transform='scale('+sc+')';}},45);})();
"""


def _session_entry(html_path: Path, project_dir: Path) -> dict:
    """One manifest entry; ``_k`` is the private sort key (datetime)."""
    stem = html_path.stem
    m = _STEM_DT_RE.search(stem)
    dt = None
    if m:
        try:
            dt = datetime(*[int(g) for g in m.groups()])
        except ValueError:
            dt = None
    if dt is None:
        dt = datetime.fromtimestamp(html_path.stat().st_mtime)
        label = stem
    else:
        label = f"{stem[:m.start()]} - {dt:%d} {_MONTHS[dt.month - 1]} {dt:%H:%M}"
    return {"href": html_path.relative_to(project_dir).as_posix(),
            "label": label, "_k": dt}


def collect_sessions(project_dir: Path) -> list[dict]:
    """Every exported session HTML of one project, newest first.

    Scans ``<project>/sessions/*/checkpoint/*.html``. Labels come from the
    stem's ``_YYYY-MM-DD-HHMM`` tail (``name - DD Mon HH:MM``); a stem
    without a parseable tail falls back to the raw stem with file mtime.
    Unreadable files are skipped.
    """
    entries = []
    for p in project_dir.glob("sessions/*/checkpoint/*.html"):
        try:
            entries.append(_session_entry(p, project_dir))
        except OSError:
            continue
    entries.sort(key=lambda e: e["_k"], reverse=True)
    return [{"href": e["href"], "label": e["label"]} for e in entries]


def render_manifest(entries: list[dict]) -> str:
    """``sessions.js`` body: one global assignment, ASCII JSON only."""
    return ("window.CC_SESSIONS="
            + json.dumps(entries, ensure_ascii=True, separators=(",", ":")) + ";\n")


def _checkpoint_project(dest_dir: Path) -> tuple[Path, str] | None:
    """``(project_dir, '../' prefix)`` when dest_dir is a real checkpoint
    dir (``<project>/sessions/<NNN>/checkpoint``); ``None`` otherwise.
    The page sits three levels under the project, hence ``../../../``."""
    try:
        if dest_dir.name != "checkpoint":
            return None
        if dest_dir.parents[1].name != "sessions" or not dest_dir.parents[0].name.isdigit():
            return None
        return dest_dir.parents[2], "../../../"
    except IndexError:
        return None


def update_sessions_manifest(dest_dir: Path) -> None:
    """Best-effort refresh of ``<project>/sessions.js`` after one export.

    Never raises (P9-D7): a manifest problem is one debug line; the export
    pair stands on its own.
    """
    try:
        ctx = _checkpoint_project(dest_dir)
        if ctx is None:
            return
        project, _up = ctx
        body = render_manifest(collect_sessions(project))
        atomic.write_bytes_fsync(project / "sessions.js", body.encode("utf-8"))
    except Exception:
        debug_log(f"manifest skipped: sessions.js for {dest_dir}")


def _ts_hms(ts: str | None) -> str:
    """Local HH:MM:SS for an ISO-8601 timestamp; empty when absent or bad."""
    if not ts:
        return ""
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone().strftime("%H:%M:%S")
    except ValueError:
        return ""


#: Max bytes read from the end of a transcript by the clock helpers. The
#: prompt path must stay fast even when a session grew a huge transcript
#: (base64 tool payloads), so only the tail is ever read (issue #44).
_TAIL_BYTES = 1_000_000


def _tail_lines(path, tail: int = 400) -> list[str] | None:
    """Last ``tail`` lines of a JSONL file, reading at most
    ``_TAIL_BYTES`` bytes from the end. ``None`` when unreadable (missing
    file, directory, bad path type). A partial first line from a mid-line
    read boundary simply fails the caller's JSON parse and is skipped."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - _TAIL_BYTES))
            chunk = fh.read().decode("utf-8", "replace")
    except (OSError, TypeError, AttributeError):
        return None
    return chunk.splitlines()[-tail:]


def _last_turn_ts(path, *, tail: int = 400):
    """``(user_ts, first_reply_ts, last_reply_ts)`` of the LAST genuine
    user turn, or ``None`` when no readable pair exists. Records whose
    content is only tool_result blocks ride along with the turn and never
    reset the prompt time."""
    lines = _tail_lines(path, tail=tail)
    if lines is None:
        return None
    user_ts = start_ts = last_ts = None
    for raw in lines:
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        t = rec.get("type")
        ts = rec.get("timestamp")
        if t == "user":
            content = (rec.get("message") or {}).get("content")
            if isinstance(content, list) and all(
                    isinstance(b, dict) and b.get("type") == "tool_result"
                    for b in content):
                continue  # a tool result is not a new prompt
            user_ts, start_ts, last_ts = ts, None, None
        elif t == "assistant" and user_ts is not None:
            if start_ts is None:
                start_ts = ts
            last_ts = ts
    if not (user_ts and start_ts and last_ts):
        return None
    return user_ts, start_ts, last_ts


def prev_reply_clock(path, *, tail: int = 400) -> str | None:
    """``prev reply HH:MM:SS -> HH:MM:SS (2m34s)`` for the LAST genuine
    user turn (issue #44), machine-local, from CC's own transcript JSONL
    tail so the timing matches the transcript HTML export. The duration
    spans prompt send to final reply, so it reads as the task's wall
    time: ``47s`` under a minute, ``2m34s`` beyond. Missing file, bad
    path type or no readable user/assistant pair -> None (never raises);
    the UserPromptSubmit hook then shows the prompt clock alone."""
    ts = _last_turn_ts(path, tail=tail)
    if ts is None:
        return None
    user_ts, start_ts, last_ts = ts
    s, e = _ts_hms(start_ts), _ts_hms(last_ts)
    if not (s and e):
        return None
    try:
        dur = (datetime.fromisoformat(str(last_ts).replace("Z", "+00:00"))
               - datetime.fromisoformat(str(user_ts).replace("Z", "+00:00")))
    except ValueError:
        return None
    secs = max(int(dur.total_seconds()), 0)
    return f"prev reply {s} -> {e} ({_fmt_secs(secs)})"


def _fmt_secs(secs: int, sep: str = "") -> str:
    """``47s`` under a minute, ``2m34s`` beyond, ``1h2m3s`` past an hour
    (zero-padded seconds). ``sep`` sits between units (issue #51: the
    HUD passes ``" "``; the prompt clock keeps the compact ``""``)."""
    if secs < 60:
        return f"{secs}s"
    if secs < 3600:
        return f"{secs // 60}m{sep}{secs % 60:02d}s"
    h, rem = divmod(secs, 3600)
    return f"{h}h{sep}{rem // 60}m{sep}{rem % 60:02d}s"


def prev_task_duration(path, *, tail: int = 400) -> str | None:
    """Wall time of the LAST genuine user turn as ``39m 15s`` (issues #45, #51):
    prompt send to final reply, the same span ``prev_reply_clock``
    reports. For the status line HUD, which shows it the moment the turn
    ends. Missing file, bad path type or no readable user/assistant pair
    -> None (never raises); the HUD then simply omits the segment."""
    ts = _last_turn_ts(path, tail=tail)
    if ts is None:
        return None
    user_ts, _start_ts, last_ts = ts
    try:
        dur = (datetime.fromisoformat(str(last_ts).replace("Z", "+00:00"))
               - datetime.fromisoformat(str(user_ts).replace("Z", "+00:00")))
    except ValueError:
        return None
    return _fmt_secs(max(int(dur.total_seconds()), 0), sep=" ")


def _meta_val(meta: dict, key: str) -> str:
    """Escaped meta value for the header, ``n/a`` when missing."""
    val = meta.get(key)
    if val is None or val == "":
        return "n/a"
    return html.escape(str(val))


def _split_panes(sections: list[str], weights: list[int]) -> tuple[str, str]:
    """Split block sections into the two split-view panes (issue #102).

    Reading order is kept: the left pane takes blocks until it holds at
    least half the total weight, the right pane gets the rest. Weight is
    the block's text length (callers must NOT pass rendered section
    length: image data URIs would swallow the whole scale). The CSS
    multi-column flow balanced heights at paint time; this proxy keeps the
    two columns visually even in plain Python. Both panes are always
    emitted (empty strings included) so the split toggle keeps working on
    short transcripts.
    """
    total = sum(weights)
    left: list[str] = []
    taken = 0
    for section, w in zip(sections, weights):
        left.append(section)
        taken += w
        if taken * 2 >= total:
            break
    cut = len(left)
    return "".join(left), "".join(sections[cut:])


#: Issue #109: "Merge all sessions". The checkbox mounts every session of
#: the project as one continuous DESC document (newest first) built from
#: the per-export sidecars (<stem>.content.js); sections lazy-mount via
#: IntersectionObserver so projects with hundreds of exports stay
#: responsive, ids get namespaced per session, and the original single
#: session view is never destroyed (unchecking restores it exactly).
_MERGE_JS = r"""
var mg=document.getElementById('mg'),mgMain=null;
function ccMergeBuild(){if(mgMain)return;if(!window.CC_SESSIONS||!window.CC_SESSIONS.length)return;var sw=document.getElementById('s'),up=(sw&&sw.getAttribute('data-up'))||'../../../';var seen={},ents=[];(window.CC_SESSIONS||[]).forEach(function(en){var m=en.href.match(/sessions\/(\d+)\//);if(!m)return;var n=+m[1];if(seen[n])return;seen[n]=1;ents.push({n:n,href:en.href,label:en.label});});if(!ents.length)return;var split=!!(sp&&sp.checked);var main=document.createElement('main');main.className='merge'+(split?' split':'');var pns=[],pw;for(pw=0;pw<2;pw++){var wr=document.createElement('div');wr.className='panewrap';var pn=document.createElement('div');pn.className='pane';wr.appendChild(pn);main.appendChild(wr);pns.push(pn);}var half=Math.ceil(ents.length/2);ents.forEach(function(en,i){var side=i<half?0:1,pn=pns[side];var sec=document.createElement('section');sec.id='ms'+en.n;sec.className='c'+(en.n%4);var h=document.createElement('h2');h.className='sesshd';var cv=document.createElement('span');cv.className='ccchev';cv.setAttribute('aria-expanded','true');h.appendChild(cv);h.appendChild(document.createTextNode(en.label+' (cp-'+en.n+')'));var bg=document.createElement('span');bg.className='ccblk';h.appendChild(bg);h.onclick=function(){var c=sec.classList.toggle('collapsed');cv.setAttribute('aria-expanded',c?'false':'true');};sec.appendChild(h);var ph=document.createElement('div');ph.className='ccph';ph.textContent='loading...';ph.setAttribute('data-src',up+en.href.replace(/\.html$/,'.content.js'));sec.appendChild(ph);pn.appendChild(sec);if(split){ccPaneObserver(pn).observe(ph);}else{ccIo.observe(ph);}});mgMain=main;var mnp=document.querySelector('main');mnp.style.display='none';mnp.parentNode.insertBefore(main,mnp.nextSibling);for(pw=0;pw<pns.length;pw++)wireBadge(pns[pw],pw,pns);fitPanes();}
function ccMergeClear(){if(mgMain){mgMain.remove();mgMain=null;}var mnp=document.querySelector('main');if(mnp)mnp.style.display='';fitPanes();}
function ccPaneObserver(pn){if(!pn._co){pn._co=new IntersectionObserver(function(es){es.forEach(function(e){if(e.isIntersecting){pn._co.unobserve(e.target);ccPh(e.target);}});},{root:pn,rootMargin:'600px'});}return pn._co;}
function ccPh(ph){if(ph.getAttribute('data-load'))return;ph.setAttribute('data-load','1');var s=document.createElement('script');s.src=ph.getAttribute('data-src');s.onerror=function(){ph.textContent='(content not exported for merge - re-export after upgrade)';};document.head.appendChild(s);}
var ccIo=new IntersectionObserver(function(es){es.forEach(function(e){if(e.isIntersecting){ccIo.unobserve(e.target);ccPh(e.target);}});},{rootMargin:'600px'});
window.__ccMergePut=function(nnn,html){var sec=document.getElementById('ms'+nnn);if(!sec||sec.getAttribute('data-filled'))return;var t=document.createElement('template');t.innerHTML=html;var b=t.content,pre='s'+nnn+'-';b.querySelectorAll('[id]').forEach(function(el){el.id=pre+el.id;});b.querySelectorAll('[href]').forEach(function(el){var h=el.getAttribute('href')||'';if(h.length>1&&h.charAt(0)==='#')el.setAttribute('href','#'+pre+h.slice(1));});b.querySelectorAll('label[for]').forEach(function(el){el.setAttribute('for',pre+el.getAttribute('for'));});b.querySelectorAll('[data-g]').forEach(function(el){el.setAttribute('data-g',pre+el.getAttribute('data-g'));});var d=document.createElement('div');d.className='ccin';d.appendChild(b);sec.appendChild(d);var p=sec.querySelector('.ccph');if(p)p.remove();var cb=sec.querySelector('.ccblk');if(cb)cb.textContent=d.querySelectorAll('section.block').length+' block';sec.setAttribute('data-filled','1');if(q&&q.value.trim().length>=2){clearTimeout(timer);timer=setTimeout(run,250);}};
var sws=document.getElementById('s');if(sws){sws.addEventListener('change',function(){try{localStorage.removeItem('mg');}catch(e){}});}
if(mg){mg.onchange=function(){if(mg.checked)ccMergeBuild();else ccMergeClear();};if(mg.checked){ccMergeBuild();}}
if(sp){var sp0=sp.onchange;sp.onchange=function(){if(sp0)sp0();if(mgMain){mgMain.classList.toggle('split',sp.checked);fitPanes();}};}
"""


def _render_blocks(blocks: list[Block]) -> tuple[list[str], list[int],
                                                  list[str], bool]:
    """One rendered section per block, plus the split weights, the image
    galleries and the chip flag (issue #109: extracted from render_html so
    the merge sidecar reuses the exact chronological flow the page shows).
    """
    sections: list[str] = []
    weights: list[int] = []
    galleries: list[str] = []
    has_chips = False
    for role, text, ts, *rest in blocks:
        images = rest[0] if rest else ()
        cls = "user" if role == "user" else "asst"
        label = "User" if role == "user" else "Assistant"
        if images:
            # Issue #55: the chip opens a lightbox of the real pasted
            # images; data URIs keep the export a single HTML file.
            # Issue #64: the gallery shows as one thumbnail per image
            # (numbered to match the lightbox counter), all pulsing via
            # _CHIP_PULSE_JS so they are obvious at a glance.
            gid = f"lb-{len(galleries)}"
            galleries.append(
                f'<div class="lbg" id="{gid}" hidden>'
                + "".join(f'<img src="{html.escape(u, quote=True)}" alt="">'
                          for u in images) + "</div>")
            thumbs = "".join(
                f'<button class="chipbtn" data-g="{gid}" data-i="{k}"'
                f' aria-label="image {k + 1} of {len(images)}">'
                f'<img class="chipimg" src="{html.escape(u, quote=True)}"'
                f' alt=""><span class="imgbadge">{k + 1}</span></button>'
                for k, u in enumerate(images))
            has_chips = True
            body = thumbs if text == _IMAGE_CHIP else (
                md_to_html(text) + f"<p>{thumbs}</p>")
        elif text == _IMAGE_CHIP:
            # Issue #64: a pruned image's trace is a dark icon chip,
            # never the emoji+"image" wording.
            has_chips = True
            body = (f'<button class="chipbtn imgicon" '
                    f'data-note="{html.escape(_IMG_NOTE)}" '
                    f'aria-label="image could not be embedded">{_IMG_ICON}</button>')
        else:
            body = md_to_html(text)
        sections.append(
            f'<section class="block {cls}"><h2 class="{cls}">{label} '
            f'<span class="ts">{_ts_hms(ts)}</span></h2>'
            f'<div class="body">{body}</div></section>')
        weights.append(len(text))
    return sections, weights, galleries, has_chips


def render_html(blocks: list[Block], meta: dict) -> str:
    """One complete readable HTML page for the conversation (v5 design).

    ``meta`` keys (str unless noted): ``name, nnn, project, branch, head,
    model, ratio (float|None), stem, span``. Sticky labeled header, search
    + matching-blocks filter, theme toggle; user/assistant text blocks
    only, no block indices.
    """
    ratio = meta.get("ratio")
    ratio_s = "n/a" if ratio is None else f"{float(ratio):.1%}"
    ext = switch_js = ""
    # Unwired pages keep empty grid cells so auto-flow columns stay aligned.
    switch = "<span></span><span></span>"
    if meta.get("manifest_src"):
        src = html.escape(str(meta["manifest_src"]), quote=True)
        cur = html.escape(str(meta.get("self_href") or ""), quote=True)
        up = src[:src.rfind("/") + 1]
        ext = f'<script src="{src}"></script>\n'
        switch = (f'<label for="s" id="slbl">Sessions</label>'
                  f'<select id="s" data-cur="{cur}" data-up="{up}"></select>')
        switch_js = _SWITCH_JS
    sections, weights, galleries, has_chips = _render_blocks(blocks)
    pl, pr = _split_panes(sections, weights)
    return (
        '<!doctype html><html data-theme="auto"><head><meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
        f'<title>{_meta_val(meta, "stem")} - session transcript</title>'
        f'<style>{_CSS}</style></head><body>\n'
        '<header><div class="hd">\n'
        f'<span class="k">Session Name</span><span class="v">{_meta_val(meta, "name")} (cp-{_meta_val(meta, "nnn")})</span>\n'
        f'<span class="k">Model</span><span class="v">{_meta_val(meta, "model")}</span>\n'
        f'<span class="k">Project</span><span class="v">{_meta_val(meta, "project")}</span>\n'
        f'<span class="k">Ratio at rotation</span><span class="v">{ratio_s}</span>\n'
        f'<span class="k">Branch</span><span class="v">{_meta_val(meta, "branch")} @ {_meta_val(meta, "head")}</span>\n'
        f'<span class="k">Session Time</span><span class="v">{_meta_val(meta, "span")}</span>\n'
        '<label for="q">Search</label>\n'
        '<input type="search" id="q" class="qbox" '
        'placeholder="marks all matches, optional block filter">\n'
        f'{switch}\n'
        '<div class="row2"><label><input type="checkbox" id="f"> '
        'matching blocks only</label>\n'
        '<label><input type="checkbox" id="sp"> 2-column &#183; 75%</label>\n'
        '<label><input type="checkbox" id="mg" checked> Merge all sessions</label>\n'
        f'<button id="t">theme</button><span id="stats"></span><button id="panelsbtn" title="panel up">&#9650;</button></div></div>\n'
        f'<div class="hdmini" hidden><span class="v">&#8250; {_meta_val(meta, "name")} (cp-{_meta_val(meta, "nnn")})</span>'
        f'<button id="panelbtn" title="panel down">&#9660;</button></div></header>\n'
        f'<main class="split"><div class="panewrap"><div class="pane" id="pl">{pl}</div></div>'
        f'<div class="panewrap"><div class="pane" id="pr">{pr}</div></div></main>\n'
        f'{"".join(galleries)}'
        f'{_LIGHTBOX if galleries or has_chips else ""}'
        f'{ext}<script>{_JS}{switch_js}{_MERGE_JS}'
        f'{_LIGHTBOX_JS if galleries or has_chips else ""}'
        f'{_CHIP_PULSE_JS if has_chips else ""}</script></body>')


def resolve_transcript_path(metric: dict | None, root: Path, sid: str | None,
                            *, home: Path | None = None) -> Path | None:
    """Live transcript JSONL for a session: metric hit, derived fallback.

    The statusline metric's ``transcript_path`` wins when it is a non-empty
    str pointing at an existing file; otherwise derive
    ``<home>/.claude/projects/<cwd-slug>/<sid>.jsonl``. ``None`` when
    neither exists (B2: omit the line, never raise).
    """
    if isinstance(metric, dict):
        p = metric.get("transcript_path")
        if isinstance(p, str) and p and Path(p).is_file():
            return Path(p)
    if not sid:
        return None
    base = home if home is not None else Path.home()
    slug = re.sub(r"[^a-zA-Z0-9]", "-", str(root))
    derived = base / ".claude" / "projects" / slug / f"{sid}.jsonl"
    return derived if derived.is_file() else None


def debug_log(detail: str) -> None:
    """One ``errors.log`` line tagged ``transcript:``; never raises.

    Best-effort by contract: finalize's outer guard (Task 6) and every
    skip path inside this module log through here, so an export problem
    is a log line, never an exception (P9-D7).
    """
    try:
        with open(paths.logs_dir() / "errors.log", "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%dT%H:%M:%S%z')}] transcript: {detail}\n")
    except OSError:
        pass


def _parse_ts(ts: str | None) -> datetime | None:
    """Aware datetime for an ISO-8601 string, ``None`` when absent/bad."""
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def render_markdown(blocks: list[Block], meta: dict) -> str:
    """Canonical Markdown export: ``# <stem>`` title, then one section
    per block (``## User``/``## Assistant`` + local time + raw text)."""
    out = [f"# {meta.get('stem') or 'session'}", ""]
    for role, text, ts, *_ in blocks:
        label = "User" if role == "user" else "Assistant"
        clock = _ts_hms(ts)
        out.append(f"## {label}" + (f" {clock}" if clock else ""))
        out.append("")
        out.append(text)
        out.append("")
    return "\n".join(out)


def export_session(jsonl_path: Path, dest_dir: Path, meta: dict,
                   *, cap_bytes: int = 5 * 1024 * 1024,
                   final_dir: Path | None = None) -> str | None:
    """Best-effort readable export of one session JSONL (B3/B4).

    Reads at most ``cap_bytes`` (past the cap the trailing partial line is
    dropped and a final ``[truncated]`` block is appended), then writes
    ``<stem>.md`` and ``<stem>.html`` into ``dest_dir`` with fsync'd plain
    writes and returns the stem. ``span``/``stem`` are derived from the
    first/last block timestamps (local; ``stem`` falls back to now) and
    added to a meta copy. ``final_dir`` (issue #16): where the pair will
    live when ``dest_dir`` is only a staging dir (finalize's
    ``checkpoint.tmp-*``); the switcher wiring uses it and the in-place
    manifest refresh is skipped (the mover refreshes at the final dir).
    Never raises: unreadable source, empty parse, or
    any write failure logs one debug line, leaves no half-written pair,
    and returns ``None``.
    """
    try:
        try:
            oversize = jsonl_path.stat().st_size > cap_bytes
            with open(jsonl_path, "rb") as f:
                raw = f.read(cap_bytes)
        except OSError:
            debug_log(f"export skipped: unreadable source {jsonl_path}")
            return None
        lines = raw.decode("utf-8", errors="replace").splitlines()
        if oversize and lines:
            lines.pop()  # trailing partial line cut by the cap
        blocks = parse_conversation(lines)
        if not blocks:
            debug_log(f"export skipped: empty conversation {jsonl_path}")
            return None
        if oversize:
            blocks = blocks + [("assistant", "[truncated]", None)]
        first = last = None
        for _, _, ts, *_ in blocks:
            stamp = _parse_ts(ts)
            if stamp:
                first = first or stamp
                last = stamp
        name = meta.get("name") or "session"
        if first is not None:
            span = (f"{first.astimezone():%Y-%m-%d %H:%M} - "
                    f"{last.astimezone():%Y-%m-%d %H:%M}")
            stem = f"{name}_{first.astimezone():%Y-%m-%d-%H%M}"
        else:
            span = "n/a"
            stem = f"{name}_{datetime.now().astimezone():%Y-%m-%d-%H%M}"
        export_meta = dict(meta)
        export_meta["stem"] = stem
        export_meta["span"] = span
        eff = final_dir or dest_dir
        ctx = _checkpoint_project(eff)
        if ctx is not None:
            project, up = ctx
            export_meta["manifest_src"] = up + "sessions.js"
            export_meta["manifest_up"] = up
            export_meta["self_href"] = (eff.relative_to(project).as_posix()
                                        + "/" + stem + ".html")
        dest_dir.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []
        try:
            md_path = dest_dir / f"{stem}.md"
            atomic.write_bytes_fsync(md_path,
                                     render_markdown(blocks, export_meta).encode("utf-8"))
            written.append(md_path)
            html_path = dest_dir / f"{stem}.html"
            atomic.write_bytes_fsync(html_path,
                                     render_html(blocks, export_meta).encode("utf-8"))
            written.append(html_path)
        except Exception:
            for p in written:
                try:
                    p.unlink()
                except OSError:
                    pass
            debug_log(f"export skipped: write failed for {stem}")
            return None
        # Issue #109: per-export merge sidecar consumed by the "Merge all
        # sessions" checkbox (window.__ccMergePut). Stem-prefixed like the
        # pair so the staging mover carries it with the checkpoint.
        # Best-effort: a missing sidecar shows a note in the merged view.
        # Issue #118: the sidecar also carries the split flush-stack override
        # as a late style injection (after the __ccMergePut call, so the
        # startswith contract holds; idempotent via the element id). Pages
        # exported before the fix keep their old inline CSS, and the sticky
        # header's 30px margin-top let the previous section's tail block
        # float above a not-yet-pinned header.
        try:
            secs, _w, galleries, _c = _render_blocks(blocks)
            try:
                nnn_i = int(export_meta.get("nnn"))
            except (TypeError, ValueError):
                m = re.search(r"/sessions/(\d+)/", eff.as_posix() + "/")
                nnn_i = int(m.group(1)) if m else 0
            atomic.write_bytes_fsync(
                dest_dir / f"{stem}.content.js",
                ("window.__ccMergePut(" + str(nnn_i) + ", "
                 + json.dumps("".join(secs) + "".join(galleries)) + ");\n"
                 + "var s=document.createElement('style');"
                 "s.id='ccStickyFix';"
                 "if(!document.getElementById('ccStickyFix')){"
                 "s.textContent='main.merge.split .sesshd{margin:0}"
                 "main.merge.split .ccin>.block:last-of-type{margin-bottom:0}';"
                 "document.head.appendChild(s);}\n").encode("utf-8"))
        except Exception:
            debug_log(f"sidecar skipped: {stem}.content.js")
        # Issue #16: refresh the per-project manifest the switcher reads.
        # When exporting into a staging dir the mover refreshes at the
        # final dir instead. Guarded belt-and-braces; never raises.
        if final_dir is None:
            try:
                update_sessions_manifest(dest_dir)
            except Exception:
                debug_log(f"manifest skipped: refresh failed for {stem}")
        return stem
    except Exception:
        debug_log(f"export skipped: unexpected error for {jsonl_path}")
        return None
