from __future__ import annotations

import html
import re
from typing import Optional

from PyQt6.QtCore import QSize, Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QDesktopServices, QFont
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from opening_fenix.core.services.help_service import (
    HelpArticle,
    HelpCategory,
    get_article_by_id,
    load_help_content,
    search_articles,
)
from opening_fenix.core.translation import tr_ui
from opening_fenix.gui.scaling import scale
from opening_fenix.gui.styles import COLORS, get_scrollbar_style, is_dark_mode, set_consistent_icon


def _palette() -> dict[str, str]:
    """Unified, high-contrast editorial palette with a single restrained brand accent."""
    if is_dark_mode():
        return {
            "surface": COLORS["beige"],
            "subtle": "#252a34",
            "pill": "#2a303c",
            "pill_hover": "#343b49",
            "selected": "#2f241c",
            "border": COLORS["border"],
            "input_border": "#464f60",
            "text": COLORS["brown_text"],
            "muted": "#9ca3af",
            "focus": "#fb923c",
            "accent": "#fb923c",
            "accent_soft_bg": "#2f241c",
            "accent_text": "#fdba74",
            "hl_bg": "#78350f",
            "hl_fg": "#fef3c7",
            "primary_bg": "#e5e7eb",
            "primary_fg": "#181a1f",
            "primary_hover": "#cbd5e1",
        }
    return {
        "surface": "#ffffff",
        "subtle": "#f7f5f2",
        "pill": "#f3f1ee",
        "pill_hover": "#e8e4de",
        "selected": "#fdf3eb",
        "border": "#e2ddd6",
        "input_border": "#d6cfc7",
        "text": "#2c1e1a",
        "muted": "#736862",
        "focus": "#c2410c",
        "accent": "#c2410c",
        "accent_soft_bg": "#fdf3eb",
        "accent_text": "#9a3412",
        "hl_bg": "#fde68a",
        "hl_fg": "#1c1917",
        "primary_bg": "#3e2723",
        "primary_fg": "#ffffff",
        "primary_hover": "#523530",
    }


_URL_RE = re.compile(r"https?://[^\s<]+")


def _linkify_urls(escaped_html: str, accent: str) -> str:
    """Turns plain http(s) URLs inside escaped HTML into clickable external links."""
    def _replace(match: re.Match[str]) -> str:
        url = match.group(0)
        return f'<a href="{url}" style="color:{accent}; text-decoration:underline;">{url}</a>'
    return _URL_RE.sub(_replace, escaped_html)


def _highlight_html(text: str, terms: Optional[list[str]], hl_bg: str, hl_fg: str) -> str:
    """HTML-escapes text and highlights case-insensitive matches for any search term."""
    if not text:
        return ""
    if not terms:
        return html.escape(text)
    unique_terms = sorted({t.strip() for t in terms if t and t.strip()}, key=len, reverse=True)
    if not unique_terms:
        return html.escape(text)
    pattern = re.compile("|".join(re.escape(t) for t in unique_terms), re.IGNORECASE)
    out: list[str] = []
    pos = 0
    for match in pattern.finditer(text):
        start, end = match.span()
        if start > pos:
            out.append(html.escape(text[pos:start]))
        out.append(
            f'<span style="background-color:{hl_bg}; color:{hl_fg}; '
            f'font-weight:700; padding:0 2px;">{html.escape(match.group(0))}</span>'
        )
        pos = end
    if pos < len(text):
        out.append(html.escape(text[pos:]))
    return "".join(out)


def format_help_question_payload(
    question: str,
    email: str = "",
    topic_id: Optional[str] = None,
) -> str:
    """Formats a user question for submission to the Discord webhook worker."""
    topic = (topic_id or "").strip() or "general"
    q_clean = (question or "").strip()
    e_clean = (email or "").strip()
    email_line = e_clean if e_clean else "(none provided)"
    return (
        f"[HANDBOOK QUESTION] (Topic: {topic})\n"
        f"Question:\n{q_clean}\n\n"
        f"Reply Email: {email_line}"
    )


def submit_help_question(
    question: str,
    email: str = "",
    topic_id: Optional[str] = None,
    window=None,
    timeout: int = 15,
) -> tuple[bool, str]:
    """Submits a handbook question via the existing Cloudflare Discord worker."""
    from opening_fenix.gui.dialogs.bug_report_dialog import submit_bug_report

    payload = format_help_question_payload(question=question, email=email, topic_id=topic_id)
    return submit_bug_report(
        user_description=payload,
        window=window,
        include_diagnostics=False,
        timeout=timeout,
    )


class _QuestionSubmitThread(QThread):
    finished_result = pyqtSignal(bool, str)

    def __init__(
        self,
        question: str,
        email: str = "",
        topic_id: Optional[str] = None,
        source_window=None,
        parent=None,
    ):
        super().__init__(parent)
        self._question = question
        self._email = email
        self._topic_id = topic_id
        self._source_window = source_window

    def run(self) -> None:
        ok, err = submit_help_question(
            question=self._question,
            email=self._email,
            topic_id=self._topic_id,
            window=self._source_window,
        )
        self.finished_result.emit(ok, err)


