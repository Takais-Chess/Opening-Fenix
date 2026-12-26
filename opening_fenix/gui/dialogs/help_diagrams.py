from __future__ import annotations

import base64
import html

from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PyQt6.QtGui import QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer

AVAILABLE_DIAGRAMS = frozenset({
    "training_loop",
    "levels_cumulative",
    "priority_propagation",
    "leitner_boxes",
    "transposition_paths",
    "cloud_sync_workspace",
    "profiles_isolation",
    "skip_intro_flow",
    "game_review_flow",
    "search_modes_map",
    "rep_control_flow",
    "course_import_pipeline",
})


def _svg_to_html(svg: str, display_w: int, display_h: int) -> str:
    """Rasterizes an SVG into a crisp 2x HiDPI PNG data-URI <img> tag for QTextBrowser."""
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    dpr = 2.0
    pm = QPixmap(int(display_w * dpr), int(display_h * dpr))
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(painter)
    painter.end()

    qbuf = QBuffer()
    qbuf.open(QIODevice.OpenModeFlag.WriteOnly)
    pm.save(qbuf, "PNG")
    b64 = base64.b64encode(bytes(qbuf.data())).decode("ascii")
    return (
        f'<div style="margin: 10px 0 14px 0; text-align: center;">'
        f'<img src="data:image/png;base64,{b64}" width="{display_w}" height="{display_h}" />'
        f"</div>"
    )


def _esc(text: str) -> str:
    return html.escape(text, quote=True)


def _build_training_loop_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 560, 148
    t1 = "1. Fällige Züge" if de else "1. Due Moves"
    s1 = "Zuerst sichern" if de else "Lock in first"
    t2 = "2. 20–50 neue Züge" if de else "2. Learn 20–50 New"
    s2 = "Optional mit Filter" if de else "Optional filter"
    t3 = "3. Direkt üben" if de else "3. Practice Now"
    s3 = "Sofort festigen" if de else "Reinforce right away"
    loop_lbl = "Alle paar Tage / Wochen wiederholen" if de else "Repeat every few days or weeks"

    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
      <rect x="1" y="1" width="{w-2}" height="{h-2}" rx="10" fill="{pal['subtle']}" stroke="{pal['border']}" stroke-width="1"/>
      <defs>
        <marker id="arr" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['accent']}"/>
        </marker>
        <marker id="arrMuted" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['muted']}"/>
        </marker>
      </defs>

      <rect x="24" y="28" width="150" height="62" rx="8" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.5"/>
      <text x="99" y="54" text-anchor="middle" font-family="Segoe UI, Arial" font-size="13" font-weight="700" fill="{pal['accent_text']}">{_esc(t1)}</text>
      <text x="99" y="74" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" fill="{pal['muted']}">{_esc(s1)}</text>

      <line x1="178" y1="59" x2="201" y2="59" stroke="{pal['accent']}" stroke-width="2" marker-end="url(#arr)"/>

      <rect x="205" y="28" width="150" height="62" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.5"/>
      <text x="280" y="54" text-anchor="middle" font-family="Segoe UI, Arial" font-size="13" font-weight="700" fill="{pal['text']}">{_esc(t2)}</text>
      <text x="280" y="74" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" fill="{pal['muted']}">{_esc(s2)}</text>

      <line x1="359" y1="59" x2="382" y2="59" stroke="{pal['accent']}" stroke-width="2" marker-end="url(#arr)"/>

      <rect x="386" y="28" width="150" height="62" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.5"/>
      <text x="461" y="54" text-anchor="middle" font-family="Segoe UI, Arial" font-size="13" font-weight="700" fill="{pal['text']}">{_esc(t3)}</text>
      <text x="461" y="74" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" fill="{pal['muted']}">{_esc(s3)}</text>

      <path d="M 461 94 L 461 116 L 99 116 L 99 95" fill="none" stroke="{pal['muted']}" stroke-width="1.5" stroke-dasharray="4 3" marker-end="url(#arrMuted)"/>
      <text x="280" y="135" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" fill="{pal['muted']}">{_esc(loop_lbl)}</text>
    </svg>
    """
    return svg, w, h


def _build_levels_cumulative_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 560, 186
    l3 = "Level 3: Referenz & Erklärungen (alles + Randvarianten)" if de else "Level 3: Reference & Explanations (all + rare sidelines)"
    l2 = "Level 2: Tiefe Theorie (Level 1 + tiefere Linien)" if de else "Level 2: Deep Theory (Level 1 + deeper lines)"
    l1 = "Level 1: Grundlagen (wichtigste Hauptvarianten)" if de else "Level 1: Basics (core main lines)"
    rule_t = "Neuer Zug ohne manuelles Level:" if de else "New move (no manual level):"
    r1 = "Geschwister vorhanden → Höchstes Level" if de else "Has siblings → Highest level"
    r2 = "Noch keine → Eltern-Level" if de else "No siblings → Parent's level"

    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
      <rect x="1" y="1" width="{w-2}" height="{h-2}" rx="10" fill="{pal['subtle']}" stroke="{pal['border']}" stroke-width="1"/>

      <rect x="20" y="16" width="520" height="114" rx="10" fill="{pal['pill']}" stroke="{pal['border']}" stroke-width="1.2"/>
      <text x="34" y="34" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['muted']}">{_esc(l3)}</text>

      <rect x="34" y="44" width="492" height="76" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.2"/>
      <text x="48" y="62" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['text']}">{_esc(l2)}</text>

      <rect x="48" y="72" width="464" height="38" rx="6" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.5"/>
      <text x="280" y="96" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12.5" font-weight="700" fill="{pal['accent_text']}">{_esc(l1)}</text>

      <text x="24" y="158" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="{pal['text']}">{_esc(rule_t)}</text>
      <rect x="205" y="142" width="190" height="26" rx="6" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1"/>
      <text x="300" y="159" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" fill="{pal['muted']}">{_esc(r1)}</text>
      <rect x="403" y="142" width="137" height="26" rx="6" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1"/>
      <text x="471" y="159" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" font-weight="600" fill="{pal['accent_text']}">{_esc(r2)}</text>
    </svg>
    """
    return svg, w, h


