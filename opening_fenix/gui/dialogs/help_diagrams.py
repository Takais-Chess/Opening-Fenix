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
    "mistakes_stockfish_flow",
    "creator_workspace_layout",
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
    w, h = 580, 158
    t1 = "1. Fällige Züge" if de else "1. Due Moves"
    s1 = "Zuerst abarbeiten" if de else "Clear first"
    t2 = "2. Neue Züge (optional)" if de else "2. Learn New (Optional)"
    s2 = "🧠 / L · Filter ▾ · ~20–50"
    t3 = "3. Bei Fälligkeit prüfen" if de else "3. Re-test When Due"
    s3 = "🧠 aus + Leertaste" if de else "Turn 🧠 off + Space"
    s3b = "sofort bei Standard" if de else "instant on Standard"
    loop_lbl = (
        "Pflege: Schritt 1 alle paar Tage oder Wochen wiederholen (Standard Box 5–7: 21–180 Tage)"
        if de
        else "Maintenance: repeat Step 1 every few days or weeks (Standard Boxes 5–7: 21–180 days)"
    )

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

      <rect x="20" y="26" width="160" height="68" rx="8" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.5"/>
      <text x="100" y="54" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12.5" font-weight="700" fill="{pal['accent_text']}">{_esc(t1)}</text>
      <text x="100" y="74" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" fill="{pal['muted']}">{_esc(s1)}</text>

      <line x1="184" y1="60" x2="206" y2="60" stroke="{pal['accent']}" stroke-width="2" marker-end="url(#arr)"/>

      <rect x="210" y="26" width="160" height="68" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.5"/>
      <text x="290" y="54" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12" font-weight="700" fill="{pal['text']}">{_esc(t2)}</text>
      <text x="290" y="74" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10" fill="{pal['muted']}">{_esc(s2)}</text>

      <line x1="374" y1="60" x2="396" y2="60" stroke="{pal['accent']}" stroke-width="2" marker-end="url(#arr)"/>

      <rect x="400" y="26" width="160" height="68" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.5"/>
      <text x="480" y="50" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12" font-weight="700" fill="{pal['text']}">{_esc(t3)}</text>
      <text x="480" y="68" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10" fill="{pal['muted']}">{_esc(s3)}</text>
      <text x="480" y="82" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(s3b)}</text>

      <path d="M 480 98 L 480 120 L 100 120 L 100 99" fill="none" stroke="{pal['muted']}" stroke-width="1.5" stroke-dasharray="4 3" marker-end="url(#arrMuted)"/>
      <text x="290" y="141" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.8" fill="{pal['muted']}">{_esc(loop_lbl)}</text>
    </svg>
    """
    return svg, w, h


def _build_levels_cumulative_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 580, 238
    pa_hdr = "A · Kumulative Level-Stufen (von unten nach oben)" if de else "A · Cumulative Level Stack (builds upward)"
    l3 = "Level 3: Referenz & Erklärungen (1 + 2 + Randvarianten)" if de else "Level 3: Reference & Explanations (1 + 2 + rare sidelines)"
    l2 = "Level 2: Tiefe Theorie (Level 1 + tiefere Linien)" if de else "Level 2: Deep Theory (Level 1 + deeper lines)"
    l1 = "Level 1: Grundlagen (Kern-Hauptvarianten — zuerst trainiert)" if de else "Level 1: Basics (core main lines — trained first)"
    pb_hdr = "B · Automatisches Level für neue Züge (ohne Auswahl)" if de else "B · Automatic Level for New Moves (no picker)"
    r1 = "Aktiver Geschwisterzug → Höchste Level-Nr. (z. B. Level 3)" if de else "Active sibling exists → Highest level # (e.g. Level 3)"
    r2 = "Keine Geschwister → Kleinstes erreichbares Level (Start = 1)" if de else "No active siblings → Lowest reachable level (start = 1)"
    foot = (
        "Gewähltes Level (Lücken, Überleitungen, PGN): mind. kleinstes erreichbares Eltern-Level · Lückenschutz: nur nächste eigene Antwort"
        if de
        else "Chosen level (Search, Transpositions, PGN): at least parent's lowest reachable level · Gap protection: next reply only, your turn"
    )

    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
      <rect x="1" y="1" width="{w-2}" height="{h-2}" rx="10" fill="{pal['subtle']}" stroke="{pal['border']}" stroke-width="1"/>
      <defs>
        <marker id="lva" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5.5" markerHeight="5.5" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['accent']}"/>
        </marker>
      </defs>

      <!-- Panel A -->
      <rect x="18" y="14" width="544" height="122" rx="9" fill="{pal['pill']}" stroke="{pal['border']}" stroke-width="1.2"/>
      <text x="32" y="32" font-family="Segoe UI, Arial" font-size="10.5" font-weight="700" fill="{pal['muted']}">{_esc(pa_hdr)}</text>

      <line x1="538" y1="116" x2="538" y2="48" stroke="{pal['accent']}" stroke-width="1.8" marker-end="url(#lva)"/>

      <rect x="32" y="40" width="490" height="84" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.1"/>
      <text x="46" y="56" font-family="Segoe UI, Arial" font-size="10.5" font-weight="700" fill="{pal['muted']}">{_esc(l3)}</text>

      <rect x="44" y="64" width="466" height="52" rx="7" fill="{pal['pill']}" stroke="{pal['border']}" stroke-width="1.1"/>
      <text x="58" y="79" font-family="Segoe UI, Arial" font-size="10.5" font-weight="700" fill="{pal['text']}">{_esc(l2)}</text>

      <rect x="56" y="86" width="442" height="24" rx="6" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.5"/>
      <text x="277" y="102" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.8" font-weight="700" fill="{pal['accent_text']}">{_esc(l1)}</text>

      <!-- Panel B -->
      <rect x="18" y="146" width="544" height="60" rx="9" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.2"/>
      <text x="32" y="164" font-family="Segoe UI, Arial" font-size="10.5" font-weight="700" fill="{pal['text']}">{_esc(pb_hdr)}</text>

      <rect x="30" y="172" width="256" height="26" rx="6" fill="{pal['pill']}" stroke="{pal['border']}" stroke-width="1"/>
      <text x="158" y="189" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['text']}">{_esc(r1)}</text>

      <rect x="294" y="172" width="256" height="26" rx="6" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1"/>
      <text x="422" y="189" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" font-weight="600" fill="{pal['accent_text']}">{_esc(r2)}</text>

      <text x="290" y="224" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.2" fill="{pal['muted']}">{_esc(foot)}</text>
    </svg>
    """
    return svg, w, h


