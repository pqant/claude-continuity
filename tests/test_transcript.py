"""transcript.py: issue #8 - JSONL parsing, markdown rendering, HTML export."""

import base64
import json
import re
from datetime import datetime
from pathlib import Path

from cc_continuity import transcript


def _rec(t, content, ts="2026-11-05T19:26:03.123Z"):
    return json.dumps({"type": t, "timestamp": ts, "message": {"content": content}})


def test_order_roles_and_noise():
    lines = [_rec("user", "hello"), _rec("assistant", [{"type": "text", "text": "hi"}]),
             json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "1"}]}}),
             json.dumps({"type": "system", "message": {"content": "x"}}),
             "not json at all", _rec("user", "ok<system-reminder>SECRET</system-reminder>"),
             _rec("user", "<local-command-caveat>skip"), _rec("user", "   "),
             _rec("user", "Caveat: the messages below")]
    blocks = transcript.parse_conversation(lines)
    assert [(r, t) for r, t, _, _ in blocks] == [("user", "hello"), ("assistant", "hi"), ("user", "ok")]
    assert blocks[0][2] == "2026-11-05T19:26:03.123Z"


def test_assistant_whitespace_collapsed():
    b = transcript.parse_conversation([_rec("assistant", "a\n\n\n\nb")])
    assert b[0][1] == "a\n\nb"


# --- issue #54: protocol plumbing must not crowd out the conversation ----


def test_plumbing_records_dropped():
    lines = [_rec("user", "gercek mesaj"),
             _rec("user", "<command-name>/clear</command-name> "
                         "<command-message>clear</command-message> "
                         "<command-args></command-args>"),
             _rec("user", "<task-notification>\n<task-id>bgc</task-id>\n"
                         "</task-notification>"),
             _rec("user", "Stop hook feedback:\nCONTINUITY: context at 67%. "
                          "Rotation pending."),
             _rec("user", "Base directory for this skill: /Users/x/.claude/skills/y"),
             _rec("assistant", "No response requested."),
             _rec("user", "devam")]
    blocks = transcript.parse_conversation(lines)
    assert [(r, t) for r, t, _, _ in blocks] == [("user", "gercek mesaj"),
                                                  ("user", "devam")]


def test_resume_anchors_collapsed():
    resume = ("CONTINUITY RESUME cp-223: read /Users/x/handoff.md completely, "
              "apply the VALIDATION result, then continue... " * 5)
    blocks = transcript.parse_conversation(
        [_rec("user", resume),
         _rec("user", "Continue from where you left off.")])
    assert [t for _, t, _, _ in blocks] == [
        "↻ CONTINUITY RESUME cp-223 · handoff.md", "↻ CC resume"]


def test_image_records_become_chips():
    # consecutive chips fold into one; human text in a record survives
    # without the metadata lines.
    blocks = transcript.parse_conversation([
        _rec("user", [{"type": "text", "text": "[Image: source: /x/1.png]"},
                      {"type": "text",
                       "text": "[Image: original 958x2062, displayed at 929x2000]"}]),
        _rec("user", "[Image: source: /x/2.png]"),
        _rec("user", "bunu gordun mu ???\n[Image: source: /x/3.png]")])
    assert [t for _, t, _, _ in blocks] == ["🖼 image", "bunu gordun mu ???"]


# --- issue #55: pasted images open in a lightbox modal --------------------


def _img(media="image/png", data="QUJD", stype="base64"):
    return {"type": "image",
            "source": {"type": stype, "media_type": media, "data": data}}


def test_image_blocks_attach_data_uris():
    blocks = transcript.parse_conversation([
        _rec("user", [{"type": "text", "text": "[Image: source: /x/1.png]"},
                      _img()])])
    assert [t for _, t, _, _ in blocks] == ["🖼 image"]
    assert list(blocks[0][3]) == ["data:image/png;base64,QUJD"]


def test_pure_image_record_without_text_line():
    blocks = transcript.parse_conversation([_rec("user", [_img(data="RAA=")])])
    assert len(blocks) == 1
    assert blocks[0][1] == "🖼 image"
    assert list(blocks[0][3]) == ["data:image/png;base64,RAA="]


def test_mixed_text_and_image_appends_chip():
    blocks = transcript.parse_conversation([
        _rec("user", [{"type": "text",
                       "text": "bunu gordun mu ???\n[Image: source: /x/3.png]"},
                      _img(media="image/jpeg", data="SUVHRQ==")])])
    assert len(blocks) == 1
    assert blocks[0][1] == "bunu gordun mu ???"
    assert list(blocks[0][3]) == ["data:image/jpeg;base64,SUVHRQ=="]


def test_folded_chips_merge_galleries():
    # Two GENUINE back-to-back pastes (distinct timestamps, issue #72
    # realism) merge their galleries; an identical-timestamp pair would be
    # one paste's echo and folds instead.
    blocks = transcript.parse_conversation([
        _rec("user", [{"type": "text", "text": "[Image: source: /a]"},
                      _img(data="QQ==")], ts="2026-11-17T10:00:01.100Z"),
        _rec("user", [{"type": "text", "text": "[Image: original 10x10]"},
                      _img(data="Qg==")], ts="2026-11-17T10:00:09.200Z")])
    assert [t for _, t, _, _ in blocks] == ["🖼 image"]
    assert list(blocks[0][3]) == ["data:image/png;base64,QQ==",
                                  "data:image/png;base64,Qg=="]


def test_oversize_and_bad_type_stay_plain_chip():
    big = "A" * (transcript._MAX_IMG_B64 + 1)
    blocks = transcript.parse_conversation([
        _rec("user", [{"type": "text", "text": "[Image: source: /big]"},
                      _img(data=big)]),
        _rec("user", [{"type": "text", "text": "[Image: source: /tif]"},
                      _img(media="image/tiff")]),
        _rec("user", [{"type": "text", "text": "[Image: source: /u]"},
                      _img(stype="url")])])
    assert [t for _, t, _, _ in blocks] == ["🖼 image"]
    assert list(blocks[0][3]) == []


# --- issue #117: noise text in an image record must not eat the image ----


def _meta_rec(content, ts="2026-11-12T16:24:34.820Z"):
    # CC writes the skill-invocation paste as an isMeta user sibling that
    # carries both the base64 image and the skill base-directory line.
    return json.dumps({"type": "user", "isMeta": True, "timestamp": ts,
                       "message": {"content": content}})


def test_noise_text_record_keeps_base64_image():
    # The "Base directory for this skill:" text must drop, but the
    # base64 image already collected from the same record must still
    # reach the gallery (chip + lightbox), not vanish with the noise.
    blocks = transcript.parse_conversation([
        _meta_rec([_img(data="QUJD"),
                   {"type": "text",
                    "text": "Base directory for this skill: "
                            "/Users/x/.claude/plugins/y"}])])
    assert [t for _, t, _, _ in blocks] == ["🖼 image"]
    assert list(blocks[0][3]) == ["data:image/png;base64,QUJD"]


def test_skill_paste_path_sibling_folds_into_live_chip():
    # The real shape from connector session 229: base64+noise record, then
    # a path-only sibling whose image-cache file is long gone. The sibling
    # must fold into the live chip (issue #59) instead of standing as a
    # dead note chip next to a missing gallery.
    ts = "2026-11-12T16:24:34.820Z"
    blocks = transcript.parse_conversation([
        _meta_rec([_img(data="QUJD"),
                   {"type": "text",
                    "text": "Base directory for this skill: /Users/x/p"}],
                  ts=ts),
        _rec("user", [{"type": "text", "text":
                       "[Image: source: /Users/x/.claude/image-cache/"
                       "907f4fec-a9f0-476b-b7da-9a86d854c323/16.png]"}],
             ts=ts)])
    assert [t for _, t, _, _ in blocks] == ["🖼 image"]
    assert list(blocks[0][3]) == ["data:image/png;base64,QUJD"]