class AskQuestionDialog(QDialog):
    """Simple dialog to send a question (with optional reply email) to Discord."""

    def __init__(self, parent=None, topic_id: Optional[str] = None):
        super().__init__(parent)
        self._source_window = parent
        self._topic_id = topic_id
        self._submit_thread: Optional[_QuestionSubmitThread] = None

        self.setWindowTitle(tr_ui("help.ask_title", "Frage stellen"))
        self.setMinimumSize(scale(480), scale(360))
        self.resize(scale(520), scale(390))
        self.setModal(True)
        set_consistent_icon(self)

        self._init_ui()

    def _init_ui(self) -> None:
        pal = _palette()
        self.setObjectName("AskQuestionDialog")
        self.setStyleSheet(
            f"""
            QDialog#AskQuestionDialog {{
                background-color: {pal['surface']};
                color: {pal['text']};
            }}
            QLabel#AskTitle {{
                color: {pal['text']};
                font-size: {scale(17)}px;
                font-weight: 800;
            }}
            QLabel#AskSubtitle {{
                color: {pal['muted']};
                font-size: {scale(12)}px;
            }}
            QLabel#AskFieldLabel {{
                color: {pal['text']};
                font-size: {scale(12)}px;
                font-weight: 600;
            }}
            QLabel#AskStatusLabel {{
                color: {pal['muted']};
                font-size: {scale(12)}px;
            }}
            QPlainTextEdit#AskQuestionEdit, QLineEdit#AskEmailInput {{
                background-color: {pal['subtle']};
                color: {pal['text']};
                border: 1px solid {pal['border']};
                border-radius: {scale(8)}px;
                padding: {scale(8)}px {scale(10)}px;
                font-size: {scale(13)}px;
            }}
            QPlainTextEdit#AskQuestionEdit:focus, QLineEdit#AskEmailInput:focus {{
                border: 1px solid {pal['focus']};
            }}
            QPushButton#AskCancelButton {{
                background-color: {pal['pill']};
                color: {pal['text']};
                border: 1px solid {pal['border']};
                border-radius: {scale(8)}px;
                font-size: {scale(13)}px;
                font-weight: 600;
                padding: {scale(7)}px {scale(16)}px;
            }}
            QPushButton#AskCancelButton:hover {{
                background-color: {pal['pill_hover']};
            }}
            QPushButton#AskSendButton {{
                background-color: {pal['primary_bg']};
                color: {pal['primary_fg']};
                border: none;
                border-radius: {scale(8)}px;
                font-size: {scale(13)}px;
                font-weight: 700;
                padding: {scale(7)}px {scale(18)}px;
            }}
            QPushButton#AskSendButton:hover:enabled {{
                background-color: {pal['primary_hover']};
            }}
            QPushButton#AskSendButton:disabled {{
                background-color: {pal['pill']};
                color: {pal['muted']};
            }}
            """
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(scale(22), scale(20), scale(22), scale(18))
        layout.setSpacing(scale(10))

        lbl_title = QLabel(tr_ui("help.ask_title", "Frage stellen"))
        lbl_title.setObjectName("AskTitle")
        layout.addWidget(lbl_title)

        lbl_sub = QLabel(
            tr_ui(
                "help.ask_subtitle",
                "Nichts Passendes gefunden? Sende deine Frage direkt an unseren Discord-Server.",
            )
        )
        lbl_sub.setObjectName("AskSubtitle")
        lbl_sub.setWordWrap(True)
        layout.addWidget(lbl_sub)

        lbl_q = QLabel(tr_ui("help.ask_question_label", "Deine Frage:"))
        lbl_q.setObjectName("AskFieldLabel")
        layout.addWidget(lbl_q)

        self.question_edit = QPlainTextEdit()
        self.question_edit.setObjectName("AskQuestionEdit")
        self.question_edit.setPlaceholderText(
            tr_ui("help.ask_question_placeholder", "Was ist unklar oder was möchtest du wissen?")
        )
        self.question_edit.textChanged.connect(self._update_send_enabled)
        layout.addWidget(self.question_edit, 1)

        lbl_email = QLabel(tr_ui("help.ask_email_label", "E-Mail für Antwort (optional):"))
        lbl_email.setObjectName("AskFieldLabel")
        layout.addWidget(lbl_email)

        self.email_input = QLineEdit()
        self.email_input.setObjectName("AskEmailInput")
        self.email_input.setPlaceholderText(
            tr_ui(
                "help.ask_email_placeholder",
                "Optional: deine@email.de – einfach leer lassen, um ohne E-Mail zu senden",
            )
        )
        layout.addWidget(self.email_input)

        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("AskStatusLabel")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setVisible(False)
        layout.addWidget(self.lbl_status)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(scale(8))
        btn_row.addStretch()

        self.btn_cancel = QPushButton(tr_ui("common.cancel", "Abbrechen"))
        self.btn_cancel.setObjectName("AskCancelButton")
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_cancel)

        self.btn_send = QPushButton(tr_ui("help.ask_btn_send", "Frage senden"))
        self.btn_send.setObjectName("AskSendButton")
        self.btn_send.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_send.setEnabled(False)
        self.btn_send.clicked.connect(self._on_send_clicked)
        btn_row.addWidget(self.btn_send)

        layout.addLayout(btn_row)

    def _update_send_enabled(self) -> None:
        has_question = bool(self.question_edit.toPlainText().strip())
        self.btn_send.setEnabled(has_question and self._submit_thread is None)

    def _on_send_clicked(self) -> None:
        question = self.question_edit.toPlainText().strip()
        if not question:
            return
        email = self.email_input.text().strip()

        self.question_edit.setEnabled(False)
        self.email_input.setEnabled(False)
        self.btn_send.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        self.lbl_status.setText(tr_ui("help.ask_sending", "Wird gesendet..."))
        self.lbl_status.setVisible(True)

        self._submit_thread = _QuestionSubmitThread(
            question=question,
            email=email,
            topic_id=self._topic_id,
            source_window=self._source_window,
            parent=self,
        )
        self._submit_thread.finished_result.connect(self._on_submit_finished)
        self._submit_thread.start()

    def _on_submit_finished(self, ok: bool, err: str) -> None:
        self._submit_thread = None
        if ok:
            QMessageBox.information(
                self,
                tr_ui("help.ask_sent_title", "Frage gesendet"),
                tr_ui("help.ask_sent_body", "Vielen Dank! Deine Frage wurde erfolgreich übermittelt."),
            )
            self.accept()
            return

        self.question_edit.setEnabled(True)
        self.email_input.setEnabled(True)
        self.btn_cancel.setEnabled(True)
        self._update_send_enabled()
        prefix = tr_ui("help.ask_error_prefix", "Fehler beim Senden:")
        self.lbl_status.setText(f"{prefix} {err}")
        self.lbl_status.setVisible(True)