def _build_priority_propagation_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 580, 206
    root = "Start"
    you = "Du" if de else "You"
    opp = "Gegner" if de else "Opponent"
    note_d6 = "45% × 50% = 22,5%" if de else "45% × 50% = 22.5%"
    note_e5 = "30% Lichess"
    note_c5 = "45% Lichess"
    other_lbl = "Andere Lichess-Züge ≈ 25%" if de else "Other Lichess moves ≈ 25%"
    legend = (
        "Du: jeder aktive Zug behält 100%  ·  Gegner: nach Lichess-Partien  ·  Überleitungen: höchster Wert"
        if de
        else "You: each active move keeps 100%  ·  Opponent: split by Lichess games  ·  Transpositions: keep highest score"
    )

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

      <line x1="96" y1="87" x2="124" y2="87" stroke="{pal['muted']}" stroke-width="1.6" marker-end="url(#pa)"/>
      <text x="110" y="79" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(you)}</text>

      <!-- 1. e4 -->
      <rect x="128" y="64" width="78" height="46" rx="8" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.5"/>
      <text x="167" y="84" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12" font-weight="700" fill="{pal['accent_text']}">1. e4</text>
      <text x="167" y="100" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="{pal['accent_text']}">100%</text>

      <!-- Parallel sibling branches -->
      <path d="M 208 76 L 248 48" fill="none" stroke="{pal['muted']}" stroke-width="1.6" marker-end="url(#pa)"/>
      <path d="M 208 98 L 248 122" fill="none" stroke="{pal['muted']}" stroke-width="1.6" marker-end="url(#pa)"/>
      <text x="220" y="42" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(opp)}</text>

      <rect x="252" y="24" width="96" height="46" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.3"/>
      <text x="300" y="43" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['text']}">1... c5</text>
      <text x="300" y="59" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.2" fill="{pal['muted']}">{_esc(note_c5)}</text>

      <rect x="252" y="98" width="96" height="46" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.3"/>
      <text x="300" y="117" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['text']}">1... e5</text>
      <text x="300" y="133" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.2" fill="{pal['muted']}">{_esc(note_e5)}</text>

      <text x="300" y="160" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(other_lbl)}</text>

      <!-- 2. Nf3 -->
      <line x1="350" y1="47" x2="376" y2="47" stroke="{pal['muted']}" stroke-width="1.6" marker-end="url(#pa)"/>
      <text x="363" y="39" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(you)}</text>
      <rect x="380" y="24" width="76" height="46" rx="8" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.5"/>
      <text x="418" y="44" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['accent_text']}">2. {'Sf3' if de else 'Nf3'}</text>
      <text x="418" y="60" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="{pal['accent_text']}">45%</text>

      <!-- 2... d6 -->
      <line x1="458" y1="47" x2="480" y2="47" stroke="{pal['muted']}" stroke-width="1.6" marker-end="url(#pa)"/>
      <rect x="484" y="24" width="78" height="46" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.3"/>
      <text x="523" y="43" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['text']}">2... d6</text>
      <text x="523" y="59" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.2" font-weight="700" fill="{pal['accent_text']}">{'22,5%' if de else '22.5%'}</text>
      <text x="523" y="86" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.2" fill="{pal['muted']}">{_esc(note_d6)}</text>

      <text x="290" y="188" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.8" fill="{pal['muted']}">{_esc(legend)}</text>
    </svg>
    """
    return svg, w, h


def _build_leitner_boxes_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 580, 178
    correct_lbl = (
        "Richtig → eine Box höher (bleibt ab Box 7 dort)"
        if de
        else "Correct → move up one box (stays in Box 7 at max)"
    )
    wrong_lbl = (
        "Fehler (jede Box) → zurück in Box 1"
        if de
        else "Mistake (any box) → reset to Box 1"
    )
    footnote = (
        "*Durch 5-Min.-Vorausblick ist Standard Box 1 sofort fällig. Entspannt: 10m / 2T / 7T / 20T / 60T / 180T / 365T."
        if de
        else "*With the 5-min due lookahead, Standard Box 1 is due right away. Relaxed: 10m / 2d / 7d / 20d / 60d / 180d / 365d."
    )
    boxes = [
        ("Box 1", "5 min*"),
        ("Box 2", "1 T" if de else "1d"),
        ("Box 3", "3 T" if de else "3d"),
        ("Box 4", "9 T" if de else "9d"),
        ("Box 5", "21 T" if de else "21d"),
        ("Box 6", "63 T" if de else "63d"),
        ("Box 7", "180 T" if de else "180d"),
    ]

    rects = []
    start_x = 18
    bw = 66
    gap = 13
    for i, (bname, bint) in enumerate(boxes):
        x = start_x + i * (bw + gap)
        is_first = i == 0
        is_last = i == len(boxes) - 1
        fill = pal["accent_soft_bg"] if is_last else pal["surface"]
        stroke = pal["accent"] if (is_first or is_last) else pal["border"]
        tfill = pal["accent_text"] if is_last else pal["text"]
        rects.append(
            f'<rect x="{x}" y="46" width="{bw}" height="54" rx="7" fill="{fill}" stroke="{stroke}" stroke-width="1.4"/>'
            f'<text x="{x + bw/2}" y="68" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="{tfill}">{_esc(bname)}</text>'
            f'<text x="{x + bw/2}" y="86" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10" fill="{pal["muted"]}">{_esc(bint)}</text>'
        )
        if i < len(boxes) - 1:
            ax1 = x + bw + 1
            ax2 = x + bw + gap - 2
            rects.append(
                f'<line x1="{ax1}" y1="73" x2="{ax2}" y2="73" stroke="{pal["accent"]}" stroke-width="1.6" marker-end="url(#la)"/>'
            )

    box7_cx = start_x + 6 * (bw + gap) + bw / 2
    box1_cx = start_x + bw / 2

    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
      <rect x="1" y="1" width="{w-2}" height="{h-2}" rx="10" fill="{pal['subtle']}" stroke="{pal['border']}" stroke-width="1"/>
      <defs>
        <marker id="la" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5.5" markerHeight="5.5" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['accent']}"/>
        </marker>
        <marker id="lm" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5.5" markerHeight="5.5" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['muted']}"/>
        </marker>
      </defs>

      <text x="290" y="28" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.2" font-weight="700" fill="{pal['accent_text']}">{_esc(correct_lbl)}</text>
      {''.join(rects)}
      <path d="M {box7_cx} 102 L {box7_cx} 122 L {box1_cx} 122 L {box1_cx} 104" fill="none" stroke="{pal['muted']}" stroke-width="1.5" stroke-dasharray="4 3" marker-end="url(#lm)"/>
      <text x="290" y="140" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.5" fill="{pal['muted']}">{_esc(wrong_lbl)}</text>
      <text x="290" y="162" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.2" fill="{pal['muted']}">{_esc(footnote)}</text>
    </svg>
    """
    return svg, w, h