def test_render_html_chip_clickable_with_images():
    b = [("user", "🖼 image", None, ("data:image/png;base64,QUJD",)),
         ("user", "metin", None, ("data:image/png;base64,QkI=",))]
    d = transcript.render_html(b, META)
    assert d.count('class="chipbtn"') == 2
    assert "data:image/png;base64,QUJD" in d
    assert 'id="lb"' in d and 'id="lbi"' in d
    assert d.index("metin") < d.rindex('class="chipbtn"')  # mixed chip trails text


def test_render_html_plain_chip_is_dark_icon_without_text():
    # Issue #64: the trace of a pruned image is a dark icon chip, never the
    # old "🖼 image" wording. Issue #66: clicking it explains itself, so the
    # overlay is injected even on a gallery-free page.
    d = transcript.render_html([("user", "🖼 image", None)], META)
    assert "chipbtn" in d
    assert "🖼" not in d and "🖼 image" not in d
    assert "<svg" in d
    assert 'id="lb"' in d
    assert "data-note=" in d


def test_render_html_folded_run_one_thumbnail_per_image():
    # Issue #64: a merged gallery renders one thumbnail per image, numbered
    # to match the lightbox "i / n" counter (user: "3 image varsa 3 tane").
    b = [("user", "🖼 image", None,
          ("data:image/png;base64,QQ==", "data:image/png;base64,Qg=="))]
    d = transcript.render_html(b, META)
    assert d.count('class="chipbtn"') == 2
    assert 'data-i="0"' in d and 'data-i="1"' in d
    assert '<span class="imgbadge">1</span>' in d
    assert '<span class="imgbadge">2</span>' in d
    assert d.count('src="data:image/png;base64') == 4  # thumbs + hidden gallery


def test_render_html_embed_chip_is_a_thumbnail():
    # Issue #64: the inline element shows the real image (data URI), not text.
    b = [("user", "🖼 image", None, ("data:image/png;base64,QUJD",))]
    d = transcript.render_html(b, META)
    assert '<img class="chipimg" src="data:image/png;base64,QUJD"' in d


def test_render_html_plain_icon_chip_opens_note():
    # Issue #66: the icon chip is clickable again, but it carries a reason,
    # never a gallery. On a page that also has an embedded gallery it must
    # not hold data-g/data-i (that is the #65 stale-image trap).
    b = [("user", "🖼 image", None, ("data:image/png;base64,QUJD",)),
         ("assistant", "🖼 image", None)]
    d = transcript.render_html(b, META)
    assert 'id="lb"' in d  # page has a lightbox (the tempting stale source)
    assert '<button class="chipbtn imgicon"' in d
    frag = d[d.index('<button class="chipbtn imgicon"'):]
    frag = frag[:frag.index(">")]
    assert "data-note=" in frag
    assert "data-g" not in frag and "data-i" not in frag
    assert 'data-note="This image could not be embedded' in d


def test_lightbox_note_nav_row_hidden():
    # Issue #67: the prev/next row must not show for the note view or a
    # single-image gallery. The author rule .lbn{display:flex} beats the UA
    # [hidden] style, so an explicit author [hidden] rule is required too.
    assert ".lbn[hidden]{display:none}" in transcript._CSS
    js = transcript._LIGHTBOX_JS
    assert "row.hidden=a.length<2" in js


def test_lightbox_js_note_branch():
    # Issue #66: the click handler branches on data-note when data-g is
    # absent; the note branch must clear the stale gallery reference and
    # hide the image element before showing the overlay. The #65 guard for
    # broken gallery references stays.
    js = transcript._LIGHTBOX_JS
    assert "b.getAttribute('data-note')" in js
    assert "g=null;img.hidden=true" in js
    assert "getElementById(gid);if(!g)return" in js


def test_render_html_pulse_timer_tracks_chips():
    # Issue #64: the pulse runs from a JS setInterval (OS "reduce motion"
    # kills CSS keyframes but not a timer); no chips -> no timer code.
    b = [("user", "🖼 image", None, ("data:image/png;base64,QUJD",))]
    d = transcript.render_html(b, META)
    assert "setInterval" in d
    d_plain = transcript.render_html([("user", "selam", None)], META)
    assert "setInterval" not in d_plain
    d_icon = transcript.render_html([("user", "🖼 image", None)], META)
    assert "setInterval" in d_icon


def test_render_markdown_ignores_images():
    b = [("user", "metin", None, ("data:image/png;base64,QUJD",))]
    md = transcript.render_markdown(b, META)
    assert "metin" in md and "base64" not in md


# --- issue #56: path-only image records read from disk at export ---------

PNG1x1 = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQ"
          "DwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def _png(tmp_path, name="shot.png"):
    p = tmp_path / name
    p.write_bytes(base64.b64decode(PNG1x1))
    return p


def test_path_only_record_embeds_disk_image(tmp_path):
    png = _png(tmp_path)
    blocks = transcript.parse_conversation([
        _rec("user", f"[Image: source: {png}]")])
    assert [t for _, t, _, _ in blocks] == ["🖼 image"]
    assert list(blocks[0][3]) == [f"data:image/png;base64,{PNG1x1}"]


def test_mixed_text_and_source_path_keeps_text(tmp_path):
    png = _png(tmp_path)
    blocks = transcript.parse_conversation([
        _rec("user", f"bunu gordun mu ???\n[Image: source: {png}]")])
    assert len(blocks) == 1
    assert blocks[0][1] == "bunu gordun mu ???"
    assert list(blocks[0][3]) == [f"data:image/png;base64,{PNG1x1}"]


def test_unreadable_paths_stay_plain_chip(tmp_path):
    missing = tmp_path / "gone.png"
    adir = tmp_path / "dir.png"
    adir.mkdir()
    txt = tmp_path / "note.txt"
    txt.write_bytes(b"not an image")
    big = tmp_path / "big.png"
    big.write_bytes(b"\x00" * (transcript._MAX_IMG_B64 + 1))
    blocks = transcript.parse_conversation([
        _rec("user", f"[Image: source: {missing}]"),
        _rec("user", f"[Image: source: {adir}]"),
        _rec("user", f"[Image: source: {txt}]"),
        _rec("user", f"[Image: source: {big}]"),
        _rec("user", "[Image: source: not-a-real-path]")])
    assert [t for _, t, _, _ in blocks] == ["🖼 image"]
    assert list(blocks[0][3]) == []


def test_base64_block_prevents_disk_reread(tmp_path):
    png = _png(tmp_path)
    blocks = transcript.parse_conversation([
        _rec("user", [{"type": "text", "text": f"[Image: source: {png}]"},
                      _img(data="QQ==")])])
    assert list(blocks[0][3]) == ["data:image/png;base64,QQ=="]


def test_multiple_source_lines_embed_in_order(tmp_path):
    a = _png(tmp_path, "a.png")
    b = _png(tmp_path, "b.jpg")
    blocks = transcript.parse_conversation([
        _rec("user", f"[Image: source: {a}]\n[Image: source: {b}]")])
    assert [t for _, t, _, _ in blocks] == ["🖼 image"]
    assert list(blocks[0][3]) == [f"data:image/png;base64,{PNG1x1}",
                                  f"data:image/jpeg;base64,{PNG1x1}"]


