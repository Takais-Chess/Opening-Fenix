from PyQt6.QtCore import Qt, QUrl

from opening_fenix.core.services.help_service import (
    get_article_by_id,
    load_help_content,
    search_articles,
)
from opening_fenix.core.translation import translator
from opening_fenix.gui.dialogs.help_dialog import (
    AskQuestionDialog,
    HelpHandbookDialog,
    create_help_topic_button,
    format_help_question_payload,
    open_help_handbook,
    submit_help_question,
)
from opening_fenix.gui.styles import set_dark_mode
from opening_fenix.gui.widgets.title_bar import CustomTitleBar


def test_help_content_de_en_parity_and_integrity():
    de_cats, de_articles = load_help_content(lang_code="de", include_public_only=True)
    en_cats, en_articles = load_help_content(lang_code="en", include_public_only=True)

    assert de_cats and en_cats
    assert de_articles and en_articles

    de_cat_ids = [c.id for c in de_cats]
    en_cat_ids = [c.id for c in en_cats]
    assert de_cat_ids == en_cat_ids

    de_art_ids = [a.id for a in de_articles]
    en_art_ids = [a.id for a in en_articles]
    assert de_art_ids == en_art_ids

    for lang_cats, lang_articles in ((de_cats, de_articles), (en_cats, en_articles)):
        cat_id_set = {c.id for c in lang_cats}
        art_id_set = {a.id for a in lang_articles}
        for art in lang_articles:
            assert art.category in cat_id_set, f"Article {art.id} has unknown category {art.category}"
            assert art.summary.strip(), f"Article {art.id} should have a summary"
            for rel_id in art.related:
                assert rel_id in art_id_set, f"Article {art.id} links to unknown related article {rel_id}"

        levels = get_article_by_id(lang_articles, "levels")
        assert levels is not None
        assert levels.summary.strip()
        assert any(sec.table is not None and len(sec.table.rows) >= 2 for sec in levels.sections)


def test_help_search_ranking_and_filtering():
    _, de_articles = load_help_content(lang_code="de", include_public_only=True)
    _, en_articles = load_help_content(lang_code="en", include_public_only=True)

    assert search_articles(en_articles, "") == en_articles
    assert search_articles(en_articles, "   ") == en_articles

    for query in ("level", "elo", "difficulty"):
        results = search_articles(en_articles, query)
        assert results, f"Expected results for EN query {query!r}"
        assert any(a.id == "levels" for a in results)
    assert search_articles(en_articles, "level")[0].id == "levels"

    de_results = search_articles(de_articles, "stufen")
    assert de_results and de_results[0].id == "levels"

    narrowed = search_articles(en_articles, "level basics")
    assert narrowed and narrowed[0].id == "levels"
    assert len(narrowed) < len(en_articles)

    assert search_articles(en_articles, "zzzxxyyqq_nonexistent") == []


def test_help_handbook_dialog_navigation_search_and_themes(qtbot):
    prev_lang = translator.current_lang
    try:
        translator.load_language("en")
        for dark in (False, True):
            set_dark_mode(dark)
            dlg = HelpHandbookDialog(initial_topic_id="levels")
            qtbot.addWidget(dlg)

            assert dlg._current_article_id == "levels"
            assert "Levels Explained" in dlg.article_browser.toPlainText()
            assert not hasattr(dlg, "btn_back")
            assert not hasattr(dlg, "btn_forward")

            # Follow internal help:// cross-link navigates directly to target article
            dlg._on_anchor_clicked(QUrl("help://priorities"))
            assert dlg._current_article_id == "priorities"

            # Selecting articles by ID works across the sidebar order
            ordered = list(dlg._ordered_article_ids)
            assert len(ordered) == len(dlg.articles)
            assert dlg.select_article(ordered[0])
            assert dlg._current_article_id == ordered[0]

            # Search filtering, in-text highlighting & empty state
            dlg.set_search_query("hole finder")
            assert not dlg.lbl_search_status.isHidden()
            assert dlg._current_article_id == "hole_finder"
            hl_color = "#78350f" if dark else "#fde68a"
            assert hl_color in dlg.article_browser.toHtml().lower()

            dlg.set_search_query("zzzxxyyqq_nonexistent")
            assert not dlg.lbl_search_status.isHidden()
            assert "No matching entries" in dlg.article_browser.toPlainText()

            # Clearing search restores full tree and removes highlight spans
            dlg.set_search_query("")
            assert dlg.lbl_search_status.isHidden()
            assert dlg.topic_tree.topLevelItemCount() == len(dlg.categories)
            assert hl_color not in dlg.article_browser.toHtml().lower()
    finally:
        set_dark_mode(False)
        translator.load_language(prev_lang)


def test_custom_title_bar_has_help_button(qtbot):
    bar = CustomTitleBar()
    qtbot.addWidget(bar)
    assert bar.btn_help is not None
    assert bar.btn_help.objectName() == "HelpTitleButton"

    # Verify the HiDPI '?' icon renders across all 4 quadrants (never clipped)
    img = bar.btn_help.icon().pixmap(32, 32).toImage()
    w, h = img.width(), img.height()
    mid_x, mid_y = w // 2, h // 2
    quadrants = (
        (0, mid_x, 0, mid_y),
        (mid_x, w, 0, mid_y),
        (0, mid_x, mid_y, h),
        (mid_x, w, mid_y, h),
    )
    for x0, x1, y0, y1 in quadrants:
        assert any(
            img.pixelColor(x, y).alpha() > 0
            for x in range(x0, x1)
            for y in range(y0, y1)
        ), f"Help icon quadrant ({x0}..{x1}, {y0}..{y1}) is empty/clipped"