def _build_transposition_paths_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 580, 162
    start_t = "Startstellung" if de else "Start Position"
    main_t = "Haupt-Zugfolge" if de else "Main Move Order"
    alt_t = "Alternative Zugfolge" if de else "Alternative Move Order"
    alt_s = (
        "1-Zug · 2-Zug-Scan (Gegner → Du) · Tiefe Suche (2+ Halbzüge)"
        if de
        else "1-move link · 2-Move Scan (Opp. → You) · Deep Search (2+ half-moves)"
    )
    tgt_t = "Bestehende" if de else "Existing Repertoire"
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

      <rect x="20" y="56" width="104" height="46" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.4"/>
      <text x="72" y="83" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['text']}">{_esc(start_t)}</text>

      <!-- Top path: main order -->
      <path d="M 126 68 L 166 42 L 392 42 L 420 64" fill="none" stroke="{pal['muted']}" stroke-width="1.6" marker-end="url(#tm)"/>
      <rect x="196" y="25" width="166" height="32" rx="7" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.2"/>
      <text x="279" y="45" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" font-weight="600" fill="{pal['muted']}">{_esc(main_t)}</text>

      <!-- Bottom path: alternative move order -->
      <path d="M 126 90 L 166 114 L 392 114 L 420 92" fill="none" stroke="{pal['accent']}" stroke-width="1.8" marker-end="url(#ta)"/>
      <rect x="150" y="92" width="260" height="44" rx="7" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.3"/>
      <text x="280" y="110" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.8" font-weight="700" fill="{pal['accent_text']}">{_esc(alt_t)}</text>
      <text x="280" y="126" text-anchor="middle" font-family="Segoe UI, Arial" font-size="8.6" fill="{pal['muted']}">{_esc(alt_s)}</text>

      <!-- Merged target -->
      <rect x="424" y="50" width="136" height="58" rx="9" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.8"/>
      <text x="492" y="75" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.2" font-weight="700" fill="{pal['accent_text']}">{_esc(tgt_t)}</text>
      <text x="492" y="92" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.8" font-weight="700" fill="{pal['accent_text']}">{_esc(tgt_s)}</text>
    </svg>
    """
    return svg, w, h


def _build_cloud_sync_workspace_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 580, 186
    app_t = "Opening Fenix"
    app_s = "Trainer & Creator"
    ws_t = "Lokaler Workspace" if de else "Local Workspace"
    ws_s = "Live-Datenbanken sicher" if de else "Live databases kept safe"
    cl_t = "Cloud-Ordner" if de else "Cloud Folder"
    cl_s = "OneDrive / Dropbox / Drive"
    cl_s2 = "iCloud / Nextcloud / Eigener" if de else "iCloud / Nextcloud / custom"
    arr1 = "liest & schreibt" if de else "reads & writes"
    arr2 = "2-Wege-Sync" if de else "two-way sync"
    arr2b = "sichere Snapshots" if de else "safe snapshots"
    bk_t = "Backups (nur Repertoires)" if de else "Backups (Repertoires only)"
    bk_s = (
        "Vom Trainer ausgelöst · Cloud online, lokal offline"
        if de
        else "Triggered by Trainer · cloud online, local offline"
    )

    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
      <rect x="1" y="1" width="{w-2}" height="{h-2}" rx="10" fill="{pal['subtle']}" stroke="{pal['border']}" stroke-width="1"/>
      <defs>
        <marker id="ca" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['accent']}"/>
        </marker>
        <marker id="cm" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['muted']}"/>
        </marker>
      </defs>

      <rect x="18" y="34" width="136" height="62" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.4"/>
      <text x="86" y="60" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12" font-weight="700" fill="{pal['text']}">{_esc(app_t)}</text>
      <text x="86" y="78" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10" fill="{pal['muted']}">{_esc(app_s)}</text>

      <line x1="158" y1="65" x2="202" y2="65" stroke="{pal['accent']}" stroke-width="1.7" marker-start="url(#ca)" marker-end="url(#ca)"/>
      <text x="180" y="54" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9" fill="{pal['muted']}">{_esc(arr1)}</text>

      <rect x="206" y="34" width="156" height="62" rx="8" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.6"/>
      <text x="284" y="60" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['accent_text']}">{_esc(ws_t)}</text>
      <text x="284" y="78" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(ws_s)}</text>

      <line x1="366" y1="65" x2="412" y2="65" stroke="{pal['accent']}" stroke-width="1.7" marker-start="url(#ca)" marker-end="url(#ca)"/>
      <text x="389" y="49" text-anchor="middle" font-family="Segoe UI, Arial" font-size="8.8" fill="{pal['muted']}">{_esc(arr2)}</text>
      <text x="389" y="59" text-anchor="middle" font-family="Segoe UI, Arial" font-size="8.2" fill="{pal['muted']}">{_esc(arr2b)}</text>

      <rect x="416" y="30" width="146" height="70" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.4"/>
      <text x="489" y="53" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['text']}">{_esc(cl_t)}</text>
      <text x="489" y="70" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9" fill="{pal['muted']}">{_esc(cl_s)}</text>
      <text x="489" y="84" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9" fill="{pal['muted']}">{_esc(cl_s2)}</text>

      <!-- Backups branch -->
      <line x1="284" y1="98" x2="284" y2="122" stroke="{pal['muted']}" stroke-width="1.5" stroke-dasharray="4 3" marker-end="url(#cm)"/>
      <rect x="130" y="126" width="308" height="44" rx="8" fill="{pal['pill']}" stroke="{pal['border']}" stroke-width="1.2"/>
      <text x="284" y="145" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="{pal['text']}">{_esc(bk_t)}</text>
      <text x="284" y="160" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(bk_s)}</text>
    </svg>
    """
    return svg, w, h