# --- issue #59: no dead chip next to a live gallery -----------------------


def test_empty_image_record_folds_into_preceding_gallery(tmp_path):
    # CC writes one paste as two records: one carrying the base64 block,
    # a sibling carrying only the [Image: source: <path>] line. When the
    # cache is pruned before the export, the sibling would open a dead
    # chip right next to the live one; it must fold in instead.
    gone = tmp_path / "gone.png"  # never created (pruned)
    blocks = transcript.parse_conversation([
        _rec("user", [{"type": "text", "text": "[Image #4] patch it now please"},
                      _img()]),
        _rec("user", f"[Image: source: {gone}]")])
    assert [(r, t) for r, t, _, _ in blocks] == [("user", "[Image #4] patch it now please")]
    assert list(blocks[0][3]) == ["data:image/png;base64,QUJD"]


def test_recoverable_sibling_of_same_paste_folds(tmp_path):
    # Issue #72: the sibling is CC's echo of the SAME paste - connector-255
    # proved both records carry the identical timestamp string. While the
    # image cache is still on disk the sibling embeds the same images and
    # every thumbnail rendered twice in a second User block; the echo must
    # fold just like the pruned sibling does.
    png = _png(tmp_path)
    blocks = transcript.parse_conversation([
        _rec("user", [{"type": "text", "text": "metin oncesi"}, _img(data="QQ==")],
             ts="2026-11-17T10:49:03.973Z"),
        _rec("user", f"[Image: source: {png}]",
             ts="2026-11-17T10:49:03.973Z")])
    assert [(r, t) for r, t, _, _ in blocks] == [("user", "metin oncesi")]
    assert list(blocks[0][3]) == ["data:image/png;base64,QQ=="]


def test_sibling_with_different_timestamp_keeps_its_own_chip(tmp_path):
    # A genuine second paste carries a later timestamp: even with the same
    # image count it is NOT an echo and keeps its own chip.
    png = _png(tmp_path)
    blocks = transcript.parse_conversation([
        _rec("user", [{"type": "text", "text": "first paste"}, _img(data="QQ==")],
             ts="2026-11-17T10:49:03.973Z"),
        _rec("user", f"[Image: source: {png}]",
             ts="2026-11-17T10:49:41.120Z")])
    assert [t for _, t, _, _ in blocks] == ["first paste", "🖼 image"]
    assert list(blocks[1][3]) == [f"data:image/png;base64,{PNG1x1}"]


def test_same_timestamp_different_count_keeps_its_own_chip(tmp_path):
    # Count guard: an adjacent recoverable chip with a DIFFERENT image
    # count is not the echo of the gallery next to it, even at the same
    # timestamp; it survives as its own chip.
    png = _png(tmp_path)
    blocks = transcript.parse_conversation([
        _rec("user", [{"type": "text", "text": "two images here"},
                      _img(data="QQ=="), _img(data="Qg==")],
             ts="2026-11-17T10:49:03.973Z"),
        _rec("user", f"[Image: source: {png}]",
             ts="2026-11-17T10:49:03.973Z")])
    assert [t for _, t, _, _ in blocks] == ["two images here", "🖼 image"]
    assert list(blocks[1][3]) == [f"data:image/png;base64,{PNG1x1}"]


def test_mixed_text_base64_record_folds_sibling_echo(tmp_path):
    # connector-255 reproduction: text + 3 base64 images, then the isMeta
    # sibling (identical timestamp) repeating the same three images as
    # [Image: source:] lines while the cache exists. One User block,
    # original gallery intact, no duplicate thumbnails.
    a = _png(tmp_path, "a.png")
    b = _png(tmp_path, "b.png")
    c = _png(tmp_path, "c.png")
    ts = "2026-11-17T10:49:03.973Z"
    blocks = transcript.parse_conversation([
        _rec("user", [{"type": "text", "text": "[Image #6] fix the readme now"},
                      _img(data="QQ=="), _img(data="Qg=="), _img(data="Qw==")],
             ts=ts),
        _rec("user", f"[Image: source: {a}]\n[Image: source: {b}]\n"
                     f"[Image: source: {c}]", ts=ts)])
    assert [(r, t) for r, t, _, _ in blocks] == [
        ("user", "[Image #6] fix the readme now")]
    assert list(blocks[0][3]) == [
        "data:image/png;base64,QQ==",
        "data:image/png;base64,Qg==",
        "data:image/png;base64,Qw=="]


def test_dead_chip_survives_when_no_gallery_to_fold_into():
    # Without an adjacent gallery the plain chip is the only trace of the
    # unrecoverable paste; it must not disappear.
    blocks = transcript.parse_conversation([
        _rec("user", "duz metin"),
        _rec("user", "[Image: source: /nowhere/x.png]")])
    assert [t for _, t, _, _ in blocks] == ["duz metin", "🖼 image"]


def test_table_fenced_and_escaping():
    md = "|a|b|\n|--|--|\n|1|b|\n\n<script>x</script>\n\n```\nprint(1)\n```\n\nplain **b** `c`"
    out = transcript.md_to_html(md)
    assert "<table>" in out and "<th>a</th>" in out and "<td>1</td>" in out
    assert "&lt;script&gt;" in out and "<script>" not in out
    assert "<pre>print(1)</pre>" in out
    assert "<p>plain <b>b</b> <code>c</code></p>" in out


def test_paragraph_grouping_and_lists():
    out = transcript.md_to_html("l1\nl2\n\n- one\n- two\n### head")
    assert out.count("<p>") == 1 and "l1 l2" in out
    assert "<ul><li>one</li><li>two</li></ul>" in out and "<h4>head</h4>" in out


META = {"name": "claude-continuity-166", "nnn": "166", "project": "claude-continuity",
        "branch": "main", "head": "1abe3c0", "model": "local-qwen", "ratio": 0.642,
        "stem": "claude-continuity-166_2026-11-05-1926", "span": "2026-11-05 19:26 - 23:59"}


def _doc():
    b = [("user", "hello", "2026-11-05T19:26:03.123Z"), ("assistant", "hi **there**", None)]
    return transcript.render_html(b, META)


def test_design_strings_and_ascii():
    d = _doc()
    assert d.isascii()
    for label in ("Session Name", "Model", "Project", "Ratio at rotation", "Branch", "Session Time"):
        assert label in d
    assert 'id="q"' in d and "matching blocks only" in d and 'id="t"' in d and 'id="stats"' in d
    assert '<h2 class="user">User' in d and '<h2 class="asst">Assistant' in d
    assert '<h2 class="user">#' not in d and '<h2 class="asst">#' not in d
    assert "<b>there</b>" in d and "auto" in d and "localStorage" in d
    import re
    assert re.search(r'<span class="ts">\d{2}:\d{2}:\d{2}</span>', d)  # tz-safe format pin


def test_label_timestamp_separator_in_markup():
    # Issue #12 (emit level): the timestamp used to render flush against
    # the role label ("User11:23:08"); a literal separator between the
    # label and the span is pinned, spacing is not left to CSS alone.
    import re
    d = _doc()
    assert re.search(r'<h2 class="user">User +<span class="ts">\d{2}:\d{2}:\d{2}</span></h2>', d)


def test_timestamp_shares_label_baseline():
    # Issue #12 (CSS level): .ts floated inside a max-content h2 sat above
    # the label instead of sharing its baseline; the pill becomes an
    # inline-flex baseline container with an explicit gap and no floats.
    d = _doc()
    assert "display:inline-flex" in d and "align-items:baseline" in d and "gap:8px" in d
    assert "float" not in d
    assert ".ts:empty{display:none}" in d  # gap adds slack only when a timestamp exists