def _build_priority_propagation_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 560, 196
    root = "Start" if de else "Start"
    you = "Du" if de else "You"
    opp = "Gegner" if de else "Opponent"
    note_d6 = "45% × 50% = 22,5%" if de else "45% × 50% = 22.5%"
    note_e5 = "30% Lichess"
    note_c5 = "45% Lichess"
    legend = "Du: 100% vererbt  ·  Gegner: aufgeteilt nach Lichess-Häufigkeit" if de else "You: inherits 100%  ·  Opponent: split by Lichess frequency"

    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
      <rect x="1" y="1" width="{w-2}" height="{h-2}" rx="10" fill="{pal['subtle']}" stroke="{pal['border']}" stroke-width="1"/>
      <defs>
        <marker id="pa" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['muted']}"/>
        </marker>
      </defs>

      <!-- Start -->
      <rect x="18" y="64" width="76" height="46" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.3"/>
      <text x="56" y="84" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['text']}">{_esc(root)}</text>
      <text x="56" y="100" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="{pal['accent_text']}">100%</text>

      <line x1="96" y1="87" x2="122" y2="87" stroke="{pal['muted']}" stroke-width="1.6" marker-end="url(#pa)"/>
      <text x="109" y="79" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(you)}</text>

      <!-- 1. e4 -->
      <rect x="126" y="64" width="78" height="46" rx="8" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.5"/>
      <text x="165" y="84" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12" font-weight="700" fill="{pal['accent_text']}">1. e4</text>
      <text x="165" y="100" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="{pal['accent_text']}">100%</text>

      <!-- Split to 1... c5 and 1... e5 -->
      <path d="M 206 78 L 242 52" fill="none" stroke="{pal['muted']}" stroke-width="1.6" marker-end="url(#pa)"/>
      <path d="M 206 96 L 242 122" fill="none" stroke="{pal['muted']}" stroke-width="1.6" marker-end="url(#pa)"/>
      <text x="216" y="45" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(opp)}</text>

      <rect x="246" y="28" width="90" height="46" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.3"/>
      <text x="291" y="47" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['text']}">1... c5</text>
      <text x="291" y="63" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" fill="{pal['muted']}">{_esc(note_c5)}</text>

      <rect x="246" y="102" width="90" height="46" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.3"/>
      <text x="291" y="121" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['text']}">1... e5</text>
      <text x="291" y="137" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" fill="{pal['muted']}">{_esc(note_e5)}</text>

      <!-- 2. Nf3 -->
      <line x1="338" y1="51" x2="362" y2="51" stroke="{pal['muted']}" stroke-width="1.6" marker-end="url(#pa)"/>
      <text x="350" y="43" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(you)}</text>
      <rect x="366" y="28" width="76" height="46" rx="8" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.5"/>
      <text x="404" y="48" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['accent_text']}">2. {'Sf3' if de else 'Nf3'}</text>
      <text x="404" y="64" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="{pal['accent_text']}">45%</text>

      <!-- 2... d6 -->
      <line x1="444" y1="51" x2="466" y2="51" stroke="{pal['muted']}" stroke-width="1.6" marker-end="url(#pa)"/>
      <rect x="470" y="28" width="74" height="46" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.3"/>
      <text x="507" y="47" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['text']}">2... d6</text>
      <text x="507" y="63" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" font-weight="700" fill="{pal['accent_text']}">{'22,5%' if de else '22.5%'}</text>

      <text x="507" y="90" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(note_d6)}</text>
      <text x="280" y="178" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" fill="{pal['muted']}">{_esc(legend)}</text>
    </svg>
    """
    return svg, w, h


def _build_leitner_boxes_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 560, 158
    correct_lbl = "Richtig → eine Box höher (längeres Intervall)" if de else "Correct → move up one box (longer interval)"
    wrong_lbl = "Fehler → zurück in Box 1 (bald erneut üben)" if de else "Mistake → back to Box 1 (review sooner)"
    boxes = [
        ("Box 1", "1d" if not de else "1 T"),
        ("Box 2", "3d" if not de else "3 T"),
        ("Box 3", "7d" if not de else "7 T"),
        ("Box 4", "14d" if not de else "14 T"),
        ("Box 5+", "30d+" if not de else "30 T+"),
    ]

    rects = []
    start_x = 28
    bw = 86
    gap = 18
    for i, (bname, bint) in enumerate(boxes):
        x = start_x + i * (bw + gap)
        is_first = i == 0
        is_last = i == len(boxes) - 1
        fill = pal["accent_soft_bg"] if is_last else pal["surface"]
        stroke = pal["accent"] if (is_first or is_last) else pal["border"]
        tfill = pal["accent_text"] if is_last else pal["text"]
        rects.append(
            f'<rect x="{x}" y="48" width="{bw}" height="52" rx="8" fill="{fill}" stroke="{stroke}" stroke-width="1.4"/>'
            f'<text x="{x + bw/2}" y="70" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12" font-weight="700" fill="{tfill}">{_esc(bname)}</text>'
            f'<text x="{x + bw/2}" y="88" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" fill="{pal["muted"]}">{_esc(bint)}</text>'
        )
        if i < len(boxes) - 1:
            ax1 = x + bw + 2
            ax2 = x + bw + gap - 3
            rects.append(
                f'<line x1="{ax1}" y1="74" x2="{ax2}" y2="74" stroke="{pal["accent"]}" stroke-width="1.8" marker-end="url(#la)"/>'
            )

    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
      <rect x="1" y="1" width="{w-2}" height="{h-2}" rx="10" fill="{pal['subtle']}" stroke="{pal['border']}" stroke-width="1"/>
      <defs>
        <marker id="la" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['accent']}"/>
        </marker>
        <marker id="lm" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['muted']}"/>
        </marker>
      </defs>

      <text x="280" y="30" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['accent_text']}">{_esc(correct_lbl)}</text>
      {''.join(rects)}
      <path d="M 380 104 L 380 124 L 71 124 L 71 105" fill="none" stroke="{pal['muted']}" stroke-width="1.5" stroke-dasharray="4 3" marker-end="url(#lm)"/>
      <text x="280" y="144" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" fill="{pal['muted']}">{_esc(wrong_lbl)}</text>
    </svg>
    """
    return svg, w, h