def _build_profiles_isolation_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 560, 162
    top_t = "Gemeinsames Repertoire" if de else "Shared Repertoire"
    top_s = "Umbenennen / Löschen betrifft alle" if de else "Rename / delete affects all"
    p1_t = "Profil A" if de else "Profile A"
    p1_s = "Eigener Leitner (SRS) & Stats" if de else "Own Leitner (SRS) & stats"
    p2_t = "Profil B" if de else "Profile B"
    p2_s = "Eigener Leitner (SRS) & Stats" if de else "Own Leitner (SRS) & stats"
    ft_t = "Offenes Training" if de else "Open Training"
    ft_s = "Nur Session (nicht gespeichert)" if de else "Session only (not saved)"

    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
      <rect x="1" y="1" width="{w-2}" height="{h-2}" rx="10" fill="{pal['subtle']}" stroke="{pal['border']}" stroke-width="1"/>
      <defs>
        <marker id="pra" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['muted']}"/>
        </marker>
      </defs>

      <rect x="166" y="16" width="228" height="46" rx="8" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.5"/>
      <text x="280" y="36" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12" font-weight="700" fill="{pal['accent_text']}">{_esc(top_t)}</text>
      <text x="280" y="52" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(top_s)}</text>

      <path d="M 280 62 L 280 76 L 100 76 L 100 88" fill="none" stroke="{pal['muted']}" stroke-width="1.4" marker-end="url(#pra)"/>
      <path d="M 280 62 L 280 88" fill="none" stroke="{pal['muted']}" stroke-width="1.4" marker-end="url(#pra)"/>
      <path d="M 280 62 L 280 76 L 460 76 L 460 88" fill="none" stroke="{pal['muted']}" stroke-width="1.4" marker-end="url(#pra)"/>

      <rect x="24" y="92" width="152" height="52" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.3"/>
      <text x="100" y="114" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12" font-weight="700" fill="{pal['text']}">{_esc(p1_t)}</text>
      <text x="100" y="131" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.6" fill="{pal['muted']}">{_esc(p1_s)}</text>

      <rect x="204" y="92" width="152" height="52" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.3"/>
      <text x="280" y="114" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12" font-weight="700" fill="{pal['text']}">{_esc(p2_t)}</text>
      <text x="280" y="131" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.6" fill="{pal['muted']}">{_esc(p2_s)}</text>

      <rect x="384" y="92" width="152" height="52" rx="8" fill="{pal['pill']}" stroke="{pal['border']}" stroke-width="1.3" stroke-dasharray="4 3"/>
      <text x="460" y="114" text-anchor="middle" font-family="Segoe UI, Arial" font-size="12" font-weight="700" fill="{pal['text']}">{_esc(ft_t)}</text>
      <text x="460" y="131" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.6" fill="{pal['muted']}">{_esc(ft_s)}</text>
    </svg>
    """
    return svg, w, h


def _build_skip_intro_flow_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 580, 174
    jump_lbl = "Sofort-Sprung (Standard)" if de else "Instant Jump (default)"
    turbo_lbl = "Turbo-Schnelldurchlauf" if de else "Turbo Slide (Fast-forward)"
    bracket_lbl = "Einleitungszüge" if de else "Lead-up moves"
    target_t = "Varianten-Start: 3. d4" if de else "Variation Start: 3. d4"
    target_s = "Dein Zug" if de else "Your move"
    footer = (
        "Filter aktiv: Sofort-Sprung  |  Session-Auffrischung AN: spielt zuerst 1× ab"
        if de
        else "Filter active: Instant Jump  |  Session Refresher ON: plays 1× first"
    )
    moves = ["1. e4", "1... c5", "2. Sf3" if de else "2. Nf3", "2... d6"]
    boxes = []
    x = 22
    mw = 78
    gap = 14
    for i, mv in enumerate(moves):
        boxes.append(
            f'<rect x="{x}" y="68" width="{mw}" height="38" rx="7" fill="{pal["pill"]}" stroke="{pal["border"]}" stroke-width="1.1" stroke-dasharray="3 2"/>'
            f'<text x="{x + mw/2}" y="91" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" fill="{pal["muted"]}">{_esc(mv)}</text>'
        )
        if i < len(moves) - 1:
            boxes.append(
                f'<line x1="{x + mw + 2}" y1="87" x2="{x + mw + gap - 2}" y2="87" stroke="{pal["accent"]}" stroke-width="1.4"/>'
            )
        x += mw + gap

    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
      <rect x="1" y="1" width="{w-2}" height="{h-2}" rx="10" fill="{pal['subtle']}" stroke="{pal['border']}" stroke-width="1"/>
      <defs>
        <marker id="sia" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['accent']}"/>
        </marker>
        <marker id="sim" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5.5" markerHeight="5.5" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['muted']}"/>
        </marker>
      </defs>

      <!-- Instant Jump top arc -->
      <path d="M 60 64 Q 268 10 478 58" fill="none" stroke="{pal['accent']}" stroke-width="2" stroke-dasharray="5 3" marker-end="url(#sia)"/>
      <text x="268" y="25" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.8" font-weight="700" fill="{pal['accent_text']}">{_esc(jump_lbl)}</text>

      <!-- Turbo arrow -->
      <line x1="28" y1="54" x2="394" y2="54" stroke="{pal['muted']}" stroke-width="1.5" marker-end="url(#sim)"/>
      <text x="206" y="49" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(turbo_lbl)}</text>

      {''.join(boxes)}

      <!-- Lead-up bracket -->
      <path d="M 24 112 L 24 120 L 374 120 L 374 112" fill="none" stroke="{pal['muted']}" stroke-width="1.2"/>
      <text x="199" y="134" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.8" fill="{pal['muted']}">{_esc(bracket_lbl)}</text>

      <!-- Target node -->
      <rect x="400" y="62" width="158" height="50" rx="8" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.6"/>
      <text x="479" y="83" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['accent_text']}">{_esc(target_t)}</text>
      <text x="479" y="99" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10" fill="{pal['muted']}">{_esc(target_s)}</text>

      <!-- Footer badge -->
      <rect x="82" y="144" width="416" height="22" rx="11" fill="{pal['pill']}" stroke="{pal['border']}" stroke-width="1"/>
      <text x="290" y="159" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.2" fill="{pal['text']}">{_esc(footer)}</text>
    </svg>
    """
    return svg, w, h