def test_both_mode_filter_reset_order():
    d = _doc()
    assert d.index("b.classList.remove('hidden');") < d.index("if(filter)")


def _mkjsonl(p):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{}\n", encoding="utf-8")
    return p


def test_metric_hit_wins(tmp_path):
    good = _mkjsonl(tmp_path / "live.jsonl")
    got = transcript.resolve_transcript_path({"transcript_path": str(good)},
                                             tmp_path / "proj", "sid", home=tmp_path)
    assert got == good


def test_fallback_derive_and_miss(tmp_path):
    # Ruling: root is a neutral path of [a-zA-Z0-9/] only, so the fixture's
    # naive replace("/", "-") expectation never depends on tmp_path's
    # underscore-bearing randomized name (interface rule is re.sub).
    root = Path("/tmp/proj")
    derived = _mkjsonl(tmp_path / ".claude" / "projects" / str(root).replace("/", "-") / "sid.jsonl")
    assert transcript.resolve_transcript_path({"transcript_path": str(tmp_path / "gone.jsonl")},
                                              root, "sid", home=tmp_path) == derived
    assert transcript.resolve_transcript_path(None, root, "nope", home=tmp_path) is None


TS = "2026-11-05T19:26:03.123Z"


def _fixture(tmp_path, n=2):
    recs = [_rec("user", "hello", TS), _rec("assistant", "hi", "2026-11-05T23:59:00.000Z")]
    p = tmp_path / "s.jsonl"
    p.write_text("\n".join(recs) + "\n", encoding="utf-8")
    return p


def _meta():
    return {"name": "sess-1", "nnn": "1", "project": "proj", "branch": "main",
            "head": "abc1234", "model": "m", "ratio": 0.5}


def test_export_pair(tmp_path):
    stem = transcript.export_session(_fixture(tmp_path), tmp_path / "out", _meta())
    local = datetime.fromisoformat(TS).astimezone().strftime("%Y-%m-%d-%H%M")
    assert stem == f"sess-1_{local}"
    assert (tmp_path / "out" / f"{stem}.md").read_text(encoding="utf-8").startswith("# sess-1_")
    assert "hello" in (tmp_path / "out" / f"{stem}.html").read_text(encoding="utf-8")


def test_export_cap_and_footer(tmp_path):
    p = tmp_path / "big.jsonl"
    with p.open("w", encoding="utf-8") as f:
        for i in range(300):
            f.write(_rec("user", "x" * 40000 + str(i), "2026-11-05T19:26:03.123Z") + "\n")
    stem = transcript.export_session(p, tmp_path / "out", _meta())
    html = (tmp_path / "out" / f"{stem}.html").read_text(encoding="utf-8")
    assert "[truncated]" in html
    md = (tmp_path / "out" / f"{stem}.md").read_text(encoding="utf-8")
    assert "xxxx0" in md and "xxxx299" not in md  # hard cut at cap, whole lines only


def test_export_failures_never_raise(tmp_path, cc_home, monkeypatch):
    # cc_home: debug_log must write to the temp store, never the real
    # ~/.claude-continuity/logs/errors.log (Ruling: brief fixture omitted it).
    assert transcript.export_session(tmp_path / "missing.jsonl", tmp_path / "o1", _meta()) is None
    def boom(path, data):
        raise OSError("disk full")
    monkeypatch.setattr(transcript.atomic, "write_bytes_fsync", boom)
    assert transcript.export_session(_fixture(tmp_path), tmp_path / "o2", _meta()) is None
    assert not (tmp_path / "o2").exists() or not list((tmp_path / "o2").iterdir())


# --- issue #16: session switcher (per-project sessions.js manifest) ---

def _proj_tree(tmp_path, nnn_stems):
    """Fake project dir holding sessions/<nnn>/checkpoint/<stem>.html files."""
    proj = tmp_path / "projects" / "proj-abc12345"
    for nnn, stem in nnn_stems:
        d = proj / "sessions" / nnn / "checkpoint"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{stem}.html").write_text("<html></html>", encoding="utf-8")
    return proj


def test_collect_sessions_newest_first(tmp_path):
    proj = _proj_tree(tmp_path, [("166", "claude-continuity-166_2026-11-08-1000"),
                                 ("167", "claude-continuity-167_2026-11-08-1815")])
    e = transcript.collect_sessions(proj)
    assert [x["href"] for x in e] == ["sessions/167/checkpoint/claude-continuity-167_2026-11-08-1815.html",
                                      "sessions/166/checkpoint/claude-continuity-166_2026-11-08-1000.html"]
    assert e[0]["label"] == "claude-continuity-167 - 08 Nov 18:15"
    assert all(x["href"].isascii() and x["label"].isascii() for x in e)


def test_collect_sessions_ignores_noise_and_falls_back_to_mtime(tmp_path):
    proj = _proj_tree(tmp_path, [("001", "sess_a")])  # stem without a date part
    (proj / "sessions" / "001" / "checkpoint" / "handoff.md").write_text("x", encoding="utf-8")
    (proj / "sessions" / "002" / "checkpoint").mkdir(parents=True)  # no export yet
    e = transcript.collect_sessions(proj)
    assert len(e) == 1
    assert e[0]["href"] == "sessions/001/checkpoint/sess_a.html"
    assert e[0]["label"] == "sess_a"  # bad stem: label falls back to the stem


def test_render_manifest_shape(tmp_path):
    entries = [{"href": "sessions/001/checkpoint/a.html", "label": "a - 01 Jan 02:03"}]
    s = transcript.render_manifest(entries)
    assert s.startswith("window.CC_SESSIONS=") and s.isascii()
    assert json.loads(s[s.index("["):s.rindex("]") + 1]) == entries


def test_update_sessions_manifest_writes_project_file(tmp_path):
    proj = _proj_tree(tmp_path, [("166", "s-166_2026-11-08-1000"),
                                 ("167", "s-167_2026-11-08-1815")])
    transcript.update_sessions_manifest(proj / "sessions" / "166" / "checkpoint")
    js = (proj / "sessions.js").read_text(encoding="utf-8")
    assert js.startswith("window.CC_SESSIONS=")
    assert "sessions/167/checkpoint/s-167_2026-11-08-1815.html" in js
    assert "sessions/166/checkpoint/s-166_2026-11-08-1000.html" in js


def test_update_sessions_manifest_wrong_shape_is_noop(tmp_path, cc_home):
    # cc_home: the skip path logs through debug_log, never the real store.
    out = tmp_path / "out"
    out.mkdir()
    transcript.update_sessions_manifest(out)  # not <proj>/sessions/<nnn>/checkpoint
    assert not list(tmp_path.rglob("sessions.js"))