def _build_transposition_paths_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 560, 152
    start_t = "Startstellung" if de else "Start Position"
    main_t = "Haupt-Zugfolge" if de else "Main Move Order"
    dev_t = "Gegner weicht ab" if de else "Opponent Deviates"
    rep_t = "Deine Antwort" if de else "Your Reply"
    tgt_t = "Vorbereitete" if de else "Prepared Repertoire"
    tgt_s = "Repertoire-Stellung" if de else "Position"

    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
      <rect x="1" y="1" width="{w-2}" height="{h-2}" rx="10" fill="{pal['subtle']}" stroke="{pal['border']}" stroke-width="1"/>
      <defs>
        <marker id="ta" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['accent']}"/>
        </marker>
        <marker id="tm" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['muted']}"/>
        </marker>
      </defs>

      <rect x="20" y="54" width="104" height="44" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.4"/>
      <text x="72" y="80" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['text']}">{_esc(start_t)}</text>

      <!-- Top path: main order -->
      <path d="M 126 64 L 180 39 L 386 39 L 406 58" fill="none" stroke="{pal['muted']}" stroke-width="1.6" marker-end="url(#tm)"/>
      <rect x="214" y="24" width="136" height="28" rx="6" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.2"/>
      <text x="282" y="42" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" fill="{pal['muted']}">{_esc(main_t)}</text>

      <!-- Bottom path: transposition -->
      <path d="M 126 88 L 160 112" fill="none" stroke="{pal['accent']}" stroke-width="1.8" marker-end="url(#ta)"/>
      <rect x="164" y="94" width="112" height="36" rx="7" fill="{pal['surface']}" stroke="{pal['accent']}" stroke-width="1.3"/>
      <text x="220" y="116" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" font-weight="600" fill="{pal['text']}">{_esc(dev_t)}</text>

      <line x1="278" y1="112" x2="296" y2="112" stroke="{pal['accent']}" stroke-width="1.8" marker-end="url(#ta)"/>
      <rect x="300" y="94" width="92" height="36" rx="7" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.3"/>
      <text x="346" y="116" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" font-weight="700" fill="{pal['accent_text']}">{_esc(rep_t)}</text>

      <path d="M 394 102 L 410 88" fill="none" stroke="{pal['accent']}" stroke-width="1.8" marker-end="url(#ta)"/>

      <!-- Merged target -->
      <rect x="412" y="48" width="128" height="56" rx="9" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.8"/>
      <text x="476" y="72" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['accent_text']}">{_esc(tgt_t)}</text>
      <text x="476" y="88" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="{pal['accent_text']}">{_esc(tgt_s)}</text>
    </svg>
    """
    return svg, w, h


def _build_cloud_sync_workspace_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 560, 140
    app_t = "Opening Fenix"
    app_s = "Trainer & Creator"
    ws_t = "local_workspace"
    ws_s = "Sichere Live-SQLite" if de else "Safe live SQLite"
    cl_t = "Cloud-Ordner" if de else "Cloud Folder"
    cl_s = "OneDrive / Dropbox / Drive"
    arr1 = "liest & schreibt" if de else "reads & writes"
    arr2 = "sicherer Sync" if de else "safe sync"

    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
      <rect x="1" y="1" width="{w-2}" height="{h-2}" rx="10" fill="{pal['subtle']}" stroke="{pal['border']}" stroke-width="1"/>
      <defs>
        <marker id="ca" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['accent']}"/>
        </marker>
      </defs>

      <rect x="22" y="38" width="136" height="60" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.4"/>
      <text x="90" y="64" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12.5" font-weight="700" fill="{pal['text']}">{_esc(app_t)}</text>
      <text x="90" y="82" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" fill="{pal['muted']}">{_esc(app_s)}</text>

      <line x1="163" y1="68" x2="206" y2="68" stroke="{pal['accent']}" stroke-width="1.8" marker-start="url(#ca)" marker-end="url(#ca)"/>
      <text x="184" y="57" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(arr1)}</text>

      <rect x="211" y="38" width="142" height="60" rx="8" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.6"/>
      <text x="282" y="64" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12" font-weight="700" fill="{pal['accent_text']}">{_esc(ws_t)}</text>
      <text x="282" y="82" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" fill="{pal['muted']}">{_esc(ws_s)}</text>

      <line x1="358" y1="68" x2="401" y2="68" stroke="{pal['accent']}" stroke-width="1.8" marker-start="url(#ca)" marker-end="url(#ca)"/>
      <text x="379" y="57" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(arr2)}</text>

      <rect x="406" y="38" width="132" height="60" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.4"/>
      <text x="472" y="64" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12" font-weight="700" fill="{pal['text']}">{_esc(cl_t)}</text>
      <text x="472" y="82" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(cl_s)}</text>
    </svg>
    """
    return svg, w, h