def _build_article_html(
    article: HelpArticle,
    category: Optional[HelpCategory],
    all_articles: list[HelpArticle],
    highlight_terms: Optional[list[str]] = None,
) -> str:
    """Renders a HelpArticle into high-contrast, theme-aware HTML for QTextBrowser."""
    pal = _palette()
    text = pal["text"]
    muted = pal["muted"]
    border = pal["border"]
    subtle_bg = pal["subtle"]
    pill_bg = pal["pill"]
    accent = pal["accent"]
    hl_bg = pal["hl_bg"]
    hl_fg = pal["hl_fg"]

    def hl(s: str) -> str:
        return _highlight_html(s, highlight_terms, hl_bg, hl_fg)

    parts: list[str] = [
        f"""
        <html>
        <head>
        <style>
            body {{
                color: {text};
                font-family: 'Segoe UI', Arial, sans-serif;
                font-size: {scale(13)}px;
                line-height: 1.55;
                margin: 0;
                padding: {scale(6)}px {scale(8)}px;
            }}
            h1 {{
                color: {text};
                font-size: {scale(22)}px;
                font-weight: 800;
                line-height: 1.2;
                margin-top: 0;
                margin-bottom: {scale(12)}px;
            }}
            h2 {{
                color: {text};
                font-size: {scale(15)}px;
                font-weight: 700;
                margin-top: {scale(18)}px;
                margin-bottom: {scale(8)}px;
                border-bottom: 1px solid {border};
                padding-bottom: {scale(4)}px;
            }}
            p {{
                margin-top: 0;
                margin-bottom: {scale(9)}px;
                color: {text};
            }}
            ul {{
                margin-top: {scale(4)}px;
                margin-bottom: {scale(10)}px;
                padding-left: {scale(20)}px;
            }}
            li {{
                margin-bottom: {scale(5)}px;
                color: {text};
            }}
            table {{
                border-collapse: collapse;
                width: 100%;
                margin-top: {scale(8)}px;
                margin-bottom: {scale(12)}px;
            }}
            th {{
                background-color: {subtle_bg};
                color: {text};
                font-weight: 700;
                text-align: left;
                padding: {scale(7)}px {scale(10)}px;
                border: 1px solid {border};
            }}
            td {{
                padding: {scale(7)}px {scale(10)}px;
                border: 1px solid {border};
                color: {text};
                vertical-align: top;
            }}
            a {{
                color: {text};
                text-decoration: none;
            }}
        </style>
        </head>
        <body>
        """
    ]

    parts.append(f"<h1>{hl(article.title)}</h1>")

    if article.summary:
        tldr_label = html.escape(tr_ui("help.tldr_label", "Kurz erklärt"))
        parts.append(
            f'<table width="100%" cellspacing="0" cellpadding="{scale(12)}" '
            f'style="margin-bottom:{scale(14)}px; border:none;">'
            f'<tr><td style="background-color:{subtle_bg}; border:none; '
            f'border-left:3px solid {accent}; color:{text}; padding:{scale(10)}px {scale(14)}px;">'
            f'<b style="color:{text};">{tldr_label}:</b> {hl(article.summary)}'
            f"</td></tr></table>"
        )

    for section in article.sections:
        if section.heading:
            parts.append(f"<h2>{hl(section.heading)}</h2>")
        if section.diagram:
            from opening_fenix.core.translation import translator
            from opening_fenix.gui.dialogs.help_diagrams import render_help_diagram_html

            diag_html = render_help_diagram_html(section.diagram, translator.current_lang, pal)
            if diag_html:
                parts.append(diag_html)
        for para in section.paragraphs:
            parts.append(f"<p>{_linkify_urls(hl(para), accent)}</p>")
        if section.bullets:
            parts.append("<ul>")
            for bullet in section.bullets:
                parts.append(f"<li>{hl(bullet)}</li>")
            parts.append("</ul>")
        if section.table and (section.table.headers or section.table.rows):
            parts.append("<table>")
            if section.table.headers:
                parts.append("<tr>")
                for h in section.table.headers:
                    parts.append(f"<th>{hl(h)}</th>")
                parts.append("</tr>")
            for row in section.table.rows:
                parts.append("<tr>")
                for cell in row:
                    parts.append(f"<td>{hl(cell)}</td>")
                parts.append("</tr>")
            parts.append("</table>")

    related_items = [
        rel_art
        for rel_id in article.related
        if (rel_art := get_article_by_id(all_articles, rel_id)) is not None
    ]
    if related_items:
        rel_heading = html.escape(tr_ui("help.related_topics", "Siehe auch:"))
        parts.append(
            f'<div style="margin-top:{scale(20)}px; padding-top:{scale(10)}px; '
            f'border-top:1px solid {border};">'
            f'<p style="color:{muted}; font-weight:700; margin-bottom:{scale(6)}px;">{rel_heading}</p>'
            f"<p>"
        )
        links = [
            f'<a href="help://{html.escape(rel.id)}" '
            f'style="background-color:{pill_bg}; color:{text}; '
            f'font-weight:600; padding:{scale(3)}px {scale(8)}px; '
            f'border:1px solid {border}; text-decoration:none;">→ {html.escape(rel.title)}</a>'
            for rel in related_items
        ]
        parts.append(" &nbsp;&nbsp; ".join(links))
        parts.append("</p></div>")

    parts.append("</body></html>")
    return "".join(parts)