def test_render_html_switcher_when_wired():
    meta = dict(META, manifest_src="../../sessions.js",
                self_href="sessions/166/checkpoint/x.html")
    d = transcript.render_html([("user", "hi", None)], meta)
    assert '<select id="s"' in d and 'data-cur="sessions/166/checkpoint/x.html"' in d
    assert 'src="../../sessions.js"' in d
    assert d.isascii()
    # User polish (2026-11-08): switcher shares the search row, both groups
    # carry visible capitalized labels; the plural is resolved client-side.
    # User polish round 3 (2026-11-08): ONE shared header grid so the
    # Sessions label sits directly below Session Time (same column, always);
    # the search box is a fixed short width, no greedy stretching.
    assert d.count('class="hd"') == 1 and '<div class="controls">' not in d
    assert "grid-template-columns:max-content 1fr max-content 1fr" in d
    assert ".qbox{width:360px" in d
    assert d.index('id="slbl"') > d.index("Session Time")
    assert '<div class="row2">' in d and d.index('id="f"') > d.index('id="slbl"')
    assert "'Sessions'" in d and "'Session'" in d  # plural-aware JS
    # User polish round 4 (2026-11-09): the header labels read bold and
    # dark (key labels, Search, Sessions), not faded grey.
    assert ".hd .k{font-weight:600;color:var(--fg)}" in d
    assert "label{font-size:13px;color:var(--fg);font-weight:600" in d


def test_render_html_no_switcher_when_unwired():
    d = _doc()  # META has no manifest keys (legacy call shape)
    assert 'id="s"' not in d and "sessions.js" not in d
    assert '<label for="q">Search</label>' in d  # Search label is unconditional


def test_export_session_writes_manifest(tmp_path):
    proj = tmp_path / "proj"
    dest = proj / "sessions" / "001" / "checkpoint"
    stem = transcript.export_session(_fixture(tmp_path), dest, _meta())
    assert stem
    js = (proj / "sessions.js").read_text(encoding="utf-8")
    assert f"sessions/001/checkpoint/{stem}.html" in js


def test_export_relative_depth_matches_checkpoint_dirs(tmp_path):
    # Browser-verified integration rule: the page lives at
    # sessions/<NNN>/checkpoint/x.html (three levels under the project),
    # so the manifest must resolve with ../../../ from the checkpoint dir.
    proj = tmp_path / "proj"
    dest = proj / "sessions" / "007" / "checkpoint"
    stem = transcript.export_session(_fixture(tmp_path), dest, _meta())
    page = (dest / f"{stem}.html").read_text(encoding="utf-8")
    assert 'src="../../../sessions.js"' in page
    assert 'data-up="../../../"' in page
    assert 'data-cur="sessions/007/checkpoint/' in page
    # and the resolved target must actually exist
    assert (dest / "../../../sessions.js").resolve() == (proj / "sessions.js").resolve()


def test_export_session_survives_manifest_failure(tmp_path, cc_home, monkeypatch):
    def boom(dest_dir):
        raise RuntimeError("simulated manifest loss")
    monkeypatch.setattr(transcript, "update_sessions_manifest", boom)
    dest = tmp_path / "proj" / "sessions" / "001" / "checkpoint"
    assert transcript.export_session(_fixture(tmp_path), dest, _meta())
    assert list(dest.glob("*.html"))


# ------------------------------------------------- turn_clock prev reply (#44)