def _build_profiles_isolation_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 560, 152
    top_t = "Gemeinsames Repertoire" if de else "Shared Repertoire"
    p1_t = "Profil A" if de else "Profile A"
    p1_s = "Eigener SRS-Stand" if de else "Own SRS progress"
    p2_t = "Profil B" if de else "Profile B"
    p2_s = "Eigener SRS-Stand" if de else "Own SRS progress"
    ft_t = "Freies Training" if de else "Free Training"
    ft_s = "Keine SRS-Änderung" if de else "No SRS changes"

    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
      <rect x="1" y="1" width="{w-2}" height="{h-2}" rx="10" fill="{pal['subtle']}" stroke="{pal['border']}" stroke-width="1"/>
      <defs>
        <marker id="pra" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['muted']}"/>
        </marker>
      </defs>

      <rect x="190" y="18" width="180" height="36" rx="8" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.5"/>
      <text x="280" y="40" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12" font-weight="700" fill="{pal['accent_text']}">{_esc(top_t)}</text>

      <path d="M 280 54 L 280 68 L 100 68 L 100 80" fill="none" stroke="{pal['muted']}" stroke-width="1.4" marker-end="url(#pra)"/>
      <path d="M 280 54 L 280 80" fill="none" stroke="{pal['muted']}" stroke-width="1.4" marker-end="url(#pra)"/>
      <path d="M 280 54 L 280 68 L 460 68 L 460 80" fill="none" stroke="{pal['muted']}" stroke-width="1.4" marker-end="url(#pra)"/>

      <rect x="24" y="84" width="152" height="50" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.3"/>
      <text x="100" y="106" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12" font-weight="700" fill="{pal['text']}">{_esc(p1_t)}</text>
      <text x="100" y="123" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" fill="{pal['muted']}">{_esc(p1_s)}</text>

      <rect x="204" y="84" width="152" height="50" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.3"/>
      <text x="280" y="106" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12" font-weight="700" fill="{pal['text']}">{_esc(p2_t)}</text>
      <text x="280" y="123" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" fill="{pal['muted']}">{_esc(p2_s)}</text>

      <rect x="384" y="84" width="152" height="50" rx="8" fill="{pal['pill']}" stroke="{pal['border']}" stroke-width="1.3" stroke-dasharray="4 3"/>
      <text x="460" y="106" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12" font-weight="700" fill="{pal['text']}">{_esc(ft_t)}</text>
      <text x="460" y="123" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" fill="{pal['muted']}">{_esc(ft_s)}</text>
    </svg>
    """
    return svg, w, h


def _build_skip_intro_flow_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 560, 138
    skip_lbl = "Intro übersprungen (Sofort / Turbo)" if de else "Intro skipped (Instant / Turbo)"
    target_lbl = "Varianten-Start" if de else "Variation Start"
    moves = ["1. e4", "1... c5", "2. Sf3" if de else "2. Nf3", "2... d6"]
    boxes = []
    x = 24
    mw = 76
    gap = 14
    for i, mv in enumerate(moves):
        boxes.append(
            f'<rect x="{x}" y="60" width="{mw}" height="40" rx="7" fill="{pal["pill"]}" stroke="{pal["border"]}" stroke-width="1.1" stroke-dasharray="3 2"/>'
            f'<text x="{x + mw/2}" y="84" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" fill="{pal["muted"]}">{_esc(mv)}</text>'
        )
        if i < len(moves) - 1:
            boxes.append(
                f'<line x1="{x + mw + 2}" y1="80" x2="{x + mw + gap - 2}" y2="80" stroke="{pal["border"]}" stroke-width="1.4"/>'
            )
        x += mw + gap

    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
      <rect x="1" y="1" width="{w-2}" height="{h-2}" rx="10" fill="{pal['subtle']}" stroke="{pal['border']}" stroke-width="1"/>
      <defs>
        <marker id="sia" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['accent']}"/>
        </marker>
      </defs>

      <path d="M 62 56 Q 260 12 462 54" fill="none" stroke="{pal['accent']}" stroke-width="2" marker-end="url(#sia)"/>
      <text x="262" y="25" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="{pal['accent_text']}">{_esc(skip_lbl)}</text>

      {''.join(boxes)}

      <rect x="394" y="54" width="140" height="52" rx="8" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.6"/>
      <text x="464" y="76" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12.5" font-weight="700" fill="{pal['accent_text']}">3. d4 ?</text>
      <text x="464" y="94" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" fill="{pal['muted']}">{_esc(target_lbl)}</text>
    </svg>
    """
    return svg, w, h