def _build_empty_search_html(query: str) -> str:
    pal = _palette()
    title = html.escape(tr_ui("help.no_results", "Keine passenden Einträge gefunden"))
    body = html.escape(
        tr_ui(
            "help.no_results_body",
            "Versuche es mit einem kürzeren Begriff wie „Level“, „Elo“, „Priorität“, „SRS“ oder „Lücke“.",
        )
    )
    q_escaped = html.escape(query)
    return f"""
    <html>
    <body style="font-family: 'Segoe UI', Arial, sans-serif; color:{pal['text']}; padding:{scale(24)}px;">
        <h2 style="color:{pal['text']}; margin-bottom:{scale(8)}px;">{title}</h2>
        <p style="font-size:{scale(13)}px; color:{pal['muted']}; margin-bottom:{scale(6)}px;">„{q_escaped}“</p>
        <p style="font-size:{scale(13)}px; color:{pal['text']};">{body}</p>
    </body>
    </html>
    """


class HelpHandbookDialog(QDialog):
    """Two-pane searchable in-app handbook and concept lookup dialog."""

    def __init__(self, parent=None, initial_topic_id: Optional[str] = None):
        super().__init__(parent)
        self.setWindowFlag(Qt.WindowType.Window, True)
        self.setModal(False)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setWindowTitle(tr_ui("help.window_title", "Anleitung & Nachschlagewerk"))
        self.setMinimumSize(scale(900), scale(620))
        self.resize(scale(980), scale(680))
        set_consistent_icon(self)

        self.categories, self.articles = load_help_content()
        self._categories_by_id: dict[str, HelpCategory] = {c.id: c for c in self.categories}
        self._current_article_id: Optional[str] = None
        self._ordered_article_ids: list[str] = []
        self._active_search_terms: list[str] = []
        self._suppress_tree_signal: bool = False

        self._init_ui()
        self._populate_tree(self.articles, expand_all=True)

        target_id = initial_topic_id
        if not target_id or get_article_by_id(self.articles, target_id) is None:
            if get_article_by_id(self.articles, "levels") is not None:
                target_id = "levels"
            elif self.articles:
                target_id = self.articles[0].id

        if target_id:
            self.select_article(target_id, record_history=True)

    def _init_ui(self) -> None:
        pal = _palette()
        self.setObjectName("HelpHandbookDialog")
        self.setStyleSheet(
            f"""
            QDialog#HelpHandbookDialog {{
                background-color: {pal['surface']};
                color: {pal['text']};
            }}
            QFrame#HelpAiNoticeBanner {{
                background-color: {pal['accent_soft_bg']};
                border: none;
                border-bottom: 1px solid {pal['border']};
            }}
            QFrame#HelpSidebar {{
                background-color: {pal['surface']};
                border: none;
                border-right: 1px solid {pal['border']};
            }}
            QFrame#HelpContentPane {{
                background-color: {pal['surface']};
                border: none;
            }}
            QFrame#HelpFooter {{
                background-color: {pal['surface']};
                border: none;
                border-top: 1px solid {pal['border']};
            }}
            QLineEdit#HelpSearchInput {{
                background-color: {pal['subtle']};
                color: {pal['text']};
                border: 1px solid {pal['input_border']};
                border-radius: {scale(8)}px;
                padding: {scale(7)}px {scale(10)}px;
                font-size: {scale(13)}px;
            }}
            QLineEdit#HelpSearchInput:focus {{
                border: 1.5px solid {pal['accent']};
                background-color: {pal['surface']};
            }}
            QTreeWidget#HelpTopicTree {{
                background-color: transparent;
                border: none;
                color: {pal['text']};
                font-size: {scale(13)}px;
                outline: none;
            }}
            QTreeWidget#HelpTopicTree::item {{
                padding: {scale(5)}px {scale(8)}px;
                border-radius: {scale(5)}px;
                border-left: 3px solid transparent;
            }}
            QTreeWidget#HelpTopicTree::item:hover {{
                background-color: {pal['subtle']};
            }}
            QTreeWidget#HelpTopicTree::item:selected {{
                background-color: {pal['accent_soft_bg']};
                color: {pal['accent_text']};
                border-left: 3px solid {pal['accent']};
                font-weight: 700;
            }}
            QTextBrowser#HelpArticleBrowser {{
                background-color: transparent;
                border: none;
                color: {pal['text']};
            }}
            QPushButton#HelpNavButton {{
                background-color: {pal['pill']};
                color: {pal['text']};
                border: 1px solid {pal['border']};
                border-radius: {scale(6)}px;
                font-size: {scale(13)}px;
                font-weight: 700;
                padding: {scale(2)}px {scale(8)}px;
            }}
            QPushButton#HelpNavButton:hover:enabled {{
                background-color: {pal['pill_hover']};
            }}
            QPushButton#HelpNavButton:disabled {{
                color: {pal['muted']};
                opacity: 0.45;
            }}
            QPushButton#HelpAskButton {{
                background-color: {pal['pill']};
                color: {pal['text']};
                border: 1px solid {pal['border']};
                border-radius: {scale(8)}px;
                font-size: {scale(13)}px;
                font-weight: 600;
                padding: {scale(7)}px {scale(16)}px;
            }}
            QPushButton#HelpAskButton:hover {{
                background-color: {pal['pill_hover']};
            }}
            QPushButton#HelpCloseButton {{
                background-color: {pal['primary_bg']};
                color: {pal['primary_fg']};
                border: none;
                border-radius: {scale(8)}px;
                font-size: {scale(13)}px;
                font-weight: 700;
                padding: {scale(7)}px {scale(18)}px;
            }}
            QPushButton#HelpCloseButton:hover {{
                background-color: {pal['primary_hover']};
            }}
            QSplitter::handle {{
                background-color: transparent;
                width: 0px;
            }}
            """
            + get_scrollbar_style()
        )

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # --- Top AI Notice Banner ---
        self.ai_notice_banner = QFrame()
        self.ai_notice_banner.setObjectName("HelpAiNoticeBanner")
        ai_banner_layout = QHBoxLayout(self.ai_notice_banner)
        ai_banner_layout.setContentsMargins(scale(16), scale(8), scale(16), scale(8))
        ai_banner_layout.setSpacing(scale(8))

        self.lbl_ai_notice = QLabel(
            tr_ui(
                "help.ai_notice_banner",
                "ℹ️ Hinweis: Alle Erklärungen in diesem Nachschlagewerk wurden vorläufig mit KI erstellt und werden noch manuell überarbeitet.",
            )
        )
        self.lbl_ai_notice.setObjectName("HelpAiNoticeLabel")
        self.lbl_ai_notice.setWordWrap(True)
        self.lbl_ai_notice.setStyleSheet(
            f"color: {pal['accent_text']}; font-size: {scale(12)}px; font-weight: 600; border: none; background: transparent;"
        )
        ai_banner_layout.addWidget(self.lbl_ai_notice)
        root_layout.addWidget(self.ai_notice_banner)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # --- Left Sidebar ---
        sidebar = QFrame()
        sidebar.setObjectName("HelpSidebar")
        sidebar.setMinimumWidth(scale(260))
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(scale(16), scale(16), scale(14), scale(14))
        sidebar_layout.setSpacing(scale(10))

        sidebar_header = QHBoxLayout()
        sidebar_header.setContentsMargins(0, 0, 0, 0)
        sidebar_header.setSpacing(scale(8))

        lbl_sidebar = QLabel(tr_ui("help.sidebar_title", "Nachschlagewerk"))
        lbl_sidebar.setStyleSheet(
            f"color: {pal['text']}; font-size: {scale(16)}px; font-weight: 800; border: none;"
        )
        sidebar_header.addWidget(lbl_sidebar)

        self.lbl_experimental_badge = QLabel(tr_ui("help.experimental_badge", "Experimentell"))
        self.lbl_experimental_badge.setObjectName("HelpExperimentalBadge")
        self.lbl_experimental_badge.setStyleSheet(
            f"background-color: {pal['accent_soft_bg']}; "
            f"color: {pal['accent_text']}; "
            f"border: 1px solid {pal['border']}; "
            f"border-radius: {scale(8)}px; "
            f"padding: {scale(2)}px {scale(7)}px; "
            f"font-size: {scale(10)}px; "
            f"font-weight: 700;"
        )
        sidebar_header.addWidget(self.lbl_experimental_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        sidebar_header.addStretch()
        sidebar_layout.addLayout(sidebar_header)

        self.search_input = QLineEdit()
        self.search_input.setObjectName("HelpSearchInput")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setPlaceholderText(
            tr_ui("help.search_placeholder", "Suchen: Level, Elo, Priorität, SRS...")
        )
        self.search_input.textChanged.connect(self._on_search_changed)
        sidebar_layout.addWidget(self.search_input)

        self.lbl_search_status = QLabel("")
        self.lbl_search_status.setObjectName("HelpSearchStatus")
        self.lbl_search_status.setStyleSheet(
            f"color: {pal['accent_text']}; font-size: {scale(11)}px; font-weight: 700; border: none;"
        )
        self.lbl_search_status.setVisible(False)
        sidebar_layout.addWidget(self.lbl_search_status)

        self.topic_tree = QTreeWidget()
        self.topic_tree.setObjectName("HelpTopicTree")
        self.topic_tree.setColumnCount(1)
        self.topic_tree.setHeaderHidden(True)
        self.topic_tree.setIndentation(scale(14))
        self.topic_tree.setAnimated(True)
        self.topic_tree.currentItemChanged.connect(self._on_tree_current_changed)
        self.topic_tree.itemClicked.connect(self._on_tree_item_clicked)
        sidebar_layout.addWidget(self.topic_tree, 1)

        # --- Right Content Pane ---
        content_pane = QFrame()
        content_pane.setObjectName("HelpContentPane")
        content_layout = QVBoxLayout(content_pane)
        content_layout.setContentsMargins(scale(22), scale(16), scale(22), scale(14))
        content_layout.setSpacing(scale(10))

        nav_row = QHBoxLayout()
        nav_row.setSpacing(scale(6))

        self.btn_back = QPushButton("←")
        self.btn_back.setObjectName("HelpNavButton")
        self.btn_back.setFixedSize(scale(32), scale(28))
        self.btn_back.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_back.setToolTip(tr_ui("help.back_tooltip", "Vorherige Seite"))
        self.btn_back.clicked.connect(self.go_back)
        self.btn_back.setEnabled(False)
        nav_row.addWidget(self.btn_back)

        self.btn_forward = QPushButton("→")
        self.btn_forward.setObjectName("HelpNavButton")
        self.btn_forward.setFixedSize(scale(32), scale(28))
        self.btn_forward.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_forward.setToolTip(tr_ui("help.forward_tooltip", "Nächste Seite"))
        self.btn_forward.clicked.connect(self.go_forward)
        self.btn_forward.setEnabled(False)
        nav_row.addWidget(self.btn_forward)

        self.lbl_category_badge = QLabel("")
        self.lbl_category_badge.setObjectName("HelpCategoryBadge")
        self.lbl_category_badge.setStyleSheet(
            f"background-color: {pal['pill']}; "
            f"color: {pal['muted']}; "
            f"border-radius: {scale(10)}px; "
            f"padding: {scale(3)}px {scale(10)}px; "
            f"font-size: {scale(11)}px; font-weight: 600; border: none;"
        )
        self.lbl_category_badge.setVisible(False)
        nav_row.addWidget(self.lbl_category_badge)
        nav_row.addStretch()

        content_layout.addLayout(nav_row)

        self.article_browser = QTextBrowser()
        self.article_browser.setObjectName("HelpArticleBrowser")
        self.article_browser.setOpenExternalLinks(False)
        self.article_browser.setOpenLinks(False)
        self.article_browser.anchorClicked.connect(self._on_anchor_clicked)
        content_layout.addWidget(self.article_browser, 1)

        splitter.addWidget(sidebar)
        splitter.addWidget(content_pane)
        splitter.setSizes([scale(290), scale(690)])
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)

        root_layout.addWidget(splitter, 1)

        # --- Footer ---
        footer_frame = QFrame()
        footer_frame.setObjectName("HelpFooter")
        footer = QHBoxLayout(footer_frame)
        footer.setContentsMargins(scale(18), scale(12), scale(18), scale(12))
        footer.setSpacing(scale(8))

        lbl_hint = QLabel(
            tr_ui("help.f1_hint", "Tipp: Drücke jederzeit F1, um dieses Nachschlagewerk zu öffnen.")
        )
        lbl_hint.setStyleSheet(
            f"color: {pal['muted']}; font-size: {scale(11)}px; border: none;"
        )
        footer.addWidget(lbl_hint)
        footer.addStretch()

        self.btn_ask_question = QPushButton(tr_ui("help.btn_ask_question", "Frage stellen"))
        self.btn_ask_question.setObjectName("HelpAskButton")
        self.btn_ask_question.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ask_question.clicked.connect(self._open_ask_question)
        footer.addWidget(self.btn_ask_question)

        btn_close = QPushButton(tr_ui("common.close", "Schließen"))
        btn_close.setObjectName("HelpCloseButton")
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.clicked.connect(self.accept)
        footer.addWidget(btn_close)

        root_layout.addWidget(footer_frame)

    def _open_ask_question(self) -> None:
        dlg = AskQuestionDialog(parent=self, topic_id=self._current_article_id)
        dlg.exec()

    def _populate_tree(self, visible_articles: list[HelpArticle], expand_all: bool = True) -> None:
        self._suppress_tree_signal = True
        try:
            self.topic_tree.clear()
            self._ordered_article_ids = []
            grouped: dict[str, list[HelpArticle]] = {}
            for art in visible_articles:
                grouped.setdefault(art.category, []).append(art)

            pal = _palette()
            cat_font = QFont(self.topic_tree.font())
            cat_font.setBold(True)
            cat_font.setPixelSize(scale(11))
            cat_brush = QBrush(QColor(pal["muted"]))

            selected_item: Optional[QTreeWidgetItem] = None

            for cat in self.categories:
                cat_articles = grouped.get(cat.id)
                if not cat_articles:
                    continue
                cat_item = QTreeWidgetItem([cat.title.upper()])
                cat_item.setData(0, Qt.ItemDataRole.UserRole, None)
                cat_item.setFont(0, cat_font)
                cat_item.setForeground(0, cat_brush)
                cat_item.setFlags(cat_item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
                self.topic_tree.addTopLevelItem(cat_item)

                for art in cat_articles:
                    art_item = QTreeWidgetItem([art.sidebar_title or art.title])
                    art_item.setToolTip(0, art.title)
                    art_item.setData(0, Qt.ItemDataRole.UserRole, art.id)
                    cat_item.addChild(art_item)
                    self._ordered_article_ids.append(art.id)
                    if art.id == self._current_article_id:
                        selected_item = art_item

                cat_item.setExpanded(expand_all)

            if selected_item is not None:
                self.topic_tree.setCurrentItem(selected_item)
        finally:
            self._suppress_tree_signal = False

    def _find_tree_item(self, article_id: str) -> Optional[QTreeWidgetItem]:
        for i in range(self.topic_tree.topLevelItemCount()):
            cat_item = self.topic_tree.topLevelItem(i)
            for j in range(cat_item.childCount()):
                child = cat_item.child(j)
                if child.data(0, Qt.ItemDataRole.UserRole) == article_id:
                    return child
        return None

    def _render_article(self, article: HelpArticle) -> None:
        category = self._categories_by_id.get(article.category)
        if category is not None:
            self.lbl_category_badge.setText(category.title)
            self.lbl_category_badge.setVisible(True)
        else:
            self.lbl_category_badge.setVisible(False)
        self.article_browser.setHtml(
            _build_article_html(
                article,
                category,
                self.articles,
                highlight_terms=self._active_search_terms,
            )
        )

    def _current_page_index(self) -> int:
        if not self._current_article_id:
            return -1
        try:
            return self._ordered_article_ids.index(self._current_article_id)
        except ValueError:
            return -1

    def _update_nav_buttons(self) -> None:
        idx = self._current_page_index()
        self.btn_back.setEnabled(idx > 0)
        self.btn_forward.setEnabled(0 <= idx < len(self._ordered_article_ids) - 1)

    def select_article(self, article_id: str, record_history: bool = True) -> bool:
        """Selects and renders an article by ID, updating tree selection and page buttons."""
        _ = record_history
        article = get_article_by_id(self.articles, article_id)
        if article is None:
            return False

        # If a search filter hides the target article, clear the filter first.
        tree_item = self._find_tree_item(article_id)
        if tree_item is None and self.search_input.text().strip():
            self.search_input.blockSignals(True)
            self.search_input.clear()
            self.search_input.blockSignals(False)
            self._active_search_terms = []
            self.lbl_search_status.setVisible(False)
            self._populate_tree(self.articles, expand_all=True)
            tree_item = self._find_tree_item(article_id)

        self._current_article_id = article_id
        self._render_article(article)

        if tree_item is not None:
            self._suppress_tree_signal = True
            try:
                parent = tree_item.parent()
                if parent is not None:
                    parent.setExpanded(True)
                self.topic_tree.setCurrentItem(tree_item)
                self.topic_tree.scrollToItem(tree_item)
            finally:
                self._suppress_tree_signal = False

        self._update_nav_buttons()
        return True

    def go_back(self) -> None:
        """Navigates to the previous article in sidebar order."""
        idx = self._current_page_index()
        if idx > 0:
            self.select_article(self._ordered_article_ids[idx - 1])

    def go_forward(self) -> None:
        """Navigates to the next article in sidebar order."""
        idx = self._current_page_index()
        if 0 <= idx < len(self._ordered_article_ids) - 1:
            self.select_article(self._ordered_article_ids[idx + 1])

    def set_search_query(self, query: str) -> None:
        """Sets the search bar query and filters the topic tree."""
        self.search_input.setText(query)

    def _on_search_changed(self, query: str) -> None:
        stripped = query.strip()
        if not stripped:
            self._active_search_terms = []
            self.lbl_search_status.setVisible(False)
            self._populate_tree(self.articles, expand_all=True)
            if self._current_article_id:
                article = get_article_by_id(self.articles, self._current_article_id)
                if article is not None:
                    self._render_article(article)
            self._update_nav_buttons()
            return

        self._active_search_terms = [tok for tok in stripped.split() if tok.strip()]
        matches = search_articles(self.articles, stripped)
        self._populate_tree(matches, expand_all=True)

        if not matches:
            self.lbl_search_status.setText(tr_ui("help.no_results", "Keine passenden Einträge gefunden"))
            self.lbl_search_status.setVisible(True)
            self.lbl_category_badge.setVisible(False)
            self.article_browser.setHtml(_build_empty_search_html(stripped))
            self.btn_back.setEnabled(False)
            self.btn_forward.setEnabled(False)
            return

        self.lbl_search_status.setText(
            tr_ui("help.results_count", "{count} Treffer", count=len(matches))
        )
        self.lbl_search_status.setVisible(True)

        match_ids = {m.id for m in matches}
        if self._current_article_id not in match_ids:
            self.select_article(matches[0].id, record_history=True)
        else:
            current_article = get_article_by_id(self.articles, self._current_article_id)
            if current_article is not None:
                self._render_article(current_article)
            self._update_nav_buttons()

    def _on_tree_current_changed(
        self,
        current: Optional[QTreeWidgetItem],
        _previous: Optional[QTreeWidgetItem],
    ) -> None:
        if self._suppress_tree_signal or current is None:
            return
        article_id = current.data(0, Qt.ItemDataRole.UserRole)
        if article_id and article_id != self._current_article_id:
            self.select_article(str(article_id), record_history=True)

    def _on_tree_item_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        article_id = item.data(0, Qt.ItemDataRole.UserRole)
        if article_id is None:
            item.setExpanded(not item.isExpanded())

    def _on_anchor_clicked(self, url: QUrl) -> None:
        scheme = url.scheme().lower()
        if scheme == "help":
            target_id = (url.host() or url.path().lstrip("/")).strip()
            if target_id:
                self.select_article(target_id, record_history=True)
        elif scheme in ("http", "https"):
            QDesktopServices.openUrl(url)


_active_handbook_dialog: Optional[HelpHandbookDialog] = None


def open_help_handbook(
    parent: Optional[QWidget] = None,
    topic_id: Optional[str] = None,
) -> HelpHandbookDialog:
    """Opens the HelpHandbookDialog non-modally, reusing an existing open window."""
    global _active_handbook_dialog
    from PyQt6 import sip

    if _active_handbook_dialog is not None and not sip.isdeleted(_active_handbook_dialog):
        dlg = _active_handbook_dialog
        if topic_id:
            dlg.select_article(topic_id)
        if dlg.isMinimized():
            dlg.showNormal()
        else:
            dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        return dlg

    dlg = HelpHandbookDialog(parent=parent, initial_topic_id=topic_id)
    _active_handbook_dialog = dlg

    def _clear_ref(_obj=None) -> None:
        global _active_handbook_dialog
        if _active_handbook_dialog is dlg:
            _active_handbook_dialog = None

    dlg.destroyed.connect(_clear_ref)
    dlg.show()
    dlg.raise_()
    dlg.activateWindow()
    return dlg


def create_help_topic_button(
    topic_id: str,
    parent: Optional[QWidget] = None,
    tooltip: Optional[str] = None,
    size: int = 28,
) -> QPushButton:
    """Creates a crisp HiDPI '?' button that opens the Handbook at `topic_id`."""
    from opening_fenix.gui.widgets.title_bar import _create_subtle_help_icon

    btn = QPushButton(parent)
    btn.setObjectName("HelpTopicShortcutButton")
    btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setFixedSize(scale(size), scale(size))
    icon_px = max(14, min(18, size - 10))
    btn.setIcon(_create_subtle_help_icon(COLORS["brown_text"], icon_px))
    btn.setIconSize(QSize(scale(icon_px), scale(icon_px)))
    btn.setToolTip(
        tooltip if tooltip is not None else tr_ui("help.topic_btn_tooltip", "Im Nachschlagewerk nachlesen")
    )
    hover_bg = "rgba(255, 255, 255, 0.12)" if is_dark_mode() else "rgba(62, 39, 35, 0.09)"
    btn.setStyleSheet(
        f"QPushButton#HelpTopicShortcutButton {{ "
        f"border: none; background: transparent; border-radius: {scale(size // 2)}px; padding: 0px; }}"
        f"QPushButton#HelpTopicShortcutButton:hover {{ background-color: {hover_bg}; }}"
    )
    btn.clicked.connect(lambda: open_help_handbook(parent, topic_id=topic_id))
    return btn