def _hms(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().strftime("%H:%M:%S")


def _turn_records(first_iso="2026-11-10T11:19:03.000Z",
                  last_iso="2026-11-10T11:19:55.000Z"):
    return [
        _rec("user", "ee ne durumdayiz ?", ts="2026-11-10T11:19:00.000Z"),
        _rec("assistant", [{"type": "text", "text": "durum su"}], ts=first_iso),
        _rec("assistant", [{"type": "text", "text": "bitti"}], ts=last_iso),
    ]


def test_prev_reply_clock_basic(tmp_path):
    f = tmp_path / "t.jsonl"
    f.write_text("\n".join(_turn_records()) + "\n", encoding="utf-8")
    assert transcript.prev_reply_clock(f) == (
        f"prev reply {_hms('2026-11-10T11:19:03.000Z')} -> "
        f"{_hms('2026-11-10T11:19:55.000Z')} (55s)")


def test_prev_reply_clock_under_minute(tmp_path):
    f = tmp_path / "t.jsonl"
    f.write_text("\n".join(
        _turn_records(last_iso="2026-11-10T11:19:47.000Z")) + "\n",
        encoding="utf-8")
    assert transcript.prev_reply_clock(f).endswith("(47s)")


def test_prev_reply_clock_minute_format(tmp_path):
    f = tmp_path / "t.jsonl"
    f.write_text("\n".join(
        _turn_records(last_iso="2026-11-10T11:21:34.000Z")) + "\n",
        encoding="utf-8")
    assert transcript.prev_reply_clock(f).endswith("(2m34s)")
    # the 60s boundary reads as one minute, zero-padded seconds
    f.write_text("\n".join(
        _turn_records(last_iso="2026-11-10T11:20:00.000Z")) + "\n",
        encoding="utf-8")
    assert transcript.prev_reply_clock(f).endswith("(1m00s)")


def test_prev_reply_clock_tool_results_do_not_reset(tmp_path):
    f = tmp_path / "t.jsonl"
    f.write_text("\n".join([
        _rec("user", "go", ts="2026-11-10T11:19:00.000Z"),
        _rec("assistant", [{"type": "text", "text": "basliyorum"}],
             ts="2026-11-10T11:19:02.000Z"),
        _rec("user", [{"type": "tool_result", "content": "ok"}],
             ts="2026-11-10T11:19:30.000Z"),
        _rec("assistant", [{"type": "text", "text": "bitti"}],
             ts="2026-11-10T11:20:00.000Z"),
    ]) + "\n", encoding="utf-8")
    assert transcript.prev_reply_clock(f) == (
        f"prev reply {_hms('2026-11-10T11:19:02.000Z')} -> "
        f"{_hms('2026-11-10T11:20:00.000Z')} (1m00s)")


def test_prev_reply_clock_uses_the_last_turn(tmp_path):
    f = tmp_path / "t.jsonl"
    f.write_text("\n".join(_turn_records(last_iso="2026-11-10T11:19:10.000Z") + [
        _rec("user", "devam", ts="2026-11-10T11:25:00.000Z"),
        _rec("assistant", [{"type": "text", "text": "ikinci"}],
             ts="2026-11-10T11:25:04.000Z"),
    ]) + "\n", encoding="utf-8")
    assert transcript.prev_reply_clock(f) == (
        f"prev reply {_hms('2026-11-10T11:25:04.000Z')} -> "
        f"{_hms('2026-11-10T11:25:04.000Z')} (4s)")


def test_prev_reply_clock_unreadable_returns_none(tmp_path):
    f = tmp_path / "t.jsonl"
    f.write_text(_rec("user", "hi") + "\n", encoding="utf-8")
    assert transcript.prev_reply_clock(f) is None  # no assistant reply yet
    f.write_text("garbage\n{broken\n", encoding="utf-8")
    assert transcript.prev_reply_clock(f) is None  # unparsable file
    assert transcript.prev_reply_clock(tmp_path / "missing.jsonl") is None
    assert transcript.prev_reply_clock(None) is None


def test_prev_reply_clock_huge_prefix_still_reads_tail(tmp_path):
    f = tmp_path / "t.jsonl"
    noise = "\n".join(
        '{"type":"user","timestamp":"2026-01-01T00:00:00.000Z",'
        '"message":{"content":"' + "x" * 4096 + '"}}'
        for _ in range(600))  # ~2.5 MB before the real turn
    f.write_text(noise + "\n" + "\n".join(_turn_records()) + "\n",
                 encoding="utf-8")
    line = transcript.prev_reply_clock(f)
    assert line == (f"prev reply {_hms('2026-11-10T11:19:03.000Z')} -> "
                    f"{_hms('2026-11-10T11:19:55.000Z')} (55s)")


# ------------------------------------------ prev_task_duration (HUD #45)


def test_prev_task_duration_basic(tmp_path):
    f = tmp_path / "t.jsonl"
    f.write_text("\n".join(_turn_records()) + "\n", encoding="utf-8")
    assert transcript.prev_task_duration(f) == "55s"


def test_prev_task_duration_minutes(tmp_path):
    f = tmp_path / "t.jsonl"
    # prompt 11:17:00 -> final reply 11:56:15 = 39m15s wall time
    f.write_text("\n".join([
        _rec("user", "task", ts="2026-11-10T11:17:00.000Z"),
        _rec("assistant", [{"type": "text", "text": "bas"}],
             ts="2026-11-10T11:17:20.000Z"),
        _rec("assistant", [{"type": "text", "text": "bitti"}],
             ts="2026-11-10T11:56:15.000Z"),
    ]) + "\n", encoding="utf-8")
    assert transcript.prev_task_duration(f) == "39m 15s"


def test_prev_task_duration_hours(tmp_path):
    f = tmp_path / "t.jsonl"
    # prompt 11:00:00 -> final reply 12:02:03 = 1h2m3s wall time (issue #51)
    f.write_text("\n".join([
        _rec("user", "task", ts="2026-11-10T11:00:00.000Z"),
        _rec("assistant", [{"type": "text", "text": "bas"}],
             ts="2026-11-10T11:20:00.000Z"),
        _rec("assistant", [{"type": "text", "text": "bitti"}],
             ts="2026-11-10T12:02:03.000Z"),
    ]) + "\n", encoding="utf-8")
    assert transcript.prev_task_duration(f) == "1h 2m 03s"


def test_prev_task_duration_seconds_stay_compact(tmp_path):
    f = tmp_path / "t.jsonl"
    f.write_text("\n".join([
        _rec("user", "task", ts="2026-11-10T11:00:00.000Z"),
        _rec("assistant", [{"type": "text", "text": "bitti"}],
             ts="2026-11-10T11:00:47.000Z"),
    ]) + "\n", encoding="utf-8")
    assert transcript.prev_task_duration(f) == "47s"


def test_prev_reply_clock_hours_stay_compact(tmp_path):
    # The prompt-side clock (issue #44) keeps the compact shape even
    # once the HUD gained spaced units (issue #51): shared _fmt_secs,
    # sep only on the HUD path.
    f = tmp_path / "t.jsonl"
    f.write_text("\n".join([
        _rec("user", "task", ts="2026-11-10T11:00:00.000Z"),
        _rec("assistant", [{"type": "text", "text": "bitti"}],
             ts="2026-11-10T12:02:03.000Z"),
    ]) + "\n", encoding="utf-8")
    assert transcript.prev_reply_clock(f).endswith("(1h2m03s)")


def test_prev_task_duration_unreadable_returns_none(tmp_path):
    f = tmp_path / "t.jsonl"
    f.write_text(_rec("user", "hi") + "\n", encoding="utf-8")
    assert transcript.prev_task_duration(f) is None  # no reply yet
    assert transcript.prev_task_duration(None) is None


def test_density_collapsible_header():
    d = transcript.render_html([("user", "hello", None)], META)
    assert '<div class="hdmini" hidden>' in d
    assert "claude-continuity-166 (cp-166)" in d
    assert '<button id="panelbtn" title="panel down">&#9660;</button>' in d
    assert '<button id="panelsbtn" title="panel up">&#9650;</button>' in d
    assert "header.mini .hd{max-height:0;opacity:0;overflow:hidden;pointer-events:none}" in d
    assert "transition:max-height .18s ease,opacity .18s ease" in d
    assert "header.mini .hdmini{display:flex}" in d
    assert "body.split header.mini .hdmini{width:calc(50% - 36px)}" in d
    assert ".row2{display:flex;gap:12px;align-items:center;margin-top:6px;grid-column:1/3;flex-wrap:wrap}" in d
    assert "#panelsbtn,#panelbtn{position:absolute;left:50%;transform:translateX(-50%)}" in d
    assert "#panelsbtn,#panelbtn{color:#d1242f}" in d
    assert "[data-theme=dark] #panelsbtn,[data-theme=dark] #panelbtn{color:#ff7b72}" in d


def test_density_split_checkbox_and_css():
    b = [("user", "x", None, ("data:image/png;base64,AAA",))]
    d = transcript.render_html(b, META)
    assert 'id="sp"' in d
    assert "2-column" in d
    assert "main.split{max-width:none;display:flex" in d
    assert "main.split .panewrap .pane{" in d
    assert "zoom:.75" in d
    assert '<main class="split">' in d
    assert "return localStorage.getItem('sp')!=='0'" in d
    assert "document.body.classList.toggle('split',spOn)" in d
    assert "document.body.classList.toggle('split',sp.checked)" in d
    assert d.index("</main>") < d.index('id="lb"')


def test_density_js_persistence_guards():
    d = transcript.render_html([("user", "hello", None)], META)
    for needle in ("localStorage.getItem('hc')", "localStorage.getItem('sp')",
                   "localStorage.setItem('hc'", "localStorage.setItem('sp'"):
        assert needle in d
    assert d.count("try{") >= 2


# --- issue #102: split view panes scroll independently, ephemeral page badge ----

def _panes(d):
    m = re.search(r'<div class="panewrap"><div class="pane" id="pl">(.*?)</div></div>'
                  r'<div class="panewrap"><div class="pane" id="pr">(.*?)</main>', d, re.S)
    assert m, "split view must render two panes inside non-scrolling wrappers (issues #102, #105)"
    return m.group(1), m.group(2)


def _words(pane):
    return re.findall(r"<p>([^<]*)</p>", pane)


def test_split_view_two_panes_keep_reading_order():
    # Equal-length words keep the length-weighted split at exactly 2/2.
    b = [("user", t, None) for t in ("alpha", "bravo", "delta", "oscar")]
    d = transcript.render_html(b, META)
    left, right = _panes(d)
    assert _words(left) == ["alpha", "bravo"]
    assert _words(right) == ["delta", "oscar"]
    assert d.count('<div class="pane"') == 2


def test_split_view_odd_block_count_fills_left_first():
    b = [("user", t, None) for t in ("a1", "b2", "c3", "d4", "e5")]
    d = transcript.render_html(b, META)
    left, right = _panes(d)
    assert _words(left) + _words(right) == ["a1", "b2", "c3", "d4", "e5"]
    assert len(_words(left)) == 3 and len(_words(right)) == 2


def test_split_view_empty_conversation_keeps_both_panes():
    d = transcript.render_html([], META)
    assert d.count('<div class="pane"') == 2


def test_split_panes_own_their_scrollbar():
    # issue #105 moved the flex/positioning role to the wrapper; the pane
    # keeps its own scrollbar.
    d = transcript.render_html([("user", "x", None)], META)
    rule = re.search(r"main\.split \.panewrap \.pane\{([^}]*)\}", d)
    assert rule, "pane rule required (issues #102, #105)"
    assert "overflow-y:auto" in rule.group(1)
    assert re.search(r"main\.split\{[^}]*display:flex", d), "split mode is flex, not columns"
    assert "columns:2" not in d


def test_page_badge_pinned_to_visible_frame():
    # issue #105: the badge was appended INSIDE the scroller, so it anchored
    # to the content top and scrolled away (measured y=-1012 while opacity
    # stayed 1: visible nothing during scroll). It must live in a
    # NON-scrolling wrapper that is the pane's positioning context.
    d = transcript.render_html([("user", "x", None)], META)
    assert d.count('<div class="panewrap"><div class="pane"') == 2
    rule = re.search(r"main\.split \.panewrap\{([^}]*)\}", d)
    assert rule, ".panewrap rule required (issue #105)"
    body = rule.group(1)
    assert "position:relative" in body  # badge anchors to the visible frame
    assert "flex:1 1 50%" in body       # the wrapper (not the pane) is the flex item
    assert "overflow" not in body       # the wrapper itself must never scroll
    js = d[d.index("<script>"):]
    assert "pn.parentElement.appendChild(pn._pb)" in js  # badge outside the scroller


def test_page_badge_is_an_ephemeral_overlay():
    d = transcript.render_html([("user", "x", None)], META)
    rule = re.search(r"\.pagebadge\{([^}]*)\}", d)
    assert rule, ".pagebadge CSS rule required (issue #102)"
    body = rule.group(1)
    assert "position:absolute" in body
    assert "pointer-events:none" in body
    assert "opacity:0" in body and "transition:opacity" in body
    assert "main:not(.split) .pagebadge{display:none}" in d


def test_page_badge_js_computes_pages_and_fades():
    d = transcript.render_html([("user", "x", None)], META)
    js = d[d.index("<script>"):]
    assert "pagebadge" in js
    assert "Math.floor(" in js and "Math.ceil(" in js
    assert "scrollTop" in js and "clientHeight" in js and "scrollHeight" in js
    assert "g+'/'+all" in js
    assert "1000" in js  # fade about 1s after the last scroll
    assert "passive:true" in js


def test_page_badge_js_numbers_one_global_sequence():
    # issue #103: both panes share a single page sequence, so the right pane
    # continues the left instead of restarting at 1.
    d = transcript.render_html([("user", "x", None)], META)
    js = d[d.index("<script>"):]
    assert "panePages" in js  # per-pane page counts feed one shared total
    assert "off+=" in js  # a pane offsets by the page counts before it
    assert "scrollHeight-2" in js  # bottom clamp makes the last page reachable
    assert "g+'/'+all" in js  # badge text is the global page over the total


def test_page_badge_js_sizes_pages_by_visible_viewport():
    # issue #104: pages are measured by the pane's actually visible height
    # (on-screen rect ∩ viewport), and the counter advances on natural
    # gestures because the current page is the screenful under its center.
    d = transcript.render_html([("user", "x", None)], META)
    js = d[d.index("<script>"):]
    assert "getBoundingClientRect" in js  # real on-screen geometry, no fitPanes guess
    assert "visH" in js  # measured visible height drives every page computation
    assert "scrollTop+ch/2" in js  # current page = screenful under the center


def test_pane_sizing_wired_to_split_toggle():
    d = transcript.render_html([("user", "x", None)], META)
    js = d[d.index("<script>"):]
    assert "fitPanes" in js
    assert js.count("fitPanes") >= 4  # definition + start + toggle + resize
    assert "addEventListener('resize'" in js


def test_split_panes_reach_viewport_bottom():
    # issue #107: an 83 px dead strip stayed under both panes in every header
    # state (measured pane bottom 2117 of a 2200 viewport). main's 80 px
    # page-scroll bottom padding bled into split mode, and fitPanes subtracted
    # the zoomed CSS paddings from the screen budget (bottom landed at
    # innerHeight - 0.25*pt - pb). Split mode needs a symmetric gutter and a
    # zoom-correct mirror; non-split keeps its 80 px.
    d = transcript.render_html([("user", "x", None)], META)
    rule = re.search(r"main\.split\{([^}]*)\}", d)
    assert rule, "main.split rule required (issue #107)"
    assert "padding-bottom:10px" in rule.group(1)
    js = d[d.index("<script>"):]
    assert "(window.innerHeight-hh)/0.75" in js  # paddings mirrored through the zoom
    assert "-(pt+pb)" in js
    assert "-hh-pt-pb)/0.75" not in js  # old unit-mixing formula is gone


def test_panes_refit_after_header_collapse_animation():
    # issue #106: fitPanes ran synchronously while .hd was still animating
    # max-height for 180 ms, so it measured the header mid-transition and
    # nothing re-fitted at settle (collapsed pane bottom stuck at 1963 of a
    # 2200 viewport; re-opened panes overflowed to 2271). The pane height
    # must re-fit when the meta-row transition ends, in both directions.
    d = transcript.render_html([("user", "x", None)], META)
    js = d[d.index("<script>"):]
    assert "'transitionend'" in js
    assert "contains('hd')" in js  # re-fit only for the header meta-row animation
    assert js.count("fitPanes") >= 5  # definition + start + toggle + resize + transitionend

# --- issue #109: merge all sessions ------------------------------------------


def test_merge_all_sessions_checkbox():
    d = transcript.render_html([("user", "x", None)], META)
    assert 'id="mg"' in d
    assert "Merge all sessions" in d


def test_merge_builder_desc_headers_lazy_mount():
    d = transcript.render_html([("user", "x", None)], META)
    assert "CC_SESSIONS" in d            # the existing manifest drives it
    assert "sesshd" in d                 # one header block per session
    assert "IntersectionObserver" in d   # sidecars lazy mount on scroll
    assert ".content.js" in d            # per-export sidecar protocol
    assert "__ccMergePut" in d           # sidecar entry point
    assert "ccMergeBuild()" in d         # init builds the merged doc (issue #112)


def test_merge_namespaces_embedded_ids():
    # two sessions embedding the same id must not collide once merged
    d = transcript.render_html([("user", "x", None)], META)
    assert "querySelectorAll('[id]')" in d
    assert "querySelectorAll('[href]')" in d
    assert "label[for]" in d


def test_merge_default_checked_switcher_clears():
    # issue #112: no persistence but default ON - every fresh open renders
    # the checkbox checked and builds the merged document at init; choosing
    # from the switcher clears any residual mg key
    d = transcript.render_html([("user", "x", None)], META)
    assert 'id="mg" checked' in d
    assert "if(mg.checked){ccMergeBuild();}" in transcript._MERGE_JS
    assert "localStorage.removeItem('mg')" in d
    assert "getElementById('s')" in d


def test_export_writes_merge_sidecar(tmp_path):
    proj = tmp_path / "proj"
    dest = proj / "sessions" / "009" / "checkpoint"
    stem = transcript.export_session(_fixture(tmp_path), dest, _meta())
    assert stem
    side = (dest / f"{stem}.content.js").read_text(encoding="utf-8")
    assert side.startswith("window.__ccMergePut(")
    assert "<section" in side            # the full chronological flow


def test_export_sidecar_nnn_falls_back_to_dir(tmp_path):
    proj = tmp_path / "proj"
    dest = proj / "sessions" / "012" / "checkpoint"
    m = _meta()
    m.pop("nnn")
    stem = transcript.export_session(_fixture(tmp_path), dest, m)
    side = (dest / f"{stem}.content.js").read_text(encoding="utf-8")
    assert side.startswith("window.__ccMergePut(12,")


def test_export_sidecar_carries_sticky_fix_bootstrap(tmp_path):
    # issue #118: pages exported before the fix keep their old inline CSS,
    # so the sidecar also injects the split flush-stack override late.
    # The bootstrap must sit AFTER the __ccMergePut call (the startswith
    # contract above) and stay idempotent via its element id.
    proj = tmp_path / "proj"
    dest = proj / "sessions" / "007" / "checkpoint"
    stem = transcript.export_session(_fixture(tmp_path), dest, _meta())
    side = (dest / f"{stem}.content.js").read_text(encoding="utf-8")
    assert side.startswith("window.__ccMergePut(")
    assert "ccStickyFix" in side
    assert "main.merge.split .sesshd{margin:0}" in side
    assert "main.merge.split .ccin>.block:last-of-type{margin-bottom:0}" in side
    assert side.index("ccStickyFix") > side.rindex("<section")

# --- issue #110: merged split view + per-session accent colors --------------


def test_merge_split_pane_containers():
    # checking merge while the 2-column box is on must yield the same
    # two-pane structure as the single-session split view
    js = transcript._MERGE_JS
    assert "panewrap" in js            # builder mirrors the split structure
    assert "Math.ceil(" in js          # count distribution, newer half left


def test_merge_split_observer_rooted_in_pane():
    # lazy mount needs the pane itself as root, viewport root would never
    # intersect content below the pane fold
    assert "root:" in transcript._MERGE_JS


def test_merge_session_palette_theme_blocks():
    js, css = transcript._MERGE_JS, transcript._CSS
    assert "%4" in js                  # stable color per session number
    for tok in ("--acc0", "--acc1", "--acc2", "--acc3"):
        assert css.count(tok) >= 3     # light + explicit dark + auto-dark
    assert ".ccin" in css              # left stripe on session content


def test_merge_placeholder_removed_on_fill():
    # the "loading..." placeholder must not survive the mounted content
    js = transcript._MERGE_JS
    assert ".ccph" in js and ".remove()" in js


def test_merge_split_toggle_rewires_merged_doc():
    # toggling the 2-column box while merged re-lays out the merged doc
    assert "mgMain.classList.toggle('split'" in transcript._MERGE_JS


def test_split_fit_targets_active_main():
    # heights and the badge sequence must follow whichever document is
    # actually shown (original or merged)
    assert "main.merge" in transcript._JS

# --- issue #116: search must follow the visible document --------------------


def test_search_targets_active_main_not_load_time_cache():
    # The merged view is the default since #112; the search loop cached
    # ``.block`` nodes at load time, so it only ever marked the hidden
    # original main and lazy-mounted merge sections stayed unmarked.
    js = transcript._JS
    assert "blocks=[...document.querySelectorAll('.block')]" not in js
    assert "var am=activeMain()" in js
    assert "am.querySelectorAll('.block')" in js


def test_search_mounts_pending_sections_before_marking():
    # "marks all matches" must cover sections not yet lazy-mounted: a run
    # with an active query mounts every pending placeholder first.
    js = transcript._JS
    assert ".ccph:not([data-load])" in js and "forEach(ccPh)" in js


def test_search_remarks_after_lazy_mount():
    # sections that mount after the run (scroll or mount-all) must get
    # marked too: each fill debounces a re-run while a query is active.
    js = transcript._MERGE_JS
    assert "setTimeout(run,250)" in js

# --- issue #111: merged session header spans the row ------------------------


def test_merge_session_header_spans_row():
    # the base h2 rule caps width at max-content (inline chip look);
    # merged session headers must fill their pane row instead
    css = transcript._CSS
    i = css.index("main.merge .sesshd{")
    rule = css[i:css.index("}", i)]
    assert "width:auto" in rule
    # #119 lays the header row out as flex (chevron | label | badge);
    # either block or flex fills the pane row (vs the max-content base h2)
    assert "display:flex" in rule or "display:block" in rule

# --- issue #113: merged chips must open their own gallery -------------------


def test_merge_namespaces_chip_data_g():
    # chips carry data-g pointing at their gallery id; the merge rewrites
    # ids to s<nnn>-<id> but not data-g, so getElementById hit the hidden
    # original export's bare-id gallery and a foreign session's image
    # opened (issue #113)
    js = transcript._MERGE_JS
    assert "querySelectorAll('[data-g]')" in js
    assert "setAttribute('data-g',pre+el.getAttribute('data-g'))" in js

# --- issue #114: prominent modern session divider ----------------------------


def test_merge_session_header_prominent_divider():
    css = transcript._CSS
    # soft accent tint tokens in all three theme blocks
    for tok in ("--accbg0", "--accbg1", "--accbg2", "--accbg3"):
        assert css.count(tok) >= 3, tok
    # header surface comes from theme tokens (issue #119 variant A: neutral
    # --fg title on --bg, no accent tint); accent stays identity-only as the
    # left band and the thick top line
    i = css.index("main.merge .sesshd{")
    rule = css[i:css.index("}", i)]
    assert "background:var(--bg)" in rule
    assert "color:var(--fg)" in rule
    for n in range(4):
        i = css.index(f"main.merge section.c{n} .sesshd{{")
        rule = css[i:css.index("}", i)]
        assert f"border-left-color:var(--acc{n})" in rule
        assert f"border-top:3px solid var(--acc{n})" in rule
        assert "accbg" not in rule
        # no accent title colour ("border-left-color" is the allowed accent use)
        assert "color:var(--acc" not in rule.replace("border-left-color", "")
    # 2 px reading gap below the header in the merged flow (issue #119); the
    # split flush handoff (issue #118) stays 0 via the split rule below
    assert "main.merge .sesshd{margin-bottom:2px}" in css
    # sticky at the pane top while its session scrolls (split mode); every
    # margin around the header is zeroed (and the last content block drops
    # its bottom margin) so the sticky headers hand off flush with no tail
    # block or gap strip above the incoming header (issue #118)
    assert "main.merge.split .sesshd{position:sticky;top:0;z-index:5;margin:0}" in css
    assert "main.merge.split .ccin>.block:last-of-type{margin-bottom:0}" in css
    # the page badge must stay above the sticky header
    i = css.index(".pagebadge{")
    assert "z-index:6" in css[i:css.index("}", i)]


def test_merge_header_collapse_chevron_and_badge():
    # issue #119 (variant A): the header carries a chevron toggle with
    # aria-expanded that collapses/expands the session's .ccin, plus a
    # muted "N block" badge; every session starts expanded and the state
    # is never persisted.
    js = transcript._MERGE_JS
    assert "ccchev" in js
    assert "aria-expanded','true'" in js
    assert "aria-expanded',c?'false':'true'" in js
    assert "classList.toggle('collapsed')" in js
    assert "classList.add('collapsed')" not in js   # no session starts collapsed
    assert "ccblk" in js
    assert "' block'" in js
    css = transcript._CSS
    assert "main.merge section.collapsed .ccin{display:none}" in css
    assert "main.merge .ccchev{" in css
    assert "main.merge .ccblk{" in css

def test_sidecar_carries_galleries_for_merged_chips(tmp_path):
    # merged chips open galleries by id; the sidecar must carry its own
    # .lbg galleries (issue #113: it carried only sections, so a click in
    # a merged session resolved to the hidden original export's gallery
    # and opened a foreign session's image)
    p = tmp_path / "s.jsonl"
    rec = {"type": "user", "timestamp": "2026-11-20T10:00:00.000Z",
           "message": {"content": [{"type": "text", "text": "[Image: source: /x/1.png]"}, _img()]}}
    p.write_text(json.dumps(rec) + "\n", encoding="utf-8")
    dest = tmp_path / "proj" / "sessions" / "007" / "checkpoint"
    stem = transcript.export_session(p, dest, {"name": "g", "nnn": 7})
    side = (dest / f"{stem}.content.js").read_text(encoding="utf-8")
    body = side.split(", ", 1)[1]
    # cut at the end of the __ccMergePut call: the issue #118 sticky-fix
    # bootstrap follows it and contains its own closing parens
    html = json.loads(body[:body.index(");\n")])
    assert 'class="lbg"' in html
    assert 'data-g="lb-' in html