def _build_game_review_flow_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 560, 148
    src_t = "Online-Partien" if de else "Online Games"
    src_s = "Lichess / Chess.com"
    cmp_t = "Repertoire-Abgleich" if de else "Repertoire Match"
    cmp_s = "Erste Abweichung" if de else "First deviation"
    b1_t = "Eigene Abweichung" if de else "My Deviation"
    b1_s = "Direkt im Trainer üben" if de else "Drill in Trainer quiz"
    b2_t = "Neuer Gegnerzug" if de else "Opponent Sideline"
    b2_s = "Im Creator ergänzen" if de else "Add in Creator"

    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
      <rect x="1" y="1" width="{w-2}" height="{h-2}" rx="10" fill="{pal['subtle']}" stroke="{pal['border']}" stroke-width="1"/>
      <defs>
        <marker id="gra" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['accent']}"/>
        </marker>
        <marker id="grm" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['muted']}"/>
        </marker>
      </defs>

      <rect x="20" y="47" width="132" height="54" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.3"/>
      <text x="86" y="70" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12" font-weight="700" fill="{pal['text']}">{_esc(src_t)}</text>
      <text x="86" y="88" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" fill="{pal['muted']}">{_esc(src_s)}</text>

      <line x1="154" y1="74" x2="180" y2="74" stroke="{pal['muted']}" stroke-width="1.7" marker-end="url(#grm)"/>

      <rect x="184" y="47" width="144" height="54" rx="8" fill="{pal['pill']}" stroke="{pal['border']}" stroke-width="1.3"/>
      <text x="256" y="70" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['text']}">{_esc(cmp_t)}</text>
      <text x="256" y="88" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" fill="{pal['muted']}">{_esc(cmp_s)}</text>

      <path d="M 330 63 L 366 44" fill="none" stroke="{pal['accent']}" stroke-width="1.8" marker-end="url(#gra)"/>
      <path d="M 330 85 L 366 104" fill="none" stroke="{pal['muted']}" stroke-width="1.6" marker-end="url(#grm)"/>

      <rect x="370" y="18" width="168" height="48" rx="8" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.5"/>
      <text x="454" y="39" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['accent_text']}">{_esc(b1_t)}</text>
      <text x="454" y="55" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10" fill="{pal['muted']}">{_esc(b1_s)}</text>

      <rect x="370" y="82" width="168" height="48" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.3"/>
      <text x="454" y="103" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['text']}">{_esc(b2_t)}</text>
      <text x="454" y="119" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10" fill="{pal['muted']}">{_esc(b2_s)}</text>
    </svg>
    """
    return svg, w, h


def _build_search_modes_map_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 560, 162
    g1 = "REPERTOIRE-LÜCKEN" if de else "REPERTOIRE GAPS"
    m1 = "Fehlende Gegnerzüge" if de else "Missing Opponent Moves"
    m1s = "Häufig auf Lichess, fehlt bei dir" if de else "Common on Lichess, missing here"
    m2 = "Unbeantwortete Züge" if de else "Unanswered Moves"
    m2s = "Endpunkt nach Gegnerzug" if de else "Dead end after opponent move"

    g2 = "LEVEL-PFLEGE" if de else "LEVEL MAINTENANCE"
    m3 = "Level-Aufstieg ↑" if de else "Level Promotion ↑"
    m4 = "Level-Abstieg ↓" if de else "Level Demotion ↓"
    m5 = "Level-Gesundheit ✓" if de else "Level Health ✓"

    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
      <rect x="1" y="1" width="{w-2}" height="{h-2}" rx="10" fill="{pal['subtle']}" stroke="{pal['border']}" stroke-width="1"/>

      <!-- Left Group: Gaps -->
      <rect x="20" y="18" width="252" height="126" rx="9" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.2"/>
      <text x="34" y="38" font-family="Segoe UI, Arial" font-size="10.5" font-weight="700" fill="{pal['muted']}">{_esc(g1)}</text>

      <rect x="34" y="48" width="224" height="38" rx="6" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.3"/>
      <text x="46" y="65" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['accent_text']}">{_esc(m1)}</text>
      <text x="46" y="79" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(m1s)}</text>

      <rect x="34" y="94" width="224" height="38" rx="6" fill="{pal['pill']}" stroke="{pal['border']}" stroke-width="1"/>
      <text x="46" y="111" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['text']}">{_esc(m2)}</text>
      <text x="46" y="125" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(m2s)}</text>

      <!-- Right Group: Levels -->
      <rect x="288" y="18" width="252" height="126" rx="9" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.2"/>
      <text x="302" y="38" font-family="Segoe UI, Arial" font-size="10.5" font-weight="700" fill="{pal['muted']}">{_esc(g2)}</text>

      <rect x="302" y="48" width="224" height="24" rx="5" fill="{pal['pill']}" stroke="{pal['border']}" stroke-width="1"/>
      <text x="314" y="64" font-family="Segoe UI, Arial" font-size="11" font-weight="600" fill="{pal['text']}">{_esc(m3)}</text>

      <rect x="302" y="78" width="224" height="24" rx="5" fill="{pal['pill']}" stroke="{pal['border']}" stroke-width="1"/>
      <text x="314" y="94" font-family="Segoe UI, Arial" font-size="11" font-weight="600" fill="{pal['text']}">{_esc(m4)}</text>

      <rect x="302" y="108" width="224" height="24" rx="5" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.2"/>
      <text x="314" y="124" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="{pal['accent_text']}">{_esc(m5)}</text>
    </svg>
    """
    return svg, w, h


