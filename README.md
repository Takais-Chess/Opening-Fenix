<div align="center">

<img src="assets/Logo/Logo.png" alt="Opening Fenix Logo" width="92" />

# Opening Fenix

**Free, open-source, offline chess opening repertoire trainer & builder for Windows.**  
*No subscriptions. No account required. No lock-in.*

[![Microsoft Store](https://img.shields.io/badge/Microsoft%20Store-Download%20Free-0078D4?style=for-the-badge&logo=microsoft&logoColor=white)](https://apps.microsoft.com/detail/9mvn5x4qz1kl)
[![GitHub Release](https://img.shields.io/badge/Windows%20Installer-Latest%20Release-D35400?style=for-the-badge&logo=github&logoColor=white)](https://github.com/Takais-Chess/Opening-Fenix/releases/latest)
[![YouTube Tutorial](https://img.shields.io/badge/YouTube-How%20to%20Create%20a%20Repertoire-FF0000?style=for-the-badge&logo=youtube&logoColor=white)](https://www.youtube.com/watch?v=uw5ULoCOrCU)

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Platform: Windows](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D4.svg)](https://github.com/Takais-Chess/Opening-Fenix/releases/latest)
[![Python Version](https://img.shields.io/badge/Python-3.10+-blue.svg)](https://www.python.org/)
[![UI Framework](https://img.shields.io/badge/UI-PyQt6-green.svg)](https://www.riverbankcomputing.com/software/pyqt/)

<br />

<img src="docs/screenshots/learn_new_move.png" alt="Opening Fenix — Learn New Moves" width="90%" />

</div>

---

## Why Opening Fenix?

Opening Fenix is a **position-based** chess opening trainer and repertoire creator that runs 100% locally on your PC. Because it tracks *positions* rather than rigid move sequences, transpositions are handled automatically — so you never waste time studying the same position twice.

- **100% Free & Open Source (GPLv3):** No paywalls, no move limits, no subscriptions.
- **Offline & Zero Lock-In:** All repertoires and progress stay local on your PC, with full **PGN & PDF export** anytime.
- **Ready Out of the Box:** Includes a bundled **Tarrasch Example Course** so you can start training immediately.
- **Bilingual (EN / DE):** Full English and German UI, comments, and chess notation (`Nf3` / `Sf3`).

---

## Feature Showcase

### Smart Spaced Repetition (SRS) & Guided Learning
Learn new lines step by step with visual move arrows, ghost-piece previews, and position explanations — then reinforce them with a **Leitner 7-Box SRS** scheduler prioritized by how often lines actually occur in real games.

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/screenshots/train_repertoire.png" alt="Train your Repertoire" />
      <br /><sub><b>Train your Repertoire</b> — Priority-driven SRS drills with accepted alternate moves</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/screenshots/learn_new_move.png" alt="Learn New Moves" />
      <br /><sub><b>Learn New Moves</b> — Visual move previews, arrows, and step-by-step commentary</sub>
    </td>
  </tr>
</table>

### Repertoire Creator & Hole Finder 2.0
Build repertoires from scratch or import PGN courses, organize variations into mastery levels, and run **Search Mode (Hole Finder)** to scan your repertoire against real Lichess games and spot popular opponent moves you haven't covered yet.

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/screenshots/create_repertoire.png" alt="Create a Repertoire" />
      <br /><sub><b>Repertoire Creator</b> — Priority move arrows, levels, and multilingual comments</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/screenshots/hole_finder.png" alt="Find uncovered popular moves" />
      <br /><sub><b>Hole Finder 2.0</b> — Automatically find uncovered opponent moves by popularity & eval</sub>
    </td>
  </tr>
</table>

### Stockfish Engine, Lichess Explorer & Multi-Profile Support
Analyze positions with live **Stockfish** multi-PV evaluation alongside **Lichess Explorer** win/draw/loss stats across rating brackets — and keep separate profiles (or Open Training) synced via your own cloud folder.

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/screenshots/analyze_position.png" alt="Analyze a Position" />
      <br /><sub><b>Stockfish & Lichess Explorer</b> — Live engine lines next to real-game statistics</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/screenshots/profiles.png" alt="Multiple Profiles" />
      <br /><sub><b>Profiles & Cloud Sync</b> — Separate training profiles, Open Training, and local cloud folder sync</sub>
    </td>
  </tr>
</table>

---

## Key Highlights

- **🧠 Intelligent SRS Training:** Leitner 7-Box spaced repetition (5 minutes to 6 months), priority-first scheduling, accepted alternate moves, Free Practice mode, dynamic Opening Elo, and an interactive onboarding tour.
- **🛠️ Interactive Repertoire Creator:** Candidate move priorities, automatic transposition linking, PGN bulk import/export, PDF textbook export, and one-click Lichess analysis.
- **🔍 Hole Finder 2.0:** Scans your entire repertoire against Lichess game statistics to highlight critical uncovered opponent replies with engine eval checks.
- **⚙️ Built-In Engine & Stats:** Integrated Stockfish UCI engine (multi-PV, eval bar) and Lichess opening database across ELO tiers (Low, Mid, High, Masters).

---

## Download & Install (Windows)

Choose whichever option you prefer:

1. **Microsoft Store (Recommended — Automatic Updates):**  
   Install directly from the [Microsoft Store](https://apps.microsoft.com/detail/9mvn5x4qz1kl).
2. **Standalone Windows Installer (`.exe`):**  
   Download the latest setup from [GitHub Releases](https://github.com/Takais-Chess/Opening-Fenix/releases/latest).

New to Opening Fenix? Check out the [Quick Start Guide](QUICKSTART.md) or watch the [YouTube Repertoire Creation Tutorial](https://www.youtube.com/watch?v=uw5ULoCOrCU).

---

## Documentation

| Guide | Description |
| :--- | :--- |
| 🚀 [**QUICKSTART.md**](QUICKSTART.md) | Step-by-step onboarding guide for creating repertoires, importing PGNs, and starting training. |
| ♟️ [**TECHNICAL_DEEP_DIVE.md**](TECHNICAL_DEEP_DIVE.md) | Algorithmic deep dive into Priority Scores (BFS), Move Selection, Level Reachability, and SRS mechanics. |
| 📋 [**FUTURE_TODO.md**](FUTURE_TODO.md) | Roadmap of upcoming features, community suggestions, and planned enhancements. |
| 📜 [**CHANGELOG.md**](CHANGELOG.md) | Detailed version release history and stability fixes. |
| 🔒 [**PRIVACY.md**](PRIVACY.md) | Offline-first privacy policy. |

---

## For Developers (Run from Source)

Get up and running in under 2 minutes:

```powershell
# 1. Clone the repository
git clone https://github.com/Takais-Chess/Opening-Fenix.git
cd Opening-Fenix

# 2. Create and activate a virtual environment
python -m venv .venv
.\.venv\Scripts\activate

# 3. Install required dependencies
pip install -r requirements.txt

# 4. Launch Opening Fenix
python main.py
```

### Automated Tests & Standalone Build

```powershell
# Run pytest suite
$env:PYTHONPATH="."; .\.venv\Scripts\python.exe -m pytest

# Build standalone Windows executable (.exe)
.\build_executable.bat
```

<details>
<summary><b>Project Structure</b></summary>

```text
Opening-Fenix/
├── opening_fenix/         # Core application package
│   ├── core/              # Database models, SRS, Priority & Lichess services
│   ├── creator/           # Repertoire Creator & Hole Finder UI
│   └── gui/               # PyQt6 Main Window, Trainer, and custom widgets
├── assets/                # Board textures, SVG piece sets, and sound effects
├── docs/                  # Screenshots and social preview assets
├── repertoires/           # Dedicated local folders for repertoire databases
├── profiles/              # User progress data, settings, and SRS history
└── tests/                 # Comprehensive pytest suite
```

</details>

---

## License

This project is licensed under the **GNU General Public License v3.0 (GPLv3)** — see the [LICENSE](LICENSE) file for details.

Opening Fenix uses open-source libraries including [PyQt6](https://www.riverbankcomputing.com/software/pyqt/) (GPLv3), [python-chess](https://github.com/niklasf/python-chess) (GPLv3), and [Stockfish](https://stockfishchess.org/) (GPLv3).

### Distribution & Bundling Policy
Under **GPLv3 Section 7(c) & 7(e)**, anyone who redistributes or bundles Opening Fenix alongside courses, repertoires, or commercial offerings must prominently disclose prior to acquisition:
> **"Opening Fenix is free, open-source software available for free at github.com/Takais-Chess/Opening-Fenix"**

See [TRADEMARK.md](TRADEMARK.md) for full trademark and distribution guidelines.

---

## Contributing & Support

Contributions, issue reports, and feature requests are always welcome! Feel free to submit a Pull Request or open an Issue on GitHub.

*Built with ❤️ for the Chess Community*