def _build_game_review_flow_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 580, 184
    src_t = "Lichess / Chess.com"
    src_s = "Abgeschlossene Partien (15 Züge)" if de else "Completed games (first 15 moves)"
    cmp_t = "Repertoire-Abgleich" if de else "Repertoire match"
    cmp_s = "ab 2 Halbzügen" if de else "2+ half-moves"
    b1_t = "Eigene Abweichung" if de else "Your Deviation"
    b1_s = "Meine Abweichungen (Quiz)" if de else "My Deviations (practice quiz)"
    b1_s2 = "Optional: SRS (nur gelernte)" if de else "Optional: SRS (learned only)"
    b2_t = "Gegner weicht ab" if de else "Opponent Deviated"
    b2_s = "Letzte Partien (geplant)" if de else "Recent Games (Sidelines planned)"
    b3_t = "Im Repertoire / Ohne Treffer" if de else "In Book / Unmatched"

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

      <rect x="18" y="64" width="152" height="54" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.3"/>
      <text x="94" y="86" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.2" font-weight="700" fill="{pal['text']}">{_esc(src_t)}</text>
      <text x="94" y="103" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9" fill="{pal['muted']}">{_esc(src_s)}</text>

      <line x1="172" y1="91" x2="196" y2="91" stroke="{pal['muted']}" stroke-width="1.7" marker-end="url(#grm)"/>

      <rect x="200" y="64" width="132" height="54" rx="8" fill="{pal['pill']}" stroke="{pal['border']}" stroke-width="1.3"/>
      <text x="266" y="86" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="{pal['text']}">{_esc(cmp_t)}</text>
      <text x="266" y="103" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(cmp_s)}</text>

      <path d="M 334 74 L 368 44" fill="none" stroke="{pal['accent']}" stroke-width="1.8" marker-end="url(#gra)"/>
      <path d="M 334 91 L 368 98" fill="none" stroke="{pal['muted']}" stroke-width="1.4" stroke-dasharray="4 3" marker-end="url(#grm)"/>
      <path d="M 334 108 L 368 148" fill="none" stroke="{pal['muted']}" stroke-width="1.3" marker-end="url(#grm)"/>

      <rect x="372" y="16" width="190" height="56" rx="8" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.5"/>
      <text x="467" y="34" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="{pal['accent_text']}">{_esc(b1_t)}</text>
      <text x="467" y="49" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.3" fill="{pal['muted']}">{_esc(b1_s)}</text>
      <text x="467" y="62" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9" fill="{pal['accent_text']}">{_esc(b1_s2)}</text>

      <rect x="372" y="80" width="190" height="44" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.2" stroke-dasharray="4 3"/>
      <text x="467" y="99" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.8" font-weight="600" fill="{pal['muted']}">{_esc(b2_t)}</text>
      <text x="467" y="114" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9" fill="{pal['muted']}">{_esc(b2_s)}</text>

      <rect x="372" y="132" width="190" height="32" rx="8" fill="{pal['pill']}" stroke="{pal['border']}" stroke-width="1"/>
      <text x="467" y="152" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10" fill="{pal['muted']}">{_esc(b3_t)}</text>
    </svg>
    """
    return svg, w, h


def _build_search_modes_map_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 560, 162
    g1 = "REPERTOIRE-LÜCKEN" if de else "REPERTOIRE GAPS"
    m1 = "Fehlende Gegnerzüge" if de else "Missing Opponent Moves"
    m1s = "Hohe Reichweite, fehlt hier" if de else "High reach %, missing here"
    m2 = "Unbeantwortete Züge" if de else "Unanswered Moves"
    m2s = "Eigener Zug ohne Antwort" if de else "User turn with no reply"

    g2 = "LEVEL-OPTIMIERUNG" if de else "LEVEL OPTIMIZATION"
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
    w, h = 580, 122
    steps = [
        ("1. Umfang (fix)", "Level & Variante") if de else ("1. Scope (locked)", "Review Level & Variation"),
        ("2. Start & Auto", "Ansehen markiert") if de else ("2. Start & Auto-Mark", "Viewing marks reviewed"),
        ("3. Nächste →", "Nächste ungeprüfte") if de else ("3. Next Unchecked →", "Nearest in-scope jump"),
        ("4. Pause / Neu", "Pausiert ab Zug 1") if de else ("4. Pause / Reopen", "Restores paused at move 1"),
    ]
    nodes = []
    x = 18
    bw = 124
    gap = 16
    for i, (st, ss) in enumerate(steps):
        accented = i == 1
        fill = pal["accent_soft_bg"] if accented else pal["surface"]
        stroke = pal["accent"] if accented else pal["border"]
        tf = pal["accent_text"] if accented else pal["text"]
        nodes.append(
            f'<rect x="{x}" y="30" width="{bw}" height="62" rx="8" fill="{fill}" stroke="{stroke}" stroke-width="1.4"/>'
            f'<text x="{x + bw/2}" y="56" text-anchor="middle" font-family="Segoe UI, Arial" font-size="10.8" font-weight="700" fill="{tf}">{_esc(st)}</text>'
            f'<text x="{x + bw/2}" y="74" text-anchor="middle" font-family="Segoe UI, Arial" font-size="8.8" fill="{pal["muted"]}">{_esc(ss)}</text>'
        )
        if i < len(steps) - 1:
            nodes.append(
                f'<line x1="{x + bw + 2}" y1="61" x2="{x + bw + gap - 2}" y2="61" stroke="{pal["accent"]}" stroke-width="1.7" marker-end="url(#rca)"/>'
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
    w, h = 580, 128
    steps = [
        ("1. PGN / ZIP", "Mehrfach · Drag & Drop") if de else ("1. PGN / ZIP", "Multi-file · Drag & Drop"),
        ("2. Auto-Sortierung", "Prüfen & Anpassen") if de else ("2. Auto-Classify", "Review & Override"),
        ("3. Speichern", "Lvl 1–2 · 4 PGNs · Skip") if de else ("3. Save to Course", "Levels 1–2 · 4 PGNs · Skip"),
        ("4. Lichess-To-Do", "Optional · setzt fort") if de else ("4. Lichess To-Do", "Optional · Auto-resumes"),
    ]
    nodes = []
    x = 18
    bw = 124
    gap = 16
    for i, (st, ss) in enumerate(steps):
        accented = i == 1
        fill = pal["accent_soft_bg"] if accented else pal["surface"]
        stroke = pal["accent"] if accented else pal["border"]
        tf = pal["accent_text"] if accented else pal["text"]
        nodes.append(
            f'<rect x="{x}" y="32" width="{bw}" height="64" rx="8" fill="{fill}" stroke="{stroke}" stroke-width="1.4"/>'
            f'<text x="{x + bw/2}" y="58" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="{tf}">{_esc(st)}</text>'
            f'<text x="{x + bw/2}" y="77" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9" fill="{pal["muted"]}">{_esc(ss)}</text>'
        )
        if i < len(steps) - 1:
            nodes.append(
                f'<line x1="{x + bw + 2}" y1="64" x2="{x + bw + gap - 2}" y2="64" stroke="{pal["accent"]}" stroke-width="1.7" marker-end="url(#cia)"/>'
            )
        x += bw + gap

    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
      <rect x="1" y="1" width="{w-2}" height="{h-2}" rx="10" fill="{pal['subtle']}" stroke="{pal['border']}" stroke-width="1"/>
      <defs>
        <marker id="cia" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['accent']}"/>
        </marker>
      </defs>
      {''.join(nodes)}
    </svg>
    """
    return svg, w, h