def _build_rep_control_flow_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 560, 120
    steps = [
        ("1. Umfang", "Level & Variante") if de else ("1. Scope", "Level & variation"),
        ("2. Prüfen", "Zug / Engine / Text") if de else ("2. Review", "Move / engine / text"),
        ("3. Abhaken ✓", "Als geprüft markiert") if de else ("3. Check Off ✓", "Marked reviewed"),
        ("4. Pause", "Später fortsetzen") if de else ("4. Pause", "Resume anytime"),
    ]
    nodes = []
    x = 20
    bw = 116
    gap = 18
    for i, (st, ss) in enumerate(steps):
        accented = i == 2
        fill = pal["accent_soft_bg"] if accented else pal["surface"]
        stroke = pal["accent"] if accented else pal["border"]
        tf = pal["accent_text"] if accented else pal["text"]
        nodes.append(
            f'<rect x="{x}" y="30" width="{bw}" height="60" rx="8" fill="{fill}" stroke="{stroke}" stroke-width="1.4"/>'
            f'<text x="{x + bw/2}" y="56" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{tf}">{_esc(st)}</text>'
            f'<text x="{x + bw/2}" y="74" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal["muted"]}">{_esc(ss)}</text>'
        )
        if i < len(steps) - 1:
            nodes.append(
                f'<line x1="{x + bw + 2}" y1="60" x2="{x + bw + gap - 2}" y2="60" stroke="{pal["accent"]}" stroke-width="1.7" marker-end="url(#rca)"/>'
            )
        x += bw + gap

    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
      <rect x="1" y="1" width="{w-2}" height="{h-2}" rx="10" fill="{pal['subtle']}" stroke="{pal['border']}" stroke-width="1"/>
      <defs>
        <marker id="rca" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['accent']}"/>
        </marker>
      </defs>
      {''.join(nodes)}
    </svg>
    """
    return svg, w, h


def _build_course_import_pipeline_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 560, 128
    s1, s1b = ("PGN / Kurs", "Dateien wählen") if de else ("PGN / Course", "Select files")
    s2, s2b = ("Auto-Sortierung", "Lvl 1 · Lvl 2 · Motive") if de else ("Auto-Classify", "Lvl 1 · Lvl 2 · Motives")
    s3, s3b = ("Lichess-Daten", "Läuft im Hintergrund") if de else ("Lichess Stats", "Runs in background")

    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
      <rect x="1" y="1" width="{w-2}" height="{h-2}" rx="10" fill="{pal['subtle']}" stroke="{pal['border']}" stroke-width="1"/>
      <defs>
        <marker id="cia" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['accent']}"/>
        </marker>
      </defs>

      <rect x="24" y="34" width="144" height="60" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.4"/>
      <text x="96" y="60" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12" font-weight="700" fill="{pal['text']}">{_esc(s1)}</text>
      <text x="96" y="78" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" fill="{pal['muted']}">{_esc(s1b)}</text>

      <line x1="172" y1="64" x2="202" y2="64" stroke="{pal['accent']}" stroke-width="1.8" marker-end="url(#cia)"/>

      <rect x="206" y="34" width="150" height="60" rx="8" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.5"/>
      <text x="281" y="60" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12" font-weight="700" fill="{pal['accent_text']}">{_esc(s2)}</text>
      <text x="281" y="78" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" fill="{pal['muted']}">{_esc(s2b)}</text>

      <line x1="360" y1="64" x2="390" y2="64" stroke="{pal['accent']}" stroke-width="1.8" marker-end="url(#cia)"/>

      <rect x="394" y="34" width="142" height="60" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.4"/>
      <text x="465" y="60" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12" font-weight="700" fill="{pal['text']}">{_esc(s3)}</text>
      <text x="465" y="78" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" fill="{pal['muted']}">{_esc(s3b)}</text>
    </svg>
    """
    return svg, w, h


def render_help_diagram_html(
    diagram_id: str,
    lang: str,
    pal: dict[str, str],
) -> str:
    """Renders a named bilingual, theme-aware diagram to an embedded HTML <img> block."""
    de = (lang or "de").lower().startswith("de")
    builders = {
        "training_loop": _build_training_loop_svg,
        "levels_cumulative": _build_levels_cumulative_svg,
        "priority_propagation": _build_priority_propagation_svg,
        "leitner_boxes": _build_leitner_boxes_svg,
        "transposition_paths": _build_transposition_paths_svg,
        "cloud_sync_workspace": _build_cloud_sync_workspace_svg,
        "profiles_isolation": _build_profiles_isolation_svg,
        "skip_intro_flow": _build_skip_intro_flow_svg,
        "game_review_flow": _build_game_review_flow_svg,
        "search_modes_map": _build_search_modes_map_svg,
        "rep_control_flow": _build_rep_control_flow_svg,
        "course_import_pipeline": _build_course_import_pipeline_svg,
    }
    builder = builders.get(diagram_id)
    if builder is None:
        return ""
    svg, w, h = builder(de, pal)
    return _svg_to_html(svg, w, h)