def test_help_question_payload_and_submission(monkeypatch):
    no_email = format_help_question_payload("How do levels work?", email="", topic_id="levels")
    assert "[HANDBOOK QUESTION]" in no_email
    assert "Topic: levels" in no_email
    assert "How do levels work?" in no_email
    assert "(none provided)" in no_email

    with_email = format_help_question_payload("What is priority?", email="user@example.com", topic_id="priorities")
    assert "Topic: priorities" in with_email
    assert "What is priority?" in with_email
    assert "user@example.com" in with_email

    captured = {}

    def fake_submit_bug_report(user_description="", window=None, include_diagnostics=True, timeout=15):
        captured["description"] = user_description
        captured["include_diagnostics"] = include_diagnostics
        captured["timeout"] = timeout
        return True, ""

    import opening_fenix.gui.dialogs.bug_report_dialog as brd
    monkeypatch.setattr(brd, "submit_bug_report", fake_submit_bug_report)

    ok, err = submit_help_question("Test question", email="a@b.com", topic_id="levels", timeout=9)
    assert ok is True
    assert err == ""
    assert captured["include_diagnostics"] is False
    assert captured["timeout"] == 9
    assert "Test question" in captured["description"]
    assert "a@b.com" in captured["description"]


def test_ask_question_dialog_and_handbook_button(qtbot):
    handbook = HelpHandbookDialog(initial_topic_id="levels")
    qtbot.addWidget(handbook)
    assert handbook.btn_ask_question is not None

    dlg = AskQuestionDialog(topic_id="levels")
    qtbot.addWidget(dlg)
    assert not dlg.btn_send.isEnabled()

    # Question alone (no email) enables Send
    dlg.question_edit.setPlainText("Can you explain level 2?")
    assert dlg.btn_send.isEnabled()

    # Adding optional email keeps Send enabled
    dlg.email_input.setText("player@example.com")
    assert dlg.btn_send.isEnabled()

    # Clearing question disables Send again
    dlg.question_edit.setPlainText("   ")
    assert not dlg.btn_send.isEnabled()


def test_open_help_handbook_is_non_modal_and_reused(qtbot):
    dlg1 = open_help_handbook(topic_id="levels")
    qtbot.addWidget(dlg1)
    assert not dlg1.isModal()
    assert dlg1.windowModality() == Qt.WindowModality.NonModal
    assert dlg1._current_article_id == "levels"

    dlg2 = open_help_handbook(topic_id="transpositions")
    assert dlg2 is dlg1
    assert dlg2._current_article_id == "transpositions"

    dlg1.close()
    qtbot.wait(20)


def test_create_help_topic_button_jumps_to_topic(qtbot):
    btn = create_help_topic_button("transpositions")
    qtbot.addWidget(btn)
    assert btn.objectName() == "HelpTopicShortcutButton"
    btn.click()
    from opening_fenix.gui.dialogs import help_dialog
    active = help_dialog._active_handbook_dialog
    assert active is not None
    qtbot.addWidget(active)
    assert active._current_article_id == "transpositions"
    active.close()
    qtbot.wait(20)


def test_help_diagrams_parity_and_render(qtbot):
    from opening_fenix.gui.dialogs.help_dialog import _palette
    from opening_fenix.gui.dialogs.help_diagrams import AVAILABLE_DIAGRAMS, render_help_diagram_html

    _, de_articles = load_help_content(lang_code="de", include_public_only=True)
    _, en_articles = load_help_content(lang_code="en", include_public_only=True)

    de_diags = [(a.id, s.diagram) for a in de_articles for s in a.sections if s.diagram]
    en_diags = [(a.id, s.diagram) for a in en_articles for s in a.sections if s.diagram]

    assert de_diags and en_diags
    assert de_diags == en_diags
    assert {d for _, d in de_diags} == AVAILABLE_DIAGRAMS

    try:
        for dark in (False, True):
            set_dark_mode(dark)
            pal = _palette()
            for lang in ("de", "en"):
                for diag_id in sorted(AVAILABLE_DIAGRAMS):
                    out = render_help_diagram_html(diag_id, lang, pal)
                    assert '<img src="data:image/png;base64,' in out, f"Failed rendering {diag_id} ({lang}, dark={dark})"
    finally:
        set_dark_mode(False)


def test_help_handbook_renders_inline_markdown_without_raw_markers(qtbot):
    from opening_fenix.gui.dialogs.help_dialog import _build_article_html

    prev_lang = translator.current_lang
    try:
        for lang in ("en", "de"):
            translator.load_language(lang)
            categories, articles = load_help_content(lang_code=lang, include_public_only=True)
            cats_by_id = {c.id: c for c in categories}
            dlg = HelpHandbookDialog(initial_topic_id="levels")
            qtbot.addWidget(dlg)

            for art in articles:
                dlg.select_article(art.id)
                plain = dlg.article_browser.toPlainText()
                assert "**" not in plain, f"Raw '**' leaked in {lang}/{art.id}"
                assert "`" not in plain, f"Raw '`' leaked in {lang}/{art.id}"
                assert "*" not in plain, f"Raw '*' leaked in {lang}/{art.id}"

            # Verify nested bold+code and italic tags render in hole_finder
            hole_finder = get_article_by_id(articles, "hole_finder")
            assert hole_finder is not None
            raw_html = _build_article_html(
                hole_finder,
                cats_by_id.get(hole_finder.category),
                articles,
                highlight_terms=["HOLES", "LÜCKEN"],
            )
            assert "<b>" in raw_html
            assert "<code " in raw_html
            assert "<i>" in raw_html
            assert "#fde68a" in raw_html.lower() or "#78350f" in raw_html.lower()
    finally:
        set_dark_mode(False)
        translator.load_language(prev_lang)