def _build_mistakes_stockfish_flow_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 580, 198
    r1_hdr = "1 · FALSCHER ZUG IM TRAINER" if de else "1 · TRAINER WRONG MOVE"
    wm_t = "Falscher Zug" if de else "Wrong Move"
    sb_t = "Springt zurück" if de else "Snaps back"
    sb_s = "Box 1 (1. Fehler)" if de else "Box 1 (1st miss)"
    o1_t = "↩ Mausrutscher? (Strg+Z)" if de else "↩ Mouse-slip? (Ctrl+Z)"
    o1_s = "stellt Zug wieder her" if de else "restores turn"
    o2_t = "LÖSUNG ZEIGEN" if de else "SHOW SOLUTION"
    o2_s = "nur Pfeil · Undo weg" if de else "arrow only · undo gone"
    o3_t = "Lichess (O)" if de else "Lichess (O)"
    o3_s = "vor dem Fehler · nachspielen" if de else "before blunder · replay move"

    r2_hdr = "2 · WO STOCKFISH LÄUFT" if de else "2 · WHERE STOCKFISH LIVES"
    e1_t = "Trainer: keine eingebaute Engine" if de else "Trainer: no built-in engine"
    e2_t = "Creator: ▶ Analyse starten (E) → Gespeichert · Cloud · Stockfish" if de else "Creator: ▶ Start Analysis (E) → Saved · Cloud Eval · Stockfish"

    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
      <rect x="1" y="1" width="{w-2}" height="{h-2}" rx="10" fill="{pal['subtle']}" stroke="{pal['border']}" stroke-width="1"/>
      <defs>
        <marker id="msf" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5.5" markerHeight="5.5" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['accent']}"/>
        </marker>
        <marker id="msm" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5.5" markerHeight="5.5" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="{pal['muted']}"/>
        </marker>
      </defs>

      <!-- Row 1 -->
      <text x="20" y="22" font-family="Segoe UI, Arial" font-size="9.5" font-weight="700" fill="{pal['muted']}">{_esc(r1_hdr)}</text>

      <rect x="20" y="56" width="102" height="44" rx="7" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.3"/>
      <text x="71" y="82" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="{pal['text']}">{_esc(wm_t)}</text>

      <line x1="124" y1="78" x2="146" y2="78" stroke="{pal['accent']}" stroke-width="1.7" marker-end="url(#msf)"/>

      <rect x="150" y="52" width="130" height="52" rx="7" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.4"/>
      <text x="215" y="74" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="{pal['accent_text']}">{_esc(sb_t)}</text>
      <text x="215" y="90" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(sb_s)}</text>

      <path d="M 282 66 L 320 40" fill="none" stroke="{pal['muted']}" stroke-width="1.4" marker-end="url(#msm)"/>
      <line x1="282" y1="78" x2="320" y2="78" stroke="{pal['muted']}" stroke-width="1.4" marker-end="url(#msm)"/>
      <path d="M 282 90 L 320 116" fill="none" stroke="{pal['muted']}" stroke-width="1.4" marker-end="url(#msm)"/>

      <rect x="324" y="24" width="236" height="30" rx="6" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.1"/>
      <text x="442" y="38" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.6" font-weight="700" fill="{pal['text']}">{_esc(o1_t)}</text>
      <text x="442" y="49" text-anchor="middle" font-family="Segoe UI, Arial" font-size="8.4" fill="{pal['muted']}">{_esc(o1_s)}</text>

      <rect x="324" y="63" width="236" height="30" rx="6" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.1"/>
      <text x="442" y="77" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.6" font-weight="700" fill="{pal['text']}">{_esc(o2_t)}</text>
      <text x="442" y="88" text-anchor="middle" font-family="Segoe UI, Arial" font-size="8.4" fill="{pal['muted']}">{_esc(o2_s)}</text>

      <rect x="324" y="102" width="236" height="30" rx="6" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.1"/>
      <text x="442" y="116" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.6" font-weight="700" fill="{pal['text']}">{_esc(o3_t)}</text>
      <text x="442" y="127" text-anchor="middle" font-family="Segoe UI, Arial" font-size="8.4" fill="{pal['muted']}">{_esc(o3_s)}</text>

      <!-- Row 2 -->
      <text x="20" y="150" font-family="Segoe UI, Arial" font-size="9.5" font-weight="700" fill="{pal['muted']}">{_esc(r2_hdr)}</text>

      <rect x="20" y="156" width="204" height="28" rx="6" fill="{pal['pill']}" stroke="{pal['border']}" stroke-width="1.1"/>
      <text x="122" y="174" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.5" font-weight="600" fill="{pal['muted']}">{_esc(e1_t)}</text>

      <rect x="234" y="156" width="326" height="28" rx="6" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.3"/>
      <text x="397" y="174" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.4" font-weight="700" fill="{pal['accent_text']}">{_esc(e2_t)}</text>
    </svg>
    """
    return svg, w, h


def _build_creator_workspace_layout_svg(de: bool, pal: dict[str, str]) -> tuple[str, int, int]:
    w, h = 580, 198
    z1_t = (
        "1 · Obere Leiste: Aktives Repertoire | ⚙ Einstellungen (Identität & Level) | Variantenbaum | Lichess | Ressourcen | Stats"
        if de
        else "1 · Top Toolbar: Active Repertoire | ⚙ Settings (Identity & Levels) | Variation Tree | Lichess | Resources | Stats"
    )
    z2_t = "2 · Brett" if de else "2 · Board"
    z2_1 = "Zug spielen → hinzufügen" if de else "Play move to add"
    z2_2 = "Rechtsklick = Pfeile" if de else "Right-click = arrows"
    z2_3 = "Trainer ✏️ → Start" if de else "Trainer ✏️ resets to start"

    z3_t = "3 · Kandidatenzüge" if de else "3 · Candidate Moves"
    z3_s = "Zug | Prio ↓ | Pos-Prio | Kommentar | Level | Aktiv*" if de else "Move | Prio ↓ | Pos-Prio | Comment | Level | Active*"
    z3_n = "*nur bei eigenem Zug mit 2+ Zügen" if de else "*your turn, 2+ moves"

    z4_t = "4 · Tabs unten rechts" if de else "4 · Bottom-Right Tabs"
    z4_s = "Details | Analyse | Überleitungen" if de else "Details | Analysis | Transpositions"
    z4_n = "[+] Suchmodus & Rep.-Kontrolle einblenden" if de else "[+] Show Search Mode & Rep. Control"

    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
      <rect x="1" y="1" width="{w-2}" height="{h-2}" rx="10" fill="{pal['subtle']}" stroke="{pal['border']}" stroke-width="1"/>

      <!-- Zone 1: Top Toolbar -->
      <rect x="16" y="14" width="548" height="32" rx="7" fill="{pal['pill']}" stroke="{pal['border']}" stroke-width="1.2"/>
      <text x="290" y="34" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9" font-weight="700" fill="{pal['text']}">{_esc(z1_t)}</text>

      <!-- Zone 2: Board -->
      <rect x="16" y="56" width="190" height="126" rx="8" fill="{pal['accent_soft_bg']}" stroke="{pal['accent']}" stroke-width="1.5"/>
      <text x="111" y="80" text-anchor="middle" font-family="Segoe UI, Arial" font-size="11.5" font-weight="700" fill="{pal['accent_text']}">{_esc(z2_t)}</text>
      <text x="111" y="106" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.8" fill="{pal['text']}">{_esc(z2_1)}</text>
      <text x="111" y="126" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.8" fill="{pal['text']}">{_esc(z2_2)}</text>
      <text x="111" y="146" text-anchor="middle" font-family="Segoe UI, Arial" font-size="9.3" fill="{pal['muted']}">{_esc(z2_3)}</text>

      <!-- Zone 3: Candidate Moves -->
      <rect x="216" y="56" width="348" height="60" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.3"/>
      <text x="230" y="76" font-family="Segoe UI, Arial" font-size="10.8" font-weight="700" fill="{pal['text']}">{_esc(z3_t)}</text>
      <text x="230" y="93" font-family="Segoe UI, Arial" font-size="9.5" fill="{pal['muted']}">{_esc(z3_s)}</text>
      <text x="230" y="107" font-family="Segoe UI, Arial" font-size="8.8" fill="{pal['accent_text']}">{_esc(z3_n)}</text>

      <!-- Zone 4: Bottom-Right Tabs -->
      <rect x="216" y="124" width="348" height="58" rx="8" fill="{pal['surface']}" stroke="{pal['border']}" stroke-width="1.3"/>
      <text x="230" y="143" font-family="Segoe UI, Arial" font-size="10.8" font-weight="700" fill="{pal['text']}">{_esc(z4_t)}</text>
      <text x="230" y="159" font-family="Segoe UI, Arial" font-size="9.5" font-weight="600" fill="{pal['text']}">{_esc(z4_s)}</text>
      <text x="230" y="173" font-family="Segoe UI, Arial" font-size="8.8" fill="{pal['muted']}">{_esc(z4_n)}</text>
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
        "mistakes_stockfish_flow": _build_mistakes_stockfish_flow_svg,
        "creator_workspace_layout": _build_creator_workspace_layout_svg,
    }
    builder = builders.get(diagram_id)
    if builder is None:
        return ""
    svg, w, h = builder(de, pal)
    return _svg_to_html(svg, w, h)
